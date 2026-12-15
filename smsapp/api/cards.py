"""Report card workflow: generate from validated marks, review, approve, publish, print.

A report is only final when every subject for the student's class has been submitted by its teacher,
the student's marks are complete, and an authorised person has approved it. Approved versions are frozen;
if marks change afterwards the report is flagged "revised" and a new version must be generated and approved.
"""
import hashlib
import json
import secrets
from pathlib import Path

from flask import Blueprint, Response, jsonify, request
from PIL import Image, UnidentifiedImageError

from .. import branding, calc, reportcard_pdf, settings, tenancy
from .. import register as reg
from ..audit import audit
from ..db import execute, insert, row, rows, scalar, tx
from ..security import current_user, require, require_class, require_student
from ..util import ApiError, arg_int, body, ordinal, today, utcnow_iso
from .reports import _auto_comment, _exam_choice
from .report_cards import _attendance_block, _headmaster_default

bp = Blueprint("cards", __name__, url_prefix="/api")
FINAL = ("approved", "published")
PROMO = ("promoted", "repeat", "probation", "graduated", "pending")


def _nm(s):
    return s.get("display_name") or s.get("full_name") or scalar("SELECT full_name FROM students WHERE id=?", (s["id"],)) or s.get("admission_no")


# ------------------------------------------------------------------ settings helpers
def _traits():
    return [t.strip() for t in str(settings.get("conduct_traits") or "").split(",") if t.strip()]


def _scale():
    s = [t.strip() for t in str(settings.get("conduct_scale") or "").split(",") if t.strip()]
    return s if len(s) == 5 else ["Needs improvement", "Fair", "Good", "Very good", "Excellent"]


def _logo_path():
    n = settings.get_raw("logo_file")
    p = tenancy.upload_dir() / "branding" / Path(n).name if n else None
    return p if p and p.exists() else None


def _signature_path():
    n = settings.get_raw("signature_file")
    p = tenancy.upload_dir() / "branding" / Path(n).name if n else None
    return p if p and p.exists() else None


def _palette():
    return branding.palette(_logo_path(), settings.get("brand_mode"), settings.get("brand_primary"), settings.get("brand_secondary"))


def _photo_paths(student_ids):
    out = {}
    for r in rows(f"SELECT id, photo_path FROM students WHERE id IN ({','.join('?' * len(student_ids))})", list(student_ids)) if student_ids else []:
        if r["photo_path"]:
            p = tenancy.upload_dir() / "students" / Path(r["photo_path"]).name
            if p.exists():
                out[r["id"]] = p  # only this student's own file; never another student's
    return out


# ------------------------------------------------------------------ readiness and change detection
def _class_of(sid, eid):
    r = row("SELECT DISTINCT es.class_id FROM examination_results r JOIN examination_subjects es ON es.id=r.examination_subject_id WHERE r.student_id=? AND es.examination_id=?", (sid, eid))
    cur = row("SELECT class_id FROM student_class_assignments WHERE student_id=? AND is_current=1", (sid,))
    return cur["class_id"] if cur else (r["class_id"] if r else None)


def readiness(sid, eid, class_id=None):
    """(ready, problems). Ready means every subject of the class is submitted and this student's marks are complete."""
    cid = class_id or _class_of(sid, eid)
    if not cid:
        return False, ["The student is not in a class."]
    subs = rows("SELECT es.id, es.status, s.name FROM examination_subjects es JOIN subjects s ON s.id=es.subject_id WHERE es.examination_id=? AND es.class_id=?", (eid, cid))
    if not subs:
        return False, ["This examination does not cover the student's class."]
    problems = []
    data = calc.load_exam(eid, [cid])
    mine = {e["es_id"]: e for e in data["entries"] if e["student_id"] == sid}
    for s in subs:
        if s["status"] != "submitted":
            problems.append(f"{s['name']}: marks not yet submitted by the teacher.")
        elif s["id"] not in mine or not mine[s["id"]]["complete"]:
            problems.append(f"{s['name']}: marks incomplete for this student.")
    return (not problems), problems


def _hash(sid, eid):
    cid = _class_of(sid, eid)
    data = calc.load_exam(eid, [cid] if cid else [])
    items = sorted((e["subject_id"], sorted((k, v) for k, v in e["scores"].items())) for e in data["entries"] if e["student_id"] == sid)
    return hashlib.sha256(json.dumps([cid, items], default=str).encode()).hexdigest()[:24]


def _sync_stale(st, sid, eid):
    """Compare the stored hash with the marks now. Flag changes; never touch an approved snapshot."""
    cur = _hash(sid, eid)
    if cur == st["data_hash"]:
        return st
    with tx():
        if st["status"] in FINAL:
            execute("UPDATE report_card_status SET status='revised', stale=1 WHERE id=?", (st["id"],))
        elif st["status"] == "awaiting_approval":
            execute("UPDATE report_card_status SET status='draft', stale=1, submitted_at=NULL, submitted_by=NULL WHERE id=?", (st["id"],))
        elif st["status"] == "draft":
            execute("UPDATE report_card_status SET stale=1 WHERE id=?", (st["id"],))
    return row("SELECT * FROM report_card_status WHERE id=?", (st["id"],))


# ------------------------------------------------------------------ snapshot
def build_snapshot(sid, eid, status_row=None) -> dict:
    s = row("SELECT * FROM students WHERE id=?", (sid,))
    ex = _exam_choice(eid)
    cid = _class_of(sid, eid)
    data = calc.load_exam(eid, [cid])
    ov = calc.student_overview(data).get((cid, sid))
    subj = {x["id"]: x for x in data["subjects"]}
    mine = sorted([e for e in data["entries"] if e["student_id"] == sid], key=lambda e: subj[e["es_id"]]["subject_name"].lower())
    bands = [dict(b) for b in data["bands"]]
    subs, passed = [], 0
    for e in mine:
        isp = None
        if e["complete"] and e["grade"]:
            isp = next((b["is_pass"] for b in bands if b["grade"] == e["grade"]), None)
        passed += 1 if isp else 0
        subs.append({"subject": subj[e["es_id"]]["subject_name"], "scores": {str(k): v for k, v in e["scores"].items()}, "total": e["total"], "complete": bool(e["complete"]),
                     "percent": e.get("percent"), "grade": e["grade"] if e["complete"] else None, "position": ordinal(e["position"]) if e["complete"] and e["position"] else None,
                     "remark": e["remark"] if e["complete"] else None, "is_pass": bool(isp)})
    done = [x for x in subs if x["complete"]]
    max_done = round(data["max_total"] * len(done), 2)
    total = round(sum(x["total"] for x in done), 2)
    avg = ov["average"] if ov else None
    gi = calc.grade_for(avg, bands) if avg is not None else None
    failed = len(done) - passed
    status_word = "Pass" if done and gi and gi.get("is_pass") else ("Fail" if done and gi else "-")
    st = row("SELECT c.name FROM classes c WHERE c.id=?", (cid,))
    size = len(reg.roster(cid))
    att = _attendance_block(cid, ex["term_id"], sid)
    start, end = reg.term_range(reg.resolve_term(ex["term_id"]))
    late = calc.student_attendance_summary(sid, start, min(end, today()))["late"]
    stored = row("SELECT comment, headmaster_comment FROM report_comments WHERE student_id=? AND examination_id=?", (sid, eid)) or {}
    teacher_remark = stored.get("comment") or _auto_comment(s["full_name"], avg, gi)
    head_remark = stored.get("headmaster_comment") or _headmaster_default(avg)
    ratings = {r["trait"]: r["rating"] for r in rows("SELECT trait, rating FROM report_conduct WHERE student_id=? AND examination_id=?", (sid, eid))}
    scale = _scale()
    ext = row("SELECT promotion_status, promoted_to, reopening_date FROM report_extras WHERE student_id=? AND examination_id=?", (sid, eid)) or {}
    approver = scalar("SELECT full_name FROM users WHERE id=?", (status_row["approved_by"],)) if status_row and status_row["approved_by"] else None
    return {
        "school": {"name": settings.get("school_name"), "motto": settings.get("school_motto"), "address": settings.get("school_address"), "phone": settings.get("school_phone"), "email": settings.get("school_email")},
        "footer": settings.get("report_footer"),
        "student": {"student_id": sid, "name": s["full_name"], "admission_no": s["admission_no"], "gender": (s["gender"] or "").title(), "class_name": st["name"] if st else "-", "year": ex["year_name"], "term": ex["term_name"], "exam": ex["name"], "dob": s["date_of_birth"]},
        "columns": [{"id": c["id"], "name": c["name"], "max": c["max_marks"], "kind": c["kind"]} for c in data["components"]], "max_total": data["max_total"], "subjects": subs, "bands": bands,
        "summary": {"total": total, "max": max_done, "percent": avg, "grade": gi["grade"] if gi else None, "position": ov["position"] if ov else None, "class_size": size, "subjects_taken": len(subs), "passed": passed, "failed": failed, "status": status_word},
        "attendance": {"days": att["days"], "present": att["present"], "absent": att["absent"], "late": late, "percent": att["percent"]} if att and att.get("days") else None,
        "conduct": {"scale": scale, "traits": [{"trait": t, "rating": ratings.get(t), "label": scale[ratings[t] - 1] if ratings.get(t) else None} for t in _traits()]},
        "remarks": {"teacher": teacher_remark, "headmaster": head_remark, "teacher_custom": bool(stored.get("comment")), "headmaster_custom": bool(stored.get("headmaster_comment"))},
        "promotion": {"status": ext.get("promotion_status"), "promoted_to": ext.get("promoted_to"), "reopening_date": ext.get("reopening_date")},
        "meta": {"reference": status_row["reference"] if status_row else "PREVIEW", "verify_code": status_row["verify_code"] if status_row else "PREVIEW", "version": status_row["version"] if status_row else 0,
                 "status": status_row["status"] if status_row else "draft", "generated_at": status_row["generated_at"] if status_row else utcnow_iso(), "approved_at": status_row["approved_at"] if status_row else None, "approved_by": approver},
    }


def _snapshot_for(sid, eid, version=None):
    """Frozen snapshot for approved/published reports (or a named version); live build otherwise."""
    st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (sid, eid))
    if version or (st and st["status"] in FINAL):
        v = row("SELECT * FROM report_card_versions WHERE student_id=? AND examination_id=? AND version=?", (sid, eid, version or st["version"]))
        if v:
            snap = json.loads(v["snapshot"])
            snap["meta"]["status"] = v["status"]
            return snap, st
    return build_snapshot(sid, eid, st), st


def _save_version(sid, eid, st, snap, status):
    execute("INSERT INTO report_card_versions(student_id, examination_id, version, status, snapshot, data_hash, created_at, created_by) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(student_id, examination_id, version) DO UPDATE SET snapshot=excluded.snapshot, status=excluded.status, data_hash=excluded.data_hash",
            (sid, eid, st["version"], status, json.dumps(snap, default=str), st["data_hash"], utcnow_iso(), current_user()["id"]))


def _editable(st):
    if st and st["status"] in FINAL:
        raise ApiError(409, "This report is approved and locked. Regenerate it as a new version to change it.", code="locked")


# ------------------------------------------------------------------ list / generate
def _status_public(st):
    if not st:
        return None
    return {k: st[k] for k in ("status", "version", "reference", "stale", "generated_at", "submitted_at", "approved_at", "published_at")}


@bp.get("/report-cards")
@require("reports.student")
def list_cards():
    u = current_user()
    cid, eid = require_class(u, arg_int("class_id")), arg_int("exam_id")
    if not eid:
        raise ApiError(422, "Choose an examination.", fields={"exam_id": "Required."})
    _exam_choice(eid)
    if not scalar("SELECT 1 FROM examination_subjects WHERE examination_id=? AND class_id=?", (eid, cid)):
        raise ApiError(404, "That examination does not cover this class.")
    items = []
    for s in reg.roster(cid):
        st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (s["id"], eid))
        if st:
            st = _sync_stale(st, s["id"], eid)
        ready, problems = readiness(s["id"], eid, cid)
        items.append({"student_id": s["id"], "name": _nm(s), "admission_no": s["admission_no"], "ready": ready, "problems": problems, "card": _status_public(st)})
    counts = {}
    for i in items:
        k = i["card"]["status"] if i["card"] else ("ready" if i["ready"] else "incomplete")
        counts[k] = counts.get(k, 0) + 1
    return jsonify({"items": items, "counts": counts})


def _new_codes(sid, eid):
    from ..tenancy import current_school
    sch = current_school() or {}
    year = row("SELECT y.name FROM examinations e JOIN academic_terms t ON t.id=e.term_id JOIN academic_years y ON y.id=t.year_id WHERE e.id=?", (eid,))
    yr = "".join(ch for ch in (year["name"] if year else "") if ch.isdigit())[:4] or "0000"
    return f"RC-{yr}-{eid:03d}-{sid:05d}", f"{sch.get('id', 0)}.{secrets.token_hex(5)}"


@bp.post("/report-cards/generate")
@require("reports.student")
def generate():
    u = current_user()
    d = body()
    cid, eid = require_class(u, d.get("class_id")), int(d.get("exam_id") or 0)
    _exam_choice(eid)
    only = {int(x) for x in d.get("student_ids") or []}
    made, skipped = 0, []
    with tx():
        for s in reg.roster(cid):
            if only and s["id"] not in only:
                continue
            ready, problems = readiness(s["id"], eid, cid)
            if not ready:
                skipped.append({"student": _nm(s), "reason": problems[0]})
                continue
            st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (s["id"], eid))
            h = _hash(s["id"], eid)
            now = utcnow_iso()
            if st is None:
                ref, code = _new_codes(s["id"], eid)
                execute("INSERT INTO report_card_status(student_id, examination_id, status, version, reference, verify_code, data_hash, generated_at, generated_by) VALUES (?,?,?,?,?,?,?,?,?)", (s["id"], eid, "draft", 1, ref, code, h, now, u["id"]))
            elif st["status"] in FINAL and not d.get("revise"):
                skipped.append({"student": _nm(s), "reason": "Already approved. Use Revise to create a new version."})
                continue
            elif st["status"] in FINAL or st["status"] == "revised":
                execute("UPDATE report_card_status SET status='draft', version=version+1, data_hash=?, generated_at=?, generated_by=?, stale=0, submitted_at=NULL, submitted_by=NULL, approved_at=NULL, approved_by=NULL, published_at=NULL WHERE id=?", (h, now, u["id"], st["id"]))
            else:
                execute("UPDATE report_card_status SET status='draft', data_hash=?, generated_at=?, generated_by=?, stale=0, submitted_at=NULL, submitted_by=NULL WHERE id=?", (h, now, u["id"], st["id"]))
            st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (s["id"], eid))
            _save_version(s["id"], eid, st, build_snapshot(s["id"], eid, st), "draft")
            made += 1
        audit("report_cards.generate", "class", cid, {"exam_id": eid, "generated": made, "skipped": len(skipped)})
    return jsonify({"generated": made, "skipped": skipped})


# ------------------------------------------------------------------ edits (before approval)
@bp.put("/report-cards/<int:sid>/<int:eid>/edit")
@require("reports.student")
def edit_card(sid, eid):
    u = current_user()
    require_student(u, sid)
    d = body()
    st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (sid, eid))
    _editable(st)
    scale_ok = {t: True for t in _traits()}
    with tx():
        if "teacher_remark" in d or "headmaster_remark" in d:
            for key, col in (("teacher_remark", "comment"), ("headmaster_remark", "headmaster_comment")):
                if d.get(key) is not None and len(str(d[key]).strip()) > 600:
                    raise ApiError(422, "A remark can have at most 600 characters.", fields={key: "Too long."})
            if d.get("headmaster_remark") is not None and "reports.school" not in u["perms"]:
                raise ApiError(403, "Only the Headmaster can write the headmaster's remark.")
            execute("INSERT OR IGNORE INTO report_comments(student_id, examination_id, comment, headmaster_comment, updated_by, updated_at) VALUES (?,?,?,?,?,?)", (sid, eid, "", "", u["id"], utcnow_iso()))
            for key, col in (("teacher_remark", "comment"), ("headmaster_remark", "headmaster_comment")):
                if d.get(key) is not None:
                    execute(f"UPDATE report_comments SET {col}=?, updated_by=?, updated_at=? WHERE student_id=? AND examination_id=?", (str(d[key]).strip(), u["id"], utcnow_iso(), sid, eid))
        for trait, rating in (d.get("conduct") or {}).items():
            if trait not in scale_ok:
                raise ApiError(422, f"'{trait}' is not a configured conduct trait.")
            if rating in (None, "", 0):
                execute("DELETE FROM report_conduct WHERE student_id=? AND examination_id=? AND trait=?", (sid, eid, trait))
                continue
            if not isinstance(rating, int) or not 1 <= rating <= 5:
                raise ApiError(422, "Ratings are whole numbers from 1 to 5.")
            execute("INSERT INTO report_conduct(student_id, examination_id, trait, rating, entered_by, updated_at) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(student_id, examination_id, trait) DO UPDATE SET rating=excluded.rating, entered_by=excluded.entered_by, updated_at=excluded.updated_at", (sid, eid, trait, rating, u["id"], utcnow_iso()))
        if any(k in d for k in ("promotion_status", "promoted_to", "reopening_date")):
            if not ({"reports.school", "reports.approve"} & set(u["perms"])):
                raise ApiError(403, "Only the Headmaster or an approver can set the promotion decision.")
            ps = d.get("promotion_status") or None
            if ps and ps not in PROMO:
                raise ApiError(422, "Choose a valid promotion status.")
            rd = d.get("reopening_date") or None
            if rd and not (len(rd) == 10 and rd[4] == "-" and rd[7] == "-"):
                raise ApiError(422, "Reopening date must be a date.")
            execute("INSERT INTO report_extras(student_id, examination_id, promotion_status, promoted_to, reopening_date, updated_by, updated_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(student_id, examination_id) DO UPDATE SET promotion_status=excluded.promotion_status, promoted_to=excluded.promoted_to, reopening_date=excluded.reopening_date, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                    (sid, eid, ps, (d.get("promoted_to") or "")[:60] or None, rd, u["id"], utcnow_iso()))
        if st:
            if st["status"] == "awaiting_approval":
                execute("UPDATE report_card_status SET status='draft', submitted_at=NULL, submitted_by=NULL WHERE id=?", (st["id"],))
            st = row("SELECT * FROM report_card_status WHERE id=?", (st["id"],))
            if st["status"] in ("draft", "revised") and not st["stale"]:
                _save_version(sid, eid, st, build_snapshot(sid, eid, st), st["status"])
        audit("report_cards.edit", "student", sid, {"exam_id": eid})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ workflow
def _transition(action):
    u = current_user()
    d = body()
    eid = int(d.get("exam_id") or 0)
    ids = [int(x) for x in d.get("student_ids") or []]
    if not ids:
        raise ApiError(422, "Choose at least one student.")
    done, skipped = 0, []
    with tx():
        for sid in ids:
            s = require_student(u, sid)
            st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (sid, eid))
            if not st:
                skipped.append({"student": s["full_name"], "reason": "Not generated yet."})
                continue
            st = _sync_stale(st, sid, eid)
            now = utcnow_iso()
            if action == "submit":
                if st["status"] != "draft" or st["stale"]:
                    skipped.append({"student": s["full_name"], "reason": "Marks changed or already submitted. Regenerate the draft first." if st["stale"] else "Only drafts can be submitted."})
                    continue
                ok, problems = readiness(sid, eid)
                if not ok:
                    skipped.append({"student": s["full_name"], "reason": problems[0]})
                    continue
                execute("UPDATE report_card_status SET status='awaiting_approval', submitted_at=?, submitted_by=? WHERE id=?", (now, u["id"], st["id"]))
            elif action == "approve":
                if st["status"] != "awaiting_approval" or st["stale"]:
                    skipped.append({"student": s["full_name"], "reason": "Only reports awaiting approval, with unchanged marks, can be approved."})
                    continue
                ok, problems = readiness(sid, eid)
                if not ok:
                    skipped.append({"student": s["full_name"], "reason": problems[0]})
                    continue
                execute("UPDATE report_card_status SET status='approved', approved_at=?, approved_by=? WHERE id=?", (now, u["id"], st["id"]))
                st = row("SELECT * FROM report_card_status WHERE id=?", (st["id"],))
                _save_version(sid, eid, st, build_snapshot(sid, eid, st), "approved")  # freeze
                execute("UPDATE report_card_versions SET approved_at=?, approved_by=? WHERE student_id=? AND examination_id=? AND version=?", (now, u["id"], sid, eid, st["version"]))
            elif action == "publish":
                if st["status"] != "approved":
                    skipped.append({"student": s["full_name"], "reason": "Only approved reports can be published."})
                    continue
                execute("UPDATE report_card_status SET status='published', published_at=? WHERE id=?", (now, st["id"]))
                execute("UPDATE report_card_versions SET status='published' WHERE student_id=? AND examination_id=? AND version=?", (sid, eid, st["version"]))
            elif action == "return":
                if st["status"] != "awaiting_approval":
                    skipped.append({"student": s["full_name"], "reason": "Only reports awaiting approval can be returned."})
                    continue
                execute("UPDATE report_card_status SET status='draft', submitted_at=NULL, submitted_by=NULL WHERE id=?", (st["id"],))
            done += 1
        audit(f"report_cards.{action}", "exam", eid, {"students": ids, "done": done})
    return jsonify({"done": done, "skipped": skipped})


@bp.post("/report-cards/submit")
@require("reports.student")
def submit_cards():
    return _transition("submit")


@bp.post("/report-cards/approve")
@require("reports.approve")
def approve_cards():
    return _transition("approve")


@bp.post("/report-cards/publish")
@require("reports.approve")
def publish_cards():
    return _transition("publish")


@bp.post("/report-cards/return")
@require("reports.approve")
def return_cards():
    return _transition("return")


# ------------------------------------------------------------------ view / PDF
@bp.get("/report-cards/<int:sid>/<int:eid>")
@require("reports.student")
def card_json(sid, eid):
    u = current_user()
    require_student(u, sid)
    ok, problems = readiness(sid, eid)
    st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (sid, eid))
    if st:
        st = _sync_stale(st, sid, eid)
    snap, st = _snapshot_for(sid, eid, arg_int("version"))
    versions = rows("SELECT version, status, created_at, approved_at FROM report_card_versions WHERE student_id=? AND examination_id=? ORDER BY version DESC", (sid, eid))
    return jsonify({"card": snap, "status": _status_public(st), "ready": ok, "problems": problems, "versions": versions, "traits": _traits(), "scale": _scale()})


def _pdf_response(snaps, name, preview):
    pal = _palette()
    photos = _photo_paths([s["student"]["student_id"] for s in snaps])
    data = reportcard_pdf.render_card(snaps, pal, _logo_path(), photos, _signature_path(), request.host_url)
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"', "Cache-Control": "no-store"})


@bp.get("/report-cards/<int:sid>/<int:eid>/pdf")
@require("reports.student")
def card_pdf(sid, eid):
    u = current_user()
    s = require_student(u, sid)
    ready, problems = readiness(sid, eid)
    st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (sid, eid))
    if st:
        st = _sync_stale(st, sid, eid)
    mode = request.args.get("mode", "auto")
    if mode == "final" and not (st and st["status"] in FINAL):
        raise ApiError(409, "The final report is available only after it has been approved.", code="not_approved")
    if not ready and not (st and st["status"] in FINAL):
        raise ApiError(409, "A report cannot be produced from incomplete marks: " + problems[0], code="incomplete")
    snap, st = _snapshot_for(sid, eid, arg_int("version"))
    with tx():
        audit("report_cards.pdf", "student", sid, {"exam_id": eid, "status": snap["meta"]["status"]})
    return _pdf_response([snap], f"report-card-{s['admission_no']}", snap["meta"]["status"] not in FINAL)


@bp.get("/report-cards/class/<int:cid>/pdf")
@require("reports.class")
def class_pdf(cid):
    u = current_user()
    cid, eid = require_class(u, cid), arg_int("exam_id")
    if not eid:
        raise ApiError(422, "Choose an examination.")
    mode = request.args.get("mode", "final")
    snaps = []
    for s in reg.roster(cid):
        st = row("SELECT * FROM report_card_status WHERE student_id=? AND examination_id=?", (s["id"], eid))
        if st:
            st = _sync_stale(st, s["id"], eid)
        if st and st["status"] in FINAL:
            snaps.append(_snapshot_for(s["id"], eid)[0])
        elif mode == "preview" and readiness(s["id"], eid, cid)[0]:
            snaps.append(build_snapshot(s["id"], eid, st))
    if not snaps:
        raise ApiError(404, "No approved reports for this class yet." if mode == "final" else "No student in this class is ready.")
    with tx():
        audit("report_cards.batch_pdf", "class", cid, {"exam_id": eid, "count": len(snaps), "mode": mode})
    return _pdf_response(snaps, f"report-cards-{scalar('SELECT name FROM classes WHERE id=?', (cid,))}", mode == "preview")


# ------------------------------------------------------------------ branding
@bp.get("/report-cards/branding")
@require("reports.student")
def get_branding():
    return jsonify({"palette": _palette(), "mode": settings.get("brand_mode"), "primary": settings.get("brand_primary"), "secondary": settings.get("brand_secondary"),
                    "has_logo": bool(_logo_path()), "has_signature": bool(_signature_path()), "traits": _traits(), "scale": _scale()})


@bp.put("/report-cards/branding")
@require("settings.manage")
def put_branding():
    d = body()
    keys = ("brand_mode", "brand_primary", "brand_secondary", "conduct_traits", "conduct_scale")
    diff = settings.save({k: d[k] for k in keys if k in d}, current_user()["id"])
    with tx():
        audit("report_cards.branding", "settings", None, {"changed": list(diff)})
    return jsonify({"ok": True, "palette": _palette()})


@bp.post("/report-cards/signature")
@require("settings.manage")
def upload_signature():
    f = request.files.get("signature")
    if f is None or not f.filename:
        raise ApiError(422, "Choose an image file.")
    Image.MAX_IMAGE_PIXELS = 25_000_000
    try:
        img = Image.open(f.stream)
        if img.format not in ("PNG", "JPEG", "WEBP"):
            raise ApiError(422, "The signature must be a PNG, JPEG or WebP image.")
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ApiError(422, "That file is not a valid image.")
    img = img.convert("RGBA")
    img.thumbnail((600, 250))
    p = tenancy.upload_dir() / "branding"
    p.mkdir(parents=True, exist_ok=True)
    name = f"signature-{secrets.token_hex(6)}.png"
    old = settings.get_raw("signature_file")
    img.save(p / name, "PNG")
    settings.put_raw("signature_file", name)
    if old:
        (p / Path(old).name).unlink(missing_ok=True)
    with tx():
        audit("report_cards.signature", "settings", None)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ public verification
@bp.get("/verify-report/<code>")
def verify(code):
    """Public: confirms a printed report is genuine. Shows no marks, only that it exists and is approved."""
    from ..tenancy import use_school
    try:
        sid = int(code.split(".", 1)[0])
    except ValueError:
        raise ApiError(404, "Report not found.")
    use_school(sid)
    st = row("SELECT * FROM report_card_status WHERE verify_code=?", (code,))
    if not st:
        raise ApiError(404, "No report matches this code.")
    s = row("SELECT full_name FROM students WHERE id=?", (st["student_id"],))
    ex = _exam_choice(st["examination_id"])
    cls = scalar("SELECT c.name FROM student_class_assignments a JOIN classes c ON c.id=a.class_id WHERE a.student_id=? AND a.is_current=1", (st["student_id"],))
    return jsonify({"valid": st["status"] in FINAL, "status": st["status"], "reference": st["reference"], "version": st["version"], "school": settings.get("school_name"),
                    "student": s["full_name"], "class": cls, "term": ex["term_name"], "year": ex["year_name"], "approved_at": st["approved_at"]})
