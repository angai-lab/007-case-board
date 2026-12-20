import datetime as dt
from pathlib import Path

import pytest
from openpyxl import Workbook

from case_board import logs
from case_board.board import Board

FIX = Path(__file__).resolve().parent / "fixtures"
CFG = FIX / "board.toml"
PW = "correct-horse-battery"  # テスト用の値(実在のサービスのものではない)
HEAD = ["管理番号", "件名", "顧客", "見込額", "納期", "計上月", "区分", "営業担当", "進捗", "備考"]
JST = dt.timezone(dt.timedelta(hours=9))


class Clock:
    def __init__(self, t: dt.datetime):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += dt.timedelta(**kw)


@pytest.fixture(autouse=True)
def _logs():
    yield
    logs.detach_all()


@pytest.fixture
def clock():
    return Clock(dt.datetime(2026, 1, 5, 9, 0, 0, tzinfo=JST))


@pytest.fixture
def board(tmp_path, clock):
    b = Board.create(tmp_path / "data", CFG, "admin", "管理者", PW, clock=clock)
    a = b.user_by_login("admin")
    b.add_user(a, "lead1", "佐藤 一郎", "lead", PW)
    b.add_user(a, "staff1", "鈴木 花子", "staff", PW)
    b.add_user(a, "staff2", "高橋 次郎", "staff", PW)
    b.add_user(a, "viewer1", "田中 三郎", "viewer", PW)
    return b


@pytest.fixture
def u(board):
    return {k: board.user_by_login(k) for k in ("admin", "lead1", "staff1", "staff2", "viewer1")}


def make_xlsx(path: Path, rows, head=HEAD, pre=()) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "台帳"
    for r in pre:
        ws.append(list(r))
    ws.append(list(head))
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


def row(no, subject="件A", client="架空商事", yen=1000, due="2026/1/10", month="2026/1", kind="新規",
        rep="staff1", stage="引合", remarks=None):
    return [no, subject, client, yen, due, month, kind, rep, stage, remarks]


def seed(board, admin, tmp_path, rows):
    p = make_xlsx(tmp_path / "seed.xlsx", rows)
    r = board.run_import(admin, p, commit=True)
    assert r["status"] == "committed", r
    return r
