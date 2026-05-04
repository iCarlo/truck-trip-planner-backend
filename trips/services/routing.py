"""
Routing service — geocoding + route calculation + trip event list.

Uses OpenRouteService (free, 2,000 req/day) for directions.
Falls back to a straight-line estimator if no API key is set.

Outputs a list of TripEvent objects ready for the HOS state machine.
Route: current_location → pickup → dropoff
Fuel stops are inserted every FUEL_INTERVAL_MILES automatically.

Graph community: Route & Location Inputs [C5]
  Route Map with Stops and Rests --implements--> Map API Integration
  Route Map with Stops and Rests --rationale_for--> Fueling Every 1000 Miles
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any

import requests

from trips.services.hos_calculator import TripEvent, FUEL_INTERVAL_MILES

ORS_BASE = "https://api.openrouteservice.org/v2"
AVG_SPEED_MPH = 55  # conservative highway average for drive-time estimation

# ─── Geocoding ────────────────────────────────────────────────────────────────

def geocode(address: str) -> tuple[float, float]:
    """
    Return (longitude, latitude) for a location string.
    Tries ORS geocoding if API key present, falls back to Nominatim (OSM) on any error.
    Returns (lon, lat) because ORS uses [lon, lat] ordering.
    """
    api_key = os.environ.get("ORS_API_KEY", "")
    print(api_key)
    if api_key:
        try:
            return _geocode_ors(address, api_key)
        except Exception:
            pass  # ORS geocoding unavailable — fall back to Nominatim
    return _geocode_nominatim(address)


def _geocode_nominatim(address: str) -> tuple[float, float]:
    """Nominatim (OpenStreetMap) — free, no key needed. Rate-limited to 1 req/s."""
    url = "https://nominatim.openstreetmap.org/search"
    resp = requests.get(
        url,
        params={"q": address, "format": "json", "limit": 1},
        headers={"User-Agent": "trucking-eld-app/1.0"},
        timeout=10,
    )
    resp.raise_for_status()
    results = resp.json()
    if not results:
        raise ValueError(f"Could not geocode location: {address!r}")
    r = results[0]
    return float(r["lon"]), float(r["lat"])


def _geocode_ors(address: str, api_key: str) -> tuple[float, float]:
    url = f"{ORS_BASE}/geocode/search"
    resp = requests.get(
        url,
        params={"api_key": api_key, "text": address, "size": 1},
        timeout=10,
    )
    resp.raise_for_status()
    features = resp.json().get("features", [])
    if not features:
        raise ValueError(f"Could not geocode location: {address!r}")
    coords = features[0]["geometry"]["coordinates"]  # [lon, lat]
    return coords[0], coords[1]


# ─── Route calculation ────────────────────────────────────────────────────────

@dataclass
class RouteSegment:
    """A leg of the journey between two points."""
    from_location: str
    to_location: str
    distance_miles: float
    drive_hrs: float
    geometry: list[list[float]]   # [[lon, lat], ...] for map polyline


@dataclass
class RouteResult:
    """Full route from current_location → pickup → dropoff."""
    segments: list[RouteSegment]
    total_miles: float
    total_drive_hrs: float
    waypoints: list[dict[str, Any]]    # for Leaflet markers
    all_coords: list[list[float]]      # full polyline [lon, lat] pairs


def get_route(
    current_location: str,
    pickup_location: str,
    dropoff_location: str,
) -> RouteResult:
    """
    Geocode three locations and fetch driving directions.
    Returns a RouteResult with geometry suitable for Leaflet.
    """
    stops = [
        (current_location, geocode(current_location)),
        (pickup_location,  geocode(pickup_location)),
        (dropoff_location, geocode(dropoff_location)),
    ]

    api_key = os.environ.get("ORS_API_KEY", "")
    segments: list[RouteSegment] = []
    all_coords: list[list[float]] = []

    for i in range(len(stops) - 1):
        from_name, from_coord = stops[i]
        to_name, to_coord = stops[i + 1]

        if api_key:
            try:
                seg = _route_ors(from_name, from_coord, to_name, to_coord, api_key)
            except requests.exceptions.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 429:
                    raise ValueError(
                        "OpenRouteService rate limit reached. Please wait a minute and try again, "
                        "or remove ORS_API_KEY to use the straight-line fallback."
                    ) from exc
                raise ValueError(
                    f"Route service error ({exc.response.status_code if exc.response else 'unknown'}): "
                    "Unable to calculate route. Check your ORS API key or try again later."
                ) from exc
        else:
            seg = _route_haversine(from_name, from_coord, to_name, to_coord)

        segments.append(seg)
        all_coords.extend(seg.geometry)

    total_miles = sum(s.distance_miles for s in segments)
    total_drive_hrs = sum(s.drive_hrs for s in segments)

    waypoints: list[dict[str, Any]] = [
        {"name": current_location, "type": "start",   "coords": list(stops[0][1])},
        {"name": pickup_location,  "type": "pickup",  "coords": list(stops[1][1])},
        {"name": dropoff_location, "type": "dropoff", "coords": list(stops[2][1])},
    ]

    # Inject fuel stop markers at every FUEL_INTERVAL_MILES along the full route
    cumulative_miles = 0.0
    fuel_number = 1
    for seg in segments:
        miles_done = 0.0
        while miles_done + FUEL_INTERVAL_MILES < seg.distance_miles:
            fuel_mile = cumulative_miles + miles_done + FUEL_INTERVAL_MILES
            lon, lat = _interpolate_position(all_coords, fuel_mile)
            waypoints.append({
                "name": f"Fuel Stop #{fuel_number}",
                "type": "fuel",
                "coords": [lon, lat],
            })
            fuel_number += 1
            miles_done += FUEL_INTERVAL_MILES
        cumulative_miles += seg.distance_miles

    return RouteResult(
        segments=segments,
        total_miles=total_miles,
        total_drive_hrs=total_drive_hrs,
        waypoints=waypoints,
        all_coords=all_coords,
    )


def _interpolate_position(coords: list[list[float]], target_miles: float) -> tuple[float, float]:
    """
    Find (lon, lat) at exactly `target_miles` cumulative distance along a polyline.
    Uses haversine distances between consecutive points for accuracy.
    Returns the last point if target_miles exceeds total length.
    """
    cumulative = 0.0
    for i in range(len(coords) - 1):
        a = (coords[i][0], coords[i][1])
        b = (coords[i + 1][0], coords[i + 1][1])
        seg_miles = _haversine_miles(a, b)
        if cumulative + seg_miles >= target_miles:
            frac = (target_miles - cumulative) / seg_miles if seg_miles > 0 else 0
            lon = coords[i][0] + frac * (coords[i + 1][0] - coords[i][0])
            lat = coords[i][1] + frac * (coords[i + 1][1] - coords[i][1])
            return (lon, lat)
        cumulative += seg_miles
    return (coords[-1][0], coords[-1][1])


def _route_ors(
    from_name: str,
    from_coord: tuple[float, float],
    to_name: str,
    to_coord: tuple[float, float],
    api_key: str,
) -> RouteSegment:
    url = f"{ORS_BASE}/directions/driving-hgv/geojson"
    body = {
        "coordinates": [list(from_coord), list(to_coord)],
        "units": "mi",
    }
    resp = requests.post(
        url,
        json=body,
        headers={"Authorization": api_key, "Content-Type": "application/json"},
        timeout=30,
    )
    resp.raise_for_status()
    feature = resp.json()["features"][0]
    props = feature["properties"]["summary"]
    geometry = feature["geometry"]["coordinates"]  # [[lon, lat], ...]
    distance_miles = props["distance"]
    drive_hrs = props["duration"] / 3600

    return RouteSegment(
        from_location=from_name,
        to_location=to_name,
        distance_miles=distance_miles,
        drive_hrs=drive_hrs,
        geometry=geometry,
    )


def _route_haversine(
    from_name: str,
    from_coord: tuple[float, float],
    to_name: str,
    to_coord: tuple[float, float],
) -> RouteSegment:
    """Straight-line distance fallback when no ORS key is available."""
    miles = _haversine_miles(from_coord, to_coord)
    drive_hrs = miles / AVG_SPEED_MPH
    # Simple two-point geometry (Leaflet can draw a straight line)
    geometry = [list(from_coord), list(to_coord)]
    return RouteSegment(
        from_location=from_name,
        to_location=to_name,
        distance_miles=miles,
        drive_hrs=drive_hrs,
        geometry=geometry,
    )


def _haversine_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in miles between two (lon, lat) pairs."""
    R = 3_958.8  # Earth radius in miles
    lon1, lat1 = map(math.radians, a)
    lon2, lat2 = map(math.radians, b)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


# ─── Trip event list builder ──────────────────────────────────────────────────

def build_trip_events(
    route: RouteResult,
    current_location: str,
    pickup_location: str,
    dropoff_location: str,
) -> list[TripEvent]:
    """
    Convert a RouteResult into an ordered list of TripEvents for the HOS simulator.

    Order:
      1. Drive current → pickup  (with fuel stops every 1,000 miles)
      2. Pickup event (1 hr On-Duty)
      3. Drive pickup → dropoff  (with fuel stops)
      4. Dropoff event (1 hr On-Duty)
    """
    events: list[TripEvent] = []

    for seg in route.segments:
        to_loc = seg.to_location

        # Insert fuel stops along this segment
        miles_done = 0.0
        segment_events: list[TripEvent] = []

        while miles_done + FUEL_INTERVAL_MILES < seg.distance_miles:
            drive_to_fuel = FUEL_INTERVAL_MILES
            hrs_to_fuel = drive_to_fuel / AVG_SPEED_MPH

            segment_events.append(TripEvent(
                type="drive_segment",
                location=f"en route to {to_loc}",
                miles=drive_to_fuel,
                drive_hrs=hrs_to_fuel,
            ))
            segment_events.append(TripEvent(
                type="fuel",
                location=f"fuel stop (en route to {to_loc})",
                miles=0,
                drive_hrs=0,
            ))
            miles_done += drive_to_fuel

        # Remaining drive to end of segment
        remaining_miles = seg.distance_miles - miles_done
        if remaining_miles > 0:
            segment_events.append(TripEvent(
                type="drive_segment",
                location=to_loc,
                miles=remaining_miles,
                drive_hrs=remaining_miles / AVG_SPEED_MPH,
            ))

        events.extend(segment_events)

        # Endpoint event (pickup or dropoff)
        if to_loc == pickup_location:
            events.append(TripEvent(type="pickup", location=pickup_location, miles=0, drive_hrs=0))
        elif to_loc == dropoff_location:
            events.append(TripEvent(type="dropoff", location=dropoff_location, miles=0, drive_hrs=0))

    return events
