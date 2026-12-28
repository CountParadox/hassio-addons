"""Camera details for the viewer's info panel.

Only the fields listed here are ever read or stored. Location, serial numbers, owner and artist
names, software and comments stay in the file, so they can't end up on the site.
"""
import json
import math
import re
from pathlib import Path

EXIF_IFD = 0x8769

COMPANY_WORDS = re.compile(r"[\s,]+(corporation|corp|company|co|ltd|inc|gmbh|ag|optical|imaging|electronics|camera)\b\.?", re.I)
SCANNERS = re.compile(r"scan|noritsu|plustek|pakon|frontier|opticfilm|flextight|perfection|\bsp-?(500|2000|3000)\b", re.I)


# ---------------------------------------------------------------- reading

def _text(v) -> str:
    """A short, printable string, or '' for the placeholders cameras write when they don't know."""
    if isinstance(v, bytes):
        v = v.decode("utf-8", "ignore")
    if not isinstance(v, str):
        return ""
    v = v.split("\0")[0]
    v = " ".join("".join(c if c.isprintable() else " " for c in v).split())
    if not re.search(r"[^\W_]", v) or re.fullmatch(r"(unknown|none|n/?a|0+(\.0+)? ?mm f/?0+(\.0+)?)", v, re.I):
        return ""
    return v[:80]


def _number(v, low: float, high: float) -> float | None:
    """A sensible number between low and high, else None (cameras write 0, 1/0 or 65535 for 'unknown')."""
    if isinstance(v, (tuple, list)):
        v = v[0] if v else None
    try:
        n = float(v)
    except (TypeError, ValueError, ArithmeticError):
        return None
    return n if math.isfinite(n) and low <= n <= high else None


def read(exif) -> dict:
    """The details worth showing, from an open image's EXIF. Never raises: broken EXIF gives {}."""
    try:
        return _read(exif)
    except Exception:
        return {}


def _read(exif) -> dict:
    ifd = exif.get_ifd(EXIF_IFD)
    d = {
        "make": _text(exif.get(0x010F)),
        "model": _text(exif.get(0x0110)),
        "lens": _text(ifd.get(0xA434)),
        "focal": _number(ifd.get(0x920A), 0.5, 10000),
        "focal35": _number(ifd.get(0xA405), 1, 10000),
        "aperture": _number(ifd.get(0x829D), 0.5, 256),
        "exposure": _number(ifd.get(0x829A), 1e-6, 86400),
        "iso": _number(ifd.get(0x8827), 1, 65534) or _number(ifd.get(0x8832), 1, 1e7),
        "bias": _number(ifd.get(0x9204), -10, 10),
        "scanner": ifd.get(0xA300) in (b"\x01", b"\x02", 1, 2),
    }
    # older cameras only record these as APEX values
    if d["aperture"] is None and (av := _number(ifd.get(0x9202), 0.01, 16)) is not None:
        d["aperture"] = round(2 ** (av / 2), 1)
    if d["exposure"] is None and (tv := _number(ifd.get(0x9201), -16, 20)) is not None:
        d["exposure"] = 2 ** -tv
    return {k: v for k, v in d.items() if v}


# ---------------------------------------------------------------- showing

def _short(n: float, digits: int = 1) -> str:
    return f"{n:.{digits}f}".rstrip("0").rstrip(".") if digits else f"{n:.0f}"


def _camera(d: dict) -> str:
    make, model = COMPANY_WORDS.sub("", d.get("make", "")).strip(" ,."), d.get("model", "")
    if not make or not model:
        return model or make
    if any(w in model.lower().split() for w in make.lower().split()):
        return model  # "Canon" + "Canon EOS R5"
    if len(make) > 3 and (make.isupper() or make.islower()):
        make = make.title()  # "SONY" -> "Sony"
    return f"{make} {model}"


def _shutter(t: float) -> str:
    if t < 0.3:
        return f"1/{round(1 / t)} s"
    return f"{_short(t)} s"


def _file_size(n: int) -> str:
    if n < 1000_000:
        return f"{max(1, round(n / 1000))} KB"
    return f"{_short(n / 1000_000)} MB"


def describe(photo) -> dict:
    """What the info panel shows for a photo row: three short lists, each empty when nothing is known."""
    try:
        d = json.loads(photo["exif"] or "{}")
    except ValueError:
        d = {}

    gear = [x for x in (_camera(d), d.get("lens")) if x]
    if gear and (d.get("scanner") or SCANNERS.search(gear[0])):
        gear[0] = f"Scanned with {gear[0]}"

    exposure = []
    if d.get("focal"):
        focal, eq = _short(d["focal"]), _short(d.get("focal35", 0), 0)
        exposure.append(f"{focal} mm" + (f" ({eq} mm equiv.)" if d.get("focal35") and abs(d["focal35"] - d["focal"]) >= 1 else ""))
    if d.get("aperture"):
        exposure.append(f"f/{_short(d['aperture'])}")
    if d.get("exposure"):
        exposure.append(_shutter(d["exposure"]))
    if d.get("iso"):
        exposure.append(f"ISO {d['iso']:.0f}")
    if d.get("bias") and abs(d["bias"]) >= 0.05:
        exposure.append(f"{'+' if d['bias'] > 0 else '−'}{_short(abs(d['bias']))} EV")

    # The file on the NAS, not the smaller copy visitors are looking at: the panel says so.
    original = []
    w, h = photo["width"], photo["height"]
    if w and h:
        original.append(f"{w} × {h} px")
        if w * h >= 950_000:
            original.append(f"{_short(w * h / 1e6, 1 if w * h < 9_950_000 else 0)} MP")
    if photo["size"]:
        kind = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WebP"}.get(Path(photo["path"]).suffix.lower(), "")
        original.append(f"{_file_size(photo['size'])} {kind}".strip())
    return {"gear": gear, "exposure": exposure, "original": original}
