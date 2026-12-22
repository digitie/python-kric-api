import pytest

from kric import StationFileFacility, parse_station_file_facilities, parse_station_file_facility_states
from kric.files import parse_nationwide_station_info_row


def test_file_facilities_preserve_explicit_positive_flags_without_changing_raw():
    raw = {"철도운영기관명": "공항철도", "운영노선": "공항철도선", "역 번호": "A01", "역명(한글)": "서울역",
        "환승역 여부": "가능", "스크린도어 설치유무": "있음", "유실물 취급여부": "없음", "안전발판 유무": None,
        "승강장 연결여부": "있음", "역사 전화번호": "032-745-7400"}
    parsed = parse_nationwide_station_info_row(raw)
    assert parsed.facilities == ("환승 가능", "스크린도어", "승강장 연결")
    assert parsed.raw == raw
    assert parsed.station_phone_number == "032-745-7400"
    assert parse_station_file_facilities(raw) == parsed.facilities


@pytest.mark.parametrize("value", [None, "", "없음", "불가능", "알수없음", "Y", "가능", True, 1])
def test_unknown_or_negative_values_are_not_reported_as_present(value):
    assert parse_station_file_facilities({"스크린도어 설치유무": value}) == ()


def test_trimmed_verified_positive_values_are_supported():
    assert parse_station_file_facilities({"안전발판 유무": " 있음 "}) == ("안전발판",)


def test_seoul_metro_o_mark_means_transfer_station():
    """공개 파일의 서울교통공사 1호선 시청역 표기."""
    raw = {"철도운영기관명": "서울교통공사", "운영노선": "1호선", "역 번호": "0151", "역명(한글)": "시청",
        "환승역 여부": "O", "환승노선명": "2호선", "유실물 취급여부": "있음", "안전발판 유무": "있음",
        "스크린도어 설치유무": "있음", "승강장 연결여부": None}
    parsed = parse_nationwide_station_info_row(raw)
    assert parsed.facilities == ("환승 가능", "유실물 취급", "안전발판", "스크린도어")
    assert parsed.raw == raw
    assert parse_station_file_facility_states(parsed.raw) == (
        StationFileFacility("transfer", "환승 가능", True, "O"),
        StationFileFacility("lost_and_found", "유실물 취급", True, "있음"),
        StationFileFacility("safety_step", "안전발판", True, "있음"),
        StationFileFacility("screen_door", "스크린도어", True, "있음"),
        StationFileFacility("platform_connection", "승강장 연결", None, None),
    )


def test_gtx_x_mark_means_absent():
    """공개 파일의 GTX-A 구성역 표기. 환승역 여부만 다른 역과 같은 말을 쓴다."""
    states = parse_station_file_facility_states({"환승역 여부": "가능", "유실물 취급여부": "X", "안전발판 유무": "X",
        "스크린도어 설치유무": "O", "승강장 연결여부": "X"})
    assert [state.available for state in states] == [True, False, False, True, False]


COLUMNS = ("환승역 여부", "유실물 취급여부", "안전발판 유무", "스크린도어 설치유무", "승강장 연결여부")


@pytest.mark.parametrize("value", [None, "", " ", "Y", "N", "y", "n", "o", "x", "0", "○", "×", "예", "아니오",
                                   "해당없음", "-", "Ｏ", True, 1])
def test_values_not_seen_in_the_file_stay_unknown(value):
    states = parse_station_file_facility_states(dict.fromkeys(COLUMNS, value))
    assert [state.available for state in states] == [None] * 5
    assert parse_station_file_facilities(dict.fromkeys(COLUMNS, value)) == ()


def test_words_of_another_column_stay_unknown_and_spaces_are_trimmed():
    states = parse_station_file_facility_states({"환승역 여부": "있음", "유실물 취급여부": "가능", "안전발판 유무": " X ",
        "스크린도어 설치유무": "불가능"})
    assert [(state.available, state.source_value) for state in states] == [
        (None, "있음"), (None, "가능"), (False, "X"), (None, "불가능"), (None, None)]


@pytest.mark.parametrize(("column", "code", "word_present", "word_absent"), [
    ("환승역 여부", "transfer", "가능", "불가능"),
    ("유실물 취급여부", "lost_and_found", "있음", "없음"),
    ("안전발판 유무", "safety_step", "있음", "없음"),
    ("스크린도어 설치유무", "screen_door", "있음", "없음"),
    ("승강장 연결여부", "platform_connection", "있음", "없음"),
])
def test_each_column_reads_both_present_and_both_absent_marks(column, code, word_present, word_absent):
    for value, expected in ((word_present, True), ("O", True), (word_absent, False), ("X", False)):
        states = {state.code: state.available for state in parse_station_file_facility_states({column: value})}
        assert states.pop(code) is expected
        assert set(states.values()) == {None}
        assert bool(parse_station_file_facilities({column: value})) is expected
