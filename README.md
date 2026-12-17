# grohr-adms-gateway

Portable receiver for ZKTeco / eSSL biometric devices (ADMS push, e.g. eSSL MB360) that forwards punches to
GroSuite (Biometric Hub, HRMS or Smart Access Display) — in the cloud next to the site, or **on site** on a small
Windows / Linux / macOS / Raspberry Pi / Docker box.

**The gateway translates; the consumer decides attendance.** No shift, IN/OUT or payroll logic lives here.

- Durable SQLite spool: a punch is acknowledged to the device only after it is on disk; delivery retries through
  outages, pauses on a rejected API key (no lock-out), survives crashes and restarts. Finished rows purged hourly.
- Registered serials only; history guard (`min_punch_time`); future-dated punches held; device clock watch.
- **Kiosk proxy** (optional): old kiosk screens on the LAN (Windows Embedded CE 6.0 thin clients, TLS 1.0 / no SNI)
  open `http://<gateway>:8090/` and reach the Smart Access Display lite kiosk over modern HTTPS. Only those paths
  pass; LAN clients only; an "offline" page recovers by itself.
- One program, every OS: `init` · `run` · `doctor` · `status` · `service install|uninstall|start|stop|restart|status`
  (Windows service with a virtual account + LAN-only firewall rule, hardened systemd unit, launchd daemon).

Status: **0.2.0** — see `CHANGELOG.md`. Install: **`docs/INSTALL.md`** · Run it: **`docs/OPERATIONS.md`**.

## Develop
```bash
python3 -m venv .venv && .venv/bin/pip install -c packaging/constraints.txt -e ".[dev,build]"
.venv/bin/python -m pytest -q                       # unit + integration tests
cd packaging && ../.venv/bin/pyinstaller --noconfirm --clean --distpath ../dist --workpath ../build grohr-adms-gateway.spec
cd .. && python3 packaging/smoke.py dist/grohr-adms-gateway/grohr-adms-gateway     # release gate (foreground)
python3 packaging/package.py linux-x64               # archive + .sha256
```
Release builds for all platforms come from `.github/workflows/build.yml` (each build smoke-tested on its own OS,
including installing the real OS service). Tag `v<version>` → draft GitHub Release + GHCR image.

- `docs/PROTOCOL-NOTES.md` — protocol facts with source and verified status
- `docs/API.md` — canonical event, Hub mapping, REST outline
- `docs/DECISIONS.md` — decisions and open questions
- `deploy/DEPLOY.md` — the cloud receiver on the GroSuite server
- Plan for the future multi-tenant gateway: `/home/frappe/demo-bench/adms-gateway-prd.md`
  (`migrations/0001_init.sql` belongs to that plan, not used yet)

Licence: MIT (see `LICENSE`). Do not copy code from the GPL-3.0 `grohr-biometric-agent`.
