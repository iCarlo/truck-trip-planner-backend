# Trucking ELD — Backend

Django REST API that powers the ELD Trip Planner. It geocodes locations, calculates FMCSA-compliant Hours of Service (HOS), and generates per-day ELD log sheet data ready for the frontend canvas.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [API Reference](#api-reference)
- [Service Layer](#service-layer)
  - [Routing Service](#routing-service)
  - [HOS Calculator](#hos-calculator)
  - [ELD Generator](#eld-generator)
- [Configuration & Environment Variables](#configuration--environment-variables)
- [Local Development](#local-development)
- [Deployment (Render)](#deployment-render)
- [HOS Rules Reference](#hos-rules-reference)

---

## Overview

The backend is a stateless Django application — it holds **no trip data** between requests. Every `POST /api/trips/plan/` call runs the full pipeline:

1. **Geocode** all three locations (current → pickup → dropoff).
2. **Route** the trip (real road geometry via OpenRouteService, or straight-line haversine fallback).
3. **Simulate** the trip through the FMCSA 70-hr/8-day HOS state machine.
4. **Generate** per-day ELD log sheet objects for the frontend.

---

## Architecture

```
Request
  └── TripPlanView (views.py)
        ├── TripPlanRequestSerializer   — validates + types input
        ├── routing.get_route()         — geocode + road geometry
        ├── routing.build_trip_events() — ordered TripEvent list
        ├── hos_calculator.simulate()   — HOS state machine → timeline
        └── eld_generator.generate_log_sheets() → log sheet JSON
```

The three services are **pure functions** (no I/O side effects beyond external HTTP calls to ORS/Nominatim). They are independently testable.

---

## Project Structure

```
backend/
├── manage.py
├── requirements.txt
├── Procfile                      # Gunicorn entry point for Render
├── build.sh                      # Render build script (collectstatic)
├── .env.example                  # Environment variable template
├── trucking_eld/
│   ├── settings.py               # Django settings (env-driven)
│   ├── urls.py                   # Root URL conf → /api/
│   ├── middleware.py             # Request timing + logging middleware
│   └── wsgi.py
└── trips/
    ├── apps.py
    ├── serializers.py            # Input validation (DRF Serializer)
    ├── urls.py                   # /api/trips/plan/ + /api/health/
    ├── views.py                  # TripPlanView, HealthView
    └── services/
        ├── routing.py            # Geocoding + route segments + trip events
        ├── hos_calculator.py     # FMCSA HOS state machine
        └── eld_generator.py      # Timeline → log sheet JSON
```

---

## API Reference

### `POST /api/trips/plan/`

Plans a full trip and returns route geometry, HOS timeline, and log sheets.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `current_location` | string | ✓ | Driver's current location (geocodable address) |
| `pickup_location` | string | ✓ | Freight pickup address |
| `dropoff_location` | string | ✓ | Freight dropoff address |
| `current_cycle_used_hrs` | float `[0–70]` | ✓ | Hours already used in the 70-hr/8-day cycle |
| `trip_start_date` | date `YYYY-MM-DD` | — | Defaults to today if omitted |
| `driver_name` | string | — | Printed on log sheet header |
| `driver_number` | string | — | Driver ID / CDL number |
| `tractor_number` | string | — | Tractor unit number |
| `trailer_number` | string | — | Trailer unit number |
| `home_terminal` | string | — | Home terminal address |
| `carrier_name` | string | — | Carrier / company name |
| `shipper` | string | — | Shipper name |
| `commodity` | string | — | Freight commodity (default: `"General Freight"`) |

**Response body**

```jsonc
{
  "route": {
    "total_miles": 1842.3,
    "total_drive_hrs": 33.5,
    "waypoints": [
      { "name": "Chicago, IL", "type": "start",   "coords": [-87.6298, 41.8781] },
      { "name": "St. Louis, MO", "type": "pickup", "coords": [-90.1994, 38.6270] },
      { "name": "Dallas, TX",  "type": "dropoff", "coords": [-96.7970, 32.7767] },
      { "name": "Fuel Stop #1", "type": "fuel",   "coords": [-94.5, 37.1] },
      { "name": "Rest: Joplin, MO", "type": "rest", "coords": [-94.5133, 37.0842] }
    ],
    "all_coords": [[-87.6298, 41.8781], ...]   // full polyline [lon, lat]
  },
  "log_sheets": [
    {
      "day": 0,
      "date_label": "Day 1 — Mon May 04",
      "header": { "driver_name": "...", "tractor_number": "...", ... },
      "entries": [
        { "line": 4, "start_min": 360, "end_min": 390, "duration_min": 30,
          "location": "Chicago, IL", "remark": "Pre-trip inspection", "moving": false, "is_change": true },
        { "line": 3, "start_min": 390, "end_min": 870, "duration_min": 480,
          "location": "St. Louis, MO", "remark": "Driving", "moving": true, "is_change": true },
        ...
      ],
      "totals": {
        "off_duty_hrs": 0, "sleeper_hrs": 0,
        "driving_hrs": 9.5, "on_duty_hrs": 1.5,
        "total_on_duty_hrs": 11.0
      },
      "miles_today": 521.0
    }
  ],
  "summary": {
    "total_miles": 1842.3,
    "total_drive_hrs": 33.5,
    "num_log_sheets": 4
  }
}
```

**Error responses**

| Status | Cause |
|---|---|
| `400 Bad Request` | Invalid / missing input fields (serializer errors) |
| `422 Unprocessable Entity` | Geocoding failed for a location |
| `429` (re-raised as `400`) | ORS rate limit reached |
| `500 Internal Server Error` | Unexpected routing or HOS error |

---

### `GET /api/health/`

Returns `{"status": "ok"}`. Used by Render health checks and uptime monitors.

---

## Service Layer

### Routing Service

**File:** `trips/services/routing.py`

Responsible for geocoding addresses and fetching road geometry.

**Geocoding strategy (cascading fallback)**

1. If `ORS_API_KEY` is set → try OpenRouteService geocoding (`/v2/geocode/search`).
2. On any ORS failure → fall back to **Nominatim** (OpenStreetMap), no key required, rate-limited to 1 req/s.

**Route calculation**

- If `ORS_API_KEY` is set → calls ORS `/v2/directions/driving-hgv/geojson` to get real road distances, durations, and a detailed polyline.
- Without key → **haversine straight-line** fallback (conservative 55 mph average).

**Fuel stop injection**

Fuel stops are automatically inserted into `waypoints` every `FUEL_INTERVAL_MILES` (1,000 miles) using linear interpolation along the polyline geometry.

**Key types**

| Type | Description |
|---|---|
| `RouteSegment` | A single leg (from → to) with miles, drive hours, and polyline geometry |
| `RouteResult` | All segments combined; includes full polyline and all waypoints |

---

### HOS Calculator

**File:** `trips/services/hos_calculator.py`

Implements the FMCSA **70-hr/8-day property-carrying driver** ruleset as a deterministic state machine.

**Enforced rules**

| Rule | Limit |
|---|---|
| Driving limit per shift | 11 hours |
| On-duty window per shift | 14 hours (clock starts on first on-duty) |
| Mandatory break | 30 min after 8 cumulative driving hours |
| Off-duty reset | 10 consecutive hours off duty |
| Cycle cap | 70 hours on-duty in any 8 consecutive days |
| Fuel stops | Every 1,000 miles (30 min, Line 4) |
| Pickup / Dropoff | 1 hour each (Line 4) |
| Pre-trip inspection | 30 min at the start of each driving day (Line 4) |
| Trip start | 06:00 Day 0 |

**Duty status lines** (matches physical log book)

| Line | Status |
|---|---|
| 1 | Off Duty |
| 2 | Sleeper Berth |
| 3 | Driving |
| 4 | On-Duty / Not Driving |

**Key types**

| Type | Description |
|---|---|
| `TripEvent` | Ordered event (drive segment, pickup, dropoff, fuel) produced by `routing.py` |
| `TimelineEntry` | A single line-change entry in the HOS log (line, start/end minutes, location, remark) |

**Key functions**

| Function | Description |
|---|---|
| `simulate(events, current_cycle_hrs)` | Runs the state machine; returns `list[TimelineEntry]` |
| `group_by_day(timeline)` | Groups entries by calendar day (0-indexed) |
| `compute_day_totals(entries)` | Sums hours per duty status for a single day |

---

### ELD Generator

**File:** `trips/services/eld_generator.py`

Converts the raw `list[TimelineEntry]` output of the HOS calculator into the structured JSON log sheet objects the frontend `LogSheetCanvas` component consumes.

- Groups entries by day via `group_by_day()`.
- Computes per-day duty totals via `compute_day_totals()`.
- Calculates miles driven per day from the `RouteResult`.
- Applies driver/vehicle/shipper header fields from the request.
- Generates `date_label` strings from `trip_start_date` (or today).

---

## Configuration & Environment Variables

Copy `.env.example` to `.env` and fill in values before running locally.

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | `dev-secret-key-change-in-production` | Django secret key — **must be changed in production** |
| `DEBUG` | `True` | Set to `False` in production |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated list of allowed hostnames |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:5173` | Comma-separated frontend origins |
| `ORS_API_KEY` | _(empty)_ | OpenRouteService API key (free tier: 2,000 req/day). Without it, routing uses straight-line haversine distance. Register at [openrouteservice.org](https://openrouteservice.org/) |

---

## Local Development

**Prerequisites:** Python 3.11+

```bash
# 1. Clone and enter the backend directory
cd backend

# 2. Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env — at minimum, leave ORS_API_KEY blank for haversine fallback

# 5. Run database migrations (creates db.sqlite3)
python manage.py migrate

# 6. Start the development server
python manage.py runserver
```

The API will be available at `http://127.0.0.1:8000/api/`.

> **No migrations to author.** The app has no database models — SQLite is only present because Django requires a database backend; it stores no trip data.

---

## Deployment (Render)

The backend is configured for deployment on [Render](https://render.com/) as a **Web Service**.

| Setting | Value |
|---|---|
| Build command | `./build.sh` |
| Start command | `gunicorn trucking_eld.wsgi:application --bind 0.0.0.0:$PORT` |
| Environment | Python 3 |

**Required environment variables on Render:**

| Variable | Notes |
|---|---|
| `SECRET_KEY` | Generate a strong random key |
| `DEBUG` | `False` |
| `ALLOWED_HOSTS` | Your Render service hostname, e.g. `my-app.onrender.com` |
| `CORS_ALLOWED_ORIGINS` | Your Vercel frontend URL, e.g. `https://my-app.vercel.app` |
| `ORS_API_KEY` | Optional — omit to use straight-line fallback |

The `build.sh` script runs `pip install` and `collectstatic`. Static files are served by **WhiteNoise** — no separate static server needed.

---

## HOS Rules Reference

This implementation targets **FMCSA 49 CFR Part 395 — Property-Carrying Driver** rules.

- **11-Hour Driving Limit:** May drive a maximum of 11 hours after 10 consecutive hours off duty.
- **14-Hour Limit:** May not drive beyond the 14th consecutive hour after coming on duty, following 10 consecutive hours off duty.
- **30-Minute Break:** If 8 hours have passed since the end of the driver's last off-duty or sleeper berth period of at least 30 minutes, the driver must take a break.
- **10-Hour Off Duty:** Must take 10 consecutive hours off duty to reset the 11/14-hour clocks.
- **70-Hour/8-Day Limit:** May not drive after 70 hours on duty in any 8 consecutive days.

> Adverse conditions extension and split sleeper berth provisions are **not implemented** in this version.
