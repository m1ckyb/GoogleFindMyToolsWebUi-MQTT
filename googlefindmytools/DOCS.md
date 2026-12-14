# Google Find My Tools WebUI+MQTT

Run [GoogleFindMyToolsWebUi+MQTT](https://github.com/m1ckyb/GoogleFindMyToolsWebUi-MQTT)
as a Home Assistant add-on. The app is published as a multi-architecture
Docker image (`ghcr.io/m1ckyb/googlefindmytools`), and this add-on runs that
image with Home Assistant ingress.

## Installation

Home Assistant 2026.2 and newer call add-ons **apps**; older releases say
**add-ons**. The steps below use the current menus.

1. **Settings → Apps → Install app**, then **⋮ → Repositories**.
2. Add `https://github.com/m1ckyb/GoogleFindMyToolsWebUi-MQTT`.
3. Install **Google Find My Tools WebUI+MQTT**, then start it.
4. Open it from the sidebar (**Find My Tools**) or the **Open Web UI** button.
5. On the **Config** page, sign in with Google. The first sign-in installs a
   temporary Chrome + virtual display, which takes roughly 30-90 seconds.

There is no separate port or login page: Home Assistant ingress provides the
web UI inside the Home Assistant frontend.

## Options

| Option | Default | Description |
| --- | --- | --- |
| `mqtt_enabled` | `true` | Publish devices and discovery messages to Home Assistant's MQTT broker. |
| `mqtt_topic_prefix` | `googlefindmy` | Prefix for all MQTT topics and discovery messages. |

The add-on uses `services: [mqtt:want]`: when Home Assistant has the Mosquitto
add-on (or another MQTT broker) configured in the MQTT integration, the
Supervisor supplies the broker address, port, and credentials automatically.
`mqtt_enabled: false` opts out even when those are available.

Changes to the options require an add-on restart.

## What it does

- **Trackers**: locates each tracker on demand (and on a schedule you set),
  publishes it to MQTT with Home Assistant discovery (device tracker, battery,
  accuracy, last-seen, locate/ring buttons), and keeps the entities updated.
- **Phones/tablets**: ring-only. Google's Find My Device service exposes a
  ring action for phones but not their location to this app.
- **Per-device polling**: enable MQTT polling and set an interval on each
  device card on the Devices page.
- **Renames**: set a local alias on the Forwarding Settings page; Home
  Assistant shows the alias while MQTT topics stay stable.
- **Backup & restore**: on the Forwarding Settings page, download a zip of all
  app data (credentials, device configs, locations, tracker keys, settings,
  logs, TLS key) or restore one. The archive contains credentials - store it
  securely.

## Home Assistant entities

Once MQTT is enabled and a device is published, entities appear automatically
through MQTT Discovery. The add-on also publishes a parent “GFMT WebUI” device
with a connectivity sensor and a Google-account status sensor (signed-in state,
email, queue depth, and credential/end-to-end-encryption hints).

If you delete a device in Home Assistant, the next locate/poll republishes its
discovery message and recreates it.

## Data and backups

All app data lives in the add-on's `/data` directory, which Home Assistant
includes in its own add-on backups (`backup: cold`). The in-app backup adds a
portable zip you can restore on another install.

### Credentials and `SECRETS_ENCRYPTION_KEY`

If the app is run with `SECRETS_ENCRYPTION_KEY` set, `auth.yaml` is encrypted
with that key. Restoring a backup into an instance using a different key means
the Google credentials can't be decrypted - sign in again on the Config page.
The standalone Docker setup documents this variable; the add-on doesn't set it
by default.

## Troubleshooting

### The add-on won't start
Check the add-on log. The image is pulled from GHCR; if the package is private,
make it public or the Supervisor can't pull it.

### The web UI loads but links 404, or the sidebar panel is blank
This add-on requires Home Assistant 2026.12 or newer. Check **Settings → About**
and update Home Assistant. The add-on rewrites links for the ingress prefix
using the `X-Forwarded-Prefix` header; the older `X-Ingress-Path` header is
still understood as a fallback, but 2026.12+ is what the add-on declares as
its minimum.

### Devices don't appear in Home Assistant
- Check the MQTT integration is configured and the Mosquitto broker app is running.
- Open the add-on options and confirm `mqtt_enabled` is on.
- Check the add-on log for MQTT connection errors.
- Enable MQTT polling for the device on the Devices page.

### Phone ringing fails
The phone must be signed into the same Google account and have Find My Device
enabled. Check the add-on log for FMD API errors.

## Support

- [GitHub issues](https://github.com/m1ckyb/GoogleFindMyToolsWebUi-MQTT/issues)
- [Full README](https://github.com/m1ckyb/GoogleFindMyToolsWebUi-MQTT#readme)
- Upstream project: [GoogleFindMyTools](https://github.com/leonboe1/GoogleFindMyTools)
