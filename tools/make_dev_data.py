#!/usr/bin/env python3
"""見本の Excel と正解(truth.json)を、ひとつの「仕込みの表」から作る。

なぜ: 正解をツールの出力から作ると、ツールの誤りがそのまま正解になる(docs/spec.md §14)。
そこで、各行について「Excel にどう書いたか(汚い書き方を含む)」と「正規化したら何になるはずか・
保留になるはずか」を人が先に決めた表を持ち、Excel と正解の両方をこの表だけから書き出す。
汚い書き方を解析するコードはここには無い(解析はツールの役目。ここは期待値を手で書く)。

実行: Python 3.11 以上(tomllib を使うため)+ openpyxl。
    .venv/bin/python tools/make_dev_data.py

このファイルの前半は、2つめの業種(tools/make_second_business.py)でも使う共通の部品。
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import random
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from openpyxl import Workbook, load_workbook

HERE = Path(__file__).resolve().parent
SOLUTION = HERE.parent
SAMPLE = SOLUTION / "sample-data"


# ---------------------------------------------------------------------------
# 仕込みの表で使う「書き方の印」
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class W:
    """書いた形(written)と、正規化後の値(value)が違うが、読める。

    なぜ分けるか: 「120万」→ 1200000 のような対応を、解析コードではなく人が書いた期待値で持つため。
    """
    written: object
    value: object


@dataclass(frozen=True)
class Bad:
    """読めない値。この行は保留(invalid)になるはず。why は人向けの説明。"""
    written: object
    why: str
    formula: bool = False  # True なら数式として書く(保存された値が無い数式のセル)


@dataclass(frozen=True)
class AsText:
    """文字列として書く(「=」で始まっても数式にしない)。値はそのまま。"""
    value: str


@dataclass(frozen=True)
class Key:
    """番号の置き場所。番号は並べたあとで振る(行の順で連番にしたいので)。

    style: plain / fullwidth(全角で書く) / spaced(前後に空白)
    group: 同じ group の Key は同じ番号になる(ファイル内の重複を作るため)。
    """
    style: str = "plain"
    group: str | None = None


BLANK = "__BLANK_ROW__"  # まったく空の行(数えない)


def fullwidth(s: str) -> str:
    # なぜ: 全角で書かれた番号・数字の見本を作るため(NFKC で半角に戻るはずの形)。
    return "".join(chr(ord(c) + 0xFEE0) if 0x21 <= ord(c) <= 0x7E else c for c in s)


# ---------------------------------------------------------------------------
# 設定と利用者を読む(書き出した board.toml / users.toml を読み直して使う。食い違いを防ぐため)
# ---------------------------------------------------------------------------

class Board:
    def __init__(self, cfg_text: str, users_text: str):
        self.cfg = tomllib.loads(cfg_text)
        self.users = tomllib.loads(users_text)["users"]
        self.fields = self.cfg["fields"]
        self.by_key = {f["key"]: f for f in self.fields}

        def one(pred, what):
            hit = [f["key"] for f in self.fields if pred(f)]
            assert len(hit) == 1, f"{what} の項目は1つだけのはず: {hit}"
            return hit[0]

        self.key_f = one(lambda f: f["type"] == "key", "key")
        self.owner_f = one(lambda f: f["type"] == "owner", "owner")
        self.status_f = one(lambda f: f["type"] == "status", "status")
        self.amount_f = one(lambda f: f.get("amount") is True, "amount")
        self.due_f = one(lambda f: f.get("due") is True, "due")
        self.title_f = one(lambda f: f.get("title") is True, "title")
        self.month_f = self.cfg["summary"]["month_field"]
        self.statuses = self.cfg["statuses"]["order"]
        self.terminal = set(self.cfg["statuses"]["terminal"])
        self.approach_days = self.cfg["board"]["approach_days"]
        self.stale_days = self.cfg["board"]["stale_days"]
        self.logins = [u["login"] for u in self.users]
        assert self.month_f in self.by_key


def expected(v, ftype: str):
    """印から、正規化後の値(期待値)を取り出す。ここは解析ではなく、印に書いた値を取り出すだけ。"""
    if isinstance(v, Bad):
        raise ValueError("Bad には期待値が無い")
    if isinstance(v, W):
        v = v.value
    if isinstance(v, AsText):
        v = v.value
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        v = v.date()
    if isinstance(v, dt.date):
        if ftype == "month":
            return f"{v.year:04d}-{v.month:02d}"
        return v.isoformat()
    return v


def written(v):
    if isinstance(v, (W, Bad)):
        return v.written
    if isinstance(v, AsText):
        return v.value
    return v


# ---------------------------------------------------------------------------
# 番号を振る
# ---------------------------------------------------------------------------

def assign_keys(plan: list, board: Board, prefix: str) -> None:
    n = 0
    groups: dict[str, str] = {}
    for r in plan:
        if r is BLANK:
            continue
        k = r["cells"].get(board.key_f)
        if not isinstance(k, Key):
            continue
        if k.group and k.group in groups:
            no = groups[k.group]
        else:
            n += 1
            no = f"{prefix}{n:03d}"
            if k.group:
                groups[k.group] = no
        if k.style == "plain":
            r["cells"][board.key_f] = no
        elif k.style == "fullwidth":
            r["cells"][board.key_f] = W(fullwidth(no), no)
        elif k.style == "spaced":
            r["cells"][board.key_f] = W(f"  {no} ", no)
        else:
            raise ValueError(k.style)


# ---------------------------------------------------------------------------
# 行ごとの結果を決める(仕込みの印から。値の形の解析はしない)
# ---------------------------------------------------------------------------

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ISO_MONTH = re.compile(r"^\d{4}-\d{2}$")


def self_check_value(board: Board, f: dict, val) -> None:
    """仕込みの表の書き損じを見つける(例: 状態名の誤字)。正解の計算そのものではない。"""
    t = f["type"]
    if val is None:
        return
    if t in ("key", "text", "longtext"):
        assert isinstance(val, str), (f["key"], val)
        if "max_len" in f:
            assert len(val) <= f["max_len"], (f["key"], val)
    elif t == "int_yen":
        assert isinstance(val, int) and not isinstance(val, bool) and val >= 0, (f["key"], val)
    elif t == "date":
        assert ISO_DATE.match(val), (f["key"], val)
        dt.date.fromisoformat(val)
    elif t == "month":
        assert ISO_MONTH.match(val), (f["key"], val)
    elif t == "status":
        assert val in board.statuses, (f["key"], val)
    elif t == "choice":
        assert val in f["choices"], (f["key"], val)
    elif t == "owner":
        assert val in board.logins, (f["key"], val)


def derive(plan: list, board: Board, first_row: int) -> list[dict]:
    """各行に Excel の行番号・期待値・結果(inserted / invalid / duplicate_in_file)を付ける。"""
    out = []
    row_no = first_row
    for r in plan:
        if r is BLANK:
            row_no += 1
            continue
        cells = r["cells"]
        faults, values = [], {}
        for f in board.fields:
            v = cells.get(f["key"])
            if isinstance(v, Bad):
                faults.append({"column": f["label"], "why": v.why})
                continue
            val = expected(v, f["type"])
            if val is None and f.get("required"):
                faults.append({"column": f["label"], "why": "必須が空"})
                continue
            self_check_value(board, f, val)
            values[f["key"]] = val
        amount_v = cells.get(board.amount_f)
        amount_readable = None if isinstance(amount_v, Bad) else expected(amount_v, "int_yen")
        out.append({
            "row_no": row_no,
            "values": values,
            "faults": faults,
            "amount_readable": amount_readable,
            "plan_expect": r["expect"],
            "note": r.get("note", ""),
            "tag": r.get("tag"),
        })
        row_no += 1

    # ファイル内の重複: 読めた番号が2回以上出る行は、すべて duplicate_in_file。
    counts: dict[str, int] = {}
    for d in out:
        k = d["values"].get(board.key_f)
        if k is not None:
            counts[k] = counts.get(k, 0) + 1
    for d in out:
        k = d["values"].get(board.key_f)
        dup = k is not None and counts[k] >= 2
        if dup:
            # なぜ: 「読めない」と「重複」が重なる行は、仕様の読み方が割れるので仕込まない。
            assert not d["faults"], f"重複の行に別の誤りを混ぜない: {d['row_no']}"
            d["kind"] = "duplicate_in_file"
        elif d["faults"]:
            d["kind"] = "invalid"
        else:
            d["kind"] = "inserted"
        # 仕込みの表に書いた「こうなるはず」と、印から決めた結果が一致するか(表の書き損じの見張り)
        want = {"ok": "inserted", "invalid": "invalid", "dup": "duplicate_in_file"}[d["plan_expect"]]
        assert d["kind"] == want, (d["row_no"], d["kind"], want, d["note"])
    return out


# ---------------------------------------------------------------------------
# 正解を計算する(取り込み・集計・朝の一覧)
# ---------------------------------------------------------------------------

def import_truth(rows: list[dict], board: Board, ledger: dict | None = None) -> dict:
    """ledger: すでに台帳にある案件(番号 → 値)。None なら初回。"""
    inserted, same, held = [], [], []
    for d in rows:
        k = d["values"].get(board.key_f)
        if d["kind"] != "inserted":
            held.append({"row_no": d["row_no"], "case_no": k, "kind": d["kind"],
                         "columns": [x["column"] for x in d["faults"]],
                         "reasons": d["faults"], "note": d["note"],
                         "amount_readable": d["amount_readable"]})
        elif ledger is not None and k in ledger:
            old = ledger[k]
            diff = [board.by_key[f["key"]]["label"] for f in board.fields
                    if old.get(f["key"]) != d["values"].get(f["key"])]
            if diff:
                held.append({"row_no": d["row_no"], "case_no": k, "kind": "differs",
                             "columns": diff, "reasons": [{"column": c, "why": "台帳の値と違う"} for c in diff],
                             "note": d["note"], "amount_readable": d["amount_readable"]})
            else:
                same.append(d)
        else:
            inserted.append(d)

    def amt(seq):
        return sum(x["amount_readable"] or 0 for x in seq)

    amount_excel = sum(d["amount_readable"] or 0 for d in rows)
    amount_checked = (sum(d["values"].get(board.amount_f) or 0 for d in inserted)
                      + sum(d["values"].get(board.amount_f) or 0 for d in same)
                      + amt(held))
    assert amount_excel == amount_checked
    by_kind: dict[str, int] = {}
    for h in held:
        by_kind[h["kind"]] = by_kind.get(h["kind"], 0) + 1
    res = {
        "rows_total": len(rows),
        "inserted": len(inserted),
        "same": len(same),
        "held": len(held),
        "held_by_kind": by_kind,
        "amount_excel": amount_excel,
        "amount_checked": amount_checked,
        "held_rows": held,
    }
    assert res["rows_total"] == res["inserted"] + res["same"] + res["held"]
    return res, inserted


def summary_truth(cases: list[dict], board: Board) -> dict:
    def add(bucket, name, amount):
        b = bucket.setdefault(name, {"count": 0, "amount": 0})
        b["count"] += 1
        if amount is not None:
            b["amount"] += amount

    by_status, by_owner, by_month = {}, {}, {}
    total = {"count": 0, "amount": 0}
    for c in cases:
        v = c["values"]
        a = v.get(board.amount_f)
        add(by_status, v[board.status_f], a)
        add(by_owner, v[board.owner_f], a)
        add(by_month, v.get(board.month_f) or "月なし", a)
        total["count"] += 1
        total["amount"] += a or 0
    # 並び: 状態は設定の順、担当はログイン名の順、月は古い順で「月なし」を最後
    return {
        "month_field": board.month_f,
        "total": total,
        "by_status": {s: by_status[s] for s in board.statuses if s in by_status},
        "by_owner": {o: by_owner[o] for o in sorted(by_owner)},
        "by_month": {m: by_month[m] for m in sorted(by_month, key=lambda m: (m == "月なし", m))},
    }


def morning_truth(cases: list[dict], board: Board, today: dt.date, changed_on: dt.date) -> dict:
    per_owner: dict[str, dict[str, list]] = {}
    stale = (today - changed_on).days >= board.stale_days
    for c in cases:
        v = c["values"]
        if v[board.status_f] in board.terminal:
            continue
        due = dt.date.fromisoformat(v[board.due_f]) if v.get(board.due_f) else None
        item = {"case_no": v[board.key_f], "title": v[board.title_f],
                "due": v.get(board.due_f), "status": v[board.status_f]}
        hits = []
        if due is not None and due < today:
            hits.append(("期限切れ", dict(item, days_overdue=(today - due).days)))
        elif due is not None and due <= today + dt.timedelta(days=board.approach_days):
            hits.append(("期限間近", item))
        if stale:
            hits.append(("止まったまま", dict(item, days_unchanged=(today - changed_on).days)))
        for cat, it in hits:
            o = per_owner.setdefault(v[board.owner_f], {"期限切れ": [], "期限間近": [], "止まったまま": []})
            o[cat].append(it)
    for o in per_owner.values():
        for lst in o.values():
            # 期限の早い順、同じなら番号順。期限が空は最後(仕様に書いていないので、ここで決めた)
            lst.sort(key=lambda x: (x["due"] is None, x["due"] or "", x["case_no"]))
    return {
        "today": today.isoformat(),
        "status_changed_on": changed_on.isoformat(),
        "days_since_change": (today - changed_on).days,
        "counts": {cat: sum(len(o[cat]) for o in per_owner.values())
                   for cat in ("期限切れ", "期限間近", "止まったまま")},
        "by_owner": {k: per_owner[k] for k in sorted(per_owner)},
    }


# ---------------------------------------------------------------------------
# Excel を書く
# ---------------------------------------------------------------------------

def write_xlsx(path: Path, plan: list, board: Board, *, sheet_title: str, preamble: list[list],
               column_order: list[str], header_text: dict[str, str]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    for line in preamble:
        ws.append(line)
    ws.append([header_text.get(k, board.by_key[k]["label"]) for k in column_order])
    row = ws.max_row
    for r in plan:
        row += 1
        if r is BLANK:
            continue  # 何も書かない行(空の行)
        for col, k in enumerate(column_order, start=1):
            v = r["cells"].get(k)
            w = written(v)
            if w is None:
                continue
            cell = ws.cell(row=row, column=col)
            cell.value = w
            if isinstance(v, AsText):
                # なぜ: openpyxl は「=」で始まる文字を数式にする。見本では文字のまま置きたい。
                cell.data_type = "s"
            if isinstance(w, (dt.date, dt.datetime)):
                cell.number_format = "yyyy/m/d"
    for col in range(1, len(column_order) + 1):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = 18
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    tmp.replace(path)


def verify_xlsx(path: Path, *, header_row: int, rows_total: int, expect_formula_rows: list[int],
                expect_text_eq_rows: list[int]) -> None:
    """書いた Excel を読み直し、仕込みが意図どおり入ったかだけを確かめる(正規化はしない)。"""
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    nonempty = [i for i, r in enumerate(ws.iter_rows(values_only=True), start=1)
                if i > header_row and any(c not in (None, "") for c in r)]
    assert len(nonempty) == rows_total, (len(nonempty), rows_total)
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i in expect_formula_rows:
            assert any(c is None for c in r)  # 保存された値が無い
        if i in expect_text_eq_rows:
            assert any(isinstance(c, str) and c.startswith("=") for c in r)
    wb.close()
    wb2 = load_workbook(path, read_only=False, data_only=False)
    ws2 = wb2.worksheets[0]
    for rn in expect_formula_rows:
        assert any(c.data_type == "f" for c in ws2[rn]), rn
    for rn in expect_text_eq_rows:
        assert any(c.data_type == "s" and str(c.value).startswith("=") for c in ws2[rn]), rn


def build_all(*, board_toml: str, users_toml: str, plan: list, out_dir: Path, cfg_path: Path,
              users_path: Path, key_prefix: str, sheet_title: str, preamble: list[list],
              column_order: list[str], header_text: dict[str, str], import_date: dt.date,
              morning_dates: list[dt.date], primary_date: dt.date,
              reimport_changes: dict[str, dict], about: str, generated_by: str) -> dict:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(board_toml, encoding="utf-8")
    users_path.write_text(users_toml, encoding="utf-8")
    # 書いたファイルを読み直して使う(正解と設定がずれないように)
    board = Board(cfg_path.read_text(encoding="utf-8"), users_path.read_text(encoding="utf-8"))

    assign_keys(plan, board, key_prefix)
    header_row = len(preamble) + 1
    rows = derive(plan, board, header_row + 1)
    first, inserted = import_truth(rows, board)
    ledger = {d["values"][board.key_f]: d["values"] for d in inserted}

    xlsx = out_dir / "cases.xlsx"
    write_xlsx(xlsx, plan, board, sheet_title=sheet_title, preamble=preamble,
               column_order=column_order, header_text=header_text)

    # 取り込みなおし: 2行だけ値を変え、残りは同じ。
    plan2 = copy.deepcopy(plan)
    changed = []
    for r in plan2:
        if r is not BLANK and r.get("tag") in reimport_changes:
            r["cells"].update(reimport_changes[r["tag"]])
            changed.append(r["tag"])
    assert sorted(changed) == sorted(reimport_changes), changed
    rows2 = derive(plan2, board, header_row + 1)
    second, inserted2 = import_truth(rows2, board, ledger=ledger)
    assert second["inserted"] == 0
    xlsx2 = out_dir / "cases_reimport.xlsx"
    write_xlsx(xlsx2, plan2, board, sheet_title=sheet_title, preamble=preamble,
               column_order=column_order, header_text=header_text)

    blank_rows = []
    rn = header_row
    for r in plan:
        rn += 1
        if r is BLANK:
            blank_rows.append(rn)
    formula_rows = [d["row_no"] for d, r in zip(rows, [p for p in plan if p is not BLANK])
                    if any(isinstance(v, Bad) and v.formula for v in r["cells"].values())]
    text_eq_rows = [d["row_no"] for d, r in zip(rows, [p for p in plan if p is not BLANK])
                    if any(isinstance(v, AsText) for v in r["cells"].values())]
    for p in (xlsx, xlsx2):
        verify_xlsx(p, header_row=header_row, rows_total=first["rows_total"],
                    expect_formula_rows=formula_rows, expect_text_eq_rows=text_eq_rows)

    differs = [{"row_no": h["row_no"], "case_no": h["case_no"], "columns": h["columns"]}
               for h in second["held_rows"] if h["kind"] == "differs"]
    truth = {
        "about": about,
        "generated_by": generated_by,
        "config": str(cfg_path.relative_to(SOLUTION)),
        "users": str(users_path.relative_to(SOLUTION)),
        "file": str(xlsx.relative_to(SOLUTION)),
        "sheet": sheet_title,
        "header_row": header_row,
        "data_first_row": header_row + 1,
        "blank_rows_ignored": blank_rows,
        "formula_rows": formula_rows,
        "text_starting_with_equals_rows": text_eq_rows,
        "import_date": import_date.isoformat(),
        "first_import": {**first, "inserted_cases": [
            {"row_no": d["row_no"], "case_no": d["values"][board.key_f], "values": d["values"]}
            for d in inserted]},
        "summary": summary_truth(inserted, board),
        "morning": {
            "primary_today": primary_date.isoformat(),
            "approach_days": board.approach_days,
            "stale_days": board.stale_days,
            "runs": [morning_truth(inserted, board, d, import_date) for d in morning_dates],
        },
        "reimport": {
            "file": str(xlsx2.relative_to(SOLUTION)),
            "precondition": "cases.xlsx を --commit で取り込んだ直後(保留は直さず・捨てずにそのまま)に取り込む",
            "rows_total": second["rows_total"],
            "inserted": second["inserted"],
            "same": second["same"],
            "held": second["held"],
            "held_by_kind": second["held_by_kind"],
            "amount_excel": second["amount_excel"],
            "amount_checked": second["amount_checked"],
            "differs_rows": differs,
            "held_rows": second["held_rows"],
        },
    }
    (out_dir / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return truth


# ===========================================================================
# ここから「サンプル設備工事(架空)」の仕込み
# ===========================================================================

BOARD_TOML = '''\
# 見本の設定: 架空の会社「サンプル設備工事(架空)」の営業の案件台帳(空調・給排水などの設備工事)。
# 会社・人・客先はすべて架空。tools/make_dev_data.py が書き出す(手で直したら、スクリプトも直す)。

[board]
name = "案件台帳(サンプル設備工事・架空)"
approach_days = 3
stale_days = 14
page_size = 50

[[fields]]
key = "case_no"
label = "案件番号"
type = "key"
required = true
max_len = 20
aliases = ["案件No", "案件NO", "No"]

[[fields]]
key = "title"
label = "案件名"
type = "text"
required = true
max_len = 60
title = true
aliases = ["件名", "工事名"]

[[fields]]
key = "customer"
label = "客先"
type = "text"
required = true
max_len = 40
aliases = ["顧客", "得意先"]

[[fields]]
key = "owner"
label = "担当"
type = "owner"
required = true
aliases = ["担当者", "営業担当"]

[[fields]]
key = "status"
label = "状態"
type = "status"
required = true
aliases = ["ステータス", "進捗"]

[[fields]]
key = "amount"
label = "見込み金額"
type = "int_yen"
required = false
amount = true
aliases = ["金額", "見込額"]

[[fields]]
key = "due"
label = "次の期限"
type = "date"
required = false
due = true
aliases = ["期限"]

[[fields]]
key = "order_month"
label = "受注予定月"
type = "month"
required = false
aliases = ["受注月"]

[[fields]]
key = "rank"
label = "確度"
type = "choice"
required = false
choices = ["A", "B", "C"]

[[fields]]
key = "memo"
label = "メモ"
type = "longtext"
required = false
max_len = 500
aliases = ["備考"]

[statuses]
order = ["引合い", "見積中", "提案中", "受注", "完了", "失注"]
terminal = ["完了", "失注"]

[[transitions]]
from = "引合い"
to = "見積中"

[[transitions]]
from = "見積中"
to = "提案中"

[[transitions]]
from = "提案中"
to = "受注"

[[transitions]]
from = "受注"
to = "完了"

[[transitions]]
from = "引合い"
to = "失注"

[[transitions]]
from = "見積中"
to = "失注"

[[transitions]]
from = "提案中"
to = "失注"

[[back_transitions]]
from = "提案中"
to = "見積中"

[[back_transitions]]
from = "受注"
to = "提案中"

[summary]
month_field = "order_month"
'''

USERS_TOML = '''\
# 見本の利用者(すべて架空)。パスワードは書かない(demo が乱数で作り、画面に1回だけ出す)。
# role: admin(管理者)/ lead(まとめ役)/ staff(担当)/ viewer(閲覧)

[[users]]
login = "takahashi"
display_name = "高橋 誠"
role = "admin"

[[users]]
login = "tanaka"
display_name = "田中 美咲"
role = "lead"

[[users]]
login = "sato"
display_name = "佐藤 健"
role = "staff"

[[users]]
login = "kato"
display_name = "加藤 由美"
role = "staff"

[[users]]
login = "ito"
display_name = "伊藤 翔"
role = "staff"

[[users]]
login = "nakamura"
display_name = "中村 花子"
role = "viewer"
'''

DISPLAY = {"tanaka": "田中 美咲", "sato": "佐藤 健", "kato": "加藤 由美", "ito": "伊藤 翔"}
OWNERS = ["sato", "kato", "ito", "sato", "kato", "ito", "tanaka"]  # まとめ役も少し持つ
BUILDINGS = ["みどり台ビル", "さくら坂病院", "ひかり野小学校", "青葉町マンション", "港南倉庫",
             "東雲オフィス", "若葉台ホテル", "しらかば保育園", "朝日ヶ丘工場", "つばめ通り商店会館"]
WORKS = ["空調更新工事", "給排水管更新", "受水槽交換", "換気設備改修", "ポンプ交換",
         "冷温水発生機更新", "衛生器具更新", "排水管高圧洗浄", "パッケージエアコン入替", "消火ポンプ整備"]
CUSTOMERS = ["サンプル商事(架空)", "架空ビル管理(架空)", "みどり台不動産(架空)", "さくら医療会(架空)",
             "ひかり野市教育委員会(架空)", "青葉住宅管理(架空)", "港南ロジ(架空)", "若葉ホテルズ(架空)"]
MEMOS = ["現地調査済み。図面は客先から受領", "相見積もりあり", "年度内の発注予定と聞いている",
         "前回工事の写真を共有済み", "夜間工事の可否を確認中"]
STATUS_WEIGHTS = {"引合い": 3, "見積中": 4, "提案中": 3, "受注": 2, "完了": 2, "失注": 1}

BASE = dt.date(2027, 1, 15)        # 朝の一覧の主な基準日
IMPORT_DATE = dt.date(2026, 12, 28)  # 取り込みの日(= status_changed_on)


def amount_form(rng, v: int):
    forms = [
        lambda: v,                          # 数値のセル
        lambda: W(f"{v:,}", v),
        lambda: W(f"¥{v:,}", v),
        lambda: W(f"{v}円", v),
        lambda: W(f"{v // 10000}万", v),
        lambda: W(f"{v // 10000}万円", v),
    ]
    return rng.choice(forms)()


def date_form(rng, d: dt.date):
    forms = [
        lambda: d,                                          # 日付のセル
        lambda: W(f"{d.year}/{d.month}/{d.day}", d),
        lambda: W(d.isoformat(), d),
        lambda: W(f"{d.year}年{d.month}月{d.day}日", d),
        lambda: W(f"R{d.year - 2018}.{d.month}.{d.day}", d),
        lambda: W(f"令和{d.year - 2018}年{d.month}月{d.day}日", d),
    ]
    return rng.choice(forms)()


def month_form(rng, y: int, m: int):
    ym = f"{y:04d}-{m:02d}"
    forms = [
        lambda: W(dt.date(y, m, rng.randint(1, 28)), ym),   # 日付のセル(その月)
        lambda: W(f"{y}/{m}", ym),
        lambda: W(ym, ym),
        lambda: W(f"{y}年{m}月", ym),
    ]
    return rng.choice(forms)()


def base_row(rng) -> dict:
    """読める、ふつうの行(書き方はばらす)。"""
    owner = rng.choice(OWNERS)
    status = rng.choices(list(STATUS_WEIGHTS), weights=list(STATUS_WEIGHTS.values()))[0]
    amount = None if rng.random() < 0.08 else amount_form(rng, rng.randrange(30, 2500) * 10000)
    due = None if rng.random() < 0.1 else date_form(rng, BASE + dt.timedelta(days=rng.randint(-30, 45)))
    if rng.random() < 0.15:
        month = None
    else:
        y, m = rng.choice([(2026, 12), (2027, 1), (2027, 2), (2027, 3), (2027, 4), (2027, 6)])
        month = month_form(rng, y, m)
    return {
        "case_no": Key(),
        "title": f"{rng.choice(BUILDINGS)} {rng.choice(WORKS)}",
        "customer": rng.choice(CUSTOMERS),
        "owner": owner if rng.random() < 0.6 else W(DISPLAY[owner], owner),
        "status": status,
        "amount": amount,
        "due": due,
        "order_month": month,
        "rank": rng.choice(["A", "B", "C", None]),
        "memo": rng.choice(MEMOS) if rng.random() < 0.25 else None,
    }


def make_plan(rng) -> list:
    def row(expect, note, tag=None, **over):
        cells = base_row(rng)
        cells.update(over)
        return {"cells": cells, "expect": expect, "note": note, "tag": tag}

    d = dt.date
    long_title = "つばめ通り商店会館 空調・換気・給排水・衛生器具・受水槽・消火設備 一括更新工事(第1期から第3期まで、夜間・休日工事を含む)"
    assert len(long_title) > 60
    S = [
        # --- 金額: 読める揺れ ---
        row("ok", "金額「1,200,000円」", amount=W("1,200,000円", 1200000)),
        row("ok", "金額「¥2,400,000」", amount=W("¥2,400,000", 2400000)),
        row("ok", "金額 全角の円記号「￥860,000」", amount=W("￥860,000", 860000)),
        row("ok", "金額 全角数字「３５０００００」", amount=W("３５０００００", 3500000)),
        row("ok", "金額「120万」", amount=W("120万", 1200000)),
        row("ok", "金額「1.2万」(小口の作業)", title="港南倉庫 排水管高圧洗浄(小口)", amount=W("1.2万", 12000)),
        row("ok", "金額「450万円」", amount=W("450万円", 4500000)),
        row("ok", "金額 空欄(任意の項目。件数にだけ数える)", amount=None),
        # --- 金額: 読めない ---
        row("invalid", "金額「約100万」は曖昧", amount=Bad("約100万", "「約」が付いた曖昧な表記")),
        row("invalid", "金額「50万〜」は範囲", amount=Bad("50万〜", "「〜」が付いた範囲の表記")),
        row("invalid", "金額が負の数", amount=Bad("-30000", "負の数")),
        row("invalid", "金額が整数でない数値のセル", amount=Bad(1250000.5, "整数でない数値のセル")),
        row("invalid", "金額が数式で、保存された値が無い(openpyxl は計算結果を保存できない)",
            amount=Bad("=SUM(1000000,200000)", "数式で、Excel が保存した値が無い", formula=True)),
        # --- 日付 ---
        row("ok", "期限「2027/1/5」", due=W("2027/1/5", d(2027, 1, 5))),
        row("ok", "期限「2027年1月20日」", due=W("2027年1月20日", d(2027, 1, 20))),
        row("ok", "期限「R8.1.5」(令和8年=2026年。1年以上過ぎた期限が残っている)", status="受注",
            due=W("R8.1.5", d(2026, 1, 5))),
        row("ok", "期限「令和8年2月3日」(完了済み)", status="完了", due=W("令和8年2月3日", d(2026, 2, 3))),
        row("ok", "期限「令和9年2月3日」", due=W("令和9年2月3日", d(2027, 2, 3))),
        row("ok", "期限 全角「２０２７/１/２２」", due=W("２０２７/１/２２", d(2027, 1, 22))),
        row("ok", "期限 日付のセル", due=d(2027, 1, 12)),
        row("invalid", "期限「1月5日」は年が無い", due=Bad("1月5日", "年が無い日付")),
        row("invalid", "期限「2027/2/30」はあり得ない日付", due=Bad("2027/2/30", "あり得ない日付")),
        row("ok", "期限 空欄(期限の判定から外れ、止まったままの判定だけ受ける)", status="見積中", due=None),
        # --- 状態 ---
        row("ok", "状態の前後に空白「 見積中 」", status=W(" 見積中 ", "見積中")),
        row("ok", "状態の中に全角空白「見積　中」", status=W("見積　中", "見積中")),
        row("invalid", "状態「検討中」は設定に無い", status=Bad("検討中", "設定に無い状態")),
        row("invalid", "状態が空", status=None),
        # --- 担当 ---
        row("ok", "担当 全角のログイン名「ｓａｔｏ」", owner=W("ｓａｔｏ", "sato")),
        row("ok", "担当 表示名「加藤 由美」", owner=W("加藤 由美", "kato")),
        row("invalid", "担当「鈴木 一郎」は登録されていない", owner=Bad("鈴木 一郎", "登録されていない担当")),
        # --- 必須の空欄・番号 ---
        row("invalid", "客先が空", customer=None),
        row("invalid", "案件番号が空", case_no=None),
        row("dup", "番号の重複(1つめ)", case_no=Key(group="D1")),
        row("dup", "番号の重複(2つめ)", case_no=Key(group="D1")),
        row("ok", "案件番号が全角", case_no=Key("fullwidth")),
        row("ok", "案件番号の前後に空白", case_no=Key("spaced")),
        # --- 文字 ---
        row("ok", "案件名が「=」で始まる(文字として入り、書き出しでも文字のまま)",
            title=AsText("=空調更新(第2期) みどり台ビル")),
        row("invalid", "案件名が60文字を超える", title=Bad(long_title, "60文字を超える")),
        row("ok", "案件名に半角カナ(text は NFKC をかけない。元のまま残る)", title="ﾎﾟﾝﾌﾟ交換(ｻﾝﾌﾟﾙ棟)"),
        row("ok", "案件名の前に空白(前後の空白は取る)",
            title=W("  さくら坂病院 給湯配管更新", "さくら坂病院 給湯配管更新")),
        row("ok", "メモが2行", memo="現地調査は1月中旬。\n鍵は管理室で借りる"),
        # --- 選択肢・月 ---
        row("ok", "確度 全角「Ｂ」", rank=W("Ｂ", "B")),
        row("invalid", "確度「S」は選択肢に無い", rank=Bad("S", "選択肢に無い")),
        row("invalid", "受注予定月「3月」は年が無い", order_month=Bad("3月", "年が無い月")),
        row("ok", "受注予定月 日付のセル(その月)", order_month=W(d(2027, 3, 15), "2027-03")),
        row("ok", "受注予定月「2027年3月」", order_month=W("2027年3月", "2027-03")),
        row("ok", "受注予定月 空欄(集計で「月なし」)", order_month=None),
        # --- 2つの誤り ---
        row("invalid", "担当が未登録で、期限もあり得ない(理由が2つ)",
            owner=Bad("鈴木 一郎", "登録されていない担当"), due=Bad("2027/2/30", "あり得ない日付")),
        # --- メモだけの行(上の行の補足を、下の行に書いてしまった) ---
        {"cells": {"memo": "※上の案件の補足: 現地調査は1月に延期"}, "expect": "invalid",
         "note": "メモだけの行。必須がすべて空", "tag": None},
        # --- 朝の一覧の境目(基準日 2027-01-15、間近は3日) ---
        row("ok", "期限 2027-01-14(1日過ぎ)", owner="sato", status="見積中", due=d(2027, 1, 14)),
        row("ok", "期限 2027-01-15(当日=間近)", owner="kato", status="提案中", due=W("2027/1/15", d(2027, 1, 15))),
        row("ok", "期限 2027-01-18(基準日+3=間近の端)", owner="ito", status="引合い", due=W("2027-01-18", d(2027, 1, 18))),
        row("ok", "期限 2027-01-19(基準日+4=どれにも当たらない。止まったままには当たる)", owner="tanaka",
            status="受注", due=d(2027, 1, 19)),
        row("ok", "終わりの状態(完了)で期限が過ぎている → 朝の一覧に出ない", owner="kato", status="完了",
            due=d(2026, 12, 20)),
        row("ok", "終わりの状態(失注)で期限が過ぎている → 朝の一覧に出ない", owner="ito", status="失注",
            due=W("2027/1/10", d(2027, 1, 10))),
        # --- 取り込みなおしで変える2行 ---
        row("ok", "取り込みなおしで金額を変える行", tag="reimport_amount", owner="sato", status="提案中",
            amount=3000000),
        row("ok", "取り込みなおしで状態を変える行", tag="reimport_status", owner="ito", status="見積中",
            amount=W("80万", 800000)),
    ]
    R = [row("ok", "ふつうの行") for _ in range(20)]
    plan = S + R
    rng.shuffle(plan)
    # 途中に、まったく空の行を1つ置く(数えない)
    plan.insert(30, BLANK)
    return plan


def main() -> None:
    rng = random.Random(20261219)  # 固定。何度作っても同じ Excel と正解になる
    plan = make_plan(rng)
    truth = build_all(
        board_toml=BOARD_TOML, users_toml=USERS_TOML, plan=plan, out_dir=SAMPLE,
        cfg_path=SAMPLE / "config" / "board.toml", users_path=SAMPLE / "users.toml",
        key_prefix="SK-2026-", sheet_title="案件一覧",
        preamble=[["案件管理表(サンプル設備工事・架空)"],
                  ["2026年12月末時点", None, "※営業部で更新。行の追加は一番下に"]],
        # なぜ客先と案件名を入れ替えるか: 見出しで列を照らす(並びに頼らない)ことを確かめるため
        column_order=["case_no", "customer", "title", "owner", "status", "amount", "due",
                      "order_month", "rank", "memo"],
        # 別名と、見出しの前後の空白
        header_text={"case_no": "案件No", "amount": "金額", "status": "状態 "},
        import_date=IMPORT_DATE,
        morning_dates=[dt.date(2027, 1, 10), dt.date(2027, 1, 11), BASE],
        primary_date=BASE,
        reimport_changes={"reimport_amount": {"amount": 3300000},
                          "reimport_status": {"status": "提案中"}},
        about="サンプル設備工事(架空)の案件台帳の取り込みの見本と、その正解。tools/make_dev_data.py が仕込みの表から作る",
        generated_by="tools/make_dev_data.py",
    )
    fi = truth["first_import"]
    print(f"cases.xlsx: rows_total={fi['rows_total']} inserted={fi['inserted']} held={fi['held']} "
          f"{fi['held_by_kind']} amount_excel={fi['amount_excel']}")
    ri = truth["reimport"]
    print(f"cases_reimport.xlsx: same={ri['same']} held={ri['held']} {ri['held_by_kind']}")


if __name__ == "__main__":
    main()
