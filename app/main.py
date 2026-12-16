"""FastAPI app: meter gateway API -> validate/normalize -> raw ingest -> derive -> serve.

Roles (per the brief's known plant facts): supervisor, maintenance, manager, it_admin.
"""
import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, HTTPException, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import db as dbm
from . import demo, pipeline, reports
from .db import connect, init_db, now_iso

conn = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global conn
    conn = connect()
    init_db(conn)
    if os.environ.get("SEED_DEMO") == "1" and conn.execute("SELECT COUNT(*) FROM raw_packets").fetchone()[0] == 0:
        demo.replay(conn, dbm)
    yield
    conn.close()


app = FastAPI(title="CNC Power & Energy Monitor", lifespan=lifespan)

# ------------------------------------------------------------------ auth (SD: roles)

ROLE_PERMS = {
    "supervisor":   {"view", "ack"},                 # Ramesh 1111, Anitha 2222
    "maintenance":  {"view", "ack", "correct"},      # Meenakshi 3333
    "manager":      {"view", "audit"},               # Kavitha 4444
    "it_admin":     {"view", "ack", "correct", "audit", "replay"},  # Prakash 5555
}


def current_user(request: Request):
    uid = request.headers.get("X-User-Id")
    if not uid:
        raise HTTPException(401, "missing X-User-Id (use POST /login first)")
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    if row is None:
        raise HTTPException(401, f"unknown user {uid}")
    return {"user_id": row["user_id"], "name": row["name"], "role": row["role"],
            "perms": ROLE_PERMS[row["role"]]}


def require(perm: str):
    def dep(user=Depends(current_user)):
        if perm not in user["perms"]:
            raise HTTPException(403, f"role '{user['role']}' lacks '{perm}'")
        return user
    return dep


class Login(BaseModel):
    user_id: str


@app.post("/login")
def login(body: Login):
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (body.user_id,)).fetchone()
    if row is None:
        raise HTTPException(401, "unknown user id")
    return {"user_id": row["user_id"], "name": row["name"], "role": row["role"],
            "perms": ROLE_PERMS[row["role"]]}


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
    for m in conn.execute("SELECT * FROM machines ORDER BY machine_id"):
        sp = conn.execute(
            "SELECT * FROM state_periods WHERE machine_id=? ORDER BY ts_end_epoch DESC LIMIT 1",
            (m["machine_id"],)).fetchone()
        last = None
        for a in conn.execute("SELECT meter_id FROM meter_assignments WHERE machine_id=?", (m["machine_id"],)):
            r = conn.execute(
                "SELECT ts_utc, kw, is_fault FROM raw_packets WHERE meter_id=? ORDER BY ts_epoch DESC LIMIT 1",
                (a["meter_id"],)).fetchone()
            if r and (last is None or r["ts_utc"] > last["ts_utc"]):
                last = r
        ms.append({"machine_id": m["machine_id"], "cell": m["cell"], "type": m["type"],
                   "rated_max_kw": m["rated_max_kw"],
                   "state": sp["state"] if sp else "No data",
                   "low_confidence": bool(sp["low_confidence"]) if sp else None,
                   "window": f'{sp["ts_start"]} -> {sp["ts_end"]}' if sp else None,
                   "last_reading": {"ts": last["ts_utc"], "kw": last["kw"], "fault": bool(last["is_fault"])} if last else None})
    return {"machines": ms}


@app.get("/alerts")
def alerts(user=Depends(require("view"))):
    def shape(r):
        ev = conn.execute("SELECT * FROM alert_events WHERE alert_id=? ORDER BY id", (r["id"],)).fetchall()
        return {"id": r["id"], "machine_id": r["machine_id"], "type": r["type"],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                "status": r["status"], "source": r["source"],
                "events": [{"event": e["event"], "actor": e["actor"], "rca_note": e["rca_note"], "at": e["at"]} for e in ev]}
    live = [shape(r) for r in conn.execute(
        "SELECT * FROM alerts WHERE source='live' ORDER BY created_at DESC")]
    incidents = [shape(r) for r in conn.execute(
        "SELECT * FROM alerts WHERE source='incident' ORDER BY last_seen DESC")]
    return {"inbox": live, "historical_incidents": incidents}


class Ack(BaseModel):
    rca_note: str = ""
    user_id: str


@app.post("/alerts/{alert_id}/ack")
def ack(alert_id: int, body: Ack, user=Depends(require("ack"))):
    row = conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "alert not found")
    conn.execute("UPDATE alerts SET status='acknowledged' WHERE id=?", (alert_id,))
    conn.execute("INSERT INTO alert_events (alert_id, event, actor, rca_note, at) VALUES (?,?,?,?,?)",
                 (alert_id, "acked", body.user_id or user["user_id"], body.rca_note, now_iso()))
    dbm.audit(conn, body.user_id or user["user_id"], "alert_ack", f"alert {alert_id}")
    return {"ok": True}


class Correction(BaseModel):
    machine_id: str
    ts: str | None = None
    kwh_delta: str
    reason: str
    user_id: str


@app.post("/corrections")
def corrections(body: Correction, user=Depends(require("correct"))):
    ts = pipeline.parse_ts(body.ts) if body.ts else None
    ts_epoch = int(ts.timestamp()) if ts else None
    conn.execute(
        "INSERT INTO corrections (machine_id, ts_utc, ts_epoch, kwh_delta, reason, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (body.machine_id, pipeline.iso(ts) if ts else None, ts_epoch,
         str(body.kwh_delta), body.reason, body.user_id or user["user_id"], now_iso()))
    dbm.audit(conn, body.user_id or user["user_id"], "correction",
              f'{body.machine_id} {body.kwh_delta} kWh: {body.reason}')
    return {"ok": True}


@app.get("/reports/shift")
def report_shift(date: str, shift: str, user=Depends(require("view"))):
    return reports.shift_report(conn, date, shift)


@app.get("/reports/top-wasters")
def report_top(date: str = None, shift: str = None, week: str = None, user=Depends(require("view"))):
    return {"top_wasters": reports.top_wasters(conn, date, shift, week)}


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
