"""Alert delivery prefs, suppression and the "while you were away" digest email.

Composio adapter: set COMPOSIO_API_KEY + COMPOSIO_CONNECTED_ACCOUNT_ID (and optionally
COMPOSIO_EMAIL_TOOL, default GMAIL_SEND_EMAIL) to deliver via Composio's email tool.
Without credentials the email is stored as a queued placeholder and logged in
notification_log + audit_log (LAN-only slice; no cloud push is required to run).
"""
import json
import os
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal

from .config import IST

Q4 = Decimal("0.0001")


def paging_suppressed(conn) -> bool:
    """Paging is suppressed when no supervisor has an active (alerts on & not night) channel."""
    rows = conn.execute(
        "SELECT p.alerts_enabled, p.night_mode FROM users u"
        " LEFT JOIN user_prefs p ON p.user_id = u.user_id WHERE u.role='supervisor'").fetchall()
    if not rows:
        return False
    for r in rows:
        enabled = 1 if r["alerts_enabled"] is None else r["alerts_enabled"]
        night = 0 if r["night_mode"] is None else r["night_mode"]
        if enabled == 1 and night == 0:
            return False
    return True


def ensure_prefs(conn, user_id):
    row = conn.execute("SELECT * FROM user_prefs WHERE user_id=?", (user_id,)).fetchone()
    if row is not None:
        return row
    u = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if u is None:
        return None
    email = u["email"] or f"{u['name'].lower()}@cnc.com"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO user_prefs (user_id, alerts_enabled, night_mode, email, suppressed_since, updated_at)"
        " VALUES (?,1,0,?,NULL,?)", (user_id, email, now))
    conn.commit()
    return conn.execute("SELECT * FROM user_prefs WHERE user_id=?", (user_id,)).fetchone()


def _fmt_local(ts_iso: str) -> str:
    try:
        dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00")).astimezone(IST)
        return dt.strftime("%Y-%m-%d %H:%M IST")
    except Exception:
        return ts_iso


def build_digest(conn, since_iso: str, until_iso: str, user_id: str | None = None) -> dict:
    """Complete report of what happened while alerts were suppressed (or on demand)."""
    until_iso = until_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    since_iso = since_iso or until_iso
    since_e = int(datetime.fromisoformat(since_iso.replace("Z", "+00:00")).timestamp())
    until_e = int(datetime.fromisoformat(until_iso.replace("Z", "+00:00")).timestamp())

    # live alerts *raised* during the suppressed window. Per-user delivery flags avoid
    # same-second ambiguity: delivered=0 means this user was not paged when it was raised.
    if user_id:
        alerts = [dict(r) for r in conn.execute(
            "SELECT a.* FROM alerts a JOIN alert_deliveries d"
            " ON d.alert_id = a.id AND d.user_id = ?"
            " WHERE a.source='live' AND d.delivered = 0"
            " AND a.created_at >= ? AND a.created_at <= ? ORDER BY a.created_at",
            (user_id, since_iso, until_iso))]
    else:
        alerts = [dict(r) for r in conn.execute(
            "SELECT * FROM alerts WHERE source='live' AND created_at >= ? AND created_at <= ? ORDER BY created_at",
            (since_iso, until_iso))]

    segs = conn.execute(
        "SELECT * FROM energy_segments WHERE ts_start_epoch < ? AND ts_end_epoch > ?",
        (until_e, since_e)).fetchall()
    # pro-rate segments that only partially overlap the window (no over-counting)
    kwh = cost = idle_kwh = idle_cost = Decimal(0)
    for s in segs:
        dur = int(s["ts_end_epoch"]) - int(s["ts_start_epoch"])
        ov0 = max(int(s["ts_start_epoch"]), since_e)
        ov1 = min(int(s["ts_end_epoch"]), until_e)
        if dur <= 0 or ov1 <= ov0:
            continue
        frac = Decimal(ov1 - ov0) / Decimal(dur)
        sk = Decimal(s["kwh"]) * frac
        sc = Decimal(s["cost"]) * frac
        kwh += sk; cost += sc
        if s["idle"]:
            idle_kwh += sk; idle_cost += sc

    by_type: dict = {}
    for a in alerts:
        by_type[a["type"]] = by_type.get(a["type"], 0) + 1

    # current state per machine from derived state_periods
    machines = []
    for m in conn.execute("SELECT * FROM machines ORDER BY machine_id"):
        sp = conn.execute(
            "SELECT * FROM state_periods WHERE machine_id=? ORDER BY ts_end_epoch DESC LIMIT 1",
            (m["machine_id"],)).fetchone()
        machines.append({"machine_id": m["machine_id"], "cell": m["cell"],
                         "state": sp["state"] if sp else "No data",
                         "low_confidence": bool(sp["low_confidence"]) if sp else None})

    counts = {}
    for m in machines:
        counts[m["state"]] = counts.get(m["state"], 0) + 1

    lines = []
    lines.append(f"CNC Power Monitor — Unit-2 report")
    lines.append(f"Window: {_fmt_local(since_iso)} → {_fmt_local(until_iso)}")
    lines.append("")
    lines.append(f"Alerts recorded while paused: {len(alerts)}")
    if by_type:
        lines.append("  By type: " + ", ".join(f"{k}={v}" for k, v in sorted(by_type.items())))
        for a in alerts:
            lines.append(f"  - [{a['type']}] {a['machine_id']} first={_fmt_local(a['first_seen'])}"
                         f" last={_fmt_local(a['last_seen'])} status={a['status']}")
    else:
        lines.append("  (none)")
    lines.append("")
    lines.append(f"Energy in window: {kwh.quantize(Q4)} kWh / Rs {cost.quantize(Q4)}")
    lines.append(f"Idle waste in window: {idle_kwh.quantize(Q4)} kWh / Rs {idle_cost.quantize(Q4)}")
    lines.append("")
    lines.append("Machine states now: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    for m in machines:
        if m["state"] != "No data":
            lines.append(f"  - {m['machine_id']} ({m['cell']}): {m['state']}"
                         + (" [low confidence >30 min gap]" if m["low_confidence"] else ""))
    body = "\n".join(lines)

    return {
        "since": since_iso, "until": until_iso, "alerts": alerts, "alert_count": len(alerts),
        "by_type": by_type,
        "energy": {"kwh": str(kwh.quantize(Q4)), "cost": str(cost.quantize(Q4))},
        "idle_waste": {"kwh": str(idle_kwh.quantize(Q4)), "cost": str(idle_cost.quantize(Q4))},
        "machine_states": machines,
        "text": body,
    }


def _send_via_composio(to_email: str, subject: str, body: str):
    api_key = os.environ.get("COMPOSIO_API_KEY")
    account_id = os.environ.get("COMPOSIO_CONNECTED_ACCOUNT_ID")
    if not (api_key and account_id):
        return "queued", "Composio not configured (placeholder email); set COMPOSIO_API_KEY and COMPOSIO_CONNECTED_ACCOUNT_ID to deliver"
    tool = os.environ.get("COMPOSIO_EMAIL_TOOL", "GMAIL_SEND_EMAIL")
    url = f"https://backend.composio.dev/api/v3/tools/execute/{tool}"
    payload = json.dumps({
        "connected_account_id": account_id,
        "arguments": {"recipient_email": to_email, "subject": subject, "body": body},
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "x-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return "sent", r.read().decode("utf-8", "replace")[:500]
    except Exception as e:  # never crash the toggle because email failed
        return "failed", str(e)[:500]


def deliver_email(conn, user_id: str, kind: str, subject: str, body: str,
                  detail_extra: str = "", period_key: str | None = None,
                  actor: str = "system") -> dict:
    """Send one email via Composio (or queue as placeholder) and log it."""
    prefs = ensure_prefs(conn, user_id)
    to_email = (prefs["email"] if prefs else None) or "placeholder@cnc.com"
    status, detail = _send_via_composio(to_email, subject, body)
    if detail_extra:
        detail = f"{detail_extra} | {detail}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = conn.execute(
        "INSERT INTO notification_log (user_id, kind, subject, body, channel, status, detail, created_at, period_key)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (user_id, kind, subject, body, "composio_email", status, detail, now, period_key))
    conn.execute("INSERT INTO audit_log (at, actor, action, detail) VALUES (?,?,?,?)",
                 (now, actor, "email_delivered",
                  f"kind={kind} to={to_email} status={status} period={period_key or '-'}"))
    conn.commit()
    return {"notification_id": cur.lastrowid, "kind": kind, "to": to_email,
            "status": status, "detail": detail, "subject": subject}


def already_sent(conn, kind: str, period_key: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM notification_log WHERE kind=? AND period_key=? LIMIT 1",
        (kind, period_key)).fetchone() is not None


def send_digest(conn, user_id: str, kind: str, since_iso: str, until_iso: str | None):
    digest = build_digest(conn, since_iso, until_iso, user_id)
    subject = {
        "alerts_re_enabled": "Unit-2 Power Monitor — report while alerts were OFF",
        "night_mode_off": "Good morning — Unit-2 report while night mode was ON",
        "on_demand": "Unit-2 Power Monitor — summary report",
    }.get(kind, "Unit-2 Power Monitor — report")
    sent = deliver_email(conn, user_id, kind, subject, digest["text"], actor=user_id)
    sent["digest"] = digest
    return sent
