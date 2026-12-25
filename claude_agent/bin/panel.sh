#!/usr/bin/env bash
# What the add-on's page shows: the Claude sign-in first, then the live session.
set -uo pipefail
cd /data/workspace || exit 1
if [[ ! -x "$HOME/.local/bin/claude" ]]; then
  echo "Claude Code is still being downloaded. See the add-on log, then reload this page."
  sleep 10; exit 0
fi
if ! claude auth status >/dev/null 2>&1; then
  echo "Sign in with your Claude subscription. Open the link, then paste the code here."
  echo
  claude auth login --claudeai || { echo "Sign-in did not finish. Reload this page to try again."; sleep 10; exit 1; }
fi
for _ in $(seq 30); do
  tmux has-session -t claude 2>/dev/null && exec tmux attach-session -t claude
  sleep 1
done
echo "The agent is not running yet. See the add-on log."
sleep 10
