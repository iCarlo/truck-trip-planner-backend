"""
ELD Generator — converts HOS timeline entries into API-ready log sheet data.

This is the serialization layer between the HOS state machine (hos_calculator.py)
and the React LogSheetCanvas component. It also adds the header fields that
the physical logbook requires (driver info, vehicle info, shipper, miles).

Graph community bridge:
  Logbook [C0] consumes output from Duty Status [C4] via this module.
  Community 8 (Driver Information), 9 (Vehicle Information), 10 (Freight Data)
  all map to the header fields populated here.
"""

from __future__ import annotations
from datetime import date, timedelta
from typing import Any

from trips.services.hos_calculator import (
    TimelineEntry,
    group_by_day,
    compute_day_totals,
)
from trips.services.routing import RouteResult


# ─── Log sheet JSON schema ────────────────────────────────────────────────────
#
# Each log sheet (one per calendar day) has this shape:
#
# {
#   "day": 0,                        # 0-indexed day number
#   "date_label": "Day 1",           # human-readable
#   "header": { ... },               # driver/vehicle/shipper fields
#   "entries": [                     # timeline entries for the canvas
#     {
#       "line": 3,                   # 1-4
#       "start_min": 360,            # minutes from midnight
#       "end_min": 1020,
#       "location": "Chicago, IL",
#       "remark": "Driving",
#       "moving": true,
#       "is_change": true,
#     },
#     ...
#   ],
#   "totals": {
#     "off_duty_hrs": 0,
#     "sleeper_hrs": 9.5,
#     "driving_hrs": 9.5,
#     "on_duty_hrs": 1.0,
#     "total_on_duty_hrs": 10.5,
#   },
#   "miles_today": 472.0,
# }
# ─────────────────────────────────────────────────────────────────────────────


def generate_log_sheets(
    timeline: list[TimelineEntry],
    route: RouteResult,
    trip_start_date: date | None = None,
    driver_name: str = "",
    driver_number: str = "",
    tractor_number: str = "",
    trailer_number: str = "",
    home_terminal: str = "",
    carrier_name: str = "Independent Owner-Operator",
    shipper: str = "",
    commodity: str = "General Freight",
) -> list[dict[str, Any]]:
    """
    Build one log-sheet dict per calendar day from the HOS timeline.
    """
    if trip_start_date is None:
        trip_start_date = date.today()

    days = group_by_day(timeline)
    total_days = max(days.keys()) + 1 if days else 1

    # Apportion driving miles across days proportionally
    miles_by_day = _apportion_miles(days, route.total_miles)

    sheets = []
    for day_num in sorted(days.keys()):
        entries_raw = days[day_num]
        totals = compute_day_totals(entries_raw)

        sheet_date = trip_start_date + timedelta(days=day_num)
        date_label = sheet_date.strftime("%B %d, %Y") + f"  (Day {day_num + 1} of {total_days})"

        sheet = {
            "day": day_num,
            "date_label": date_label,
            "header": {
                # Community 8 — Driver Information Fields
                "driver_name": driver_name,
                "driver_number": driver_number,
                "home_terminal": home_terminal,
                "carrier_name": carrier_name,
                # Community 9 — Vehicle Information (Tractor, Trailer)
                "tractor_number": tractor_number,
                "trailer_number": trailer_number,
                # Community 10 — Shipper and Commodity Information
                "shipper": shipper,
                "commodity": commodity,
            },
            "entries": [_serialize_entry(e) for e in entries_raw],
            "totals": totals,
            "miles_today": miles_by_day.get(day_num, 0.0),
        }
        sheets.append(sheet)

    return sheets


def _serialize_entry(e: TimelineEntry) -> dict[str, Any]:
    return {
        "line": e.line,
        "start_min": e.start_min,
        "end_min": e.end_min,
        "duration_min": e.duration_min,
        "location": e.location,
        "remark": e.remark,
        "moving": e.moving,
        "is_change": e.is_change,
    }


def _apportion_miles(
    days: dict[int, list[TimelineEntry]],
    total_miles: float,
) -> dict[int, float]:
    """
    Distribute total trip miles across days proportional to driving time on each day.
    Only Line 3 (Driving) entries contribute.
    """
    drive_min_per_day: dict[int, int] = {}
    for day_num, entries in days.items():
        drive_min_per_day[day_num] = sum(
            e.duration_min for e in entries if e.line == 3
        )

    total_drive_min = sum(drive_min_per_day.values())
    if total_drive_min == 0:
        return {d: 0.0 for d in days}

    return {
        day_num: round(total_miles * (mins / total_drive_min), 1)
        for day_num, mins in drive_min_per_day.items()
    }
