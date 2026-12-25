from django.urls import path

from . import api, oauth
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
    path("auth/me", oauth.MeView.as_view()),
    path("auth/logout", oauth.LogoutView.as_view()),
    path("auth/<str:provider>/login", oauth.login),
    path("auth/<str:provider>/callback", oauth.callback),
    path("submissions", api.SubmissionCreateView.as_view()),
    path("submissions/<uuid:pk>", api.SubmissionDetailView.as_view()),
]
