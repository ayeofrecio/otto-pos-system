from django.urls import path

from . import hub_views
from .views import series_report


urlpatterns = [
    path("", hub_views.home, name="reports_home"),
    path("series/", series_report, name="series_report"),
    path("x-reading/", hub_views.x_reading, name="x_reading_report"),
    path("z-history/", hub_views.z_list, name="z_history"),
    path("z-history/<str:name>/", hub_views.z_view, name="z_view"),
    path("z-history/<str:name>/reprint/", hub_views.z_reprint, name="z_reprint"),
    path("<slug:slug>/", hub_views.run_report, name="report_run"),   # keep last
]
