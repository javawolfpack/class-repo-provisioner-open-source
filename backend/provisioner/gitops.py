"""Copy git history from one repo into a new empty repo with the git CLI.

GitHub's Source Imports API was shut off in 2024, so starter code (and the
one-time GitHub -> GitLab copy) is done by the worker itself:
``git clone --bare <source>`` then ``git push --mirror <dest>``.

Tokens are added to the URLs only for the hosts they belong to, and they are
scrubbed from any error message.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from urllib.parse import quote, urlsplit, urlunsplit

from django.conf import settings

logger = logging.getLogger(__name__)

GIT_TIMEOUT = 300  # seconds per git command


class GitError(Exception):
    pass


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def github_token_for_reading() -> str:
    return settings.GITHUB_MIRROR_TOKEN or settings.GITHUB_TOKEN


def with_credentials(url: str, *, write: bool = False) -> str:
    """Return ``url`` with a token for GitHub/GitLab hosts we're configured for."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.username:
        return url  # ssh URLs and URLs that already carry credentials are left as-is
    host = _host(url)
    user = token = None
    if host == _host(settings.GITHUB_WEB_URL):
        user = "x-access-token"
        token = settings.GITHUB_TOKEN if write else github_token_for_reading()
    elif host == _host(settings.GITLAB_URL):
        user, token = "oauth2", settings.GITLAB_TOKEN
    if not token:
        return url
    netloc = f"{user}:{quote(token, safe='')}@{parts.netloc}"
    return urlunsplit(parts._replace(netloc=netloc))


def _scrub(text: str) -> str:
    for secret in (
        settings.GITHUB_TOKEN,
        settings.GITHUB_MIRROR_TOKEN,
        settings.GITLAB_TOKEN,
    ):
        if secret:
            text = text.replace(secret, "***").replace(quote(secret, safe=""), "***")
    return text


def _run(args: list[str], cwd: str | None = None) -> None:
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "HOME": tempfile.gettempdir(),
    }
    try:
        subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
        )
    except FileNotFoundError:
        raise GitError("git is not installed on the server.")
    except subprocess.TimeoutExpired:
        raise GitError("Timed out copying the starter code.")
    except subprocess.CalledProcessError as exc:
        detail = _scrub((exc.stderr or exc.stdout or "").strip())
        logger.error("git %s failed: %s", args[0], detail)
        raise GitError(detail.splitlines()[-1] if detail else "git command failed")


def copy_repo(source_url: str, dest_url: str) -> None:
    """Push all branches and tags of ``source_url`` into the empty ``dest_url``."""
    with tempfile.TemporaryDirectory(prefix="seed-") as tmp:
        bare = os.path.join(tmp, "src.git")
        _run(["clone", "--bare", "--quiet", with_credentials(source_url), bare])
        _run(["push", "--mirror", "--quiet", with_credentials(dest_url, write=True)], cwd=bare)
