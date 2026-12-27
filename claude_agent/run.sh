#!/usr/bin/env bash
# Prepares the add-on as root, then runs everything else as the user "agent".
set -euo pipefail

export HOME=/data/claude-home
export PATH="$HOME/.local/bin:$PATH" LANG=C.UTF-8 TERM=xterm-256color
export NMAP_PRIVILEGED=1   # nmap: use raw sockets although not root
OPTIONS=/data/options.json
CHECK_SECONDS="${CHECK_SECONDS:-30}"
UPDATE_SECONDS="${UPDATE_SECONDS:-86400}"
log() { echo "[$(date '+%H:%M:%S')] $*"; }
option() { jq -r --arg k "$1" --arg d "$2" '.[$k] // $d' "$OPTIONS" 2>/dev/null || echo "$2"; }

SESSION_NAME="$(option session_name home)"
MAX_SESSIONS="$(option max_sessions 1)"
MAX_MEMORY_MB="$(option max_memory_mb 1536)"
AUTO_UPDATE=true
# Not option(): jq's // would turn a false into the default.
[[ "$(jq -r .auto_update "$OPTIONS" 2>/dev/null)" == false ]] && AUTO_UPDATE=false
export SESSION_NAME MAX_SESSIONS

# --- Rules Claude cannot change, rebuilt from the options on every start -------
# Anything other than a clear true/false in the options keeps the stricter rule.
RULES=/etc/claude-code/managed-settings.json
[[ -s "$OPTIONS" ]] || OPTIONS=/dev/null
jq --slurpfile options "$OPTIONS" '($options[0] // {}) as $o
  | if $o.auto_accept == true
    then .permissions.defaultMode = "auto" | del(.permissions.disableAutoMode) else . end
  | if $o.confirm_changes == false then .permissions.ask = [] else . end
  | .permissions.allow += [($o.allow_commands // [])[] | "Bash(\(.))"]
  | if ($o.model // "default") != "default" then .model = $o.model else . end
  | if ($o.effort // "default") != "default" then .effortLevel = $o.effort else . end
' /etc/agent/managed-settings.json >"$RULES.new"
chmod 644 "$RULES.new"
mv "$RULES.new" "$RULES"
PERMISSION_MODE="$(jq -r .permissions.defaultMode "$RULES")"
export PERMISSION_MODE
if [[ "$PERMISSION_MODE" == auto ]]; then
  log "Auto-accept is ON: Claude acts without asking first."
else
  log "Auto-accept is off: Claude asks first."
fi
[[ "$AUTO_UPDATE" == true ]] || export DISABLE_AUTOUPDATER=1

# Not root, no way to become root, and one capability: raw sockets for scanning.
as_agent() {
  setpriv --reuid=agent --regid=agent --init-groups --no-new-privs \
    --inh-caps=-all,+net_raw --ambient-caps=-all,+net_raw --bounding-set=-all,+net_raw "$@"
}

mkdir -p "$HOME" /data/workspace /run/agent
chown agent:agent "$HOME" /data/workspace /run/agent
chmod 700 "$HOME" /run/agent
echo starting >/run/agent/state; chown agent:agent /run/agent/state
cd /data/workspace

# --- The page in Home Assistant ----------------------------------------------
if [[ -z "${INGRESS_PORT:-}" ]]; then
  INGRESS_PORT="$(curl -fsS -m 10 -H @- http://supervisor/addons/self/info \
    <<<"Authorization: Bearer ${SUPERVISOR_TOKEN:-}" | jq -r '.data.ingress_port // empty')" || true
fi
if [[ ! "${INGRESS_PORT:-}" =~ ^[1-9][0-9]*$ ]]; then
  log "Home Assistant gave no port for the page; stopping."; exit 1
fi
sed -e "s/%%PORT%%/${INGRESS_PORT}/" -e "s/%%BIND%%/${INGRESS_BIND:-172.30.32.1}/" \
    -e "s|%%ALLOW%%|${INGRESS_ALLOW:-172.30.32.2}|" /etc/agent/nginx.conf.template >/run/nginx.conf
rm -f /run/agent/ttyd.sock
as_agent ttyd --interface /run/agent/ttyd.sock --writable --debug 1 /usr/local/bin/panel.sh &
nginx -c /run/nginx.conf &

# --- Claude Code: installed in /data, so it survives add-on updates -----------
until [[ -x "$HOME/.local/bin/claude" ]]; do
  log "Downloading Claude Code from claude.ai"
  as_agent bash -o pipefail -c 'curl -fsSL https://claude.ai/install.sh | bash' && break
  log "Download failed; trying again in a minute."; sleep 60
done
log "Claude Code $(as_agent claude --version 2>/dev/null || echo 'not answering')"

claude_pids() { pgrep -u agent -f 'claude remote-control' || true; }
stop_claude() {
  local pids; pids="$(claude_pids)"
  [[ -z "$pids" ]] && return 0
  # shellcheck disable=SC2086
  kill -TERM $pids 2>/dev/null || true
  for _ in $(seq 30); do [[ -z "$(claude_pids)" ]] && return 0; sleep 1; done
  # shellcheck disable=SC2046
  kill -KILL $(claude_pids) 2>/dev/null || true
}
shutdown() {
  log "Stopping"
  pkill -u agent -f agent-loop.sh || true
  stop_claude
  exit 0
}
trap shutdown TERM INT

# Private memory of everything the agent runs, in MB.
memory_mb() {
  local pid
  for pid in $(pgrep -u agent); do cat "/proc/$pid/status" 2>/dev/null || true; done |
    awk '/^RssAnon:/ { s += $2 } END { print int(s / 1024) }'
}
idle_seconds() {
  local newest
  newest="$(find "$HOME/.claude/projects" -name '*.jsonl' -printf '%T@\n' 2>/dev/null | sort -n | tail -1)"
  echo $(( $(date +%s) - ${newest%%.*} + 0 )) 2>/dev/null || echo 999999
}

last_state="" last_update=$SECONDS
while true; do
  # If the page or the terminal dies, exit: Home Assistant's watchdog restarts us.
  [[ $(jobs -rp | wc -l) -ge 2 ]] || { log "The page stopped working; exiting."; exit 1; }

  if ! as_agent tmux has-session -t claude 2>/dev/null; then
    as_agent tmux -f /etc/agent/tmux.conf new-session -d -s claude -n agent /usr/local/bin/agent-loop.sh
    as_agent tmux new-window -d -t claude -n shell
  elif ! as_agent tmux list-windows -t claude -F '#W' | grep -qx agent; then
    as_agent tmux new-window -d -t claude -n agent /usr/local/bin/agent-loop.sh
  fi

  state="$(cat /run/agent/state 2>/dev/null || true)"
  [[ "$state" != "$last_state" ]] && { log "Agent: $state"; last_state="$state"; }

  used="$(memory_mb)"
  if ((used > MAX_MEMORY_MB)); then
    log "Using ${used} MB, over the ${MAX_MEMORY_MB} MB limit. Restarting Claude."
    stop_claude
  fi

  # Once a day: update Claude Code, and switch to it after an hour without activity.
  if [[ "$AUTO_UPDATE" == true ]] && ((SECONDS - last_update >= UPDATE_SECONDS)); then
    last_update=$SECONDS
    as_agent timeout 300 claude update >/dev/null 2>&1 || log "Claude Code update check failed"
  fi
  if [[ "$state" == running && -s /run/agent/version ]] && (($(idle_seconds) > 3600)); then
    installed="$(as_agent claude --version 2>/dev/null || true)"
    if [[ -n "$installed" && "$installed" != "$(cat /run/agent/version)" ]]; then
      log "Switching to Claude Code $installed"
      stop_claude
    fi
  fi

  sleep "$CHECK_SECONDS" & wait $! || true
done
