# DESIGN — CNC Power & Energy Monitor (Unit-2)

**Thesis:** This is a trust problem, not a feature problem. Every number must survive
duplicates, resets, reordering, meter swaps and tariff/shift boundaries. Raw telemetry is
never altered; every trustworthy number is a pure, reproducible function over the raw store.

## 1. Stack

- **Backend:** Python 3.12, FastAPI, Pydantic v2 (strict validation, `Decimal`, `zoneinfo`).
- **DB:** SQLite in WAL mode — 12 CNC meters do not justify Postgres. The trust-critical
  constructs are still enforced by the database: partial unique index on live alerts,
  `BEFORE UPDATE/DELETE` triggers blocking raw mutation, a trigger-based overlap guard for
  assignment validity, JSON storage of the verbatim payload. Energy/money in `NUMERIC` —
  never floats.
- **Frontend:** Single-page server-rendered HTML + vanilla JS (`fetch`), no build step.
- **Runtime:** `http://localhost:8080`. Docker optional; plain `uvicorn` run.

## 2. Architecture (4 components)

```
Gateway JSON ──▶ [Ingest] ──▶ RAW STORE (append-only, trigger-blocked mutations)
                                   │
                                   ▼
                    [Derive] (pure, deterministic, per-meter)
                        reorder by event time · dedupe by packet_id
                        odometer deltas with reset detection · fault segmentation
                        time-bounded meter↔machine mapping · pro-rata boundary splits
                                   │
                                   ▼
        [Serve] reports = SUM … GROUP BY over intervals/segments (Decimal)
        [Alert engine] sustained-state rules → alerts + alert_events → in-app inbox
```

1. **Ingest** (`POST /ingest`): accepts one packet or an array. Normalizes timestamps
   (UTC `Z` or IST `+05:30` both accepted) to UTC. Every received packet is stored verbatim
   in `raw_packets`; ingest outcomes land in `ingest_log` / `quarantine`. Never mutates.
2. **Derive**: pure functions over raw, keyed by meter. Deterministic: re-ingesting the
   same set in any order rebuilds identical derived rows.
3. **Serve**: reports are plain `SUM … GROUP BY` over derived intervals/segments.
4. **Alert engine**: evaluates *current* conditions only; append-only `alert_events`.

## 3. Invariants (the trust layer)

- **Duplicates.** `packet_id` is the idempotency key. Same ID + same payload ⇒ logged in
  `ingest_log`, not re-stored. Same ID + different payload ⇒ logged as a conflict.
- **Ordering.** Order by event time, never arrival time. Derived data is rebuilt per meter.
- **Energy.** `delta = kwh_total(curr) − kwh_total(prev)` between consecutive *valid*
  readings of the *same meter*. A decrease ⇒ breaker trip reset: `delta = curr`,
  flagged `reset_start`.
- **Faults.** `kw = −999` or `kwh_total = null` ⇒ fault. Excluded from energy/peak math;
  counted in the fault register; never discarded. The next valid delta spans the fault gap
  and is flagged `fault_span`.
- **Meter swap.** Never compute a delta across two meters or across an assignment edge.
  Assignments carry `valid_from`/`valid_to`, `baseline_kwh` and `scale_factor` (CT ratio).
  Exclusion constraints stop overlaps per meter **and** per machine.
- **Boundaries.** Intervals split pro rata **by time** at ToD, shift and day boundaries.
  Worked example PKT-016→017: 2.83 kWh over 17:50–18:10 ⇒ 1.415 kWh @ ₹8.00 +
  1.415 kWh @ ₹10.50 = ₹26.1775.
- **Time zones.** Stored UTC; shifts and tariffs computed in `Asia/Kolkata`. Shift C
  (22:00–06:00) is attributed to the calendar day it started.

## 4. Data model

Reference/config: `machines` (rated kW, per-type thresholds), `meters`, `users`,
`tariff_bands`, `shifts`.

- **`meter_assignments`**: `meter_id`, `machine_id`, `valid_from`/`valid_to` (open-ended
  = `valid_to IS NULL`), `baseline_kwh`, `scale_factor`. An overlap-prevention trigger
  (SQLite equivalent of an exclusion constraint) stops overlaps per meter and per
  machine — the DB itself enforces the identity timeline.
- **`raw_packets`**: verbatim JSON payload (TEXT), `ts_utc`, `packet_id` (idempotency
  key), a fault flag. `BEFORE UPDATE/DELETE` triggers block mutation — immutability is
  enforced by the database, not by convention (SQLite has no `TRUNCATE`; the `DELETE`
  trigger covers it).
- **`ingest_log` + `quarantine`**: full audit of what arrived (`stored` / `duplicate` /
  `conflict` / `invalid`) and where rejected input was parked.
- **`energy_intervals` / `energy_segments`**: kWh, rate, cost, shift date, shift, tariff
  band, idle flag. **Reports are plain `SUM … GROUP BY`.**
- **`state_periods`**: machine state timeline (see §5).
- **`alerts`** with a **partial unique index** on `(machine_id, type)` where status is
  `open` or `acknowledged` — at most one live alert per machine+type, so no storms.
  Plus **append-only `alert_events`**: `opened`, `acked` (+ `rca_note`), `resolved`.
- **`corrections`**: append-only, with who, why and a kWh delta. Voiding a correction adds
  a **reversing row** — nothing is ever deleted or edited.
- **`audit_log`**: who did what, when.

## 5. State rule & alerting

**State rule:** classify each interval by its **average kW** (`kWh ÷ hours`) against the
per-machine thresholds from the brief (Off / Idle / Cutting). Flag **low confidence** when
the underlying gap exceeds 30 minutes.

**Alerts** (all respect the partial-unique-index "one live alert per machine+type" rule):

- **Idle:** fires at 15 *continuous* minutes of idle. Resolves when the machine returns to
  cutting or off.
- **Overload:** `kw > rated_max` sustained ≥ 60 s of event time (the 8-s PKT-004→005 surge
  never alerts). Clears with **90 % hysteresis**.
- **Trip:** odometer reset on an active meter, **or** running → Off with no idle step;
  **debounced 60 s**. A reset that comes from a *swapped meter ID* is not a trip.
- **Meter fault:** after N consecutive fault packets (configurable).
- **Delivery:** in-app inbox plus sound. An **adapter interface** exists for a LAN-only
  SMS or webhook gateway; push via a cloud service is out, per the brief.
- **Backfill after LAN drop:** historical packets become recorded incidents only; alerting
  evaluates *current* conditions — a buffer flush never pages anyone.

## 6. Reports

- Per-shift / per-cell / per-machine: kWh, cost by ToD band, idle waste (kWh + ₹),
  top-3 wasters.
- **Raw and adjusted values side by side**, plus a **coverage %**. Unmetered gaps (e.g.
  M05 between 09:30 and 10:05, around the meter swap) are **shown as gaps — energy is
  never invented for them**. Maintenance can post a correction, which folds into the
  adjusted column via the append-only `corrections` ledger (raw column untouched).

## 7. API surface

- `POST /ingest` — gateway push (single packet or array).
- `GET /machines` — live state per machine (Cutting/Idle/Off, current kW, confidence).
- `GET /alerts` + `POST /alerts/{id}/ack` — inbox; ack with RCA note (appended to
  `alert_events`).
- `GET /reports/shift?date=&shift=` · `/reports/cell` · `/reports/top-wasters`.
- `POST /corrections` — append-only correction (who/why required).
- `GET /audit` — ingest log, conflicts, corrections, audit trail.
- `GET /health` — liveness.

## 8. Seeding

`SEED_DEMO=1` loads the brief's sample messy feed verbatim on start, so the worked
examples (duplicate PKT-003, 8-s spike, −999 fault, meter swap + reset, UTC out-of-order,
ToD crossing) are verifiable immediately.
