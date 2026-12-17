# Decisions

Recorded 2026-12-03 when the user replied "yes to all" to the open questions in `adms-gateway-prd.md` §14.
The reply approved proceeding; it did not supply the files/answers Q3, Q4, Q10, Q11 need, so those stay open.
Each default below was chosen by the assistant and can be reversed by the user.

| Q | Decision (default) | Status |
|---|---|---|
| Q1 | Repo `/home/frappe/tools/grohr-adms-gateway`, own git (no remote yet) | assumed |
| Q2 | Support both on-prem per customer and shared multi-tenant; same binary | assumed |
| Q3 | F09 capture + PUSH PDF | **OPEN — blocks Phase 2 protocol details / Phase 4** |
| Q4 | Plan for HTTP-only readers; TLS where firmware allows | OPEN — confirm on device |
| Q5 | Second driver = Hikvision ISAPI | assumed |
| Q6 | Licence MIT (no GPL code from `grohr-biometric-agent` may be copied in) | assumed |
| Q7 | Linux/Docker first; Windows service in Phase 8 | assumed |
| Q8 | Enrol-by-area + flagged verdicts in v1; real-time deny only via an access-controller driver capability later | assumed |
| Q9 | Gateway never stores templates | assumed |
| Q10 | EasyTime Pro manual/screens | **OPEN — blocks Phase 5 naming** |
| Q11 | F09 behaviour at 500,000/500,000, delete-by-range | **OPEN — test on a demo unit, blocks Phase 6** |
| Q12 | PostgreSQL on the gateway host only; **not** installed on the shared app/DB host without asking | assumed |
| Q13 | Sinks first: GroHR Hub + generic webhook; NATS/S3 later | assumed |

Toolchain: Go is **not** installed on this server (disk 86%). Installing a Go toolchain (~250 MB, isolated under
`/home/frappe/runtimes/`) needs the user's go-ahead; Phase 0 is files only until then.

## 2026-12-03 update — scope and language
- **Language: Python/FastAPI** (user: "no need for Go"). Go toolchain not needed; the Go stub was removed.
- **Scope now: a simple receiver for the eSSL MB360 for `app.grosuite.in`.** The PRD (multi-tenant, areas, commands, purge) stays as the future plan.
- v0.1 uses SQLite as a spool (no PostgreSQL), HRMS's stock `add_log_based_on_employee_field` for delivery, one worker.
- `app.grosuite.in` is on `app-bench` (Frappe v16.61: erpnext, hrms, grosuite_branding), not listed in CLAUDE.md → **treated as production**; no change there without an explicit instruction naming the action.

## 2026-12-15 — delay fixes (Smart Access Display investigation)
- **Forward at once**: the receiver sets `Forwarder.wake` after a punch is spooled; the 2 s loop remains only for retries
  and backlog. Measured before: median 1.6 s receive → forwarded.
- **ErrorDelay 30 → 10** in the default handshake: after a failed upload the device retries in 10 s, not 30 s.
- **Clock watch**: arrival time − device stamp on live punches (< 5 min old) per serial, rolling 20; `/status` → `clock`
  (`median_lag_s`, `warn`) and a log warning when the median exceeds `clock_warn_s` (10 s). The MB360 showed a steady
  ~24 s, drifting +0.3 s/day = device clock slow, not network. Fix on the device: NTP / automatic time.
- **sink "display"**: `DisplaySender` posts to `grosuite_access_display.api.integration.punch` for sites without the
  Biometric Hub (standalone Smart Access Display).
- Tests 21/21.
