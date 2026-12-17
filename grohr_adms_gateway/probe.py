"""Template probe (step 1 of the biometric sync work): learn the record format a device uses for users,
fingerprints and faces WITHOUT keeping any biometric data.

While `template_probe_until` is in the future:
* the handshake asks the device to also push user / fingerprint / face changes (TransFlag text form);
* every non-attendance upload is written to `template_probe_path` (mode 0600) as its *shape* only:
  record type, field names, PIN and algorithm/version numbers in clear; template, photo, name, card and
  password values replaced by `<len N sha256:xxxxxxxx>`.
After the window the gateway behaves exactly as before (the device switches back at its next handshake)."""

import hashlib
import json
import os
import re
from datetime import datetime

PROBE_TRANSFLAG = "TransData AttLog\tOpLog\tAttPhoto\tEnrollUser\tChgUser\tEnrollFP\tChgFP\tFACE\tUserPic\tBioPhoto"
# Fields kept in clear: identifiers and format metadata only.
CLEAR = {"pin", "fid", "no", "index", "valid", "duress", "type", "majorver", "minorver", "format", "size", "pri",
         "grp", "tz", "verify", "vicecard", "fileName".lower(), "id", "return", "cmd"}
KV = re.compile(r"([A-Za-z_]+)=(.*)")


def active(cfg, now: datetime | None = None) -> bool:
    if not cfg.template_probe_until:
        return False
    try:
        until = datetime.strptime(cfg.template_probe_until, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return (now or datetime.now()) < until


def handshake(options: str) -> str:
    return re.sub(r"TransFlag=[^\n]*", "TransFlag=" + PROBE_TRANSFLAG, options)


def _mask(v: str) -> str:
    return f"<len {len(v)} sha256:{hashlib.sha256(v.encode()).hexdigest()[:8]}>"


def shape_line(line: str) -> dict:
    """'FACE PIN=7\tFID=0\tSIZE=1640\tVALID=1\tTMP=AbC..' -> {'kind': 'FACE', 'fields': {...}} with values masked."""
    line = line.strip("\r")
    parts = line.split("\t")
    head = parts[0]
    kind, first = (head.split(" ", 1) + [""])[:2] if "=" in head and " " in head else ("", head)
    if "=" not in head:
        kind, first = head, ""
    fields = {}
    for p in ([first] if first else []) + parts[1:]:
        m = KV.match(p.strip())
        if not m:
            if p.strip():
                fields.setdefault("_unparsed", []).append(_mask(p.strip()))
            continue
        k, v = m.group(1), m.group(2)
        fields[k] = v if k.lower() in CLEAR and len(v) <= 32 else _mask(v)
    return {"kind": kind, "fields": fields}


def record(cfg, serial: str, table: str | None, body: bytes, query: str):
    text = body.decode("utf-8", "replace")
    lines = [shape_line(x) for x in text.split("\n") if x.strip()]
    entry = {"t": datetime.now().isoformat(timespec="seconds"), "serial": serial, "table": table,
             "q": re.sub(r"(Stamp|OpStamp|PhotoStamp)=\d+", r"\1=…", query), "bytes": len(body), "lines": lines[:200]}
    fd = os.open(cfg.template_probe_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(entry) + "\n")
