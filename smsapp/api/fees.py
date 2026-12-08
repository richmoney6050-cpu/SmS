"""Fees & Dues Management. Every route is checked on the server: fees.view to read, fees.manage to change anything."""
import re
import sqlite3
from datetime import timedelta

from flask import Blueprint, jsonify, request

from .. import fees as F
from ..audit import audit
from ..db import execute, insert, marks, row, rows, scalar, tx
from ..security import current_user, require
from ..util import ApiError, arg_int, body, like, local_now, today, utcnow_iso
from .reports import _doc, _respond

bp = Blueprint("fees", __name__, url_prefix="/api/fees")

REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/\-]{2,59}")


# ------------------------------------------------------------------ small helpers
def _text(data, key, label, required=True, max_len=200, min_len=1):
    v = data.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ApiError(422, f"{label} is required.", fields={key: f"{label} is required."})
        return None
    if not isinstance(v, str):
        raise ApiError(422, f"{label} must be text.", fields={key: "Must be text."})
    v = v.strip()
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", v):
        raise ApiError(422, f"{label} contains invalid characters.", fields={key: "Invalid characters."})
    if len(v) < min_len:
        raise ApiError(422, f"{label} must be at least {min_len} characters.", fields={key: f"At least {min_len} characters."})
    if len(v) > max_len:
        raise ApiError(422, f"{label} must be at most {max_len} characters.", fields={key: f"At most {max_len} characters."})
    return v


def _id(data, key, label, required=True):
    v = data.get(key)
    if v in (None, ""):
        if required:
            raise ApiError(422, f"{label} is required.", fields={key: f"{label} is required."})
        return None
    try:
        if isinstance(v, bool):
            raise ValueError
        return int(v)
    except (TypeError, ValueError):
        raise ApiError(422, f"{label} is invalid.", fields={key: "Invalid."})


def _term(term_id):
    t = row("SELECT t.id, t.year_id, t.name, y.name AS year_name FROM academic_terms t JOIN academic_years y ON y.id=t.year_id WHERE t.id=?", (term_id,))
    if not t:
        raise ApiError(404, "Academic term not found.")
    return t


def _student(sid):
    s = row("SELECT * FROM students WHERE id=?", (sid,))
    if not s:
        raise ApiError(404, "Student not found.")
    return s


def _category(cid, active=False):
    c = row("SELECT * FROM fee_categories WHERE id=?", (cid,))
    if not c:
        raise ApiError(404, "Fee category not found.")
    if active and not c["is_active"]:
        raise ApiError(422, "That fee category is switched off.", fields={"category_id": "Category is inactive."})
    return c


def _date_arg(name):
    v = request.args.get(name)
    return F.valid_date(v, name.replace("_", " ").capitalize()) if v else None


def _scope_args():
    """year/term/class filters from the query string. Blank means 'all'; missing means 'the current term'."""
    if "year_id" in request.args or "term_id" in request.args:
        return arg_int("year_id"), arg_int("term_id")
    d = F.default_scope()
    return d["year_id"], d["term_id"]


def _structure_json(r):
    return {**{k: r[k] for k in ("id", "category_id", "category_name", "year_id", "year_name", "term_id", "term_name", "class_id", "class_name", "due_date", "is_active", "students", "paid_students")},
            "amount": F.m(r["amount_cents"]), "collected": F.m(r["collected"]), "expected": F.m(r["expected"])}


STRUCT_SQL = (
    "SELECT fs.*, fc.name AS category_name, y.name AS year_name, t.name AS term_name, cl.name AS class_name, "
    "(SELECT COUNT(*) FROM v_charges v WHERE v.structure_id=fs.id) AS students, "
    "(SELECT COUNT(*) FROM v_charges v WHERE v.structure_id=fs.id AND v.paid_cents>=v.gross_cents-v.waived_cents) AS paid_students, "
    "IFNULL((SELECT SUM(v.gross_cents-v.waived_cents) FROM v_charges v WHERE v.structure_id=fs.id),0) AS expected, "
    "IFNULL((SELECT SUM(v.paid_cents) FROM v_charges v WHERE v.structure_id=fs.id),0) AS collected "
    "FROM fee_structures fs JOIN fee_categories fc ON fc.id=fs.category_id JOIN academic_years y ON y.id=fs.year_id "
    "JOIN academic_terms t ON t.id=fs.term_id LEFT JOIN classes cl ON cl.id=fs.class_id"
)


def _assign_structure(fs, student_ids=None):
    """Create the charge for every student in the structure's class (or the chosen students). Safe to repeat."""
    cat = row("SELECT name FROM fee_categories WHERE id=?", (fs["category_id"],))
    if student_ids is None:
        ids = F.student_ids_for(fs["class_id"])
    else:
        ids = []
        for sid in student_ids:
            _student(sid)
            cls = F.current_class(sid)
            if not cls:
                raise ApiError(422, "A chosen student is not in any class.")
            if fs["class_id"] and cls["id"] != fs["class_id"]:
                raise ApiError(422, f"This fee is set for a different class. {_student(sid)['full_name']} is in {cls['name']}.")
            ids.append(sid)
    created = skipped = 0
    touched = []
    for sid in ids:
        if F.add_charge(sid, structure=fs, description=cat["name"], category_id=fs["category_id"], year_id=fs["year_id"], term_id=fs["term_id"],
                        amount_cents=fs["amount_cents"], due_date=fs["due_date"]):
            created += 1
            touched.append(sid)
        else:
            skipped += 1
    for sid in touched:
        F.rebuild_student(sid)
    return created, skipped


def _students_list(data):
    ids = data.get("student_ids")
    if not isinstance(ids, list) or not ids:
        return None
    out = []
    for v in ids[:2000]:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            raise ApiError(422, "The student list is invalid.")
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ meta
@bp.get("/meta")
@require("fees.view")
def meta():
    return jsonify({"currency": F.CURRENCY, "methods": [{"id": k, "label": v, "needs_reference": k not in F.CASH_LIKE} for k, v in F.METHODS.items()],
                    "categories": rows("SELECT id, name, description, is_active FROM fee_categories ORDER BY name COLLATE NOCASE"),
                    "statuses": F.STATUS_LABELS, "default_scope": F.default_scope(), "can_manage": "fees.manage" in current_user()["perms"]})


# ------------------------------------------------------------------ categories
@bp.post("/categories")
@require("fees.manage")
def add_category():
    d = body()
    name = _text(d, "name", "Category name", max_len=60)
    with tx():
        if scalar("SELECT 1 FROM fee_categories WHERE name=?", (name,)):
            raise ApiError(409, "A fee category with that name already exists.", fields={"name": "Already exists."})
        cid = insert("INSERT INTO fee_categories(name, description) VALUES (?,?)", (name, _text(d, "description", "Description", False, 200)))
        F.fee_audit("category.create", "fee_category", cid, details={"name": name})
    return jsonify({"ok": True, "id": cid}), 201


@bp.put("/categories/<int:cid>")
@require("fees.manage")
def edit_category(cid):
    d = body()
    with tx():
        c = _category(cid)
        name = _text(d, "name", "Category name", max_len=60) if "name" in d else c["name"]
        if name.lower() != c["name"].lower() and scalar("SELECT 1 FROM fee_categories WHERE name=?", (name,)):
            raise ApiError(409, "A fee category with that name already exists.", fields={"name": "Already exists."})
        active = 1 if d.get("is_active", c["is_active"]) else 0
        execute("UPDATE fee_categories SET name=?, description=?, is_active=? WHERE id=?",
                (name, _text(d, "description", "Description", False, 200) if "description" in d else c["description"], active, cid))
        F.fee_audit("category.update", "fee_category", cid, details={"name": name, "is_active": active})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ fee structures
@bp.get("/structures")
@require("fees.view")
def list_structures():
    sql, args = STRUCT_SQL + " WHERE 1=1", []
    for key, col in (("year_id", "fs.year_id"), ("term_id", "fs.term_id"), ("class_id", "fs.class_id"), ("category_id", "fs.category_id")):
        v = arg_int(key)
        if v:
            sql += f" AND {col}=?"; args.append(v)
    return jsonify({"structures": [_structure_json(r) for r in rows(sql + " ORDER BY y.start_date DESC, t.start_date DESC, cl.name COLLATE NOCASE, fc.name COLLATE NOCASE", args)]})


@bp.post("/structures")
@require("fees.manage")
def add_structure():
    d = body()
    cat_id, term_id, class_id = _id(d, "category_id", "Fee category"), _id(d, "term_id", "Academic term"), _id(d, "class_id", "Class", False)
    cents = F.to_cents(d.get("amount"))
    due = F.valid_date(d["due_date"], "Deadline") if d.get("due_date") else None
    with tx():
        _category(cat_id, active=True)
        t = _term(term_id)
        if class_id and not scalar("SELECT 1 FROM classes WHERE id=?", (class_id,)):
            raise ApiError(404, "Class not found.")
        if scalar("SELECT 1 FROM fee_structures WHERE category_id=? AND term_id=? AND IFNULL(class_id,0)=?", (cat_id, term_id, class_id or 0)):
            raise ApiError(409, "That fee already exists for this class and term. Edit it instead.", code="duplicate_fee")
        fid = insert("INSERT INTO fee_structures(category_id, year_id, term_id, class_id, amount_cents, due_date, is_active, created_by) VALUES (?,?,?,?,?,?,1,?)",
                     (cat_id, t["year_id"], term_id, class_id, cents, due, current_user()["id"]))
        F.fee_audit("fee.create", "fee_structure", fid, details={"category_id": cat_id, "term_id": term_id, "class_id": class_id, "amount": F.m(cents)})
        created = skipped = 0
        if d.get("assign", True):
            created, skipped = _assign_structure(row("SELECT * FROM fee_structures WHERE id=?", (fid,)))
            F.fee_audit("fee.assign", "fee_structure", fid, details={"created": created, "skipped": skipped})
    return jsonify({"ok": True, "id": fid, "assigned": created, "skipped": skipped}), 201


@bp.put("/structures/<int:fid>")
@require("fees.manage")
def edit_structure(fid):
    """Changes the template only. Charges already given to students keep the amount they were created with."""
    d = body()
    with tx():
        fs = row("SELECT * FROM fee_structures WHERE id=?", (fid,))
        if not fs:
            raise ApiError(404, "Fee not found.")
        cents = F.to_cents(d["amount"]) if "amount" in d else fs["amount_cents"]
        due = (F.valid_date(d["due_date"], "Deadline") if d["due_date"] else None) if "due_date" in d else fs["due_date"]
        active = 1 if d.get("is_active", fs["is_active"]) else 0
        execute("UPDATE fee_structures SET amount_cents=?, due_date=?, is_active=?, updated_at=? WHERE id=?", (cents, due, active, utcnow_iso(), fid))
        F.fee_audit("fee.update", "fee_structure", fid, details={"old_amount": F.m(fs["amount_cents"]), "amount": F.m(cents), "is_active": active})
    return jsonify({"ok": True, "note": "Students who were already charged keep their original amount. The new amount applies to students assigned from now on."})


@bp.post("/structures/<int:fid>/assign")
@require("fees.manage")
def assign_structure(fid):
    d = body()
    with tx():
        fs = row("SELECT * FROM fee_structures WHERE id=?", (fid,))
        if not fs:
            raise ApiError(404, "Fee not found.")
        if not fs["is_active"]:
            raise ApiError(422, "This fee is switched off. Activate it before assigning it.")
        created, skipped = _assign_structure(fs, _students_list(d))
        F.fee_audit("fee.assign", "fee_structure", fid, details={"created": created, "skipped": skipped})
    return jsonify({"ok": True, "assigned": created, "skipped": skipped})


# ------------------------------------------------------------------ dues
DUE_SQL = (
    "SELECT d.*, fc.name AS category_name, y.name AS year_name, t.name AS term_name, "
    "(SELECT COUNT(*) FROM v_charges v WHERE v.due_id=d.id) AS students, "
    "IFNULL((SELECT SUM(v.gross_cents-v.waived_cents) FROM v_charges v WHERE v.due_id=d.id),0) AS expected, "
    "IFNULL((SELECT SUM(v.paid_cents) FROM v_charges v WHERE v.due_id=d.id),0) AS collected "
    "FROM fee_dues d LEFT JOIN fee_categories fc ON fc.id=d.category_id JOIN academic_years y ON y.id=d.year_id JOIN academic_terms t ON t.id=d.term_id"
)


def _due_json(r):
    return {"id": r["id"], "title": r["title"], "category_id": r["category_id"], "category_name": r["category_name"], "year_id": r["year_id"], "year_name": r["year_name"],
            "term_id": r["term_id"], "term_name": r["term_name"], "due_date": r["due_date"], "note": r["note"], "is_active": r["is_active"], "students": r["students"],
            "amount": F.m(r["amount_cents"]), "expected": F.m(r["expected"]), "collected": F.m(r["collected"]),
            "overdue": bool(r["due_date"] and r["due_date"] < today().isoformat() and r["expected"] > r["collected"])}


def _assign_due(due, class_id=None, student_ids=None):
    if student_ids is not None:
        ids = []
        for sid in student_ids:
            _student(sid)
            ids.append(sid)
    elif class_id:
        ids = F.student_ids_for(class_id)
    else:
        raise ApiError(422, "Choose a class or at least one student.", fields={"class_id": "Choose a class or students."})
    created = skipped = 0
    touched = []
    for sid in ids:
        if F.add_charge(sid, due=due, description=due["title"], category_id=due["category_id"], year_id=due["year_id"], term_id=due["term_id"],
                        amount_cents=due["amount_cents"], due_date=due["due_date"]):
            created += 1
            touched.append(sid)
        else:
            skipped += 1
    for sid in touched:
        F.rebuild_student(sid)
    return created, skipped


@bp.get("/dues")
@require("fees.view")
def list_dues():
    sql, args = DUE_SQL + " WHERE 1=1", []
    for key, col in (("year_id", "d.year_id"), ("term_id", "d.term_id")):
        v = arg_int(key)
        if v:
            sql += f" AND {col}=?"; args.append(v)
    return jsonify({"dues": [_due_json(r) for r in rows(sql + " ORDER BY d.id DESC", args)]})


@bp.get("/dues/<int:did>/students")
@require("fees.view")
def due_students(did):
    d = row("SELECT id, title FROM fee_dues WHERE id=?", (did,))
    if not d:
        raise ApiError(404, "Due not found.")
    data = rows("SELECT v.charge_id, v.student_id, s.full_name, s.admission_no, cl.name AS class_name, v.gross_cents, v.waived_cents, v.paid_cents "
                "FROM v_charges v JOIN students s ON s.id=v.student_id LEFT JOIN classes cl ON cl.id=v.class_id WHERE v.due_id=? ORDER BY s.full_name COLLATE NOCASE", (did,))
    return jsonify({"due": d, "students": [{"charge_id": r["charge_id"], "student_id": r["student_id"], "full_name": r["full_name"], "admission_no": r["admission_no"], "class_name": r["class_name"],
                                            "amount": F.m(r["gross_cents"]), "waived": F.m(r["waived_cents"]), "paid": F.m(r["paid_cents"]),
                                            "balance": F.m(r["gross_cents"] - r["waived_cents"] - r["paid_cents"])} for r in data]})


@bp.post("/dues")
@require("fees.manage")
def add_due():
    d = body()
    title = _text(d, "title", "Title", max_len=100)
    term_id = _id(d, "term_id", "Academic term")
    cat_id = _id(d, "category_id", "Fee category", False)
    class_id = _id(d, "class_id", "Class", False)
    students = _students_list(d)
    if not class_id and students is None:
        raise ApiError(422, "Choose a class or at least one student.", fields={"class_id": "Choose a class or students."})
    cents = F.to_cents(d.get("amount"))
    deadline = F.valid_date(d["due_date"], "Deadline") if d.get("due_date") else None
    with tx():
        t = _term(term_id)
        if cat_id:
            _category(cat_id, active=True)
        if class_id and not scalar("SELECT 1 FROM classes WHERE id=?", (class_id,)):
            raise ApiError(404, "Class not found.")
        did = insert("INSERT INTO fee_dues(title, category_id, year_id, term_id, amount_cents, due_date, note, created_by) VALUES (?,?,?,?,?,?,?,?)",
                     (title, cat_id, t["year_id"], term_id, cents, deadline, _text(d, "note", "Note", False, 300), current_user()["id"]))
        created, skipped = _assign_due(row("SELECT * FROM fee_dues WHERE id=?", (did,)), class_id, students)
        F.fee_audit("due.create", "fee_due", did, details={"title": title, "amount": F.m(cents), "assigned": created})
    return jsonify({"ok": True, "id": did, "assigned": created, "skipped": skipped}), 201


@bp.put("/dues/<int:did>")
@require("fees.manage")
def edit_due(did):
    """Title, deadline and (for charges nobody has paid towards yet) amount. Charges with payments keep their amount."""
    d = body()
    with tx():
        due = row("SELECT * FROM fee_dues WHERE id=?", (did,))
        if not due:
            raise ApiError(404, "Due not found.")
        title = _text(d, "title", "Title", max_len=100) if "title" in d else due["title"]
        deadline = (F.valid_date(d["due_date"], "Deadline") if d["due_date"] else None) if "due_date" in d else due["due_date"]
        cents = F.to_cents(d["amount"]) if "amount" in d else due["amount_cents"]
        active = 1 if d.get("is_active", due["is_active"]) else 0
        note = _text(d, "note", "Note", False, 300) if "note" in d else due["note"]
        execute("UPDATE fee_dues SET title=?, amount_cents=?, due_date=?, note=?, is_active=? WHERE id=?", (title, cents, deadline, note, active, did))
        execute("UPDATE student_charges SET due_date=?, description=? WHERE due_id=? AND status='active'", (deadline, title, did))
        changed = kept = 0
        if cents != due["amount_cents"]:
            for c in rows("SELECT c.id, c.student_id, c.amount_cents, (SELECT IFNULL(SUM(a.amount_cents),0) FROM payment_allocations a WHERE a.charge_id=c.id) AS paid "
                          "FROM student_charges c WHERE c.due_id=? AND c.status='active'", (did,)):
                if c["paid"] > 0:
                    kept += 1
                    continue
                execute("UPDATE student_charges SET amount_cents=? WHERE id=?", (cents, c["id"]))
                F.rebuild_student(c["student_id"])
                changed += 1
        F.fee_audit("due.update", "fee_due", did, details={"title": title, "old_amount": F.m(due["amount_cents"]), "amount": F.m(cents), "charges_changed": changed, "charges_kept": kept})
    return jsonify({"ok": True, "changed": changed, "kept": kept})


@bp.post("/dues/<int:did>/assign")
@require("fees.manage")
def assign_due(did):
    d = body()
    with tx():
        due = row("SELECT * FROM fee_dues WHERE id=?", (did,))
        if not due:
            raise ApiError(404, "Due not found.")
        if not due["is_active"]:
            raise ApiError(422, "This due is switched off. Activate it before assigning it.")
        created, skipped = _assign_due(due, _id(d, "class_id", "Class", False), _students_list(d))
        F.fee_audit("due.assign", "fee_due", did, details={"created": created, "skipped": skipped})
    return jsonify({"ok": True, "assigned": created, "skipped": skipped})


@bp.post("/charges/<int:cid>/cancel")
@require("fees.manage")
def cancel_charge(cid):
    d = body()
    reason = _text(d, "reason", "Reason", max_len=200, min_len=5)
    with tx():
        c = row("SELECT * FROM student_charges WHERE id=?", (cid,))
        if not c or c["status"] != "active":
            raise ApiError(404, "Charge not found.")
        execute("UPDATE student_charges SET status='cancelled', cancel_reason=? WHERE id=?", (reason, cid))
        F.rebuild_student(c["student_id"])
        F.fee_audit("charge.cancel", "charge", cid, c["student_id"], {"description": c["description"], "amount": F.m(c["amount_cents"]), "reason": reason})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ discounts and waivers
@bp.post("/adjustments")
@require("fees.manage")
def add_adjustment():
    d = body()
    charge_id = _id(d, "charge_id", "Fee")
    kind = d.get("kind")
    if kind not in ("discount", "waiver", "scholarship"):
        raise ApiError(422, "Choose discount, waiver or scholarship.", fields={"kind": "Choose a type."})
    cents = F.to_cents(d.get("amount"))
    reason = _text(d, "reason", "Reason", max_len=200, min_len=5)
    u = current_user()
    with tx():
        c = row("SELECT * FROM v_charges WHERE charge_id=?", (charge_id,))
        if not c:
            raise ApiError(404, "Fee not found.")
        if cents > c["gross_cents"] - c["waived_cents"]:
            raise ApiError(422, f"The reduction cannot be more than what is still charged ({F.money(c['gross_cents'] - c['waived_cents'])}).", fields={"amount": "Too large."})
        aid = insert("INSERT INTO fee_adjustments(student_id, charge_id, kind, amount_cents, reason, created_by, created_by_name) VALUES (?,?,?,?,?,?,?)",
                     (c["student_id"], charge_id, kind, cents, reason, u["id"], u["full_name"]))
        F.rebuild_student(c["student_id"])
        F.fee_audit("adjustment.create", "adjustment", aid, c["student_id"], {"kind": kind, "amount": F.m(cents), "charge": c["description"], "reason": reason})
    return jsonify({"ok": True, "id": aid}), 201


@bp.post("/adjustments/<int:aid>/cancel")
@require("fees.manage")
def cancel_adjustment(aid):
    with tx():
        a = row("SELECT * FROM fee_adjustments WHERE id=?", (aid,))
        if not a or a["status"] != "active":
            raise ApiError(404, "Adjustment not found.")
        execute("UPDATE fee_adjustments SET status='cancelled', cancelled_at=? WHERE id=?", (utcnow_iso(), aid))
        F.rebuild_student(a["student_id"])
        F.fee_audit("adjustment.cancel", "adjustment", aid, a["student_id"], {"kind": a["kind"], "amount": F.m(a["amount_cents"])})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ students
@bp.get("/students/search")
@require("fees.view")
def search_students():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"students": []})
    data = rows("SELECT s.id, s.full_name, s.admission_no, s.status FROM students s WHERE s.status!='archived' AND (s.full_name LIKE ? ESCAPE '\\' OR s.admission_no LIKE ? ESCAPE '\\') "
                "ORDER BY CASE WHEN s.admission_no=? COLLATE NOCASE THEN 0 ELSE 1 END, s.full_name COLLATE NOCASE LIMIT 15", (like(q), like(q), q))
    out = []
    for s in data:
        cls, t = F.current_class(s["id"]), F.student_totals(s["id"])
        out.append({"id": s["id"], "full_name": s["full_name"], "admission_no": s["admission_no"], "student_status": s["status"], "class_name": cls["name"] if cls else None,
                    "balance": F.m(max(0, t["balance"])), "credit": F.m(t["credit"]), "status": t["status"], "status_label": F.STATUS_LABELS[t["status"]]})
    return jsonify({"students": out})


def _charge_json(c):
    net = c["gross_cents"] - c["waived_cents"]
    return {"charge_id": c["charge_id"], "description": c["description"], "category_id": c["category_id"], "category_name": c.get("category_name"), "year_id": c["year_id"], "year_name": c.get("year_name"),
            "term_id": c["term_id"], "term_name": c.get("term_name"), "class_name": c.get("class_name"), "due_date": c["due_date"], "kind": "due" if c["due_id"] else "fee",
            "amount": F.m(c["gross_cents"]), "waived": F.m(c["waived_cents"]), "net": F.m(net), "paid": F.m(c["paid_cents"]), "balance": F.m(net - c["paid_cents"]),
            "overdue": bool(c["due_date"] and c["due_date"] < today().isoformat() and net > c["paid_cents"])}


def payment_json(p):
    return {"id": p["id"], "receipt_no": p["receipt_no"], "student_id": p["student_id"], "full_name": p.get("full_name"), "admission_no": p.get("admission_no"), "class_name": p.get("class_name"),
            "year_name": p.get("year_name"), "term_name": p.get("term_name"), "amount": F.m(p["amount_cents"]), "method": p["method"], "method_label": F.METHODS.get(p["method"], p["method"]),
            "reference": p["reference"], "paid_on": p["paid_on"], "note": p["note"], "balance_before": F.m(p["balance_before_cents"]), "balance_after": F.m(p["balance_after_cents"]),
            "status": p["status"], "recorded_by": p["recorded_by_name"], "created_at": p["created_at"], "credit_added": F.m(p.get("credit_cents") or 0),
            "reversed_at": p.get("reversed_at"), "reversed_by": p.get("reversed_by_name"), "reverse_reason": p.get("reverse_reason")}


PAY_SQL = (
    "SELECT p.*, s.full_name, s.admission_no, cl.name AS class_name, y.name AS year_name, t.name AS term_name, "
    "IFNULL((SELECT SUM(amount_cents) FROM student_credits sc WHERE sc.payment_id=p.id),0) AS credit_cents, "
    "r.reversed_at, r.reversed_by_name, r.reason AS reverse_reason "
    "FROM payments p JOIN students s ON s.id=p.student_id LEFT JOIN classes cl ON cl.id=p.class_id LEFT JOIN academic_years y ON y.id=p.year_id "
    "LEFT JOIN academic_terms t ON t.id=p.term_id LEFT JOIN payment_reversals r ON r.payment_id=p.id"
)


@bp.get("/students/<int:sid>/account")
@require("fees.view")
def student_account(sid):
    s = _student(sid)
    year_id, term_id = (arg_int("year_id"), arg_int("term_id")) if ("year_id" in request.args or "term_id" in request.args) else (None, None)
    cls = F.current_class(sid)
    charges = rows(
        "SELECT v.*, fc.name AS category_name, y.name AS year_name, t.name AS term_name, cl.name AS class_name FROM v_charges v "
        "LEFT JOIN fee_categories fc ON fc.id=v.category_id JOIN academic_years y ON y.id=v.year_id JOIN academic_terms t ON t.id=v.term_id LEFT JOIN classes cl ON cl.id=v.class_id "
        "WHERE v.student_id=? ORDER BY y.start_date DESC, t.start_date DESC, v.charge_id", (sid,))
    cur = F.default_scope()
    cur_term = row("SELECT start_date FROM academic_terms WHERE id=?", (cur["term_id"],)) if cur["term_id"] else None
    prev = [c for c in charges if cur_term and scalar("SELECT start_date FROM academic_terms WHERE id=?", (c["term_id"],)) < cur_term["start_date"] and c["gross_cents"] - c["waived_cents"] > c["paid_cents"]]
    by_term = {}
    for c in charges:
        k = (c["year_id"], c["term_id"])
        e = by_term.setdefault(k, {"year_name": c["year_name"], "term_name": c["term_name"], "year_id": c["year_id"], "term_id": c["term_id"], "net": 0, "paid": 0})
        e["net"] += c["gross_cents"] - c["waived_cents"]
        e["paid"] += c["paid_cents"]
    pays = rows(PAY_SQL + " WHERE p.student_id=? ORDER BY p.paid_on DESC, p.id DESC", (sid,))
    adjs = rows("SELECT a.*, c.description FROM fee_adjustments a JOIN student_charges c ON c.id=a.charge_id WHERE a.student_id=? ORDER BY a.id DESC", (sid,))
    scoped = F.student_totals(sid, year_id, term_id)
    allt = F.student_totals(sid)
    tot = lambda t: {"gross": F.m(t["gross"]), "waived": F.m(t["waived"]), "expected": F.m(t["net"]), "paid": F.m(t["paid"]), "balance": F.m(max(0, t["balance"])),
                     "credit": F.m(t["credit"]), "percent": t["percent"], "status": t["status"], "status_label": F.STATUS_LABELS[t["status"]]}
    audit_rows = rows("SELECT actor_name, action, details, created_at FROM fee_audit_logs WHERE student_id=? ORDER BY id DESC LIMIT 25", (sid,))
    return jsonify({
        "student": {"id": s["id"], "full_name": s["full_name"], "admission_no": s["admission_no"], "gender": s["gender"], "status": s["status"], "guardian_name": s["guardian_name"],
                    "guardian_contact": s["guardian_contact"], "class_id": cls["id"] if cls else None, "class_name": cls["name"] if cls else None},
        "totals": tot(scoped), "overall": tot(allt),
        "previous_outstanding": F.m(sum(c["gross_cents"] - c["waived_cents"] - c["paid_cents"] for c in prev)),
        "charges": [_charge_json(c) for c in charges if (not year_id or c["year_id"] == year_id) and (not term_id or c["term_id"] == term_id)],
        "terms": [{"year_name": e["year_name"], "term_name": e["term_name"], "year_id": e["year_id"], "term_id": e["term_id"], "expected": F.m(e["net"]), "paid": F.m(e["paid"]), "balance": F.m(e["net"] - e["paid"])} for e in by_term.values()],
        "payments": [payment_json(p) for p in pays],
        "adjustments": [{"id": a["id"], "kind": a["kind"], "amount": F.m(a["amount_cents"]), "reason": a["reason"], "status": a["status"], "description": a["description"],
                         "created_by": a["created_by_name"], "created_at": a["created_at"]} for a in adjs],
        "audit": audit_rows,
    })


# ------------------------------------------------------------------ payments
@bp.post("/payments")
@require("fees.manage")
def record_payment():
    d = body()
    sid = _id(d, "student_id", "Student")
    cents = F.to_cents(d.get("amount"))
    method = d.get("method")
    if method not in F.METHODS:
        raise ApiError(422, "Choose how the money was paid.", fields={"method": "Choose a payment method."})
    reference = _text(d, "reference", "Transaction reference", required=False, max_len=60)
    if method not in F.CASH_LIKE and not reference:
        raise ApiError(422, f"Enter the {F.METHODS[method]} transaction reference.", fields={"reference": "Transaction reference is required."})
    if reference and not REF_RE.fullmatch(reference):
        raise ApiError(422, "The transaction reference may only contain letters, numbers and - _ . /", fields={"reference": "Use letters, numbers and - _ . / only (3 to 60 characters)."})
    paid_on = F.valid_date(d.get("paid_on") or today().isoformat(), "Payment date", not_future=True)
    note = _text(d, "note", "Note", False, 300)
    key = _text(d, "idempotency_key", "Submission key", False, 64)
    term_id = _id(d, "term_id", "Academic term", False)
    allow_over = bool(d.get("allow_overpayment"))
    allow_dup = bool(d.get("confirm_duplicate"))
    u = current_user()
    try:
        with tx():
            if key:  # the same form submitted twice (double click, retry on a slow network) returns the first payment
                prior = row("SELECT id, student_id, amount_cents FROM payments WHERE idem_key=?", (key,))
                if prior:
                    if prior["student_id"] != sid or prior["amount_cents"] != cents:
                        raise ApiError(409, "This submission key was already used for a different payment.", code="key_conflict")
                    return jsonify({"ok": True, "replayed": True, "payment": payment_json(row(PAY_SQL + " WHERE p.id=?", (prior["id"],)))}), 200
            s = _student(sid)
            if s["status"] == "archived":
                raise ApiError(422, "This student record is archived.")
            term = _term(term_id) if term_id else None
            if term is None:
                cur = F.default_scope()
                term = _term(cur["term_id"]) if cur["term_id"] else None
            before = F.outstanding_balance(sid)
            if cents > before and not allow_over:
                excess = cents - before
                raise ApiError(409, f"{F.money(cents)} is more than the outstanding balance of {F.money(before)}. The extra {F.money(excess)} would be kept as credit. "
                                    "Confirm the overpayment to continue.", code="overpayment")
            if not allow_dup and scalar("SELECT 1 FROM payments WHERE student_id=? AND amount_cents=? AND method=? AND paid_on=? AND status='valid' "
                                        "AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-90 seconds')", (sid, cents, method, paid_on)):
                raise ApiError(409, "An identical payment was recorded for this student a moment ago. If this is a second, separate payment, confirm it.", code="possible_duplicate")
            if reference and scalar("SELECT 1 FROM payments WHERE method=? AND reference=? COLLATE NOCASE AND status='valid'", (method, reference)):
                raise ApiError(409, "That transaction reference has already been recorded.", code="duplicate_reference", fields={"reference": "Already recorded."})
            cls = F.current_class(sid)
            after = max(0, before - cents)
            pid = insert(
                "INSERT INTO payments(receipt_no, student_id, amount_cents, method, reference, paid_on, note, year_id, term_id, class_id, balance_before_cents, balance_after_cents, idem_key, recorded_by, recorded_by_name, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (F.next_receipt_no(int(paid_on[:4])), sid, cents, method, reference, paid_on, note, term["year_id"] if term else None, term["id"] if term else None,
                 cls["id"] if cls else None, before, after, key, u["id"], u["full_name"], utcnow_iso()))
            receipt_no = scalar("SELECT receipt_no FROM payments WHERE id=?", (pid,))
            execute("INSERT INTO receipts(receipt_no, payment_id, issued_by) VALUES (?,?,?)", (receipt_no, pid, u["id"]))
            F.rebuild_student(sid)
            F.fee_audit("payment.record", "payment", pid, sid, {"receipt_no": receipt_no, "amount": F.m(cents), "method": method, "reference": reference, "balance_before": F.m(before), "balance_after": F.m(after),
                                                                "credit_added": F.m(max(0, cents - before))})
    except sqlite3.IntegrityError as e:
        if "uq_payment_reference" in str(e) or "payments.method" in str(e):
            raise ApiError(409, "That transaction reference has already been recorded.", code="duplicate_reference", fields={"reference": "Already recorded."})
        if "idem_key" in str(e):
            raise ApiError(409, "This payment was just submitted. Please check the payment list before trying again.", code="duplicate_submission")
        raise
    return jsonify({"ok": True, "replayed": False, "payment": payment_json(row(PAY_SQL + " WHERE p.id=?", (pid,)))}), 201


def _payment_filters():
    sql, args = " WHERE 1=1", []
    q = (request.args.get("q") or "").strip()
    if q:
        sql += " AND (s.full_name LIKE ? ESCAPE '\\' OR s.admission_no LIKE ? ESCAPE '\\' OR p.receipt_no LIKE ? ESCAPE '\\' OR p.reference LIKE ? ESCAPE '\\')"
        args += [like(q)] * 4
    for key, col in (("class_id", "p.class_id"), ("year_id", "p.year_id"), ("term_id", "p.term_id")):
        v = arg_int(key)
        if v:
            sql += f" AND {col}=?"; args.append(v)
    if request.args.get("method") in F.METHODS:
        sql += " AND p.method=?"; args.append(request.args["method"])
    if request.args.get("status") in ("valid", "reversed"):
        sql += " AND p.status=?"; args.append(request.args["status"])
    for name, op in (("date_from", ">="), ("date_to", "<=")):
        v = _date_arg(name)
        if v:
            sql += f" AND p.paid_on {op} ?"; args.append(v)
    return sql, args


@bp.get("/payments")
@require("fees.view")
def list_payments():
    sql, args = _payment_filters()
    page, limit = max(1, arg_int("page", 1)), min(100, max(1, arg_int("limit", 25)))
    total = scalar("SELECT COUNT(*) FROM payments p JOIN students s ON s.id=p.student_id" + sql, args, 0)
    sums = row("SELECT IFNULL(SUM(CASE WHEN p.status='valid' THEN p.amount_cents END),0) AS total FROM payments p JOIN students s ON s.id=p.student_id" + sql, args)
    data = rows(PAY_SQL + sql + " ORDER BY p.paid_on DESC, p.id DESC LIMIT ? OFFSET ?", [*args, limit, (page - 1) * limit])
    return jsonify({"payments": [payment_json(p) for p in data], "total": total, "page": page, "pages": max(1, -(-total // limit)), "sum": F.m(sums["total"])})


def _payment(pid):
    p = row(PAY_SQL + " WHERE p.id=?", (pid,))
    if not p:
        raise ApiError(404, "Payment not found.")
    return p


def receipt_doc(pid) -> dict:
    p = _payment(pid)
    allocs = rows("SELECT c.description, y.name AS year_name, t.name AS term_name, a.amount_cents FROM payment_allocations a JOIN student_charges c ON c.id=a.charge_id "
                  "JOIN academic_years y ON y.id=c.year_id JOIN academic_terms t ON t.id=c.term_id WHERE a.payment_id=? ORDER BY a.id", (pid,))
    credit = p["credit_cents"]
    pj = payment_json(p)
    blocks = [
        {"type": "kv", "title": "Receipt", "items": [["Receipt number", p["receipt_no"]], ["Payment date", p["paid_on"]], ["Status", "REVERSED" if p["status"] == "reversed" else "Valid"]]},
        {"type": "kv", "title": "Student", "items": [["Student name", p["full_name"]], ["Student ID", p["admission_no"]], ["Class", p["class_name"] or "-"],
                                                      ["Academic year", p["year_name"] or "-"], ["Academic term", p["term_name"] or "-"]]},
        {"type": "stats", "title": "Amounts", "items": [{"label": "Previous balance", "value": F.money(p["balance_before_cents"])}, {"label": "Amount received", "value": F.money(p["amount_cents"])},
                                                          {"label": "Remaining balance", "value": F.money(p["balance_after_cents"])}]},
        {"type": "kv", "title": "Payment details", "items": [["Payment method", F.METHODS[p["method"]]], ["Transaction reference", p["reference"] or "-"], ["Note", p["note"] or "-"],
                                                                ["Recorded by", p["recorded_by_name"]], ["Recorded at", p["created_at"].replace("T", " ").replace("Z", " UTC")]]},
    ]
    if allocs:
        blocks.append({"type": "table", "title": "Applied to", "columns": [{"key": "what", "label": "Fee", "w": 3}, {"key": "when", "label": "Term", "w": 2}, {"key": "amount", "label": "Amount (GH₵)", "align": "right", "fmt": "money", "w": 1.4}],
                       "rows": [{"what": a["description"], "when": f"{a['term_name']} {a['year_name']}", "amount": F.m(a["amount_cents"])} for a in allocs]})
    if credit:
        blocks.append({"type": "text", "title": "Student credit", "text": f"{F.money(credit)} of this payment was more than the amount owed and is held as credit on the student's account."})
    if p["status"] == "reversed":
        blocks.append({"type": "text", "title": "THIS RECEIPT HAS BEEN REVERSED", "text": f"Reversed by {p['reversed_by_name']} on {(p['reversed_at'] or '')[:10]}. Reason: {p['reverse_reason']}"})
    doc = _doc("receipt", f"Payment Receipt {p['receipt_no']}", f"{p['full_name']} | {F.money(p['amount_cents'])}", blocks)
    doc["payment"] = pj
    return doc


@bp.get("/payments/<int:pid>/receipt")
@require("fees.view")
def receipt(pid):
    doc = receipt_doc(pid)
    return _respond(doc, f"receipt-{doc['payment']['receipt_no']}") if request.args.get("format") else jsonify({"report": doc})


@bp.post("/payments/<int:pid>/reverse")
@require("fees.manage")
def reverse_payment(pid):
    d = body()
    reason = _text(d, "reason", "Reason", max_len=200, min_len=5)
    u = current_user()
    with tx():
        p = row("SELECT * FROM payments WHERE id=?", (pid,))
        if not p:
            raise ApiError(404, "Payment not found.")
        if p["status"] != "valid":
            raise ApiError(409, "This payment has already been reversed.")
        execute("UPDATE payments SET status='reversed' WHERE id=?", (pid,))
        execute("INSERT INTO payment_reversals(payment_id, reason, reversed_by, reversed_by_name, reversed_at) VALUES (?,?,?,?,?)", (pid, reason, u["id"], u["full_name"], utcnow_iso()))
        F.rebuild_student(p["student_id"])
        F.fee_audit("payment.reverse", "payment", pid, p["student_id"], {"receipt_no": p["receipt_no"], "amount": F.m(p["amount_cents"]), "reason": reason})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ outstanding fees
def _col(key, label, align=None, w=1, money=False):
    c = {"key": key, "label": label, "w": w}
    if align:
        c["align"] = align
    if money:
        c.update({"align": "right", "fmt": "money"})
    return c


def _srow(r):
    return {"student_id": r["student_id"], "full_name": r["full_name"], "admission_no": r["admission_no"], "class_name": r["class_name"], "guardian_name": r["guardian_name"],
            "guardian_contact": r["guardian_contact"], "expected": F.m(r["net"]), "paid": F.m(r["paid"]), "balance": F.m(max(0, r["balance"])), "percent": r["percent"],
            "status": r["status"], "status_label": F.STATUS_LABELS[r["status"]], "last_payment": r["last_payment"], "waived": F.m(r["waived"]), "credit": F.m(r["credit"])}


def _scope_label(year_id, term_id, class_id=None):
    parts = []
    if year_id:
        parts.append(scalar("SELECT name FROM academic_years WHERE id=?", (year_id,)) or "")
    if term_id:
        parts.append(scalar("SELECT name FROM academic_terms WHERE id=?", (term_id,)) or "")
    if class_id:
        parts.append(scalar("SELECT name FROM classes WHERE id=?", (class_id,)) or "")
    return " | ".join(p for p in parts if p) or "All years and terms"


@bp.get("/outstanding")
@require("fees.view")
def outstanding():
    year_id, term_id = _scope_args()
    class_id = arg_int("class_id")
    flt = request.args.get("filter", "all")
    data = [r for r in F.student_rows(year_id, term_id, class_id, (request.args.get("q") or "").strip() or None) if r["balance"] > 0]
    if flt == "none":
        data = [r for r in data if r["paid"] == 0]
    elif flt == "partial":
        data = [r for r in data if r["paid"] > 0]
    sort = request.args.get("sort", "balance")
    desc = request.args.get("dir", "desc") != "asc"
    keyf = {"balance": lambda r: r["balance"], "name": lambda r: r["full_name"].lower(), "class": lambda r: (r["class_name"] or "").lower(), "paid": lambda r: r["paid"],
            "percent": lambda r: r["percent"] or 0}.get(sort, lambda r: r["balance"])
    data.sort(key=keyf, reverse=desc)
    out = [_srow(r) for r in data]
    if request.args.get("format"):
        doc = _doc("fees_outstanding", "Outstanding Fees", _scope_label(year_id, term_id, class_id), [
            {"type": "stats", "items": [{"label": "Students owing", "value": len(out)}, {"label": "Total outstanding", "value": F.money(sum(r["balance"] for r in data))},
                                        {"label": "No payment yet", "value": sum(1 for r in data if r["paid"] == 0)}, {"label": "Part-paid", "value": sum(1 for r in data if r["paid"] > 0)}]},
            {"type": "table", "title": "Students with unpaid balances", "empty": "No outstanding balances.", "rows": out,
             "columns": [_col("admission_no", "Student ID"), _col("full_name", "Name", w=2), _col("class_name", "Class"), _col("expected", "Expected (GH₵)", money=True), _col("paid", "Paid (GH₵)", money=True),
                         _col("balance", "Balance (GH₵)", money=True), _col("status_label", "Status"), _col("guardian_contact", "Guardian contact")]}])
        return _respond(doc, "outstanding-fees")
    return jsonify({"students": out, "total_outstanding": F.m(sum(r["balance"] for r in data)), "count": len(out)})


# ------------------------------------------------------------------ dashboard
@bp.get("/dashboard")
@require("fees.view")
def dashboard():
    year_id, term_id = _scope_args()
    tot = F.scope_totals(year_id, term_id)
    perf = F.class_performance(year_id, term_id)
    where, args = F.lines_where(year_id=year_id, term_id=term_id)
    months = rows(f"SELECT substr(l.paid_on,1,7) AS grp, SUM(l.amt) AS total FROM ({F.LINES}) l WHERE {where} GROUP BY grp ORDER BY grp DESC LIMIT 12", args)[::-1]
    methods = rows(f"SELECT l.method AS grp, SUM(l.amt) AS total FROM ({F.LINES}) l WHERE {where} GROUP BY grp ORDER BY total DESC", args)
    recent = rows(PAY_SQL + " ORDER BY p.id DESC LIMIT 10")
    credit = scalar("SELECT IFNULL(SUM(amount_cents),0) FROM student_credits", default=0)
    return jsonify({
        "scope": {"year_id": year_id, "term_id": term_id, "label": _scope_label(year_id, term_id)},
        "totals": {"expected": F.m(tot["expected"]), "collected": F.m(tot["collected"]), "outstanding": F.m(tot["outstanding"]), "waived": F.m(tot["waived"]), "percent": tot["percent"],
                   "students": tot["students"], "credit_held": F.m(credit), **tot["counts"]},
        "by_class": [{"class_name": r["class_name"], "expected": F.m(r["expected"]), "collected": F.m(r["collected"]), "outstanding": F.m(r["outstanding"]), "percent": r["percent"], "students": r["students"]} for r in perf],
        "monthly": [{"month": r["grp"], "total": F.m(r["total"])} for r in months],
        "methods": [{"method": r["grp"], "label": F.METHODS.get(r["grp"], r["grp"]), "total": F.m(r["total"])} for r in methods],
        "recent": [payment_json(p) for p in recent],
    })


# ------------------------------------------------------------------ reports
REPORTS = {
    "daily": "Daily collections", "weekly": "Weekly collections", "monthly": "Monthly collections", "termly": "Termly collections", "yearly": "Academic-year collections",
    "by_class": "Fees collected by class", "by_category": "Fees collected by category", "outstanding": "Outstanding fees", "fully_paid": "Fully paid students",
    "partial": "Partially paid students", "unpaid": "Unpaid students", "methods": "Payment methods",
}


@bp.get("/reports/<kind>")
@require("fees.view")
def report(kind):
    if kind not in REPORTS:
        raise ApiError(404, "Unknown report.")
    year_id, term_id = (arg_int("year_id"), arg_int("term_id"))
    class_id, method = arg_int("class_id"), (request.args.get("method") if request.args.get("method") in F.METHODS else None)
    dfrom, dto = _date_arg("date_from"), _date_arg("date_to")
    if dfrom and dto and dfrom > dto:
        raise ApiError(422, "The start date must be before the end date.")
    filt = dict(year_id=year_id, term_id=term_id, class_id=class_id, date_from=dfrom, date_to=dto, method=method)
    sub = _scope_label(year_id, term_id, class_id) + (f" | {dfrom or 'start'} to {dto or 'today'}" if dfrom or dto else "") + (f" | {F.METHODS[method]}" if method else "")
    blocks = []
    if kind in ("daily", "weekly", "monthly", "termly", "yearly", "methods"):
        grp = {"daily": "l.paid_on", "weekly": "date(l.paid_on,'weekday 0','-6 days')", "monthly": "substr(l.paid_on,1,7)", "termly": "IFNULL(l.term_id,0)",
               "yearly": "IFNULL(l.year_id,0)", "methods": "l.method"}[kind]
        data = F.collections(grp, **filt)
        names = {}
        if kind == "termly":
            names = {r["id"]: f"{r['name']} {r['year_name']}" for r in rows("SELECT t.id, t.name, y.name AS year_name FROM academic_terms t JOIN academic_years y ON y.id=t.year_id")}
        elif kind == "yearly":
            names = {r["id"]: r["name"] for r in rows("SELECT id, name FROM academic_years")}
        elif kind == "methods":
            names = dict(F.METHODS)
        label = {"daily": "Date", "weekly": "Week starting (Monday)", "monthly": "Month", "termly": "Term", "yearly": "Academic year", "methods": "Payment method"}[kind]
        total = sum(r["total"] for r in data)
        trows = [{"period": names.get(r["grp"], "Unassigned") if names else r["grp"], "payments": r["payments"], "total": F.m(r["total"]),
                  "share": round(100 * r["total"] / total, 1) if total else None} for r in data]
        blocks = [{"type": "stats", "items": [{"label": "Total collected", "value": F.money(total)}, {"label": "Payments", "value": scalar("SELECT COUNT(DISTINCT l.pid) FROM (" + F.LINES + ") l WHERE " + F.lines_where(**filt)[0], F.lines_where(**filt)[1], 0)},
                                              {"label": "Periods", "value": len(trows)}]},
                  {"type": "table", "title": REPORTS[kind], "empty": "No payments in this selection.", "rows": trows,
                   "columns": [_col("period", label, w=2), _col("payments", "Payments", "right"), _col("total", "Collected (GH₵)", money=True, w=1.5), _col("share", "Share (%)", "right")],
                   "note": "Reversed payments are not counted. Termly and yearly figures group money by the fee it settled."}]
    elif kind == "by_class":
        data = F.class_performance(year_id, term_id)
        if class_id:
            data = [r for r in data if r["class_id"] == class_id]
        blocks = [{"type": "stats", "items": [{"label": "Expected", "value": F.money(sum(r["expected"] for r in data))}, {"label": "Collected", "value": F.money(sum(r["collected"] for r in data))},
                                              {"label": "Outstanding", "value": F.money(sum(r["outstanding"] for r in data))}]},
                  {"type": "table", "title": REPORTS[kind], "empty": "No fees have been assigned yet.", "rows": [{"class_name": r["class_name"], "students": r["students"], "expected": F.m(r["expected"]), "collected": F.m(r["collected"]),
                                                                                                           "outstanding": F.m(r["outstanding"]), "percent": r["percent"]} for r in data],
                   "columns": [_col("class_name", "Class", w=1.5), _col("students", "Students", "right"), _col("expected", "Expected (GH₵)", money=True), _col("collected", "Collected (GH₵)", money=True),
                               _col("outstanding", "Outstanding (GH₵)", money=True), _col("percent", "Collected (%)", "right")]}]
    elif kind == "by_category":
        sql, args = F._scope_sql(year_id, term_id, class_id)
        data = rows("SELECT IFNULL(fc.name,'Uncategorised') AS cat, SUM(c.gross_cents-c.waived_cents) AS expected, SUM(c.paid_cents) AS collected, COUNT(DISTINCT c.student_id) AS students "
                    f"FROM v_charges c LEFT JOIN fee_categories fc ON fc.id=c.category_id WHERE 1=1{sql} GROUP BY c.category_id ORDER BY fc.name COLLATE NOCASE", args)
        blocks = [{"type": "table", "title": REPORTS[kind], "empty": "No fees have been assigned yet.", "rows": [{"cat": r["cat"], "students": r["students"], "expected": F.m(r["expected"]), "collected": F.m(r["collected"]),
                                                                                                                 "outstanding": F.m(max(0, r["expected"] - r["collected"])), "percent": round(100 * r["collected"] / r["expected"], 1) if r["expected"] else None} for r in data],
                   "columns": [_col("cat", "Category", w=2), _col("students", "Students", "right"), _col("expected", "Expected (GH₵)", money=True), _col("collected", "Collected (GH₵)", money=True),
                               _col("outstanding", "Outstanding (GH₵)", money=True), _col("percent", "Collected (%)", "right")]}]
    else:
        data = F.student_rows(year_id, term_id, class_id)
        want = {"outstanding": lambda r: r["balance"] > 0, "fully_paid": lambda r: r["status"] in ("fully_paid", "overpaid"), "partial": lambda r: r["status"] == "partial", "unpaid": lambda r: r["status"] == "unpaid"}[kind]
        data = sorted([r for r in data if want(r)], key=lambda r: (r["class_name"] or "", r["full_name"].lower()))
        out = [_srow(r) for r in data]
        blocks = [{"type": "stats", "items": [{"label": "Students", "value": len(out)}, {"label": "Expected", "value": F.money(sum(r["net"] for r in data))}, {"label": "Paid", "value": F.money(sum(r["paid"] for r in data))},
                                              {"label": "Outstanding", "value": F.money(sum(max(0, r["balance"]) for r in data))}]},
                  {"type": "table", "title": REPORTS[kind], "empty": "No students match this report.", "rows": out,
                   "columns": [_col("admission_no", "Student ID"), _col("full_name", "Name", w=2), _col("class_name", "Class"), _col("expected", "Expected (GH₵)", money=True), _col("paid", "Paid (GH₵)", money=True),
                               _col("balance", "Balance (GH₵)", money=True), _col("percent", "Paid (%)", "right"), _col("status_label", "Status")]}]
    doc = _doc("fees_" + kind, REPORTS[kind], sub, blocks)
    return _respond(doc, "fees-" + kind.replace("_", "-"))


# ------------------------------------------------------------------ payments export
@bp.get("/payments/export")
@require("fees.view")
def export_payments():
    sql, args = _payment_filters()
    data = rows(PAY_SQL + sql + " ORDER BY p.paid_on DESC, p.id DESC LIMIT 5000", args)
    pj = [payment_json(p) for p in data]
    valid = sum(p["amount"] for p in pj if p["status"] == "valid")
    doc = _doc("fees_payments", "Payment Records", f"{len(pj)} payments", [
        {"type": "stats", "items": [{"label": "Payments", "value": len(pj)}, {"label": "Total received (valid)", "value": f"{F.CURRENCY} {valid:,.2f}"}]},
        {"type": "table", "title": "Payments", "empty": "No payments found.", "rows": pj,
         "columns": [_col("receipt_no", "Receipt", w=1.4), _col("paid_on", "Date"), _col("full_name", "Student", w=2), _col("class_name", "Class"), _col("amount", "Amount (GH₵)", money=True),
                     _col("method_label", "Method", w=1.3), _col("reference", "Reference", w=1.3), _col("status", "Status"), _col("recorded_by", "Recorded by", w=1.4)]}])
    return _respond(doc, "payment-records")


# ------------------------------------------------------------------ audit log
@bp.get("/audit")
@require("fees.view")
def audit_log():
    limit = min(200, max(1, arg_int("limit", 50)))
    data = rows("SELECT a.id, a.actor_name, a.action, a.entity_type, a.entity_id, a.details, a.created_at, s.full_name AS student FROM fee_audit_logs a LEFT JOIN students s ON s.id=a.student_id "
                "ORDER BY a.id DESC LIMIT ?", (limit,))
    return jsonify({"log": data})
