# Protocol notes

Every protocol fact, its source and its status. **Learning rule:** public documentation and public
open-source READMEs only. No vendor software is downloaded, run, debugged or decompiled.

Status: **[V]** verified in a public source · **[L]** known from our own `biometric_hub` driver (`api/adms.py`) ·
**[?]** unconfirmed — must be settled against the vendor document or one real device **before** the phase in brackets.

## ZKTeco / eSSL ADMS (PUSH)

| # | Fact | Status | Source |
|---|---|---|---|
| A1 | Device calls `GET/POST /iclock/cdata`, `/iclock/registry`, `GET /iclock/getrequest`, `POST /iclock/devicecmd`; some variants also `querydata`, `rtdata` | V | dewanlab/laravel-zkteco-adms-core `routes/zkteco.php`; athwari/laravel-zkteco-adms-server `routes/adms.php` |
| A2 | `getrequest` is the device polling for queued commands; `devicecmd` is the device confirming execution | V | athwari route-file comments |
| A3 | Everything is keyed by device serial (`SN`) | V | both READMEs |
| A4 | Handshake `GET cdata` returns an options text block (Stamp, OpStamp, ErrorDelay, Delay, TransTimes, TransInterval, TransFlag, Realtime, Encrypt) | L | `api/adms.py` DEVICE_OPTIONS |
| A5 | ATTLOG POST body: tab-separated PIN, timestamp, status, verify mode, workcode | L | `api/adms.py::parse_attlog` |
| A6 | Unregistered serial → non-OK; device keeps and retries its records | L | `api/adms.py::_reject_unregistered` |
| A7 | Meaning of Stamp / OpStamp as resend cursors; how to advance them | ? [2] | ZKTeco "Attendance PUSH Communication Protocol" v3.7 (PDF returned 403 — supply a copy, Q3) |
| A8 | Command wire format `C:<id>:<command>` in the `getrequest` reply and the `devicecmd` body (`ID=…&Return=…`) | ? [4] | same PDF / real F09 |
| A9 | Command names and syntax: user add/update/delete/query, info, check, reboot, clear log, door unlock, time set | ? [4] | same; OSS READMEs list the capabilities only, not the wire text |
| A10 | Behaviour at full capacity (stop vs overwrite) and delete-by-range support | ? [6] | real F09 (Q11) |
| A11 | How a device reports records used / capacity | ? [6] | real F09 / PDF |
| A12 | Timezone handling: device sends naive local time; some firmware sends time in a different format | L / ? | `parse_attlog`; OSS packages mention "multiple timestamp formats" |
| A13 | OSS defaults worth copying: 10 MB body cap, online threshold 120 s, 100 queued commands per device, stale-device eviction, serial validation, command-injection protection | V | athwari README config table |
| A14 | Device-side setup: Menu → Comm → Cloud Server Setting; server address, port; no proxy | V | dewanlab README |
| A15 | Our current hub `getrequest` always answers `OK`: **no command queue exists today** | L | `api/adms.py` |

## BioTime / ZKBio Time / EasyTime Pro

| # | Fact | Status | Source |
|---|---|---|---|
| B1 | An "Area" ties devices and personnel; devices and people in the same area keep data (templates) synchronised | V (weak) | BioTime 8 documentation snippet (search result) |
| B2 | Punch = one record, type check-in 0 / check-out 1, terminal, transaction id; integrations fetch by time window | V | Odoo BioTime integration docs |
| B3 | Token auth `POST /api-token-auth/` → `token`; one token per company | V (vendor-authored forum post) | discuss.frappe.io thread |
| B4 | Out-of-area punch behaviour (accept / reject / "illegal") | ? [5] | EasyTime Pro manual (Q10) |
| B5 | Server-side retention/auto-delete of transactions; device purge behaviour | ? [6] | EasyTime Pro / BioTime manual |

## Hikvision ISAPI (second driver)

| # | Fact | Status | Source |
|---|---|---|---|
| H1 | Pull: `POST /ISAPI/AccessControl/AcsEvent?format=json` with `searchID`, `searchResultPosition`, `maxResults`; page cap often 30/50; loop while `responseStatusStrg == MORE`, stop on an empty page | V (community guide) | github.com/uchkunr/hikvision-best-practices |
| H2 | `serialNo` increases per device event; store last processed and skip ≤ it = idempotent polling | V | same |
| H3 | Push: `PUT /ISAPI/Event/notification/httpHosts` (device POSTs events) or long-lived `alertStream`; live modes drop events while disconnected; catch up by pull | V | same |
| H4 | Digest auth; repeated 401 locks the account (default 5 tries) — never retry 401 in a loop | V | same |
| H5 | Events carry `doorNo`, `employeeNoString` (older: numeric `employeeNo`), `currentVerifyMode`; pass minors vary by firmware | V | same |
| H6 | The guide is community-compiled, not official; verify against target firmware | note | same |

## Not found in readable public sources
Suprema BioStar 2 event push, Matrix COSEC, eSSL-specific ADMS differences (assumed identical iclock — unverified).

## Biometric sync — step 1: template probe (2026-12-15)
MB360 `UEED251900236` reports (options upload): FWVersion 8.0.4.7-20230726, PushVersion 2.0.33S, Platform ZMM220_TFT,
**FPVersion=10**, **FaceVersion=7** (near-infrared face, legacy FACE table — `VisilightFun` / `MultiBioDataSupport` empty),
UserCount 7, FaceCount 5, FPCount 0, UserPicURLFunOn=1.
Consequence: face templates from this device load only on other FaceVersion 7 devices; visible-light models need the
user photo (BIOPHOTO) or a fresh enrolment. Fingerprint v10 templates are broadly shared across ZK/eSSL devices.

`probe.py`: while `template_probe_until` (server time, UTC on this box) is in the future the handshake sends
`TransFlag=TransData AttLog OpLog AttPhoto EnrollUser ChgUser EnrollFP ChgFP FACE UserPic BioPhoto` and every
non-attendance upload is logged to `template_probe_path` (0600) as *shape only*: record type, field names, PIN,
FID/No/Index/Type/MajorVer/MinorVer/Size; template, photo, name, card and password values → `<len N sha256:8>`.
The device picks up the new TransFlag only at its next handshake (reboot it). First window: until 2026-12-17 06:29 UTC.
Config backup before the change: `/home/frappe/grohr-adms-data/config.json.bak-20261215-preprobe`.
