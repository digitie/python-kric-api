"""KRIC Open API의 JSON 요청과 오류 envelope를 처리한다."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from typing import Any
from urllib.parse import urlsplit

import httpx

from ._drift import SchemaDriftMode, validate_schema_drift_mode
from .exceptions import (
    KricAuthError,
    KricInvalidParameterError,
    KricNetworkError,
    KricNoDataError,
    KricRateLimitError,
    KricServerError,
)
from .models import (
    ServiceDayCode,
    StationFacility,
    StationInfo,
    StationTimetableEntry,
    SubwayRouteStop,
    SubwayTimetableEntry,
)
from .parse import (
    STATION_INFO_FIELDS,
    STATION_TIMETABLE_FIELDS,
    SUBWAY_ROUTE_FIELDS,
    SUBWAY_TIMETABLE_FIELDS,
    parse_many,
    parse_station_facility,
    parse_station_info,
    parse_station_timetable_entry,
    parse_subway_route_stop,
    parse_subway_timetable_entry,
)

BASE_URL = "https://openapi.kric.go.kr/openapi"
_MAX_RESPONSE_BYTES = 10 * 1024 * 1024


class KricClient:
    """KRIC JSON API client. 호출자는 async with로 수명주기를 관리한다."""

    def __init__(
        self,
        service_key: str,
        *,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
        schema_drift: SchemaDriftMode = "raise",
    ) -> None:
        self.schema_drift = validate_schema_drift_mode(schema_drift)
        key = service_key.strip()
        if not key:
            raise KricInvalidParameterError("service_key must not be blank")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise KricInvalidParameterError("timeout must be a positive finite number")
        parsed_base = urlsplit(base_url.strip())
        if parsed_base.scheme != "https" or not parsed_base.netloc:
            raise KricInvalidParameterError("base_url must use https")
        self.service_key = key
        self.base_url = base_url.strip().rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        self._owns_client = client is None

    async def __aenter__(self) -> "KricClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """내부에서 만든 HTTP client만 닫는다."""
        if self._owns_client:
            await self._client.aclose()

    async def get_station_info(
        self,
        *,
        rail_operator_code: str | None = None,
        line_code: str | None = None,
        station_code: str | None = None,
        station_name: str | None = None,
    ) -> tuple[StationInfo, ...]:
        """역 위치·주소·다국어 명칭을 반환한다. 최소 하나의 역 선택 인자가 필요하다."""
        params = _station_params(rail_operator_code, line_code, station_code, station_name)
        return parse_many(
            await self._get("convenientInfo/stationInfo", params), parse_station_info,
            fields=STATION_INFO_FIELDS, endpoint="convenientInfo/stationInfo", schema_drift=self.schema_drift,
        )

    async def get_subway_route_info(
        self, *, metro_area_code: str, line_code: str
    ) -> tuple[SubwayRouteStop, ...]:
        """provider의 route 그룹 순서와 각 그룹의 station sequence 순서를 보존해 반환한다."""
        rows = parse_many(await self._get("trainUseInfo/subwayRouteInfo", {
            "mreaWideCd": _required(metro_area_code, "metro_area_code"),
            "lnCd": _required(line_code, "line_code"),
        }), parse_subway_route_stop, fields=SUBWAY_ROUTE_FIELDS,
            endpoint="trainUseInfo/subwayRouteInfo", schema_drift=self.schema_drift)
        group_order: dict[str, int] = {}
        for row in rows:
            group_order.setdefault(row.route_code or "", len(group_order))
        ordered_rows = sorted(
            enumerate(rows),
            key=lambda pair: (
                group_order[pair[1].route_code or ""], pair[1].station_sequence or 0, pair[0]
            ),
        )
        return tuple(row for _, row in ordered_rows)

    async def get_station_timetable(
        self, *, rail_operator_code: str, line_code: str, station_code: str, day_code: ServiceDayCode | str
    ) -> tuple[StationTimetableEntry, ...]:
        """역 기준 시간표를 원시 시각 문자열과 공식 요일 코드로 반환한다."""
        return parse_many(await self._get("convenientInfo/stationTimetable", _timetable_params(
            rail_operator_code, line_code, station_code, day_code
        )), parse_station_timetable_entry, fields=STATION_TIMETABLE_FIELDS,
            endpoint="convenientInfo/stationTimetable", schema_drift=self.schema_drift)

    async def get_subway_timetable(
        self, *, rail_operator_code: str, line_code: str, station_code: str, day_code: ServiceDayCode | str
    ) -> tuple[SubwayTimetableEntry, ...]:
        """도시철도 열차별 시간표를 원시 시각 문자열과 공식 요일 코드로 반환한다."""
        return parse_many(await self._get("trainUseInfo/subwayTimetable", _timetable_params(
            rail_operator_code, line_code, station_code, day_code
        )), parse_subway_timetable_entry, fields=SUBWAY_TIMETABLE_FIELDS,
            endpoint="trainUseInfo/subwayTimetable", schema_drift=self.schema_drift)

    async def get_station_facilities(
        self, *, rail_operator_code: str, line_code: str, station_code: str
    ) -> tuple[StationFacility, ...]:
        """역 편의시설 항목을 확인된 식별자와 모든 원시 필드로 반환한다."""
        params = {
            "railOprIsttCd": _required(rail_operator_code, "rail_operator_code"),
            "lnCd": _required(line_code, "line_code"),
            "stinCd": _required(station_code, "station_code"),
        }
        return parse_many(await self._get("convenientInfo/stationCnvFacl", params), parse_station_facility)

    async def _get(self, operation: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        request_params = {"serviceKey": self.service_key, "format": "json", **params}
        try:
            async with self._client.stream(
                "GET", f"{self.base_url}/{operation}", params=request_params, follow_redirects=False
            ) as response:
                if response.status_code in (401, 403):
                    raise KricAuthError(f"KRIC request denied: HTTP {response.status_code}")
                if response.status_code == 429:
                    raise KricRateLimitError("KRIC request rate limited: HTTP 429")
                if 300 <= response.status_code < 400:
                    raise KricServerError(f"KRIC redirect denied: HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise KricServerError(f"KRIC request failed: HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > _MAX_RESPONSE_BYTES:
                        raise KricServerError("KRIC response exceeds maximum allowed size")
        except httpx.HTTPError:
            raise KricNetworkError("KRIC request failed") from None
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise KricServerError("KRIC response is not JSON") from exc
        if not isinstance(payload, Mapping):
            raise KricServerError("KRIC JSON response must be an object")
        _raise_for_error_envelope(payload)
        return payload


def _required(value: str, name: str) -> str:
    text = value.strip()
    if not text:
        raise KricInvalidParameterError(f"{name} must not be blank")
    return text


def _station_params(
    rail_operator_code: str | None, line_code: str | None, station_code: str | None, station_name: str | None
) -> dict[str, str]:
    values = {
        "railOprIsttCd": rail_operator_code,
        "lnCd": line_code,
        "stinCd": station_code,
        "stinNm": station_name,
    }
    params = {key: _required(value, key) for key, value in values.items() if value is not None}
    if not params:
        raise KricInvalidParameterError("at least one station selector is required")
    return params


def _timetable_params(
    rail_operator_code: str, line_code: str, station_code: str, day_code: ServiceDayCode | str
) -> dict[str, str]:
    day = _required(str(day_code), "day_code")
    if day not in {member.value for member in ServiceDayCode}:
        raise KricInvalidParameterError("day_code must be one of '7', '8', '9'")
    return {
        "railOprIsttCd": _required(rail_operator_code, "rail_operator_code"),
        "lnCd": _required(line_code, "line_code"),
        "stinCd": _required(station_code, "station_code"),
        "dayCd": day,
    }


def _raise_for_error_envelope(payload: Mapping[str, Any]) -> None:
    if isinstance(payload.get("body"), list):
        header = payload.get("header")
        if not isinstance(header, Mapping) or "resultCode" not in header:
            raise KricServerError("KRIC array response requires a header with resultCode")
    if "header" not in payload:
        return
    header = payload.get("header")
    if not isinstance(header, Mapping):
        raise KricServerError("KRIC response header must be an object")
    if "resultCode" not in header:
        return
    raw_code = header["resultCode"]
    if isinstance(raw_code, bool) or not isinstance(raw_code, (str, int)):
        raise KricServerError("KRIC resultCode must be a non-blank string or integer")
    code = str(raw_code).strip()
    if not code:
        raise KricServerError("KRIC resultCode must not be blank")
    if code in {"00", "0", "200"}:
        return
    message = str(header.get("resultMsg") or "KRIC API returned an error")
    normalized = message.lower()
    if "키" in message or "key" in normalized or "인증" in message:
        raise KricAuthError(message)
    if "초과" in message or "limit" in normalized or "quota" in normalized:
        raise KricRateLimitError(message)
    # 실제 KRIC 03 응답만 구분한다. 알 수 없는 코드나 모순된 데이터 본문을 빈 시간표로 바꾸지 않는다.
    # 2026-12-03부터 KRIC는 `body` 키 없이 `resultCnt: 0`만 담은 header로 03을 준다. 옛 `body: null`과
    # 함께 받되, body가 없을 때는 응답이 header뿐이고 header가 0건을 명시한 경우만 데이터 부재로 본다.
    if code == "03" and "response" not in payload and (
        ("body" in payload and payload["body"] is None)
        or (set(payload) == {"header"} and _declares_zero_results(header))
    ):
        raise KricNoDataError("KRIC returned no data (03)")
    raise KricServerError(message)


def _declares_zero_results(header: Mapping[str, Any]) -> bool:
    count = header.get("resultCnt")
    if isinstance(count, bool):
        return False
    if isinstance(count, int):
        return count == 0
    return isinstance(count, str) and count.strip() == "0"
