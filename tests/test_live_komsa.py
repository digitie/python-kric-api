"""명시적으로 동의한 서비스만 한 페이지씩 조회한다."""

from datetime import datetime, timedelta
import os
from zoneinfo import ZoneInfo

import pytest

from kric import DataGoKrMaritimeClient, KricAuthError


pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("DATA_GO_KR_LIVE_MARITIME") != "1" or not os.getenv("DATA_GO_KR_SERVICE_KEY"),
        reason="여객선 실측 설정과 서비스키가 필요합니다.",
    ),
]


async def test_live_route_status_schedule():
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    async with DataGoKrMaritimeClient(os.environ["DATA_GO_KR_SERVICE_KEY"]) as client:
        statuses = await client.get_coastal_ferry_statuses(schedule_date=today, num_of_rows=5)
        assert statuses
        first = statuses[0]
        assert first.operating_route_name
        routes = await client.get_coastal_ferry_routes(route_name=first.operating_route_name)
        assert any(
            r.licensed_route_code == first.licensed_route_code
            and r.operating_route_code == first.operating_route_code
            for r in routes
        )
        schedules = await client.get_coastal_ferry_schedules(
            schedule_date=today,
            vessel_name=first.vessel_name,
            num_of_rows=100,
        )
        matched = [
            s
            for s in schedules
            if (
                s.vessel_code == first.vessel_code
                and s.departure_time == first.departure_time
                and s.licensed_route_code == first.licensed_route_code
                and s.operating_route_code == first.operating_route_code
                and s.schedule_date == first.schedule_date
            )
        ]
        print("항로·상태·스케줄·일치", len(routes), len(statuses), len(schedules), len(matched))
        assert first.licensed_route_code and first.operating_route_code and matched


@pytest.mark.parametrize("dataset", ["15142290", "15144520", "15131259"])
async def test_live_spec_or_forecast(dataset):
    tomorrow = datetime.now(ZoneInfo("Asia/Seoul")).date() + timedelta(days=1)
    async with DataGoKrMaritimeClient(os.environ["DATA_GO_KR_SERVICE_KEY"]) as client:
        try:
            if dataset == "15142290":
                rows = await client.get_coastal_ferry_specs(
                    vessel_name=os.getenv("DATA_GO_KR_LIVE_MARITIME_VESSEL_NAME", "코리아프라이드"),
                    num_of_rows=2,
                )
            else:
                rows = await client.get_coastal_ferry_forecasts(
                    forecast_date=tomorrow,
                    detailed=dataset == "15144520",
                    num_of_rows=2,
                )
        except KricAuthError:
            pytest.skip(f"{dataset} 접근 거부로 성공 응답 미확인")
    if not rows:
        pytest.skip(f"{dataset} 정상 빈 목록으로 행 미확인")
    assert rows[0].vessel_code
