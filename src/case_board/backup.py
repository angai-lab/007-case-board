"""控えと戻し(§11)。端末から使う。Web からは呼ばない(控えは台帳の全部を持ち出せるため)。"""
import json
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

from . import db, logs
from .board import Board
from .config import load_config
from .errors import BoardError
from .fsutil import new_tmp, publish_new

MEMBERS = ("board.db", "board.toml")
MAX_MEMBER = 2 * 1024 * 1024 * 1024


def backup(data_dir, out) -> dict:
    data_dir, out = Path(data_dir), Path(out)
    board = Board(data_dir)
    if out.suffix.lower() != ".zip":
        raise BoardError("控えの名前は .zip で終わるようにしてください(例: board-2026-01-05.zip)。")
    if out.exists():
        raise BoardError(f"{out.name} はすでにあります。前の控えを上書きしないので、別の名前にしてください。")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = new_tmp(out.parent)
    tmp_zip = new_tmp(out.parent)
    try:
        # backup API は、使っている最中でも一貫した写しを作る(ファイルをそのまま写すと、書きかけを拾うことがある)
        with closing(db.connect(board.db_path)) as src, closing(sqlite3.connect(tmp_db)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # WAL の残りを本体に入れ、1つのファイルにする
        stats = board.stats()
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, "board.db")
            z.write(data_dir / "board.toml", "board.toml")
            z.writestr("manifest.json", json.dumps({"created_at": board._now(), **stats}, ensure_ascii=False))
    except BaseException:
        Path(tmp_zip).unlink(missing_ok=True)
        raise
    finally:
        Path(tmp_db).unlink(missing_ok=True)
    try:
        publish_new(tmp_zip, out)
    except FileExistsError:
        raise BoardError(f"{out.name} は控えを作る途中で別に作られました。別の名前で、もう一度作ってください。") from None
    logs.event("backup", count=stats["cases"])
    return stats


def restore(archive, data_dir) -> dict:
    archive, data_dir = Path(archive), Path(data_dir)
    if not archive.is_file():
        raise BoardError(f"控え {archive.name} が見つかりません。場所を確かめてください。")
    if data_dir.exists() and any(data_dir.iterdir()):
        raise BoardError(f"{data_dir} は空ではありません。今の台帳を上書きしないよう、空のフォルダにだけ戻します。新しいフォルダを指定してください。")
    try:
        z = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError):
        raise BoardError(f"{archive.name} は控えの形(zip)ではないか、壊れています。") from None
    written = []
    try:
        with z:
            names = set(z.namelist())
            for m in MEMBERS:
                if m not in names:
                    raise BoardError(f"{archive.name} に {m} が入っていません。case-board backup で作った控えを使ってください。")
                if z.getinfo(m).file_size > MAX_MEMBER:
                    raise BoardError(f"{archive.name} の {m} が大きすぎます。控えが正しいか確かめてください。")
            data_dir.mkdir(parents=True, exist_ok=True)
            # 控えの中の名前(パス)は使わず、決まった名前にだけ書く(../ を含む細工で外へ書かせない)
            for m in MEMBERS:
                dest = data_dir / m
                with z.open(m) as src, open(dest, "wb") as f:
                    while chunk := src.read(1 << 20):
                        f.write(chunk)
                written.append(dest)
        load_config(data_dir / "board.toml")
        try:
            with closing(sqlite3.connect(data_dir / "board.db")) as con:
                ok = con.execute("PRAGMA integrity_check").fetchone()[0]
                ver = con.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError:
            ok, ver = "broken", None
        if ok != "ok" or ver != db.SCHEMA_VERSION:
            raise BoardError(f"{archive.name} の台帳が壊れているか、この版のツールでは読めません。別の控えを使ってください。")
        for sub in ("imports", "outbox", "exports", "logs"):
            (data_dir / sub).mkdir(exist_ok=True)
    except BaseException:
        for p in written:
            p.unlink(missing_ok=True)
        raise
    stats = Board(data_dir).stats()
    logs.event("restore", count=stats["cases"])
    return stats
