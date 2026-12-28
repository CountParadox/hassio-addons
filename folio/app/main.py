"""Folio: a small self-hosted photography portfolio."""
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image
from starlette.background import BackgroundTask

from . import db, details, media, storage
from .config import ADMIN_PASSWORD, DATA_DIR, IMAGE_EXTS, PHOTOS_DIR, SECRET_KEY, TRASH_DIR_NAME

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("folio")

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app):
    db.init()
    threading.Thread(target=media.scanner_loop, daemon=True).start()
    log.info("Photos folder: %s  Data folder: %s", PHOTOS_DIR, DATA_DIR)
    yield


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
signer = URLSafeTimedSerializer(SECRET_KEY, salt="folio")

ADMIN_COOKIE = "folio_admin"
AGE_COOKIE = "folio_age"
ADMIN_MAX_AGE = 60 * 60 * 24 * 30
PUBLIC_SETTINGS = ("site_name", "tagline", "bio", "links_url", "links_label", "accent",
                   "age_gate_text", "protect_images")


def maintenance_reason() -> str:
    """'' when the site is live, 'manual' when switched on in Settings, 'storage' when the photos are away."""
    if not storage.available():
        return "storage"
    if db.get_settings()["maintenance"] == "1":
        return "manual"
    return ""


# Paths that keep working during maintenance (admin, assets, health checks).
MAINTENANCE_EXEMPT = ("/admin", "/api/admin", "/api/status", "/static/", "/healthz", "/favicon.ico", "/robots.txt")


def maintenance_response(request: Request, preview: bool = False):
    path = request.url.path
    headers = {"Retry-After": "120", "Cache-Control": "no-store"}
    if path.startswith("/api/"):
        return JSONResponse({"detail": "The site is briefly unavailable. Please try again soon."},
                            status_code=503, headers=headers)
    if path.startswith("/img/") or (path.startswith("/s/") and ("/dl/" in path or path.endswith("/zip"))):
        return PlainTextResponse("Temporarily unavailable", status_code=503, headers=headers)
    s = db.get_settings()
    return templates.TemplateResponse(request, "maintenance.html", {"s": s, "preview": preview},
                                      status_code=200 if preview else 503, headers=headers)


@app.middleware("http")
async def maintenance(request: Request, call_next):
    path = request.url.path
    if not path.startswith(MAINTENANCE_EXEMPT):
        if request.query_params.get("preview") == "maintenance":
            return maintenance_response(request, preview=True)
        # Admins still see the site, so they can check things while visitors get the 'back soon' page.
        if maintenance_reason() and not is_admin(request):
            return maintenance_response(request)
    return await call_next(request)


# Paths that stay open when the whole site is locked. Images, photo details and share links check access themselves.
LOCK_EXEMPT = MAINTENANCE_EXEMPT + ("/unlock", "/s/", "/api/share/", "/api/photo/", "/img/")


@app.middleware("http")
async def site_lock(request: Request, call_next):
    path = request.url.path
    if not path.startswith(LOCK_EXEMPT):
        settings = db.get_settings()
        if site_locked(settings) and not unlocked(request, settings):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Password required"}, status_code=401)
            nxt = path + (f"?{request.url.query}" if request.url.query else "")
            return unlock_page(request, nxt)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return resp


# ================================================================ helpers

def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def is_secure(request: Request) -> bool:
    return request.url.scheme == "https"


def is_admin(request: Request) -> bool:
    tok = request.cookies.get(ADMIN_COOKIE)
    if not tok:
        return False
    try:
        return signer.loads(tok, max_age=ADMIN_MAX_AGE) == "admin"
    except BadSignature:
        return False


def require_admin(request: Request):
    if not is_admin(request):
        raise HTTPException(401, "Not logged in")
    # CSRF guard: browsers can't add custom headers to cross-site requests.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-folio") != "1":
        raise HTTPException(403, "Missing request header")


def public_settings(settings: dict) -> dict:
    return {k: settings[k] for k in PUBLIC_SETTINGS}


def age_ok(request: Request) -> bool:
    return request.cookies.get(AGE_COOKIE) == "1"


# ---------------------------------------------------------------- visitor password
# One password for visitors: it shows photos marked Private, and when "lock the whole site" is on,
# it's asked for before anything is shown. Share links for models work without it.

UNLOCK_COOKIE = "folio_unlock"
UNLOCK_MAX_AGE = 60 * 60 * 24 * 30


def _unlock_value(settings: dict) -> str:
    # tied to the current password, so changing it signs everyone out
    return "visitor:" + settings["visitor_password_hash"][-16:]


def unlocked(request: Request, settings: dict | None = None) -> bool:
    """Admin, or a visitor who entered the current visitor password."""
    if is_admin(request):
        return True
    settings = settings or db.get_settings()
    if not settings["visitor_password_hash"]:
        return False
    try:
        return signer.loads(request.cookies.get(UNLOCK_COOKIE, ""), max_age=UNLOCK_MAX_AGE) == _unlock_value(settings)
    except BadSignature:
        return False


def site_locked(settings: dict) -> bool:
    return settings["lock_site"] == "1" and bool(settings["visitor_password_hash"])


def safe_next(path: str) -> str:
    """Only allow redirects back into this site."""
    return path if path.startswith("/") and not path.startswith(("//", "/\\")) else "/"


def unlock_page(request: Request, next_path: str = "/", error: str = "", status: int = 401):
    s = db.get_settings()
    return templates.TemplateResponse(request, "unlock.html", {
        "s": s, "next": safe_next(next_path), "error": error, "whole_site": site_locked(s)},
        status_code=status, headers={"Cache-Control": "no-store"})


PHOTO_SELECT = ("SELECT p.*, a.slug AS album_slug, a.title AS album_title, a.folder AS album_folder "
                "FROM photos p LEFT JOIN albums a ON a.id=p.album_id")


def serialize(conn, rows, settings: dict, share_token: str | None = None, admin: bool = False) -> list[dict]:
    ids = [r["id"] for r in rows]
    models, tags = db.links_for(conn, ids)
    out = []
    for r in rows:
        v = media.version(r, settings)
        q = f"?v={v}" + (f"&s={share_token}" if share_token else "")
        d = {
            "id": r["id"], "w": r["width"], "h": r["height"],
            "title": r["title"], "caption": r["caption"], "nsfw": bool(r["nsfw"]), "date": r["date"],
            "private": bool(r["private"]),
            "album": {"slug": r["album_slug"], "title": r["album_title"]} if r["album_slug"] else None,
            "models": models.get(r["id"], []), "tags": tags.get(r["id"], []),
            "thumb": f"/img/{r['id']}/thumb{q}", "large": f"/img/{r['id']}/large{q}",
            "blur": f"/img/{r['id']}/blur?v={r['hash'][:10]}",
        }
        if admin:
            d.update(path=r["path"], hidden=bool(r["hidden"]), pinned=bool(r["pinned"]), missing=bool(r["missing"]),
                     album_folder=r["album_folder"] or "", added_at=r["added_at"])
        if share_token:
            d["download"] = f"/s/{share_token}/dl/{r['id']}"
        out.append(d)
    return out


def feed_query(album=None, tag=None, model=None, private=False):
    where, args = ["p.missing=0", "p.hidden=0"], []
    if not private:
        where.append("p.private=0")
    if album:
        where.append("a.slug=?"); args.append(album)
    if tag:
        where.append("p.id IN (SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.slug=?)")
        args.append(tag)
    if model:
        where.append("p.id IN (SELECT pm.photo_id FROM photo_models pm JOIN models m ON m.id=pm.model_id WHERE m.slug=?)")
        args.append(model)
    return " WHERE " + " AND ".join(where), args


ORDER = " ORDER BY p.pinned DESC, p.date DESC, p.id DESC"


# ================================================================ public pages

def render_index(request: Request, filt: dict | None = None, photo_id: int | None = None):
    settings = db.get_settings()
    filt = filt or {}
    initial = None
    title = settings["site_name"]
    description = settings["tagline"] or settings["bio"][:160]
    og_photo = None
    can_private = unlocked(request, settings)
    with db.db() as conn:
        if photo_id:
            row = conn.execute(PHOTO_SELECT + " WHERE p.id=? AND p.missing=0 AND p.hidden=0", (photo_id,)).fetchone()
            if not row or (row["private"] and not settings["visitor_password_hash"] and not can_private):
                raise HTTPException(404)
            if row["private"] and not can_private:
                return unlock_page(request, f"/p/{photo_id}")
            initial = serialize(conn, [row], settings)[0]
            if row["title"]:
                title = f"{row['title']} · {settings['site_name']}"
            if row["caption"]:
                description = row["caption"][:200]
            if not row["nsfw"] and not row["private"]:
                og_photo = row
        for kind, table in (("album", "albums"), ("model", "models"), ("tag", "tags")):
            if filt.get(kind):
                col = "title" if table == "albums" else "name"
                r = conn.execute(f"SELECT {col} AS label FROM {table} WHERE slug=?", (filt[kind],)).fetchone()
                if not r:
                    raise HTTPException(404)
                filt[kind + "_label"] = r["label"]
                title = f"{r['label']} · {settings['site_name']}"
        if og_photo is None:
            where, args = feed_query(filt.get("album"), filt.get("tag"), filt.get("model"))
            og_photo = conn.execute(PHOTO_SELECT + where + " AND p.nsfw=0" + ORDER + " LIMIT 1", args).fetchone()
        # offer the password box only when there's something behind it
        has_private = bool(settings["visitor_password_hash"]) and not can_private and conn.execute(
            "SELECT 1 FROM photos WHERE private=1 AND hidden=0 AND missing=0 LIMIT 1").fetchone() is not None
    base = str(request.base_url).rstrip("/")
    og_image = f"{base}/img/{og_photo['id']}/og?v={media.version(og_photo, settings)}" if og_photo else ""
    boot = {"mode": "public", "settings": public_settings(settings), "filter": filt,
            "initial": initial, "ageOk": age_ok(request)}
    unlock_link = ("/unlock?next=" + quote(safe_next(request.url.path), safe="/")) if has_private else ""
    return templates.TemplateResponse(request, "index.html", {
        "s": settings, "boot": boot, "title": title, "description": description,
        "og_image": og_image, "url": str(request.url), "unlock_link": unlock_link,
        # a visitor (not the admin) who entered the password, offered a way to lock again
        "unlocked_visitor": can_private and not is_admin(request) and bool(settings["visitor_password_hash"])})


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return render_index(request)


@app.get("/p/{pid}", response_class=HTMLResponse)
def photo_page(request: Request, pid: int):
    return render_index(request, photo_id=pid)


@app.get("/album/{slug}", response_class=HTMLResponse)
def album_page(request: Request, slug: str):
    return render_index(request, {"album": slug})


@app.get("/model/{slug}", response_class=HTMLResponse)
def model_page(request: Request, slug: str):
    return render_index(request, {"model": slug})


@app.get("/tag/{slug}", response_class=HTMLResponse)
def tag_page(request: Request, slug: str):
    return render_index(request, {"tag": slug})


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    s = db.get_settings()
    if s["allow_indexing"] == "1" and not site_locked(s):
        return "User-agent: *\nDisallow: /admin\nDisallow: /s/\nDisallow: /api/\n"
    return "User-agent: *\nDisallow: /\n"


@app.get("/favicon.ico")
def favicon():
    return RedirectResponse("/static/favicon.svg", status_code=301)


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    # Stays "ok" while the photos are away: restarting the container wouldn't bring them back,
    # and the app is already retrying the share itself.
    return "ok"


@app.get("/api/status")
def api_status():
    """Polled by the 'back soon' page so it reloads itself when the site is back."""
    return JSONResponse({"maintenance": bool(maintenance_reason())}, headers={"Cache-Control": "no-store"})


# ================================================================ public API

@app.get("/api/feed")
def api_feed(request: Request, offset: int = 0, limit: int = 30, album: str = "", tag: str = "", model: str = "",
             sfw_first: int = 0):
    limit = max(1, min(limit, 100))
    settings = db.get_settings()
    where, args = feed_query(album, tag, model, private=unlocked(request, settings))
    # visitors who haven't confirmed their age get 18+ (blurred) photos after the rest; pinned stay on top
    order = ORDER.replace("p.pinned DESC, ", "p.pinned DESC, p.nsfw ASC, ") if sfw_first else ORDER
    with db.db() as conn:
        rows = conn.execute(PHOTO_SELECT + where + order + " LIMIT ? OFFSET ?", args + [limit + 1, offset]).fetchall()
        items = serialize(conn, rows[:limit], settings)
    return {"items": items, "more": len(rows) > limit}


@app.get("/api/filters")
def api_filters(request: Request):
    # albums, models and tags that only have private photos stay out of the menus until unlocked
    visible = "p.missing=0 AND p.hidden=0" + ("" if unlocked(request) else " AND p.private=0")
    with db.db() as conn:
        albums = conn.execute(
            f"SELECT a.slug, a.title AS name, a.description, COUNT(p.id) AS n FROM albums a JOIN photos p ON p.album_id=a.id "
            f"WHERE {visible} GROUP BY a.id ORDER BY a.sort, a.title").fetchall()
        models = conn.execute(
            f"SELECT m.slug, m.name, m.url, COUNT(p.id) AS n FROM models m JOIN photo_models pm ON pm.model_id=m.id "
            f"JOIN photos p ON p.id=pm.photo_id WHERE {visible} GROUP BY m.id ORDER BY m.name").fetchall()
        tags = conn.execute(
            f"SELECT t.slug, t.name, COUNT(p.id) AS n FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id "
            f"JOIN photos p ON p.id=pt.photo_id WHERE {visible} GROUP BY t.id ORDER BY n DESC, t.name").fetchall()
    return {"albums": [dict(r) for r in albums], "models": [dict(r) for r in models], "tags": [dict(r) for r in tags]}


@app.post("/api/age")
def api_age(request: Request):
    resp = JSONResponse({"ok": True})
    resp.set_cookie(AGE_COOKIE, "1", max_age=60 * 60 * 24 * 365, samesite="lax", secure=is_secure(request))
    return resp


_unlock_failures: dict[str, list[float]] = {}


@app.get("/unlock", response_class=HTMLResponse)
def unlock_form(request: Request, next: str = "/"):
    s = db.get_settings()
    if not s["visitor_password_hash"] or unlocked(request, s):
        return RedirectResponse(safe_next(next), status_code=303)
    return unlock_page(request, next, request.query_params.get("e", ""), status=200)


@app.post("/unlock")
def unlock(request: Request, password: str = Form(""), next: str = Form("/")):
    s = db.get_settings()
    nxt = safe_next(next)
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _unlock_failures.get(ip, []) if now - t < 900]
    _unlock_failures[ip] = recent
    if len(recent) >= 10:
        return RedirectResponse(f"/unlock?e=wait&next={quote(nxt, safe='/')}", status_code=303)
    if not s["visitor_password_hash"] or not verify_password(password, s["visitor_password_hash"]):
        recent.append(now)
        time.sleep(1)
        return RedirectResponse(f"/unlock?e=bad&next={quote(nxt, safe='/')}", status_code=303)
    _unlock_failures.pop(ip, None)
    resp = RedirectResponse(nxt, status_code=303)
    resp.set_cookie(UNLOCK_COOKIE, signer.dumps(_unlock_value(s)), max_age=UNLOCK_MAX_AGE, httponly=True,
                    samesite="lax", secure=is_secure(request))
    return resp


@app.post("/unlock/forget")
def unlock_forget():
    """'Lock again' for visitors on a shared computer."""
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(UNLOCK_COOKIE)
    return resp


# ================================================================ images

def share_for_request(request: Request, token: str | None):
    """The share this request may use (token valid, not expired, password entered if any)."""
    if not token:
        return None
    with db.db() as conn:
        share = conn.execute("SELECT * FROM shares WHERE token=?", (token,)).fetchone()
    if not share:
        return None
    if share["expires_at"] and share["expires_at"] < utcnow().isoformat():
        return None
    if share["password_hash"]:
        try:
            if signer.loads(request.cookies.get(f"folio_s{share['id']}", ""), max_age=60 * 60 * 24 * 30) != f"share:{share['id']}":
                return None
        except BadSignature:
            return None
    return share


def photo_in_share(share_id: int, pid: int) -> bool:
    with db.db() as conn:
        return conn.execute("SELECT 1 FROM share_photos WHERE share_id=? AND photo_id=?", (share_id, pid)).fetchone() is not None


def viewable_photo(request: Request, pid: int, token: str, settings: dict, blurred: bool = False):
    """The photo, if this visitor may see it (hidden, private, 18+, locked site, share links); refuses otherwise."""
    with db.db() as conn:
        row = conn.execute("SELECT * FROM photos WHERE id=? AND missing=0", (pid,)).fetchone()
    if not row:
        raise HTTPException(404)
    admin = is_admin(request)
    share = share_for_request(request, token)
    shared = bool(share and photo_in_share(share["id"], pid))
    if row["hidden"] and not (admin or shared):
        raise HTTPException(404)
    if (row["private"] or site_locked(settings)) and not (shared or unlocked(request, settings)):
        raise HTTPException(404 if row["private"] else 401)
    if row["nsfw"] and not blurred and not (admin or shared or age_ok(request)):
        raise HTTPException(403, "Age confirmation required")
    return row


@app.get("/api/photo/{pid}/details")
def photo_details(request: Request, pid: int, s: str = ""):
    """Camera, exposure and file details for the info panel, under the same rules as the photo itself."""
    row = viewable_photo(request, pid, s, db.get_settings())
    return JSONResponse(details.describe(row), headers={"Cache-Control": "private, no-store"})


@app.get("/img/{pid}/{variant}")
def image(request: Request, pid: int, variant: str, s: str = ""):
    if variant not in ("thumb", "large", "blur", "og"):
        raise HTTPException(404)
    settings = db.get_settings()
    row = viewable_photo(request, pid, s, settings, blurred=variant == "blur")
    if settings["hotlink_protect"] == "1" and variant in ("thumb", "large"):
        ref = request.headers.get("referer")
        if ref and urlparse(ref).netloc not in ("", request.headers.get("host", "")):
            raise HTTPException(403)
    try:
        path, mime = media.derivative(row, variant, settings)
    except OSError:
        # the original can't be read (share dropped out mid-request); cached sizes still work
        raise HTTPException(503, "Temporarily unavailable", headers={"Retry-After": "120"})
    cacheable = (not row["hidden"] and not row["private"] and not site_locked(settings)
                 and (not row["nsfw"] or variant == "blur"))
    return FileResponse(path, media_type=mime, headers={
        "Cache-Control": "public, max-age=31536000, immutable" if cacheable else "private, max-age=86400",
        "Content-Disposition": "inline",
    })


# ================================================================ shares (for models / clients)

def share_or_404(request: Request, token: str):
    with db.db() as conn:
        share = conn.execute("SELECT * FROM shares WHERE token=?", (token,)).fetchone()
    if not share or (share["expires_at"] and share["expires_at"] < utcnow().isoformat()):
        raise HTTPException(404, "This link has expired or doesn't exist")
    return share


@app.get("/s/{token}", response_class=HTMLResponse)
def share_page(request: Request, token: str):
    share = share_or_404(request, token)
    settings = db.get_settings()
    locked = share_for_request(request, token) is None
    boot = {"mode": "share", "settings": public_settings(settings), "token": token,
            "share": {"title": share["title"], "message": share["message"],
                      "allowDownload": bool(share["allow_download"]), "expires": share["expires_at"]},
            "ageOk": True, "filter": {}, "initial": None}
    return templates.TemplateResponse(request, "share.html", {
        "s": settings, "boot": boot, "locked": locked, "share": share, "error": request.query_params.get("e")})


@app.post("/s/{token}")
def share_unlock(request: Request, token: str, password: str = Form("")):
    share = share_or_404(request, token)
    if not share["password_hash"] or not verify_password(password, share["password_hash"]):
        time.sleep(1)
        return RedirectResponse(f"/s/{token}?e=1", status_code=303)
    resp = RedirectResponse(f"/s/{token}", status_code=303)
    resp.set_cookie(f"folio_s{share['id']}", signer.dumps(f"share:{share['id']}"), max_age=60 * 60 * 24 * 30,
                    httponly=True, samesite="lax", secure=is_secure(request))
    return resp


@app.get("/api/share/{token}")
def api_share_feed(request: Request, token: str):
    share = share_for_request(request, token)
    if not share:
        raise HTTPException(403)
    settings = db.get_settings()
    with db.db() as conn:
        rows = conn.execute(PHOTO_SELECT + " JOIN share_photos sp ON sp.photo_id=p.id WHERE sp.share_id=? AND p.missing=0"
                            + ORDER, (share["id"],)).fetchall()
        items = serialize(conn, rows, settings, share_token=token)
    if not share["allow_download"]:
        for i in items:
            i.pop("download", None)
    return {"items": items, "more": False}


def download_name(path: str) -> str:
    return re.sub(r"[^\w\-. ]", "_", Path(path).stem) + ".jpg"


@app.get("/s/{token}/dl/{pid}")
def share_download(request: Request, token: str, pid: int):
    share = share_for_request(request, token)
    if not share or not share["allow_download"] or not photo_in_share(share["id"], pid):
        raise HTTPException(403)
    with db.db() as conn:
        row = conn.execute("SELECT * FROM photos WHERE id=? AND missing=0", (pid,)).fetchone()
    if not row:
        raise HTTPException(404)
    data, mime = media.clean_original(PHOTOS_DIR / row["path"])
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{download_name(row["path"])}"',
        "Cache-Control": "private, no-store"})


@app.get("/s/{token}/zip")
def share_zip(request: Request, token: str):
    share = share_for_request(request, token)
    if not share or not share["allow_download"]:
        raise HTTPException(403)
    with db.db() as conn:
        rows = conn.execute("SELECT p.* FROM photos p JOIN share_photos sp ON sp.photo_id=p.id "
                            "WHERE sp.share_id=? AND p.missing=0", (share["id"],)).fetchall()
    tmpdir = DATA_DIR / "tmp"
    tmpdir.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".zip", dir=tmpdir)
    os.close(fd)
    used = set()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            name = download_name(r["path"])
            while name in used:
                name = f"{Path(name).stem}_{r['id']}.jpg"
            used.add(name)
            data, _ = media.clean_original(PHOTOS_DIR / r["path"])
            z.writestr(name, data)
    fname = re.sub(r"[^\w\-]", "_", share["title"] or "photos") + ".zip"
    return FileResponse(tmp, media_type="application/zip", filename=fname,
                        background=BackgroundTask(lambda: os.unlink(tmp)))


# ================================================================ admin auth

_failures: dict[str, list[float]] = {}


def password_configured() -> bool:
    return bool(ADMIN_PASSWORD or db.get_settings()["admin_password_hash"])


def check_admin_password(pw: str) -> bool:
    if ADMIN_PASSWORD:
        return hmac.compare_digest(pw.encode(), ADMIN_PASSWORD.encode())
    stored = db.get_settings()["admin_password_hash"]
    return bool(stored) and verify_password(pw, stored)


@app.get("/admin/login", response_class=HTMLResponse)
def login_page(request: Request):
    if is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    return templates.TemplateResponse(request, "login.html", {
        "s": db.get_settings(), "setup": not password_configured(), "error": request.query_params.get("e")})


@app.post("/admin/login")
def login(request: Request, password: str = Form(""), confirm: str = Form("")):
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < 900]
    _failures[ip] = recent
    if len(recent) >= 10:
        return RedirectResponse("/admin/login?e=wait", status_code=303)
    if not password_configured():
        if len(password) < 8 or password != confirm:
            return RedirectResponse("/admin/login?e=setup", status_code=303)
        db.set_settings({"admin_password_hash": hash_password(password)})
    elif not check_admin_password(password):
        recent.append(now)
        time.sleep(1)
        return RedirectResponse("/admin/login?e=bad", status_code=303)
    _failures.pop(ip, None)
    resp = RedirectResponse("/admin", status_code=303)
    resp.set_cookie(ADMIN_COOKIE, signer.dumps("admin"), max_age=ADMIN_MAX_AGE, httponly=True,
                    samesite="strict", secure=is_secure(request))
    return resp


@app.post("/admin/logout")
def logout():
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    if not is_admin(request):
        return RedirectResponse("/admin/login", status_code=303)
    settings = db.get_settings()
    st = storage.status()
    return templates.TemplateResponse(request, "admin.html", {
        "s": settings, "storage": st, "maintenance": maintenance_reason(),
        "boot": {"envPassword": bool(ADMIN_PASSWORD), "photosDir": str(PHOTOS_DIR),
                 "unavailable": "" if st["available"] else st["reason"],
                 "readOnly": st["available"] and not photos_writable(), "readOnlyMsg": READ_ONLY_MSG}})


# ================================================================ admin API

admin_api = Depends(require_admin)


@app.get("/api/admin/photos", dependencies=[admin_api])
def admin_photos():
    settings = db.get_settings()
    with db.db() as conn:
        rows = conn.execute(PHOTO_SELECT + ORDER.replace("p.pinned DESC, ", "")).fetchall()
        return {"items": serialize(conn, rows, settings, admin=True)}


def safe_part(name: str) -> str:
    name = re.sub(r"[^\w\-. ()&+']", "_", name).strip().lstrip(".")
    return name[:120]


def unique_path(folder: Path, filename: str) -> Path:
    target = folder / filename
    stem, ext = target.stem, target.suffix
    n = 2
    while target.exists():
        target = folder / f"{stem}-{n}{ext}"
        n += 1
    return target


_writable_cache: tuple[float, bool] = (0.0, True)
READ_ONLY_MSG = ("The photos folder is read-only (for example an SMB share mounted read-only), so Folio can't "
                 "add, move or delete files there. Hide the photo instead, or change the files on the share itself.")


def photos_writable() -> bool:
    """Try a real write: permission bits on network shares often don't tell the truth."""
    global _writable_cache
    checked, ok = _writable_cache
    if time.time() - checked < 60:
        return ok
    probe = PHOTOS_DIR / f".folio-write-test-{secrets.token_hex(4)}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        ok = True
    except OSError:
        ok = False
    _writable_cache = (time.time(), ok)
    return ok


def require_writable():
    if not storage.available():
        # e.g. the share isn't mounted: writing now would land in the empty mount folder and vanish
        raise HTTPException(503, "The photos folder isn't available right now, so files can't be added, "
                                 "moved or deleted. Folio keeps retrying; try again once it's back.")
    if not photos_writable():
        raise HTTPException(409, READ_ONLY_MSG)


def load_photo(conn, pid: int):
    row = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404)
    return row


def move_to_album(conn, row, folder: str):
    """Move the file on disk into another album folder ('' = top level)."""
    folder = safe_part(folder)
    if not storage.available():
        require_writable()  # refuses with the 'not available' message
    src = PHOTOS_DIR / row["path"]
    if not src.exists():
        raise HTTPException(409, "File is missing on disk")
    require_writable()
    dest_dir = PHOTOS_DIR / folder if folder else PHOTOS_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    if src.parent.resolve() == dest_dir.resolve():
        return
    dest = unique_path(dest_dir, src.name)
    shutil.move(str(src), str(dest))
    rel = dest.relative_to(PHOTOS_DIR).as_posix()
    aid = media.album_for(conn, rel)
    st = dest.stat()
    conn.execute("UPDATE photos SET path=?, album_id=?, mtime=?, size=? WHERE id=?",
                 (rel, aid, st.st_mtime, st.st_size, row["id"]))


@app.patch("/api/admin/photos/{pid}", dependencies=[admin_api])
async def admin_update_photo(pid: int, request: Request):
    body = await request.json()
    with db.write() as conn:
        row = load_photo(conn, pid)
        fields = {}
        for k in ("title", "caption", "date"):
            if k in body:
                fields[k] = str(body[k] or "").strip()
        for k in ("nsfw", "hidden", "pinned", "private"):
            if k in body:
                fields[k] = 1 if body[k] else 0
        if fields:
            conn.execute(f"UPDATE photos SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                         [*fields.values(), pid])
        if "models" in body:
            db.set_photo_links(conn, pid, "models", body["models"])
        if "tags" in body:
            db.set_photo_links(conn, pid, "tags", body["tags"])
        if "album_folder" in body and (body["album_folder"] or "") != _folder_of(row["path"]):
            move_to_album(conn, row, body["album_folder"] or "")
        conn.execute("DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM photos WHERE album_id IS NOT NULL)")
    return admin_one(pid)


def _folder_of(path: str) -> str:
    parts = path.split("/")
    return parts[0] if len(parts) > 1 else ""


def admin_one(pid: int):
    settings = db.get_settings()
    with db.db() as conn:
        row = conn.execute(PHOTO_SELECT + " WHERE p.id=?", (pid,)).fetchone()
        return serialize(conn, [row], settings, admin=True)[0]


def trash_photo(conn, row):
    if not storage.available():
        require_writable()  # refuses: deleting now would leave the file behind on the share
    src = PHOTOS_DIR / row["path"]
    if src.exists():
        require_writable()
        dest = unique_path((PHOTOS_DIR / TRASH_DIR_NAME / row["path"]).parent, src.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
    conn.execute("DELETE FROM photos WHERE id=?", (row["id"],))


@app.delete("/api/admin/photos/{pid}", dependencies=[admin_api])
def admin_delete_photo(pid: int):
    with db.write() as conn:
        trash_photo(conn, load_photo(conn, pid))
    return {"ok": True}


@app.post("/api/admin/photos/bulk", dependencies=[admin_api])
async def admin_bulk(request: Request):
    body = await request.json()
    ids = [int(i) for i in body.get("ids", [])]
    action, value = body.get("action"), (body.get("value") or "").strip()
    flags = {"nsfw_on": ("nsfw", 1), "nsfw_off": ("nsfw", 0), "hide": ("hidden", 1), "show": ("hidden", 0),
             "pin": ("pinned", 1), "unpin": ("pinned", 0), "private_on": ("private", 1), "private_off": ("private", 0)}
    with db.write() as conn:
        for pid in ids:
            row = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
            if not row:
                continue
            if action in flags:
                col, v = flags[action]
                conn.execute(f"UPDATE photos SET {col}=? WHERE id=?", (v, pid))
            elif action == "add_tag" and value:
                db.add_photo_link(conn, pid, "tags", value)
            elif action == "add_model" and value:
                db.add_photo_link(conn, pid, "models", value)
            elif action == "move":
                move_to_album(conn, row, value)
            elif action == "delete":
                trash_photo(conn, row)
        conn.execute("DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM photos WHERE album_id IS NOT NULL)")
    return {"ok": True}


@app.post("/api/admin/upload", dependencies=[admin_api])
def admin_upload(file: UploadFile = File(...), album: str = Form(""), nsfw: str = Form("0"),
                 hidden: str = Form("0"), private: str = Form("0")):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(400, f"Unsupported file type: {ext or 'unknown'}")
    require_writable()
    folder = safe_part(album)
    target_dir = PHOTOS_DIR / folder if folder else PHOTOS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    name = safe_part(Path(file.filename).stem) or "photo"
    dest = unique_path(target_dir, name + ext)
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f, 1 << 20)
    try:
        with Image.open(dest) as im:
            im.verify()
    except Exception:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "That file isn't a readable image")
    rel = dest.relative_to(PHOTOS_DIR).as_posix()
    media.scan(blocking=True)
    with db.write() as conn:
        row = conn.execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()
        if not row:
            raise HTTPException(500, "Upload saved but not indexed; try Rescan")
        if nsfw == "1":
            conn.execute("UPDATE photos SET nsfw=1 WHERE id=?", (row["id"],))
        if hidden == "1":
            conn.execute("UPDATE photos SET hidden=1 WHERE id=?", (row["id"],))
        if private == "1":
            conn.execute("UPDATE photos SET private=1 WHERE id=?", (row["id"],))
    return admin_one(row["id"])


@app.post("/api/admin/rescan", dependencies=[admin_api])
def admin_rescan():
    return media.scan(blocking=True)


@app.post("/api/admin/purge-missing", dependencies=[admin_api])
def admin_purge_missing():
    with db.write() as conn:
        n = conn.execute("DELETE FROM photos WHERE missing=1").rowcount
    return {"removed": n}


# ---------- albums, models, tags

@app.get("/api/admin/meta", dependencies=[admin_api])
def admin_meta():
    with db.db() as conn:
        albums = conn.execute("SELECT a.*, COUNT(p.id) AS n FROM albums a LEFT JOIN photos p ON p.album_id=a.id "
                              "GROUP BY a.id ORDER BY a.sort, a.title").fetchall()
        models = conn.execute("SELECT m.*, COUNT(pm.photo_id) AS n FROM models m LEFT JOIN photo_models pm "
                              "ON pm.model_id=m.id GROUP BY m.id ORDER BY m.name").fetchall()
        tags = conn.execute("SELECT t.*, COUNT(pt.photo_id) AS n FROM tags t LEFT JOIN photo_tags pt "
                            "ON pt.tag_id=t.id GROUP BY t.id ORDER BY t.name").fetchall()
    return {"albums": [dict(r) for r in albums], "models": [dict(r) for r in models], "tags": [dict(r) for r in tags]}


@app.patch("/api/admin/albums/{aid}", dependencies=[admin_api])
async def admin_update_album(aid: int, request: Request):
    body = await request.json()
    with db.write() as conn:
        if "title" in body and body["title"].strip():
            conn.execute("UPDATE albums SET title=?, slug=? WHERE id=?",
                         (body["title"].strip(), db.unique_slug(conn, "albums", body["title"], aid), aid))
        if "description" in body:
            conn.execute("UPDATE albums SET description=? WHERE id=?", (body["description"], aid))
        if "sort" in body:
            conn.execute("UPDATE albums SET sort=? WHERE id=?", (int(body["sort"] or 0), aid))
    return {"ok": True}


@app.post("/api/admin/models", dependencies=[admin_api])
async def admin_create_model(request: Request):
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Name required")
    with db.write() as conn:
        mid = db.get_or_create(conn, "models", name)
        conn.execute("UPDATE models SET url=?, note=? WHERE id=?",
                     ((body.get("url") or "").strip(), body.get("note") or "", mid))
    return {"id": mid}


@app.patch("/api/admin/named/{table}/{rid}", dependencies=[admin_api])
async def admin_update_named(table: str, rid: int, request: Request):
    if table not in ("models", "tags"):
        raise HTTPException(404)
    body = await request.json()
    with db.write() as conn:
        if body.get("name", "").strip():
            conn.execute(f"UPDATE {table} SET name=?, slug=? WHERE id=?",
                         (body["name"].strip(), db.unique_slug(conn, table, body["name"], rid), rid))
        if table == "models":
            for k in ("url", "note"):
                if k in body:
                    conn.execute(f"UPDATE models SET {k}=? WHERE id=?", ((body[k] or "").strip(), rid))
    return {"ok": True}


@app.delete("/api/admin/named/{table}/{rid}", dependencies=[admin_api])
def admin_delete_named(table: str, rid: int):
    if table not in ("models", "tags", "shares"):
        raise HTTPException(404)
    with db.write() as conn:
        conn.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
    return {"ok": True}


# ---------- shares

@app.get("/api/admin/shares", dependencies=[admin_api])
def admin_shares(request: Request):
    base = str(request.base_url).rstrip("/")
    with db.db() as conn:
        rows = conn.execute("SELECT s.*, COUNT(sp.photo_id) AS n FROM shares s LEFT JOIN share_photos sp "
                            "ON sp.share_id=s.id GROUP BY s.id ORDER BY s.created_at DESC").fetchall()
        photo_ids = {r["id"]: [x["photo_id"] for x in conn.execute(
            "SELECT photo_id FROM share_photos WHERE share_id=?", (r["id"],))] for r in rows}
    out = []
    for r in rows:
        d = dict(r)
        d["has_password"] = bool(d.pop("password_hash"))
        d["url"] = f"{base}/s/{r['token']}"
        d["photo_ids"] = photo_ids[r["id"]]
        out.append(d)
    return {"items": out}


@app.post("/api/admin/shares", dependencies=[admin_api])
async def admin_create_share(request: Request):
    body = await request.json()
    ids = [int(i) for i in body.get("photo_ids", [])]
    with db.write() as conn:
        if body.get("model_id"):
            ids += [r["photo_id"] for r in conn.execute(
                "SELECT photo_id FROM photo_models WHERE model_id=?", (int(body["model_id"]),))]
        expires = None
        if body.get("expires_days"):
            expires = (utcnow() + timedelta(days=int(body["expires_days"]))).isoformat()
        pw = (body.get("password") or "").strip()
        sid = conn.execute(
            "INSERT INTO shares(token, title, message, password_hash, expires_at, allow_download) VALUES(?,?,?,?,?,?)",
            (secrets.token_urlsafe(16), (body.get("title") or "Shared photos").strip(), body.get("message") or "",
             hash_password(pw) if pw else "", expires, 0 if body.get("allow_download") is False else 1)).lastrowid
        for pid in set(ids):
            conn.execute("INSERT OR IGNORE INTO share_photos(share_id, photo_id) VALUES(?, ?)", (sid, pid))
    return {"id": sid}


@app.patch("/api/admin/shares/{sid}", dependencies=[admin_api])
async def admin_update_share(sid: int, request: Request):
    body = await request.json()
    with db.write() as conn:
        for pid in body.get("add", []):
            conn.execute("INSERT OR IGNORE INTO share_photos(share_id, photo_id) VALUES(?, ?)", (sid, int(pid)))
        for pid in body.get("remove", []):
            conn.execute("DELETE FROM share_photos WHERE share_id=? AND photo_id=?", (sid, int(pid)))
        for k in ("title", "message"):
            if k in body:
                conn.execute(f"UPDATE shares SET {k}=? WHERE id=?", (body[k], sid))
        if "allow_download" in body:
            conn.execute("UPDATE shares SET allow_download=? WHERE id=?", (1 if body["allow_download"] else 0, sid))
    return {"ok": True}


# ---------- settings

@app.get("/api/admin/settings", dependencies=[admin_api])
def admin_get_settings():
    s = db.get_settings()
    s.pop("admin_password_hash", None)
    s["visitor_password_set"] = bool(s.pop("visitor_password_hash", ""))
    return s


@app.put("/api/admin/settings", dependencies=[admin_api])
async def admin_put_settings(request: Request):
    body = await request.json()
    for k in ("admin_password_hash", "visitor_password_hash", "visitor_password_set"):
        body.pop(k, None)
    if "accent" in body and not re.fullmatch(r"#[0-9a-fA-F]{6}", body["accent"] or ""):
        body.pop("accent")
    db.set_settings(body)
    return admin_get_settings()


@app.post("/api/admin/visitor-password", dependencies=[admin_api])
async def admin_visitor_password(request: Request):
    """Set the visitor password ('' removes it, which also hides private photos and unlocks the site)."""
    pw = str((await request.json()).get("password") or "")
    if pw and len(pw) < 4:
        raise HTTPException(400, "Use at least 4 characters")
    db.set_settings({"visitor_password_hash": hash_password(pw) if pw else ""})
    return admin_get_settings()


@app.post("/api/admin/password", dependencies=[admin_api])
async def admin_password(request: Request):
    if ADMIN_PASSWORD:
        raise HTTPException(400, "The password is set by the server config and can't be changed here")
    body = await request.json()
    if not check_admin_password(body.get("current", "")):
        raise HTTPException(400, "Current password is wrong")
    if len(body.get("new", "")) < 8:
        raise HTTPException(400, "Use at least 8 characters")
    db.set_settings({"admin_password_hash": hash_password(body["new"])})
    return {"ok": True}
