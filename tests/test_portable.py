"""0.2.0: portable config, CLI init, spool purge, kiosk proxy, service files."""

import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from grohr_adms_gateway import cli
from grohr_adms_gateway import config as cfgmod
from grohr_adms_gateway.app import create_app
from grohr_adms_gateway.config import Config, Device, KioskProxy
from grohr_adms_gateway.forwarder import Forwarder
from grohr_adms_gateway.store import Store

SN = "CGQM123456789"


# ---------------------------------------------------------------- config
def write_cfg(tmp_path, **kw):
    raw = {"frappe_base_url": "https://example.grosuite.in", "sink": "hub", "hub_connector": "c1",
           "db_path": "gateway.db", "log_path": "gateway.log", "secrets_file": "secrets.env",
           "devices": [{"serial": SN, "name": "Gate"}], **kw}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(raw))
    (tmp_path / "secrets.env").write_text("FRAPPE_API_KEY=k\nFRAPPE_API_SECRET='s'\nGATEWAY_ADMIN_TOKEN=t\n")
    return p


def test_relative_paths_and_secrets_file(tmp_path, monkeypatch):
    monkeypatch.delenv("FRAPPE_API_KEY", raising=False)
    cfg = cfgmod.load(write_cfg(tmp_path))
    assert Path(cfg.db_path) == tmp_path.resolve() / "gateway.db"
    assert (cfg.frappe_key, cfg.frappe_secret, cfg.admin_token) == ("k", "s", "t")
    assert cfg.validate() == []
    monkeypatch.setenv("FRAPPE_API_KEY", "from-env")         # environment wins over the file
    assert cfg.frappe_key == "from-env"


def test_validate_catches_mistakes(tmp_path):
    cfg = cfgmod.load(write_cfg(tmp_path, frappe_base_url="http://example.grosuite.in", sink="nope",
                                site_tz="Mars/Base", devices=[{"serial": "x"}, {"serial": "x"}],
                                kiosk_proxy={"enabled": True, "allow_cidrs": ["10.0.0.0/33"]}))
    errs = " | ".join(cfg.validate())
    for want in ("https://", "sink must be", "Mars/Base", "bad device serial", "listed twice", "bad network"):
        assert want in errs, (want, errs)


def test_local_http_upstream_allowed(tmp_path):
    cfg = cfgmod.load(write_cfg(tmp_path, frappe_base_url="http://127.0.0.1:8010"))
    assert cfg.validate() == []


def test_unknown_setting_rejected(tmp_path):
    with pytest.raises(ValueError, match="frappe_base_ur"):
        cfgmod.load(write_cfg(tmp_path, frappe_base_ur="typo"))


# ---------------------------------------------------------------- init
def test_init_writes_private_secrets(tmp_path, capsys):
    cfgp = tmp_path / "data" / "config.json"
    rc = cli.main(["init", "--config", str(cfgp), "--server", "https://app.example.in", "--connector", "edge-1",
                   "--device", f"{SN}:Main gate", "--api-key", "K", "--api-secret", "S", "--kiosk"])
    assert rc == 0, capsys.readouterr().out
    cfg = cfgmod.load(cfgp)
    assert cfg.devices[0].name == "Main gate" and cfg.kiosk_proxy.enabled and cfg.capture_path is None
    assert cfg.frappe_key == "K" and len(cfg.admin_token) > 30
    if sys.platform != "win32":
        assert (os.stat(tmp_path / "data" / "secrets.env").st_mode & 0o777) == 0o600
    # second init without --force refuses; with --force keeps the admin token
    assert cli.main(["init", "--config", str(cfgp), "--server", "https://app.example.in"]) == 1
    token = cfg.admin_token
    cli.main(["init", "--config", str(cfgp), "--server", "https://app.example.in", "--connector", "edge-1",
              "--force"])
    assert cfgmod.load(cfgp).admin_token == token and cfgmod.load(cfgp).frappe_key == "K"


# ---------------------------------------------------------------- spool purge
def test_purge_keeps_undelivered(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    old = time.time() - 40 * 86400
    rows = [{"key": f"k{i}", "serial": SN, "pin": "1", "time_local": "t", "time_site": "t", "raw_status": "0",
             "verify": "1", "status": s} for i, s in enumerate(["delivered", "pending", "unmapped", "dead", "duplicate"])]
    st.add_punches(rows)
    st.conn.execute("UPDATE punches SET received_at=?, delivered_at=?", (old, old))
    assert st.purge(30, 90) == 2                        # delivered + duplicate
    left = {r["status"] for r in st.conn.execute("SELECT status FROM punches")}
    assert left == {"pending", "unmapped", "dead"}


def test_forwarder_purges_hourly(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    calls = []
    st.purge = lambda a, b: calls.append((a, b)) or 0
    f = Forwarder(st, sender=None, retention=(30, 90))
    f.maybe_purge()
    f.maybe_purge()
    assert calls == [(30, 90)]


# ---------------------------------------------------------------- kiosk proxy
def kiosk_app(tmp_path, handler, **kp):
    cfg = Config(db_path=str(tmp_path / "g.db"), capture_path=None, frappe_base_url="https://site.example.in",
                 forward_enabled=False, devices=[Device(serial=SN)],
                 kiosk_proxy=KioskProxy(enabled=True, **kp))
    app = create_app(cfg, start_forwarder=False, kiosk_transport=httpx.MockTransport(handler))
    return TestClient(app)


def test_kiosk_proxy_forwards_lite_paths_only(tmp_path):
    seen = []

    def upstream(req: httpx.Request):
        seen.append(req)
        if req.url.path == "/api/method/grosuite_access_display.api.lite.pair":
            return httpx.Response(302, headers=[
                ("location", "https://site.example.in/kiosk-lite"),
                ("set-cookie", "ad_lite_d=DSP-1; Max-Age=99; Secure; HttpOnly; Path=/; SameSite=Lax"),
                ("set-cookie", "ad_lite_k=abc; Secure; HttpOnly; Path=/")])
        return httpx.Response(200, text="<html>lite</html>", headers={"content-type": "text/html; charset=utf-8"})

    c = kiosk_app(tmp_path, upstream)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/kiosk-lite"
    r = c.get("/kiosk-lite?v=att&m=2026-12", headers={"Cookie": "ad_lite_d=DSP-1"})
    assert r.status_code == 200 and "lite" in r.text
    up = seen[-1]
    assert up.headers["x-ad-lite-proxy"] == "1" and up.url.host == "site.example.in"
    assert up.url.params["m"] == "2026-12" and "ad_lite_d=DSP-1" in up.headers["cookie"]
    r = c.post("/api/method/grosuite_access_display.api.lite.pair", data={"code": "12345678"},
               follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/kiosk-lite"      # made relative
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 2 and all("Secure" not in x for x in cookies) and all("HttpOnly" in x for x in cookies)
    assert b"code=12345678" in seen[-1].content
    n = len(seen)
    for bad in ("/api/method/frappe.auth.get_logged_user", "/app/employee", "/api/resource/User",
                "/assets/frappe/js/x.js", "/api/method/grosuite_access_display.api.kiosk.poll"):
        assert c.get(bad).status_code == 404, bad
    assert len(seen) == n                                # nothing else ever reaches the site


def test_kiosk_proxy_offline_page_and_lan_only(tmp_path):
    def down(req):
        raise httpx.ConnectError("no route")

    c = kiosk_app(tmp_path, down)
    r = c.get("/kiosk-lite")
    assert r.status_code == 503 and 'http-equiv="refresh"' in r.text
    r = c.get("/api/method/grosuite_access_display.api.lite.state")
    assert r.json()["message"] == "offline"
    # device endpoints still work while the site is down
    assert c.get(f"/iclock/cdata?SN={SN}&options=all").status_code == 200
    c2 = kiosk_app(tmp_path, down, allow_cidrs=["10.9.0.0/16"])
    c2.app.state.kiosk.allowed_client = lambda req: False
    assert c2.get("/kiosk-lite").status_code == 403


def test_kiosk_off_means_no_routes(tmp_path):
    cfg = Config(db_path=str(tmp_path / "g.db"), capture_path=None, forward_enabled=False)
    c = TestClient(create_app(cfg, start_forwarder=False))
    assert c.get("/kiosk-lite").status_code == 404 and c.get("/").status_code == 404


def test_status_reports_version_and_kiosk(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "tok")
    c = kiosk_app(tmp_path, lambda r: httpx.Response(200, text="x"))
    assert c.get("/status").status_code == 403
    st = c.get("/status", headers={"x-admin-token": "tok"}).json()
    assert st["version"] == "0.2.0" and st["kiosk_proxy"]["enabled"] and st["registered_devices"] == [SN]


# ---------------------------------------------------------------- service files
def test_systemd_unit_is_hardened(tmp_path):
    from grohr_adms_gateway.service import systemd_unit

    u = systemd_unit(["/opt/grohr-adms-gateway/grohr-adms-gateway"], tmp_path / "config.json", tmp_path)
    for want in ("User=grohr-adms", "Restart=always", "ProtectSystem=strict", f"ReadWritePaths={tmp_path}",
                 "NoNewPrivileges=yes", "CAP_NET_BIND_SERVICE", "run --quiet --config"):
        assert want in u, want


def test_launchd_plist_escapes_paths(tmp_path):
    from grohr_adms_gateway.service import launchd_plist

    p = launchd_plist(["/usr/local/lib/grohr-adms-gateway/grohr-adms-gateway"], Path("/Library/A & B/config.json"))
    assert "A &amp; B" in p and "<key>KeepAlive</key><true/>" in p


def test_cli_run_refuses_bad_config(tmp_path):
    p = write_cfg(tmp_path, sink="nope")
    with pytest.raises(SystemExit, match="sink must be"):
        cli.main(["run", "--config", str(p)])
