#!/usr/bin/env bash
# Keeps Claude Remote Control running. Runs as the unprivileged user, inside tmux.
set -uo pipefail
trap 'true' INT   # Ctrl-C in the terminal stops Claude, not this loop
cd /data/workspace || exit 1
CONFIG="$HOME/.claude.json"
MIN_DELAY="${RESTART_DELAY:-5}"
delay=$MIN_DELAY

# Answer the one-time questions for the add-on's own folder only.
accept_prompts() {
  local tmp
  [[ -s "$CONFIG" ]] || (umask 077; echo '{}' >"$CONFIG")
  tmp="$(mktemp "$CONFIG.XXXXXX")" || return 0
  if jq --arg ws "$PWD" '.hasCompletedOnboarding = true | .remoteDialogSeen = true
        | .projects[$ws].hasTrustDialogAccepted = true' "$CONFIG" >"$tmp"; then
    mv "$tmp" "$CONFIG"
  else
    rm -f "$tmp"
  fi
}

while true; do
  if ! claude auth status >/dev/null 2>&1; then
    echo "signed-out" >/run/agent/state
    echo "Waiting for you to sign in: open the Claude Agent page in Home Assistant."
    until claude auth status >/dev/null 2>&1; do sleep "$MIN_DELAY"; done
  fi
  accept_prompts
  claude --version >/run/agent/version 2>/dev/null
  echo "running" >/run/agent/state
  started=$SECONDS
  claude remote-control --capacity "$MAX_SESSIONS" --permission-mode "$PERMISSION_MODE" \
    --remote-control-session-name-prefix "$SESSION_NAME"
  echo "stopped" >/run/agent/state
  if ((SECONDS - started < 60)); then
    delay=$((delay * 2 > 300 ? 300 : delay * 2))
  else
    delay=$MIN_DELAY
  fi
  echo "Remote Control stopped. Starting again in ${delay}s."
  sleep "$delay"
done
