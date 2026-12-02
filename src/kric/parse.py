"""KRIC JSON envelope와 항목을 공개 모델로 변환한다."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from math import isfinite
from typing import Any, TypeVar

from .exceptions import KricSchemaDriftError, KricServerError
from .models import (
    ServiceDayCode,
    StationFacility,
    StationInfo,
    StationTimetableEntry,
    SubwayRouteStop,
    SubwayTimetableEntry,
)

T = TypeVar("T")


def string_or_none(value: Any) -> str | None:
    """KRIC의 빈 문자열을 None으로 정규화하되 코드의 선행 0은 보존한다."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def float_or_none(value: Any, field_name: str) -> float | None:
    """문서화된 위경도 숫자를 float으로 변환한다."""
    text = string_or_none(value)
    if text is None:
        return None
    try:
        parsed = float(text)
    except ValueError as exc:
        raise KricServerError(f"invalid KRIC numeric field {field_name}: {text!r}") from exc
    if not isfinite(parsed):
        raise KricServerError(f"invalid KRIC numeric field {field_name}: {text!r}")
    return parsed


def integer_or_none(value: Any, field_name: str) -> int | None:
    """노선 구성 순서처럼 문서화된 정수 필드를 변환한다."""
    text = string_or_none(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError as exc:
        raise KricServerError(f"invalid KRIC integer field {field_name}: {text!r}") from exc


def as_raw_mapping(value: Mapping[str, Any]) -> dict[str, str | None]:
    """원시 객체의 값들을 직렬화 가능한 문자열 또는 None으로 보존한다."""
    return {str(key): string_or_none(item) for key, item in value.items()}


def require_fields(raw: Mapping[str, str | None], record_name: str, *fields: str) -> None:
    """공식 출력 계약의 식별 필드가 없으면 저장 가능한 모델을 만들지 않는다."""
    missing = [field for field in fields if raw.get(field) is None]
    if missing:
        raise KricServerError(f"KRIC {record_name} is missing required fields: {', '.join(missing)}")


SourceFields = Mapping[str, tuple[str, ...]]
_MAX_UNEXPECTED_KEYS = 10


def check_schema_drift(
    rows: Sequence[Mapping[str, Any]] | Iterable[str],
    fields: SourceFields,
    *,
    endpoint: str,
    known_keys: Iterable[str] = (),
) -> None:
    """원천 형식 변경을 조용히 None으로 넘기지 않는다.

    `rows`는 응답 행(JSON 객체) 목록 또는 XLSX·CSV 헤더 목록이다. 행이 하나 이상일 때
    `fields`의 어떤 모델 필드도 그 원천 키가 모든 행에서 없으면 `KricSchemaDriftError`를 낸다.
    키가 있고 값이 빈 것은 정상 결측이고, 일부 행에만 없는 것은 희소 필드로 본다.
    """
    present: set[str] = set()
    count = 0
    for row in rows:
        count += 1
        if isinstance(row, Mapping):
            present.update(str(key) for key in row)
        else:
            present.add(str(row))
    if not count:
        return
    missing = {
        name: keys for name, keys in fields.items() if not any(key in present for key in keys)
    }
    if not missing:
        return
    known = set(known_keys).union(*fields.values())
    unexpected = tuple(sorted(present - known))[:_MAX_UNEXPECTED_KEYS]
    raise KricSchemaDriftError(endpoint, missing, unexpected)


def extract_items(payload: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """실제 KRIC body 배열과 기존 item envelope를 검증해 꺼낸다."""
    body = payload.get("body")
    if isinstance(body, list):
        if not all(isinstance(row, Mapping) for row in body):
            raise KricServerError("KRIC response body must contain only objects")
        header = payload.get("header")
        count = header.get("resultCnt") if isinstance(header, Mapping) else None
        if count is not None:
            # bool/소수/음수는 정상 행 수가 아니다. 숫자 문자열은 선행 0도 허용한다.
            if isinstance(count, bool) or not isinstance(count, (int, str)):
                raise KricServerError("KRIC resultCnt must be a non-negative integer")
            text = str(count)
            if not text.isascii() or not text.isdecimal():
                raise KricServerError("KRIC resultCnt must be a non-negative integer")
            if (text.lstrip("0") or "0") != str(len(body)):
                raise KricServerError("KRIC resultCnt does not match response body length")
        return tuple(body)
    candidates: list[Any] = [payload]
    for key in ("response", "body", "items"):
        candidates.extend(
            item[key] for item in tuple(candidates) if isinstance(item, Mapping) and key in item
        )
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        item = candidate.get("item")
        if isinstance(item, Mapping):
            return (item,)
        if isinstance(item, list) and all(isinstance(row, Mapping) for row in item):
            return tuple(item)
    raise KricServerError("KRIC response does not contain an item object or item list")


def service_day_code(value: Any) -> ServiceDayCode | str | None:
    """공식 7/8/9 코드는 enum으로, 새 provider 값은 문자열로 보존한다."""
    code = string_or_none(value)
    if code is None:
        return None
    try:
        return ServiceDayCode(code)
    except ValueError:
        return code


def parse_station_info(row: Mapping[str, Any]) -> StationInfo:
    raw = as_raw_mapping(row)
    require_fields(raw, "stationInfo item", "railOprIsttCd", "lnCd", "stinCd", "stinNm")
    return StationInfo(
        rail_operator_code=raw.get("railOprIsttCd"), line_code=raw.get("lnCd"),
        station_code=raw.get("stinCd"), station_name=raw.get("stinNm"),
        lot_address=raw.get("lonmAdr"), road_address=raw.get("roadNmAdr"),
        latitude=float_or_none(row.get("stinLocLat"), "stinLocLat"),
        longitude=float_or_none(row.get("stinLocLon"), "stinLocLon"),
        map_x=raw.get("mapCordX"), map_y=raw.get("mapCordY"),
        administrative_zone_code=raw.get("strkZone"), english_name=raw.get("stinNmEng"),
        romanized_name=raw.get("stinNmRom"), japanese_name=raw.get("stinNmJpn"),
        simplified_chinese_name=raw.get("stinNmSimpcina"),
        traditional_chinese_name=raw.get("stinNmTradcina"), raw=raw,
    )


def parse_subway_route_stop(row: Mapping[str, Any]) -> SubwayRouteStop:
    raw = as_raw_mapping(row)
    require_fields(raw, "subwayRouteInfo item", "railOprIsttCd", "lnCd", "routCd", "stinCd", "stinConsOrdr")
    return SubwayRouteStop(
        metro_area_code=raw.get("mreaWideCd"), rail_operator_code=raw.get("railOprIsttCd"),
        line_code=raw.get("lnCd"), route_code=raw.get("routCd"), route_name=raw.get("routNm"),
        station_code=raw.get("stinCd"), station_name=raw.get("stinNm"),
        station_sequence=integer_or_none(row.get("stinConsOrdr"), "stinConsOrdr"), raw=raw,
    )


def parse_station_timetable_entry(row: Mapping[str, Any]) -> StationTimetableEntry:
    raw = as_raw_mapping(row)
    require_fields(raw, "stationTimetable item", "railOprIsttCd", "lnCd", "stinCd", "dayCd", "trnNo")
    return StationTimetableEntry(
        rail_operator_code=raw.get("railOprIsttCd"), line_code=raw.get("lnCd"),
        station_code=raw.get("stinCd"), day_code=service_day_code(raw.get("dayCd")),
        day_name=raw.get("dayNm"), arrival_time=raw.get("arvTm"), departure_time=raw.get("dptTm"),
        origin_station_code=raw.get("orgStinCd"), terminal_station_code=raw.get("tmnStinCd"),
        train_number=raw.get("trnNo"), raw=raw,
    )


def parse_subway_timetable_entry(row: Mapping[str, Any]) -> SubwayTimetableEntry:
    raw = as_raw_mapping(row)
    require_fields(raw, "subwayTimetable item", "railOprIsttCd", "lnCd", "stinCd", "dayCd", "trnNo")
    return SubwayTimetableEntry(
        rail_operator_code=raw.get("railOprIsttCd"), line_code=raw.get("lnCd"),
        station_code=raw.get("stinCd"), day_code=service_day_code(raw.get("dayCd")),
        day_name=raw.get("dayNm"), arrival_time=raw.get("arvTm"), departure_time=raw.get("dptTm"),
        train_number=raw.get("trnNo"), raw=raw,
    )


def parse_station_facility(row: Mapping[str, Any]) -> StationFacility:
    raw = as_raw_mapping(row)
    require_fields(raw, "stationCnvFacl item", "railOprIsttCd", "lnCd", "stinCd")
    return StationFacility(
        rail_operator_code=raw.get("railOprIsttCd"), line_code=raw.get("lnCd"),
        station_code=raw.get("stinCd"), values=raw,
    )


# 원천이 매 행에 키를 싣는 선택 필드. 식별 필드는 require_fields가 이미 행마다 검사한다.
# 근거: tests/test_live_envelope.py의 2026-09-27 실제 응답 행.
STATION_INFO_FIELDS: SourceFields = {"latitude": ("stinLocLat",), "longitude": ("stinLocLon",)}
SUBWAY_ROUTE_FIELDS: SourceFields = {"station_name": ("stinNm",)}
STATION_TIMETABLE_FIELDS: SourceFields = {
    "arrival_time": ("arvTm",), "departure_time": ("dptTm",),
    "origin_station_code": ("orgStinCd",), "terminal_station_code": ("tmnStinCd",),
}
SUBWAY_TIMETABLE_FIELDS: SourceFields = {"arrival_time": ("arvTm",), "departure_time": ("dptTm",)}
# 처음 보는 키 보고에서 빼는, 파서가 읽는 나머지 키.
_KNOWN_KEYS = frozenset({
    "railOprIsttCd", "lnCd", "stinCd", "stinNm", "lonmAdr", "roadNmAdr", "mapCordX", "mapCordY",
    "strkZone", "stinNmEng", "stinNmRom", "stinNmJpn", "stinNmSimpcina", "stinNmTradcina",
    "mreaWideCd", "routCd", "routNm", "stinConsOrdr", "dayCd", "dayNm", "trnNo",
})


def parse_many(
    payload: Mapping[str, Any],
    parser: Callable[[Mapping[str, Any]], T],
    *,
    fields: SourceFields | None = None,
    endpoint: str = "KRIC",
) -> tuple[T, ...]:
    """공통 envelope 추출 후 형식 변경을 검사하고 항목별 parser를 적용한다."""
    rows = extract_items(payload)
    if fields:
        check_schema_drift(rows, fields, endpoint=endpoint, known_keys=_KNOWN_KEYS)
    return tuple(parser(row) for row in rows)
