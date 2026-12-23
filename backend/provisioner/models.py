import re
import unicodedata
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower


class Semester(models.TextChoices):
    SPRING = "Spring", "Spring"
    SUMMER = "Summer", "Summer"
    FALL = "Fall", "Fall"
    WINTER = "Winter", "Winter"


class Provider(models.TextChoices):
    GITHUB = "github", "GitHub"
    GITLAB = "gitlab", "GitLab"


class StudentPermission(models.TextChoices):
    PULL = "pull", "Read"
    TRIAGE = "triage", "Triage"
    PUSH = "push", "Write"
    MAINTAIN = "maintain", "Maintain"
    ADMIN = "admin", "Admin"


def name_part(value: str) -> str:
    """Turn a student's name into a repo-safe fragment, keeping its capitalization.

    "José María" -> "Jose-Maria", "O'Neil" -> "O-Neil".
    """
    ascii_value = (
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    )
    return re.sub(r"[^A-Za-z0-9]+", "-", ascii_value).strip("-") or "student"


class Course(models.Model):
    program = models.CharField(max_length=10, help_text="e.g. CSCI")
    number = models.PositiveIntegerField(help_text="e.g. 440")
    name = models.CharField(max_length=200, help_text="e.g. Operating Systems")
    semester = models.CharField(max_length=10, choices=Semester.choices)
    year = models.PositiveIntegerField()
    active = models.BooleanField(
        default=True, help_text="Only active courses are listed for students."
    )
    token = models.CharField(
        "course token",
        max_length=100,
        help_text="Shared secret given to students in lecture.",
    )

    provider = models.CharField(
        max_length=10, choices=Provider.choices, default=Provider.GITHUB
    )
    github_org = models.CharField(
        "GitHub organization",
        max_length=100,
        blank=True,
        help_text="Organization login, e.g. CSUChico-CSCI440.",
    )
    gitlab_parent_group = models.CharField(
        "GitLab parent group",
        max_length=255,
        blank=True,
        help_text="Numeric group ID or full path, e.g. CSUChico/CSUC-CSCI644.",
    )
    org_url = models.URLField(
        "organization URL",
        blank=True,
        help_text="Link shown to students after success. Leave blank to derive it "
        "from the organization/group.",
    )

    starter_repo = models.CharField(
        max_length=255,
        blank=True,
        help_text="Optional. GitHub: a template repo name in the course org (or "
        "owner/repo). GitLab: an HTTPS clone URL to import.",
    )
    ta_team = models.CharField(
        "TA team",
        max_length=100,
        blank=True,
        default="TA",
        help_text="GitHub team that gets write access to every student repo, if it "
        "exists. Leave blank to skip.",
    )
    student_permission = models.CharField(
        max_length=10,
        choices=StudentPermission.choices,
        default=StudentPermission.MAINTAIN,
        help_text="GitHub permission granted to the student's team on their repo.",
    )
    gitlab_access_expires = models.DateField(
        "GitLab access expires",
        null=True,
        blank=True,
        help_text="Optional date the student's GitLab membership expires.",
    )
    repo_name_pattern = models.CharField(
        max_length=200,
        blank=True,
        help_text="Optional override of REPO_NAME_PATTERN. Placeholders: {program} "
        "{number} {semester} {semester_code} {year} {yy} {first} {last} {username}",
    )

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "semester", "program", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["program", "number", "semester", "year", "provider"],
                name="unique_course_offering",
            )
        ]

    def __str__(self):
        return f"{self.program} {self.number} {self.semester} {self.year}"

    def clean(self):
        if self.provider == Provider.GITHUB and not self.github_org:
            raise ValidationError({"github_org": "Required for GitHub courses."})
        if self.provider == Provider.GITLAB and not self.gitlab_parent_group:
            raise ValidationError(
                {"gitlab_parent_group": "Required for GitLab courses."}
            )
        pattern = self.repo_name_pattern or settings.REPO_NAME_PATTERN
        try:
            self._format_pattern(pattern, "A", "B", "user")
        except (KeyError, IndexError, ValueError) as exc:
            raise ValidationError({"repo_name_pattern": f"Invalid pattern: {exc}"})

    @property
    def resolved_org_url(self) -> str:
        if self.org_url:
            return self.org_url
        if self.provider == Provider.GITHUB and self.github_org:
            return f"{settings.GITHUB_WEB_URL.rstrip('/')}/{self.github_org}"
        if self.provider == Provider.GITLAB and self.gitlab_parent_group:
            if not self.gitlab_parent_group.isdigit():
                return f"{settings.GITLAB_URL.rstrip('/')}/{self.gitlab_parent_group}"
        return ""

    def _format_pattern(self, pattern, first, last, username):
        return pattern.format(
            program=self.program,
            number=self.number,
            semester=self.semester,
            semester_code=self.semester[0],
            year=self.year,
            yy=f"{self.year % 100:02d}",
            first=first,
            last=last,
            username=username,
        )

    def repo_name_for(self, first_name: str, last_name: str, username: str) -> str:
        pattern = self.repo_name_pattern or settings.REPO_NAME_PATTERN
        name = self._format_pattern(
            pattern, name_part(first_name), name_part(last_name), username
        )
        # GitHub/GitLab allow letters, digits, '.', '-', '_'.
        return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:100]


class Submission(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="submissions"
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    username = models.CharField(
        max_length=100, help_text="GitHub or GitLab username, per the course provider."
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    message = models.TextField(blank=True)
    repo_name = models.CharField(max_length=100, blank=True)
    repo_url = models.URLField(blank=True)
    task_id = models.CharField(max_length=64, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created"]
        constraints = [
            # One live (queued, running or succeeded) request per student per course.
            # Failed requests don't count, so a student can try again.
            # Usernames are case-insensitive on GitHub and GitLab.
            models.UniqueConstraint(
                F("course"),
                Lower("username"),
                condition=~Q(status="failed"),
                name="one_active_submission_per_student",
            )
        ]

    def __str__(self):
        return f"{self.username} → {self.course} ({self.status})"
