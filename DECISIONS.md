# DECISIONS — CNC Power & Energy Monitor

## Top summary

**What works (committed design):** trust-first architecture — append-only raw store,
idempotent ingest with duplicate/conflict logging, deterministic per-meter rebuild ordered
by event time, reset-aware odometer deltas, time-bounded meter↔machine mapping, pro-rata
boundary splits in Decimal, sustained-state alerting with no-storm guarantees, current-only
alerting after backfill.

**What partly works:** (will update as code lands) — alerting refinement on sparse data,
UI completeness.

**What I did not do:** (will update at submission) — expected: password auth, external
notification channels, multi-plant, long-term rollups.

**Decision ownership:** this file separates what Simone decided from what the AI decided.
Simone's decisions come first; AI decisions follow. ADRs are tagged accordingly.

---

## Simone's Decisions

- **SD-01. Trust thesis.** This is a trust problem more than a feature problem. Every
  number must survive duplicates, resets, reordering, swaps and boundaries, and raw data
  must never be altered.
- **SD-02. Duplicates.** `packet_id` is unique. A duplicate is logged in an ingest log,
  not re-stored. The same ID with a different payload is logged as a conflict.
- **SD-03. Ordering.** Order by event time, never arrival time. Derived data is rebuilt
  per meter, so ingest order doesn't change the result.
- **SD-04. Energy.** Odometer delta between consecutive valid readings of the same meter.
  A decrease means a reset: `delta = curr`, flagged.
- **SD-05. Faults.** Skip fault packets for energy. The next valid delta spans the gap and
  is flagged.
- **SD-06. Meter swap.** Never compute a delta across two meters. Each assignment has a
  validity range and a baseline odometer.
- **SD-07. Boundaries.** Split each interval pro rata by time at ToD, shift and day
  boundaries. Worked example PKT-016→017: 2.83 kWh over 17:50–18:10 = 1.415 kWh @ ₹8.00 +
  1.415 kWh @ ₹10.50 = ₹26.1775. Decimal/numeric, never floats.
- **SD-08. Time zones.** Store UTC. Compute shifts and tariffs in `Asia/Kolkata`. Shift C
  is attributed to the day it started.
- **SD-09. Spike rule.** An overload needs `kw > rated_max` continuously for at least
  60 s of event time. PKT-004 and PKT-005 are 8 s apart, so no alert.
- **SD-10. Buffer flush.** After a LAN drop, alert only on current conditions. Old packets
  become historical incidents and never page anyone.
- **SD-11. Stack.** Python 3.12 + FastAPI + Pydantic v2 (strict validation, Decimal,
  zoneinfo).
- **SD-12. Data model.** `machines`, `meters`, `users`, `tariff_bands`, `shifts`;
  `meter_assignments` (tstzrange validity, `baseline_kwh`, `scale_factor`, exclusion
  constraints per meter and per machine); `raw_packets` (verbatim JSONB, `ts_utc`, fault
  flag, triggers blocking UPDATE/DELETE/TRUNCATE); `ingest_log` + `quarantine`;
  `energy_intervals` / `energy_segments` (kWh, rate, cost, shift date, shift, band, idle
  flag — reports are plain SUM … GROUP BY); `state_periods`; `alerts` (partial unique
  index on `(machine_id, type)` where status open/acknowledged) + append-only
  `alert_events` (opened, acked + rca_note, resolved); `corrections` (append-only, who/
  why/kWh delta, voiding adds a reversing row); `audit_log`. *(Postgres-native constructs —
  implemented via their SQLite equivalents, see SD-17 and ADR-011.)*
- **SD-13. State rule.** Classify each interval by its average kW (`kWh ÷ hours`) against
  per-machine thresholds; flag low confidence when the gap exceeds 30 minutes.
- **SD-14. Alert rules.** Idle fires at 15 continuous minutes and resolves on cutting/off.
  Overload is a sustained breach cleared with 90 % hysteresis. Trip = odometer reset on an
  active meter, or running → Off with no idle step, debounced 60 s; a reset from a swapped
  meter ID is not a trip. Meter fault after N consecutive faults. Delivery: in-app inbox
  plus sound, with an adapter interface for a LAN-only SMS/webhook gateway; cloud push is
  out per the brief.
- **SD-15. Reports.** Show raw and adjusted side by side plus a coverage percentage.
  Unmetered gaps (e.g. M05 09:30–10:05) are shown as gaps — never invent energy for them.
  Maintenance can post a correction.
- **SD-16. Repo policy.** Public GitHub repo, named
  `22402217-SimoneRodrigues-Power_Monitor`.
- **SD-17. Database: SQLite.** Only 12 CNC meters — Postgres is not required. Go with
  SQLite (WAL mode). The Postgres-native constructs in SD-12 map to SQLite equivalents:
  `JSONB` → verbatim TEXT payload, `tstzrange` → `valid_from`/`valid_to` columns,
  exclusion constraints → overlap-prevention trigger, partial unique index and
  mutation-blocking triggers are native to SQLite (`TRUNCATE` does not exist there; the
  `DELETE` trigger covers it).

---

## AI Decisions

### ADR-001 — Stack: Python 3.12 + FastAPI + Pydantic v2 *(DB choice superseded by ADR-009)*
**Decision:** FastAPI service with Pydantic v2 strict models.
**Alternatives:** Node/Express, Go.
**Why:** Pydantic v2 gives strict validation at the trust boundary (ingest) with native
`Decimal` and `zoneinfo`; FastAPI is fast to write inside 90 minutes.
**Revisit if:** packet volume grows to many sites / long retention.

### ADR-009 — Database: PostgreSQL 16 via Docker Compose *(superseded by ADR-011)*
**Decision (revised):** Postgres 16 (app + `postgres` containers, LAN-only). Raw payloads
verbatim in `JSONB`; assignment validity as `tstzrange` with exclusion constraints (per
meter and per machine); triggers block `UPDATE`/`DELETE`/`TRUNCATE` on `raw_packets`;
partial unique index on open/acknowledged alerts.
**Alternatives:** SQLite (original ADR-001 choice).
**Why:** the data model (SD-12) requires range types, exclusion constraints and
trigger-level immutability — Postgres enforces these **in the database**, SQLite can only
approximate them in application code. Since trust is the product, the guarantee location
matters. Docker Compose is explicitly acceptable per the brief ("runs on one Linux box,
Docker Compose is fine but not required").
**Revisit if:** the deployment box cannot run Docker (then plain Postgres, or fall back to
SQLite with trigger + partial-index equivalents and accept weaker overlap enforcement).

### ADR-011 — Database: SQLite (WAL mode) *(supersedes ADR-009, decided by Simone)*
**Decision:** SQLite in WAL mode as the single persistent store; plain `uvicorn` run
against a file on disk; Docker strictly optional again.
**Alternatives:** Postgres 16 via Compose (ADR-009).
**Why:** volume is only 12 CNC meters — Postgres is not required (SD-17). SQLite is
persistent, zero-ops on one Linux box, and still supports the trust-critical constructs:
partial indexes (`alerts` open/acknowledged), `BEFORE UPDATE/DELETE` triggers raising
errors (raw immutability), JSON functions for the verbatim payload, and a trigger-based
overlap guard for assignment validity. Postgres-native `JSONB`/`tstzrange`/exclusion
constraints map to TEXT payload, `valid_from`/`valid_to` columns and a trigger guard.
**Revisit if:** meter count or packet cadence grows substantially, or concurrent writers
from multiple services become a requirement (then ADR-009 stands ready).

### ADR-002 — Raw store is append-only; derived data is rebuildable *(codifies SD-01/02)*
**Decision:** `raw_packets` is insert-only (DB triggers enforce it). All trustworthy
numbers are pure functions over raw + config + corrections ledger.
**Alternatives:** mutate/patch incoming rows (e.g., "fix" faults, dedupe by delete).
**Why:** Meenakshi's immutability requirement is non-negotiable; corrections must sit in a
separate ledger with who/why. Reproducibility is the definition of trust here.
**Revisit if:** raw volume forces materialized rollups (still rebuildable from raw).

### ADR-003 — Ingest idempotency: `packet_id` key; duplicate/conflict logged, never re-stored *(codifies SD-02)*
**Decision:** same ID + same payload ⇒ ingest log only; same ID + different payload ⇒
conflict log entry; first write wins.
**Alternatives:** upsert latest, drop silently.
**Why:** gateway buffering causes replays in steady state; audit trail must show what
actually arrived, including conflicts.
**Revisit if:** gateways cannot guarantee stable packet_ids.

### ADR-004 — Energy: odometer deltas with reset detection; faults segment the series *(codifies SD-04/05)*
**Decision:** delta between consecutive valid readings of the same meter; decrease ⇒ reset
(`delta = curr`, flagged); fault packets excluded from math but counted; next valid delta
spans the fault gap and is flagged.
**Alternatives:** max−min per shift (breaks on reset — Meenakshi's exact complaint);
dropping fault packets entirely (loses fault counts).
**Why:** negative garbage must never reach reports; faults must remain visible.
**Revisit if:** meters emit explicit reset/trip events.

### ADR-005 — Time-bounded meter↔machine assignment with baseline odometer *(codifies SD-06)*
**Decision:** assignment rows `valid_from`/`valid_to` + baseline; never delta across meters
or across an assignment edge; an overlap-prevention trigger enforces the timeline in the DB
(SQLite equivalent of an exclusion constraint).
**Alternatives:** meter_id = machine_id mapping (breaks on swap).
**Why:** the M05/EM-05A→EM-05B case is real and dated; identity must be a fact with a
validity interval, not a constant.
**Revisit if:** plant standardizes on machine-scoped meters.

### ADR-006 — Boundary handling: pro-rata by time; Decimal everywhere *(codifies SD-07)*
**Decision:** split intervals at ToD tariff, shift, and day boundaries proportional to
time; all energy/money math in `Decimal`/`NUMERIC` (never floats).
**Alternatives:** floats; allocate whole interval to boundary bucket.
**Why:** worked example PKT-016→017 = ₹26.1775 must be exactly reproducible; floats
accumulate error in money.
**Revisit if:** meters provide higher-cadence data making interpolation meaningful.

### ADR-007 — Alerting: sustained-state confirmation, hysteresis, current-conditions only *(codifies SD-09/10/14)*
**Decision:** overload requires `kw > rated_max` sustained ≥ 60 s of event time (readings
at both ends of the violating window), cleared with 90 % hysteresis. Idle fires at 15
continuous minutes and resolves when the machine returns to cutting or off. Trip = odometer
reset on an active meter, or running → Off with no idle step, debounced 60 s; a reset from
a swapped meter ID is not a trip. Meter fault fires after N consecutive faults. One live
alert per machine+type (partial unique index on open/acknowledged status). Delivery: in-app
inbox + sound; adapter interface for LAN-only SMS/webhook; cloud push excluded. Backfilled
packets after a LAN drop become recorded incidents, never pages.
**Alternatives:** threshold per reading (produced 20 alerts/hour for IT's test — the
failure mode Ramesh described); re-alerting on backfill.
**Why:** PKT-004 (17.5 kW) → PKT-005 (6.1 kW) 8 s later must not alert; a flush must not
flood the phone; hysteresis prevents open/close flapping around the threshold.
**Revisit if:** meters stream at 1 Hz (then a sliding-window smoother is warranted).

### ADR-010 — Reports: raw vs adjusted side by side, coverage %, gaps are shown not filled *(codifies SD-15)*
**Decision:** every report shows raw and adjusted values side by side plus a coverage
percentage. Unmetered gaps (e.g. M05 09:30–10:05 around the meter swap) are displayed as
gaps; energy is never invented for them. Corrections are append-only rows (who, why, kWh
delta); voiding adds a reversing row; the adjusted column folds them in at read time.
**Alternatives:** single blended number; interpolating energy across gaps; editing
correction rows in place.
**Why:** Kavitha needs trustworthy numbers, Meenakshi needs immutable raw with a visible
correction trail — side-by-side display satisfies both without one hiding the other.
**Revisit if:** reports grow slow (then materialize, still rebuildable from raw).

### AD-other — Process decisions (AI)
- Design docs (`DESIGN.md`, `ASSUMPTIONS.md`) committed **before** any application code,
  per the brief's session workflow.
- `PROMPTS.md` maintained chronologically with raw prompts; the brief's mandatory artifact.
- `SEED_DEMO=1` loads the brief's sample messy feed verbatim on start, so worked examples
  (duplicate PKT-003, 8-s spike, −999 fault, meter swap + reset, UTC out-of-order, ToD
  crossing) are verifiable immediately.
- Frontend: server-rendered HTML + vanilla JS, no build step — matches the 90-minute slice.

### ADR-012 — Portal login: typed email + shared placeholder password `12345`
**Decision:** `users` gains `email` + `password` columns; five hardcoded placeholder
accounts (`supervisor@cnc.com`, `supervisor.anitha@cnc.com`, `maintenance@cnc.com`,
`manager@cnc.com`, `itadmin@cnc.com`), password `12345` for all, documented in README.
Login accepts typed email + password; `X-User-Id` remains the API session header.
**Alternatives:** user-id dropdown (original); real password hashing.
**Why:** requested portal UX with simple placeholder credentials for the assessment;
role-based authorization stays server-side per endpoint.
**Revisit if:** real deployment — hash passwords and issue expiring session tokens.

### ADR-013 — Per-user delivery flags + manager scheduled emails via Composio adapter
**Decision:** `alert_deliveries(alert_id, user_id, delivered)` records whether each user
was paged at raise time (each supervisor controls their own pause/night mode). Manager
emails: end-of-shift report (latest completed shift, idempotent per shift via
`notification_log.period_key`) and weekly top-3 wasters (previous ISO week, Monday after
06:00 IST), sent by an asyncio scheduler tick every 30 s plus manual force-send endpoints.
Adapter uses Composio HTTP API when `COMPOSIO_API_KEY` + `COMPOSIO_CONNECTED_ACCOUNT_ID`
are set; otherwise logs a queued placeholder in `notification_log`.
**Alternatives:** per-alert single delivered flag (global — wrong when one supervisor
pauses and another doesn't); no scheduler (manual only).
**Why:** allows Ramesh's pause/night-mode to affect only his paging and makes Kavitha's
shift/weekly emails deterministic and testable with the replayed date.
**Revisit if:** real Composio account connected (then verify tool payload shape), or
scheduler needs timezone-safe multi-plant support.

## Where the AI was wrong (and how I caught it)

- **PDF reading:** the assistant initially could not read the PDF attachment with its
  native reader. Caught immediately by the tool error; recovered by extracting text with
  Python (`pypdf` in a temp venv). No information lost.
- **pip environment pollution:** an early `py -m pip` attempt installed `Lib/` and
  `Scripts/` into the project directory because of a broken system Python prefix.
  Caught by listing the project directory right after; removed both folders before
  anything else, and redid the install inside an isolated venv in the temp directory.
  (Lesson: verify the working tree after environment operations.)
- (Ongoing log — updated as code lands.)
- **Column-order mismatch in seeding (caught by Docker crash-loop):** `MACHINE_PROFILES`
  tuples are `(cell, machine, …)` but the INSERT bound the first element to
  `machine_id`, so every row seeded as `machine_id='C1'` and the second row hit the
  UNIQUE constraint. Caught by the container restarting; reproduced locally with a
  minimal script, fixed by reordering at the INSERT site.
- **`datetime.time` cannot bind to sqlite3 (caught on next startup):** tariff/shift
  seeds crashed with `ProgrammingError`. Fixed by formatting times as `HH:MM` strings
  at the seed boundary.
- **SQL integer-vs-text comparison (caught by missing M05 gap):** a report query compared
  INTEGER `ts_epoch` against TEXT `valid_from`; SQLite's type ordering makes that always
  false, so observations vanished and the M05 09:30–10:05 gap never appeared. Caught by
  the worked-example verification run; fixed by doing the join in Python with epochs.
  (Lesson: worked examples in the brief are regression tests — run them.)
- **Login button dead in the UI (caught by Simone clicking Sign in):** the shared request
  helper built headers from the session object *before* the session existed
  (`ME.user_id` with `ME = null`), so a TypeError silently killed the click handler.
  Caught by Simone's first manual test of the page; fixed by guarding the header builder
  and surfacing login failures visibly. (Lesson: role-gated UIs need an explicit
  unauthenticated code path, not a shared one.)
- **`perms` treated as object but serialized as array:** the first UI read
  `ME.perms.audit` though FastAPI serializes the set to a JSON array, so role tabs would
  never appear. Caught while adding role-specific tabs; replaced with `ME.perms.includes()`.
- **Per-user alert delivery:** first attempt used one global `alerts.delivered` flag driven
  by "all supervisors paused", so Anitha's default prefs blocked Ramesh's pause from taking
  effect (test showed `delivered=True` while Ramesh was paused). Fixed with
  `alert_deliveries` per user; digest now counts alerts by raise time (`created_at`).
- **`KeyError: valid_from_e` in alert evaluation:** the evaluate loop built assignment
  dicts with `vf`/`vt` while `_assignment_for` expected `valid_from_e`/`valid_to_e`;
  surfaced when a live ingest ran evaluation. Fixed the key names; rebuild/evaluate share
  the same shape.
- **Shared sqlite connection across threads (caught in browser + logs):** after adding the
  background scheduler, sync FastAPI endpoints (threadpool) and the scheduler (event loop)
  shared one sqlite3 connection → `InterfaceError: bad parameter or other API misuse` on
  `/me/notifications` and a spurious 401/UI reset. Fixed with `db.ConnProxy` (thread-local
  connection, WAL + busy_timeout). (Lesson: background tasks change the threading model —
  revisit shared resources.)
- **`top_wasters()` keyword mismatch:** manager shift email called
  `top_wasters(date=..., shift=...)` while the function parameter is `date_str`; caused
  400 on `/manager/email-shift`. Caught by the verification script; fixed to positional call.
- **Bugbot audit fixes (independent re-check of calculations/functionality):**
  - ingest accepted non-numeric/boolean readings → could 500 on `Decimal`; now validation
    quarantines invalid numeric values and missing `meter_id` (null `kwh_total` remains a
    valid *fault* packet by design).
  - repeated evaluation could insert duplicate historical incident rows (status resolved
    is outside the partial unique index); added incident dedupe by
    (machine, type, first_seen, last_seen).
  - live alerts never resolved; added resolution for idle (returns to cutting/off) and
    overload (clears at ≤90 % rated hysteresis), and runs already broken before the latest
    reading are recorded as incidents not live pages.
  - digest counted alerts by wall-clock second (same-second ambiguity) and summed whole
    segments overlapping the window; now uses per-user `alert_deliveries.delivered=0` and
    time pro-rata overlap.
  - corrections with no timestamp were invisible to reports; now default to current time,
    `kwh_delta` and reason are validated, and voiding uses an exact Decimal reversing row
    via `POST /corrections/{id}/void` (UI updated).
  - `/faults` counts were derived from a limited list; now grouped in SQL.
  - report endpoints validate shift/date/week (400 instead of 500).
  - confirmed via 45 regression assertions + DB immutability trigger test (raw_packets,
    alert_events, corrections UPDATE/DELETE blocked).
