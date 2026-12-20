"""処理の記録(§13)。

出せる欄を引数で決め打ちにしている。自由な文を受けないので、案件の値(名前・相手先・額・書き込み)が紛れ込む道が無い。
"""
import logging
import re
import sys
from pathlib import Path

_LOG = logging.getLogger("case_board")
_LOG.setLevel(logging.INFO)
_LOG.propagate = False
_FILES: set[str] = set()
_SAFE = re.compile(r"[^A-Za-z0-9._:@/\-]")


def attach_file(data_dir: Path) -> None:
    path = Path(data_dir) / "logs" / "case-board.log"
    key = str(path.resolve())
    if key in _FILES:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    h = logging.FileHandler(path, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    h.set_name(key)
    _LOG.addHandler(h)
    _FILES.add(key)


def detach_all() -> None:
    """テストで、別のデータフォルダへ移るときに使う。"""
    for h in list(_LOG.handlers):
        _LOG.removeHandler(h)
        h.close()
    _FILES.clear()


def attach_terminal() -> None:
    if not any(getattr(h, "name", "") == "terminal" for h in _LOG.handlers):
        h = logging.StreamHandler(sys.stderr)
        h.set_name("terminal")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        _LOG.addHandler(h)


def _clean(v) -> str:
    # ログイン名と key は、記号の決まりで弾かれていない値も来うる(失敗したログインの名前など)。印字できる英数字に限る
    s = _SAFE.sub("?", str(v))
    return s[:40]


def event(action: str, *, user: str | None = None, case_no: str | None = None,
          count: int | None = None, result: str = "ok") -> None:
    parts = [f"action={_clean(action)}", f"user={_clean(user) if user else '-'}"]
    if case_no is not None:
        parts.append(f"case={_clean(case_no)}")
    if count is not None:
        parts.append(f"count={int(count)}")
    parts.append(f"result={_clean(result)}")
    _LOG.info(" ".join(parts))


def unexpected(action: str, exc: BaseException, user: str | None = None) -> None:
    """思わぬ失敗は、種類の名前だけを残す(文には値が入りうる)。"""
    event(action, user=user, result="error:" + type(exc).__name__)
