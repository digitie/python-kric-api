"""공공데이터포털 국내·연안 여객선 API를 위한 비동기 client."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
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
        rows = _extract_items_or_empty(payload)
        check_schema_drift(rows, _COASTAL_SCHEDULE_FIELDS, endpoint="KOMSA get-oprt-schd-info-v2",
                           mode=self.schema_drift)
        return tuple(_parse_coastal_schedule(row) for row in rows)

    async def get_port_calls(self, *, name: str, province: str) -> tuple[PortCall, ...]:
        """이름·시도로 기항지를 조회한다. 잘린 응답은 유일한 결과로 오인하지 않는다.

        개발계정 안내 한도는 하루 100회다. 재시도·페이지 자동 순회 없이 한 번만
        요청하며, 소비자는 정기 배치에서 캐시하고 동명 기항지를 구분해야 한다.
        """
        params = _page_params(1, 100)
        params.update({"portclNm": _required_text(name, "name"),
                       "admdstCtpvNm": _required_text(province, "province")})
        payload = await self._get(PORT_CALL_BASE_URL, "get-port-call-info-v2", params, response_type="dataType", strict_status=True)
        rows = _extract_items_or_empty(payload)
        if _total_count(payload) != len(rows):
            raise KricServerError("KOMSA port call response is incomplete")
        check_schema_drift(rows, _PORT_CALL_FIELDS, endpoint="KOMSA get-port-call-info-v2", mode=self.schema_drift)
        return tuple(_parse_port_call(row) for row in rows)

    async def _get(
        self, base_url: str, operation: str, params: Mapping[str, str], *, response_type: str, strict_status: bool = False
    ) -> Mapping[str, Any]:
        request_params = {"serviceKey": self.service_key, response_type: "JSON", **params}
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
        status_code = None
        if strict_status:
            root = payload.get("response", payload)
            header = root.get("header") if isinstance(root, Mapping) else None
            status_code = header.get("resultCode") if isinstance(header, Mapping) else None
            if isinstance(status_code, bool) or not isinstance(status_code, (str, int)) or not str(status_code).strip():
                raise KricServerError("KOMSA port call response has no valid resultCode")
        if _raise_for_error_envelope(payload):
            return {"body": {"items": [], "totalCount": 0}}
        if strict_status and str(status_code).strip() != "200":
            raise KricServerError("KOMSA port call response has no explicit success status")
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
        message = str(header.get("resultMsg") or "data.go.kr maritime API returned an error")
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
