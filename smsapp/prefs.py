"""Per-user display preference: only light / dark / system is stored (JSON in users.ui_prefs).
Older saved values (colour theme, rainbow, custom colours) are ignored and dropped on the next save."""
import json

from .util import ApiError

MODES = ("light", "dark", "system")
DEFAULTS = {"mode": "system"}


def clean(d) -> dict:
    if not isinstance(d, dict):
        raise ApiError(422, "Invalid display settings.")
    mode = d.get("mode", "system")
    if mode not in MODES:
        raise ApiError(422, "Unknown mode.", fields={"mode": "Choose light, dark or system."})
    return {"mode": mode}


def dump(p: dict) -> str:
    return json.dumps(p, separators=(",", ":"))


def load(raw):
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return {"mode": d["mode"]} if isinstance(d, dict) and d.get("mode") in MODES else None
    except (ValueError, TypeError):
        return None
