"""§8 朝の一覧・§9 集計・§10 書き出し。C08〜C11。正解は手で数えた値(ツールの結果から作らない)。"""
import datetime as dt

import pytest
from conftest import row, seed
from openpyxl import load_workbook

from case_board.board import CLI_READER
from case_board.errors import BoardError


@pytest.fixture
def morning_board(board, u, tmp_path, clock):
    # 取り込みの日(status が変わった日)は 2026-01-05
    seed(board, u["admin"], tmp_path, [
        row("M-1", subject="一", due="2026/1/18"),
        row("M-2", subject="二", due="2026/1/19"),
        row("M-3", subject="三", due="2026/1/22"),
        row("M-4", subject="四", due="2026/1/23"),
        row("M-5", subject="五", due=None),
        row("M-6", subject="六", due="2026/1/1", stage="完了"),
        row("M-7", subject="七", due="2026/1/10", rep="staff2"),
    ])
    clock.advance(days=5)  # 2026-01-10 に M-4 の status を変える
    board.change_status(u["staff1"], "M-4", 1, "見積済")
    return board


def test_C08_morning_boundaries(morning_board, u):
    m = morning_board.morning(u["viewer1"], dt.date(2026, 1, 19))
    assert m["today"] == "2026-01-19"
    g = {x["owner"]: x for x in m["groups"]}
    assert list(g) == ["staff1", "staff2"]
    items = {i["case_no"]: i for i in g["staff1"]["items"]}
    assert [i["case_no"] for i in g["staff1"]["items"]] == ["M-1", "M-2", "M-3", "M-5"]  # 期日順、空は後ろ
    assert items["M-1"]["kinds"] == ["overdue", "stale"] and items["M-1"]["days_over"] == 1
    assert items["M-2"]["kinds"] == ["approaching", "stale"] and items["M-2"]["days_left"] == 0
    assert items["M-3"]["kinds"] == ["approaching", "stale"] and items["M-3"]["days_left"] == 3
    assert items["M-5"]["kinds"] == ["stale"] and items["M-5"]["stale_for"] == 14   # ちょうど14日
    assert "M-4" not in items   # 期日まで4日・status を変えて9日 → どれにも当たらない
    assert "M-6" not in items   # 終わりの status は外す
    assert g["staff2"]["items"][0]["kinds"] == ["overdue", "stale"]
    assert m["counts"] == {"overdue": 2, "approaching": 2, "stale": 5}


def test_C08_uses_only_the_given_date(morning_board, u, clock):
    clock.advance(days=300)  # 今の時刻を動かしても、結果は基準日だけで決まる
    m = morning_board.morning(u["viewer1"], dt.date(2026, 1, 18))
    items = {i["case_no"]: i for g in m["groups"] for i in g["items"]}
    assert all("stale" not in i["kinds"] for i in items.values())  # 13日 → まだ止まったままではない
    assert items["M-1"]["kinds"] == ["approaching"] and items["M-1"]["days_left"] == 0
    assert set(items) == {"M-1", "M-2", "M-7"}
    with pytest.raises(BoardError):
        morning_board.morning(u["viewer1"], "2026-01-18")


def test_C09_outbox_drafts_overwrite_without_duplicates(morning_board, u):
    b = morning_board
    today = dt.date(2026, 1, 19)
    p1 = b.write_outbox(u["viewer1"], today)
    p2 = b.write_outbox(u["viewer1"], today)
    d = b.data_dir / "outbox" / "2026-01-19"
    assert p1 == p2 and sorted(x.name for x in d.iterdir()) == ["staff1.txt", "staff2.txt"]
    text = (d / "staff1.txt").read_text(encoding="utf-8")
    assert "鈴木 花子 さん" in text and "下書き" in text and "送るのは人" in text
    assert "- M-1 一 / 納期 2026-01-18(1日過ぎ)" in text
    assert "M-2 二 / 納期 2026-01-19(今日)" in text and "M-3 三 / 納期 2026-01-22(あと3日)" in text
    assert "@" not in text  # 宛先は書かない
    assert text.count("M-1 一") == 2  # 過ぎた・止まったまま の2つの見出しに載る
    b.change_status(u["staff2"], "M-7", 1, "失注")
    b.write_outbox(u["viewer1"], today)
    assert sorted(x.name for x in d.iterdir()) == ["staff1.txt"]


@pytest.fixture
def sum_board(board, u, tmp_path):
    seed(board, u["admin"], tmp_path, [
        row("S-1", stage="引合", rep="staff1", yen=1000, month="2026/1"),
        row("S-2", stage="引合", rep="staff2", yen=2000, month="2026/2"),
        row("S-3", stage="見積済", rep="staff1", yen=None, month="2026/1"),
        row("S-4", stage="受注", rep="lead1", yen=5000, month=None),
        row("S-5", stage="失注", rep="staff1", yen=300, month="2026年2月"),
    ])
    return board


def test_C10_summary_matches_hand_counted_truth(sum_board, u):
    s = sum_board.summary(u["viewer1"])
    assert s["total"] == {"count": 5, "amount": 8300}
    assert [(x["key"], x["count"], x["amount"]) for x in s["by_status"]] == [
        ("引合", 2, 3000), ("見積済", 1, 0), ("受注", 1, 5000), ("完了", 0, 0), ("失注", 1, 300)]
    assert [(x["key"], x["count"], x["amount"]) for x in s["by_owner"]] == [
        ("lead1", 1, 5000), ("staff1", 3, 1300), ("staff2", 1, 2000)]
    assert [(x["key"], x["count"], x["amount"]) for x in s["by_month"]] == [
        ("2026-01", 2, 1000), ("2026-02", 2, 2300), ("月なし", 1, 5000)]
    assert all(type(x["amount"]) is int for x in s["by_status"] + s["by_owner"] + s["by_month"])


def test_C11_export_keeps_text_as_text_and_never_overwrites(sum_board, u):
    b = sum_board
    b.create_case(u["lead1"], {"no": "X-1", "subject": "=1+1", "client": "@SUM(A1)", "rep": "staff1",
                               "remarks": "-2+3", "yen": "100"})
    b.update_case(u["lead1"], "X-1", 1, {"kind": "新規"})
    p1 = b.export_xlsx(u["viewer1"])
    p2 = b.export_xlsx(u["viewer1"])
    assert p1 != p2 and p1.exists() and p2.exists()  # 同じ秒でも前の書き出しを上書きしない
    assert not [x for x in p1.parent.iterdir() if x.name.startswith(".tmp-")]
    wb = load_workbook(p1)
    assert wb.sheetnames == ["案件一覧", "集計", "出力の情報"]
    ws = wb["案件一覧"]
    heads = [c.value for c in ws[1]]
    r = [x for x in ws.iter_rows(min_row=2) if x[0].value == "X-1"][0]
    cell = {h: c for h, c in zip(heads, r)}
    for label, want in (("件名", "=1+1"), ("顧客", "@SUM(A1)"), ("備考", "-2+3")):
        assert cell[label].value == want and cell[label].data_type == "s"
    assert cell["見込額"].value == 100 and cell["見込額"].data_type == "n"
    info = {r[0].value: r[1].value for r in wb["出力の情報"].iter_rows()}
    assert info["件数"] == 6 and info["合計(円)"] == 8400 and info["作った人"] == "viewer1"
    out = b.data_dir / "mine.xlsx"
    b.export_xlsx(CLI_READER, out)
    with pytest.raises(BoardError, match="上書きしない"):
        b.export_xlsx(CLI_READER, out)
