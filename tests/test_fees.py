"""Fees & Dues module: ledger rules, receipts, reports and access control."""
from datetime import date, timedelta

import pytest

from conftest import make_teacher, new_client

TODAY = date.today().isoformat()


def cats(admin):
    return {c["name"]: c["id"] for c in admin.get("/api/fees/meta").j["categories"]}


def fee(admin, school, amount="500.00", cat="Tuition Fees", cls="A", **kw):
    r = admin.post("/api/fees/structures", {"category_id": cats(admin)[cat], "term_id": school["term"], "class_id": school["class"][cls] if cls else None, "amount": amount, **kw})
    assert r.status_code == 201, r.j
    return r.j


def pay(admin, sid, amount, method="cash", **kw):
    return admin.post("/api/fees/payments", {"student_id": sid, "amount": amount, "method": method, "paid_on": TODAY, **kw})


def account(admin, sid):
    return admin.get(f"/api/fees/students/{sid}/account").j


# ------------------------------------------------------------------ fees and assignment
def test_default_categories_and_structure_assignment(admin, school):
    assert {"Tuition Fees", "PTA Dues", "ICT Fees", "Examination Fees", "Sports Fees", "Development Levies", "Other Approved Charges"} <= set(cats(admin))
    r = fee(admin, school)
    assert r["assigned"] == 4  # the four students in Class A; Class B has none
    for sid in school["students"]:
        t = account(admin, sid)["totals"]
        assert t["expected"] == 500 and t["paid"] == 0 and t["status"] == "unpaid"
    # the same fee cannot be created twice, and re-assigning never double-charges
    dup = admin.post("/api/fees/structures", {"category_id": cats(admin)["Tuition Fees"], "term_id": school["term"], "class_id": school["class"]["A"], "amount": "10"})
    assert dup.status_code == 409
    fid = admin.get("/api/fees/structures").j["structures"][0]["id"]
    again = admin.post(f"/api/fees/structures/{fid}/assign", {})
    assert again.j["assigned"] == 0 and again.j["skipped"] == 4
    assert account(admin, school["students"][0])["totals"]["expected"] == 500


def test_different_amounts_per_class_and_individual_assignment(admin, school):
    fee(admin, school, "500", cls="A")
    fee(admin, school, "800", cls="B")
    r = admin.post("/api/students", {"admission_no": "B-001", "full_name": "Bee One", "date_of_birth": "2014-01-01", "gender": "male", "guardian_name": "Guardian One", "guardian_contact": "0240000000",
                                     "address": "x", "admission_date": "2025-01-01", "class_id": school["class"]["B"]})
    assert r.status_code == 201, r.j
    sid = r.j["student"]["id"]
    # new student: assign Class B fee to just them
    fid = next(s["id"] for s in admin.get("/api/fees/structures", class_id=school["class"]["B"]).j["structures"])
    ok = admin.post(f"/api/fees/structures/{fid}/assign", {"student_ids": [sid]})
    assert ok.j["assigned"] == 0 or ok.j["assigned"] == 1
    assert account(admin, sid)["totals"]["expected"] == 800
    # a Class A fee cannot be pushed onto a Class B student
    fid_a = next(s["id"] for s in admin.get("/api/fees/structures", class_id=school["class"]["A"]).j["structures"])
    assert admin.post(f"/api/fees/structures/{fid_a}/assign", {"student_ids": [sid]}).status_code == 422


def test_editing_fee_does_not_rewrite_existing_charges(admin, school):
    fee(admin, school, "500")
    fid = admin.get("/api/fees/structures").j["structures"][0]["id"]
    assert admin.put(f"/api/fees/structures/{fid}", {"amount": "650"}).status_code == 200
    assert account(admin, school["students"][0])["totals"]["expected"] == 500  # history untouched
    new = admin.post("/api/students", {"admission_no": "T-099", "full_name": "Late Joiner", "date_of_birth": "2014-01-01", "gender": "male", "guardian_name": "Guardian One", "guardian_contact": "0240000000",
                                       "address": "x", "admission_date": "2025-01-01", "class_id": school["class"]["A"]}).j["student"]["id"]
    admin.post(f"/api/fees/structures/{fid}/assign", {})
    assert account(admin, new)["totals"]["expected"] == 650  # new assignments use the new amount
    assert admin.put(f"/api/fees/structures/{fid}", {"is_active": False}).status_code == 200
    assert admin.post(f"/api/fees/structures/{fid}/assign", {}).status_code == 422


# ------------------------------------------------------------------ payments
def test_full_partial_and_multiple_payments(admin, school):
    fee(admin, school, "500")
    s1, s2, s3, s4 = school["students"]
    r = pay(admin, s1, "500")
    assert r.status_code == 201
    p = r.j["payment"]
    assert p["receipt_no"].startswith("REC-") and p["balance_before"] == 500 and p["balance_after"] == 0 and p["recorded_by"] == "System Admin"
    assert account(admin, s1)["totals"]["status"] == "fully_paid"
    assert pay(admin, s2, "200").status_code == 201
    t = account(admin, s2)["totals"]
    assert (t["paid"], t["balance"], t["percent"], t["status"]) == (200, 300, 40.0, "partial")
    assert pay(admin, s2, "150.50", "mtn_momo", reference="MTN123456").status_code == 201
    t = account(admin, s2)["totals"]
    assert (t["paid"], t["balance"]) == (350.5, 149.5)
    assert account(admin, s3)["totals"]["status"] == "unpaid"
    # dashboard counts agree with the books
    d = admin.get("/api/fees/dashboard").j
    assert d["totals"]["expected"] == 2000 and d["totals"]["collected"] == 850.5 and d["totals"]["outstanding"] == 1149.5
    assert (d["totals"]["fully_paid"], d["totals"]["partial"], d["totals"]["unpaid"], d["totals"]["overpaid"]) == (1, 1, 2, 0)
    assert d["by_class"][0]["class_name"] == "Class A" and len(d["recent"]) == 3
    assert {x["method"] for x in d["methods"]} == {"cash", "mtn_momo"}


def test_payment_validation(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    for bad in ("-5", "0", "abc", "10.555", "", "1e999", "NaN"):
        assert pay(admin, s, bad).status_code == 422, bad
    assert pay(admin, s, "10", "paypal").status_code == 422
    assert pay(admin, s, "10", "mtn_momo").status_code == 422  # reference required
    assert pay(admin, s, "10", "bank_transfer", reference="x!").status_code == 422
    future = (date.today() + timedelta(days=3)).isoformat()
    assert pay(admin, s, "10", paid_on=future).status_code == 422
    assert pay(admin, 99999, "10").status_code == 404
    assert account(admin, s)["totals"]["paid"] == 0  # nothing was saved


def test_overpayment_needs_confirmation_and_becomes_credit(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    r = pay(admin, s, "600")
    assert r.status_code == 409 and r.j["error"]["code"] == "overpayment" if "error" in r.j else r.status_code == 409
    assert account(admin, s)["totals"]["paid"] == 0
    ok = pay(admin, s, "600", allow_overpayment=True)
    assert ok.status_code == 201 and ok.j["payment"]["credit_added"] == 100
    a = account(admin, s)
    assert a["totals"]["status"] == "overpaid" and a["totals"]["credit"] == 100 and a["totals"]["balance"] == 0
    # a new charge is automatically settled from the credit
    due = admin.post("/api/fees/dues", {"title": "Trip", "term_id": school["term"], "amount": "60", "student_ids": [s]})
    assert due.status_code == 201
    a = account(admin, s)
    assert a["totals"]["credit"] == 40 and a["totals"]["balance"] == 0 and a["totals"]["expected"] == 560


def test_duplicates_are_blocked(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    assert pay(admin, s, "50", "mtn_momo", reference="TX-1001").status_code == 201
    dup = pay(admin, school["students"][1], "50", "mtn_momo", reference="tx-1001")
    assert dup.status_code == 409  # same reference, case-insensitive
    assert pay(admin, school["students"][1], "50", "telecel_cash", reference="TX-1001").status_code == 201  # other network is another number space
    # identical cash payment seconds apart needs explicit confirmation
    assert pay(admin, s, "20").status_code == 201
    again = pay(admin, s, "20")
    assert again.status_code == 409
    assert pay(admin, s, "20", confirm_duplicate=True).status_code == 201
    # a double-clicked submit (same key) returns the first payment instead of charging twice
    k = pay(admin, school["students"][2], "30", idempotency_key="abc-123")
    k2 = pay(admin, school["students"][2], "30", idempotency_key="abc-123")
    assert k.status_code == 201 and k2.status_code == 200 and k2.j["replayed"] and k2.j["payment"]["id"] == k.j["payment"]["id"]
    assert account(admin, school["students"][2])["totals"]["paid"] == 30
    assert pay(admin, school["students"][3], "30", idempotency_key="abc-123").status_code == 409


def test_reversal_and_correction(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    p = pay(admin, s, "500", "bank_transfer", reference="BANK-77").j["payment"]
    assert account(admin, s)["totals"]["status"] == "fully_paid"
    assert admin.post(f"/api/fees/payments/{p['id']}/reverse", {"reason": "ab"}).status_code == 422
    assert admin.post(f"/api/fees/payments/{p['id']}/reverse", {"reason": "Entered against the wrong student"}).status_code == 200
    t = account(admin, s)["totals"]
    assert t["paid"] == 0 and t["balance"] == 500 and t["status"] == "unpaid"
    assert admin.post(f"/api/fees/payments/{p['id']}/reverse", {"reason": "Entered against the wrong student"}).status_code == 409
    # the reversed payment is kept as history, flagged on its receipt, and its reference can be used again
    doc = admin.get(f"/api/fees/payments/{p['id']}/receipt").j["report"]
    assert doc["payment"]["status"] == "reversed" and any("REVERSED" in (b.get("title") or "") for b in doc["blocks"])
    assert pay(admin, school["students"][1], "500", "bank_transfer", reference="BANK-77").status_code == 201
    hist = account(admin, s)["payments"]
    assert len(hist) == 1 and hist[0]["status"] == "reversed" and hist[0]["reverse_reason"]
    assert any(a["action"] == "payment.reverse" for a in account(admin, s)["audit"])
    # reversed money no longer counts in reports
    d = admin.get("/api/fees/dashboard").j["totals"]
    assert d["collected"] == 500


def test_waiver_and_cancelled_charge(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    cid = account(admin, s)["charges"][0]["charge_id"]
    assert admin.post("/api/fees/adjustments", {"charge_id": cid, "kind": "waiver", "amount": "600", "reason": "Scholarship award"}).status_code == 422
    assert admin.post("/api/fees/adjustments", {"charge_id": cid, "kind": "waiver", "amount": "100", "reason": ""}).status_code == 422
    r = admin.post("/api/fees/adjustments", {"charge_id": cid, "kind": "scholarship", "amount": "500", "reason": "Full scholarship"})
    assert r.status_code == 201
    assert account(admin, s)["totals"]["status"] == "fully_paid"  # nothing left to pay
    assert admin.post(f"/api/fees/adjustments/{r.j['id']}/cancel").status_code == 200
    assert account(admin, s)["totals"]["balance"] == 500
    assert admin.post(f"/api/fees/charges/{cid}/cancel", {"reason": "Charged by mistake"}).status_code == 200
    assert account(admin, s)["totals"]["status"] == "none"


def test_due_edit_keeps_charges_that_have_payments(admin, school):
    s1, s2 = school["students"][:2]
    d = admin.post("/api/fees/dues", {"title": "Excursion", "term_id": school["term"], "amount": "100", "due_date": (date.today() + timedelta(days=10)).isoformat(), "class_id": school["class"]["A"]})
    assert d.status_code == 201 and d.j["assigned"] == 4
    did = d.j["id"]
    assert admin.post(f"/api/fees/dues/{did}/assign", {"class_id": school["class"]["A"]}).j["assigned"] == 0
    pay(admin, s1, "40")
    r = admin.put(f"/api/fees/dues/{did}", {"amount": "150"})
    assert r.j["changed"] == 3 and r.j["kept"] == 1
    assert account(admin, s1)["totals"]["expected"] == 100 and account(admin, s2)["totals"]["expected"] == 150
    assert len(admin.get(f"/api/fees/dues/{did}/students").j["students"]) == 4


def test_student_profile_previous_terms_and_search(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    pay(admin, s, "100")
    a = account(admin, s)
    assert a["student"]["class_name"] == "Class A" and a["payments"] and a["charges"] and a["terms"]
    found = admin.get("/api/fees/students/search", q="Student 1").j["students"]
    assert found and found[0]["class_name"] == "Class A" and found[0]["balance"] == 400
    assert admin.get("/api/fees/students/search", q="T-002").j["students"][0]["full_name"] == "Student 2"
    assert admin.get("/api/fees/students/search", q="zzzz").j["students"] == []


# ------------------------------------------------------------------ outstanding, reports, receipts
def test_outstanding_filters_and_sorting(admin, school):
    fee(admin, school, "500")
    s1, s2, s3, s4 = school["students"]
    pay(admin, s1, "500"); pay(admin, s2, "100"); pay(admin, s3, "400")
    o = admin.get("/api/fees/outstanding").j
    assert o["count"] == 3 and o["total_outstanding"] == 400 + 100 + 500
    assert [x["balance"] for x in o["students"]] == [500, 400, 100]
    assert admin.get("/api/fees/outstanding", filter="none").j["count"] == 1
    assert admin.get("/api/fees/outstanding", filter="partial").j["count"] == 2
    assert admin.get("/api/fees/outstanding", q="Student 3").j["count"] == 1
    assert admin.get("/api/fees/outstanding", class_id=school["class"]["B"]).j["count"] == 0
    assert admin.get("/api/fees/outstanding", sort="name", dir="asc").j["students"][0]["full_name"] == "Student 2"
    x = admin.get("/api/fees/outstanding", format="xlsx")
    assert x.status_code == 200 and x.data[:2] == b"PK"


def test_receipt_content_and_pdf(admin, school):
    fee(admin, school, "500")
    s = school["students"][0]
    p = pay(admin, s, "125", "telecel_cash", reference="TC-9", note="First instalment").j["payment"]
    doc = admin.get(f"/api/fees/payments/{p['id']}/receipt").j["report"]
    text = str(doc["blocks"])
    for needle in (p["receipt_no"], "Student 1", "T-001", "Class A", "Telecel Cash", "TC-9", "GH₵ 500.00", "GH₵ 375.00", "System Admin", "2026/2027", "Term 1"):
        assert needle in text, needle
    assert doc["school"]["name"] == "Test School"
    pdf = admin.get(f"/api/fees/payments/{p['id']}/receipt", format="pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF"
    assert admin.get("/api/fees/payments", q=p["receipt_no"]).j["total"] == 1
    # receipt numbers never repeat
    p2 = pay(admin, s, "50").j["payment"]
    assert p2["receipt_no"] != p["receipt_no"]


def test_reports_match_the_payments(admin, school):
    fee(admin, school, "500")
    fee(admin, school, "100", cat="ICT Fees")
    s1, s2 = school["students"][:2]
    pay(admin, s1, "300"); pay(admin, s2, "120", "mtn_momo", reference="M-1")
    def rows_of(kind, **q):
        doc = admin.get(f"/api/fees/reports/{kind}", **q).j["report"]
        return next(b for b in doc["blocks"] if b["type"] == "table")["rows"]
    assert sum(r["total"] for r in rows_of("daily")) == 420
    assert sum(r["total"] for r in rows_of("monthly")) == 420 and sum(r["total"] for r in rows_of("weekly")) == 420
    assert sum(r["total"] for r in rows_of("termly")) == 420 and sum(r["total"] for r in rows_of("yearly")) == 420
    assert {r["period"]: r["total"] for r in rows_of("methods")} == {"Cash": 300, "MTN Mobile Money": 120}
    assert rows_of("methods", method="cash")[0]["total"] == 300
    assert rows_of("daily", date_from=(date.today() + timedelta(days=1)).isoformat()) == []
    bc = rows_of("by_class")
    assert bc[0]["expected"] == 2400 and bc[0]["collected"] == 420 and bc[0]["outstanding"] == 1980
    cat = {r["cat"]: r for r in rows_of("by_category")}
    assert cat["Tuition Fees"]["collected"] == 420 - 0 or cat["Tuition Fees"]["collected"] > 0
    assert sum(r["collected"] for r in cat.values()) == 420
    assert len(rows_of("unpaid")) == 2 and len(rows_of("partial")) == 2 and rows_of("fully_paid") == []
    assert len(rows_of("outstanding")) == 4
    for fmt, magic in (("pdf", b"%PDF"), ("xlsx", b"PK"), ("csv", b"\xef\xbb\xbf")):
        r = admin.get("/api/fees/reports/daily", format=fmt)
        assert r.status_code == 200 and r.data[:len(magic)] == magic, fmt
    assert admin.get("/api/fees/reports/nope").status_code == 404
    assert admin.get("/api/fees/reports/daily", date_from="2026-05-01", date_to="2026-04-01").status_code == 422
    assert admin.get("/api/fees/payments/export", format="xlsx").data[:2] == b"PK"


def test_command_centre_shows_school_totals_only_to_authorised_users(admin, school):
    fee(admin, school, "500")
    pay(admin, school["students"][0], "250")
    f = admin.get("/api/command/overview").j["fees"]
    assert f["expected"] == 2000 and f["collected"] == 250 and f["outstanding"] == 1750 and f["percent"] == 12.5
    assert f["classes"][0]["class_name"] == "Class A" and "students" not in str(f)
    head, _ = make_teacher(__import__("flask").current_app if False else school["tA"].c.application, admin, "h.ead", "Head Teach", role="headteacher")
    assert head.get("/api/command/overview").j["fees"] is None


# ------------------------------------------------------------------ access control
FEE_GETS = ["/api/fees/meta", "/api/fees/dashboard", "/api/fees/structures", "/api/fees/dues", "/api/fees/payments", "/api/fees/outstanding", "/api/fees/audit",
            "/api/fees/students/search?q=a", "/api/fees/students/{sid}/account", "/api/fees/payments/{pid}/receipt", "/api/fees/payments/{pid}/receipt?format=pdf",
            "/api/fees/reports/daily", "/api/fees/payments/export?format=csv", "/api/fees/dues/1/students"]


def test_teachers_and_visitors_cannot_reach_any_financial_endpoint(app, admin, school):
    fee(admin, school, "500")
    pid = pay(admin, school["students"][0], "100").j["payment"]["id"]
    sid = school["students"][0]
    teacher = school["tA"]
    anon = new_client(app); anon.get("/api/auth/me")
    for who, codes in ((teacher, (403,)), (anon, (401,))):
        for url in FEE_GETS:
            path, _, qs = url.format(sid=sid, pid=pid).partition("?")
            r = who.get(path, **dict(x.split("=") for x in qs.split("&") if x))
            assert r.status_code in codes, (url, r.status_code)
            assert b"Student 1" not in r.data and b"500" not in r.data
        for method, url, data in (("post", "/api/fees/payments", {"student_id": sid, "amount": "10", "method": "cash"}), ("post", "/api/fees/structures", {"amount": "1"}),
                                  ("post", "/api/fees/categories", {"name": "Hack"}), ("post", "/api/fees/dues", {"title": "x"}), ("post", f"/api/fees/payments/{pid}/reverse", {"reason": "no way"}),
                                  ("post", "/api/fees/adjustments", {"charge_id": 1}), ("put", "/api/fees/structures/1", {"amount": "1"}), ("post", "/api/fees/charges/1/cancel", {"reason": "nothing"})):
            r = getattr(who, method)(url, data)
            assert r.status_code in codes, (url, r.status_code)
    assert teacher.get("/api/command/overview").status_code == 403  # a teacher cannot even open the command centre
    assert admin.get("/api/fees/payments").j["total"] == 1  # and nothing was changed by those attempts
    assert "fees.view" not in teacher.get("/api/auth/me").j["user"]["permissions"]


def test_view_only_role_can_read_but_not_change(app, admin, school):
    fee(admin, school, "500")
    roles = admin.post("/api/roles", {"name": "bursar_view", "label": "Bursar (view)", "description": "x", "permissions": ["fees.view"]})
    assert roles.status_code in (200, 201), roles.j
    rid = roles.j.get("role", {}).get("id") or next(r["id"] for r in admin.get("/api/roles").j["roles"] if r["name"] == "bursar_view")
    u = admin.post("/api/users", {"username": "bursar.v", "full_name": "Bursar V", "role_id": rid, "password": "Temp#Pass2026x"})
    assert u.status_code in (200, 201), u.j
    c = new_client(app)
    assert c.login("bursar.v", "Temp#Pass2026x").status_code == 200
    c.post("/api/auth/change-password", {"current_password": "Temp#Pass2026x", "new_password": "Bursar#Pass2026x"})
    c = new_client(app)
    assert c.login("bursar.v", "Bursar#Pass2026x").status_code == 200
    assert c.get("/api/fees/dashboard").status_code == 200
    assert pay(c, school["students"][0], "10").status_code == 403
    assert c.post("/api/fees/structures", {"amount": "1"}).status_code == 403


def test_data_persists_across_app_restart(app, admin, school, tmp_path):
    fee(admin, school, "500")
    pay(admin, school["students"][0], "200")
    from smsapp import create_app
    again = create_app({"TESTING": True})
    c = new_client(again)
    c.get("/api/auth/me")
    assert c.login("sysadmin", "Strong#Pass2026x").status_code == 200
    assert c.get("/api/fees/payments").j["total"] == 1
    assert c.get(f"/api/fees/students/{school['students'][0]}/account").j["totals"]["paid"] == 200
