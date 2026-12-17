"""Background service on Windows (Service Control Manager), Linux (systemd) and macOS (launchd).

`service install` copies the program to the standard place (so the download folder can be deleted), registers
the service to start at boot and restart on failure, locks down secrets.env and (Windows) opens the port for
the local subnet only. Running `install` again from a newer version upgrades in place: stop → replace → start.
The data folder (config, spool, logs) is never touched by install/uninstall."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import paths

SERVICE = "GroHRADMSGateway"                    # Windows service name
DISPLAY = "GroHR ADMS Gateway"
UNIT = "grohr-adms-gateway"                     # systemd unit
LABEL = "in.grosuite.adms-gateway"              # launchd label
UNIX_USER = "grohr-adms"
WIN_ACCOUNT = f"NT SERVICE\\{SERVICE}"          # per-service virtual account (least privilege)


def _run(cmd, check=True, quiet=False):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if not quiet and (r.stdout.strip() or r.stderr.strip()):
        print((r.stdout + r.stderr).strip())
    if check and r.returncode != 0:
        raise SystemExit(f"command failed ({r.returncode}): {' '.join(map(str, cmd))}")
    return r


def _need_admin():
    if not paths.is_root():
        raise SystemExit("Run this as Administrator (Windows) or with sudo (Linux/macOS).")


def install_dir() -> Path:
    if paths.is_windows():
        return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / DISPLAY
    if paths.is_macos():
        return Path("/usr/local/lib") / UNIT
    return Path("/opt") / UNIT


def _installed_command() -> list[str]:
    """Copy a frozen build into install_dir() and return the command to run it there."""
    if not getattr(sys, "frozen", False):
        return paths.executable_command()      # pip install: run the same interpreter
    src = Path(sys.executable).resolve().parent
    dst = install_dir()
    exe_name = Path(sys.executable).name
    already_there = dst.exists() and src == dst.resolve()
    if not already_there:
        tmp = dst.with_name(dst.name + ".new")
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(src, tmp)
        if dst.exists():
            old = dst.with_name(dst.name + ".old")
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            os.replace(dst, old)
            os.replace(tmp, dst)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.replace(tmp, dst)
        print(f"Program installed to {dst}")
    return [str(dst / exe_name)]


def service_command(action: str, config_path: Path, firewall: bool = True) -> int:
    config_path = Path(config_path).resolve()
    if action in ("install",) and not config_path.exists():
        raise SystemExit(f"No config at {config_path}. Run `init` first.")
    if paths.is_windows():
        return _windows(action, config_path, firewall)
    if paths.is_macos():
        return _macos(action, config_path)
    return _linux(action, config_path)


# ================================================================== Linux / systemd
def _nologin() -> str:
    for p in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false"):
        if os.path.exists(p):
            return p
    return "/bin/false"


def systemd_unit(cmd: list[str], config_path: Path, data_dir: Path) -> str:
    exec_start = " ".join(f'"{c}"' if " " in c else c for c in [*cmd, "run", "--quiet", "--config", str(config_path)])
    return f"""[Unit]
Description={DISPLAY} (ZKTeco/eSSL ADMS receiver + kiosk proxy)
Documentation=https://github.com/hshrsolutions/grohr-adms-gateway
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User={UNIX_USER}
Group={UNIX_USER}
ExecStart={exec_start}
Restart=always
RestartSec=5
TimeoutStopSec=20
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={data_dir}
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
LockPersonality=yes
LimitNOFILE=4096
UMask=0077

[Install]
WantedBy=multi-user.target
"""


def _linux(action, config_path):
    unit_path = Path(f"/etc/systemd/system/{UNIT}.service")
    if action == "status":
        return _run(["systemctl", "status", "--no-pager", UNIT], check=False).returncode
    _need_admin()
    if action in ("start", "stop", "restart"):
        _run(["systemctl", action, UNIT])
        return 0
    if action == "uninstall":
        _run(["systemctl", "disable", "--now", UNIT], check=False)
        if unit_path.exists():
            unit_path.unlink()
        _run(["systemctl", "daemon-reload"])
        print(f"Service removed. Program folder {install_dir()} and data folder {config_path.parent} were kept.")
        return 0
    # install / upgrade
    _run(["systemctl", "stop", UNIT], check=False, quiet=True)
    cmd = _installed_command()
    if _run(["id", "-u", UNIX_USER], check=False, quiet=True).returncode != 0:
        _run(["useradd", "--system", "--no-create-home", "--home-dir", str(config_path.parent),
              "--shell", _nologin(), UNIX_USER])
    data = config_path.parent
    _run(["chown", "-R", f"{UNIX_USER}:{UNIX_USER}", str(data)])
    os.chmod(data, 0o750)
    sec = data / "secrets.env"
    if sec.exists():
        os.chmod(sec, 0o600)
    # the service user must be able to reach the config folder
    for parent in data.parents:
        if parent == Path("/"):
            break
        st = parent.stat()
        if not st.st_mode & 0o001:
            raise SystemExit(f"{parent} is not reachable by the service user; keep the data folder under "
                             f"/var/lib (default) or /opt.")
    unit_path.write_text(systemd_unit(cmd, config_path, data), encoding="utf-8")
    _run(["systemctl", "daemon-reload"])
    _run(["systemctl", "enable", "--now", UNIT])
    _wait_healthy(config_path)
    return 0


# ================================================================== macOS / launchd
def launchd_plist(cmd: list[str], config_path: Path) -> str:
    from xml.sax.saxutils import escape

    args = "".join(f"\n    <string>{escape(a)}</string>" for a in [*cmd, "run", "--quiet", "--config", str(config_path)])
    logs = config_path.parent
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>Umask</key><integer>63</integer>
  <key>StandardOutPath</key><string>{escape(str(logs / "service.out.log"))}</string>
  <key>StandardErrorPath</key><string>{escape(str(logs / "service.err.log"))}</string>
</dict>
</plist>
"""


def _macos(action, config_path):
    plist = Path(f"/Library/LaunchDaemons/{LABEL}.plist")
    target = f"system/{LABEL}"
    if action == "status":
        return _run(["launchctl", "print", target], check=False).returncode
    _need_admin()
    if action == "start":
        _run(["launchctl", "bootstrap", "system", str(plist)], check=False)
        _run(["launchctl", "kickstart", target])
        return 0
    if action == "stop":
        _run(["launchctl", "bootout", target], check=False)
        return 0
    if action == "restart":
        _run(["launchctl", "kickstart", "-k", target])
        return 0
    if action == "uninstall":
        _run(["launchctl", "bootout", target], check=False, quiet=True)
        if plist.exists():
            plist.unlink()
        print(f"Service removed. Program folder {install_dir()} and data folder {config_path.parent} were kept.")
        return 0
    _run(["launchctl", "bootout", target], check=False, quiet=True)
    cmd = _installed_command()
    data = config_path.parent
    os.chmod(data, 0o700)
    sec = data / "secrets.env"
    if sec.exists():
        os.chmod(sec, 0o600)
    if getattr(sys, "frozen", False):
        _run(["xattr", "-dr", "com.apple.quarantine", str(install_dir())], check=False, quiet=True)
        fw = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        if os.path.exists(fw):
            _run([fw, "--add", cmd[0]], check=False, quiet=True)
            _run([fw, "--unblockapp", cmd[0]], check=False, quiet=True)
    plist.write_text(launchd_plist(cmd, config_path), encoding="utf-8")
    os.chmod(plist, 0o644)
    _run(["launchctl", "bootstrap", "system", str(plist)])
    _wait_healthy(config_path)
    return 0


# ================================================================== Windows / SCM
def windows_lock_down(path: Path, service_read: bool = None):
    """secrets.env: no inherited ACL; SYSTEM + Administrators full, the service account read."""
    grants = ["/grant:r", "*S-1-5-18:F", "/grant:r", "*S-1-5-32-544:F"]
    if service_read is None:
        service_read = _windows_service_exists()
    if service_read:
        grants += ["/grant:r", f"{WIN_ACCOUNT}:R"]
    _run(["icacls", str(path), "/inheritance:r", *grants], quiet=True)


def windows_lock_dir(path: Path, service_access: bool = None):
    """Data folder: drop the inherited ProgramData ACL (Users can read it) — the spool holds PINs and punch times.
    SYSTEM + Administrators full, the service account modify; inherited by every file created inside."""
    if service_access is None:
        service_access = _windows_service_exists()
    grants = ["/grant:r", "*S-1-5-18:(OI)(CI)F", "/grant:r", "*S-1-5-32-544:(OI)(CI)F"]
    if service_access:
        grants += ["/grant:r", f"{WIN_ACCOUNT}:(OI)(CI)M"]
    _run(["icacls", str(path), "/inheritance:r", *grants], quiet=True)


def _windows_service_exists() -> bool:
    return _run(["sc.exe", "query", SERVICE], check=False, quiet=True).returncode == 0


def _windows(action, config_path, firewall):
    if action == "status":
        return _run(["sc.exe", "query", SERVICE], check=False).returncode
    _need_admin()
    if action in ("start", "stop"):
        _run(["sc.exe", action, SERVICE], check=False)
        if action == "stop":
            _win_wait_state("STOPPED")
        return 0
    if action == "restart":
        _run(["sc.exe", "stop", SERVICE], check=False, quiet=True)
        _win_wait_state("STOPPED")
        _run(["sc.exe", "start", SERVICE])
        return 0
    if action == "uninstall":
        if _windows_service_exists():
            _run(["sc.exe", "stop", SERVICE], check=False, quiet=True)
            _win_wait_state("STOPPED")
            _run(["sc.exe", "delete", SERVICE])
        _run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={DISPLAY}"], check=False, quiet=True)
        print(f"Service removed. Program folder {install_dir()} and data folder {config_path.parent} were kept.")
        return 0
    # install / upgrade
    if _windows_service_exists():
        _run(["sc.exe", "stop", SERVICE], check=False, quiet=True)
        _win_wait_state("STOPPED")
        _run(["sc.exe", "delete", SERVICE], check=False, quiet=True)
        time.sleep(2)
    cmd = _installed_command()
    if not getattr(sys, "frozen", False):
        raise SystemExit("On Windows install the service from the packaged grohr-adms-gateway.exe.")
    bin_path = f'"{cmd[0]}" service-run --config "{config_path}"'
    # sc.exe syntax: every option is "name=" followed by its value as a SEPARATE argument.
    _run(["sc.exe", "create", SERVICE, "binPath=", bin_path, "start=", "delayed-auto", "DisplayName=", DISPLAY,
          "obj=", WIN_ACCOUNT])
    _run(["sc.exe", "description", SERVICE,
          "Receives punches from ZKTeco/eSSL devices (ADMS push), forwards them to GroSuite, and serves the "
          "kiosk page to old screens on this network."], check=False, quiet=True)
    _run(["sc.exe", "failure", SERVICE, "reset=", "86400", "actions=", "restart/5000/restart/5000/restart/60000"])
    data = config_path.parent
    windows_lock_dir(data, service_access=True)
    sec = data / "secrets.env"
    if sec.exists():
        windows_lock_down(sec, service_read=True)
    if firewall:
        from . import config as cfgmod

        port = cfgmod.load(config_path).listen_port
        _run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={DISPLAY}"], check=False, quiet=True)
        _run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={DISPLAY}", "dir=in", "action=allow",
              "protocol=TCP", f"localport={port}", "remoteip=localsubnet", "profile=any"])
    _run(["sc.exe", "start", SERVICE])
    _wait_healthy(config_path)
    return 0


def _win_wait_state(state: str, timeout: float = 30):
    end = time.time() + timeout
    while time.time() < end:
        r = _run(["sc.exe", "query", SERVICE], check=False, quiet=True)
        if r.returncode != 0 or state in r.stdout:
            return
        time.sleep(1)


def _wait_healthy(config_path: Path, timeout: float = 30):
    import httpx

    from . import config as cfgmod

    port = cfgmod.load(config_path).listen_port
    end = time.time() + timeout
    while time.time() < end:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=2).status_code == 200:
                print(f"Service running: http://127.0.0.1:{port}/healthz OK")
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit(f"Service did not answer on port {port} within {timeout:.0f} s — see the log in "
                     f"{config_path.parent} and run `grohr-adms-gateway doctor`.")


# ---------------------------------------------------------------- Windows service host
def windows_service_main() -> int:
    """Entry point when the SCM starts `grohr-adms-gateway.exe service-run --config X`."""
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil

    argv = sys.argv[1:]
    config = argv[argv.index("--config") + 1] if "--config" in argv else None

    class GatewayService(win32serviceutil.ServiceFramework):
        _svc_name_ = SERVICE
        _svc_display_name_ = DISPLAY

        def __init__(self, args):
            super().__init__(args)
            self.stop_evt = win32event.CreateEvent(None, 0, 0, None)

        def SvcStop(self):
            from .cli import request_stop

            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            request_stop()
            win32event.SetEvent(self.stop_evt)

        def SvcDoRun(self):
            from .cli import main as cli_main

            servicemanager.LogInfoMsg(f"{DISPLAY} starting")
            try:
                cli_main(["run", "--quiet", *(["--config", config] if config else [])])
            except BaseException as e:  # noqa: BLE001 — report to the Event Log, let SCM restart us
                servicemanager.LogErrorMsg(f"{DISPLAY} failed: {e!r}")
                raise
            servicemanager.LogInfoMsg(f"{DISPLAY} stopped")

    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(GatewayService)
    servicemanager.StartServiceCtrlDispatcher()
    return 0
