"""Home Assistant launcher for the Reolink to UniFi Protect doorbell bridge.

Reads the add-on's settings, checks the network, the clock and the doorbell's
video, then runs the bridge as an unprivileged user and keeps it running.
Every line the bridge prints is cleaned of passwords and tokens first.
"""

import datetime as dt
import email.utils
import http.client
import http.cookiejar
import ipaddress
import json
import os
import pwd
import re
import secrets
import shlex
import signal
import socket
import ssl
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("ADDON_DATA", "/data"))
STATE = DATA / "state"
CHILD = Path(__file__).with_name("child.py")
USER = "bridge"

# What the reolink-aio library accepts for the connection that carries the button.
PASSWORD_CHARS = set(string.ascii_letters + string.digits + "@$*~_-+=!?.,:;'()[]")
AUDIO = "-ar 16000 -ac 1 -c:a aac -b:a 32k"
# The G5 Pro identity is the one upstream publishes for H.264/H.265 cameras.
IDENTITIES = {
    "generic": [],
    "g5_pro": [
        "--model=UVC G5 Pro",
        "--sysid=0xa598",
        "--platform=sav837gw",
        "--fw-version=5.5.45",
        "--fw-build=92ebf37.260724.1639",
    ],
}


class ConfigError(Exception):
    """Something only the user can fix. The add-on stops and says what."""


class Redactor:
    """Removes the configured secrets, however they are quoted, from text."""

    PATTERNS = (
        (re.compile(r"//[^/@\s\"']+:[^@\s]*@"), "//***:***@"),
        (re.compile(r"((?:password|token)=)[^&\s\"']+", re.I), r"\1***"),
    )

    def __init__(self, values=()):
        forms = set()
        for value in filter(None, values):
            for form in (
                value,
                urllib.parse.quote(value, safe=""),
                urllib.parse.quote_plus(value),
                json.dumps(value)[1:-1],
                repr(value)[1:-1],
                shlex.quote(value),
            ):
                forms.add(form)
        self.forms = sorted((f for f in forms if len(f) >= 3), key=len, reverse=True)

    def __call__(self, text):
        for form in self.forms:
            text = text.replace(form, "***")
        for pattern, replacement in self.PATTERNS:
            text = pattern.sub(replacement, text)
        return text


redact = Redactor()
_print_lock = threading.Lock()

# Harmless lines the bridge's libraries print at every start.
NOISE = re.compile(
    r"ffmpeg version |  built with |  configuration: |  lib\w+ +\d+\. "
    r"|We renamed asyncio-mqtt|ImportError No module named 'PIL'"
)


def log(message, level="INFO"):
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _print_lock:
        print(f"{stamp} [{level}] {redact(str(message))}", flush=True)


# --- settings --------------------------------------------------------------


def need(options, key, label):
    value = options.get(key)
    if value is None or not str(value).strip():
        raise ConfigError(f"Fill in '{label}' on the Configuration tab.")
    # Passwords keep their spaces; everything else is trimmed.
    return str(value) if "password" in key else str(value).strip()


def need_ip(options, key, label):
    value = need(options, key, label)
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ConfigError(
            f"'{label}' must be an IP address like 192.168.1.20."
        ) from None


def load_settings(options):
    s = {
        "nvr": need_ip(options, "protect_host", "UniFi console IP address"),
        "token": need(options, "adoption_token", "Adoption token"),
        "ha_ip": need_ip(options, "home_assistant_ip", "Home Assistant IP address"),
        "cam": need_ip(options, "doorbell_host", "Doorbell IP address"),
        "cam_user": need(options, "doorbell_user", "Doorbell username"),
        "cam_pass": need(options, "doorbell_password", "Doorbell password"),
        "name": need(options, "camera_name", "Name in Protect"),
        "ring_user": (options.get("protect_ring_user") or "").strip(),
        "ring_pass": options.get("protect_ring_password") or "",
        "talk": bool(options.get("two_way_audio", True)),
        "video": options.get("video") or "copy",
        "snapshots": options.get("snapshots") or "stream",
        "identity": options.get("identity") or "generic",
        "mac": (options.get("mac") or "").strip(),
        "debug": bool(options.get("debug", False)),
        "extra": [str(a) for a in options.get("extra_args") or []],
    }
    if len({s["nvr"], s["ha_ip"], s["cam"]}) != 3:
        raise ConfigError(
            "The UniFi console, Home Assistant and the doorbell each need their own"
            " IP address. Two of the three settings are the same."
        )
    if re.search(r"\s", s["token"]):
        raise ConfigError("The adoption token has a space or line break in it.")
    if bool(s["ring_user"]) != bool(s["ring_pass"]):
        raise ConfigError("Fill in both the ring username and the ring password.")
    return s


def write_private(path, text):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def camera_mac(configured):
    """The virtual camera's MAC: as configured, else made once and kept.

    Twelve hex digits without colons, the form the bridge's identity code and
    Protect both expect.
    """
    if configured:
        mac = re.sub(r"[:-]", "", configured).upper()
        if not re.fullmatch(r"[0-9A-F]{12}", mac) or int(mac[:2], 16) & 1:
            raise ConfigError("The camera MAC must look like 02:AB:CD:12:34:56.")
        return mac
    path = STATE / "mac"
    if not path.exists():
        # 02 = locally administered, so it can't collide with a real device.
        write_private(path, "02" + secrets.token_hex(5).upper() + "\n")
    return path.read_text().strip()


def ensure_certificate(path):
    """The client certificate Protect sees, with the subject upstream uses."""
    if path.exists():
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "TW"),
            x509.NameAttribute(NameOID.LOCALITY_NAME, "Taipei"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Ubiquiti Networks Inc."),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "devint"),
            x509.NameAttribute(NameOID.COMMON_NAME, "camera.ubnt.dev"),
            x509.NameAttribute(NameOID.EMAIL_ADDRESS, "support@ubnt.com"),
        ]
    )
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=36500))
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ) + cert.public_bytes(serialization.Encoding.PEM)
    write_private(path, pem.decode())
    log("Created this camera's certificate.")


def drop_privileges():
    """Popen arguments that run the bridge as an ordinary user."""
    if os.geteuid() != 0:
        return {}
    try:
        account = pwd.getpwnam(USER)
    except KeyError:
        return {}
    os.chown(STATE, account.pw_uid, account.pw_gid)
    for path in STATE.iterdir():
        os.chown(path, account.pw_uid, account.pw_gid)
    mode = DATA.stat().st_mode
    if not mode & 0o001:
        DATA.chmod(mode | 0o001)  # let it reach its own folder, not list this one
    return {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}


# --- checks ----------------------------------------------------------------


def reachable(host, port, timeout=5):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


def insecure_context():
    # The console and the doorbell use self-signed certificates, on your LAN.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def clock_drift(host):
    """Seconds this machine is ahead of the console, or None. Good to about 1 s."""
    try:
        conn = http.client.HTTPSConnection(host, timeout=8, context=insecure_context())
        before = time.time()
        conn.request("HEAD", "/")
        stamp = conn.getresponse().getheader("Date")
        after = time.time()
        conn.close()
        remote = email.utils.parsedate_to_datetime(stamp).timestamp() + 0.5
        return (before + after) / 2 - remote
    except (OSError, http.client.HTTPException, TypeError, ValueError):
        return None


def stream_url(s, path):
    user = urllib.parse.quote(s["cam_user"], safe="")
    password = urllib.parse.quote(s["cam_pass"], safe="")
    return f"rtsp://{user}:{password}@{s['cam']}:554/{path}"


def frame_rate(stream):
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            top, bottom = stream[key].split("/")
            rate = round(int(top) / int(bottom))
        except (KeyError, ValueError, ZeroDivisionError):
            continue
        if 1 <= rate <= 60:
            return rate
    return 15


def probe_stream(s, path):
    """What the doorbell really sends on this stream, or None if it can't be read."""
    command = [
        "ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-timeout", "10000000",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate",
        "-of", "json", stream_url(s, path),
    ]  # fmt: skip
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL
        )
    except subprocess.TimeoutExpired:
        return None
    if re.search(r"\b401\b|Unauthorized", result.stderr):
        # Stop at once: Reolink locks the account after a few wrong passwords.
        raise ConfigError(
            "The doorbell refused the username or password. Correct them and start"
            " the add-on again."
        )
    try:
        streams = json.loads(result.stdout or "{}").get("streams", [])
    except ValueError:
        streams = []
    video = next((x for x in streams if x.get("codec_type") == "video"), None)
    if not video or not video.get("width"):
        if result.stderr.strip():
            log(f"Reading {path}: {result.stderr.strip().splitlines()[-1]}", "WARNING")
        return None
    return {
        "path": path,
        "codec": video["codec_name"],
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": frame_rate(video),
        "audio": any(x.get("codec_type") == "audio" for x in streams),
    }


def probe_doorbell(s):
    found = {}
    for kind in ("main", "sub"):
        for prefix in ("h264Preview_01", "Preview_01"):
            info = probe_stream(s, f"{prefix}_{kind}")
            if info:
                found[kind] = info
                break
        else:
            return None
    return found


def describe(info):
    sound = "with sound" if info["audio"] else "no sound"
    return (
        f"{info['codec']} {info['width']}x{info['height']} at {info['fps']} fps, {sound}"
    )


def check_codecs(s, streams):
    if s["video"] == "reencode":
        return
    used = ["sub"] if s["video"] == "substream" else ["main", "sub"]
    wrong = [k for k in used if streams[k]["codec"] != "h264"]
    if wrong:
        raise ConfigError(
            f"The doorbell's {' and '.join(wrong)} stream is"
            f" {streams[wrong[0]]['codec']}, but this add-on needs H.264. Switch the"
            " doorbell to H.264 if it has that setting. Otherwise set Video to"
            " 'reencode' (more work for this machine) or 'substream' (lower quality)."
        )


# --- the bridge ------------------------------------------------------------


def build_arguments(s, streams, mac):
    if s["video"] == "substream":
        high = low = streams["sub"]
        sources = [high]
    else:
        high, low = streams["main"], streams["sub"]
        sources = [high, low]
    if s["video"] == "reencode":
        ffmpeg = (
            "-c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p"
            f" -crf 23 -maxrate 6M -bufsize 6M -g {high['fps'] * 2} {AUDIO}"
        )
    else:
        ffmpeg = f"-c:v copy {AUDIO}"

    # "--flag=value" throughout, so a value that starts with a dash still works.
    args = [
        f"--host={s['nvr']}",
        f"--cert={STATE / 'client.pem'}",
        f"--token={s['token']}",
        f"--mac={mac}",
        f"--ip={s['ha_ip']}",
        f"--name={s['name']}",
        f"--fw-state-file={STATE / 'fw-version'}",
        *IDENTITIES[s["identity"]],
    ]
    if s["debug"]:
        args.append("--verbose")
    args += [
        "rtsp",
        "--source",
        *(stream_url(s, x["path"]) for x in sources),
        f"--ffmpeg-args={ffmpeg}",
        "--hi-codec=h264",
        f"--hi-width={high['width']}",
        f"--hi-height={high['height']}",
        f"--hi-fps={high['fps']}",
        "--lo-codec=h264",
        f"--lo-width={low['width']}",
        f"--lo-height={low['height']}",
        f"--lo-fps={low['fps']}",
        f"--reolink-ai-host={s['cam']}",
        f"--reolink-ai-user={s['cam_user']}",
        f"--reolink-ai-password={s['cam_pass']}",
        "--doorbell",
        "--reolink-push-button",
        # Always on: without it the bridge polls the doorbell's web server instead.
        "--reolink-push-ai",
    ]
    if s["ring_user"]:
        args += [
            f"--protect-ring-user={s['ring_user']}",
            f"--protect-ring-password={s['ring_pass']}",
        ]
    if s["talk"]:
        args += ["--speaker", "--talkback-bridge"]
    if s["snapshots"] in ("https", "http"):
        args += ["--reolink-snapshot", f"--reolink-scheme={s['snapshots']}"]
    return args + s["extra"]


def check_ring_user(s, mac, stop):
    """Say in the log whether the ring account works. Read-only."""
    if not s["ring_user"]:
        log(
            "No ring account set, so Protect won't ring yet. Add one once you've"
            " adopted the doorbell (step 4 in the documentation).",
            "WARNING",
        )
        return
    base = f"https://{s['nvr']}"
    headers = {"Origin": base, "Referer": base + "/", "Content-Type": "application/json"}
    for wait in (45, 120, 300, 600, 1800):
        if stop.wait(wait):
            return
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=insecure_context()),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        login = json.dumps(
            {"username": s["ring_user"], "password": s["ring_pass"], "rememberMe": False}
        ).encode()
        try:
            opener.open(
                urllib.request.Request(f"{base}/api/auth/login", login, headers),
                timeout=10,
            ).close()
            with opener.open(
                urllib.request.Request(f"{base}/proxy/protect/api/cameras", None, headers),
                timeout=10,
            ) as reply:
                cameras = json.load(reply)
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403, 499):
                log(
                    f"Protect refused the ring account (HTTP {error.code}). It must be"
                    " a local account with no two-factor sign-in.",
                    "ERROR",
                )
                return  # no retries, so the account isn't locked out
            continue
        except (OSError, ValueError):
            continue
        seen = {str(c.get("mac", "")).replace(":", "").upper() for c in cameras}
        if mac in seen:
            log("The ring account works and can see the doorbell in Protect.")
            return
        log(
            "The ring account signs in but can't see the doorbell. Adopt it in"
            " Protect, then give that account access to it.",
            "WARNING",
        )


def kill_leftovers(uid):
    """After a crash, end the ffmpeg pipelines the bridge left behind."""
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and entry.stat().st_uid == uid:
                os.kill(int(entry.name), signal.SIGKILL)
        except (OSError, ValueError):
            pass


class Bridge:
    REJECTED = "Protect rejected the adoption token"

    def __init__(self, args, popen_kwargs, stop):
        self.args, self.kwargs, self.stop = args, popen_kwargs, stop
        self.process = None

    def run_once(self):
        """Run until the bridge ends. True if Protect refused the token."""
        self.rejected = False
        self.process = subprocess.Popen(
            [sys.executable, str(CHILD)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd="/tmp",
            **self.kwargs,
        )
        if self.stop.is_set():
            self.process.terminate()
        try:
            self.process.stdin.write(json.dumps(self.args).encode())
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        # Read on a thread: if the bridge crashes, the ffmpeg processes it leaves
        # behind hold this pipe open, so waiting for its end would hang for good.
        reader = threading.Thread(target=self.copy_output, daemon=True)
        reader.start()
        self.process.wait()
        if "user" in self.kwargs:
            kill_leftovers(self.kwargs["user"])
        reader.join(5)
        return self.rejected

    def copy_output(self):
        for raw in self.process.stdout:
            line = raw.decode(errors="replace").rstrip()
            if self.REJECTED in line:
                self.rejected = True
            if NOISE.match(line):
                continue
            with _print_lock:
                print(redact(line), flush=True)

    def terminate(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            timer = threading.Timer(5, process.kill)
            timer.daemon = True
            timer.start()

    def run_forever(self):
        # The bridge gives up on some network errors, for instance while the
        # console reboots. Home Assistant's own watchdog is off by default and
        # stops after a few tries, so retry here for as long as it takes.
        delay = 5
        while not self.stop.is_set():
            started = time.monotonic()
            rejected = self.run_once()
            if self.stop.is_set():
                return
            if time.monotonic() - started > 300:
                delay = 5
            if rejected:
                log(
                    "Protect refused the adoption token. If the doorbell isn't in"
                    " Protect yet, get a new token, paste it in and restart the"
                    " add-on. Trying again in 5 minutes.",
                    "ERROR",
                )
                self.stop.wait(300)
                continue
            log(f"The bridge stopped. Starting it again in {delay} s.", "WARNING")
            self.stop.wait(delay)
            delay = min(delay * 2, 60)


# --- start-up --------------------------------------------------------------


def read_streams(s, stop):
    """Probe the doorbell, or fall back to what it sent last time."""
    path = STATE / "streams.json"
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict) or not {"main", "sub"} <= saved.keys():
        saved = None
    delay = 10
    while not stop.is_set():
        streams = None
        if reachable(s["cam"], 554):
            streams = probe_doorbell(s)
        else:
            log(
                f"Can't reach the doorbell at {s['cam']} on port 554. Check that it's"
                " on and that RTSP is turned on in the Reolink app.",
                "WARNING",
            )
        if streams:
            shape = {
                k: (v["codec"], v["width"], v["height"]) for k, v in streams.items()
            }
            if saved and shape != {
                k: (v["codec"], v["width"], v["height"]) for k, v in saved.items()
            }:
                log(
                    "The doorbell's video format has changed since last time. If"
                    " Protect shows no picture, remove the doorbell there and adopt"
                    " it again.",
                    "WARNING",
                )
            write_private(path, json.dumps(streams))
            return streams
        if saved:
            log("Using the video format the doorbell had last time.", "WARNING")
            return saved
        log(f"Trying the doorbell again in {delay} s.")
        stop.wait(delay)
        delay = min(delay * 2, 60)
    return None


def main():
    global redact
    stop = threading.Event()
    bridge = None

    def on_signal(*_):
        stop.set()
        if bridge:
            bridge.terminate()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        options = json.loads((DATA / "options.json").read_text())
        redact = Redactor(
            options.get(k)
            for k in ("adoption_token", "doorbell_password", "protect_ring_password")
        )
        s = load_settings(options)
        STATE.mkdir(mode=0o700, exist_ok=True)
        mac = camera_mac(s["mac"])
        ensure_certificate(STATE / "client.pem")
        shown = ":".join(mac[i : i + 2] for i in range(0, 12, 2))
        log(f"Virtual camera MAC: {shown}")
        if len(s["cam_pass"]) > 31 or set(s["cam_pass"]) - PASSWORD_CHARS:
            log(
                "The doorbell's password may stop button presses arriving. Reolink's"
                " event connection is only known to work with up to 31 letters,"
                " digits and @$*~_-+=!?.,:;'()[] characters.",
                "WARNING",
            )

        streams = read_streams(s, stop)
        if streams is None:
            return 0
        log(f"Doorbell main stream: {describe(streams['main'])}")
        log(f"Doorbell sub stream: {describe(streams['sub'])}")
        check_codecs(s, streams)
        if not reachable(s["cam"], 9000):
            log(
                f"Can't reach the doorbell on port 9000, so button presses won't"
                " arrive. That's its Media Port in the Reolink app.",
                "WARNING",
            )
        if not reachable(s["nvr"], 7442):
            log(
                f"Protect isn't answering at {s['nvr']} on port 7442 yet. The bridge"
                " will keep trying.",
                "WARNING",
            )
        drift = clock_drift(s["nvr"])
        if drift is None:
            log("Couldn't compare clocks with the UniFi console.", "WARNING")
        elif abs(drift) > 2:
            log(
                f"This machine's clock is about {abs(drift):.0f} s"
                f" {'ahead of' if drift > 0 else 'behind'} the UniFi console's. Protect"
                " drops video when they differ by more than about 1 s, so fix the"
                " time first.",
                "ERROR",
            )
        else:
            log("Clock matches the UniFi console's to within about a second.")

        args = build_arguments(s, streams, mac)
        bridge = Bridge(args, drop_privileges(), stop)
        threading.Thread(
            target=check_ring_user, args=(s, mac, stop), daemon=True
        ).start()
        bridge.run_forever()
        log("Stopped.")
        return 0
    except ConfigError as error:
        log(error, "ERROR")
        return 1


if __name__ == "__main__":
    sys.exit(main())
