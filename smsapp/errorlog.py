"""Technical error log kept in the master registry. Messages are trimmed and never contain passwords or cookies;
ordinary users only ever see a short reference code."""
import sqlite3
from pathlib import Path

from .util import utcnow_iso

SQL = """CREATE TABLE IF NOT EXISTS error_log (
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, source TEXT NOT NULL, ref TEXT, path TEXT, message TEXT, school_id INTEGER)"""


def record(cfg, source: str, message: str, ref: str = "", path: str = "", school_id=None) -> None:
    try:
        c = sqlite3.connect(Path(cfg["DATA_DIR"]) / "master.db", timeout=5)
        try:
            c.execute(SQL)
            c.execute("INSERT INTO error_log(created_at, source, ref, path, message, school_id) VALUES (?,?,?,?,?,?)",
                      (utcnow_iso(), source[:20], ref[:20], path[:200], message[:1500], school_id))
            c.execute("DELETE FROM error_log WHERE id NOT IN (SELECT id FROM error_log ORDER BY id DESC LIMIT 500)")
            c.commit()
        finally:
            c.close()
    except Exception:  # logging must never break a request
        pass


def recent(cfg, limit=20, school_id=None) -> list[dict]:
    c = sqlite3.connect(Path(cfg["DATA_DIR"]) / "master.db", timeout=5)
    c.row_factory = sqlite3.Row
    try:
        c.execute(SQL)
        if school_id is None:
            q = c.execute("SELECT * FROM error_log ORDER BY id DESC LIMIT ?", (limit,))
        else:
            q = c.execute("SELECT * FROM error_log WHERE school_id=? ORDER BY id DESC LIMIT ?", (school_id, limit))
        return [dict(r) for r in q]
    finally:
        c.close()
