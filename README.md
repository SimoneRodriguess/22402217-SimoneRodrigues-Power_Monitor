# CNC Power & Energy Monitor — Unit-2 (Q4)

Trust-first portal for 12 CNC machines / 3 cells with clamp-on smart meters pushing JSON over
HTTP. Every number survives duplicates, resets, reordering, meter swaps and tariff/shift
boundaries; raw telemetry is append-only (SQLite triggers block UPDATE/DELETE).

See `DESIGN.md`, `ASSUMPTIONS.md`, `DECISIONS.md` (decision ownership: Simone / AI),
and `PROMPTS.md` (mandatory prompt log).

## Run (Docker)

```bash
docker compose up -d --build
```

Open **http://localhost:8080**. On first start (`SEED_DEMO=1`) the app replays the brief's
sample messy feed (duplicate PKT-003, 8-s spindle spike, −999 fault, EM-05A→EM-05B swap +
odometer reset, UTC out-of-order packets, 17:50→18:10 ToD-boundary crossing).

## Run (no Docker)

```bash
pip install -r requirements.txt
SEED_DEMO=1 DB_PATH=./data/power.db uvicorn app.main:app --host 0.0.0.0 --port 8080
```

## Portal logins (hardcoded placeholders; password is `12345` for everyone)

| Role | Name | Email (username) | Password | Can |
|---|---|---|---|---|
| Supervisor | Ramesh | `supervisor@cnc.com` | `12345` | view, ack + RCA |
| Supervisor | Anitha | `supervisor.anitha@cnc.com` | `12345` | view, ack + RCA |
| Maintenance | Meenakshi | `maintenance@cnc.com` | `12345` | view, ack, corrections, reports, maintenance views, audit |
| Manager | Kavitha | `manager@cnc.com` | `12345` | reports, audit (no ack, no corrections) |
| IT Admin | Prakash | `itadmin@cnc.com` | `12345` | everything + admin views + replay/demo feed |

> These are fake placeholder accounts for the assessment; the login page hint points here.

## What each role sees

- **Supervisor (Ramesh / Anitha):** Floor board of all 12 machines grouped by cell
  (Cutting / Idle / Off, kW, last reading, low-confidence & stale badges), active alerts
  inbox with sound, alert duration, acknowledged history with RCA notes.
  Dashboard **Alert controls**: pause/resume live alerts, **Night mode** toggle, report
  email, and a digest email (Composio adapter) of everything that happened while alerts
  were paused / night mode was on, sent when they re-enable or toggle night mode off.
- **Maintenance (Meenakshi):** everything supervisors see, plus fault register
  (−999 / null counts + packets), meter assignment timeline (EM-05A → EM-05B @10:00,
  CT scale factor, baseline), ingest anomalies, corrections entry (append-only ledger;
  void = reversing row), coverage % & unmetered gaps, raw vs adjusted reports, audit trail.
- **Manager (Kavitha):** Reports tab with per-shift, per-cell, per-machine total kWh,
  cost by ToD band (Peak/Normal/Off-Peak), idle waste kWh + ₹, top 3 wasters per shift or
  ISO week, raw vs adjusted side by side, coverage % and gaps. **Composio emails:**
  end-of-shift report triggered automatically at each shift boundary (06:00 / 14:00 /
  22:00 IST) and a weekly top-3 wasters email (Monday after 06:00 IST for the previous
  ISO week); buttons "Email shift report" / "Email weekly top 3" force-send on demand.
- **IT Admin (Prakash):** System health (`/health`, raw packet count, latest packet UTC,
  freshness window), ingest outcomes (stored / duplicate / conflict), quarantine count,
  conflict samples, users & role permissions, append-only raw packet view, replay feed.

### Email delivery (Composio)

Email is sent through a Composio adapter. Without credentials the message is saved as a
**queued placeholder** in `notification_log` and shown in the app (Recent reports / Manager
mail outbox). To deliver for real, set:

```bash
COMPOSIO_API_KEY=...                 # Composio API key
COMPOSIO_CONNECTED_ACCOUNT_ID=...    # connected Gmail/email account id
COMPOSIO_EMAIL_TOOL=GMAIL_SEND_EMAIL # optional (default)
```

No cloud MQTT / ThingSpeak / AWS — all app data stays on the local box; only the optional
Composio email adapter makes an outbound call when configured.

## Verify the worked numbers

- **ToD boundary (PKT-016→017, M09/EM-09A):** sign in (e.g. `manager@cnc.com` / `12345`) →
  Reports → date `2026-11-10`, shift `B` → M09 shows **kWh 2.8300, cost ₹26.1775**
  (1.4150 kWh @ ₹8.00 Normal = ₹11.32 + 1.4150 kWh @ ₹10.50 Peak = ₹14.8575).
- **No alert storm (PKT-004/005):** Alerts → no overload alert for M01 (17.5 → 6.1 kW in
  8 s never satisfies the 60 s sustained rule).
- **Duplicates:** Audit / Maintenance anomalies → `PKT-003 duplicate` logged, not re-stored.
- **Meter swap (M05):** Reports shift A → M05 coverage 0%, gap
  `2026-11-10T04:00:00Z → 2026-11-10T04:35:00Z` (09:30–10:05 IST) shown; energy never invented.
- **UTC out-of-order (EM-06A):** PKT-013 (08:25Z) arrives before PKT-015 (08:15Z); rebuild
  orders by event time → one clean interval 08:15Z→08:25Z (1.90 kWh).

## API

- `POST /ingest` — gateway push (single or array; UTC `Z` or IST `+05:30`)
- `POST /login` `{email, password}` → returns user + perms; send `X-User-Id` header after
- `GET /machines`, `GET /alerts`, `POST /alerts/{id}/ack` `{rca_note}`
- `GET/PUT /me/prefs`, `POST /me/digest`, `GET /me/notifications`
- `GET /reports/shift?date=&shift=`, `GET /reports/top-wasters?date=&shift=` (or `?week=`)
- `POST /manager/email-shift` `{date, shift}`, `POST /manager/email-weekly` `{week?}`
- `GET /faults`, `GET /assignments`, `POST /corrections`, `POST /corrections/{id}/void`, `GET /admin/overview`
- `GET /audit`, `POST /demo/replay`, `GET /health`
