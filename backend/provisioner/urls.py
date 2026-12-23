from django.urls import path

from . import api
from .models import Provider

urlpatterns = [
    path("health", api.HealthView.as_view()),
    path("courses", api.CourseListView.as_view()),
    path("test/token", api.TokenTestView.as_view()),
    path(
        "test/github/username",
        api.UsernameTestView.as_view(provider=Provider.GITHUB, field="githubusername"),
    ),
    path(
        "test/gitlab/username",
        api.UsernameTestView.as_view(provider=Provider.GITLAB, field="gitlabusername"),
    ),
    path("submissions", api.SubmissionCreateView.as_view()),
    path("submissions/<uuid:pk>", api.SubmissionDetailView.as_view()),
]
