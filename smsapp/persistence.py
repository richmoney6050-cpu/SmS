"""Is the data folder somewhere that survives a redeploy?  The #1 cause of "my accounts disappeared after an
update" is a database stored on a container's temporary disk. This module detects that situation, keeps a
permanent record of the server's history inside the database, and exposes a plain-language status."""
import os
import sqlite3
from pathlib import Path

from .util import utcnow_iso

BASE_DIR = Path(__file__).resolve().parent.parent


def _mountinfo() -> list[str]:
    try:
        return [l.split()[4] for l in Path("/proc/self/mountinfo").read_text().splitlines()]
    except OSError:
        return []


def _on_own_mount(path: Path) -> bool:
    """True when the folder is (inside) a dedicated mount, i.e. a mounted volume rather than the image's own layer."""
    p = str(path.resolve())
    best = ""
    for mp in _mountinfo():
        if (p == mp or p.startswith(mp.rstrip("/") + "/")) and len(mp) > len(best):
            best = mp
    return best not in ("", "/")


def record_boot(master_path: Path) -> dict:
    """Count starts and remember when this data folder was first created. Stored in master.db itself."""
    c = sqlite3.connect(master_path, timeout=30)
    try:
        c.execute("CREATE TABLE IF NOT EXISTS system_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("INSERT OR IGNORE INTO system_state(key, value) VALUES ('created_at', ?)", (utcnow_iso(),))
        c.execute("INSERT OR IGNORE INTO system_state(key, value) VALUES ('instance_id', lower(hex(randomblob(8))))")
        c.execute("INSERT OR IGNORE INTO system_state(key, value) VALUES ('boot_count', '0')")
        c.execute("UPDATE system_state SET value = CAST(value AS INTEGER) + 1 WHERE key='boot_count'")
        c.execute("INSERT INTO system_state(key, value) VALUES ('last_boot', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (utcnow_iso(),))
        c.commit()
        return dict(c.execute("SELECT key, value FROM system_state").fetchall())
    finally:
        c.close()


def status(cfg: dict) -> dict:
    data = Path(cfg["DATA_DIR"]).resolve()
    inside_app = BASE_DIR in data.parents or data == BASE_DIR
    mount = _on_own_mount(data)
    writable = os.access(data, os.W_OK)
    explicit = "SMS_DATA_DIR" in os.environ
    problems = []
    if not writable:
        problems.append("The data folder is not writable.")
    if inside_app:
        problems.append("The data folder is inside the application folder. Hosting platforms replace that folder on every "
                        "update, which erases schools, students, attendance and results.")
    elif not mount and cfg["ENV"] == "production":
        problems.append("The data folder is not on a separate persistent volume, so it may be erased when the server is rebuilt.")
    if not explicit and cfg["ENV"] == "production":
        problems.append("SMS_DATA_DIR is not set.")
    from . import pgstore
    if pgstore.enabled():
        # Data is mirrored into PostgreSQL and restored automatically on an empty disk, so a temporary disk is not fatal.
        problems = [p for p in problems if "separate persistent volume" not in p and "inside the application folder" not in p and "SMS_DATA_DIR is not set" not in p]
        inside_app = False
    risk = "danger" if (inside_app or not writable) and cfg["ENV"] == "production" else ("warning" if problems else "ok")
    return {"risk": risk, "problems": problems, "data_dir": str(data), "on_separate_volume": mount,
            "inside_app_folder": inside_app, "offsite_configured": bool(cfg.get("OFFSITE_BACKUP_DIR")), "postgres_mirror": pgstore.enabled()}


def enforce(cfg: dict, log) -> None:
    st = status(cfg)
    for p in st["problems"]:
        log.warning("DATA SAFETY: %s", p)
    if cfg.get("REQUIRE_PERSISTENT") and st["risk"] != "ok":
        raise SystemExit("Refusing to start: SMS_REQUIRE_PERSISTENT=1 and the data folder is not safe.\n  - " + "\n  - ".join(st["problems"])
                         + "\nMount a persistent volume and set SMS_DATA_DIR to it (see DEPLOY.md).")
