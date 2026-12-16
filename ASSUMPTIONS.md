# ASSUMPTIONS — CNC Power & Energy Monitor

Assumptions that scope the 90-minute vertical slice. Each is small, explicit, and
revisit-able; where a stakeholder statement is ambiguous, the reading chosen is listed.

## Domain

- **A1. Sampling cadence is uneven and can be sparse.** The sample feed shows 10-minute
  gaps and an 8-second pair. Therefore "sustained ≥ 60 s" overload is *verified* by
  readings at both ends of a violating window: a window `[t0, t1]` with `kw > rated_max`
  at both ends and `t1 − t0 ≥ 60 s` (event time) is a genuine sustained overload. A single
  isolated high reading (no confirming reading within window semantics) is treated as a
  spike/surge and never alerts.
- **A2. Pro-rata is by time, not by interpolated power.** With two samples bracketing an
  interval we cannot know the true power curve inside it; the brief's worked example
  (PKT-016→017, 17:50–18:10) uses time-proportional split, so we adopt exactly that.
- **A3. `kwh_total` is a per-meter cumulative odometer** that may reset to (near) 0 on a
  breaker trip. A decrease between consecutive valid readings of the same meter ⇒ reset;
  energy since reset = `delta = curr − 0 = curr`, flagged.
- **A4. Fault markers are exactly `kw = −999` or `kwh_total = null`.** Both may appear
  together or separately. Fault packets count in the fault register and appear in audit
  views; they contribute zero energy and are excluded from peak kW.
- **A5. Meter identity is time-bounded.** The M05 case (EM-05A → EM-05B at 10:00 with CT
  ratio change) is modelled as two assignment rows. Energy is computed per meter, then
  attributed to the machine via the assignment valid at each reading's timestamp. Deltas
  are never computed across an assignment boundary; the new assignment carries its own
  baseline odometer.
- **A6. CT-ratio correction is a property of the meter assignment** (scaling factor), so a
  changed ratio applies only from the assignment's `valid_from` onward.
- **A7. Shift C (22:00–06:00) is attributed to the calendar day it started**, per the brief.
- **A8. Tariffs and shift windows are configuration**, seeded per the brief (Peak 18:00–22:00
  ₹10.50, Normal 06:00–18:00 ₹8.00, Off-Peak 22:00–06:00 ₹6.00; A 06–14, B 14–22, C 22–06),
  not hard-coded in logic.
- **A9. Gateways send either UTC (`Z`) or IST (`+05:30`).** Other offsets, if they appear,
  are honoured from the timestamp itself (ISO-8601 aware parsing); the API never assumes
  the server's local zone.
- **A10. Duplicates are exact replays of a packet_id.** Same ID + different payload is
  recorded as a conflict (and surfaced in audit), never overwriting the first stored
  payload. First write wins in the raw store.

## System

- **A11. One box, SQLite (WAL mode).** Only 12 CNC meters — Postgres is not required
  (SD-17). SQLite is persistent, zero-ops on one Linux box, and still enforces the
  trust-critical constructs natively: partial indexes, `BEFORE UPDATE/DELETE` triggers,
  JSON payload storage, and a trigger-based overlap guard.
- **A11b. Database-level immutability:** `raw_packets` triggers block `UPDATE`/`DELETE`
  (SQLite has no `TRUNCATE`; the `DELETE` trigger covers full-table deletion attempts);
  `meter_assignments` overlap is prevented by a trigger guard (SQLite equivalent of an
  exclusion constraint); `corrections` and `alert_events` are append-only with reversing
  rows for voids.
- **A12. Auth is simple**: users are pre-seeded (Ramesh 1111 …), the API accepts a user id
  for ack/adjustment actions. No password infra in this slice; roles are recorded with
  actions for the audit trail.
- **A13. `POST /ingest` accepts one packet or an array**, so the sample feed can be posted
  verbatim; per-item outcomes are returned (`stored`/`duplicate`/`conflict`/`invalid`).
- **A14. Alerting evaluates current conditions only.** Backfilled/buffered packets after a
  LAN drop produce recorded incidents, never new pages. This is the deliberate reading of
  Ramesh's "DO NOT flood my phone".
- **A15. "Off / Idle / Cutting" thresholds come from the machine profile table** seeded
  from the brief's per-type table (rated max, off threshold, idle range, cutting range).
- **A16. Reports are recomputable**: any report is a pure function of raw + config +
  adjustment ledger; no report numbers are stored as final truth.

## Out of scope for the slice (stated, not hidden)

- No historical paging/replay of alerts, no multi-plant.
- No user management UI; no password auth.
- No long-term downsampling/rollup beyond what reports need.
- No real SMS/webhook gateway: an **adapter interface** exists (LAN-only), but no cloud
  push (per Prakash's constraint). Delivery is in-app inbox + sound.

## Additional design-rule assumptions (from stakeholder review)

- **A17. State classification uses average kW per interval** (`kWh ÷ hours`) against
  per-machine thresholds, not instantaneous samples.
- **A18. Low-confidence state:** when the underlying data gap exceeds 30 minutes, the
  state is flagged low-confidence and the report shows the coverage impact.
- **A19. Overload hysteresis:** the overload alert clears only when `kw` falls back to
  ≤ 90 % of `rated_max` (prevents flapping around the threshold).
- **A20. Trip debounce:** running → Off transitions debounce 60 s before firing; a
  reset caused by a *swapped meter ID* is explicitly not a trip.
- **A21. Meter fault threshold:** fires after N consecutive fault packets; N is
  configuration (default 3).
