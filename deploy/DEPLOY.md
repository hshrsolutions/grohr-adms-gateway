# Deploying the receiver (NOT yet done anywhere)

Target: `app.grosuite.in` (bench `app-bench`, Frappe v16). Treated as production until the user says otherwise:
**every step below needs the user's explicit go-ahead naming the site and the action.**

## A. On the HR site (app.grosuite.in) — 3 small changes, nothing installed in the app
1. Create a dedicated API user `adms.gateway@…` with ONE role that has Create on `Employee Checkin` and Read on
   `Employee` (no Desk access, no System Manager). Generate its API key/secret.
2. Employees must have **Attendance Device ID** (`attendance_device_id`) = the PIN enrolled on the MB360.
   Employees without it are held as `unmapped` and retried every 30 min for 14 days.
3. HR Settings → shift/auto-attendance rules decide IN/OUT (`trust_device_status` is off by default because
   most MB360s send status 0 for every punch).

## B. The receiver (own process, own user, own port 8090; no change to any bench)
```
cd /home/frappe/tools/grohr-adms-gateway && .venv/bin/pip install -e .
cp config.example.json /home/frappe/grohr-adms-data/config.json   # set serial(s); keep forward_enabled=false first
FRAPPE_API_KEY=… FRAPPE_API_SECRET=… GATEWAY_ADMIN_TOKEN=… GROHR_ADMS_CONFIG=… \
  .venv/bin/uvicorn grohr_adms_gateway.app:create_app --factory --host 127.0.0.1 --port 8090 --workers 1
```
Keep `--workers 1` (single SQLite spool + single forwarder thread). Run it under supervisor/systemd (units are an
additive new file; do not touch existing bench groups).

## C. Reach it from the device — additive nginx file only (never `bench setup nginx`)
`/etc/nginx/conf.d/grohr-adms.conf`: a `server` for a dedicated hostname (e.g. `adms.grosuite.in`) proxying
`/iclock/` to 127.0.0.1:8090, with `allow <office public IP>; deny all;`. `nginx -t` first; reload needs approval.
MB360: Menu → Comm → Cloud Server Setting → server address, port 80/443, proxy off.

## D. First contact = capture run
Start with `forward_enabled=false`, ONE device, `capture_path` on. Look at `/status` and `capture.jsonl`: confirm the
real handshake behaviour, ATTLOG format and how many old records the device re-sends. Only then set `min_punch_time`
correctly, turn on forwarding, and test with 1–2 employees.

---
## DONE 2026-12-03 (user: "go ahead with IP only on port 8090 allow all ip")
- Backup: `/home/frappe/backups/site-archives/app-grosuite-pre-adms-20261203/` (read-only `site_dump.sh`; keep).
- app.grosuite.in: role `ADMS Gateway` (Custom DocPerm Employee Checkin read+create only) + API user
  `adms.gateway@grosuite.in`. Keys in `/home/frappe/grohr-adms-data/receiver.env` (0600). Verified: unknown PIN -> "No Employee found";
  Employee / Leave Application / Salary Slip -> 403.
- Receiver: supervisor group `grohr-adms` (`/etc/supervisor/conf.d/grohr-adms.conf`), binds **0.0.0.0:8090 directly** (no nginx
  change, no reload, no other group touched), data in `/home/frappe/grohr-adms-data/` (config.json, gateway.db, capture.jsonl, logs).
- **Allow-all IP**: any host can reach :8090; only registered serials are accepted, others get 403 and are listed in `/status`.
- Forwarding is **OFF** (`forward_enabled:false`, `devices:[]`) until the first-contact capture is reviewed.
- Device setting: server `147.79.71.231`, port `8090`, domain name OFF, proxy OFF. HTTP only (no TLS).
- Status: `curl -H 'x-admin-token: <GATEWAY_ADMIN_TOKEN in receiver.env>' http://127.0.0.1:8090/status`
- Undo: `supervisorctl stop grohr-adms: && supervisorctl remove grohr-adms && rm /etc/supervisor/conf.d/grohr-adms.conf`;
  disable user `adms.gateway@grosuite.in` on the site.
