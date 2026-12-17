"""Durable spool (SQLite, WAL, synchronous=FULL). A punch is acknowledged to the device only after
add_punches() has committed. The spool is a queue, not a source of truth: HRMS is."""

import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS punches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,
  serial TEXT NOT NULL,
  pin TEXT NOT NULL,
  time_local TEXT NOT NULL,        -- device-local, as sent
  time_site TEXT NOT NULL,         -- converted to the Frappe site timezone
  raw_status TEXT, verify TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending|delivered|duplicate|unmapped|dead|skipped_old|suspect
  attempts INTEGER NOT NULL DEFAULT 0,
  next_try REAL NOT NULL DEFAULT 0,
  last_error TEXT,
  received_at REAL NOT NULL,
  delivered_at REAL
);
CREATE INDEX IF NOT EXISTS punches_due ON punches (status, next_try);
CREATE TABLE IF NOT EXISTS devices_seen (
  serial TEXT PRIMARY KEY, first_seen REAL, last_seen REAL, last_ip TEXT,
  registered INTEGER, contacts INTEGER DEFAULT 0, punches_received INTEGER DEFAULT 0
);
"""


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.executescript(SCHEMA)

    def touch_device(self, serial: str, ip: str, registered: bool, punches: int = 0):
        now = time.time()
        with self.lock:
            self.conn.execute(
                "INSERT INTO devices_seen (serial, first_seen, last_seen, last_ip, registered, contacts, punches_received)"
                " VALUES (?,?,?,?,?,1,?) ON CONFLICT(serial) DO UPDATE SET last_seen=excluded.last_seen,"
                " last_ip=excluded.last_ip, registered=excluded.registered, contacts=contacts+1,"
                " punches_received=punches_received+?",
                (serial, now, now, ip, int(registered), punches, punches))

    def add_punches(self, rows: list[dict]) -> tuple[int, int]:
        """Atomically store a batch. Returns (inserted, duplicates). Raises on any failure so the
        caller replies non-OK and the device keeps its records."""
        inserted = 0
        now = time.time()
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for r in rows:
                    cur = self.conn.execute(
                        "INSERT OR IGNORE INTO punches (key, serial, pin, time_local, time_site, raw_status, verify,"
                        " status, received_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (r["key"], r["serial"], r["pin"], r["time_local"], r["time_site"], r["raw_status"],
                         r["verify"], r.get("status", "pending"), now))
                    inserted += cur.rowcount
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
        return inserted, len(rows) - inserted

    def due(self, limit: int = 50):
        with self.lock:
            return self.conn.execute(
                "SELECT * FROM punches WHERE status IN ('pending','unmapped') AND next_try <= ? ORDER BY id LIMIT ?",
                (time.time(), limit)).fetchall()

    def mark(self, pid: int, status: str, error: str | None = None, delay: float = 0):
        with self.lock:
            self.conn.execute(
                "UPDATE punches SET status=?, last_error=?, attempts=attempts+1, next_try=?,"
                " delivered_at=CASE WHEN ? IN ('delivered','duplicate') THEN ? ELSE delivered_at END WHERE id=?",
                (status, error, time.time() + delay, status, time.time(), pid))

    def purge(self, retention_days: int, dead_retention_days: int) -> int:
        """The spool is a queue, not an archive: drop finished rows. Pending/unmapped rows are never purged."""
        now = time.time()
        with self.lock:
            a = self.conn.execute(
                "DELETE FROM punches WHERE status IN ('delivered','duplicate','skipped_old')"
                " AND COALESCE(delivered_at, received_at) < ?", (now - retention_days * 86400,)).rowcount
            b = self.conn.execute(
                "DELETE FROM punches WHERE status IN ('dead','suspect') AND received_at < ?",
                (now - dead_retention_days * 86400,)).rowcount
            if a + b:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return a + b

    def close(self):
        with self.lock:
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                self.conn.close()

    def stats(self) -> dict:
        with self.lock:
            counts = {r["status"]: r["n"] for r in self.conn.execute(
                "SELECT status, COUNT(*) n FROM punches GROUP BY status")}
            oldest = self.conn.execute(
                "SELECT MIN(received_at) m FROM punches WHERE status IN ('pending','unmapped')").fetchone()["m"]
            devices = [dict(r) for r in self.conn.execute("SELECT * FROM devices_seen ORDER BY last_seen DESC")]
        return {"punches": counts, "oldest_undelivered_age_s": (time.time() - oldest) if oldest else 0,
                "devices": devices}
