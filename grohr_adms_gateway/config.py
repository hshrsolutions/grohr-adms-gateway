"""Configuration: one JSON file, secrets only via environment variables."""

import json
import os
from dataclasses import dataclass, field


@dataclass
class Device:
    serial: str
    name: str = ""
    tz: str | None = None
    enabled: bool = True


@dataclass
class Config:
    db_path: str = "gateway.db"
    capture_path: str | None = "capture.jsonl"   # first-contact traffic log (ATTLOG bodies only)
    site_tz: str = "Asia/Kolkata"                # timezone the Frappe site stores times in
    default_device_tz: str = "Asia/Kolkata"
    # Punches older than this are stored as 'skipped_old', never forwarded. Protects the HR site from a
    # device re-uploading its whole history (up to 500k records) on first contact.
    min_punch_time: str | None = None            # "YYYY-MM-DD HH:MM:SS" in the device's local time
    max_future_minutes: int = 10                 # punches further in the future are held as 'suspect'
    trust_device_status: bool = False            # False: log_type left empty, HRMS shift rules decide IN/OUT
    status_map: dict = field(default_factory=lambda: {"0": "IN", "1": "OUT"})
    max_body_bytes: int = 5 * 1024 * 1024
    # Template probe (probe.py): until this device-local time the device is asked for user/finger/face changes
    # and their *shape* (no template/photo/name values) is logged to template_probe_path (0600). None = off.
    template_probe_until: str | None = None
    template_probe_path: str = "template-probe.jsonl"
    handshake_options: str = (
        "GET OPTION FROM: {serial}\nStamp=9999\nOpStamp=9999\nErrorDelay=10\nDelay=10\n"
        "TransTimes=00:00;14:05\nTransInterval=1\nTransFlag=1111000000\nRealtime=1\nEncrypt=0\n"
    )
    # Clock watch: arrival time minus the device's own punch stamp, on live punches (< 5 min old). A steady
    # value above this means the device clock is wrong (punches stamped early/late), not a slow network.
    clock_warn_s: int = 10
    frappe_base_url: str = ""
    sink: str = "hrms"                           # "hrms" (stock method) | "hub" (biometric_hub push) | "display" (Smart Access Display, standalone)
    hub_connector: str = ""
    frappe_site_header: str = ""                 # Host header when base_url is a local bench port
    frappe_key_env: str = "FRAPPE_API_KEY"
    frappe_secret_env: str = "FRAPPE_API_SECRET"
    admin_token_env: str = "GATEWAY_ADMIN_TOKEN"
    forward_enabled: bool = True
    devices: list[Device] = field(default_factory=list)

    def device(self, serial: str) -> Device | None:
        for d in self.devices:
            if d.serial == serial:
                return d
        return None

    @property
    def frappe_key(self) -> str:
        return os.environ.get(self.frappe_key_env, "")

    @property
    def frappe_secret(self) -> str:
        return os.environ.get(self.frappe_secret_env, "")

    @property
    def admin_token(self) -> str:
        return os.environ.get(self.admin_token_env, "")


def load(path: str | None = None) -> Config:
    path = path or os.environ.get("GROHR_ADMS_CONFIG", "config.json")
    with open(path) as f:
        raw = json.load(f)
    devices = [Device(**d) for d in raw.pop("devices", [])]
    cfg = Config(**raw)
    cfg.devices = devices
    return cfg
