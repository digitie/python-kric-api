"""KOMSA 공식 요청·응답 명세와 관측된 필드의 오프라인 회귀 검사."""

from datetime import date

import pytest
import respx

from kric import (
    DataGoKrMaritimeClient,
    KricAuthError,
    KricInvalidParameterError,
    KricRateLimitError,
    KricServerError,
)

BASE = "https://apis.data.go.kr/B554035/"
ROUTE = "oprt-rt-info-v3/get-oprt-rt-info-v3"
STATUS = "ferry-route-info-v4/get-ferry-route-info-v4"
SPEC = "psnshpspec-v3/get-psnshpspec-v3"
DETAIL = "tmr-forecastnew/get_tmr_forecastnew"
BASIC = "tmr-forecast/get_tmr-forecast"


def reply(path, body, code="200"):
    return respx.get(BASE + path).respond(
        json={"header": {"resultCode": code, "resultMsg": "비공개"}, "body": body}
    )


@respx.mock
async def test_route_status_and_schedule_keep_join_keys():
    route = dict(lcns_seawy_cd="001", nvg_seawy_cd="002", nvg_seawy_nm="가-나")
    vessel = dict(psnshp_cd="003", psnshp_nm="가상호", rlvt_ymd="20261220", sail_tm="0810")
    point = dict(**route, **vessel, nvg_stts_cd="04", nvg_stts_nm="출항", nvg_stts_chg_dt="0812")
    r = reply(ROUTE, {"items": {"item": dict(**route, fwd_nvg_dist="8.25", rev_nvg_req_hr=None)}})
    s = reply(STATUS, {"items": {"item": [dict(point, portcl_cd="005"), dict(point, portcl_cd=None)]}})
    plan = dict(
        **route,
        **vessel,
        oport_cd="0006",
        cntrl_rsn_cd="01",
        cntrl_rsn_nm="풍랑주의보",
        oport_nm="가",
        dest_cd="007",
        dest_nm="나",
        nvg_stts_cd="04",
        nvg_stts_nm="출항",
    )
    reply("oprt-schd-info-v2/get-oprt-schd-info-v2", {"items": {"item": plan}})
    async with DataGoKrMaritimeClient("비공개") as client:
        (a,) = await client.get_coastal_ferry_routes(route_name="가-나")
        b, c = await client.get_coastal_ferry_statuses(
            schedule_date=date(2026, 12, 20),
            departure_time="0810",
            vessel_name="가상호",
            page_no=2,
            num_of_rows=2,
        )
        (d,) = await client.get_coastal_ferry_schedules(schedule_date="20261220", vessel_name="가상호")
    assert r.calls[0].request.url.params["nvgSeawyNm"] == "가-나"
    assert dict(s.calls[0].request.url.params) == {
        "serviceKey": "비공개",
        "pageNo": "2",
        "numOfRows": "2",
        "rlvtYmd": "20261220",
        "sailTm": "0810",
        "psnshpNm": "가상호",
        "dataType": "JSON",
    }
    assert a.forward_distance_km == "8.25" and a.reverse_minutes is None
    assert a.licensed_route_code == b.licensed_route_code == d.licensed_route_code == "001"
    assert a.operating_route_code == b.operating_route_code == d.operating_route_code == "002"
    assert b.vessel_code == d.vessel_code == "003"
    assert b.port_code == "005" and c.port_code is None
    assert b.status_changed_at == "0812" and b.departure_time == "0810"
    assert d.control_reason_name == "풍랑주의보" and d.control_reason_code == "01"


@respx.mock
async def test_vessel_spec():
    row = dict(psnshp_cd="0001", psnshp_nm="가상호", gt="44.5", pasngr_pscp_cnt=50, extra="기타")
    call = reply(SPEC, {"items": {"item": row}})
    async with DataGoKrMaritimeClient("비공개") as client:
        (spec,) = await client.get_coastal_ferry_specs(vessel_name="가상호")
    assert call.calls[0].request.url.params["psnshpNm"] == "가상호"
    assert spec.vessel_code == "0001" and spec.gross_tonnage == "44.5"
    assert spec.passenger_capacity == "50" and spec.raw["extra"] == "기타"


@respx.mock
@pytest.mark.parametrize("detailed", [True, False])
async def test_forecast_protocol(detailed):
    row = dict(
        ilja="20261221",
        chtm="0730",
        ygcd="001",
        ygnm="가상호",
        mhcd="02",
        uhcd="03",
        uhgb="5",
        tjsu="01",
        cancelyn="Y",
        examyn="N",
        wdyn="N",
        gicdName="가",
    )
    if detailed:
        row.update(hrgb="2", uhbh="1")
    call = reply(
        DETAIL if detailed else BASIC, {"dataList": [row] if detailed else row, "totalCount": 1}
    )
    async with DataGoKrMaritimeClient("비공개") as client:
        (item,) = await client.get_coastal_ferry_forecasts(
            forecast_date="20261221",
            vessel_name="가상호",
            port_name="가",
            detailed=detailed,
            route_category_code="2" if detailed else None,
        )
    params = call.calls[0].request.url.params
    assert "dataType" not in params and params["ilja"] == "20261221"
    assert params["gicdName"] == "가" and params["ygnm"] == "가상호"
    assert params.get("hrgb") == item.route_category_code == row.get("hrgb")
    assert item.direction_code == row.get("uhbh") and item.departure_time == "0730"
    assert item.control_reason_code == "01" and item.cancellation_flag == "Y"
    assert item.review_flag == "N" and item.operating_route_code == "03"


@respx.mock
@pytest.mark.parametrize(
    "path,code,body,error",
    [
        (ROUTE, "153", None, None),
        (ROUTE, "153", {"items": {"item": []}, "totalCount": "0"}, None),
        (ROUTE, "153", {"items": {"item": [{}]}}, KricServerError),
        (ROUTE, "153", {"totalCount": 1}, KricServerError),
        (ROUTE, "153", {"totalCount": False}, KricServerError),
        (ROUTE, "153", {"dataList": [{}]}, KricServerError),
        (DETAIL, "SC001", {"items": {"item": [{}]}}, KricServerError),
        (DETAIL, "SC001", None, None),
        (DETAIL, "SC001", {"totalCount": "0", "dataList": []}, None),
        (DETAIL, "SC001", {"totalCount": False}, KricServerError),
        (DETAIL, "SC001", {"totalCount": 1, "dataList": [{}]}, KricServerError),
        (DETAIL, "SC001", {"totalCount": 0, "dataList": [{}]}, KricServerError),
        (DETAIL, "SC001", {"totalCount": 1}, KricServerError),
        (ROUTE, "117", None, KricRateLimitError),
        (DETAIL, "22", None, KricRateLimitError),
        (DETAIL, "FA001", None, KricAuthError),
        (DETAIL, "FA002", None, KricInvalidParameterError),
        (DETAIL, "FA000", None, KricServerError),
        (DETAIL, "200", {}, KricServerError),
        (DETAIL, "200", {"dataList": [], "totalCount": 1}, KricServerError),
        (ROUTE, None, {}, KricServerError),
        (ROUTE, "200", {"items": {"item": {"lcns_seawy_cd": 1}}}, KricServerError),
        (SPEC, "200", {"items": {"item": {"psnshp_cd": "001"}}}, KricServerError),
    ],
)
async def test_errors_are_distinct_from_no_data(path, code, body, error):
    call = reply(path, body, code)
    async with DataGoKrMaritimeClient("비공개") as client:
        if path == ROUTE:
            query = client.get_coastal_ferry_routes()
        elif path == SPEC:
            query = client.get_coastal_ferry_specs(vessel_name="가상호")
        else:
            query = client.get_coastal_ferry_forecasts(forecast_date="20261221")
        if error:
            with pytest.raises(error) as caught:
                await query
            assert "비공개" not in str(caught.value)
        else:
            assert await query == ()
    assert call.call_count == 1


@respx.mock
async def test_validation_before_request():
    async with DataGoKrMaritimeClient("비공개") as client:
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_routes(route_name=" ")
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_specs(vessel_name="")
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_statuses(schedule_date="20261220", departure_time="2460")
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_forecasts(forecast_date="20260230")
        with pytest.raises(KricInvalidParameterError):
            await client.get_coastal_ferry_forecasts(
                forecast_date="20261221", detailed=False, route_category_code="2"
            )


@respx.mock
@pytest.mark.parametrize("detailed", [True, False])
@pytest.mark.parametrize("field", ["jbcd", "mhcd", "uhcd", "chjc", "uhgb", "tjsu", "busu", "wdsu", "uhbh", "hrgb"])
async def test_forecast_codes(detailed, field):
    row = dict(ilja="20261221", chtm="0730", ygcd="001", ygnm="가상호")
    path = DETAIL if detailed else BASIC
    async with DataGoKrMaritimeClient("비공개") as client:
        for value in ("003", None, 3):
            reply(path, {"dataList": [dict(row, **{field: value})]}, "SC000")
            query = client.get_coastal_ferry_forecasts(forecast_date="20261221", detailed=detailed)
            if value == 3:
                with pytest.raises(KricServerError):
                    await query
            else:
                (item,) = await query
                assert item.raw[field] == value


@respx.mock
@pytest.mark.parametrize("path", [ROUTE, DETAIL])
@pytest.mark.parametrize("total,size", [(0, 1), (-1, 1), (1.5, 1), (True, 1), (None, 1),
                                        ("1_0", 1), ("2", 2), ("2", 1)])
async def test_komsa_page(path, total, size):
    if path == ROUTE:
        row = dict(lcns_seawy_cd="001", nvg_seawy_cd="002", nvg_seawy_nm="가-나")
        reply(path, {"items": {"item": [row] * size}, "totalCount": total})
    else:
        row = dict(ilja="20261221", chtm="0730", ygcd="001", ygnm="가상호")
        reply(path, {"dataList": [row] * size, "totalCount": total}, "SC000")
    async with DataGoKrMaritimeClient("비공개") as client:
        query = (client.get_coastal_ferry_routes(num_of_rows=1) if path == ROUTE else
                 client.get_coastal_ferry_forecasts(forecast_date="20261221", num_of_rows=1))
        if total == "2" and size == 1:
            assert len(await query) == 1
        else:
            with pytest.raises(KricServerError):
                await query


@respx.mock
@pytest.mark.parametrize("path", [ROUTE, DETAIL])
@pytest.mark.parametrize("total", [1, "2"])
async def test_offset_bounds(path, total):
    if path == ROUTE:
        row = dict(lcns_seawy_cd="001", nvg_seawy_cd="002", nvg_seawy_nm="가-나")
        reply(path, {"items": {"item": [row]}, "totalCount": total})
    else:
        row = dict(ilja="20261221", chtm="0730", ygcd="001", ygnm="가상호")
        reply(path, {"dataList": [row], "totalCount": total}, "SC000")
    async with DataGoKrMaritimeClient("비공개") as client:
        query = (client.get_coastal_ferry_routes(page_no=2, num_of_rows=1) if path == ROUTE else
                 client.get_coastal_ferry_forecasts(forecast_date="20261221", page_no=2, num_of_rows=1))
        if total == "2":
            assert len(await query) == 1
        else:
            with pytest.raises(KricServerError):
                await query


@respx.mock
@pytest.mark.parametrize("path", [ROUTE, DETAIL])
@pytest.mark.parametrize("page,limit,total,count,valid", [
    (1, 100, 200, 1, False),
    (1, 100, 2, 1, False),
    (2, 3, "5", 1, False),
    (2, 3, "5", 2, True),
    (2, 3, 6, 3, True),
    (1, 3, 8, 3, True),
])
async def test_incomplete_komsa_page_never_looks_like_the_last_page(path, page, limit, total, count, valid):
    if path == ROUTE:
        row = dict(lcns_seawy_cd="001", nvg_seawy_cd="002", nvg_seawy_nm="가-나")
        reply(path, {"items": {"item": [row] * count}, "totalCount": total})
    else:
        row = dict(ilja="20261221", chtm="0730", ygcd="001", ygnm="가상호")
        reply(path, {"dataList": [row] * count, "totalCount": total}, "SC000")
    async with DataGoKrMaritimeClient("비공개") as client:
        query = (client.get_coastal_ferry_routes(page_no=page, num_of_rows=limit) if path == ROUTE else
                 client.get_coastal_ferry_forecasts(forecast_date="20261221", page_no=page, num_of_rows=limit))
        if valid:
            assert len(await query) == count
        else:
            with pytest.raises(KricServerError):
                await query


@respx.mock
@pytest.mark.parametrize("first,second,count,valid", [
    (4, 0, 0, False),
    (4, "3", 1, False),
    (3, 4, 2, False),
    (3, None, 1, False),
    (4, None, 2, False),
    (3, "3", 1, True),
    (4, 4, 2, True),
    (None, 3, 1, True),
    (None, None, 1, True),
])
async def test_route_pagination(first, second, count, valid):
    from kric.maritime import KomsaPagination

    row = dict(lcns_seawy_cd="001", nvg_seawy_cd="002", nvg_seawy_nm="가-나")
    pagination = KomsaPagination()
    async with DataGoKrMaritimeClient("비공개") as client:
        for page, total, size in [(1, first, 2), (2, second, count)]:
            body = {"items": {"item": [row] * size}}
            if total is not None:
                body["totalCount"] = total
            reply(ROUTE, body)
            query = client.get_coastal_ferry_routes(page_no=page, num_of_rows=2, pagination=pagination)
            if page == 2 and not valid:
                with pytest.raises(KricServerError):
                    await query
                assert not pagination.complete
            else:
                rows = await query
                assert type(rows) is tuple and len(rows) == size
                assert pagination.complete == (page == 2)


@respx.mock
async def test_route_retry_after_invalid_row():
    from kric.maritime import KomsaPagination

    pagination = KomsaPagination()
    row = {"lcns_seawy_cd": "001", "nvg_seawy_cd": "002", "nvg_seawy_nm": "가-나"}
    async with DataGoKrMaritimeClient("비공개") as client:
        reply(ROUTE, {"totalCount": 2, "items": {"item": [row, dict(row, nvg_seawy_cd=2)]}})
        with pytest.raises(KricServerError):
            await client.get_coastal_ferry_routes(pagination=pagination)
        assert not pagination.complete
        reply(ROUTE, {"totalCount": 2, "items": {"item": [row, row]}})
        assert len(await client.get_coastal_ferry_routes(pagination=pagination)) == 2
        assert pagination.complete


@respx.mock
@pytest.mark.parametrize("echo", [1, "1", True, 2.0, None, "bad"])
async def test_route_rejects_wrong_page_number(echo):
    reply(ROUTE, {"pageNo": echo, "totalCount": 0, "items": []})
    async with DataGoKrMaritimeClient("비공개") as client:
        with pytest.raises(KricServerError, match="pageNo"):
            await client.get_coastal_ferry_routes(page_no=2)


@respx.mock
@pytest.mark.parametrize("code", ["SC000", "SC001"])
async def test_forecast_checks_wrapped_page_number(code):
    async with DataGoKrMaritimeClient("비공개") as client:
        for echo in ("1", 2, "2"):
            body = {"pageNo": echo, "dataList": [], "totalCount": 0}
            respx.get(BASE + DETAIL).respond(
                json={"response": {"header": {"resultCode": code}, "body": body}}
            )
            query = client.get_coastal_ferry_forecasts(forecast_date="20261221", page_no=2)
            if echo == "1":
                with pytest.raises(KricServerError, match="pageNo"):
                    await query
            else:
                assert await query == ()
