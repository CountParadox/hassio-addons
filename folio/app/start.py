"""Container entrypoint.

1. Reads Home Assistant add-on options (/data/options.json) or FOLIO_* environment variables.
2. If an SMB share is configured, mounts it and uses it as the photos folder.
3. Starts the web server.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

OPTIONS_FILE = Path(os.environ.get("FOLIO_OPTIONS_FILE", "/data/options.json"))
MOUNT_POINT = Path(os.environ.get("FOLIO_SMB_MOUNT", "/mnt/folio-photos"))
CRED_FILE = Path(os.environ.get("FOLIO_SMB_CREDENTIALS_FILE", "/tmp/.folio-smb-credentials"))
DRY_RUN = os.environ.get("FOLIO_DRY_RUN") == "1"
ATTEMPTS = int(os.environ.get("FOLIO_SMB_ATTEMPTS", "3"))  # at startup; the app keeps retrying after

# option name -> environment variable (environment wins, for plain Docker)
ENV = {
    "photos_folder": "FOLIO_PHOTOS",
    "admin_password": "FOLIO_ADMIN_PASSWORD",
    "scan_interval": "FOLIO_SCAN_INTERVAL",
    "smb_share": "FOLIO_SMB_SHARE",
    "smb_username": "FOLIO_SMB_USERNAME",
    "smb_password": "FOLIO_SMB_PASSWORD",
    "smb_domain": "FOLIO_SMB_DOMAIN",
    "smb_version": "FOLIO_SMB_VERSION",
    "smb_read_only": "FOLIO_SMB_READ_ONLY",
}

HINTS = [
    # order matters: the first match wins
    ("Operation not permitted", "The container isn't allowed to mount. In Docker add cap_add SYS_ADMIN + DAC_READ_SEARCH and "
                                "security_opt apparmor:unconfined (the Home Assistant add-on already has these)."),
    ("error(13)", "The server refused the login. Check smb_username / smb_password (and smb_domain if your NAS uses one)."),
    ("error(2)", "The share or folder wasn't found. Check the share name, e.g. //192.168.1.10/photos"),
    ("No such file", "The share or folder wasn't found. Check the share name, e.g. //192.168.1.10/photos"),
    ("error(112)", "Couldn't reach the server. Check the IP/hostname, that SMB is enabled on it, and the network."),
    ("error(113)", "Couldn't reach the server. Check the IP/hostname and that the NAS is switched on."),
    ("Host is down", "Couldn't reach the server, or it doesn't support this SMB version. Try setting smb_version."),
    ("error(95)", "The server doesn't support this SMB version. Try setting smb_version (e.g. 2.0 or 1.0 for old NAS boxes)."),
    ("No such device", "This system's kernel doesn't support CIFS/SMB mounts."),
    ("not supported by the system", "This system's kernel doesn't support CIFS/SMB mounts."),
    ("unknown filesystem type", "This system's kernel doesn't support CIFS/SMB mounts."),
]


def log(msg: str):
    print(f"[folio] {msg}", flush=True)


def load_options(quiet: bool = False) -> dict:
    opts = {}
    if OPTIONS_FILE.exists():
        try:
            opts = json.loads(OPTIONS_FILE.read_text())
            if not quiet:
                log(f"Using Home Assistant add-on options from {OPTIONS_FILE}")
        except Exception as e:
            log(f"Could not read {OPTIONS_FILE}: {e}")
    for key, env in ENV.items():
        if os.environ.get(env) not in (None, "") and (key not in opts or opts[key] in (None, "")):
            opts[key] = os.environ[env]
    return opts


def truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def normalise_share(share: str) -> str:
    """Accept //nas/photos, \\\\nas\\photos, smb://nas/photos or nas/photos; return //nas/photos[/sub]."""
    s = share.strip().replace("\\", "/")
    if s.lower().startswith("smb:"):
        s = s[4:]
    s = s.lstrip("/").rstrip("/")
    parts = s.split("/")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError(f"'{share}' doesn't look like a share. Use the form //192.168.1.10/photos")
    return "//" + s


def hint_for(err: str) -> str:
    for needle, hint in HINTS:
        if needle.lower() in err.lower():
            return hint
    return ""


def mount_options(opts: dict, version: str | None) -> str:
    o = []
    if opts.get("smb_username"):
        o.append(f"credentials={CRED_FILE}")
    else:
        o.append("guest")
    o += ["uid=0", "gid=0", "file_mode=0664", "dir_mode=0775", "iocharset=utf8", "noperm",
          "ro" if truthy(opts.get("smb_read_only")) else "rw"]
    if version:
        o.append(f"vers={version}")
    return ",".join(o)


def write_credentials(opts: dict):
    lines = [f"username={opts['smb_username']}"]
    if opts.get("smb_password"):
        lines.append(f"password={opts['smb_password']}")
    if opts.get("smb_domain"):
        lines.append(f"domain={opts['smb_domain']}")
    CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
    CRED_FILE.touch(mode=0o600)
    os.chmod(CRED_FILE, 0o600)
    CRED_FILE.write_text("\n".join(lines) + "\n")


FATAL = ("error(13)", "error(2)", "Operation not permitted", "No such device")


def is_fatal(err: str) -> bool:
    """Errors a retry or another SMB version won't fix (wrong password, missing share, no permission)."""
    return any(x in err for x in FATAL)


def try_mount(opts: dict, quiet: bool = False) -> tuple[bool, str]:
    """One mount attempt (trying each SMB version if 'auto'). Returns (mounted, error message).

    Also used by the running app to re-mount the share after it dropped out or wasn't there at startup.
    """
    try:
        share = normalise_share(str(opts["smb_share"]))
    except ValueError as e:
        return False, str(e)
    MOUNT_POINT.mkdir(parents=True, exist_ok=True)
    if os.path.ismount(MOUNT_POINT):
        return True, ""
    wanted = str(opts.get("smb_version") or "auto").strip()
    # "auto": let the kernel negotiate first (SMB 2.1-3.1.1), then fall back to older versions.
    versions = [None, "3.0", "2.1", "2.0", "1.0"] if wanted in ("", "auto") else [wanted]
    if not quiet:
        who = f"as {opts['smb_username']}" if opts.get("smb_username") else "as guest"
        log(f"Mounting {share} {who} at {MOUNT_POINT} "
            f"({'read-only' if truthy(opts.get('smb_read_only')) else 'read-write'})")
    last_err = ""
    try:
        if opts.get("smb_username") and not DRY_RUN:
            write_credentials(opts)
        for v in versions:
            cmd = ["mount", "-t", "cifs", share, str(MOUNT_POINT), "-o", mount_options(opts, v)]
            if DRY_RUN:
                log("DRY RUN, would run: " + " ".join(cmd))
                return True, ""
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            except FileNotFoundError:
                return False, "The 'mount' command isn't available in this container (cifs-utils missing?)."
            except subprocess.TimeoutExpired:
                r = subprocess.CompletedProcess(cmd, 1, "", "mount timed out: Host is down")
            if r.returncode == 0:
                log(f"Mounted {share} (SMB version {v or 'negotiated automatically'})")
                return True, ""
            err = (r.stderr or r.stdout).strip() or f"mount exited with code {r.returncode}"
            # keep the first (automatic negotiation) error unless a later one is more specific
            if not last_err or hint_for(err) and not hint_for(last_err):
                last_err = err
            if is_fatal(last_err):
                break
    finally:
        if not DRY_RUN:
            CRED_FILE.unlink(missing_ok=True)  # only needed while mounting
    return False, last_err


def describe(err: str) -> str:
    h = hint_for(err)
    return f"{err} Hint: {h}" if h else err


def mount_smb(opts: dict) -> Path:
    """Mount at startup, retrying a few times in case the NAS is still booting.

    If it still fails, start anyway: visitors get a 'back soon' page and the app keeps retrying.
    """
    for attempt in range(1, ATTEMPTS + 1):
        ok, err = try_mount(opts, quiet=attempt > 1)
        if ok:
            return MOUNT_POINT
        log(f"Mount attempt {attempt}/{ATTEMPTS} failed: {describe(err)}")
        if is_fatal(err) or "doesn't look like a share" in err or "isn't available" in err:
            break
        if attempt < ATTEMPTS:
            time.sleep(min(30, 5 * attempt))  # the NAS may still be booting
    log("Could not mount the share. Starting anyway: visitors see a 'back soon' page, "
        "and Folio keeps trying to connect in the background.")
    return MOUNT_POINT


def main():
    opts = load_options()
    env = os.environ
    if opts.get("smb_share"):
        photos = mount_smb(opts)
        env["FOLIO_PHOTOS"] = str(photos)
        env["FOLIO_SMB_SHARE"] = str(opts["smb_share"])  # tells the app to keep the share mounted
    elif opts.get("photos_folder"):
        env["FOLIO_PHOTOS"] = str(opts["photos_folder"])
    if opts.get("admin_password"):
        env["FOLIO_ADMIN_PASSWORD"] = str(opts["admin_password"])
    if opts.get("scan_interval"):
        env["FOLIO_SCAN_INTERVAL"] = str(opts["scan_interval"])
    log(f"Photos folder: {env.get('FOLIO_PHOTOS', '/photos')}")
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0",
           "--port", env.get("FOLIO_PORT", "8080"), "--proxy-headers", "--forwarded-allow-ips", "*"]
    if DRY_RUN:
        log("DRY RUN, would start: " + " ".join(cmd))
        return
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
