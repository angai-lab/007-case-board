"""SQLite のつなぎ方と表(§3)。

つなぎは要求ごと・スレッドごとに1本(sqlite3 のつなぎはスレッドをまたいで使えない)。
WAL にして、読む人が書く人を待たないようにし、書く人どうしは busy_timeout で順番に待つ。
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

# audit は書き足すだけ。UPDATE・DELETE に加え、INSERT OR REPLACE で同じ seq を入れなおす道も断る。
# REPLACE は古い行を DELETE のトリガーを通さずに消す(recursive_triggers が既定で切れているため)ので、
# DELETE のトリガーだけでは記録を書き換えられてしまう。
# 古い台帳・戻した控えにも効くよう、Board を開くたびに ensure_triggers で足す(IF NOT EXISTS なので重ねない)。
AUDIT_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit は直せません(変更の記録は書き足すだけです)'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit は消せません(変更の記録は書き足すだけです)'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_overwrite BEFORE INSERT ON audit
WHEN NEW.seq IS NOT NULL AND EXISTS (SELECT 1 FROM audit WHERE seq = NEW.seq)
BEGIN SELECT RAISE(ABORT, 'audit の記録は入れなおせません(変更の記録は書き足すだけです)'); END;
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  login TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','lead','staff','viewer')),
  pw_hash TEXT NOT NULL,
  failed_count INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY,
  case_no TEXT NOT NULL UNIQUE,
  owner_login TEXT,
  status TEXT NOT NULL,
  amount INTEGER CHECK (amount IS NULL OR amount >= 0),
  due TEXT,
  data_json TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  status_changed_on TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  updated_by TEXT NOT NULL
) STRICT;

-- case_version: その変更で何版になったか。同時更新で断るとき「開いた版から後の変更」を引くために持つ(§6)
CREATE TABLE IF NOT EXISTS audit(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  case_no TEXT,
  field TEXT,
  before TEXT,
  after TEXT,
  note TEXT,
  case_version INTEGER
) STRICT;


CREATE TABLE IF NOT EXISTS imports(
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  file_name TEXT NOT NULL,
  file_sha256 TEXT NOT NULL,
  rows_total INTEGER NOT NULL,
  inserted INTEGER NOT NULL,
  same INTEGER NOT NULL,
  held INTEGER NOT NULL,
  amount_excel INTEGER NOT NULL,
  amount_checked INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('dry_run','committed','aborted'))
) STRICT;

CREATE TABLE IF NOT EXISTS held(
  id INTEGER PRIMARY KEY,
  import_id INTEGER NOT NULL REFERENCES imports(id),
  row_no INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('invalid','duplicate_in_file','differs')),
  reasons_json TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  resolved_at TEXT,
  resolved_by TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS sessions(
  token_sha256 TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  csrf TEXT NOT NULL,
  expires_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS audit_case ON audit(case_no, seq);
CREATE INDEX IF NOT EXISTS held_open ON held(resolved_at);
"""


def connect(path: Path) -> sqlite3.Connection:
    # isolation_level=None: トランザクションは BEGIN IMMEDIATE で自分で始める(読んでから書くまでの間に割り込ませない)
    con = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def create_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    ensure_triggers(con)
    con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def ensure_triggers(con: sqlite3.Connection) -> None:
    """audit を守るトリガーを足す。トリガーを足す前に作った台帳(と、その控え)にも効かせるため。"""
    con.executescript(AUDIT_TRIGGERS)


@contextmanager
def tx(con: sqlite3.Connection):
    """書き込みのトランザクション。途中で例外が出たら、すべて取り消す。"""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")
