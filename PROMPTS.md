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

### P-014
> ow do you compute kWh accurately when kwh_total resets to zero mid-shift, packets arrive out of order (PKT-015 after PKT-013), or duplicate packet_ids arrive?
> How do you model the time-bounded mapping between meter_id and machine_id so M05 seamlessly aggregates EM-05A (before 10:00) and EM-05B (after 10:00)?
> How do you allocate energy and cost for an interval crossing a ToD tariff boundary (17:50 to 18:10) or a shift boundary (21:50 to 22:10)?
> How do you prevent false overload alerts on 8-second startup spikes while still catching genuine sustained overloads or 15-minute idle waste? have we answered these yet?

### P-015
> for ramesh now, he needs to know what machines are cutting, idle and off....so we will
> give him options in his dashboard which say to enable alerts or to disable alerts.....have
> a night mode toggle button that is toggleable so that he wont be spammed at night; he can
> ytoggle this when required... can we spin up composio and connect it with his email(a
> placeholder for now) that gives an update to him whenever he switches off his alrts? like
> a complete report.... during the time that he switched off the alerts and if he toggled
> night mode then in the morning. also when he acknowledges an alertrs add an RCA note and
> save it....better to have this logged in the db as well

### P-016
> also make the entire ui better....his dashborad must have cards or atleast something that
> looks good when visiting and not a government website feel; make it practical as well;
> there shouldnt be a huge tradeoff because of the graphics but make the presentation nice.

### P-017
> Supervisor — Ramesh, Anitha	Live floor board: all 12 machines grouped by cell with state
> (Cutting / Idle / Off), current kW, last reading time, low-confidence/stale badge; active
> alerts inbox with sound; alert details (machine, type, first/last seen, duration);
> history of acknowledged alerts with RCA notes; live idle >15 min and trip alerts
> View, acknowledge alert with RCA note
> Maintenance — Meenakshi	Everything supervisors see, plus: meter health / fault register
> (fault packet counts, −999/null readings), ingest anomalies (duplicates, conflicts,
> quarantine), meter assignment timeline (e.g. M05: EM-05A → EM-05B at 10:00, CT scale
> factor, baseline), energy & peak-vs-time reports excluding faults, coverage % and
> unmetered gaps (e.g. M05 09:30–10:05), corrections ledger (post correction with who/why),
> raw vs adjusted comparison, audit trail	View, ack, post corrections
> Manager — Kavitha	Per-shift, per-cell, per-machine reports: total kWh, cost by ToD band
> (Peak/Normal/Off-Peak), idle waste kWh + ₹, top 3 energy-wasting machines per shift/week,
> cell roll-ups, raw vs adjusted side by side, coverage %, trend/peak kW; no operational
> alert-noise focus	View, audit/report views; no ack, no corrections
> IT Admin — Prakash	System health (/health, raw packet count), ingest log
> (stored/duplicate/conflict/invalid), quarantine, conflict samples, user/role permissions,
> data freshness; everything above as admin; replay/demo feed control...make the sign in
> better....in the readme you can add the 12345 as password for everyone but make the logins
> typeaBLE... make the input or user account as supervisor@cnc.com(fake placeholders,
> hardcode them for each position) and have a 12345 easy type password for each that you
> mention in the readme...in the username; this is a portal btws so make it look like a good
> portal with a good login page etc. and in the user name and password in grey write Hint:
> It's mentioned in the project Readme...aLL THESE LOGINS must be in the readme!

### P-018
> Even for for kavita...avitha, Plant Manager (email)
> "Give me trustworthy per-shift and per-cell numbers: total kWh, energy cost under
> Time-of-Day tariffs (Peak/Normal/Off  peak), and idle waste (kWh and rupees burned while
> idle). Show me the top 3 energy-wasting machines per shift/week. this give her this info
> via a composio integration of mails triggered every shift. and a separate email of the
> top 3 triggered every week.

### P-019
> run a bugbot over this. check for any issues with calculations and the functioning.
> Solve the same reliably. ensure that trust is maintained throughtout. the duplicates,
> energy spikes, etc are handled and that per user display etc is handled as well

### P-020
> Also do not over engineer the solutions, ensure good coding practices are followed and
> that the fixes do not cause regressions in the code that already exists

### P-021
> "voding" → coding; "bacakend" → backend; "keeping in mid" → keeping in mind; "an api that
> gives the logs" → "an ingest API that receives meter logs"; "logic" punctuation in the
> stakeholder sentence.only fix this

### P-022
> Two different email flows, not one.
> Supervisor digest → Ramesh/Anitha pausing alerts or toggling night mode off triggers a
> report email of alerts/events during the silenced period.
> Manager reports → Kavitha gets an end-of-shift report at each shift boundary and a weekly
> top-3 energy-wasters email (Monday after 06:00 IST), unrelated to alert silencing. Your
> sentence blends these; split them.  it's role-based views, only add these and keep it as is.
> push as writeup.md file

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
