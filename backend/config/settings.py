"""Django settings for Class Repo Provisioner.

All deployment-specific values come from environment variables (see the
top-level ``.env.example``). Nothing secret is stored in this file.
"""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DJANGO_ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    DJANGO_CSRF_TRUSTED_ORIGINS=(list, []),
    CORS_ALLOWED_ORIGINS=(list, []),
)

# Optional .env file for running outside Docker (e.g. `manage.py runserver`).
environ.Env.read_env(BASE_DIR.parent / ".env", overwrite=False)

DEBUG = env("DJANGO_DEBUG")
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="insecure-dev-key-change-me" if DEBUG else environ.Env.NOTSET,
)
def _clean(values):
    """Drop stray spaces/empties from comma-separated env lists ("a, b,")."""
    return [v.strip() for v in values if v.strip()]


ALLOWED_HOSTS = _clean(env("DJANGO_ALLOWED_HOSTS"))
CSRF_TRUSTED_ORIGINS = _clean(env("DJANGO_CSRF_TRUSTED_ORIGINS"))

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "django_tasks_db",
    "provisioner",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": env.db(
        "DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", default="UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Behind the bundled NGINX (or another TLS-terminating proxy).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = env.bool("USE_X_FORWARDED_HOST", default=True)
SESSION_COOKIE_SECURE = env.bool("SECURE_COOKIES", default=not DEBUG)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
# TLS is normally terminated by a proxy in front of the bundled NGINX; turn these
# on once the site is HTTPS-only.
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=False)
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)

# Only needed when the Flutter app is served from a different origin than the
# API (e.g. `flutter run -d chrome` during development).
CORS_ALLOWED_ORIGINS = _clean(env("CORS_ALLOWED_ORIGINS"))
CORS_URLS_REGEX = r"^/api/.*$"

REST_FRAMEWORK = {
    # The public API is anonymous; the admin uses Django sessions.
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "anon": env("API_THROTTLE_RATE", default="120/minute"),
        # Stricter limit on endpoints that check course tokens.
        "token": env("TOKEN_THROTTLE_RATE", default="20/minute"),
    },
}

# Django 6 Tasks framework, executed by `manage.py db_worker`.
TASKS = {
    "default": {
        "BACKEND": env("TASKS_BACKEND", default="django_tasks_db.DatabaseBackend"),
        "QUEUES": ["default"],
    }
}

# --- Provisioner settings ----------------------------------------------------
SITE_NAME = env("SITE_NAME", default="Class Repo Provisioner")

GITHUB_TOKEN = env("GITHUB_TOKEN", default="")
GITHUB_API_URL = env("GITHUB_API_URL", default="https://api.github.com")
GITHUB_WEB_URL = env("GITHUB_WEB_URL", default="https://github.com")
# Optional read-only token used to read student GitHub repos: stored in GitLab
# pull mirrors and used for one-time copies. Falls back to GITHUB_TOKEN.
GITHUB_MIRROR_TOKEN = env("GITHUB_MIRROR_TOKEN", default="")

GITLAB_TOKEN = env("GITLAB_TOKEN", default="")
GITLAB_URL = env("GITLAB_URL", default="https://gitlab.com")

# Student sign-in (OAuth). When a host's client ID and secret are set, students
# sign in with that host instead of typing their username, so they can't enter
# someone else's. Leave empty to keep typed usernames for that host.
# Callback URLs to register: <PUBLIC_URL>/api/auth/github/callback and
# <PUBLIC_URL>/api/auth/gitlab/callback.
GITHUB_OAUTH_CLIENT_ID = env("GITHUB_OAUTH_CLIENT_ID", default="")
GITHUB_OAUTH_CLIENT_SECRET = env("GITHUB_OAUTH_CLIENT_SECRET", default="")
GITLAB_OAUTH_CLIENT_ID = env("GITLAB_OAUTH_CLIENT_ID", default="")
GITLAB_OAUTH_CLIENT_SECRET = env("GITLAB_OAUTH_CLIENT_SECRET", default="")
# Public address of the site, e.g. https://repo.example.edu. Used to build the
# OAuth callback URLs; if empty they're built from the incoming request.
PUBLIC_URL = env("PUBLIC_URL", default="").rstrip("/")
# How long a sign-in counts for a repo request (it's also cleared after a
# successful request), so the next student on a shared lab computer can't reuse it.
OAUTH_SIGNIN_MAX_AGE = env.int("OAUTH_SIGNIN_MAX_AGE", default=30 * 60)

# Default repo name pattern. Placeholders: {program} {number} {semester}
# {semester_code} {year} {yy} {first} {last} {username}
REPO_NAME_PATTERN = env(
    "REPO_NAME_PATTERN", default="{program}{number}-{semester_code}{yy}-{first}-{last}"
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}
