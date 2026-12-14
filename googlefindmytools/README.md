# Google Find My Tools WebUI+MQTT

Self-hosted web UI for Google's Find My Device network, with automatic MQTT
discovery so trackers and phones show up in Home Assistant.

- Tracks your Google Find My Device trackers and publishes their location.
- Rings phones and tablets through Google's Find My Device service (ring only
  - Google doesn't expose their location to this app).
- Exposes everything through Home Assistant ingress: no extra port to expose,
  no separate login page to bookmark.
- Includes one-click backup/restore of all app data (including credentials).

Install this repository in the app store (add-on store on Home Assistant
2026.1 and older), start the app, then open it from the sidebar and sign in
with Google on the **Config** page.

Full setup and troubleshooting: see the **Documentation** tab.
