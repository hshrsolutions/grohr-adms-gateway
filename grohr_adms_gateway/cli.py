"""grohr-adms-gateway — command line.

  init      write config.json + secrets.env into the data folder (first install)
  run       run in the foreground (what the service runs)
  doctor    check config, folder, port, server, API key and clock; exit 1 on a problem
  status    ask the running gateway for its status (needs the admin token from secrets.env)
  service   install | uninstall | start | stop | restart | status   (Windows service / systemd / launchd)
  version
"""

import argparse
import getpass
import json
import logging
import logging.handlers
import os
import secrets
import shutil
import socket
import sys
import time
from pathlib import Path

from . import __version__
from . import config as cfgmod
from . import paths

log = logging.getLogger("grohr_adms")


# ---------------------------------------------------------------- helpers
def _cfg_path(args) -> Path:
    return Path(args.config) if getattr(args, "config", None) else paths.default_config_path()


def secure_file(path: Path):
    """Owner-only file: chmod 600 on Unix; on Windows drop inherited ACLs and allow SYSTEM + Administrators
    (+ the service's virtual account once the service is installed — see service.py)."""
    if paths.is_windows():
        from .service import windows_lock_down

        windows_lock_down(path)
    else:
        os.chmod(path, 0o600)


def setup_logging(cfg: cfgmod.Config | None, to_stderr: bool = True):
    root = logging.getLogger()
    root.handlers.clear()
    level = getattr(logging, (cfg.log_level if cfg else "INFO").upper(), logging.INFO)
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    if to_stderr:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(fmt)
        root.addHandler(h)
    if cfg and cfg.log_path:
        Path(cfg.log_path).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(cfg.log_path, maxBytes=5 * 1024 * 1024, backupCount=5,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)   # devices poll every few seconds
    logging.getLogger("httpx").setLevel(logging.WARNING)


def load_checked(path: Path) -> cfgmod.Config:
    if not path.exists():
        raise SystemExit(f"No config at {path}. Run: grohr-adms-gateway init --help")
    cfg = cfgmod.load(path)
    errs = cfg.validate()
    if errs:
        raise SystemExit("Config problems in {}:\n  - {}".format(path, "\n  - ".join(errs)))
    return cfg


# ---------------------------------------------------------------- init
def cmd_init(args) -> int:
    path = _cfg_path(args)
    folder = path.parent
    if path.exists() and not args.force:
        print(f"{path} already exists (use --force to overwrite; secrets.env is kept unless you pass keys).")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    if paths.is_windows():
        from .service import windows_lock_dir

        windows_lock_dir(folder)
    else:
        os.chmod(folder, 0o750)
    devices = []
    for d in args.device or []:
        serial, _, name = d.partition(":")
        devices.append({"serial": serial.strip(), "name": name.strip()})
    cfg = {
        "frappe_base_url": args.server.rstrip("/"),
        "sink": args.sink,
        "hub_connector": args.connector or "",
        "forward_enabled": True,
        "site_tz": args.tz, "default_device_tz": args.tz,
        "min_punch_time": args.min_punch_time or time.strftime("%Y-%m-%d 00:00:00"),
        "trust_device_status": False,
        "listen_host": args.listen_host, "listen_port": args.port,
        "db_path": "gateway.db", "log_path": "gateway.log", "capture_path": None,
        "secrets_file": "secrets.env",
        "retention_days": 30, "dead_retention_days": 90,
        "kiosk_proxy": {"enabled": bool(args.kiosk), "upstream": "", "allow_cidrs": cfgmod.PRIVATE_CIDRS},
        "devices": devices,
    }
    sec_path = folder / "secrets.env"
    old = cfgmod.read_secrets_file(sec_path)
    key = args.api_key or old.get("FRAPPE_API_KEY") or (input("API key: ").strip() if sys.stdin.isatty() else "")
    sec = args.api_secret or old.get("FRAPPE_API_SECRET") or (
        getpass.getpass("API secret: ").strip() if sys.stdin.isatty() else "")
    token = old.get("GATEWAY_ADMIN_TOKEN") or secrets.token_urlsafe(32)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    sec_path.write_text(
        "# GroHR ADMS gateway secrets. Keep this file private.\n"
        f"FRAPPE_API_KEY={key}\nFRAPPE_API_SECRET={sec}\nGATEWAY_ADMIN_TOKEN={token}\n", encoding="utf-8")
    secure_file(sec_path)
    loaded = cfgmod.load(path)
    errs = loaded.validate()
    print(f"Wrote {path}\nWrote {sec_path} (private)")
    print(f"Admin token (for `status` and /status): {token}")
    if errs:
        print("Still to fix before starting:\n  - " + "\n  - ".join(errs))
        return 2
    print("Next: grohr-adms-gateway doctor   then   grohr-adms-gateway service install")
    return 0


# ---------------------------------------------------------------- run
def cmd_run(args) -> int:
    import uvicorn

    from .app import create_app

    path = _cfg_path(args)
    cfg = load_checked(path)
    setup_logging(cfg, to_stderr=not args.quiet)
    log.info("grohr-adms-gateway %s starting: config %s, listen %s:%s, sink %s → %s, %d device(s)%s",
             __version__, path, cfg.listen_host, cfg.listen_port, cfg.sink, cfg.frappe_base_url, len(cfg.devices),
             ", kiosk proxy → " + cfg.kiosk_upstream if cfg.kiosk_proxy.enabled else "")
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(
        app, host=cfg.listen_host, port=cfg.listen_port, workers=1, loop="asyncio", http="h11",
        lifespan="on", timeout_keep_alive=30, server_header=False, date_header=True, log_config=None,
        access_log=False, proxy_headers=False))
    _STATE["server"] = server
    server.run()
    log.info("grohr-adms-gateway stopped")
    return 0


_STATE: dict = {}


def request_stop():
    """Used by the Windows service to stop uvicorn cleanly."""
    srv = _STATE.get("server")
    if srv:
        srv.should_exit = True


# ---------------------------------------------------------------- doctor
def cmd_doctor(args) -> int:
    import httpx

    path = _cfg_path(args)
    ok = True

    def line(good, text):
        nonlocal ok
        ok = ok and good is not False
        mark = {True: "OK  ", False: "FAIL", None: "WARN"}[good]
        print(f"[{mark}] {text}")

    print(f"grohr-adms-gateway {__version__} on {sys.platform}, config {path}")
    if not path.exists():
        line(False, "config file missing — run `init`")
        return 1
    try:
        cfg = cfgmod.load(path)
    except Exception as e:  # noqa: BLE001
        line(False, f"config unreadable: {e}")
        return 1
    errs = cfg.validate()
    line(not errs, "config valid" if not errs else "config: " + "; ".join(errs))
    folder = Path(cfg.db_path).parent
    try:
        probe = folder / ".write-test"
        probe.write_text("x")
        probe.unlink()
        line(True, f"data folder writable: {folder}")
    except OSError as e:
        line(False, f"data folder not writable ({folder}): {e}")
    free = shutil.disk_usage(folder).free / 2**30
    line(free > 1 or None, f"free disk {free:.1f} GB")
    if cfg.secrets_file and Path(cfg.secrets_file).exists() and not paths.is_windows():
        mode = Path(cfg.secrets_file).stat().st_mode & 0o077
        line(mode == 0 or None, "secrets.env is private" if mode == 0 else "secrets.env readable by others: chmod 600")
    # port: free, or already ours
    running = False
    try:
        r = httpx.get(f"http://127.0.0.1:{cfg.listen_port}/healthz", timeout=3)
        running = r.status_code == 200 and "ok" in r.text
    except httpx.HTTPError:
        pass
    if running:
        line(True, f"gateway is running on port {cfg.listen_port} ({r.json().get('version')})")
    else:
        s = socket.socket()
        try:
            s.bind((cfg.listen_host if cfg.listen_host != "0.0.0.0" else "", cfg.listen_port))
            line(True, f"port {cfg.listen_port} is free (gateway not running)")
        except OSError as e:
            line(False, f"port {cfg.listen_port} is used by another program: {e}")
        finally:
            s.close()
    lan = _lan_ips()
    if lan:
        print(f"       devices should push to: http://{lan[0]}:{cfg.listen_port}   (ADMS server address/port)")
        if cfg.kiosk_proxy.enabled:
            print(f"       kiosk screens open:     http://{lan[0]}:{cfg.listen_port}/")
    if cfg.forward_enabled and cfg.frappe_base_url:
        base = cfg.frappe_base_url.rstrip("/")
        hdr = {"Host": cfg.frappe_site_header} if cfg.frappe_site_header else {}
        try:
            t0 = time.time()
            r = httpx.get(base + "/api/method/ping", headers=hdr, timeout=15, verify=cfg.tls_verify)
            rtt = (time.time() - t0) * 1000
            line(r.status_code == 200, f"server reachable: {base} ({r.status_code}, {rtt:.0f} ms)")
            srv_date = r.headers.get("date")
            if srv_date:
                from email.utils import parsedate_to_datetime

                skew = time.time() - parsedate_to_datetime(srv_date).timestamp()
                line(abs(skew) < 30 or None, f"this computer's clock vs server: {skew:+.0f} s"
                     + ("" if abs(skew) < 30 else " — fix the clock (Windows: w32tm /resync, Linux: timedatectl)"))
        except httpx.HTTPError as e:
            line(False, f"server not reachable: {base}: {type(e).__name__}: {e}")
        else:
            try:
                r = httpx.get(base + "/api/method/frappe.auth.get_logged_user", headers={
                    **hdr, "Authorization": f"token {cfg.frappe_key}:{cfg.frappe_secret}"}, timeout=15,
                    verify=cfg.tls_verify)
                who = r.json().get("message") if r.status_code == 200 else None
                line(bool(who), f"API key works (user {who})" if who else f"API key rejected ({r.status_code})")
            except (httpx.HTTPError, ValueError) as e:
                line(False, f"API check failed: {e}")
    if cfg.kiosk_proxy.enabled:
        try:
            r = httpx.get(cfg.kiosk_upstream + "/kiosk-lite", timeout=15, verify=cfg.tls_verify,
                          headers={"X-AD-Lite-Proxy": "1"}, follow_redirects=False)
            line(r.status_code == 200, f"kiosk page reachable on the server ({r.status_code})")
        except httpx.HTTPError as e:
            line(False, f"kiosk page not reachable: {e}")
    if not cfg.devices:
        line(None, "no devices registered yet: add {\"serial\": ...} to devices (serial is in the log on first contact)")
    print("Result:", "all good" if ok else "fix the FAIL lines above")
    return 0 if ok else 1


def _lan_ips() -> list[str]:
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))        # no packet is sent; picks the LAN interface
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips


# ---------------------------------------------------------------- status
def cmd_status(args) -> int:
    import httpx

    cfg = cfgmod.load(_cfg_path(args))
    try:
        r = httpx.get(f"http://127.0.0.1:{cfg.listen_port}/status", headers={"x-admin-token": cfg.admin_token},
                      timeout=10)
    except httpx.HTTPError as e:
        print(f"Gateway not running on port {cfg.listen_port}: {e}")
        return 1
    if r.status_code != 200:
        print(f"status {r.status_code}: {r.text[:200]}")
        return 1
    print(json.dumps(r.json(), indent=2, default=str))
    return 0


# ---------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="grohr-adms-gateway", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    def with_config(sp):
        sp.add_argument("--config", help=f"config.json (default {paths.default_config_path()})")
        return sp

    i = with_config(sub.add_parser("init", help="write config.json + secrets.env"))
    i.add_argument("--server", required=True, help="site URL, e.g. https://app.grosuite.in")
    i.add_argument("--sink", choices=cfgmod.SINKS, default="hub",
                   help="hub = GroHR Biometric Hub (default); hrms = HRMS checkin; display = Smart Access Display")
    i.add_argument("--connector", help="Biometric Hub connector name (sink hub)")
    i.add_argument("--device", action="append", help="SERIAL[:name]; repeat for each device")
    i.add_argument("--api-key")
    i.add_argument("--api-secret")
    i.add_argument("--port", type=int, default=8090)
    i.add_argument("--listen-host", default="0.0.0.0")
    i.add_argument("--tz", default="Asia/Kolkata")
    i.add_argument("--min-punch-time", help="ignore device history before this (default: today 00:00)")
    i.add_argument("--kiosk", action="store_true", help="serve the kiosk proxy for old screens (Windows CE)")
    i.add_argument("--force", action="store_true")
    r = with_config(sub.add_parser("run", help="run in the foreground"))
    r.add_argument("--quiet", action="store_true", help="log to the log file only")
    with_config(sub.add_parser("doctor", help="check everything"))
    with_config(sub.add_parser("status", help="status of the running gateway"))
    s = with_config(sub.add_parser("service", help="install/uninstall/start/stop the background service"))
    s.add_argument("action", choices=["install", "uninstall", "start", "stop", "restart", "status"])
    s.add_argument("--no-firewall", action="store_true", help="Windows: do not add the firewall rule")
    sub.add_parser("version")
    sub.add_parser("service-run", help=argparse.SUPPRESS)     # Windows service entry point
    return p


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if paths.is_windows() and argv[:1] == ["service-run"]:
        from .service import windows_service_main

        return windows_service_main()
    args = build_parser().parse_args(argv)
    if args.cmd == "version":
        print(__version__)
        return 0
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "service":
        from .service import service_command

        return service_command(args.action, _cfg_path(args), firewall=not args.no_firewall)
    build_parser().print_help()
    return 0
