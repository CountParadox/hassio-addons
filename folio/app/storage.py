"""Is the photos folder there?

Keeps track of whether the photos can be read (so the site can show a 'back soon' page instead of
errors), and re-mounts the SMB share when it wasn't there at startup or dropped out later.
"""
import logging
import os
import subprocess
import threading
import time

from .config import PHOTOS_DIR

log = logging.getLogger("folio.storage")

SMB = bool(os.environ.get("FOLIO_SMB_SHARE"))  # set by app/start.py when it manages a share

_lock = threading.Lock()
_state = {"available": True, "reason": "", "since": time.time()}
_retry = {"next": 0.0, "fails": 0, "last_err": ""}


def available() -> bool:
    return _state["available"]


def status() -> dict:
    with _lock:
        return dict(_state)


def set_status(ok: bool, reason: str = ""):
    with _lock:
        if ok != _state["available"]:
            if ok:
                log.info("Photos folder is back. The site is live again.")
            else:
                log.warning("Photos folder unavailable, showing visitors the 'back soon' page: %s", reason)
            _state.update(available=ok, since=time.time())
        _state["reason"] = "" if ok else reason


def probe() -> tuple[bool, str]:
    """Cheap check that the folder is there and readable."""
    if SMB and not os.path.ismount(PHOTOS_DIR):
        return False, "The SMB share isn't connected."
    if not PHOTOS_DIR.is_dir():
        return False, f"The photos folder {PHOTOS_DIR} doesn't exist."
    try:
        with os.scandir(PHOTOS_DIR) as it:
            next(it, None)
    except OSError as e:
        return False, f"The photos folder can't be read ({e.strerror or e})."
    return True, ""


def _remount() -> tuple[bool, str]:
    from . import start  # the same mount code the container uses at startup

    if os.path.ismount(PHOTOS_DIR):
        # Mounted but unreadable: a stale connection. Detach it so a fresh mount can replace it.
        try:
            subprocess.run(["umount", "-l", str(PHOTOS_DIR)], capture_output=True, timeout=30)
        except Exception as e:
            return False, f"Couldn't detach the stale share: {e}"
    ok, err = start.try_mount(start.load_options(quiet=True), quiet=True)
    if ok:
        _retry.update(fails=0, next=0.0, last_err="")
        return True, ""
    _retry["fails"] += 1
    # A wrong password or missing share won't fix itself quickly, so don't hammer the NAS.
    delay = 300 if start.is_fatal(err) else min(120, 15 * _retry["fails"])
    _retry["next"] = time.time() + delay
    if err != _retry["last_err"] or _retry["fails"] % 10 == 1:
        log.warning("Reconnecting to the share failed (attempt %d, next try in %ds): %s",
                    _retry["fails"], delay, start.describe(err))
    _retry["last_err"] = err
    return False, "Can't connect to the SMB share: " + start.describe(err)


def check() -> tuple[bool, str]:
    """Check the folder; re-mount the share if it's gone. Called from the scanner thread."""
    ok, reason = probe()
    if not ok and SMB and time.time() >= _retry["next"]:
        mounted, err = _remount()
        ok, reason = probe() if mounted else (False, err)
    elif not ok and SMB and _state["reason"].startswith("Can't connect"):
        reason = _state["reason"]  # keep the more useful message between retries
    return ok, reason
