"""§2 設定の検査と、CLI の入口(init・user・import・morning・summary・export・backup・restore・demo)。"""
import io
import sqlite3

import pytest
from conftest import CFG, PW, make_xlsx, row

from case_board import cli
from case_board.config import load_config
from case_board.errors import ConfigError

BASE = CFG.read_text(encoding="utf-8")


@pytest.mark.parametrize("old,new,needle", [
    ('type = "int_yen"', 'type = "yen"', "type = 'yen' は使えません"),
    ('type = "owner"', 'type = "text"', 'type = "owner" の項目が 0 個'),
    ('label = "顧客"\ntype = "text"', 'label = "顧客"\ntype = "key"', 'type = "key" の項目が 2 個'),
    ('from = "受注"\nto = "完了"', 'from = "受注"\nto = "完成"', "to = '完成' が、[statuses] の order にありません"),
    ('month_field = "book_month"', 'month_field = "subject"', "month_field"),
    ('key = "client"', 'key = "Client"', "key = 'Client' が使えません"),
    ('approach_days = 3', 'approach_days = "3"', "approach_days"),
    ('[board]', '[board\n', "TOML として読めません"),
])
def test_broken_config_stops_with_where_and_how(tmp_path, old, new, needle):
    p = tmp_path / "board.toml"
    assert old in BASE
    p.write_text(BASE.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        load_config(p)
    assert needle in str(e.value)


def _run(monkeypatch, capsys, *argv, stdin=""):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_end_to_end(tmp_path, monkeypatch, capsys):
    d = str(tmp_path / "data")
    code, out, _ = _run(monkeypatch, capsys, "init", "--data", d, "--admin", "admin", "--config", str(CFG),
                        "--password-stdin", stdin=PW + "\n")
    assert code == 0 and "作りました" in out
    code, _, err = _run(monkeypatch, capsys, "init", "--data", d, "--admin", "admin", "--config", str(CFG),
                        "--password-stdin", stdin=PW + "\n")
    assert code == 2 and "すでに台帳" in err
    for login, role in (("staff1", "staff"), ("lead1", "lead")):
        code, _, _ = _run(monkeypatch, capsys, "user", "add", "--data", d, "--as", "admin", "--login", login,
                          "--name", login.upper(), "--role", role, "--password-stdin", stdin=PW + "\n")
        assert code == 0
    code, _, err = _run(monkeypatch, capsys, "user", "add", "--data", d, "--as", "staff1", "--login", "x9",
                        "--name", "x", "--role", "admin", "--password-stdin", stdin=PW + "\n")
    assert code == 3 and "管理者" in err
    code, _, err = _run(monkeypatch, capsys, "user", "add", "--data", d, "--as", "admin", "--login", "x9",
                        "--name", "x", "--role", "staff", "--password-stdin", stdin="short\n")
    assert code == 2 and "12文字以上" in err
    assert _run(monkeypatch, capsys, "user", "role", "--data", d, "--as", "admin", "--login", "staff1", "--role", "viewer")[0] == 0
    assert _run(monkeypatch, capsys, "user", "role", "--data", d, "--as", "admin", "--login", "staff1", "--role", "staff")[0] == 0
    assert _run(monkeypatch, capsys, "user", "reset-password", "--data", d, "--as", "admin", "--login", "staff1",
                "--password-stdin", stdin="new-password-123\n")[0] == 0

    x = make_xlsx(tmp_path / "in.xlsx", [row("A-1", due="2026/1/2"), row("A-2", yen="約1万")])
    code, out, _ = _run(monkeypatch, capsys, "import", str(x), "--data", d, "--as", "lead1")
    assert code == 0 and "確かめただけ" in out and "保留 3行目" in out
    code, out, _ = _run(monkeypatch, capsys, "import", str(x), "--data", d, "--as", "lead1", "--commit")
    assert code == 0 and "台帳に入れました" in out
    code, _, err = _run(monkeypatch, capsys, "import", str(x), "--data", d, "--as", "staff1")
    assert code == 3

    code, out, _ = _run(monkeypatch, capsys, "morning", "--data", d, "--today", "2026-01-05")
    assert code == 0 and out.splitlines()[0] == "基準日: 2026-01-05(--today で指定)"
    assert "A-1" in out and "件A" not in out  # 端末には名前を出さない(下書きのファイルにだけ書く)
    assert (tmp_path / "data" / "outbox" / "2026-01-05" / "staff1.txt").exists()
    code, out, _ = _run(monkeypatch, capsys, "summary", "--data", d)
    assert code == 0 and "合計: 1件 1,000円" in out
    code, out, _ = _run(monkeypatch, capsys, "export", "--data", d)
    assert code == 0 and "書き出しました" in out
    bk = tmp_path / "bk.zip"
    assert _run(monkeypatch, capsys, "backup", "--data", d, "--out", str(bk))[0] == 0
    code, out, _ = _run(monkeypatch, capsys, "restore", str(bk), "--data", str(tmp_path / "r"))
    assert code == 0 and "案件 1件" in out
    code, _, err = _run(monkeypatch, capsys, "restore", str(bk), "--data", str(tmp_path / "r"))
    assert code == 2 and "空ではありません" in err
    code, _, err = _run(monkeypatch, capsys, "summary", "--data", str(tmp_path / "nowhere"))
    assert code == 2 and "board.db がありません" in err
    log = (tmp_path / "data" / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "件A" not in log and PW not in log


def test_cli_unexpected_error_shows_generic_message(tmp_path, monkeypatch, capsys):
    d = str(tmp_path / "data")
    _run(monkeypatch, capsys, "init", "--data", d, "--admin", "admin", "--config", str(CFG), "--password-stdin",
         stdin=PW + "\n")

    def boom(*a, **k):
        raise KeyError("件A 1234567")
    monkeypatch.setattr("case_board.board.Board.summary", boom)
    code, _, err = _run(monkeypatch, capsys, "summary", "--data", d)
    assert code == 1 and "思わぬ失敗" in err and "1234567" not in err
    log = (tmp_path / "data" / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "error:KeyError" in log and "1234567" not in log


def test_demo_without_sample_fails_gracefully(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SAMPLE_CONFIG", tmp_path / "none" / "board.toml")
    monkeypatch.chdir(tmp_path)  # 今のフォルダの sample-data/ も探すので、見本の無い所で打つ
    code, _, err = _run(monkeypatch, capsys, "demo", "--data", str(tmp_path / "d"))
    assert code == 2 and "見本のファイルが見つかりません" in err and "--sample" in err
    assert not (tmp_path / "d").exists()


def _sample_folder(root):
    """--sample に渡す形(config/board.toml・users.toml・cases.xlsx)の見本を作る。"""
    (root / "config").mkdir(parents=True)
    (root / "config" / "board.toml").write_bytes(CFG.read_bytes())
    (root / "users.toml").write_text('[[users]]\nlogin = "boss"\ndisplay_name = "上司"\nrole = "admin"\n'
                                     '[[users]]\nlogin = "staff1"\ndisplay_name = "鈴木 花子"\nrole = "staff"\n',
                                     encoding="utf-8")
    make_xlsx(root / "cases.xlsx", [row("A-1"), row("A-2", rep="鈴木 花子")])


def test_demo_with_sample_option(tmp_path, monkeypatch, capsys):
    # pip install . (-e なし)で入れたとき、パッケージの2つ上に見本が無い。--sample で渡せる
    monkeypatch.setattr(cli, "SAMPLE_CONFIG", tmp_path / "none" / "board.toml")
    monkeypatch.chdir(tmp_path)
    _sample_folder(tmp_path / "s")
    code, out, _ = _run(monkeypatch, capsys, "demo", "--data", str(tmp_path / "d"), "--sample", str(tmp_path / "s"))
    assert code == 0 and "台帳に入れました" in out


def test_demo_finds_sample_data_in_current_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SAMPLE_CONFIG", tmp_path / "none" / "board.toml")
    _sample_folder(tmp_path / "sample-data")
    monkeypatch.chdir(tmp_path)
    code, out, _ = _run(monkeypatch, capsys, "demo", "--data", str(tmp_path / "d"))
    assert code == 0 and "台帳に入れました" in out


def test_demo_with_given_sample(tmp_path, monkeypatch, capsys):
    users = tmp_path / "users.toml"
    users.write_text('[[users]]\nlogin = "boss"\ndisplay_name = "上司"\nrole = "admin"\n'
                     '[[users]]\nlogin = "staff1"\ndisplay_name = "鈴木 花子"\nrole = "staff"\n', encoding="utf-8")
    x = make_xlsx(tmp_path / "c.xlsx", [row("A-1"), row("A-2", rep="鈴木 花子")])
    monkeypatch.setattr(cli, "SAMPLE_CONFIG", CFG)
    monkeypatch.setattr(cli, "SAMPLE_USERS", users)
    monkeypatch.setattr(cli, "SAMPLE_XLSX", x)
    code, out, _ = _run(monkeypatch, capsys, "demo", "--data", str(tmp_path / "d"))
    assert code == 0 and "1回だけ" in out and "台帳に入れました" in out
    with sqlite3.connect(tmp_path / "d" / "board.db") as con:
        assert con.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2
        assert con.execute("SELECT role FROM users WHERE login='boss'").fetchone()[0] == "admin"
