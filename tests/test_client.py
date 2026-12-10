import hashlib
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pytest
import respx
from openpyxl import Workbook

from kric import (
    CoastalFerrySchedule,
    DataGoKrMaritimeClient,
    KricAuthError,
    KricClient,
    KricFileClient,
    KricInvalidParameterError,
    KricNetworkError,
    KricNoDataError,
    KricRateLimitError,
    KricServerError,
    ServiceDayCode,
    StoredObject,
    parse_nationwide_station_info_xlsx,
    parse_station_code_xlsx,
    parse_xlsx_table,
)
from kric.files import _STATION_INFO_SOURCE_FIELDS, FILE_DOWNLOAD_URL, STATION_CODE_FILE_URL
from kric.parse import (
    extract_items,
    float_or_none,
    integer_or_none,
    parse_station_facility,
    parse_station_info,
    parse_subway_timetable_entry,
    service_day_code,
)


@respx.mock
async def test_station_info_sends_documented_json_parameters():
    route = respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "railOprIsttCd": "S1", "lnCd": "1", "stinCd": "150", "stinNm": "서울역",
            "stinLocLat": "37.554648", "stinLocLon": "126.970606", "mapCordX": "198000", "mapCordY": "451000",
        }}}})
    )
    async with KricClient("test-key") as client:
        rows = await client.get_station_info(rail_operator_code="S1", line_code="1", station_code="150")

    assert route.called
    assert route.calls[0].request.url.params["format"] == "json"
    assert route.calls[0].request.url.params["serviceKey"] == "test-key"
    assert rows[0].station_code == "150"
    assert rows[0].latitude == 37.554648
    assert rows[0].map_x == "198000"


@respx.mock
async def test_route_keeps_route_groups_order_and_repeated_station():
    respx.get("https://openapi.kric.go.kr/openapi/trainUseInfo/subwayRouteInfo").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": [
            {"mreaWideCd": "01", "railOprIsttCd": "S1", "lnCd": "2", "routCd": "R2", "stinCd": "202", "stinNm": "분기역", "stinConsOrdr": "1"},
            {"mreaWideCd": "01", "railOprIsttCd": "S1", "lnCd": "2", "routCd": "R1", "stinCd": "201", "stinNm": "순환역", "stinConsOrdr": "44"},
            {"mreaWideCd": "01", "railOprIsttCd": "S1", "lnCd": "2", "routCd": "R1", "stinCd": "201", "stinNm": "순환역", "stinConsOrdr": "1"},
        ]}}})
    )
    async with KricClient("test-key") as client:
        rows = await client.get_subway_route_info(metro_area_code="01", line_code="2")

    assert [(row.route_code, row.station_code, row.station_sequence) for row in rows] == [
        ("R2", "202", 1), ("R1", "201", 1), ("R1", "201", 44)
    ]


@respx.mock
async def test_timetable_preserves_time_strings_and_day_code():
    respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationTimetable").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "railOprIsttCd": "S1", "lnCd": "3", "stinCd": "312", "dayCd": "8", "dayNm": "평일",
            "arvTm": "05:31", "dptTm": "05:32", "orgStinCd": "310", "tmnStinCd": "330", "trnNo": "1001",
        }}}})
    )
    async with KricClient("test-key") as client:
        rows = await client.get_station_timetable(
            rail_operator_code="S1", line_code="3", station_code="312", day_code=ServiceDayCode.WEEKDAY
        )

    row = rows[0]
    assert row.day_code is ServiceDayCode.WEEKDAY
    assert (row.arrival_time, row.departure_time, row.origin_station_code, row.terminal_station_code) == (
        "05:31", "05:32", "310", "330"
    )


@respx.mock
async def test_error_envelope_maps_invalid_service_key():
    respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "30", "resultMsg": "등록되지 않은 서비스키입니다."}})
    )
    async with KricClient("invalid") as client:
        with pytest.raises(KricAuthError, match="서비스키"):
            await client.get_station_info(station_code="150")


@respx.mock
async def test_error_envelope_maps_quota_message():
    respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "99", "resultMsg": "호출 횟수 초과"}})
    )
    async with KricClient("test-key") as client:
        with pytest.raises(KricRateLimitError):
            await client.get_station_info(station_code="150")


@respx.mock
@pytest.mark.parametrize("payload,error", [
    ({"header": {"resultCode": "03", "resultMsg": "데이터가 없습니다."}, "body": None}, KricNoDataError),
    ({"header": {"resultCode": "99", "resultMsg": "데이터가 없습니다."}, "body": None}, KricServerError),
    ({"header": {"resultCode": "03"}, "body": [{"stinCd": "0150"}]}, KricServerError),
    ({"header": {"resultCode": "03"}}, KricServerError),
    # 2026-12-03 이후 실제 운영 응답: body 키 없이 0건 header만 온다.
    ({"header": {"resultCnt": 0, "resultCode": "03", "resultMsg": "데이터가 없습니다."}}, KricNoDataError),
    ({"header": {"resultCnt": "0", "resultCode": "03", "resultMsg": "데이터가 없습니다."}}, KricNoDataError),
    ({"header": {"resultCnt": 5, "resultCode": "03", "resultMsg": "데이터가 없습니다."}}, KricServerError),
    ({"header": {"resultCnt": False, "resultCode": "03", "resultMsg": "데이터가 없습니다."}}, KricServerError),
    ({"header": {"resultCnt": 0, "resultCode": "03"}, "response": {"body": {"items": []}}}, KricServerError),
    ({"header": {"resultCnt": 0, "resultCode": "03"}, "data": [{"stinCd": "0150"}]}, KricServerError),
    ({"header": {"resultCode": "03"}, "response": {"body": {"items": []}}}, KricServerError),
    ({"header": {"resultCode": "03", "resultMsg": "서비스키 인증 오류"}}, KricAuthError),
])
async def test_no_data_is_explicit_and_does_not_mask_errors_or_populated_body(payload, error):
    respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationTimetable").mock(
        return_value=httpx.Response(200, json=payload)
    )
    async with KricClient("test-key") as client:
        with pytest.raises(error) as caught:
            await client.get_station_timetable(rail_operator_code="S1", line_code="1", station_code="0150", day_code="9")
        assert type(caught.value) is error


@respx.mock
@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [(401, KricAuthError), (429, KricRateLimitError), (500, KricServerError)],
)
async def test_http_errors_are_not_treated_as_empty_results(status_code, error_type):
    respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
        return_value=httpx.Response(status_code)
    )
    async with KricClient("test-key") as client:
        with pytest.raises(error_type):
            await client.get_station_info(station_code="150")


@respx.mock
async def test_non_json_and_network_errors_are_explicit():
    route = respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo")
    route.mock(return_value=httpx.Response(200, text="not-json"))
    async with KricClient("test-key") as client:
        with pytest.raises(KricServerError, match="not JSON"):
            await client.get_station_info(station_code="150")

    route.mock(side_effect=httpx.ConnectError("offline"))
    async with KricClient("test-key") as client:
        with pytest.raises(KricNetworkError):
            await client.get_station_info(station_code="150")


@respx.mock
async def test_subway_timetable_and_facilities_keep_documented_codes():
    timetable = respx.get("https://openapi.kric.go.kr/openapi/trainUseInfo/subwayTimetable").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "response": {"body": {"items": {"item": [{
            "railOprIsttCd": "S1", "lnCd": "1", "stinCd": "0150", "dayCd": "9", "arvTm": "24:01", "dptTm": "24:02", "trnNo": "0007"
        }]}}}})
    )
    facilities = respx.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationCnvFacl").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "railOprIsttCd": "S1", "lnCd": "1", "stinCd": "0150", "facilityCode": "ELV", "unknown": "keep"
        }}}})
    )
    async with KricClient("test-key") as client:
        timetable_rows = await client.get_subway_timetable(
            rail_operator_code="S1", line_code="1", station_code="0150", day_code="9"
        )
        facility_rows = await client.get_station_facilities(
            rail_operator_code="S1", line_code="1", station_code="0150"
        )

    assert timetable.called and facilities.called
    assert timetable_rows[0].day_code is ServiceDayCode.HOLIDAY
    assert timetable_rows[0].departure_time == "24:02"
    assert timetable_rows[0].station_code == "0150"
    assert facility_rows[0].values["unknown"] == "keep"


def test_parser_rejects_bad_shapes_and_numeric_contracts():
    assert extract_items({"items": {"item": {"code": "001"}}}) == ({"code": "001"},)
    assert float_or_none(" ", "latitude") is None
    assert integer_or_none(None, "order") is None
    assert service_day_code("new-code") == "new-code"
    assert parse_subway_timetable_entry({
        "railOprIsttCd": "S1", "lnCd": "1", "stinCd": "0150", "dayCd": "7", "trnNo": "001"
    }).train_number == "001"
    assert parse_station_facility({
        "railOprIsttCd": "S1", "lnCd": "1", "stinCd": "0150", "blank": " "
    }).values["blank"] is None
    for invalid_coordinate in ("north", "NaN", "Infinity", "-Infinity"):
        with pytest.raises(KricServerError, match="numeric"):
            float_or_none(invalid_coordinate, "latitude")
    with pytest.raises(KricServerError, match="integer"):
        integer_or_none("first", "order")
    with pytest.raises(KricServerError, match="does not contain"):
        extract_items({"header": {"resultCode": "00"}})
    with pytest.raises(KricServerError, match="stationInfo item"):
        parse_station_info({"stinCd": "150", "stinNm": "서울역"})


async def test_client_rejects_blank_or_unsafe_requests_before_network():
    with pytest.raises(KricInvalidParameterError):
        KricClient(" ")
    async with KricClient("test-key") as client:
        with pytest.raises(KricInvalidParameterError):
            await client.get_station_info()
        with pytest.raises(KricInvalidParameterError):
            await client.get_subway_route_info(metro_area_code=" ", line_code="1")
        with pytest.raises(KricInvalidParameterError):
            await client.get_station_timetable(
                rail_operator_code="S1", line_code="1", station_code="150", day_code="0"
            )
    with pytest.raises(KricInvalidParameterError):
        KricClient("test-key", timeout=0)


_BASE_HEADERS = [
    "철도운영기관명", "운영노선", "역 종류", "역 번호", "역명(한글)", "역명(영어)",
    "역 위치(경도)", "역 위치(위도)", "역 주소(도로명 주소)", "데이터 기준일자",
]
_SOURCE_HEADERS = [header for (header,) in _STATION_INFO_SOURCE_FIELDS.fields.values()]


def _station_info_workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    # 실제 원본의 나머지 typed 열(빈 값)을 "추가 열" 앞에 둔다. 헤더가 없으면 형식 변경이다.
    extra = [header for header in _SOURCE_HEADERS if header not in _BASE_HEADERS]
    sheet.append([*_BASE_HEADERS, *extra, "추가 열"])
    sheet.append([
        "서울교통공사", "1호선", "일반역", "0150", "서울역", "Seoul", 126.970606, 37.554648,
        "서울특별시 용산구", "2026-07-01", *([None] * len(extra)), "원문 보존",
    ])
    sheet.cell(2, 4).value = 150
    sheet.cell(2, 4).number_format = "0000"
    sheet.append([
        "한국철도공사", "경의중앙선", "일반역", 110, "가상역", None, None, None, None, None,
        *([None] * len(extra)), None,
    ])
    sheet.cell(3, 4).number_format = "\\I000"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _station_code_workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append([
        "RAIL_OPR_ISTT_CD", "RAIL_OPR_ISTT_NM", "LN_CD", "LN_NM", "STIN_CD", "STIN_NM",
    ])
    sheet.append(["S1", "서울교통공사", "1", "1호선", "0150", "서울역"])
    sheet.cell(2, 5).value = 150
    sheet.cell(2, 5).number_format = "0000"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_public_station_file_parser_keeps_file_identity_and_unknown_columns():
    rows = parse_nationwide_station_info_xlsx(_station_info_workbook_bytes())

    assert len(rows) == 2
    row = rows[0]
    assert row.rail_operator_name == "서울교통공사"
    assert row.operating_line_name == "1호선"
    assert row.station_number == "0150"
    assert row.station_name == "서울역"
    assert (row.longitude, row.latitude) == (126.970606, 37.554648)
    assert row.raw["추가 열"] == "원문 보존"
    assert rows[1].station_number == "I110"

    table = parse_xlsx_table(_station_info_workbook_bytes())
    assert table.headers[-1] == "추가 열"
    assert table.rows[0]["추가 열"] == "원문 보존"


@pytest.mark.parametrize("longitude,latitude", [
    (37.424805, 126.423637), (181, 37), (-181, 37), (127, -91),
])
def test_public_station_file_invalid_coordinates_keep_raw(longitude, latitude):
    from kric.files import parse_nationwide_station_info_row

    row = dict(parse_xlsx_table(_station_info_workbook_bytes()).rows[0])
    row["역 위치(경도)"] = str(longitude)
    row["역 위치(위도)"] = str(latitude)
    station = parse_nationwide_station_info_row(row)
    assert station.longitude is None and station.latitude is None
    assert station.station_name == "서울역"
    assert station.raw["역 위치(경도)"] == str(longitude)
    assert station.raw["역 위치(위도)"] == str(latitude)


@pytest.mark.parametrize("longitude,latitude", [(180, 90), (-180, -90), (0, 0)])
def test_public_station_file_coordinate_boundaries(longitude, latitude):
    from kric.files import parse_nationwide_station_info_row

    row = dict(parse_xlsx_table(_station_info_workbook_bytes()).rows[0])
    row["역 위치(경도)"] = str(longitude)
    row["역 위치(위도)"] = str(latitude)
    station = parse_nationwide_station_info_row(row)
    assert (station.longitude, station.latitude) == (longitude, latitude)


@pytest.mark.parametrize("number,name,longitude,latitude", [
    ("101", "인천공항1터미널", 37.447222, 126.4525),
    ("102", "장기주차장", 37.44385, 126.455671),
    ("103", "합동청사", 37.440519, 126.458654),
    ("104", "파라다이스시티", 37.437217, 126.459858),
    ("105", "워터파크", 37.429227, 126.434183),
    ("106", "용유", 37.424805, 126.423637),
])
def test_only_verified_maglev_rows_correct_swapped_axes(number, name, longitude, latitude):
    from kric.files import parse_nationwide_station_info_row

    row = {"철도운영기관명": "인천공항", "운영노선": "자기부상", "역 번호": number,
        "역명(한글)": name, "역 위치(경도)": str(longitude), "역 위치(위도)": str(latitude)}
    station = parse_nationwide_station_info_row(row)
    assert (station.longitude, station.latitude) == (latitude, longitude)
    assert dict(station.raw) == row
    # 제공자가 정정한 좌표를 다시 뒤집거나, 비슷한 다른 역을 보정하면 안 된다.
    corrected = {**row, "역 위치(경도)": str(latitude), "역 위치(위도)": str(longitude)}
    parsed = parse_nationwide_station_info_row(corrected)
    assert (parsed.longitude, parsed.latitude) == (latitude, longitude)
    for field, value in [("철도운영기관명", "다른 기관"), ("운영노선", "다른 노선"),
                         ("역 번호", "001"), ("역명(한글)", "다른 역"),
                         ("역 위치(경도)", str(longitude + 0.000001)),
                         ("역 위치(위도)", str(latitude + 0.000001))]:
        other = parse_nationwide_station_info_row({**row, field: value})
        assert other.longitude is None and other.latitude is None

    # 실제 XLSX 숫자 셀 → 문자열 원문 → typed 모델 경로에서도 같은 계약을 지킨다.
    workbook = Workbook()
    sheet = workbook.active
    extra = [header for header in _SOURCE_HEADERS if header not in row]
    sheet.append([*row, *extra])
    sheet.append(["인천공항", "자기부상", int(number), name, longitude, latitude, *([None] * len(extra))])
    sheet.append(["인천공항", "자기부상", int(number), name, latitude, longitude, *([None] * len(extra))])
    output = BytesIO()
    workbook.save(output)
    swapped, already_correct = parse_nationwide_station_info_xlsx(output.getvalue())
    blank = dict.fromkeys(extra)
    assert (swapped.longitude, swapped.latitude) == (latitude, longitude)
    assert dict(swapped.raw) == {**row, **blank}
    assert (already_correct.longitude, already_correct.latitude) == (latitude, longitude)
    assert dict(already_correct.raw) == {**corrected, **blank}


@respx.mock
async def test_public_file_download_requires_no_service_key_and_parses_station_dataset():
    route = respx.get(FILE_DOWNLOAD_URL).mock(
        return_value=httpx.Response(
            200,
            content=_station_info_workbook_bytes(),
            headers={"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
    )
    async with KricFileClient() as client:
        rows = await client.get_nationwide_station_info()

    assert route.called
    params = route.calls[0].request.url.params
    assert dict(params) == {"type": "filedata", "id": "1294", "operation": "1"}
    assert "serviceKey" not in params
    assert rows[0].station_name == "서울역"


def test_station_code_file_parser_keeps_openapi_codes_without_name_inference():
    rows = parse_station_code_xlsx(_station_code_workbook_bytes())

    assert len(rows) == 1
    row = rows[0]
    assert (row.rail_operator_code, row.line_code, row.station_code) == ("S1", "1", "0150")
    assert (row.rail_operator_name, row.line_name, row.station_name) == ("서울교통공사", "1호선", "서울역")
    assert row.raw["STIN_CD"] == "0150"


@respx.mock
async def test_station_code_attachment_downloads_without_service_key_and_archives_verified_xlsx():
    route = respx.get(STATION_CODE_FILE_URL).mock(
        return_value=httpx.Response(
            200,
            content=_station_code_workbook_bytes(),
            headers={
                "content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "content-disposition": 'attachment; filename="station-codes.xlsx"',
                "etag": '"revision-1"',
            },
        )
    )
    store = _RecordingStore()
    async with KricFileClient() as client:
        codes, stored = await client.get_station_codes_to_rustfs(store)  # type: ignore[arg-type]

    assert route.called
    assert codes[0].station_code == "0150"
    assert stored.object_key.startswith("provider-raw/kric/station-codes/notice-17/file-1/")
    assert stored.object_key.endswith(".xlsx")
    assert store.uploads[0]["content_type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@respx.mock
@pytest.mark.parametrize(
    ("status_code", "content", "headers", "error"),
    [
        (302, b"", {"location": "https://redirected.invalid"}, "redirect denied"),
        (429, b"", {}, "rate limited"),
        (200, b"", {}, "response is empty"),
        (200, b"small", {"content-length": "100"}, "max_download_bytes"),
    ],
)
async def test_station_code_attachment_rejects_unsafe_or_incomplete_downloads(
    status_code, content, headers, error
):
    respx.get(STATION_CODE_FILE_URL).mock(
        return_value=httpx.Response(status_code, content=content, headers=headers)
    )
    async with KricFileClient(max_download_bytes=10) as client:
        with pytest.raises((KricRateLimitError, KricServerError), match=error):
            await client.get_station_codes()


def test_station_code_file_parser_rejects_header_only_workbook():
    workbook = Workbook()
    workbook.active.append([
        "RAIL_OPR_ISTT_CD", "RAIL_OPR_ISTT_NM", "LN_CD", "LN_NM", "STIN_CD", "STIN_NM",
    ])
    output = BytesIO()
    workbook.save(output)

    with pytest.raises(KricServerError, match="contains no code rows"):
        parse_station_code_xlsx(output.getvalue())


class _RecordingStore:
    def __init__(self) -> None:
        self.uploads: list[dict[str, object]] = []

    def prefixed_key(self, *parts: str) -> str:
        return "/".join(("provider-raw", *parts))

    async def put_bytes(self, **kwargs: object) -> StoredObject:
        self.uploads.append(kwargs)
        body = kwargs["body"]
        assert isinstance(body, bytes)
        return StoredObject(
            bucket="test-bucket",
            object_key=str(kwargs["object_key"]),
            content_type=str(kwargs["content_type"]),
            byte_size=len(body),
            checksum_sha256="test-checksum",
            etag=None,
        )


@respx.mock
async def test_station_archive_validates_xlsx_before_uploading() -> None:
    route = respx.get(FILE_DOWNLOAD_URL).mock(
        return_value=httpx.Response(200, content=b"<html>maintenance</html>", headers={"content-type": "text/html"})
    )
    store = _RecordingStore()
    async with KricFileClient() as client:
        with pytest.raises(KricServerError, match="readable XLSX"):
            await client.get_nationwide_station_info_to_rustfs(store)  # type: ignore[arg-type]

    assert route.called
    assert store.uploads == []


@respx.mock
async def test_generic_file_archive_preserves_content_type_without_forcing_xlsx_suffix() -> None:
    route = respx.get(FILE_DOWNLOAD_URL).mock(
        return_value=httpx.Response(200, content=b"a,b\n1,2\n", headers={"content-type": "text/csv"})
    )
    store = _RecordingStore()
    async with KricFileClient() as client:
        download, stored = await client.download_dataset_to_rustfs(store, dataset_id=7, operation=2)  # type: ignore[arg-type]

    assert route.called
    assert download.dataset_id == 7
    assert stored.object_key.endswith(hashlib.sha256(b"a,b\n1,2\n").hexdigest())
    assert not stored.object_key.endswith(".xlsx")
    assert stored.content_type == "text/csv"


def test_public_station_file_parser_rejects_missing_contract_headers():
    workbook = Workbook()
    workbook.active.append(["운영노선", "역 번호", "역명(한글)"])
    output = BytesIO()
    workbook.save(output)

    with pytest.raises(KricServerError, match="required headers"):
        parse_nationwide_station_info_xlsx(output.getvalue())


def test_public_file_parser_rejects_invalid_or_oversized_input():
    content = _station_info_workbook_bytes()

    with pytest.raises(KricInvalidParameterError, match="content must be bytes"):
        parse_xlsx_table("not-bytes")  # type: ignore[arg-type]
    with pytest.raises(KricServerError, match="max_compressed_bytes"):
        parse_xlsx_table(content, max_compressed_bytes=1)
    with pytest.raises(KricInvalidParameterError, match="HTTPS URL"):
        KricFileClient(download_url=None)  # type: ignore[arg-type]
    with pytest.raises(KricInvalidParameterError, match="data.kric.go.kr"):
        KricFileClient(download_url="https://127.0.0.1")
    with pytest.raises(KricInvalidParameterError, match="valid HTTPS URL"):
        KricFileClient(download_url="https://data.kric.go.kr:bad")
    for invalid_timeout in (None, True, "1", float("nan")):
        with pytest.raises(KricInvalidParameterError, match="timeout"):
            KricFileClient(timeout=invalid_timeout)  # type: ignore[arg-type]


def test_public_file_parser_normalizes_late_worksheet_xml_errors():
    source = _station_info_workbook_bytes()
    output = BytesIO()
    with ZipFile(BytesIO(source)) as source_archive, ZipFile(output, "w", ZIP_DEFLATED) as output_archive:
        for item in source_archive.infolist():
            data = source_archive.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = b"<worksheet>"
            output_archive.writestr(item, data)

    with pytest.raises(KricServerError, match="readable XLSX workbook"):
        parse_xlsx_table(output.getvalue())


@respx.mock
async def test_public_file_download_rejects_declared_oversize_before_reading_body():
    respx.get(FILE_DOWNLOAD_URL).mock(
        return_value=httpx.Response(200, content=b"small", headers={"content-length": "100"})
    )
    async with KricFileClient(max_download_bytes=10) as client:
        with pytest.raises(KricServerError, match="max_download_bytes"):
            await client.download_dataset(dataset_id=1294)


async def test_public_file_download_never_follows_injected_client_redirects():
    requested_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://redirected.invalid/internal"})

    injected_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        async with KricFileClient(client=injected_client) as client:
            with pytest.raises(KricServerError, match="redirect denied"):
                await client.download_dataset(dataset_id=1294)
    finally:
        await injected_client.aclose()

    assert requested_hosts == ["data.kric.go.kr"]


@respx.mock
async def test_domestic_ship_client_uses_data_go_key_and_preserves_provider_typo_field():
    ports = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [{
            "nodeId": "P0001", "nodeNm": "인천항"
        }]}, "totalCount": 1}}})
    )
    operations = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetShipOpratInfoList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "vihicleNm": "가상카페리", "depPlaceNm": "인천항", "arrPlaceNm": "백령도",
            "depPlandTime": "202609210800", "arrPlandTime": "202609211230", "charge": "70000",
        }}}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        port_rows = await client.search_ports(name="인천", page_no=2, num_of_rows=25)
        operation_rows = await client.get_domestic_ship_operations(
            departure_port_id="P0001", departure_date="20260921"
        )

    assert ports.called and operations.called
    assert ports.calls[0].request.url.params["serviceKey"] == "data-go-test-key"
    assert ports.calls[0].request.url.params["_type"] == "JSON"
    assert ports.calls[0].request.url.params["nodeNm"] == "인천"
    assert ports.calls[0].request.url.params["pageNo"] == "2"
    assert port_rows[0].port_id == "P0001"
    assert operation_rows[0].vessel_name == "가상카페리"
    assert operation_rows[0].departure_planned_time == "202609210800"


@respx.mock
async def test_domestic_ship_reference_lists_are_typed():
    terminal = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPsnshipTrminlList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "terminalId": "T01", "terminalNm": "인천연안여객터미널", "address": "인천", "tel": "032-000-0000"
        }}}}})
    )
    ship_type = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetShipKndList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "shipKndId": "K01", "shipKndNm": "차도선"
        }}}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        terminals = await client.get_ferry_terminals()
        ship_types = await client.get_ferry_ship_types()

    assert terminal.called and ship_type.called
    assert terminals[0].terminal_name == "인천연안여객터미널"
    assert terminals[0].telephone == "032-000-0000"
    assert ship_types[0].ship_type_id == "K01"
    assert ship_types[0].ship_type_name == "차도선"


@respx.mock
async def test_maritime_reference_iterator_fetches_all_bounded_pages_and_fails_closed_at_budget():
    def paged_ports(request: httpx.Request) -> httpx.Response:
        page_no = request.url.params["pageNo"]
        assert request.url.params["numOfRows"] == "2"
        items = (
            [{"nodeId": "P01", "nodeNm": "항구1"}, {"nodeId": "P02", "nodeNm": "항구2"}]
            if page_no == "1"
            else [{"nodeId": "P03", "nodeNm": "항구3"}]
        )
        return httpx.Response(
            200,
            json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items}, "totalCount": 3}}},
        )

    route = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(side_effect=paged_ports)
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        ports = [item async for item in client.iter_ports(page_size=2, max_pages=2)]
    assert [port.port_id for port in ports] == ["P01", "P02", "P03"]
    assert len(route.calls) == 2

    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        with pytest.raises(KricServerError, match="exceeded max_pages=1"):
            _ = [item async for item in client.iter_ports(page_size=2, max_pages=1)]


@respx.mock
async def test_maritime_reference_iterator_accepts_a_complete_success_response_without_total_count():
    route = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPsnshipTrminlList").mock(
        return_value=httpx.Response(
            200,
            json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [
                {"terminalId": "T01", "terminalNm": "첫 터미널"},
                {"terminalId": "T02", "terminalNm": "둘째 터미널"},
            ]}}}},
        )
    )

    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        rows = [item async for item in client.iter_ferry_terminals(page_size=1, max_pages=20)]

    assert [row.terminal_id for row in rows] == ["T01", "T02"]
    assert len(route.calls) == 1


@respx.mock
async def test_maritime_reference_iterators_stop_at_total_count_when_last_page_is_exactly_full():
    def page_item(request: httpx.Request, item_key: str, name_key: str, prefix: str) -> httpx.Response:
        page_no = request.url.params["pageNo"]
        assert request.url.params["numOfRows"] == "1"
        return httpx.Response(
            200,
            json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
                item_key: f"{prefix}{page_no}", name_key: f"{prefix} 이름 {page_no}"
            }}, "totalCount": 2}}},
        )

    ports = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(
        side_effect=lambda request: page_item(request, "nodeId", "nodeNm", "P")
    )
    terminals = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPsnshipTrminlList").mock(
        side_effect=lambda request: page_item(request, "terminalId", "terminalNm", "T")
    )
    ship_types = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetShipKndList").mock(
        side_effect=lambda request: page_item(request, "shipKndId", "shipKndNm", "S")
    )

    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        port_rows = [item async for item in client.iter_ports(page_size=1, max_pages=2)]
        terminal_rows = [item async for item in client.iter_ferry_terminals(page_size=1, max_pages=2)]
        ship_type_rows = [item async for item in client.iter_ferry_ship_types(page_size=1, max_pages=2)]

    assert [item.port_id for item in port_rows] == ["P1", "P2"]
    assert [item.terminal_id for item in terminal_rows] == ["T1", "T2"]
    assert [item.ship_type_id for item in ship_type_rows] == ["S1", "S2"]
    assert len(ports.calls) == len(terminals.calls) == len(ship_types.calls) == 2


@respx.mock
async def test_maritime_reference_iterator_rejects_repeated_pages_with_unchanged_total_count():
    route = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(
        return_value=httpx.Response(
            200,
            json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
                "nodeId": "P01", "nodeNm": "반복 항구"
            }}, "totalCount": 2}}},
        )
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        with pytest.raises(KricServerError, match="duplicate reference identity"):
            _ = [item async for item in client.iter_ports(page_size=1, max_pages=2)]
    assert len(route.calls) == 2


@respx.mock
async def test_coastal_schedule_uses_documented_required_query_and_preserves_codes():
    route = respx.get("https://apis.data.go.kr/B554035/oprt-schd-info-v2/get-oprt-schd-info-v2").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "rlvt_ymd": "20260921", "sail_tm": "0810", "psnshp_cd": "0007", "psnshp_nm": "가상호",
            "oport_cd": "OP01", "oport_nm": "출항항", "dest_cd": "DS01", "dest_nm": "도착항",
            "nvg_stts_cd": "N", "nvg_stts_nm": "정상", "unknown_field": "원문 보존",
        }}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        rows = await client.get_coastal_ferry_schedules(
            schedule_date="20260921", vessel_name="가상호"
        )

    assert route.called
    params = route.calls[0].request.url.params
    assert params["dataType"] == "JSON"
    assert params["rlvtYmd"] == "20260921"
    assert params["psnshpNm"] == "가상호"
    assert "filters" not in params
    assert isinstance(rows[0], CoastalFerrySchedule)
    assert rows[0].vessel_code == "0007"
    assert rows[0].operation_status_name == "정상"
    assert rows[0].raw["unknown_field"] == "원문 보존"


@respx.mock
async def test_maritime_client_maps_data_go_errors_and_rejects_invalid_arguments_before_network():
    route = respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "30", "resultMsg": "등록되지 않은 서비스키"}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        with pytest.raises(KricAuthError):
            await client.search_ports()
        route.mock(return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "22", "resultMsg": "일일 호출량 초과"}}}))
        with pytest.raises(KricRateLimitError):
            await client.search_ports()
        with pytest.raises(KricInvalidParameterError):
            await client.get_domestic_ship_operations(departure_port_id="P1", departure_date="20260230")
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_schedules(schedule_date="20260921", vessel_name=" ")
        with pytest.raises(KricInvalidParameterError):
            await client.search_ports(page_no=True)
    with pytest.raises(KricInvalidParameterError):
        DataGoKrMaritimeClient(" ")


@respx.mock
async def test_coastal_schedule_not_found_data_is_an_empty_result_not_a_schema_error():
    respx.get("https://apis.data.go.kr/B554035/oprt-schd-info-v2/get-oprt-schd-info-v2").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "153", "resultMsg": "NOT_FOUND_DATA"}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        rows = await client.get_coastal_ferry_schedules(schedule_date="20260920", vessel_name="가상호")

    assert rows == ()


@respx.mock
async def test_empty_result_without_a_pagination_count_is_a_schema_error():
    respx.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetShipKndList").mock(
        return_value=httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": ""}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        with pytest.raises(KricServerError, match="totalCount"):
            await client.get_ferry_ship_types()


async def test_maritime_client_rejects_redirects_even_when_the_injected_client_follows_them():
    requested_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://redirected.invalid/metadata"})

    injected_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        async with DataGoKrMaritimeClient("data-go-test-key", client=injected_client) as client:
            with pytest.raises(KricServerError, match="redirect denied"):
                await client.search_ports()
    finally:
        await injected_client.aclose()

    assert requested_hosts == ["apis.data.go.kr"]
