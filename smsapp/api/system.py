"""Data-safety endpoints: persistence status, full-system backups, restore on an empty server."""
import tempfile
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file

from .. import persistence, sysbackup, tenancy
from ..db import tx
from ..audit import audit
from ..security import client_ip, current_user, login_limiter, require
from ..util import ApiError

bp = Blueprint("system", __name__, url_prefix="/api/system")


def _owner_only():
    """Full-system backups cover EVERY school, so only the platform owner (super administrator of the first
    school) may take or download them. Other schools use their own per-school backups."""
    u = current_user()
    schools = tenancy.all_schools()
    if not u or "super_admin" != u.get("role") or not schools or tenancy.require_school()["id"] != schools[0]["id"]:
        raise ApiError(403, "Only the platform owner can do that.", code="forbidden")


@bp.get("/status")
@require("backups.manage")
def status():
    st = persistence.status(current_app.config)
    ss = current_app.config.get("SYSTEM_STATE", {})
    owner = True
    try:
        _owner_only()
    except ApiError:
        owner = False
    own = tenancy.backup_dir()
    from .. import backup as bm
    last = (bm.list_backups(str(own)) or [{}])[0].get("created_at")
    out = {"risk": st["risk"], "problems": st["problems"], "boot_count": int(ss.get("boot_count", 0) or 0),
           "first_started": ss.get("created_at"), "last_school_backup": last, "owner": owner}
    if owner:
        full = sysbackup.list_full(sysbackup._full_dir(current_app.config))
        out.update({"data_dir": st["data_dir"], "on_separate_volume": st["on_separate_volume"],
                    "offsite_configured": st["offsite_configured"], "full_backups": full,
                    "last_full_backup": full[0]["created_at"] if full else None})
    return jsonify(out)


@bp.post("/full-backup")
@require("backups.manage")
def full_create():
    _owner_only()
    app = current_app._get_current_object()
    try:
        p = sysbackup.create_full_backup(app, keep=app.config["BACKUP_KEEP"])
        sysbackup.offsite_copy(app, p)
    except Exception as e:
        sysbackup.note_result(app, False, f"{type(e).__name__}: {e}")
        raise
    sysbackup.note_result(app, True, p.name)
    with tx():
        audit("system.full_backup", "backup", p.name)
    return jsonify({"name": p.name}), 201


@bp.get("/full-backup/<name>")
@require("backups.manage")
def full_download(name):
    _owner_only()
    if not sysbackup.FULL_RE.match(name):
        raise ApiError(404, "Backup not found.")
    p = sysbackup._full_dir(current_app.config) / name
    if not p.exists():
        raise ApiError(404, "Backup not found.")
    with tx():
        audit("system.full_backup_download", "backup", name)
    return send_file(p, as_attachment=True, download_name=name)


@bp.post("/full-backup/verify")
@require("backups.manage")
def full_verify():
    """Prove a backup file is restorable (checksums + database integrity) without touching live data."""
    _owner_only()
    f = request.files.get("file")
    if not f:
        raise ApiError(422, "Choose a backup file.")
    with tempfile.TemporaryFile() as t:
        f.save(t)
        t.seek(0)
        try:
            m = sysbackup.verify_full_backup(t)
        except sysbackup.BackupError as e:
            raise ApiError(422, str(e))
    return jsonify({"ok": True, "created_at": m["created_at"], "schools": m["schools"]})


@bp.post("/restore")
def restore_on_empty_server():
    """Public, but ONLY while the server has no school at all (a fresh or wiped server): upload a full backup
    to bring every school, account and record back. Once any school exists this is refused."""
    if tenancy.all_schools():
        raise ApiError(403, "This server already has data; restore is only possible on an empty server.", code="restore_refused")
    if not login_limiter.check("restore:" + client_ip()):
        raise ApiError(429, "Too many attempts. Please wait a few minutes.", code="rate_limited")
    f = request.files.get("file")
    if not f:
        raise ApiError(422, "Choose a backup file.")
    with tempfile.TemporaryFile() as t:
        f.save(t)
        t.seek(0)
        try:
            res = sysbackup.restore_full(current_app._get_current_object(), t)
        except sysbackup.BackupError as e:
            raise ApiError(422, str(e))
    return jsonify({"ok": True, **res})


@bp.post("/client-error")
def client_error():
    """The browser reports a JavaScript error or a page that failed to load. Stored trimmed; rate limited."""
    from .. import errorlog
    from ..util import body

    if not login_limiter.check("cerr:" + client_ip()):
        return jsonify({"ok": False}), 429
    d = body()
    sch = tenancy.current_school()
    errorlog.record(current_app.config, "browser", str(d.get("message", ""))[:1000], "", str(d.get("page", ""))[:200], sch["id"] if sch else None)
    return jsonify({"ok": True})


def _pg_info():
    from .. import pgstore

    st = pgstore.status()
    if st["enabled"]:
        try:
            st["latest_snapshot"] = pgstore.latest_info()
            st["reachable"] = True
        except Exception as e:
            st["reachable"] = False
            st["last_error"] = st["last_error"] or f"{type(e).__name__}: {e}"[:200]
    return st


@bp.post("/postgres-sync")
@require("backups.manage")
def postgres_sync():
    """Copy everything to PostgreSQL right now (platform owner)."""
    from .. import pgstore

    _owner_only()
    if not pgstore.enabled():
        raise ApiError(422, "No PostgreSQL database is connected (set DATABASE_URL).")
    try:
        r = pgstore.push(current_app._get_current_object())
    except Exception as e:
        raise ApiError(502, f"Could not reach the PostgreSQL database: {e}")
    return jsonify({"ok": True, **r})


@bp.get("/diagnostics")
@require("backups.manage")
def diagnostics():
    """Platform owner only: step-by-step checks of the PostgreSQL connection and the local databases (never shows the password)."""
    from .. import diagnose

    _owner_only()
    return jsonify(diagnose.run(current_app._get_current_object()))


@bp.get("/health")
@require("backups.manage")
def health():
    """Administrator-only health report. Platform owner sees server-wide detail; other schools see their own."""
    import os
    import shutil
    import time

    from .. import errorlog
    from ..db import scalar

    cfg = current_app.config
    sch = tenancy.require_school()
    t0 = time.monotonic()
    scalar("SELECT 1")
    db_ms = round((time.monotonic() - t0) * 1000, 1)
    try:
        owner = True
        _owner_only()
    except ApiError:
        owner = False
    ss = {}
    with tenancy.master() as m:
        ss = {r["key"]: r["value"] for r in m.execute("SELECT key, value FROM system_state")}
    dbfile = Path(sch["db_path"])
    out = {
        "status": "ok", "database": {"connected": True, "response_ms": db_ms, "size_bytes": dbfile.stat().st_size if dbfile.exists() else 0},
        "server_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "owner": owner,
        "last_backup": {"status": ss.get("backup_last_status"), "at": ss.get("backup_last_at"), "last_success_at": ss.get("backup_last_ok_at"), "detail": ss.get("backup_last_detail")},
        "errors": errorlog.recent(cfg, 15, None if owner else sch["id"]),
        "persistence": persistence.status(cfg)["risk"],
        "postgres": _pg_info(),
    }
    if owner:
        du = shutil.disk_usage(cfg["DATA_DIR"])
        out["disk"] = {"free_bytes": du.free, "total_bytes": du.total}
        out["schools"] = len(tenancy.all_schools())
        out["boot_count"] = int(ss.get("boot_count", 0) or 0)
        out["errors_last_24h"] = sum(1 for e in out["errors"] if e["created_at"] >= time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400)))
    return jsonify(out)
