# Changelog

## 1.4.0

- The info panel on each photo now also shows the camera, lens, focal length, aperture, shutter speed, ISO and exposure compensation, plus the original file's dimensions, megapixels, size and type. It works on the site and in share links.
- Photos already in your library get their details filled in after the update, in the background. Captions, tags, and hidden, private and 18+ settings aren't touched.
- Location, serial numbers, and owner and artist names are never stored or shown, and downloads still have all of that removed.

## 1.3.0

- Private photos: a new *Private* flag, shown only to visitors who enter the visitor password (set it in **Settings → Private viewing**).
- Option to lock the whole site behind the visitor password. Share links for models still work without it.
- Until a visitor confirms they're 18+, blurred 18+ photos are shown after the others instead of mixed in.
- Admin: the selection now clears after a bulk action, and a “back to top” button appears while photos are selected.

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
