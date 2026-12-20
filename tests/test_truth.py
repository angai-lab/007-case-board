"""見本の Excel を取り込み、別の作り手が仕込みの表から作った正解(truth.json)と突き合わせる(C01・C02・C03・C08・C10・C15)。

正解はツールを動かした結果から作っていない(tools/make_dev_data.py)。ここが合わなければ、どちらかの読み違い。
"""
import datetime as dt
import json
import tomllib
from pathlib import Path

import pytest

from case_board.board import Board

ROOT = Path(__file__).resolve().parents[1]
KIND = {"期限切れ": "overdue", "期限間近": "approaching", "止まったまま": "stale"}


def _setup(tmp_path, base: Path, truth: dict):
    users = tomllib.loads((ROOT / truth["users"]).read_text(encoding="utf-8"))["users"]
    day = dt.date.fromisoformat(truth["import_date"])
    clock = lambda: dt.datetime.combine(day, dt.time(9, 0)).astimezone()  # noqa: E731
    first = next(u for u in users if u["role"] == "admin")
    b = Board.create(tmp_path / "d", ROOT / truth["config"], first["login"], first["display_name"],
                     "pass-word-12345", clock=clock)
    admin = b.user_by_login(first["login"])
    for u in users:
        if u is not first:
            b.add_user(admin, u["login"], u["display_name"], u["role"], "pass-word-12345")
    return b, admin


def _held(r):
    return sorted((h["row_no"], h["kind"]) for h in r["held_rows"])


CASES = [ROOT / "sample-data" / "truth.json", ROOT / "sample-data" / "second" / "truth.json"]


@pytest.mark.parametrize("truth_path", CASES, ids=["設備工事", "修繕の受付"])
def test_truth(tmp_path, truth_path):
    if not truth_path.is_file():
        pytest.skip("見本がまだない")
    t = json.loads(truth_path.read_text(encoding="utf-8"))
    b, admin = _setup(tmp_path, truth_path.parent, t)

    r = b.run_import(admin, ROOT / t["file"], commit=True)
    f = t["first_import"]
    assert r["status"] == "committed"
    for k in ("rows_total", "inserted", "same", "held", "amount_excel", "amount_checked"):
        assert r[k] == f[k], k
    assert _held(r) == sorted((h["row_no"], h["kind"]) for h in f["held_rows"])

    s = b.summary(admin)
    ts = t["summary"]
    assert (s["total"]["count"], s["total"]["amount"]) == (ts["total"]["count"], ts["total"]["amount"])
    for mine, theirs in (("by_status", "by_status"), ("by_owner", "by_owner"), ("by_month", "by_month")):
        got = {(e["key"] if e["key"] is not None else "月なし"): (e["count"], e["amount"])
               for e in s[mine] if e["count"]}
        exp = {k: (v["count"], v["amount"]) for k, v in ts[theirs].items()}
        assert got == exp, mine

    for run in t["morning"]["runs"]:
        m = b.morning(admin, dt.date.fromisoformat(run["today"]))
        assert {KIND[k]: v for k, v in run["counts"].items()} == m["counts"], run["today"]
        got = {(g["owner"], k, i["case_no"]) for g in m["groups"] for i in g["items"] for k in i["kinds"]}
        exp = {(o, KIND[k], i["case_no"]) for o, ks in run["by_owner"].items() for k, items in ks.items() for i in items}
        assert got == exp, run["today"]

    ri = t["reimport"]
    r2 = b.run_import(admin, ROOT / ri["file"], commit=True)
    for k in ("rows_total", "inserted", "same", "held", "amount_excel", "amount_checked"):
        assert r2[k] == ri[k], ("reimport", k)
    assert sorted(h["row_no"] for h in r2["held_rows"] if h["kind"] == "differs") == sorted(x["row_no"] for x in ri["differs_rows"])
