"""SQLite (WAL) persistence: schema with DB-enforced trust guarantees + config seeding.

Trust-critical constructs (SD-12 mapped to SQLite per SD-17 / ADR-011):
- raw_packets: BEFORE UPDATE/DELETE triggers block mutation (no TRUNCATE in SQLite;
  the DELETE trigger covers full-table deletion attempts).
- meter_assignments: overlap-prevention triggers (exclusion-constraint equivalent) per
  meter AND per machine.
- alerts: partial unique index on (machine_id, type) where status is open/acknowledged.
- alert_events / corrections: append-only triggers; corrections void via reversing rows.
"""
import os
import sqlite3
from datetime import datetime, timezone

from .config import MACHINE_PROFILES, METER_ASSIGNMENTS, SHIFTS, TARIFF_BANDS, USERS

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "..", "data", "power.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
  machine_id TEXT PRIMARY KEY, cell TEXT NOT NULL, type TEXT NOT NULL,
  rated_max_kw TEXT NOT NULL, off_threshold_kw TEXT NOT NULL, idle_max_kw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meters (meter_id TEXT PRIMARY KEY, note TEXT);
CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tariff_bands (
  band TEXT PRIMARY KEY, start_ist TEXT NOT NULL, end_ist TEXT NOT NULL, rate TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shifts (
  shift TEXT PRIMARY KEY, start_ist TEXT NOT NULL, end_ist TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meter_assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meter_id TEXT NOT NULL REFERENCES meters(meter_id),
  machine_id TEXT NOT NULL REFERENCES machines(machine_id),
  valid_from TEXT NOT NULL, valid_to TEXT,
  baseline_kwh TEXT NOT NULL DEFAULT '0', scale_factor TEXT NOT NULL DEFAULT '1'
);
CREATE TRIGGER IF NOT EXISTS trg_assign_no_overlap_meter
BEFORE INSERT ON meter_assignments
WHEN EXISTS (
  SELECT 1 FROM meter_assignments a WHERE a.meter_id = NEW.meter_id
    AND (a.valid_to IS NULL OR a.valid_to > NEW.valid_from)
    AND (NEW.valid_to IS NULL OR NEW.valid_to > a.valid_from))
BEGIN SELECT RAISE(ABORT, 'overlapping assignment for this meter'); END;
CREATE TRIGGER IF NOT EXISTS trg_assign_no_overlap_machine
BEFORE INSERT ON meter_assignments
WHEN EXISTS (
  SELECT 1 FROM meter_assignments a WHERE a.machine_id = NEW.machine_id
    AND (a.valid_to IS NULL OR a.valid_to > NEW.valid_from)
    AND (NEW.valid_to IS NULL OR NEW.valid_to > a.valid_from))
BEGIN SELECT RAISE(ABORT, 'overlapping assignment for this machine'); END;

CREATE TABLE IF NOT EXISTS raw_packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  packet_id TEXT NOT NULL UNIQUE, meter_id TEXT NOT NULL,
  ts_utc TEXT NOT NULL, ts_epoch INTEGER NOT NULL,
  kw TEXT, kwh_total TEXT, is_fault INTEGER NOT NULL DEFAULT 0,
  payload TEXT NOT NULL, payload_canon TEXT NOT NULL, received_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_raw_no_update BEFORE UPDATE ON raw_packets
BEGIN SELECT RAISE(ABORT, 'raw_packets is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_raw_no_delete BEFORE DELETE ON raw_packets
BEGIN SELECT RAISE(ABORT, 'raw_packets is append-only'); END;

CREATE TABLE IF NOT EXISTS ingest_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, packet_id TEXT, outcome TEXT NOT NULL,
  detail TEXT, received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quarantine (
  id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, reason TEXT, received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS energy_intervals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id TEXT NOT NULL, meter_id TEXT NOT NULL, assignment_id INTEGER NOT NULL,
  ts_start TEXT NOT NULL, ts_start_epoch INTEGER NOT NULL,
  ts_end TEXT NOT NULL, ts_end_epoch INTEGER NOT NULL,
  kwh TEXT NOT NULL, avg_kw TEXT NOT NULL, flags TEXT NOT NULL DEFAULT '',
  UNIQUE (meter_id, ts_start_epoch, ts_end_epoch)
);
CREATE TABLE IF NOT EXISTS energy_segments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  interval_id INTEGER NOT NULL REFERENCES energy_intervals(id),
  machine_id TEXT NOT NULL,
  ts_start TEXT NOT NULL, ts_start_epoch INTEGER NOT NULL,
  ts_end TEXT NOT NULL, ts_end_epoch INTEGER NOT NULL,
  kwh TEXT NOT NULL, band TEXT NOT NULL, rate TEXT NOT NULL, cost TEXT NOT NULL,
  shift TEXT NOT NULL, shift_date TEXT NOT NULL,
  idle INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_segments_shift ON energy_segments (shift_date, shift, machine_id);

CREATE TABLE IF NOT EXISTS state_periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id TEXT NOT NULL, ts_start TEXT NOT NULL, ts_start_epoch INTEGER NOT NULL,
  ts_end TEXT NOT NULL, ts_end_epoch INTEGER NOT NULL,
  state TEXT NOT NULL, low_confidence INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fault_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meter_id TEXT NOT NULL, machine_id TEXT, ts_utc TEXT NOT NULL, ts_epoch INTEGER NOT NULL, kind TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id TEXT NOT NULL, type TEXT NOT NULL,
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', source TEXT NOT NULL DEFAULT 'live',
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alerts_live
  ON alerts (machine_id, type) WHERE status IN ('open', 'acknowledged');

CREATE TABLE IF NOT EXISTS alert_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  alert_id INTEGER NOT NULL REFERENCES alerts(id),
  event TEXT NOT NULL, actor TEXT, rca_note TEXT, at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_ae_no_update BEFORE UPDATE ON alert_events
BEGIN SELECT RAISE(ABORT, 'alert_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_ae_no_delete BEFORE DELETE ON alert_events
BEGIN SELECT RAISE(ABORT, 'alert_events is append-only'); END;

CREATE TABLE IF NOT EXISTS corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id TEXT NOT NULL, ts_utc TEXT NOT NULL, ts_epoch INTEGER NOT NULL,
  kwh_delta TEXT NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL,
  created_at TEXT NOT NULL, reverses_id INTEGER REFERENCES corrections(id)
);
CREATE TRIGGER IF NOT EXISTS trg_corr_no_update BEFORE UPDATE ON corrections
BEGIN SELECT RAISE(ABORT, 'corrections is append-only; void via a reversing row'); END;
CREATE TRIGGER IF NOT EXISTS trg_corr_no_delete BEFORE DELETE ON corrections
BEGIN SELECT RAISE(ABORT, 'corrections is append-only; void via a reversing row'); END;

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT,
  action TEXT NOT NULL, detail TEXT
);
"""


def connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO machines VALUES (?,?,?,?,?,?)",
            [(m, c, t, r, o, i) for (c, m, t, r, o, i) in MACHINE_PROFILES],
        )
        conn.executemany("INSERT INTO meters VALUES (?,NULL)", [(f"EM-{m[1:]}A",) for _, m, *_ in MACHINE_PROFILES] + [("EM-05B",)])
        conn.executemany("INSERT INTO users VALUES (?,?,?)", USERS)
        conn.executemany("INSERT INTO tariff_bands VALUES (?,?,?,?)",
                         [(b, s.strftime("%H:%M"), e.strftime("%H:%M"), str(r)) for b, s, e, r in TARIFF_BANDS])
        conn.executemany("INSERT INTO shifts VALUES (?,?,?)",
                         [(s, a.strftime("%H:%M"), b.strftime("%H:%M")) for s, a, b in SHIFTS])
        conn.executemany("INSERT INTO meter_assignments (meter_id, machine_id, valid_from, valid_to, baseline_kwh, scale_factor) VALUES (?,?,?,?,?,?)", METER_ASSIGNMENTS)
        conn.commit()
        audit(conn, "system", "seed_config", "machines/meters/users/tariffs/shifts/assignments")


def audit(conn: sqlite3.Connection, actor: str, action: str, detail: str = "") -> None:
    conn.execute("INSERT INTO audit_log (at, actor, action, detail) VALUES (?,?,?,?)",
                 (now_iso(), actor, action, detail))
    conn.commit()
