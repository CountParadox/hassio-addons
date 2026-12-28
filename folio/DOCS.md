# Folio photo portfolio

A self-hosted photography portfolio: one continuous feed, album/model/tag filters, per-image 18+ blur, model credits and private share links for models.

## Setup

1. Choose where your photos live (see below), then start the add-on.
2. Click **Open Web UI**, or go to `http://<home-assistant-ip>:8080/admin`.
3. If you left `admin_password` empty, choose a password on that first visit.
4. Go to **Settings** and set your site name, bio and links page.

## Where your photos live

Sub-folders become albums. A folder with `18+` or `nsfw` in its name marks its photos 18+ automatically.

### Option 1: an SMB share on your NAS or PC (built in)

Fill in the add-on options:

| Option | Example |
|---|---|
| `smb_share` | `//192.168.1.10/photos`, or a sub-folder: `//192.168.1.10/photos/portfolio` |
| `smb_username` / `smb_password` | your NAS login (leave empty for guest shares) |
| `smb_domain` | usually empty |
| `smb_version` | `auto` (change only if the log tells you to) |
| `smb_read_only` | turn on if Folio should never change files on the share |

When `smb_share` is set, it replaces `photos_folder`. Check the add-on **Log** after starting. You should see `Mounted //192.168.1.10/photos`. If not, the log says why (wrong password, share not found, server unreachable) and what to change.

Notes:
- Uploads from the admin page are saved to the share, and *Delete* moves files into a `.trash` folder on the share. With `smb_read_only` on, both are turned off; copy files onto the share instead.
- If the share can't be reached (NAS off or asleep, network down, wrong password), the site doesn't break: visitors see a simple “back soon” page with your name and links button. The admin page shows a banner saying why. Folio keeps reconnecting in the background (every 15 seconds to 2 minutes, or every 5 minutes after a login error), and the site comes back by itself. Open visitor pages also reload on their own.
- The same applies if the share drops out while running. Your captions, tags and shares are kept, and nothing is marked missing.

### Option 2: Home Assistant's own network storage

You can also add the share under **Settings → System → Storage → Add network storage** with usage **Media**. It then appears at `/media/<name>`. Leave `smb_share` empty and set `photos_folder` to that path, for example `/media/nas-photos/portfolio`.

### Option 3: Home Assistant's own disk

Leave `smb_share` empty and copy photos into the `media` Samba share under `folio/` (that's `/media/folio`, the default). Anything under `/share` works too.

## Options

| Option | Default | Meaning |
|---|---|---|
| `photos_folder` | `/media/folio` | Photos folder when no SMB share is set. |
| `admin_password` | empty | If set, always used for `/admin` (can't be changed in the web UI). |
| `scan_interval` | `60` | Seconds between checks for new, moved or deleted photos. |
| `smb_*` | empty | See Option 1 above. |

## Why the add-on asks for extra permissions

Mounting an SMB share from inside an add-on needs the `SYS_ADMIN` and `DAC_READ_SEARCH` capabilities, with AppArmor turned off (the default profile blocks mounting). That's why Home Assistant shows a lower security rating. The add-on has no access to the Home Assistant API, the Docker API or the host network. If you'd rather not grant these permissions, use Option 2 or 3 above; Folio works the same way.

## Photo details in the info panel

The ⓘ button on an open photo (or the `i` key) shows and hides its details. Besides your title, caption, credits and tags, that includes what the camera saved in the file:

- **Camera and lens**, or “Scanned with …” for film scans that name the scanner
- **Exposure:** focal length, aperture, shutter speed, ISO, and exposure compensation if any was set
- **Original file:** dimensions, megapixels, size and type of the file in your photos folder. Visitors look at a smaller copy, and downloads can differ a little in size.

Anything a file doesn't have is left out, so an edited copy exported without camera data shows only the *Original file* line. Details appear for a photo exactly where the photo itself can be opened: private, hidden and 18+ photos keep theirs back until then.

Folio reads only the fields listed here. Location, serial numbers, and owner and artist names are never stored or shown. After updating from a version before 1.4.0, details for photos already in your library appear within a few minutes; a large library on a slow share takes longer.

## Private photos and a password for the site

Under **Settings → Private viewing**, set a visitor password. Then:

- **Private photos:** tick *Private* on a photo (or select several and choose *Make private*). Private photos are left out of the feed, the filters and link previews. Visitors see a small “🔒 Private photos” link; after entering the password they see those photos too, marked with 🔒, for 30 days on that device. Without a visitor password, private photos aren't shown to anyone but you.
- **Lock the whole site:** tick *Lock the whole site* and save. Every page then asks for the password first, and search engines are told to stay away.

Changing the password signs every visitor out. Share links for models keep working without the visitor password. While logged in as admin you always see everything.

## 18+ photos in the feed

Until a visitor confirms they're 18+, the blurred 18+ photos are shown after all the others, so the gallery doesn't open on a wall of blurs. Once they confirm, the feed goes back to newest-first. Pinned photos always stay at the top.

## Maintenance page

Under **Settings → Maintenance** you can switch the “back soon” page on yourself (for example while reorganising), and change its message. While logged in as admin you still see the normal site. Use *Preview* to see what visitors see.

## Public access

Point a Nginx Proxy Manager proxy host at this machine, port `8080`, with SSL. Add `client_max_body_size 100M;` under *Advanced* for large uploads.

## Backups

Captions, models, tags, shares and settings are stored in the add-on's own data, which is included in Home Assistant backups. Your photos stay on the share or in `/media`. Back those up separately.
