"""KRIC Open API 인증 엔드포인트의 최소 live E2E 검증."""

from __future__ import annotations

import os

import pytest

from kric import KricClient


pytestmark = pytest.mark.live


@pytest.mark.skipif(
    os.getenv("KRIC_LIVE") != "1",
    reason="KRIC_LIVE=1일 때만 KRIC Open API live 검증을 실행합니다.",
)
async def test_kric_station_info_live():
    key = os.getenv("KRIC_SERVICE_KEY")
    if not key:
        pytest.skip("KRIC_SERVICE_KEY가 필요합니다.")

    async with KricClient(key, timeout=60) as client:
        rows = await client.get_station_info(station_name="서울")

    assert rows
    assert any(row.station_name for row in rows)
