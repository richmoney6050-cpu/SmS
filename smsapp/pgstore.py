"""Durable copy of ALL school data in PostgreSQL (e.g. the database Joytree provides), for hosts whose app disk is
erased on every deploy.

How it works: the app keeps using its fast local SQLite files. When DATABASE_URL (or SMS_PG_URL) is set:
  * changes are copied to PostgreSQL as a verified full-system snapshot within ~SMS_PG_SYNC_SECONDS (default 30s)
    of any write, and once more when the app is told to stop (redeploy);
  * on start-up, if the local disk holds no schools (fresh container) the newest complete snapshot is restored
    automatically, so every account, student, attendance mark and result is back before the first request.
A snapshot is only ever replaced after the new one is stored completely; the last SMS_PG_KEEP are kept.
Nothing is pushed while the server has no schools, so an empty disk can never overwrite good data.
"""
import hashlib
import os
import tempfile
import threading
import time
from pathlib import Path

from . import sysbackup
from .pgwire import Conn, PgError, lit

CHUNK = 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS sms_snapshots (
  id BIGSERIAL PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), sha256 TEXT NOT NULL,
  size BIGINT NOT NULL, schools INT NOT NULL, instance TEXT, complete BOOLEAN NOT NULL DEFAULT FALSE);
CREATE TABLE IF NOT EXISTS sms_snapshot_chunks (
  snapshot_id BIGINT NOT NULL REFERENCES sms_snapshots(id) ON DELETE CASCADE, seq INT NOT NULL, data BYTEA NOT NULL,
  PRIMARY KEY (snapshot_id, seq));
"""

_state = {"dirty": False, "last_push": 0.0, "last_ok": None, "last_error": None, "pushing": False}
_lock = threading.Lock()


def url(cfg=None):
    return (os.environ.get("SMS_PG_URL") or os.environ.get("DATABASE_URL") or "").strip()


def enabled() -> bool:
    return url().startswith(("postgres://", "postgresql://"))


def _connect():
    c = Conn(url())
    c.query(SCHEMA)
    return c


def latest_info():
    with _connect() as c:
        r = c.query("SELECT id, created_at::text, size, schools FROM sms_snapshots WHERE complete ORDER BY id DESC LIMIT 1")
    return {"id": int(r[0][0]), "created_at": r[0][1], "size": int(r[0][2]), "schools": int(r[0][3])} if r else None


def push(app, keep: int | None = None) -> dict:
    """Store a fresh verified snapshot in PostgreSQL."""
    from . import tenancy

    keep = keep or int(os.environ.get("SMS_PG_KEEP", "10"))
    with app.app_context():
        n_schools = len(tenancy.all_schools())
    if n_schools == 0:
        return {"skipped": "no schools yet"}
    with tempfile.TemporaryDirectory() as td:
        z = sysbackup.create_full_backup(app, dest_dir=Path(td))
        raw = z.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    with _connect() as c:
        sid = int(c.query(f"INSERT INTO sms_snapshots(sha256, size, schools, instance) VALUES ({lit(sha)}, {len(raw)}, {n_schools}, "
                          f"{lit(app.config.get('SYSTEM_STATE', {}).get('instance_id'))}) RETURNING id")[0][0])
        try:
            for seq, off in enumerate(range(0, len(raw), CHUNK)):
                c.query(f"INSERT INTO sms_snapshot_chunks(snapshot_id, seq, data) VALUES ({sid}, {seq}, {lit(raw[off:off + CHUNK])})")
            c.query(f"UPDATE sms_snapshots SET complete=TRUE WHERE id={sid}")
        except Exception:
            c.query(f"DELETE FROM sms_snapshots WHERE id={sid}")
            raise
        c.query(f"DELETE FROM sms_snapshots WHERE id NOT IN (SELECT id FROM sms_snapshots WHERE complete ORDER BY id DESC LIMIT {int(keep)}) AND complete")
    return {"id": sid, "size": len(raw), "schools": n_schools}


def fetch_latest() -> tuple[bytes, dict] | None:
    with _connect() as c:
        meta = c.query("SELECT id, sha256, size, created_at::text FROM sms_snapshots WHERE complete ORDER BY id DESC LIMIT 1")
        if not meta:
            return None
        sid, sha, size, created = int(meta[0][0]), meta[0][1], int(meta[0][2]), meta[0][3]
        buf = bytearray()
        seq = 0
        while len(buf) < size:
            r = c.query(f"SELECT encode(data,'hex') FROM sms_snapshot_chunks WHERE snapshot_id={sid} AND seq={seq}")
            if not r:
                raise PgError("A stored snapshot is incomplete")
            buf += bytes.fromhex(r[0][0])
            seq += 1
    if hashlib.sha256(buf).hexdigest() != sha:
        raise PgError("The stored snapshot failed its checksum")
    return bytes(buf), {"id": sid, "created_at": created}


def restore_if_needed(app) -> str | None:
    """Called at start-up BEFORE the app touches its data. Restores only when the local disk has no schools."""
    if not enabled():
        return None
    import sqlite3

    master = Path(app.config["DATA_DIR"]) / "master.db"
    if master.exists():
        try:
            c = sqlite3.connect(master)
            has = c.execute("SELECT COUNT(*) FROM schools").fetchone()[0]
            c.close()
            if has:
                return None  # local data present: it is the source of truth
        except sqlite3.Error:
            pass
    try:
        got = fetch_latest()
    except Exception as e:  # database unreachable: start normally, say so loudly
        app.logger.error("DURABLE STORAGE: cannot read PostgreSQL snapshot: %s", e)
        _state["last_error"] = f"restore check failed: {e}"
        return None
    if not got:
        app.logger.info("DURABLE STORAGE: no snapshot in PostgreSQL yet (first run).")
        return None
    raw, meta = got
    Path(app.config["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".zip", dir=app.config["DATA_DIR"]) as t:
        t.write(raw)
        t.flush()
        res = sysbackup.restore_full(app, t.name)
    app.logger.warning("DURABLE STORAGE: restored %d school(s) from the PostgreSQL snapshot made %s", len(res["schools"]), meta["created_at"])
    return meta["created_at"]


def mark_dirty():
    _state["dirty"] = True


def status() -> dict:
    return {"enabled": enabled(), "last_ok": _state["last_ok"], "last_error": _state["last_error"], "pending": _state["dirty"]}


def _do_push(app):
    with _lock:
        _state["dirty"] = False
        try:
            r = push(app)
            if not r.get("skipped"):
                _state["last_ok"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                _state["last_error"] = None
            _state["last_push"] = time.time()
        except Exception as e:
            _state["dirty"] = True
            _state["last_error"] = f"{type(e).__name__}: {e}"[:300]
            app.logger.error("DURABLE STORAGE: sync to PostgreSQL failed: %s", e)


def start_background(app):
    """Debounced sync thread + final sync when the process is asked to stop (a redeploy sends SIGTERM)."""
    if not enabled():
        return
    import atexit
    import signal

    interval = float(os.environ.get("SMS_PG_SYNC_SECONDS", "30"))
    stop = threading.Event()

    def loop():
        _state["dirty"] = True  # first sync shortly after boot
        while not stop.wait(5):
            if _state["dirty"] and time.time() - _state["last_push"] >= interval:
                _do_push(app)

    threading.Thread(target=loop, daemon=True, name="pg-sync").start()

    def final(*_):
        stop.set()
        if _state["dirty"]:
            _do_push(app)

    atexit.register(final)
    if threading.current_thread() is threading.main_thread():
        prev = signal.getsignal(signal.SIGTERM)

        def on_term(sig, frm):
            final()
            if callable(prev):
                prev(sig, frm)
            else:
                raise SystemExit(0)

        try:
            signal.signal(signal.SIGTERM, on_term)
        except ValueError:
            pass
