# Operating the gateway

## Settings (`config.json` in the data folder)
| Setting | Default | Meaning |
|---|---|---|
| `frappe_base_url` | — | GroSuite site, `https://…` (plain `http` only for the same machine) |
| `sink` | `hub` (init) | `hub` Biometric Hub · `hrms` HRMS `add_log_based_on_employee_field` · `display` Smart Access Display |
| `hub_connector` | — | Hub connector name (sink `hub`) |
| `devices` | `[]` | `{"serial", "name", "tz", "enabled"}` — only listed serials are accepted |
| `min_punch_time` | today (init) | older device history is stored as `skipped_old`, never forwarded |
| `max_future_minutes` | 10 | punches further in the future are held as `suspect` (wrong device clock) |
| `listen_host` / `listen_port` | `0.0.0.0` / 8090 | where devices and screens connect |
| `retention_days` / `dead_retention_days` | 30 / 90 | finished rows are purged hourly; pending/unmapped never |
| `log_path`, `log_level` | `gateway.log`, `INFO` | rotating 5 × 5 MB |
| `capture_path` | off (init) | first-contact traffic log (ATTLOG bodies only) for protocol debugging |
| `kiosk_proxy.enabled` / `.upstream` / `.allow_cidrs` | off / site / private nets | kiosk pass-through for old screens |
| `tls_verify` | true | never switch off in production |
Secrets live in `secrets.env` next to it: `FRAPPE_API_KEY`, `FRAPPE_API_SECRET`, `GATEWAY_ADMIN_TOKEN`
(environment variables with the same names win). Unknown settings are refused at start (typo protection).
After editing: `grohr-adms-gateway doctor`, then `grohr-adms-gateway service restart`.

## Health
- `grohr-adms-gateway status` (local) — or `GET /status` with header `x-admin-token`.
  - `punches.pending` growing + `forwarder.last_error` → the site is unreachable or refusing; punches are safe.
  - `forwarder.paused_s` > 0 → the API key was rejected; the gateway waits 5 min between tries (no lock-out).
  - `oldest_undelivered_age_s` > 600 → alert.
  - `clock[serial].warn` → the device clock is off; set NTP on the device.
  - `devices[].last_seen` old → the device stopped calling (network, power, wrong server address).
- `GET /healthz` (no token) — for monitoring tools.

## Punch states in the spool
`pending` → `delivered` / `duplicate`. `unmapped` (HRMS sink: no employee with that device ID) retried every 30 min
for 14 days, then `dead`. `dead` = the site refused it for good (see `last_error`). `skipped_old`, `suspect` are never sent.

## Backup / move to another computer
Stop the service, copy the whole data folder, install on the new machine, put the folder in the same place
(or point `--config` at it), `service install`. The spool keeps undelivered punches across the move.

## Security notes
- Devices speak plain HTTP on the LAN (their firmware); keep the gateway on the internal network, never expose
  port 8090 to the internet. The Windows rule is limited to the local subnet.
- The gateway → site leg is HTTPS with certificate checks.
- `secrets.env` is readable only by the service account and administrators. Rotate the API key in GroSuite
  if the computer is lost; `init --force --api-key … --api-secret …` keeps the rest of the settings.
- The kiosk proxy forwards only the lite kiosk paths (`/kiosk-lite`, `…api.lite.*`, its sounds); everything else is 404.
- No biometric templates, photos or names are stored: only PIN, time, status and verify mode.

## Troubleshooting
| Symptom | Check |
|---|---|
| Device shows no server connection | device server address/port = `doctor` output; firewall rule; same subnet |
| Log: `device not registered` | add the serial (log line) to `devices`, restart |
| `pending` grows | `status` → `last_error`; `doctor` (server reachable? API key works? clock?) |
| Hub shows the punch as Error "Geolocation" | set latitude/longitude on the Biometric Device in the Hub |
| Kiosk screen "Connecting to the server…" | internet down or site down; it retries every 10 s |
| Service won't start | `doctor`; Windows Event Viewer; `journalctl -u grohr-adms-gateway`; macOS `service.err.log` |
