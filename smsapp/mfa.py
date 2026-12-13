"""Time-based one-time passwords (RFC 6238, SHA-1, 6 digits, 30s) using only the standard library, plus one-time backup codes."""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import quote


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 15
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 10**6:06d}"


def verify(secret: str, code: str, last_step: int = 0, now: float | None = None) -> int | None:
    """Return the matched time step (accepting +/-1 step of clock drift), or None. A step is never accepted twice."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != 6:
        return None
    cur = int((now if now is not None else time.time()) // 30)
    for st in (cur - 1, cur, cur + 1):
        if st > last_step and hmac.compare_digest(_hotp(secret, st), code):
            return st
    return None


def uri(secret: str, username: str, issuer: str) -> str:
    return f"otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"


def new_backup_codes(n: int = 8):
    codes = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(n)]
    return codes, json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes])


def use_backup(stored: str | None, code: str):
    """Return the remaining JSON list if `code` was a valid unused backup code, else None."""
    if not stored:
        return None
    hs = json.loads(stored)
    d = hashlib.sha256(str(code).strip().lower().encode()).hexdigest()
    for x in hs:
        if hmac.compare_digest(x, d):
            hs.remove(x)
            return json.dumps(hs)
    return None
