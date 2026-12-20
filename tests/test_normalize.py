"""§4.3 の正規化。異常系の書き方の揺れを1つずつ確かめる。"""
import datetime as dt

import pytest

from case_board.config import Field
from case_board.normalize import Problem, normalize, parse_date, parse_month, parse_yen

YEN = Field("y", "額", "int_yen")
DATE = Field("d", "日", "date")


@pytest.mark.parametrize("raw,want", [
    ("1,200,000", 1200000), ("¥1,200,000", 1200000), ("￥1,200,000", 1200000), ("1200000円", 1200000),
    ("1,200,000円", 1200000), ("120万", 1200000), ("120万円", 1200000), ("1.2万", 12000), ("１２０万", 1200000),
    ("１，２００，０００円", 1200000), (1200000, 1200000), (1200000.0, 1200000), ("0", 0), (" 500 ", 500),
])
def test_yen_ok(raw, want):
    v = parse_yen(raw)
    assert v == want and type(v) is int


@pytest.mark.parametrize("raw", ["約100万", "100万〜", "100万程度", "-500", "−500", "▲500", "12.5", "1.23456万",
                                 "百万", "abc", 1200.5, -3, True])
def test_yen_held(raw):
    with pytest.raises(Problem):
        parse_yen(raw)


@pytest.mark.parametrize("raw,want", [
    ("2026/1/5", "2026-01-05"), ("2026-01-05", "2026-01-05"), ("2026年1月5日", "2026-01-05"),
    ("２０２６／１／５", "2026-01-05"), ("R8.1.5", "2026-01-05"), ("r8/1/5", "2026-01-05"),
    ("令和8年1月5日", "2026-01-05"), ("令和元年5月1日", "2019-05-01"),
    (dt.datetime(2026, 1, 5, 0, 0), "2026-01-05"), (dt.date(2026, 1, 5), "2026-01-05"),
    (46027, "2026-01-05"), ("2026-01-05 00:00:00", "2026-01-05"),
])
def test_date_ok(raw, want):
    assert parse_date(raw).isoformat() == want


@pytest.mark.parametrize("raw", ["1月5日", "1/5", "2026/2/30", "2026/13/1", "H30.1.5", "平成30年1月5日", "来週", 46027.5])
def test_date_held(raw):
    with pytest.raises(Problem):
        parse_date(raw)


def test_date_messages_say_what_and_how():
    with pytest.raises(Problem) as e:
        parse_date("1月5日")
    assert "年がありません" in e.value.what and "年も書いて" in e.value.fix
    with pytest.raises(Problem) as e:
        parse_date("2026/2/30")
    assert "ありえない" in e.value.what


@pytest.mark.parametrize("raw,want", [("2026/1", "2026-01"), ("2026-01", "2026-01"), ("2026年1月", "2026-01"),
                                      (dt.datetime(2026, 1, 20), "2026-01"), ("2026/1/20", "2026-01"),
                                      ("令和8年2月", "2026-02")])
def test_month_ok(raw, want):
    assert parse_month(raw) == want


@pytest.mark.parametrize("raw", ["2026/13", "1月", "そのうち"])
def test_month_held(raw):
    with pytest.raises(Problem):
        parse_month(raw)


def test_text_keeps_original_characters_and_choice_matches_width():
    t = Field("t", "名", "text", max_len=5)
    assert normalize(t, "  ＡＢＣ  ") == "ＡＢＣ"  # text は NFKC をかけない
    with pytest.raises(Problem):
        normalize(t, "123456")
    ch = Field("c", "区", "choice", choices=("A 1", "B"))
    assert normalize(ch, "Ａ１") == "A 1"
    with pytest.raises(Problem):
        normalize(ch, "C")
    key = Field("k", "番", "key", required=True)
    assert normalize(key, "Ａ－００１") == "A-001"
    assert normalize(key, 12.0) == "12"
    with pytest.raises(Problem):
        normalize(key, "  ")


def test_owner_matches_login_or_display_name():
    o = Field("o", "人", "owner", required=True)
    owners = {"sato": "sato", "佐藤一郎": "sato"}
    assert normalize(o, "佐藤 一郎", owners=owners) == "sato"
    assert normalize(o, "SATO", owners=owners) == "sato"
    with pytest.raises(Problem):
        normalize(o, "だれか", owners=owners)


# ---- 上限・桁区切り・令和の範囲(レビューの指摘) ----
@pytest.mark.parametrize("raw,want", [
    (10**12, 10**12), ("1000000000000", 10**12), ("1,000,000,000,000円", 10**12), ("1億万", None),
    ("100000000万", 10**12), (float(10**12), 10**12), ("0001200", 1200), ("1,200万", 12000000),
])
def test_yen_upper_bound_inclusive(raw, want):
    if want is None:
        with pytest.raises(Problem):
            parse_yen(raw)
    else:
        assert parse_yen(raw) == want


@pytest.mark.parametrize("raw", [10**12 + 1, 10**20, 2**62, "99999999999999999999", "1000000000001", 1e20,
                                 "100000001万", "1" * 5000])
def test_yen_over_one_trillion_is_held(raw):
    with pytest.raises(Problem, match="1兆円"):
        parse_yen(raw)


@pytest.mark.parametrize("raw", ["1,2,3", "12,34,5円", "1,20", "1200,000", ",100", "100,", "１，２，３", "1,2万"])
def test_yen_comma_only_in_three_digit_groups(raw):
    with pytest.raises(Problem, match="カンマ"):
        parse_yen(raw)


@pytest.mark.parametrize("raw", ["R1.1.1", "R1.4.30", "令和元年4月30日", "R0.12.1", "令和0年5月1日", "R元.4.1"])
def test_date_before_reiwa_start_is_held(raw):
    with pytest.raises(Problem, match="令和"):
        parse_date(raw)


@pytest.mark.parametrize("raw,want", [("R1.5.1", dt.date(2019, 5, 1)), ("令和元年5月1日", dt.date(2019, 5, 1)),
                                      ("R元.5.1", dt.date(2019, 5, 1)), ("R2.1.1", dt.date(2020, 1, 1))])
def test_date_reiwa_from_may_2019(raw, want):
    assert parse_date(raw) == want


def test_month_before_reiwa_start_is_held():
    assert parse_month("R1/5") == "2019-05" and parse_month("令和元年5月") == "2019-05"
    for raw in ("R1/4", "令和元年4月", "R0/12"):
        with pytest.raises(Problem, match="令和"):
            parse_month(raw)
