"""기항지 요청·좌표·불완전 응답·오류 계약을 검증한다."""

import httpx
import pytest

from kric import DataGoKrMaritimeClient, KricInvalidParameterError, KricRateLimitError, KricServerError


ROW = {"portcl_cd": "D000", "portcl_nm": "인천", "admdst_ctpv_cd": "28",
       "admdst_ctpv_nm": "인천광역시", "admdst_sgg_nm": "제물포구", "lat": 37.4557, "lot": 126.598}


async def query(payload):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as http:
        async with DataGoKrMaritimeClient("test-key", client=http) as client:
            return await client.get_port_calls(name="인천", province="인천광역시")


def envelope(row, total=1):
    return {"header": {"resultCode": "200"}, "body": {"items": {"item": [row]}, "totalCount": total}}


async def test_request_and_coordinates():
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=envelope(ROW))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        async with DataGoKrMaritimeClient("test-key", client=http) as client:
            item, = await client.get_port_calls(name="인천", province="인천광역시")
    assert len(calls) == 1
    assert calls[0].url.path == "/B554035/port-call-info-v2/get-port-call-info-v2"
    assert dict(calls[0].url.params) == {"serviceKey": "test-key", "dataType": "JSON", "pageNo": "1", "numOfRows": "100", "portclNm": "인천", "admdstCtpvNm": "인천광역시"}
    assert (item.port_code, item.latitude, item.longitude) == ("D000", 37.4557, 126.598)
    with pytest.raises(TypeError):
        item.raw["lat"] = "0"


@pytest.mark.parametrize("lat,lon", [("NaN", 126), (37, "inf"), (91, 126), (37, 181), (126, 37), (None, 126), ("", 126), ("bad", 126)])
async def test_invalid_coordinates_keep_raw_but_clear_pair(lat, lon):
    item, = await query(envelope({**ROW, "lat": lat, "lot": lon}))
    assert (item.latitude, item.longitude) == (None, None)
    assert "lat" in item.raw


@pytest.mark.parametrize("total", [0, 2, None, -1, "bad"])
async def test_incomplete_or_invalid_count(total):
    with pytest.raises(KricServerError):
        await query(envelope(ROW, total))


async def test_not_found_is_empty_and_quota_is_not_empty():
    assert await query({"header": {"resultCode": "153"}}) == ()
    with pytest.raises(KricRateLimitError):
        await query({"header": {"resultCode": "117"}})


@pytest.mark.parametrize("name,province", [("", "인천광역시"), ("인천", " "), (None, "인천광역시")])
async def test_required_filters_fail_before_network(name, province):
    async with DataGoKrMaritimeClient("test-key") as client:
        with pytest.raises(KricInvalidParameterError):
            await client.get_port_calls(name=name, province=province)


@pytest.mark.parametrize("field", ["portcl_cd", "portcl_nm"])
async def test_missing_schema_is_not_empty(field):
    row = dict(ROW)
    del row[field]
    with pytest.raises(KricServerError):
        await query(envelope(row))


@pytest.mark.parametrize("field", ["admdst_ctpv_cd", "admdst_ctpv_nm", "lat", "lot"])
async def test_optional_fields_may_be_absent(field):
    row = dict(ROW)
    del row[field]
    item, = await query(envelope(row))
    assert item.port_code == "D000"
    if field in {"lat", "lot"}:
        assert (item.latitude, item.longitude) == (None, None)


@pytest.mark.parametrize("value", [{}, [], False, 123])
@pytest.mark.parametrize("field", ["portcl_cd", "portcl_nm", "admdst_ctpv_cd", "admdst_ctpv_nm"])
async def test_identity_types_are_validated_before_stringification(field, value):
    with pytest.raises(KricServerError, match="must be text"):
        await query(envelope({**ROW, field: value}))


@pytest.mark.parametrize("header", [None, {}, {"resultCode": False}, {"resultCode": ""}, {"resultCode": []}, {"resultCode": "00"}])
async def test_missing_or_wrong_success_status_is_not_empty(header):
    with pytest.raises(KricServerError):
        await query({"header": header, "body": {"items": [], "totalCount": 0}})


async def every(rows, total=None):
    calls = []
    payload = {"response": {"header": {"resultCode": "200"},
                            "body": {"items": {"item": rows}, "totalCount": len(rows) if total is None else total}}}
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=payload)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        async with DataGoKrMaritimeClient("test-key", client=http) as client:
            return await client.get_all_port_calls(), calls


async def test_all_port_calls_in_one_unfiltered_request():
    items, (call,) = await every([ROW, {**ROW, "portcl_cd": "F000", "portcl_nm": "목포", "admdst_ctpv_nm": "전남광주통합특별시"}])
    assert dict(call.url.params) == {"serviceKey": "test-key", "dataType": "JSON", "pageNo": "1", "numOfRows": "1000"}
    assert [(item.port_code, item.province_name) for item in items] == [("D000", "인천광역시"), ("F000", "전남광주통합특별시")]


@pytest.mark.parametrize(("rows", "total"), [([], 0), ([ROW], 2), ([ROW, ROW], 2)])
async def test_empty_cut_or_duplicate_full_list_is_an_error(rows, total):
    with pytest.raises(KricServerError):
        await every(rows, total)
