"""공공데이터포털 국내·연안 여객선 API를 위한 비동기 client."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
import math
from typing import Any, TypeVar

import httpx

from .exceptions import (
    KricAuthError,
    KricInvalidParameterError,
    KricNetworkError,
    KricRateLimitError,
    KricServerError,
)
from .models import (
    CoastalFerryRoute,
    CoastalFerryStatus,
    CoastalFerrySpec,
    CoastalFerryForecast,
    CoastalFerrySchedule,
    DomesticFerryPort,
    DomesticShipOperation,
    FerryShipType,
    FerryTerminal,
    PortCall,
)
from ._drift import SchemaDriftMode, SourceFields, check_schema_drift, validate_schema_drift_mode
from .parse import as_raw_mapping, require_fields

DOMESTIC_SHIP_BASE_URL = "https://apis.data.go.kr/1613000/DmstcShipNvgInfo"
COASTAL_SCHEDULE_BASE_URL = "https://apis.data.go.kr/B554035/oprt-schd-info-v2"
PORT_CALL_BASE_URL = "https://apis.data.go.kr/B554035/port-call-info-v2"
T = TypeVar("T")
# transport가 쓰는 호출. 실응답 표본이 없어 모두 미검증(경고만)이다.
# GetShipOpratInfoList: 식별·시각은 require_fields가 행마다 검사하고, 운임(charge)만 선택 필드다.
_DOMESTIC_OPERATION_FIELDS = SourceFields(
    {"fare": ("charge",)},
    verified=False,
    known_keys=frozenset({"vihicleNm", "depPlaceNm", "arrPlaceNm", "depPlandTime", "arrPlandTime"}),
)
# get-port-call-info-v2: 좌표·행정구역은 원천이 행마다 생략할 수 있다(test_optional_fields_may_be_absent).
# 응답 전체에서 사라질 때만 경고한다. GetPortList는 typed 필드가 식별 필드뿐이라 검사할 선택 필드가 없다.
_PORT_CALL_FIELDS = SourceFields(
    {
        "latitude": ("lat",), "longitude": ("lot",), "province_code": ("admdst_ctpv_cd",),
        "province_name": ("admdst_ctpv_nm",), "district_name": ("admdst_sgg_nm",),
    },
    verified=False,
    known_keys=frozenset({"portcl_cd", "portcl_nm"}),
)
# 아래 연안 운항 선택 필드는 실응답 표본이 없어 미검증(경고만)이다.
_COASTAL_SCHEDULE_FIELDS = SourceFields(
    {
        "departure_port_name": ("oport_nm",), "destination_port_code": ("dest_cd",),
        "destination_port_name": ("dest_nm",), "operation_status_code": ("nvg_stts_cd",),
        "operation_status_name": ("nvg_stts_nm",),
    },
    verified=False,
    known_keys=frozenset({
        "rlvt_ymd", "sail_tm", "psnshp_cd", "psnshp_nm", "oport_cd", "lcns_seawy_cd", "lcns_seawy_nm",
        "nvg_seawy_cd", "nvg_seawy_nm", "nvg_drc_cd", "nvg_drc_nm", "nvg_se_cd", "nvg_se_nm",
        "cntrl_rsn_cd", "cntrl_rsn_nm", "nnavi_rsn_cd", "nnavi_rsn_nm", "vsl_no", "cnls_etc_rsn",
        "seawy_se_cd", "seawy_se_nm",
    }),
)


class KomsaPagination:
    """동일 조건으로 첫 페이지부터 수집할 때만 공유하는 건수 검증 상태."""

    def __init__(self) -> None:
        self._total: int | None = None
        self._received = 0
        self.complete = False

    def _record(self, page_no: int, limit: int, count: int, total: int | None) -> None:
        if self.complete or (page_no - 1) * limit != self._received:
            raise KricInvalidParameterError("KOMSA 페이지 순서 오류")
        if self._total is not None and total != self._total:
            raise KricServerError("KOMSA totalCount 변경 또는 누락")
        received = self._received + count
        if total is not None and (received > total or (count < limit and received != total)):
            raise KricServerError("KOMSA 누적 행 수와 totalCount 불일치")
        self._total = total
        self._received = received
        self.complete = received == total if total is not None else count < limit


class DataGoKrMaritimeClient:
    """공공데이터포털의 국내선박·연안여객선 API client.

    ``service_key``에는 KRIC 키가 아니라 ``DATA_GO_KR_SERVICE_KEY``를 전달한다.
    단일 페이지 메서드는 요청한 한 페이지만 반환하며 자동 재시도하지 않는다. 기준정보
    동기화처럼 전체 목록이 필요한 소비자는 명시적 page size·max pages를 받는 bounded
    iterator를 사용한다. 실시간 운항 조회는 호출량을 예측하기 어려우므로 단일 페이지를
    기본으로 한다.
    """

    def __init__(
        self,
        service_key: str,
        *,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
        schema_drift: SchemaDriftMode = "raise",
    ) -> None:
        self.schema_drift = validate_schema_drift_mode(schema_drift)
        self.service_key = _required_text(service_key, "service_key")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise KricInvalidParameterError("timeout must be a positive finite number")
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    async def __aenter__(self) -> "DataGoKrMaritimeClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """내부에서 생성한 HTTP client만 닫는다."""
        if self._owns_client:
            await self._client.aclose()

    async def search_ports(
        self, *, name: str | None = None, page_no: int = 1, num_of_rows: int = 100
    ) -> tuple[DomesticFerryPort, ...]:
        """국내선박운항정보의 항구 목록을 이름으로 선택 조회한다."""
        params = _page_params(page_no, num_of_rows)
        if name is not None:
            params["nodeNm"] = _required_text(name, "name")
        payload = await self._get(DOMESTIC_SHIP_BASE_URL, "GetPortList", params, response_type="_type")
        return tuple(_parse_port(row) for row in _extract_items_or_empty(payload))

    async def iter_ports(
        self, *, name: str | None = None, page_size: int = 100, max_pages: int = 20
    ) -> AsyncIterator[DomesticFerryPort]:
        """항구 기준정보를 유한한 호출 예산 안에서 페이지 순회한다."""
        async for item in self._iterate_pages(
            lambda page_no: self._get_ports_page(name=name, page_no=page_no, num_of_rows=page_size),
            page_size=page_size,
            max_pages=max_pages,
            operation="GetPortList",
            identity=lambda item: item.port_id,
        ):
            yield item

    async def get_domestic_ship_operations(
        self, *, departure_port_id: str, departure_date: date | str, page_no: int = 1, num_of_rows: int = 100
    ) -> tuple[DomesticShipOperation, ...]:
        """출항 항구와 계획일 기준의 국내 여객선 운항 계획을 조회한다."""
        params = _page_params(page_no, num_of_rows)
        params.update({
            "depNodeId": _required_text(departure_port_id, "departure_port_id"),
            "depPlandTime": _date_text(departure_date, "departure_date"),
        })
        payload = await self._get(
            DOMESTIC_SHIP_BASE_URL, "GetShipOpratInfoList", params, response_type="_type"
        )
        rows = _extract_items_or_empty(payload)
        check_schema_drift(rows, _DOMESTIC_OPERATION_FIELDS, endpoint="TAGO GetShipOpratInfoList", mode=self.schema_drift)
        return tuple(_parse_domestic_operation(row) for row in rows)

    async def get_ferry_terminals(self, *, page_no: int = 1, num_of_rows: int = 100) -> tuple[FerryTerminal, ...]:
        """국내선박운항정보가 제공하는 여객선 터미널 기준정보를 조회한다."""
        payload = await self._get(
            DOMESTIC_SHIP_BASE_URL, "GetPsnshipTrminlList", _page_params(page_no, num_of_rows), response_type="_type"
        )
        return tuple(_parse_terminal(row) for row in _extract_items_or_empty(payload))

    async def iter_ferry_terminals(self, *, page_size: int = 100, max_pages: int = 20) -> AsyncIterator[FerryTerminal]:
        """여객선 터미널 기준정보를 bounded pagination으로 반환한다."""
        async for item in self._iterate_pages(
            lambda page_no: self._get_terminals_page(page_no=page_no, num_of_rows=page_size),
            page_size=page_size,
            max_pages=max_pages,
            operation="GetPsnshipTrminlList",
            identity=lambda item: item.terminal_id,
        ):
            yield item

    async def get_ferry_ship_types(self, *, page_no: int = 1, num_of_rows: int = 100) -> tuple[FerryShipType, ...]:
        """국내선박운항정보가 제공하는 여객선 종류 기준정보를 조회한다."""
        payload = await self._get(
            DOMESTIC_SHIP_BASE_URL, "GetShipKndList", _page_params(page_no, num_of_rows), response_type="_type"
        )
        return tuple(_parse_ship_type(row) for row in _extract_items_or_empty(payload))

    async def iter_ferry_ship_types(self, *, page_size: int = 100, max_pages: int = 20) -> AsyncIterator[FerryShipType]:
        """여객선 종류 기준정보를 bounded pagination으로 반환한다."""
        async for item in self._iterate_pages(
            lambda page_no: self._get_ship_types_page(page_no=page_no, num_of_rows=page_size),
            page_size=page_size,
            max_pages=max_pages,
            operation="GetShipKndList",
            identity=lambda item: item.ship_type_id,
        ):
            yield item

    async def get_coastal_ferry_schedules(
        self,
        *,
        schedule_date: date | str,
        vessel_name: str,
        page_no: int = 1,
        num_of_rows: int = 100,
        pagination: KomsaPagination | None = None,
    ) -> tuple[CoastalFerrySchedule, ...]:
        """KOMSA 연안여객선의 특정 날짜·여객선 운항 스케줄을 조회한다."""
        params = _page_params(page_no, num_of_rows)
        params.update({
            "rlvtYmd": _date_text(schedule_date, "schedule_date"),
            "psnshpNm": _required_text(vessel_name, "vessel_name"),
        })
        payload = await self._get(
            COASTAL_SCHEDULE_BASE_URL, "get-oprt-schd-info-v2", params, response_type="dataType"
        )
        with _komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            check_schema_drift(rows, _COASTAL_SCHEDULE_FIELDS, endpoint="KOMSA get-oprt-schd-info-v2",
                               mode=self.schema_drift)
            return tuple(_parse_coastal_schedule(row) for row in rows)

    async def get_coastal_ferry_routes(
        self, *, route_name: str | None = None, page_no: int = 1, num_of_rows: int = 100,
        pagination: KomsaPagination | None = None,
    ) -> tuple[CoastalFerryRoute, ...]:
        """운항항로 한 페이지를 조회한다."""
        params = _page_params(page_no, num_of_rows)
        if route_name is not None:
            params["nvgSeawyNm"] = _required_text(route_name, "route_name")
        payload = await self._komsa_payload("oprt-rt-info-v3", params)
        with _komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            return tuple(_parse_route(row) for row in rows)

    async def get_coastal_ferry_statuses(
        self, *, schedule_date: date | str, vessel_name: str | None = None,
        departure_time: str | None = None, page_no: int = 1, num_of_rows: int = 100,
        pagination: KomsaPagination | None = None,
    ) -> tuple[CoastalFerryStatus, ...]:
        """출항일자별 운항상태를 조회한다. 기항지별 행을 합치지 않는다."""
        params = _page_params(page_no, num_of_rows)
        params["rlvtYmd"] = _date_text(schedule_date, "schedule_date")
        if vessel_name is not None:
            params["psnshpNm"] = _required_text(vessel_name, "vessel_name")
        if departure_time is not None:
            clock = _required_text(departure_time, "departure_time")
            if (len(clock) != 4 or not clock.isascii() or not clock.isdigit()
                    or int(clock[:2]) > 23 or int(clock[2:]) > 59):
                raise KricInvalidParameterError("departure_time은 HHMM 형식이어야 합니다")
            params["sailTm"] = clock
        payload = await self._komsa_payload("ferry-route-info-v4", params)
        with _komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            return tuple(_parse_status(row) for row in rows)

    async def get_coastal_ferry_specs(
        self, *, vessel_name: str, page_no: int = 1, num_of_rows: int = 100,
        pagination: KomsaPagination | None = None,
    ) -> tuple[CoastalFerrySpec, ...]:
        """여객선명에 대응하는 제원 목록을 조회한다."""
        params = _page_params(page_no, num_of_rows)
        params["psnshpNm"] = _required_text(vessel_name, "vessel_name")
        payload = await self._komsa_payload("psnshpspec-v3", params)
        with _komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            return tuple(_parse_spec(row) for row in rows)

    async def _komsa_payload(self, service: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        return await self._get(
            f"https://apis.data.go.kr/B554035/{service}", f"get-{service}",
            params, response_type="dataType", strict_status=True,
        )

    async def get_coastal_ferry_forecasts(
        self, *, forecast_date: date | str, detailed: bool = True,
        vessel_name: str | None = None, port_name: str | None = None,
        route_category_code: str | None = None, page_no: int = 1, num_of_rows: int = 100,
        pagination: KomsaPagination | None = None,
    ) -> tuple[CoastalFerryForecast, ...]:
        """내일 운항예보 상세 또는 기본 한 페이지만 요청한다."""
        if not isinstance(detailed, bool):
            raise KricInvalidParameterError("detailed는 bool이어야 합니다")
        params = _page_params(page_no, num_of_rows)
        params["ilja"] = _date_text(forecast_date, "forecast_date")
        if vessel_name is not None:
            params["ygnm"] = _required_text(vessel_name, "vessel_name")
        if port_name is not None:
            params["gicdName"] = _required_text(port_name, "port_name")
        if route_category_code is not None:
            if not detailed or route_category_code not in ("1", "2"):
                raise KricInvalidParameterError("상세 예보만 항로구분 1 또는 2를 지원합니다")
            params["hrgb"] = route_category_code
        service, operation = (
            ("tmr-forecastnew", "get_tmr_forecastnew") if detailed
            else ("tmr-forecast", "get_tmr-forecast")
        )
        payload = await self._get(
            f"https://apis.data.go.kr/B554035/{service}", operation, params, response_type=None,
        )
        with _komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            return tuple(_parse_forecast(row) for row in rows)

    async def get_port_calls(self, *, name: str, province: str) -> tuple[PortCall, ...]:
        """이름·시도로 기항지를 조회한다. 잘린 응답은 유일한 결과로 오인하지 않는다.

        개발계정 안내 한도는 하루 100회다. 재시도·페이지 자동 순회 없이 한 번만
        요청하며, 소비자는 정기 배치에서 캐시하고 동명 기항지를 구분해야 한다.
        """
        return await self._port_calls(100, {"portclNm": _required_text(name, "name"),
                                            "admdstCtpvNm": _required_text(province, "province")})

    async def get_all_port_calls(self) -> tuple[PortCall, ...]:
        """전국 기항지를 한 번에 조회한다(2026-12-23 실측 349곳). 다 오지 않았거나 비었거나 코드가 겹치면 오류다.

        이름·시도로 묻는 `get_port_calls`는 행정구역 이름이 바뀌면(전라남도 → 전남광주통합특별시) 오류 없이 0건을 준다.
        전체를 받아 `port_code`로 찾는 쪽이 안전하고 하루 호출도 1회다.
        """
        items = await self._port_calls(1000, {})
        if not items:
            raise KricServerError("KOMSA port call list is empty")
        if len({item.port_code for item in items}) != len(items):
            raise KricServerError("KOMSA port call list has duplicate codes")
        return items

    async def _port_calls(self, num_of_rows: int, filters: Mapping[str, str]) -> tuple[PortCall, ...]:
        params = {**_page_params(1, num_of_rows), **filters}
        payload = await self._get(PORT_CALL_BASE_URL, "get-port-call-info-v2", params, response_type="dataType", strict_status=True)
        rows = _extract_items_or_empty(payload)
        if _total_count(payload) != len(rows):
            raise KricServerError("KOMSA port call response is incomplete")
        check_schema_drift(rows, _PORT_CALL_FIELDS, endpoint="KOMSA get-port-call-info-v2", mode=self.schema_drift)
        return tuple(_parse_port_call(row) for row in rows)

    async def _get(
        self, base_url: str, operation: str, params: Mapping[str, str], *, response_type: str | None, strict_status: bool = False
    ) -> Mapping[str, Any]:
        request_params = {"serviceKey": self.service_key, **params}
        if response_type is not None:
            request_params[response_type] = "JSON"
        try:
            async with self._client.stream(
                "GET", f"{base_url}/{operation}", params=request_params, follow_redirects=False
            ) as response:
                if response.status_code in (401, 403):
                    raise KricAuthError(f"data.go.kr maritime request denied: HTTP {response.status_code}")
                if response.status_code == 429:
                    raise KricRateLimitError("data.go.kr maritime request rate limited: HTTP 429")
                if 300 <= response.status_code < 400:
                    raise KricServerError(f"data.go.kr maritime redirect denied: HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise KricServerError(f"data.go.kr maritime request failed: HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 10 * 1024 * 1024:
                        raise KricServerError("data.go.kr maritime response exceeds maximum allowed size")
        except httpx.HTTPError:
            raise KricNetworkError("data.go.kr maritime request failed") from None
        try:
            import json
            payload = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise KricServerError("data.go.kr maritime response is not JSON") from exc
        if not isinstance(payload, Mapping):
            raise KricServerError("data.go.kr maritime JSON response must be an object")
        if response_type is None:
            return _forecast_payload(payload, params["pageNo"])
        root = payload.get("response", payload)
        status_code = None
        if strict_status:
            header = root.get("header") if isinstance(root, Mapping) else None
            status_code = header.get("resultCode") if isinstance(header, Mapping) else None
            if isinstance(status_code, bool) or not isinstance(status_code, (str, int)) or not str(status_code).strip():
                raise KricServerError("KOMSA response has no valid resultCode")
        empty = _raise_for_error_envelope(payload)
        if response_type == "dataType":
            if not isinstance(root, Mapping):
                raise KricServerError("KOMSA 응답 형식 오류")
            _check_page_no(root.get("body"), params["pageNo"])
            if empty:
                _check_empty_response(root.get("body"))
        if empty:
            return {"body": {"items": [], "totalCount": 0}}
        if strict_status and str(status_code).strip() != "200":
            raise KricServerError("KOMSA response has no explicit success status")
        return payload

    async def _get_ports_page(
        self, *, name: str | None, page_no: int, num_of_rows: int
    ) -> tuple[tuple[DomesticFerryPort, ...], int | None]:
        params = _page_params(page_no, num_of_rows)
        if name is not None:
            params["nodeNm"] = _required_text(name, "name")
        payload = await self._get(DOMESTIC_SHIP_BASE_URL, "GetPortList", params, response_type="_type")
        return (
            tuple(_parse_port(row) for row in _extract_items_or_empty(payload, allow_empty_with_total=True)),
            _total_count(payload),
        )

    async def _get_terminals_page(self, *, page_no: int, num_of_rows: int) -> tuple[tuple[FerryTerminal, ...], int | None]:
        payload = await self._get(
            DOMESTIC_SHIP_BASE_URL, "GetPsnshipTrminlList", _page_params(page_no, num_of_rows), response_type="_type"
        )
        return (
            tuple(_parse_terminal(row) for row in _extract_items_or_empty(payload, allow_empty_with_total=True)),
            _total_count(payload, allow_unpaged=True),
        )

    async def _get_ship_types_page(self, *, page_no: int, num_of_rows: int) -> tuple[tuple[FerryShipType, ...], int | None]:
        payload = await self._get(
            DOMESTIC_SHIP_BASE_URL, "GetShipKndList", _page_params(page_no, num_of_rows), response_type="_type"
        )
        return (
            tuple(_parse_ship_type(row) for row in _extract_items_or_empty(payload, allow_empty_with_total=True)),
            _total_count(payload, allow_unpaged=True),
        )

    async def _iterate_pages(
        self,
        fetch_page: Callable[[int], Awaitable[tuple[tuple[T, ...], int | None]]],
        *,
        page_size: int,
        max_pages: int,
        operation: str,
        identity: Callable[[T], str | None],
    ) -> AsyncIterator[T]:
        _page_params(1, page_size)
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise KricInvalidParameterError("max_pages must be a positive integer")
        expected_total: int | None = None
        yielded = 0
        seen_identities: set[str] = set()
        for page_no in range(1, max_pages + 1):
            rows, total_count = await fetch_page(page_no)
            # TAGO의 일부 기준정보 operation은 정상 `00` 응답인데도 `totalCount`와
            # pagination을 제공하지 않고 전량을 한 번에 돌려준다. 이 경우 다음 page를
            # 추측 호출하지 않는다. 응답의 고유 식별자 검증은 그대로 적용한다.
            if total_count is None:
                if page_no != 1:
                    raise KricServerError(f"data.go.kr maritime {operation} omitted totalCount after pagination began")
                for row in rows:
                    row_identity = identity(row)
                    if not row_identity:
                        raise KricServerError(f"data.go.kr maritime {operation} reference row has no identity")
                    if row_identity in seen_identities:
                        raise KricServerError(f"data.go.kr maritime {operation} returned a duplicate reference identity")
                    seen_identities.add(row_identity)
                    yield row
                return
            if expected_total is None:
                expected_total = total_count
            elif total_count != expected_total:
                raise KricServerError(f"data.go.kr maritime {operation} totalCount changed during pagination")
            if yielded + len(rows) > total_count:
                raise KricServerError(f"data.go.kr maritime {operation} returned more rows than totalCount")
            for row in rows:
                row_identity = identity(row)
                if not row_identity:
                    raise KricServerError(f"data.go.kr maritime {operation} reference row has no identity")
                if row_identity in seen_identities:
                    raise KricServerError(f"data.go.kr maritime {operation} returned a duplicate reference identity")
                seen_identities.add(row_identity)
                yield row
            yielded += len(rows)
            if yielded == total_count:
                return
            if not rows:
                raise KricServerError(f"data.go.kr maritime {operation} returned an empty page before totalCount")
        raise KricServerError(f"data.go.kr maritime {operation} exceeded max_pages={max_pages}")


def _required_text(value: str, name: str) -> str:
    if not isinstance(value, str):
        raise KricInvalidParameterError(f"{name} must be a non-blank string")
    text = value.strip()
    if not text:
        raise KricInvalidParameterError(f"{name} must not be blank")
    return text


def _date_text(value: date | str, name: str) -> str:
    if isinstance(value, datetime):
        raise KricInvalidParameterError(f"{name} must be a date or YYYYMMDD string")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = _required_text(value, name)
    try:
        parsed = datetime.strptime(text, "%Y%m%d")
    except ValueError as exc:
        raise KricInvalidParameterError(f"{name} must be a valid YYYYMMDD date") from exc
    if parsed.strftime("%Y%m%d") != text:
        raise KricInvalidParameterError(f"{name} must be a valid YYYYMMDD date")
    return text


def _page_params(page_no: int, num_of_rows: int) -> dict[str, str]:
    if isinstance(page_no, bool) or not isinstance(page_no, int) or page_no < 1:
        raise KricInvalidParameterError("page_no must be a positive integer")
    if isinstance(num_of_rows, bool) or not isinstance(num_of_rows, int) or num_of_rows < 1:
        raise KricInvalidParameterError("num_of_rows must be a positive integer")
    return {"pageNo": str(page_no), "numOfRows": str(num_of_rows)}


def _raise_for_error_envelope(payload: Mapping[str, Any]) -> bool:
    candidates: tuple[Any, ...] = (payload, payload.get("response"))
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        header = candidate.get("header")
        if not isinstance(header, Mapping):
            continue
        code = str(header.get("resultCode") or "").strip()
        if not code or code in {"00", "0", "200", "NORMAL_SERVICE"}:
            return False
        if code == "153":
            return True
        # 원문 메시지에는 인증 URL이 포함될 수 있으므로 예외에 싣지 않는다.
        message = "data.go.kr maritime API returned an error"
        if code in {"20", "30", "31"}:
            raise KricAuthError(message)
        if code in {"22", "23", "117"}:
            raise KricRateLimitError(message)
        if code in {"10", "130", "131", "132", "157", "158"}:
            raise KricInvalidParameterError(message)
        raise KricServerError(message)
    return False


def _extract_items_or_empty(
    payload: Mapping[str, Any], *, allow_empty_with_total: bool = False
) -> tuple[Mapping[str, Any], ...]:
    root = payload.get("response")
    envelope = root if isinstance(root, Mapping) else payload
    body = envelope.get("body") if isinstance(envelope, Mapping) else None
    if not isinstance(body, Mapping):
        raise KricServerError("data.go.kr maritime response does not contain a body object")
    items = body.get("items")
    if items in (None, "", []):
        return _empty_or_invalid(body, allow_empty_with_total=allow_empty_with_total)
    if not isinstance(items, Mapping):
        raise KricServerError("data.go.kr maritime response items must be an object")
    item = items.get("item")
    if item in (None, "", []):
        return _empty_or_invalid(body, allow_empty_with_total=allow_empty_with_total)
    if isinstance(item, Mapping):
        return (item,)
    if isinstance(item, list) and all(isinstance(row, Mapping) for row in item):
        return tuple(item)
    raise KricServerError("data.go.kr maritime response item must be an object or list")


def _empty_or_invalid(body: Mapping[str, Any], *, allow_empty_with_total: bool = False) -> tuple[Mapping[str, Any], ...]:
    total = body.get("totalCount")
    if total is None:
        raise KricServerError("data.go.kr maritime empty response must contain totalCount")
    try:
        count = int(str(total))
    except ValueError as exc:
        raise KricServerError("data.go.kr maritime response totalCount must be an integer") from exc
    if count < 0:
        raise KricServerError("data.go.kr maritime response totalCount must not be negative")
    if count > 0 and not allow_empty_with_total:
        raise KricServerError("data.go.kr maritime response has a positive count without items")
    return ()


def _total_count(payload: Mapping[str, Any], *, allow_unpaged: bool = False) -> int | None:
    root = payload.get("response")
    envelope = root if isinstance(root, Mapping) else payload
    body = envelope.get("body") if isinstance(envelope, Mapping) else None
    if not isinstance(body, Mapping):
        raise KricServerError("data.go.kr maritime response does not contain a body object")
    value = body.get("totalCount")
    if value is None:
        # 실제 터미널/선박종류 응답만 비페이지 목록이다. 항구 목록이나 페이지 정보가
        # 있는 응답의 count 누락을 전량 성공으로 추정하지 않는다. 명시적 null도 오류다.
        header = envelope.get("header")
        if (
            allow_unpaged
            and "totalCount" not in body
            and "pageNo" not in body
            and "numOfRows" not in body
            and isinstance(header, Mapping)
            and str(header.get("resultCode")) in {"00", "0", "200", "NORMAL_SERVICE"}
        ):
            return None
        raise KricServerError("data.go.kr maritime response does not contain totalCount")
    try:
        total = int(str(value))
    except (TypeError, ValueError) as exc:
        raise KricServerError("data.go.kr maritime totalCount must be a non-negative integer") from exc
    if total < 0:
        raise KricServerError("data.go.kr maritime totalCount must be a non-negative integer")
    return total


def _parse_port(row: Mapping[str, Any]) -> DomesticFerryPort:
    raw = as_raw_mapping(row)
    require_fields(raw, "GetPortList item", "nodeId", "nodeNm")
    return DomesticFerryPort(port_id=raw.get("nodeId"), port_name=raw.get("nodeNm"), raw=raw)


def _parse_port_call(row: Mapping[str, Any]) -> PortCall:
    for name in ("portcl_cd", "portcl_nm", "admdst_ctpv_cd", "admdst_ctpv_nm", "admdst_sgg_nm"):
        if row.get(name) is not None and not isinstance(row[name], str):
            raise KricServerError(f"KOMSA port call {name} must be text")
    raw = as_raw_mapping(row)
    require_fields(raw, "get-port-call-info-v2 item", "portcl_cd", "portcl_nm")
    latitude = longitude = None
    try:
        lat, lon = float(raw.get("lat") or ""), float(raw.get("lot") or "")
        if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            latitude, longitude = lat, lon
    except ValueError:
        pass
    return PortCall(port_code=raw["portcl_cd"] or "", port_name=raw["portcl_nm"] or "",
                    province_code=raw.get("admdst_ctpv_cd"), province_name=raw.get("admdst_ctpv_nm"),
                    district_name=raw.get("admdst_sgg_nm"), latitude=latitude, longitude=longitude, raw=raw)


def _parse_terminal(row: Mapping[str, Any]) -> FerryTerminal:
    raw = as_raw_mapping(row)
    require_fields(raw, "GetPsnshipTrminlList item", "terminalId", "terminalNm")
    return FerryTerminal(
        terminal_id=raw.get("terminalId"), terminal_name=raw.get("terminalNm"),
        address=raw.get("address"), telephone=raw.get("tel"), raw=raw,
    )


def _parse_ship_type(row: Mapping[str, Any]) -> FerryShipType:
    raw = as_raw_mapping(row)
    require_fields(raw, "GetShipKndList item", "shipKndId", "shipKndNm")
    return FerryShipType(ship_type_id=raw.get("shipKndId"), ship_type_name=raw.get("shipKndNm"), raw=raw)


def _parse_domestic_operation(row: Mapping[str, Any]) -> DomesticShipOperation:
    raw = as_raw_mapping(row)
    require_fields(raw, "GetShipOpratInfoList item", "vihicleNm", "depPlaceNm", "arrPlaceNm", "depPlandTime", "arrPlandTime")
    return DomesticShipOperation(
        vessel_name=raw.get("vihicleNm"), departure_port_name=raw.get("depPlaceNm"),
        arrival_port_name=raw.get("arrPlaceNm"), departure_planned_time=raw.get("depPlandTime"),
        arrival_planned_time=raw.get("arrPlandTime"), fare=raw.get("charge"), raw=raw,
    )


def _parse_coastal_schedule(row: Mapping[str, Any]) -> CoastalFerrySchedule:
    raw = as_raw_mapping(row)
    require_fields(raw, "get-oprt-schd-info-v2 item", "rlvt_ymd", "sail_tm", "psnshp_cd", "psnshp_nm", "oport_cd")
    return CoastalFerrySchedule(
        schedule_date=raw.get("rlvt_ymd"), departure_time=raw.get("sail_tm"),
        vessel_code=raw.get("psnshp_cd"), vessel_name=raw.get("psnshp_nm"),
        departure_port_code=raw.get("oport_cd"), departure_port_name=raw.get("oport_nm"),
        destination_port_code=raw.get("dest_cd"), destination_port_name=raw.get("dest_nm"),
        licensed_route_code=raw.get("lcns_seawy_cd"), licensed_route_name=raw.get("lcns_seawy_nm"),
        operating_route_code=raw.get("nvg_seawy_cd"), operating_route_name=raw.get("nvg_seawy_nm"),
        direction_code=raw.get("nvg_drc_cd"), direction_name=raw.get("nvg_drc_nm"),
        operation_type_code=raw.get("nvg_se_cd"), operation_type_name=raw.get("nvg_se_nm"),
        operation_status_code=raw.get("nvg_stts_cd"), operation_status_name=raw.get("nvg_stts_nm"),
        control_reason_code=raw.get("cntrl_rsn_cd"), control_reason_name=raw.get("cntrl_rsn_nm"),
        non_operation_reason_code=raw.get("nnavi_rsn_cd"), non_operation_reason_name=raw.get("nnavi_rsn_nm"),
        vessel_number=raw.get("vsl_no"), cancellation_other_reason=raw.get("cnls_etc_rsn"),
        route_category_code=raw.get("seawy_se_cd"), route_category_name=raw.get("seawy_se_nm"), raw=raw,
    )


def _check_empty_response(body: Any) -> None:
    """명시적 자료 없음과 모순되는 건수·행을 빈 페이지로 버리지 않는다."""
    if body is None:
        return
    if not isinstance(body, Mapping):
        raise KricServerError("KOMSA 빈 응답 형식 오류")
    total = body.get("totalCount", 0)
    if (type(total) is not int or total != 0) and total != "0":
        raise KricServerError("KOMSA 빈 응답 건수 불일치")
    items = body.get("items")
    if isinstance(items, Mapping):
        if set(items) - {"item"}:
            raise KricServerError("KOMSA 빈 응답 목록 형식 오류")
        items = items.get("item")
    if any(value not in (None, [], "") for value in (items, body.get("item"), body.get("dataList"))):
        raise KricServerError("KOMSA 빈 응답 자료 불일치")


def _check_page_no(body: Any, requested: str) -> None:
    if not isinstance(body, Mapping) or "pageNo" not in body:
        return
    echo = body["pageNo"]
    if type(echo) is int:
        echo = str(echo)
    if not isinstance(echo, str) or echo.lstrip("0") != requested:
        raise KricServerError("KOMSA 응답 pageNo 불일치")


def _forecast_payload(payload: Mapping[str, Any], page_no: str) -> Mapping[str, Any]:
    """예보 전용 코드와 dataList를 공통 목록 형식으로 바꾼다."""
    root = payload.get("response", payload)
    header = root.get("header") if isinstance(root, Mapping) else None
    if not isinstance(header, Mapping):
        raise KricServerError("KOMSA 예보 응답 헤더 없음")
    code = str(header.get("resultCode")).strip()
    if code in ("22", "23", "117"):
        raise KricRateLimitError("KOMSA 예보 호출 한도 초과")
    if code == "SC001":
        _check_page_no(root.get("body"), page_no)
        _check_empty_response(root.get("body"))
        return {"body": {"totalCount": 0}}
    if code in ("20", "30", "31", "FA001"):
        raise KricAuthError("KOMSA 예보 인증 실패")
    if code in ("FA002", "FA003"):
        raise KricInvalidParameterError("KOMSA 예보 요청 인자 오류")
    if code not in ("200", "SC000"):
        raise KricServerError("KOMSA 예보 응답 코드 오류")
    body = root.get("body")
    if not isinstance(body, Mapping) or "dataList" not in body:
        raise KricServerError("KOMSA 예보 dataList 누락")
    _check_page_no(body, page_no)
    return {"body": {"items": {"item": body["dataList"]},
                     **({"totalCount": body["totalCount"]} if "totalCount" in body else {})}}


@contextmanager
def _komsa_page(
    payload: Mapping[str, Any], limit: int, page_no: int, pagination: KomsaPagination | None,
) -> Iterator[tuple[Mapping[str, Any], ...]]:
    """스키마 검사와 모든 행의 모델 변환이 성공한 뒤에만 페이지를 기록한다."""
    rows = _extract_items_or_empty(payload)
    root = payload.get("response")
    body = (root if isinstance(root, Mapping) else payload)["body"]
    if len(rows) > limit:
        raise KricServerError("KOMSA 요청 행 수 초과")
    total = None
    if "totalCount" in body:
        total = body["totalCount"]
        if isinstance(total, str) and total.isascii() and total.isdecimal():
            try:
                total = int(total)
            except ValueError:
                raise KricServerError("KOMSA 전체 건수 범위 오류") from None
        if type(total) is not int or total < 0:
            raise KricServerError("KOMSA 전체 건수 오류")
        expected = min(limit, max(0, total - (page_no - 1) * limit))
        if len(rows) != expected:
            raise KricServerError("KOMSA 페이지 행 수가 전체 건수와 일치하지 않습니다")
    yield rows
    if pagination is not None:
        pagination._record(page_no, limit, len(rows), total)


def _komsa_row(row: Mapping[str, Any], *required: str, codes: tuple[str, ...] = ()) -> dict[str, str | None]:
    for key, value in row.items():
        if isinstance(value, (dict, list, bool)) or (
            (key in required or key in codes or key.endswith("_cd")) and value is not None and not isinstance(value, str)
        ):
            raise KricServerError("KOMSA 응답 식별자 또는 필드 형식 오류")
    raw = as_raw_mapping(row)
    require_fields(raw, "KOMSA", *required)
    return raw


def _parse_route(row: Mapping[str, Any]) -> CoastalFerryRoute:
    raw = _komsa_row(row, "lcns_seawy_cd", "nvg_seawy_cd", "nvg_seawy_nm")
    return CoastalFerryRoute(
        licensed_route_code=raw.get("lcns_seawy_cd"),
        operating_route_code=raw.get("nvg_seawy_cd"),
        operating_route_name=raw.get("nvg_seawy_nm"),
        route_category_code=raw.get("seawy_se_cd"),
        route_category_name=raw.get("seawy_se_nm"),
        forward_minutes=raw.get("fwd_nvg_req_hr"),
        reverse_minutes=raw.get("rev_nvg_req_hr"),
        forward_distance_km=raw.get("fwd_nvg_dist"),
        reverse_distance_km=raw.get("rev_nvg_dist"),
        raw=raw,
    )


def _parse_status(row: Mapping[str, Any]) -> CoastalFerryStatus:
    raw = _komsa_row(
        row, "rlvt_ymd", "sail_tm", "psnshp_cd", "psnshp_nm", "nvg_stts_cd",
        "lcns_seawy_cd", "nvg_seawy_cd",
    )
    return CoastalFerryStatus(
        schedule_date=raw.get("rlvt_ymd"),
        departure_time=raw.get("sail_tm"),
        vessel_code=raw.get("psnshp_cd"),
        vessel_name=raw.get("psnshp_nm"),
        licensed_route_code=raw.get("lcns_seawy_cd"),
        licensed_route_name=raw.get("lcns_seawy_nm"),
        operating_route_code=raw.get("nvg_seawy_cd"),
        operating_route_name=raw.get("nvg_seawy_nm"),
        direction_code=raw.get("nvg_drc_cd"),
        direction_name=raw.get("nvg_drc_nm"),
        operation_status_code=raw.get("nvg_stts_cd"),
        operation_status_name=raw.get("nvg_stts_nm"),
        status_changed_at=raw.get("nvg_stts_chg_dt"),
        port_code=raw.get("portcl_cd"),
        port_name=raw.get("portcl_nm"),
        embarked_count=raw.get("emkt_nope"),
        disembarked_count=raw.get("lvsp_nope"),
        vessel_number=raw.get("vsl_no"),
        raw=raw,
    )


def _parse_spec(row: Mapping[str, Any]) -> CoastalFerrySpec:
    raw = _komsa_row(row, "psnshp_cd", "psnshp_nm")
    return CoastalFerrySpec(
        vessel_code=raw.get("psnshp_cd"),
        vessel_name=raw.get("psnshp_nm"),
        vessel_number=raw.get("vsl_no"),
        operator_name=raw.get("shpcpn_nm"),
        gross_tonnage=raw.get("gt"),
        length=raw.get("vsl_len"),
        width=raw.get("vsl_width"),
        depth=raw.get("vsl_dpth"),
        passenger_capacity=raw.get("pasngr_pscp_cnt"),
        vessel_type_code=raw.get("kdship_cd"),
        vessel_type_name=raw.get("kdship_nm"),
        speed=raw.get("voyge_spd"),
        raw=raw,
    )


def _parse_forecast(row: Mapping[str, Any]) -> CoastalFerryForecast:
    raw = _komsa_row(
        row, "ilja", "chtm", "ygcd", "ygnm",
        codes=("jbcd", "mhcd", "uhcd", "chjc", "uhgb", "tjsu", "busu", "wdsu", "uhbh", "hrgb"),
    )
    return CoastalFerryForecast(
        forecast_date=raw.get("ilja"),
        departure_time=raw.get("chtm"),
        vessel_code=raw.get("ygcd"),
        vessel_name=raw.get("ygnm"),
        branch_code=raw.get("jbcd"),
        branch_name=raw.get("jbnm"),
        licensed_route_code=raw.get("mhcd"),
        licensed_route_name=raw.get("mhcdnm"),
        operating_route_code=raw.get("uhcd"),
        operating_route_name=raw.get("uhcdnm"),
        departure_port_code=raw.get("chjc"),
        departure_port_name=raw.get("chjcnm"),
        operation_type_code=raw.get("uhgb"),
        operation_type_name=raw.get("uhgbnm"),
        control_reason_code=raw.get("tjsu"),
        control_reason_name=raw.get("tjsunm"),
        non_operation_reason_code=raw.get("busu"),
        non_operation_reason_name=raw.get("busunm"),
        delay_reason_code=raw.get("wdsu"),
        delay_reason_name=raw.get("wdsunm"),
        operation_flag=raw.get("uhyn"),
        delay_flag=raw.get("wdyn"),
        review_flag=raw.get("examyn"),
        cancellation_flag=raw.get("cancelyn"),
        non_operation_flag=raw.get("outyn"),
        port_name=raw.get("gicdName"),
        remarks=raw.get("bigo"),
        direction_code=raw.get("uhbh"),
        route_category_code=raw.get("hrgb"),
        raw=raw,
    )
