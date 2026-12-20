"""§5 ログイン・パスワード・セッション(C13 のうちサーバーの層で確かめられるもの)。"""
import sqlite3

import pytest
from conftest import PW

from case_board import auth
from case_board.errors import BoardError, Locked, LoginFailed


def test_C13_password_is_stored_irreversibly(board):
    with sqlite3.connect(board.db_path) as con:
        h = con.execute("SELECT pw_hash FROM users WHERE login='staff1'").fetchone()[0]
    assert PW not in h and h.startswith("scrypt$16384$8$1$")
    assert auth.verify_password(PW, h) and not auth.verify_password(PW + "x", h)
    with pytest.raises(BoardError, match="12文字以上"):
        auth.check_policy("short")


def test_C13_login_session_and_logout(board, clock):
    s = board.login("staff1", PW)
    assert s.user.login == "staff1" and len(s.token) >= 40 and s.csrf
    with sqlite3.connect(board.db_path) as con:
        stored = con.execute("SELECT token_sha256 FROM sessions").fetchone()[0]
    assert stored == auth.token_hash(s.token) and s.token not in stored
    assert board.session(s.token).user.login == "staff1"
    assert board.session("nonsense") is None and board.session(None) is None
    clock.advance(hours=8, seconds=1)
    assert board.session(s.token) is None  # 8時間で切れる
    s2 = board.login("staff1", PW)
    board.logout(s2.token)
    assert board.session(s2.token) is None


def test_C13_lockout_after_five_failures(board, clock):
    for i in range(4):
        with pytest.raises(LoginFailed):
            board.login("staff1", "wrong-password-xx")
    with pytest.raises(Locked):
        board.login("staff1", "wrong-password-xx")  # 5回目で断り始める
    with pytest.raises(Locked):
        board.login("staff1", PW)                    # 断っている間は正しくても断る
    clock.advance(minutes=15, seconds=1)
    assert board.login("staff1", PW).user.login == "staff1"
    with sqlite3.connect(board.db_path) as con:
        rows = con.execute("SELECT actor, note, after, before FROM audit WHERE action='login_failed'").fetchall()
    assert len(rows) == 6
    assert all(r[0] == "staff1" and r[2] is None and r[3] is None for r in rows)  # 入れたパスワードは残さない
    assert not any("wrong" in (r[1] or "") for r in rows)


def test_unknown_and_disabled_users_get_same_message(board, u):
    with pytest.raises(LoginFailed) as e1:
        board.login("nobody", PW)
    board.disable_user(u["admin"], "staff2")
    with pytest.raises(LoginFailed) as e2:
        board.login("staff2", PW)
    assert str(e1.value) == str(e2.value)


def test_disable_and_reset_password_end_sessions(board, u):
    s = board.login("staff1", PW)
    board.reset_password(u["admin"], "staff1", "another-password-1")
    assert board.session(s.token) is None
    with pytest.raises(LoginFailed):
        board.login("staff1", PW)
    s = board.login("staff1", "another-password-1")
    board.disable_user(u["admin"], "staff1")
    assert board.session(s.token) is None


def test_user_input_checks(board, u):
    with pytest.raises(BoardError, match="ログイン名"):
        board.add_user(u["admin"], "Bad Name", "x", "staff", PW)
    with pytest.raises(BoardError, match="すでに使われて"):
        board.add_user(u["admin"], "staff1", "x", "staff", PW)
    with pytest.raises(BoardError, match="役割"):
        board.add_user(u["admin"], "new1", "x", "boss", PW)
    names = [x["login"] for x in board.list_users(u["admin"])]
    assert names == sorted(names) and "pw_hash" not in board.list_users(u["admin"])[0]
