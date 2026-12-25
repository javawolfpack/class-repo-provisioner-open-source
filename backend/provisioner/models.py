import re
import unicodedata
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone


def one_year_from_today():
    """Default GitLab access expiry: the same date next year (Feb 29 -> Feb 28)."""
    today = timezone.localdate()
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        return today.replace(year=today.year + 1, day=28)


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


class GitLabSync(models.TextChoices):
    MIRROR = "mirror", "Mirror the GitHub repo (pull mirror; GitLab Premium/Ultimate)"
    COPY = "copy", "Copy the GitHub repo once (any GitLab tier)"


class ReturningStudents(models.TextChoices):
    NEW = "new", "Create a new repo for this term"
    RENAME = "rename", "Rename their previous repo to this term's name"


# Stand-ins for the term placeholders when building a regex that matches a
# student's repo names from any term. Letters only, so name cleaning keeps them.
_TERM_TOKENS = {
    "semester": ("Qzsemesterqz", r"(?:Spring|Summer|Fall|Winter)"),
    "semester_code": ("Qzsemcodeqz", r"[SFW]"),
    "year": ("Qzyearqz", r"\d{4}"),
    "yy": ("Qzyyqz", r"\d{2}"),
}


def name_part(value: str) -> str:
    """Turn a student's name into a repo-safe fragment, keeping its capitalization.

    "José María" -> "Jose-Maria", "O'Neil" -> "O-Neil".
    """
    ascii_value = (
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    )
    return re.sub(r"[^A-Za-z0-9]+", "-", ascii_value).strip("-") or "student"


def is_git_url(value: str) -> bool:
    return "://" in value or value.startswith("git@")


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

    # --- Where repos are created (one or both) ---
    use_github = models.BooleanField("create GitHub repos", default=True)
    github_org = models.CharField(
        "GitHub organization",
        max_length=100,
        blank=True,
        help_text="Organization login, e.g. CSUChico-CSCI440.",
    )
    org_url = models.URLField(
        "GitHub organization URL",
        blank=True,
        help_text="Link shown to students. Leave blank to derive it from the org.",
    )
    use_gitlab = models.BooleanField("create GitLab repos", default=False)
    gitlab_parent_group = models.CharField(
        "GitLab parent group",
        max_length=255,
        blank=True,
        help_text="Numeric group ID or full path, e.g. CSUChico/CSUC-CSCI644.",
    )
    gitlab_group_url = models.URLField(
        "GitLab group URL",
        blank=True,
        help_text="Link shown to students. Leave blank to derive it from the group "
        "path (required if you entered a numeric group ID).",
    )
    gitlab_sync = models.CharField(
        "GitLab sync (GitHub + GitLab courses)",
        max_length=10,
        choices=GitLabSync.choices,
        default=GitLabSync.MIRROR,
        help_text="When both are enabled, the student works in GitHub and the GitLab "
        "project is filled from their GitHub repo. Mirror keeps it in sync and runs "
        "GitLab CI on each update.",
    )

    # --- Repo options ---
    starter_repo = models.CharField(
        max_length=255,
        blank=True,
        help_text="Optional starter code. Either a git URL (https://…, copied into "
        "every new repo) or the name of a GitHub template repo in the course org / "
        "owner/repo (GitHub only).",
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
        default=one_year_from_today,
        help_text="Date the student's GitLab membership expires. Defaults to one year "
        "from when the course is created; clear it for access that never expires.",
    )
    returning_students = models.CharField(
        max_length=10,
        choices=ReturningStudents.choices,
        default=ReturningStudents.NEW,
        help_text="For students who already have a repo from an earlier term of this "
        "course in the same GitHub org or GitLab group (e.g. retaking it). 'Rename' "
        "keeps their earlier work, unarchives it, and adds no starter code; if no "
        "earlier repo is found, a new one is created.",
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
                fields=["program", "number", "semester", "year"],
                name="unique_course_term",
            )
        ]

    def __str__(self):
        return f"{self.program} {self.number} {self.semester} {self.year}"

    def clean(self):
        errors = {}
        if not (self.use_github or self.use_gitlab):
            errors["use_github"] = "Enable GitHub, GitLab, or both."
        if self.use_github and not self.github_org:
            errors["github_org"] = "Required when GitHub repos are enabled."
        if self.use_gitlab and not self.gitlab_parent_group:
            errors["gitlab_parent_group"] = "Required when GitLab repos are enabled."
        if self.starter_repo and not is_git_url(self.starter_repo) and not self.use_github:
            errors["starter_repo"] = (
                "A template repo name only works with GitHub. Use a git URL instead."
            )
        pattern = self.repo_name_pattern or settings.REPO_NAME_PATTERN
        try:
            self._format_pattern(pattern, "A", "B", "user")
        except (KeyError, IndexError, ValueError) as exc:
            errors["repo_name_pattern"] = f"Invalid pattern: {exc}"
        if errors:
            raise ValidationError(errors)

    @property
    def providers(self) -> list[str]:
        return [p for p, on in ((Provider.GITHUB, self.use_github), (Provider.GITLAB, self.use_gitlab)) if on]

    @property
    def hosts_label(self) -> str:
        return " + ".join(Provider(p).label for p in self.providers)

    @property
    def github_url(self) -> str:
        if not self.use_github:
            return ""
        if self.org_url:
            return self.org_url
        return f"{settings.GITHUB_WEB_URL.rstrip('/')}/{self.github_org}" if self.github_org else ""

    @property
    def gitlab_url(self) -> str:
        if not self.use_gitlab:
            return ""
        if self.gitlab_group_url:
            return self.gitlab_group_url
        group = self.gitlab_parent_group
        if group and not group.isdigit():
            return f"{settings.GITLAB_URL.rstrip('/')}/{group}"
        return ""

    @property
    def resolved_org_url(self) -> str:
        """The primary link shown to students (GitHub first)."""
        return self.github_url or self.gitlab_url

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
        return _clean_repo_name(name)

    def any_term_repo_regex(self, first_name: str, last_name: str, username: str):
        """A regex matching this student's repo name for this course in any term,
        used to find an earlier term's repo to rename."""
        pattern = self.repo_name_pattern or settings.REPO_NAME_PATTERN
        name = pattern.format(
            program=self.program,
            number=self.number,
            first=name_part(first_name),
            last=name_part(last_name),
            username=username,
            **{key: token for key, (token, _) in _TERM_TOKENS.items()},
        )
        regex = re.escape(_clean_repo_name(name))
        for token, term_regex in _TERM_TOKENS.values():
            regex = regex.replace(token, term_regex)
        return re.compile(regex, re.IGNORECASE)


def _clean_repo_name(name: str) -> str:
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
    github_username = models.CharField(max_length=100, blank=True)
    gitlab_username = models.CharField(max_length=100, blank=True)
    # Numeric account IDs, set when the student signed in with that host. Unlike
    # usernames they never change, and they prove the account is the student's.
    github_user_id = models.BigIntegerField("GitHub user ID", null=True, blank=True)
    gitlab_user_id = models.BigIntegerField("GitLab user ID", null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    message = models.TextField(blank=True)
    repo_name = models.CharField(max_length=100, blank=True)
    # Filled in as each host finishes, so a retry only redoes what's missing.
    github_repo_url = models.URLField("GitHub repo", blank=True)
    gitlab_repo_url = models.URLField("GitLab repo", blank=True)
    task_id = models.CharField(max_length=64, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created"]
        constraints = [
            # One live (queued, running or succeeded) request per account per course.
            # Failed requests don't count, so a student can try again. Usernames are
            # case-insensitive on GitHub and GitLab.
            models.UniqueConstraint(
                F("course"),
                Lower("github_username"),
                condition=~Q(status="failed") & ~Q(github_username=""),
                name="one_active_submission_per_github_user",
            ),
            models.UniqueConstraint(
                F("course"),
                Lower("gitlab_username"),
                condition=~Q(status="failed") & ~Q(gitlab_username=""),
                name="one_active_submission_per_gitlab_user",
            ),
        ]

    def __str__(self):
        return f"{self.display_username} → {self.course} ({self.status})"

    @property
    def display_username(self) -> str:
        return " / ".join(u for u in (self.github_username, self.gitlab_username) if u)

    @property
    def repo_url(self) -> str:
        """Primary repo link (GitHub first)."""
        return self.github_repo_url or self.gitlab_repo_url
