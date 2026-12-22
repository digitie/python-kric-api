"""KRIC 공개 파일의 역사 편의시설 현황(시설마다 XLSX 하나)을 읽는다.

파일마다 열과 표기가 다르다. 근거: 2026-12-22 내려받은 16개 파일(이름이 모두 `…현황_20251230.xlsx`)의 전체 행.

- 자료 시트 뒤에 코드표와 같은 자료의 복사본 시트가 붙는다. 제목 줄이 맞는 첫 시트만 읽는다.
- 제목 줄의 아래(환승주차장은 위)에 영문 코드 줄(`RAIL_OPR_ISTT_CD` …)이 있다. 자료 행으로 세지 않는다.
- 엘리베이터와 에스컬레이터에는 코드 열이 없다. 나머지의 `역 코드`(`PRPR_STIN_CD`, 예: 검암 `0035`)는 Open API의
  역 코드(`STIN_CD`)와 체계가 다르다. 같은 역이라고 추정하지 않도록 `source_station_code`로만 준다.
- 파일에는 시설이 있는 역만 적힌 것으로 보인다. 파일에 없는 역을 "시설 없음"으로 읽지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
import re
from typing import Any, cast
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from ._drift import SchemaDriftMode, SourceFields, check_schema_drift, validate_schema_drift_mode
from .exceptions import KricInvalidParameterError, KricServerError
from .models import StationAmenity, StationAmenityFile
from .parse import string_or_none

_REQUIRED = {"operator_name": "철도운영기관명", "line_name": "운영노선명", "station_name": "역명"}
_COMMON = {**_REQUIRED, "management_number": "관리번호", "reference_date_source": "데이터기준일자", "note": "참고사항"}
_CODES = {"operator_code": "운영기관코드", "line_code": "노선코드", "source_station_code": "역코드"}
_CODE_ROW_MARK = "RAIL_OPR_ISTT_CD"
#: 제목 줄은 첫 두 줄 안에 있다(환승주차장만 둘째 줄).
_HEADER_SEARCH_ROWS = 3


@dataclass(frozen=True, slots=True)
class StationAmenityDataset:
    """시설 파일 하나의 포털 번호와 열 이름(공백을 뺀 제목, 같은 제목의 두 번째 열은 `#2`)."""

    dataset_id: int
    code: str
    name: str
    columns: Mapping[str, str]


def _dataset(dataset_id: int, code: str, name: str, columns: Mapping[str, str], *, coded: bool = True) -> StationAmenityDataset:
    return StationAmenityDataset(dataset_id, code, name, {**_COMMON, **(_CODES if coded else {}), **columns})


_LOCATED = {"ground": "지상지하구분", "floor": "역층", "exit_number": "(근접)출입구번호", "location": "상세위치",
            "operating_hours": "이용시간", "phone_number": "전화번호"}
_CHARGER = {"ground": "지상지하구분", "location": "상세위치", "kind": "커넥터구분", "quantity": "충전설비수", "fee": "이용요금",
            "phone_number": "전화번호"}

#: 포털 dataset 번호 → 시설. 번호와 열 이름은 2026-12-22 파일에서 확인했다.
STATION_AMENITY_DATASETS: Mapping[int, StationAmenityDataset] = {item.dataset_id: item for item in (
    _dataset(933, "elevator", "엘리베이터", {
        "exit_number": "(근접)호", "location": "상세위치", "ground": "지상/지하", "floor": "시작(운행역)", "end_ground": "종료(지상/지하)",
        "end_floor": "종료(운행역)", "operation_status": "승강기상태", "capacity": "정원(인원수)",
    }, coded=False),
    _dataset(932, "escalator", "에스컬레이터", {
        "direction": "상하행구분", "exit_number": "근접출입구번호", "ground": "시작(지상/지하)", "floor": "시작(운행역)",
        "location": "시작층(상세위치)", "end_ground": "종료층(지상/지하)", "end_floor": "종료(운행역)", "end_location": "종료층(상세위치)",
        "operation_status": "승강기상태",
    }, coded=False),
    _dataset(943, "wheelchair_lift", "휠체어리프트", {
        "exit_number": "(근접)출입구번호", "ground": "시작층(지상/지하)", "floor": "시작층(운행역층)", "location": "시작층(상세위치)",
        "end_ground": "종료층(지상/지하)", "end_floor": "종료층(운행역층)", "end_location": "종료층(상세위치)", "operation_status": "승강기상태",
    }),
    _dataset(921, "moving_walk", "무빙워크", {
        "exit_number": "(근접)출입구번호", "ground": "지상지하구분", "floor": "역층", "location": "시작(상세위치)",
        "end_location": "종료(상세위치)", "operation_status": "승강기상태코드",
    }),
    _dataset(941, "toilet", "화장실", {
        "ground": "지상/지하구분", "floor": "역층", "exit_number": "(근접)출입구번호", "location": "상세위치", "gate": "게이트내외구분",
        "kind": "화장실구분",
    }),
    _dataset(929, "nursing_room", "수유실", _LOCATED),
    _dataset(939, "wheelchair_charger", "전동휠체어 충전", {**_CHARGER, "floor": "역"}),
    _dataset(944, "phone_charger", "휴대전화 충전", {**_CHARGER, "floor": "역층"}),
    _dataset(917, "customer_center", "고객센터", {**_LOCATED, "floor": "역", "exit_number": "(근접)번호"}),
    _dataset(919, "mobility_helper", "교통약자 도우미", _LOCATED),
    _dataset(935, "lost_and_found", "유실물센터", _LOCATED),
    _dataset(925, "locker", "물품보관함", {
        "ground": "지상/지하구분", "floor": "역", "location": "상세위치", "quantity": "시설수", "fee": "이용요금",
        "phone_number": "전화번호",
    }),
    _dataset(922, "civil_kiosk", "무인민원발급기", {
        "ground": "지상지하구분", "floor": "역층", "location": "상세위치", "quantity": "시설수", "fee": "이용요금",
        "phone_number": "전화번호",
    }),
    _dataset(916, "atm", "ATM", {
        "ground": "지상/지하구분", "floor": "역층", "location": "상세위치", "facility_name": "금융기관명", "operating_hours": "이용가능시간",
        "phone_number": "연락처",
    }),
    _dataset(938, "bicycle_rack", "자전거 보관소", {
        "exit_number": "출입구번호", "quantity": "보관대수", "kind": "설치형태", "location": "상세위치", "phone_number": "전화번호",
    }),
    _dataset(942, "transfer_parking", "환승주차장", {
        "facility_name": "환승주차장명", "exit_number": "호", "quantity": "주차면수", "operating_hours": "운영시간(평일)",
        "fee": "주차요금", "phone_number": "전화번호",
    }),
)}


def station_amenity_dataset(dataset_id: int) -> StationAmenityDataset:
    try:
        return STATION_AMENITY_DATASETS[dataset_id]
    except (KeyError, TypeError) as exc:
        raise KricInvalidParameterError("dataset_id is not a station amenity dataset") from exc


def parse_reference_date(value: str | None) -> date | None:
    """`20251231`, `2026.01.23`, `2022-0624`처럼 여덟 자리로 읽히는 날짜만 받는다.

    `202060125`, `23230509`, `250829`, 엑셀 일련번호 `46045`, `#VALUE!`는 고치지 않고 모름(None)으로 둔다.
    """
    match = re.fullmatch(r"(\d{4})([-./]?)(\d{2})\2?(\d{2})", value or "")
    if match is None or not 2000 <= int(match[1]) <= 2099:
        return None
    try:
        return date(int(match[1]), int(match[3]), int(match[4]))
    except ValueError:
        return None


def parse_station_amenity_xlsx(
    content: bytes,
    *,
    dataset_id: int,
    max_compressed_bytes: int,
    max_uncompressed_bytes: int,
    max_rows: int,
    max_columns: int,
    schema_drift: SchemaDriftMode = "raise",
) -> StationAmenityFile:
    """시설 파일 하나를 읽는다. 읽던 열이 사라지면 빈 값으로 채우지 않고 `KricSchemaDriftError`를 낸다."""
    dataset, mode = station_amenity_dataset(dataset_id), validate_schema_drift_mode(schema_drift)
    if not isinstance(content, bytes):
        raise KricInvalidParameterError("content must be bytes")
    if len(content) > max_compressed_bytes:
        raise KricServerError("KRIC public-file response exceeds max_compressed_bytes")
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(member.file_size for member in archive.infolist()) > max_uncompressed_bytes:
                raise KricServerError("KRIC public-file workbook exceeds max_uncompressed_bytes")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ParseError, ValueError, KeyError) as exc:
        raise KricServerError("KRIC public file is not a readable XLSX workbook") from exc
    try:
        for sheet in workbook.worksheets:
            rows = _bounded_rows(sheet.iter_rows(values_only=True), max_rows, max_columns)
            headers = _find_headers(rows)
            if headers is None:
                continue
            check_schema_drift(
                headers, SourceFields({name: (column,) for name, column in dataset.columns.items()}),
                endpoint=f"KRIC dataset {dataset_id} XLSX", mode=mode)
            return _parse_rows(dataset, sheet.title, headers, rows)
    except ParseError as exc:
        raise KricServerError("KRIC public-file workbook contains invalid worksheet XML") from exc
    finally:
        workbook.close()
    raise KricServerError(f"KRIC dataset {dataset_id} workbook has no sheet with the station amenity header")


def _bounded_rows(rows: Iterable[tuple[Any, ...]], max_rows: int, max_columns: int) -> Iterable[tuple[str | None, ...]]:
    for index, row in enumerate(rows, start=1):
        if index > max_rows:
            raise KricServerError("KRIC public-file workbook exceeds max_rows")
        if len(row) > max_columns:
            raise KricServerError("KRIC public-file workbook exceeds max_columns")
        yield tuple(_text(value) for value in row)


def _text(value: Any) -> str | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat(sep=" ")
    return string_or_none(value)


def _find_headers(rows: Iterable[tuple[str | None, ...]]) -> tuple[str, ...] | None:
    """공백을 뺀 제목 줄. 찾은 뒤의 `rows`는 그 다음 줄부터 이어진다."""
    for index, row in enumerate(rows, start=1):
        titles = [re.sub(r"\s", "", value or "") for value in row]
        if set(_REQUIRED.values()) <= set(titles):
            seen: dict[str, int] = {}
            headers = []
            for position, title in enumerate(titles, start=1):
                title = title or f"제목없음{position}"
                seen[title] = seen.get(title, 0) + 1
                headers.append(title if seen[title] == 1 else f"{title}#{seen[title]}")
            return tuple(headers)
        if index == _HEADER_SEARCH_ROWS:
            break
    return None


def _parse_rows(dataset: StationAmenityDataset, title: str, headers: tuple[str, ...],
                rows: Iterable[tuple[str | None, ...]]) -> StationAmenityFile:
    amenities, without_station = [], 0
    for row in rows:
        if not any(row) or _CODE_ROW_MARK in row:
            continue
        raw = dict(zip(headers, row))
        # `#VALUE!` 같은 엑셀 오류 값은 원문(raw)에만 남긴다.
        values = {name: None if (value := raw.get(column)) is not None and value.startswith("#") else value
                  for name, column in dataset.columns.items()}
        station_name = values.pop("station_name")
        if station_name is None:
            without_station += 1
            continue
        amenities.append(StationAmenity(
            dataset_id=dataset.dataset_id, amenity_code=dataset.code, station_name=station_name,
            operator_name=values.pop("operator_name"), line_name=values.pop("line_name"),
            reference_date=parse_reference_date(values["reference_date_source"]), raw=raw,
            **cast(dict[str, Any], values)))
    return StationAmenityFile(
        dataset_id=dataset.dataset_id, amenity_code=dataset.code, amenity_name=dataset.name, worksheet_title=title,
        rows=tuple(amenities), rows_without_station=without_station)
