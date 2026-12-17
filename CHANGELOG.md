# Changelog

## 0.2.0 — 2026-12-17 — portable on-site edition
- **Runs on Windows, Linux (x64/ARM64), macOS and Docker** as one frozen program (PyInstaller one-folder build, no
  Python needed on the box). New command line: `init`, `run`, `doctor`, `status`, `service …`, `version`.
- **Services**: Windows service (delayed auto start, restart on failure, virtual account `NT SERVICE\GroHRADMSGateway`,
  firewall rule for the local subnet only); systemd unit (own user, sandboxed, `CAP_NET_BIND_SERVICE` only);
  launchd daemon. `service install` from a newer version upgrades in place.
- **Kiosk proxy** for old kiosk screens (Windows Embedded CE 6.0 / N380): plain HTTP on the LAN → HTTPS to the site,
  only the Smart Access Display lite paths, LAN clients only, `X-AD-Lite-Proxy: 1`, `Secure` stripped from cookies,
  relative redirects, self-recovering offline page.
- **Config**: `secrets.env` next to `config.json` (private file / admin-only ACL; env vars still win), relative paths
  resolve against the config folder, unknown settings refused, full validation at start (time zones, URLs — https
  required off-box — serials, sinks, networks). Per-OS default data folder.
- **Spool**: hourly purge of finished rows (`retention_days` 30, `dead_retention_days` 90; pending/unmapped kept),
  WAL checkpoint on shutdown, graceful stop (forwarder joined).
- **Logging**: rotating log file (5 × 5 MB); device polling not logged.
- `/status`: version, uptime, sink, delivered since start, kiosk proxy counters, registered devices.
- `tzdata` bundled (Windows has no time-zone database); asyncio + h11 everywhere (no uvloop/httptools).
- Release pipeline: tests on 3 OSes; builds for 5 platforms each smoke-tested on its own OS including the real
  OS service; SHA-256 per archive; draft GitHub Release + multi-arch GHCR image on tags. Pinned build dependencies.
- Compatible with 0.1 config files and spools (the cloud receiver can move to 0.2.0 unchanged).

## 0.1.0 — 2026-12-03
- Simple MB360 receiver for app.grosuite.in: `/iclock/*`, durable SQLite spool, HRMS / Biometric Hub / Smart Access
  Display senders, first-contact capture, template probe, clock watch.
