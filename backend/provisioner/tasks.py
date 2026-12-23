"""Background tasks, run by ``manage.py db_worker`` (Django 6 Tasks framework)."""

import logging

from django.db import transaction
from django.tasks import task

from .models import Provider, Submission
from .providers import ProvisionError, ProvisionResult, get_provider

logger = logging.getLogger(__name__)


@task()
def provision_submission(submission_id: str) -> str:
    """Create the student's repo(s): GitHub first, then GitLab.

    Each host's result is saved as soon as it's done, so a retry after a
    partial failure (e.g. GitHub worked, GitLab didn't) only redoes the rest.
    """
    with transaction.atomic():
        submission = (
            Submission.objects.select_for_update()
            .select_related("course")
            .get(pk=submission_id)
        )
        if submission.status != Submission.Status.QUEUED:
            # Already handled (e.g. a duplicate enqueue): do nothing.
            return submission.status
        submission.status = Submission.Status.RUNNING
        submission.save(update_fields=["status", "updated"])

    course = submission.course
    messages = []
    try:
        github = None
        if course.use_github:
            if submission.github_repo_url:
                github = _existing_github(submission)
            else:
                github = get_provider(Provider.GITHUB).provision(course, submission)
                submission.github_repo_url = github.repo_url
                submission.repo_name = github.repo_name
                _save(submission, "github_repo_url", "repo_name")
                messages.append(github.message)

        if course.use_gitlab and not submission.gitlab_repo_url:
            gitlab = get_provider(Provider.GITLAB).provision(
                course, submission, github=github
            )
            submission.gitlab_repo_url = gitlab.repo_url
            submission.repo_name = submission.repo_name or gitlab.repo_name
            _save(submission, "gitlab_repo_url", "repo_name")
            messages.append(gitlab.message)
    except ProvisionError as exc:
        _finish(submission, Submission.Status.FAILED, _with_progress(submission, str(exc)))
        return Submission.Status.FAILED
    except Exception:
        logger.exception("Unexpected error provisioning submission %s", submission.pk)
        _finish(
            submission,
            Submission.Status.FAILED,
            _with_progress(
                submission,
                "Something went wrong creating your repo. Please try again later "
                "or contact your instructor.",
            ),
        )
        raise

    _finish(submission, Submission.Status.SUCCEEDED, " ".join(messages) or "Done.")
    return Submission.Status.SUCCEEDED


def _existing_github(submission: Submission) -> ProvisionResult:
    """Rebuild the GitHub result from a previous (partly failed) attempt."""
    url = submission.github_repo_url.rstrip("/")
    return ProvisionResult(
        repo_name=submission.repo_name or url.rsplit("/", 1)[-1],
        repo_url=url,
        clone_url=f"{url}.git",
    )


def _with_progress(submission: Submission, message: str) -> str:
    if submission.github_repo_url and submission.course.use_gitlab:
        return (
            f"Your GitHub repo was created ({submission.github_repo_url}), but the "
            f"GitLab project was not: {message}"
        )
    return message


def _save(submission: Submission, *fields: str) -> None:
    submission.save(update_fields=[*fields, "updated"])


def _finish(submission: Submission, status: str, message: str) -> None:
    submission.status = status
    submission.message = message
    _save(submission, "status", "message")


def enqueue(submission: Submission) -> None:
    """Queue provisioning once the current transaction commits."""

    def _go():
        result = provision_submission.enqueue(str(submission.pk))
        Submission.objects.filter(pk=submission.pk).update(task_id=str(result.id))

    transaction.on_commit(_go)
