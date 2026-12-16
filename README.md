# CNC Power & Energy Monitor — Unit-2 (Q4)

Trust-first monitor for 12 CNC machines / 3 cells with clamp-on smart meters pushing JSON
over HTTP. Every number survives duplicates, resets, reordering, meter swaps and
tariff/shift boundaries; raw telemetry is append-only (DB-trigger enforced).

See `DESIGN.md`, `ASSUMPTIONS.md`, `DECISIONS.md` (decision ownership: Simone / AI),
and `PROMPTS.md` (mandatory prompt log).

## Run (Docker)

```bash
docker compose up -d --build
```

Open http://localhost:8080. The app auto-seeds the brief's sample messy feed
(duplicate PKT-003, 8-s spindle spike, −999 fault, EM-05A→EM-05B swap + odometer reset,
UTC out-of-order packets, 17:50→18:10 ToD-boundary crossing) on first start (`SEED_DEMO=1`).

## Run (no Docker)

```bash
pip install -r requirements.txt
SEED_DEMO=1 DB_PATH=./data/power.db uvicorn app.main:app --host 0.0.0.0 --port 8080
```

## Sign-in (role-based, per the brief's plant facts)

| User id | Name | Role | Can |
|---|---|---|---|
| 1111 | Ramesh | supervisor | view, ack + RCA |
| 2222 | Anitha | supervisor | view, ack + RCA |
| 3333 | Meenakshi | maintenance | view, ack + RCA, corrections |
| 4444 | Kavitha | manager | view, audit |
| 5555 | Prakash | it_admin | view, ack, corrections, audit, replay |

## Verify the worked numbers

- **ToD boundary (PKT-016→017, M09/EM-09A):** sign in, Reports → date `2026-11-10`, shift `B`
  → M09 row shows **kWh 2.8300, cost ₹26.1775** (1.415 kWh @ ₹8.00 + 1.415 kWh @ ₹10.50).
- **No alert storm (PKT-004/005):** Alerts → no overload alert exists for M01; the
  17.5 kW → 6.1 kW 8-second surge never reaches the 60 s sustained rule.
- **Duplicates:** Audit → ingest log shows `PKT-003 duplicate`.
- **Meter swap (M05):** Reports → shift A shows M05 coverage with the **09:30–10:05 gap** —
  energy is never invented for it.
- **UTC out-of-order (EM-06A):** PKT-013 (08:25Z) arrives before PKT-015 (08:15Z); the
  rebuild orders by event time, giving one clean 13:45→13:55 IST interval (1.90 kWh).

## API

- `POST /ingest` — gateway push (single packet or array; UTC `Z` or IST `+05:30` accepted)
- `POST /login` → then `X-User-Id` header
- `GET /machines`, `GET /alerts`, `POST /alerts/{id}/ack`
- `GET /reports/shift?date=&shift=`, `GET /reports/top-wasters?date=&shift=` (or `?week=`)
- `POST /corrections` (maintenance), `GET /audit` (manager/it_admin), `GET /health`
