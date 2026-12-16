"""Reports: SUM ... GROUP BY over segments; raw vs adjusted; coverage % and gaps (SD-15)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .config import IST
from .pipeline import iso, parse_ts

Q4 = Decimal("0.0001")


def _shift_window(date_str: str, shift: str):
    d = datetime.fromisoformat(date_str).date()
    from datetime import time as _t
    start = {"A": _t(6, 0), "B": _t(14, 0), "C": _t(22, 0)}[shift]
    s = datetime.combine(d, start, IST).astimezone(timezone.utc)
    return int(s.timestamp()), int((s + timedelta(hours=8)).timestamp())


def _gaps(conn, machine_id, w0, w1, metered=None):
    """Unmetered spans inside the machine's observed window within the shift (SD-15)."""
    # assignments in Python epochs (SQL int-vs-text comparison would be wrong)
    assigns = {}
    for a in conn.execute("SELECT * FROM meter_assignments WHERE machine_id=?", (machine_id,)):
        vf = int(datetime.fromisoformat(a["valid_from"].replace("Z", "+00:00")).timestamp())
        vt = int(datetime.fromisoformat(a["valid_to"].replace("Z", "+00:00")).timestamp()) if a["valid_to"] else None
        assigns.setdefault(a["meter_id"], []).append((vf, vt))
    obs_min, obs_max = None, None
    metered_spans = []
    for meter, alist in assigns.items():
        pkts = conn.execute("SELECT ts_epoch FROM raw_packets WHERE meter_id=?", (meter,)).fetchall()
        for p in pkts:
            e = p["ts_epoch"]
            if not (w0 <= e <= w1):
                continue
            for vf, vt in alist:
                if vf <= e and (vt is None or e < vt):
                    obs_min = e if obs_min is None else min(obs_min, e)
                    obs_max = e if obs_max is None else max(obs_max, e)
                    break
    if obs_min is None:
        return None, []
    ivs = sorted([(r[0], r[1]) for r in conn.execute(
        "SELECT ts_start_epoch, ts_end_epoch FROM energy_intervals WHERE machine_id=?"
        " AND ts_start_epoch < ? AND ts_end_epoch > ?", (machine_id, w1, w0))])
    ivs = [(max(s, w0), min(e, w1)) for s, e in ivs]
    metered_secs = sum(e - s for s, e in ivs if e > s)
    merged = []
    for s, e in ivs:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    gaps, cur = [], obs_min
    for s, e in merged:
        if s > cur:
            gaps.append((cur, s))
        cur = max(cur, e)
    if cur < obs_max:
        gaps.append((cur, obs_max))
    span = obs_max - obs_min
    cov = Decimal(metered_secs) / Decimal(span) if span else Decimal(0)
    return {"observed_from": iso(datetime.fromtimestamp(obs_min, timezone.utc)),
            "observed_to": iso(datetime.fromtimestamp(obs_max, timezone.utc)),
            "coverage_pct": (cov * 100).quantize(Q4)}, gaps


def shift_report(conn, date_str: str, shift: str):
    w0, w1 = _shift_window(date_str, shift)
    machines = {r["machine_id"]: r for r in conn.execute("SELECT * FROM machines")}
    rows = []
    for mid, m in sorted(machines.items()):
        segs = conn.execute(
            "SELECT * FROM energy_segments WHERE machine_id=? AND shift=? AND shift_date=?"
            " AND ts_start_epoch >= ? AND ts_end_epoch <= ?",
            (mid, shift, date_str, w0, w1)).fetchall()
        kwh = sum((Decimal(s["kwh"]) for s in segs), Decimal(0))
        cost = sum((Decimal(s["cost"]) for s in segs), Decimal(0))
        idle_kwh = sum((Decimal(s["kwh"]) for s in segs if s["idle"]), Decimal(0))
        idle_cost = sum((Decimal(s["cost"]) for s in segs if s["idle"]), Decimal(0))
        bands = {}
        for s in segs:
            b = bands.setdefault(s["band"], {"kwh": Decimal(0), "cost": Decimal(0)})
            b["kwh"] += Decimal(s["kwh"]); b["cost"] += Decimal(s["cost"])
        corr_rows = conn.execute(
            "SELECT kwh_delta FROM corrections WHERE machine_id=? AND ts_epoch>=? AND ts_epoch<?",
            (mid, w0, w1)).fetchall()
        corr = sum((Decimal(r["kwh_delta"]) for r in corr_rows), Decimal(0))
        adj_kwh = kwh + corr
        blended = (cost / kwh) if kwh else Decimal(0)
        adj_cost = cost + (adj_kwh - kwh) * blended
        cov, gaps = _gaps(conn, mid, w0, w1, None)
        rows.append({
            "machine_id": mid, "cell": m["cell"], "type": m["type"],
            "kwh": str(kwh.quantize(Q4)), "cost": str(cost.quantize(Q4)),
            "idle_kwh": str(idle_kwh.quantize(Q4)), "idle_cost": str(idle_cost.quantize(Q4)),
            "bands": {b: {"kwh": str(v["kwh"].quantize(Q4)), "cost": str(v["cost"].quantize(Q4))}
                      for b, v in sorted(bands.items())},
            "raw_kwh": str(kwh.quantize(Q4)), "adjusted_kwh": str(adj_kwh.quantize(Q4)),
            "raw_cost": str(cost.quantize(Q4)), "adjusted_cost": str(adj_cost.quantize(Q4)),
            "coverage": cov,
            "gaps": [f"{iso(datetime.fromtimestamp(s, timezone.utc))} -> "
                     f"{iso(datetime.fromtimestamp(e, timezone.utc))}" for s, e in gaps],
        })
    cells = {}
    for r in rows:
        c = cells.setdefault(r["cell"], {"kwh": Decimal(0), "cost": Decimal(0), "idle_cost": Decimal(0)})
        c["kwh"] += Decimal(r["kwh"]); c["cost"] += Decimal(r["cost"]); c["idle_cost"] += Decimal(r["idle_cost"])
    return {
        "date": date_str, "shift": shift,
        "machines": rows,
        "cells": {k: {"kwh": str(v["kwh"].quantize(Q4)), "cost": str(v["cost"].quantize(Q4)),
                      "idle_cost": str(v["idle_cost"].quantize(Q4))} for k, v in sorted(cells.items())},
    }


def top_wasters(conn, date_str: str = None, shift: str = None, week: str = None):
    rows = conn.execute("SELECT * FROM energy_segments WHERE idle=1").fetchall()
    agg = {}
    for s in rows:
        if week:
            d = datetime.fromisocalendar(int(week[:4]), int(week[-2:]), 1).date()
            e = d + timedelta(days=7)
            if not (d.isoformat() <= s["shift_date"] < e.isoformat()):
                continue
        else:
            if s["shift_date"] != date_str:
                continue
            if shift and s["shift"] != shift:
                continue
        a = agg.setdefault(s["machine_id"], [Decimal(0), Decimal(0)])
        a[0] += Decimal(s["kwh"]); a[1] += Decimal(s["cost"])
    out = [{"machine_id": k, "idle_kwh": str(v[0].quantize(Q4)), "idle_cost": str(v[1].quantize(Q4))}
           for k, v in sorted(agg.items(), key=lambda kv: kv[1][1], reverse=True)[:3]]
    return out
