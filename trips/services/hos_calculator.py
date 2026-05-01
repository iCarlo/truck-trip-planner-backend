"""
HOS State Machine — 70-hr/8-day property-carrying driver.

Graph community bridge: Duty Status [C4] bridges Logbook Tracking [C0]
and Operational Procedures [C3]. This module owns the C4 state transitions
and produces the timeline data C0 (LogSheetCanvas) consumes.

Assumptions (hardcoded per assessment):
  - Property-carrying driver, 70 hrs / 8-day cycle
  - No adverse driving conditions (no 2-hr extension)
  - Fueling at least once every 1,000 miles (30 min, Line 4)
  - 1 hour for pickup and 1 hour for dropoff (both Line 4)
  - Pre-trip inspection at start of each driving day (30 min, Line 4)
  - Trip starts at 06:00 local time on Day 0

HOS limits:
  - 11 hours driving after 10 consecutive hours off duty
  - 14-hour on-duty window (clock starts when first going on-duty)
  - 30-minute break required after 8 cumulative hours of driving
  - 10 consecutive hours off duty required to reset 11/14-hr clocks
  - 70 hours on-duty in any 8 consecutive days (input: current cycle used)

Duty status lines (matches physical logbook):
  Line 1 = Off Duty
  Line 2 = Sleeper Berth
  Line 3 = Driving
  Line 4 = On-Duty / Not Driving
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Literal

# ─── Constants ────────────────────────────────────────────────────────────────

TRIP_START_MIN = 6 * 60          # 06:00 — absolute minutes from midnight Day 0
PRE_TRIP_MIN   = 30              # pre-trip inspection + TIV duration
FUEL_STOP_MIN  = 30              # fueling stop duration
PICKUP_MIN     = 60              # 1 hr pickup (Line 4)
DROPOFF_MIN    = 60              # 1 hr dropoff (Line 4)
BREAK_30_MIN   = 30              # mandatory 30-min break duration
BREAK_10HR_MIN = 10 * 60         # 10-hr off-duty break duration

MAX_DRIVE_MIN         = 11 * 60  # 11-hr driving limit per shift
MAX_WINDOW_MIN        = 14 * 60  # 14-hr on-duty window per shift
DRIVE_BREAK_TRIGGER   = 8 * 60   # 30-min break required after 8 hrs driving
FUEL_INTERVAL_MILES   = 1_000    # fueling interval
CYCLE_LIMIT_MIN       = 70 * 60  # 70-hr cycle cap

Line = Literal[1, 2, 3, 4]

# ─── Data types ───────────────────────────────────────────────────────────────

@dataclass
class TripEvent:
    """A single waypoint event in the trip (produced by routing.py)."""
    type: Literal["pickup", "dropoff", "fuel", "drive_segment"]
    location: str       # "City, ST"
    miles: float        # miles driven TO reach this event
    drive_hrs: float    # hours of driving to reach this event


@dataclass
class TimelineEntry:
    """One continuous block on a single log sheet day."""
    day: int            # 0-indexed calendar day from trip start
    line: Line          # duty status line (1-4)
    start_min: int      # minutes from midnight (0–1439)
    end_min: int        # minutes from midnight (0–1439); may equal start_min if crossing midnight
    location: str       # city, state at start of this entry
    remark: str         # remark section text (only shown at duty-status changes)
    moving: bool = False        # True = truck is moving (no bracket on logbook)
    is_change: bool = True      # True = print remark + tick mark at start_min

    @property
    def duration_min(self) -> int:
        if self.end_min >= self.start_min:
            return self.end_min - self.start_min
        # Crosses midnight
        return (24 * 60 - self.start_min) + self.end_min

    @property
    def duration_hrs(self) -> float:
        return self.duration_min / 60


@dataclass
class SimState:
    """Mutable simulation state — the HOS state machine's registers."""
    abs_min: int = TRIP_START_MIN     # absolute minutes from midnight Day 0
    drive_today_min: int = 0          # resets after 10-hr break
    on_duty_today_min: int = 0        # resets after 10-hr break
    window_start_min: int = TRIP_START_MIN  # when current on-duty window opened
    drive_since_break_min: int = 0    # resets after 30-min break
    cycle_used_min: int = 0           # running 70-hr counter
    entries: list[TimelineEntry] = field(default_factory=list)

    # ── Derived properties ────────────────────────────────────────────────────

    @property
    def day(self) -> int:
        return self.abs_min // (24 * 60)

    @property
    def time_of_day_min(self) -> int:
        return self.abs_min % (24 * 60)

    @property
    def drive_remaining_min(self) -> int:
        """Minutes of driving left before 11-hr limit."""
        return max(0, MAX_DRIVE_MIN - self.drive_today_min)

    @property
    def window_remaining_min(self) -> int:
        """Minutes left in the 14-hr on-duty window."""
        elapsed = self.abs_min - self.window_start_min
        return max(0, MAX_WINDOW_MIN - elapsed)

    @property
    def break_needed(self) -> bool:
        return self.drive_since_break_min >= DRIVE_BREAK_TRIGGER

    @property
    def cycle_remaining_min(self) -> int:
        return max(0, CYCLE_LIMIT_MIN - self.cycle_used_min)

    # ── Headroom: smallest of all three limits ────────────────────────────────

    def drive_headroom_min(self) -> int:
        """How many minutes we can drive before something forces a stop."""
        return min(
            self.drive_remaining_min,
            self.window_remaining_min,
            # If break needed, 0 headroom; else minutes until break trigger
            0 if self.break_needed
            else (DRIVE_BREAK_TRIGGER - self.drive_since_break_min),
            self.cycle_remaining_min,
        )


# ─── Core simulation ──────────────────────────────────────────────────────────

def simulate(events: list[TripEvent], current_cycle_hrs: float) -> list[TimelineEntry]:
    """
    Run the HOS state machine over a list of TripEvents.
    Returns a flat list of TimelineEntry objects spanning all calendar days.
    """
    cycle_used_min = int(current_cycle_hrs * 60)

    # Guard: ensure there are enough cycle hours for the minimum required on-duty events
    # (pre-trip 30 min + pickup 60 min + dropoff 60 min = 150 min minimum)
    MIN_CYCLE_NEEDED_MIN = PRE_TRIP_MIN + PICKUP_MIN + DROPOFF_MIN
    if cycle_used_min > CYCLE_LIMIT_MIN - MIN_CYCLE_NEEDED_MIN:
        remaining_hrs = (CYCLE_LIMIT_MIN - cycle_used_min) / 60
        raise ValueError(
            f"Insufficient cycle hours remaining ({remaining_hrs:.1f} hrs left). "
            f"A minimum of {MIN_CYCLE_NEEDED_MIN / 60:.1f} hrs of on-duty time is required "
            f"for pickup, dropoff, and pre-trip inspection."
        )

    state = SimState(cycle_used_min=cycle_used_min)

    # Every trip starts with a pre-trip inspection on Day 0
    _add(state, line=4, duration_min=PRE_TRIP_MIN,
         location=events[0].location if events else "Origin",
         remark="Pre-trip inspection + TIV", moving=False)

    for event in events:
        if event.type == "pickup":
            _ensure_drive_capacity(state, event.location)
            _add(state, line=4, duration_min=PICKUP_MIN,
                 location=event.location, remark="Loading freight — pickup", moving=False)

        elif event.type == "dropoff":
            _ensure_drive_capacity(state, event.location)
            _add(state, line=4, duration_min=DROPOFF_MIN,
                 location=event.location, remark="Unloading freight — dropoff", moving=False)

        elif event.type == "fuel":
            _ensure_drive_capacity(state, event.location)
            _add(state, line=4, duration_min=FUEL_STOP_MIN,
                 location=event.location, remark="Fueling", moving=False)

        elif event.type == "drive_segment":
            _drive_segment(state, event)

    # End of trip: take a 10-hr break (show full rest)
    _take_10hr_break(state, state.entries[-1].location if state.entries else "Destination")

    return state.entries


# ─── Private helpers ──────────────────────────────────────────────────────────

def _add(state: SimState, *, line: Line, duration_min: int,
         location: str, remark: str, moving: bool, is_change: bool = True) -> None:
    """
    Append a TimelineEntry to state, splitting across midnight boundaries.
    Advances state.abs_min and updates counters.
    """
    remaining = duration_min

    while remaining > 0:
        tod = state.time_of_day_min
        until_midnight = 24 * 60 - tod

        chunk = min(remaining, until_midnight)
        is_first_chunk = (chunk == duration_min or remaining == duration_min)

        entry = TimelineEntry(
            day=state.day,
            line=line,
            start_min=tod,
            end_min=(tod + chunk) % (24 * 60),
            location=location,
            remark=remark,
            moving=moving,
            is_change=is_change and is_first_chunk,
        )
        state.entries.append(entry)

        # Update counters
        state.abs_min += chunk
        if line in (3, 4):
            state.on_duty_today_min += chunk
            state.cycle_used_min += chunk
        if line == 3:
            state.drive_today_min += chunk
            state.drive_since_break_min += chunk

        remaining -= chunk

        # If we crossed midnight, the next chunk starts a new day
        # Mark subsequent chunks as not-change (no extra remark tick)
        is_change = False


def _drive_segment(state: SimState, event: TripEvent) -> None:
    """
    Drive `event.drive_hrs` hours worth of distance, inserting breaks and
    rest periods as required by HOS rules.
    """
    drive_min_left = int(event.drive_hrs * 60)
    location = event.location
    MAX_BREAKS = 30  # safety limit to prevent infinite loop when cycle is exhausted

    breaks_taken = 0
    while drive_min_left > 0:
        # Check if we need a 30-min break before driving
        if state.break_needed:
            _take_30min_break(state, location)

        headroom = state.drive_headroom_min()

        if headroom <= 0:
            # Hit a limit — determine if it's a cycle exhaustion
            if state.cycle_remaining_min <= 0:
                raise ValueError(
                    "Trip exceeds the remaining 70-hour cycle. The driver cannot legally "
                    "complete this route with the available on-duty hours. Please reduce "
                    "the trip distance or start with fewer cycle hours used."
                )
            breaks_taken += 1
            if breaks_taken > MAX_BREAKS:
                raise ValueError(
                    "Trip calculation error: too many rest breaks required. "
                    "The trip may be too long for the available cycle hours."
                )
            _take_10hr_break(state, location)
            continue

        chunk = min(drive_min_left, headroom)
        _add(state, line=3, duration_min=chunk,
             location=location, remark="Driving", moving=True)
        drive_min_left -= chunk


def _take_30min_break(state: SimState, location: str) -> None:
    """Insert a mandatory 30-minute off-duty break (resets drive_since_break)."""
    _add(state, line=1, duration_min=BREAK_30_MIN,
         location=location, remark="30-minute break (HOS required)", moving=False)
    state.drive_since_break_min = 0


def _take_10hr_break(state: SimState, location: str) -> None:
    """
    Insert a 10-hour off-duty rest period.
    Per logbook convention: first ~1.5 hrs Off-Duty (Line 1), remainder Sleeper Berth (Line 2).
    Resets drive_today, on_duty_today, drive_since_break, and window_start.
    """
    OFF_DUTY_BEFORE_SLEEPER = 90   # 1.5 hrs off-duty before moving to sleeper berth
    sleeper_min = BREAK_10HR_MIN - OFF_DUTY_BEFORE_SLEEPER

    _add(state, line=1, duration_min=OFF_DUTY_BEFORE_SLEEPER,
         location=location, remark="Start of 10-hr break", moving=False)
    _add(state, line=2, duration_min=sleeper_min,
         location=location, remark="Sleeper berth", moving=False, is_change=True)

    # Reset per-shift counters
    state.drive_today_min = 0
    state.on_duty_today_min = 0
    state.drive_since_break_min = 0
    state.window_start_min = state.abs_min

    # Next day starts with a new pre-trip
    _add(state, line=4, duration_min=PRE_TRIP_MIN,
         location=location, remark="Pre-trip inspection + TIV", moving=False)


def _ensure_drive_capacity(state: SimState, location: str) -> None:
    """
    Before a stationary on-duty event, verify we still have on-duty window.
    If the 14-hr window would expire during the event, take a break first.
    The window check uses 60 minutes as a conservative buffer (pickup/dropoff/fuel are ≤60 min).
    """
    if state.window_remaining_min < 60 or state.cycle_remaining_min < 60:
        _take_10hr_break(state, location)


# ─── Grouping helper for the report ───────────────────────────────────────────

def group_by_day(entries: list[TimelineEntry]) -> dict[int, list[TimelineEntry]]:
    """Group timeline entries by calendar day for log sheet rendering."""
    days: dict[int, list[TimelineEntry]] = {}
    for e in entries:
        days.setdefault(e.day, []).append(e)
    return days


def compute_day_totals(day_entries: list[TimelineEntry]) -> dict[str, float]:
    """
    Compute hours per line for a single day's entries.
    The four line totals must sum to 24 hours (gaps = off-duty).
    """
    totals = {1: 0, 2: 0, 3: 0, 4: 0}
    for e in day_entries:
        totals[e.line] += e.duration_min

    # Any unaccounted time is implicitly Off-Duty (Line 1) — gaps in the grid
    accounted = sum(totals.values())
    totals[1] += max(0, 24 * 60 - accounted)

    return {
        "off_duty_hrs": round(totals[1] / 60, 2),
        "sleeper_hrs": round(totals[2] / 60, 2),
        "driving_hrs": round(totals[3] / 60, 2),
        "on_duty_hrs": round(totals[4] / 60, 2),
        "total_on_duty_hrs": round((totals[3] + totals[4]) / 60, 2),
    }
