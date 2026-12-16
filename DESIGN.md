# DESIGN — CNC Power & Energy Monitor (Unit-2)

**Thesis:** This is a trust problem, not a feature problem. Every number must survive
duplicates, resets, reordering, meter swaps and tariff/shift boundaries. Raw telemetry is
never altered; every trustworthy number is a pure, reproducible function over the raw store.

## 1. Stack

- **Backend:** Python 3.12, FastAPI, Pydantic v2 (strict validation, `Decimal`, `zoneinfo`).
- **DB:** SQLite (WAL mode), persistent file on disk. Tables use explicit `CHECK`/`UNIQUE`
  constraints; `Decimal` values are serialized as text to avoid float round-trip error.
- **Frontend:** Single-page server-rendered HTML + vanilla JS (`fetch`), no build step.
- **Runtime:** Single process, `http://localhost:8080`. Docker optional; plain `uvicorn` run.

## 2. Architecture (3 layers)

```
Gateway JSON ──▶ [Ingest] ──▶ RAW STORE (append-only, immutable)
                                   │
                                   ▼
                    [Derive] (pure, deterministic, per-meter)
                        reorder by event time · dedupe by packet_id
                        odometer deltas with reset detection · fault segmentation
                        time-bounded meter↔machine mapping · pro-rata boundary splits
                                   │
                                   ▼
                [Serve] state, alerts (sustained-state), reports (Decimal)
```

1. **Ingest** (`POST /ingest`): accepts one packet or an array. Normalizes timestamps
   (UTC `Z` or IST `+05:30` both accepted) to UTC. Validates shape with Pydantic. Every
   received packet is recorded once in `raw_packet`; ingest outcomes are logged in
   `ingest_log` (`stored` / `duplicate` / `conflict`). Ingest never mutates or deletes.
2. **Derive**: pure functions over raw, keyed by meter. Deterministic: re-ingesting the
   same set in any order rebuilds identical derived rows.
3. **Serve**: API + UI read derived tables; alerts evaluate current conditions only.

## 3. Invariants (the trust layer)

- **Duplicates.** `packet_id` is the idempotency key. Same ID + same payload ⇒ `duplicate`
  in ingest log, not re-stored. Same ID + different payload ⇒ `conflict` in ingest log.
- **Ordering.** Order by event time, never arrival time. Derived data is rebuilt per meter.
- **Energy.** `delta = kwh_total(curr) − kwh_total(prev)` between consecutive *valid*
  readings of the *same meter*. A decrease ⇒ breaker trip reset: `delta = curr`,
  flagged `reset_start`.
- **Faults.** `kw = −999` or `kwh_total = null` ⇒ fault packet. Excluded from energy/peak
  math; counted in the fault register; never discarded. The next valid delta spans the
  fault gap and is flagged `fault_span`.
- **Meter swap.** Never compute a delta across two meters or across an assignment edge.
  `meter_assignment` rows carry `valid_from` / `valid_to` and a baseline odometer, so M05
  aggregates EM-05A (before 10:00) and EM-05B (after 10:00) seamlessly.
- **Boundaries.** Every interval is split pro rata **by time** at ToD tariff, shift and
  calendar-day boundaries. Worked example PKT-016→017: 2.83 kWh over 17:50–18:10 ⇒
  1.415 kWh @ ₹8.00 + 1.415 kWh @ ₹10.50 = ₹26.1775. All money/energy math uses
  `Decimal`/`NUMERIC` — never floats.
- **Time zones.** Stored UTC; shifts and tariffs computed in `Asia/Kolkata`. Shift C
  (22:00–06:00) is attributed to the calendar day it started.

## 4. State machine & alerting

Per machine, from mapped meter readings vs the cell power profile:
**Off** (`kw < off_threshold`), **Idle** (`kw ≤ idle_max`), **Cutting** (`kw > idle_max`).

- **Overload:** `kw > rated_max` sustained for **≥ 60 s of event time** (confirmed by
  readings at both ends of a violating window). The 8-s PKT-004→005 surge never alerts.
- **Idle > 15 min:** sustained idle window exceeds 15 min of event time.
- **Mid-shift trip:** breaker-trip reset or fault burst during an active shift.
- **No alert storms:** alerts deduplicate per machine+type while the condition persists
  (one open alert, not one per reading).
- **Backfill after LAN drop:** buffered historical packets become recorded incidents only;
  alerting evaluates *current* conditions, so a flush never pages anyone.
- **Acknowledgement:** ack + free-text RCA note persisted with who and when.

## 5. Data model (core tables)

- `raw_packet(id, packet_id UNIQUE NOT NULL, meter_id, ts_utc, kw, kwh_total, received_at, payload)` — append-only.
- `ingest_log(id, packet_id, outcome, detail, received_at)` — full audit of what arrived.
- `meter_assignment(id, machine_id, meter_id, ct_ratio, valid_from, valid_to, baseline_kwh)`.
- `energy_interval(machine_id, meter_id, ts_start, ts_end, kwh, flags)` — derived, rebuilt.
- `alert(id, machine_id, type, first_seen, last_seen, status, acked_by, acked_at, rca_note)`.
- `adjustment(id, machine_id, field, old_value, new_value, reason, adjusted_by, adjusted_at)`
  — corrections ledger; folded into reports at read time, raw stays immutable.
- `fault_event(id, meter_id, ts_utc, kind)` — the fault register.
- `user(id, name, role)` — seeded from the brief's known plant facts.

## 6. API surface

- `POST /ingest` — gateway push (single packet or array).
- `GET /machines` — live state per machine (Cutting/Idle/Off, current kW).
- `GET /alerts` + `POST /alerts/{id}/ack` — list, acknowledge with RCA note.
- `GET /reports/shift?date=&shift=` — kWh, cost by ToD bucket, idle waste (kWh + ₹).
- `GET /reports/cell?date=&shift=` — per-cell rollup.
- `GET /reports/top-wasters?week=` — top 3 idle-waste machines per shift/week.
- `POST /adjustments` — manual correction (who/why required).
- `GET /health` — liveness.

## 7. Seeding

`POST /ingest` accepts the brief's sample messy feed verbatim (loaded on start when
`SEED_DEMO=1`), so the worked examples (dup PKT-003, 8-s spike, −999 fault, meter swap,
UTC out-of-order, ToD crossing) are verifiable immediately.
