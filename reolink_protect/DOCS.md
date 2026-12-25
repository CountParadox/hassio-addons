# Reolink Doorbell for Protect

This add-on signs in to your UniFi console as a camera, passes the doorbell's video to it and rings Protect when someone presses the button.

> **Experimental.** The bridge's authors tested two Reolink Video Doorbells with Protect 7.1 to 7.3 on a UDM Pro. This add-on has only been tested against stand-ins for both. Keep the Reolink app and chime working the whole time, so nobody misses a visitor if it stops.

## Before you start

**Doorbell** (wired PoE or Wi-Fi, not battery):

- Give it a fixed IP address and update its firmware.
- Turn on **RTSP** in the Reolink app, under *Settings → More Features → Advanced Network Settings → Server Settings*. Leave it on port 554, and leave the Media Port on 9000, because the button press arrives there.
- Use a password of up to 31 letters, digits or `@$*~_-+=!?.,:;'()[]`. Other characters can stop button presses arriving.

**Home Assistant**:

- It must be Home Assistant OS or Supervised, on a 64-bit Intel/AMD or ARM machine with a fixed IP address.
- Its clock must be right. Protect drops video when the clocks differ by more than about a second.

If the machines are on different VLANs, allow Home Assistant to reach the console on TCP 443, 7442 and 7550 and the doorbell on TCP 554 and 9000. Allow the console to reach Home Assistant on UDP 7004.

## Setup

### 1. Install

In Home Assistant, go to **Settings → Apps → App store → ⋮ → Repositories** (called *Add-ons* in older versions), add `https://github.com/CountParadox/hassio-addons`, then install **Reolink Doorbell for Protect**. Don't start it yet. The first install builds it on your machine and can take several minutes.

### 2. Get an adoption token

Tokens last about an hour, so do steps 2 and 3 in one go.

1. In a browser, sign in to your UniFi console at its own IP address, as an admin.
2. In the same browser, open `https://<console IP>/proxy/protect/api/cameras/manage-payload`.
3. Copy the `token` value, without the quote marks.

### 3. Fill in the settings and adopt

1. On the **Configuration** tab, enter the three IP addresses, the token and the doorbell's password. Leave the ring account empty for now.
2. Start the add-on and open the **Log**. It should show the doorbell's two streams and `Adopting with token`.
3. In Protect, adopt the new camera if it's waiting for you.
4. Turn on **Start on boot** for the add-on.

Leave the token in the settings afterwards. The bridge uses it every time it connects.

### 4. Create the ring account

Protect only rings when someone signs in and asks it to, so the add-on needs its own small account.

1. On the console, create a user with **local access only**: a username and password, no UI account and no two-factor sign-in. Don't make it an admin.
2. In that user's Protect permissions, allow viewing **and editing (write access)** for this doorbell only. This is why the doorbell has to be adopted first.
3. Enter the username and password in the add-on's settings and restart it.
4. Within a minute the log says `The ring account works and can see the doorbell in Protect`.

### 5. Test it

1. Press the button. The log shows `Doorbell button press detected`, then `Rang Protect: HTTP 200`, and your phone rings.
2. Answer in Protect and check that you can hear each other.
3. Walk past, and check that a person event appears once you've turned on person detection for the camera in Protect.
4. Restart Home Assistant, then the console, and check that the picture comes back both times.

## Undo it

Remove the doorbell in Protect, uninstall the add-on and delete the ring user. The bridge doesn't change the doorbell's own settings, so the Reolink app carries on as before.

## Settings

| Setting | What it does |
|---|---|
| `protect_host` | IP address of the UniFi console that runs Protect |
| `adoption_token` | From step 2 |
| `home_assistant_ip` | This machine's address, where Protect sends talk audio |
| `doorbell_host`, `doorbell_user`, `doorbell_password` | The doorbell and its login |
| `camera_name` | The name it first has in Protect |
| `protect_ring_user`, `protect_ring_password` | From step 4 |
| `two_way_audio` | Talk from Protect |
| `video` | `copy` passes H.264 through. `reencode` converts H.265 on the processor, which is heavy work. `substream` uses only the small picture. |
| `snapshots` | `stream` takes pictures from the small video stream. `https` or `http` asks the doorbell's web server for sharper ones and needs that port turned on. |
| `identity` | Advanced. `generic`, or `g5_pro` to appear as a G5 Pro. |
| `mac` | Advanced. Fixes the virtual camera's MAC address. |
| `debug` | More detail in the log |
| `extra_args` | Advanced. Extra [bridge flags](https://github.com/woutersteegers/reolink-unifi-protect/blob/main/docs/FLAGS.md), one per line, such as `--reolink-reboot`. |

Protect remembers the picture size and camera model from adoption. After changing `video` or `identity`, remove the doorbell in Protect, get a new token and adopt it again. A re-adopted doorbell counts as a new camera, so give the ring account access again too.

The MAC address, certificate and firmware state are kept across restarts and updates and are in Home Assistant's backups. Uninstalling deletes them. To keep the same camera after a reinstall, copy the MAC from the log into `mac` first.

## When something's wrong

| Log or symptom | What to do |
|---|---|
| `Can't reach the doorbell ... on port 554` | Turn on RTSP, and check the address. |
| `Can't reach the doorbell on port 9000` | Set the Media Port back to 9000 in the Reolink app. |
| `The doorbell refused the username or password` | Fix the login. The add-on stops here on purpose, because Reolink can lock the account after repeated failures. |
| `Protect refused the adoption token` | It has expired or been used. Get a new one. |
| `clock is about ... s ahead/behind` | Fix the time on Home Assistant or the console. |
| Rings in the log but not on your phone | Check notifications for this doorbell in the Protect app. |
| `Rang Protect: HTTP 403` | The ring account needs write access to this doorbell. |
| Talk doesn't work | Check `home_assistant_ip`, and that the add-on's network port is still 7004. |

## Good to know

- **Protect updates:** they can break the bridge. Hold them back until you've read that the project works with the new version.
- **Graphics card:** none needed, because the doorbell sends H.264. H.265 "enhanced encoding" isn't supported here.
- **Detection boxes:** events show a box in the middle of the picture, not around the person. The bridge's optional tool for real boxes is left out, because it brings in about 130 more packages, some with known security problems.
- **Security:** the connections to the console and doorbell are encrypted where the bridge supports it, but their self-signed certificates aren't checked. Anything on your network can send sound to UDP 7004 while talk is on. The doorbell's password is visible to an administrator of the Home Assistant machine, in its process list, settings and backups.

## Licences and credits

- [reolink-unifi-protect](https://github.com/woutersteegers/reolink-unifi-protect), MIT, © Keshav Varma, Wouter Steegers and andy83-projects. Built on [unifi-cam-proxy](https://github.com/keshavdv/unifi-cam-proxy).
- [flvlib3](https://github.com/zkonge/flvlib3), MIT, © Jan Urbanski and zkonge.

Both are copied into `vendor/` with their licence files, at the versions listed in `vendor/VERSIONS.md`.
