import os
import tempfile
from pathlib import Path


def _tmp_in(dirpath: Path) -> str:
    dirpath.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dirpath, prefix=".tmp-")
    os.close(fd)
    return tmp


def write_atomic(path: Path, data: bytes) -> None:
    """一時ファイルに書いてから名前を変える。途中で止まっても、半分だけ書けたファイルを残さない。"""
    path = Path(path)
    tmp = _tmp_in(path.parent)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def publish_new(tmp: str, dest: Path) -> None:
    """書き終えた一時ファイルを、まだ無い名前にだけ置く。

    os.replace だと、同じ名前が先にあれば黙って上書きする。link は名前があれば失敗するので、前の書き出しを消さない。
    """
    try:
        os.link(tmp, dest)
    finally:
        os.unlink(tmp)


def new_tmp(dirpath: Path) -> str:
    return _tmp_in(Path(dirpath))
