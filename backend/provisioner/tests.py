import datetime
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import gitops
from .models import Course, GitLabSync, Provider, Submission, name_part, one_year_from_today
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
    def __init__(self, host, users=("octocat",)):
        self.host = host
        self.users = {u.lower() for u in users}
        self.taken = set()
        self.fail = None
        self.calls = []

    def user_exists(self, username):
        return username.lower() in self.users

    def check_available(self, course, submission):
        name = course.repo_name_for(submission.first_name, submission.last_name, "")
        if name in self.taken:
            raise ProvisionError(f"A {self.host} repo named '{name}' already exists.")

    def provision(self, course, submission, github=None):
        self.calls.append({"github": github})
        if self.fail:
            raise self.fail
        name = course.repo_name_for(submission.first_name, submission.last_name, "")
        url = f"https://{self.host}.com/org/{name}"
        return ProvisionResult(name, url, f"{self.host} ok", clone_url=url + ".git")


def make_course(**kw):
    defaults = dict(
        program="CSCI",
        number=440,
        name="Operating Systems",
        semester="Fall",
        year=2026,
        token="osfall26",
        use_github=True,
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

    def test_gitlab_access_defaults_to_one_year_out(self):
        with mock.patch("django.utils.timezone.localdate", return_value=datetime.date(2026, 8, 20)):
            self.assertEqual(make_course().gitlab_access_expires, datetime.date(2027, 8, 20))
        with mock.patch("django.utils.timezone.localdate", return_value=datetime.date(2028, 2, 29)):
            self.assertEqual(one_year_from_today(), datetime.date(2029, 2, 28))

    def test_any_term_regex_matches_only_this_students_repo_for_this_course(self):
        regex = make_course().any_term_repo_regex("Ada", "Lovelace", "octocat")
        for name in ("CSCI440-S26-Ada-Lovelace", "CSCI440-F25-ada-lovelace", "CSCI440-W19-Ada-Lovelace"):
            self.assertTrue(regex.fullmatch(name), name)
        for name in ("CSCI211-S26-Ada-Lovelace", "CSCI440-S26-Ada-Lovelacey", "CSCI440-S26-Ada-Lovelace-old"):
            self.assertFalse(regex.fullmatch(name), name)

    def test_name_part_strips_accents_and_keeps_case(self):
        self.assertEqual(name_part("José  McDonald"), "Jose-McDonald")
        self.assertEqual(name_part("   "), "student")

    def test_custom_pattern(self):
        course = make_course(repo_name_pattern="{username}-{program}{number}-{year}")
        self.assertEqual(course.repo_name_for("A", "B", "octocat"), "octocat-CSCI440-2026")

    def test_urls_derived(self):
        course = make_course(use_gitlab=True, gitlab_parent_group="CSUChico/CSCI440")
        self.assertEqual(course.github_url, "https://github.com/Example-CSCI440")
        self.assertEqual(course.gitlab_url, "https://gitlab.com/CSUChico/CSCI440")
        self.assertEqual(course.resolved_org_url, course.github_url)
        self.assertEqual(course.hosts_label, "GitHub + GitLab")

    def base(self, **kw):
        data = dict(program="CSCI", number=1, name="x", semester="Fall", year=2026, token="t")
        data.update(kw)
        return Course(**data)

    def test_validation(self):
        with self.assertRaises(ValidationError):  # neither host
            self.base(use_github=False, use_gitlab=False).full_clean()
        with self.assertRaises(ValidationError):  # GitHub without org
            self.base(use_github=True).full_clean()
        with self.assertRaises(ValidationError):  # GitLab without group
            self.base(use_github=False, use_gitlab=True).full_clean()
        with self.assertRaises(ValidationError):  # template name on GitLab-only
            self.base(
                use_github=False, use_gitlab=True, gitlab_parent_group="g", starter_repo="tmpl"
            ).full_clean()
        self.base(  # git URL starter is fine anywhere
            use_github=False, use_gitlab=True, gitlab_parent_group="g",
            starter_repo="https://github.com/x/starter.git",
        ).full_clean()


# Typed-username tests: turn sign-in off even if the local .env has OAuth keys.
NO_OAUTH = {"GITHUB_OAUTH_CLIENT_ID": "", "GITLAB_OAUTH_CLIENT_ID": ""}


@override_settings(TASKS=IMMEDIATE_TASKS, REST_FRAMEWORK=NO_THROTTLE, **NO_OAUTH)
class ApiTests(TestCase):
    def setUp(self):
        cache.clear()  # DRF throttle counters live in the cache
        self.client = APIClient()
        self.course = make_course()
        self.inactive = make_course(number=211, active=False)
        self.gh = FakeProvider("github")
        self.gl = FakeProvider("gitlab", users=("tanuki",))
        fake = lambda name: self.gh if name == Provider.GITHUB else self.gl  # noqa: E731
        for target in ("provisioner.api.get_provider", "provisioner.tasks.get_provider"):
            patcher = mock.patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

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

    def submit(self, **kw):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/api/submissions", self.body(**kw), format="json")

    def make_dual(self, **kw):
        self.course.use_gitlab = True
        self.course.gitlab_parent_group = "CSUChico/CSCI440"
        for k, v in kw.items():
            setattr(self.course, k, v)
        self.course.save()

    def test_courses_lists_only_active(self):
        r = self.client.get("/api/courses")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c["id"] for c in r.json()], [self.course.id])
        c = r.json()[0]
        self.assertEqual(c["coursename"], "Operating Systems")
        self.assertTrue(c["github"])
        self.assertFalse(c["gitlab"])
        self.assertEqual(c["orgurl"], "https://github.com/Example-CSCI440")
        self.assertIsNone(c["gitlabsync"])
        self.assertNotIn("token", c)

    def test_dual_course_json(self):
        self.make_dual()
        c = self.client.get("/api/courses").json()[0]
        self.assertTrue(c["github"] and c["gitlab"])
        self.assertEqual(c["gitlaburl"], "https://gitlab.com/CSUChico/CSCI440")
        self.assertEqual(c["gitlabsync"], "mirror")

    def test_token_check(self):
        ok = self.client.post("/api/test/token", {"id": self.course.id, "coursetoken": "osfall26"}, format="json")
        bad = self.client.post("/api/test/token", {"id": self.course.id, "coursetoken": "nope"}, format="json")
        inactive = self.client.post("/api/test/token", {"id": self.inactive.id, "coursetoken": "osfall26"}, format="json")
        self.assertEqual((ok.status_code, bad.status_code, inactive.status_code), (200, 403, 404))

    def test_username_check(self):
        ok = self.client.post("/api/test/github/username", {"githubusername": "OctoCat"}, format="json")
        bad = self.client.post("/api/test/github/username", {"githubusername": "ghost"}, format="json")
        gl = self.client.post("/api/test/gitlab/username", {"gitlabusername": "tanuki"}, format="json")
        self.assertEqual((ok.status_code, bad.status_code, gl.status_code), (200, 404, 200))

    def test_submission_success_flow(self):
        r = self.submit()
        self.assertEqual(r.status_code, 202, r.content)
        data = self.client.get(f"/api/submissions/{r.json()['id']}").json()
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["repo_name"], "CSCI440-F26-Ada-Lovelace")
        self.assertEqual(data["repo_url"], data["github_repo_url"])
        self.assertEqual(data["gitlab_repo_url"], "")
        self.assertTrue(Submission.objects.get(pk=data["id"]).task_id)
        self.assertEqual(self.gl.calls, [])

    def test_bad_token_rejected(self):
        r = self.submit(coursetoken="wrong")
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Submission.objects.exists())

    def test_unknown_user_rejected(self):
        self.assertEqual(self.submit(githubusername="ghost").status_code, 404)

    def test_existing_repo_rejected(self):
        self.gh.taken.add("CSCI440-F26-Ada-Lovelace")
        r = self.submit()
        self.assertEqual(r.status_code, 409)
        self.assertIn("already exists", r.json()["detail"])

    def test_duplicate_submission_rejected_case_insensitive(self):
        self.submit()
        r = self.submit(githubusername="OCTOCAT")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["status"], "succeeded")

    def test_failed_submission_can_be_retried(self):
        self.gh.fail = ProvisionError("GitHub said no")
        first = self.submit().json()["id"]
        self.assertEqual(Submission.objects.get(pk=first).status, "failed")
        self.assertEqual(Submission.objects.get(pk=first).message, "GitHub said no")

        self.gh.fail = None
        r = self.submit()
        self.assertEqual(r.status_code, 202)
        self.assertEqual(Submission.objects.get(pk=r.json()["id"]).status, "succeeded")

    def test_unexpected_error_marks_failed_with_generic_message(self):
        self.gh.fail = RuntimeError("boom")
        with self.assertLogs("provisioner.tasks", "ERROR"):
            r = self.submit()
        sub = Submission.objects.get(pk=r.json()["id"])
        self.assertEqual(sub.status, "failed")
        self.assertNotIn("boom", sub.message)

    def test_missing_username_for_provider(self):
        self.assertEqual(self.submit(githubusername="").status_code, 400)

    # --- GitHub + GitLab courses ---------------------------------------------
    def test_dual_requires_both_usernames(self):
        self.make_dual()
        r = self.submit()
        self.assertEqual(r.status_code, 400)
        self.assertIn("GitLab", r.json()["detail"])

    def test_dual_creates_github_then_gitlab_from_github(self):
        self.make_dual()
        r = self.submit(gitlabusername="tanuki")
        self.assertEqual(r.status_code, 202, r.content)
        sub = Submission.objects.get(pk=r.json()["id"])
        self.assertEqual(sub.status, "succeeded")
        self.assertTrue(sub.github_repo_url.startswith("https://github.com/"))
        self.assertTrue(sub.gitlab_repo_url.startswith("https://gitlab.com/"))
        # GitLab got the student's GitHub repo as its source.
        self.assertEqual(self.gl.calls[0]["github"].repo_url, sub.github_repo_url)
        self.assertIn("github ok", sub.message)
        self.assertIn("gitlab ok", sub.message)

    def test_dual_unknown_gitlab_user(self):
        self.make_dual()
        r = self.submit(gitlabusername="nobody")
        self.assertEqual(r.status_code, 404)
        self.assertIn("GitLab", r.json()["detail"])

    def test_dual_duplicate_by_gitlab_username(self):
        self.make_dual()
        self.submit(gitlabusername="tanuki")
        self.gh.users.add("someoneelse")
        r = self.submit(githubusername="someoneelse", gitlabusername="TANUKI")
        self.assertEqual(r.status_code, 409)

    def test_dual_partial_failure_retry_only_redoes_gitlab(self):
        from django.contrib.auth.models import User

        self.make_dual()
        self.gl.fail = ProvisionError("mirroring needs Premium")
        r = self.submit(gitlabusername="tanuki")
        sub = Submission.objects.get(pk=r.json()["id"])
        self.assertEqual(sub.status, "failed")
        self.assertTrue(sub.github_repo_url)
        self.assertFalse(sub.gitlab_repo_url)
        self.assertIn("GitHub repo was created", sub.message)
        self.assertEqual(len(self.gh.calls), 1)

        # Instructor fixes GitLab and retries from the admin.
        self.gl.fail = None
        admin = User.objects.create_superuser("admin", "a@example.com", "pw")
        self.client.force_login(admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                "/admin/provisioner/submission/",
                {"action": "retry", "_selected_action": [sub.pk]},
            )
        sub.refresh_from_db()
        self.assertEqual(sub.status, "succeeded")
        self.assertTrue(sub.gitlab_repo_url)
        self.assertEqual(len(self.gh.calls), 1)  # GitHub not redone
        self.assertEqual(self.gl.calls[-1]["github"].repo_url, sub.github_repo_url)

    def test_gitlab_only_course(self):
        self.course.use_github = False
        self.course.use_gitlab = True
        self.course.gitlab_parent_group = "CSUChico/CSCI644"
        self.course.save()
        r = self.submit(githubusername="", gitlabusername="tanuki")
        self.assertEqual(r.status_code, 202, r.content)
        sub = Submission.objects.get(pk=r.json()["id"])
        self.assertEqual(sub.status, "succeeded")
        self.assertEqual(sub.github_repo_url, "")
        self.assertIsNone(self.gl.calls[0]["github"])
        self.assertEqual(self.gh.calls, [])


OAUTH = dict(
    GITHUB_OAUTH_CLIENT_ID="gh-client", GITHUB_OAUTH_CLIENT_SECRET="gh-secret",
    GITLAB_OAUTH_CLIENT_ID="", GITLAB_OAUTH_CLIENT_SECRET="",
    PUBLIC_URL="https://repo.example.edu",
)


def fake_http(username="octocat", user_id=583231, token="tok"):
    """Patch requests in oauth.py: token exchange, then the profile read."""
    post = mock.Mock(ok=True, status_code=200, text="")
    post.json.return_value = {"access_token": token} if token else {"error": "bad_verification_code"}
    get = mock.Mock()
    get.json.return_value = {"login": username, "id": user_id, "name": "Ada L"}
    return (
        mock.patch("provisioner.oauth.requests.post", return_value=post),
        mock.patch("provisioner.oauth.requests.get", return_value=get),
    )


@override_settings(TASKS=IMMEDIATE_TASKS, REST_FRAMEWORK=NO_THROTTLE, **OAUTH)
class SignInTests(TestCase):
    setUp = ApiTests.setUp
    body = ApiTests.body
    submit = ApiTests.submit

    def sign_in(self, **kw):
        resp = self.client.get("/api/auth/github/login", {"next": "/#/course/1"})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("https://github.com/login/oauth/authorize?", resp["Location"])
        self.assertIn("redirect_uri=https%3A%2F%2Frepo.example.edu%2Fapi%2Fauth%2Fgithub%2Fcallback", resp["Location"])
        state = self.client.session["oauth_state_github"]
        post, get = fake_http(**kw)
        with post as p, get:
            resp = self.client.get("/api/auth/github/callback", {"code": "abc", "state": state})
        return resp, p

    def test_me_reports_which_hosts_have_sign_in(self):
        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["available"], {"github": True, "gitlab": False})
        self.assertIsNone(me["github"])

    def test_sign_in_flow_stores_identity_and_returns_to_app(self):
        resp, post = self.sign_in()
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/#/course/1")
        self.assertEqual(post.call_args.kwargs["data"]["client_secret"], "gh-secret")
        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["github"], {"username": "octocat", "name": "Ada L"})

    def test_submission_uses_signed_in_account_not_typed_one(self):
        self.sign_in()
        resp = self.submit(githubusername="someone-else")
        self.assertEqual(resp.status_code, 202, resp.content)
        sub = Submission.objects.get()
        self.assertEqual((sub.github_username, sub.github_user_id), ("octocat", 583231))
        # Cleared afterwards so the next student on this computer starts fresh.
        self.assertIsNone(self.client.get("/api/auth/me").json()["github"])

    def test_submission_requires_sign_in(self):
        resp = self.submit()
        self.assertEqual(resp.status_code, 401)
        self.assertIn("sign in with GitHub", resp.json()["detail"])

    def test_old_sign_in_no_longer_counts(self):
        self.sign_in()
        with override_settings(OAUTH_SIGNIN_MAX_AGE=-1):
            self.assertEqual(self.submit().status_code, 401)

    def test_duplicate_caught_by_account_id_after_rename(self):
        self.sign_in()
        self.assertEqual(self.submit().status_code, 202)
        self.gh.users.add("octocat-renamed")
        self.sign_in(username="octocat-renamed")
        self.assertEqual(self.submit().status_code, 409)

    def test_bad_state_is_rejected(self):
        self.client.get("/api/auth/github/login")
        resp = self.client.get("/api/auth/github/callback", {"code": "abc", "state": "forged"})
        self.assertIn("auth_error=", resp["Location"])
        self.assertIsNone(self.client.get("/api/auth/me").json()["github"])

    def test_failed_token_exchange_reports_error(self):
        resp, _ = self.sign_in(token=None)
        self.assertTrue(resp["Location"].startswith("/#/course/1?auth_error="))

    def test_next_must_stay_on_this_site(self):
        self.client.get("/api/auth/github/login", {"next": "//evil.example.com/"})
        self.assertEqual(self.client.session["oauth_next"], "/")

    def test_gitlab_without_keys_keeps_typed_username(self):
        self.course.use_github, self.course.use_gitlab = False, True
        self.course.gitlab_parent_group = "g"
        self.course.save()
        self.assertEqual(self.client.get("/api/auth/gitlab/login").status_code, 404)
        resp = self.submit(gitlabusername="tanuki")
        self.assertEqual(resp.status_code, 202, resp.content)

    def test_logout_clears_one_host(self):
        self.sign_in()
        self.client.post("/api/auth/logout", {"provider": "github"}, format="json")
        self.assertIsNone(self.client.get("/api/auth/me").json()["github"])


class AdminTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        self.user = User.objects.create_superuser("admin", "a@example.com", "pw")
        self.client.force_login(self.user)

    def test_admin_pages_load(self):
        course = make_course(use_gitlab=True, gitlab_parent_group="g/x")
        Submission.objects.create(
            course=course, first_name="A", last_name="B", github_username="a",
            gitlab_username="b", github_repo_url="https://github.com/o/r",
        )
        for url in [
            "/admin/",
            "/admin/provisioner/course/",
            "/admin/provisioner/course/add/",
            f"/admin/provisioner/course/{course.pk}/change/",
            "/admin/provisioner/submission/",
        ]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_copy_to_next_term(self):
        course = make_course(semester="Fall", year=2026, gitlab_access_expires=datetime.date(2020, 1, 1))
        self.client.post(
            "/admin/provisioner/course/",
            {"action": "copy_to_next_term", "_selected_action": [course.pk]},
        )
        new = Course.objects.exclude(pk=course.pk).get()
        self.assertEqual((new.semester, new.year, new.active), ("Spring", 2027, False))
        self.assertNotEqual(new.token, course.token)
        self.assertEqual(new.gitlab_access_expires, one_year_from_today())

    def test_copy_keeps_never_expiring_access(self):
        course = make_course(semester="Fall", year=2026, gitlab_access_expires=None)
        self.client.post(
            "/admin/provisioner/course/",
            {"action": "copy_to_next_term", "_selected_action": [course.pk]},
        )
        self.assertIsNone(Course.objects.exclude(pk=course.pk).get().gitlab_access_expires)


@override_settings(GITHUB_TOKEN="test-token")
class GitHubProviderTests(TestCase):
    """Exercise GitHubProvider against a mocked PyGithub client."""

    def setUp(self):
        from github import UnknownObjectException

        from .providers import GitHubProvider

        self.course = make_course()
        self.sub = Submission(course=self.course, first_name="Ada", last_name="Lovelace", github_username="octocat")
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
        self.repo.clone_url = self.repo.html_url + ".git"

    def test_creates_team_repo_and_grants_access(self):
        result = self.provider.provision(self.course, self.sub)
        self.org.create_team.assert_called_once_with("Ada Lovelace", privacy="closed", description="Team for Ada Lovelace")
        team = self.org.create_team.return_value
        team.add_membership.assert_called_once()
        self.assertEqual(self.org.create_repo.call_args.args[0], "CSCI440-F26-Ada-Lovelace")
        self.assertTrue(self.org.create_repo.call_args.kwargs["private"])
        team.update_team_repository.assert_called_once_with(self.repo, "maintain")
        self.ta.update_team_repository.assert_called_once_with(self.repo, "push")
        self.assertEqual(result.repo_url, self.repo.html_url)
        self.assertEqual(result.clone_url, self.repo.clone_url)

    def _returning_student(self):
        """Ada already has a team from earlier terms, with repos from two of them."""
        from datetime import datetime

        self.course.returning_students = "rename"
        self.course.starter_repo = "starter-repo"
        team = mock.MagicMock(slug="ada-lovelace")
        team.name = "Ada Lovelace"
        self.org.get_teams.return_value = [self.ta, team]

        def repo(name, created, archived=False):
            r = mock.MagicMock(created_at=datetime(*created), archived=archived)
            r.name, r.full_name = name, f"Example-CSCI440/{name}"
            return r

        older = repo("CSCI440-F25-Ada-Lovelace", (2025, 8, 20))
        latest = repo("CSCI440-S26-Ada-Lovelace", (2026, 1, 22), archived=True)
        other = repo("CSCI211-S26-Ada-Lovelace", (2026, 1, 23))
        team.get_repos.return_value = [older, latest, other]
        return team, latest

    def test_returning_student_gets_latest_earlier_repo_renamed(self):
        team, latest = self._returning_student()
        result = self.provider.provision(self.course, self.sub)
        latest.edit.assert_has_calls([
            mock.call(archived=False),
            mock.call(name="CSCI440-F26-Ada-Lovelace", description=mock.ANY),
        ])
        self.org.create_repo.assert_not_called()
        self.org.create_repo_from_template.assert_not_called()
        team.update_team_repository.assert_called_once_with(latest, "maintain")
        self.ta.update_team_repository.assert_called_once_with(latest, "push")
        self.assertIn("Renamed your earlier repo Example-CSCI440/CSCI440-S26-Ada-Lovelace", result.message)

    def test_returning_student_without_earlier_repo_gets_new_one(self):
        team, _ = self._returning_student()
        team.get_repos.return_value = []
        self.course.starter_repo = ""
        self.provider.provision(self.course, self.sub)
        self.org.create_repo.assert_called_once()

    def test_new_repo_mode_ignores_earlier_repos(self):
        team, latest = self._returning_student()
        self.course.returning_students = "new"
        self.course.starter_repo = ""
        self.provider.provision(self.course, self.sub)
        latest.edit.assert_not_called()
        team.get_repos.assert_not_called()
        self.org.create_repo.assert_called_once()

    def test_uses_template_when_starter_is_a_name(self):
        self.course.starter_repo = "starter-repo"
        template = self.gh.get_repo.return_value
        template.is_template = True
        self.org.create_repo_from_template.return_value = self.repo
        self.repo.get_branches.return_value.totalCount = 1
        self.provider.provision(self.course, self.sub)
        self.gh.get_repo.assert_called_once_with("Example-CSCI440/starter-repo")
        self.org.create_repo_from_template.assert_called_once()
        self.org.create_repo.assert_not_called()

    def test_starter_git_url_is_pushed_into_new_repo(self):
        self.course.starter_repo = "https://github.com/someone/starter.git"
        with mock.patch("provisioner.providers.gitops.copy_repo") as copy:
            self.provider.provision(self.course, self.sub)
        copy.assert_called_once_with("https://github.com/someone/starter.git", self.repo.clone_url)
        self.org.create_repo.assert_called_once()

    def test_starter_copy_failure_is_reported(self):
        self.course.starter_repo = "https://github.com/someone/starter.git"
        with mock.patch(
            "provisioner.providers.gitops.copy_repo",
            side_effect=gitops.GitError("repository not found"),
        ):
            with self.assertRaisesMessage(ProvisionError, "repository not found"):
                self.provider.provision(self.course, self.sub)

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


@override_settings(GITLAB_TOKEN="gl-token", GITHUB_TOKEN="gh-admin", GITHUB_MIRROR_TOKEN="gh-read")
class GitLabProviderTests(TestCase):
    """Exercise GitLabProvider against a mocked python-gitlab client."""

    def setUp(self):
        from .providers import GitLabProvider

        self.course = make_course(use_gitlab=True, gitlab_parent_group="CSUChico/CSCI440")
        self.sub = Submission(
            course=self.course, first_name="Ada", last_name="Lovelace",
            github_username="octocat", gitlab_username="tanuki",
        )
        self.provider = GitLabProvider()
        gl = self.provider.gl = mock.MagicMock()
        user = mock.MagicMock(id=7, username="tanuki")
        gl.users.list.return_value = [user]
        self.parent = mock.MagicMock(id=1, full_path="CSUChico/CSCI440")
        self.subgroup = mock.MagicMock(id=2)
        self.subgroup.projects.list.return_value = []
        # By default the student has no access to the new subgroup yet.
        self.subgroup.members_all.get.side_effect = (
            self.provider.gitlab.exceptions.GitlabGetError("404")
        )

        def get_group(ref):
            if ref == "CSUChico/CSCI440":
                return self.parent
            raise self.provider.gitlab.exceptions.GitlabGetError("404")

        gl.groups.get.side_effect = get_group
        gl.groups.create.return_value = self.subgroup
        self.project = gl.projects.create.return_value
        self.project.path = "CSCI440-F26-Ada-Lovelace"
        self.project.web_url = "https://gitlab.com/CSUChico/CSCI440/CSCI440-Ada-Lovelace/CSCI440-F26-Ada-Lovelace"
        self.project.http_url_to_repo = self.project.web_url + ".git"
        self.project.path_with_namespace = "CSUChico/CSCI440/CSCI440-Ada-Lovelace/CSCI440-F26-Ada-Lovelace"
        self.github = ProvisionResult(
            "CSCI440-F26-Ada-Lovelace",
            "https://github.com/Example-CSCI440/CSCI440-F26-Ada-Lovelace",
            clone_url="https://github.com/Example-CSCI440/CSCI440-F26-Ada-Lovelace.git",
        )

    def test_mirror_mode_sets_up_pull_mirror_with_read_token(self):
        result = self.provider.provision(self.course, self.sub, github=self.github)
        data = self.project.pull_mirror.create.call_args.args[0]
        self.assertEqual(data["url"], self.github.clone_url)
        self.assertEqual(data["auth_password"], "gh-read")
        self.assertTrue(data["enabled"] and data["mirror_trigger_builds"])
        self.project.pull_mirror.start.assert_called_once()
        self.assertEqual(self.provider.gl.projects.create.call_args.args[0]["name"], self.github.repo_name)
        self.subgroup.members.create.assert_called_once()
        self.assertIn("mirrors your GitHub repo", result.message)

    def test_copy_mode_pushes_github_repo_once(self):
        self.course.gitlab_sync = GitLabSync.COPY
        with mock.patch("provisioner.providers.gitops.copy_repo") as copy:
            self.provider.provision(self.course, self.sub, github=self.github)
        copy.assert_called_once_with(self.github.clone_url, self.project.http_url_to_repo)
        self.project.pull_mirror.create.assert_not_called()

    def test_gitlab_only_seeds_from_starter_url(self):
        self.course.use_github = False
        self.course.starter_repo = "https://github.com/someone/starter.git"
        with mock.patch("provisioner.providers.gitops.copy_repo") as copy:
            self.provider.provision(self.course, self.sub)
        copy.assert_called_once_with(self.course.starter_repo, self.project.http_url_to_repo)

    def test_retry_reuses_project_left_by_failed_attempt(self):
        # The first attempt created the subgroup (with the student in it) and
        # the project, then failed. The retry finishes instead of refusing.
        existing_sub = mock.MagicMock(id=2)
        existing_sub.members_all.list.return_value = [mock.MagicMock(id=7)]
        existing_sub.members_all.get.side_effect = None
        existing_sub.members_all.get.return_value = mock.MagicMock(
            access_level=self.provider.gitlab.const.AccessLevel.MAINTAINER
        )
        existing_sub.projects.list.return_value = [
            mock.MagicMock(path=self.github.repo_name, id=9)
        ]
        self.provider.gl.groups.get.side_effect = lambda ref: (
            self.parent if ref == "CSUChico/CSCI440" else existing_sub
        )
        self.provider.gl.projects.get.return_value = self.project
        self.provider.provision(self.course, self.sub, github=self.github)
        self.provider.gl.projects.create.assert_not_called()
        self.provider.gl.projects.get.assert_called_once_with(9)
        self.project.pull_mirror.create.assert_called_once()

    def test_returning_student_gets_earlier_project_renamed_and_mirror_repointed(self):
        self.course.returning_students = "rename"
        existing_sub = mock.MagicMock(id=2)
        existing_sub.members_all.list.return_value = [mock.MagicMock(id=7)]
        existing_sub.members_all.get.side_effect = None
        existing_sub.members_all.get.return_value = mock.MagicMock(
            access_level=self.provider.gitlab.const.AccessLevel.MAINTAINER
        )
        existing_sub.projects.list.return_value = [
            mock.MagicMock(path="CSCI440-S26-Ada-Lovelace", id=9, created_at="2026-01-22T10:00:00Z"),
            mock.MagicMock(path="CSCI440-F25-Ada-Lovelace", id=8, created_at="2025-08-20T10:00:00Z"),
        ]
        self.provider.gl.groups.get.side_effect = lambda ref: (
            self.parent if ref == "CSUChico/CSCI440" else existing_sub
        )
        earlier = self.provider.gl.projects.get.return_value
        earlier.path, earlier.archived = "CSCI440-S26-Ada-Lovelace", True
        result = self.provider.provision(self.course, self.sub, github=self.github)
        self.provider.gl.projects.get.assert_called_once_with(9)
        earlier.unarchive.assert_called_once()
        self.assertEqual(earlier.path, self.github.repo_name)
        earlier.save.assert_called_once()
        self.provider.gl.projects.create.assert_not_called()
        self.assertEqual(earlier.pull_mirror.create.call_args.args[0]["url"], self.github.clone_url)
        self.assertIn("Renamed from CSCI440-S26-Ada-Lovelace", result.message)

    def test_skips_membership_when_user_already_has_more_access(self):
        # e.g. an instructor testing with their own account, who owns the parent group.
        owner = self.provider.gitlab.const.AccessLevel.OWNER
        self.subgroup.members_all.get.side_effect = None
        self.subgroup.members_all.get.return_value = mock.MagicMock(access_level=owner)
        self.provider.provision(self.course, self.sub, github=self.github)
        self.subgroup.members.create.assert_not_called()
        self.subgroup.members.get.assert_not_called()

    def test_raises_existing_lower_access_to_maintainer(self):
        const = self.provider.gitlab.const.AccessLevel
        self.subgroup.members_all.get.side_effect = None
        self.subgroup.members_all.get.return_value = mock.MagicMock(access_level=const.DEVELOPER)
        self.subgroup.members.create.side_effect = (
            self.provider.gitlab.exceptions.GitlabCreateError("409 Member already exists")
        )
        member = self.subgroup.members.get.return_value
        self.provider.provision(self.course, self.sub, github=self.github)
        self.assertEqual(member.access_level, const.MAINTAINER)
        member.save.assert_called_once()

    def test_mirror_without_premium_gives_clear_message(self):
        self.project.pull_mirror.create.side_effect = (
            self.provider.gitlab.exceptions.GitlabCreateError("403 Forbidden")
        )
        with self.assertRaisesMessage(ProvisionError, "Premium or Ultimate"):
            self.provider.provision(self.course, self.sub, github=self.github)


@override_settings(
    GITHUB_TOKEN="gh-admin", GITHUB_MIRROR_TOKEN="", GITLAB_TOKEN="gl/tok",
    GITHUB_WEB_URL="https://github.com", GITLAB_URL="https://gitlab.example.edu",
)
class GitOpsTests(TestCase):
    def test_credentials_only_for_matching_hosts(self):
        self.assertEqual(
            gitops.with_credentials("https://github.com/o/r.git"),
            "https://x-access-token:gh-admin@github.com/o/r.git",
        )
        self.assertEqual(
            gitops.with_credentials("https://gitlab.example.edu/g/p.git", write=True),
            "https://oauth2:gl%2Ftok@gitlab.example.edu/g/p.git",
        )
        self.assertEqual(
            gitops.with_credentials("https://bitbucket.org/o/r.git"),
            "https://bitbucket.org/o/r.git",
        )

    def test_copy_repo_runs_clone_then_mirror_push_and_scrubs_tokens(self):
        import subprocess

        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            if args[1] == "push":
                raise subprocess.CalledProcessError(
                    1, args, stderr="fatal: unable to access 'https://oauth2:gl%2Ftok@x/': 403"
                )

        with mock.patch("provisioner.gitops.subprocess.run", side_effect=fake_run):
            with self.assertRaises(gitops.GitError) as ctx:
                gitops.copy_repo("https://github.com/o/s.git", "https://gitlab.example.edu/g/p.git")
        self.assertEqual(calls[0][1:3], ["clone", "--bare"])
        self.assertEqual(calls[1][1:3], ["push", "--mirror"])
        self.assertNotIn("gl%2Ftok", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))


@override_settings(TASKS=IMMEDIATE_TASKS, REST_FRAMEWORK=NO_THROTTLE, GITHUB_TOKEN="", **NO_OAUTH)
class NotConfiguredTests(TestCase):
    def test_missing_token_returns_503(self):
        cache.clear()
        course = make_course()
        r = APIClient().post(
            "/api/submissions",
            {"id": course.id, "firstname": "A", "lastname": "B", "githubusername": "x", "coursetoken": "osfall26"},
            format="json",
        )
        self.assertEqual(r.status_code, 503)
