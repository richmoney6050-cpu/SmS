"""Minimal PostgreSQL client using only the standard library (no driver to install).

Supports what the durable-storage feature needs: TCP (optionally TLS), password / md5 / SCRAM-SHA-256
authentication, and the simple query protocol. Values are sent as escaped literals built by `lit()`.
"""
import base64
import hashlib
import hmac
import os
import socket
import ssl
import struct
from urllib.parse import parse_qs, unquote, urlparse


class PgError(Exception):
    pass


def lit(v) -> str:
    """Quote a Python value as a SQL literal (standard_conforming_strings is on by default in PostgreSQL >= 9.1)."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return "'\\x" + bytes(v).hex() + "'::bytea"
    s = str(v)
    if "\x00" in s:
        raise PgError("NUL character in value")
    return "'" + s.replace("'", "''") + "'"


class Conn:
    def __init__(self, url: str, timeout: float = 20.0):
        u = urlparse(url)
        if u.scheme not in ("postgres", "postgresql"):
            raise PgError("DATABASE_URL must start with postgresql://")
        self.user = unquote(u.username or "postgres")
        self.password = unquote(u.password or "")
        self.host = u.hostname or "localhost"
        self.port = u.port or 5432
        self.db = (u.path or "/").lstrip("/") or self.user
        q = parse_qs(u.query)
        self.sslmode = (q.get("sslmode", ["prefer"])[0]).lower()
        self.sock = None
        self.timeout = timeout
        self._buf = b""
        self._connect()

    # ---- wire helpers
    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise PgError("Connection closed by the database server")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _read(self):
        t = self._recv_exact(1)
        (n,) = struct.unpack("!I", self._recv_exact(4))
        return t, self._recv_exact(n - 4)

    def _send(self, t: bytes, payload: bytes):
        self.sock.sendall(t + struct.pack("!I", len(payload) + 4) + payload)

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.sslmode != "disable":
            s.sendall(struct.pack("!II", 8, 80877103))
            ans = s.recv(1)
            if ans == b"S":
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE  # same as libpq sslmode=require: encrypted, certificate not pinned
                s = ctx.wrap_socket(s, server_hostname=self.host)
            elif self.sslmode in ("require", "verify-ca", "verify-full"):
                raise PgError("The database server does not support TLS but sslmode requires it")
        self.sock = s
        params = f"user\x00{self.user}\x00database\x00{self.db}\x00client_encoding\x00UTF8\x00\x00".encode()
        s.sendall(struct.pack("!II", len(params) + 8, 196608) + params)
        self._auth()

    def _auth(self):
        scram = None
        while True:
            t, p = self._read()
            if t == b"R":
                (code,) = struct.unpack("!I", p[:4])
                if code == 0:
                    continue
                if code == 3:
                    self._send(b"p", self.password.encode() + b"\x00")
                elif code == 5:
                    salt = p[4:8]
                    inner = hashlib.md5(self.password.encode() + self.user.encode()).hexdigest()
                    self._send(b"p", b"md5" + hashlib.md5(inner.encode() + salt).hexdigest().encode() + b"\x00")
                elif code == 10:
                    nonce = base64.b64encode(os.urandom(18)).decode()
                    first_bare = f"n=,r={nonce}"
                    msg = ("n,," + first_bare).encode()
                    self._send(b"p", b"SCRAM-SHA-256\x00" + struct.pack("!I", len(msg)) + msg)
                    scram = {"nonce": nonce, "first_bare": first_bare}
                elif code == 11:
                    server_first = p[4:].decode()
                    kv = dict(x.split("=", 1) for x in server_first.split(","))
                    if not kv["r"].startswith(scram["nonce"]):
                        raise PgError("SCRAM nonce mismatch")
                    salted = hashlib.pbkdf2_hmac("sha256", self.password.encode(), base64.b64decode(kv["s"]), int(kv["i"]))
                    ckey = hmac.new(salted, b"Client Key", "sha256").digest()
                    stored = hashlib.sha256(ckey).digest()
                    final_no_proof = f"c=biws,r={kv['r']}"
                    auth_msg = f"{scram['first_bare']},{server_first},{final_no_proof}".encode()
                    sig = hmac.new(stored, auth_msg, "sha256").digest()
                    proof = base64.b64encode(bytes(a ^ b for a, b in zip(ckey, sig))).decode()
                    skey = hmac.new(salted, b"Server Key", "sha256").digest()
                    scram["server_sig"] = base64.b64encode(hmac.new(skey, auth_msg, "sha256").digest()).decode()
                    self._send(b"p", f"{final_no_proof},p={proof}".encode())
                elif code == 12:
                    if "v=" + scram["server_sig"] != p[4:].decode():
                        raise PgError("Database server signature did not verify")
                else:
                    raise PgError(f"Unsupported authentication method ({code})")
            elif t == b"E":
                raise PgError(self._err(p))
            elif t == b"Z":
                return

    @staticmethod
    def _err(p: bytes) -> str:
        parts = {}
        for f in p.split(b"\x00"):
            if f:
                parts[chr(f[0])] = f[1:].decode("utf-8", "replace")
        return parts.get("M", "database error")

    # ---- public
    def query(self, sql: str) -> list[list]:
        """Run one or more statements; returns the rows of the last statement that produced any."""
        self._send(b"Q", sql.encode() + b"\x00")
        rows, err = [], None
        while True:
            t, p = self._read()
            if t == b"T":
                rows = []
            elif t == b"D":
                (n,) = struct.unpack("!H", p[:2])
                i, row = 2, []
                for _ in range(n):
                    (ln,) = struct.unpack("!i", p[i:i + 4])
                    i += 4
                    if ln == -1:
                        row.append(None)
                    else:
                        row.append(p[i:i + ln].decode("utf-8", "replace"))
                        i += ln
                rows.append(row)
            elif t == b"E":
                err = self._err(p)
            elif t == b"Z":
                if err:
                    raise PgError(err)
                return rows

    def close(self):
        try:
            self._send(b"X", b"")
            self.sock.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
