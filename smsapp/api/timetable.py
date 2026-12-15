"""Timetable system: class and teacher timetables (versioned sets), examination timetables, rooms,
teacher availability, validation, rule-based generator, publishing, exports, analytics, notices.
Also the school calendar."""
import csv
import io
import re
from collections import defaultdict
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

from .. import scheduler as sch
from .. import settings, tenancy
from ..audit import audit
from ..db import execute, insert, row, rows, scalar, tx
from ..pdfgen import render_pdf
from ..security import current_user, require, require_class
from ..util import ApiError, V, arg_int, body, local_now, utcnow_iso

bp = Blueprint("timetable", __name__, url_prefix="/api")
DAYS = sch.DAYS
PERIOD_KINDS = ("lesson", "break", "lunch", "assembly", "activity")


def _time(v, label):
    v = str(v or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
        raise ApiError(422, f"{label} must be a time like 08:30.")
    return v


def _is_staff(u, *codes):
    return any(c in u["perms"] for c in (codes or ("timetable.manage", "timetable.publish", "timetable.exams")))


def _notice(kind, title, message, teacher_id=None):
    u = current_user()
    execute("INSERT INTO timetable_notices(kind, title, message, teacher_id, created_by) VALUES (?,?,?,?,?)", (kind, title, message, teacher_id, u["id"] if u else None))


def _school_doc_header():
    return {"name": settings.get("school_name"), "motto": settings.get("school_motto"), "address": settings.get("school_address"),
            "phone": settings.get("school_phone"), "email": settings.get("school_email")}


def _term_label(term_id):
    r = row("SELECT t.name tn, y.name yn FROM academic_terms t JOIN academic_years y ON y.id=t.year_id WHERE t.id=?", (term_id,)) if term_id else None
    return f"{r['yn']} - {r['tn']}" if r else "No term selected"


# ------------------------------------------------------------------ periods
@bp.get("/timetable/periods")
@require()
def periods():
    return jsonify({"periods": rows("SELECT * FROM timetable_periods ORDER BY start_time, id"), "kinds": PERIOD_KINDS})


@bp.post("/timetable/periods")
@require("timetable.manage")
def add_period():
    d = body()
    label = str(d.get("label") or "").strip()
    if not label or len(label) > 40:
        raise ApiError(422, "Give the period a short name, such as Period 1 or Break.")
    kind = d.get("kind") or ("break" if d.get("is_break") else "lesson")
    if kind not in PERIOD_KINDS:
        raise ApiError(422, "Choose a valid period type.")
    st, en = _time(d.get("start_time"), "Start time"), _time(d.get("end_time"), "End time")
    if en <= st:
        raise ApiError(422, "The end time must be after the start time.")
    clash = row("SELECT label FROM timetable_periods WHERE start_time < ? AND end_time > ?", (en, st))
    if clash:
        raise ApiError(409, f"This overlaps {clash['label']}.", code="period_overlap")
    with tx():
        pid = insert("INSERT INTO timetable_periods(label, start_time, end_time, is_break, kind) VALUES (?,?,?,?,?)", (label, st, en, int(kind != "lesson"), kind))
        audit("timetable.period_add", "period", pid, {"label": label, "kind": kind})
    return jsonify({"id": pid}), 201


@bp.delete("/timetable/periods/<int:pid>")
@require("timetable.manage")
def del_period(pid):
    with tx():
        if not execute("DELETE FROM timetable_periods WHERE id=?", (pid,)).rowcount:
            raise ApiError(404, "Period not found.")
        audit("timetable.period_delete", "period", pid)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ rooms
@bp.get("/rooms")
@require()
def list_rooms():
    return jsonify({"rooms": rows("SELECT * FROM rooms WHERE is_active=1 ORDER BY name")})


@bp.post("/rooms")
@require("timetable.manage", "timetable.exams", any_of=True)
def add_room():
    d = (V(body()).str("name", "Room name", max_len=60).enum("kind", ("classroom", "lab", "hall", "field", "other"), "Type", required=False, default="classroom").int("capacity", "Capacity", required=False, min_value=1, max_value=5000)).done()
    if scalar("SELECT 1 FROM rooms WHERE name=? COLLATE NOCASE", (d["name"],)):
        raise ApiError(409, "A room with that name already exists.", fields={"name": "Already exists."})
    with tx():
        rid = insert("INSERT INTO rooms(name, kind, capacity) VALUES (?,?,?)", (d["name"], d["kind"], d["capacity"]))
        audit("timetable.room_add", "room", rid, {"name": d["name"]})
    return jsonify({"id": rid}), 201


@bp.delete("/rooms/<int:rid>")
@require("timetable.manage", "timetable.exams", any_of=True)
def del_room(rid):
    with tx():
        if not execute("UPDATE rooms SET is_active=0 WHERE id=?", (rid,)).rowcount:
            raise ApiError(404, "Room not found.")
        audit("timetable.room_remove", "room", rid)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ teacher availability and subject rules
@bp.get("/timetable/availability")
@require("timetable.manage")
def get_availability():
    tid = arg_int("teacher_id")
    if not tid:
        raise ApiError(422, "Choose a teacher.")
    return jsonify({"unavailable": rows("SELECT weekday, period_id FROM teacher_unavailability WHERE teacher_id=?", (tid,))})


@bp.put("/timetable/availability")
@require("timetable.manage")
def put_availability():
    d = body()
    tid = int(d.get("teacher_id") or 0)
    if not scalar("SELECT 1 FROM teachers WHERE id=?", (tid,)):
        raise ApiError(404, "Teacher not found.")
    cells = {(int(c["weekday"]), int(c["period_id"])) for c in d.get("unavailable") or []}
    valid = {r["id"] for r in rows("SELECT id FROM timetable_periods")}
    if any(w not in DAYS or p not in valid for w, p in cells):
        raise ApiError(422, "One of the chosen periods is not valid.")
    with tx():
        execute("DELETE FROM teacher_unavailability WHERE teacher_id=?", (tid,))
        for w, p in cells:
            execute("INSERT INTO teacher_unavailability(teacher_id, weekday, period_id) VALUES (?,?,?)", (tid, w, p))
        audit("timetable.availability", "teacher", tid, {"cells": len(cells)})
    return jsonify({"ok": True, "count": len(cells)})


@bp.get("/timetable/rules")
@require("timetable.manage")
def get_rules():
    cid = arg_int("class_id")
    if not cid:
        raise ApiError(422, "Choose a class.")
    items = rows("SELECT cs.subject_id, s.name subject_name, cs.lessons_per_week, u.full_name teacher_name FROM class_subjects cs JOIN subjects s ON s.id=cs.subject_id "
                 "LEFT JOIN class_teacher_assignments a ON a.class_id=cs.class_id AND a.subject_id=cs.subject_id LEFT JOIN teachers t ON t.id=a.teacher_id LEFT JOIN users u ON u.id=t.user_id "
                 "WHERE cs.class_id=? ORDER BY s.name", (cid,))
    return jsonify({"rules": items})


@bp.put("/timetable/rules")
@require("timetable.manage")
def put_rules():
    d = body()
    cid = int(d.get("class_id") or 0)
    with tx():
        for r in d.get("rules") or []:
            n = int(r.get("lessons_per_week") or 0)
            if not 0 <= n <= 20:
                raise ApiError(422, "Lessons per week must be between 0 and 20.")
            execute("UPDATE class_subjects SET lessons_per_week=? WHERE class_id=? AND subject_id=?", (n, cid, int(r["subject_id"])))
        audit("timetable.rules", "class", cid)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ timetable sets (versions)
def _set_or_404(sid):
    s = row("SELECT * FROM timetable_sets WHERE id=?", (sid,))
    if not s:
        raise ApiError(404, "Timetable not found.")
    return s


def _set_public(s, with_status=False):
    r = dict(s)
    r["term_label"] = _term_label(s["term_id"])
    r["lessons"] = scalar("SELECT COUNT(*) FROM timetable_slots WHERE set_id=?", (s["id"],)) or 0
    r["pending_changes"] = bool(s["status"] == "published" and s["published_at"] and s["updated_at"] > s["published_at"])
    if with_status:
        r["validation"] = sch.validate_set(s["id"])["status"]
    return r


def _touch(sid):
    execute("UPDATE timetable_sets SET updated_at=? WHERE id=?", (utcnow_iso(), sid))


def _default_set_for_read(u):
    cur = scalar("SELECT id FROM academic_terms WHERE is_current=1")
    s = row("SELECT id FROM timetable_sets WHERE status='published' ORDER BY (term_id IS ?) DESC, id DESC", (cur,))
    if s:
        return s["id"]
    if _is_staff(u, "timetable.manage", "timetable.publish"):
        s = row("SELECT id FROM timetable_sets WHERE status<>'archived' ORDER BY id DESC")
        return s["id"] if s else None
    return None


def _working_set_for_write(sid):
    if sid:
        s = _set_or_404(int(sid))
        if s["status"] == "archived":
            raise ApiError(409, "Archived timetables cannot be edited.", code="archived")
        return s["id"]
    cur = scalar("SELECT id FROM academic_terms WHERE is_current=1")
    s = row("SELECT id FROM timetable_sets WHERE status='published' AND IFNULL(term_id,0)=IFNULL(?,0)", (cur,)) or row("SELECT id FROM timetable_sets WHERE status='draft' ORDER BY id DESC")
    if s:
        return s["id"]
    return insert("INSERT INTO timetable_sets(term_id, name, status) VALUES (?,?,'draft')", (cur, "Working timetable"))


@bp.get("/timetable/sets")
@require()
def list_sets():
    u = current_user()
    staff = _is_staff(u, "timetable.manage", "timetable.publish")
    items = rows("SELECT * FROM timetable_sets" + ("" if staff else " WHERE status='published'") + " ORDER BY (status='published') DESC, id DESC")
    return jsonify({"sets": [_set_public(s, with_status=staff) for s in items]})


@bp.post("/timetable/sets")
@require("timetable.manage")
def create_set():
    d = body()
    name = str(d.get("name") or "").strip()[:80]
    if not name:
        raise ApiError(422, "Give the timetable a name.", fields={"name": "Required."})
    term = d.get("term_id")
    if term and not scalar("SELECT 1 FROM academic_terms WHERE id=?", (int(term),)):
        raise ApiError(404, "Term not found.")
    src = d.get("copy_from")
    with tx():
        sid = insert("INSERT INTO timetable_sets(term_id, name, status) VALUES (?,?,'draft')", (int(term) if term else None, name))
        copied = 0
        if src:
            _set_or_404(int(src))
            copied = execute("INSERT INTO timetable_slots(set_id, class_id, weekday, period_id, subject_id, teacher_id, room, room_id) SELECT ?, class_id, weekday, period_id, subject_id, teacher_id, room, room_id FROM timetable_slots WHERE set_id=?", (sid, int(src))).rowcount
        audit("timetable.set_create", "timetable_set", sid, {"name": name, "copied": copied})
    return jsonify({"id": sid, "copied": copied}), 201


@bp.patch("/timetable/sets/<int:sid>")
@require("timetable.manage")
def rename_set(sid):
    s = _set_or_404(sid)
    d = body()
    name = str(d.get("name") or s["name"]).strip()[:80]
    term = d.get("term_id", s["term_id"])
    if s["status"] == "published" and term != s["term_id"]:
        raise ApiError(409, "Unpublish the timetable before moving it to another term.")
    with tx():
        execute("UPDATE timetable_sets SET name=?, term_id=?, updated_at=? WHERE id=?", (name, term, utcnow_iso(), sid))
        audit("timetable.set_update", "timetable_set", sid)
    return jsonify({"ok": True})


@bp.delete("/timetable/sets/<int:sid>")
@require("timetable.manage")
def delete_set(sid):
    s = _set_or_404(sid)
    if s["status"] == "published":
        raise ApiError(409, "A published timetable cannot be deleted. Unpublish or archive it first.")
    with tx():
        execute("DELETE FROM timetable_sets WHERE id=?", (sid,))
        audit("timetable.set_delete", "timetable_set", sid, {"name": s["name"]})
    return jsonify({"ok": True})


@bp.get("/timetable/sets/<int:sid>/validate")
@require("timetable.manage", "timetable.publish", any_of=True)
def validate(sid):
    _set_or_404(sid)
    v = sch.validate_set(sid)
    v["workload"] = sch.teacher_workload(sid)
    return jsonify(v)


def _publish_action(sid, action):
    u = current_user()
    s = _set_or_404(sid)
    with tx():
        if action in ("publish", "update"):
            v = sch.validate_set(sid)
            if v["status"] == "red":
                _notice("conflict", "Timetable conflicts detected", f"'{s['name']}' cannot be published: {v['counts']['error']} conflict(s) need fixing.")
                raise ApiError(409, f"This timetable has {v['counts']['error']} conflict(s) and cannot be published until they are fixed.", code="has_conflicts")
            if s["status"] == "archived":
                raise ApiError(409, "Archived timetables cannot be published. Duplicate it first.")
            clash = row("SELECT id, name FROM timetable_sets WHERE status='published' AND IFNULL(term_id,0)=IFNULL(?,0) AND id<>?", (s["term_id"], sid))
            if clash:
                execute("UPDATE timetable_sets SET status='archived' WHERE id=?", (clash["id"],))
                execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id, note) VALUES ('class',?,?,'archived',?,?)", (clash["id"], 0, u["id"], f"Replaced by '{s['name']}'"))
            ver = (s["version"] or 0) + 1
            was = s["status"] == "published"
            execute("UPDATE timetable_sets SET status='published', version=?, published_at=?, published_by=?, updated_at=? WHERE id=?", (ver, utcnow_iso(), u["id"], utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('class',?,?,?,?)", (sid, ver, "updated" if was else "published", u["id"]))
            _notice("timetable_updated" if was else "timetable_published", "Timetable " + ("updated" if was else "published"), f"'{s['name']}' ({_term_label(s['term_id'])}) is now version {ver}.")
            for t in rows("SELECT DISTINCT teacher_id FROM timetable_slots WHERE set_id=? AND teacher_id IS NOT NULL", (sid,)):
                _notice("timetable_published", "Your timetable is available", f"'{s['name']}' version {ver} is published. Check your lessons.", teacher_id=t["teacher_id"])
        elif action == "unpublish":
            if s["status"] != "published":
                raise ApiError(409, "This timetable is not published.")
            execute("UPDATE timetable_sets SET status='draft', updated_at=? WHERE id=?", (utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('class',?,?,'unpublished',?)", (sid, s["version"], u["id"]))
        elif action == "archive":
            execute("UPDATE timetable_sets SET status='archived', updated_at=? WHERE id=?", (utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('class',?,?,'archived',?)", (sid, s["version"], u["id"]))
        audit("timetable." + action, "timetable_set", sid, {"name": s["name"]})
    return jsonify({"ok": True, "set": _set_public(_set_or_404(sid))})


@bp.post("/timetable/sets/<int:sid>/publish")
@require("timetable.publish")
def publish_set(sid):
    return _publish_action(sid, "publish")


@bp.post("/timetable/sets/<int:sid>/unpublish")
@require("timetable.publish")
def unpublish_set(sid):
    return _publish_action(sid, "unpublish")


@bp.post("/timetable/sets/<int:sid>/archive")
@require("timetable.publish")
def archive_set(sid):
    return _publish_action(sid, "archive")


@bp.get("/timetable/sets/<int:sid>/history")
@require("timetable.manage", "timetable.publish", any_of=True)
def set_history(sid):
    return jsonify({"history": rows("SELECT p.*, u.full_name by_name FROM timetable_publications p LEFT JOIN users u ON u.id=p.user_id WHERE p.kind='class' AND p.ref_id=? ORDER BY p.id DESC", (sid,))})


# ------------------------------------------------------------------ lessons
_SLOT_SQL = ("SELECT s.id, s.set_id, s.class_id, c.name class_name, s.weekday, s.period_id, s.subject_id, sub.name subject_name, s.teacher_id, u.full_name teacher_name, s.room, s.room_id, r.name room_name "
             "FROM timetable_slots s JOIN classes c ON c.id=s.class_id JOIN subjects sub ON sub.id=s.subject_id "
             "LEFT JOIN teachers t ON t.id=s.teacher_id LEFT JOIN users u ON u.id=t.user_id LEFT JOIN rooms r ON r.id=s.room_id")


@bp.get("/timetable")
@require()
def get_timetable():
    u = current_user()
    cid, tid, sid = arg_int("class_id"), arg_int("teacher_id"), arg_int("set_id")
    if cid is None and tid is None and not arg_int("all"):
        tid = u.get("teacher_id")
        if tid is None:
            raise ApiError(422, "Choose a class or a teacher.")
    if sid is None:
        sid = _default_set_for_read(u)
    else:
        s = _set_or_404(sid)
        if s["status"] != "published" and not _is_staff(u, "timetable.manage", "timetable.publish"):
            raise ApiError(403, "That timetable has not been published.", code="forbidden")
    where, args = ["s.set_id=?"], [sid]
    if cid is not None:
        where.append("s.class_id=?"); args.append(cid)
    if tid is not None:
        where.append("s.teacher_id=?"); args.append(tid)
    if arg_int("weekday"):
        where.append("s.weekday=?"); args.append(arg_int("weekday"))
    if arg_int("subject_id"):
        where.append("s.subject_id=?"); args.append(arg_int("subject_id"))
    items = rows(_SLOT_SQL + " WHERE " + " AND ".join(where) + " ORDER BY s.weekday", args) if sid else []
    st = _set_public(_set_or_404(sid)) if sid else None
    return jsonify({"slots": items, "periods": rows("SELECT * FROM timetable_periods ORDER BY start_time, id"), "days": DAYS, "set": st})


@bp.put("/timetable/slot")
@require("timetable.manage")
def set_slot():
    """Create or replace one lesson. Refuses teacher, room and availability clashes and lessons in breaks."""
    u = current_user()
    d = body()
    cid = require_class(u, d.get("class_id"))
    sid_set = _working_set_for_write(d.get("set_id"))
    wd, pid, sid = int(d.get("weekday") or 0), int(d.get("period_id") or 0), int(d.get("subject_id") or 0)
    tid = int(d["teacher_id"]) if d.get("teacher_id") else None
    room_id = int(d["room_id"]) if d.get("room_id") else None
    if wd not in DAYS:
        raise ApiError(422, "Choose a day.")
    period = row("SELECT is_break, kind FROM timetable_periods WHERE id=?", (pid,))
    if not period:
        raise ApiError(404, "Period not found.")
    if period["is_break"] or period["kind"] != "lesson":
        raise ApiError(422, "Lessons cannot be placed in a break, lunch, assembly or activity period.")
    if not scalar("SELECT 1 FROM subjects WHERE id=?", (sid,)):
        raise ApiError(404, "Subject not found.")
    if tid and not scalar("SELECT 1 FROM teachers WHERE id=?", (tid,)):
        raise ApiError(404, "Teacher not found.")
    if room_id and not scalar("SELECT 1 FROM rooms WHERE id=? AND is_active=1", (room_id,)):
        raise ApiError(404, "Room not found.")
    bad = sch.check_cell(sid_set, cid, wd, pid, tid, room_id)
    if bad:
        sug = sch.suggest_cells(sid_set, cid, tid)
        e = ApiError(409, bad[1], code=bad[0])
        e.suggestions = sug
        raise e
    room = str(d.get("room") or "").strip()[:30] or None
    prev = row("SELECT teacher_id, subject_id FROM timetable_slots WHERE set_id=? AND class_id=? AND weekday=? AND period_id=?", (sid_set, cid, wd, pid))
    with tx():
        execute("DELETE FROM timetable_slots WHERE set_id=? AND class_id=? AND weekday=? AND period_id=?", (sid_set, cid, wd, pid))
        slot = insert("INSERT INTO timetable_slots(set_id, class_id, weekday, period_id, subject_id, teacher_id, room, room_id) VALUES (?,?,?,?,?,?,?,?)", (sid_set, cid, wd, pid, sid, tid, room, room_id))
        _touch(sid_set)
        if scalar("SELECT status FROM timetable_sets WHERE id=?", (sid_set,)) == "published" and prev and prev["teacher_id"] != tid:
            cname = scalar("SELECT name FROM classes WHERE id=?", (cid,))
            for t in {prev["teacher_id"], tid} - {None}:
                _notice("teacher_reassigned", "Teacher reassigned", f"{DAYS[wd]} {row('SELECT label FROM timetable_periods WHERE id=?', (pid,))['label']} for {cname} has changed teacher.", teacher_id=t)
            _notice("teacher_reassigned", "Teacher reassigned", f"{cname}, {DAYS[wd]}: lesson teacher changed in the live timetable.")
        audit("timetable.slot_set", "class", cid, {"weekday": wd, "period_id": pid, "subject_id": sid, "teacher_id": tid})
    return jsonify({"id": slot})


@bp.delete("/timetable/slot/<int:slot_id>")
@require("timetable.manage")
def clear_slot(slot_id):
    with tx():
        r = row("SELECT set_id FROM timetable_slots WHERE id=?", (slot_id,))
        if not r:
            raise ApiError(404, "Lesson not found.")
        execute("DELETE FROM timetable_slots WHERE id=?", (slot_id,))
        _touch(r["set_id"])
        audit("timetable.slot_clear", "slot", slot_id)
    return jsonify({"ok": True})


@bp.get("/timetable/suggest")
@require("timetable.manage")
def suggest():
    sid = _working_set_for_write(arg_int("set_id"))
    cid = arg_int("class_id")
    if not cid:
        raise ApiError(422, "Choose a class.")
    return jsonify({"suggestions": sch.suggest_cells(sid, cid, arg_int("teacher_id"))})


@bp.get("/timetable/sets/<int:sid>/workload")
@require("timetable.manage", "timetable.publish", any_of=True)
def workload(sid):
    _set_or_404(sid)
    return jsonify({"workload": sch.teacher_workload(sid)})


# ------------------------------------------------------------------ generator
@bp.post("/timetable/generate")
@require("timetable.manage")
def generate_preview():
    d = body()
    ids = [int(x) for x in d.get("class_ids") or []] or None
    days = tuple(int(x) for x in d.get("days") or (1, 2, 3, 4, 5))
    if any(x not in DAYS for x in days):
        raise ApiError(422, "Choose valid school days.")
    out = sch.generate(ids, days=days, default_lessons=int(d.get("default_lessons") or 0), fixed_set_id=int(d["set_id"]) if d.get("set_id") else None)
    audit("timetable.generate_preview", "timetable", None, {"feasible": out["feasible"], "placed": out["summary"].get("lessons_placed")})
    return jsonify(out)


@bp.post("/timetable/sets/<int:sid>/apply")
@require("timetable.manage")
def apply_generated(sid):
    """Save a previewed timetable into a draft. Every lesson is re-checked on the server."""
    s = _set_or_404(sid)
    if s["status"] != "draft":
        raise ApiError(409, "Generated lessons can only be saved into a draft timetable. Create or duplicate a draft first.")
    d = body()
    items = d.get("slots") or []
    classes = sorted({int(x["class_id"]) for x in items})
    with tx():
        for cid in classes:
            execute("DELETE FROM timetable_slots WHERE set_id=? AND class_id=?", (sid, cid))
        n = 0
        for x in items:
            cid, wd, pid, sub = int(x["class_id"]), int(x["weekday"]), int(x["period_id"]), int(x["subject_id"])
            tid = int(x["teacher_id"]) if x.get("teacher_id") else None
            per = row("SELECT kind FROM timetable_periods WHERE id=?", (pid,))
            if not per or per["kind"] != "lesson" or wd not in DAYS:
                raise ApiError(422, "The generated plan contains an invalid period. Generate it again.")
            bad = sch.check_cell(sid, cid, wd, pid, tid, None)
            if bad or scalar("SELECT 1 FROM timetable_slots WHERE set_id=? AND class_id=? AND weekday=? AND period_id=?", (sid, cid, wd, pid)):
                raise ApiError(409, "The timetable changed while you were previewing. Generate it again. " + (bad[1] if bad else ""), code="stale_preview")
            insert("INSERT INTO timetable_slots(set_id, class_id, weekday, period_id, subject_id, teacher_id) VALUES (?,?,?,?,?,?)", (sid, cid, wd, pid, sub, tid))
            n += 1
        _touch(sid)
        audit("timetable.generate_apply", "timetable_set", sid, {"lessons": n, "classes": len(classes)})
    return jsonify({"ok": True, "saved": n, "validation": sch.validate_set(sid)})


# ------------------------------------------------------------------ export (PDF, CSV)
def _grid_blocks(sid, class_id=None, teacher_id=None):
    periods = rows("SELECT * FROM timetable_periods ORDER BY start_time, id")
    where, args = ["s.set_id=?"], [sid]
    if class_id:
        where.append("s.class_id=?"); args.append(class_id)
    if teacher_id:
        where.append("s.teacher_id=?"); args.append(teacher_id)
    slots = rows(_SLOT_SQL + " WHERE " + " AND ".join(where), args)
    cols = [{"key": "time", "label": "Time", "w": 1.2}] + [{"key": f"d{d}", "label": DAYS[d], "w": 2} for d in (1, 2, 3, 4, 5)]
    out = []
    for p in periods:
        r = {"time": f"{p['label']} {p['start_time']}-{p['end_time']}"}
        for d in (1, 2, 3, 4, 5):
            if p["kind"] != "lesson":
                r[f"d{d}"] = p["kind"].title()
                continue
            here = [s for s in slots if s["weekday"] == d and s["period_id"] == p["id"]]
            r[f"d{d}"] = "; ".join(f"{s['subject_name']} ({s['class_name'] if teacher_id else (s['teacher_name'] or 'no teacher')})" for s in here) or ""
        out.append(r)
    return cols, out


@bp.get("/timetable/sets/<int:sid>/export")
@require()
def export_set(sid):
    u = current_user()
    s = _set_or_404(sid)
    if s["status"] != "published" and not _is_staff(u, "timetable.manage", "timetable.publish"):
        raise ApiError(403, "That timetable has not been published.", code="forbidden")
    cid, tid = arg_int("class_id"), arg_int("teacher_id")
    subject = scalar("SELECT name FROM classes WHERE id=?", (cid,)) if cid else (scalar("SELECT u.full_name FROM teachers t JOIN users u ON u.id=t.user_id WHERE t.id=?", (tid,)) if tid else "All classes")
    cols, data = _grid_blocks(sid, cid, tid)
    title = f"Timetable: {subject}"
    sub = f"{_term_label(s['term_id'])} | {s['name']} | version {s['version'] or 'draft'} ({s['status']})"
    fmt = request.args.get("format", "pdf")
    with tx():
        audit("timetable.export", "timetable_set", sid, {"format": fmt})
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("_") or "timetable"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([c["label"] for c in cols])
        for r in data:
            w.writerow([r.get(c["key"], "") for c in cols])
        return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{safe}.csv"'})
    doc = {"kind": "timetable", "title": title, "subtitle": sub, "school": _school_doc_header(), "generated_at": local_now().strftime("%Y-%m-%d %H:%M"), "generated_by": u["full_name"],
           "blocks": [{"type": "table", "columns": cols, "rows": data}], "footer": settings.get("report_footer")}
    logo = settings.get_raw("logo_file")
    pdf = render_pdf(doc, str(tenancy.upload_dir() / "branding" / Path(logo).name) if logo else None)
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"', "Cache-Control": "no-store"})


# ------------------------------------------------------------------ notices
@bp.get("/timetable/notices")
@require()
def notices():
    u = current_user()
    if _is_staff(u):
        items = rows("SELECT * FROM timetable_notices ORDER BY id DESC LIMIT 50")
    elif u.get("teacher_id"):
        items = rows("SELECT * FROM timetable_notices WHERE teacher_id=? ORDER BY id DESC LIMIT 50", (u["teacher_id"],))
    else:
        items = []
    return jsonify({"notices": items})


# ------------------------------------------------------------------ examination timetable
EXAM_TYPES = sch.EXAM_TYPES


def _exam_set_or_404(sid):
    s = row("SELECT * FROM exam_schedules WHERE id=?", (sid,))
    if not s:
        raise ApiError(404, "Exam timetable not found.")
    return s


def _exam_public(s):
    r = dict(s)
    r["type_label"] = EXAM_TYPES.get(s["exam_type"], s["exam_type"])
    r["term_label"] = _term_label(s["term_id"])
    r["papers"] = scalar("SELECT COUNT(*) FROM exam_papers WHERE schedule_id=?", (s["id"],)) or 0
    r["pending_changes"] = bool(s["status"] == "published" and s["published_at"] and s["updated_at"] > s["published_at"])
    return r


def _can_see_exam(u, s):
    if s["status"] != "published" and not _is_staff(u, "timetable.exams", "timetable.publish"):
        raise ApiError(403, "That exam timetable has not been published.", code="forbidden")


@bp.get("/exam-schedules")
@require()
def list_exam_schedules():
    u = current_user()
    staff = _is_staff(u, "timetable.exams", "timetable.publish")
    items = rows("SELECT * FROM exam_schedules" + ("" if staff else " WHERE status='published'") + " ORDER BY (status='published') DESC, id DESC")
    out = []
    for s in items:
        r = _exam_public(s)
        if staff:
            r["validation"] = sch.validate_exam_schedule(s["id"])["status"]
        out.append(r)
    return jsonify({"schedules": out, "types": EXAM_TYPES})


@bp.post("/exam-schedules")
@require("timetable.exams")
def create_exam_schedule():
    d = body()
    name = str(d.get("name") or "").strip()[:100]
    if not name:
        raise ApiError(422, "Give the exam timetable a name.", fields={"name": "Required."})
    if d.get("exam_type") not in EXAM_TYPES:
        raise ApiError(422, "Choose the exam type.", fields={"exam_type": "Required."})
    term = int(d["term_id"]) if d.get("term_id") else None
    year = None
    if term:
        t = row("SELECT year_id FROM academic_terms WHERE id=?", (term,))
        if not t:
            raise ApiError(404, "Term not found.")
        year = t["year_id"]
    with tx():
        sid = insert("INSERT INTO exam_schedules(name, year_id, term_id, exam_type) VALUES (?,?,?,?)", (name, year, term, d["exam_type"]))
        if d.get("copy_from"):
            _exam_set_or_404(int(d["copy_from"]))
            execute("INSERT INTO exam_papers(schedule_id, class_id, subject_id, exam_date, start_time, end_time, duration_min, room_id, invigilator_id, instructions) "
                    "SELECT ?, class_id, subject_id, exam_date, start_time, end_time, duration_min, room_id, invigilator_id, instructions FROM exam_papers WHERE schedule_id=?", (sid, int(d["copy_from"])))
        audit("examtt.create", "exam_schedule", sid, {"name": name})
    return jsonify({"id": sid}), 201


@bp.delete("/exam-schedules/<int:sid>")
@require("timetable.exams")
def delete_exam_schedule(sid):
    s = _exam_set_or_404(sid)
    if s["status"] == "published":
        raise ApiError(409, "Unpublish the exam timetable before deleting it.")
    with tx():
        execute("DELETE FROM exam_schedules WHERE id=?", (sid,))
        audit("examtt.delete", "exam_schedule", sid, {"name": s["name"]})
    return jsonify({"ok": True})


_PAPER_SQL = ("SELECT p.id, p.schedule_id, p.class_id, c.name class_name, p.subject_id, s.name subject_name, p.exam_date, p.start_time, p.end_time, p.duration_min, p.room_id, r.name venue, "
              "p.invigilator_id, u.full_name invigilator, p.instructions, e.name schedule_name, e.exam_type FROM exam_papers p JOIN classes c ON c.id=p.class_id JOIN subjects s ON s.id=p.subject_id "
              "JOIN exam_schedules e ON e.id=p.schedule_id LEFT JOIN rooms r ON r.id=p.room_id LEFT JOIN teachers t ON t.id=p.invigilator_id LEFT JOIN users u ON u.id=t.user_id")


@bp.get("/exam-schedules/<int:sid>")
@require()
def get_exam_schedule(sid):
    u = current_user()
    s = _exam_set_or_404(sid)
    _can_see_exam(u, s)
    where, args = ["p.schedule_id=?"], [sid]
    for key, col in (("class_id", "p.class_id"), ("subject_id", "p.subject_id"), ("invigilator_id", "p.invigilator_id"), ("room_id", "p.room_id")):
        if arg_int(key):
            where.append(f"{col}=?"); args.append(arg_int(key))
    if request.args.get("date"):
        where.append("p.exam_date=?"); args.append(request.args["date"])
    if request.args.get("from"):
        where.append("p.exam_date>=?"); args.append(request.args["from"])
    if request.args.get("to"):
        where.append("p.exam_date<=?"); args.append(request.args["to"])
    papers = rows(_PAPER_SQL + " WHERE " + " AND ".join(where) + " ORDER BY p.exam_date, p.start_time, c.name", args)
    out = {"schedule": _exam_public(s), "papers": papers}
    if _is_staff(u, "timetable.exams", "timetable.publish"):
        out["validation"] = sch.validate_exam_schedule(sid)
    return jsonify(out)


def _paper_data(sid, d, existing=None):
    cid = int(d.get("class_id") or (existing["class_id"] if existing else 0))
    sub = int(d.get("subject_id") or (existing["subject_id"] if existing else 0))
    if not scalar("SELECT 1 FROM classes WHERE id=?", (cid,)):
        raise ApiError(404, "Class not found.", fields={"class_id": "Required."})
    if not scalar("SELECT 1 FROM subjects WHERE id=?", (sub,)):
        raise ApiError(404, "Subject not found.", fields={"subject_id": "Required."})
    dt = str(d.get("exam_date") or (existing["exam_date"] if existing else "")).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt):
        raise ApiError(422, "Choose the exam date.", fields={"exam_date": "Required."})
    st = _time(d.get("start_time", existing["start_time"] if existing else None), "Start time")
    if d.get("end_time"):
        en = _time(d["end_time"], "End time")
    elif d.get("duration_min"):
        m = sch._mins(st) + int(d["duration_min"])
        if m >= 24 * 60:
            raise ApiError(422, "The paper would run past midnight.")
        en = f"{m // 60:02d}:{m % 60:02d}"
    else:
        raise ApiError(422, "Give an end time or a duration.", fields={"end_time": "Required."})
    if en <= st:
        raise ApiError(422, "The end time must be after the start time.", fields={"end_time": "Before the start."})
    dur = sch.exam_duration(st, en)
    if dur < 15 or dur > 360:
        raise ApiError(422, "A paper must last between 15 minutes and 6 hours.", fields={"end_time": "Invalid duration."})
    room = int(d["room_id"]) if d.get("room_id") else None
    inv = int(d["invigilator_id"]) if d.get("invigilator_id") else None
    if room and not scalar("SELECT 1 FROM rooms WHERE id=? AND is_active=1", (room,)):
        raise ApiError(404, "Venue not found.")
    if inv and not scalar("SELECT 1 FROM teachers WHERE id=?", (inv,)):
        raise ApiError(404, "Invigilator not found.")
    return {"class_id": cid, "subject_id": sub, "exam_date": dt, "start_time": st, "end_time": en, "duration_min": dur, "room_id": room, "invigilator_id": inv, "instructions": str(d.get("instructions") or "").strip()[:1000] or None}


def _paper_conflicts(sid, p, exclude=None):
    """Immediate clash messages for a paper (errors only), so the form can refuse a bad save."""
    out = []
    for q in rows("SELECT p.*, c.name class_name, e.name sched FROM exam_papers p JOIN exam_schedules e ON e.id=p.schedule_id JOIN classes c ON c.id=p.class_id "
                  "WHERE e.status<>'archived' AND p.exam_date=? AND p.start_time<? AND ?<p.end_time AND p.id<>?", (p["exam_date"], p["end_time"], p["start_time"], exclude or 0)):
        if q["class_id"] == p["class_id"]:
            out.append(f"{q['class_name']} already has a paper at that time ({q['start_time']}-{q['end_time']}).")
        if p["invigilator_id"] and q["invigilator_id"] == p["invigilator_id"]:
            out.append(f"That invigilator is already invigilating {q['class_name']} at that time.")
        if p["room_id"] and q["room_id"] == p["room_id"]:
            out.append(f"That venue is already booked for {q['class_name']} at that time.")
    return out


def _save_paper(sid, d, pid=None):
    s = _exam_set_or_404(sid)
    if s["status"] == "archived":
        raise ApiError(409, "Archived exam timetables cannot be edited.")
    existing = row("SELECT * FROM exam_papers WHERE id=?", (pid,)) if pid else None
    p = _paper_data(sid, d, existing)
    clashes = _paper_conflicts(sid, p, pid)
    if clashes and not d.get("allow_conflicts"):
        e = ApiError(409, clashes[0], code="exam_clash", fields={"conflicts": clashes})
        e.suggestions = sch.suggest_exam_slots(sid, p["class_id"], p["duration_min"], p["invigilator_id"], p["room_id"], pid)
        raise e
    if scalar("SELECT 1 FROM exam_papers WHERE schedule_id=? AND class_id=? AND subject_id=? AND id<>?", (sid, p["class_id"], p["subject_id"], pid or 0)):
        raise ApiError(409, "That class already has a paper for this subject in this timetable.", code="duplicate_paper")
    with tx():
        if pid:
            execute("UPDATE exam_papers SET class_id=?, subject_id=?, exam_date=?, start_time=?, end_time=?, duration_min=?, room_id=?, invigilator_id=?, instructions=? WHERE id=?",
                    (p["class_id"], p["subject_id"], p["exam_date"], p["start_time"], p["end_time"], p["duration_min"], p["room_id"], p["invigilator_id"], p["instructions"], pid))
        else:
            pid = insert("INSERT INTO exam_papers(schedule_id, class_id, subject_id, exam_date, start_time, end_time, duration_min, room_id, invigilator_id, instructions) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (sid, p["class_id"], p["subject_id"], p["exam_date"], p["start_time"], p["end_time"], p["duration_min"], p["room_id"], p["invigilator_id"], p["instructions"]))
        execute("UPDATE exam_schedules SET updated_at=? WHERE id=?", (utcnow_iso(), sid))
        audit("examtt.paper_save", "exam_paper", pid, {"schedule": sid, "date": p["exam_date"]})
        if s["status"] == "published" and p["invigilator_id"]:
            _notice("exam_changed", "Exam schedule changed", f"An exam paper on {p['exam_date']} {p['start_time']} in '{s['name']}' was updated.", teacher_id=p["invigilator_id"])
    return pid


@bp.post("/exam-schedules/<int:sid>/papers")
@require("timetable.exams")
def add_paper(sid):
    return jsonify({"id": _save_paper(sid, body())}), 201


@bp.put("/exam-papers/<int:pid>")
@require("timetable.exams")
def edit_paper(pid):
    r = row("SELECT schedule_id FROM exam_papers WHERE id=?", (pid,))
    if not r:
        raise ApiError(404, "Paper not found.")
    _save_paper(r["schedule_id"], body(), pid)
    return jsonify({"ok": True})


@bp.delete("/exam-papers/<int:pid>")
@require("timetable.exams")
def delete_paper(pid):
    r = row("SELECT schedule_id FROM exam_papers WHERE id=?", (pid,))
    if not r:
        raise ApiError(404, "Paper not found.")
    with tx():
        execute("DELETE FROM exam_papers WHERE id=?", (pid,))
        execute("UPDATE exam_schedules SET updated_at=? WHERE id=?", (utcnow_iso(), r["schedule_id"]))
        audit("examtt.paper_delete", "exam_paper", pid)
    return jsonify({"ok": True})


@bp.get("/exam-schedules/<int:sid>/suggest")
@require("timetable.exams")
def exam_suggest(sid):
    _exam_set_or_404(sid)
    cid = arg_int("class_id")
    if not cid:
        raise ApiError(422, "Choose a class.")
    return jsonify({"suggestions": sch.suggest_exam_slots(sid, cid, arg_int("duration_min", 120), arg_int("invigilator_id"), arg_int("room_id"), arg_int("exclude_paper"))})


def _exam_action(sid, action):
    u = current_user()
    s = _exam_set_or_404(sid)
    with tx():
        if action == "publish":
            v = sch.validate_exam_schedule(sid)
            if v["status"] == "red":
                _notice("conflict", "Exam timetable conflicts detected", f"'{s['name']}' cannot be published: {v['counts']['error']} conflict(s) need fixing.")
                raise ApiError(409, f"This exam timetable has {v['counts']['error']} conflict(s) and cannot be published until they are fixed.", code="has_conflicts")
            if s["status"] == "archived":
                raise ApiError(409, "Archived exam timetables cannot be published. Duplicate it first.")
            ver = (s["version"] or 0) + 1
            was = s["status"] == "published"
            execute("UPDATE exam_schedules SET status='published', version=?, published_at=?, published_by=?, updated_at=? WHERE id=?", (ver, utcnow_iso(), u["id"], utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('exam',?,?,?,?)", (sid, ver, "updated" if was else "published", u["id"]))
            _notice("exam_published", "Exam timetable " + ("updated" if was else "published"), f"'{s['name']}' is now version {ver}.")
            for t in rows("SELECT DISTINCT invigilator_id FROM exam_papers WHERE schedule_id=? AND invigilator_id IS NOT NULL", (sid,)):
                _notice("exam_published", "You have invigilation duties", f"'{s['name']}' version {ver} is published. Check your exam duties.", teacher_id=t["invigilator_id"])
        elif action == "unpublish":
            if s["status"] != "published":
                raise ApiError(409, "This exam timetable is not published.")
            execute("UPDATE exam_schedules SET status='draft', updated_at=? WHERE id=?", (utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('exam',?,?,'unpublished',?)", (sid, s["version"], u["id"]))
        else:
            execute("UPDATE exam_schedules SET status='archived', updated_at=? WHERE id=?", (utcnow_iso(), sid))
            execute("INSERT INTO timetable_publications(kind, ref_id, version, action, user_id) VALUES ('exam',?,?,'archived',?)", (sid, s["version"], u["id"]))
        audit("examtt." + action, "exam_schedule", sid, {"name": s["name"]})
    return jsonify({"ok": True, "schedule": _exam_public(_exam_set_or_404(sid))})


@bp.post("/exam-schedules/<int:sid>/<action>")
@require("timetable.publish")
def exam_publish_action(sid, action):
    if action not in ("publish", "unpublish", "archive"):
        raise ApiError(404, "Unknown action.")
    return _exam_action(sid, action)


@bp.get("/exam-schedules/<int:sid>/export")
@require()
def export_exam(sid):
    u = current_user()
    s = _exam_set_or_404(sid)
    _can_see_exam(u, s)
    where, args = ["p.schedule_id=?"], [sid]
    for key, col in (("class_id", "p.class_id"), ("subject_id", "p.subject_id"), ("invigilator_id", "p.invigilator_id"), ("room_id", "p.room_id")):
        if arg_int(key):
            where.append(f"{col}=?"); args.append(arg_int(key))
    papers = rows(_PAPER_SQL + " WHERE " + " AND ".join(where) + " ORDER BY p.exam_date, p.start_time, c.name", args)
    cols = [{"key": "exam_date", "label": "Date", "w": 1.3}, {"key": "time", "label": "Time", "w": 1.4}, {"key": "class_name", "label": "Class", "w": 1.2}, {"key": "subject_name", "label": "Subject", "w": 1.6},
            {"key": "duration", "label": "Duration", "w": 1}, {"key": "venue", "label": "Venue", "w": 1.3}, {"key": "invigilator", "label": "Invigilator", "w": 1.6}]
    data = [dict(p, time=f"{p['start_time']}-{p['end_time']}", duration=f"{p['duration_min']} min") for p in papers]
    fmt = request.args.get("format", "pdf")
    with tx():
        audit("examtt.export", "exam_schedule", sid, {"format": fmt})
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", "exam_" + s["name"]).strip("_")
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([c["label"] for c in cols] + ["Instructions"])
        for r in data:
            w.writerow([r.get(c["key"]) or "" for c in cols] + [r.get("instructions") or ""])
        return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{safe}.csv"'})
    blocks = [{"type": "table", "columns": cols, "rows": data, "empty": "No papers."}]
    notes = [f"{p['class_name']} {p['subject_name']}: {p['instructions']}" for p in papers if p["instructions"]]
    if notes:
        blocks.append({"type": "text", "title": "Instructions", "text": "\n".join(notes)})
    doc = {"kind": "exam_timetable", "title": f"Examination timetable: {s['name']}", "subtitle": f"{EXAM_TYPES[s['exam_type']]} | {_term_label(s['term_id'])} | version {s['version'] or 'draft'} ({s['status']})",
           "school": _school_doc_header(), "generated_at": local_now().strftime("%Y-%m-%d %H:%M"), "generated_by": u["full_name"], "blocks": blocks, "footer": settings.get("report_footer")}
    logo = settings.get_raw("logo_file")
    pdf = render_pdf(doc, str(tenancy.upload_dir() / "branding" / Path(logo).name) if logo else None)
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"', "Cache-Control": "no-store"})


@bp.get("/exam-schedules/<int:sid>/history")
@require("timetable.exams", "timetable.publish", any_of=True)
def exam_history(sid):
    return jsonify({"history": rows("SELECT p.*, u.full_name by_name FROM timetable_publications p LEFT JOIN users u ON u.id=p.user_id WHERE p.kind='exam' AND p.ref_id=? ORDER BY p.id DESC", (sid,))})


# ------------------------------------------------------------------ analytics (real records only)
@bp.get("/timetable/analytics")
@require("timetable.manage", "timetable.exams", "timetable.publish", any_of=True)
def analytics():
    u = current_user()
    sid = arg_int("set_id") or _default_set_for_read(u)
    out = {"set": _set_public(_set_or_404(sid)) if sid else None}
    if sid:
        v = sch.validate_set(sid)
        wl = sch.teacher_workload(sid)
        per_day = {DAYS[d]: scalar("SELECT COUNT(*) FROM timetable_slots WHERE set_id=? AND weekday=?", (sid, d)) or 0 for d in (1, 2, 3, 4, 5)}
        subj = rows("SELECT sub.name, COUNT(*) n FROM timetable_slots s JOIN subjects sub ON sub.id=s.subject_id WHERE s.set_id=? GROUP BY sub.id ORDER BY n DESC LIMIT 10", (sid,))
        out.update({"lessons": v["stats"].get("lessons", 0), "validation": v["status"], "conflicts": v["counts"]["error"], "warnings": v["counts"]["warning"],
                    "classes_scheduled": v["stats"].get("classes", 0), "classes_total": scalar("SELECT COUNT(*) FROM classes WHERE is_active=1") or 0,
                    "teachers_scheduled": sum(1 for t in wl if t["lessons"]), "teachers_total": len(wl), "workload": wl, "per_day": per_day, "subjects": subj,
                    "free_periods_total": sum(t["free_periods"] for t in wl), "overloaded": [t["name"] for t in wl if t["overloaded"]]})
        rooms = rows("SELECT r.name, COUNT(*) n FROM timetable_slots s JOIN rooms r ON r.id=s.room_id WHERE s.set_id=? GROUP BY r.id ORDER BY n DESC", (sid,))
        out["room_usage"] = rooms
    ex = rows("SELECT * FROM exam_schedules WHERE status<>'archived' ORDER BY id DESC")
    out["exams"] = {"schedules": len(ex), "published": sum(1 for e in ex if e["status"] == "published"), "papers": scalar("SELECT COUNT(*) FROM exam_papers p JOIN exam_schedules e ON e.id=p.schedule_id WHERE e.status<>'archived'") or 0,
                    "by_type": [{"type": EXAM_TYPES[k], "n": n} for k, n in ((r["exam_type"], r["n"]) for r in rows("SELECT exam_type, COUNT(*) n FROM exam_schedules WHERE status<>'archived' GROUP BY exam_type"))],
                    "conflicts": sum(sch.validate_exam_schedule(e["id"])["counts"]["error"] for e in ex if scalar("SELECT 1 FROM exam_papers WHERE schedule_id=?", (e["id"],)))}
    return jsonify(out)



# ------------------------------------------------------------------ calendar
# ------------------------------------------------------------------ calendar
@bp.get("/calendar")
@require()
def list_events():
    frm, to = request.args.get("from") or "0000-01-01", request.args.get("to") or "9999-12-31"
    items = rows("SELECT id, title, description, kind, start_date, end_date FROM calendar_events WHERE end_date >= ? AND start_date <= ? ORDER BY start_date, id", (frm, to))
    return jsonify({"events": items})


@bp.post("/calendar")
@require("calendar.manage")
def add_event():
    u = current_user()
    d = body()
    data = (V(d).str("title", "Title", max_len=120).str("description", "Details", required=False, max_len=500)
            .enum("kind", ("event", "holiday", "exam", "meeting", "deadline"), "Type", required=False, default="event")
            .date("start_date", "Start date").date("end_date", "End date", required=False)).done()
    end = data["end_date"] or data["start_date"]
    if end < data["start_date"]:
        raise ApiError(422, "The end date cannot be before the start date.", fields={"end_date": "Before the start date."})
    with tx():
        eid = insert("INSERT INTO calendar_events(title, description, kind, start_date, end_date, created_by) VALUES (?,?,?,?,?,?)",
                     (data["title"], data["description"], data["kind"], data["start_date"], end, u["id"]))
        audit("calendar.create", "calendar_event", eid, {"title": data["title"]})
    return jsonify({"id": eid}), 201


@bp.delete("/calendar/<int:eid>")
@require("calendar.manage")
def del_event(eid):
    with tx():
        if not execute("DELETE FROM calendar_events WHERE id=?", (eid,)).rowcount:
            raise ApiError(404, "Event not found.")
        audit("calendar.delete", "calendar_event", eid)
    return jsonify({"ok": True})
