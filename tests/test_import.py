"""§4 取り込み。C01 取り込み・C02 突き合わせ・C03 取り込みなおし と、ファイルの異常系。"""
import datetime as dt
import json
import sqlite3

import pytest
from conftest import HEAD, make_xlsx, row, seed
from openpyxl import Workbook

from case_board import importer
from case_board.errors import BoardError, Forbidden


def _count(board, table, where=""):
    with sqlite3.connect(board.db_path) as con:
        return con.execute(f"SELECT COUNT(*) FROM {table} {where}").fetchone()[0]


def mixed_rows():
    return [
        row("A-001", yen="1,200,000円"),                       # 2行目 正しい
        row("Ａ－００２", yen="120万", due="R8.1.20"),           # 3行目 正しい(全角の番号)
        row("A-003", yen="約100万"),                            # 4行目 額があいまい
        row("A-004", due="1月5日"),                             # 5行目 年が無い
        row("A-005", stage="保留中"),                           # 6行目 status にない
        row("A-006", rep="だれか"),                             # 7行目 利用者にいない
        row("A-007", yen=1500.5),                               # 8行目 小数の数値のセル
        row("A-008", due="2026/2/30"),                          # 9行目 ありえない日付
        row("A-009", kind="その他"),                            # 10行目 選択肢にない
        row("A-010", yen=300),                                  # 11行目 番号の重なり
        row("A-010", yen=400),                                  # 12行目 番号の重なり
        row(None, yen=50),                                      # 13行目 番号が空
        row("A-011", subject=None),                             # 14行目 必須の空
        row("A-012", yen="1.2万", due=dt.datetime(2026, 1, 8), month=dt.datetime(2026, 2, 1)),  # 15行目 正しい
        row("A-013", yen=5000, due=46027),            # 16行目 正しい(日付の値)
    ]


def test_C01_import_splits_good_and_held_rows_with_reasons(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", mixed_rows())
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "committed"
    assert (r["rows_total"], r["inserted"], r["same"], r["held"]) == (15, 4, 0, 11)
    assert sorted(c["case_no"] for c in board.all_cases()) == ["A-001", "A-002", "A-012", "A-013"]
    held = {h["row_no"]: h for h in r["held_rows"]}
    assert held[11]["kind"] == held[12]["kind"] == "duplicate_in_file"
    assert all(held[n]["kind"] == "invalid" for n in (4, 5, 6, 7, 8, 9, 10, 13, 14))
    assert "4行目の『見込額』が『約100万』で" in held[4]["reasons"][0] and "数字で書いて" in held[4]["reasons"][0]
    assert "5行目の『納期』" in held[5]["reasons"][0] and "年がありません" in held[5]["reasons"][0]
    assert "選べる値にありません" in held[6]["reasons"][0]
    assert "利用者" in held[7]["reasons"][0]
    assert "小数" in held[8]["reasons"][0]
    assert "ありえない日付" in held[9]["reasons"][0]
    assert "11行目の『管理番号』と同じ値が、12行目" in held[11]["reasons"][0]
    md = open(r["report_md"], encoding="utf-8").read()
    assert "4行目の『見込額』が『約100万』で" in md
    js = json.loads(open(r["report_json"], encoding="utf-8").read())
    assert js["held"] == 11 and len(js["held_rows"]) == 11
    assert _count(board, "held") == 11
    c = board.get_case(u["viewer1"], "A-002")
    assert c["amount"] == 1200000 and c["due"] == "2026-01-20" and c["version"] == 1
    c13 = board.get_case(u["viewer1"], "A-013")
    assert c13["due"] == "2026-01-05"
    c12 = board.get_case(u["viewer1"], "A-012")
    assert c12["values"]["book_month"] == "2026-02" and c12["amount"] == 12000
    assert _count(board, "audit", "WHERE action='import'") == 4


def test_C01_failure_midway_leaves_ledger_unchanged(board, u, tmp_path, monkeypatch):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001"), row("A-002"), row("A-003")])
    calls = {"n": 0}
    real = board._insert_case

    def boom(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("途中で失敗")
        return real(*a, **k)
    monkeypatch.setattr(board, "_insert_case", boom)
    with pytest.raises(RuntimeError):
        board.run_import(u["admin"], p, commit=True)
    assert _count(board, "cases") == 0 and _count(board, "imports") == 0 and _count(board, "held") == 0
    assert _count(board, "audit", "WHERE action='import'") == 0


def test_C02_reconciliation_counts_and_amounts(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", mixed_rows())
    r = board.run_import(u["admin"], p)  # dry run
    assert r["status"] == "dry_run" and _count(board, "cases") == 0 and _count(board, "held") == 0
    readable = 1200000 + 1200000 + 1000 + 1000 + 1000 + 1000 + 1000 + 300 + 400 + 50 + 1000 + 12000 + 5000
    assert r["amount_excel"] == r["amount_checked"] == readable
    assert r["rows_ok"] and r["amount_ok"]
    md = open(r["report_md"], encoding="utf-8").read()
    assert f"{readable:,}" in md and "確かめただけ" in md


def test_C02_mismatch_aborts_and_inserts_nothing(board, u, tmp_path, monkeypatch):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001"), row("A-002")])
    real = importer.reconcile

    def broken(rows):
        out = real(rows)
        out["amount_checked"] += 1
        out["amount_ok"] = False
        return out
    monkeypatch.setattr("case_board.board.reconcile", broken)
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "aborted" and _count(board, "cases") == 0
    with sqlite3.connect(board.db_path) as con:
        assert con.execute("SELECT status FROM imports").fetchone()[0] == "aborted"


def test_C03_reimport_same_file_adds_nothing(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", mixed_rows())
    board.run_import(u["admin"], p, commit=True)
    r2 = board.run_import(u["admin"], p, commit=True)
    assert (r2["inserted"], r2["same"], r2["held"]) == (0, 4, 11)
    assert _count(board, "cases") == 4
    assert _count(board, "held", "WHERE resolved_at IS NULL") == 11  # 同じ保留を重ねない


def test_C03_old_excel_never_overwrites_edited_case(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001", yen=1000), row("A-002", yen=2000)])
    board.run_import(u["admin"], p, commit=True)
    c = board.get_case(u["admin"], "A-001")
    board.update_case(u["staff1"], "A-001", c["version"], {"yen": "5000"})
    r = board.run_import(u["admin"], p, commit=True)
    assert (r["inserted"], r["same"], r["held"]) == (0, 1, 1)
    h = r["held_rows"][0]
    assert h["kind"] == "differs" and "『見込額』が違います" in h["reasons"][0]
    assert board.get_case(u["admin"], "A-001")["amount"] == 5000


def test_import_requires_lead(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001")])
    with pytest.raises(Forbidden):
        board.run_import(u["staff1"], p, commit=True)


def test_headers_reordered_aliased_and_below_title_rows(board, u, tmp_path):
    head = ["備考", "No", "お客様", "件名", "営業担当", "進捗", "見込額", "納期", "計上月", "区分", "余分な列"]
    rows = [[None, "B-1", "架空", "件", "鈴木 花子", "見積済", "１２０万", "2026年1月9日", "2026年1月", "既存", "x"]]
    p = make_xlsx(tmp_path / "in.xlsx", rows, head=head, pre=[["案件の表(架空)"], []])
    r = board.run_import(u["admin"], p, commit=True)
    assert r["header_row"] == 3 and r["inserted"] == 1
    c = board.get_case(u["admin"], "B-1")
    assert c["owner"] == "staff1" and c["amount"] == 1200000 and c["status"] == "見積済"


@pytest.mark.parametrize("make,needle", [
    (lambda p: p.write_bytes(b""), "空のファイル"),
    (lambda p: p.write_bytes(b"PK\x03\x04 broken"), "壊れて"),
    (lambda p: p.write_bytes(b"not a zip at all"), "壊れて"),
])
def test_broken_files(board, u, tmp_path, make, needle):
    p = tmp_path / "bad.xlsx"
    make(p)
    with pytest.raises(BoardError) as e:
        board.run_import(u["admin"], p)
    assert needle in str(e.value)
    assert _count(board, "imports") == 0


def test_wrong_extension_and_too_large(board, u, tmp_path, monkeypatch):
    p = tmp_path / "a.csv"
    p.write_text("x")
    with pytest.raises(BoardError, match=r"\.xlsx ではありません"):
        board.run_import(u["admin"], p)
    big = make_xlsx(tmp_path / "big.xlsx", [row("A-1")])
    monkeypatch.setattr(board.cfg, "max_file_mb", 0)
    with pytest.raises(BoardError, match="上限"):
        board.run_import(u["admin"], big)


def test_no_header_and_missing_required_column(board, u, tmp_path):
    p = make_xlsx(tmp_path / "a.xlsx", [["x", "y"]], head=["なにか", "ほか"])
    with pytest.raises(BoardError, match="見出しの行が見つかりません"):
        board.run_import(u["admin"], p)
    head = [h for h in HEAD if h != "営業担当"]
    p2 = make_xlsx(tmp_path / "b.xlsx", [["A-1", "件", "c", 1, "2026/1/1", "2026/1", "新規", "引合", None]], head=head)
    with pytest.raises(BoardError, match="『営業担当』の列がありません"):
        board.run_import(u["admin"], p2)


def test_empty_sheet_has_no_header(board, u, tmp_path):
    p = tmp_path / "empty.xlsx"
    Workbook().save(p)
    with pytest.raises(BoardError, match="見出しの行が見つかりません"):
        board.run_import(u["admin"], p)


def test_missing_configured_sheet(board, u, tmp_path, monkeypatch):
    p = make_xlsx(tmp_path / "a.xlsx", [row("A-1")])
    monkeypatch.setattr(board.cfg, "sheet", "ないシート")
    with pytest.raises(BoardError, match="シート『ないシート』がありません"):
        board.run_import(u["admin"], p)


def test_formula_without_cached_value_is_held(board, u, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    ws.append(row("A-1"))
    ws.append(row("A-2", yen="=1000*2"))  # openpyxl は計算しないので、保存した値が無い数式になる
    p = tmp_path / "f.xlsx"
    wb.save(p)
    r = board.run_import(u["admin"], p, commit=True)
    assert r["inserted"] == 1 and r["held"] == 1
    assert "数式のセル" in r["held_rows"][0]["reasons"][0]


def test_held_resolve_and_discard(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-1", yen="約1万"), row("A-2", due="1月5日")])
    board.run_import(u["admin"], p, commit=True)
    hs = board.held_list(u["viewer1"])
    assert len(hs) == 2 and hs[0]["values"]["yen"] == "約1万"
    with pytest.raises(Forbidden):
        board.held_resolve(u["staff1"], hs[0]["id"], {})
    vals = dict(hs[0]["values"])
    vals["yen"] = "10000"
    c = board.held_resolve(u["lead1"], hs[0]["id"], vals)
    assert c["amount"] == 10000
    with pytest.raises(BoardError, match="すでに片づけました"):
        board.held_discard(u["lead1"], hs[0]["id"])
    board.held_discard(u["lead1"], hs[1]["id"], "古い行")
    assert board.held_list(u["viewer1"]) == []
    assert _count(board, "audit", "WHERE action IN ('held_resolve','held_discard')") == 2


# ---- レビューの指摘: 巨大な額・読めない額の行数 ----
def test_huge_amount_in_excel_is_held_as_invalid(board, u, tmp_path):
    p = make_xlsx(tmp_path / "big.xlsx", [row("B-1", yen=99999999999999999999), row("B-2", yen="99999999999999999999"),
                                          row("B-3", yen=10**12)])
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "committed" and r["inserted"] == 1 and r["held"] == 2
    assert {h["kind"] for h in r["held_rows"]} == {"invalid"}
    assert all("1兆円" in h["reasons"][0] for h in r["held_rows"])
    assert board.stats()["amount"] == 10**12


def test_report_counts_rows_with_unreadable_amount(board, u, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    for r_ in (row("U-1", yen=100), row("U-2", yen="約100万"), row("U-3", yen="1,2,3"), row("U-4", yen=None),
               row("U-5", yen="=1000*2"), row("U-6", yen=200, due="1月5日")):
        ws.append(r_)
    p = tmp_path / "u.xlsx"
    wb.save(p)
    r = board.run_import(u["admin"], p)
    # U-2・U-3(読めない)と U-5(値の無い数式)。空の U-4 と、額は読めた U-6 は数えない
    assert r["amount_unreadable_rows"] == 3
    assert r["amount_ok"] and r["amount_excel"] == 300  # §4.5 の計算は変えない
    rep = json.loads(open(r["report_json"], encoding="utf-8").read())
    assert rep["amount_unreadable_rows"] == 3
    assert "額が書いてあるのに読めなかった行: 3行" in open(r["report_md"], encoding="utf-8").read()


def test_cli_prints_unreadable_amount_rows(board, u, tmp_path, capsys):
    from case_board import cli
    p = make_xlsx(tmp_path / "c.xlsx", [row("C-1", yen="約5万")])
    cli._print_import(board.run_import(u["admin"], p))
    assert "額が書いてあるのに読めなかった行: 1行" in capsys.readouterr().out


# ---- §4.2 見出しの照合(見つからない列・当たらない見出し) ----
# 2つめの見本で Skill の手順をたどったときに見つけた誤り: 金額の列の見出しが設定に当たらないと、
# 列が黙って読み飛ばされ、額が全部空のまま「0 = 0 で合う」と出て台帳に入ってしまっていた。

def _head(**rename):
    return [rename.get(h, h) for h in HEAD]


@pytest.mark.parametrize("label", ["見込額", "納期", "計上月"])  # 金額・期限・月別の集計の列
def test_missing_amount_due_or_month_column_aborts_with_reason(board, u, tmp_path, capsys, label):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001", yen=5000), row("A-002", yen=7000)], head=_head(**{label: "旧" + label}))
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "aborted" and _count(board, "cases") == 0 and _count(board, "held") == 0
    assert f"『{label}』" in r["abort_reason"] and "aliases" in r["abort_reason"]
    assert [m["label"] for m in r["missing_fields"]] == [label] and r["missing_fields"][0]["blocking"]
    assert r["unmatched_headers"] == [{"column": chr(65 + HEAD.index(label)), "header": "旧" + label}]
    md = open(r["report_md"], encoding="utf-8").read()
    assert "止めた理由" in md and f"『{label}』" in md
    js = json.loads(open(r["report_json"], encoding="utf-8").read())
    assert js["status"] == "aborted" and js["missing_fields"][0]["label"] == label
    from case_board import cli
    cli._print_import(r)
    out = capsys.readouterr().out
    # 見出しの照合は件数より前に出す
    assert out.index("見つからない列") < out.index("件数") and out.index("当たらない見出し") < out.index("件数")
    assert f"旧{label}" in out and "aliases" in out and "止めた理由" in out


def test_amount_column_renamed_no_longer_reports_zero_equals_zero(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001", yen=5000)], head=_head(見込額="概算金額"))
    r = board.run_import(u["admin"], p)
    # 突き合わせの数は 0 = 0 で「合う」になるが、それを信じさせずに止める
    assert r["amount_excel"] == r["amount_checked"] == 0 and r["amount_ok"]
    assert r["status"] == "aborted"


def test_unknown_extra_header_is_listed_and_import_goes_on(board, u, tmp_path, capsys):
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001") + ["x"]], head=HEAD + ["粗利"])
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "committed" and r["abort_reason"] is None
    assert r["unmatched_headers"] == [{"column": "K", "header": "粗利"}] and r["missing_fields"] == []
    assert "K列『粗利』" in open(r["report_md"], encoding="utf-8").read()
    from case_board import cli
    cli._print_import(r)
    assert "当たらない見出し: K列『粗利』" in capsys.readouterr().out


def test_optional_memo_column_missing_warns_but_commits(board, u, tmp_path):
    head = [h for h in HEAD if h != "備考"]
    p = make_xlsx(tmp_path / "in.xlsx", [row("A-001")[:-1]], head=head)
    r = board.run_import(u["admin"], p, commit=True)
    assert r["status"] == "committed" and _count(board, "cases") == 1
    assert r["missing_fields"] == [{"key": "remarks", "label": "備考", "blocking": False}]
    assert r["unmatched_headers"] == [] and r["abort_reason"] is None


def test_clean_headers_report_none(board, u, tmp_path):
    r = board.run_import(u["admin"], make_xlsx(tmp_path / "in.xlsx", [row("A-001")]))
    assert r["missing_fields"] == [] and r["unmatched_headers"] == []
    md = open(r["report_md"], encoding="utf-8").read()
    assert "見つからない列(設定にあるのに Excel に無い): なし" in md
