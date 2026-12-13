"""Parent communication: SMS (Arkesel, Hubtel) and WhatsApp Cloud API. Standard library only.

Honesty rules enforced here:
  * nothing is ever marked sent/delivered/read unless the provider's response or report says so;
  * with no provider configured, sending is refused with a clear message instead of pretending;
  * API secrets are stored server-side, never returned to the browser (masked) and may come from environment variables.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import urllib.error
import urllib.request

from . import settings
from .util import ApiError

TEMPLATE_DEFAULT = ("Hello {parent_name}, this is {school_name}. {student_name} ({class}) {exam} Result: "
                    "Total: {total}, Average: {average}%, Grade: {grade}, Position: {position}. Thank you.")
PLACEHOLDERS = ["parent_name", "school_name", "student_name", "class", "exam", "total", "average", "grade", "position"]
GRAPH = "https://graph.facebook.com/v20.0"

# key -> (env var overriding it, is_secret)
KEYS = {
    "msg_sms_provider": (None, False), "msg_sms_sender": ("SMS_SENDER_ID", False), "msg_country_code": (None, False),
    "msg_arkesel_key": ("SMS_ARKESEL_API_KEY", True), "msg_hubtel_id": ("SMS_HUBTEL_CLIENT_ID", False),
    "msg_hubtel_secret": ("SMS_HUBTEL_CLIENT_SECRET", True), "msg_hubtel_base": (None, False),
    "msg_wa_enabled": (None, False), "msg_wa_phone_id": ("WHATSAPP_PHONE_NUMBER_ID", False),
    "msg_wa_token": ("WHATSAPP_ACCESS_TOKEN", True), "msg_wa_template": ("WHATSAPP_TEMPLATE_NAME", False),
    "msg_wa_lang": (None, False), "msg_wa_app_secret": ("WHATSAPP_APP_SECRET", True),
    "msg_wa_verify": (None, True), "msg_webhook_secret": (None, True), "msg_template": (None, False),
}


# ------------------------------------------------------------------ configuration
def get(key: str) -> str:
    env = KEYS[key][0]
    if env and os.environ.get(env):
        return os.environ[env].strip()
    return (settings.get_raw(key, "") or "").strip()


def mask(v: str) -> str:
    return "" if not v else "•" * 6 + v[-3:] if len(v) > 8 else "•" * 6


def public_config() -> dict:
    out = {}
    for k, (env, secret) in KEYS.items():
        v = get(k)
        out[k] = {"set": bool(v), "from_env": bool(env and os.environ.get(env)), "value": (mask(v) if secret else v)}
    out["msg_template"]["value"] = get("msg_template") or TEMPLATE_DEFAULT
    out["msg_country_code"]["value"] = get("msg_country_code") or "233"
    out["webhook_token"] = webhook_token()
    return out


def save_config(d: dict) -> None:
    for k, v in d.items():
        if k not in KEYS or v is None:
            continue
        v = str(v).strip()
        if KEYS[k][1] and (v == "" or v.startswith("•")):
            continue  # blank or the masked placeholder means "keep the stored secret"
        if k == "msg_sms_provider" and v not in ("", "arkesel", "hubtel"):
            raise ApiError(422, "Choose Arkesel, Hubtel or none.")
        if k == "msg_country_code" and v and not re.fullmatch(r"\d{1,4}", v):
            raise ApiError(422, "Country code must be digits only, e.g. 233.")
        if k == "msg_hubtel_base" and v and not v.startswith("https://"):
            raise ApiError(422, "The Hubtel address must start with https://")
        settings.put_raw(k, v)


def webhook_token() -> str:
    """<school id>.<secret>: provider callbacks carry no login, so this URL token identifies and authenticates the school."""
    from . import tenancy

    sec = get("msg_webhook_secret")
    if not sec:
        sec = secrets.token_urlsafe(24)
        settings.put_raw("msg_webhook_secret", sec)
    return f"{tenancy.require_school()['id']}.{sec}"


def whatsapp_verify_token() -> str:
    v = get("msg_wa_verify")
    if not v:
        v = secrets.token_urlsafe(16)
        settings.put_raw("msg_wa_verify", v)
    return v


def sms_ready() -> tuple[bool, str]:
    p = get("msg_sms_provider")
    if p == "arkesel":
        return (bool(get("msg_arkesel_key") and get("msg_sms_sender")), "Enter the Arkesel API key and sender ID in Messaging settings.")
    if p == "hubtel":
        return (bool(get("msg_hubtel_id") and get("msg_hubtel_secret") and get("msg_sms_sender")), "Enter the Hubtel client ID, secret and sender ID in Messaging settings.")
    return False, "No SMS provider is configured. Open Messaging settings and choose Arkesel or Hubtel."


def whatsapp_ready() -> tuple[bool, str]:
    if get("msg_wa_enabled") != "1":
        return False, "WhatsApp is not enabled. Open Messaging settings."
    return (bool(get("msg_wa_phone_id") and get("msg_wa_token")), "Enter the WhatsApp Phone Number ID and access token in Messaging settings.")


# ------------------------------------------------------------------ text helpers
def normalize_phone(raw: str, cc: str | None = None) -> str | None:
    """Digits-only international number (e.g. 233241234567), or None when it cannot be a real number."""
    cc = cc or get("msg_country_code") or "233"
    s = re.sub(r"[^\d+]", "", raw or "")
    if not s:
        return None
    if s.startswith("+"):
        d = s[1:]
    elif s.startswith("00"):
        d = s[2:]
    elif s.startswith("0"):
        d = cc + s[1:]
    elif s.startswith(cc) and len(s) >= len(cc) + 8:
        d = s
    else:
        d = cc + s
    return d if d.isdigit() and 10 <= len(d) <= 15 else None


_GSM = set("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
           "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
_GSM_EXT = set("^{}\\[~]|€")


def sms_parts(text: str) -> dict:
    """Length and number of SMS segments (GSM-7: 160 / 153 per part; otherwise Unicode: 70 / 67)."""
    if all(c in _GSM or c in _GSM_EXT for c in text):
        n = len(text) + sum(1 for c in text if c in _GSM_EXT)
        parts = 1 if n <= 160 else -(-n // 153)
        return {"length": n, "parts": parts, "encoding": "GSM-7", "per_part": 160 if parts == 1 else 153}
    n = len(text)
    parts = 1 if n <= 70 else -(-n // 67)
    return {"length": n, "parts": parts, "encoding": "Unicode", "per_part": 70 if parts == 1 else 67}


def render(template: str, ctx: dict) -> str:
    def sub(m):
        v = ctx.get(m.group(1))
        return "-" if v in (None, "") else str(v)
    return re.sub(r"\{(\w+)\}", lambda m: sub(m) if m.group(1) in PLACEHOLDERS else m.group(0), template)


# ------------------------------------------------------------------ HTTP (replaceable in tests)
def _http(method: str, url: str, headers: dict, body: bytes | None = None, timeout: float = 20.0) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # network down, DNS, timeout
        return 0, f"{type(e).__name__}: {e}"


class SendError(Exception):
    def __init__(self, msg, retryable=True, invalid=False):
        super().__init__(msg)
        self.retryable, self.invalid = retryable, invalid


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return {}


# ------------------------------------------------------------------ providers
def send_sms(to: str, body: str) -> dict:
    ok, why = sms_ready()
    if not ok:
        raise SendError(why, retryable=False)
    p = get("msg_sms_provider")
    sender = get("msg_sms_sender")
    if p == "arkesel":
        payload = json.dumps({"sender": sender, "message": body, "recipients": [to]}).encode()
        st, txt = _http("POST", "https://sms.arkesel.com/api/v2/sms/send", {"api-key": get("msg_arkesel_key"), "Content-Type": "application/json"}, payload)
        j = _json(txt)
        if st == 200 and str(j.get("status", "")).lower() == "success":
            data = j.get("data")
            first = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
            return {"ref": str(first.get("id") or first.get("message_id") or j.get("id") or ""), "raw": txt[:300]}
        raise SendError(f"Arkesel refused the message (HTTP {st}): {j.get('message') or txt[:200]}", retryable=st in (0, 429) or st >= 500,
                        invalid="phone" in str(j.get("message", "")).lower() or "invalid" in str(j.get("message", "")).lower())
    # Hubtel
    base = (get("msg_hubtel_base") or "https://sms.hubtel.com").rstrip("/")
    auth = base64.b64encode(f"{get('msg_hubtel_id')}:{get('msg_hubtel_secret')}".encode()).decode()
    payload = json.dumps({"From": sender, "Recipients": [to], "Content": body}).encode()
    st, txt = _http("POST", base + "/v1/messages/batch/simple/send", {"Authorization": "Basic " + auth, "Content-Type": "application/json"}, payload)
    j = _json(txt)
    if st in (200, 201):
        data = j.get("data") or j.get("Data") or []
        first = data[0] if isinstance(data, list) and data else {}
        ref = first.get("messageId") or first.get("MessageId") or ""
        if ref or str(j.get("status", j.get("Status", ""))) in ("0", "Success"):
            return {"ref": str(ref), "raw": txt[:300]}
    raise SendError(f"Hubtel refused the message (HTTP {st}): {txt[:200]}", retryable=st in (0, 429) or st >= 500)


def send_whatsapp(to: str, body: str) -> dict:
    ok, why = whatsapp_ready()
    if not ok:
        raise SendError(why, retryable=False)
    tpl = get("msg_wa_template")
    if tpl:
        flat = re.sub(r"\s*[\r\n\t]+\s*", " | ", body)
        flat = re.sub(r" {4,}", "   ", flat)
        payload = {"messaging_product": "whatsapp", "to": to, "type": "template",
                   "template": {"name": tpl, "language": {"code": get("msg_wa_lang") or "en"},
                                "components": [{"type": "body", "parameters": [{"type": "text", "text": flat}]}]}}
    else:
        payload = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"preview_url": False, "body": body}}
    st, txt = _http("POST", f"{GRAPH}/{get('msg_wa_phone_id')}/messages",
                    {"Authorization": "Bearer " + get("msg_wa_token"), "Content-Type": "application/json"}, json.dumps(payload).encode())
    j = _json(txt)
    msgs = j.get("messages")
    if st == 200 and msgs:
        return {"ref": msgs[0].get("id", ""), "raw": txt[:300]}
    err = (j.get("error") or {}) if isinstance(j, dict) else {}
    code = err.get("code")
    raise SendError(f"WhatsApp refused the message (HTTP {st}): {err.get('message') or txt[:200]}",
                    retryable=st in (0, 429) or st >= 500, invalid=code in (131026, 131021, 1013))


def test_connection(channel: str) -> dict:
    """Check credentials WITHOUT sending a message to a parent."""
    if channel == "sms":
        ok, why = sms_ready()
        if not ok:
            return {"ok": False, "message": why}
        if get("msg_sms_provider") == "arkesel":
            st, txt = _http("GET", "https://sms.arkesel.com/api/v2/clients/balance-details", {"api-key": get("msg_arkesel_key")})
            j = _json(txt)
            if st == 200 and str(j.get("status", "")).lower() == "success":
                bal = (j.get("data") or {}).get("sms_balance")
                return {"ok": True, "message": "Arkesel accepted the API key." + (f" SMS balance: {bal}." if bal is not None else "")}
            return {"ok": False, "message": f"Arkesel rejected the key (HTTP {st}). {j.get('message', txt[:150])}"}
        return {"ok": True, "message": "Hubtel credentials are saved. Hubtel has no free test call; send one real message to confirm.", "unverified": True}
    ok, why = whatsapp_ready()
    if not ok:
        return {"ok": False, "message": why}
    st, txt = _http("GET", f"{GRAPH}/{get('msg_wa_phone_id')}?fields=display_phone_number,verified_name", {"Authorization": "Bearer " + get("msg_wa_token")})
    j = _json(txt)
    if st == 200:
        return {"ok": True, "message": f"WhatsApp accepted the token for {j.get('verified_name') or j.get('display_phone_number') or 'this number'}."}
    return {"ok": False, "message": f"WhatsApp rejected the credentials (HTTP {st}): {(j.get('error') or {}).get('message', txt[:150])}"}


# ------------------------------------------------------------------ delivery reports
def map_status(provider: str, raw: str) -> str | None:
    r = (raw or "").strip().lower()
    if not r:
        return None
    if "read" == r:
        return "read"
    if "deliver" in r and "un" not in r and "not" not in r:
        return "delivered"
    if any(w in r for w in ("fail", "reject", "undeliver", "expire", "unroute", "blacklist", "nack", "error", "invalid")):
        return "failed"
    if r in ("sent", "submitted", "accepted"):
        return "sent"
    return None


def verify_whatsapp_signature(raw: bytes, header: str) -> bool:
    secret = get("msg_wa_app_secret")
    if not secret:
        return False
    want = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header or "")
