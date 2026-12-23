"""Background tasks, run by ``manage.py db_worker`` (Django 6 Tasks framework)."""

import logging

from django.db import transaction
from django.tasks import task

from .models import Submission
from .providers import ProvisionError, get_provider

logger = logging.getLogger(__name__)


@task()
def provision_submission(submission_id: str) -> str:
    """Create the team/subgroup and repo for one student submission."""
    with transaction.atomic():
        submission = (
            Submission.objects.select_for_update()
            .select_related("course")
            .get(pk=submission_id)
        )
        if submission.status not in (Submission.Status.QUEUED,):
            # Already handled (e.g. a duplicate enqueue): do nothing.
            return submission.status
        submission.status = Submission.Status.RUNNING
        submission.save(update_fields=["status", "updated"])

    course = submission.course
    try:
        result = get_provider(course.provider).provision(course, submission)
    except ProvisionError as exc:
        _finish(submission, Submission.Status.FAILED, str(exc))
        return Submission.Status.FAILED
    except Exception:
        logger.exception("Unexpected error provisioning submission %s", submission.pk)
        _finish(
            submission,
            Submission.Status.FAILED,
            "Something went wrong creating your repo. Please try again later "
            "or contact your instructor.",
        )
        raise

    submission.repo_name = result.repo_name
    submission.repo_url = result.repo_url
    _finish(submission, Submission.Status.SUCCEEDED, result.message)
    return Submission.Status.SUCCEEDED


def _finish(submission: Submission, status: str, message: str) -> None:
    submission.status = status
    submission.message = message
    submission.save(
        update_fields=["status", "message", "repo_name", "repo_url", "updated"]
    )


def enqueue(submission: Submission) -> None:
    """Queue provisioning once the current transaction commits."""

    def _go():
        result = provision_submission.enqueue(str(submission.pk))
        Submission.objects.filter(pk=submission.pk).update(task_id=str(result.id))

    transaction.on_commit(_go)
