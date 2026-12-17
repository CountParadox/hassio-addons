"""Runtime configuration: environment variables, plus Home Assistant add-on options when present."""
import os
import secrets
from pathlib import Path


# Home Assistant add-on options are turned into these variables by app/start.py.
PHOTOS_DIR = Path(os.environ.get("FOLIO_PHOTOS", "/photos"))
DATA_DIR = Path(os.environ.get("FOLIO_DATA", "/data"))
CACHE_DIR = DATA_DIR / "cache"
DB_PATH = DATA_DIR / "folio.db"
SCAN_INTERVAL = int(os.environ.get("FOLIO_SCAN_INTERVAL", "60"))
# Optional: if set, this password is always used for /admin and can't be changed from the UI.
ADMIN_PASSWORD = os.environ.get("FOLIO_ADMIN_PASSWORD", "")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
TRASH_DIR_NAME = ".trash"

for d in (PHOTOS_DIR, DATA_DIR, CACHE_DIR):
    d.mkdir(parents=True, exist_ok=True)

_secret_file = DATA_DIR / "secret.key"
if not _secret_file.exists():
    _secret_file.write_text(secrets.token_urlsafe(48))
SECRET_KEY = _secret_file.read_text().strip()

DEFAULT_SETTINGS = {
    "site_name": "Portfolio",
    "tagline": "Photography",
    "bio": "",
    "links_url": "",
    "links_label": "Links & contact",
    "accent": "#d4a373",
    "age_gate_text": "Some images on this site are marked 18+. Please confirm you are 18 or older to view them.",
    "protect_images": "1",        # block right-click / drag / long-press save
    "hotlink_protect": "1",       # refuse image requests referred from other sites
    "watermark_enabled": "0",
    "watermark_text": "",
    "watermark_opacity": "0.35",
    "max_display": "2048",        # long edge of the image shown in the viewer
    "new_hidden": "0",            # new photos start hidden until reviewed in admin
    "allow_indexing": "1",        # search engines
    "maintenance": "0",           # show visitors the 'back soon' page
    "maintenance_text": "The gallery is taking a short break. Please check back soon.",
    "admin_password_hash": "",
    "visitor_password_hash": "",  # unlocks private photos (and the whole site when lock_site is on)
    "lock_site": "0",             # ask for the visitor password before showing anything
}
