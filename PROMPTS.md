# PROMPTS — AI prompt log (chronological, raw)

Tool: OpenCode desktop, model GLM (provider: opencode-go). Every user prompt is logged
verbatim, in order, including short/failed ones. Date: 2026-12-16.

---

### P-001
> is the git initialized for this?

### P-002
> ok lets begin

### P-003
> understand this, we will be building our project around this
>
> *(attached: `Q4 Power Monitor Candidate Brief.pdf` — the full candidate brief)*

### P-004
> also which github account is this connected to rn?

### P-005
> ok so what we mainly need to focus on is trust as well, The brief is a trust problem more
> than a feature problem. Every number must survive duplicates, resets, reordering, swaps
> and boundaries, and the raw data must never be altered....

### P-006
> no it should be committed to a public github repo

### P-007
> please change the repo name to 22402217-SimoneRodrigues-Power_Monitor

### P-008
> Duplicates. packet_id is unique. A duplicate is logged in an ingest log, not re-stored.
> The same ID with a different payload is logged as a conflict.
> Out of order. Order by event time, never arrival time. Derived data is rebuilt per meter,
> so ingest order doesn't change the result.
> Energy. Use the odometer delta between consecutive valid readings of the same meter. A
> decrease means a reset, so use delta = curr and flag it.
> Faults. Skip fault packets for energy. The next valid delta spans the gap and is flagged.
> Meter swap. Never compute a delta across two meters. Each assignment has a validity range
> and a baseline odometer.
> Boundaries. Split each interval pro rata by time at ToD, shift and day boundaries. Worked
> example for PKT-016→017: 2.83 kWh over 17:50–18:10 gives 1.415 kWh at Rs 8.00 plus 1.415
> kWh at Rs 10.50, which is Rs 26.1775. Use Decimal/numeric, never floats.
> Time zones. Store UTC. Compute shifts and tariffs in Asia/Kolkata. Shift C is attributed
> to the day it started.
> Spike. An overload needs kw > rated_max continuously for at least 60 s of event time.
> PKT-004 and PKT-005 are 8 s apart, so no alert.
> Buffer flush after a LAN drop. Alert only on current conditions. Old packets are recorded
> as historical incidents and don't page anyone. remember this

### P-009
> Backend Python 3.12 + FastAPI + Pydantic v2 Strict validation, Decimal, zoneinfo, fast to
> write.4

### P-010
> Shall I write DESIGN.md + ASSUMPTIONS.md (plus the PROMPTS.md log covering our
> conversation so far) and make the first commit + push now? yes

---

## Note on gap

- Prompts between P-010 and P-011 (the data-model spec and the decision-ownership
  instruction) were withheld from this log at the candidate's explicit request; they are
  captured in substance in `DECISIONS.md` (SD-12…SD-17) instead.

---

### P-011
> I want you to Log prompts from now on. Paste each raw prompt into PROMPTS.md..then Start
> Docker Desktop and confirm docker info works.
> Verify: docker compose up -d --build, open http://localhost:8080, replay the sample feed,
> and check the worked numbers (Rs 26.1775 for M09, and no overload alert for PKT-004).

### P-012
> Let's begin building!! The pipeline must be as follows: we have an api that gets all the
> alerts from the meter...now the meter gives the raw data, validate and normalise the
> timezones etc. after that we need to be ingesting the data; that is ingesting the raw
> fields since that is non negotiable. after that we must derive and calculate everything
> required(we'll go over this in detail in a while....and then all this info should be
> pushed to the dashboard, as of now there must be different authentications for different
> people and specializations in their roles according to what the pdf mentioned as well.
> with this an decisions taken by you apart from this, please mention them to me

### P-013
> *(screenshot of the dashboard signed in as Ramesh, machine states table rendered —
> confirming the login fix works)*

---

### P-012
> explain all the calculations that need to be done in this app, explain what an odometer is and list all the necessary calculations and what must be visible on the dashboard and to whom?(im assuming there must be different things visible to different positions of people in this)

---

## Failed / corrective exchanges

- **P-003 follow-up (tooling):** the assistant's native PDF reader was unavailable for the
  attached PDF (model limitation). Text was recovered by extracting with `pypdf` in an
  isolated temp venv. A first attempt to install `pypdf` via a broken system Python
  (`py.exe`, missing library prefix) leaked `Lib/` and `Scripts/` into the project
  directory; both were removed immediately and the environment was rebuilt in the temp
  directory. The corrected prompt chain that produced the brief transcript is P-003 itself
  (single user prompt; the retries were tool-level, not new user prompts).
- **P-006 (correction):** user overrode the brief's "private repo" wording — the repository
  must be **public**. Repo renamed per P-007 accordingly.
