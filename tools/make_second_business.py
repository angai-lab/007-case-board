#!/usr/bin/env python3
"""2つめの業種の見本: 架空の「サンプル管理会社(架空)」のマンション修繕の受付台帳。

なぜ: src/ を変えずに、設定(board.toml)を替えるだけで別の業種の台帳として動くことを確かめる
(docs/spec.md §14、受入条件 C15)。項目の数・並び・状態の名前・期限の日数を、設備工事とわざと変えてある。

Excel と正解は、make_dev_data.py と同じ部品で「仕込みの表」から作る(ツールの出力から作らない)。
実行: .venv/bin/python tools/make_second_business.py
"""
from __future__ import annotations

import datetime as dt
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_dev_data import BLANK, SAMPLE, Bad, Key, W, build_all  # noqa: E402

OUT = SAMPLE / "second"

BOARD_TOML = '''\
# 2つめの業種の見本: 架空の「サンプル管理会社(架空)」のマンション修繕の受付台帳。
# 会社・人・物件はすべて架空。tools/make_second_business.py が書き出す。

[board]
name = "修繕受付台帳(サンプル管理会社・架空)"
approach_days = 2
stale_days = 7
page_size = 50

[[fields]]
key = "receipt_no"
label = "受付番号"
type = "key"
required = true
max_len = 16
aliases = ["受付No"]

[[fields]]
key = "property"
label = "物件"
type = "text"
required = true
max_len = 40
aliases = ["物件名"]

[[fields]]
key = "room"
label = "部屋"
type = "text"
required = false
max_len = 10
aliases = ["号室"]

[[fields]]
key = "request"
label = "依頼内容"
type = "text"
required = true
max_len = 60
title = true
aliases = ["内容"]

[[fields]]
key = "staff"
label = "担当"
type = "owner"
required = true

[[fields]]
key = "state"
label = "状態"
type = "status"
required = true

[[fields]]
key = "estimate"
label = "概算"
type = "int_yen"
required = false
amount = true
aliases = ["概算金額"]

[[fields]]
key = "work_date"
label = "作業予定日"
type = "date"
required = false
due = true
aliases = ["作業日"]

[[fields]]
key = "done_month"
label = "完了予定月"
type = "month"
required = false

[statuses]
order = ["受付", "手配中", "作業予定", "完了", "取消"]
terminal = ["完了", "取消"]

[[transitions]]
from = "受付"
to = "手配中"

[[transitions]]
from = "手配中"
to = "作業予定"

[[transitions]]
from = "作業予定"
to = "完了"

[[transitions]]
from = "受付"
to = "取消"

[[transitions]]
from = "手配中"
to = "取消"

[[transitions]]
from = "作業予定"
to = "取消"

[[back_transitions]]
from = "作業予定"
to = "手配中"

[summary]
month_field = "done_month"
'''

USERS_TOML = '''\
# 2つめの業種の見本の利用者(すべて架空)。パスワードは書かない。

[[users]]
login = "mori"
display_name = "森 直子"
role = "admin"

[[users]]
login = "ueda"
display_name = "上田 剛"
role = "lead"

[[users]]
login = "ono"
display_name = "小野 恵"
role = "staff"

[[users]]
login = "kimura"
display_name = "木村 大輔"
role = "staff"

[[users]]
login = "nishimura"
display_name = "西村 楓"
role = "viewer"
'''

BASE = dt.date(2027, 2, 10)
IMPORT_DATE = dt.date(2027, 2, 1)
PROPS = ["サンプルハイツ青葉(架空)", "架空レジデンス港南(架空)", "みどり台コーポ(架空)", "さくら坂パレス(架空)"]
REQS = ["台所の水漏れ", "浴室換気扇の異音", "給湯器の点火不良", "共用廊下の照明交換", "排水の詰まり",
        "エアコンの効きが悪い", "インターホン不良", "玄関扉の建付け調整"]
DISPLAY = {"ono": "小野 恵", "kimura": "木村 大輔", "ueda": "上田 剛"}


def base_row(rng) -> dict:
    staff = rng.choice(["ono", "kimura", "ono", "kimura", "ueda"])
    state = rng.choices(["受付", "手配中", "作業予定", "完了", "取消"], weights=[3, 3, 3, 2, 1])[0]
    est = rng.randrange(1, 40) * 5000
    d = BASE + dt.timedelta(days=rng.randint(-8, 10))
    m = rng.choice([(2027, 2), (2027, 3), None])
    return {
        "receipt_no": Key(),
        "property": rng.choice(PROPS),
        "room": rng.choice(["101", "203", "305", "402", "共用部"]),
        "request": rng.choice(REQS),
        "staff": staff if rng.random() < 0.5 else W(DISPLAY[staff], staff),
        "state": state,
        "estimate": rng.choice([est, W(f"{est:,}円", est), W(f"{est / 10000:g}万", est)]),
        "work_date": rng.choice([d, W(f"{d.year}/{d.month}/{d.day}", d), W(f"令和{d.year - 2018}年{d.month}月{d.day}日", d)]),
        "done_month": None if m is None else W(f"{m[0]}年{m[1]}月", f"{m[0]:04d}-{m[1]:02d}"),
    }


def make_plan(rng) -> list:
    def row(expect, note, tag=None, **over):
        cells = base_row(rng)
        cells.update(over)
        return {"cells": cells, "expect": expect, "note": note, "tag": tag}

    d = dt.date
    S = [
        row("ok", "概算「3.5万」", estimate=W("3.5万", 35000)),
        row("ok", "作業予定日 空欄(期限の判定から外れる)", state="受付", work_date=None),
        row("ok", "作業予定日 2027-02-09(1日過ぎ)", staff="ono", state="作業予定", work_date=d(2027, 2, 9)),
        row("ok", "作業予定日 2027-02-12(基準日+2=間近の端)", staff="kimura", state="手配中",
            work_date=W("2027/2/12", d(2027, 2, 12))),
        row("ok", "作業予定日 2027-02-13(基準日+3=間近ではない)", staff="ueda", state="手配中",
            work_date=d(2027, 2, 13)),
        row("ok", "完了済みで日が過ぎている → 朝の一覧に出ない", staff="ono", state="完了", work_date=d(2027, 2, 3)),
        row("invalid", "概算「約3万」は曖昧", estimate=Bad("約3万", "「約」が付いた曖昧な表記")),
        row("invalid", "担当「山本」は登録されていない", staff=Bad("山本", "登録されていない担当")),
        row("invalid", "状態「保留中」は設定に無い", state=Bad("保留中", "設定に無い状態")),
        row("invalid", "作業予定日「2月14日」は年が無い", work_date=Bad("2月14日", "年が無い日付")),
        row("dup", "番号の重複(1つめ)", receipt_no=Key(group="D1")),
        row("dup", "番号の重複(2つめ)", receipt_no=Key(group="D1")),
        row("ok", "取り込みなおしで作業予定日を変える行", tag="reimport_date", staff="kimura", state="作業予定",
            work_date=d(2027, 2, 15)),
        row("ok", "取り込みなおしで担当を変える行", tag="reimport_staff", staff="ono", state="受付"),
    ]
    R = [row("ok", "ふつうの行") for _ in range(8)]
    plan = S + R
    rng.shuffle(plan)
    plan.insert(11, BLANK)
    return plan


def main() -> None:
    rng = random.Random(20270201)
    plan = make_plan(rng)
    truth = build_all(
        board_toml=BOARD_TOML, users_toml=USERS_TOML, plan=plan, out_dir=OUT,
        cfg_path=OUT / "board.toml", users_path=OUT / "users.toml",
        key_prefix="UK-", sheet_title="受付",
        preamble=[],  # 見出しが1行目(設備工事の見本と変える)
        column_order=["receipt_no", "property", "room", "request", "staff", "state", "estimate",
                      "work_date", "done_month"],
        header_text={"receipt_no": "受付No", "estimate": "概算金額"},
        import_date=IMPORT_DATE,
        morning_dates=[dt.date(2027, 2, 7), dt.date(2027, 2, 8), BASE],
        primary_date=BASE,
        reimport_changes={"reimport_date": {"work_date": dt.date(2027, 2, 16)},
                          "reimport_staff": {"staff": "kimura"}},
        about="2つめの業種(サンプル管理会社(架空)のマンション修繕の受付台帳)の見本と、その正解",
        generated_by="tools/make_second_business.py",
    )
    fi = truth["first_import"]
    print(f"second/cases.xlsx: rows_total={fi['rows_total']} inserted={fi['inserted']} held={fi['held']} "
          f"{fi['held_by_kind']} amount_excel={fi['amount_excel']}")
    ri = truth["reimport"]
    print(f"second/cases_reimport.xlsx: same={ri['same']} held={ri['held']} {ri['held_by_kind']}")


if __name__ == "__main__":
    main()
