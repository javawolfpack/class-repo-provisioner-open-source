"""Public JSON API used by the Flutter frontend.

GET  /api/courses                   active courses
POST /api/test/token                {id, coursetoken}           -> 200 / 403
POST /api/test/github/username      {githubusername}            -> 200 / 404
POST /api/test/gitlab/username      {gitlabusername}            -> 200 / 404
POST /api/submissions               {id, firstname, lastname, githubusername|gitlabusername, coursetoken}
                                                                -> 202 {id, status, ...}
GET  /api/submissions/<uuid>        -> {id, status, message, repo_url, ...}
GET  /api/health                    -> {"status": "ok"}

Field names match the old Go API so the Flutter app could keep its request bodies.
"""

import logging
import secrets

from django.db import IntegrityError, transaction
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import tasks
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
    github = serializers.SerializerMethodField()
    gitlab = serializers.SerializerMethodField()
    orgurl = serializers.CharField(source="resolved_org_url")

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
        )

    def get_github(self, obj):
        return obj.provider == Provider.GITHUB

    def get_gitlab(self, obj):
        return obj.provider == Provider.GITLAB


class SubmissionStatusSerializer(serializers.ModelSerializer):
    course = serializers.IntegerField(source="course_id")

    class Meta:
        model = Submission
        fields = (
            "id",
            "course",
            "status",
            "message",
            "repo_name",
            "repo_url",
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

        field = (
            "githubusername" if course.provider == Provider.GITHUB else "gitlabusername"
        )
        username = d.get(field, "").strip()
        if not username:
            return error(
                f"Your {course.get_provider_display()} username is required.",
                status.HTTP_400_BAD_REQUEST,
            )

        existing = (
            Submission.objects.filter(course=course, username__iexact=username)
            .exclude(status=Submission.Status.FAILED)
            .first()
        )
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
            username=username,
        )

        # Fast feedback for the common failure cases before queueing.
        try:
            provider = get_provider(course.provider)
            if not provider.user_exists(username):
                return error(
                    f"{course.get_provider_display()} user '{username}' was not found.",
                    status.HTTP_404_NOT_FOUND,
                )
            provider.check_available(course, submission)
        except ProviderNotConfigured as exc:
            return error(str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
        except ProvisionError as exc:
            return error(str(exc), status.HTTP_409_CONFLICT)
        except Exception:
            logger.exception("Pre-check failed for %s", username)
            return error("Could not reach the git host.", status.HTTP_502_BAD_GATEWAY)

        try:
            with transaction.atomic():
                submission.save()
                tasks.enqueue(submission)
        except IntegrityError:
            return error(
                "A repo request for this username already exists for this course.",
                status.HTTP_409_CONFLICT,
            )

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
