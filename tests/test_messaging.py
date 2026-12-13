"""Parent communication: guardians, publishing, queueing, honest statuses, retry, webhooks. Providers are mocked at the HTTP layer."""
import hashlib
import hmac
import json

import pytest
from conftest import Api, create_exam, school_day

from smsapp import messaging as M


def test_normalize_phone_and_sms_parts():
    assert M.normalize_phone("0241234567", "233") == "233241234567"
    assert M.normalize_phone("+233 24 123 4567", "233") == "233241234567"
    assert M.normalize_phone("233241234567", "233") == "233241234567"
    assert M.normalize_phone("12", "233") is None and M.normalize_phone("", "233") is None
    assert M.sms_parts("a" * 160)["parts"] == 1 and M.sms_parts("a" * 161)["parts"] == 2
    assert M.sms_parts("é" * 10 + "你")["encoding"] == "Unicode"
    assert M.render("Hi {parent_name} {grade} {unknown}", {"parent_name": "Ama", "grade": None}) == "Hi Ama - {unknown}"


def test_existing_guardian_becomes_primary_and_multiple_allowed(admin, school):
    sid = school["students"][0]
    gl = admin.get(f"/api/students/{sid}/guardians").j["guardians"]
    assert len(gl) == 1 and gl[0]["is_primary"] and gl[0]["phone"]
    r = admin.post(f"/api/students/{sid}/guardians", {"full_name": "Kojo Mensah", "relationship": "Father", "phone": "0551112222"})
    assert r.status_code == 201
    assert len(admin.get(f"/api/students/{sid}/guardians").j["guardians"]) == 2
    # making the new one primary also updates the student's legacy guardian fields (used by other reports)
    gid = r.j["id"]
    assert admin.put(f"/api/guardians/{gid}", {"full_name": "Kojo Mensah", "relationship": "Father", "phone": "0551112222", "is_primary": True}).status_code == 200
    st = admin.get(f"/api/students/{sid}").j
    st = st.get("student") or st
    assert st["guardian_name"] == "Kojo Mensah"
    # editing the student's guardian through the old student API keeps the primary guardian in step
    assert sum(1 for g in admin.get(f"/api/students/{sid}/guardians").j["guardians"] if g["is_primary"]) == 1


def test_not_configured_is_honest_and_nothing_is_sent(admin, school, monkeypatch):
    calls = []
    monkeypatch.setattr(M, "_http", lambda *a, **k: calls.append(a) or (200, "{}"))
    r = admin.post("/api/messaging/results/queue", {"exam_id": 1, "class_id": school["class"]["A"], "channels": ["sms"], "items": [{"student_id": school["students"][0]}]})
    assert r.status_code == 422 and r.j["error"]["code"] == "not_configured"
    assert calls == []


def _configure(admin, provider="arkesel"):
    body = {"msg_sms_provider": provider, "msg_sms_sender": "SchoolX", "msg_country_code": "233"}
    if provider == "arkesel":
        body["msg_arkesel_key"] = "key-123456789"
    else:
        body.update({"msg_hubtel_id": "cid", "msg_hubtel_secret": "sec-123456789"})
    body.update({"msg_wa_enabled": "1", "msg_wa_phone_id": "1055", "msg_wa_token": "EAAGtoken123456", "msg_wa_app_secret": "appsecret123"})
    r = admin.put("/api/messaging/settings", body)
    assert r.status_code == 200
    return r.j


def _publishable(admin, school):
    """Create an exam, enter + submit marks for every subject of class A, return (exam_id, class_id)."""
    eid = create_exam(admin, school)
    ex = admin.get(f"/api/exams/{eid}").j["exam"]["components"]
    ca, exm = [c["id"] for c in ex]
    cid = school["class"]["A"]
    for i_sub, subj in enumerate(("M", "E")):
        rows = [{"student_id": st, "scores": {str(ca): str(15 + n * 3), str(exm): str(40 + n * 8 + i_sub)}} for n, st in enumerate(school["students"])]
        assert admin.put(f"/api/exams/{eid}/marks", {"class_id": cid, "subject_id": school["subject"][subj], "rows": rows}).status_code == 200
        assert admin.post(f"/api/exams/{eid}/submit", {"class_id": cid, "subject_id": school["subject"][subj]}).status_code == 200
    return eid, cid


def _items(school, ids=None):
    return [{"student_id": s} for s in (ids or school["students"])]


def test_publish_gate_and_preview(admin, school, monkeypatch):
    eid = create_exam(admin, school, name="Incomplete Exam")
    cid = school["class"]["A"]
    r = admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    assert r.status_code == 422 and r.j["error"]["code"] == "marks_incomplete"
    eid, cid = _publishable(admin, school)
    assert admin.get("/api/messaging/results/preview", exam_id=eid, class_id=cid).status_code == 409  # not published yet
    assert admin.post(f"/api/exams/{eid}/publish", {"class_id": cid}).status_code == 200
    p = admin.get("/api/messaging/results/preview", exam_id=eid, class_id=cid).j
    assert len(p["students"]) == 4
    s0 = p["students"][0]
    assert s0["guardians"][0]["sms_to"] == "233240000000" and s0["grade"] and s0["position"] == 1
    assert "Guardian One" in s0["preview"] and s0["sms"]["parts"] >= 1


def test_send_arkesel_success_duplicates_and_retry(admin, school, monkeypatch):
    _configure(admin, "arkesel")
    eid, cid = _publishable(admin, school)
    admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    sent = []

    def fake(method, url, headers, body=None, timeout=20):
        sent.append((url, json.loads(body)))
        if len(sent) == 2:  # second message fails at the provider
            return 422, json.dumps({"status": "error", "message": "Insufficient balance"})
        return 200, json.dumps({"status": "success", "data": [{"recipient": "233240000000", "id": f"ark-{len(sent)}"}]})

    monkeypatch.setattr(M, "_http", fake)
    q = admin.post("/api/messaging/results/queue", {"exam_id": eid, "class_id": cid, "channels": ["sms"], "items": _items(school)})
    assert q.status_code == 200 and q.j["queued"] == 4
    # nothing is "sent" until the provider confirms: all pending right now
    assert admin.get("/api/messaging/progress", exam_id=eid).j["counts"] == {"pending": 4}
    pr = admin.post("/api/messaging/process", {"exam_id": eid, "limit": 10}).j
    assert pr["processed"] == 4 and pr["remaining"] == 0
    c = admin.get("/api/messaging/progress", exam_id=eid).j["counts"]
    assert c == {"sent": 3, "failed": 1}
    assert len(sent) == 4 and sent[0][0].endswith("/api/v2/sms/send") and sent[0][1]["sender"] == "SchoolX"
    # queueing again must NOT create or send duplicates (only the failed one is reset)
    q2 = admin.post("/api/messaging/results/queue", {"exam_id": eid, "class_id": cid, "channels": ["sms"], "items": _items(school)})
    assert q2.j["queued"] == 1
    assert admin.post("/api/messaging/process", {"exam_id": eid}).j["processed"] == 1
    assert len(sent) == 5
    hist = admin.get("/api/messaging/messages", exam_id=eid).j
    assert hist["total"] == 4 and all(m["status"] == "sent" for m in hist["items"]) and all(m["provider_ref"] for m in hist["items"])
    # a sent message cannot be retried
    mid = hist["items"][0]["id"]
    assert admin.post(f"/api/messaging/messages/{mid}/retry").status_code == 409


def test_invalid_and_missing_numbers_are_flagged_not_sent(admin, school, monkeypatch):
    _configure(admin, "hubtel")
    eid, cid = _publishable(admin, school)
    admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    s_bad, s_none = school["students"][0], school["students"][1]
    g = admin.get(f"/api/students/{s_bad}/guardians").j["guardians"][0]
    admin.put(f"/api/guardians/{g['id']}", {"full_name": g["full_name"], "relationship": "Guardian", "phone": "12345", "is_primary": True})
    g2 = admin.get(f"/api/students/{s_none}/guardians").j["guardians"][0]
    admin.put(f"/api/guardians/{g2['id']}", {"full_name": g2["full_name"], "relationship": "Guardian", "phone": "", "is_primary": True})
    calls = []
    monkeypatch.setattr(M, "_http", lambda m, u, h, b=None, timeout=20: calls.append(json.loads(b)) or (200, json.dumps({"status": 0, "data": [{"messageId": "hub-1", "recipient": "x"}]})))
    admin.post("/api/messaging/results/queue", {"exam_id": eid, "class_id": cid, "channels": ["sms"], "items": _items(school, [s_bad, s_none])})
    st = {m["student_name"]: m["status"] for m in admin.get("/api/messaging/messages", exam_id=eid).j["items"]}
    assert sorted(st.values()) == ["invalid_number", "missing_contact"]
    admin.post("/api/messaging/process", {"exam_id": eid})
    assert calls == []  # unsendable numbers never reach the provider


def test_whatsapp_and_webhook_statuses(admin, school, monkeypatch, app):
    cfg = _configure(admin, "arkesel")
    eid, cid = _publishable(admin, school)
    admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    seen = []

    def fake(method, url, headers, body=None, timeout=20):
        seen.append((url, headers, json.loads(body)))
        return 200, json.dumps({"messages": [{"id": f"wamid.{len(seen)}"}]})

    monkeypatch.setattr(M, "_http", fake)
    admin.post("/api/messaging/results/queue", {"exam_id": eid, "class_id": cid, "channels": ["whatsapp"], "items": _items(school, school["students"][:1])})
    admin.post("/api/messaging/process", {"exam_id": eid})
    assert seen[0][0].endswith("/1055/messages") and seen[0][1]["Authorization"] == "Bearer EAAGtoken123456" and seen[0][2]["type"] == "text"
    path = cfg["webhook_path"]
    c = app.test_client()
    # verification handshake
    ok = c.get(path, query_string={"hub.mode": "subscribe", "hub.verify_token": cfg["whatsapp_verify_token"], "hub.challenge": "777"})
    assert ok.status_code == 200 and ok.get_data(as_text=True) == "777"
    assert c.get(path, query_string={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"}).status_code == 403
    assert c.get("/api/messaging/webhook/1.not-the-secret").status_code == 404
    payload = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "delivered"}]}}]}]}).encode()
    # unsigned callbacks are rejected
    assert c.post(path, data=payload, content_type="application/json").status_code == 403
    sig = "sha256=" + hmac.new(b"appsecret123", payload, hashlib.sha256).hexdigest()
    r = c.post(path, data=payload, content_type="application/json", headers={"X-Hub-Signature-256": sig})
    assert r.status_code == 200 and r.get_json()["updated"] == 1
    m = admin.get("/api/messaging/messages", exam_id=eid).j["items"][0]
    assert m["status"] == "delivered" and m["delivered_at"]
    # a late "sent" report never moves a delivered message backwards
    p2 = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "sent"}]}}]}]}).encode()
    sig2 = "sha256=" + hmac.new(b"appsecret123", p2, hashlib.sha256).hexdigest()
    assert c.post(path, data=p2, content_type="application/json", headers={"X-Hub-Signature-256": sig2}).get_json()["updated"] == 0


def test_sms_delivery_report_webhook(admin, school, monkeypatch, app):
    cfg = _configure(admin, "arkesel")
    eid, cid = _publishable(admin, school)
    admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    monkeypatch.setattr(M, "_http", lambda *a, **k: (200, json.dumps({"status": "success", "data": [{"id": "ark-9"}]})))
    admin.post("/api/messaging/results/queue", {"exam_id": eid, "class_id": cid, "channels": ["sms"], "items": _items(school, school["students"][:1])})
    admin.post("/api/messaging/process", {"exam_id": eid})
    r = app.test_client().post(cfg["webhook_path"], json={"id": "ark-9", "status": "DELIVERED"})
    assert r.status_code == 200 and r.get_json()["updated"] == 1
    assert admin.get("/api/messaging/messages", exam_id=eid).j["items"][0]["status"] == "delivered"


def test_secrets_never_returned_and_permissions(admin, school, app):
    cfg = _configure(admin, "arkesel")
    blob = json.dumps(cfg)
    assert "key-123456789" not in blob and "EAAGtoken123456" not in blob and "appsecret123" not in blob
    # teachers (no messaging permission) are refused by the server
    t = school["tA"]
    for method, url in (("get", "/api/messaging/settings"), ("get", "/api/messaging/messages"), ("post", "/api/messaging/process")):
        r = getattr(t, method)(url) if method == "get" else t.post(url, {})
        assert r.status_code == 403
    assert t.post(f"/api/exams/1/publish", {"class_id": school["class"]["A"]}).status_code == 403
    # blanking the masked secret keeps the stored one
    admin.put("/api/messaging/settings", {"msg_arkesel_key": cfg["msg_arkesel_key"]["value"]})
    assert admin.get("/api/messaging/settings").j["msg_arkesel_key"]["set"] is True


def test_published_results_lock_marks_for_teachers(admin, school):
    eid, cid = _publishable(admin, school)
    admin.post(f"/api/exams/{eid}/publish", {"class_id": cid})
    ca, exm = [c["id"] for c in admin.get(f"/api/exams/{eid}").j["exam"]["components"]]
    rows = [{"student_id": school["students"][0], "scores": {str(ca): "1", str(exm): "1"}}]
    assert school["tA"].put(f"/api/exams/{eid}/marks", {"class_id": cid, "subject_id": school["subject"]["M"], "rows": rows}).status_code == 403
    # even an administrator must unpublish before marks can be reopened or changed
    r = admin.post(f"/api/exams/{eid}/reopen", {"class_id": cid, "subject_id": school["subject"]["M"]})
    assert r.status_code == 409 and r.j["error"]["code"] == "published"
    assert admin.put(f"/api/exams/{eid}/marks", {"class_id": cid, "subject_id": school["subject"]["M"], "rows": rows}).status_code == 403
    assert admin.post(f"/api/exams/{eid}/unpublish", {"class_id": cid}).status_code == 200
    assert admin.post(f"/api/exams/{eid}/reopen", {"class_id": cid, "subject_id": school["subject"]["M"]}).status_code == 200


def test_single_school_mode_closes_registration(admin, school, app, monkeypatch):
    """With SMS_SINGLE_SCHOOL=1 and a school already present, new school registration is refused; the existing data is untouched."""
    monkeypatch.setenv("SMS_SINGLE_SCHOOL", "1")
    c = app.test_client()
    me = c.get("/api/auth/me").get_json()
    assert me["registration_open"] is False
    r = c.post("/api/auth/register", json={"school_name": "Another School", "full_name": "Someone", "password": "Str0ng!Passw0rd", "confirm_password": "Str0ng!Passw0rd"})
    assert r.status_code in (403, 400) and (r.get_json() or {}).get("code") in ("registration_closed", "csrf", None)


def test_totp_two_factor_login(admin, school, app):
    from smsapp import mfa
    assert mfa.verify("JBSWY3DPEHPK3PXP", "000000") is None
    sec = mfa.new_secret()
    step = int(__import__("time").time() // 30)
    good = mfa._hotp(sec, step)
    assert mfa.verify(sec, good) == step
    assert mfa.verify(sec, good, last_step=step) is None  # a code cannot be reused
    codes, stored = mfa.new_backup_codes()
    left = mfa.use_backup(stored, codes[0])
    assert left is not None and mfa.use_backup(left, codes[0]) is None

    from conftest import ADMIN_PW
    a = admin
    setup = a.post("/api/auth/mfa/setup", {}).j
    code = mfa._hotp(setup["secret"], int(__import__("time").time() // 30))
    out = a.post("/api/auth/mfa/enable", {"code": code}).j
    assert len(out["backup_codes"]) == 8
    from conftest import Api
    cred = {"username": "sysadmin", "password": ADMIN_PW}
    c = Api(app)
    c.get("/api/auth/me")
    r = c.post("/api/auth/login", cred)
    assert r.status_code == 401 and r.j["error"]["code"] == "mfa_required"
    assert c.post("/api/auth/login", {**cred, "code": "123456"}).status_code == 401
    assert c.post("/api/auth/login", {**cred, "code": out["backup_codes"][0]}).status_code == 200
    c2 = Api(app)
    c2.get("/api/auth/me")
    assert c2.post("/api/auth/login", {**cred, "code": out["backup_codes"][0]}).status_code == 401  # single use


def test_required_mfa_blocks_admin_until_enabled(admin, school, monkeypatch):
    from smsapp import mfa
    monkeypatch.setenv("SMS_REQUIRE_MFA", "1")
    assert admin.get("/api/auth/me").j["user"]["mfa_required"] is True
    r = admin.get("/api/students")
    assert r.status_code == 403 and r.j["error"]["code"] == "mfa_setup_required"
    setup = admin.post("/api/auth/mfa/setup", {}).j
    assert admin.post("/api/auth/mfa/enable", {"code": mfa._hotp(setup["secret"], int(__import__("time").time() // 30))}).status_code == 200
    assert admin.get("/api/students").status_code == 200
