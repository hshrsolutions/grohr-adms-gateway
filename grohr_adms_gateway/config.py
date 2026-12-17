"""Configuration: one JSON file (config.json) + secrets in environment variables or in a `secrets.env` file next
to it (KEY=VALUE lines, file readable by the service account only). Environment variables win over the file.
Relative paths in config.json are resolved against the folder config.json is in, so a data folder can be moved."""

import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

SERIAL_RE = re.compile(r"^[A-Za-z0-9_-]{4,40}$")
SINKS = ("hrms", "hub", "display")
PRIVATE_CIDRS = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "::1/128",
                 "fc00::/7", "fe80::/10"]


@dataclass
class Device:
    serial: str
    name: str = ""
    tz: str | None = None
    enabled: bool = True


@dataclass
class KioskProxy:
    """Plain-HTTP front for old kiosk screens (Windows CE thin clients: TLS 1.0, no SNI) on the customer LAN.
    Forwards only the Smart Access Display lite paths to `upstream` over modern HTTPS."""
    enabled: bool = False
    upstream: str = ""                       # e.g. https://app.grosuite.in ; empty = frappe_base_url
    allow_cidrs: list[str] = field(default_factory=lambda: list(PRIVATE_CIDRS))
    timeout_s: float = 20.0


@dataclass
class Config:
    db_path: str = "gateway.db"
    capture_path: str | None = "capture.jsonl"   # first-contact traffic log (ATTLOG bodies only); None = off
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
    tls_verify: bool = True                      # never switch off in production
    devices: list[Device] = field(default_factory=list)
    # 0.2.0 — portable / on-site edition
    listen_host: str = "0.0.0.0"
    listen_port: int = 8090
    log_path: str | None = "gateway.log"         # rotating, 5 × 5 MB; None = stderr only
    log_level: str = "INFO"
    retention_days: int = 30                     # delivered/duplicate/skipped rows are purged after this
    dead_retention_days: int = 90                # dead/suspect rows are kept longer for investigation
    secrets_file: str | None = "secrets.env"
    kiosk_proxy: KioskProxy = field(default_factory=KioskProxy)
    # filled by load(), not read from JSON
    config_path: str = ""
    file_secrets: dict = field(default_factory=dict, repr=False)

    def device(self, serial: str) -> Device | None:
        for d in self.devices:
            if d.serial == serial:
                return d
        return None

    def secret(self, name: str) -> str:
        return os.environ.get(name) or self.file_secrets.get(name, "")

    @property
    def frappe_key(self) -> str:
        return self.secret(self.frappe_key_env)

    @property
    def frappe_secret(self) -> str:
        return self.secret(self.frappe_secret_env)

    @property
    def admin_token(self) -> str:
        return self.secret(self.admin_token_env)

    @property
    def kiosk_upstream(self) -> str:
        return (self.kiosk_proxy.upstream or self.frappe_base_url).rstrip("/")

    def validate(self) -> list[str]:
        """Problems that must be fixed before the gateway may run. Empty list = fine."""
        from zoneinfo import ZoneInfo

        errs = []
        for tzname in {self.site_tz, self.default_device_tz, *(d.tz for d in self.devices if d.tz)}:
            try:
                ZoneInfo(tzname)
            except Exception:  # noqa: BLE001
                errs.append(f"unknown time zone {tzname!r}")
        if self.sink not in SINKS:
            errs.append(f"sink must be one of {', '.join(SINKS)}")
        if self.sink == "hub" and self.forward_enabled and not self.hub_connector:
            errs.append("sink 'hub' needs hub_connector (the Biometric Hub connector name)")
        if self.forward_enabled:
            u = urlparse(self.frappe_base_url)
            if u.scheme not in ("http", "https") or not u.netloc:
                errs.append("frappe_base_url must be http(s)://host")
            elif u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost", "::1"):
                errs.append("frappe_base_url must use https:// unless it is this machine (API keys would travel in clear)")
            if not self.frappe_key or not self.frappe_secret:
                errs.append(f"API key/secret missing: set {self.frappe_key_env} and {self.frappe_secret_env} "
                            f"in {self.secrets_file or 'the environment'}")
        if not (1 <= int(self.listen_port) <= 65535):
            errs.append("listen_port must be 1-65535")
        seen = set()
        for d in self.devices:
            if not SERIAL_RE.match(d.serial or ""):
                errs.append(f"bad device serial {d.serial!r}")
            if d.serial in seen:
                errs.append(f"device {d.serial} listed twice")
            seen.add(d.serial)
        if self.kiosk_proxy.enabled:
            u = urlparse(self.kiosk_upstream)
            if u.scheme != "https" or not u.netloc:
                errs.append("kiosk_proxy.upstream (or frappe_base_url) must be https://host")
            for c in self.kiosk_proxy.allow_cidrs:
                try:
                    ipaddress.ip_network(c, strict=False)
                except ValueError:
                    errs.append(f"kiosk_proxy.allow_cidrs: bad network {c!r}")
        if self.min_punch_time:
            from .parser import parse_time

            if not parse_time(self.min_punch_time):
                errs.append("min_punch_time must be 'YYYY-MM-DD HH:MM:SS'")
        if self.retention_days < 1 or self.dead_retention_days < 1:
            errs.append("retention_days / dead_retention_days must be at least 1")
        return errs


def read_secrets_file(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _resolve(base: Path, value: str | None) -> str | None:
    if not value:
        return value
    p = Path(value)
    return str(p if p.is_absolute() else (base / p))


def load(path: str | os.PathLike | None = None) -> Config:
    if path is None:
        from .paths import default_config_path

        path = default_config_path()
    path = Path(path).resolve()
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    devices = [Device(**d) for d in raw.pop("devices", [])]
    kp = KioskProxy(**raw.pop("kiosk_proxy", {}) or {})
    raw.pop("config_path", None)
    raw.pop("file_secrets", None)
    unknown = set(raw) - set(Config.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
    cfg = Config(**raw)
    cfg.devices, cfg.kiosk_proxy, cfg.config_path = devices, kp, str(path)
    base = path.parent
    for attr in ("db_path", "capture_path", "template_probe_path", "log_path", "secrets_file"):
        setattr(cfg, attr, _resolve(base, getattr(cfg, attr)))
    if cfg.secrets_file:
        cfg.file_secrets = read_secrets_file(Path(cfg.secrets_file))
    return cfg
