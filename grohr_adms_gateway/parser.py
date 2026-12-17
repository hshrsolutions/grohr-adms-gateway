"""ADMS ATTLOG parsing. Pure functions, no I/O, so they can be tested with captured samples.

Format used by ZKTeco/eSSL push terminals (MB360 is one): one record per line,
tab-separated: PIN, "YYYY-MM-DD HH:MM:SS", status, verify mode, work code, ... [ASSUMED from our hub driver;
confirm against a real MB360 capture — see docs/PROTOCOL-NOTES.md A5].
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime

_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S")
_PIN = re.compile(r"^[A-Za-z0-9_.-]{1,30}$")


@dataclass
class Punch:
    pin: str
    time_raw: str
    time: datetime
    status: str | None
    verify: str | None
    key: str


def parse_time(text: str) -> datetime | None:
    text = text.strip()
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def make_key(serial: str, pin: str, time_raw: str) -> str:
    return hashlib.sha256(f"{serial}|{pin}|{time_raw}".encode()).hexdigest()


def parse_attlog(serial: str, body: str) -> tuple[list[Punch], list[str]]:
    """Return (punches, bad_lines). A bad line never rejects the batch."""
    punches, bad = [], []
    for line in body.replace("\r", "").split("\n"):
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) < 2:
            bad.append(line[:200])
            continue
        pin = parts[0].strip()
        # some firmware splits date and time into two whitespace fields
        if "\t" not in line and len(parts) >= 3 and parse_time(f"{parts[1]} {parts[2]}"):
            time_raw, rest = f"{parts[1]} {parts[2]}", parts[3:]
        else:
            time_raw, rest = parts[1].strip(), parts[2:]
        when = parse_time(time_raw)
        if not _PIN.match(pin) or when is None:
            bad.append(line[:200])
            continue
        punches.append(Punch(
            pin=pin, time_raw=time_raw, time=when,
            status=rest[0].strip() if len(rest) > 0 else None,
            verify=rest[1].strip() if len(rest) > 1 else None,
            key=make_key(serial, pin, time_raw),
        ))
    return punches, bad
