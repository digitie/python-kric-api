# python-kric-api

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

KOMSA 기항지 전체는 `get_all_port_calls()` 한 번으로 받는다. 한 곳만 찾을 때는 `await DataGoKrMaritimeClient(key).get_port_calls(name="인천", province="인천광역시")`로
조회한다. 실제 사용에서는 `async with`로 client를 닫는다. TAGO 코드와 기항지 코드를 혼용하지
않으며, 일일 호출 예산·캐시는 소비자가 관리한다. 상세 계약은 [구현 계획](docs/implementation-plan.md)을 따른다.

공개 역사 파일의 범위를 벗어난 위경도는 두 좌표를 `None`으로 반환하고 `raw`의
원본 값을 보존합니다. 축을 임의로 바꾸거나 역 전체를 누락하지 않습니다.
다만 공식 공개 파일에서 확인한 [자기부상 6역의 축 오류](docs/maglev-coordinate-correction.md)는
기관·노선·역·좌표쌍이 정확히 일치할 때 typed 좌표만 보정합니다.

KRIC(철도산업정보센터) Open API와 공개 파일 데이터의 역 위치, 도시철도 노선 구성, 운행
시간표와 역 편의시설을 파싱하는 비동기 Python client입니다. 주기 수집·PostgreSQL 저장·즉시 조회 API·통계는
`kor-travel-transport`가 담당하며, 이 패키지는 provider 응답 계약을 보존합니다.

## 설치

```bash
pip install -e ".[dev]"
```

2026-09-27 승인 키로 역사정보와 역사별 시간표의 정상 `body` 배열 응답을 확인했습니다.
행 수(`resultCnt`)가 있으면 배열 길이와 대조하며, 오류·잘못된 형식을 빈 결과로 바꾸지 않습니다.
역사정보는 역 코드를 넘겨도 노선 전체를 반환할 수 있으므로 응답의 세 코드로 식별하세요.
나머지 노선·편의시설의 실제 성공 계약은 별도 검증 대상입니다.
소비 서비스는 역·운행일별 갱신 간격과 일일 예산을 관리하고 요청 실패를 즉시 재시도하지 않습니다.
`resultCode="03"`은 명시적인 null 본문이거나, 본문 키 없이 header만 있고 `resultCnt`가 0(정수 또는 "0")일 때
`KricNoDataError`로 구분합니다(2026-12-03 이후 실제 응답은 후자). 정상 빈 시간표로 바꾸지 않으며,
소비자는 이전 정상 저장본을 보존하고 다음 역을 수집할 수 있습니다. 본문 키가 없는데 건수가 없거나 0이 아니거나
header 외 다른 최상위 키가 있으면 기존 서버 오류로 처리합니다.
2026-11-01 실제 응답과
[KRIC 문의 답변](https://data.kric.go.kr/rips/M_04_04/detail.do?id=115)의 데이터 부재 코드를 대조했습니다.
KRIC 서비스키를 코드·로그·fixture에 넣지 마세요.

## 사용 예시

```python
import asyncio

from kric import KricClient, ServiceDayCode


async def main():
    async with KricClient("발급받은-서비스키") as client:
        station = await client.get_station_info(
            rail_operator_code="S1", line_code="1", station_code="150"
        )
        timetable = await client.get_station_timetable(
            rail_operator_code="S1",
            line_code="1",
            station_code="150",
            day_code=ServiceDayCode.WEEKDAY,
        )
        target = next((row for row in station if
            (row.rail_operator_code, row.line_code, row.station_code) == ("S1", "1", "150")
        ), None)
        departures = [row for row in timetable if
            (row.rail_operator_code, row.line_code, row.station_code) == ("S1", "1", "150")]
        if target is not None and departures:
            print(target.station_name, departures[0].departure_time)
        else:
            print("요청한 역 또는 시간표가 제공되지 않았습니다.")


asyncio.run(main())
```

`map_x`와 `map_y`는 KRIC가 CRS·단위를 명시하기 전까지 원문 문자열로 제공합니다. 시간표의
시각도 서비스 날짜 없이 datetime으로 추정하지 않고 원문 문자열로 제공합니다.

## 제공 API

- `get_station_info()` → `convenientInfo/stationInfo`
- `get_subway_route_info()` → `trainUseInfo/subwayRouteInfo`
- `get_station_timetable()` → `convenientInfo/stationTimetable`
- `get_subway_timetable()` → `trainUseInfo/subwayTimetable`
- `get_station_facilities()` → `convenientInfo/stationCnvFacl`

### 형식 변경 감지

원천이 필드·열 이름을 바꾸면 옛 이름만 읽는 파서는 오류 없이 `None`을 채운다. 그래서 응답 행이 1개 이상일 때
모델이 읽는 선택 필드의 키(XLSX·CSV는 헤더, 빈 헤더 셀은 무시)가 **모든 행에서 없으면** 형식 변경으로 본다.
키가 있고 값이 빈 것, 일부 행에만 없는 것, 새 키가 추가된 것은 실패가 아니다. 식별 필드는 기존처럼
`require_fields`가 행마다 검사한다. 형식 변경을 찾으면 항상 `kric` logger에 WARNING(키 이름만)을 남긴다.

- 검증(실제 파일·응답으로 확인) — 사라지면 `KricSchemaDriftError`(`KricServerError` 하위): dataset 1294 XLSX의
  선택 열 16개, 항만가이드라인 CSV 선택 열 5개(행이 있는 파일만), 코레일 역 좌표, 코레일 안내 노선 코드.
- 미검증(근거가 실응답 1행·fixture뿐) — 사라져도 `KricSchemaDriftWarning` 경고만(`[미검증]`): KRIC Open API
  역 위경도·시간표 시각·시종착역·노선 역명, KOMSA 연안여객선 도착항·운항 상태.
- 예외 속성: `endpoint`·`missing_fields`·`unexpected_keys`(최대 10개)·`unverified_fields`. 값은 담지 않는다.
- 아래 원천은 모든 항목에서 키가 사라진 경우에도 형식 변경으로 단정할 표본이 부족해 경고만 낸다.
  KRIC 일반철도·KTX 목록의 코레일 상세 연결(`stationSeq`), 부산교통공사 시간 행의
  `course-mark-<n>`, TAGO 국내선박 운항의 운임(`charge`), KOMSA 기항지의 좌표
  (`lat`·`lot`)와 행정구역(`admdst_ctpv_cd`·`admdst_ctpv_nm`·`admdst_sgg_nm`)이 해당한다.
- 형식 변경 감지를 수행하는 클라이언트와 진입 파서는 `schema_drift="raise"|"warn"`(기본 raise)을 받는다.
  `HumetroClient`와 `KricGeneralStationClient`도 이에 포함된다.
- 코레일 안내의 선택 주소·전화(`addr`·`tel`)는 감지 대상에서 제외한다.
  미검증 → 검증 승격 절차는 `kric/_drift.py` 문서에 있다.

## 공공데이터포털 여객선 API

국내선박운항정보와 연안여객선 운항 스케줄은 KRIC와 다른 제공자이므로
`DataGoKrMaritimeClient`로 분리합니다. KRIC 서비스키를 재사용하지 말고, 공공데이터포털에
신청한 `DATA_GO_KR_SERVICE_KEY`를 전달하세요. 이 client는 저장·스케줄링·FastAPI를 포함하지
않고, 한 번의 호출에서 요청한 페이지 하나만 반환합니다. 기준정보 전체가 필요하면
`iter_ports()`, `iter_ferry_terminals()`, `iter_ferry_ship_types()`에 호출 예산인 `max_pages`를
명시해 bounded pagination을 사용합니다. 제공자 endpoint는 고정하며 외부 URL을
받지 않고 redirect도 거부하므로 서비스키가 다른 호스트로 전송되지 않습니다.

```python
import os

from kric import DataGoKrMaritimeClient


async with DataGoKrMaritimeClient(os.environ["DATA_GO_KR_SERVICE_KEY"]) as client:
    ports = await client.search_ports(name="인천")
    sailings = await client.get_domestic_ship_operations(
        departure_port_id=ports[0].port_id,
        departure_date="20260921",
    )
    schedules = await client.get_coastal_ferry_schedules(
        schedule_date="20260921", vessel_name="여객선명",
    )
```

- `search_ports()` → 국토교통부 `(TAGO) 국내선박운항정보`의 `GetPortList`
- `get_domestic_ship_operations()` → `GetShipOpratInfoList`
- `get_ferry_terminals()` → `GetPsnshipTrminlList`
- `get_ferry_ship_types()` → `GetShipKndList`

터미널 `GetPsnshipTrminlList`과 선박종류 `GetShipKndList`은 실제 성공 응답에서
`totalCount`·페이지 메타데이터 없이 전체 목록을 제공한다(2026-09-28 각 27/7행 확인).
이 두 operation의 명시적 정상 응답만 첫 호출로 끝내며, 항구 목록의 count 누락,
명시적 null, 페이지 메타데이터가 남은 count 누락, 중간 페이지의 count 소실은 오류다.
빈 목록도 count 없이 정상으로 추정하지 않는다. `totalCount`가 있으면 기존 페이지
예산·누적 행 수·식별자 중복 검증을 그대로 적용한다.
- `get_coastal_ferry_schedules()` → 한국해양교통안전공단 `운항 스케줄 정보`의
  `get-oprt-schd-info-v2`

기준정보 iterator는 provider의 `totalCount`와 누적 행 수가 같아질 때 종료합니다. 중간에
빈 페이지·변경된 `totalCount`·초과 행·중복 기준정보 식별자가 나타나거나 `max_pages`를 모두 채우면 불완전한
기준정보를 성공으로 저장하지 않도록 `KricServerError`를 발생시킵니다.

TAGO 운항정보의 제공 필드 오탈자인 `vihicleNm`은 원문 `raw`에 그대로 보존하고,
공개 모델에서는 `vessel_name`으로 제공합니다. 날짜·시각·요금·코드는 추정 변환하지 않습니다.
KOMSA의 선택 응답열 `filters`는 typed 모델의 필수 계약과 충돌할 수 있어 노출하지 않습니다.
운항 스케줄 API는 개발계정 기준 일일 100건으로 안내되므로, 운영 호출량은 승인 범위에 맞춰
소비 서비스에서 제한해야 합니다. 키·응답에 포함될 수 있는 민감한 값을 로그나 fixture에 남기지
마세요. KOMSA가 `153` (`NOT_FOUND_DATA`)를 반환하면 이는 해당 날짜·여객선의 빈 결과로
간주해 빈 tuple을 반환합니다.

## 공개 파일 데이터

해양수산부 `15121268` 항만가이드라인 위치 CSV도 `PortGuidelineFileClient`로 서비스키 없이
비동기 다운로드한다. 원문은 CP949 CSV이며 항구명·위도·경도·원본 위치 순서·선수방위를
`PortGuidelineLocation`으로 보존한다. `get_locations_to_rustfs()`를 사용하면 검증된 CSV를
공용 RustFS에 checksum 기반 key로 보관한 뒤 같은 bytes를 파싱한다. 이 점 자료는 항만 중심점으로
추정하지 않으므로, 소비자는 동일 항구명의 점을 표시하거나 명시적인 집계 규칙을 적용해야 한다.

API 키가 필요 없고 갱신 주기가 낮은 기준정보는 공개 파일을 우선 사용합니다. 현재
`KricFileClient.get_nationwide_station_info()`는 포털의 **전국 도시광역철도 역사정보**
(dataset `1294`, XLSX)를 인증키 없이 내려받아 `FileStationInfo`로 반환합니다.

```python
from kric import KricFileClient


async with KricFileClient() as client:
    stations = await client.get_nationwide_station_info()
    print(stations[0].station_name)
```

파일의 `철도운영기관명`, `운영노선`, `역 번호`는 표시값이며 Open API의 운영기관·노선·역
**코드로 추정하지 않습니다**. 원문 열은 `raw`에 보존합니다. 소비 서비스는 파일의
수정일/데이터 기준일을 기록하고 월 1회 또는 포털 수정 감지 시에만 재수집해야 합니다.
운행시각표·실시간성 있는 정보는 파일이 아닌 해당 Open API를 사용합니다.

인증 OpenAPI의 정확한 요청 코드는 자료실 게시물 `17`의 **역사 코드정보** 첨부 XLSX(파일 `1`)에서
가져옵니다. `get_station_codes()`와 `get_station_codes_to_rustfs()`는 각각 typed
`StationCodeInfo`와 원본 RustFS 보관을 제공한다. 이 파일의 `RAIL_OPR_ISTT_CD`, `LN_CD`,
`STIN_CD`만 인증 API 파라미터로 사용하며, 표시명·역 번호를 코드로 추정하지 않습니다.

```python
from kric import KricFileClient

async with KricFileClient() as client:
    codes = await client.get_station_codes()
    first = codes[0]
    print(first.rail_operator_code, first.line_code, first.station_code)
```

### 역사 편의시설 파일

시설마다 파일이 하나씩 있는 `…현황` 16개(엘리베이터, 에스컬레이터, 휠체어리프트, 무빙워크, 화장실, 수유실, 전동휠체어 충전,
휴대전화 충전, 고객센터, 교통약자 도우미, 유실물센터, 물품보관함, 무인민원발급기, ATM, 자전거 보관소, 환승주차장)를 읽습니다. 번호는
`STATION_AMENITY_DATASETS`에 있습니다.

```python
async with KricFileClient() as client:
    info = await client.get_dataset_info(dataset_id=941)      # 포털 상세 화면의 수정일
    toilets, download = await client.get_station_amenities(dataset_id=941)
```

- 정해진 때에만 수정일을 확인하고 바뀐 파일만 받습니다. 포털은 자동 반복 호출을 자제해 달라고 안내합니다.
- 파일의 `역 코드`는 Open API의 역 코드와 체계가 달라 `source_station_code`로만 줍니다. 역 연결은 소비 서비스가 정합니다.
- 파일에 없는 역은 시설이 없다는 뜻이 아니라 자료가 없다는 뜻입니다.
- `reference_date`는 행마다 다르고 날짜로 읽히지 않으면 `None`입니다(원문은 `reference_date_source`).
- 읽던 열이 사라지면 `KricSchemaDriftError`이고, 파일이 깨졌거나 역명이 있는 행이 하나도 없으면 `KricServerError`입니다.
- 파일 상태는 `StationAmenityFile`의 수로 확인합니다: 역명이 빈 행(`rows_without_station`), 운영기관이 빈 행(`rows_without_operator`),
  읽지 않은 다른 시트에만 있는 행(`rows_only_in_other_sheets`, 뒤 시트를 읽지 못했으면 `None`).
- `note`에는 담당자 이름이, `phone_number`에는 휴대전화 번호가 섞여 있습니다. 화면이나 공개 API에 그대로 내보내지 않습니다. `note`가
  "삭제"인 시설도 파일에 남아 있습니다.

다른 XLSX 파일은 `download_dataset()`과 `parse_xlsx_table()`로 먼저 원문 헤더·행을 안전하게
읽을 수 있습니다.
다운로드는 기본 10 MiB, XLSX 압축 해제 크기는 64 MiB, 첫 worksheet는 100,000행·256열로
제한합니다. 숫자 셀의 `0000` 형식과 `\\I000` 같은 이스케이프 접두사 형식은 표시 문자열로
보존하므로 역 번호의 선행 0·문자 접두사가 사라지지 않습니다.
다운로드 주소는 SSRF 방지를 위해 `https://data.kric.go.kr`으로만 제한합니다.
주입한 HTTP client가 redirect를 따르도록 설정돼도 공개 파일 요청은 redirect를 따르지 않습니다.

공용 RustFS에 파일 원문을 함께 보관하려면 S3 호환 `RustfsObjectStore`를 명시적으로 만들고
`download_dataset_to_rustfs()` 또는 `get_nationwide_station_info_to_rustfs()`를 사용합니다.
모든 저장 API는 `async`이며, 내부 boto3 호출은 worker thread로 넘겨 event loop를 막지 않습니다.
기본값은 HTTPS endpoint만 허용합니다. Manager가 관리하는 loopback RustFS처럼 TLS 종단이 없는
사설 host-network 연결은 위험을 이해한 소비자만 `allow_insecure_http=True`를 명시합니다.
store는 `async with`로 닫아 HTTP 연결 풀을 회수합니다.

```python
from kric import KricFileClient, RustfsObjectStore

async with RustfsObjectStore.from_s3_compatible_settings(
    endpoint_url="https://rustfs.internal.example",
    bucket="kor-travel-transport-raw",
    access_key_id="...",
    secret_access_key="...",
) as store:
    async with KricFileClient() as client:
        stations, stored = await client.get_nationwide_station_info_to_rustfs(store)
        print(stored.object_key, len(stations))
```

범용 `download_dataset_to_rustfs()` 객체 key는
`provider-raw/kric/dataset-<id>/operation-<id>/<sha256>`로 결정하며 원본 `Content-Type`을
보존한다. XLSX로 검증한 `get_nationwide_station_info_to_rustfs()`만 `.xlsx` suffix와 XLSX MIME
type을 사용한다. 동일 원문은 같은 key로 덮어써 재수집이 idempotent하며, DB·스케줄링 책임은
계속 소비 서비스에 있다.

실제 공개 파일 계약은 서비스키 없이 다음처럼 선택적으로 확인할 수 있습니다.

```bash
KRIC_LIVE_FILES=1 python -m pytest -m live tests/test_live_files.py -q
```

공공데이터포털 여객선 API의 승인·빈 결과 계약은 다음처럼 선택적으로 확인합니다. 테스트는
항구 1건과 당일 `코리아프라이드` 연안 스케줄 1건만 요청합니다. 다른 승인된 운항 선박을
검증하려면 `DATA_GO_KR_LIVE_MARITIME_VESSEL_NAME`을 지정하세요. 당일 스케줄이 없으면
실패가 아니라 skip으로 끝납니다.

```bash
DATA_GO_KR_LIVE_MARITIME=1 DATA_GO_KR_SERVICE_KEY="..." \
  python -m pytest -m live tests/test_live_maritime.py -q
```

신청 대상과 구현 순서는 [docs/implementation-plan.md](docs/implementation-plan.md)를 참고하세요.

## 공개 역사 파일의 편의시설

`FileStationInfo.facilities`와 `parse_station_file_facilities(raw)`는 dataset `1294`의
환승·유실물 취급·안전발판·스크린도어·승강장 연결 가운데 있다고 표시된 시설명을 제공합니다.
목록에 없는 시설은 없는 것일 수도, 알 수 없는 것일 수도 있습니다. 원문은 `raw`에 그대로 남습니다.

없음과 모름을 구분하려면 `parse_station_file_facility_states(raw)`를 씁니다. 다섯 시설을 항상 같은 순서로 주며
`available`은 있음 `True`, 없음 `False`, 모름 `None`입니다. 2026-12-22 파일(1,108행)의 표기는 다음과 같습니다.

| 열 | 있음 | 없음 | 빈칸(모름) |
|---|---|---|---|
| 환승역 여부 | `가능` 183, `O` 107 | `불가능` 617 | 201 |
| 유실물 취급여부 | `있음` 134 | `없음` 951, `X` 1 | 22 |
| 안전발판 유무 | `있음` 381 | `없음` 668, `X` 1 | 58 |
| 스크린도어 설치유무 | `있음` 1,089, `O` 1 | `없음` 5 | 13 |
| 승강장 연결여부 | `있음` 525 | `없음` 284, `X` 1 | 298 |

환승의 `O`는 모두 서울교통공사 역이고 107곳 모두 `환승노선명`이 채워져 있습니다. 같은 회사의 환승역이 아닌 역은
`X`가 아니라 빈칸이라 모름으로 둡니다. `O`/`X`는 한 쌍의 표기로 보고, 표에 없는 조합(환승역 여부 `X`, 유실물·안전발판·
승강장 연결 `O`, 스크린도어 `X`)에도 같은 뜻으로 확장해 적용합니다. `Y`·`N`·소문자·`○`는 파일에 없으므로 나타나면 모름입니다.

## 2026-11-01 — 막차 안내 script와 파서 버전

신평역 실제 HTML의 출발 span 안에 막차 안내 JavaScript가 포함되어 있었다. DOM 글자 추출은 script/style 본문을 제외하고 실행하지 않는다. 시간·행선지·역·요일 검증을 완화하지 않으며 실제 원문은 별도 보존한다. `HUMETRO_PARSER_REVISION`은 소비자의 수정 전 파서 실패와 수정 후 한 번의 재시도를 구분한다. 인증·호출 제한 보호와 정상본 재사용은 소비자가 유지한다. WSL 248개·mypy 통과다.


## 2026-11-02 — 시간표 행선지 범례

부산 3·4호선 등의 일부 방향은 출발 span의 접근성 글자를 `행22분 출발`처럼 반환하고 행선지는 같은 페이지의 course-mark 범례에만 제공한다. 정확한 course-mark 번호가 같은 유일한 범례 이름을 읽고, 해당 페이지 역 선택지에서 이름이 유일하게 일치할 때만 종점 코드를 연결한다. 방향 순서·인접역·임의 이름 매핑은 쓰지 않는다. 범례 부재·충돌·잘못된 시각과 다중 course 번호는 오류로 남긴다.

실제 망미·고촌의 양방향 네 원문에서 세 요일과 종점 코드 연결을 확인했다. WSL254개 통과·live2개 제외·커버리지93.15%(해당 모듈100%)·mypy 통과다. parser_revision을20261102-course-legend로 갱신하며 소비자가 구 파서 실패만 한 번 복구한다. 실제 운영 저장 수용은 소비자 배포에서 확인한다.


## 2026-11-02 — KRIC와 공식 웹의 연장 구간 코드 차이

KRIC BS/1/195~199(다대포해수욕장·다대포항·낫개·신장림·장림)은 공식 웹 선택지95~99와 역명이 정확히 일치한다. get_station_page_for_kric는 이 확인된5개 코드만 조회 시 연결하고 원래 KRIC 코드를 station_code에, 웹 코드를 source_station_code에 보존한다. 종점 코드도 같은 공식 참조 체계로 반환한다. 임의 정수 변환·선행0 제거·이름/거리 추정은 하지 않는다. 기존 native get_station_page 계약과 한 번 조회의 HTTP 예산은 유지한다.

실제 KRIC195 조회는 웹95/다대포해수욕장으로 확인됐고 제공 방향1의 토요일160·평일169·휴일154행을 읽었다. 제공하지 않는 방향은 만들지 않는다. WSL261개·live2개 제외·전체93.18%/모듈100%·mypy 통과다. 소비자의 저장 수용은 별도 운영 검증이다.


## 2026-11-09 — KRIC 일반철도·KTX 공개 목록

`KricGeneralStationClient.get_general_stations()`는 KRIC 공개 역 정보의 일반철도·KTX 모든 페이지를 확인합니다. 총수·페이지·정렬 영수증이 일치하지 않으면 오류이며 기존 API 코드와 합치지 않습니다. KRIC이 제공한 코레일 상세 링크의 `stationSeq`가 같은 공식 역 안내만 연결하고 좌표는 해당 안내의 검증된 공개 좌표를 사용합니다. 역명만으로 서로 다른 제공자 코드를 병합하지 않습니다. 일반철도 분류는 권역, KTX 분류는 노선이며 실제 열차 순서가 아닙니다. 좌표 미제공은 `None`입니다.

호출은 키 없이 HTTPS 공개 자료만 사용하며 기본1초 간격·재시도0·응답1MiB 상한입니다. 선택 `before_request` 콜백은 KRIC와 연결된 코레일의 각 HTTP 요청 직전에 실행되며 예외를 그대로 전달합니다. 소비자는 수집 소유권을 회수한 뒤 다음 요청을 막을 수 있습니다.

WSL/Docker Python3.12에서 각각291개·live2개 제외·커버리지93.83%, mypy12파일 통과입니다. 별도 실제 공개 조회는 일반323행·KTX74행을 공식 연결 ID로 합쳐358역, 좌표198역을 확인했습니다. 전주·순천·익산·안동의 공식 연결/좌표를 확인했으며 Transport의 DB 저장과 운영 수용은 별도입니다.

## 연안여객선 운항과 내일 예보

```python
from kric import DataGoKrMaritimeClient

async with DataGoKrMaritimeClient(service_key) as client:
    routes = await client.get_coastal_ferry_routes()
    statuses = await client.get_coastal_ferry_statuses(schedule_date=today)
    schedules = await client.get_coastal_ferry_schedules(schedule_date=today, vessel_name=name)
    specs = await client.get_coastal_ferry_specs(vessel_name=name)
    forecasts = await client.get_coastal_ferry_forecasts(forecast_date=tomorrow)
```

`service_key`는 공공데이터포털 키이며 서비스별 활용 승인이 필요하다.
날짜는 `date` 또는 YYYYMMDD 문자열이다. 각 호출은 한 페이지의 튜플을 반환한다.
예보는 상세가 기본이고 `detailed=False`는 기본 예보를 선택한다.
항로·상태·제원·스케줄·예보는 요청 행 수를 넘거나 제공된 전체 건수와 페이지 위치로 계산한 행 수가 실제 행 수와 다르면 `KricServerError`를 낸다.
자료 없음(153·SC001)과 함께 양수 건수나 실제 항목을 받으면 빈 목록으로 처리하지 않고 오류를 알린다.
두 예보의 선택 코드도 문자열로 보존하며 숫자에서 선행 0을 추정하지 않는다.
[호출 조건과 실측 기록](docs/implementation-plan.md#연안여객선-확장)을 참조한다.
