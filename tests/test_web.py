"""画面の入口(§12)と API。空いたポートでサーバーを立て、http.client で叩く。"""
import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from conftest import PW, row, seed

from case_board import web

STATIC = Path(web.__file__).parent / "static"
SECRET_TITLE, SECRET_CLIENT, SECRET_YEN = "秘密の案件名ABC", "架空の秘密商事", 7654321


@pytest.fixture
def srv(board, u, tmp_path):
    seed(board, u["admin"], tmp_path, [
        row("A-1", subject=SECRET_TITLE, client=SECRET_CLIENT, yen=SECRET_YEN, rep="staff1", stage="引合"),
        row("A-2", rep="staff2", stage="見積済"),
    ])
    s = web.make_server(board, "127.0.0.1", 0)
    t = threading.Thread(target=s.serve_forever, daemon=True)
    t.start()
    yield s
    s.shutdown()
    s.server_close()


class Client:
    def __init__(self, srv, host=None):
        self.port = srv.server_address[1]
        self.host = host or f"127.0.0.1:{self.port}"
        self.cookie = None
        self.csrf = None

    def req(self, method, path, body=None, headers=None, raw=None, std=True):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": self.host}
        if std and method not in ("GET", "HEAD"):
            h.update({"X-Case-Board": "1", "Content-Type": "application/json", "Origin": f"http://{self.host}"})
            if self.csrf:
                h["X-CSRF"] = self.csrf
        if self.cookie:
            h["Cookie"] = f"cb_session={self.cookie}"
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else
                                            (b"{}" if method not in ("GET", "HEAD") else None))
        con.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            if v is not None:
                con.putheader(k, v)
        if data is not None and "Content-Length" not in h:
            con.putheader("Content-Length", str(len(data)))
        con.endheaders()
        if data:
            con.send(data)
        r = con.getresponse()
        payload = r.read()
        con.close()
        ck = r.getheader("Set-Cookie") or ""
        m = re.match(r"cb_session=([^;]*)", ck)
        if m:
            self.cookie = m.group(1) or None
        r.body = payload
        try:
            r.json = json.loads(payload)
        except ValueError:
            r.json = None
        return r

    def login(self, login, pw=PW):
        r = self.req("POST", "/api/login", {"login": login, "password": pw})
        if r.status == 200:
            self.csrf = r.json["csrf"]
        return r


def logged(srv, who):
    c = Client(srv)
    assert c.login(who).status == 200
    return c


# ---- C13 入口の守り ----
def test_C13_web_login_success_fail_lockout(srv):
    c = Client(srv)
    r = c.login("staff1")
    assert r.status == 200 and r.json["user"]["role"] == "staff" and r.json["csrf"]
    ck = r.getheader("Set-Cookie")
    assert "HttpOnly" in ck and "SameSite=Strict" in ck and "Path=/" in ck
    assert c.req("GET", "/api/me").status == 200
    bad = Client(srv)
    assert bad.login("staff2", "wrong-password-x").status == 401
    for _ in range(4):
        bad.login("staff2", "wrong-password-x")
    r = bad.login("staff2")  # 締め出しの間は正しいパスワードでも断る
    assert r.status == 429 and "分" in r.json["error"]
    assert c.req("POST", "/api/logout").status == 200
    assert c.req("GET", "/api/me").status == 401


def test_C13_web_no_session_is_401(srv):
    c = Client(srv)
    for p in ("/api/me", "/api/cases", "/api/cases/A-1", "/api/summary", "/api/held", "/api/morning"):
        r = c.req("GET", p)
        assert r.status == 401, p
        assert SECRET_TITLE not in r.body.decode()
    assert c.req("POST", "/api/cases", {"values": {}}).status == 401
    assert c.req("GET", "/").status == 200  # 画面そのものはログインの前に出す


def test_C13_web_wrong_host_is_403(srv):
    for host in ("evil.example", f"evil.example:{srv.server_address[1]}", "127.0.0.1:1"):
        c = Client(srv, host=host)
        assert c.req("GET", "/").status == 403
        assert c.login("staff1").status == 403
    assert Client(srv, host=f"localhost:{srv.server_address[1]}").req("GET", "/").status == 200


def test_port_in_use_says_how_to_fix(board):
    import socket
    from case_board.errors import BoardError
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    try:
        with pytest.raises(BoardError, match="--port"):
            web.serve(board.data_dir, None, held.getsockname()[1])
    finally:
        held.close()


def test_C13_web_lan_host_only_when_given(board, u):
    assert "192.0.2.10:8720" in web.allowed_hosts(8720, "192.0.2.10")
    assert "192.0.2.10:8720" not in web.allowed_hosts(8720)


def test_C13_web_write_needs_custom_header(srv):
    c = logged(srv, "admin")
    r = c.req("POST", "/api/cases", {"values": {}}, headers={"X-Case-Board": None})
    assert r.status == 403 and "画面以外" in r.json["error"]
    r = Client(srv).req("POST", "/api/login", {"login": "staff1", "password": PW}, headers={"X-Case-Board": None})
    assert r.status == 403


def test_C13_web_csrf_required(srv):
    c = logged(srv, "admin")
    v = c.req("GET", "/api/cases/A-1").json["version"]
    for bad in (None, "x" * 43, ""):
        r = c.req("PATCH", "/api/cases/A-1", {"version": v, "changes": {"subject": "x"}}, headers={"X-CSRF": bad})
        assert r.status == 403, bad
    assert c.req("GET", "/api/cases/A-1").json["version"] == v


def test_C13_web_foreign_origin_is_403(srv):
    c = logged(srv, "admin")
    r = c.req("POST", "/api/outbox", {}, headers={"Origin": "http://evil.example"})
    assert r.status == 403 and "別のサイト" in r.json["error"]
    r = Client(srv).req("POST", "/api/login", {"login": "admin", "password": PW}, headers={"Origin": "null"})
    assert r.status == 403


def test_C13_web_body_json_only_and_size(srv):
    c = logged(srv, "admin")
    r = c.req("POST", "/api/outbox", raw=b"today=2026-01-05", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status == 415
    r = c.req("POST", "/api/outbox", raw=b"{not json")
    assert r.status == 400
    r = c.req("POST", "/api/outbox", raw=b"[1]")
    assert r.status == 400
    # 1MB を超える長さを名乗った要求は、本文を読む前に断る(本文は送らずに確かめる)
    r = c.req("POST", "/api/cases", raw=b"", headers={"Content-Length": str(1024 * 1024 + 1)})
    assert r.status == 413
    r = c.req("POST", "/api/outbox", raw=b'{"today": "2026-01-05", "pad": "' + b"a" * (1024 * 1024 - 64) + b'"}')
    assert r.status == 200  # 1MB までは受ける
    assert c.req("GET", "/api/me").status == 200  # 断ったあとも使える


def test_C13_web_security_headers(srv):
    c = logged(srv, "admin")
    for path in ("/", "/static/app.js", "/static/app.css", "/api/me", "/api/nothing"):
        r = c.req("GET", path)
        assert r.getheader("Content-Security-Policy") == web.CSP, path
        assert "frame-ancestors 'none'" in web.CSP and "script-src 'self'" in web.CSP
        assert r.getheader("X-Content-Type-Options") == "nosniff"
        assert r.getheader("Referrer-Policy") == "no-referrer"
        if path.startswith("/api/"):
            assert r.getheader("Cache-Control") == "no-store"
    assert Client(srv, host="evil.example").req("GET", "/").getheader("Content-Security-Policy") == web.CSP


def test_C13_static_files_use_textcontent_only():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "index.html", "app.css"):
        t = (STATIC / name).read_text(encoding="utf-8")
        assert "innerHTML" not in t and "outerHTML" not in t and "insertAdjacentHTML" not in t
        assert "document.write" not in t and "eval(" not in t
    assert "textContent" in js
    # インラインの script(中身のある script)・style の要素・style 属性・on… 属性が無い
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
        assert "src=" in m.group(1) and m.group(2).strip() == ""
    assert not re.search(r"<style\b", html, re.I)
    assert not re.search(r"\sstyle\s*=", html, re.I)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert ".style." not in js and "setAttribute(\"style\"" not in js


# ---- 権限・競合・遷移 ----
def test_web_viewer_cannot_update(srv):
    c = logged(srv, "viewer1")
    r = c.req("PATCH", "/api/cases/A-1", {"version": 1, "changes": {"subject": "x"}})
    assert r.status == 403 and "役割" in r.json["error"]
    assert c.req("GET", "/api/cases?q=" ).status == 200


def test_web_staff_cannot_edit_others_case(srv):
    c = logged(srv, "staff1")
    r = c.req("PATCH", "/api/cases/A-2", {"version": 1, "changes": {"subject": "x"}})
    assert r.status == 403
    assert c.req("PATCH", "/api/cases/A-1", {"version": 1, "changes": {"subject": "自分の"}}).status == 200


def test_web_two_sessions_conflict_409_with_detail(srv):
    a, b = logged(srv, "staff1"), logged(srv, "lead1")
    va = a.req("GET", "/api/cases/A-1").json["version"]
    vb = b.req("GET", "/api/cases/A-1").json["version"]
    assert b.req("PATCH", "/api/cases/A-1", {"version": vb, "changes": {"subject": "まとめ役の値"}}).status == 200
    r = a.req("PATCH", "/api/cases/A-1", {"version": va, "changes": {"subject": "自分の値"}})
    assert r.status == 409
    d = r.json["detail"]
    ch = {x["field"]: x for x in d["changes"]}
    assert ch["subject"]["value"] == "まとめ役の値" and ch["subject"]["by_name"] == "佐藤 一郎"
    assert d["current_version"] == va + 1 and "佐藤 一郎さん" in r.json["error"]
    # 上書きは、新しい版を付けて送りなおしたときだけ通る
    r = a.req("PATCH", "/api/cases/A-1", {"version": d["current_version"], "changes": {"subject": "自分の値"}})
    assert r.status == 200 and r.json["values"]["subject"] == "自分の値"


def test_web_back_transition_needs_reason(srv):
    c = logged(srv, "lead1")
    r = c.req("POST", "/api/cases/A-2/status", {"version": 1, "to": "引合"})
    assert r.status == 400 and "理由" in r.json["error"] and r.json["problems"]
    r = c.req("POST", "/api/cases/A-2/status", {"version": 1, "to": "引合", "reason": "見直し"})
    assert r.status == 200 and r.json["version"] == 2
    au = c.req("GET", "/api/cases/A-2/audit").json["items"]
    assert any(x["action"] == "status" and x["note"] == "見直し" for x in au)


def test_web_validation_problems_are_per_field(srv):
    c = logged(srv, "staff1")
    r = c.req("POST", "/api/cases", {"values": {"no": "N-1", "subject": "x", "client": "y", "yen": "約100万"}})
    assert r.status == 400 and any(p["field"] == "yen" for p in r.json["problems"])
    r = c.req("POST", "/api/cases", {"values": {"no": "N-1", "subject": "x", "client": "y", "yen": "120万"}})
    assert r.status == 201 and r.json["owner"] == "staff1" and r.json["amount"] == 1200000


def test_web_list_search_filter_sort_page(srv):
    c = logged(srv, "viewer1")
    r = c.req("GET", "/api/cases?f.rep=staff2").json
    assert [x["case_no"] for x in r["items"]] == ["A-2"]
    r = c.req("GET", "/api/cases?sort=no&desc=1&page=1").json
    assert [x["case_no"] for x in r["items"]] == ["A-2", "A-1"]
    assert c.req("GET", "/api/cases?f.nothing=1").status == 400
    assert c.req("GET", "/api/cases?page=x").status == 400


def test_web_morning_outbox_summary_export(srv, board):
    c = logged(srv, "staff1")
    m = c.req("GET", "/api/morning?today=2026-01-12").json
    assert m["today"] == "2026-01-12" and m["today_given"] is True
    assert c.req("GET", "/api/morning").json["today_given"] is False
    assert c.req("GET", "/api/morning?today=1/5").status == 400
    o = c.req("POST", "/api/outbox", {"today": "2026-01-12"}).json
    assert o["sent"] is False and o["paths"] and all(Path(p).is_file() for p in o["paths"])
    s = c.req("GET", "/api/summary").json
    assert s["total"]["count"] == 2
    r = c.req("POST", "/api/export")
    assert r.status == 200 and r.body[:2] == b"PK"
    cd = r.getheader("Content-Disposition")
    assert cd.startswith("attachment;") and cd.isascii() and ".xlsx" in cd


def test_web_users_admin_only(srv):
    s = logged(srv, "lead1")
    assert s.req("GET", "/api/users").status == 403
    a = logged(srv, "admin")
    assert a.req("POST", "/api/users", {"login": "new1", "display_name": "新しい人", "role": "staff",
                                        "password": PW}).status == 201
    assert a.req("POST", "/api/users/new1/role", {"role": "viewer"}).status == 200
    assert a.req("POST", "/api/users/new1/reset", {"password": "short"}).status == 400
    assert a.req("POST", "/api/users/new1/disable").status == 200
    items = {x["login"]: x for x in a.req("GET", "/api/users").json["items"]}
    assert items["new1"]["role"] == "viewer" and items["new1"]["active"] is False


def test_web_held_list_and_lead_only_actions(srv, board, u, tmp_path):
    from conftest import make_xlsx
    board.run_import(u["admin"], make_xlsx(tmp_path / "h.xlsx", [row("H-1", yen="約5万")]), commit=True)
    v = logged(srv, "viewer1")
    items = v.req("GET", "/api/held").json["items"]
    assert len(items) == 1
    hid = items[0]["id"]
    assert v.req("POST", f"/api/held/{hid}/discard", {}).status == 403
    lead = logged(srv, "lead1")
    r = lead.req("POST", f"/api/held/{hid}/resolve", {"values": {"no": "H-1", "subject": "s", "client": "c", "yen": "5万",
                                                                   "rep": "staff1"}})
    assert r.status == 200 and r.json["amount"] == 50000
    assert lead.req("GET", "/api/held").json["items"] == []


def test_web_unexpected_error_is_generic_and_logged_by_type(srv, board, monkeypatch):
    c = logged(srv, "admin")

    def boom(*a, **k):
        raise RuntimeError(SECRET_TITLE)
    monkeypatch.setattr(board, "summary", boom)
    r = c.req("GET", "/api/summary")
    assert r.status == 500 and r.json["error"] == web.GENERIC_500
    log = (board.data_dir / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "error:RuntimeError" in log and SECRET_TITLE not in log


def test_C14_web_logs_have_no_case_values(srv, board):
    a, b = logged(srv, "staff1"), logged(srv, "lead1")
    a.req("GET", "/api/cases?q=" + "%E7%A7%98%E5%AF%86")  # 検索語も残さない
    a.req("PATCH", "/api/cases/A-1", {"version": 1, "changes": {"remarks": "秘密のメモXYZ", "yen": "8888888"}})
    b.req("PATCH", "/api/cases/A-1", {"version": 1, "changes": {"subject": "別の値"}})  # 競合
    b.req("POST", "/api/cases", {"values": {"no": "Z-9", "subject": SECRET_TITLE, "client": SECRET_CLIENT, "yen": "1"}})
    b.req("POST", "/api/export")
    Client(srv).login("staff1", "wrong-password-secret")
    log = (board.data_dir / "logs" / "case-board.log").read_text(encoding="utf-8")
    assert "action=update" in log and "action=login" in log
    for s in (SECRET_TITLE, SECRET_CLIENT, str(SECRET_YEN), "7,654,321", "秘密のメモXYZ", "8888888", "秘密",
              "wrong-password-secret", PW):
        assert s not in log, s


# ---- レビューの指摘: 巨大な額・JSON の形・Content-Length・GET の本文 ----
def test_web_huge_amount_is_400_not_500(srv):
    c = logged(srv, "admin")
    v = c.req("GET", "/api/cases/A-1").json["version"]
    for yen in (10**20, "99999999999999999999", 10**12 + 1):
        r = c.req("PATCH", "/api/cases/A-1", {"version": v, "changes": {"yen": yen}})
        assert r.status == 400 and "1兆円" in r.json["error"], r.body
        r = c.req("POST", "/api/cases", {"values": {"no": "N-1", "subject": "x", "rep": "staff1", "yen": yen}})
        assert r.status == 400 and r.json["problems"][0]["field"] == "yen"
    r = c.req("PATCH", "/api/cases/A-1", {"version": 10**20, "changes": {"subject": "x"}})
    assert r.status == 400
    r = c.req("POST", f"/api/held/{10**20}/discard", {})
    assert r.status == 400


def test_web_json_list_and_object_values_are_400(srv):
    c = logged(srv, "admin")
    v = c.req("GET", "/api/cases/A-1").json["version"]
    for bad in (["a"], {"k": "v"}, True, 1.5):
        r = c.req("PATCH", "/api/cases/A-1", {"version": v, "changes": {"subject": bad}})
        assert r.status == 400 and r.json["problems"][0]["field"] == "subject"
        r = c.req("POST", "/api/cases", {"values": {"no": "N-2", "subject": bad, "rep": "staff1"}})
        assert r.status == 400
    assert c.req("GET", "/api/cases/A-1").json["version"] == v


def _raw(srv, data: bytes) -> bytes:
    import socket
    s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
    s.sendall(data)
    out = b""
    try:
        while chunk := s.recv(65536):
            out += chunk
    except socket.timeout:
        pass
    s.close()
    return out


def test_web_content_length_must_be_plain_digits(srv):
    c = logged(srv, "admin")
    host = f"127.0.0.1:{srv.server_address[1]}"
    for cl in ("+2", "2_0", " 2x", "-1", "0x2"):
        req = (f"POST /api/outbox HTTP/1.1\r\nHost: {host}\r\nX-Case-Board: 1\r\nContent-Type: application/json\r\n"
               f"Cookie: cb_session={c.cookie}\r\nX-CSRF: {c.csrf}\r\nContent-Length: {cl}\r\n\r\n{{}}").encode()
        res = _raw(srv, req)
        assert res.startswith(b"HTTP/1.1 400"), (cl, res[:80])
        assert res.count(b"HTTP/1.1 ") == 1  # 残りの本文を次の要求として読まない


def test_web_get_with_body_does_not_smuggle_next_request(srv):
    c = logged(srv, "admin")
    host = f"127.0.0.1:{srv.server_address[1]}"
    smuggled = f"GET /api/me HTTP/1.1\r\nHost: {host}\r\nCookie: cb_session={c.cookie}\r\n\r\n"
    req = (f"GET / HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(smuggled)}\r\n\r\n{smuggled}").encode()
    res = _raw(srv, req)
    assert res.startswith(b"HTTP/1.1 200") and res.count(b"HTTP/1.1 ") == 1
    assert b'"csrf"' not in res
