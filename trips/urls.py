from django.urls import path
from trips.views import TripPlanView, HealthView

urlpatterns = [
    path("trips/plan/", TripPlanView.as_view(), name="trip-plan"),
    path("health/",     HealthView.as_view(),   name="health"),
]
