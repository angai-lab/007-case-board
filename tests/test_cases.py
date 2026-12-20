"""§5 権限・§6 同時更新・§7 遷移・§3 記録。C04〜C07。"""
import sqlite3
import threading

import pytest
from conftest import row, seed

from case_board.errors import AuthRequired, BoardError, Conflict, Forbidden, NotFound, ValidationError


@pytest.fixture
def seeded(board, u, tmp_path):
    seed(board, u["admin"], tmp_path, [row("A-1", rep="staff1"), row("A-2", rep="staff2"), row("A-3", rep="staff1")])
    return board


def test_C04_viewer_cannot_change_anything(seeded, u):
    b, v = seeded, u["viewer1"]
    c = b.get_case(v, "A-1")
    with pytest.raises(Forbidden):
        b.update_case(v, "A-1", c["version"], {"subject": "x"})
    with pytest.raises(Forbidden):
        b.create_case(v, {"no": "Z-1", "subject": "x", "rep": "viewer1"})
    with pytest.raises(Forbidden):
        b.change_status(v, "A-1", c["version"], "見積済")
    with pytest.raises(Forbidden):
        b.add_user(v, "x1", "x", "staff", "x" * 12)
    assert b.list_cases(v)["total"] == 3  # 見るのはできる


def test_C04_staff_edits_only_own_case_and_cannot_change_owner(seeded, u):
    b, s1 = seeded, u["staff1"]
    c1, c2 = b.get_case(s1, "A-1"), b.get_case(s1, "A-2")
    assert b.update_case(s1, "A-1", c1["version"], {"subject": "直した"})["values"]["subject"] == "直した"
    with pytest.raises(Forbidden):
        b.update_case(s1, "A-2", c2["version"], {"subject": "x"})
    c1 = b.get_case(s1, "A-1")
    with pytest.raises(Forbidden):
        b.update_case(s1, "A-1", c1["version"], {"rep": "staff2"})
    with pytest.raises(Forbidden):
        b.create_case(s1, {"no": "Z-1", "subject": "x", "rep": "staff2"})
    made = b.create_case(s1, {"no": "Z-2", "subject": "新しい"})  # 受け持ちを省くと自分
    assert made["owner"] == "staff1" and made["status"] == "引合" and made["version"] == 1
    with pytest.raises(Forbidden):
        b.create_case(s1, {"no": "Z-3", "subject": "x", "stage": "受注"})
    assert b.create_case(u["lead1"], {"no": "Z-4", "subject": "x", "rep": "staff2", "stage": "受注"})["status"] == "受注"


def test_C04_only_admin_manages_roles(seeded, u):
    b = seeded
    for who in ("lead1", "staff1", "viewer1"):
        with pytest.raises(Forbidden):
            b.set_role(u[who], "staff2", "lead")
        with pytest.raises(Forbidden):
            b.list_users(u[who])
    b.set_role(u["admin"], "staff2", "lead")
    assert b.user_by_login("staff2").role == "lead"
    # 役割を下げると、手元に残った古い User でも、次の操作から効く(DB を読みなおすため)
    b.set_role(u["admin"], "lead1", "viewer")
    with pytest.raises(Forbidden):
        b.update_case(u["lead1"], "A-1", 1, {"subject": "x"})
    with pytest.raises(BoardError, match="最後の管理者"):
        b.set_role(u["admin"], "admin", "lead")
    b.disable_user(u["admin"], "staff1")
    with pytest.raises(AuthRequired):
        b.get_case(u["staff1"], "A-1")


def test_C05_concurrent_edit_is_refused_with_other_changes(seeded, u):
    b = seeded
    a = b.get_case(u["staff1"], "A-1")   # 1人目が開く
    l = b.get_case(u["lead1"], "A-1")    # 2人目が開く
    b.update_case(u["lead1"], "A-1", l["version"], {"subject": "まとめ役の値", "yen": "2万"})
    with pytest.raises(Conflict) as e:
        b.update_case(u["staff1"], "A-1", a["version"], {"subject": "自分の値"})
    d = e.value.detail
    assert e.value.status == 409
    assert d["opened_version"] == 1 and d["current_version"] == 2
    ch = {x["field"]: x for x in d["changes"]}
    assert ch["subject"]["value"] == "まとめ役の値" and ch["subject"]["by"] == "lead1"
    assert ch["subject"]["by_name"] == "佐藤 一郎" and ch["yen"]["value"] == "20000"
    assert "佐藤 一郎さん" in str(e.value)
    assert b.get_case(u["admin"], "A-1")["values"]["subject"] == "まとめ役の値"  # 黙って上書きしていない


def test_C05_two_threads_same_version_only_one_wins(seeded, u):
    b = seeded
    v = b.get_case(u["admin"], "A-1")["version"]
    results, barrier = [], threading.Barrier(2)

    def go(who, text):
        barrier.wait()
        try:
            b.update_case(u[who], "A-1", v, {"subject": text})
            results.append("ok")
        except Conflict:
            results.append("conflict")
    ts = [threading.Thread(target=go, args=("admin", "一")), threading.Thread(target=go, args=("lead1", "二"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["conflict", "ok"]
    assert b.get_case(u["admin"], "A-1")["version"] == v + 1


def test_C06_transitions_forward_back_and_unknown(seeded, u):
    b = seeded
    c = b.change_status(u["staff1"], "A-1", 1, "見積済")
    assert c["status"] == "見積済" and c["version"] == 2
    with pytest.raises(BoardError, match="設定にない変え方"):
        b.change_status(u["staff1"], "A-1", 2, "完了")
    with pytest.raises(Forbidden):
        b.change_status(u["staff1"], "A-1", 2, "引合", reason="戻したい")
    with pytest.raises(ValidationError, match="理由"):
        b.change_status(u["lead1"], "A-1", 2, "引合")
    with pytest.raises(ValidationError):
        b.change_status(u["lead1"], "A-1", 2, "引合", reason="x" * 201)
    c = b.change_status(u["lead1"], "A-1", 2, "引合", reason="見積の取り直し")
    assert c["status"] == "引合" and c["version"] == 3
    with pytest.raises(ValidationError, match="選べる値"):
        b.change_status(u["lead1"], "A-1", 3, "知らない")
    # 終わりの状態から先は、設定に書いた遷移だけ
    b.change_status(u["lead1"], "A-1", 3, "失注")
    with pytest.raises(BoardError, match="進める先は設定にありません"):
        b.change_status(u["admin"], "A-1", 4, "引合")
    with pytest.raises(NotFound):
        b.change_status(u["admin"], "NONE", 1, "見積済")


def test_C07_audit_records_and_cannot_be_changed(seeded, u, clock):
    b = seeded
    b.update_case(u["staff1"], "A-1", 1, {"subject": "後", "yen": "2000", "kind": "新規"})  # kind は同じ値 → 残さない
    b.change_status(u["staff1"], "A-1", 2, "見積済")
    b.change_status(u["lead1"], "A-1", 3, "引合", reason="戻す理由")
    b.create_case(u["lead1"], {"no": "N-1", "subject": "新", "rep": "staff1"})
    with pytest.raises(Exception):
        b.login("staff1", "wrong-password-xx")
    log = b.case_audit(u["viewer1"], "A-1")
    acts = [(x["action"], x["field"], x["before"], x["after"]) for x in log]
    assert acts[0][0] == "import"
    assert ("update", "subject", "件A", "後") in acts and ("update", "yen", "1000", "2000") in acts
    assert not any(a[1] == "kind" and a[0] == "update" for a in acts)
    assert ("status", "stage", "引合", "見積済") in acts
    back = [x for x in log if x["action"] == "status" and x["after"] == "引合"][0]
    assert back["note"] == "戻す理由" and back["actor"] == "lead1" and back["at"].startswith("2026-01-05T09:00:00")
    assert any(x["action"] == "create" for x in b.case_audit(u["viewer1"], "N-1"))
    con = sqlite3.connect(b.db_path)
    assert con.execute("SELECT COUNT(*) FROM audit WHERE action='login_failed' AND actor='staff1'").fetchone()[0] == 1
    with pytest.raises(sqlite3.DatabaseError, match="直せません"):
        con.execute("UPDATE audit SET after='x'")
    with pytest.raises(sqlite3.DatabaseError, match="消せません"):
        con.execute("DELETE FROM audit")
    con.close()


def test_validation_messages_name_field_and_fix(seeded, u):
    with pytest.raises(ValidationError) as e:
        seeded.update_case(u["lead1"], "A-1", 1, {"yen": "約3万", "deadline": "1月5日"})
    labels = {p["label"] for p in e.value.problems}
    assert labels == {"見込額", "納期"}
    assert all("。" in p["message"] for p in e.value.problems)
    with pytest.raises(ValidationError, match="設定に無い項目"):
        seeded.update_case(u["lead1"], "A-1", 1, {"nope": "x"})
    with pytest.raises(BoardError, match="変えられません"):
        seeded.update_case(u["lead1"], "A-1", 1, {"no": "A-99"})


def test_list_search_filter_sort_page(seeded, u):
    b = seeded
    b.update_case(u["admin"], "A-2", 1, {"subject": "ＡＢＣ工場の更新"})
    r = b.list_cases(u["viewer1"], q="abc")
    assert [c["case_no"] for c in r["items"]] == ["A-2"]
    r = b.list_cases(u["viewer1"], filters={"rep": "staff1"})
    assert r["total"] == 2
    r = b.list_cases(u["viewer1"], page=2)
    assert r["page_size"] == 2 and r["pages"] == 2 and [c["case_no"] for c in r["items"]] == ["A-3"]
    r = b.list_cases(u["viewer1"], sort="no", desc=True, page_size=10)
    assert [c["case_no"] for c in r["items"]] == ["A-3", "A-2", "A-1"]
    b.change_status(u["admin"], "A-3", 1, "失注")
    assert b.list_cases(u["viewer1"], open_only=True, page_size=10)["total"] == 2
    with pytest.raises(AuthRequired):
        b.list_cases(None)


# ---- レビューの指摘: audit の入れなおし・巨大な額・JSON の形 ----
def test_audit_cannot_be_overwritten_by_insert_or_replace(seeded):
    con = sqlite3.connect(seeded.db_path)
    first = con.execute("SELECT * FROM audit WHERE seq=1").fetchone()
    n = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="入れなおせません"):
        con.execute("INSERT OR REPLACE INTO audit(seq, at, actor, action) VALUES(1, 'x', 'x', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("REPLACE INTO audit(seq, at, actor, action) VALUES(1, 'x', 'x', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO audit(seq, at, actor, action) VALUES(1, 'x', 'x', 'x')")
    con.commit()
    assert con.execute("SELECT * FROM audit WHERE seq=1").fetchone() == first
    assert con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == n
    # 書き足すことは、これまでどおりできる(seq を省く・まだ無い seq を指す)
    con.execute("INSERT INTO audit(at, actor, action) VALUES('t', 'a', 'b')")
    con.execute("INSERT INTO audit(seq, at, actor, action) VALUES(99999, 't', 'a', 'b')")
    con.commit()
    assert con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == n + 2
    con.close()


def test_audit_trigger_is_added_to_old_databases(seeded):
    # トリガーを足す前に作った台帳を作りなおし、Board を開いたら足されることを確かめる
    from case_board.board import Board
    con = sqlite3.connect(seeded.db_path)
    con.execute("DROP TRIGGER audit_no_overwrite")
    con.commit()
    con.close()
    Board(seeded.data_dir)
    con = sqlite3.connect(seeded.db_path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"audit_no_update", "audit_no_delete", "audit_no_overwrite"} <= names
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT OR REPLACE INTO audit(seq, at, actor, action) VALUES(1, 'x', 'x', 'x')")
    con.close()


@pytest.mark.parametrize("yen", [10**20, 10**12 + 1, 2**62, "99999999999999999999"])
def test_huge_amount_is_refused_not_crashed(seeded, u, yen):
    with pytest.raises(ValidationError, match="1兆円"):
        seeded.update_case(u["lead1"], "A-1", 1, {"yen": yen})
    with pytest.raises(ValidationError, match="1兆円"):
        seeded.create_case(u["lead1"], {"no": "N-9", "subject": "x", "rep": "staff1", "yen": yen})
    assert seeded.update_case(u["lead1"], "A-1", 1, {"yen": 10**12})["amount"] == 10**12


def test_huge_version_is_refused_not_crashed(seeded, u):
    with pytest.raises(ValidationError):
        seeded.update_case(u["lead1"], "A-1", 10**20, {"subject": "x"})


@pytest.mark.parametrize("bad", [["a", "b"], {"x": 1}, True, 1.5])
def test_json_lists_objects_bools_are_refused(seeded, u, bad):
    with pytest.raises(ValidationError) as e:
        seeded.update_case(u["lead1"], "A-1", 1, {"subject": bad})
    assert e.value.problems[0]["field"] == "subject" and "形" in e.value.problems[0]["message"]
    with pytest.raises(ValidationError):
        seeded.create_case(u["lead1"], {"no": "N-8", "subject": "x", "rep": "staff1", "yen": bad})
    with pytest.raises(ValidationError):  # 数は円の項目だけ
        seeded.update_case(u["lead1"], "A-1", 1, {"subject": 123})
    assert seeded.get_case(u["lead1"], "A-1")["version"] == 1
    # 円の項目は整数も文字も受け、空は None
    assert seeded.update_case(u["lead1"], "A-1", 1, {"yen": 5000})["amount"] == 5000
    assert seeded.update_case(u["lead1"], "A-1", 2, {"yen": None, "remarks": ""})["amount"] is None
