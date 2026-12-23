"""역사 편의시설 파일. 통합 문서는 2026-12-22 실제 파일의 제목 줄과 표기를 옮겨 만든다."""

from datetime import date, datetime
from io import BytesIO
import json
from pathlib import Path
import time
from zipfile import ZipFile

import httpx
import pytest
import respx
from openpyxl import Workbook

from kric import (
    STATION_AMENITY_DATASETS, KricFileClient, StationAmenity, KricInvalidParameterError, KricSchemaDriftError, KricServerError,
    parse_dataset_info_html, parse_reference_date, parse_station_amenity_xlsx, parse_xlsx_table,
)
from kric.exceptions import KricSchemaDriftWarning

LIMITS = {"max_compressed_bytes": 10**7, "max_uncompressed_bytes": 10**8, "max_rows": 1000, "max_columns": 64}
TOILET = ["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "지상/지하 구분", "지상/지하 구분 코드",
          "역층", "게이트 내외 구분", "게이트 내외 구분 코드", "(근접) 출입구번호", "상세위치", "화장실 구분", "데이터 기준일자", "참고사항"]
CODE_ROW = [None, "RAIL_OPR_ISTT_CD", None, "LN_CD", None, "PRPR_STIN_CD", "MG_NO"]
GEOMAM = ["공항철도", "AR", "공항철도선", "A1", "검암역", "0035", 2, "지상", "1", "1", "내부", "1", 1, "지상1층 대합실",
          "일반(남) : 유 / 일반(여) : 유", 20251231, None]
PARKING = ["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "환승주차장명", "호", "주차면수", "주차면수", None,
           "운영시간(평일)", "운영시간(휴일)", "주차요금", "주차요금(월정액권)", "주차요금(기타)", "운영기관명", "전화번호", "데이터 기준일자", "참고사항"]


#: 2026-12-22 실제 파일 16개의 제목 줄·영문 코드 줄과, 각 값을 읽어야 하는 열(제목이 겹치면 `[열 번호]`).
HEADERS = json.loads((Path(__file__).parent / "fixtures/station_amenity_headers.json").read_text(encoding="utf-8"))


def workbook(*sheets):
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def parse(dataset_id, content, **options):
    return parse_station_amenity_xlsx(content, dataset_id=dataset_id, **{**LIMITS, **options})


def test_code_row_copies_and_code_sheets_are_not_counted():
    content = workbook(("화장실", [TOILET, CODE_ROW, GEOMAM, [None] * 17]), ("역코드", [["공항철도공항철도선검암", "0035"]]),
                       ("5.", [TOILET, CODE_ROW, GEOMAM]))
    parsed = parse(941, content)
    assert (parsed.amenity_code, parsed.amenity_name, parsed.worksheet_title) == ("toilet", "화장실", "화장실")
    [row] = parsed.rows
    assert (row.operator_name, row.operator_code, row.line_name, row.line_code, row.station_name) == (
        "공항철도", "AR", "공항철도선", "A1", "검암역")
    assert (row.source_station_code, row.management_number, row.exit_number, row.gate) == ("0035", "2", "1", "내부")
    assert (row.kind, row.location, row.reference_date) == ("일반(남) : 유 / 일반(여) : 유", "지상1층 대합실", date(2025, 12, 31))
    assert row.raw["역코드"] == "0035" and parsed.rows_without_station == 0


def test_header_may_follow_the_code_row_and_repeat_titles():
    values = ["공항철도", "AR", "공항철도선", "A1", "검암역", "0035", 2, "검암역 주차장", 1, 195, "일반(189)/장애인(6)", None,
              "00:00~23:59", "00:00~23:59", 400, 90000, 400, "하이파킹", "1688-1054", "#VALUE!", None]
    [row] = parse(942, workbook(("환승주차장", [CODE_ROW, PARKING, values]))).rows
    assert (row.facility_name, row.quantity, row.fee) == ("검암역 주차장", "195", "400")
    assert row.raw["주차면수#2"] == "일반(189)/장애인(6)"
    # 엑셀 오류 값은 원문에만 남긴다.
    assert (row.reference_date, row.reference_date_source, row.raw["데이터기준일자"]) == (None, None, "#VALUE!")


def test_files_without_code_columns_are_read_by_name():
    columns = ["철도운영기관명", "운영노선명", "역명", "관리번호", "(근접)호", "상세위치", "지상/지하", "시작(운행역)", "종료(지상/지하)",
               "종료(운행역)", "정원(인원수)", "정원(중량)", "승강기 상태", "승강기 일련번호", "데이터 기준일자", "참고사항", None]
    content = workbook(("3.엘리베이터", [columns, ["공항철도", "공항철도선", "서울역", 1, 15, "(2F) 대합실", "지하", 3, "지상", 2, 24, 1600,
                                               "운행", "0102-326", 20251231]]))
    [row] = parse(933, content).rows
    assert (row.station_name, row.operator_code, row.source_station_code) == ("서울역", None, None)
    assert (row.ground, row.floor, row.end_ground, row.end_floor, row.capacity, row.operation_status) == (
        "지하", "3", "지상", "2", "24", "운행")


def test_a_renamed_column_is_an_error_not_an_empty_value():
    content = workbook(("화장실", [["위치" if title == "상세위치" else title for title in TOILET], CODE_ROW, GEOMAM]))
    with pytest.raises(KricSchemaDriftError, match="location"):
        parse(941, content)


def test_a_workbook_without_the_header_is_an_error():
    with pytest.raises(KricServerError, match="no sheet"):
        parse(941, workbook(("안내", [["점검 중"]])))
    with pytest.raises(KricServerError, match="readable"):
        parse(941, b"<html></html>")


def test_limits_and_unknown_dataset_are_rejected():
    content = workbook(("화장실", [TOILET, CODE_ROW, GEOMAM]))
    for option in ({"max_rows": 2}, {"max_columns": 5}, {"max_compressed_bytes": 10}, {"max_uncompressed_bytes": 10}):
        with pytest.raises(KricServerError):
            parse(941, content, **option)
    with pytest.raises(KricInvalidParameterError):
        parse(1294, content)


def test_a_row_without_a_station_name_is_counted_not_dropped_silently():
    parsed = parse(941, workbook(("화장실", [TOILET, CODE_ROW, GEOMAM, [*GEOMAM[:4], None, *GEOMAM[5:]]])))
    assert (len(parsed.rows), parsed.rows_without_station) == (1, 1)


@pytest.mark.parametrize(("value", "expected"), [
    ("20251231", date(2025, 12, 31)), ("2026.01.23", date(2026, 1, 23)), ("2022-0624", date(2022, 6, 24)),
    ("202060125", None), ("23230509", None), ("250829", None), ("46045", None), ("2586-09-28", None), ("20251332", None),
    ("#VALUE!", None), ("", None), (None, None),
])
def test_only_readable_reference_dates_are_used(value, expected):
    assert parse_reference_date(value) == expected


def test_excel_date_cells_are_read_as_dates():
    row = [*GEOMAM[:15], datetime(2026, 1, 23), None]
    [parsed] = parse(941, workbook(("화장실", [TOILET, CODE_ROW, row]))).rows
    assert (parsed.reference_date, parsed.reference_date_source) == (date(2026, 1, 23), "2026-01-23")


@pytest.mark.parametrize("dataset_id", sorted(STATION_AMENITY_DATASETS))
def test_every_field_is_read_from_its_own_column(dataset_id):
    real = HEADERS[str(dataset_id)]
    titles, code_row = real["titles"], [real["code_row"]] if real["code_row"] else []
    values = [f"값{index}" for index in range(1, len(titles) + 1)]
    top = [*code_row, titles] if real["code_row_first"] else [titles, *code_row]
    parsed = parse(dataset_id, workbook((real["sheet"], [*top, values])))
    [row] = parsed.rows
    expected = {}
    for name, source in real["fields"].items():
        title, _, position = source.partition(" [")
        expected[name] = f"값{int(position[:-1]) if position else titles.index(title) + 1}"
    assert {name: getattr(row, name) for name in expected} == expected
    unread = set(StationAmenity.__dataclass_fields__) - set(expected) - {"dataset_id", "amenity_code", "reference_date", "raw"}
    assert all(getattr(row, name) is None for name in unread)
    assert (parsed.worksheet_title, len(row.raw)) == (real["sheet"], len(titles))


@pytest.mark.parametrize(("dataset_id", "title"), [
    (919, "지상지하구분"), (921, "승강기상태코드"), (939, "커넥터구분"), (942, "주차면수"), (944, "커넥터구분"),
])
def test_losing_the_value_column_does_not_read_the_code_column(dataset_id, title):
    titles = list(HEADERS[str(dataset_id)]["titles"])
    del titles[titles.index(title)]
    with pytest.raises(KricSchemaDriftError):
        parse(dataset_id, workbook(("자료", [titles, [f"값{index}" for index in range(len(titles))]])))


def test_only_exact_excel_errors_are_removed():
    location = "#1번출입구~#2번출입구 사이"
    [row] = parse(941, workbook(("화장실", [TOILET, [*GEOMAM[:12], "#N/A", location, *GEOMAM[14:]]]))).rows
    assert (row.location, row.exit_number, row.raw["(근접)출입구번호"]) == (location, None, "#N/A")


@pytest.mark.parametrize("sheets", [
    [("화장실", [TOILET, CODE_ROW])],
    [("화장실", [TOILET, CODE_ROW]), ("5.", [TOILET, GEOMAM])],
    [("화장실", [TOILET, [*GEOMAM[:4], None, *GEOMAM[5:]]])],
], ids=["제목만", "자료가 둘째 시트", "역명이 모두 빔"])
def test_a_sheet_without_usable_rows_is_an_error(sheets):
    with pytest.raises(KricServerError, match="no row with a station name"):
        parse(941, workbook(*sheets))


def test_rows_only_in_other_sheets_are_counted():
    seoul = [*GEOMAM[:4], "서울역", *GEOMAM[5:]]
    renumbered = [*GEOMAM[:6], 77, *GEOMAM[7:]]
    # 복사본이 여럿이거나 관리번호만 다르면 빠진 자료가 아니다.
    for copies, expected in (([GEOMAM], 0), ([renumbered], 0), ([GEOMAM, seoul], 1), ([GEOMAM, renumbered], 1), ([GEOMAM, seoul, seoul], 2)):
        parsed = parse(941, workbook(("화장실", [TOILET, GEOMAM]), ("5.", [TOILET, *copies]), ("Sheet2", [TOILET, *copies]),
                                     ("추가분", [TOILET, GEOMAM])))
        assert (len(parsed.rows), parsed.rows_only_in_other_sheets) == (1, expected)


@pytest.mark.parametrize("broken", [[["코드"] * 65], [TOILET, *[GEOMAM] * 1000]], ids=["열이 너무 많음", "행이 너무 많음"])
def test_an_unreadable_later_sheet_does_not_lose_the_first_one(broken):
    seoul = [*GEOMAM[:4], "서울역", *GEOMAM[5:]]
    parsed = parse(941, workbook(("화장실", [TOILET, GEOMAM]), ("표", broken), ("5.", [TOILET, seoul])))
    assert (len(parsed.rows), parsed.rows_only_in_other_sheets) == (1, None)


def test_a_damaged_later_sheet_does_not_lose_the_first_one():
    content = damaged(lambda sheet: sheet[:len(sheet) // 2], "xl/worksheets/sheet2.xml", ("5.", [TOILET, GEOMAM]))
    parsed = parse(941, content)
    assert (len(parsed.rows), parsed.rows_only_in_other_sheets) == (1, None)
    with pytest.raises(KricServerError, match="readable"):
        parse_xlsx_table(damaged(lambda sheet: sheet[:len(sheet) // 2]))


@pytest.mark.parametrize("dataset_id", [919, 921, 939, 942, 944])
def test_swapped_columns_with_the_same_title_are_an_error(dataset_id):
    real = HEADERS[str(dataset_id)]
    titles, code_row = list(real["titles"]), list(real["code_row"])
    plain = ["".join((title or "").split()) for title in titles]
    [first, second] = next([i for i, other in enumerate(plain) if other == title] for title in plain if title and plain.count(title) == 2)
    values = [f"값{index}" for index in range(len(titles))]

    def content(codes):
        return workbook(("자료", [*([codes, titles] if real["code_row_first"] else [titles, codes]), values]))

    assert len(parse(dataset_id, content(code_row)).rows) == 1
    code_row[first], code_row[second] = code_row[second], code_row[first]
    with pytest.raises(KricSchemaDriftError):
        parse(dataset_id, content(code_row))


def test_warn_mode_reads_the_remaining_columns():
    content = workbook(("화장실", [["위치" if title == "상세위치" else title for title in TOILET], CODE_ROW, GEOMAM]))
    with pytest.warns(KricSchemaDriftWarning, match="location"):
        [row] = parse(941, content, schema_drift="warn").rows
    assert (row.station_name, row.location) == ("검암역", None)


def test_the_header_is_only_looked_for_at_the_top():
    note = [["안내"]]
    assert len(parse(941, workbook(("화장실", [*note * 2, TOILET, GEOMAM]))).rows) == 1
    with pytest.raises(KricServerError, match="no sheet"):
        parse(941, workbook(("화장실", [*note * 3, TOILET, GEOMAM])))


def test_whole_numbers_have_no_decimal_point():
    # 엑셀이 정수를 `2.0`으로 저장한 셀은 openpyxl이 실수로 읽는다.
    content = damaged(lambda sheet: sheet.replace(b"<v>2</v>", b"<v>2.0</v>").replace(b"<v>1</v>", b"<v>1.5</v>"))
    [row] = parse(941, content).rows
    assert (row.management_number, row.exit_number) == ("2", "1.5")


def test_blank_operators_and_repeated_headers():
    parsed = parse(941, workbook(("화장실", [TOILET, CODE_ROW, GEOMAM, TOILET, [None, *GEOMAM[1:]]])))
    assert (len(parsed.rows), parsed.rows_without_operator, parsed.rows_without_station) == (2, 1, 0)


def test_station_codes_keep_the_zeros_shown_by_the_cell_format():
    book = Workbook()
    book.active.append(TOILET)
    book.active.append([*GEOMAM[:5], 35, *GEOMAM[6:]])
    book.active["F2"].number_format = "0000"
    stream = BytesIO()
    book.save(stream)
    [row] = parse(941, stream.getvalue()).rows
    assert row.source_station_code == "0035"


def damaged(change, name="xl/worksheets/sheet1.xml", *more):
    """시트 하나의 XML이나 압축 자료를 망가뜨린 통합 문서."""
    source, target = ZipFile(BytesIO(workbook(("화장실", [TOILET, CODE_ROW, GEOMAM]), *more))), BytesIO()
    with ZipFile(target, "w") as archive:
        for member in source.infolist():
            content = source.read(member)
            archive.writestr(member, change(content) if member.filename == name else content)
    return target.getvalue()


def test_a_damaged_sheet_is_a_kric_error():
    cut = damaged(lambda content: content[:len(content) // 2])
    not_a_number = damaged(lambda content: content.replace(b"<v>20251231</v>", b"<v>2025x</v>"))
    encrypted = bytearray(damaged(lambda content: content))
    position = encrypted.rfind(b"PK\x01\x02", 0, encrypted.rfind(b"xl/worksheets/sheet1.xml"))
    encrypted[position + 8] |= 1  # 중앙 목록의 암호화 표시
    for content in (cut, not_a_number, bytes(encrypted)):
        with pytest.raises(KricServerError, match="readable"):
            parse(941, content)


def test_a_broken_compressed_sheet_is_a_kric_error():
    content = bytearray(workbook(("화장실", [TOILET, CODE_ROW, *[GEOMAM] * 50])))
    start = content.find(b"xl/worksheets/sheet1.xml") + len(b"xl/worksheets/sheet1.xml")
    content[start + 20:start + 60] = b"\xff" * 40
    with pytest.raises(KricServerError, match="readable"):
        parse(941, bytes(content))


def test_the_dataset_table_cannot_be_changed():
    with pytest.raises(TypeError):
        STATION_AMENITY_DATASETS[1] = None
    with pytest.raises(TypeError):
        STATION_AMENITY_DATASETS[941].columns["floor"] = "층"


def test_limits_default_and_must_be_positive():
    content = workbook(("화장실", [TOILET, GEOMAM]))
    assert len(parse_station_amenity_xlsx(content, dataset_id=941).rows) == 1
    for name in LIMITS:
        for value in (0, -1, True, 1.5):
            with pytest.raises(KricInvalidParameterError, match=name):
                parse(941, content, **{name: value})


def test_every_dataset_has_a_distinct_code():
    assert len({item.code for item in STATION_AMENITY_DATASETS.values()}) == len(STATION_AMENITY_DATASETS) == 16


DETAIL = """<dt>전국 도시광역철도 역사 엘리베이터 현황</dt><table><tr>
<th>등록일</th>
  <td >2022-11-14</td>
<th>수정일</th>
  <td >{modified}</td></tr></table>"""


def test_dataset_page_gives_the_modified_date():
    info = parse_dataset_info_html(DETAIL.format(modified="2026-04-09"), dataset_id=933)
    assert (info.title, info.registered_on, info.modified_on) == (
        "전국 도시광역철도 역사 엘리베이터 현황", date(2022, 11, 14), date(2026, 4, 9))
    for broken in (DETAIL.format(modified=""), DETAIL.format(modified="2026-13-40"), "<html></html>"):
        with pytest.raises(KricServerError, match="dates"):
            parse_dataset_info_html(broken, dataset_id=933)


def test_a_page_full_of_spaces_is_read_quickly():
    started = time.perf_counter()
    with pytest.raises(KricServerError, match="dates"):
        parse_dataset_info_html("<dt>" + " " * 200_000 + "<th>수정일</th>" + " " * 200_000, dataset_id=933)
    assert time.perf_counter() - started < 2


@pytest.mark.asyncio
@respx.mock
async def test_client_reads_the_page_and_the_file():
    respx.get("https://data.kric.go.kr/rips/M_01_01/detail.do", params={"id": "941"}).mock(
        return_value=httpx.Response(200, text=DETAIL.format(modified="2026-04-09")))
    content = workbook(("화장실", [TOILET, CODE_ROW, GEOMAM]))
    respx.get("https://data.kric.go.kr/rips/dataset/download.file", params={"id": "941"}).mock(
        return_value=httpx.Response(200, content=content))
    async with KricFileClient() as client:
        assert (await client.get_dataset_info(dataset_id=941)).modified_on == date(2026, 4, 9)
        parsed, download = await client.get_station_amenities(dataset_id=941)
        assert len(parsed.rows) == 1 and download.content == content
        with pytest.raises(KricInvalidParameterError):
            await client.get_station_amenities(dataset_id=1294)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 404, 429, 500])
@respx.mock
async def test_dataset_page_failures_are_errors(status):
    respx.get("https://data.kric.go.kr/rips/M_01_01/detail.do").mock(return_value=httpx.Response(status, headers={"location": "https://example.com"}))
    async with KricFileClient() as client:
        with pytest.raises(KricServerError if status != 429 else Exception, match=str(status)):
            await client.get_dataset_info(dataset_id=941)
