"""KRIC 공개 파일의 역사 편의시설 현황(시설마다 XLSX 하나)을 읽는다.

파일마다 열과 표기가 다르다. 근거: 2026-12-22 내려받은 16개 파일(이름이 모두 `…현황_20251230.xlsx`)의 전체 행.

- 자료 시트 뒤에 코드표와 같은 자료의 복사본 시트가 붙는다. 제목 줄이 맞는 첫 시트만 읽고, 나머지 시트에만 있는 행은 수를 센다
  (`rows_only_in_other_sheets`).
- 제목 줄의 아래(환승주차장은 위)에 영문 코드 줄(`RAIL_OPR_ISTT_CD` …)이 있다. 자료 행으로 세지 않는다.
- 엘리베이터와 에스컬레이터에는 코드 열이 없다. 나머지의 `역 코드`(`PRPR_STIN_CD`, 예: 검암 `0035`)는 Open API의
  역 코드(`STIN_CD`)와 체계가 다르다. 같은 역이라고 추정하지 않도록 `source_station_code`로만 준다.
- 파일에는 시설이 있는 역만 적힌 것으로 보인다. 파일에 없는 역을 "시설 없음"으로 읽지 않는다.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
import re
from types import MappingProxyType
from typing import Any, cast
from zipfile import ZipFile

from openpyxl import load_workbook

from ._drift import SchemaDriftMode, SourceFields, check_schema_drift, validate_schema_drift_mode
from .exceptions import KricInvalidParameterError, KricServerError
from ._xlsx import WORKBOOK_ERRORS, cell_value
from .models import StationAmenity, StationAmenityFile
from .parse import string_or_none

_REQUIRED = {"operator_name": "철도운영기관명", "line_name": "운영노선명", "station_name": "역명"}
_COMMON = {**_REQUIRED, "management_number": "관리번호", "reference_date_source": "데이터기준일자", "note": "참고사항"}
_CODES = {"operator_code": "운영기관코드", "line_code": "노선코드", "source_station_code": "역코드"}
_CODE_ROW_MARK = "RAIL_OPR_ISTT_CD"
#: 제목 줄은 첫 두 줄 안에 있다(환승주차장만 둘째 줄).
_HEADER_SEARCH_ROWS = 3
#: 엑셀 오류 값. `#1번출입구`처럼 `#`으로 시작하는 정상 값과 구분한다.
_EXCEL_ERRORS = frozenset({"#VALUE!", "#REF!", "#N/A", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!"})
#: 시트 사이에서 같은 행인지 볼 때 쓰는 열. 복사본 시트는 관리번호와 상세위치 표기가 달라(ATM, 환승주차장) 역마다의 행 수로 견준다.
_ROW_KEY = tuple(_REQUIRED.values())


@dataclass(frozen=True, slots=True)
class StationAmenityDataset:
    """시설 파일 하나의 포털 번호와 열 이름(공백을 뺀 제목, 같은 제목의 두 번째 열은 `#2`)."""

    dataset_id: int
    code: str
    name: str
    columns: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", MappingProxyType(dict(self.columns)))


def _dataset(dataset_id: int, code: str, name: str, columns: Mapping[str, str], *, coded: bool = True) -> StationAmenityDataset:
    return StationAmenityDataset(dataset_id, code, name, {**_COMMON, **(_CODES if coded else {}), **columns})


_LOCATED = {"ground": "지상지하구분", "floor": "역층", "exit_number": "(근접)출입구번호", "location": "상세위치",
            "operating_hours": "이용시간", "phone_number": "전화번호"}
_CHARGER = {"ground": "지상지하구분", "location": "상세위치", "kind": "커넥터구분", "quantity": "충전설비수", "fee": "이용요금",
            "phone_number": "전화번호"}

#: 포털 dataset 번호 → 시설. 번호와 열 이름은 2026-12-22 파일에서 확인했다.
STATION_AMENITY_DATASETS: Mapping[int, StationAmenityDataset] = MappingProxyType({item.dataset_id: item for item in (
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
)})

#: 표시값 열과 코드 열의 제목이 (공백을 빼면) 같은 파일. 환승주차장의 둘째 `주차면수`는 구분별 면수다.
#: 값은 (제목, 영문 코드, 그 영문 코드가 붙은 열). 두 열의 순서가 바뀌면 코드를 표시값으로 읽게 되므로 영문 코드 줄로 확인한다.
_REPEATED_TITLES: Mapping[int, tuple[str, str, str]] = MappingProxyType({
    919: ("지상지하구분", "GRND_DV_CD", "지상지하구분#2"), 921: ("승강기상태코드", "ELVT_STT_CD", "승강기상태코드#2"),
    939: ("커넥터구분", "CONN_DV_CD", "커넥터구분#2"), 942: ("주차면수", "PRK_SFC_NUM", "주차면수"),
    944: ("커넥터구분", "CONN_DV_CD", "커넥터구분#2"),
})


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
    max_compressed_bytes: int = 10 * 1024 * 1024,
    max_uncompressed_bytes: int = 64 * 1024 * 1024,
    max_rows: int = 100_000,
    max_columns: int = 256,
    schema_drift: SchemaDriftMode = "raise",
) -> StationAmenityFile:
    """시설 파일 하나를 읽는다. 읽던 열이 사라지면 빈 값으로 채우지 않고 `KricSchemaDriftError`를 낸다.

    첫 자료 시트에 역명이 있는 행이 하나도 없거나 통합 문서를 끝까지 읽지 못하면 `KricServerError`다.
    """
    dataset, mode = station_amenity_dataset(dataset_id), validate_schema_drift_mode(schema_drift)
    if not isinstance(content, bytes):
        raise KricInvalidParameterError("content must be bytes")
    for name, limit in (("max_compressed_bytes", max_compressed_bytes), ("max_uncompressed_bytes", max_uncompressed_bytes),
                        ("max_rows", max_rows), ("max_columns", max_columns)):
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            raise KricInvalidParameterError(f"{name} must be a positive integer")
    if len(content) > max_compressed_bytes:
        raise KricServerError("KRIC public-file response exceeds max_compressed_bytes")
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(member.file_size for member in archive.infolist()) > max_uncompressed_bytes:
                raise KricServerError("KRIC public-file workbook exceeds max_uncompressed_bytes")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except WORKBOOK_ERRORS as exc:
        raise KricServerError("KRIC public file is not a readable XLSX workbook") from exc
    title, records, first = None, [], Counter[tuple[str | None, ...]]()
    others: Counter[tuple[str | None, ...]] | None = Counter()
    try:
        for sheet in workbook.worksheets:
            rows = _bounded_rows(sheet, max_rows, max_columns)
            if title is not None:
                # 자료는 이미 읽었다. 뒤 시트를 읽지 못하면 비교만 포기한다.
                try:
                    headers, _ = _find_headers(rows)
                    extra = Counter(map(_row_key, _records(headers, rows))) - first if headers else Counter()
                except KricServerError:
                    others = None
                else:
                    # 같은 행을 담은 복사본 시트가 여럿일 수 있어 더하지 않고 시트마다의 최댓값을 쓴다.
                    others = others if others is None else others | extra
                continue
            headers, code_row = _find_headers(rows)
            if headers is None:
                continue
            body = list(rows)
            _check_columns(dataset, headers, code_row or next((row for row in body[:1] if _CODE_ROW_MARK in row), ()), mode)
            title, records = sheet.title, list(_records(headers, body))
            first = Counter(map(_row_key, records))
    finally:
        workbook.close()
    if title is None:
        raise KricServerError(f"KRIC dataset {dataset_id} workbook has no sheet with the station amenity header")
    return _amenity_file(dataset, title, records, None if others is None else sum(others.values()))


def _check_columns(dataset: StationAmenityDataset, headers: tuple[str, ...], code_row: tuple[str | None, ...],
                   mode: SchemaDriftMode) -> None:
    """읽을 열이 모두 있는지 본다. 제목이 겹친 열은 둘 다 있고 순서도 그대로여야 한다."""
    columns = {name: (column,) for name, column in dataset.columns.items()}
    present = list(headers)
    if repeated := _REPEATED_TITLES.get(dataset.dataset_id):
        title, code, coded = repeated
        columns |= {f"{name}#2": (f"{title}#2",) for name, column in dataset.columns.items() if column == title}
        if any(value == code and header != coded for header, value in zip(headers, code_row) if header in (title, f"{title}#2")):
            present.remove(title)
    check_schema_drift(present, SourceFields(columns), endpoint=f"KRIC dataset {dataset.dataset_id} XLSX", mode=mode)


def _bounded_rows(sheet: Any, max_rows: int, max_columns: int) -> Iterator[tuple[str | None, ...]]:
    try:
        for index, row in enumerate(sheet.iter_rows(), start=1):
            if index > max_rows:
                raise KricServerError("KRIC public-file workbook exceeds max_rows")
            if len(row) > max_columns:
                raise KricServerError("KRIC public-file workbook exceeds max_columns")
            yield tuple(_text(cell_value(cell)) for cell in row)
    except WORKBOOK_ERRORS as exc:
        raise KricServerError(f"KRIC public-file worksheet is not readable: {type(exc).__name__}") from exc


def _text(value: Any) -> str | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat(sep=" ")
    return string_or_none(value)


def _titles(row: tuple[str | None, ...]) -> list[str]:
    return [re.sub(r"\s", "", value or "") for value in row]


def _find_headers(rows: Iterable[tuple[str | None, ...]]) -> tuple[tuple[str, ...] | None, tuple[str | None, ...]]:
    """공백을 뺀 제목 줄과 그 위의 영문 코드 줄(없으면 빈 값). 찾은 뒤의 `rows`는 그 다음 줄부터 이어진다."""
    code_row: tuple[str | None, ...] = ()
    for index, row in enumerate(rows, start=1):
        if _CODE_ROW_MARK in row:
            code_row = row
        titles = _titles(row)
        if set(_REQUIRED.values()) <= set(titles):
            seen: dict[str, int] = {}
            headers = []
            for position, title in enumerate(titles, start=1):
                title = title or f"제목없음{position}"
                seen[title] = seen.get(title, 0) + 1
                headers.append(title if seen[title] == 1 else f"{title}#{seen[title]}")
            return tuple(headers), code_row
        if index == _HEADER_SEARCH_ROWS:
            break
    return None, ()


def _records(headers: tuple[str, ...], rows: Iterable[tuple[str | None, ...]]) -> Iterator[dict[str, str | None]]:
    """자료 행만 준다. 빈 줄, 영문 코드 줄, 중간에 되풀이된 제목 줄은 자료가 아니다."""
    for row in rows:
        if any(row) and _CODE_ROW_MARK not in row and not set(_REQUIRED.values()) <= set(_titles(row)):
            yield dict(zip(headers, row))


def _row_key(record: Mapping[str, str | None]) -> tuple[str | None, ...]:
    return tuple(record.get(column) for column in _ROW_KEY)


def _amenity_file(dataset: StationAmenityDataset, title: str, records: list[dict[str, str | None]],
                  rows_only_in_other_sheets: int | None) -> StationAmenityFile:
    amenities = []
    for raw in records:
        # 엑셀 오류 값은 원문(raw)에만 남긴다.
        values = {name: None if (value := raw.get(column)) in _EXCEL_ERRORS else value for name, column in dataset.columns.items()}
        station_name = values.pop("station_name")
        if station_name is not None:
            amenities.append(StationAmenity(
                dataset_id=dataset.dataset_id, amenity_code=dataset.code, station_name=station_name,
                operator_name=values.pop("operator_name"), line_name=values.pop("line_name"),
                reference_date=parse_reference_date(values["reference_date_source"]), raw=raw,
                **cast(dict[str, Any], values)))
    if not amenities:
        raise KricServerError(f"KRIC dataset {dataset.dataset_id} sheet has no row with a station name")
    return StationAmenityFile(
        dataset_id=dataset.dataset_id, amenity_code=dataset.code, amenity_name=dataset.name, worksheet_title=title,
        rows=tuple(amenities), rows_without_station=len(records) - len(amenities),
        rows_without_operator=sum(row.operator_name is None for row in amenities),
        rows_only_in_other_sheets=rows_only_in_other_sheets)
