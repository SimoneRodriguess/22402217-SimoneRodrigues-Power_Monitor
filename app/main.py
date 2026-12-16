"""FastAPI app: meter gateway API -> validate/normalize -> raw ingest -> derive -> serve.

Roles (per the brief's known plant facts): supervisor, maintenance, manager, it_admin.
"""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import FastAPI, Request, Response, HTTPException, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import db as dbm
from . import demo, manager_reports, notifications, pipeline, reports
from .config import ALERT_RULES
from .db import ConnProxy, connect, init_db, now_iso

conn = None


async def _scheduler_loop():
    """Every 30 s: deliver the latest completed shift report + previous week's top 3."""
    while True:
        try:
            manager_reports.tick_scheduler(conn)
        except Exception as e:  # scheduler must never crash the app
            print("scheduler error:", e)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global conn
    conn = ConnProxy()
    init_db(conn)
    if os.environ.get("SEED_DEMO") == "1" and conn.execute("SELECT COUNT(*) FROM raw_packets").fetchone()[0] == 0:
        demo.replay(conn, dbm)
    task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        task.cancel()
        conn.close()


app = FastAPI(title="CNC Power & Energy Monitor", lifespan=lifespan)

# ------------------------------------------------------------------ auth (SD: roles)

ROLE_PERMS = {
    "supervisor":   {"view", "ack"},                 # Ramesh, Anitha
    "maintenance":  {"view", "ack", "correct", "reports", "maintenance", "audit"},  # Meenakshi
    "manager":      {"view", "reports", "audit"},    # Kavitha
    "it_admin":     {"view", "ack", "correct", "reports", "maintenance", "audit", "admin", "replay"},  # Prakash
}


def current_user(request: Request):
    uid = request.headers.get("X-User-Id")
    if not uid:
        raise HTTPException(401, "missing X-User-Id (use POST /login first)")
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    if row is None:
        raise HTTPException(401, f"unknown user {uid}")
    return {"user_id": row["user_id"], "name": row["name"], "role": row["role"],
            "email": row["email"], "perms": ROLE_PERMS[row["role"]]}


def require(perm: str):
    def dep(user=Depends(current_user)):
        if perm not in user["perms"]:
            raise HTTPException(403, f"role '{user['role']}' lacks '{perm}'")
        return user
    return dep


class Login(BaseModel):
    email: str = ""
    password: str = ""
    user_id: str = ""  # legacy/dev fallback


@app.post("/login")
def login(body: Login):
    row = None
    if body.email:
        row = conn.execute("SELECT * FROM users WHERE lower(email)=lower(?)",
                           (body.email.strip(),)).fetchone()
        if row is None or (row["password"] or "") != body.password:
            raise HTTPException(401, "invalid email or password")
    elif body.user_id:
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (body.user_id,)).fetchone()
        if row is None:
            raise HTTPException(401, "unknown user id")
    else:
        raise HTTPException(401, "email and password required")
    return {"user_id": row["user_id"], "name": row["name"], "role": row["role"],
            "email": row["email"], "perms": ROLE_PERMS[row["role"]]}


# ------------------------------------------------------------------ gateway ingest

@app.post("/ingest")
async def ingest(request: Request):
    """Gateway push: single packet or array. Verbatim payload stored; never mutated."""
    raw = await request.body()
    received = now_iso()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as e:
        conn.execute("INSERT INTO quarantine (payload, reason, received_at) VALUES (?,?,?)",
                     (raw.decode("utf-8", "replace"), f"unparseable JSON: {e}", received))
        conn.commit()
        return {"outcomes": [{"outcome": "invalid", "detail": f"unparseable JSON: {e}"}]}
    items = parsed if isinstance(parsed, list) else [parsed]
    texts = [json.dumps(i) for i in items]
    outcomes = pipeline.ingest_items(conn, items, texts, received)
    pipeline.rebuild(conn)
    pipeline.evaluate(conn)
    return {"outcomes": outcomes}


@app.post("/demo/replay")
def demo_replay(user=Depends(require("replay"))):
    out = demo.replay(conn, dbm)
    return out


# ------------------------------------------------------------------ views

@app.get("/machines")
def machines(user=Depends(require("view"))):
    ms = []
    latest_e = conn.execute("SELECT MAX(ts_epoch) FROM raw_packets").fetchone()[0]
    for m in conn.execute("SELECT * FROM machines ORDER BY machine_id"):
        sp = conn.execute(
            "SELECT * FROM state_periods WHERE machine_id=? ORDER BY ts_end_epoch DESC LIMIT 1",
            (m["machine_id"],)).fetchone()
        last = None
        for a in conn.execute("SELECT meter_id FROM meter_assignments WHERE machine_id=?", (m["machine_id"],)):
            r = conn.execute(
                "SELECT ts_utc, ts_epoch, kw, is_fault FROM raw_packets WHERE meter_id=? ORDER BY ts_epoch DESC LIMIT 1",
                (a["meter_id"],)).fetchone()
            if r and (last is None or r["ts_utc"] > last["ts_utc"]):
                last = r
        stale = bool(last is not None and latest_e is not None
                     and (latest_e - last["ts_epoch"]) > ALERT_RULES["freshness_hours"] * 3600)
        ms.append({"machine_id": m["machine_id"], "cell": m["cell"], "type": m["type"],
                   "rated_max_kw": m["rated_max_kw"],
                   "state": sp["state"] if sp else "No data",
                   "low_confidence": bool(sp["low_confidence"]) if sp else None,
                   "window": f'{sp["ts_start"]} -> {sp["ts_end"]}' if sp else None,
                   "stale": stale,
                   "last_reading": {"ts": last["ts_utc"], "kw": last["kw"], "fault": bool(last["is_fault"])} if last else None})
    return {"machines": ms}


@app.get("/alerts")
def alerts(user=Depends(require("view"))):
    def shape(r):
        ev = conn.execute("SELECT * FROM alert_events WHERE alert_id=? ORDER BY id", (r["id"],)).fetchall()
        d = conn.execute("SELECT delivered FROM alert_deliveries WHERE alert_id=? AND user_id=?",
                         (r["id"], user["user_id"])).fetchone()
        delivered = bool(d["delivered"]) if d is not None else bool(r["delivered"])
        return {"id": r["id"], "machine_id": r["machine_id"], "type": r["type"],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                "status": r["status"], "source": r["source"],
                "delivered": delivered,
                "rca_note": r["rca_note"],
                "events": [{"event": e["event"], "actor": e["actor"], "rca_note": e["rca_note"], "at": e["at"]} for e in ev]}
    live = [shape(r) for r in conn.execute(
        "SELECT * FROM alerts WHERE source='live' ORDER BY created_at DESC")]
    incidents = [shape(r) for r in conn.execute(
        "SELECT * FROM alerts WHERE source='incident' ORDER BY last_seen DESC")]
    return {"inbox": live, "historical_incidents": incidents}


class Ack(BaseModel):
    rca_note: str = ""
    user_id: str = ""


@app.post("/alerts/{alert_id}/ack")
def ack(alert_id: int, body: Ack, user=Depends(require("ack"))):
    row = conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "alert not found")
    actor = user["user_id"]
    conn.execute("UPDATE alerts SET status='acknowledged', rca_note=? WHERE id=?",
                 (body.rca_note, alert_id))
    conn.execute("INSERT INTO alert_events (alert_id, event, actor, rca_note, at) VALUES (?,?,?,?,?)",
                 (alert_id, "acked", actor, body.rca_note, now_iso()))
    dbm.audit(conn, actor, "alert_ack", f"alert {alert_id} rca={body.rca_note!r}")
    return {"ok": True, "alert_id": alert_id, "acked_by": actor, "rca_note": body.rca_note}


# ------------------------------------------------------------------ alert prefs (Ramesh)

def _prefs_dict(p) -> dict:
    return {"user_id": p["user_id"], "alerts_enabled": bool(p["alerts_enabled"]),
            "night_mode": bool(p["night_mode"]), "email": p["email"],
            "suppressed_since": p["suppressed_since"], "updated_at": p["updated_at"]}


class PrefsUpdate(BaseModel):
    alerts_enabled: bool | None = None
    night_mode: bool | None = None
    email: str | None = None


@app.get("/me/prefs")
def get_prefs(user=Depends(current_user)):
    p = notifications.ensure_prefs(conn, user["user_id"])
    return _prefs_dict(p)


@app.put("/me/prefs")
def put_prefs(body: PrefsUpdate, user=Depends(current_user)):
    p = notifications.ensure_prefs(conn, user["user_id"])
    old_enabled, old_night = bool(p["alerts_enabled"]), bool(p["night_mode"])
    new_enabled = old_enabled if body.alerts_enabled is None else body.alerts_enabled
    new_night = old_night if body.night_mode is None else body.night_mode
    email = p["email"] if body.email is None else body.email
    was_suppressed = (not old_enabled) or old_night
    now_suppressed = (not new_enabled) or new_night
    now = now_iso()
    suppressed_since = p["suppressed_since"]
    digest = None
    if not was_suppressed and now_suppressed:
        suppressed_since = now
    elif was_suppressed and not now_suppressed:
        since = suppressed_since or now
        kind = "night_mode_off" if (old_night and not new_night and new_enabled) else "alerts_re_enabled"
        digest = notifications.send_digest(conn, user["user_id"], kind, since, now)
        suppressed_since = None
    conn.execute(
        "UPDATE user_prefs SET alerts_enabled=?, night_mode=?, email=?, suppressed_since=?, updated_at=?"
        " WHERE user_id=?",
        (1 if new_enabled else 0, 1 if new_night else 0, email, suppressed_since, now, user["user_id"]))
    conn.commit()
    dbm.audit(conn, user["user_id"], "prefs_update",
              f"alerts_enabled={new_enabled} night_mode={new_night} email={email}")
    fresh = conn.execute("SELECT * FROM user_prefs WHERE user_id=?", (user["user_id"],)).fetchone()
    return {"prefs": _prefs_dict(fresh), "digest": digest}


@app.post("/me/digest")
def manual_digest(user=Depends(current_user)):
    """Send a report for the suppressed window (or last 24h if alerts are active)."""
    from datetime import datetime, timedelta, timezone
    p = notifications.ensure_prefs(conn, user["user_id"])
    now = datetime.now(timezone.utc)
    since = p["suppressed_since"] or (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return notifications.send_digest(conn, user["user_id"], "on_demand", since, now.strftime("%Y-%m-%dT%H:%M:%SZ"))


@app.get("/me/notifications")
def my_notifications(user=Depends(current_user)):
    rows = conn.execute(
        "SELECT * FROM notification_log WHERE user_id=? ORDER BY id DESC LIMIT 20",
        (user["user_id"],)).fetchall()
    return {"notifications": [dict(r) for r in rows]}


class Correction(BaseModel):
    machine_id: str
    ts: str | None = None
    kwh_delta: str
    reason: str
    user_id: str = ""


@app.post("/corrections")
def corrections(body: Correction, user=Depends(require("correct"))):
    try:
        delta = Decimal(body.kwh_delta)
    except InvalidOperation:
        raise HTTPException(400, "kwh_delta must be a number")
    if not body.reason.strip():
        raise HTTPException(400, "reason is required")
    ts = pipeline.parse_ts(body.ts) if body.ts else datetime.now(timezone.utc)
    ts_epoch = int(ts.timestamp())
    actor = user["user_id"]
    conn.execute(
        "INSERT INTO corrections (machine_id, ts_utc, ts_epoch, kwh_delta, reason, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (body.machine_id, pipeline.iso(ts), ts_epoch,
         str(delta), body.reason.strip(), actor, now_iso()))
    dbm.audit(conn, actor, "correction",
              f'{body.machine_id} {delta} kWh: {body.reason}')
    return {"ok": True}


@app.post("/corrections/{corr_id}/void")
def void_correction(corr_id: int, user=Depends(require("correct"))):
    """Void a correction by appending an exact reversing row (never deletes)."""
    orig = conn.execute("SELECT * FROM corrections WHERE id=?", (corr_id,)).fetchone()
    if orig is None:
        raise HTTPException(404, "correction not found")
    if orig["reverses_id"] is not None:
        raise HTTPException(400, "a reversing entry cannot be voided")
    if conn.execute("SELECT 1 FROM corrections WHERE reverses_id=?", (corr_id,)).fetchone():
        raise HTTPException(400, "correction already voided")
    delta = -Decimal(orig["kwh_delta"])
    actor = user["user_id"]
    conn.execute(
        "INSERT INTO corrections (machine_id, ts_utc, ts_epoch, kwh_delta, reason, actor, created_at, reverses_id)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (orig["machine_id"], orig["ts_utc"], orig["ts_epoch"], str(delta),
         f"reversing entry (void correction #{corr_id})", actor, now_iso(), corr_id))
    dbm.audit(conn, actor, "correction_void", f"correction #{corr_id} reversed by {delta} kWh")
    return {"ok": True, "reverses_id": corr_id}


@app.get("/reports/shift")
def report_shift(date: str, shift: str, user=Depends(require("reports"))):
    if shift not in ("A", "B", "C"):
        raise HTTPException(400, "shift must be A, B or C")
    try:
        return reports.shift_report(conn, date, shift)
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")


@app.get("/reports/top-wasters")
def report_top(date: str = None, shift: str = None, week: str = None, user=Depends(require("reports"))):
    try:
        return {"top_wasters": reports.top_wasters(conn, date, shift, week)}
    except ValueError:
        raise HTTPException(400, "week must be YYYY-Www")


class ShiftEmail(BaseModel):
    date: str
    shift: str


class WeeklyEmail(BaseModel):
    week: str | None = None


@app.post("/manager/email-shift")
def manager_email_shift(body: ShiftEmail, user=Depends(require("reports"))):
    """Force-send the end-of-shift report email to the plant manager (Kavitha)."""
    try:
        return manager_reports.send_shift_report(conn, body.date, body.shift, actor=user["user_id"])
    except Exception as e:
        raise HTTPException(400, f"could not send shift report: {e}")


@app.post("/manager/email-weekly")
def manager_email_weekly(body: WeeklyEmail, user=Depends(require("reports"))):
    """Force-send the weekly top-3 wasters email for an ISO week (default: previous week)."""
    from datetime import datetime
    from .config import IST
    week = body.week or manager_reports.previous_iso_week(datetime.now(IST))
    try:
        return manager_reports.send_weekly_top3(conn, week, actor=user["user_id"])
    except Exception as e:
        raise HTTPException(400, f"could not send weekly report: {e}")


# ------------------------------------------------------------------ maintenance views

@app.get("/faults")
def faults(user=Depends(require("maintenance"))):
    evs = [dict(r) for r in conn.execute(
        "SELECT * FROM fault_events ORDER BY ts_epoch DESC LIMIT 200")]
    by_meter = [dict(r) for r in conn.execute(
        "SELECT meter_id, machine_id, COUNT(*) AS count FROM fault_events"
        " GROUP BY meter_id, machine_id ORDER BY meter_id")]
    raw = [dict(r) for r in conn.execute(
        "SELECT packet_id, meter_id, ts_utc, kw, kwh_total FROM raw_packets WHERE is_fault=1"
        " ORDER BY ts_epoch DESC LIMIT 100")]
    return {"by_meter": by_meter, "fault_packets": raw, "events": evs}


@app.get("/assignments")
def assignments(user=Depends(require("maintenance"))):
    rows = conn.execute(
        "SELECT a.*, m.machine_id AS machine FROM meter_assignments a"
        " JOIN machines m ON m.machine_id = a.machine_id ORDER BY m.machine_id, a.valid_from").fetchall()
    return {"assignments": [dict(r) for r in rows]}


@app.get("/admin/overview")
def admin_overview(user=Depends(require("admin"))):
    raw_count = conn.execute("SELECT COUNT(*) FROM raw_packets").fetchone()[0]
    latest = conn.execute("SELECT MAX(ts_utc) FROM raw_packets").fetchone()[0]
    outcomes = {r["outcome"]: r["n"] for r in conn.execute(
        "SELECT outcome, COUNT(*) n FROM ingest_log GROUP BY outcome")}
    users = [dict(r) for r in conn.execute(
        "SELECT user_id, name, role, email FROM users ORDER BY user_id")]
    for u in users:
        u["perms"] = sorted(ROLE_PERMS[u["role"]])
    return {"health": {"status": "ok", "raw_packets": raw_count, "latest_packet_utc": latest,
                       "data_freshness_hours": ALERT_RULES["freshness_hours"]},
            "ingest_outcomes": outcomes,
            "quarantine_count": conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0],
            "alerts_count": conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
            "users": users}


@app.get("/audit")
def audit_view(user=Depends(require("audit"))):
    return {
        "ingest_log": [dict(r) for r in conn.execute(
            "SELECT * FROM ingest_log ORDER BY id DESC LIMIT 100")],
        "quarantine": [dict(r) for r in conn.execute(
            "SELECT * FROM quarantine ORDER BY id DESC LIMIT 50")],
        "corrections": [dict(r) for r in conn.execute(
            "SELECT * FROM corrections ORDER BY id DESC LIMIT 50")],
        "audit_log": [dict(r) for r in conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT 50")],
    }


@app.get("/health")
def health():
    n = conn.execute("SELECT COUNT(*) FROM raw_packets").fetchone()[0]
    return {"status": "ok", "raw_packets": n}


@app.get("/")
def index():
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "static", "index.html"))
