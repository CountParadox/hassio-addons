"""Launcher tests. CI runs them inside the built image."""

import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ADDON = Path(__file__).parents[1]
sys.path.insert(0, str(ADDON / "launcher"))
sys.path.insert(0, str(ADDON / "vendor/reolink-unifi-protect"))
sys.path.insert(0, str(ADDON / "vendor/flvlib3"))
import run  # noqa: E402

NASTY = "-p@ss w'or\"d&$(id)`%#:/+"
OPTIONS = {
    "protect_host": "192.0.2.1",
    "adoption_token": "tok-SECRET-123456",
    "home_assistant_ip": "192.0.2.2",
    "doorbell_host": "192.0.2.3",
    "doorbell_user": "admin",
    "doorbell_password": NASTY,
    "camera_name": "Front Door",
    "protect_ring_user": "ringer",
    "protect_ring_password": "-ring pw",
    "two_way_audio": True,
    "video": "copy",
    "snapshots": "stream",
}
STREAMS = {
    "main": dict(path="h264Preview_01_main", codec="h264", width=2560, height=1920,
                 fps=20, audio=True),
    "sub": dict(path="h264Preview_01_sub", codec="h264", width=640, height=480,
                fps=10, audio=True),
}  # fmt: skip


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "DATA", tmp_path)
    monkeypatch.setattr(run, "STATE", tmp_path / "state")
    run.STATE.mkdir()


def parse(monkeypatch, **changes):
    """The bridge's own parser reads what the launcher builds."""
    from unifi.main import parse_args

    settings = run.load_settings({**OPTIONS, **changes})
    args = run.build_arguments(settings, STREAMS, "02AABBCCDDEE")
    monkeypatch.setattr(sys, "argv", ["x", *args])
    return parse_args()


def test_upstream_parser_accepts_the_arguments(monkeypatch):
    a = parse(monkeypatch)
    assert (a.host, a.ip, a.mac) == ("192.0.2.1", "192.0.2.2", "02AABBCCDDEE")
    assert a.token == "tok-SECRET-123456" and a.name == "Front Door"
    assert a.reolink_ai_password == NASTY and a.protect_ring_password == "-ring pw"
    assert (a.hi_width, a.hi_height, a.hi_fps) == (2560, 1920, 20)
    assert (a.lo_width, a.lo_height, a.lo_fps) == (640, 480, 10)
    assert a.doorbell and a.reolink_push_button and a.reolink_push_ai
    assert a.speaker and a.talkback_bridge and not a.reolink_snapshot
    assert not a.ai_sidecar and not a.http_api and a.sysid is None
    assert len(a.source) == 2 and "h264Preview_01_main" in a.source[0]


def test_variants(monkeypatch):
    a = parse(monkeypatch, video="substream", two_way_audio=False, snapshots="http",
              protect_ring_user=None, protect_ring_password=None, identity="g5_pro",
              debug=True, extra_args=["--reolink-isp"])  # fmt: skip
    assert len(a.source) == 1 and a.hi_width == 640
    assert not a.speaker and a.reolink_snapshot and a.reolink_scheme == "http"
    assert a.protect_ring_user is None and a.sysid == "0xa598" and a.verbose
    assert a.reolink_isp
    assert "libx264" in parse(monkeypatch, video="reencode").ffmpeg_args


@pytest.mark.parametrize(
    "change",
    [
        {"adoption_token": None}, {"adoption_token": "a b"}, {"protect_host": "udw"},
        {"doorbell_host": "192.0.2.1"}, {"home_assistant_ip": "192.0.2.300"},
        {"protect_ring_password": ""}, {"doorbell_password": ""},
    ],
)  # fmt: skip
def test_bad_settings_are_explained(change):
    with pytest.raises(run.ConfigError):
        run.load_settings({**OPTIONS, **change})


def test_redaction():
    redact = run.Redactor([NASTY, "tok-SECRET-123456"])
    url = run.stream_url(run.load_settings(OPTIONS), "x")
    for text in (
        f"Error opening input file {url}", f"pw {NASTY}", json.dumps({"p": NASTY}),
        repr({"p": NASTY}), "wss://h/ws?token=tok-SECRET-123456 x",
    ):  # fmt: skip
        out = redact(text)
        assert "ss w" not in out and "ss%20w" not in out and "SECRET" not in out, out
    assert redact("rtsp://u:other@h/x") == "rtsp://***:***@h/x"
    assert redact("plain line 10:20") == "plain line 10:20"


def test_state_survives_restarts():
    mac = run.camera_mac("")
    assert mac[:2] == "02" and len(mac) == 12 and run.camera_mac("") == mac
    assert run.camera_mac("02:ab:cd:12:34:56") == "02ABCD123456"
    with pytest.raises(run.ConfigError):
        run.camera_mac("01:00:00:00:00:01")
    pem = run.STATE / "client.pem"
    run.ensure_certificate(pem)
    first = pem.read_bytes()
    run.ensure_certificate(pem)
    assert pem.read_bytes() == first and stat.S_IMODE(pem.stat().st_mode) == 0o600
    import ssl

    ssl.create_default_context().load_cert_chain(pem, pem)


def test_codec_check():
    hevc = {**STREAMS, "main": {**STREAMS["main"], "codec": "hevc"}}
    s = run.load_settings(OPTIONS)
    run.check_codecs(s, STREAMS)
    with pytest.raises(run.ConfigError, match="hevc"):
        run.check_codecs(s, hevc)
    run.check_codecs({**s, "video": "substream"}, hevc)
    run.check_codecs({**s, "video": "reencode"}, hevc)


def test_frame_rate():
    assert run.frame_rate({"avg_frame_rate": "0/0", "r_frame_rate": "20/1"}) == 20
    assert run.frame_rate({"avg_frame_rate": "30000/1001"}) == 30
    assert run.frame_rate({"avg_frame_rate": "0/0", "r_frame_rate": "90000/1"}) == 15


def test_saved_streams_are_used_when_the_doorbell_is_down(monkeypatch):
    (run.STATE / "streams.json").write_text(json.dumps(STREAMS))
    monkeypatch.setattr(run, "reachable", lambda *a: False)
    assert run.read_streams(run.load_settings(OPTIONS), threading.Event()) == STREAMS


def test_bridge_is_restarted_and_secrets_stay_out_of_argv(tmp_path, monkeypatch, capfd):
    runs = tmp_path / "runs"
    child = tmp_path / "child.py"
    child.write_text(
        "import json,sys\n"
        "a=json.load(sys.stdin)\n"
        f"open({str(runs)!r},'a').write(open('/proc/self/cmdline').read()+'\\n')\n"
        "print('token is', a[0])\n"
    )
    monkeypatch.setattr(run, "CHILD", child)
    monkeypatch.setattr(run, "redact", run.Redactor(["tok-SECRET"]))
    stop = threading.Event()
    waits = []
    monkeypatch.setattr(stop, "wait", lambda t: (waits.append(t), len(waits) > 5 and stop.set()))
    run.Bridge(["tok-SECRET"], {}, stop).run_forever()
    assert waits == [5, 10, 20, 40, 60, 60]
    assert runs.read_text().count("child.py") == 6 and "SECRET" not in runs.read_text()
    assert "token is ***" in capfd.readouterr().out


def test_patch_fits_and_only_quotes(tmp_path):
    import shutil

    shutil.copytree(ADDON / "vendor/reolink-unifi-protect/unifi", tmp_path / "unifi")
    apply = [sys.executable, str(ADDON / "patches/apply.py"), str(tmp_path)]
    subprocess.run(apply, check=True)
    assert "shlex.quote(str(stream_name))" in (tmp_path / "unifi/cams/base.py").read_text()
    assert subprocess.run(apply, capture_output=True).returncode != 0


def test_settings_page_matches_the_launcher():
    yaml = pytest.importorskip("yaml")
    config = yaml.safe_load((ADDON / "config.yaml").read_text())
    names = yaml.safe_load((ADDON / "translations/en.yaml").read_text())
    assert set(config["options"]) <= set(config["schema"])
    assert set(names["configuration"]) == set(config["schema"])
    assert set(names["network"]) == set(config["ports"])
    for key, kind in config["schema"].items():
        if "password" in key or "token" in key:
            assert kind.startswith("password")
    source = (ADDON / "launcher/run.py").read_text()
    assert all(f'"{key}"' in source for key in config["schema"])


def test_a_crash_with_processes_left_behind_is_noticed(tmp_path, monkeypatch):
    """An orphan holding the output pipe open must not block the restart."""
    import time

    child = tmp_path / "child.py"
    child.write_text("import subprocess\nsubprocess.Popen(['sleep', '20'])\n")
    monkeypatch.setattr(run, "CHILD", child)
    started = time.monotonic()
    run.Bridge([], {}, threading.Event()).run_once()
    assert time.monotonic() - started < 10
