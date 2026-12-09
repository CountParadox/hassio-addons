# Changelog

## 1.2.0

- “Back soon” page: if the photos folder or SMB share can't be reached, visitors see a simple page with your name and links instead of errors. It reloads by itself when the site is back.
- The add-on now starts even if the share can't be mounted, and keeps reconnecting in the background. Previously it stopped.
- The admin page shows a banner explaining what's wrong. Uploads, moves and deletes pause until the photos are back.
- New **Settings → Maintenance**: switch the page on yourself and edit its message.

## 1.1.0

- Photos can come from an SMB share on a NAS or PC (`smb_share` option), mounted by the add-on itself.
- `/share` is now mapped as well as `/media`.
- "Open Web UI" button and a watchdog that restarts the add-on if it stops responding.
- Safety: if the photos folder suddenly looks empty (share dropped, NAS asleep), photos are no longer marked missing.
- Read-only photo folders are detected; upload, move and delete then explain why they're unavailable.

## 1.0.0

- First release: feed, filters, viewer, 18+ blur, model credits, share links, admin.
