"""Folder scanning and image derivatives (thumbnails, display size, blurred previews, watermarks)."""
import hashlib
import io
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import db, details, storage
from .config import CACHE_DIR, IMAGE_EXTS, PHOTOS_DIR, SCAN_INTERVAL, TRASH_DIR_NAME

log = logging.getLogger("folio.media")
Image.MAX_IMAGE_PIXELS = 200_000_000

SKIP_DIRS = {TRASH_DIR_NAME, "@eaDir", "#recycle", "$RECYCLE.BIN", "lost+found"}
NSFW_MARKERS = ("18+", "nsfw")

# ---------------------------------------------------------------- scanning

_scan_lock = threading.Lock()
_bad_files: dict[str, tuple[int, float]] = {}


def file_hash(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_images():
    if not PHOTOS_DIR.exists():
        return
    for p in PHOTOS_DIR.rglob("*"):
        rel = p.relative_to(PHOTOS_DIR)
        if any(part.startswith(".") or part in SKIP_DIRS for part in rel.parts):
            continue
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            yield p, rel.as_posix()


def read_info(path: Path) -> tuple[int, int, str, str]:
    """Width/height (after EXIF rotation), the capture date if the camera recorded one, and camera details (JSON)."""
    with Image.open(path) as im:
        exif = im.getexif()
        w, h = im.size
        if exif.get(0x0112) in (5, 6, 7, 8):  # rotated 90/270
            w, h = h, w
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        camera = json.dumps(details.read(exif))
    date = ""
    if raw:
        try:
            date = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S").isoformat()
        except ValueError:
            pass
    if not date:
        date = datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0).isoformat()
    return w, h, date, camera


def album_for(conn, rel: str) -> int | None:
    parts = rel.split("/")
    if len(parts) < 2:
        return None
    folder = parts[0]
    row = conn.execute("SELECT id FROM albums WHERE folder=?", (folder,)).fetchone()
    if row:
        return row["id"]
    return conn.execute(
        "INSERT INTO albums(folder, slug, title) VALUES(?, ?, ?)",
        (folder, db.unique_slug(conn, "albums", folder), folder),
    ).lastrowid


def is_nsfw_path(rel: str) -> bool:
    low = rel.lower()
    return any(m in part for part in low.split("/")[:-1] for m in NSFW_MARKERS)


def scan(blocking: bool = False) -> dict:
    """Bring the database in line with the photos folder. Returns counts."""
    if not _scan_lock.acquire(blocking=blocking):
        return {"busy": True}
    try:
        return _scan()
    finally:
        _scan_lock.release()


def _scan() -> dict:
    stats = {"added": 0, "moved": 0, "updated": 0, "missing": 0}
    settings = db.get_settings()
    seen: set[str] = set()
    new_ids: list[int] = []
    with db.db() as conn:
        known = {r["path"]: r for r in conn.execute("SELECT id, path, hash, size, mtime, missing FROM photos")}

    for path, rel in iter_images():
        seen.add(rel)
        try:
            st = path.stat()
            if _bad_files.get(rel) == (st.st_size, st.st_mtime):
                continue  # unreadable last time and unchanged since
            row = known.get(rel)
            if row and row["size"] == st.st_size and abs(row["mtime"] - st.st_mtime) < 1:
                if row["missing"]:
                    with db.write() as conn:
                        conn.execute("UPDATE photos SET missing=0 WHERE id=?", (row["id"],))
                continue
            digest = file_hash(path)
            w, h, date, camera = read_info(path)
            with db.write() as conn:
                aid = album_for(conn, rel)
                if row:  # same path, file contents changed
                    conn.execute(
                        "UPDATE photos SET hash=?, size=?, mtime=?, width=?, height=?, exif=?, missing=0 WHERE id=?",
                        (digest, st.st_size, st.st_mtime, w, h, camera, row["id"]))
                    stats["updated"] += 1
                    new_ids.append(row["id"])
                    continue
                # Same file under a new name/folder? Keep its captions and tags.
                moved = None
                for cand in conn.execute("SELECT id, path FROM photos WHERE hash=?", (digest,)):
                    if not (PHOTOS_DIR / cand["path"]).exists():
                        moved = cand
                        break
                if moved:
                    conn.execute(
                        "UPDATE photos SET path=?, size=?, mtime=?, album_id=?, missing=0 WHERE id=?",
                        (rel, st.st_size, st.st_mtime, aid, moved["id"]))
                    stats["moved"] += 1
                    continue
                pid = conn.execute(
                    "INSERT INTO photos(path, hash, size, mtime, width, height, album_id, nsfw, hidden, date, exif) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (rel, digest, st.st_size, st.st_mtime, w, h, aid,
                     1 if is_nsfw_path(rel) else 0, 1 if settings["new_hidden"] == "1" else 0, date, camera),
                ).lastrowid
                stats["added"] += 1
                new_ids.append(pid)
        except Exception as e:  # a broken file shouldn't stop the scan
            log.warning("Skipping unreadable file %s: %s", rel, e)
            try:
                st = path.stat()
                _bad_files[rel] = (st.st_size, st.st_mtime)
            except OSError:
                pass

    present = sum(1 for r in known.values() if not r["missing"])
    if not seen and present:
        # Everything vanished at once: far more likely an unmounted/asleep share than a real
        # mass deletion. Leave the library alone and try again next scan.
        log.warning("Photos folder %s looks empty but %d photos are known. Is the share/drive mounted? "
                    "Not marking anything missing.", PHOTOS_DIR, present)
        stats["empty"] = True
        return stats
    with db.write() as conn:
        for p, r in known.items():
            if p not in seen and not r["missing"] and not (PHOTOS_DIR / p).exists():
                conn.execute("UPDATE photos SET missing=1 WHERE id=?", (r["id"],))
                stats["missing"] += 1
        # drop auto-created albums that no longer have a folder or photos
        conn.execute(
            "DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM photos WHERE album_id IS NOT NULL)")

    if new_ids:
        threading.Thread(target=prewarm, args=(new_ids,), daemon=True).start()
    if any(stats.values()):
        log.info("Scan: %s", stats)
    return stats


_details_lock = threading.Lock()


def fill_details():
    """Read camera details for photos added before Folio stored them. Runs in its own thread after a scan;
    it only ever writes the exif column, and anything it can't reach now is tried again next time."""
    if not _details_lock.acquire(blocking=False):
        return
    try:
        with db.db() as conn:
            rows = conn.execute("SELECT id, path, hash FROM photos WHERE exif IS NULL AND missing=0").fetchall()
        filled = 0
        for i in range(0, len(rows), 50):
            done = []
            for r in rows[i:i + 50]:
                try:
                    with Image.open(PHOTOS_DIR / r["path"]) as im:
                        found = details.read(im.getexif())
                except OSError as e:
                    if e.errno is not None:  # the file or the share is away, rather than a damaged image
                        continue
                    found = {}
                except Exception:
                    found = {}
                done.append((json.dumps(found), r["id"], r["hash"]))
            with db.write() as conn:
                conn.executemany("UPDATE photos SET exif=? WHERE id=? AND hash=? AND exif IS NULL", done)
            filled += len(done)
            if not done and not storage.probe()[0]:
                return
        if filled:
            log.info("Read the camera details of %d photos already in the library", filled)
    finally:
        _details_lock.release()


def prewarm(ids: list[int]):
    with db.db() as conn:
        rows = conn.execute(
            f"SELECT * FROM photos WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    settings = db.get_settings()
    for r in rows:
        if not (PHOTOS_DIR / r["path"]).exists():
            continue
        try:
            derivative(r, "thumb", settings)
            derivative(r, "blur", settings)
            derivative(r, "large", settings)
        except Exception as e:
            log.warning("Thumbnail failed for %s: %s", r["path"], e)


def clean_cache() -> int:
    """Delete generated images for photos that are gone or settings that changed."""
    with db.db() as conn:
        hashes = {r["hash"] for r in conn.execute("SELECT hash FROM photos")}
    key = watermark_key(db.get_settings())
    removed = 0
    for f in CACHE_DIR.glob("*/*"):
        parts = f.stem.split("_")
        stale = (len(parts) != 3 or parts[0] not in hashes
                 or (parts[1] in ("large", "og") and parts[2] != key))
        if stale and time.time() - f.stat().st_mtime > 600:
            f.unlink(missing_ok=True)
            removed += 1
    if removed:
        log.info("Cache cleanup removed %d old files", removed)
    return removed


def check_and_scan() -> bool:
    """Check the photos folder is reachable, then scan it. Returns whether it's available."""
    ok, reason = storage.check()
    if ok:
        stats = scan(blocking=True)
        if stats.get("empty"):
            ok, reason = False, "The photos folder is empty, but Folio knows about photos that were in it."
    storage.set_status(ok, reason)
    return ok


def scanner_loop():
    last_clean = 0.0
    while True:
        ok = True
        try:
            ok = check_and_scan()
            if ok:
                threading.Thread(target=fill_details, daemon=True).start()
            if ok and time.time() - last_clean > 6 * 3600:
                clean_cache()
                last_clean = time.time()
        except Exception:
            log.exception("Scan failed")
        # check more often while the photos are away, so the site comes back quickly
        time.sleep(max(10, SCAN_INTERVAL) if ok else min(15, max(10, SCAN_INTERVAL)))


# ---------------------------------------------------------------- derivatives

VARIANTS = {
    # name: (long edge or width, kind)
    "thumb": 720,   # grid tiles (width)
    "blur": 48,     # 18+ placeholder, blurred heavily
    "og": 1200,     # link preview image (JPEG)
}

_gen_locks: dict[str, threading.Lock] = {}
_gen_locks_guard = threading.Lock()


def watermark_key(settings: dict) -> str:
    if settings.get("watermark_enabled") != "1":
        wm = "nowm"
    else:
        wm = f"{settings.get('watermark_text') or settings.get('site_name')}|{settings.get('watermark_opacity')}"
    return hashlib.sha1(f"{wm}|{settings.get('max_display')}".encode()).hexdigest()[:8]


def version(photo, settings: dict) -> str:
    return photo["hash"][:10] + watermark_key(settings)


def _font(size: int):
    for name in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def apply_watermark(im: Image.Image, settings: dict) -> Image.Image:
    text = (settings.get("watermark_text") or settings.get("site_name") or "").strip()
    if not text:
        return im
    try:
        opacity = max(0.05, min(1.0, float(settings.get("watermark_opacity") or 0.35)))
    except ValueError:
        opacity = 0.35
    base = im.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    size = max(12, int(min(base.size) * 0.035))
    font = _font(size)
    box = draw.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    margin = int(size * 0.9)
    x, y = base.width - tw - margin, base.height - th - margin
    a = int(255 * opacity)
    draw.text((x + 1, y + 1), text, font=font, fill=(0, 0, 0, int(a * 0.6)))
    draw.text((x, y), text, font=font, fill=(255, 255, 255, a))
    return Image.alpha_composite(base, layer).convert("RGB")


def _render(src: Path, variant: str, settings: dict) -> tuple[bytes, str]:
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")  # also drops all metadata (GPS, camera serials, etc.)
        if variant == "thumb":
            w = VARIANTS["thumb"]
            if im.width > w:
                im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
            fmt, mime, q = "WEBP", "image/webp", 80
        elif variant == "blur":
            small = im.copy()
            small.thumbnail((VARIANTS["blur"], VARIANTS["blur"]))
            small = small.filter(ImageFilter.GaussianBlur(2))
            w = 480
            im = small.resize((w, round(small.height * w / small.width)), Image.BILINEAR)
            im = im.filter(ImageFilter.GaussianBlur(14))
            fmt, mime, q = "WEBP", "image/webp", 60
        elif variant == "large":
            try:
                edge = max(800, min(6000, int(settings.get("max_display") or 2048)))
            except ValueError:
                edge = 2048
            im.thumbnail((edge, edge), Image.LANCZOS)
            if settings.get("watermark_enabled") == "1":
                im = apply_watermark(im, settings)
            fmt, mime, q = "WEBP", "image/webp", 86
        elif variant == "og":
            im.thumbnail((VARIANTS["og"], VARIANTS["og"]), Image.LANCZOS)
            if settings.get("watermark_enabled") == "1":
                im = apply_watermark(im, settings)
            fmt, mime, q = "JPEG", "image/jpeg", 85
        else:
            raise ValueError(variant)
        buf = io.BytesIO()
        im.save(buf, fmt, quality=q, method=4) if fmt == "WEBP" else im.save(buf, fmt, quality=q, optimize=True)
        return buf.getvalue(), mime


def derivative(photo, variant: str, settings: dict) -> tuple[Path, str]:
    """Return (cached file path, mime type), generating it on first use."""
    key = watermark_key(settings) if variant in ("large", "og") else "v1"
    ext = "jpg" if variant == "og" else "webp"
    mime = "image/jpeg" if ext == "jpg" else "image/webp"
    out = CACHE_DIR / photo["hash"][:2] / f"{photo['hash']}_{variant}_{key}.{ext}"
    if out.exists():
        return out, mime
    with _gen_locks_guard:
        lock = _gen_locks.setdefault(str(out), threading.Lock())
    with lock:
        if not out.exists():
            data, mime = _render(PHOTOS_DIR / photo["path"], variant, settings)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(out)
    return out, mime


def clean_original(path: Path) -> tuple[bytes, str]:
    """Full-resolution file for model downloads, with location/camera metadata removed.
    JPEGs are stripped losslessly (no re-compression) where possible."""
    data = path.read_bytes()
    if path.suffix.lower() in (".jpg", ".jpeg"):
        try:
            with Image.open(io.BytesIO(data)) as im:
                orientation = im.getexif().get(0x0112, 1)
            if orientation in (None, 1):
                return strip_jpeg_metadata(data), "image/jpeg"
        except Exception:
            pass
    with Image.open(io.BytesIO(data)) as im:
        icc = im.info.get("icc_profile")
        im = ImageOps.exif_transpose(im).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=95, subsampling=0, icc_profile=icc)
    return buf.getvalue(), "image/jpeg"


def strip_jpeg_metadata(data: bytes) -> bytes:
    """Drop EXIF/XMP (APP1), Photoshop/IPTC (APP13) and comments; keep the ICC colour profile."""
    if data[:2] != b"\xff\xd8":
        return data
    out = bytearray(b"\xff\xd8")
    i = 2
    n = len(data)
    while i < n - 1:
        if data[i] != 0xFF:
            return data  # unexpected layout: give back the original rather than risk corruption
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xDA:  # start of scan: copy the rest as-is
            out += data[i:]
            return bytes(out)
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += data[i:i + 2]
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        seg = data[i:i + 2 + seg_len]
        if marker not in (0xE1, 0xED, 0xFE):
            out += seg
        i += 2 + seg_len
    return data
