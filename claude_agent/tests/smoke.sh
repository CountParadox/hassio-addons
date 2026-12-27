#!/usr/bin/env bash
# Usage: smoke.sh <image>. Runs the add-on with a stand-in for Claude: no account needed.
set -euo pipefail
IMAGE="$1" NAME="claude-agent-test-$$" PORT="${TEST_PORT:-18099}"
TMP="$(mktemp -d)"; fail=0
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run --rm -v "$TMP:/t" --entrypoint sh "$IMAGE" -c 'rm -rf /t/data' || true
  rm -rf "$TMP"
}
trap cleanup EXIT
check() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then echo "ok   $what"; else echo "FAIL $what"; fail=1; fi; }
in_c() { docker exec "$NAME" "$@"; }
agent() { in_c setpriv --reuid=agent --regid=agent --init-groups --no-new-privs --inh-caps=-all,+net_raw --ambient-caps=-all,+net_raw --bounding-set=-all,+net_raw env HOME=/data/claude-home NMAP_PRIVILEGED=1 $1; }
wait_for() { for _ in $(seq 25); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }

mkdir -p "$TMP/data/claude-home/.local/bin"
echo '{"session_name":"test","max_sessions":1,"max_memory_mb":768}' >"$TMP/data/options.json"
cat >"$TMP/data/claude-home/.local/bin/claude" <<'STUB'
#!/usr/bin/env bash
# Stand-in for Claude Code.
cd /data/claude-home || exit 1
case "$1 ${2:-}" in
  "auth status") [[ -f signed-in ]] ;;
  "--version "*) cat stub-version ;;
  "update "*) [[ ! -f release ]] || echo 2.0.0 >stub-version ;;
  "remote-control "*) echo "$*" >>starts
    exec -a "claude remote-control" python3 -c '
import os,time
b=b"x"*(900*2**20) if os.path.exists("hog") else b""
if b: os.remove("hog")
time.sleep(600)' ;;
esac
STUB
echo 1.0.0 >"$TMP/data/claude-home/stub-version"
chmod 755 "$TMP/data/claude-home/.local/bin/claude"
docker run --rm -v "$TMP/data:/data" --entrypoint chown "$IMAGE" -R agent:agent /data/claude-home

start() {
  docker run -d --name "$NAME" --init --network host -v "$TMP/data:/data" \
    -e INGRESS_PORT="$PORT" -e INGRESS_BIND=127.0.0.1 -e INGRESS_ALLOW=127.0.0.1 \
    -e CHECK_SECONDS=2 -e UPDATE_SECONDS=5 -e RESTART_DELAY=1 -e SUPERVISOR_TOKEN=test-token "$IMAGE" >/dev/null
}
rules() { in_c jq -e "$1" /etc/claude-code/managed-settings.json; }
start

starts() { in_c sh -c 'cat /data/claude-home/starts 2>/dev/null | wc -l'; }
more_starts() { [[ "$(starts)" -gt "$1" ]]; }

check "page answers on the internal address" wait_for curl -fsS "http://127.0.0.1:$PORT/"
check "nothing listens on the network" bash -c "! ss -ltnH | awk '{print \$4}' | grep -E '^(0\.0\.0\.0|\[::\]|\*):$PORT\$'"
check "waits while signed out" bash -c "sleep 3; [[ \$(docker exec $NAME sh -c 'cat /data/claude-home/starts 2>/dev/null | wc -l') == 0 ]]"
in_c touch /data/claude-home/signed-in
check "starts Remote Control after sign-in" wait_for more_starts 0
check "one session, asking first" in_c grep -qx -- 'remote-control --capacity 1 --permission-mode default --remote-control-session-name-prefix test' /data/claude-home/starts
check "Claude is not root" bash -c "docker exec $NAME ps -o user= -p \$(docker exec $NAME pgrep -o -f 'claude remote-control') | grep -qx agent"
check "Claude holds only the raw-socket capability" in_c sh -c 'grep -q "^CapEff:.*0000000000002000$" /proc/$(pgrep -o -f "claude remote-control")/status && grep -q "^CapBnd:.*0000000000002000$" /proc/$(pgrep -o -f "claude remote-control")/status'
check "locked rules are valid and root-owned" in_c sh -c 'jq -e ".permissions.disableBypassPermissionsMode==\"disable\"" /etc/claude-code/managed-settings.json && [ "$(stat -c %U /etc/claude-code/managed-settings.json)" = root ]'
check "options left alone change no rules" in_c sh -c 'jq -S . /etc/agent/managed-settings.json >/tmp/a && jq -S . /etc/claude-code/managed-settings.json | cmp - /tmp/a'
check "Claude cannot edit the rules" bash -c "! docker exec -u agent $NAME test -w /etc/claude-code/managed-settings.json"
check "raw network scan works" agent "nmap -sn -PE --send-ip 127.0.0.1"
check "SYN scan works" agent "nmap -sS -p $PORT 127.0.0.1"
check "tcpdump can listen" agent "tcpdump -i lo -d icmp"
check "network tools present" in_c sh -c 'command -v ssh arp-scan mtr traceroute dig whois nc snmpwalk git python3 rg'
check "ha-api rejects option and path tricks" in_c sh -c '! ha-api GET --help && ! ha-api GET ../x && ! ha-api PUT states'
n="$(starts)"; in_c pkill -f 'claude remote-control'
check "restarts Claude when it exits" wait_for more_starts "$n"
n="$(starts)"; in_c touch /data/claude-home/hog; in_c pkill -f 'claude remote-control'
check "restarts Claude over the memory limit" wait_for more_starts "$((n + 1))"
check "logged the memory restart" wait_for bash -c "docker logs $NAME 2>&1 | grep -q 'over the 768 MB limit'"
in_c touch /data/claude-home/release
check "switches to a new version when idle" wait_for bash -c "docker logs $NAME 2>&1 | grep -q 'Switching to Claude Code 2.0.0'"
check "runs the new version" wait_for in_c grep -qx 2.0.0 /run/agent/version
check "token stays out of the log" bash -c "! docker logs $NAME 2>&1 | grep -q test-token"
s=$(date +%s); docker stop -t 40 "$NAME" >/dev/null
check "stops cleanly" bash -c "[[ \$(docker inspect -f '{{.State.ExitCode}}' $NAME) == 0 && $(( $(date +%s) - s )) -lt 35 ]]"

# Again with the other options set. "release" is still there, so an update would give 2.0.0.
docker rm -f "$NAME" >/dev/null
docker run --rm -i -v "$TMP/data:/data" --entrypoint sh "$IMAGE" -c \
  'cd /data/claude-home && rm -f starts && echo 1.0.0 >stub-version && cat >/data/options.json' <<'OPTIONS'
{"session_name":"test","max_sessions":2,"max_memory_mb":768,"auto_accept":true,"confirm_changes":false,
 "allow_commands":["nmap *","arp-scan -l"],"model":"sonnet","effort":"low","auto_update":false}
OPTIONS
start
check "auto-accept: starts in auto mode" wait_for in_c grep -qx -- 'remote-control --capacity 2 --permission-mode auto --remote-control-session-name-prefix test' /data/claude-home/starts
check "auto-accept: auto mode is unlocked" rules '.permissions.defaultMode == "auto" and (.permissions | has("disableAutoMode") | not)'
check "auto-accept: bypass mode and private files stay blocked" rules '.permissions.disableBypassPermissionsMode == "disable" and (.permissions.deny | length) == 2'
check "confirm_changes off: no commands that always ask" rules '.permissions.ask == []'
check "allow_commands are added" rules '.permissions.allow | contains(["Bash(ha-api GET *)", "Bash(nmap *)", "Bash(arp-scan -l)"])'
check "model and effort are set" rules '.model == "sonnet" and .effortLevel == "low"'
check "Claude still cannot edit the rules" bash -c "! docker exec -u agent $NAME test -w /etc/claude-code/managed-settings.json"
check "auto_update off: stays on the installed version" bash -c "sleep 8; docker exec $NAME grep -qx 1.0.0 /data/claude-home/stub-version"
echo '{"auto_accept":false}' | docker exec -i "$NAME" sh -c 'cat >/data/options.json'
docker restart -t 40 "$NAME" >/dev/null
check "turning auto-accept off locks it again" wait_for rules '.permissions.disableAutoMode == "disable" and (.permissions.ask | length) == 5 and .model == null'
check "and starts asking first again" wait_for in_c sh -c 'tail -1 /data/claude-home/starts | grep -q -- "--permission-mode default"'
[[ $fail == 0 ]] || docker logs "$NAME" 2>&1 | tail -30
exit $fail
