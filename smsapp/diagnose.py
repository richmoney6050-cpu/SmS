"""Step-by-step diagnostics for the PostgreSQL durable copy and the local databases.

Each check reports ok / warn / fail, how long it took, what was found, and, when something is wrong, what to do about it.
The database password is NEVER included in any output: only host, port, database name and user are shown."""
import os
import socket
import sqlite3
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import pgstore, tenancy
from .pgwire import Conn, PgError


def _step(name, status, detail, hint=None, ms=None):
    return {"name": name, "status": status, "detail": detail, "hint": hint, "ms": ms}


def _hint_for(err: str) -> str:
    e = err.lower()
    if "password authentication failed" in e or "authentication" in e or "no pg_hba" in e:
        return "The server was reached but refused the user name or password. Check them in Joytree > Databases, or reset the password there and update DATABASE_URL."
    if "does not exist" in e and "database" in e:
        return "The server is up but this database name does not exist. Check the name at the end of DATABASE_URL (after the last /)."
    if "refused" in e:
        return "The server actively refused the connection: the database is stopped, or this is the wrong port. Start it in Joytree and check the port number."
    if "timed out" in e or "timeout" in e:
        return "No answer in time: a firewall is probably blocking this app's server, or the database host is down. If the database is on the same Joytree project, use the internal connection string instead of the public one."
    if "name or service not known" in e or "nodename" in e or "getaddrinfo" in e or "resolve" in e:
        return "The host name could not be found. Check the host part of DATABASE_URL for typos."
    if "ssl" in e or "tls" in e:
        return "The secure (TLS) handshake failed. Try adding ?sslmode=disable to DATABASE_URL if the database does not support TLS, or ?sslmode=require if it does."
    if "closed by the database server" in e:
        return "The server closed the connection during login. It may have rejected this client; check the database logs in Joytree."
    return "See the error above, and the database server's own log in Joytree."


def postgres_checks() -> list:
    out = []
    raw = pgstore.url()
    if not raw:
        return [_step("Connection string", "warn", "DATABASE_URL is not set, so no durable copy is kept in PostgreSQL.",
                      "Set DATABASE_URL (Joytree > project > Build Settings > Environment Variables) and redeploy. Until then, data lives only on the server's own disk.")]
    u = urlparse(raw)
    if u.scheme not in ("postgres", "postgresql") or not u.hostname:
        return [_step("Connection string", "fail", "DATABASE_URL is set but is not a valid postgresql:// address.", "It should look like postgresql://USER:PASSWORD@HOST:PORT/DATABASE")]
    host, port, db, user = u.hostname, u.port or 5432, (u.path or "/").lstrip("/") or "(default)", unquote(u.username or "")
    out.append(_step("Connection string", "ok", f"user {user} -> {host}:{port}, database {db}"))
    if u.password and unquote(u.password) in (user, "password", "postgres", "admin", "123456", "12345678"):
        out.append(_step("Password strength", "warn", "The database password is very weak or the same as the user name.",
                         "Anyone who finds the address can read or erase all school data. Change it in Joytree, then update DATABASE_URL."))
    # 1. can the network reach the port at all?
    t = time.time()
    try:
        s = socket.create_connection((host, port), timeout=8)
        s.close()
        out.append(_step("Network reach", "ok", f"{host}:{port} accepts connections", ms=round((time.time() - t) * 1000)))
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        return out + [_step("Network reach", "fail", msg, _hint_for(msg), round((time.time() - t) * 1000))]
    # 2. log in
    t = time.time()
    try:
        c = Conn(raw, timeout=15)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        return out + [_step("Login", "fail", msg[:300], _hint_for(msg), round((time.time() - t) * 1000))]
    try:
        out.append(_step("Login", "ok", "user name and password accepted", ms=round((time.time() - t) * 1000)))
        t = time.time()
        r = c.query("SELECT version(), current_database(), current_user, pg_database_size(current_database())")
        ver = (r[0][0] or "").split(",")[0]
        out.append(_step("Server", "ok", f"{ver}; database {r[0][1]}; size {int(r[0][3]) // 1024} KB", ms=round((time.time() - t) * 1000)))
        # 3. can we create, write, read and delete? (temporary table: leaves nothing behind)
        t = time.time()
        try:
            c.query("CREATE TEMP TABLE sms_diag(x int)")
            c.query("INSERT INTO sms_diag VALUES (42)")
            ok = c.query("SELECT x FROM sms_diag")[0][0] == "42"
            c.query("DELETE FROM sms_diag")
            out.append(_step("Read and write", "ok" if ok else "fail", "created a temporary table, wrote a row, read it back and deleted it" if ok else "wrote a value but read back something different", ms=round((time.time() - t) * 1000)))
        except Exception as e:
            out.append(_step("Read and write", "fail", f"{type(e).__name__}: {e}"[:300], "This user lacks permission to create tables or write. Use the database owner's credentials."))
        # 4. durable-copy tables and the newest snapshot
        t = time.time()
        try:
            c.query(pgstore.SCHEMA)
            n = int(c.query("SELECT count(*) FROM sms_snapshots WHERE complete")[0][0])
            last = c.query("SELECT id, created_at::text, size, schools, extract(epoch from now()-created_at)::bigint FROM sms_snapshots WHERE complete ORDER BY id DESC LIMIT 1")
            if not last:
                out.append(_step("Durable copy", "warn", "connected, but no complete copy of the data has been stored yet.",
                                 "It is created about 30 seconds after the first change is saved. Press 'Sync now' on the System health page, or add a record and wait.", round((time.time() - t) * 1000)))
            else:
                age = int(last[0][4])
                age_txt = f"{age // 3600} h {age % 3600 // 60} min ago" if age >= 3600 else f"{age // 60} min {age % 60} s ago"
                out.append(_step("Durable copy", "ok", f"{n} complete copies kept; newest is {int(last[0][2]) // 1024} KB with {last[0][3]} school(s), made {age_txt}", ms=round((time.time() - t) * 1000)))
        except Exception as e:
            out.append(_step("Durable copy", "fail", f"{type(e).__name__}: {e}"[:300], "Could not create or read the SMS snapshot tables in this database."))
    finally:
        try:
            c.close()
        except Exception:
            pass
    st = pgstore.status()
    if st["last_error"]:
        out.append(_step("Last background sync", "fail", st["last_error"], _hint_for(st["last_error"])))
    elif st["pending"]:
        out.append(_step("Last background sync", "warn", "a change is waiting to be copied (normally within 30 seconds)."))
    else:
        out.append(_step("Last background sync", "ok", f"last success: {st['last_ok'] or 'none yet since this server started'}"))
    return out


def local_checks(app) -> list:
    out = []
    cfg = app.config
    data = Path(cfg["DATA_DIR"])
    from . import persistence
    p = persistence.status(cfg)
    out.append(_step("Data folder", "ok" if p["risk"] == "ok" else ("fail" if p["risk"] == "danger" else "warn"),
                     f"{p['data_dir']} ({'writable' if os.access(data, os.W_OK) else 'NOT writable'})",
                     " ".join(p["problems"]) or None))
    try:
        free = os.statvfs(data).f_bavail * os.statvfs(data).f_frsize
        out.append(_step("Disk space", "ok" if free > 200 * 1048576 else "warn", f"{free // 1048576} MB free", None if free > 200 * 1048576 else "Free some space or enlarge the disk."))
    except Exception:
        pass
    files = [("Master registry", data / "master.db")] + [(f"School database ({s['name']})", s["db_path"]) for s in tenancy.all_schools()]
    for label, path in files:
        t = time.time()
        if not Path(path).exists():
            out.append(_step(label, "fail", f"file missing: {path}", "The data folder was probably wiped. Restore from the PostgreSQL copy or a full backup."))
            continue
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            res = con.execute("PRAGMA integrity_check").fetchone()[0]
            fk = len(con.execute("PRAGMA foreign_key_check").fetchall())
            tables = con.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            con.close()
            bad = res != "ok" or fk
            out.append(_step(label, "fail" if bad else "ok", f"integrity {res}; {fk} broken link(s); {tables} tables; {Path(path).stat().st_size // 1024} KB", "Restore from a recent backup." if bad else None, round((time.time() - t) * 1000)))
        except Exception as e:
            out.append(_step(label, "fail", f"{type(e).__name__}: {e}"[:300]))
    return out


def run(app) -> dict:
    steps = postgres_checks() + local_checks(app)
    worst = "fail" if any(s["status"] == "fail" for s in steps) else ("warn" if any(s["status"] == "warn" for s in steps) else "ok")
    return {"overall": worst, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "steps": steps}
