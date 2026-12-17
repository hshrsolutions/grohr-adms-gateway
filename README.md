# grohr-adms-gateway

Standalone, multi-tenant gateway between biometric devices (ZKTeco/eSSL ADMS first; Hikvision ISAPI next)
and any attendance system. It terminates device protocols, keeps a tenant-isolated event ledger, evaluates area
policy, sends commands to devices, protects device capacity, and delivers canonical events to sinks
(GroHR Biometric Hub, webhook, NATS, S3).

**The gateway translates; the consumer decides attendance.** No shift, IN/OUT or payroll logic lives here.

Status: **v0.1.0 — simple MB360 receiver (Python/FastAPI). Built and tested locally (14 tests + live simulator run); NOT deployed anywhere.**
Target: `app.grosuite.in`. Deploy needs explicit approval — see `deploy/DEPLOY.md`.

v0.1 scope: `/iclock/*` receiver for eSSL MB360 / ZKTeco ADMS → durable SQLite spool (ack only after commit) →
HRMS's own `add_log_based_on_employee_field` (nothing installed in the HR site). Registered serials only, history guard
(`min_punch_time`), first-contact capture log (ATTLOG only, never users/templates), `/status`.
The multi-tenant / areas / commands / purge design in the PRD is the **future plan**; v0.1 is its first slice.

Run tests: `.venv/bin/python -m pytest`  ·  Simulate a device: `tools/simulate_device.py`

- Plan: `/home/frappe/demo-bench/adms-gateway-prd.md`
- `docs/PROTOCOL-NOTES.md` — protocol facts with source and verified status
- `docs/API.md` — canonical event, Hub mapping, REST outline
- `docs/DECISIONS.md` — decisions and open questions
- `migrations/0001_init.sql` — PostgreSQL schema for the **future** multi-tenant design (not used by v0.1)
- `deploy/DEPLOY.md` — deployment steps (none executed)

Licence: MIT (see `LICENSE`). Do not copy code from the GPL-3.0 `grohr-biometric-agent`.
Rules: demo only; never production; public documentation only for protocol research.
