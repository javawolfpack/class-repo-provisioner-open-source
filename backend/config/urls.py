from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("provisioner.urls")),
    # The Flutter app is served by NGINX at "/". When hitting Django directly
    # (e.g. local development), send "/" to the admin.
    path("", RedirectView.as_view(url="/admin/", permanent=False)),
]
