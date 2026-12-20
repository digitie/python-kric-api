"""보안·계약·엣지케이스 회귀 테스트."""

from __future__ import annotations

from io import BytesIO
import math
from zipfile import ZipFile

import httpx
import openpyxl
import pytest
import respx

from kric import (
    DataGoKrMaritimeClient,
    HumetroClient,
    KorailPublicClient,
    KricClient,
    KricGeneralStationClient,
    KricInvalidParameterError,
    KricNetworkError,
    KricServerError,
    parse_xlsx_table,
)
from kric.maritime import _empty_or_invalid
from kric.storage import _prefix


async def test_kric_client_network_error_does_not_chain_service_key_cause():
    with respx.mock(assert_all_called=True) as router:
        router.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
            side_effect=httpx.ConnectError("boom")
        )
        async with KricClient("super-secret-kric-key") as client:
            with pytest.raises(KricNetworkError) as exc_info:
                await client.get_station_info(station_name="서울")

    assert exc_info.value.__cause__ is None
    assert "super-secret-kric-key" not in str(exc_info.value)


async def test_maritime_client_network_error_does_not_chain_service_key_cause():
    with respx.mock(assert_all_called=True) as router:
        router.get("https://apis.data.go.kr/1613000/DmstcShipNvgInfo/GetPortList").mock(
            side_effect=httpx.ConnectError("boom")
        )
        async with DataGoKrMaritimeClient("super-secret-maritime-key") as client:
            with pytest.raises(KricNetworkError) as exc_info:
                await client.search_ports(name="인천")

    assert exc_info.value.__cause__ is None
    assert "super-secret-maritime-key" not in str(exc_info.value)


def test_kric_client_rejects_non_https_base_url():
    with pytest.raises(KricInvalidParameterError):
        KricClient("secret", base_url="http://openapi.kric.go.kr/openapi")


async def test_kric_client_rejects_redirect_response():
    with respx.mock(assert_all_called=True) as router:
        router.get("https://openapi.kric.go.kr/openapi/convenientInfo/stationInfo").mock(
            return_value=httpx.Response(302, headers={"Location": "https://evil.example/leak"})
        )
        async with KricClient("secret") as client:
            with pytest.raises(KricServerError, match="redirect"):
                await client.get_station_info(station_name="서울")


@pytest.mark.parametrize("bad_timeout", [0, -1, math.nan, math.inf, -math.inf, True, False])
def test_clients_reject_invalid_timeouts(bad_timeout):
    with pytest.raises(KricInvalidParameterError):
        KricClient("secret", timeout=bad_timeout)
    with pytest.raises(KricInvalidParameterError):
        HumetroClient(timeout=bad_timeout)
    with pytest.raises(KricInvalidParameterError):
        KorailPublicClient(timeout=bad_timeout)
    with pytest.raises(KricInvalidParameterError):
        KricGeneralStationClient(timeout=bad_timeout)


def _workbook_bytes_without_dimension(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    raw = buf.getvalue()
    # Remove <dimension .../> from xl/worksheets/sheet1.xml so openpyxl read_only sees max_row=None
    out = BytesIO()
    with ZipFile(BytesIO(raw), "r") as zin, ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                import re
                data = re.sub(rb"<dimension[^/]*/>", b"", data)
            zout.writestr(item, data)
    return out.getvalue()


def test_parse_xlsx_table_handles_missing_dimension_and_short_row():
    content = _workbook_bytes_without_dimension([
        ["역명", "노선", "비고"],
        ["서울"],
    ])
    table = parse_xlsx_table(content)
    assert table.headers == ("역명", "노선", "비고")
    assert len(table.rows) == 1
    assert table.rows[0]["역명"] == "서울"
    assert table.rows[0]["노선"] is None
    assert table.rows[0]["비고"] is None


def test_parse_xlsx_table_rejects_ragged_extra_column():
    content = _workbook_bytes_without_dimension([
        ["역명", "노선"],
        ["서울", "1호선", "초과값"],
    ])
    with pytest.raises(KricServerError, match="ragged"):
        parse_xlsx_table(content)


def test_maritime_negative_total_count_raises_server_error():
    with pytest.raises(KricServerError, match="negative"):
        _empty_or_invalid({"totalCount": -1})


def test_storage_prefix_rejects_parent_traversal():
    with pytest.raises(KricInvalidParameterError):
        _prefix("foo/../bar")
    with pytest.raises(KricInvalidParameterError):
        _prefix("..")
    assert _prefix("/valid/prefix/") == "valid/prefix"
