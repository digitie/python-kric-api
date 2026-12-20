"""인증키 없이 호출 가능한 공개 원천의 최소 live E2E 검증."""

from __future__ import annotations

import os

import pytest

from kric import (
    HumetroClient,
    KorailPublicClient,
    KricGeneralStationClient,
    PortGuidelineFileClient,
)


pytestmark = pytest.mark.live


@pytest.mark.skipif(
    os.getenv("KRIC_LIVE_PUBLIC") != "1",
    reason="KRIC_LIVE_PUBLIC=1일 때만 키 없는 공개 원천 live 검증을 실행합니다.",
)
async def test_port_guideline_locations_live():
    async with PortGuidelineFileClient(timeout=60) as client:
        rows = await client.get_locations()

    assert rows
    assert any(row.port_name for row in rows)


@pytest.mark.skipif(
    os.getenv("KRIC_LIVE_PUBLIC") != "1",
    reason="KRIC_LIVE_PUBLIC=1일 때만 키 없는 공개 원천 live 검증을 실행합니다.",
)
async def test_humetro_station_page_live():
    async with HumetroClient(timeout=60) as client:
        page = await client.get_station_page(line_code="1", station_code="119")

    assert page.station_name
    assert page.items


@pytest.mark.skipif(
    os.getenv("KRIC_LIVE_PUBLIC") != "1",
    reason="KRIC_LIVE_PUBLIC=1일 때만 키 없는 공개 원천 live 검증을 실행합니다.",
)
async def test_korail_public_stations_and_guide_live():
    async with KorailPublicClient(timeout=60) as client:
        stations = await client.get_stations()
        guide = await client.get_guide_page(kind="ktx", page=1)

    assert stations
    assert guide.stations


@pytest.mark.skipif(
    os.getenv("KRIC_LIVE_PUBLIC") != "1",
    reason="KRIC_LIVE_PUBLIC=1일 때만 키 없는 공개 원천 live 검증을 실행합니다.",
)
async def test_kric_general_station_directory_page_live():
    async with KricGeneralStationClient(timeout=60) as client:
        page = await client.get_page(kind="ktx", page=1)

    assert page.total > 0
    assert page.rows
