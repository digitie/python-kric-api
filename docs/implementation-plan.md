# KRIC 라이브러리 구현 계획

## 2026-11-01 부산교통공사 공식 시간표

`HumetroClient`는 인증키 없는 [부산교통공사 공식 시간표](https://data.humetro.busan.kr/homepage/default/stationtime/page/list.do?menu_no=1001010301)를 조회한다. KRIC 자료 없음과 구분되는 별도 원천이며 HTML 파싱은 SDK가 소유한다.

```python
from kric import HumetroClient

async with HumetroClient() as client:
    page = await client.get_station_page(line_code="1", station_code="100")
    # available_directions의 다른 방향은 소비자의 호출 예산 아래 별도로 조회한다.
```

한 방향의 평일(8)·토요일(7)·일/공휴일(9)을 반환한다. 선택 역·노선·방향·요일 열과 시간표 구조를 검증하며 형식 오류를 정상 빈 결과로 바꾸지 않는다. 분 단위 출발 계획만 제공하며 열차 번호·도착 시각·서비스 날짜·실시간 도착은 추정하지 않는다. 원문의 23시 뒤 00:24는 `departure_time="24:24"`, `source_clock="00:24"`로 보존한다. 행선지 코드는 같은 페이지의 역 목록에서 이름이 유일하게 일치할 때만 제공한다. 응답 SHA-256과 원천 URL을 반환하며 수집 주기·양방향 원자 저장·실패 후 정상본 보존은 소비자 책임이다.

동매역 실제 양방향 조회는 토요일 334행·평일 359행·휴일 320행을 확인했다. 이는 2026-11-01 관측이며 다른 날짜의 고정 기대값이 아니다. WSL 오프라인 247개 통과·live 2개 제외, 전체 커버리지 93.07%, 새 모듈 100%, mypy 오류 0개다. 운영 DB 저장과 UI 수용은 소비자 배포에서 별도 확인한다.

## 목적과 범위

`python-kric-api`는 국내 여행 통합 교통정보를 위한 철도 provider다. KRIC의 역 위치,
노선 정보, 운행 시간표, 편의시설을 API·공개 파일의 계약에 맞게 파싱한다. 이 저장소는
스케줄러·PostgreSQL·FastAPI를 구현하지 않으며, 소비자 `kor-travel-transport`가 주기 저장과
즉시 조회를 맡는다.

공공데이터포털의 국내선박·연안여객선 API도 여행 이동 연결을 위해 이 패키지에서 provider
계약으로 제공한다. KRIC 키와 같은 client에 섞지 않고, 별도 `DataGoKrMaritimeClient`가
`DATA_GO_KR_SERVICE_KEY`만 받는다.

서비스키는 발급됐으며 2026-09-27 역사정보·역사별 시간표의 `body` 배열 성공 응답을 확인했다.
노선·열차별 시간표·편의시설의 실제 성공 계약은 추가 검증 대상이다.
소비 서비스는 48시간 배치 간격을 유지하며 빈 응답과 수집 실패를 구분한다.

## 공개 파일 우선 기준정보

서비스키가 필요 없고 갱신 주기가 낮은 데이터는 Open API보다 파일 데이터를 우선한다.
포털의 파일과 Open API를 같은 원본이나 같은 코드 체계로 가정하지 않는다.

| 우선순위 | 파일 dataset | 현재 확인한 계약 | 라이브러리 제공 방식 | 소비 서비스 수집 권장 |
|---|---:|---|---|---|
| P0 | `1294` | 전국 도시광역철도 역사정보, XLSX, 29개 열, 수정일 2026-06-29, 포털상 업데이트 주기 없음 | `KricFileClient.get_nationwide_station_info()` → `FileStationInfo` | 월 1회와 포털 수정 감지 시 |
| P1 | `STATION_AMENITY_DATASETS` 16개(`916`~`944`) | 역사 편의시설 현황, 시설별 XLSX, 파일마다 열이 다름, 포털상 업데이트 주기 없음 | `KricFileClient.get_dataset_info()`·`get_station_amenities()` → `StationAmenityFile` | 월 1회 수정일을 확인하고 바뀐 파일만 |

`1294`의 운영기관명·운영노선·역 번호는 화면용 값이며, API의
`railOprIsttCd`/`lnCd`/`stinCd`로 변환하거나 조인하지 않는다. 좌표는 파일에 명시된
경도·위도 열만 `float`으로 해석하고, API의 `mapCordX`/`mapCordY`와 결합하지 않는다.
경도 ±180/위도 ±90을 벗어나면 두 typed 좌표를 `None`으로 반환하고 원문은 보존한다.
원본의 축 뒤바뀜이 의심돼도 근거 없이 교환하지 않는다.
예외는 원본과 공식 노선 안내를 대조한 [자기부상 6행](maglev-coordinate-correction.md)뿐이다.
기관·노선·역 식별자·좌표쌍이 모두 일치할 때 typed 값만 교환하고 raw를 보존한다.
공개 XLSX는 다운로드 10 MiB, 압축 해제 64 MiB, 첫 worksheet 100,000행·256열 기본 상한을
적용한다. Excel의 0 패딩 및 이스케이프 접두사 번호 표시 형식은 문자열로 보존한다.
소비 서비스가 공용 RustFS 보관을 요청하면 `download_dataset_to_rustfs()`가 형식을 단정하지
않은 원문을 결정적 SHA-256 key로 S3 호환 저장소에 비동기 저장한다. dataset `1294`처럼 XLSX
계약을 검증한 경로는 검증을 마친 뒤에만 `.xlsx` 객체로 보관한다. 파일 원문은 DB JSONB에 넣지 않는다.

## 1단계: 안정 파서 대상

| 우선순위 | KRIC service / operation | 제공 모델 | 주의점 |
|---|---|---|---|
| P0 | `convenientInfo/stationInfo` | `StationInfo` | 운영기관·노선·역 코드와 주소, 위경도, 원시 map coordinate 보존 |
| P0 | `trainUseInfo/subwayRouteInfo` | `SubwayRouteStop` | `routCd` 그룹과 `stinConsOrdr` 순서·반복역 보존 |
| P0 | `convenientInfo/stationTimetable` | `StationTimetableEntry` | `dayCd` 7/8/9와 시간 문자열 의미 보존 |
| P0 | `trainUseInfo/subwayTimetable` | `SubwayTimetableEntry` | 광역/도시철도 시간표의 응답 차이를 fixture로 확인 |
| P1 | `convenientInfo/stationCnvFacl` | `StationFacility` | 시설 분류 코드/설명과 알 수 없는 값 보존 |

## 2단계: 사용자 신청 대상

기본 5개 외에 다음 API를 함께 신청한다. 신청 전에는 경로·필드·할당량을 구현 사실로
표기하지 않는다.

- `subwayTimetableExp`: 시간표 확장 정보
- `stPlf`: 승강장 정보
- `stationCongestion`: 서울교통공사 평일·분기 수집 범위의 혼잡도
- 환승·역간 이동·엘리베이터 관련 API

KRIC의 신청 절차는 [Open API 이용 절차](https://data.kric.go.kr/rips/serviceInfo/openapi/process.do)를
따른다. 공식 안내는 한 키로 여러 API 사용이 가능하다고 설명하지만, 고정 TPS/일일 할당량을
명시하지 않는다. 실제 승인 범위와 호출 제한은 발급 후 기록한다.

## 3단계: 패키지와 테스트

1. `src/kric`의 client, exceptions, models, parse와 `files`를 구현했다. `files`는 공개 XLSX의
   무인증 다운로드와 dataset `1294` 역사정보 typed parser를 제공한다. 시설별 파일은 실제
   헤더·갱신 계약을 확인한 뒤 각 typed parser를 추가한다.
2. 서비스키가 제거된 실제 성공 fixture로 JSON/XML의 목록·단일 객체·빈 값·오류 payload를 테스트한다.
3. 코드 선행 0, 노선 반복역, 순서, `dayCd`, 시간 문자열, CRS 미확정 좌표를 회귀 테스트한다.
4. 공식 샘플 또는 허가된 1회 live 호출을 fixture로 정리한 뒤 `@pytest.mark.live` smoke를 추가한다.
5. README·구현 상태·변경 기록을 갱신하고 두 적대적 리뷰와 CI를 통과한다.

## 공공데이터포털 여객선 provider

### KOMSA 기항지 위치 (`15142297`)

- 공식 설명: <https://www.data.go.kr/data/15142297/openapi.do>
- `DataGoKrMaritimeClient.get_port_calls(name=..., province=...)`는
  `port-call-info-v2/get-port-call-info-v2`에 필수 이름·시도와 JSON 형식을 전달한다.
- `PortCall`은 `portcl_cd`, `portcl_nm`, 시도 코드/이름, 시군구 이름, `lat`/`lot`을 보존한다.
  TAGO `nodeId`와 같은 코드라고 간주하지 않는다. 동명 기항지 선택은 소비자의 책임이다.
- 1회 최대 100행을 요청한다. `totalCount`와 행 수가 다르면 잘린 검색을 유일한 결과로
  오인하지 않도록 실패한다. 자동 재시도·무제한 페이지 순회는 없다.
- 선택 좌표/행정구역은 누락을 허용한다. null·범위 밖·비유한 좌표는 두 지도용 값을 모두
  비우고 원문은 보존한다. 기항지 코드·이름은 필수이며 문자열 타입을 확인한다.
  명시적 성공 `200` 없는 응답은 빈 결과로 보지 않는다. `153`은 정상 빈 결과, `117`은 호출 제한 오류다.
- 개발계정 안내는 하루 100회다. 소비 서비스가 정기 배치·캐시·실패 포함 예산을 관리한다.
  사용자 승인 후 인천/인천광역시 최소 1회 호출에서 HTTP 200, `D000`, 위도 37.4557,
  경도 126.598을 확인했다. 키·인증 URL은 문서나 fixture에 남기지 않는다.

무인증 파일 `15121268` 해양수산부 항만가이드라인 위치는 항구명·WGS84 위도/경도와 원시
순서/선수방위를 제공한다. `PortGuidelineFileClient`가 고정 다운로드 URL만 호출하고 redirect와
형식 오류를 거부한다. 1회성에 가까운 파일이므로 소비자는 3일 기준정보 job에서 RustFS에
checksum 보관하고, 항구명 연결의 모호성은 소비자 DB에서 명시적으로 보고해야 한다.

| 제공자·API | client 메서드 | 필수 선택 기준 | 수집·운영 주의점 |
|---|---|---|---|
| 국토교통부 `(TAGO) 국내선박운항정보` | `search_ports`, `get_domestic_ship_operations`, `get_ferry_terminals`, `get_ferry_ship_types` | 운항은 `depNodeId`, `depPlandTime(YYYYMMDD)` | 실시간 운항은 단일 페이지·재시도 없음으로 두고, 기준정보만 `iter_*` bounded pagination으로 누락 없이 동기화한다. |
| 한국해양교통안전공단 `운항 스케줄 정보` | `get_coastal_ferry_schedules` | `rlvtYmd(YYYYMMDD)`, `psnshpNm` | 개발계정 일일 100건 안내를 넘지 않도록 소비 서비스가 요청·수집 예산을 관리한다. 운영계정은 별도 활용신청 대상이다. |

두 API의 모델은 항구·터미널·선박종류·계획 운항·연안여객선 스케줄을 typed dataclass로
반환한다. 제공자가 문서화한 코드, 날짜, 시각, 요금은 문자열 그대로 두고, 알려지지 않은 필드는
`raw`에 보존한다. TAGO 응답의 문서상 필드명 `vihicleNm` 오탈자는 provider 경계에서만
`vessel_name`으로 매핑한다. KOMSA `filters`는 필수 typed 필드를 제외할 수 있어 제공하지
않으며, endpoint는 고정하고 redirect를 거부해 서비스키 전송 범위를 `apis.data.go.kr`으로
한정한다.

## 수용 기준

- 안정 API별 요청 파라미터 사전 검증과 오류 타입이 있다.
- 공개 모델은 typed dataclass이며 코드·순서·시간·원시 좌표 계약을 잃지 않는다.
- 기본 테스트는 네트워크와 키 없이 동작하며 90% 이상의 커버리지를 만족한다.
- CRS가 확인되기 전 `mapCordX`/`mapCordY`의 좌표 변환을 제공하지 않는다.
- KRIC 응답의 파싱 책임이 소비 서비스에 중복 구현되지 않는다.
- 공공데이터포털 여객선 API는 KRIC 키와 분리된 client·오류 경계·테스트를 가진다.

## 연안여객선 확장

항로·상태·제원·기본 및 상세 예보에서 비어 있지 않은 페이지는 전체 건수 생략을 허용한다.
제공된 `totalCount`는 음이 아닌 정수 또는 ASCII 숫자 문자열이어야 하며 반환 행 수 이상이어야 한다.
요청한 `numOfRows`도 확인한다. TAGO의 전체 건수 생략·빈 페이지 예외는 그대로 둔다.
예보의 `jbcd`, `mhcd`, `uhcd`, `chjc` 등 선택 코드는 누락·null 또는 문자열만 허용한다.

[공단 개방 목록](https://www.komsa.or.kr/kor/sub07_0207.do)과 공공데이터포털 각 명세를 기준으로 한다.
각 메서드는 키워드 인자 `page_no=1`, `num_of_rows=100`을 받으며 재시도·자동 순회가 없다.

| 자료 | 메서드와 조건 | 반환 행 |
|---|---|---|
| [운항항로](https://www.data.go.kr/data/15142301/openapi.do) | `get_coastal_ferry_routes`, 선택 `route_name` | `CoastalFerryRoute` |
| [스케줄](https://www.data.go.kr/data/15142302/openapi.do) | `get_coastal_ferry_schedules`, 필수 `schedule_date, vessel_name` | `CoastalFerrySchedule` |
| [운항상태](https://www.data.go.kr/data/15142304/openapi.do) | `get_coastal_ferry_statuses`, 필수 `schedule_date`, 선택 `vessel_name, departure_time`(HHMM) | `CoastalFerryStatus` |
| [제원](https://www.data.go.kr/data/15142290/openapi.do) | `get_coastal_ferry_specs`, 필수 `vessel_name` | `CoastalFerrySpec` |
| [상세 예보](https://www.data.go.kr/data/15144520/openapi.do)·[기본 예보](https://www.data.go.kr/data/15131259/openapi.do) | `get_coastal_ferry_forecasts`, 필수 `forecast_date`, 선택 `vessel_name, port_name, detailed=True`, 상세 전용 `route_category_code`(편도 "1", 순환 "2") | `CoastalFerryForecast` |

상태의 `status_changed_at`은 상태변경시각이다. 실제 도착시각이나 제원의 차량 선적 가능 여부는
명세에서 확인되지 않았다. 정원은 제원의 `passenger_capacity`, 통제사유는 스케줄과 예보의
`control_reason_name`에서 읽는다. 예보의 통제·대기·검토 원문은 관측 상태와 분리한다.

### 재현과 한계

서비스키는 환경변수 `DATA_GO_KR_SERVICE_KEY`로만 주입한다. 시험용 출력에 요청 URL을 남기지 않는다.

```bash
python -m pytest -m 'not live' --cov=kric --cov-fail-under=90
DATA_GO_KR_LIVE_MARITIME=1 python -m pytest -q -s -m live tests/test_live_komsa.py
```

[실측 기록](journal.md) 기준 15142301·15142302·15142304는 HTTP 200과 본문 200을 확인했다.
15142290·15144520·15131259는 HTTP 403으로, 승인된 키가 없어서 성공 응답을 모의 검증했다.
예보는 명세의 `body.dataList`, 자료 없음 `SC001`, 인증 실패 `FA001`을 사용한다.
성공 시 본문 코드 `200` 또는 `SC000`을 받는 처리는 실측 전 가정이다.
자료 없음은 빈 튜플, 권한·할당량·응답 형식 오류는 별도 예외다.

### 여객선 페이지와 자료 없음 응답

요청 한도와 앞 페이지를 제외한 남은 건수 중 작은 값이 현재 페이지 행 수와 같아야 한다. 짧은 중간 페이지가 최종 결과로 게시되는 것을 방지한다. 총수가 없는 정상 응답은 행 수만 확인한다. 자료 없음 응답도 목록과 건수가 모순되지 않아야 한다.
