"""SQLite storage. The photo files on disk are the source of truth for images;
this database holds everything you add on top (captions, models, tags, flags, shares)."""
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager

from .config import DB_PATH, DEFAULT_SETTINGS

SCHEMA = """
CREATE TABLE IF NOT EXISTS albums(
    id INTEGER PRIMARY KEY,
    folder TEXT UNIQUE NOT NULL,
    slug TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    cover_id INTEGER,
    sort INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS photos(
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    hash TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    album_id INTEGER REFERENCES albums(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    nsfw INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    private INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    date TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    missing INTEGER NOT NULL DEFAULT 0,
    exif TEXT  -- camera details as JSON (see details.py); NULL until the file has been read for them
);
CREATE INDEX IF NOT EXISTS photos_hash ON photos(hash);
CREATE INDEX IF NOT EXISTS photos_feed ON photos(pinned, date);
CREATE TABLE IF NOT EXISTS models(
    id INTEGER PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS photo_models(
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    PRIMARY KEY(photo_id, model_id)
);
CREATE TABLE IF NOT EXISTS tags(
    id INTEGER PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_tags(
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY(photo_id, tag_id)
);
CREATE TABLE IF NOT EXISTS shares(
    id INTEGER PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    expires_at TEXT,
    allow_download INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS share_photos(
    share_id INTEGER NOT NULL REFERENCES shares(id) ON DELETE CASCADE,
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    PRIMARY KEY(share_id, photo_id)
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_write_lock = threading.RLock()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def write():
    """Serialise writers so the scanner and admin edits never trip over each other."""
    with _write_lock, db() as conn:
        yield conn


def init():
    with write() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        # columns added after 1.0: add them to existing databases
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(photos)")}
        if "private" not in cols:
            conn.execute("ALTER TABLE photos ADD COLUMN private INTEGER NOT NULL DEFAULT 0")
        if "exif" not in cols:
            conn.execute("ALTER TABLE photos ADD COLUMN exif TEXT")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "item"


def unique_slug(conn, table: str, base: str, exclude_id: int | None = None) -> str:
    slug, n = slugify(base), 2
    root = slug
    while True:
        row = conn.execute(f"SELECT id FROM {table} WHERE slug=?", (slug,)).fetchone()
        if not row or row["id"] == exclude_id:
            return slug
        slug = f"{root}-{n}"
        n += 1


# ---------- settings ----------

def get_settings() -> dict:
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] for r in rows})
    return s


def set_settings(values: dict):
    with write() as conn:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, str(v)),
                )


# ---------- tags & models ----------

def get_or_create(conn, table: str, name: str) -> int:
    name = name.strip()
    slug = slugify(name)
    row = conn.execute(f"SELECT id FROM {table} WHERE slug=?", (slug,)).fetchone()
    if row:
        return row["id"]
    return conn.execute(f"INSERT INTO {table}(slug, name) VALUES(?, ?)", (slug, name)).lastrowid


def set_photo_links(conn, photo_id: int, table: str, names: list[str]):
    link = "photo_models" if table == "models" else "photo_tags"
    col = "model_id" if table == "models" else "tag_id"
    conn.execute(f"DELETE FROM {link} WHERE photo_id=?", (photo_id,))
    for name in names:
        if name.strip():
            rid = get_or_create(conn, table, name)
            conn.execute(f"INSERT OR IGNORE INTO {link}(photo_id, {col}) VALUES(?, ?)", (photo_id, rid))


def add_photo_link(conn, photo_id: int, table: str, name: str):
    link = "photo_models" if table == "models" else "photo_tags"
    col = "model_id" if table == "models" else "tag_id"
    rid = get_or_create(conn, table, name)
    conn.execute(f"INSERT OR IGNORE INTO {link}(photo_id, {col}) VALUES(?, ?)", (photo_id, rid))


def links_for(conn, photo_ids: list[int]) -> tuple[dict, dict]:
    """Return ({photo_id: [model rows]}, {photo_id: [tag rows]})."""
    models, tags = {}, {}
    if not photo_ids:
        return models, tags
    q = ",".join("?" * len(photo_ids))
    for r in conn.execute(
        f"SELECT pm.photo_id, m.id, m.slug, m.name, m.url FROM photo_models pm JOIN models m ON m.id=pm.model_id "
        f"WHERE pm.photo_id IN ({q}) ORDER BY m.name", photo_ids):
        models.setdefault(r["photo_id"], []).append({"id": r["id"], "slug": r["slug"], "name": r["name"], "url": r["url"]})
    for r in conn.execute(
        f"SELECT pt.photo_id, t.id, t.slug, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id "
        f"WHERE pt.photo_id IN ({q}) ORDER BY t.name", photo_ids):
        tags.setdefault(r["photo_id"], []).append({"id": r["id"], "slug": r["slug"], "name": r["name"]})
    return models, tags
