from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import Course, Provider, Submission, name_part
from .providers import BaseProvider, ProvisionError, ProvisionResult

IMMEDIATE_TASKS = {"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}}
NO_THROTTLE = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_THROTTLE_CLASSES": [],
    "DEFAULT_THROTTLE_RATES": {"anon": None, "token": None},
}


class FakeProvider(BaseProvider):
    def __init__(self, users=("octocat",), taken=(), fail=None):
        self.users = {u.lower() for u in users}
        self.taken = set(taken)
        self.fail = fail
        self.provisioned = []

    def user_exists(self, username):
        return username.lower() in self.users

    def check_available(self, course, submission):
        name = course.repo_name_for(submission.first_name, submission.last_name, "")
        if name in self.taken:
            raise ProvisionError(f"A repo named '{name}' already exists.")

    def provision(self, course, submission):
        if self.fail:
            raise self.fail
        name = course.repo_name_for(submission.first_name, submission.last_name, "")
        self.provisioned.append(name)
        return ProvisionResult(name, f"https://github.com/{course.github_org}/{name}", "ok")


def make_course(**kw):
    defaults = dict(
        program="CSCI",
        number=440,
        name="Operating Systems",
        semester="Fall",
        year=2026,
        token="osfall26",
        provider=Provider.GITHUB,
        github_org="Example-CSCI440",
    )
    defaults.update(kw)
    return Course.objects.create(**defaults)


class ModelTests(TestCase):
    def test_repo_name_matches_legacy_format(self):
        course = make_course()
        self.assertEqual(
            course.repo_name_for("Mary Ann", "O'Neil", "x"), "CSCI440-F26-Mary-Ann-O-Neil"
        )

    def test_name_part_strips_accents_and_keeps_case(self):
        self.assertEqual(name_part("José  McDonald"), "Jose-McDonald")
        self.assertEqual(name_part("   "), "student")

    def test_custom_pattern(self):
        course = make_course(repo_name_pattern="{username}-{program}{number}-{year}")
        self.assertEqual(course.repo_name_for("A", "B", "octocat"), "octocat-CSCI440-2026")

    def test_org_url_derived(self):
        self.assertEqual(make_course().resolved_org_url, "https://github.com/Example-CSCI440")


@override_settings(TASKS=IMMEDIATE_TASKS, REST_FRAMEWORK=NO_THROTTLE)
class ApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.course = make_course()
        self.inactive = make_course(number=211, active=False)
        self.provider = FakeProvider()
        patcher = mock.patch("provisioner.api.get_provider", return_value=self.provider)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher2 = mock.patch("provisioner.tasks.get_provider", return_value=self.provider)
        patcher2.start()
        self.addCleanup(patcher2.stop)

    def body(self, **kw):
        data = dict(
            id=self.course.id,
            firstname="Ada",
            lastname="Lovelace",
            githubusername="octocat",
            coursetoken="osfall26",
        )
        data.update(kw)
        return data

    def test_courses_lists_only_active(self):
        r = self.client.get("/api/courses")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c["id"] for c in r.json()], [self.course.id])
        c = r.json()[0]
        self.assertEqual(c["coursename"], "Operating Systems")
        self.assertTrue(c["github"])
        self.assertFalse(c["gitlab"])
        self.assertEqual(c["orgurl"], "https://github.com/Example-CSCI440")
        self.assertNotIn("token", c)

    def test_token_check(self):
        ok = self.client.post("/api/test/token", {"id": self.course.id, "coursetoken": "osfall26"}, format="json")
        bad = self.client.post("/api/test/token", {"id": self.course.id, "coursetoken": "nope"}, format="json")
        inactive = self.client.post("/api/test/token", {"id": self.inactive.id, "coursetoken": "osfall26"}, format="json")
        self.assertEqual((ok.status_code, bad.status_code, inactive.status_code), (200, 403, 404))

    def test_username_check(self):
        ok = self.client.post("/api/test/github/username", {"githubusername": "OctoCat"}, format="json")
        bad = self.client.post("/api/test/github/username", {"githubusername": "ghost"}, format="json")
        self.assertEqual((ok.status_code, bad.status_code), (200, 404))

    def test_submission_success_flow(self):
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/api/submissions", self.body(), format="json")
        self.assertEqual(r.status_code, 202, r.content)
        sub_id = r.json()["id"]

        r = self.client.get(f"/api/submissions/{sub_id}")
        self.assertEqual(r.json()["status"], "succeeded")
        self.assertEqual(r.json()["repo_name"], "CSCI440-F26-Ada-Lovelace")
        self.assertTrue(Submission.objects.get(pk=sub_id).task_id)

    def test_bad_token_rejected(self):
        r = self.client.post("/api/submissions", self.body(coursetoken="wrong"), format="json")
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Submission.objects.exists())

    def test_unknown_user_rejected(self):
        r = self.client.post("/api/submissions", self.body(githubusername="ghost"), format="json")
        self.assertEqual(r.status_code, 404)

    def test_existing_repo_rejected(self):
        self.provider.taken.add("CSCI440-F26-Ada-Lovelace")
        r = self.client.post("/api/submissions", self.body(), format="json")
        self.assertEqual(r.status_code, 409)
        self.assertIn("already exists", r.json()["detail"])

    def test_duplicate_submission_rejected_case_insensitive(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/api/submissions", self.body(), format="json")
        r = self.client.post("/api/submissions", self.body(githubusername="OCTOCAT"), format="json")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["status"], "succeeded")

    def test_failed_submission_can_be_retried(self):
        self.provider.fail = ProvisionError("GitHub said no")
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/api/submissions", self.body(), format="json")
        first = r.json()["id"]
        self.assertEqual(Submission.objects.get(pk=first).status, "failed")
        self.assertEqual(Submission.objects.get(pk=first).message, "GitHub said no")

        self.provider.fail = None
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/api/submissions", self.body(), format="json")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(Submission.objects.get(pk=r.json()["id"]).status, "succeeded")

    def test_unexpected_error_marks_failed_with_generic_message(self):
        self.provider.fail = RuntimeError("boom")
        with self.assertLogs("provisioner.tasks", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/api/submissions", self.body(), format="json")
        sub = Submission.objects.get(pk=r.json()["id"])
        self.assertEqual(sub.status, "failed")
        self.assertNotIn("boom", sub.message)

    def test_missing_username_for_provider(self):
        r = self.client.post("/api/submissions", self.body(githubusername=""), format="json")
        self.assertEqual(r.status_code, 400)


class AdminTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        self.user = User.objects.create_superuser("admin", "a@example.com", "pw")
        self.client.force_login(self.user)

    def test_admin_pages_load(self):
        course = make_course()
        for url in [
            "/admin/",
            "/admin/provisioner/course/",
            "/admin/provisioner/course/add/",
            f"/admin/provisioner/course/{course.pk}/change/",
            "/admin/provisioner/submission/",
        ]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_copy_to_next_term(self):
        course = make_course(semester="Fall", year=2026)
        self.client.post(
            "/admin/provisioner/course/",
            {"action": "copy_to_next_term", "_selected_action": [course.pk]},
        )
        new = Course.objects.exclude(pk=course.pk).get()
        self.assertEqual((new.semester, new.year, new.active), ("Spring", 2027, False))
        self.assertNotEqual(new.token, course.token)

    def test_github_course_requires_org(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            Course(
                program="CSCI", number=1, name="x", semester="Fall", year=2026,
                token="t", provider=Provider.GITHUB,
            ).full_clean()


@override_settings(GITHUB_TOKEN="test-token")
class GitHubProviderTests(TestCase):
    """Exercise GitHubProvider against a mocked PyGithub client."""

    def setUp(self):
        from github import UnknownObjectException

        from .providers import GitHubProvider

        self.Unknown = UnknownObjectException
        self.course = make_course()
        self.sub = Submission(course=self.course, first_name="Ada", last_name="Lovelace", username="octocat")
        self.provider = GitHubProvider()
        self.gh = self.provider.gh = mock.MagicMock()
        self.org = self.gh.get_organization.return_value
        self.org.login = "Example-CSCI440"
        self.org.get_repo.side_effect = UnknownObjectException(404, {}, {})
        self.ta = mock.MagicMock(slug="ta")
        self.ta.name = "TA"
        self.org.get_teams.return_value = [self.ta]
        self.repo = self.org.create_repo.return_value
        self.repo.name = "CSCI440-F26-Ada-Lovelace"
        self.repo.full_name = "Example-CSCI440/CSCI440-F26-Ada-Lovelace"
        self.repo.html_url = "https://github.com/Example-CSCI440/CSCI440-F26-Ada-Lovelace"

    def test_creates_team_repo_and_grants_access(self):
        result = self.provider.provision(self.course, self.sub)
        self.org.create_team.assert_called_once_with("Ada Lovelace", privacy="closed", description="Team for Ada Lovelace")
        team = self.org.create_team.return_value
        team.add_membership.assert_called_once()
        self.org.create_repo.assert_called_once()
        self.assertEqual(self.org.create_repo.call_args.args[0], "CSCI440-F26-Ada-Lovelace")
        self.assertTrue(self.org.create_repo.call_args.kwargs["private"])
        team.update_team_repository.assert_called_once_with(self.repo, "maintain")
        self.ta.update_team_repository.assert_called_once_with(self.repo, "push")
        self.assertEqual(result.repo_url, self.repo.html_url)

    def test_uses_template_when_starter_set(self):
        self.course.starter_repo = "starter-repo"
        template = self.gh.get_repo.return_value
        template.is_template = True
        self.org.create_repo_from_template.return_value = self.repo
        self.provider.provision(self.course, self.sub)
        self.gh.get_repo.assert_called_once_with("Example-CSCI440/starter-repo")
        self.org.create_repo_from_template.assert_called_once()
        self.org.create_repo.assert_not_called()

    def test_existing_repo_fails(self):
        self.org.get_repo.side_effect = None
        with self.assertRaises(ProvisionError):
            self.provider.provision(self.course, self.sub)
        self.org.create_repo.assert_not_called()

    def test_existing_team_for_other_user_fails(self):
        from github import GithubException

        other = mock.MagicMock(slug="ada-lovelace")
        other.name = "Ada Lovelace"
        other.get_team_membership.side_effect = GithubException(404, {}, {})
        self.org.get_teams.return_value = [self.ta, other]
        with self.assertRaisesMessage(ProvisionError, "different GitHub account"):
            self.provider.provision(self.course, self.sub)

    def test_reuses_existing_team_for_same_user(self):
        mine = mock.MagicMock(slug="ada-lovelace")
        mine.name = "Ada Lovelace"
        self.org.get_teams.return_value = [self.ta, mine]
        self.provider.provision(self.course, self.sub)
        self.org.create_team.assert_not_called()
        mine.update_team_repository.assert_called_once_with(self.repo, "maintain")


@override_settings(TASKS=IMMEDIATE_TASKS, REST_FRAMEWORK=NO_THROTTLE, GITHUB_TOKEN="")
class NotConfiguredTests(TestCase):
    def test_missing_token_returns_503(self):
        course = make_course()
        r = APIClient().post(
            "/api/submissions",
            {"id": course.id, "firstname": "A", "lastname": "B", "githubusername": "x", "coursetoken": "osfall26"},
            format="json",
        )
        self.assertEqual(r.status_code, 503)
