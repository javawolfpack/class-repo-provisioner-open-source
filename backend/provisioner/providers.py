"""Git hosting providers: the code that talks to GitHub and GitLab.

Each provider exposes the same small interface so the API views and the
background task don't care which host(s) a course uses:

* ``user_exists(username)``: quick check for the signup form.
* ``check_available(course, submission)``: raises ``ProvisionError`` if this
  student's repo already exists (run before queueing, for fast feedback).
* ``provision(course, submission, ...)``: does the work and returns a
  ``ProvisionResult``. It runs in the background worker.

For courses that use both hosts, GitHub is provisioned first and the GitLab
project is then filled from the student's GitHub repo, as a pull mirror or a
one-time copy (``Course.gitlab_sync``).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date

from django.conf import settings

from . import gitops
from .models import (
    Course,
    GitLabSync,
    Provider,
    ReturningStudents,
    Submission,
    is_git_url,
)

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
    clone_url: str = ""  # HTTPS clone URL (no credentials)


def _previous_term_match(course: Course, submission: Submission, current: str):
    """Return a function telling whether a repo name is this student's repo for
    this course from a different term (None unless the course renames)."""
    if course.returning_students != ReturningStudents.RENAME:
        return None
    username = submission.github_username or submission.gitlab_username
    regex = course.any_term_repo_regex(submission.first_name, submission.last_name, username)
    return lambda name: bool(regex.fullmatch(name)) and name.lower() != current.lower()


def _description(course: Course, submission: Submission) -> str:
    return (
        f"Private repo for {course.program}{course.number} "
        f"({course.semester} {course.year}) created for "
        f"{submission.first_name} {submission.last_name}"
    )


def _repo_name(course: Course, submission: Submission) -> str:
    """Same name on both hosts; {username} means the GitHub username when GitHub
    is used, otherwise the GitLab username."""
    username = (
        submission.github_username if course.use_github else submission.gitlab_username
    )
    return course.repo_name_for(submission.first_name, submission.last_name, username)


def _seed(source_url: str, dest_url: str, what: str) -> None:
    try:
        gitops.copy_repo(source_url, dest_url)
    except gitops.GitError as exc:
        raise ProvisionError(f"Could not copy {what}: {exc}")


class BaseProvider:
    def user_exists(self, username: str) -> bool:
        raise NotImplementedError

    def check_available(self, course: Course, submission: Submission) -> None:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #
class GitHubProvider(BaseProvider):
    TEMPLATE_WAIT = 60  # seconds to wait for GitHub to finish generating a template

    def __init__(self, token: str | None = None, base_url: str | None = None):
        from github import Auth, Github

        token = token or settings.GITHUB_TOKEN
        if not token:
            raise ProviderNotConfigured("GitHub is not configured on this server.")
        self.gh = Github(
            auth=Auth.Token(token), base_url=base_url or settings.GITHUB_API_URL
        )

    # PyGithub is imported lazily so GitLab-only deployments don't pay for it.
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
        repo_name = _repo_name(course, submission)
        try:
            org.get_repo(repo_name)
        except Unknown:
            return
        raise ProvisionError(
            f"A GitHub repo named '{repo_name}' already exists for {course}. "
            "Contact your instructor if you need a new one."
        )

    def provision(self, course: Course, submission: Submission) -> ProvisionResult:
        GithubException, Unknown = self._gh_exc()
        org = self._org(course)
        repo_name = _repo_name(course, submission)
        description = _description(course, submission)

        try:
            user = self.gh.get_user(submission.github_username)
        except Unknown:
            raise ProvisionError(
                f"GitHub user '{submission.github_username}' was not found."
            )

        # 1. Team for the student (reused if it already exists with them in it).
        team = self._get_or_create_team(org, submission, user)

        # 2. Repo: from a template, from a starter git URL, or empty.
        try:
            org.get_repo(repo_name)
            raise ProvisionError(f"GitHub repo '{repo_name}' already exists.")
        except Unknown:
            pass

        previous = self._previous_repo(team, course, submission, repo_name)
        if previous is not None:
            old_name = previous.full_name
            repo = self._rename(previous, repo_name, description)
            self._grant_access(org, team, repo, course)
            return ProvisionResult(
                repo_name=repo.name,
                repo_url=repo.html_url,
                clone_url=repo.clone_url,
                message=(
                    f"Renamed your earlier repo {old_name} to "
                    f"{repo.full_name}; your earlier work is still there."
                ),
            )

        starter = course.starter_repo
        try:
            if starter and not is_git_url(starter):
                template = self._template(org, starter)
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

        if starter and is_git_url(starter):
            _seed(starter, repo.clone_url, "the starter code into GitHub")
        elif starter:
            self._wait_for_content(repo)

        # 3. Access for the student team, then the TA team (if present).
        self._grant_access(org, team, repo, course)

        return ProvisionResult(
            repo_name=repo.name,
            repo_url=repo.html_url,
            clone_url=repo.clone_url,
            message=(
                f"Created {repo.full_name}. Accept the organization invitation by email "
                f"or at {course.github_url}."
            ),
        )

    def _grant_access(self, org, team, repo, course: Course) -> None:
        team.update_team_repository(repo, course.student_permission)
        if course.ta_team:
            ta = self._find_team(org, course.ta_team)
            if ta is not None:
                ta.update_team_repository(repo, "push")
            else:
                logger.info("No '%s' team in %s; skipping", course.ta_team, org.login)

    def _previous_repo(self, team, course: Course, submission: Submission, repo_name: str):
        """The student's most recent repo from an earlier term, found among the
        repos their team can reach, when the course renames instead."""
        matches = _previous_term_match(course, submission, repo_name)
        if matches is None:
            return None
        found = [r for r in team.get_repos() if matches(r.name)]
        return max(found, key=lambda r: r.created_at) if found else None

    def _rename(self, repo, new_name: str, description: str):
        GithubException, _ = self._gh_exc()
        old_name = repo.full_name
        try:
            if repo.archived:
                # Archived repos are read-only, so unarchive before renaming.
                repo.edit(archived=False)
            repo.edit(name=new_name, description=description)
        except GithubException as exc:
            logger.exception("GitHub rename failed for %s", old_name)
            raise ProvisionError(
                f"GitHub could not rename your earlier repo {old_name}: {_gh_msg(exc)}"
            )
        return repo

    def _wait_for_content(self, repo) -> None:
        """GitHub generates template repos asynchronously; wait until it's done so a
        GitLab copy or mirror doesn't start from an empty repo."""
        GithubException, _ = self._gh_exc()
        deadline = time.monotonic() + self.TEMPLATE_WAIT
        while time.monotonic() < deadline:
            try:
                if repo.get_branches().totalCount > 0:
                    return
            except GithubException:
                pass
            time.sleep(2)
        logger.warning("Template content for %s not ready after %ss", repo.full_name, self.TEMPLATE_WAIT)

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
    """Mirrors the old versions: one private subgroup per student under the
    course's parent group, with one project per semester inside it."""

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
        repo_name = _repo_name(course, submission)
        if any(p.path == repo_name for p in sub.projects.list(get_all=True)):
            raise ProvisionError(
                f"A GitLab project named '{repo_name}' already exists for {course}. "
                "Contact your instructor if you need a new one."
            )

    def provision(
        self,
        course: Course,
        submission: Submission,
        github: ProvisionResult | None = None,
    ) -> ProvisionResult:
        """Create the student's GitLab project.

        ``github`` is the student's freshly created GitHub repo (both-host
        courses). The project then mirrors it or gets a one-time copy of it;
        otherwise it's seeded from the course's starter git URL, if any.
        """
        gle = self.gitlab.exceptions
        user = self._user(submission.gitlab_username)
        if user is None:
            raise ProvisionError(
                f"GitLab user '{submission.gitlab_username}' was not found."
            )

        parent = self._parent(course)
        sub_path = self.subgroup_path(course, submission)
        repo_name = github.repo_name if github else _repo_name(course, submission)
        description = _description(course, submission)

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
            # Add the student right away, so a retry after a later failure
            # recognises this subgroup as theirs.
            self._set_membership(sub, user.id, course.gitlab_access_expires)
        else:
            member_ids = {m.id for m in sub.members_all.list(get_all=True)}
            if user.id not in member_ids:
                raise ProvisionError(
                    f"GitLab group '{sub_path}' already exists for a different "
                    "account. Contact your instructor."
                )
            # Theirs from an earlier semester or attempt: refresh access and expiry.
            self._set_membership(sub, user.id, course.gitlab_access_expires)

        # 2. Project for this semester. The API refuses new requests when it
        # already exists, so finding it here means an earlier attempt of this
        # request created it and then failed: reuse it and finish the setup.
        projects = sub.projects.list(get_all=True)
        existing = [p for p in projects if p.path == repo_name]
        previous = None
        if existing:
            project = self.gl.projects.get(existing[0].id)
        else:
            previous = self._previous_project(projects, course, submission, repo_name)
            if previous is not None:
                old_path = previous.path
                project = self._rename(previous, repo_name, description)
            else:
                project = self._create_project(sub, repo_name, description)

        # 3. Fill it: mirror/copy of the GitHub repo, or the starter code. A
        # renamed project keeps its content; a mirror is pointed at the
        # (possibly renamed) GitHub repo.
        note = f" Renamed from {old_path}; your earlier work is still there." if previous else ""
        if github and course.gitlab_sync == GitLabSync.MIRROR:
            self._pull_mirror(project, github.clone_url)
            note += " It mirrors your GitHub repo: push to GitHub and GitLab follows."
        elif previous is not None:
            pass
        elif github:
            _seed(github.clone_url, project.http_url_to_repo, "your GitHub repo into GitLab")
        elif course.starter_repo and is_git_url(course.starter_repo):
            _seed(course.starter_repo, project.http_url_to_repo, "the starter code into GitLab")

        return ProvisionResult(
            repo_name=project.path,
            repo_url=project.web_url,
            clone_url=project.http_url_to_repo,
            message=f"Created {project.path_with_namespace}.{note}",
        )

    def _previous_project(self, projects, course: Course, submission: Submission, repo_name: str):
        matches = _previous_term_match(course, submission, repo_name)
        if matches is None:
            return None
        found = [p for p in projects if matches(p.path)]
        if not found:
            return None
        return self.gl.projects.get(max(found, key=lambda p: p.created_at).id)

    def _rename(self, project, new_name: str, description: str):
        gle = self.gitlab.exceptions
        old_path = project.path
        try:
            if getattr(project, "archived", False):
                project.unarchive()  # python-gitlab reports failures as GitlabDeleteError
            project.name = new_name
            project.path = new_name
            project.description = description
            project.save()
        except (gle.GitlabUpdateError, gle.GitlabDeleteError) as exc:
            raise ProvisionError(
                f"GitLab could not rename your earlier project {old_path}: {exc}"
            )
        return project

    def _create_project(self, sub, repo_name: str, description: str):
        try:
            return self.gl.projects.create(
                {
                    "name": repo_name,
                    "path": repo_name,
                    "namespace_id": sub.id,
                    "visibility": "private",
                    "description": description,
                    "issues_enabled": True,
                    "wiki_enabled": True,
                }
            )
        except self.gitlab.exceptions.GitlabCreateError as exc:
            raise ProvisionError(f"GitLab could not create the project: {exc}")

    def _pull_mirror(self, project, source_url: str) -> None:
        """Configure a pull mirror of the GitHub repo (GitLab Premium/Ultimate)."""
        gle = self.gitlab.exceptions
        token = gitops.github_token_for_reading()
        try:
            project.pull_mirror.create(
                {
                    "url": source_url,
                    "auth_method": "password",
                    "auth_user": "x-access-token",
                    "auth_password": token,
                    "enabled": True,
                    "mirror_trigger_builds": True,
                }
            )
            project.pull_mirror.start()
        except (gle.GitlabCreateError, gle.GitlabUpdateError) as exc:
            msg = str(exc)
            if "403" in msg or "Premium" in msg or "license" in msg.lower():
                msg = (
                    "pull mirroring needs GitLab Premium or Ultimate. Ask your "
                    "instructor to switch this course to 'copy once'."
                )
            raise ProvisionError(f"GitLab could not set up the mirror: {msg}")

    def _set_membership(self, group, user_id: int, expires: date | None):
        gle = self.gitlab.exceptions
        level = self.gitlab.const.AccessLevel.MAINTAINER
        data = {"user_id": user_id, "access_level": level}
        if expires:
            data["expires_at"] = expires.isoformat()
        try:
            current = group.members_all.get(user_id)
        except gle.GitlabGetError:
            current = None
        if current is not None and current.access_level >= level:
            # Already has this access or more, e.g. an instructor who owns the
            # parent group or the token's own account. GitLab refuses to set a
            # subgroup role lower than an inherited one, so leave it alone.
            return
        try:
            group.members.create(data)
        except gle.GitlabCreateError:
            # Already a direct member with less access: raise it and refresh the expiry.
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
