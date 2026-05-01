from rest_framework import serializers


class TripPlanRequestSerializer(serializers.Serializer):
    current_location = serializers.CharField(max_length=200)
    pickup_location  = serializers.CharField(max_length=200)
    dropoff_location = serializers.CharField(max_length=200)
    current_cycle_used_hrs = serializers.FloatField(min_value=0, max_value=70)

    # Optional trip start date for accurate log sheet dates (defaults to today on backend)
    trip_start_date = serializers.DateField(required=False, allow_null=True, default=None)

    # Optional driver / vehicle info for the log sheet header
    driver_name     = serializers.CharField(max_length=100, required=False, default="")
    driver_number   = serializers.CharField(max_length=50,  required=False, default="")
    tractor_number  = serializers.CharField(max_length=50,  required=False, default="")
    trailer_number  = serializers.CharField(max_length=50,  required=False, default="")
    home_terminal   = serializers.CharField(max_length=100, required=False, default="")
    carrier_name    = serializers.CharField(max_length=100, required=False, default="")
    shipper         = serializers.CharField(max_length=100, required=False, default="")
    commodity       = serializers.CharField(max_length=100, required=False, default="General Freight")
