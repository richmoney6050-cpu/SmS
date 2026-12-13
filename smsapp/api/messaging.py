"""Guardians, result publication and sending results to parents by SMS / WhatsApp."""
import json

from flask import Blueprint, current_app, jsonify, request

from .. import calc, messaging as M, settings, tenancy
from ..audit import audit
from ..db import execute, insert, row, rows, scalar, tx
from ..security import can_see_student, current_user, require, require_class
from ..util import ApiError, V, arg_int, body, utcnow_iso

bp = Blueprint("messaging", __name__, url_prefix="/api")
RANK = {"pending": 0, "sending": 1, "failed": 1, "sent": 2, "delivered": 3, "read": 4}


# ------------------------------------------------------------------ guardians
def _guardian_dict(g):
    return {k: g[k] for k in ("id", "student_id", "full_name", "relationship", "phone", "whatsapp_phone", "email", "is_primary", "is_emergency", "can_receive_results")}


def _guardian_fields(d, current=None):
    v = (V(d).str("full_name", "Name", min_len=2, max_len=120).str("relationship", "Relationship", required=False, max_len=40)
         .str("phone", "Phone number", required=False, max_len=40, pattern=r"[0-9+()\s.-]{5,40}", pattern_msg="Enter a valid phone number.")
         .str("whatsapp_phone", "WhatsApp number", required=False, max_len=40, pattern=r"[0-9+()\s.-]{5,40}", pattern_msg="Enter a valid phone number.")
         .str("email", "Email", required=False, max_len=160, pattern=r"[^@\s]+@[^@\s]+\.[^@\s]+", pattern_msg="Enter a valid email address.")
         .bool("is_primary").bool("is_emergency").bool("can_receive_results"))
    data = v.done()
    data["relationship"] = data.get("relationship") or "Guardian"
    # An omitted flag keeps its current value (new guardians default to receiving results); a missing key must not mean "off".
    for k, default in (("is_emergency", 0), ("can_receive_results", 1)):
        if k not in d:
            data[k] = bool(current[k]) if current else bool(default)
    for k in ("phone", "whatsapp_phone", "email"):
        data[k] = data.get(k) or ""
    return data


def _student_or_404(sid):
    st = row("SELECT id, guardian_name, guardian_contact FROM students WHERE id=?", (sid,))
    if not st:
        raise ApiError(404, "Student not found.")
    if not can_see_student(current_user(), sid):
        raise ApiError(403, "You do not have access to this student.", code="student_forbidden")
    return st


def _sync_primary_to_student(sid):
    p = row("SELECT full_name, phone FROM guardians WHERE student_id=? AND is_primary=1", (sid,))
    if p:
        execute("UPDATE students SET guardian_name=?, guardian_contact=? WHERE id=?", (p["full_name"], p["phone"], sid))


@bp.get("/students/<int:sid>/guardians")
@require("students.view")
def list_guardians(sid):
    _student_or_404(sid)
    return jsonify({"guardians": [_guardian_dict(g) for g in rows("SELECT * FROM guardians WHERE student_id=? ORDER BY is_primary DESC, id", (sid,))]})


@bp.post("/students/<int:sid>/guardians")
@require("students.edit")
def add_guardian(sid):
    _student_or_404(sid)
    data = _guardian_fields(body())
    with tx():
        has_primary = scalar("SELECT 1 FROM guardians WHERE student_id=? AND is_primary=1", (sid,))
        if data["is_primary"] or not has_primary:
            execute("UPDATE guardians SET is_primary=0 WHERE student_id=?", (sid,))
            data["is_primary"] = True
        gid = insert("INSERT INTO guardians(student_id, full_name, relationship, phone, whatsapp_phone, email, is_primary, is_emergency, can_receive_results) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (sid, data["full_name"], data["relationship"], data["phone"], data["whatsapp_phone"], data["email"],
                                                      int(data["is_primary"]), int(data["is_emergency"]), int(data["can_receive_results"])))
        _sync_primary_to_student(sid)
        audit("guardian.create", "student", sid, {"guardian": data["full_name"]})
    return jsonify({"id": gid}), 201


@bp.put("/guardians/<int:gid>")
@require("students.edit")
def edit_guardian(gid):
    g = row("SELECT * FROM guardians WHERE id=?", (gid,))
    if not g:
        raise ApiError(404, "Guardian not found.")
    _student_or_404(g["student_id"])
    data = _guardian_fields(body(), g)
    with tx():
        if data["is_primary"] and not g["is_primary"]:
            execute("UPDATE guardians SET is_primary=0 WHERE student_id=?", (g["student_id"],))
        elif g["is_primary"]:
            data["is_primary"] = True  # the primary guardian stays primary until another is chosen
        execute("UPDATE guardians SET full_name=?, relationship=?, phone=?, whatsapp_phone=?, email=?, is_primary=?, is_emergency=?, can_receive_results=?, updated_at=? WHERE id=?",
                (data["full_name"], data["relationship"], data["phone"], data["whatsapp_phone"], data["email"], int(data["is_primary"]), int(data["is_emergency"]),
                 int(data["can_receive_results"]), utcnow_iso(), gid))
        _sync_primary_to_student(g["student_id"])
        audit("guardian.update", "student", g["student_id"], {"guardian": data["full_name"]})
    return jsonify({"ok": True})


@bp.delete("/guardians/<int:gid>")
@require("students.edit")
def delete_guardian(gid):
    g = row("SELECT * FROM guardians WHERE id=?", (gid,))
    if not g:
        raise ApiError(404, "Guardian not found.")
    _student_or_404(g["student_id"])
    with tx():
        execute("DELETE FROM guardians WHERE id=?", (gid,))
        if g["is_primary"]:
            nxt = row("SELECT id FROM guardians WHERE student_id=? ORDER BY id LIMIT 1", (g["student_id"],))
            if nxt:
                execute("UPDATE guardians SET is_primary=1 WHERE id=?", (nxt["id"],))
                _sync_primary_to_student(g["student_id"])
            else:
                execute("UPDATE students SET guardian_name='', guardian_contact='' WHERE id=?", (g["student_id"],))
        audit("guardian.delete", "student", g["student_id"], {"guardian": g["full_name"]})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ publishing results
def _class_ready(eid, cid):
    data = calc.load_exam(eid, [cid])
    subs = data["subjects"]
    if not subs:
        return False, "This class has no subjects in the examination.", subs
    pending = [s["subject_name"] for s in subs if s["status"] != "submitted" or not s["is_complete"]]
    return (not pending), ("Marks are not submitted and complete for: " + ", ".join(pending) + ".") if pending else "", subs


@bp.get("/exams/<int:eid>/publications")
@require("exams.view")
def publications(eid):
    if not scalar("SELECT 1 FROM examinations WHERE id=?", (eid,)):
        raise ApiError(404, "Examination not found.")
    return jsonify({"published": [{"class_id": r["class_id"], "published_at": r["published_at"]} for r in rows("SELECT class_id, published_at FROM exam_publications WHERE examination_id=?", (eid,))]})


@bp.post("/exams/<int:eid>/publish")
@require("exams.publish")
def publish(eid):
    u = current_user()
    if not scalar("SELECT 1 FROM examinations WHERE id=?", (eid,)):
        raise ApiError(404, "Examination not found.")
    cid = require_class(u, body().get("class_id"))
    ok, why, _ = _class_ready(eid, cid)
    if not ok:
        raise ApiError(422, why, code="marks_incomplete")
    with tx():
        execute("INSERT OR IGNORE INTO exam_publications(examination_id, class_id, published_by) VALUES (?,?,?)", (eid, cid, u["id"]))
        audit("results.publish", "examination", eid, {"class_id": cid})
    return jsonify({"ok": True})


@bp.post("/exams/<int:eid>/unpublish")
@require("exams.publish")
def unpublish(eid):
    u = current_user()
    cid = require_class(u, body().get("class_id"))
    with tx():
        execute("DELETE FROM exam_publications WHERE examination_id=? AND class_id=?", (eid, cid))
        audit("results.unpublish", "examination", eid, {"class_id": cid})
    return jsonify({"ok": True})


# ------------------------------------------------------------------ settings
@bp.get("/messaging/status")
@require("messaging.send", "messaging.manage", any_of=True)
def status():
    sms_ok, sms_why = M.sms_ready()
    wa_ok, wa_why = M.whatsapp_ready()
    return jsonify({"sms": {"ready": sms_ok, "provider": M.get("msg_sms_provider"), "problem": None if sms_ok else sms_why},
                    "whatsapp": {"ready": wa_ok, "problem": None if wa_ok else wa_why},
                    "template": M.get("msg_template") or M.TEMPLATE_DEFAULT, "placeholders": M.PLACEHOLDERS})


@bp.get("/messaging/settings")
@require("messaging.manage")
def get_settings():
    cfg = M.public_config()
    cfg["webhook_path"] = f"/api/messaging/webhook/{cfg.pop('webhook_token')}"
    cfg["whatsapp_verify_token"] = M.whatsapp_verify_token()
    return jsonify(cfg)


@bp.put("/messaging/settings")
@require("messaging.manage")
def put_settings():
    with tx():
        M.save_config(body())
        audit("messaging.settings", "settings", None, {"changed": sorted(k for k in body() if k in M.KEYS)})
    return get_settings()


@bp.post("/messaging/test")
@require("messaging.manage")
def test_conn():
    ch = body().get("channel")
    if ch not in ("sms", "whatsapp"):
        raise ApiError(422, "Choose sms or whatsapp.")
    return jsonify(M.test_connection(ch))


# ------------------------------------------------------------------ result preview
def _result_rows(eid, cid):
    exam = row("SELECT e.id, e.name FROM examinations e WHERE e.id=?", (eid,))
    if not exam:
        raise ApiError(404, "Examination not found.")
    cls = row("SELECT id, name FROM classes WHERE id=?", (cid,))
    if not scalar("SELECT 1 FROM exam_publications WHERE examination_id=? AND class_id=?", (eid, cid)):
        raise ApiError(409, "Publish this class's results first. Results are only sent to parents after they are published.", code="not_published")
    data = calc.load_exam(eid, [cid])
    ov = calc.student_overview(data)
    names = {}
    for e in data["entries"]:
        names[e["student_id"]] = (e["student_name"], e["admission_no"])
    out = []
    cc = M.get("msg_country_code") or "233"
    for (c, sid), o in ov.items():
        guardians = []
        for g in rows("SELECT * FROM guardians WHERE student_id=? ORDER BY is_primary DESC, id", (sid,)):
            guardians.append({"id": g["id"], "name": g["full_name"], "relationship": g["relationship"], "phone": g["phone"], "whatsapp_phone": g["whatsapp_phone"],
                              "sms_to": M.normalize_phone(g["phone"], cc), "wa_to": M.normalize_phone(g["whatsapp_phone"] or g["phone"], cc),
                              "is_primary": bool(g["is_primary"]), "can_receive": bool(g["can_receive_results"])})
        msgs = rows("SELECT guardian_id, channel, status, error FROM messages WHERE examination_id=? AND student_id=?", (eid, sid))
        out.append({"student_id": sid, "student_name": names.get(sid, ("", ""))[0], "admission_no": names.get(sid, ("", ""))[1], "class_name": cls["name"],
                    "total": o["total"], "average": o["average"], "grade": o["grade"], "position": o["position"], "ready": o["all_complete"],
                    "guardians": guardians, "messages": [dict(m) for m in msgs]})
    out.sort(key=lambda r: (r["position"] or 9999, r["student_name"].lower()))
    return exam, cls, out


def _ctx(exam, cls, r, guardian_name):
    pos = f"{r['position']}" if r["position"] else "-"
    return {"parent_name": guardian_name or "Parent/Guardian", "school_name": settings.get("school_name"),
            "student_name": r["student_name"], "class": cls["name"], "exam": exam["name"], "total": _n(r["total"]), "average": _n(r["average"]),
            "grade": r["grade"] or "-", "position": pos}


def _n(v):
    return "-" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else str(v))


@bp.get("/messaging/results/preview")
@require("messaging.send")
def preview():
    u = current_user()
    eid, cid = arg_int("exam_id"), require_class(u, arg_int("class_id"))
    exam, cls, data = _result_rows(eid, cid)
    template = request.args.get("template") or M.get("msg_template") or M.TEMPLATE_DEFAULT
    for r in data:
        g = next((x for x in r["guardians"] if x["is_primary"]), r["guardians"][0] if r["guardians"] else None)
        r["preview"] = M.render(template, _ctx(exam, cls, r, g["name"] if g else ""))
        r["sms"] = M.sms_parts(r["preview"])
    return jsonify({"exam": exam["name"], "class": cls["name"], "students": data, "template": template,
                    "sms_ready": M.sms_ready()[0], "whatsapp_ready": M.whatsapp_ready()[0]})


# ------------------------------------------------------------------ queue, send, retry
@bp.post("/messaging/results/queue")
@require("messaging.send")
def queue():
    u = current_user()
    d = body()
    eid, cid = int(d.get("exam_id") or 0), require_class(u, d.get("class_id"))
    channels = [c for c in (d.get("channels") or []) if c in ("sms", "whatsapp")]
    if not channels:
        raise ApiError(422, "Choose SMS, WhatsApp or both.")
    for ch, (ok, why) in (("sms", M.sms_ready()), ("whatsapp", M.whatsapp_ready())):
        if ch in channels and not ok:
            raise ApiError(422, f"{'SMS' if ch == 'sms' else 'WhatsApp'} is not configured, so nothing was sent. {why}", code="not_configured")
    template = str(d.get("template") or M.get("msg_template") or M.TEMPLATE_DEFAULT)
    if len(template) > 1000:
        raise ApiError(422, "The message template is too long.")
    exam, cls, data = _result_rows(eid, cid)
    wanted = {int(x["student_id"]): x.get("guardian_ids") for x in (d.get("items") or []) if isinstance(x, dict) and x.get("student_id")}
    resend = bool(d.get("resend"))
    created = skipped = 0
    with tx():
        for r in data:
            if r["student_id"] not in wanted:
                continue
            if not r["ready"]:
                skipped += 1
                continue
            gs = [g for g in r["guardians"] if (not wanted[r["student_id"]] or g["id"] in wanted[r["student_id"]])]
            if not gs:
                for ch in channels:  # no registered guardian: record it so staff can see why nothing was sent
                    _upsert(eid, r, None, exam, cls, ch, "", "", "missing_contact", "No parent or guardian phone number is registered.", u, resend)
                created += len(channels)
                continue
            if not wanted[r["student_id"]]:
                gs = gs[:1] if not any(g["is_primary"] for g in gs) else [g for g in gs if g["is_primary"]]
            for g in gs:
                text = M.render(template, _ctx(exam, cls, r, g["name"]))
                for ch in channels:
                    to = g["sms_to"] if ch == "sms" else g["wa_to"]
                    if not (g["phone"] or g["whatsapp_phone"]):
                        st, err = "missing_contact", "This guardian has no phone number."
                    elif not g["can_receive"]:
                        skipped += 1
                        continue
                    elif not to:
                        st, err = "invalid_number", f"'{g['phone']}' is not a valid phone number."
                    else:
                        st, err = "pending", None
                    n = _upsert(eid, r, g, exam, cls, ch, to or "", text, st, err, u, resend)
                    created += n
                    skipped += 0 if n else 1
        audit("messages.queue", "examination", eid, {"class_id": cid, "channels": channels, "queued": created})
    return jsonify({"queued": created, "skipped": skipped})


def _upsert(eid, r, g, exam, cls, ch, to, text, status, err, u, resend) -> int:
    """Create the message row, or (only for a failed / unsendable one, or on explicit resend) reset it. Never duplicates."""
    gid = g["id"] if g else None
    cur = row("SELECT id, status FROM messages WHERE examination_id=? AND student_id=? AND guardian_id IS ? AND channel=?", (eid, r["student_id"], gid, ch))
    gname = g["name"] if g else ""
    if cur is None:
        insert("INSERT INTO messages(examination_id, student_id, guardian_id, student_name, guardian_name, class_name, exam_name, channel, to_phone, body, status, error, created_by) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (eid, r["student_id"], gid, r["student_name"], gname, cls["name"], exam["name"], ch, to, text, status, err, u["id"]))
        return 1
    if cur["status"] in ("failed", "invalid_number", "missing_contact") or (resend and cur["status"] not in ("pending", "sending")):
        execute("UPDATE messages SET to_phone=?, body=?, status=?, error=?, provider_ref=NULL, sent_at=NULL, delivered_at=NULL, read_at=NULL, updated_at=? WHERE id=?",
                (to, text, status, err, utcnow_iso(), cur["id"]))
        return 1
    return 0


def _provider_name(ch):
    return "whatsapp-cloud" if ch == "whatsapp" else (M.get("msg_sms_provider") or "")


@bp.post("/messaging/process")
@require("messaging.send")
def process():
    """Send up to `limit` pending messages. The browser calls this repeatedly, which drives the progress bar; each message is
    claimed atomically first, so two open tabs can never send the same message twice."""
    d = body()
    limit = max(1, min(int(d.get("limit") or 5), 20))
    eid = d.get("exam_id")
    # A message stuck in 'sending' for 10+ minutes had an unknown outcome: do not resend automatically.
    execute("UPDATE messages SET status='failed', error='Interrupted while sending. Check the provider before retrying, to avoid a duplicate.', updated_at=? "
            "WHERE status='sending' AND updated_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-10 minutes')", (utcnow_iso(),))
    q = "SELECT id FROM messages WHERE status='pending'" + (" AND examination_id=?" if eid else "") + " ORDER BY id LIMIT ?"
    ids = [r["id"] for r in rows(q, ((int(eid), limit) if eid else (limit,)))]
    done = 0
    for mid in ids:
        with tx():
            cur = get_db_execute("UPDATE messages SET status='sending', attempts=attempts+1, updated_at=? WHERE id=? AND status='pending'", (utcnow_iso(), mid))
        if cur.rowcount != 1:
            continue
        m = row("SELECT * FROM messages WHERE id=?", (mid,))
        try:
            res = M.send_whatsapp(m["to_phone"], m["body"]) if m["channel"] == "whatsapp" else M.send_sms(m["to_phone"], m["body"])
            with tx():
                execute("UPDATE messages SET status='sent', provider=?, provider_ref=?, sent_at=?, error=NULL, updated_at=? WHERE id=?",
                        (_provider_name(m["channel"]), res["ref"] or None, utcnow_iso(), utcnow_iso(), mid))
        except M.SendError as e:
            with tx():
                execute("UPDATE messages SET status=?, provider=?, error=?, updated_at=? WHERE id=?",
                        ("invalid_number" if e.invalid else "failed", _provider_name(m["channel"]), str(e)[:400], utcnow_iso(), mid))
        done += 1
    left = scalar("SELECT COUNT(*) FROM messages WHERE status='pending'" + (" AND examination_id=?" if eid else ""), ((int(eid),) if eid else ()))
    return jsonify({"processed": done, "remaining": left})


def get_db_execute(sql, params):
    from ..db import get_db

    return get_db().execute(sql, params)


@bp.post("/messaging/messages/<int:mid>/retry")
@require("messaging.send")
def retry(mid):
    m = row("SELECT * FROM messages WHERE id=?", (mid,))
    if not m:
        raise ApiError(404, "Message not found.")
    if m["status"] not in ("failed", "invalid_number"):
        raise ApiError(409, "Only failed messages can be retried. A message that was sent is never sent again automatically.")
    # Re-read the guardian's current number (the usual fix for an invalid number).
    to = m["to_phone"]
    if m["guardian_id"]:
        g = row("SELECT phone, whatsapp_phone FROM guardians WHERE id=?", (m["guardian_id"],))
        if g:
            to = M.normalize_phone((g["whatsapp_phone"] or g["phone"]) if m["channel"] == "whatsapp" else g["phone"]) or ""
    if not to:
        raise ApiError(422, "This guardian still has no valid phone number. Correct it in the student's profile first.")
    with tx():
        execute("UPDATE messages SET status='pending', to_phone=?, error=NULL, updated_at=? WHERE id=?", (to, utcnow_iso(), mid))
        audit("messages.retry", "message", mid, {"student": m["student_name"]})
    return jsonify({"ok": True})


@bp.get("/messaging/progress")
@require("messaging.send")
def progress():
    eid = arg_int("exam_id")
    rs = rows("SELECT status, COUNT(*) n FROM messages" + (" WHERE examination_id=?" if eid else "") + " GROUP BY status", ((eid,) if eid else ()))
    return jsonify({"counts": {r["status"]: r["n"] for r in rs}})


@bp.get("/messaging/messages")
@require("messaging.send")
def history():
    where, args = [], []
    for col, key in (("examination_id", "exam_id"), ("channel", "channel"), ("status", "status")):
        v = request.args.get(key)
        if v:
            where.append(f"{col}=?")
            args.append(v)
    q = (request.args.get("q") or "").strip()
    if q:
        where.append("(student_name LIKE ? OR guardian_name LIKE ? OR to_phone LIKE ?)")
        args += [f"%{q}%"] * 3
    w = (" WHERE " + " AND ".join(where)) if where else ""
    page, per = max(arg_int("page", 1), 1), min(arg_int("per_page", 25), 100)
    total = scalar(f"SELECT COUNT(*) FROM messages{w}", args)
    items = rows(f"SELECT id, student_name, guardian_name, class_name, exam_name, channel, to_phone, body, status, provider, provider_ref, error, attempts, created_at, sent_at, delivered_at "
                 f"FROM messages{w} ORDER BY id DESC LIMIT ? OFFSET ?", args + [per, (page - 1) * per])
    return jsonify({"items": items, "total": total, "page": page, "per_page": per})


# ------------------------------------------------------------------ provider callbacks (no login: authenticated by the URL token / signature)
def _bind_school(token: str):
    try:
        sid, sec = token.split(".", 1)
        tenancy.use_school(int(sid))
    except (ValueError, ApiError):
        raise ApiError(404, "Not found.")
    import hmac
    if not sec or not hmac.compare_digest(sec, M.get("msg_webhook_secret") or "!"):
        raise ApiError(404, "Not found.")


def _apply(provider_ref: str, new: str, error: str | None = None) -> bool:
    m = row("SELECT id, status FROM messages WHERE provider_ref=?", (provider_ref,))
    if not m or new not in RANK and new != "failed":
        return False
    if new != "failed" and RANK.get(new, 0) <= RANK.get(m["status"], 0) and m["status"] != "failed":
        return False
    if new == "failed" and m["status"] in ("delivered", "read"):
        return False
    col = {"delivered": ", delivered_at=?", "read": ", read_at=?"}.get(new)
    with tx():
        execute(f"UPDATE messages SET status=?, error=?, updated_at=?{col or ''} WHERE id=?",
                (new, error if new == "failed" else None, utcnow_iso(), *([utcnow_iso()] if col else []), m["id"]))
    return True


@bp.get("/messaging/webhook/<token>")
def webhook_verify(token):
    """WhatsApp subscription handshake."""
    _bind_school(token)
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == M.whatsapp_verify_token():
        return current_app.response_class(request.args.get("hub.challenge", ""), mimetype="text/plain")
    raise ApiError(403, "Verification failed.")


@bp.post("/messaging/webhook/<token>")
def webhook_receive(token):
    _bind_school(token)
    raw = request.get_data()
    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    updated = 0
    if isinstance(payload, dict) and "entry" in payload:  # WhatsApp Cloud API
        if not M.verify_whatsapp_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
            raise ApiError(403, "Bad signature. Set the WhatsApp app secret in Messaging settings.")
        for ent in payload.get("entry", []):
            for ch in ent.get("changes", []):
                for st in (ch.get("value") or {}).get("statuses", []) or []:
                    err = None
                    if st.get("status") == "failed":
                        e = (st.get("errors") or [{}])[0]
                        err = f"{e.get('title') or e.get('message') or 'Delivery failed'} (code {e.get('code')})"
                    new = M.map_status("whatsapp", st.get("status", ""))
                    if new and _apply(st.get("id", ""), new, err):
                        updated += 1
    else:  # SMS delivery report (Arkesel / Hubtel): field names differ, so accept the common ones
        items = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload.get("data"), list) else [payload])
        for it in items:
            if not isinstance(it, dict):
                continue
            ref = next((str(it[k]) for k in ("id", "message_id", "messageId", "MessageId", "sms_id", "uuid") if it.get(k)), "")
            raw_status = next((str(it[k]) for k in ("status", "Status", "delivery_status", "state") if it.get(k)), "")
            new = M.map_status("sms", raw_status)
            if ref and new and _apply(ref, new, it.get("reason") or it.get("description") or raw_status):
                updated += 1
    return jsonify({"ok": True, "updated": updated})
