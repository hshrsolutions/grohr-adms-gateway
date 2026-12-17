"""MB360 / ZKTeco-ADMS receiver. Run: uvicorn grohr_adms_gateway.app:create_app --factory --port 8090

Rules (inherited from the PRD): acknowledge the device only after the punch is committed to the spool;
unregistered serial, oversize body or any storage failure -> non-OK so the device keeps its records.
No attendance logic here: HRMS decides IN/OUT and attendance."""

import hmac
import json
import logging
import statistics
import time
from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from . import __version__
from . import config as cfgmod
from . import probe
from .forwarder import DisplaySender, Forwarder, FrappeSender, HubSender
from .parser import parse_attlog, parse_time
from .store import Store

log = logging.getLogger("grohr_adms")
SERIAL_OK = __import__("re").compile(r"^[A-Za-z0-9_-]{4,40}$")


def create_app(config: cfgmod.Config | None = None, sender=None, start_forwarder: bool = True,
               kiosk_transport=None) -> FastAPI:
    cfg = config or cfgmod.load()
    store = Store(cfg.db_path)
    app = FastAPI(title="grohr-adms-gateway", docs_url=None, redoc_url=None)
    app.state.store, app.state.cfg = store, cfg

    if sender is None and cfg.forward_enabled and cfg.frappe_base_url and cfg.sink == "hub":
        sender = HubSender(cfg.frappe_base_url, cfg.frappe_key, cfg.frappe_secret, cfg.hub_connector,
                           site_header=cfg.frappe_site_header)
    elif sender is None and cfg.forward_enabled and cfg.frappe_base_url and cfg.sink == "display":
        sender = DisplaySender(cfg.frappe_base_url, cfg.frappe_key, cfg.frappe_secret, site_header=cfg.frappe_site_header)
    elif sender is None and cfg.forward_enabled and cfg.frappe_base_url:
        sender = FrappeSender(cfg.frappe_base_url, cfg.frappe_key, cfg.frappe_secret, site_header=cfg.frappe_site_header,
                              log_type_for=lambda r: cfg.status_map.get(r["raw_status"]) if cfg.trust_device_status else None)
    fwd = Forwarder(store, sender, retention=(cfg.retention_days, cfg.dead_retention_days)) if sender else None
    started_at = time.time()
    kiosk = None
    if cfg.kiosk_proxy.enabled:
        from .kiosk_proxy import KioskProxy

        kiosk = KioskProxy(cfg, transport=kiosk_transport)
    app.state.kiosk = kiosk
    app.state.forwarder = fwd
    if fwd and start_forwarder:
        @app.on_event("startup")
        def _start():
            fwd.start()

        @app.on_event("shutdown")
        def _stop():
            fwd.stop_event.set()
            fwd.join(timeout=10)

    @app.on_event("shutdown")
    async def _close():
        if kiosk:
            await kiosk.aclose()
        try:
            store.close()
        except Exception:  # noqa: BLE001
            log.warning("spool close failed", exc_info=True)

    lags: dict[str, deque] = {}          # serial -> recent (arrival - device stamp) seconds, live punches only
    app.state.lags = lags

    def watch_clock(serial: str, lag_s: float):
        if abs(lag_s) > 300:                 # backlog after an outage, not a clock signal
            return
        q = lags.setdefault(serial, deque(maxlen=20))
        q.append(round(lag_s, 1))
        if len(q) >= 3 and abs(statistics.median(q)) > cfg.clock_warn_s and len(q) % 5 == 3:
            log.warning("%s: device clock looks %.0f s %s (median of %d live punches); enable NTP on the device",
                        serial, abs(statistics.median(q)), "slow" if statistics.median(q) > 0 else "fast", len(q))

    def clock_report():
        out = {}
        for serial, q in lags.items():
            med = statistics.median(q) if q else None
            out[serial] = {"median_lag_s": med, "samples": len(q), "last": list(q)[-5:],
                           "warn": med is not None and len(q) >= 3 and abs(med) > cfg.clock_warn_s}
        return out
    app.state.clock_report = clock_report

    def capture(request: Request, serial: str, table: str | None, body: bytes):
        if not cfg.capture_path:
            return
        entry = {"t": datetime.utcnow().isoformat(), "m": request.method, "path": request.url.path,
                 "q": str(request.query_params), "ip": request.client.host if request.client else None,
                 "len": len(body)}
        # Only ATTLOG bodies are kept (capped). Users/templates/photos (USERINFO, BIODATA, ...) are never written.
        if table in ("ATTLOG", "options", "devicecmd"):   # device info + attendance only
            entry["body"] = body[:4096].decode("utf-8", "replace")
        try:
            with open(cfg.capture_path, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            log.warning("capture write failed")

    def reject(serial: str, why: str):
        return PlainTextResponse(f"ERROR: {why}\n", status_code=403)

    def gate(request: Request, serial: str | None):
        """Returns (device, error_response)."""
        ip = request.client.host if request.client else ""
        if not serial or not SERIAL_OK.match(serial):
            return None, reject(serial or "", "bad serial")
        dev = cfg.device(serial)
        store.touch_device(serial, ip, bool(dev and dev.enabled))
        if not dev or not dev.enabled:
            return None, reject(serial, "device not registered")
        return dev, None

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "version": __version__}

    if kiosk:
        @app.get("/")
        def kiosk_root(request: Request):
            return kiosk.root(request)

        @app.api_route("/kiosk-lite", methods=["GET"])
        @app.api_route("/kiosk-lite/", methods=["GET"])
        @app.api_route("/api/method/{rest:path}", methods=["GET", "POST"])
        @app.api_route("/assets/{rest:path}", methods=["GET"])
        async def kiosk_pass(request: Request, rest: str = ""):
            return await kiosk.handle(request, request.url.path)

    @app.get("/iclock/cdata")
    def cdata_get(request: Request, SN: str | None = None):
        dev, err = gate(request, SN)
        if err:
            return err
        capture(request, SN, None, b"")
        opts = cfg.handshake_options.format(serial=SN)
        return PlainTextResponse(probe.handshake(opts) if probe.active(cfg) else opts)

    @app.post("/iclock/cdata")
    async def cdata_post(request: Request, SN: str | None = None, table: str | None = None):
        dev, err = gate(request, SN)
        if err:
            return err
        body = await request.body()
        if len(body) > cfg.max_body_bytes:
            return PlainTextResponse("ERROR: too large\n", status_code=413)
        capture(request, SN, table, body)
        if table not in ("ATTLOG", "options") and probe.active(cfg):
            try:
                probe.record(cfg, SN, table, body, str(request.query_params))
            except OSError:
                log.warning("template probe write failed")
        if table != "ATTLOG":
            return PlainTextResponse("OK\n")       # acknowledge; never store users/templates/photos
        punches, bad = parse_attlog(SN, body.decode("utf-8", "replace"))
        dev_tz = ZoneInfo(dev.tz or cfg.default_device_tz)
        site_tz = ZoneInfo(cfg.site_tz)
        min_t = parse_time(cfg.min_punch_time) if cfg.min_punch_time else None
        now_local = datetime.now(dev_tz).replace(tzinfo=None)
        rows = []
        for p in punches:
            status = "pending"
            if min_t and p.time < min_t:
                status = "skipped_old"
            elif p.time > now_local + timedelta(minutes=cfg.max_future_minutes):
                status = "suspect"
            site_time = p.time.replace(tzinfo=dev_tz).astimezone(site_tz).strftime("%Y-%m-%d %H:%M:%S")
            rows.append({"key": p.key, "serial": SN, "pin": p.pin, "time_local": p.time_raw, "time_site": site_time,
                         "raw_status": p.status, "verify": p.verify, "status": status})
        try:
            inserted, dups = store.add_punches(rows)
        except Exception:
            log.exception("spool write failed")
            return PlainTextResponse("ERROR: storage\n", status_code=503)   # device keeps its records
        store.touch_device(SN, request.client.host if request.client else "", True, inserted)
        if inserted and fwd:
            fwd.wake.set()                   # forward now instead of on the next loop tick
        for p in punches:
            watch_clock(SN, (now_local - p.time).total_seconds())
        if bad:
            log.warning("%s: %d unparseable ATTLOG lines (first: %r)", SN, len(bad), bad[0])
        return PlainTextResponse(f"OK: {len(punches)}\n")

    @app.get("/iclock/getrequest")
    def getrequest(request: Request, SN: str | None = None):
        dev, err = gate(request, SN)
        return err or PlainTextResponse("OK\n")      # no command queue in v0.1

    @app.post("/iclock/devicecmd")
    async def devicecmd(request: Request, SN: str | None = None):
        dev, err = gate(request, SN)
        if err:
            return err
        body = await request.body()
        capture(request, SN, "devicecmd", body)
        if probe.active(cfg):
            try:
                probe.record(cfg, SN, "devicecmd", body, str(request.query_params))
            except OSError:
                log.warning("template probe write failed")
        return PlainTextResponse("OK\n")

    @app.api_route("/iclock/registry", methods=["GET", "POST"])
    async def registry(request: Request, SN: str | None = None):
        dev, err = gate(request, SN)
        return err or PlainTextResponse("OK\n")

    @app.get("/status")
    def status(request: Request):
        token = cfg.admin_token
        given = request.headers.get("x-admin-token", "")
        if not token or not hmac.compare_digest(token, given):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        out = store.stats()
        out["forwarder"] = {"enabled": fwd is not None, "last_error": fwd.last_error if fwd else None,
                            "paused_s": max(0, (fwd.paused_until - time.time())) if fwd else 0}
        out["clock"] = clock_report()
        out["forwarder"]["delivered_since_start"] = fwd.delivered_total if fwd else 0
        out["forwarder"]["sink"] = cfg.sink if fwd else None
        out["version"] = __version__
        out["uptime_s"] = int(time.time() - started_at)
        out["kiosk_proxy"] = ({"enabled": True, "upstream": kiosk.upstream, **kiosk.stats} if kiosk
                              else {"enabled": False})
        out["registered_devices"] = [d.serial for d in cfg.devices if d.enabled]
        return out

    return app
