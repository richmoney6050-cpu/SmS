"""Report-card colours: a palette taken from the school badge, or the school's manual choice.

The badge is read with Pillow. Colours are quantised, near-white / near-black / grey pixels are ignored,
and the most frequent saturated colours become primary and secondary. The complementary colour is the
primary rotated by 180 degrees. Every colour that is used for text or as a background for text is checked
against WCAG contrast and adjusted so the printed report stays readable.
"""
from __future__ import annotations

import colorsys
from pathlib import Path

DEFAULT = {"primary": "#1D3A8A", "secondary": "#0F766E", "complementary": "#B45309"}


def _hex(rgb):
    return "#%02X%02X%02X" % tuple(int(round(c)) for c in rgb)


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def luminance(rgb):
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(rgb, against=(255, 255, 255), minimum=4.5):
    """Darken (or lighten when the background is dark) until the colour meets the contrast ratio."""
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb))
    dark_bg = luminance(against) < 0.4
    for _ in range(60):
        cur = tuple(c * 255 for c in colorsys.hls_to_rgb(h, l, s))
        if contrast(cur, against) >= minimum:
            return cur
        l = min(1.0, l + 0.02) if dark_bg else max(0.0, l - 0.02)
    return (0, 0, 0) if not dark_bg else (255, 255, 255)


def ink_on(rgb):
    """Black or white text, whichever reads better on this background."""
    return (255, 255, 255) if contrast(rgb, (255, 255, 255)) >= contrast(rgb, (20, 20, 20)) else (20, 20, 20)


def tint(rgb, amount=0.88):
    return tuple(c + (255 - c) * amount for c in rgb)


def _rotate(rgb, degrees):
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb))
    return tuple(c * 255 for c in colorsys.hls_to_rgb((h + degrees / 360) % 1, l, s))


def dominant_colours(path: Path, n: int = 4):
    """Most frequent saturated colours of an image, as (rgb, share) pairs. Empty if none found."""
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGBA")
        im.thumbnail((160, 160))
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        small = bg.convert("RGB").quantize(colors=12, method=Image.Quantize.MEDIANCUT)
        pal = small.getpalette()[:36]
        counts = sorted(small.getcolors(), reverse=True)
    total = sum(c for c, _ in counts) or 1
    out = []
    for cnt, idx in counts:
        rgb = tuple(pal[idx * 3: idx * 3 + 3])
        h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb))
        if l > 0.92 or l < 0.08 or s < 0.18:  # white, black, grey
            continue
        if any(sum(abs(a - b) for a, b in zip(rgb, o)) < 90 for o, _ in out):  # near duplicate
            continue
        out.append((rgb, cnt / total))
    return out[:n]


def palette(logo_path=None, mode: str = "auto", primary: str = "", secondary: str = "") -> dict:
    """Return the report palette (hex strings) and where it came from."""
    source = "default"
    p = s = None
    if mode == "manual" and primary:
        p = _rgb(primary)
        s = _rgb(secondary) if secondary else None
        source = "manual"
    elif logo_path and Path(logo_path).exists():
        try:
            dom = dominant_colours(Path(logo_path))
            if dom:
                p = dom[0][0]
                s = dom[1][0] if len(dom) > 1 else None
                source = "badge"
        except Exception:
            dom = []
    if p is None:
        p, s, source = _rgb(DEFAULT["primary"]), _rgb(DEFAULT["secondary"]), "default"
    if s is None:
        s = _rotate(p, 30)
    comp = _rotate(p, 180)
    primary_ink = ensure_contrast(p)  # primary used as text/lines on white
    out = {
        "source": source,
        "primary": _hex(primary_ink),
        "secondary": _hex(ensure_contrast(s, minimum=3.0)),
        "complementary": _hex(ensure_contrast(comp, minimum=3.0)),
        "primary_tint": _hex(tint(primary_ink, 0.9)),
        "secondary_tint": _hex(tint(_rgb(_hex(ensure_contrast(s, minimum=3.0))), 0.9)),
        "on_primary": _hex(ink_on(primary_ink)),
    }
    out["contrast_primary_on_white"] = round(contrast(_rgb(out["primary"]), (255, 255, 255)), 2)
    return out
