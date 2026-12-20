"""台帳の操作の入口(サービスの層)。Web の層と CLI は、ここの Board だけを呼ぶ。

- 変える操作は、すべて最初の引数に「する人」(User)を取り、役割をここで確かめる。画面で隠すのは補助にすぎない。
- つなぎは呼ぶたびに開いて閉じる。ThreadingHTTPServer のスレッドごとに別のつなぎになる。
- 時刻は clock から取る。日付の判定(朝の一覧)は、渡された基準日だけで計算する。
"""
import datetime as dt
import json
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import auth, db, logs
from .config import Config, canon, load_config
from .errors import (AuthRequired, BoardError, Conflict, Forbidden, Locked, LoginFailed, NotFound,
                     ValidationError)
from .importer import check_headers, classify, file_sha256, parse_rows, read_sheet, reconcile, render_report
from .normalize import Problem, normalize
from .fsutil import write_atomic

ROLES = ("viewer", "staff", "lead", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}
ROLE_LABELS = {"admin": "管理者", "lead": "まとめ役", "staff": "メンバー", "viewer": "閲覧のみ"}
LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")


@dataclass(frozen=True)
class User:
    id: int
    login: str
    display_name: str
    role: str
    active: bool = True

    def at_least(self, role: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


@dataclass(frozen=True)
class Session:
    token: str        # cookie cb_session に入れる値。DB には SHA-256 だけを持つ
    csrf: str         # 画面が X-CSRF に付けて返す値
    user: User
    expires_at: str


# 端末から読むだけの操作(朝の一覧・集計・書き出し)の「する人」。Web の層では使わない
CLI_READER = User(0, "cli", "端末", "viewer")


def _user(row) -> User:
    return User(row["id"], row["login"], row["display_name"], row["role"], bool(row["active"]))


def _problem_text(label: str, p: Problem) -> str:
    return f"『{label}』: {p.what}。{p.fix}。"


class Board:
    def __init__(self, data_dir, clock=None):
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / "board.db"
        if not self.db_path.is_file():
            raise BoardError(f"データのフォルダ {self.data_dir} に board.db がありません。"
                             "case-board init --data <フォルダ> で作るか、--data の場所を確かめてください。")
        self.cfg: Config = load_config(self.data_dir / "board.toml")
        self.clock = clock or (lambda: dt.datetime.now().astimezone())
        # 古い台帳・戻した控えに、あとから足した audit のトリガーが無いことがある。開くときにそろえる
        with closing(db.connect(self.db_path)) as con:
            db.ensure_triggers(con)
        logs.attach_file(self.data_dir)

    # ---- 作る ----
    @classmethod
    def create(cls, data_dir, config_src, admin_login: str, admin_name: str, admin_password: str,
               clock=None) -> "Board":
        data_dir = Path(data_dir)
        if (data_dir / "board.db").exists():
            raise BoardError(f"{data_dir} にはすでに台帳(board.db)があります。別のフォルダを指定してください。")
        load_config(Path(config_src))  # 壊れた設定でフォルダを作らない
        _check_login(admin_login)
        _check_name(admin_name)
        auth.check_policy(admin_password)
        data_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("imports", "outbox", "exports", "logs"):
            (data_dir / sub).mkdir(exist_ok=True)
        shutil.copyfile(config_src, data_dir / "board.toml")
        with closing(db.connect(data_dir / "board.db")) as con:
            db.create_schema(con)
        b = cls(data_dir, clock)
        with b._tx() as con:
            now = b._now()
            con.execute("INSERT INTO users(login, display_name, role, pw_hash, created_at) VALUES(?,?,?,?,?)",
                        (admin_login, admin_name, "admin", auth.hash_password(admin_password), now))
            b._audit(con, "init", "user_add", field="role", after="admin", note=admin_login)
        logs.event("init", user=admin_login)
        return b

    # ---- 下まわり ----
    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    def _today(self) -> str:
        return self.clock().date().isoformat()

    def _connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    @contextmanager
    def _tx(self):
        with closing(self._connect()) as con, db.tx(con):
            yield con

    def _read(self):
        return closing(self._connect())

    def _audit(self, con, actor: str, action: str, case_no=None, field=None, before=None, after=None,
               note=None, version=None) -> None:
        def s(v):
            return None if v is None else str(v)
        con.execute("INSERT INTO audit(at, actor, action, case_no, field, before, after, note, case_version) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (self._now(), actor, action, case_no, field, s(before), s(after), note, version))

    def _actor(self, con, user: User | None, role: str) -> User:
        """する人を DB から読みなおす(役割の変更・停止が、開いたままのセッションにも効くように)。"""
        if user is None or user.id == 0:
            raise AuthRequired("ログインしていません。ログインしてから操作してください。")
        row = con.execute("SELECT * FROM users WHERE id=?", (user.id,)).fetchone()
        if row is None or not row["active"]:
            raise AuthRequired("この利用者は使えなくなっています。管理者に確かめてください。")
        u = _user(row)
        if not u.at_least(role):
            raise Forbidden(f"この操作は「{ROLE_LABELS[role]}」以上の役割が要ります"
                            f"(今の役割は「{ROLE_LABELS[u.role]}」)。要るなら管理者に頼んでください。")
        return u

    def _reader(self, user: User | None) -> None:
        if user is None:
            raise AuthRequired("ログインしていません。ログインしてから操作してください。")
        if user.id == 0:
            return
        with self._read() as con:
            self._actor(con, user, "viewer")

    def _owners(self, con) -> dict[str, str]:
        rows = con.execute("SELECT login, display_name FROM users WHERE active=1").fetchall()
        out: dict[str, str] = {}
        names: dict[str, list[str]] = {}
        for r in rows:
            names.setdefault(canon(r["display_name"]), []).append(r["login"])
        for c, logins in names.items():
            if len(logins) == 1:  # 同じ表示名が2人いれば、表示名では決めない(ログイン名で書いてもらう)
                out[c] = logins[0]
        for r in rows:
            out[canon(r["login"])] = r["login"]
        return out

    def _case(self, row) -> dict:
        return {
            "case_no": row["case_no"], "version": row["version"], "values": json.loads(row["data_json"]),
            "owner": row["owner_login"], "status": row["status"], "amount": row["amount"], "due": row["due"],
            "status_changed_on": row["status_changed_on"], "created_at": row["created_at"],
            "created_by": row["created_by"], "updated_at": row["updated_at"], "updated_by": row["updated_by"],
        }

    def _columns(self, values: dict) -> tuple:
        c = self.cfg
        return (values.get(c.owner_field.key), values[c.status_field.key],
                values.get(c.amount_field.key), values.get(c.due_field.key) if c.due_field else None)

    def _normalize_all(self, con, raw: dict, keys) -> tuple[dict, list[dict]]:
        owners = self._owners(con)
        out, problems = {}, []
        for k in keys:
            f = self.cfg.get_field(k)
            v = raw.get(k)
            # 画面(JSON)からは一覧・入れ子・真偽・小数も届きうる。normalize は Excel の値を受ける作りで、
            # そのまま通すと文字にされて保存されてしまうため、ここで形を絞る(数は円の項目だけ)
            ok_types = (str, int) if f.type == "int_yen" else (str,)
            if v is not None and (isinstance(v, bool) or not isinstance(v, ok_types)):
                want = "数字か文字" if f.type == "int_yen" else "文字"
                problems.append({"field": k, "label": f.label,
                                 "message": f"『{f.label}』: 値の形(一覧・入れ子・真偽など)が違い、読めません。{want}で送ってください。"})
                continue
            try:
                out[k] = normalize(f, v, choices=self.cfg.order, owners=owners)
            except Problem as p:
                problems.append({"field": k, "label": f.label, "message": _problem_text(f.label, p)})
        return out, problems

    def _unknown(self, values: dict) -> None:
        bad = [k for k in values if self.cfg.get_field(k) is None]
        if bad:
            raise ValidationError(f"設定に無い項目 {', '.join(map(str, bad))[:200]} が送られました。画面を読みなおしてください。")

    def _insert_case(self, con, actor: User, values: dict, action: str, note=None) -> None:
        key = values[self.cfg.key_field.key]
        if con.execute("SELECT 1 FROM cases WHERE case_no=?", (key,)).fetchone():
            raise BoardError(f"『{self.cfg.key_field.label}』が同じ案件が、すでに台帳にあります。別の値にするか、台帳の案件を直してください。")
        owner, status, amount, due = self._columns(values)
        now, today = self._now(), self._today()
        con.execute("INSERT INTO cases(case_no, owner_login, status, amount, due, data_json, version, status_changed_on,"
                    " created_at, updated_at, created_by, updated_by) VALUES(?,?,?,?,?,?,1,?,?,?,?,?)",
                    (key, owner, status, amount, due, json.dumps(values, ensure_ascii=False), today, now, now,
                     actor.login, actor.login))
        if action == "import":
            self._audit(con, actor.login, "import", key, note=note, version=1)
        else:
            for f in self.cfg.fields:
                if values.get(f.key) is not None:
                    self._audit(con, actor.login, action, key, f.key, None, values[f.key], note, 1)

    # ---- ログイン・セッション ----
    def login(self, login: str, password: str) -> Session:
        login = (login or "").strip()[:64]
        # ログイン名の欄にパスワードを打ち間違えることがある。ログイン名の決まりに合わない文字は、
        # 記録・ログに残すとパスワードが漏れるので、決まった印 "-" に置きかえる(登録できる名前なら残す)
        who = login if LOGIN_RE.fullmatch(login) else "-"
        now = self.clock()
        outcome, user = None, None
        with self._tx() as con:
            row = con.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
            if row is None or not row["active"]:
                auth.verify_password(password or "", auth.DUMMY_HASH)
                self._audit(con, who, "login_failed", note="unknown_or_disabled")
                outcome = "failed"
            elif row["locked_until"] and now < dt.datetime.fromisoformat(row["locked_until"]):
                self._audit(con, who, "login_failed", note="locked")
                outcome = "locked"
            elif not auth.verify_password(password or "", row["pw_hash"]):
                fails = row["failed_count"] + 1
                if fails >= auth.MAX_FAILS:
                    until = (now + dt.timedelta(minutes=auth.LOCK_MINUTES)).isoformat(timespec="seconds")
                    con.execute("UPDATE users SET failed_count=0, locked_until=? WHERE id=?", (until, row["id"]))
                    self._audit(con, who, "login_failed", note="locked_now")
                    outcome = "locked"
                else:
                    con.execute("UPDATE users SET failed_count=? WHERE id=?", (fails, row["id"]))
                    self._audit(con, who, "login_failed", note=f"count={fails}")
                    outcome = "failed"
            else:
                con.execute("UPDATE users SET failed_count=0, locked_until=NULL WHERE id=?", (row["id"],))
                con.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(timespec="seconds"),))
                token, csrf = auth.new_token(), auth.new_token()
                expires = (now + dt.timedelta(hours=auth.SESSION_HOURS)).isoformat(timespec="seconds")
                con.execute("INSERT INTO sessions(token_sha256, user_id, csrf, expires_at) VALUES(?,?,?,?)",
                            (auth.token_hash(token), row["id"], csrf, expires))
                self._audit(con, who, "login")
                user = _user(row)
        # 失敗の数と記録は、断る前に確定させる(例外で取り消さない)
        if outcome == "locked":
            logs.event("login", user=who, result="locked")
            raise Locked(f"パスワードを{auth.MAX_FAILS}回続けて間違えたため、{auth.LOCK_MINUTES}分ほど入れません。"
                         "時間をおいてから入るか、管理者にパスワードの再設定を頼んでください。")
        if outcome == "failed":
            logs.event("login", user=who, result="failed")
            raise LoginFailed("ログイン名かパスワードが違います。確かめて入れなおしてください。")
        logs.event("login", user=who)
        return Session(token, csrf, user, expires)

    def session(self, token: str | None) -> Session | None:
        """cookie の値からセッションを引く。切れていれば消して None。"""
        if not token or len(token) > 200:
            return None
        h = auth.token_hash(token)
        now = self._now()
        with self._read() as con:
            row = con.execute("SELECT s.csrf, s.expires_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                              "WHERE s.token_sha256=?", (h,)).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now or not row["active"]:
                con.execute("DELETE FROM sessions WHERE token_sha256=?", (h,))
                return None
            return Session(token, row["csrf"], _user(row), row["expires_at"])

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._read() as con:
            con.execute("DELETE FROM sessions WHERE token_sha256=?", (auth.token_hash(token),))

    def user_by_login(self, login: str) -> User:
        """CLI の --as に使う。パスワードは見ない(端末でデータのフォルダを触れる人は、すでに中身を読める)。"""
        with self._read() as con:
            row = con.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
        if row is None or not row["active"]:
            raise BoardError(f"利用者 {login!r} がいないか、止められています。case-board user add で登録してください。")
        return _user(row)

    # ---- 利用者の管理(管理者) ----
    def list_users(self, actor: User) -> list[dict]:
        with self._read() as con:
            self._actor(con, actor, "admin")
            rows = con.execute("SELECT * FROM users ORDER BY login").fetchall()
        return [{"login": r["login"], "display_name": r["display_name"], "role": r["role"],
                 "role_label": ROLE_LABELS[r["role"]], "active": bool(r["active"]),
                 "locked_until": r["locked_until"], "created_at": r["created_at"]} for r in rows]

    def add_user(self, actor: User, login: str, display_name: str, role: str, password: str) -> None:
        _check_login(login)
        _check_name(display_name)
        _check_role(role)
        auth.check_policy(password)
        with self._tx() as con:
            a = self._actor(con, actor, "admin")
            if con.execute("SELECT 1 FROM users WHERE login=?", (login,)).fetchone():
                raise BoardError(f"ログイン名 {login} はすでに使われています。別の名前にしてください。")
            con.execute("INSERT INTO users(login, display_name, role, pw_hash, created_at) VALUES(?,?,?,?,?)",
                        (login, display_name, role, auth.hash_password(password), self._now()))
            self._audit(con, a.login, "user_add", field="role", after=role, note=login)
        logs.event("user_add", user=a.login)

    def _target(self, con, login: str):
        row = con.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
        if row is None:
            raise NotFound(f"利用者 {login!r} がいません。ログイン名を確かめてください。")
        return row

    def _keep_an_admin(self, con, row) -> None:
        if row["role"] == "admin" and row["active"]:
            n = con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]
            if n <= 1:
                raise BoardError("最後の管理者は、役割を変えたり止めたりできません。先に別の人を管理者にしてください。")

    def set_role(self, actor: User, login: str, role: str) -> None:
        _check_role(role)
        with self._tx() as con:
            a = self._actor(con, actor, "admin")
            row = self._target(con, login)
            if row["role"] == role:
                return
            if role != "admin":
                self._keep_an_admin(con, row)
            con.execute("UPDATE users SET role=? WHERE id=?", (role, row["id"]))
            self._audit(con, a.login, "user_role", field="role", before=row["role"], after=role, note=login)
        logs.event("user_role", user=a.login)

    def disable_user(self, actor: User, login: str) -> None:
        with self._tx() as con:
            a = self._actor(con, actor, "admin")
            row = self._target(con, login)
            if not row["active"]:
                return
            self._keep_an_admin(con, row)
            con.execute("UPDATE users SET active=0 WHERE id=?", (row["id"],))
            con.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self._audit(con, a.login, "user_disable", field="active", before="1", after="0", note=login)
        logs.event("user_disable", user=a.login)

    def reset_password(self, actor: User, login: str, password: str) -> None:
        auth.check_policy(password)
        with self._tx() as con:
            a = self._actor(con, actor, "admin")
            row = self._target(con, login)
            con.execute("UPDATE users SET pw_hash=?, failed_count=0, locked_until=NULL WHERE id=?",
                        (auth.hash_password(password), row["id"]))
            con.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self._audit(con, a.login, "user_reset_password", note=login)
        logs.event("user_reset_password", user=a.login)

    # ---- 台帳を見る ----
    def meta(self) -> dict:
        return self.cfg.meta()

    def list_cases(self, actor: User, q: str | None = None, filters: dict | None = None, sort: str | None = None,
                   desc: bool = False, page: int = 1, page_size: int | None = None, open_only: bool = False) -> dict:
        """一覧・検索・絞り込み・並べ替え・ページ送り。数千件までを想定し、絞り込みは Python で行う。"""
        self._reader(actor)
        filters = filters or {}
        self._unknown(filters)
        size = max(1, min(int(page_size or self.cfg.page_size), 500))
        with self._read() as con:
            rows = [self._case(r) for r in con.execute("SELECT * FROM cases").fetchall()]
        if open_only:
            rows = [r for r in rows if r["status"] not in self.cfg.terminal]
        for k, v in filters.items():
            if v not in (None, ""):
                rows = [r for r in rows if str(r["values"].get(k) or "") == str(v)]
        if q and q.strip():
            needle = canon(q)
            rows = [r for r in rows if needle in canon(" ".join(str(v) for v in r["values"].values() if v is not None))]
        key = sort if sort in [f.key for f in self.cfg.fields] + ["updated_at", "version"] else self.cfg.key_field.key

        def sk(r):
            v = r.get(key) if key in ("updated_at", "version") else r["values"].get(key)
            if key == self.cfg.status_field.key and v in self.cfg.order:
                v = self.cfg.order.index(v)
            return (v is None, v if isinstance(v, int) else str(v or ""), r["case_no"])
        rows.sort(key=sk, reverse=desc)
        if desc:  # 空の値は、どちら向きでも後ろに置く
            rows.sort(key=lambda r: sk(r)[0])
        total = len(rows)
        pages = max(1, (total + size - 1) // size)
        page = max(1, min(int(page), pages))
        return {"items": rows[(page - 1) * size: page * size], "total": total, "page": page, "pages": pages,
                "page_size": size}

    def get_case(self, actor: User, case_no: str) -> dict:
        self._reader(actor)
        with self._read() as con:
            row = con.execute("SELECT * FROM cases WHERE case_no=?", (case_no,)).fetchone()
        if row is None:
            raise NotFound(f"『{self.cfg.key_field.label}』が {case_no!r} の案件は、台帳にありません。値を確かめてください。")
        return self._case(row)

    def case_audit(self, actor: User, case_no: str) -> list[dict]:
        self._reader(actor)
        with self._read() as con:
            rows = con.execute("SELECT a.*, u.display_name FROM audit a LEFT JOIN users u ON u.login = a.actor "
                               "WHERE a.case_no=? ORDER BY a.seq", (case_no,)).fetchall()
        out = []
        for r in rows:
            f = self.cfg.get_field(r["field"]) if r["field"] else None
            out.append({"seq": r["seq"], "at": r["at"], "actor": r["actor"], "actor_name": r["display_name"],
                        "action": r["action"], "field": r["field"], "label": f.label if f else None,
                        "before": r["before"], "after": r["after"], "note": r["note"], "version": r["case_version"]})
        return out

    # ---- 案件を作る・直す(§6・§7) ----
    def create_case(self, actor: User, values: dict) -> dict:
        self._unknown(values)
        c = self.cfg
        with self._tx() as con:
            a = self._actor(con, actor, "staff")
            raw = dict(values)
            ok = c.owner_field.key
            if a.role == "staff":
                if raw.get(ok) in (None, ""):
                    raw[ok] = a.login
            if raw.get(c.status_field.key) in (None, ""):
                raw[c.status_field.key] = c.order[0]
            norm, problems = self._normalize_all(con, raw, [f.key for f in c.fields])
            if problems:
                raise ValidationError("直してほしい値があります。" + " ".join(p["message"] for p in problems), problems)
            if a.role == "staff" and norm.get(ok) != a.login:
                raise Forbidden(f"「{ROLE_LABELS['staff']}」の役割では、自分が受け持つ案件だけを作れます。"
                                f"『{c.owner_field.label}』を自分にしてください。")
            if norm[c.status_field.key] != c.order[0] and not a.at_least("lead"):
                raise Forbidden(f"新しい案件の『{c.status_field.label}』は『{c.order[0]}』から始めます。"
                                "ほかの値で作れるのはまとめ役以上です。")
            self._insert_case(con, a, norm, "create")
            row = con.execute("SELECT * FROM cases WHERE case_no=?", (norm[c.key_field.key],)).fetchone()
        logs.event("create", user=a.login, case_no=row["case_no"])
        return self._case(row)

    def update_case(self, actor: User, case_no: str, version: int, changes: dict, reason: str | None = None) -> dict:
        """version は画面で開いたときの版。違えば Conflict(409)で断り、黙って上書きしない。"""
        self._unknown(changes)
        c = self.cfg
        # SQLite の整数(64bit)に入らない版を渡すと、照会で OverflowError(500)になる。範囲の外は送り間違いとして断る
        if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version < 2**62:
            raise ValidationError("版(version)が送られていません。画面を読みなおしてから直してください。")
        with self._tx() as con:
            a = self._actor(con, actor, "staff")
            row = con.execute("SELECT * FROM cases WHERE case_no=?", (case_no,)).fetchone()
            if row is None:
                raise NotFound(f"『{c.key_field.label}』が {case_no!r} の案件は、台帳にありません。値を確かめてください。")
            if a.role == "staff" and row["owner_login"] != a.login:
                raise Forbidden(f"「{ROLE_LABELS['staff']}」の役割では、自分が受け持つ案件だけを直せます。"
                                "直す必要があれば、まとめ役に頼んでください。")
            if row["version"] != version:
                raise self._conflict(con, case_no, version, row["version"])
            cur = json.loads(row["data_json"])
            norm, problems = self._normalize_all(con, changes, list(changes))
            if problems:
                raise ValidationError("直してほしい値があります。" + " ".join(p["message"] for p in problems), problems)
            diffs = [k for k in changes if norm[k] != cur.get(k)]
            kk, ok, sk = c.key_field.key, c.owner_field.key, c.status_field.key
            if kk in diffs:
                raise BoardError(f"『{c.key_field.label}』は変えられません。変えたいときは、新しい案件として作ってください。")
            if ok in diffs and a.role == "staff":
                raise Forbidden(f"「{ROLE_LABELS['staff']}」の役割では『{c.owner_field.label}』を変えられません。まとめ役に頼んでください。")
            if not diffs:
                return self._case(row)
            new = dict(cur)
            new.update({k: norm[k] for k in diffs})
            status_changed = sk in diffs
            if status_changed:
                self._check_transition(a, cur[sk], new[sk], reason)
            owner, status, amount, due = self._columns(new)
            sc_on = self._today() if status_changed else row["status_changed_on"]
            cur_v = con.execute(
                "UPDATE cases SET owner_login=?, status=?, amount=?, due=?, data_json=?, status_changed_on=?,"
                " updated_at=?, updated_by=?, version=version+1 WHERE case_no=? AND version=?",
                (owner, status, amount, due, json.dumps(new, ensure_ascii=False), sc_on, self._now(), a.login,
                 case_no, version))
            if cur_v.rowcount != 1:  # BEGIN IMMEDIATE の中なので起きないはずだが、版の照合は必ずここで締める
                raise self._conflict(con, case_no, version, version + 1)
            nv = version + 1
            for k in diffs:
                if k == sk:
                    self._audit(con, a.login, "status", case_no, k, cur.get(k), new[k], (reason or "").strip() or None, nv)
                else:
                    self._audit(con, a.login, "update", case_no, k, cur.get(k), new[k], None, nv)
            row = con.execute("SELECT * FROM cases WHERE case_no=?", (case_no,)).fetchone()
        logs.event("update", user=a.login, case_no=case_no, count=len(diffs))
        return self._case(row)

    def change_status(self, actor: User, case_no: str, version: int, to: str, reason: str | None = None) -> dict:
        return self.update_case(actor, case_no, version, {self.cfg.status_field.key: to}, reason)

    def _check_transition(self, a: User, frm: str, to: str, reason: str | None) -> None:
        c, label = self.cfg, self.cfg.status_field.label
        if (frm, to) in c.transitions:
            return
        if (frm, to) in c.back_transitions:
            if not a.at_least("lead"):
                raise Forbidden(f"『{label}』を『{frm}』から『{to}』へ戻せるのは、まとめ役以上だけです。まとめ役に頼んでください。")
            r = (reason or "").strip()
            if not 1 <= len(r) <= 200:
                raise ValidationError(f"『{label}』を戻すときは、理由を1〜200字で書いてください。",
                                      [{"field": c.status_field.key, "label": label, "message": "理由を1〜200字で書いてください。"}])
            return
        nxt = [b for (x, b) in sorted(c.transitions, key=lambda t: c.order.index(t[1])) if x == frm]
        hint = f"『{frm}』から進められるのは『{'』『'.join(nxt)}』です。" if nxt else f"『{frm}』から進める先は設定にありません。"
        raise BoardError(f"『{label}』を『{frm}』から『{to}』へは変えられません(設定にない変え方です)。{hint}")

    def _conflict(self, con, case_no: str, opened: int, current: int) -> Conflict:
        rows = con.execute("SELECT a.*, u.display_name FROM audit a LEFT JOIN users u ON u.login = a.actor "
                           "WHERE a.case_no=? AND a.case_version > ? AND a.action IN ('update','status') ORDER BY a.seq",
                           (case_no, opened)).fetchall()
        latest: dict[str, dict] = {}
        for r in rows:
            f = self.cfg.get_field(r["field"])
            latest[r["field"]] = {"field": r["field"], "label": f.label if f else r["field"], "before": r["before"],
                                  "value": r["after"], "by": r["actor"], "by_name": r["display_name"] or r["actor"],
                                  "at": r["at"], "version": r["case_version"]}
        changes = sorted(latest.values(), key=lambda x: x["version"])
        who = "・".join(dict.fromkeys(f"{x['by_name']}さん" for x in changes)) or "ほかの人"
        logs.event("update", case_no=case_no, result="conflict")
        return Conflict(f"先に{who}がこの案件を保存しました(開いたときは版 {opened}、今は版 {current})。"
                        "相手の変更を確かめ、自分の入力と合わせてから、もう一度保存してください。",
                        {"case_no": case_no, "opened_version": opened, "current_version": current, "changes": changes})

    # ---- 取り込み(§4) ----
    def run_import(self, actor: User, path, commit: bool = False) -> dict:
        path = Path(path)
        with self._read() as con:
            a = self._actor(con, actor, "lead")
        try:
            sheet = read_sheet(path, self.cfg)
        except BoardError:
            logs.event("import", user=a.login, result="refused")
            raise
        sha = file_sha256(path)
        with self._tx() as con:
            ledger = {r["case_no"]: json.loads(r["data_json"]) for r in con.execute("SELECT case_no, data_json FROM cases")}
            rows = parse_rows(sheet, self.cfg, self._owners(con))
            classify(rows, self.cfg, ledger)
            rec = reconcile(rows)
            hdr = check_headers(sheet, self.cfg)
            # 額(amount)・期日(due)・月別(month_field)の列が無いときも止める。突き合わせは「0 = 0」で合ってしまい、見張りにならないため
            abort_reason = hdr["abort_reason"]
            if not (rec["rows_ok"] and rec["amount_ok"]):
                abort_reason = ((abort_reason + " ") if abort_reason else "") + \
                    "件数か額の突き合わせが合いません(プログラムの誤りの見張り)。報告の数を控え、作った人に知らせてください。"
            status = "aborted" if abort_reason else ("committed" if commit else "dry_run")
            at = self._now()
            cur = con.execute("INSERT INTO imports(at, actor, file_name, file_sha256, rows_total, inserted, same, held,"
                              " amount_excel, amount_checked, status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                              (at, a.login, path.name[:200], sha, rec["rows_total"], rec["inserted"], rec["same"],
                               rec["held"], rec["amount_excel"], rec["amount_checked"], status))
            import_id = cur.lastrowid
            held_rows = [r for r in rows if r.kind in ("invalid", "duplicate_in_file", "differs")]
            if status == "committed":
                for r in rows:
                    if r.kind is None:
                        self._insert_case(con, a, r.values, "import", note=f"import={import_id} row={r.row_no}")
                for r in held_rows:
                    raw_json = json.dumps(r.raw, ensure_ascii=False)
                    # 同じ行を取り込みなおしても、まだ片づいていない同じ保留を重ねない
                    if con.execute("SELECT 1 FROM held WHERE resolved_at IS NULL AND kind=? AND raw_json=?",
                                   (r.kind, raw_json)).fetchone():
                        continue
                    con.execute("INSERT INTO held(import_id, row_no, kind, reasons_json, raw_json) VALUES(?,?,?,?,?)",
                                (import_id, r.row_no, r.kind, json.dumps(r.reasons, ensure_ascii=False), raw_json))
        info = {"import_id": f"import-{import_id:05d}", "at": at, "actor": a.login, "file_name": path.name,
                "file_sha256": sha, "sheet": sheet.name, "header_row": sheet.header_row, "status": status,
                **{k: rec[k] for k in ("rows_total", "inserted", "same", "held", "amount_excel", "amount_checked",
                                       "rows_ok", "amount_ok", "amount_unreadable_rows")},
                "missing_fields": hdr["missing_fields"], "unmatched_headers": hdr["unmatched_headers"],
                "abort_reason": abort_reason}
        md, js = render_report(info, held_rows)
        rep = self.data_dir / "imports" / info["import_id"]
        write_atomic(rep.with_suffix(".md"), md.encode("utf-8"))
        write_atomic(rep.with_suffix(".json"), js.encode("utf-8"))
        logs.event("import", user=a.login, count=rec["rows_total"], result=status)
        return {**info, "report_md": str(rep.with_suffix(".md")), "report_json": str(rep.with_suffix(".json")),
                "held_rows": [{"row_no": r.row_no, "kind": r.kind, "reasons": r.reasons} for r in held_rows]}

    # ---- 保留(§4.8) ----
    def held_list(self, actor: User, include_resolved: bool = False) -> list[dict]:
        self._reader(actor)
        sql = "SELECT * FROM held" + ("" if include_resolved else " WHERE resolved_at IS NULL") + " ORDER BY id"
        with self._read() as con:
            rows = con.execute(sql).fetchall()
        by_label = {f.label: f.key for f in self.cfg.fields}
        out = []
        for r in rows:
            raw = json.loads(r["raw_json"])
            out.append({"id": r["id"], "import_id": r["import_id"], "row_no": r["row_no"], "kind": r["kind"],
                        "reasons": json.loads(r["reasons_json"]), "raw": raw,
                        "values": {by_label[k]: ("" if v is None else str(v)) for k, v in raw.items() if k in by_label},
                        "resolved_at": r["resolved_at"], "resolved_by": r["resolved_by"]})
        return out

    def _open_held(self, con, held_id: int):
        row = con.execute("SELECT * FROM held WHERE id=?", (held_id,)).fetchone()
        if row is None:
            raise NotFound(f"保留の {held_id} 番はありません。画面を読みなおしてください。")
        if row["resolved_at"]:
            raise BoardError(f"保留の {held_id} 番は、{row['resolved_by']} さんがすでに片づけました。画面を読みなおしてください。")
        return row

    def held_resolve(self, actor: User, held_id: int, values: dict) -> dict:
        """直した値で、台帳に新しい案件として入れる。台帳にある key の行(差分あり)は、案件の画面で直してから捨てる。"""
        self._unknown(values)
        c = self.cfg
        with self._tx() as con:
            a = self._actor(con, actor, "lead")
            h = self._open_held(con, held_id)
            raw = dict(values)
            if raw.get(c.status_field.key) in (None, ""):
                raw[c.status_field.key] = c.order[0]
            norm, problems = self._normalize_all(con, raw, [f.key for f in c.fields])
            if problems:
                raise ValidationError("直してほしい値があります。" + " ".join(p["message"] for p in problems), problems)
            if con.execute("SELECT 1 FROM cases WHERE case_no=?", (norm[c.key_field.key],)).fetchone():
                raise BoardError(f"『{c.key_field.label}』が同じ案件が台帳にあります。台帳の案件を画面で直してから、この保留は捨ててください。")
            note = f"held={held_id} import={h['import_id']} row={h['row_no']}"
            self._insert_case(con, a, norm, "create", note=note)
            con.execute("UPDATE held SET resolved_at=?, resolved_by=? WHERE id=?", (self._now(), a.login, held_id))
            self._audit(con, a.login, "held_resolve", norm[c.key_field.key], note=note, version=1)
            row = con.execute("SELECT * FROM cases WHERE case_no=?", (norm[c.key_field.key],)).fetchone()
        logs.event("held_resolve", user=a.login, case_no=row["case_no"])
        return self._case(row)

    def held_discard(self, actor: User, held_id: int, reason: str | None = None) -> None:
        with self._tx() as con:
            a = self._actor(con, actor, "lead")
            h = self._open_held(con, held_id)
            con.execute("UPDATE held SET resolved_at=?, resolved_by=? WHERE id=?", (self._now(), a.login, held_id))
            self._audit(con, a.login, "held_discard", note=(f"held={held_id} import={h['import_id']} row={h['row_no']} "
                                                            + (reason or "").strip()[:200]).strip())
        logs.event("held_discard", user=a.login)

    # ---- 数を見る(控えと戻しの確かめに使う) ----
    def stats(self) -> dict:
        with self._read() as con:
            q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
            return {"cases": q("SELECT COUNT(*) FROM cases"), "amount": q("SELECT COALESCE(SUM(amount),0) FROM cases"),
                    "audit": q("SELECT COUNT(*) FROM audit"), "users": q("SELECT COUNT(*) FROM users"),
                    "held_open": q("SELECT COUNT(*) FROM held WHERE resolved_at IS NULL")}

    def all_cases(self) -> list[dict]:
        with self._read() as con:
            return [self._case(r) for r in con.execute("SELECT * FROM cases ORDER BY case_no").fetchall()]

    def display_names(self) -> dict[str, str]:
        with self._read() as con:
            return {r["login"]: r["display_name"] for r in con.execute("SELECT login, display_name FROM users")}

    # 朝の一覧・集計・書き出しは reports.py。Board から呼べるように薄く包む
    def morning(self, actor: User, today: dt.date) -> dict:
        from .reports import compute_morning
        self._reader(actor)
        return compute_morning(self, today)

    def write_outbox(self, actor: User, today: dt.date) -> list[Path]:
        from .reports import compute_morning, write_outbox
        self._reader(actor)
        paths = write_outbox(self, compute_morning(self, today))
        logs.event("outbox", user=actor.login, count=len(paths))
        return paths

    def summary(self, actor: User) -> dict:
        from .reports import compute_summary
        self._reader(actor)
        return compute_summary(self)

    def export_xlsx(self, actor: User, out=None) -> Path:
        from .reports import export_xlsx
        self._reader(actor)
        p = export_xlsx(self, actor, out)
        logs.event("export", user=actor.login)
        return p


def _check_login(login: str) -> None:
    if not isinstance(login, str) or not LOGIN_RE.match(login):
        raise BoardError("ログイン名には、英小文字・数字・「. _ -」だけを使い、32字以内にしてください(例: sato)。")


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or any(ch in name for ch in "\r\n\t"):
        raise BoardError("表示名は1〜40字で、改行を入れずに書いてください。")


def _check_role(role: str) -> None:
    if role not in ROLE_RANK:
        raise BoardError(f"役割 {role!r} はありません。{' / '.join(f'{r}({ROLE_LABELS[r]})' for r in ROLES)} のどれかにしてください。")
