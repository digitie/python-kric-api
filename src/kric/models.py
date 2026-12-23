"""KRIC 응답을 원시 코드와 순서를 보존해 표현하는 공개 모델."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping


class ServiceDayCode(StrEnum):
    """KRIC 시간표의 공식 요일 코드."""

    SATURDAY = "7"
    WEEKDAY = "8"
    HOLIDAY = "9"


def _freeze_raw(value: Mapping[str, str | None]) -> Mapping[str, str | None]:
    return MappingProxyType(dict(value))


@dataclass(frozen=True, slots=True)
class StationInfo:
    """역 위치·명칭·주소 정보. map coordinate의 CRS는 제공자가 명시하기 전까지 변환하지 않는다."""

    rail_operator_code: str | None
    line_code: str | None
    station_code: str | None
    station_name: str | None
    lot_address: str | None
    road_address: str | None
    latitude: float | None
    longitude: float | None
    map_x: str | None
    map_y: str | None
    administrative_zone_code: str | None
    english_name: str | None
    romanized_name: str | None
    japanese_name: str | None
    simplified_chinese_name: str | None
    traditional_chinese_name: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class SubwayRouteStop:
    """도시철도 노선 구성의 역 한 건. 같은 역의 반복도 노선 계약상 보존한다."""

    metro_area_code: str | None
    rail_operator_code: str | None
    line_code: str | None
    route_code: str | None
    route_name: str | None
    station_code: str | None
    station_name: str | None
    station_sequence: int | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class StationTimetableEntry:
    """역 기준 시간표. 시각은 KRIC 원문 문자열이며 서비스 날짜를 추정하지 않는다."""

    rail_operator_code: str | None
    line_code: str | None
    station_code: str | None
    day_code: ServiceDayCode | str | None
    day_name: str | None
    arrival_time: str | None
    departure_time: str | None
    origin_station_code: str | None
    terminal_station_code: str | None
    train_number: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class SubwayTimetableEntry:
    """열차별 도시철도 시간표. 시각 형식은 실제 provider fixture가 확정할 때까지 원문으로 둔다."""

    rail_operator_code: str | None
    line_code: str | None
    station_code: str | None
    day_code: ServiceDayCode | str | None
    day_name: str | None
    arrival_time: str | None
    departure_time: str | None
    train_number: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class StationFacility:
    """역 편의시설 원시 항목. 공개 상세 문서가 확정하지 않은 필드는 보존해 제공한다."""

    rail_operator_code: str | None
    line_code: str | None
    station_code: str | None
    values: Mapping[str, str | None]

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", _freeze_raw(self.values))


@dataclass(frozen=True, slots=True)
class StationFileFacility:
    """역사정보 파일(dataset 1294)의 시설 표시 하나.

    `available`은 True 있음, False 원천이 없다고 표시, None 빈칸이거나 뜻이 확인되지 않은 표기다.
    """

    code: str
    name: str
    available: bool | None
    source_value: str | None


@dataclass(frozen=True, slots=True)
class FileStationInfo:
    """공개 XLSX 역사정보 한 건.

    파일의 운영기관명·운영노선·역 번호는 Open API의 코드 필드와 별개다. 제공자가
    코드라고 명시하지 않은 표시값을 API 식별자로 추정하지 않는다.
    위경도 범위 밖 좌표는 두 typed 값을 None으로 반환하며 원본은 raw에 보존한다.
    """

    rail_operator_name: str | None
    operating_line_name: str | None
    station_type: str | None
    station_number: str | None
    station_name: str | None
    english_name: str | None
    romanized_name: str | None
    japanese_name: str | None
    simplified_chinese_name: str | None
    traditional_chinese_name: str | None
    sub_station_name: str | None
    longitude: float | None
    latitude: float | None
    lot_address: str | None
    road_address: str | None
    station_phone_number: str | None
    data_reference_date: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)
    facilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class StationCodeInfo:
    """레일포털 자료실의 역사 코드 파일 한 행.

    표시명과 달리 이 파일의 세 코드 필드는 KRIC 인증 OpenAPI의 요청 식별자다. 소비자는
    역명으로 코드를 추정하지 않고 이 원문을 기준으로 단건 상세·시간표 요청을 만든다.
    """

    rail_operator_code: str | None
    rail_operator_name: str | None
    line_code: str | None
    line_name: str | None
    station_code: str | None
    station_name: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class KricFileDownload:
    """인증키 없이 내려받은 KRIC 공개 파일과 출처 식별자."""

    dataset_id: int
    operation: int
    source_url: str
    content_type: str | None
    content: bytes = field(repr=False)
    content_disposition: str | None = None
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class DomesticFerryPort:
    """TAGO 국내선박운항정보의 출항·도착 항구 식별자."""

    port_id: str | None
    port_name: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class PortGuidelineLocation:
    """해양수산부 항만가이드라인 공개 CSV의 항구 위치 한 점.

    이 자료의 점들은 항만 중심점이라고 문서화되어 있지 않다. 소비자는 같은 항구명의
    점들을 필요에 맞게 표시하거나 집계하되, 원본 순서와 선수방위 값을 잃지 않는다.
    """

    table_kind: str | None
    row_kind: str | None
    position_order: str | None
    port_name: str | None
    latitude: float | None
    longitude: float | None
    heading: str | None
    registered_at: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class PortCall:
    """KOMSA 기항지. TAGO 항구 코드와 별개인 코드·행정구역을 보존한다."""

    port_code: str
    port_name: str
    province_code: str | None
    province_name: str | None
    district_name: str | None
    latitude: float | None
    longitude: float | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class FerryTerminal:
    """TAGO 여객선 터미널 기준정보."""

    terminal_id: str | None
    terminal_name: str | None
    address: str | None
    telephone: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class FerryShipType:
    """TAGO 여객선 종류 기준정보."""

    ship_type_id: str | None
    ship_type_name: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class DomesticShipOperation:
    """출항 항구·계획일 기준의 국내 여객선 운항 계획. 시각과 요금은 원문 문자열이다."""

    vessel_name: str | None
    departure_port_name: str | None
    arrival_port_name: str | None
    departure_planned_time: str | None
    arrival_planned_time: str | None
    fare: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class CoastalFerrySchedule:
    """KOMSA 연안여객선 운항 스케줄. 날짜·시각·코드는 제공 원문을 보존한다."""

    schedule_date: str | None
    departure_time: str | None
    vessel_code: str | None
    vessel_name: str | None
    departure_port_code: str | None
    departure_port_name: str | None
    destination_port_code: str | None
    destination_port_name: str | None
    licensed_route_code: str | None
    licensed_route_name: str | None
    operating_route_code: str | None
    operating_route_name: str | None
    direction_code: str | None
    direction_name: str | None
    operation_type_code: str | None
    operation_type_name: str | None
    operation_status_code: str | None
    operation_status_name: str | None
    control_reason_code: str | None
    control_reason_name: str | None
    non_operation_reason_code: str | None
    non_operation_reason_name: str | None
    vessel_number: str | None
    cancellation_other_reason: str | None
    route_category_code: str | None
    route_category_name: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class KricFileTable:
    """공개 XLSX 첫 worksheet의 헤더와 원문 행."""

    worksheet_title: str
    headers: tuple[str, ...]
    rows: tuple[Mapping[str, str | None], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(_freeze_raw(row) for row in self.rows))


@dataclass(frozen=True, slots=True)
class KricFileDatasetInfo:
    """포털의 공개 파일 상세 화면에 적힌 제목과 날짜. 수정일이 그대로면 파일을 다시 받을 필요가 없다."""

    dataset_id: int
    title: str
    registered_on: date
    modified_on: date


@dataclass(frozen=True, slots=True)
class StationAmenity:
    """역사 편의시설 파일의 한 행.

    표시값은 원문 문자열이다. `source_station_code`는 파일의 역 코드이고 Open API의 역 코드와 체계가 다르다.
    `reference_date`는 날짜로 읽히지 않으면 None이고 원문은 `reference_date_source`에 남는다.
    """

    dataset_id: int
    amenity_code: str
    operator_name: str | None
    line_name: str | None
    station_name: str
    operator_code: str | None = None
    line_code: str | None = None
    source_station_code: str | None = None
    management_number: str | None = None
    facility_name: str | None = None
    kind: str | None = None
    ground: str | None = None
    floor: str | None = None
    exit_number: str | None = None
    location: str | None = None
    end_ground: str | None = None
    end_floor: str | None = None
    end_location: str | None = None
    direction: str | None = None
    gate: str | None = None
    quantity: str | None = None
    capacity: str | None = None
    operating_hours: str | None = None
    fee: str | None = None
    phone_number: str | None = None
    operation_status: str | None = None
    note: str | None = None
    reference_date: date | None = None
    reference_date_source: str | None = None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", _freeze_raw(self.raw))


@dataclass(frozen=True, slots=True)
class StationAmenityFile:
    """시설 파일 하나. 목록에 없는 역은 시설이 없다는 뜻이 아니라 자료가 없다는 뜻이다."""

    dataset_id: int
    amenity_code: str
    amenity_name: str
    worksheet_title: str
    rows: tuple[StationAmenity, ...]
    #: 역명이 비어 `rows`에 넣지 못한 행.
    rows_without_station: int = 0
    #: `rows` 가운데 운영기관이 빈 행. 역을 정하기 어렵다.
    rows_without_operator: int = 0
    #: 읽지 않은 다른 자료 시트에만 있는 행(역마다 행 수를 견준다). 0보다 크면 첫 시트에 빠진 자료가 있을 수 있다. 뒤 시트를 읽지 못했으면 None이다.
    rows_only_in_other_sheets: int | None = 0


@dataclass(frozen=True, slots=True)
class CoastalFerryRoute:
    """KOMSA 운항항로와 방향별 거리·시간."""

    licensed_route_code: str | None
    operating_route_code: str | None
    operating_route_name: str | None
    route_category_code: str | None
    route_category_name: str | None
    forward_minutes: str | None
    reverse_minutes: str | None
    forward_distance_km: str | None
    reverse_distance_km: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class CoastalFerryStatus:
    """KOMSA 기항지별 운항상태. 상태변경시각은 실제 도착시각과 구분한다."""

    schedule_date: str | None
    departure_time: str | None
    vessel_code: str | None
    vessel_name: str | None
    licensed_route_code: str | None
    licensed_route_name: str | None
    operating_route_code: str | None
    operating_route_name: str | None
    direction_code: str | None
    direction_name: str | None
    operation_status_code: str | None
    operation_status_name: str | None
    status_changed_at: str | None
    port_code: str | None
    port_name: str | None
    embarked_count: str | None
    disembarked_count: str | None
    vessel_number: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class CoastalFerrySpec:
    """KOMSA 여객선 제원. 선종만으로 차량 선적 가능 여부를 추정하지 않는다."""

    vessel_code: str | None
    vessel_name: str | None
    vessel_number: str | None
    operator_name: str | None
    gross_tonnage: str | None
    length: str | None
    width: str | None
    depth: str | None
    passenger_capacity: str | None
    vessel_type_code: str | None
    vessel_type_name: str | None
    speed: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class CoastalFerryForecast:
    """KOMSA 내일 운항예보. 통제·비운항·대기지연과 검토 여부를 원문으로 보존한다."""

    forecast_date: str | None
    departure_time: str | None
    vessel_code: str | None
    vessel_name: str | None
    branch_code: str | None
    branch_name: str | None
    licensed_route_code: str | None
    licensed_route_name: str | None
    operating_route_code: str | None
    operating_route_name: str | None
    departure_port_code: str | None
    departure_port_name: str | None
    operation_type_code: str | None
    operation_type_name: str | None
    control_reason_code: str | None
    control_reason_name: str | None
    non_operation_reason_code: str | None
    non_operation_reason_name: str | None
    delay_reason_code: str | None
    delay_reason_name: str | None
    operation_flag: str | None
    delay_flag: str | None
    review_flag: str | None
    cancellation_flag: str | None
    non_operation_flag: str | None
    port_name: str | None
    remarks: str | None
    direction_code: str | None
    route_category_code: str | None
    raw: Mapping[str, str | None] = field(default_factory=dict, repr=False)
