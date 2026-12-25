# Claude Agent

Not made or endorsed by Anthropic. Needs a Claude subscription (Remote Control does
not work with an API key).

## Set up

1. Start the add-on. The first start downloads Claude Code from claude.ai.
2. Select **Open Web UI**, open the sign-in link and paste the code back into the page.
3. In the Claude app, open Claude Code and pick the session starting with your session name.

## What it can reach

- **Home Assistant: administrator-level.** It can control devices and change or delete
  automations. Home Assistant has no smaller option for add-ons.
- **Your home network: the same as any computer on it**, plus services on the Home
  Assistant machine itself. It has no logins to your devices until you add them.
- **Not requested:** the Supervisor API (other add-ons, the host), your Home Assistant
  files, full hardware access.

Inside the add-on Claude is not root and cannot become root.

## Asking first

- Claude asks before running commands or changing files. A few read-only things run
  without asking: `ping`, reading Home Assistant states with `ha-api GET`, and commands
  Claude Code itself treats as read-only.
- `ssh`, `scp`, `sftp` and Home Assistant changes made with `ha-api` ask **every time**,
  even after "don't ask again".
- The modes that skip approval are switched off.
- This is a safety net, not a wall: once you approve a command, it runs. Read it first.

## Device logins

None are included. To let Claude use SSH, open the add-on's page, press `Ctrl-b` then `n`
for a shell and run `ssh-keygen -t ed25519`. Add the public key (`~/.ssh/id_ed25519.pub`)
to the device, ideally for an account with limited rights. Never paste passwords into chat.

## Options

| Option | Default | |
| --- | --- | --- |
| `session_name` | `home` | Start of the name shown in the Claude app |
| `max_sessions` | `1` | Sessions at the same time |
| `max_memory_mb` | `1536` | Claude is restarted above this |

## Updates and backups

Claude Code checks for updates daily and switches after an hour without activity.

The Claude sign-in, chat history and SSH keys are left out of Home Assistant backups, so
sign in and add keys again after restoring one. Notes in `/data/workspace` are backed up.
