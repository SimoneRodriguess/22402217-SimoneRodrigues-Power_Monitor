"""Pipeline: ingest -> derive -> alerts. Deterministic rebuild per meter (SD-03)."""
import json
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .config import (
    ALERT_RULES, CUT_BOUNDARY_IST_TIMES, IST,
)
from .db import now_iso

LOCK = threading.RLock()
Q6 = Decimal("0.000001")  # working quantization; money/energy rounded at the API edge


def parse_ts(ts: str) -> datetime:
    """Accepts UTC 'Z' and IST '+05:30' (or any ISO-8601 offset) -> aware UTC datetime."""
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp without offset: {ts}")
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def is_fault(kw, kwh_total) -> bool:
    return kw is None or kwh_total is None or kw < 0


# ---------------------------------------------------------------- ingest (SD-02)

def ingest_items(conn, items: list, raw_texts: list, received_at: str) -> list[dict]:
    """Idempotent ingest keyed by packet_id. Duplicates/conflicts are logged, not stored."""
    outcomes = []
    with LOCK:
        for item, raw_text in zip(items, raw_texts):
            if not isinstance(item, dict):
                conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                             (raw_text, "not an object", received_at)); conn.commit()
                outcomes.append({"outcome": "invalid", "detail": "not an object"}); continue
            pid = item.get("packet_id")
            if not pid:
                conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                             (raw_text, "missing packet_id", received_at)); conn.commit()
                outcomes.append({"outcome": "invalid", "detail": "missing packet_id"}); continue
            if not item.get("meter_id"):
                conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                             (raw_text, "missing meter_id", received_at)); conn.commit()
                outcomes.append({"packet_id": str(pid), "outcome": "invalid", "detail": "missing meter_id"}); continue
            try:
                ts = parse_ts(str(item["ts"]))
            except Exception as e:
                conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                             (raw_text, f"bad timestamp: {e}", received_at)); conn.commit()
                outcomes.append({"packet_id": str(pid), "outcome": "invalid", "detail": f"bad timestamp: {e}"}); continue
            kw = item.get("kw"); kwh = item.get("kwh_total")
            try:
                kw_d = Decimal(str(kw)) if kw is not None and not isinstance(kw, bool) else None
                kwh_d = Decimal(str(kwh)) if kwh is not None and not isinstance(kwh, bool) else None
                if kw is not None and kw_d is None:
                    raise InvalidOperation("kw must be numeric or null")
                if kwh is not None and kwh_d is None:
                    raise InvalidOperation("kwh_total must be numeric or null")
                if kw_d is not None and not kw_d.is_finite():
                    raise InvalidOperation("kw must be finite")
                if kwh_d is not None and not kwh_d.is_finite():
                    raise InvalidOperation("kwh_total must be finite")
            except Exception as e:
                conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                             (raw_text, f"non-numeric reading: {e}", received_at)); conn.commit()
                outcomes.append({"packet_id": str(pid), "outcome": "invalid", "detail": f"non-numeric reading: {e}"}); continue
            c = canon(item)
            row = conn.execute("SELECT payload_canon FROM raw_packets WHERE packet_id=?", (str(pid),)).fetchone()
            if row is not None:
                if row["payload_canon"] == c:
                    outcome, detail = "duplicate", "same id + same payload"
                else:
                    outcome, detail = "conflict", "same id + DIFFERENT payload (first write wins)"
                conn.execute("INSERT INTO ingest_log (packet_id, outcome, detail, received_at) VALUES (?,?,?,?)",
                             (str(pid), outcome, detail, received_at)); conn.commit()
                outcomes.append({"packet_id": str(pid), "outcome": outcome, "detail": detail}); continue
            conn.execute(
                "INSERT INTO raw_packets (packet_id, meter_id, ts_utc, ts_epoch, kw, kwh_total, is_fault, payload, payload_canon, received_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (str(pid), str(item.get("meter_id")), iso(ts), int(ts.timestamp()),
                 str(kw_d) if kw_d is not None else None, str(kwh_d) if kwh_d is not None else None,
                 1 if is_fault(kw_d, kwh_d) else 0, raw_text, c, received_at))
            conn.execute("INSERT INTO ingest_log (packet_id, outcome, detail, received_at) VALUES (?,?,?,?)",
                         (str(pid), "stored", "", received_at)); conn.commit()
            outcomes.append({"packet_id": str(pid), "outcome": "stored", "detail": ""})
    return outcomes


# ---------------------------------------------------------------- derive (SD-03..08)

def _assignment_for(assignments, ts_epoch):
    for a in assignments:
        if a["valid_from_e"] <= ts_epoch and (a["valid_to_e"] is None or ts_epoch < a["valid_to_e"]):
            return a
    return None


def _band_for(t):
    h, m = t.hour, t.minute
    if (18, 0) <= (h, m) < (22, 0):
        return "Peak", Decimal("10.50")
    if (6, 0) <= (h, m) < (18, 0):
        return "Normal", Decimal("8.00")
    return "Off-Peak", Decimal("6.00")


def _shift_for(t):
    h, m = t.hour, t.minute
    if (6, 0) <= (h, m) < (14, 0):
        return "A", 0
    if (14, 0) <= (h, m) < (22, 0):
        return "B", 0
    return "C", (-1 if (h, m) < (6, 0) else 0)  # shift C attributed to the day it started


def _pieces(start, end):
    """Split [start,end] (UTC datetimes) at IST day/shift/ToD boundaries, pro rata by time."""
    cuts = []
    d0 = start.astimezone(IST).date() - timedelta(days=1)
    d1 = end.astimezone(IST).date() + timedelta(days=1)
    d = d0
    while d <= d1:
        for t in CUT_BOUNDARY_IST_TIMES:
            cut = datetime.combine(d, t, IST).astimezone(timezone.utc)
            if start < cut < end:
                cuts.append(cut)
        d += timedelta(days=1)
    pts = [start] + sorted(cuts) + [end]
    return list(zip(pts[:-1], pts[1:]))


def _classify(avg_kw, off_thr, idle_max):
    if avg_kw < off_thr:
        return "Off"
    if avg_kw <= idle_max:
        return "Idle"
    return "Cutting"


def rebuild(conn):
    """Full deterministic rebuild of derived tables from raw (pure function of raw+config)."""
    with LOCK:
        for tbl in ("energy_segments", "energy_intervals", "state_periods", "fault_events"):
            conn.execute(f"DELETE FROM {tbl}")  # derived, rebuildable (ADR-002)
        machines = {r["machine_id"]: r for r in conn.execute("SELECT * FROM machines")}
        assignments = {}
        for r in conn.execute("SELECT * FROM meter_assignments ORDER BY valid_from"):
            vf = datetime.fromisoformat(r["valid_from"].replace("Z", "+00:00"))
            vt = datetime.fromisoformat(r["valid_to"].replace("Z", "+00:00")) if r["valid_to"] else None
            assignments.setdefault(r["meter_id"], []).append({
                "id": r["id"], "machine_id": r["machine_id"],
                "valid_from_e": int(vf.timestamp()), "valid_to_e": int(vt.timestamp()) if vt else None,
            })
        for meter, assigns in assignments.items():
            packets = conn.execute(
                "SELECT * FROM raw_packets WHERE meter_id=? ORDER BY ts_epoch, id", (meter,)).fetchall()
            for a in assigns:  # never delta across assignments (SD-06)
                prev, faults_since = None, 0
                for p in packets:
                    if p["ts_epoch"] < a["valid_from_e"]:
                        continue
                    if a["valid_to_e"] is not None and p["ts_epoch"] >= a["valid_to_e"]:
                        break
                    if p["is_fault"]:
                        faults_since += 1
                        if p["kw"] is None:
                            kind = "kw_null"
                        elif Decimal(p["kw"]) < 0:
                            kind = "negative_kw"
                        else:
                            kind = "kwh_null"
                        conn.execute(
                            "INSERT INTO fault_events (meter_id, machine_id, ts_utc, ts_epoch, kind) VALUES (?,?,?,?,?)",
                            (meter, a["machine_id"], p["ts_utc"], p["ts_epoch"], kind))
                        continue
                    if prev is None:
                        prev, faults_since = p, 0  # first valid reading establishes the reference
                        continue
                    delta = Decimal(p["kwh_total"]) - Decimal(prev["kwh_total"])
                    flags = []
                    if delta < 0:  # odometer reset: delta = curr (SD-04)
                        delta = Decimal(p["kwh_total"])
                        flags.append("reset_start")
                    if faults_since:
                        flags.append("fault_span")  # next valid delta spans the fault gap
                    secs = p["ts_epoch"] - prev["ts_epoch"]
                    avg = (delta / (Decimal(secs) / Decimal(3600))).quantize(Q6) if secs > 0 else Decimal(0)
                    cur = conn.execute(
                        "INSERT INTO energy_intervals (machine_id, meter_id, assignment_id, ts_start, ts_start_epoch, ts_end, ts_end_epoch, kwh, avg_kw, flags)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (a["machine_id"], meter, a["id"], prev["ts_utc"], prev["ts_epoch"],
                         p["ts_utc"], p["ts_epoch"], str(delta.quantize(Q6)), str(avg), ",".join(flags)))
                    iv_id = cur.lastrowid
                    m = machines[a["machine_id"]]
                    state = _classify(avg, Decimal(m["off_threshold_kw"]), Decimal(m["idle_max_kw"]))
                    conn.execute(
                        "INSERT INTO state_periods (machine_id, ts_start, ts_start_epoch, ts_end, ts_end_epoch, state, low_confidence)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (a["machine_id"], prev["ts_utc"], prev["ts_epoch"], p["ts_utc"], p["ts_epoch"],
                         state, 1 if secs > 1800 else 0))  # low confidence if gap > 30 min (SD-13)
                    total_secs = Decimal(secs)
                    for s, e in _pieces(datetime.fromtimestamp(prev["ts_epoch"], timezone.utc),
                                        datetime.fromtimestamp(p["ts_epoch"], timezone.utc)):
                        pe = int(s.timestamp()); qe = int(e.timestamp())
                        piece_secs = Decimal(qe - pe)
                        t_ist = s.astimezone(IST)
                        band, rate = _band_for(t_ist.time())
                        shift, day_off = _shift_for(t_ist.time())
                        shift_date = (t_ist + timedelta(days=day_off)).date().isoformat()
                        pkwh = (Decimal(p["kwh_total"]) - Decimal(prev["kwh_total"]))
                        if "reset_start" in flags:
                            pkwh = Decimal(p["kwh_total"])
                        pkwh = (pkwh * piece_secs / total_secs).quantize(Q6)
                        cost = (pkwh * rate).quantize(Q6)
                        conn.execute(
                            "INSERT INTO energy_segments (interval_id, machine_id, ts_start, ts_start_epoch, ts_end, ts_end_epoch, kwh, band, rate, cost, shift, shift_date, idle, state)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (iv_id, a["machine_id"], s.strftime("%Y-%m-%dT%H:%M:%SZ"), pe,
                             e.strftime("%Y-%m-%dT%H:%M:%SZ"), qe, str(pkwh), band, str(rate), str(cost),
                             shift, shift_date, 1 if state == "Idle" else 0, state))
                    prev, faults_since = p, 0
        conn.commit()


# ---------------------------------------------------------------- alerts (SD-09/10/14)

def _ensure_alert(conn, machine_id, type_, first_seen, last_seen, fresh_cutoff, current_end=True):
    row = conn.execute(
        "SELECT * FROM alerts WHERE machine_id=? AND type=? AND status IN ('open','acknowledged')",
        (machine_id, type_)).fetchone()
    if row is not None:
        conn.execute("UPDATE alerts SET last_seen=? WHERE id=?", (last_seen, row["id"]))
        return
    # Only a run that reaches the latest reading is a live (page-able) condition; a run
    # already broken by a later reading is recorded as a historical incident (SD-10).
    fresh = bool(current_end) and last_seen >= fresh_cutoff
    if not fresh:
        dup = conn.execute(
            "SELECT id FROM alerts WHERE machine_id=? AND type=? AND source='incident'"
            " AND first_seen=? AND last_seen=?", (machine_id, type_, first_seen, last_seen)).fetchone()
        if dup is not None:
            return  # same historical incident already recorded (evaluate is not idempotent otherwise)
    delivered = 0
    if fresh:
        from .notifications import paging_suppressed
        delivered = 0 if paging_suppressed(conn) else 1
    cur = conn.execute(
        "INSERT INTO alerts (machine_id, type, first_seen, last_seen, status, source, created_at, delivered)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (machine_id, type_, first_seen, last_seen,
         "open" if fresh else "resolved", "live" if fresh else "incident", now_iso(), delivered))
    alert_id = cur.lastrowid
    conn.execute("INSERT INTO alert_events (alert_id, event, actor, rca_note, at) VALUES (?,?,?,?,?)",
                 (alert_id, "opened", "system", None, now_iso()))
    # per-user delivery flags at raise time (each supervisor controls their own paging)
    for u in conn.execute(
            "SELECT u.user_id, p.alerts_enabled, p.night_mode FROM users u"
            " LEFT JOIN user_prefs p ON p.user_id = u.user_id"
            " WHERE u.role IN ('supervisor','maintenance','it_admin')").fetchall():
        enabled = 1 if u["alerts_enabled"] is None else u["alerts_enabled"]
        night = 0 if u["night_mode"] is None else u["night_mode"]
        udelivered = 1 if (fresh and enabled == 1 and night == 0) else 0
        conn.execute(
            "INSERT OR REPLACE INTO alert_deliveries (alert_id, user_id, delivered, at) VALUES (?,?,?,?)",
            (alert_id, u["user_id"], udelivered, now_iso()))


def _resolve_live(conn, machine_id, type_, clear):
    """Resolve an open/acknowledged live alert once its condition has cleared."""
    if not clear:
        return
    row = conn.execute(
        "SELECT id FROM alerts WHERE machine_id=? AND type=? AND source='live'"
        " AND status IN ('open','acknowledged')", (machine_id, type_)).fetchone()
    if row is None:
        return
    conn.execute("UPDATE alerts SET status='resolved' WHERE id=?", (row["id"],))
    conn.execute("INSERT INTO alert_events (alert_id, event, actor, rca_note, at) VALUES (?,?,?,?,?)",
                 (row["id"], "resolved", "system", None, now_iso()))


def evaluate(conn):
    """Current-conditions alerting; historical windows become recorded incidents (SD-10)."""
    with LOCK:
        fresh_cutoff = iso(datetime.now(timezone.utc) - timedelta(hours=ALERT_RULES["freshness_hours"]))
        latest = conn.execute("SELECT MAX(ts_epoch) FROM raw_packets").fetchone()[0]
        ref = datetime.fromtimestamp(latest, timezone.utc) if latest else datetime.now(timezone.utc)
        # Alerts reflect data-relative "now", so replayed history stays historical (SD-10).
        data_cutoff = iso(ref - timedelta(hours=ALERT_RULES["freshness_hours"]))
        cutoff = data_cutoff if latest else fresh_cutoff
        machines = {r["machine_id"]: r for r in conn.execute("SELECT * FROM machines")}
        assignments = {}
        latest_by_machine = {}
        for r in conn.execute("SELECT * FROM meter_assignments ORDER BY valid_from"):
            vf = int(datetime.fromisoformat(r["valid_from"].replace("Z", "+00:00")).timestamp())
            vt = int(datetime.fromisoformat(r["valid_to"].replace("Z", "+00:00")).timestamp()) if r["valid_to"] else None
            assignments.setdefault(r["meter_id"], []).append(
                {"id": r["id"], "machine_id": r["machine_id"],
                 "valid_from_e": vf, "valid_to_e": vt})
        for meter, assigns in assignments.items():
            readings = [p for p in conn.execute(
                "SELECT * FROM raw_packets WHERE meter_id=? AND is_fault=0 ORDER BY ts_epoch", (meter,))
                if (a := _assignment_for(assigns, p["ts_epoch"]))]
            for p in readings:
                mid = _assignment_for(assigns, p["ts_epoch"])["machine_id"]
                cur = latest_by_machine.get(mid)
                if cur is None or p["ts_epoch"] > cur[0]:
                    latest_by_machine[mid] = (p["ts_epoch"], Decimal(p["kw"]))
            for a in assigns:
                rs = [p for p in readings if a["valid_from_e"] <= p["ts_epoch"] and (a["valid_to_e"] is None or p["ts_epoch"] < a["valid_to_e"])]
                if not rs:
                    continue
                m = machines[a["machine_id"]]
                rated = Decimal(m["rated_max_kw"])
                off_thr = Decimal(m["off_threshold_kw"]); idle_max = Decimal(m["idle_max_kw"])
                hyst = rated * ALERT_RULES["overload_hysteresis"]
                # Overload: sustained breach, readings at both ends, >= 60 s (SD-09)
                run = []
                for p in rs + [None]:
                    kw = Decimal(p["kw"]) if p is not None else None
                    if p is not None and kw > rated:
                        run.append(p); continue
                    if len(run) >= 2 and (run[-1]["ts_epoch"] - run[0]["ts_epoch"]) >= ALERT_RULES["overload_sustain_s"]:
                        _ensure_alert(conn, a["machine_id"], "overload", run[0]["ts_utc"], run[-1]["ts_utc"],
                                      cutoff, current_end=(p is None))
                    run = []
                # Idle > 15 min: consecutive readings in idle band (SD-14)
                run = []
                for p in rs + [None]:
                    kw = Decimal(p["kw"]) if p is not None else None
                    if p is not None and off_thr <= kw <= idle_max:
                        run.append(p); continue
                    if len(run) >= 2 and (run[-1]["ts_epoch"] - run[0]["ts_epoch"]) >= ALERT_RULES["idle_minutes"] * 60:
                        _ensure_alert(conn, a["machine_id"], "idle", run[0]["ts_utc"], run[-1]["ts_utc"],
                                      cutoff, current_end=(p is None))
                    run = []
            # Meter fault: N consecutive faults (SD-14)
            faults = list(conn.execute(
                "SELECT * FROM raw_packets WHERE meter_id=? AND is_fault=1 ORDER BY ts_epoch", (meter,)))
            run = []
            for p in faults + [None]:
                if p is not None:
                    run.append(p); continue
                if len(run) >= ALERT_RULES["fault_consecutive_n"]:
                    a = _assignment_for(assigns, run[0]["ts_epoch"])
                    mid = a["machine_id"] if a else None
                    if mid:
                        _ensure_alert(conn, mid, "meter_fault", run[0]["ts_utc"], run[-1]["ts_utc"],
                                      cutoff, current_end=(p is None))
                run = []
        # Resolve live alerts whose condition has cleared (data-relative latest reading).
        for mid, (_te, kw) in latest_by_machine.items():
            m = machines[mid]
            off_thr = Decimal(m["off_threshold_kw"]); idle_max = Decimal(m["idle_max_kw"])
            rated = Decimal(m["rated_max_kw"])
            hyst = rated * ALERT_RULES["overload_hysteresis"]
            _resolve_live(conn, mid, "idle", clear=(kw < off_thr or kw > idle_max))
            _resolve_live(conn, mid, "overload", clear=(kw <= hyst))
        # Trip: odometer reset on an active meter (SD-14). A reset from a swapped meter ID is
        # never a trip: EM-05B's first reading merely establishes a new reference (no delta).
        for iv in conn.execute("SELECT * FROM energy_intervals WHERE flags LIKE '%reset_start%'"):
            _ensure_alert(conn, iv["machine_id"], "trip", iv["ts_start"], iv["ts_end"], cutoff)
        conn.commit()
