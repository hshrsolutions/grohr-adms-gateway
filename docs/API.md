# API contracts (v1 draft)

## 1. Canonical event (`event_version: 1`, additive-only within a major)

```json
{
  "event_version": 1,
  "event_id": "01J…ULID",
  "tenant": "acme", "site": "chennai", "area": "HO-GATE1",
  "device_serial": "CGQM123456789", "vendor": "zkteco-adms",
  "device_pin": "1042", "person_ref": "HR-EMP-00042",
  "utc_time": "2026-12-03T03:33:11Z",
  "device_time_raw": "2026-12-03 09:03:11", "device_tz": "Asia/Kolkata",
  "direction_hint": "in", "verify_mode": "face", "raw_status": "0",
  "area_verdict": {"result": "allowed", "rule": null},
  "time_suspect": false,
  "received_at": "2026-12-03T03:33:12Z",
  "raw": "1042\t2026-12-03 09:03:11\t0\t1\t0\t0"
}
```
Idempotency key: `sha256(device_serial | device_pin | device_time_raw)`. Sinks must be idempotent on `event_id`.
`area_verdict.result` ∈ `allowed | not_assigned | unknown_person | disabled | cross_area_flag`.

## 2. GroHR Hub sink mapping (→ `biometric_hub.api.ingest.push`)

The hub accepts: `device_serial, device_user_id, punch_time, raw_log_type, latitude, longitude, payload`.

| Canonical | Hub field |
|---|---|
| `device_serial` | `device_serial` |
| `device_pin` | `device_user_id` |
| `device_time_raw` | `punch_time` (hub's `_normalise_time` stays the only converter; tz hint in payload) |
| `raw_status` | `raw_log_type` |
| everything else (tenant, area, verdict, utc_time, event_id, gateway version, raw) | `payload` |

Auth: per-connector token with a least-privilege role limited to `push`, `heartbeat`, `bootstrap`, `profiles`,
`user_push_results`. Hub-side change needed (Phase 1, demo only): per-punch `retryable` flag in the `push`
response; device registry in `bootstrap`.

## 3. Consumer/admin REST (OpenAPI to be generated in Phase 0.5)

All under `/v1`, `Authorization: Bearer <tenant API key>`; tenant comes from the key.

| Method | Path | Purpose |
|---|---|---|
| POST | `/sites`, `/areas`, `/devices` | register structure; a device serial can belong to one tenant only |
| PUT | `/persons/{external_ref}` | upsert person ↔ device pin (+ optional display name) |
| PUT | `/persons/{external_ref}/areas` | replace area grants (drives enrolment) |
| GET/PUT | `/area-rules` | cross-area policy |
| GET | `/events?since=&device=&person=` | ledger read (cursor paged) |
| POST | `/sinks`, POST `/sinks/{id}/test` | delivery targets |
| POST | `/devices/{serial}/commands` | whitelisted commands only; idempotency key header |
| GET | `/devices/{serial}` | health, drift, capacity |
| GET/PUT | `/purge-policy` | capacity housekeeping (default off, dry-run first) |
| GET | `/healthz`, `/readyz`, `/metrics` | operations |

## 4. Device edge (ADMS)
See `PROTOCOL-NOTES.md`. Rules: ack `OK` only after the batch is committed; unknown serial, suspended tenant, or any
storage failure → non-OK so the device keeps its records.
