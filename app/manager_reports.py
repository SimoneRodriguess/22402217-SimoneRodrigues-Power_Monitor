"""Plant Manager (Kavitha) scheduled emails: end-of-shift report + weekly top-3 wasters.

Delivered through the Composio adapter (notifications.deliver_email) — queued placeholder
when no Composio key is configured. Scheduler tick runs in the FastAPI lifespan and is
idempotent per shift/week via notification_log.period_key.
"""
from datetime import date as _date, datetime, time as _time, timedelta, timezone
from decimal import Decimal

from . import notifications, reports
from .config import IST

Q4 = Decimal("0.0001")


def manager_user_id(conn):
    row = conn.execute("SELECT user_id FROM users WHERE role='manager' ORDER BY user_id LIMIT 1").fetchone()
    return row["user_id"] if row else None


def _scope(conn):
    return manager_user_id(conn) or list(conn.execute("SELECT user_id FROM users"))[0]["user_id"]


def build_shift_email(conn, date: str, shift: str) -> dict:
    rep = reports.shift_report(conn, date, shift)
    machines = rep["machines"]
    total_kwh = sum((Decimal(m["kwh"]) for m in machines), Decimal(0))
    total_cost = sum((Decimal(m["cost"]) for m in machines), Decimal(0))
    idle_kwh = sum((Decimal(m["idle_kwh"]) for m in machines), Decimal(0))
    idle_cost = sum((Decimal(m["idle_cost"]) for m in machines), Decimal(0))
    bands: dict = {}
    for m in machines:
        for b, v in m["bands"].items():
            a = bands.setdefault(b, [Decimal(0), Decimal(0)])
            a[0] += Decimal(v["kwh"]); a[1] += Decimal(v["cost"])
    top3 = reports.top_wasters(conn, date, shift)
    lines = [
        f"Unit-2 CNC Power & Energy — Shift {shift} report ({date})",
        f"Shifts IST · tariff bands Peak 18–22 ₹10.50, Normal 06–18 ₹8.00, Off-Peak 22–06 ₹6.00",
        "",
        f"TOTAL: {total_kwh.quantize(Q4)} kWh | Rs {total_cost.quantize(Q4)}",
        f"IDLE WASTE: {idle_kwh.quantize(Q4)} kWh | Rs {idle_cost.quantize(Q4)}",
        "",
        "By Time-of-Day band:",
    ]
    if bands:
        for b in ("Peak", "Normal", "Off-Peak"):
            if b in bands:
                v = bands[b]
                lines.append(f"  {b}: {v[0].quantize(Q4)} kWh | Rs {v[1].quantize(Q4)}")
    else:
        lines.append("  (no metered energy in this shift)")
    lines.append("")
    lines.append("By cell:")
    for c, v in rep["cells"].items():
        lines.append(f"  {c}: {v['kwh']} kWh | Rs {v['cost']} | idle Rs {v['idle_cost']}")
    lines.append("")
    lines.append("Per machine:")
    for m in machines:
        cov = m["coverage"]["coverage_pct"] if m["coverage"] else "—"
        gap = "; ".join(m["gaps"]) if m["gaps"] else "—"
        lines.append(f"  {m['machine_id']} ({m['type']}, {m['cell']}): {m['kwh']} kWh | "
                     f"Rs {m['cost']} | idle {m['idle_kwh']} kWh / Rs {m['idle_cost']} | "
                     f"coverage {cov}% | gaps {gap}")
    lines.append("")
    lines.append("Top 3 idle-energy wasters (idle waste = kWh burned while idle):")
    if top3:
        for i, t in enumerate(top3, 1):
            lines.append(f"  {i}. {t['machine_id']} — {t['idle_kwh']} kWh / Rs {t['idle_cost']}")
    else:
        lines.append("  (no idle waste recorded in this shift)")
    return {"subject": f"Unit-2 Shift {shift} report — {date}",
            "text": "\n".join(lines), "shift": shift, "date": date}


def build_weekly_email(conn, week: str) -> dict:
    year, wnum = int(week[:4]), int(week[-2:])
    monday = _date.fromisocalendar(year, wnum, 1)
    end = monday + timedelta(days=7)
    rows = conn.execute(
        "SELECT * FROM energy_segments WHERE shift_date >= ? AND shift_date < ?",
        (monday.isoformat(), end.isoformat())).fetchall()
    total_kwh = sum((Decimal(r["kwh"]) for r in rows), Decimal(0))
    total_cost = sum((Decimal(r["cost"]) for r in rows), Decimal(0))
    idle_kwh = sum((Decimal(r["kwh"]) for r in rows if r["idle"]), Decimal(0))
    idle_cost = sum((Decimal(r["cost"]) for r in rows if r["idle"]), Decimal(0))
    cells: dict = {}
    for r in rows:
        cells.setdefault(r["machine_id"], [Decimal(0), Decimal(0), Decimal(0), Decimal(0)])
    machine_cell = {m["machine_id"]: m["cell"] for m in conn.execute("SELECT machine_id, cell FROM machines")}
    cellagg: dict = {}
    for r in rows:
        c = cellagg.setdefault(machine_cell.get(r["machine_id"], "?"), [Decimal(0), Decimal(0)])
        c[0] += Decimal(r["kwh"]); c[1] += Decimal(r["cost"])
    top3 = reports.top_wasters(conn, week=week)
    lines = [
        f"Unit-2 CNC Power & Energy — Weekly top-3 wasters ({week}, {monday.isoformat()} to {(end - timedelta(days=1)).isoformat()})",
        "",
        f"WEEK TOTAL: {total_kwh.quantize(Q4)} kWh | Rs {total_cost.quantize(Q4)}",
        f"WEEK IDLE WASTE: {idle_kwh.quantize(Q4)} kWh | Rs {idle_cost.quantize(Q4)}",
        "",
        "Cell roll-up:",
    ]
    for c, v in sorted(cellagg.items()):
        lines.append(f"  {c}: {v[0].quantize(Q4)} kWh | Rs {v[1].quantize(Q4)}")
    lines.append("")
    lines.append("Top 3 energy-wasting machines (idle waste):")
    if top3:
        for i, t in enumerate(top3, 1):
            lines.append(f"  {i}. {t['machine_id']} — {t['idle_kwh']} kWh / Rs {t['idle_cost']}")
    else:
        lines.append("  (no idle waste recorded this week)")
    return {"subject": f"Unit-2 Weekly top-3 energy wasters — {week}",
            "text": "\n".join(lines), "week": week}


def _has_shift_data(conn, date: str, shift: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM energy_segments WHERE shift_date=? AND shift=? LIMIT 1", (date, shift)).fetchone() is not None


def _has_week_data(conn, week: str) -> bool:
    year, wnum = int(week[:4]), int(week[-2:])
    monday = _date.fromisocalendar(year, wnum, 1)
    end = monday + timedelta(days=7)
    return conn.execute(
        "SELECT 1 FROM energy_segments WHERE shift_date >= ? AND shift_date < ? LIMIT 1",
        (monday.isoformat(), end.isoformat())).fetchone() is not None


def send_shift_report(conn, date_str: str, shift: str, period_key: str | None = None,
                      actor: str = "system", skip_if_sent: bool = False) -> dict:
    if skip_if_sent and period_key and notifications.already_sent(conn, "shift_report", period_key):
        return {"skipped": True, "reason": "already sent", "period_key": period_key}
    mail = build_shift_email(conn, date_str, shift)
    res = notifications.deliver_email(conn, _scope(conn), "shift_report", mail["subject"],
                                      mail["text"], detail_extra=f"shift={date_str}:{shift}",
                                      period_key=period_key, actor=actor)
    res["digest"] = {"text": mail["text"], "alert_count": 0}
    res["period_key"] = period_key
    return res


def send_weekly_top3(conn, week: str, period_key: str | None = None,
                     actor: str = "system", skip_if_sent: bool = False) -> dict:
    if skip_if_sent and period_key and notifications.already_sent(conn, "weekly_top3", period_key):
        return {"skipped": True, "reason": "already sent", "period_key": period_key}
    mail = build_weekly_email(conn, week)
    res = notifications.deliver_email(conn, _scope(conn), "weekly_top3", mail["subject"],
                                      mail["text"], detail_extra=f"week={week}",
                                      period_key=period_key, actor=actor)
    res["digest"] = {"text": mail["text"], "alert_count": 0}
    res["period_key"] = period_key
    return res


def last_completed_shift(now_ist: datetime):
    d = now_ist.date(); t = now_ist.time()
    if _time(6, 0) <= t < _time(14, 0):
        return (d - timedelta(days=1)).isoformat(), "C"
    if _time(14, 0) <= t < _time(22, 0):
        return d.isoformat(), "A"
    if t >= _time(22, 0):
        return d.isoformat(), "B"
    return (d - timedelta(days=1)).isoformat(), "B"


def previous_iso_week(now_ist: datetime) -> str:
    # Monday 06:00 boundary; previous ISO week
    monday_this = now_ist.date() - timedelta(days=now_ist.isoweekday() - 1)
    prev_sunday = monday_this - timedelta(days=1)
    y, w, _ = prev_sunday.isocalendar()
    return f"{y}-W{w:02d}"


def tick_scheduler(conn, now_ist: datetime | None = None) -> dict:
    """Called periodically: sends the latest completed shift + previous week once each."""
    now_ist = now_ist or datetime.now(IST)
    sent = []
    date_str, shift = last_completed_shift(now_ist)
    if _has_shift_data(conn, date_str, shift):
        r = send_shift_report(conn, date_str, shift, period_key=f"shift:{date_str}:{shift}",
                              skip_if_sent=True, actor="scheduler")
        if not r.get("skipped"):
            sent.append(("shift_report", date_str, shift))
    monday_this = now_ist.date() - timedelta(days=now_ist.isoweekday() - 1)
    due = datetime.combine(monday_this, _time(6, 0), IST) <= now_ist
    if due:
        week = previous_iso_week(now_ist)
        if _has_week_data(conn, week):
            r = send_weekly_top3(conn, week, period_key=f"week:{week}",
                                 skip_if_sent=True, actor="scheduler")
            if not r.get("skipped"):
                sent.append(("weekly_top3", week))
    return {"sent": sent}
