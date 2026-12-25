"""Public JSON API used by the Flutter frontend.

GET  /api/courses                   active courses
POST /api/test/token                {id, coursetoken}           -> 200 / 403
POST /api/test/github/username      {githubusername}            -> 200 / 404
POST /api/test/gitlab/username      {gitlabusername}            -> 200 / 404
POST /api/submissions               {id, firstname, lastname, githubusername, gitlabusername, coursetoken}
                                    (each username required if the course uses that host;
                                    for a host with sign-in enabled the signed-in account
                                    is used instead and typed usernames are ignored)
                                                                -> 202 {id, status, ...}
GET  /api/submissions/<uuid>        -> {id, status, message, repo_url, github_repo_url, gitlab_repo_url, ...}
GET  /api/health                    -> {"status": "ok"}

Field names match the old Go API so the Flutter app could keep its request bodies.
"""

import logging
import secrets

from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import oauth, tasks
from .models import Course, Provider, Submission
from .providers import ProviderNotConfigured, ProvisionError, get_provider

logger = logging.getLogger(__name__)

USERNAME_MAX = 100


def error(msg: str, code: int) -> Response:
    return Response({"detail": msg}, status=code)


# --------------------------------------------------------------------------- #
class CourseSerializer(serializers.ModelSerializer):
    coursename = serializers.CharField(source="name")
    number = serializers.IntegerField()
    github = serializers.BooleanField(source="use_github")
    gitlab = serializers.BooleanField(source="use_gitlab")
    orgurl = serializers.CharField(source="resolved_org_url")
    githuburl = serializers.CharField(source="github_url")
    gitlaburl = serializers.CharField(source="gitlab_url")
    gitlabsync = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = (
            "id",
            "coursename",
            "program",
            "number",
            "semester",
            "year",
            "github",
            "gitlab",
            "orgurl",
            "githuburl",
            "gitlaburl",
            "gitlabsync",
        )

    def get_gitlabsync(self, obj):
        """How GitLab is filled when the course uses both hosts, else null."""
        return obj.gitlab_sync if (obj.use_github and obj.use_gitlab) else None


class SubmissionStatusSerializer(serializers.ModelSerializer):
    course = serializers.IntegerField(source="course_id")
    repo_url = serializers.CharField(read_only=True)

    class Meta:
        model = Submission
        fields = (
            "id",
            "course",
            "status",
            "message",
            "repo_name",
            "repo_url",
            "github_repo_url",
            "gitlab_repo_url",
            "created",
            "updated",
        )


class SubmissionInputSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    firstname = serializers.CharField(max_length=100, trim_whitespace=True)
    lastname = serializers.CharField(max_length=100, trim_whitespace=True)
    githubusername = serializers.CharField(
        max_length=USERNAME_MAX, required=False, allow_blank=True
    )
    gitlabusername = serializers.CharField(
        max_length=USERNAME_MAX, required=False, allow_blank=True
    )
    coursetoken = serializers.CharField(max_length=100)


# --------------------------------------------------------------------------- #
def active_course(course_id) -> Course | None:
    try:
        return Course.objects.get(pk=int(course_id), active=True)
    except (Course.DoesNotExist, TypeError, ValueError):
        return None


def token_ok(course: Course, token: str) -> bool:
    return secrets.compare_digest(
        course.token.strip().encode(), (token or "").strip().encode()
    )


class HealthView(APIView):
    throttle_classes = []

    def get(self, request):
        return Response({"status": "ok"})


class CourseListView(APIView):
    def get(self, request):
        courses = Course.objects.filter(active=True).order_by(
            "program", "number", "-year"
        )
        return Response(CourseSerializer(courses, many=True).data)


class TokenTestView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "token"

    def post(self, request):
        course = active_course(request.data.get("id"))
        if course is None:
            return error("Course not found.", status.HTTP_404_NOT_FOUND)
        if not token_ok(course, request.data.get("coursetoken", "")):
            return error("Invalid course token.", status.HTTP_403_FORBIDDEN)
        return Response({"detail": "Valid token."})


class UsernameTestView(APIView):
    provider: str = ""
    field: str = ""

    def post(self, request):
        username = str(request.data.get(self.field, "")).strip()
        if not username or len(username) > USERNAME_MAX:
            return error("Username is required.", status.HTTP_400_BAD_REQUEST)
        try:
            found = get_provider(self.provider).user_exists(username)
        except ProvisionError as exc:
            return error(str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception:
            logger.exception("%s username lookup failed", self.provider)
            return error("Could not reach the git host.", status.HTTP_502_BAD_GATEWAY)
        if not found:
            return error("User not found.", status.HTTP_404_NOT_FOUND)
        return Response({"detail": "User valid."})


class SubmissionCreateView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "token"

    def post(self, request):
        data = SubmissionInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        d = data.validated_data

        course = active_course(d["id"])
        if course is None:
            return error("Course not found.", status.HTTP_404_NOT_FOUND)
        if not token_ok(course, d["coursetoken"]):
            return error("Invalid course token.", status.HTTP_403_FORBIDDEN)

        usernames, user_ids = {}, {}
        for provider in course.providers:
            label = Provider(provider).label
            if oauth.is_enabled(provider):
                signed_in = oauth.identity(request, provider)
                if signed_in is None:
                    return error(
                        f"Please sign in with {label} first.",
                        status.HTTP_401_UNAUTHORIZED,
                    )
                usernames[provider] = signed_in["username"]
                user_ids[provider] = signed_in["id"]
                continue
            name = d.get(f"{provider}username", "").strip()
            if not name:
                return error(
                    f"Your {label} username is required.",
                    status.HTTP_400_BAD_REQUEST,
                )
            usernames[provider] = name

        live = Submission.objects.filter(course=course).exclude(
            status=Submission.Status.FAILED
        )
        match = Q()
        if Provider.GITHUB in usernames:
            match |= Q(github_username__iexact=usernames[Provider.GITHUB])
        if Provider.GITLAB in usernames:
            match |= Q(gitlab_username__iexact=usernames[Provider.GITLAB])
        # Catches a student who renamed their account since an earlier request.
        if Provider.GITHUB in user_ids:
            match |= Q(github_user_id=user_ids[Provider.GITHUB])
        if Provider.GITLAB in user_ids:
            match |= Q(gitlab_user_id=user_ids[Provider.GITLAB])
        existing = live.filter(match).first()
        if existing:
            return Response(
                {
                    "detail": "A repo request for this username already exists for "
                    "this course.",
                    **SubmissionStatusSerializer(existing).data,
                },
                status=status.HTTP_409_CONFLICT,
            )

        submission = Submission(
            course=course,
            first_name=d["firstname"],
            last_name=d["lastname"],
            github_username=usernames.get(Provider.GITHUB, ""),
            gitlab_username=usernames.get(Provider.GITLAB, ""),
            github_user_id=user_ids.get(Provider.GITHUB),
            gitlab_user_id=user_ids.get(Provider.GITLAB),
        )

        # Fast feedback for the common failure cases before queueing.
        for provider_name, username in usernames.items():
            label = Provider(provider_name).label
            try:
                provider = get_provider(provider_name)
                # A signed-in account is known to exist.
                if provider_name not in user_ids and not provider.user_exists(username):
                    return error(
                        f"{label} user '{username}' was not found.",
                        status.HTTP_404_NOT_FOUND,
                    )
                provider.check_available(course, submission)
            except ProviderNotConfigured as exc:
                return error(str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
            except ProvisionError as exc:
                return error(str(exc), status.HTTP_409_CONFLICT)
            except Exception:
                logger.exception("%s pre-check failed for %s", label, username)
                return error(
                    f"Could not reach {label}. Please try again.",
                    status.HTTP_502_BAD_GATEWAY,
                )

        try:
            with transaction.atomic():
                submission.save()
                tasks.enqueue(submission)
        except IntegrityError:
            return error(
                "A repo request for this username already exists for this course.",
                status.HTTP_409_CONFLICT,
            )

        # Done with the sign-in: the next student on this computer starts fresh.
        oauth.clear(request)
        submission.refresh_from_db()
        return Response(
            SubmissionStatusSerializer(submission).data,
            status=status.HTTP_202_ACCEPTED,
        )


class SubmissionDetailView(APIView):
    def get(self, request, pk):
        try:
            submission = Submission.objects.get(pk=pk)
        except Submission.DoesNotExist:
            return error("Not found.", status.HTTP_404_NOT_FOUND)
        return Response(SubmissionStatusSerializer(submission).data)
