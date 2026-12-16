"""Static configuration: tariffs, shifts, machine profiles, users, meter assignments.

All times-of-day are IST (Asia/Kolkata). All storage is UTC.
"""
from datetime import time
from decimal import Decimal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# (band, start_ist, end_ist, rate). Off-Peak wraps midnight.
TARIFF_BANDS = [
    ("Peak", time(18, 0), time(22, 0), Decimal("10.50")),
    ("Normal", time(6, 0), time(18, 0), Decimal("8.00")),
    ("Off-Peak", time(22, 0), time(6, 0), Decimal("6.00")),
]

# (shift, start_ist, end_ist). Shift C (22:00-06:00) is attributed to the day it started.
SHIFTS = [
    ("A", time(6, 0), time(14, 0)),
    ("B", time(14, 0), time(22, 0)),
    ("C", time(22, 0), time(6, 0)),
]

# (cell, machine, type, rated_max_kw, off_threshold_kw, idle_max_kw)
MACHINE_PROFILES = [
    ("C1", "M01", "VMC-850", "15.0", "0.15", "1.80"),
    ("C1", "M02", "VMC-850", "15.0", "0.15", "1.80"),
    ("C1", "M03", "CNC Lathe", "11.0", "0.10", "1.20"),
    ("C1", "M04", "CNC Lathe", "11.0", "0.10", "1.20"),
    ("C2", "M05", "5-Axis Mill", "22.0", "0.20", "2.50"),
    ("C2", "M06", "5-Axis Mill", "22.0", "0.20", "2.50"),
    ("C2", "M07", "Surface Grinder", "7.5", "0.10", "0.90"),
    ("C2", "M08", "Surface Grinder", "7.5", "0.10", "0.90"),
    ("C3", "M09", "Boring Mill", "18.5", "0.20", "2.20"),
    ("C3", "M10", "Boring Mill", "18.5", "0.20", "2.20"),
    ("C3", "M11", "HMC-500", "18.5", "0.20", "2.20"),
    ("C3", "M12", "HMC-500", "18.5", "0.20", "2.20"),
]

# (user_id, name, role, email, password) — hardcoded placeholder portal logins
# (password 12345 for everyone; documented in README.md)
USERS = [
    ("1111", "Ramesh", "supervisor", "supervisor@cnc.com", "12345"),
    ("2222", "Anitha", "supervisor", "supervisor.anitha@cnc.com", "12345"),
    ("3333", "Meenakshi", "maintenance", "maintenance@cnc.com", "12345"),
    ("4444", "Kavitha", "manager", "manager@cnc.com", "12345"),
    ("5555", "Prakash", "it_admin", "itadmin@cnc.com", "12345"),
]

# Time-bounded meter <-> machine identity (SD-06 / ADR-005).
# (meter_id, machine_id, valid_from_utc, valid_to_utc_or_None, baseline_kwh, scale_factor)
PLANT_START = "2026-11-01T00:00:00Z"
M05_SWAP_UTC = "2026-11-10T04:30:00Z"  # 10:00 IST: EM-05A -> EM-05B, CT ratio changed
METER_ASSIGNMENTS = []
for _cell, _m, *_rest in MACHINE_PROFILES:
    if _m == "M05":
        continue
    METER_ASSIGNMENTS.append((f"EM-{_m[1:]}A", _m, PLANT_START, None, "0", "1"))
METER_ASSIGNMENTS += [
    ("EM-05A", "M05", PLANT_START, M05_SWAP_UTC, "0", "1"),
    ("EM-05B", "M05", M05_SWAP_UTC, None, "0", "1"),
]

ALERT_RULES = {
    "overload_sustain_s": 60,      # SD-09
    "overload_hysteresis": Decimal("0.90"),  # clear at <= 90% of rated (SD-14)
    "idle_minutes": 15,            # SD-14
    "trip_debounce_s": 60,         # SD-14
    "fault_consecutive_n": 3,      # SD-14, configurable
    "freshness_hours": 6,          # older than this = recorded incident, not a page
}

CUT_BOUNDARY_IST_TIMES = [time(0, 0), time(6, 0), time(14, 0), time(18, 0), time(22, 0)]
