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

This is how it works with the options left alone.

- Claude asks before running commands or changing files. A few read-only things run
  without asking: `ping`, reading Home Assistant states with `ha-api GET`, and commands
  Claude Code itself treats as read-only.
- `ssh`, `scp`, `sftp` and Home Assistant changes made with `ha-api` ask **every time**,
  even after "don't ask again".
- The modes that skip approval are switched off.
- `auto_accept` and `confirm_changes` below change this.
- This is a safety net, not a wall: once you approve a command, it runs. Read it first.

## Auto-accept

With `auto_accept` on, Claude runs in Claude Code's
[auto mode](https://code.claude.com/docs/en/permission-modes#eliminate-prompts-with-auto-mode):
it acts without asking you, and a safety check blocks actions it judges risky.

**Your other Claude sessions can then message this one and have it act on this box, which can
control Home Assistant and reach your network, without you approving each message.**

What still asks depends on `confirm_changes`:

| `auto_accept` | `confirm_changes` | SSH and Home Assistant changes | Everything else |
| --- | --- | --- | --- |
| off | on | ask every time | asks |
| on | on | ask every time | runs, safety check only |
| on | off | run, safety check only | runs, safety check only |
| off | off | ask, "don't ask again" works | asks |

`confirm_changes` matches commands by how they start (`ssh`, `scp`, `sftp`, `ha-api POST`,
`ha-api DELETE`), so a script that reaches a device another way is not caught by it.

A session from before the change can come back in its old mode. If so, change the mode in the
Claude app or start a new session.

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
| `auto_accept` | `false` | Act without asking first, see [Auto-accept](#auto-accept) |
| `confirm_changes` | `true` | Always ask before `ssh`, `scp`, `sftp` and Home Assistant changes |
| `allow_commands` | none | Commands that never ask, such as `nmap *` |
| `model` | `default` | Model new sessions start with: `opus`, `sonnet`, `haiku` or `fable` |
| `effort` | `default` | How hard it thinks: `low`, `medium`, `high` or `xhigh` |
| `auto_update` | `true` | Update Claude Code daily |

Restart the add-on after changing an option.

## Updates and backups

Claude Code checks for updates daily and switches after an hour without activity. With
`auto_update` off, run `claude update` in the add-on's terminal when you want a new version.

The Claude sign-in, chat history and SSH keys are left out of Home Assistant backups, so
sign in and add keys again after restoring one. Notes in `/data/workspace` are backed up.
