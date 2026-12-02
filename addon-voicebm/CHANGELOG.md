# Changelog

## 2.1.1

- Recording playback now works in the sidebar. The Play button used to hand the
  browser the WAV server's own `http://127.0.0.1:9090/...` URL, which only ever
  resolved when the browser happened to be on the same machine as VoiceBM —
  through Ingress it is Home Assistant's origin, and the add-on publishes no
  port for that server at all. The dashboard serves the file itself now, on the
  path the page was loaded from.
- New `audio_base_url` option, and port 9090 can be published. Neither is needed
  for the dashboard; they exist for a Home Assistant card that plays the pending
  clip straight from the `audio_url` sensor.

## 2.1.0

First release as a Home Assistant add-on. VoiceBM 2.1.0, packaged.

- All seven VoiceBM roles run in one container under s6-overlay, keeping the
  per-role restart policies and separate log streams that the compose stack has.
- MQTT credentials come from the Home Assistant broker automatically; the
  `mqtt_*` options are only needed to point at an external one.
- The dashboard is served through Ingress — sidebar panel, no extra port, no
  second login.
- The speaker model is downloaded on first start into the add-on's persistent
  storage, so it survives updates and is included in backups.
