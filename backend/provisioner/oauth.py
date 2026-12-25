"""Student sign-in with GitHub and GitLab (OAuth 2 authorization-code flow).

A signed-in student's username comes from the host itself, so they can't
request a repo for someone else's account. Only the identity is kept (username,
numeric account ID, time of sign-in) in the Django session; the access token is
used once to read the profile and then dropped.

GET  /api/auth/<host>/login?next=/   -> redirect to the host's sign-in page
GET  /api/auth/<host>/callback       -> back from the host; redirects to `next`
GET  /api/auth/me                    -> {"available": {...}, "github": {...}|null, "gitlab": {...}|null}
POST /api/auth/logout                {"provider": "github"|"gitlab"} or {} for both
"""

from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.http import Http404, HttpResponseRedirect
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Provider

logger = logging.getLogger(__name__)

SESSION_KEY = "oauth_identities"
TIMEOUT = 10  # seconds per request to the host


class OAuthError(Exception):
    pass


@dataclass(frozen=True)
class Host:
    name: str
    client_id: str
    client_secret: str
    authorize_url: str
    token_url: str
    user_url: str
    scope: str
    extra: dict

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)


def host(name: str) -> Host:
    if name == Provider.GITHUB:
        web = settings.GITHUB_WEB_URL.rstrip("/")
        return Host(
            name=name,
            client_id=settings.GITHUB_OAUTH_CLIENT_ID,
            client_secret=settings.GITHUB_OAUTH_CLIENT_SECRET,
            authorize_url=f"{web}/login/oauth/authorize",
            token_url=f"{web}/login/oauth/access_token",
            user_url=f"{settings.GITHUB_API_URL.rstrip('/')}/user",
            scope="",  # no scope: read-only access to the public profile
            # Let students pick an account instead of silently reusing whoever
            # is signed in to github.com in this browser.
            extra={"prompt": "select_account", "allow_signup": "true"},
        )
    if name == Provider.GITLAB:
        web = settings.GITLAB_URL.rstrip("/")
        return Host(
            name=name,
            client_id=settings.GITLAB_OAUTH_CLIENT_ID,
            client_secret=settings.GITLAB_OAUTH_CLIENT_SECRET,
            authorize_url=f"{web}/oauth/authorize",
            token_url=f"{web}/oauth/token",
            user_url=f"{web}/api/v4/user",
            scope="read_user",
            extra={},
        )
    raise Http404("Unknown provider.")


def is_enabled(name: str) -> bool:
    return host(name).configured


def callback_url(request, name: str) -> str:
    path = f"/api/auth/{name}/callback"
    if settings.PUBLIC_URL:
        return settings.PUBLIC_URL + path
    return request.build_absolute_uri(path)


def _safe_next(value: str | None) -> str:
    """Only allow redirects back into this site."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def identity(request, name: str) -> dict | None:
    """The student's signed-in account for this host, if recent enough."""
    found = request.session.get(SESSION_KEY, {}).get(name)
    if not found:
        return None
    if time.time() - found.get("at", 0) > settings.OAUTH_SIGNIN_MAX_AGE:
        return None
    return found


def clear(request, name: str | None = None) -> None:
    ids = request.session.get(SESSION_KEY, {})
    for key in [name] if name else list(ids):
        ids.pop(key, None)
    request.session[SESSION_KEY] = ids


# --------------------------------------------------------------------------- #
def login(request, provider: str):
    h = host(provider)
    if not h.configured:
        raise Http404("Sign-in is not enabled for this host.")
    state = secrets.token_urlsafe(24)
    request.session[f"oauth_state_{provider}"] = state
    request.session["oauth_next"] = _safe_next(request.GET.get("next"))
    params = {
        "client_id": h.client_id,
        "redirect_uri": callback_url(request, provider),
        "state": state,
        "response_type": "code",
        **h.extra,
    }
    if h.scope:
        params["scope"] = h.scope
    return HttpResponseRedirect(f"{h.authorize_url}?{urlencode(params)}")


def callback(request, provider: str):
    h = host(provider)
    if not h.configured:
        raise Http404("Sign-in is not enabled for this host.")
    expected = request.session.pop(f"oauth_state_{provider}", None)
    next_url = _safe_next(request.session.pop("oauth_next", "/"))

    def back(error: str = ""):
        if not error:
            return HttpResponseRedirect(next_url)
        sep = "&" if "?" in next_url else "?"
        return HttpResponseRedirect(f"{next_url}{sep}{urlencode({'auth_error': error})}")

    state = request.GET.get("state", "")
    if not expected or not secrets.compare_digest(expected, state):
        return back("Sign-in expired or was started in another tab. Please try again.")
    if request.GET.get("error"):
        return back("Sign-in was cancelled.")
    code = request.GET.get("code")
    if not code:
        return back("Sign-in failed. Please try again.")

    try:
        user = fetch_user(h, code, callback_url(request, provider))
    except OAuthError as exc:
        return back(str(exc))

    ids = request.session.get(SESSION_KEY, {})
    ids[provider] = {**user, "at": int(time.time())}
    request.session[SESSION_KEY] = ids
    # A new identity is a privilege change: rotate the session key.
    request.session.cycle_key()
    return back()


def fetch_user(h: Host, code: str, redirect_uri: str) -> dict:
    """Swap the one-time code for a token, read the profile, drop the token."""
    label = Provider(h.name).label
    try:
        resp = requests.post(
            h.token_url,
            data={
                "client_id": h.client_id,
                "client_secret": h.client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            headers={"Accept": "application/json"},
            timeout=TIMEOUT,
        )
        token = resp.json().get("access_token") if resp.ok else None
        if not token:
            logger.warning("%s token exchange failed: %s %s", label, resp.status_code, resp.text[:200])
            raise OAuthError(f"{label} sign-in failed. Please try again.")
        resp = requests.get(
            h.user_url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException:
        logger.exception("%s sign-in request failed", label)
        raise OAuthError(f"Could not reach {label}. Please try again.")
    except ValueError:
        raise OAuthError(f"{label} sign-in failed. Please try again.")
    username = data.get("login") if h.name == Provider.GITHUB else data.get("username")
    if not username or not data.get("id"):
        raise OAuthError(f"{label} sign-in failed. Please try again.")
    return {"username": username, "id": int(data["id"]), "name": data.get("name") or ""}


class MeView(APIView):
    def get(self, request):
        body = {"available": {p: is_enabled(p) for p in Provider.values}}
        for p in Provider.values:
            found = identity(request, p)
            body[p] = {"username": found["username"], "name": found["name"]} if found else None
        return Response(body)


class LogoutView(APIView):
    def post(self, request):
        provider = request.data.get("provider") or None
        if provider is not None and provider not in Provider.values:
            return Response({"detail": "Unknown provider."}, status=400)
        clear(request, provider)
        return Response({"detail": "Signed out."})
