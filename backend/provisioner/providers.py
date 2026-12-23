"""Git hosting providers: the code that talks to GitHub and GitLab.

Each provider exposes the same small interface so the API views and the
background task don't care which host a course uses:

* ``user_exists(username)``: quick check for the signup form.
* ``check_available(course, submission)``: raises ``ProvisionError`` if this
  student's repo already exists (run before queueing, for fast feedback).
* ``provision(course, submission)``: does the work and returns a
  ``ProvisionResult``. It runs in the background worker.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from django.conf import settings

from .models import Course, Provider, Submission

logger = logging.getLogger(__name__)


class ProvisionError(Exception):
    """An expected failure. The message is safe to show to students."""


class ProviderNotConfigured(ProvisionError):
    """The server has no token for this git host."""


@dataclass
class ProvisionResult:
    repo_name: str
    repo_url: str
    message: str = ""


class BaseProvider:
    def user_exists(self, username: str) -> bool:
        raise NotImplementedError

    def check_available(self, course: Course, submission: Submission) -> None:
        raise NotImplementedError

    def provision(self, course: Course, submission: Submission) -> ProvisionResult:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #
class GitHubProvider(BaseProvider):
    def __init__(self, token: str | None = None, base_url: str | None = None):
        from github import Auth, Github

        token = token or settings.GITHUB_TOKEN
        if not token:
            raise ProviderNotConfigured("GitHub is not configured on this server.")
        self.gh = Github(
            auth=Auth.Token(token), base_url=base_url or settings.GITHUB_API_URL
        )

    # PyGithub is imported lazily so the GitLab-only deployments don't pay for it.
    @staticmethod
    def _gh_exc():
        from github import GithubException, UnknownObjectException

        return GithubException, UnknownObjectException

    def user_exists(self, username: str) -> bool:
        _, Unknown = self._gh_exc()
        try:
            self.gh.get_user(username)
            return True
        except Unknown:
            return False

    def _org(self, course: Course):
        _, Unknown = self._gh_exc()
        try:
            return self.gh.get_organization(course.github_org)
        except Unknown:
            raise ProvisionError(
                f"GitHub organization '{course.github_org}' was not found. "
                "Please contact your instructor."
            )

    @staticmethod
    def team_name(submission: Submission) -> str:
        return f"{submission.first_name.strip()} {submission.last_name.strip()}"

    def check_available(self, course: Course, submission: Submission) -> None:
        _, Unknown = self._gh_exc()
        org = self._org(course)
        repo_name = course.repo_name_for(
            submission.first_name, submission.last_name, submission.username
        )
        try:
            org.get_repo(repo_name)
        except Unknown:
            return
        raise ProvisionError(
            f"A repo named '{repo_name}' already exists for {course}. "
            "Contact your instructor if you need a new one."
        )

    def provision(self, course: Course, submission: Submission) -> ProvisionResult:
        GithubException, Unknown = self._gh_exc()
        org = self._org(course)
        repo_name = course.repo_name_for(
            submission.first_name, submission.last_name, submission.username
        )
        description = (
            f"Private repo for {course.program}{course.number} "
            f"({course.semester} {course.year}) created for "
            f"{submission.first_name} {submission.last_name}"
        )

        try:
            user = self.gh.get_user(submission.username)
        except Unknown:
            raise ProvisionError(f"GitHub user '{submission.username}' was not found.")

        # 1. Team for the student (reused if it already exists with them in it).
        team = self._get_or_create_team(org, submission, user)

        # 2. Repo: from a template, or empty.
        try:
            org.get_repo(repo_name)
            raise ProvisionError(f"Repo '{repo_name}' already exists.")
        except Unknown:
            pass

        try:
            if course.starter_repo:
                template = self._template(org, course.starter_repo)
                repo = org.create_repo_from_template(
                    repo_name, template, description=description, private=True
                )
            else:
                repo = org.create_repo(
                    repo_name,
                    description=description,
                    private=True,
                    has_issues=True,
                    has_wiki=True,
                )
        except GithubException as exc:
            logger.exception("GitHub repo creation failed for %s", repo_name)
            raise ProvisionError(f"GitHub could not create the repo: {_gh_msg(exc)}")

        # 3. Access for the student team, then the TA team (if present).
        team.update_team_repository(repo, course.student_permission)
        if course.ta_team:
            ta = self._find_team(org, course.ta_team)
            if ta is not None:
                ta.update_team_repository(repo, "push")
            else:
                logger.info("No '%s' team in %s; skipping", course.ta_team, org.login)

        return ProvisionResult(
            repo_name=repo.name,
            repo_url=repo.html_url,
            message=(
                f"Created {repo.full_name}. Check your email or "
                f"{course.resolved_org_url} to accept the organization invitation."
            ),
        )

    def _template(self, org, starter: str):
        _, Unknown = self._gh_exc()
        full = starter if "/" in starter else f"{org.login}/{starter}"
        try:
            template = self.gh.get_repo(full)
        except Unknown:
            raise ProvisionError(
                f"Starter repo '{full}' was not found. Please contact your instructor."
            )
        if not template.is_template:
            raise ProvisionError(
                f"Starter repo '{full}' is not marked as a template repository."
            )
        return template

    @staticmethod
    def _find_team(org, name: str):
        for team in org.get_teams():
            if team.name.lower() == name.lower() or team.slug == name.lower():
                return team
        return None

    def _get_or_create_team(self, org, submission: Submission, user):
        GithubException, _ = self._gh_exc()
        name = self.team_name(submission)
        team = self._find_team(org, name)
        if team is not None:
            try:
                # Active or pending (invited) membership both count.
                team.get_team_membership(user)
            except GithubException:
                raise ProvisionError(
                    f"A team named '{name}' already exists in {org.login} for a "
                    "different GitHub account. Contact your instructor."
                )
            return team
        try:
            team = org.create_team(
                name,
                privacy="closed",
                description=f"Team for {name}",
            )
            team.add_membership(user, role="member")
        except GithubException as exc:
            logger.exception("GitHub team creation failed for %s", name)
            raise ProvisionError(f"GitHub could not create your team: {_gh_msg(exc)}")
        return team


def _gh_msg(exc) -> str:
    data = getattr(exc, "data", None) or {}
    if isinstance(data, dict):
        errors = data.get("errors")
        if errors and isinstance(errors, list) and isinstance(errors[0], dict):
            return errors[0].get("message") or data.get("message", str(exc))
        return data.get("message", str(exc))
    return str(exc)


# --------------------------------------------------------------------------- #
# GitLab
# --------------------------------------------------------------------------- #
class GitLabProvider(BaseProvider):
    """Mirrors the Go version: one private subgroup per student under the course's
    parent group, with one project per semester inside it."""

    def __init__(self, token: str | None = None, url: str | None = None):
        import gitlab

        token = token or settings.GITLAB_TOKEN
        if not token:
            raise ProviderNotConfigured("GitLab is not configured on this server.")
        self.gitlab = gitlab
        self.gl = gitlab.Gitlab(url or settings.GITLAB_URL, private_token=token)

    def _user(self, username: str):
        for user in self.gl.users.list(username=username, get_all=False):
            if user.username.lower() == username.lower():
                return user
        return None

    def user_exists(self, username: str) -> bool:
        return self._user(username) is not None

    def _parent(self, course: Course):
        try:
            return self.gl.groups.get(course.gitlab_parent_group)
        except self.gitlab.exceptions.GitlabGetError:
            raise ProvisionError(
                f"GitLab group '{course.gitlab_parent_group}' was not found. "
                "Please contact your instructor."
            )

    @staticmethod
    def subgroup_path(course: Course, submission: Submission) -> str:
        from .models import name_part

        return (
            f"{course.program}{course.number}-"
            f"{name_part(submission.first_name)}-{name_part(submission.last_name)}"
        )

    def _subgroup(self, parent, path: str):
        try:
            return self.gl.groups.get(f"{parent.full_path}/{path}")
        except self.gitlab.exceptions.GitlabGetError:
            return None

    def check_available(self, course: Course, submission: Submission) -> None:
        parent = self._parent(course)
        sub = self._subgroup(parent, self.subgroup_path(course, submission))
        if sub is None:
            return
        repo_name = course.repo_name_for(
            submission.first_name, submission.last_name, submission.username
        )
        if any(p.path == repo_name for p in sub.projects.list(get_all=True)):
            raise ProvisionError(
                f"A GitLab project named '{repo_name}' already exists for {course}. "
                "Contact your instructor if you need a new one."
            )

    def provision(self, course: Course, submission: Submission) -> ProvisionResult:
        gle = self.gitlab.exceptions
        user = self._user(submission.username)
        if user is None:
            raise ProvisionError(f"GitLab user '{submission.username}' was not found.")

        parent = self._parent(course)
        sub_path = self.subgroup_path(course, submission)
        repo_name = course.repo_name_for(
            submission.first_name, submission.last_name, submission.username
        )
        description = (
            f"Private repo for {course.program}{course.number} "
            f"({course.semester} {course.year}) created for "
            f"{submission.first_name} {submission.last_name}"
        )

        # 1. Student subgroup (reused across semesters if it's theirs).
        sub = self._subgroup(parent, sub_path)
        if sub is None:
            try:
                sub = self.gl.groups.create(
                    {
                        "name": sub_path,
                        "path": sub_path,
                        "parent_id": parent.id,
                        "visibility": "private",
                        "description": description,
                    }
                )
            except gle.GitlabCreateError as exc:
                raise ProvisionError(f"GitLab could not create your group: {exc}")
        else:
            member_ids = {m.id for m in sub.members_all.list(get_all=True)}
            if user.id not in member_ids:
                raise ProvisionError(
                    f"GitLab group '{sub_path}' already exists for a different "
                    "account. Contact your instructor."
                )

        # 2. Project for this semester.
        if any(p.path == repo_name for p in sub.projects.list(get_all=True)):
            raise ProvisionError(f"GitLab project '{repo_name}' already exists.")
        params = {
            "name": repo_name,
            "path": repo_name,
            "namespace_id": sub.id,
            "visibility": "private",
            "description": description,
            "issues_enabled": True,
            "wiki_enabled": True,
        }
        if course.starter_repo:
            params["import_url"] = course.starter_repo
        try:
            project = self.gl.projects.create(params)
        except gle.GitlabCreateError as exc:
            raise ProvisionError(f"GitLab could not create the project: {exc}")

        # 3. Make the student a maintainer of their subgroup.
        self._set_membership(sub, user.id, course.gitlab_access_expires)

        return ProvisionResult(
            repo_name=project.path,
            repo_url=project.web_url,
            message=f"Created {project.path_with_namespace}.",
        )

    def _set_membership(self, group, user_id: int, expires: date | None):
        gle = self.gitlab.exceptions
        level = self.gitlab.const.AccessLevel.MAINTAINER
        data = {"user_id": user_id, "access_level": level}
        if expires:
            data["expires_at"] = expires.isoformat()
        try:
            group.members.create(data)
        except gle.GitlabCreateError:
            # Already a direct member: refresh their access and expiry.
            member = group.members.get(user_id)
            member.access_level = level
            if expires:
                member.expires_at = expires.isoformat()
            member.save()


# --------------------------------------------------------------------------- #
def get_provider(name: str) -> BaseProvider:
    if name == Provider.GITHUB:
        return GitHubProvider()
    if name == Provider.GITLAB:
        return GitLabProvider()
    raise ProvisionError(f"Unknown provider '{name}'.")
