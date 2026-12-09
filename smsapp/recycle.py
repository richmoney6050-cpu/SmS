"""Soft-delete safety net for students. Deleting still removes the live rows (every list, count and report stays
correct) but first stores the student and every row that would be cascade-deleted with it, so it can be restored."""
import json

from .db import execute, get_db, row, rows, scalar
from .util import ApiError, utcnow_iso


def _children():
    out = []
    for t in rows("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name<>'recycle_bin'"):
        for fk in rows(f"PRAGMA foreign_key_list({t['name']})"):
            if fk["table"] == "students" and fk["on_delete"].upper() == "CASCADE":
                out.append((t["name"], fk["from"]))
    return out


def snapshot_student(sid: int, label: str, user_id) -> int:
    st = row("SELECT * FROM students WHERE id=?", (sid,))
    kids = {}
    for table, col in _children():
        data = rows(f"SELECT * FROM {table} WHERE {col}=?", (sid,))
        if data:
            kids[table] = data
    payload = json.dumps({"student": dict(st), "children": kids}, default=str)
    db = get_db()
    cur = db.execute("INSERT INTO recycle_bin(entity, entity_id, label, payload, deleted_by, deleted_at) VALUES ('student',?,?,?,?,?)",
                     (sid, label, payload, user_id, utcnow_iso()))
    return cur.lastrowid


def list_bin():
    return rows("SELECT id, entity, entity_id, label, deleted_at, deleted_by FROM recycle_bin WHERE restored_at IS NULL ORDER BY id DESC LIMIT 200")


def restore(bin_id: int) -> dict:
    r = row("SELECT * FROM recycle_bin WHERE id=? AND restored_at IS NULL", (bin_id,))
    if not r:
        raise ApiError(404, "That item is not in the recycle bin.")
    data = json.loads(r["payload"])
    st = data["student"]
    if scalar("SELECT 1 FROM students WHERE admission_no=?", (st["admission_no"],)):
        raise ApiError(409, "A student with this admission number already exists, so this one cannot be restored.")

    def ins(table, rec):
        cols = list(rec)
        execute(f"INSERT OR IGNORE INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [rec[c] for c in cols])

    ins("students", st)
    for table, recs in data["children"].items():
        for rec in recs:
            try:
                ins(table, rec)
            except Exception:  # a linked row (e.g. a class since removed) must not block restoring the student
                continue
    execute("UPDATE recycle_bin SET restored_at=? WHERE id=?", (utcnow_iso(), bin_id))
    return {"student_id": st["id"], "label": r["label"]}
