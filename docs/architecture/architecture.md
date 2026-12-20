# 구조

이 저장소는 KRIC 중심의 철도 자료와 기존 해양 교통 provider 라이브러리를 제공한다.
코레일 공개 역 안내는 `KorailPublicClient`로 분리하고 [계약](../korail-public-station-guide.md)을 따른다. 공개 API 요청과 파일 자료의 원시 응답을
검증·파싱해 typed model로 만들고, 소비 서비스가 이를 저장·분석하도록 한다.

```text
KRIC Open API ─┐
               ├─ client/files → parse → models → 소비자
KRIC 공개 파일 ─┘                              └─ kor-travel-transport
```

API 응답은 JSON/XML 형식이 확인된 뒤 한 곳에서 정규화한다. 공개 파일은 형식(CSV/XLSX 등)과
갱신 시각을 명시적으로 기록한다. 두 원본을 암묵적으로 결합하지 않는다. 공개 파일을 장기
보관해야 하면 `RustfsObjectStore`의 S3 호환 async API로 원문 바이트와 SHA-256을 함께
보관한다. HTTPS endpoint를 기본으로 요구하며 loopback private RustFS의 평문 HTTP는 호출자가
명시적으로 opt-in해야 한다. 이 저장소는 RustFS endpoint·bucket·비밀키를 자동으로 읽지 않고 호출자가 명시적으로
전달하므로 provider와 운영 환경의 비밀값 소유 경계를 섞지 않는다.

## 부산교통공사 시간표

공식 HTML은 별도 `HumetroClient`와 bounded 파서로 처리한다. KRIC 인증키·오류 코드와 섞지 않는다. 한 요청은 한 방향이며 HTTP 예산·24시간 저장·양방향 원자 반영은 소비자에 둔다. 분 단위 원문과 자정 이후 서비스 시각을 함께 보존한다.

## 연안여객선

`DataGoKrMaritimeClient`가 공단 항로·스케줄·상태·제원의 `items.item`과 예보의
`dataList`를 구분한다. 키 전송은 고정 HTTPS 경로로 제한한다. 예보 전용 오류와 빈 자료를
구분하고 기본 예보로 자동 대체하지 않는다. 운항 연결은 면허항로·운항항로·여객선 코드와
일자·출항시각을 대조하고 기항지별 반복 행을 유지한다. 배치와 저장은 소비자가 맡는다.
