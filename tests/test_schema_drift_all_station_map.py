"""전체 역 지도 브랜치 원천(부산교통공사·KRIC 일반철도 목록·여객선)의 형식 변경 감지."""
import re

import httpx
import pytest
import respx

from kric import (
    DataGoKrMaritimeClient,
    HumetroClient,
    KricGeneralStationClient,
    KricInvalidParameterError,
    KricSchemaDriftWarning,
    parse_humetro_timetable_page,
    parse_kric_directory_page,
)
from test_general_stations import html  # noqa: E402 — 같은 tests 폴더의 합성 응답
from test_humetro import page

PORT_CALL_URL = "https://apis.data.go.kr/B554035/port-call-info-v2/get-port-call-info-v2"
OPERATION_URL = "https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetShipOpratInfoList"


def _humetro(raw: bytes, **kwargs):
    return parse_humetro_timetable_page(raw, line_code="1", station_code="100", direction="0", **kwargs)


def test_humetro_course_class_rename_warns_instead_of_silently_empty():
    raw = re.sub(rb'class="course-mark-5"', b'class="trip-5"', page())
    with pytest.warns(KricSchemaDriftWarning, match=r"departures\(course_mark\)\[미검증\]"):
        result = _humetro(raw)
    assert result.items == ()


def test_humetro_hour_rows_without_text_are_not_drift():
    raw = re.sub(rb"<td>.*?</td>", b"<td></td>", page())
    assert _humetro(raw).items == ()


def test_directory_detail_links_missing_on_every_row_warns():
    changed = re.sub(r'<a href="[^"]*">상세</a>', "상세", html())
    with pytest.warns(KricSchemaDriftWarning, match=r"station_sequence\(detail_link\)\[미검증\]"):
        result = parse_kric_directory_page(changed, kind="general", page=1)
    assert all(row.station_sequence is None for row in result.rows)


def test_directory_link_missing_on_some_rows_is_sparse():
    changed = html().replace('<a href="https://www.korail.com/ticket/train/stationGuide/station/view?stationSeq=0001">상세</a>', "")
    assert parse_kric_directory_page(changed, kind="general", page=1).rows[0].station_sequence is None


@respx.mock
async def test_port_call_coordinates_disappearing_warns():
    respx.get(PORT_CALL_URL).respond(json={"response": {"header": {"resultCode": "200"}, "body": {
        "totalCount": 1, "items": {"item": [{"portcl_cd": "D000", "portcl_nm": "인천", "admdst_ctpv_cd": "28",
                                             "admdst_ctpv_nm": "인천광역시", "admdst_sgg_nm": "중구",
                                             "latitude": 37.4, "longitude": 126.6}]}}}})
    async with DataGoKrMaritimeClient("key") as client:
        with pytest.warns(KricSchemaDriftWarning, match=r"latitude\(lat\)\[미검증\].*longitude"):
            (item,) = await client.get_port_calls(name="인천", province="인천광역시")
    assert item.latitude is None


@respx.mock
async def test_domestic_operation_fare_rename_warns():
    respx.get(OPERATION_URL).respond(json={"response": {"header": {"resultCode": "00"}, "body": {
        "totalCount": 1, "items": {"item": {"vihicleNm": "가상호", "depPlaceNm": "인천", "arrPlaceNm": "백령",
                                            "depPlandTime": "202612020800", "arrPlandTime": "202612021200",
                                            "fare": "60000"}}}}})
    async with DataGoKrMaritimeClient("key") as client:
        with pytest.warns(KricSchemaDriftWarning, match=r"fare\(charge\)\[미검증\]"):
            (row,) = await client.get_domestic_ship_operations(departure_port_id="P1",
                                                                departure_date="20261202")
    assert row.fare is None


@pytest.mark.parametrize("factory", [
    lambda: HumetroClient(schema_drift="off"),
    lambda: KricGeneralStationClient(schema_drift="off"),
])
def test_invalid_mode_is_rejected(factory):
    with pytest.raises(KricInvalidParameterError):
        factory()

