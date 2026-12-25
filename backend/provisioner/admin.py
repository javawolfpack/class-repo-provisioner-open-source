import secrets

from django.conf import settings
from django.contrib import admin, messages
from django.db import IntegrityError, transaction
from django.utils.html import format_html, format_html_join

from . import tasks
from .models import Course, Semester, Submission, one_year_from_today

admin.site.site_header = f"{settings.SITE_NAME} admin"
admin.site.site_title = settings.SITE_NAME
admin.site.index_title = "Courses and submissions"


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = (
        "__str__",
        "name",
        "hosts",
        "target",
        "active",
        "token",
        "submission_count",
    )
    list_filter = ("active", "use_github", "use_gitlab", "semester", "year", "program")
    list_editable = ("active",)
    search_fields = ("program", "number", "name", "github_org", "gitlab_parent_group")
    actions = ["activate", "deactivate", "copy_to_next_term", "regenerate_tokens"]
    fieldsets = (
        (None, {"fields": ("program", "number", "name", "semester", "year", "active")}),
        ("Access", {"fields": ("token",)}),
        (
            "GitHub",
            {"fields": ("use_github", "github_org", "org_url")},
        ),
        (
            "GitLab",
            {
                "fields": (
                    "use_gitlab",
                    "gitlab_parent_group",
                    "gitlab_group_url",
                    "gitlab_sync",
                )
            },
        ),
        (
            "Repo options",
            {
                "fields": (
                    "starter_repo",
                    "returning_students",
                    "ta_team",
                    "student_permission",
                    "gitlab_access_expires",
                    "repo_name_pattern",
                )
            },
        ),
    )

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("token", secrets.token_urlsafe(9))
        return initial

    @admin.display(description="Hosts")
    def hosts(self, obj):
        label = obj.hosts_label
        if obj.use_github and obj.use_gitlab:
            label += f" ({obj.gitlab_sync})"
        return label

    @admin.display(description="Org / group")
    def target(self, obj):
        links = []
        for label, url in ((obj.github_org, obj.github_url), (obj.gitlab_parent_group, obj.gitlab_url)):
            if not label or (label == obj.github_org and not obj.use_github) or (
                label == obj.gitlab_parent_group and not obj.use_gitlab
            ):
                continue
            links.append(
                format_html('<a href="{}" target="_blank">{}</a>', url, label) if url else label
            )
        return format_html_join(" · ", "{}", ((link,) for link in links))

    @admin.display(description="Submissions")
    def submission_count(self, obj):
        return obj.submissions.count()

    @admin.action(description="Activate selected courses")
    def activate(self, request, queryset):
        queryset.update(active=True)

    @admin.action(description="Deactivate selected courses")
    def deactivate(self, request, queryset):
        queryset.update(active=False)

    @admin.action(description="Regenerate course tokens")
    def regenerate_tokens(self, request, queryset):
        for course in queryset:
            course.token = secrets.token_urlsafe(9)
            if course.gitlab_access_expires:
                course.gitlab_access_expires = one_year_from_today()
            course.save(update_fields=["token", "updated"])
        self.message_user(request, f"New tokens set for {queryset.count()} course(s).")

    @admin.action(description="Copy to next term (inactive, new token)")
    def copy_to_next_term(self, request, queryset):
        order = [Semester.SPRING, Semester.SUMMER, Semester.FALL, Semester.WINTER]
        created = 0
        for course in queryset:
            i = order.index(course.semester)
            # Spring -> Fall is the common case; skip Summer/Winter.
            nxt = {Semester.SPRING: Semester.FALL, Semester.FALL: Semester.SPRING}.get(
                course.semester, order[(i + 1) % len(order)]
            )
            year = course.year + (1 if nxt == Semester.SPRING else 0)
            course.pk = None
            course._state.adding = True
            course.semester, course.year = nxt, year
            course.active = False
            course.token = secrets.token_urlsafe(9)
            if course.gitlab_access_expires:
                course.gitlab_access_expires = one_year_from_today()
            try:
                with transaction.atomic():
                    course.save()
                created += 1
            except IntegrityError:
                self.message_user(
                    request, f"{course} already exists; skipped.", messages.WARNING
                )
        if created:
            self.message_user(request, f"Created {created} course(s), inactive.")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = (
        "created",
        "course",
        "first_name",
        "last_name",
        "github_username",
        "gitlab_username",
        "signed_in",
        "status",
        "repo_links",
    )
    list_filter = ("status", "course")
    list_select_related = ("course",)
    search_fields = ("first_name", "last_name", "github_username", "gitlab_username", "repo_name")
    date_hierarchy = "created"
    readonly_fields = (
        "id",
        "course",
        "first_name",
        "last_name",
        "github_username",
        "gitlab_username",
        "github_user_id",
        "gitlab_user_id",
        "status",
        "message",
        "repo_name",
        "github_repo_url",
        "gitlab_repo_url",
        "task_id",
        "created",
        "updated",
    )
    actions = ["retry"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Signed in", boolean=True)
    def signed_in(self, obj):
        """Whether every username came from the student signing in (not typed)."""
        hosts = obj.course.providers
        ids = {"github": obj.github_user_id, "gitlab": obj.gitlab_user_id}
        return all(ids[h] for h in hosts)

    @admin.display(description="Repos")
    def repo_links(self, obj):
        links = [
            (url, label)
            for label, url in (("GitHub", obj.github_repo_url), ("GitLab", obj.gitlab_repo_url))
            if url
        ]
        if not links:
            return "—"
        return format_html_join(" · ", '<a href="{}" target="_blank">{}</a>', links)

    @admin.action(description="Retry selected failed submissions")
    def retry(self, request, queryset):
        retried = 0
        for sub in queryset.filter(status=Submission.Status.FAILED):
            try:
                with transaction.atomic():
                    sub.status = Submission.Status.QUEUED
                    sub.message = ""
                    sub.save(update_fields=["status", "message", "updated"])
                    tasks.enqueue(sub)
                retried += 1
            except IntegrityError:
                self.message_user(
                    request,
                    f"{sub.display_username} already has another active submission; skipped.",
                    messages.WARNING,
                )
        self.message_user(request, f"Re-queued {retried} submission(s).")
