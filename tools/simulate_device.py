"""Pretend to be an MB360 for testing the receiver. Usage:
  python tools/simulate_device.py http://127.0.0.1:8090 CGQM123456789 [pin ...]
"""
import sys, time, urllib.request, urllib.error
from datetime import datetime

base, sn, *pins = sys.argv[1:] or ["http://127.0.0.1:8090", "CGQM123456789"]
pins = pins or ["1042"]

def call(method, path, data=None):
    req = urllib.request.Request(f"{base}{path}", data=data.encode() if data else None, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

print("handshake", call("GET", f"/iclock/cdata?SN={sn}&options=all"))
now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
body = "".join(f"{p}\t{now}\t0\t1\t0\t0\n" for p in pins)
print("attlog", call("POST", f"/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=1", body))
print("getrequest", call("GET", f"/iclock/getrequest?SN={sn}"))
