import secrets

from django.conf import settings
from django.contrib import admin, messages
from django.db import IntegrityError, transaction
from django.utils.html import format_html

from . import tasks
from .models import Course, Semester, Submission

admin.site.site_header = f"{settings.SITE_NAME} admin"
admin.site.site_title = settings.SITE_NAME
admin.site.index_title = "Courses and submissions"


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = (
        "__str__",
        "name",
        "provider",
        "target",
        "active",
        "token",
        "submission_count",
    )
    list_filter = ("active", "provider", "semester", "year", "program")
    list_editable = ("active",)
    search_fields = ("program", "number", "name", "github_org", "gitlab_parent_group")
    actions = ["activate", "deactivate", "copy_to_next_term", "regenerate_tokens"]
    fieldsets = (
        (None, {"fields": ("program", "number", "name", "semester", "year", "active")}),
        ("Access", {"fields": ("token",)}),
        (
            "Where repos are created",
            {
                "fields": (
                    "provider",
                    "github_org",
                    "gitlab_parent_group",
                    "org_url",
                )
            },
        ),
        (
            "Repo options",
            {
                "fields": (
                    "starter_repo",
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

    @admin.display(description="Org / group")
    def target(self, obj):
        label = obj.github_org or obj.gitlab_parent_group
        url = obj.resolved_org_url
        return format_html('<a href="{}" target="_blank">{}</a>', url, label) if url else label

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
        "username",
        "status",
        "repo_link",
    )
    list_filter = ("status", "course")
    search_fields = ("first_name", "last_name", "username", "repo_name")
    date_hierarchy = "created"
    readonly_fields = (
        "id",
        "course",
        "first_name",
        "last_name",
        "username",
        "status",
        "message",
        "repo_name",
        "repo_url",
        "task_id",
        "created",
        "updated",
    )
    actions = ["retry"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Repo")
    def repo_link(self, obj):
        if obj.repo_url:
            return format_html('<a href="{}" target="_blank">{}</a>', obj.repo_url, obj.repo_name)
        return "—"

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
                    f"{sub.username} already has another active submission; skipped.",
                    messages.WARNING,
                )
        self.message_user(request, f"Re-queued {retried} submission(s).")
