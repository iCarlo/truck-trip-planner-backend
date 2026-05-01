from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from trips.serializers import TripPlanRequestSerializer
from trips.services.routing import get_route, build_trip_events, geocode
from trips.services.hos_calculator import simulate
from trips.services.eld_generator import generate_log_sheets


def _extract_rest_waypoints(timeline) -> list[dict]:
    """
    Scan the HOS timeline for 10-hr break entries and return geocoded waypoints.
    Deduplicates locations and skips any that fail geocoding.
    """
    seen: set[str] = set()
    waypoints = []
    for entry in timeline:
        if entry.remark == "Start of 10-hr break":
            loc = entry.location
            # Strip routing prefixes from location strings
            if loc.startswith("en route to "):
                loc = loc[len("en route to "):]
            elif loc.startswith("fuel stop (en route to ") and loc.endswith(")"):
                loc = loc[len("fuel stop (en route to "):-1]
            if loc and loc not in seen:
                seen.add(loc)
                try:
                    lon, lat = geocode(loc)
                    waypoints.append({
                        "name": f"Rest: {loc}",
                        "type": "rest",
                        "coords": [lon, lat],
                    })
                except Exception:
                    pass  # Skip if geocoding fails for this location
    return waypoints


class TripPlanView(APIView):
    """
    POST /api/trips/plan/

    Accepts trip details, returns:
      - route: geometry + waypoints for the Leaflet map
      - log_sheets: per-day ELD log data for LogSheetCanvas
      - summary: total miles, drive hours, number of log sheets
    """

    def post(self, request):
        serializer = TripPlanRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data

        try:
            # 1. Geocode + route
            route = get_route(
                current_location=data["current_location"],
                pickup_location=data["pickup_location"],
                dropoff_location=data["dropoff_location"],
            )

            # 2. Build ordered event list
            events = build_trip_events(
                route=route,
                current_location=data["current_location"],
                pickup_location=data["pickup_location"],
                dropoff_location=data["dropoff_location"],
            )

            # 3. Run HOS state machine
            timeline = simulate(
                events=events,
                current_cycle_hrs=data["current_cycle_used_hrs"],
            )

            # 4. Generate ELD log sheets
            log_sheets = generate_log_sheets(
                timeline=timeline,
                route=route,
                trip_start_date=data.get("trip_start_date"),
                driver_name=data["driver_name"],
                driver_number=data["driver_number"],
                tractor_number=data["tractor_number"],
                trailer_number=data["trailer_number"],
                home_terminal=data["home_terminal"],
                carrier_name=data["carrier_name"],
                shipper=data["shipper"],
                commodity=data["commodity"],
            )

            # 5. Add rest stop markers from the HOS timeline
            rest_waypoints = _extract_rest_waypoints(timeline)
            all_waypoints = route.waypoints + rest_waypoints

        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response(
                {"error": f"Route calculation failed: {str(exc)}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response({
            "route": {
                "total_miles": round(route.total_miles, 1),
                "total_drive_hrs": round(route.total_drive_hrs, 2),
                # Convert waypoints from [lon, lat] → [lat, lon] for Leaflet
                "waypoints": [
                    {**wp, "coords": [wp["coords"][1], wp["coords"][0]]}
                    for wp in all_waypoints
                ],
                # all_coords: [[lon, lat], ...] — swap to [lat, lon] for Leaflet
                "polyline": [[c[1], c[0]] for c in route.all_coords],
            },
            "log_sheets": log_sheets,
            "summary": {
                "total_miles": round(route.total_miles, 1),
                "total_drive_hrs": round(route.total_drive_hrs, 2),
                "num_log_sheets": len(log_sheets),
                "num_days": len(log_sheets),
            },
        })


class HealthView(APIView):
    def get(self, request):
        return Response({"status": "ok"})
