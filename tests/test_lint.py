"""C15: src/ に業務の言葉(項目名・status の名前)が無い。設定を替えると、別の業種の台帳として動く。"""
import tomllib
from pathlib import Path

from conftest import CFG, PW, make_xlsx

from case_board.board import Board

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# 見本の設定に出そうな言葉。見本(sample-data)が無くても、ここで先に見張る
LIKELY = ["案件番号", "案件名", "客先", "顧客", "金額", "見込み金額", "受注金額", "期限", "納期", "担当", "状態", "進捗",
          "備考", "メモ", "見込み", "提案中", "受注", "失注", "完了", "工事中", "見積", "請求", "入金"]

SECOND = """
[board]
name = "repair desk"
[[fields]]
key = "ticket"
label = "受付番号"
type = "key"
[[fields]]
key = "model"
label = "機種"
type = "text"
title = true
[[fields]]
key = "fee"
label = "修理代"
type = "int_yen"
amount = true
[[fields]]
key = "back_on"
label = "返却予定日"
type = "date"
due = true
[[fields]]
key = "who"
label = "受付者"
type = "owner"
[[fields]]
key = "phase"
label = "段階"
type = "status"
[statuses]
order = ["受付", "診断中", "修理中", "返却済"]
terminal = ["返却済"]
[[transitions]]
from = "受付"
to = "診断中"
[[transitions]]
from = "診断中"
to = "修理中"
[[transitions]]
from = "修理中"
to = "返却済"
[summary]
month_field = "back_on"
"""


def _words(data: dict) -> set[str]:
    w = set()
    for f in data.get("fields", []):
        w.add(f["label"])
        w.update(f.get("aliases", []))
        w.update(f.get("choices", []))
    st = data.get("statuses", {})
    w.update(st.get("order", []))
    # 英字だけの別名(No など)は、プログラムの語(None など)と重なるので見ない。業務の言葉は日本語の見出し
    return {x for x in w if len(x) >= 2 and not x.isascii()}


def test_C15_src_has_no_business_words():
    words = set(LIKELY) | _words(tomllib.loads(CFG.read_text(encoding="utf-8"))) | _words(tomllib.loads(SECOND))
    # 見本の設定ができていれば、その言葉も見張る(見本は別の作り手が作る)
    for p in list((ROOT / "sample-data").glob("**/board.toml")):
        words |= _words(tomllib.loads(p.read_text(encoding="utf-8")))
    bad = []
    for path in sorted(SRC.rglob("*")):
        if path.suffix not in (".py", ".html", ".js", ".css"):
            continue
        text = path.read_text(encoding="utf-8")
        bad += [f"{path.relative_to(SRC)}: {w}" for w in sorted(words) if w in text]
    assert bad == []


def test_C15_another_business_works_by_config_only(tmp_path):
    cfg = tmp_path / "second.toml"
    cfg.write_text(SECOND, encoding="utf-8")
    b = Board.create(tmp_path / "d", cfg, "boss", "店長", PW)
    boss = b.user_by_login("boss")
    b.add_user(boss, "tech1", "技術 一", "staff", PW)
    p = make_xlsx(tmp_path / "r.xlsx", [["R-1", "掃除機", "8,000円", "2026/2/1", "tech1", "受付"],
                                        ["R-2", "炊飯器", "1.5万", "令和8年2月3日", "技術 一", "修理中"],
                                        ["R-3", "時計", "約5千", "2026/2/5", "tech1", "受付"]],
                  head=["受付番号", "機種", "修理代", "返却予定日", "受付者", "段階"])
    r = b.run_import(boss, p, commit=True)
    assert (r["inserted"], r["held"]) == (2, 1)
    s = b.summary(boss)
    assert s["total"] == {"count": 2, "amount": 23000}
    assert [(x["key"], x["count"]) for x in s["by_status"]] == [("受付", 1), ("診断中", 0), ("修理中", 1), ("返却済", 0)]
    t = b.list_cases(b.user_by_login("tech1"))["items"][0]
    c = b.change_status(b.user_by_login("tech1"), t["case_no"], t["version"], "診断中")
    assert c["status"] == "診断中"
