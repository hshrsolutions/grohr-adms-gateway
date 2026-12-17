"""Delivery of spooled punches to Frappe/HRMS using HRMS's own whitelisted method
`hrms.hr.doctype.employee_checkin.employee_checkin.add_log_based_on_employee_field`.
Nothing is installed inside the HR site. The API user needs only permission to create Employee Checkin."""

import logging
import threading
import time
from typing import Protocol

import httpx

log = logging.getLogger("grohr_adms.forwarder")

METHOD = "/api/method/hrms.hr.doctype.employee_checkin.employee_checkin.add_log_based_on_employee_field"


class Sender(Protocol):
    def send(self, row) -> tuple[str, str]:
        """Return (outcome, message); outcome in delivered|duplicate|unmapped|retry|auth|dead."""


class FrappeSender:
    def __init__(self, base_url: str, key: str, secret: str, transport=None, log_type_for=None, site_header: str = ""):
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=15, transport=transport,
            headers={"Authorization": f"token {key}:{secret}", "Accept": "application/json",
                     **({"Host": site_header} if site_header else {})})
        self.log_type_for = log_type_for or (lambda row: None)

    def send(self, row) -> tuple[str, str]:
        data = {"employee_field_value": row["pin"], "timestamp": row["time_site"], "device_id": row["serial"]}
        lt = self.log_type_for(row)
        if lt:
            data["log_type"] = lt
        try:
            r = self.client.post(METHOD, data=data)
        except httpx.HTTPError as e:
            return "retry", f"network: {e}"
        text = r.text[:500]
        if r.status_code == 200:
            return "delivered", ""
        if r.status_code in (401, 403):
            return "auth", f"{r.status_code}: {text}"
        low = text.lower()
        if "no employee found" in low:
            return "unmapped", "no Employee with this attendance_device_id"
        if "same timestamp" in low or "already has a log" in low or "duplicate" in low:
            return "duplicate", "already in HRMS"
        if r.status_code >= 500 or r.status_code == 429:
            return "retry", f"{r.status_code}: {text}"
        return "dead", f"{r.status_code}: {text}"   # 4xx validation we cannot fix by retrying


class HubSender:
    """Delivery to the GroHR Biometric Hub (`biometric_hub.api.ingest.push`). The hub owns employee mapping,
    time-zone normalisation, IN/OUT policy and Employee Checkin creation; it stages every punch durably, so
    Mapped / Unmapped / Blocked / Duplicate / Ignored / Pending are all 'received' from the gateway's view."""

    METHOD = "/api/method/biometric_hub.api.ingest.push"
    RECEIVED = {"mapped", "unmapped", "blocked", "duplicate", "ignored", "pending"}

    def __init__(self, base_url: str, key: str, secret: str, connector: str, transport=None, site_header: str = ""):
        self.connector = connector
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=20, transport=transport,
            headers={"Authorization": f"token {key}:{secret}", "Accept": "application/json",
                     **({"Host": site_header} if site_header else {})})

    def send(self, row) -> tuple[str, str]:
        import json as _json
        punch = {"device_serial": row["serial"], "device_user_id": row["pin"],
                 "punch_time": row["time_local"],            # device-local; the hub normalises with the device timezone
                 "payload": {"gateway": "grohr-adms-gateway", "raw_status": row["raw_status"], "verify": row["verify"]}}
        try:
            r = self.client.post(self.METHOD, data={"punches": _json.dumps([punch]), "connector": self.connector})
        except httpx.HTTPError as e:
            return "retry", f"network: {e}"
        if r.status_code in (401, 403):
            return "auth", f"{r.status_code}: {r.text[:300]}"
        if r.status_code >= 500 or r.status_code == 429:
            return "retry", f"{r.status_code}: {r.text[:300]}"
        if r.status_code != 200:
            return "dead", f"{r.status_code}: {r.text[:300]}"
        try:
            res = r.json()["message"]["results"][0]
        except (ValueError, KeyError, IndexError, TypeError):
            return "retry", f"unexpected response: {r.text[:300]}"
        status = str(res.get("status", "")).lower()
        if status in self.RECEIVED:
            return "delivered", f"hub: {res.get('status')} {res.get('message') or ''}".strip()
        return "retry", f"hub: {res.get('status')} {res.get('message') or ''}".strip()    # Error


class DisplaySender:
    """Standalone sink: straight to GroSuite Smart Access Display (`grosuite_access_display.api.integration.punch`)
    for sites without the Biometric Hub. Same outcome mapping as HubSender."""

    METHOD = "/api/method/grosuite_access_display.api.integration.punch"

    def __init__(self, base_url: str, key: str, secret: str, transport=None, site_header: str = ""):
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=20, transport=transport,
            headers={"Authorization": f"token {key}:{secret}", "Accept": "application/json",
                     **({"Host": site_header} if site_header else {})})

    def send(self, row) -> tuple[str, str]:
        data = {"device_serial": row["serial"], "device_user_id": row["pin"], "punch_time": row["time_site"],
                "verify": row["verify"] or ""}
        try:
            r = self.client.post(self.METHOD, data=data)
        except httpx.HTTPError as e:
            return "retry", f"network: {e}"
        if r.status_code in (401, 403):
            return "auth", f"{r.status_code}: {r.text[:300]}"
        if r.status_code >= 500 or r.status_code == 429:
            return "retry", f"{r.status_code}: {r.text[:300]}"
        if r.status_code != 200:
            return "dead", f"{r.status_code}: {r.text[:300]}"
        return "delivered", ""


class Forwarder(threading.Thread):
    UNMAPPED_RETRY_S = 1800
    UNMAPPED_GIVE_UP_S = 14 * 86400

    PURGE_EVERY_S = 3600

    def __init__(self, store, sender: Sender, interval: float = 2.0, retention: tuple[int, int] | None = None):
        super().__init__(daemon=True, name="forwarder")
        self.store, self.sender, self.interval = store, sender, interval
        self.retention = retention           # (retention_days, dead_retention_days) or None = keep everything
        self.next_purge = 0.0
        self.delivered_total = 0
        self.stop_event = threading.Event()
        self.wake = threading.Event()        # set by the receiver after a punch is spooled: forward at once
        self.paused_until = 0.0
        self.last_error: str | None = None

    def process_once(self) -> int:
        if time.time() < self.paused_until:
            return 0
        done = 0
        for row in self.store.due():
            outcome, msg = self.sender.send(row)
            if outcome in ("delivered", "duplicate"):
                self.store.mark(row["id"], outcome)
                self.last_error = None
                self.delivered_total += 1
            elif outcome == "unmapped":
                if time.time() - row["received_at"] > self.UNMAPPED_GIVE_UP_S:
                    self.store.mark(row["id"], "dead", "unmapped for 14 days")
                else:
                    self.store.mark(row["id"], "unmapped", msg, self.UNMAPPED_RETRY_S)
            elif outcome == "auth":
                # Never hammer the HR site with bad credentials (lock-out risk). Keep data, pause.
                self.last_error = f"auth failed: {msg}"
                self.paused_until = time.time() + 300
                log.error(self.last_error)
                break
            elif outcome == "dead":
                self.store.mark(row["id"], "dead", msg)
                log.error("punch %s dead: %s", row["id"], msg)
            else:  # retry
                self.last_error = msg
                self.store.mark(row["id"], "pending", msg, min(5 * 2 ** min(row["attempts"], 8), 900))
                break  # site is unwell; stop this round
            done += 1
        return done

    def maybe_purge(self):
        if not self.retention or time.time() < self.next_purge:
            return
        self.next_purge = time.time() + self.PURGE_EVERY_S
        n = self.store.purge(*self.retention)
        if n:
            log.info("spool purge: %d finished rows removed", n)

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.maybe_purge()
                if not self.process_once():
                    # Sleep until a new punch arrives (wake) or the interval passes (retries, backlog).
                    self.wake.wait(self.interval)
                    self.wake.clear()
            except Exception:
                log.exception("forwarder round failed")
                self.stop_event.wait(5)
