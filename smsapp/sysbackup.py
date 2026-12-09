"""Whole-system backups: the registry, every school's database and every school's uploaded files in ONE zip.

Why this exists: the per-school `.db` backups live next to the live data, so when a host wipes the disk on
redeploy the backups vanish together with the data. A full-system zip can be downloaded (or copied to a
second location with SMS_OFFSITE_BACKUP_DIR) and restored on an empty server in one step.

The zip holds: manifest.json (schools, sha256 of every file, row counts), master.db, and for each school
schools/<id>/school.db plus schools/<id>/uploads/*.  Restoring never trusts names inside the zip: only the
files the manifest lists are read, and each is checked against its hash and SQLite's integrity check.
"""
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

FORMAT = 1
FULL_RE = re.compile(r"^sms-full-\d{8}-\d{6}(-\d+)?\.zip$")
_SAFE = re.compile(r"^(master\.db|schools/\d+/school\.db|schools/\d+/uploads/[^/\\\x00]+)$")
# Tables whose row counts are recorded so a restore can be compared with what was backed up.
COUNT_TABLES = ("users", "students", "attendance_records", "exam_results", "marks", "payments", "classes")


class BackupError(Exception):
    pass


def _full_dir(cfg) -> Path:
    d = Path(cfg["DATA_DIR"]) / "backups" / "full"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _snapshot(src: str, dst: str) -> None:
    s = sqlite3.connect(src, timeout=30)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(db: str) -> dict:
    out = {}
    c = sqlite3.connect(db)
    try:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in COUNT_TABLES:
            if t in names:
                out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    finally:
        c.close()
    return out


def create_full_backup(app, dest_dir: Path | None = None, keep: int | None = None) -> Path:
    from . import tenancy

    cfg = app.config
    dest_dir = Path(dest_dir) if dest_dir else _full_dir(cfg)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"sms-full-{stamp}.zip"
    n = 1
    while dest.exists():
        dest = dest_dir / f"sms-full-{stamp}-{n}.zip"
        n += 1
    with app.app_context():
        schools = tenancy.all_schools()
    tmp_final = dest.with_suffix(".part")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        entries: dict[str, str] = {}
        info = []
        _snapshot(str(Path(cfg["DATA_DIR"]) / "master.db"), str(td / "master.db"))
        entries["master.db"] = str(td / "master.db")
        for sch in schools:
            rel = f"schools/{sch['id']}/school.db"
            (td / "schools" / str(sch["id"])).mkdir(parents=True, exist_ok=True)
            _snapshot(sch["db_path"], str(td / rel))
            entries[rel] = str(td / rel)
            nfiles = 0
            up = Path(sch["upload_dir"])
            if up.is_dir():
                for f in sorted(up.iterdir()):
                    if f.is_file():
                        entries[f"schools/{sch['id']}/uploads/{f.name}"] = str(f)
                        nfiles += 1
            info.append({"id": sch["id"], "name": sch["name"], "counts": _counts(str(td / rel)), "upload_files": nfiles})
        manifest = {"format": FORMAT, "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "schools": info, "files": {k: _sha(Path(v)) for k, v in entries.items()}}
        with zipfile.ZipFile(tmp_final, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=1))
            for k, v in entries.items():
                z.write(v, k)
    tmp_final.rename(dest)
    # A backup that cannot be read back is worthless: verify before reporting success.
    try:
        verify_full_backup(dest)
    except BackupError:
        dest.unlink(missing_ok=True)
        raise
    if keep:
        prune_full(dest_dir, keep)
    return dest


def list_full(dest_dir: Path) -> list[dict]:
    d = Path(dest_dir)
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("sms-full-*.zip"), reverse=True):
        if FULL_RE.match(p.name):
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size,
                        "created_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return out


def prune_full(dest_dir: Path, keep: int) -> None:
    for b in list_full(dest_dir)[keep:]:
        try:
            (Path(dest_dir) / b["name"]).unlink()
        except OSError:
            pass


def _read_manifest(z: zipfile.ZipFile) -> dict:
    try:
        m = json.loads(z.read("manifest.json"))
    except (KeyError, ValueError):
        raise BackupError("This is not an SMS full backup (manifest.json is missing).")
    if m.get("format") != FORMAT or not isinstance(m.get("files"), dict) or "master.db" not in m["files"]:
        raise BackupError("This backup file is damaged or from an unsupported version.")
    return m


def verify_full_backup(path_or_file, extract_to: Path | None = None) -> dict:
    """Check hashes and database integrity. Returns the manifest. With extract_to, also unpacks the listed files."""
    try:
        z = zipfile.ZipFile(path_or_file)
    except zipfile.BadZipFile:
        raise BackupError("That file is not a valid zip archive.")
    with z:
        m = _read_manifest(z)
        names = set(z.namelist())
        total = 0
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(extract_to) if extract_to else Path(scratch)
            for name, digest in m["files"].items():
                if not _SAFE.match(name) or name not in names:
                    raise BackupError(f"The backup lists an unexpected or missing file: {name}")
                info = z.getinfo(name)
                total += info.file_size
                if total > 8 * 1024 ** 3:
                    raise BackupError("The backup is larger than the allowed limit.")
                target = base / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                if _sha(target) != digest:
                    raise BackupError(f"Checksum mismatch for {name}; the backup is corrupted.")
                if name.endswith(".db"):
                    try:
                        c = sqlite3.connect(target)
                        ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                        c.close()
                    except sqlite3.Error as e:
                        raise BackupError(f"{name} is not a readable database: {e}")
                    if ok != "ok":
                        raise BackupError(f"{name} failed its integrity check.")
    return m


def restore_full(app, source, force: bool = False) -> dict:
    """Replace this server's data with a full backup. Without force, only an EMPTY server (no schools) is accepted.

    The current data, if any, is first saved as a full backup so a wrong restore can itself be undone.
    """
    from . import tenancy

    cfg = app.config
    data = Path(cfg["DATA_DIR"])
    with app.app_context():
        tenancy.init_master()
        existing = tenancy.all_schools()
    if existing and not force:
        raise BackupError("This server already has schools. Restoring would replace them; use the command line with --force.")
    safety = None
    if existing:
        safety = create_full_backup(app, keep=None)
    with tempfile.TemporaryDirectory(dir=data) as td:
        td = Path(td)
        m = verify_full_backup(source, extract_to=td)
        # Everything verified: now move it into place.
        for ext in ("", "-wal", "-shm"):
            (data / f"master.db{ext}").unlink(missing_ok=True)
        shutil.copy2(td / "master.db", data / "master.db")
        mc = sqlite3.connect(data / "master.db")
        try:
            mc.execute("DELETE FROM auth_tokens")  # reset links in a backup may be stale; users can request new ones
            mc.commit()
            for sch in m["schools"]:
                sid = int(sch["id"])
                dbp, up, bk = tenancy._paths_for(app, sid, first=(sid == 1))
                Path(dbp).parent.mkdir(parents=True, exist_ok=True)
                for ext in ("", "-wal", "-shm"):
                    Path(dbp + ext).unlink(missing_ok=True)
                shutil.copy2(td / "schools" / str(sid) / "school.db", dbp)
                Path(up).mkdir(parents=True, exist_ok=True)
                Path(bk).mkdir(parents=True, exist_ok=True)
                src_up = td / "schools" / str(sid) / "uploads"
                if src_up.is_dir():
                    for f in src_up.iterdir():
                        shutil.copy2(f, Path(up) / f.name)
                mc.execute("UPDATE schools SET db_path=?, upload_dir=?, backup_dir=? WHERE id=?", (dbp, up, bk, sid))
            mc.commit()
        finally:
            mc.close()
    # Bring restored databases up to the current schema (a backup may come from an older release).
    with app.app_context():
        tenancy.migrate_all(app)
    return {"schools": m["schools"], "created_at": m["created_at"], "safety_backup": safety.name if safety else None}


def offsite_copy(app, path: Path) -> None:
    """Copy a full backup to SMS_OFFSITE_BACKUP_DIR (a second disk, network share or synced folder), if configured."""
    d = app.config.get("OFFSITE_BACKUP_DIR")
    if not d:
        return
    dest = Path(d)
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest / path.name)
    prune_full(dest, app.config["BACKUP_KEEP"])


def note_result(app, ok: bool, detail: str) -> None:
    """Remember the outcome of the latest full backup (shown on the System Health page) and log failures."""
    from . import errorlog
    from .util import utcnow_iso

    c = sqlite3.connect(Path(app.config["DATA_DIR"]) / "master.db", timeout=10)
    try:
        c.execute("CREATE TABLE IF NOT EXISTS system_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for k, v in (("backup_last_status", "ok" if ok else "failed"), ("backup_last_at", utcnow_iso()), ("backup_last_detail", detail)):
            c.execute("INSERT INTO system_state(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        if ok:
            c.execute("INSERT INTO system_state(key, value) VALUES ('backup_last_ok_at', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (utcnow_iso(),))
        c.commit()
    finally:
        c.close()
    if not ok:
        errorlog.record(app.config, "backup", detail)
