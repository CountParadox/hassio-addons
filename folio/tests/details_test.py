"""Checks the photo details in the info panel against a running Folio, with throwaway photos.

Run inside the add-on image (see .github/workflows/validate.yml), or from the folio folder with the
packages in requirements.txt installed:  python tests/details_test.py
"""
import http.cookiejar
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image
from PIL.TiffImagePlugin import IFDRational as R

ROOT = Path(os.environ.get("FOLIO_ROOT", Path(__file__).resolve().parent.parent))
PORT = int(os.environ.get("FOLIO_TEST_PORT", "8099"))
BASE = f"http://127.0.0.1:{PORT}"
TMP = Path(tempfile.mkdtemp())
PHOTOS, DATA = TMP / "photos", TMP / "data"
SECRET = ["SERIAL-123", "Owner Name", "Artist Name", "Copyright Name", "Secret Software", "secret comment"]


def exif(base=None, sub=None, private=True) -> Image.Exif:
    e = Image.Exif()
    for k, v in (base or {}).items():
        e[k] = v
    ifd = e.get_ifd(0x8769)
    ifd.update(sub or {})
    if private:
        e[0x013B], e[0x8298], e[0x0131] = SECRET[2], SECRET[3], SECRET[4]
        ifd[0xA431], ifd[0xA430], ifd[0xA435] = SECRET[0], SECRET[1], SECRET[0]
        ifd[0x9286] = b"ASCII\0\0\0" + SECRET[5].encode()
        e.get_ifd(0x8825).update({1: "S", 2: (R(33), R(51), R(24)), 3: "E", 4: (R(151), R(12), R(36))})
    return e


def photo(name, ex=None, size=(1200, 800), **kw):
    p = PHOTOS / name
    p.parent.mkdir(parents=True, exist_ok=True)
    # a different colour each, so no two files are the same
    im = Image.new("RGB", size, (len(list(PHOTOS.rglob("*.*"))) * 11 % 255, 90, 60))
    im.save(p, **({"exif": ex} if ex is not None else {}), **kw)


FULL = {0x829A: R(1, 250), 0x829D: R(18, 10), 0x8827: 400, 0x920A: R(85), 0xA405: 128, 0x9204: R(-2, 3),
        0xA434: "FE 85mm F1.4 GM"}


def make_photos():
    photo("Studio/full.jpg", exif({0x010F: "SONY", 0x0110: "ILCE-7M4", 0x0112: 6}, FULL), (3000, 2000))
    photo("Studio/partial.jpg", exif({0x010F: "Canon", 0x0110: "Canon EOS R5"}, {0x8827: 100}))
    photo("Studio/none.jpg")
    photo("Studio/image.png", exif({0x010F: "NIKON CORPORATION", 0x0110: "NIKON Z 6_2"}, {0x829A: R(2), 0x829D: R(8)}))
    photo("Studio/apex.webp", exif({0x0110: "Old"}, {0x9201: R(6), 0x9202: R(5)}))
    photo("Film/scan.jpg", exif({0x010F: "NORITSU KOKI", 0x0110: "EZ Controller"}))
    photo("Odd/zeros.jpg", exif({0x010F: "\0\0", 0x0110: "<img src=x onerror=alert(1)>\0junk"},
                               {0x829A: R(1, 0), 0x829D: R(0, 0), 0x8827: 65535, 0x920A: R(0), 0x9204: R(0),
                                0xA434: "----"}))
    photo("Odd/types.jpg", exif({0x0110: "M" * 500}, {0x829A: "fast", 0x829D: R(-4), 0x8827: (200, 0), 0xA434: b"\xff\xfe"}))
    for n, junk in enumerate((b"garbage", b"II*\0\xff\xff\xff\xff", b"", b"II*\0\x08\0\0\0\x05\0\x0f\x01")):
        photo(f"Odd/broken{n}.jpg", b"Exif\0\0" + junk)
    photo("Odd/pointer.jpg", exif({0x0110: "Pointer"}, {0x8827: 100}))
    p = PHOTOS / "Odd/pointer.jpg"  # send the pointer to the camera details past the end of the file
    data = bytearray(p.read_bytes())
    i = data.index(b"\x87\x69\x00\x04") if b"\x87\x69\x00\x04" in data else data.index(b"\x69\x87\x04\x00")
    data[i + 8:i + 12] = b"\x7f\xff\xff\x7f"
    p.write_bytes(data)
    for n in ("private", "hidden", "adult", "shared"):
        photo(f"Flags/{n}.jpg", exif({0x0110: f"{n}-camera"}, FULL))


# ---------------------------------------------------------------- a visitor

class Visitor:
    def __init__(self):
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, path, body=None, form=None, method=None):
        data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
        headers = {"x-folio": "1"} | ({"content-type": "application/json"} if body is not None else {})
        try:
            with self.http.open(urllib.request.Request(BASE + path, data, headers, method=method)) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def json(self, path, **kw):
        status, text = self.call(path, **kw)
        assert status == 200, (path, status, text[:300])
        return json.loads(text)

    def details(self, pid, s=""):
        status, text = self.call(f"/api/photo/{pid}/details" + (f"?s={s}" if s else ""))
        if status != 200:
            return status
        for private in (*SECRET, ".jpg", "Studio", "Flags", str(PHOTOS)):
            assert private not in text, (private, text)
        d = json.loads(text)
        assert set(d) == {"gear", "exposure", "original"}, d
        return d

    def photo_status(self, pid, s=""):
        return self.call(f"/img/{pid}/large" + (f"?s={s}" if s else ""))[0]


def start():
    env = os.environ | {"FOLIO_PHOTOS": str(PHOTOS), "FOLIO_DATA": str(DATA), "FOLIO_ADMIN_PASSWORD": "test-password",
                        "FOLIO_SCAN_INTERVAL": "10"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
                         cwd=ROOT, env=env)
    for _ in range(100):
        try:
            urllib.request.urlopen(BASE + "/healthz")
            return p
        except OSError:
            time.sleep(0.1)
    raise SystemExit("Folio didn't start")


def stop(p):
    p.terminate()
    p.wait()


def wait_for(check, what):
    for _ in range(150):
        if check():
            return
        time.sleep(0.1)
    raise SystemExit(f"Timed out: {what}")


def database():
    return sqlite3.connect(DATA / "folio.db", timeout=30)


def flags():
    with database() as c:
        return c.execute("SELECT path, title, caption, hidden, private, nsfw, pinned, date, album_id, size, hash "
                         "FROM photos ORDER BY path").fetchall()


def check_details(admin, ids):
    d = {n: admin.details(i) for n, i in ids.items()}
    size = lambda n: d[n]["original"]
    assert d["full.jpg"]["gear"] == ["Sony ILCE-7M4", "FE 85mm F1.4 GM"], d["full.jpg"]
    assert d["full.jpg"]["exposure"] == ["85 mm (128 mm equiv.)", "f/1.8", "1/250 s", "ISO 400", "−0.7 EV"], d["full.jpg"]
    assert size("full.jpg")[:2] == ["2000 × 3000 px", "6 MP"] and size("full.jpg")[2].endswith("KB JPEG"), d["full.jpg"]
    assert d["partial.jpg"]["gear"] == ["Canon EOS R5"] and d["partial.jpg"]["exposure"] == ["ISO 100"], d["partial.jpg"]
    assert d["none.jpg"]["gear"] == [] and d["none.jpg"]["exposure"] == [] and size("none.jpg")[0] == "1200 × 800 px"
    assert d["image.png"]["gear"] == ["NIKON Z 6_2"] and d["image.png"]["exposure"] == ["f/8", "2 s"], d["image.png"]
    assert size("image.png")[2].endswith("PNG"), d["image.png"]
    assert d["apex.webp"]["exposure"] == ["f/5.7", "1/64 s"], d["apex.webp"]
    assert d["scan.jpg"]["gear"] == ["Scanned with Noritsu Koki EZ Controller"], d["scan.jpg"]
    assert d["zeros.jpg"]["exposure"] == [] and d["zeros.jpg"]["gear"] == ["<img src=x onerror=alert(1)>"], d["zeros.jpg"]
    assert d["types.jpg"]["gear"] == ["M" * 80] and d["types.jpg"]["exposure"] == ["ISO 200"], d["types.jpg"]
    for n in ("broken0.jpg", "broken1.jpg", "broken2.jpg", "broken3.jpg", "pointer.jpg"):
        assert d[n]["exposure"] == [] and size(n)[0] == "1200 × 800 px", (n, d[n])


def main():
    make_photos()
    with Image.open(PHOTOS / "Studio/full.jpg") as im:  # the test photos really do carry what must stay private
        e = im.getexif()
        assert e.get_ifd(0x8825) and e.get_ifd(0x8769)[0xA431] == SECRET[0] and e[0x013B] == SECRET[2]
    count = len([p for p in PHOTOS.rglob("*") if p.is_file()])
    server = start()
    try:
        admin = Visitor()
        admin.call("/admin/login", form={"password": "test-password"})
        wait_for(lambda: len(admin.json("/api/admin/photos")["items"]) == count, "all photos indexed, broken EXIF included")
        ids = {p["path"].split("/")[-1]: p["id"] for p in admin.json("/api/admin/photos")["items"]}
        check_details(admin, ids)
        print("New photos: details are right, odd and broken EXIF included")

        # ---- who may see what
        for name, change in {"private": {"private": True}, "hidden": {"hidden": True, "caption": "Mine"}, "adult": {"nsfw": True},
                             "shared": {"hidden": True}}.items():
            admin.json(f"/api/admin/photos/{ids[name + '.jpg']}", body=change, method="PATCH")
        admin.json("/api/admin/visitor-password", body={"password": "letmein"})
        everyone = [ids[n] for n in ("private.jpg", "hidden.jpg", "adult.jpg", "shared.jpg", "full.jpg")]
        sid = admin.json("/api/admin/shares", body={"photo_ids": [ids["shared.jpg"], ids["adult.jpg"]], "password": "model"})["id"]
        token = next(s for s in admin.json("/api/admin/shares")["items"] if s["id"] == sid)["url"].rsplit("/", 1)[1]

        def same_as_photo(who, visitor, allowed, s=""):
            """Details must open exactly where the photo itself opens, and be refused with the same answer."""
            for pid, ok in zip(everyone, allowed):
                got = visitor.details(pid, s)
                assert isinstance(got, dict) == bool(ok), (who, pid, got)
                assert (200 if isinstance(got, dict) else got) == visitor.photo_status(pid, s), (who, pid, got)

        for locked in ("0", "1"):
            admin.json("/api/admin/settings", body={"lock_site": locked}, method="PUT")
            public = 1 if locked == "0" else 0
            stranger, adult, guest, model = Visitor(), Visitor(), Visitor(), Visitor()
            adult.call("/api/age", form={})
            guest.call("/unlock", form={"password": "letmein"})
            same_as_photo("stranger", stranger, (0, 0, 0, 0, public))
            same_as_photo("18+ confirmed", adult, (0, 0, public, 0, public))
            same_as_photo("visitor password", guest, (1, 0, 0, 0, 1))
            same_as_photo("share link before its password", model, (0, 0, 0, 0, public), token)
            model.call(f"/s/{token}", form={"password": "model"})
            same_as_photo("share link", model, (0, 0, 1, 1, public), token)
            same_as_photo("share link's photos without the link", model, (0, 0, 0, 0, public))
            same_as_photo("admin", admin, (1, 1, 1, 1, 1))
        assert stranger.details(99999) == 404
        admin.json("/api/admin/settings", body={"lock_site": "0"}, method="PUT")
        feeds = Visitor().call("/api/feed?limit=100")[1] + model.call(f"/api/share/{token}")[1]
        assert "camera" not in feeds and "ILCE" not in feeds and "exif" not in feeds
        with database() as c:
            stored = " ".join(r[0] for r in c.execute("SELECT exif FROM photos"))
        assert not [x for x in SECRET if x in stored], stored
        print("Details open only where the photo does; no location, serial numbers or names stored or sent")

        # ---- a photo replaced by another version
        photo("Studio/partial.jpg", exif({0x0110: "Replaced"}), (1300, 800))
        admin.json("/api/admin/rescan", body={})
        assert admin.details(ids["partial.jpg"])["gear"] == ["Replaced"]
        photo("Studio/partial.jpg", exif({0x010F: "Canon", 0x0110: "Canon EOS R5"}, {0x8827: 100}))
        admin.json("/api/admin/rescan", body={})
    finally:
        stop(server)

    # ---- upgrading a library from before details were stored
    before = flags()
    with database() as c:
        c.execute("ALTER TABLE photos DROP COLUMN exif")
        c.execute("UPDATE photos SET missing=0")
    server = start()
    try:
        admin = Visitor()
        admin.call("/admin/login", form={"password": "test-password"})

        def pending():
            with database() as c:
                return c.execute("SELECT COUNT(*) FROM photos WHERE exif IS NULL").fetchone()[0]
        wait_for(lambda: not pending(), "details filled in after the upgrade")
        check_details(admin, ids)
        assert flags() == before, "the upgrade changed something besides the details"
        print("Upgrade: details filled in, captions and hidden/private/18+ flags unchanged")
    finally:
        stop(server)


if __name__ == "__main__":
    main()
    print("All good")
