"""画面(§12)。標準ライブラリの ThreadingHTTPServer だけで動かす(依存を足さないため)。

台帳の判断(権限・版の照合・値の検査・記録)は、すべて Board に任せる。ここは入口の検査と、
HTTP と JSON の受け渡しだけを受け持つ。ここで権限を判断しなおすと、CLI と画面で食い違う道ができるため。
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import re
import socket
import sys
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import logs
from .board import ROLE_LABELS, ROLES, Board, Session
from .errors import BoardError, Conflict, ValidationError

STATIC = Path(__file__).parent / "static"
# 配る静的ファイルは名前で決め打ちにする。パスを組み立てないので、../ などでフォルダの外を読まれる道が無い
_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
}
_LOCAL_NAMES = ("127.0.0.1", "localhost", "[::1]")
MAX_BODY = 1024 * 1024
COOKIE = "cb_session"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
WARN_LAN = "社内のネットワークだけで使う。インターネットに公開しない"
GENERIC_500 = "思わぬ失敗が起きました。もう一度試してください。"


class HttpError(Exception):
    """入口の検査で断るとき。Board を呼ぶ前に返す。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _host_name(h: str) -> str:
    # IPv6 のアドレスは Host の見出しで [ ] に包まれる。包んだ形で比べる
    return f"[{h}]" if ":" in h and not h.startswith("[") else h


def allowed_hosts(port: int, extra: str | None = None) -> set[str]:
    names = set(_LOCAL_NAMES)
    if extra:
        names.add(_host_name(extra))
    out = {f"{n}:{port}" for n in names}
    if port == 80:  # 既定のポートなら、ブラウザは Host にポートを付けない
        out |= names
    return out


class App:
    def __init__(self, board: Board, extra_host: str | None = None):
        self.board = board
        self.extra_host = extra_host
        self.hosts: set[str] = set()

    def bind_port(self, port: int) -> None:
        # 0 を渡して空いたポートで待つとき(テスト)は、決まったポートで許す名前を作る
        self.hosts = allowed_hosts(port, self.extra_host)


_INT_RE = re.compile(r"[0-9]{1,18}")


def _int(v, what: str) -> int:
    # int() は「+29」「2_9」「 29 」も通し、桁の多い値は SQLite の整数(64bit)に入らず 500 になる。
    # 画面が送るのは0以上の10進の数字だけなので、それ以外は送り間違いとして断る
    if not isinstance(v, str) or not _INT_RE.fullmatch(v):
        raise BoardError(f"{what}は0以上の整数(18桁まで)で送ってください。画面を読みなおしてください。")
    return int(v)


def _user_json(s: Session) -> dict:
    u = s.user
    return {"login": u.login, "display_name": u.display_name, "role": u.role, "role_label": ROLE_LABELS[u.role]}


class Handler(BaseHTTPRequestHandler):
    server_version = "case-board"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    # http.server の既定は、要求の行(検索語や案件の値が入りうる)を端末に出す。§13 に合わせて出さない
    def log_message(self, format, *args):  # noqa: A002
        return

    # ---- 返す ----
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None, api: bool = True) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # 画面の部品は毎回確かめさせる(入れ替えたあとに古い app.js が残らないように)。API は控えを残させない
        self.send_header("Cache-Control", "no-store" if api else "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data, extra: dict | None = None) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   extra)

    def _error(self, status: int, message: str, **more) -> None:
        self._json(status, {"error": message, **more})

    # ---- 入口 ----
    def do_GET(self):
        self._handle()

    def do_HEAD(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PATCH(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _handle(self) -> None:
        self.session: Session | None = None
        action = "web"
        if self.command in ("GET", "HEAD") and (self.headers.get("Transfer-Encoding") or
                                                (self.headers.get("Content-Length") or "0").strip() != "0"):
            # GET・HEAD の本文は読まない。読まずに残すと、次の要求の頭として読まれる(要求の密輸)ので、返したら閉じる
            self.close_connection = True
        try:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query, keep_blank_values=True)
            self._check_host()
            if path in _STATIC_FILES:
                if self.command not in ("GET", "HEAD"):
                    raise HttpError(405, "この場所には読み出し(GET)だけを送れます。")
                name, ctype = _STATIC_FILES[path]
                self._send(200, (STATIC / name).read_bytes(), ctype, api=False)
                return
            if not path.startswith("/api/"):
                raise HttpError(404, "その場所はありません。画面の上の案内から開きなおしてください。")
            action = "web:" + path.split("/")[2][:20]
            body = None
            if self.command not in ("GET", "HEAD"):
                self._check_write(login=(path == "/api/login"))
                body = self._read_body()
            if path != "/api/login":
                self.session = self._require_session(write=self.command not in ("GET", "HEAD"))
            self._route(path, query, body)
        except HttpError as e:
            self._drain()
            self._error(e.status, e.message)
        except Conflict as e:
            self._error(e.status, str(e), detail=e.detail)
        except ValidationError as e:
            self._error(e.status, str(e), problems=e.problems)
        except BoardError as e:
            self._error(e.status, str(e))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:  # noqa: BLE001  思わぬ失敗は種類の名前だけを残す(文には値が入りうる)
            user = self.session.user.login if self.session else None
            logs.unexpected(action, e, user)
            try:
                self._error(500, GENERIC_500)
            except OSError:
                pass

    def _drain(self) -> None:
        # 読まずに断った本文が次の要求と混ざらないよう、つなぎを閉じる
        self.close_connection = True

    def _check_host(self) -> None:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.app.hosts:
            raise HttpError(403, "この名前(Host)では使えません。起動したときに出たアドレスで開いてください。")

    def _check_write(self, login: bool) -> None:
        # 別のサイトのページは、この独自の見出しを付けた要求を(事前の確かめなしに)送れない
        if self.headers.get("X-Case-Board") != "1":
            raise HttpError(403, "画面以外からの書き込みは受け付けません。台帳の画面から操作してください。")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{(self.headers.get('Host') or '').strip().lower()}":
            raise HttpError(403, "別のサイトからの書き込みは受け付けません。台帳の画面から操作してください。")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise HttpError(415, "送る形は JSON(application/json)だけを受けます。台帳の画面から操作してください。")

    def _read_body(self) -> dict:
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(411, "本文の長さ(Content-Length)を付けて送ってください。")
        cl = self.headers.get("Content-Length")
        # 数字だけを受ける。「+29」「2_9」を int() で読むと、前に立つ中継と長さの読み方が食い違い、本文の切れ目がずれる
        if cl is not None and not re.fullmatch(r"[0-9]{1,10}", cl):
            raise HttpError(400, "本文の長さ(Content-Length)が正しくありません。台帳の画面から操作してください。")
        if len(self.headers.get_all("Content-Length") or []) > 1:
            raise HttpError(400, "本文の長さ(Content-Length)が2つ送られました。台帳の画面から操作してください。")
        n = int(cl or "0")
        if n > MAX_BODY:
            raise HttpError(413, "送るものが大きすぎます(1MB まで)。入力を短くしてください。")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HttpError(400, "送られたものが JSON として読めません。画面を読みなおしてから操作してください。") from None
        if not isinstance(data, dict):
            raise HttpError(400, "送られたものの形が違います。画面を読みなおしてから操作してください。")
        return data

    def _token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            c = SimpleCookie(raw)
        except CookieError:
            return None
        m = c.get(COOKIE)
        return m.value if m else None

    def _require_session(self, write: bool) -> Session:
        s = self.app.board.session(self._token())
        if s is None:
            raise HttpError(401, "ログインしていないか、時間が経って切れました。ログインしなおしてください。")
        if write:
            # CSRF の値は時間で比べ方が変わらない関数で比べる(少しずつ当てられないように)
            sent = self.headers.get("X-CSRF") or ""
            if not hmac.compare_digest(sent.encode("utf-8"), s.csrf.encode("utf-8")):
                raise HttpError(403, "画面の確かめの値(CSRF)が合いません。画面を読みなおしてから、もう一度操作してください。")
        return s

    # ---- 振り分け ----
    def _route(self, path: str, q: dict, body: dict | None) -> None:
        m, b = self.command, self.app.board
        if m == "HEAD":
            m = "GET"
        seg = [unquote(x) for x in path.split("/")[2:]]
        user = self.session.user if self.session else None

        def arg(name, default=None):
            v = q.get(name)
            return v[0] if v else default

        if seg == ["login"] and m == "POST":
            return self._login(body)
        if seg == ["logout"] and m == "POST":
            b.logout(self._token())
            return self._json(200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
        if seg == ["me"] and m == "GET":
            return self._json(200, {"user": _user_json(self.session), "csrf": self.session.csrf})
        if seg == ["meta"] and m == "GET":
            names = b.display_names()
            return self._json(200, {**b.meta(), "month_field": b.cfg.month_field, "roles": [{"key": r, "label": ROLE_LABELS[r]} for r in ROLES],
                                    "owners": [{"login": k, "display_name": v} for k, v in sorted(names.items())]})
        if seg == ["cases"]:
            if m == "GET":
                filters = {k[2:]: v[0] for k, v in q.items() if k.startswith("f.") and v and v[0] != ""}
                return self._json(200, b.list_cases(user, q=arg("q"), filters=filters, sort=arg("sort"),
                                                    desc=arg("desc") == "1", page=_int(arg("page", "1"), "ページ"),
                                                    open_only=arg("open") == "1"))
            if m == "POST":
                return self._json(201, b.create_case(user, _dict(body, "values")))
        if len(seg) >= 2 and seg[0] == "cases":
            no = seg[1]
            if len(seg) == 2 and m == "GET":
                return self._json(200, b.get_case(user, no))
            if len(seg) == 2 and m == "PATCH":
                return self._json(200, b.update_case(user, no, body.get("version"), _dict(body, "changes"),
                                                     _str(body.get("reason"))))
            if seg[2:] == ["status"] and m == "POST":
                return self._json(200, b.change_status(user, no, body.get("version"), _str(body.get("to")) or "",
                                                       _str(body.get("reason"))))
            if seg[2:] == ["audit"] and m == "GET":
                return self._json(200, {"items": b.case_audit(user, no)})
        if seg == ["held"] and m == "GET":
            return self._json(200, {"items": b.held_list(user, include_resolved=arg("all") == "1")})
        if len(seg) == 3 and seg[0] == "held" and m == "POST":
            hid = _int(seg[1], "保留の ID ")
            if seg[2] == "resolve":
                return self._json(200, b.held_resolve(user, hid, _dict(body, "values")))
            if seg[2] == "discard":
                b.held_discard(user, hid, _str(body.get("reason")))
                return self._json(200, {"ok": True})
        if seg == ["morning"] and m == "GET":
            today, given = _today(arg("today"))
            return self._json(200, {**b.morning(user, today), "today_given": given})
        if seg == ["outbox"] and m == "POST":
            today, given = _today(_str(body.get("today")))
            paths = b.write_outbox(user, today)
            return self._json(200, {"today": today.isoformat(), "today_given": given,
                                    "folder": str(b.data_dir / "outbox" / today.isoformat()),
                                    "paths": [str(p) for p in paths], "sent": False})
        if seg == ["summary"] and m == "GET":
            return self._json(200, b.summary(user))
        if seg == ["export"] and m == "POST":
            p = b.export_xlsx(user)
            # 名前は書き出しの関数が英数字だけで作る。念のため ASCII に限ってから見出しに入れる
            fname = re.sub(r"[^A-Za-z0-9._-]", "_", p.name)
            return self._send(200, p.read_bytes(),
                              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                              {"Content-Disposition": f'attachment; filename="{fname}"'})
        if seg == ["users"]:
            if m == "GET":
                return self._json(200, {"items": b.list_users(user)})
            if m == "POST":
                b.add_user(user, _str(body.get("login")) or "", _str(body.get("display_name")) or "",
                           _str(body.get("role")) or "", _str(body.get("password")) or "")
                return self._json(201, {"ok": True})
        if len(seg) == 3 and seg[0] == "users" and m == "POST":
            login = seg[1]
            if seg[2] == "role":
                b.set_role(user, login, _str(body.get("role")) or "")
                return self._json(200, {"ok": True})
            if seg[2] == "disable":
                b.disable_user(user, login)
                return self._json(200, {"ok": True})
            if seg[2] == "reset":
                b.reset_password(user, login, _str(body.get("password")) or "")
                return self._json(200, {"ok": True})
        raise HttpError(404, "その操作はありません。画面を読みなおしてください。")

    def _login(self, body: dict) -> None:
        s = self.app.board.login(_str(body.get("login")) or "", _str(body.get("password")) or "")
        # Secure を付けない: http の localhost / 社内のアドレスで使うため。付けるとブラウザが cookie を送らない
        cookie = f"{COOKIE}={s.token}; HttpOnly; SameSite=Strict; Path=/"
        self.session = s
        self._json(200, {"user": _user_json(s), "csrf": s.csrf}, {"Set-Cookie": cookie})


def _str(v) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise BoardError("文字で送るはずの値が、別の形で送られました。画面を読みなおしてください。")
    return v


def _dict(body: dict, name: str) -> dict:
    v = body.get(name)
    if not isinstance(v, dict):
        raise BoardError("送られた値の形が違います。画面を読みなおしてください。")
    return v


def _today(s: str | None) -> tuple[dt.date, bool]:
    """基準日。省いたときだけローカルの今日を使い、どちらで計算したかを画面に返す。"""
    if not s:
        return dt.date.today(), False
    try:
        return dt.date.fromisoformat(s), True
    except ValueError:
        raise BoardError(f"基準日 {s[:20]!r} は YYYY-MM-DD で書いてください(例: 2026-01-05)。") from None


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, app: App):
        self.app = app
        if ":" in addr[0]:  # IPv6 のアドレスで待つときは、つなぎの種類を変える
            self.address_family = socket.AF_INET6
        super().__init__(addr, Handler)
        app.bind_port(self.server_address[1])


def make_server(board: Board, host: str = "127.0.0.1", port: int = 8720, lan: bool = False) -> Server:
    """lan=True のときだけ host を許す名前に足す(既定の 127.0.0.1 では、手元の名前だけを許す)。"""
    return Server((host.strip("[]"), port), App(board, host if lan else None))


def serve(data_dir, host: str | None = None, port: int = 8720) -> None:
    board = Board(data_dir)
    try:
        srv = make_server(board, host or "127.0.0.1", port, lan=host is not None)
    except OSError as e:
        # 待ち受けの失敗はよく起きる(二重起動・別のアドレス)。「思わぬ失敗」にせず、直し方を出す
        import errno
        if e.errno == errno.EADDRINUSE:
            raise BoardError(f"ポート {port} は、ほかのプログラム(前に起動した画面など)が使っています。"
                             f"前の画面を Ctrl+C で止めるか、--port 8721 のように別のポートを指定してください。") from None
        if e.errno == errno.EADDRNOTAVAIL or host:
            raise BoardError(f"アドレス {host or '127.0.0.1'} で待ち受けられません。--host には、この PC の社内のアドレス"
                             f"(例: 192.168.x.x)を書いてください。") from None
        raise
    shown = _host_name(host) if host else "127.0.0.1"
    print(f"台帳の画面: http://{shown}:{srv.server_address[1]}/ (止めるときは Ctrl+C)", flush=True)
    if host:
        print(f"注意: {WARN_LAN}。", flush=True)
    logs.event("serve", result="started")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("止めました。", file=sys.stderr)
    finally:
        srv.server_close()
