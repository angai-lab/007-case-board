"""朝の一覧(§8)・集計(§9)・Excel の書き出し(§10)。画面・CLI・書き出しで同じ関数を使う。"""
import datetime as dt
import os
from pathlib import Path

from .errors import BoardError
from .fsutil import new_tmp, publish_new, write_atomic

NO_MONTH = "月なし"
NO_OWNER_FILE = "_no_owner"  # ログイン名は英数字で始まるので、この名前とは重ならない


def compute_morning(board, today: dt.date) -> dict:
    """基準日 today だけで判定する。今の時刻は見ない。"""
    if not isinstance(today, dt.date) or isinstance(today, dt.datetime):
        raise BoardError("基準日は YYYY-MM-DD の日付で渡してください。")
    c = board.cfg
    names = board.display_names()
    near = today + dt.timedelta(days=c.approach_days)
    groups: dict[str | None, list] = {}
    counts = {"overdue": 0, "approaching": 0, "stale": 0}
    title_key = c.title_field.key if c.title_field else None
    for case in board.all_cases():
        if case["status"] in c.terminal:
            continue
        kinds, item = [], {"case_no": case["case_no"], "title": case["values"].get(title_key) if title_key else None,
                           "due": case["due"], "status": case["status"], "status_changed_on": case["status_changed_on"]}
        if case["due"]:
            due = dt.date.fromisoformat(case["due"])
            if due < today:
                kinds.append("overdue")
                item["days_over"] = (today - due).days
            elif due <= near:
                kinds.append("approaching")
                item["days_left"] = (due - today).days
        since = dt.date.fromisoformat(case["status_changed_on"])
        if (today - since).days >= c.stale_days:
            kinds.append("stale")
            item["stale_for"] = (today - since).days
        if kinds:
            item["kinds"] = kinds
            for k in kinds:
                counts[k] += 1
            groups.setdefault(case["owner"], []).append(item)
    out = []
    for owner in sorted(groups, key=lambda o: (o is None, o or "")):
        items = sorted(groups[owner], key=lambda i: (i["due"] is None, i["due"] or "", i["case_no"]))
        out.append({"owner": owner, "display_name": names.get(owner, owner) if owner else None, "items": items})
    return {"today": today.isoformat(), "approach_days": c.approach_days, "stale_days": c.stale_days,
            "counts": counts, "groups": out}


def render_notice(board, group: dict, result: dict) -> str:
    c = board.cfg
    due_l = c.due_field.label if c.due_field else "due"
    st_l = c.status_field.label
    who = f"{group['display_name']} さん" if group["owner"] else f"『{c.owner_field.label}』が空の案件"
    lines = [f"{who}への知らせ(下書き)",
             f"基準日 {result['today']} の確認です。このファイルは下書きで、送るのは人です。", ""]

    def line(i, extra):
        t = f" {i['title']}" if i.get("title") else ""
        return f"- {i['case_no']}{t} / {extra} / {st_l}: {i['status']}"
    sections = [
        ("overdue", f"■ {due_l}を過ぎています",
         lambda i: f"{due_l} {i['due']}({i['days_over']}日過ぎ)"),
        ("approaching", f"■ {due_l}が{result['approach_days']}日以内です",
         lambda i: f"{due_l} {i['due']}(" + ("今日" if i["days_left"] == 0 else f"あと{i['days_left']}日") + ")"),
        ("stale", f"■ {st_l}が{result['stale_days']}日以上変わっていません",
         lambda i: f"{i['status_changed_on']} から {i['stale_for']}日"),
    ]
    for kind, head, fmt in sections:
        items = [i for i in group["items"] if kind in i["kinds"]]
        if items:
            lines.append(f"{head}({len(items)}件)")
            lines += [line(i, fmt(i)) for i in items]
            lines.append("")
    return "\n".join(lines)


def write_outbox(board, result: dict) -> list[Path]:
    """outbox/<基準日>/<ログイン名>.txt。同じ基準日で作りなおすと同じ名前に上書きし、もう載らない人の古い下書きは消す。"""
    d = board.data_dir / "outbox" / result["today"]
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for g in result["groups"]:
        p = d / f"{g['owner'] or NO_OWNER_FILE}.txt"
        write_atomic(p, render_notice(board, g, result).encode("utf-8"))
        paths.append(p)
    keep = {p.name for p in paths}
    for old in d.glob("*.txt"):
        if old.name not in keep:
            old.unlink()
    return paths


def _month_of(v) -> str:
    return v[:7] if v else NO_MONTH


def compute_summary(board) -> dict:
    """status 別・受け持ち別・月別の件数と額。額が空の案件は件数にだけ数える。"""
    c = board.cfg
    cases = board.all_cases()
    names = board.display_names()

    def add(d, k, amt):
        e = d.setdefault(k, {"key": k, "count": 0, "amount": 0})
        e["count"] += 1
        e["amount"] += amt or 0
    by_status = {s: {"key": s, "count": 0, "amount": 0} for s in c.order}
    by_owner, by_month = {}, {}
    total = {"count": 0, "amount": 0}
    for case in cases:
        amt = case["amount"]
        total["count"] += 1
        total["amount"] += amt or 0
        add(by_status, case["status"], amt)
        add(by_owner, case["owner"], amt)
        if c.month_field:
            add(by_month, _month_of(case["values"].get(c.month_field)), amt)
    owners = []
    for k in sorted(by_owner, key=lambda o: (o is None, o or "")):
        e = by_owner[k]
        e["display_name"] = names.get(k, k) if k else None
        owners.append(e)
    months = [by_month[k] for k in sorted(by_month, key=lambda m: (m == NO_MONTH, m))]
    return {"total": total, "by_status": list(by_status.values()), "by_owner": owners, "by_month": months}


def _put(ws, r: int, col: int, v) -> None:
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if v is None:
        return
    cell = ws.cell(row=r, column=col)
    if isinstance(v, int) and not isinstance(v, bool):
        cell.value = v
        return
    cell.value = ILLEGAL_CHARACTERS_RE.sub("", str(v))
    # = + - @ で始まる文字を、Excel が数式として動かさないよう、型を文字列に固定する
    cell.data_type = "s"


def export_xlsx(board, actor, out=None) -> Path:
    from openpyxl import Workbook
    c = board.cfg
    now = board.clock()
    if out is None:
        d = board.data_dir / "exports"
        d.mkdir(parents=True, exist_ok=True)
        stem = f"case-board-{now.strftime('%Y%m%d-%H%M%S')}"
        dest, n = d / f"{stem}.xlsx", 2
        while dest.exists():
            dest, n = d / f"{stem}-{n}.xlsx", n + 1
    else:
        dest = Path(out)
        if dest.suffix.lower() != ".xlsx":
            raise BoardError("書き出す先は .xlsx の名前にしてください。")
        if dest.exists():
            raise BoardError(f"{dest.name} はすでにあります。前の書き出しを上書きしないので、別の名前にしてください。")
        dest.parent.mkdir(parents=True, exist_ok=True)
    cases = board.all_cases()
    summ = compute_summary(board)

    wb = Workbook()
    ws = wb.active
    ws.title = "案件一覧"
    heads = [f.label for f in c.fields] + ["版", "最終更新日時", "最終更新者"]
    for j, h in enumerate(heads, 1):
        _put(ws, 1, j, h)
    for i, case in enumerate(cases, 2):
        for j, f in enumerate(c.fields, 1):
            _put(ws, i, j, case["values"].get(f.key))
        _put(ws, i, len(c.fields) + 1, case["version"])
        _put(ws, i, len(c.fields) + 2, case["updated_at"])
        _put(ws, i, len(c.fields) + 3, case["updated_by"])
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("集計")
    r = 1
    for title, rows, label in ((c.status_field.label, summ["by_status"], None),
                               (c.owner_field.label, summ["by_owner"], "display_name"),
                               ((c.get_field(c.month_field).label if c.month_field else None), summ["by_month"], None)):
        if title is None:
            continue
        for j, h in enumerate([title, "件数", "合計(円)"], 1):
            _put(ws2, r, j, h)
        r += 1
        for e in rows:
            k = e.get(label) if label and e.get(label) else e["key"]
            _put(ws2, r, 1, k if k is not None else "(空)")
            _put(ws2, r, 2, e["count"])
            _put(ws2, r, 3, e["amount"])
            r += 1
        r += 1
    _put(ws2, r, 1, "合計")
    _put(ws2, r, 2, summ["total"]["count"])
    _put(ws2, r, 3, summ["total"]["amount"])

    ws3 = wb.create_sheet("出力の情報")
    for i, (k, v) in enumerate((("台帳", c.name), ("作った日時", now.isoformat(timespec="seconds")),
                                ("作った人", actor.login), ("件数", summ["total"]["count"]),
                                ("合計(円)", summ["total"]["amount"])), 1):
        _put(ws3, i, 1, k)
        _put(ws3, i, 2, v)

    tmp = new_tmp(dest.parent)
    try:
        wb.save(tmp)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
    except BaseException:
        os.unlink(tmp)
        raise
    try:
        publish_new(tmp, dest)
    except FileExistsError:
        raise BoardError(f"{dest.name} は書き出しの途中で別に作られました。もう一度書き出してください。") from None
    return dest
