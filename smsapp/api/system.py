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
    p = sysbackup.create_full_backup(current_app._get_current_object(), keep=current_app.config["BACKUP_KEEP"])
    sysbackup.offsite_copy(current_app._get_current_object(), p)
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
