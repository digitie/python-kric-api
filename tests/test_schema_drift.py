"""원천 형식 변경(schema drift)을 조용히 None으로 넘기지 않는지 확인한다."""

from __future__ import annotations

from io import BytesIO

import logging

import httpx
import pytest
import respx
from openpyxl import Workbook

from kric import (
    DataGoKrMaritimeClient,
    KricClient,
    KricInvalidParameterError,
    KorailPublicClient,
    KricFileClient,
    KricSchemaDriftError,
    KricSchemaDriftWarning,
    KricServerError,
    PortGuidelineFileClient,
    parse_korail_guide_page,
    parse_korail_public_stations,
    parse_nationwide_station_info_xlsx,
    parse_port_guideline_locations,
)
from kric._drift import SourceFields, check_schema_drift

FIELDS = SourceFields({"name": ("nm",), "count": ("cnt",), "memo": ("memo",)},
                      unverified=frozenset({"memo"}))
STATION_INFO_URL = "https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo"
TIMETABLE_URL = "https://openapi.kric.go.kr/openapi/convenientInfo/stationTimetable"
STATION_ROW = {
    "railOprIsttCd": "S1", "lnCd": "3", "stinCd": "312", "stinNm": "불광",
    "stinLocLon": 126.930183, "stinLocLat": 37.610154,
}
# 2026-12-02 내려받은 dataset 1294 `역사정보_20260701.xlsx`의 실제 헤더 29개(순서 그대로).
XLSX_HEADERS = [
    "철도운영기관명", "운영노선", "역 종류", "역 번호", "역명(한글)", "역명(영어)", "역명(로마자)",
    "역명(일본어)", "역명(중국어간체)", "역명(중국어번체)", "역명(부역명)", "환승역 여부", "환승노선명",
    "유실물 취급여부", "안전발판 유무", "스크린도어 설치유무", "승강장 연결여부", "승강장 유형",
    "역 위치(경도)", "역 위치(위도)", "역 주소(지번주소)", "역 주소(도로명 주소)", "역사 전화번호",
    "신설일자", "폐지일자", "상행거리", "하행거리", "데이터 기준일자", "참고사항",
]


def _workbook(headers: list[str]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(headers)
    coordinates = {"역 위치(경도)": 126.97, "역 위치(위도)": 37.55}
    sheet.append([coordinates.get(name, "값") for name in headers])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_empty_values_sparse_rows_and_empty_responses_are_not_drift() -> None:
    check_schema_drift([], FIELDS, endpoint="op")
    check_schema_drift([{"nm": "", "cnt": None, "memo": None}], FIELDS, endpoint="op")
    check_schema_drift([{"nm": "a", "cnt": "1", "memo": "m"}, {"other": "b"}], FIELDS, endpoint="op")
    # 빈 헤더 셀은 헤더로 세지 않는다.
    check_schema_drift(["", "  "], FIELDS, endpoint="op")


def test_missing_key_in_every_row_reports_fields_and_new_keys_without_values(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="kric"):
        with pytest.raises(KricSchemaDriftError) as caught:
            check_schema_drift([{"nm": "비밀", "cnt_v2": "77"}], FIELDS, endpoint="op")
    error = caught.value
    assert isinstance(error, KricServerError)
    assert (error.endpoint, error.missing_fields, error.unexpected_keys) == (
        "op", {"count": ("cnt",), "memo": ("memo",)}, ("cnt_v2",)
    )
    assert error.unverified_fields == ("memo",)
    assert "memo(memo)[미검증]" in str(error)
    assert "비밀" not in str(error) and "77" not in str(error)
    assert "count(cnt)" in caplog.text and "비밀" not in caplog.text


def test_unverified_only_warns_even_in_raise_mode(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="kric"):
        with pytest.warns(KricSchemaDriftWarning, match=r"memo\(memo\)\[미검증\]"):
            check_schema_drift([{"nm": "a", "cnt": "1"}], FIELDS, endpoint="op", mode="raise")
    assert "memo(memo)" in caplog.text


def test_warn_mode_downgrades_verified_drift() -> None:
    with pytest.warns(KricSchemaDriftWarning, match=r"count\(cnt\)"):
        check_schema_drift([{"nm": "a", "memo": "m"}], FIELDS, endpoint="op", mode="warn")


def test_unexpected_keys_are_capped() -> None:
    with pytest.raises(KricSchemaDriftError) as caught:
        check_schema_drift([{"nm": "a", "memo": "m", **{f"k{i:02d}": i for i in range(30)}}], FIELDS,
                           endpoint="op")
    assert len(caught.value.unexpected_keys) == 10


@pytest.mark.parametrize("factory", [
    lambda: KricClient("key", schema_drift="off"),
    lambda: KricFileClient(schema_drift="off"),
    lambda: DataGoKrMaritimeClient("key", schema_drift="off"),
    lambda: KorailPublicClient(schema_drift="off"),
    lambda: PortGuidelineFileClient(schema_drift="off"),
    lambda: parse_port_guideline_locations(b"x", schema_drift="off"),
])
def test_invalid_schema_drift_mode_is_rejected(factory) -> None:
    with pytest.raises(KricInvalidParameterError):
        factory()


@respx.mock
async def test_renamed_station_coordinates_fail_instead_of_becoming_none() -> None:
    row = {("stinLat" if key == "stinLocLat" else key): value for key, value in STATION_ROW.items()}
    respx.get(STATION_INFO_URL).respond(
        json={"header": {"resultCnt": 1, "resultCode": "00"}, "body": [row]}
    )
    async with KricClient("test-key") as client:
        # 근거가 실응답 1행뿐이라 미검증 — 사라져도 경고만 낸다(값은 None).
        with pytest.warns(KricSchemaDriftWarning, match=r"latitude\(stinLocLat\)\[미검증\].*stinLat"):
            (station,) = await client.get_station_info(station_code="312")
    assert station.latitude is None


@respx.mock
async def test_null_station_coordinates_are_normal_missing_values() -> None:
    row = {**STATION_ROW, "stinLocLat": None, "stinLocLon": ""}
    respx.get(STATION_INFO_URL).respond(
        json={"header": {"resultCnt": 1, "resultCode": "00"}, "body": [row]}
    )
    async with KricClient("test-key") as client:
        (station,) = await client.get_station_info(station_code="312")
    assert station.latitude is None and station.longitude is None


@respx.mock
async def test_renamed_timetable_time_fails() -> None:
    row = {
        "railOprIsttCd": "S1", "trnNo": "S3364", "dayCd": "9", "dayNm": "휴일", "stinCd": "312",
        "lnCd": "3", "arrTm": "000000", "dptTm": "000030", "orgStinCd": "342", "tmnStinCd": "310",
    }
    respx.get(TIMETABLE_URL).respond(
        json={"header": {"resultCnt": 1, "resultCode": "00"}, "body": [row]}
    )
    async with KricClient("test-key") as client:
        with pytest.warns(KricSchemaDriftWarning, match="arrival_time"):
            await client.get_station_timetable(
                rail_operator_code="S1", line_code="3", station_code="312", day_code="9",
            )


def test_station_file_with_all_source_headers_parses() -> None:
    (row,) = parse_nationwide_station_info_xlsx(_workbook(XLSX_HEADERS))
    assert (row.longitude, row.latitude) == (126.97, 37.55)


@pytest.mark.parametrize("header", ["역 위치(경도)", "스크린도어 설치유무"])
def test_station_file_missing_source_header_is_drift(header: str) -> None:
    headers = [("새 열" if name == header else name) for name in XLSX_HEADERS]
    with pytest.raises(KricSchemaDriftError) as caught:
        parse_nationwide_station_info_xlsx(_workbook(headers))
    assert [keys for keys in caught.value.missing_fields.values()] == [(header,)]
    assert caught.value.unexpected_keys == ("새 열",)


def test_port_guideline_missing_heading_header_is_drift() -> None:
    csv = (
        "테이블 구분,행 구분,위치 순서,항구 명,위도,경도,선수방위각,등록자ID,등록 일시\r\n"
        "103,3,2,인천,37.11,126.3183333,23,masked,2020-07-31 11:19\r\n"
    ).encode("cp949")
    with pytest.raises(KricSchemaDriftError, match="heading"):
        parse_port_guideline_locations(csv)


def test_korail_station_coordinates_disappearing_everywhere_is_drift() -> None:
    payload = {"stns": {"stn": [{"stn_cd": "0001", "stn_nm": "서울", "lon": "126.97", "lat": "37.5"}]}}
    with pytest.raises(KricSchemaDriftError) as caught:
        parse_korail_public_stations(payload)
    assert set(caught.value.missing_fields) == {"longitude", "latitude"}


def test_korail_station_without_coordinates_in_some_rows_is_sparse() -> None:
    payload = {"stns": {"stn": [
        {"stn_cd": "0001", "stn_nm": "서울", "longitude": "126.97", "latitude": "37.55"},
        {"stn_cd": "0002", "stn_nm": "임시"},
    ]}}
    rows = parse_korail_public_stations(payload)
    assert rows[1].longitude is None


def test_korail_guide_line_codes_disappearing_is_drift() -> None:
    payload = {"strResult": "SUCC", "totcnt": 1, "lineList": [{"ccode": "g", "cname": "경부선"}],
               "resultList": [{"stationSeq": "1", "title": "서울", "lineCodes": "g,"}]}
    with pytest.raises(KricSchemaDriftError, match="category_codes"):
        parse_korail_guide_page(payload, kind="main", page=1)


@respx.mock
async def test_coastal_schedule_status_rename_is_drift() -> None:
    respx.get("https://apis.data.go.kr/B554035/oprt-schd-info-v2/get-oprt-schd-info-v2").mock(
        return_value=httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": {"item": {
            "rlvt_ymd": "20260921", "sail_tm": "0810", "psnshp_cd": "0007", "psnshp_nm": "가상호",
            "oport_cd": "OP01", "oport_nm": "출항항", "dest_cd": "DS01", "dest_nm": "도착항",
            "nvg_stts_code": "N", "nvg_stts_nm": "정상",
        }}}})
    )
    async with DataGoKrMaritimeClient("data-go-test-key") as client:
        with pytest.warns(KricSchemaDriftWarning, match="operation_status_code"):
            await client.get_coastal_ferry_schedules(schedule_date="20260921", vessel_name="가상호")


def test_port_guideline_header_without_rows_is_not_checked() -> None:
    csv = "테이블 구분,행 구분,위치 순서,항구 명,위도,경도\r\n".encode("cp949")
    with pytest.raises(KricServerError, match="no locations"):
        parse_port_guideline_locations(csv)


def test_station_file_drift_can_be_downgraded_to_warning() -> None:
    headers = [("새 열" if name == "역 위치(경도)" else name) for name in XLSX_HEADERS]
    with pytest.warns(KricSchemaDriftWarning, match="longitude"):
        rows = parse_nationwide_station_info_xlsx(_workbook(headers), schema_drift="warn")
    assert rows[0].longitude is None
