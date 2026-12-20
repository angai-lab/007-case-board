"""§11 控えと戻し(C12)・§13 処理の記録(C14)。"""
import datetime as dt
import zipfile

import pytest
from conftest import CFG, PW, make_xlsx, row, seed

from case_board import backup, logs
from case_board.board import Board
from case_board.errors import BoardError, Conflict, ValidationError

SECRETS = ["秘密の件名XYZ", "極秘商事", "7654321", "7,654,321", "メモ内容QQ", PW]


def test_C12_backup_then_restore_has_same_counts(board, u, tmp_path):
    seed(board, u["admin"], tmp_path, [row("A-1", yen=100), row("A-2", yen=250), row("A-3", yen="約1万")])
    board.update_case(u["staff1"], "A-1", 1, {"subject": "直した"})
    before = board.stats()
    out = tmp_path / "bk" / "board.zip"
    assert backup.backup(board.data_dir, out) == before
    with pytest.raises(BoardError, match="上書きしない"):
        backup.backup(board.data_dir, out)
    with zipfile.ZipFile(out) as z:
        assert {"board.db", "board.toml", "manifest.json"} <= set(z.namelist())
    after = backup.restore(out, tmp_path / "restored")
    assert after == before and after["cases"] == 2 and after["amount"] == 350 and after["held_open"] == 1
    b2 = Board(tmp_path / "restored")
    assert b2.get_case(b2.user_by_login("admin"), "A-1")["values"]["subject"] == "直した"
    assert b2.login("staff1", PW).user.login == "staff1"
    with pytest.raises(BoardError, match="空ではありません"):
        backup.restore(out, tmp_path / "restored")


def test_restore_refuses_broken_archives(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(BoardError, match="入っていません"):
        backup.restore(bad, tmp_path / "r1")
    assert not (tmp_path / "evil.txt").exists()
    junk = tmp_path / "junk.zip"
    with zipfile.ZipFile(junk, "w") as z:
        z.writestr("board.db", b"not sqlite" * 100)
        z.writestr("board.toml", CFG.read_text(encoding="utf-8"))
    with pytest.raises(BoardError, match="壊れている"):
        backup.restore(junk, tmp_path / "r2")
    assert not any((tmp_path / "r2").iterdir())


def test_C14_logs_have_no_case_content(board, u, tmp_path):
    p = make_xlsx(tmp_path / "in.xlsx", [row("L-1", subject="秘密の件名XYZ", client="極秘商事", yen=7654321,
                                              remarks="メモ内容QQ"), row("L-2", yen="約7654321")])
    board.run_import(u["admin"], p)
    board.run_import(u["admin"], p, commit=True)
    board.update_case(u["staff1"], "L-1", 1, {"remarks": "メモ内容QQ 追記"})
    with pytest.raises(Conflict) as ce:
        board.update_case(u["lead1"], "L-1", 1, {"client": "極秘商事2"})
    with pytest.raises(ValidationError) as ve:
        board.update_case(u["lead1"], "L-1", 2, {"yen": "約7654321"})
    for e in (ce.value, ve.value):  # 画面に出す文にも、内容の値を入れない
        assert not any(s in str(e) for s in SECRETS)
    with pytest.raises(Exception):
        board.login("staff1", "秘密の件名XYZ-pass")
    board.login("staff1", PW)
    board.morning(u["viewer1"], dt.date(2026, 3, 1))
    board.write_outbox(u["viewer1"], dt.date(2026, 3, 1))
    board.summary(u["viewer1"])
    board.export_xlsx(u["viewer1"])
    logs.unexpected("serve", ValueError("秘密の件名XYZ 7654321"), user="staff1")
    text = (board.data_dir / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "action=import" in text and "action=update" in text and "result=conflict" in text
    assert "result=error:ValueError" in text
    for s in SECRETS:
        assert s not in text, s


def test_max_amounts_sum_in_summary_backup_and_restore(board, u, tmp_path):
    # 上限ちょうど(1兆円)の案件が58件あっても、合計(SUM)があふれず、集計・控え・戻しが動く
    seed(board, u["admin"], tmp_path, [row(f"M-{i:02d}", yen=10**12) for i in range(58)])
    want = 58 * 10**12
    assert board.stats()["amount"] == want
    assert board.summary(u["viewer1"])["total"]["amount"] == want
    out = tmp_path / "bk" / "max.zip"
    assert backup.backup(board.data_dir, out)["amount"] == want
    assert backup.restore(out, tmp_path / "restored")["amount"] == want
    assert board.export_xlsx(u["viewer1"]).is_file()


def test_restored_old_backup_gets_audit_overwrite_trigger(board, u, tmp_path):
    import sqlite3
    seed(board, u["admin"], tmp_path, [row("A-1")])
    out = tmp_path / "bk" / "old.zip"
    backup.backup(board.data_dir, out)
    # トリガーを足す前の控えを作る: 控えの中の台帳からトリガーを外して詰めなおす
    work = tmp_path / "work"
    work.mkdir()
    with zipfile.ZipFile(out) as z:
        z.extractall(work)
    con = sqlite3.connect(work / "board.db")
    con.execute("DROP TRIGGER audit_no_overwrite")
    con.commit()
    con.close()
    old = tmp_path / "bk" / "old2.zip"
    with zipfile.ZipFile(old, "w") as z:
        for m in ("board.db", "board.toml", "manifest.json"):
            z.write(work / m, m)
    backup.restore(old, tmp_path / "restored")
    con = sqlite3.connect(tmp_path / "restored" / "board.db")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT OR REPLACE INTO audit(seq, at, actor, action) VALUES(1, 'x', 'x', 'x')")
    con.close()


def test_password_typed_as_login_name_is_not_recorded(board, u):
    import sqlite3
    typed = "Secret Pass!2026"  # ログイン名の決まりに合わない(パスワードを打ち間違えた想定)
    with pytest.raises(Exception):
        board.login(typed, "x")
    with pytest.raises(Exception):
        board.login("nobody", "x")  # 決まりに合う名前は、いなくても残す(探られた名前を見るため)
    con = sqlite3.connect(board.db_path)
    actors = [r[0] for r in con.execute("SELECT actor FROM audit WHERE action='login_failed' ORDER BY seq")]
    con.close()
    assert actors == ["-", "nobody"]
    text = (board.data_dir / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "Secret" not in text and "Pass" not in text and "2026" not in text.split("user=")[-1]
