import httpx
import pytest
from fastapi.testclient import TestClient

from grohr_adms_gateway.app import create_app
from grohr_adms_gateway.config import Config, Device
from grohr_adms_gateway.forwarder import Forwarder, FrappeSender, HubSender
from grohr_adms_gateway.parser import parse_attlog

SN = "CGQM123456789"
BODY = "1042\t2026-12-03 09:03:11\t0\t1\t0\t0\n1043\t2026-12-03 09:04:00\t1\t15\t0\t0\n"


def make(tmp_path, **kw):
    cfg = Config(db_path=str(tmp_path / "g.db"), capture_path=str(tmp_path / "cap.jsonl"),
                 devices=[Device(serial=SN, name="MB360 gate")], **kw)

    class Fake:
        def __init__(self):
            self.out, self.sent = ("delivered", ""), []

        def send(self, row):
            self.sent.append(row["pin"])
            return self.out

    fake = Fake()
    app = create_app(cfg, sender=fake, start_forwarder=False)
    return TestClient(app), app, fake


def test_parser_tolerant():
    punches, bad = parse_attlog(SN, BODY + "garbage\n\n2001 2026/12/03 09:05:00 0 1\n")
    assert [p.pin for p in punches] == ["1042", "1043", "2001"]
    assert len(bad) == 1


def test_handshake_and_unknown_serial(tmp_path):
    c, app, _ = make(tmp_path)
    assert c.get(f"/iclock/cdata?SN={SN}&options=all").status_code == 200
    r = c.get("/iclock/cdata?SN=UNKNOWN1234")
    assert r.status_code == 403                    # non-OK: device keeps its records
    assert app.state.store.stats()["devices"][0]["serial"] == "UNKNOWN1234"   # visible for registration


def test_attlog_acked_after_commit_and_idempotent(tmp_path):
    c, app, _ = make(tmp_path)
    r = c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=BODY)
    assert r.text.startswith("OK: 2")
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=BODY)        # device retry
    assert app.state.store.stats()["punches"] == {"pending": 2}


def test_storage_failure_returns_non_ok(tmp_path):
    c, app, _ = make(tmp_path)
    app.state.store.add_punches = lambda rows: (_ for _ in ()).throw(RuntimeError("disk full"))
    r = c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=BODY)
    assert r.status_code == 503


def test_other_tables_acked_but_not_stored_or_captured(tmp_path):
    c, app, _ = make(tmp_path)
    r = c.post(f"/iclock/cdata?SN={SN}&table=USERINFO", content="PIN=1\tName=Secret\tTmp=ABCDEF")
    assert r.status_code == 200 and app.state.store.stats()["punches"] == {}
    assert "Secret" not in (tmp_path / "cap.jsonl").read_text()


def test_min_punch_time_and_future_guard(tmp_path):
    c, app, fake = make(tmp_path, min_punch_time="2026-12-03 00:00:00")
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG",
           content="9\t2020-01-01 08:00:00\t0\t1\n1042\t2026-12-03 09:03:11\t0\t1\n1043\t2999-01-01 08:00:00\t0\t1\n")
    assert app.state.store.stats()["punches"] == {"skipped_old": 1, "pending": 1, "suspect": 1}


def test_timezone_conversion(tmp_path):
    c, app, _ = make(tmp_path, site_tz="UTC", default_device_tz="Asia/Kolkata")
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content="1\t2026-12-03 09:00:00\t0\t1\n")
    assert app.state.store.due()[0]["time_site"] == "2026-12-03 03:30:00"


@pytest.mark.parametrize("outcome,expect", [("delivered", "delivered"), ("duplicate", "duplicate"),
                                            ("unmapped", "unmapped"), ("dead", "dead")])
def test_forwarder_outcomes(tmp_path, outcome, expect):
    c, app, fake = make(tmp_path)
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content="1\t2026-12-03 09:00:00\t0\t1\n")
    fake.out = (outcome, "m")
    Forwarder(app.state.store, fake).process_once()
    assert app.state.store.stats()["punches"] == {expect: 1}


def test_retry_keeps_punch_and_auth_pauses(tmp_path):
    c, app, fake = make(tmp_path)
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=BODY)
    f = Forwarder(app.state.store, fake)
    fake.out = ("retry", "500")
    f.process_once()
    assert app.state.store.stats()["punches"] == {"pending": 2}       # nothing lost
    app.state.store.conn.execute("UPDATE punches SET next_try=0")
    fake.out = ("auth", "401")
    f.process_once()
    assert f.paused_until > 0 and app.state.store.stats()["punches"] == {"pending": 2}


def test_frappe_sender_mapping():
    seen = {}

    def handler(req: httpx.Request):
        seen["auth"], seen["body"] = req.headers["authorization"], req.content.decode()
        msg = seen.get("reply", (200, "{}"))
        return httpx.Response(msg[0], text=msg[1])

    s = FrappeSender("http://site", "k", "s", transport=httpx.MockTransport(handler))
    row = {"pin": "1042", "time_site": "2026-12-03 09:03:11", "serial": SN, "raw_status": "0"}
    assert s.send(row)[0] == "delivered" and seen["auth"] == "token k:s"
    assert "employee_field_value=1042" in seen["body"] and "log_type" not in seen["body"]
    seen["reply"] = (417, '{"exception":"No Employee found for the given employee field value"}')
    assert s.send(row)[0] == "unmapped"
    seen["reply"] = (417, "This employee already has a log with the same timestamp")
    assert s.send(row)[0] == "duplicate"
    seen["reply"] = (403, "x")
    assert s.send(row)[0] == "auth"
    seen["reply"] = (502, "bad gateway")
    assert s.send(row)[0] == "retry"


def test_status_endpoint_needs_token(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "t0k")
    c, app, _ = make(tmp_path)
    assert c.get("/status").status_code == 403
    assert c.get("/status", headers={"x-admin-token": "t0k"}).status_code == 200


def test_hub_sender_mapping():
    import json
    seen = {}

    def handler(req: httpx.Request):
        seen["body"] = req.content.decode()
        return httpx.Response(seen.get("code", 200), json={"message": {"results": [{"status": seen.get("st", "Mapped"), "message": ""}]}})

    s = HubSender("http://site", "k", "s", "adms-receiver-1", transport=httpx.MockTransport(handler), site_header="x.in")
    row = {"pin": "INS33", "time_local": "2026-12-03 17:46:26", "serial": SN, "raw_status": "0", "verify": "15"}
    assert s.send(row)[0] == "delivered"
    assert "connector=adms-receiver-1" in seen["body"] and "INS33" in seen["body"]
    assert "raw_log_type" not in seen["body"]            # never trust status 0 as IN
    for st in ("Unmapped", "Duplicate", "Blocked", "Pending"):
        seen["st"] = st
        assert s.send(row)[0] == "delivered"
    seen["st"] = "Error"
    assert s.send(row)[0] == "retry"
    seen["code"] = 403
    assert s.send(row)[0] == "auth"


# ---- template probe (biometric sync step 1): shape only, never template/photo/name values
def test_probe_off_by_default(tmp_path):
    c, app, _ = make(tmp_path, template_probe_path=str(tmp_path / "probe.jsonl"))
    r = c.get(f"/iclock/cdata?SN={SN}&options=all")
    assert "TransData" not in r.text
    c.post(f"/iclock/cdata?SN={SN}&table=OPERLOG", content="FACE PIN=7\tFID=0\tSIZE=8\tVALID=1\tTMP=SECRETTEMPLATE\n")
    assert not (tmp_path / "probe.jsonl").exists()


def test_probe_records_shape_without_biometric_values(tmp_path):
    import json, os, stat
    pp = tmp_path / "probe.jsonl"
    c, app, _ = make(tmp_path, template_probe_until="2999-01-01 00:00:00", template_probe_path=str(pp))
    r = c.get(f"/iclock/cdata?SN={SN}&options=all")
    assert "TransFlag=TransData AttLog\tOpLog" in r.text and "EnrollFP" in r.text and "FACE" in r.text
    body = ("USER PIN=7\tName=Ravi Kumar\tPri=0\tPasswd=Pw9zQx\tCard=998877\tGrp=1\n"
            "FP PIN=7\tFID=6\tSize=1024\tValid=1\tTMP=SECRETFINGERTEMPLATEDATA\n"
            "FACE PIN=7\tFID=0\tSIZE=1640\tVALID=1\tTMP=SECRETFACETEMPLATEDATA\n"
            "BIODATA Pin=7\tNo=0\tIndex=0\tValid=1\tDuress=0\tType=9\tMajorVer=58\tMinorVer=12\tFormat=0\tTmp=SECRETBIO\n")
    assert c.post(f"/iclock/cdata?SN={SN}&table=OPERLOG&OpStamp=123", content=body).text.startswith("OK")
    raw = pp.read_text()
    for secret in ("SECRET", "Ravi", "Pw9zQx", "998877"):
        assert secret not in raw
    if os.name != "nt":                       # POSIX mode bits; Windows protects the folder ACL instead
        assert stat.S_IMODE(os.stat(pp).st_mode) == 0o600
    lines = json.loads(raw)["lines"]
    assert [x["kind"] for x in lines] == ["USER", "FP", "FACE", "BIODATA"]
    assert lines[1]["fields"]["FID"] == "6" and lines[1]["fields"]["TMP"].startswith("<len 24 ")
    assert lines[3]["fields"]["MajorVer"] == "58" and lines[3]["fields"]["Type"] == "9"
    assert app.state.store.stats().get("punches", {}) == {}         # nothing else stored


def test_probe_window_expires(tmp_path):
    c, app, _ = make(tmp_path, template_probe_until="2001-01-01 00:00:00", template_probe_path=str(tmp_path / "p.jsonl"))
    assert "TransData" not in c.get(f"/iclock/cdata?SN={SN}&options=all").text


def test_new_punch_wakes_forwarder_and_fast_retry(tmp_path):
    c, app, _ = make(tmp_path)
    fwd = app.state.forwarder
    assert not fwd.wake.is_set()
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=BODY)
    assert fwd.wake.is_set()                        # forwarded at once, not on the next 2 s tick
    assert "ErrorDelay=10" in c.get(f"/iclock/cdata?SN={SN}&options=all").text


def test_clock_watch_flags_a_slow_device(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    c, app, _ = make(tmp_path)
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)   # device-local time
    lines = "".join(f"9{i}\t{(now - timedelta(seconds=24 + i)).strftime('%Y-%m-%d %H:%M:%S')}\t0\t15\t0\t0\n" for i in range(4))
    old = f"77\t{(now - timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S')}\t0\t15\t0\t0\n"   # backlog: ignored
    c.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=lines + old)
    rep = app.state.clock_report()[SN]
    assert rep["samples"] == 4 and rep["warn"] and 23 <= rep["median_lag_s"] <= 28


def test_display_sender_mapping():
    from grohr_adms_gateway.forwarder import DisplaySender
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"message": {"verdict": "accepted"}})

    s = DisplaySender("http://x", "k", "s", transport=httpx.MockTransport(handler))
    row = {"serial": SN, "pin": "5", "time_site": "2026-12-15 10:00:00", "verify": "15"}
    assert s.send(row) == ("delivered", "")
    assert seen["path"].endswith("grosuite_access_display.api.integration.punch") and "device_user_id=5" in seen["body"]
    s2 = DisplaySender("http://x", "k", "s", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert s2.send(row)[0] == "retry"
