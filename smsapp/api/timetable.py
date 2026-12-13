"""Class timetable (with teacher double-booking protection) and the school calendar."""
from flask import Blueprint, jsonify, request

from ..audit import audit
from ..db import execute, insert, row, rows, scalar, tx
from ..security import current_user, require, require_class
from ..util import ApiError, V, arg_int, body

bp = Blueprint("timetable", __name__, url_prefix="/api")
DAYS = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}


def _time(v, label):
    import re
    v = str(v or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
        raise ApiError(422, f"{label} must be a time like 08:30.")
    return v


# ------------------------------------------------------------------ periods
@bp.get("/timetable/periods")
@require()
def periods():
    return jsonify({"periods": rows("SELECT * FROM timetable_periods ORDER BY start_time, id")})


@bp.post("/timetable/periods")
@require("timetable.manage")
def add_period():
    d = body()
    label = str(d.get("label") or "").strip()
    if not label or len(label) > 40:
        raise ApiError(422, "Give the period a short name, such as Period 1 or Break.")
    st, en = _time(d.get("start_time"), "Start time"), _time(d.get("end_time"), "End time")
    if en <= st:
        raise ApiError(422, "The end time must be after the start time.")
    clash = row("SELECT label FROM timetable_periods WHERE start_time < ? AND end_time > ?", (en, st))
    if clash:
        raise ApiError(409, f"This overlaps {clash['label']}.", code="period_overlap")
    with tx():
        pid = insert("INSERT INTO timetable_periods(label, start_time, end_time, is_break) VALUES (?,?,?,?)", (label, st, en, int(bool(d.get("is_break")))))
        audit("timetable.period_add", "period", pid, {"label": label})
    return jsonify({"id": pid}), 201


@bp.delete("/timetable/periods/<int:pid>")
@require("timetable.manage")
def del_period(pid):
    with tx():
        if not execute("DELETE FROM timetable_periods WHERE id=?", (pid,)).rowcount:
            raise ApiError(404, "Period not found.")
        audit("timetable.period_delete", "period", pid)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ slots
_SLOT_SQL = ("SELECT s.id, s.class_id, c.name class_name, s.weekday, s.period_id, s.subject_id, sub.name subject_name, s.teacher_id, u.full_name teacher_name, s.room "
             "FROM timetable_slots s JOIN classes c ON c.id=s.class_id JOIN subjects sub ON sub.id=s.subject_id "
             "LEFT JOIN teachers t ON t.id=s.teacher_id LEFT JOIN users u ON u.id=t.user_id")


@bp.get("/timetable")
@require()
def get_timetable():
    u = current_user()
    cid, tid = arg_int("class_id"), arg_int("teacher_id")
    if cid is None and tid is None:
        tid = u.get("teacher_id")
        if tid is None:
            raise ApiError(422, "Choose a class or a teacher.")
    where, args = [], []
    if cid is not None:
        where.append("s.class_id=?"); args.append(cid)
    if tid is not None:
        where.append("s.teacher_id=?"); args.append(tid)
    items = rows(_SLOT_SQL + " WHERE " + " AND ".join(where) + " ORDER BY s.weekday", args)
    return jsonify({"slots": items, "periods": rows("SELECT * FROM timetable_periods ORDER BY start_time, id"), "days": DAYS})


@bp.put("/timetable/slot")
@require("timetable.manage")
def set_slot():
    """Create or replace one cell. Refuses when the teacher is already teaching another class at that time."""
    u = current_user()
    d = body()
    cid = require_class(u, d.get("class_id"))
    wd, pid, sid = int(d.get("weekday") or 0), int(d.get("period_id") or 0), int(d.get("subject_id") or 0)
    tid = int(d["teacher_id"]) if d.get("teacher_id") else None
    if wd not in DAYS:
        raise ApiError(422, "Choose a day.")
    period = row("SELECT is_break FROM timetable_periods WHERE id=?", (pid,))
    if not period:
        raise ApiError(404, "Period not found.")
    if period["is_break"]:
        raise ApiError(422, "Lessons cannot be placed in a break.")
    if not scalar("SELECT 1 FROM subjects WHERE id=?", (sid,)):
        raise ApiError(404, "Subject not found.")
    if tid:
        busy = row("SELECT c.name class_name FROM timetable_slots s JOIN classes c ON c.id=s.class_id WHERE s.teacher_id=? AND s.weekday=? AND s.period_id=? AND s.class_id<>?", (tid, wd, pid, cid))
        if busy:
            raise ApiError(409, f"That teacher is already teaching {busy['class_name']} at this time.", code="teacher_busy")
    room = str(d.get("room") or "").strip()[:30] or None
    with tx():
        execute("DELETE FROM timetable_slots WHERE class_id=? AND weekday=? AND period_id=?", (cid, wd, pid))
        slot = insert("INSERT INTO timetable_slots(class_id, weekday, period_id, subject_id, teacher_id, room) VALUES (?,?,?,?,?,?)", (cid, wd, pid, sid, tid, room))
        audit("timetable.slot_set", "class", cid, {"weekday": wd, "period_id": pid, "subject_id": sid, "teacher_id": tid})
    return jsonify({"id": slot})


@bp.delete("/timetable/slot/<int:slot_id>")
@require("timetable.manage")
def clear_slot(slot_id):
    with tx():
        if not execute("DELETE FROM timetable_slots WHERE id=?", (slot_id,)).rowcount:
            raise ApiError(404, "Lesson not found.")
        audit("timetable.slot_clear", "slot", slot_id)
    return jsonify({"ok": True})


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
