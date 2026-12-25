#!/usr/bin/env bash
# Runs the built image against a stand-in doorbell and a stand-in Protect.
# Usage: end_to_end.sh <image>
set -euo pipefail

image=$1
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
net=rp-test
password='-p@ss_1&$(id)+x'

cleanup() {
  docker rm -f rp-addon rp-protect rp-button rp-doorbell rp-video >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

mkdir -p "$work/data"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=test \
  -keyout "$work/key.pem" -out "$work/crt.pem" 2>/dev/null
cat "$work/key.pem" "$work/crt.pem" > "$work/test.pem"
chmod 755 "$work"; chmod 644 "$work/test.pem"
cp "$here/fake_protect.py" "$work/"

PASSWORD=$password python3 - "$work" <<'PY'
import json, os, sys
password = os.environ["PASSWORD"]
json.dump({
    "rtspAddress": ":554", "rtspAuthMethods": ["digest"], "rtmp": False,
    "hls": False, "webrtc": False, "srt": False,
    "authInternalUsers": [
        {"user": "admin", "pass": password, "ips": [], "permissions": [{"action": "read"}]},
        {"user": "any", "pass": "", "ips": ["127.0.0.1"], "permissions": [{"action": "publish"}]},
    ],
    "paths": {"all_others": {}},
}, open(f"{sys.argv[1]}/doorbell.json", "w"))
json.dump({
    "protect_host": "10.98.0.10", "adoption_token": "ci-SECRET-token",
    "home_assistant_ip": "10.98.0.1", "doorbell_host": "10.98.0.20",
    "doorbell_user": "admin", "doorbell_password": password,
    "camera_name": "Front Door", "protect_ring_user": "ringer",
    "protect_ring_password": "-ring pw", "two_way_audio": True, "video": "copy",
    "snapshots": "stream",
    # The stand-in has no Reolink event port, so the button is polled instead.
    "extra_args": ["--reolink-visitor-poll"],
}, open(f"{sys.argv[1]}/data/options.json", "w"))
PY

docker network create --subnet 10.98.0.0/24 "$net" >/dev/null
docker run -d --name rp-doorbell --network "$net" --ip 10.98.0.20 \
  -v "$work/doorbell.json:/mediamtx.yml:ro" bluenviron/mediamtx >/dev/null
sleep 2
docker run -d --name rp-video --network container:rp-doorbell "$image" \
  ffmpeg -nostdin -loglevel error \
  -re -f lavfi -i testsrc2=size=1280x960:rate=20 \
  -re -f lavfi -i sine=sample_rate=16000 \
  -c:v libx264 -preset ultrafast -pix_fmt yuv420p -g 40 -c:a aac \
  -f rtsp rtsp://127.0.0.1:554/h264Preview_01_main \
  -c:v libx264 -preset ultrafast -pix_fmt yuv420p -g 20 -r 10 -s 640x480 -c:a aac \
  -f rtsp rtsp://127.0.0.1:554/h264Preview_01_sub >/dev/null
docker run -d --name rp-button --network container:rp-doorbell -v "$work:/w:ro" \
  "$image" python /w/fake_protect.py 10.98.0.20 /w/test.pem >/dev/null
docker run -d --name rp-protect --network "$net" --ip 10.98.0.10 -v "$work:/w:ro" \
  "$image" python /w/fake_protect.py 10.98.0.10 /w/test.pem >/dev/null
sleep 3
docker run -d --init --name rp-addon --network "$net" --tmpfs /tmp \
  -v "$work/data:/data" "$image" >/dev/null

fail() {
  echo "FAILED: $1"
  echo "--- add-on"; docker logs rp-addon 2>&1 | tail -60
  echo "--- protect"; docker logs rp-protect 2>&1 | tail -20
  echo "--- doorbell"; docker logs rp-doorbell 2>&1 | tail -5; docker logs rp-video 2>&1 | tail -5
  exit 1
}

wait_for() { # <container> <text> [how many times]
  for _ in $(seq 1 60); do
    [ "$(docker logs "$1" 2>&1 | grep -cF -- "$2")" -ge "${3:-1}" ] && { echo "ok: $2"; return; }
    sleep 1
  done
  fail "never saw '$2'"
}

wait_for rp-protect "adopted Front Door doorbell True"
for channel in video1 video2 video3; do wait_for rp-protect "$channel is flowing"; done
wait_for rp-protect "got a snapshot True"
wait_for rp-protect "rang door_bell True"

echo "Killing the bridge to check that it comes back"
docker exec rp-addon python -c '
import os, pathlib
for p in pathlib.Path("/proc").iterdir():
    if not p.name.isdigit() or int(p.name) == os.getpid():
        continue
    if (p / "cmdline").read_bytes().endswith(b"/child.py\0"):
        os.kill(int(p.name), 9)'
wait_for rp-addon "The bridge stopped"
wait_for rp-protect "adopted Front Door doorbell True" 2

[ "$(docker exec rp-addon stat -c %U /data/state/client.pem)" = bridge ] || fail "bridge runs as root"
if docker logs rp-addon 2>&1 | grep -E 'SECRET|p@ss|p%40ss|ring pw'; then
  fail "a secret reached the log"
fi
echo "ok: no secret in the log"
docker stop rp-addon >/dev/null
[ "$(docker inspect rp-addon --format '{{.State.ExitCode}}')" = 0 ] || fail "didn't stop cleanly"
echo "ok: stops cleanly"
