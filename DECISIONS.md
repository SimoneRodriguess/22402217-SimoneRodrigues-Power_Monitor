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

## ADRs

### ADR-001 — Stack: Python 3.12 + FastAPI + Pydantic v2 + SQLite (WAL)
**Decision:** FastAPI service with Pydantic v2 strict models; SQLite in WAL mode.
**Alternatives:** Node/Express, Go, Postgres, in-memory.
**Why:** Pydantic v2 gives strict validation at the trust boundary (ingest) with native
`Decimal` and `zoneinfo`; FastAPI is fast to write inside 90 minutes. SQLite is persistent,
zero-ops on one Linux box, and WAL tolerates concurrent ingest/report reads. Prakash's
constraint is "one Linux box, no cloud" — Postgres adds ops without adding trust.
**Revisit if:** packet volume grows to many sites / long retention (then Postgres + jobs).

### ADR-002 — Raw store is append-only; derived data is rebuildable
**Decision:** `raw_packet` is insert-only. All trustworthy numbers are pure functions over
raw + config + adjustment ledger.
**Alternatives:** mutate/patch incoming rows (e.g., "fix" faults, dedupe by delete).
**Why:** Meenakshi's immutability requirement is non-negotiable; corrections must sit in a
separate ledger with who/why. Reproducibility is the definition of trust here.
**Revisit if:** raw volume forces materialized rollups (still rebuildable from raw).

### ADR-003 — Ingest idempotency: `packet_id` key; duplicate/conflict logged, never re-stored
**Decision:** same ID + same payload ⇒ ingest log only; same ID + different payload ⇒
conflict log entry; first write wins.
**Alternatives:** upsert latest, drop silently.
**Why:** gateway buffering causes replays in steady state; audit trail must show what
actually arrived, including conflicts.
**Revisit if:** gateways cannot guarantee stable packet_ids.

### ADR-004 — Energy: odometer deltas with reset detection; faults segment the series
**Decision:** delta between consecutive valid readings of the same meter; decrease ⇒ reset
(`delta = curr`, flagged); fault packets excluded from math but counted; next valid delta
spans the fault gap and is flagged.
**Alternatives:** max−min per shift (breaks on reset — Meenakshi's exact complaint);
dropping fault packets entirely (loses fault counts).
**Why:** negative garbage must never reach reports; faults must remain visible.
**Revisit if:** meters emit explicit reset/trip events.

### ADR-005 — Time-bounded meter↔machine assignment with baseline odometer
**Decision:** assignment rows `valid_from`/`valid_to` + baseline; never delta across
meters or across an assignment edge.
**Alternatives:** meter_id = machine_id mapping (breaks on swap).
**Why:** the M05/EM-05A→EM-05B case is real and dated; identity must be a fact with a
validity interval, not a constant.
**Revisit if:** plant standardizes on machine-scoped meters.

### ADR-006 — Boundary handling: pro-rata by time; Decimal everywhere
**Decision:** split intervals at ToD tariff, shift, and day boundaries proportional to
time; all energy/money math in `Decimal` (serialized as text in DB/API).
**Alternatives:** floats; allocate whole interval to boundary bucket.
**Why:** worked example PKT-016→017 = ₹26.1775 must be exactly reproducible; floats
accumulate error in money.
**Revisit if:** meters provide higher-cadence data making interpolation meaningful.

### ADR-007 — Alerting: sustained-state confirmation ≥ 60 s; current-conditions only
**Decision:** overload requires `kw > rated_max` sustained ≥ 60 s of event time (readings
at both ends of the violating window); idle > 15 min likewise; alerts deduplicate per
machine+type while open; backfilled packets after LAN drop become incidents, never pages.
**Alternatives:** threshold per reading (produced 20 alerts/hour for IT's test — the
failure mode Ramesh described); re-alerting on backfill.
**Why:** PKT-004 (17.5 kW) → PKT-005 (6.1 kW) 8 s later must not alert; a flush must not
flood the phone.
**Revisit if:** meters stream at 1 Hz (then sliding-window smoother is warranted).

### ADR-008 — AI-assisted, logged
**Decision:** AI pair-building with every prompt logged chronologically in `PROMPTS.md`;
design docs written and committed before code.
**Why:** brief mandates it; also catches AI errors explicitly in the "Where the AI was
wrong" section below.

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
