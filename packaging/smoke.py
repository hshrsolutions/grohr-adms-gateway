"""Release gate for a packaged build, on the machine it was built for (CI runs it on every platform).

  python packaging/smoke.py <path-to-grohr-adms-gateway[.exe]>            foreground checks
  python packaging/smoke.py <exe> --service                               + install/start/health/uninstall
                                                                            the real OS service (admin/root)
Checks: version; init writes a private secrets file; doctor runs; run → /healthz; an ADMS device handshake
and an ATTLOG push are acknowledged only after the spool commit; unknown serials are refused; /status needs
the admin token; the kiosk proxy refuses non-kiosk paths; a clean stop. Uses only the standard library."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PORT = 18765
SN = "SMOKE00000001"


def http(method, url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def wait_health(port, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        try:
            st, body = http("GET", f"http://127.0.0.1:{port}/healthz")
            if st == 200:
                return json.loads(body)
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"FAIL: no /healthz on port {port}")


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label, flush=True)
    if not cond:
        raise SystemExit(1)


def main():
    exe = str(Path(sys.argv[1]).resolve())
    service = "--service" in sys.argv
    out = subprocess.run([exe, "version"], capture_output=True, text=True)
    check(out.returncode == 0 and out.stdout.strip().count(".") == 2, f"version {out.stdout.strip()}")

    if service:
        # the real data folder the service will use (ProgramData / /var/lib / /Library/Application Support)
        data = Path(_default_data_dir())
    else:
        data = Path(tempfile.mkdtemp(prefix="grohr-smoke-")) / "data"
    cfg = data / "config.json"
    args = [exe, "init", "--config", str(cfg), "--server", "https://gateway-smoke.invalid", "--connector", "smoke",
            "--device", f"{SN}:Smoke", "--api-key", "k", "--api-secret", "s", "--port", str(PORT), "--kiosk",
            "--force"]
    out = subprocess.run(args, capture_output=True, text=True)
    check(out.returncode == 0, "init" + ("" if out.returncode == 0 else f": {out.stdout}{out.stderr}"))
    token = [ln.split("=", 1)[1] for ln in (data / "secrets.env").read_text().splitlines()
             if ln.startswith("GATEWAY_ADMIN_TOKEN=")][0]
    if os.name != "nt":
        check((os.stat(data / "secrets.env").st_mode & 0o077) == 0, "secrets.env is private (0600)")
    else:
        acl = subprocess.run(["icacls", str(data / "secrets.env")], capture_output=True, text=True).stdout
        check("BUILTIN\\Users" not in acl and "Everyone" not in acl, "secrets.env not readable by Users")
    raw = json.loads(cfg.read_text())
    raw["listen_host"] = "127.0.0.1"
    cfg.write_text(json.dumps(raw, indent=2))

    out = subprocess.run([exe, "doctor", "--config", str(cfg)], capture_output=True, text=True)
    check("config valid" in out.stdout and "server not reachable" in out.stdout,
          "doctor runs (expected FAIL: test server does not exist)")

    proc = None
    if service:
        out = subprocess.run([exe, "service", "install", "--config", str(cfg)], capture_output=True, text=True)
        print(out.stdout, out.stderr)
        check(out.returncode == 0, "service install")
        if os.name == "nt":
            acl = subprocess.run(["icacls", str(data)], capture_output=True, text=True).stdout
            check("BUILTIN\\Users" not in acl and "Everyone" not in acl and "GroHRADMSGateway" in acl,
                  "data folder: Users cannot read it, service account can write")
    else:
        proc = subprocess.Popen([exe, "run", "--config", str(cfg)], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
    try:
        h = wait_health(PORT)
        check(h.get("ok") is True, f"/healthz ok ({h.get('version')})")
        st, body = http("GET", f"http://127.0.0.1:{PORT}/iclock/cdata?SN={SN}&options=all")
        check(st == 200 and body.startswith("GET OPTION FROM: " + SN), "device handshake")
        st, body = http("POST", f"http://127.0.0.1:{PORT}/iclock/cdata?SN={SN}&table=ATTLOG",
                        data=b"1042\t2099-01-01 09:00:00\t0\t15\t0\t0\n1043\t2026-12-17 09:00:01\t0\t1\t0\t0\n")
        check(st == 200 and body.strip() == "OK: 2", "ATTLOG acknowledged after spool commit")
        st, _ = http("GET", f"http://127.0.0.1:{PORT}/iclock/cdata?SN=UNKNOWN00001")
        check(st == 403, "unknown device refused (keeps its records)")
        st, _ = http("GET", f"http://127.0.0.1:{PORT}/status")
        check(st == 403, "/status without token refused")
        st, body = http("GET", f"http://127.0.0.1:{PORT}/status", headers={"x-admin-token": token})
        s = json.loads(body) if st == 200 else {}
        check(st == 200 and sum(s.get("punches", {}).values()) == 2, f"/status with token ({s.get('punches')})")
        st, _ = http("GET", f"http://127.0.0.1:{PORT}/api/method/frappe.auth.get_logged_user")
        check(st == 404, "kiosk proxy refuses non-kiosk paths")
        st, body = http("GET", f"http://127.0.0.1:{PORT}/kiosk-lite")
        check(st == 503 and "Connecting to the server" in body, "kiosk offline page when the site is unreachable")
    finally:
        if service:
            out = subprocess.run([exe, "service", "uninstall", "--config", str(cfg)], capture_output=True, text=True)
            print(out.stdout, out.stderr)
        elif proc:
            proc.terminate()
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()
                check(False, "clean stop within 20 s")
    if service:
        time.sleep(2)
        try:
            http("GET", f"http://127.0.0.1:{PORT}/healthz")
            check(False, "service stopped after uninstall")
        except OSError:
            check(True, "service stopped after uninstall")
    else:
        check(proc.returncode is not None, f"clean stop (exit {proc.returncode})")
        shutil.rmtree(data.parent, ignore_errors=True)
    print("SMOKE OK")


def _default_data_dir() -> str:
    if os.name == "nt":
        return os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "GroHR ADMS Gateway Smoke")
    if sys.platform == "darwin":
        return "/Library/Application Support/GroHR ADMS Gateway Smoke"
    return "/var/lib/grohr-adms-gateway-smoke"


if __name__ == "__main__":
    main()
