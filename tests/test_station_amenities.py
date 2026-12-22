"""역사 편의시설 파일. 통합 문서는 2026-12-22 실제 파일의 제목 줄과 표기를 옮겨 만든다."""

from datetime import date, datetime
from io import BytesIO

import httpx
import pytest
import respx
from openpyxl import Workbook

from kric import (
    STATION_AMENITY_DATASETS, KricFileClient, KricInvalidParameterError, KricSchemaDriftError, KricServerError,
    parse_dataset_info_html, parse_reference_date, parse_station_amenity_xlsx,
)

LIMITS = {"max_compressed_bytes": 10**7, "max_uncompressed_bytes": 10**8, "max_rows": 1000, "max_columns": 64}
TOILET = ["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "지상/지하 구분", "지상/지하 구분 코드",
          "역층", "게이트 내외 구분", "게이트 내외 구분 코드", "(근접) 출입구번호", "상세위치", "화장실 구분", "데이터 기준일자", "참고사항"]
CODE_ROW = [None, "RAIL_OPR_ISTT_CD", None, "LN_CD", None, "PRPR_STIN_CD", "MG_NO"]
GEOMAM = ["공항철도", "AR", "공항철도선", "A1", "검암역", "0035", 2, "지상", "1", "1", "내부", "1", 1, "지상1층 대합실",
          "일반(남) : 유 / 일반(여) : 유", 20251231, None]
PARKING = ["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "환승주차장명", "호", "주차면수", "주차면수", None,
           "운영시간(평일)", "운영시간(휴일)", "주차요금", "주차요금(월정액권)", "주차요금(기타)", "운영기관명", "전화번호", "데이터 기준일자", "참고사항"]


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
