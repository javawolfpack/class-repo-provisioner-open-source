# Class Repo Provisioner

Self-service GitHub/GitLab repo provisioning for courses. Students pick their
course, enter their name, username and the **course token** given in lecture,
and get a private repo in your class organization (GitHub) or group (GitLab).
Instructors manage courses and tokens in the Django admin.

- **Backend:** Django 6 + Django REST Framework, PostgreSQL, Django 6's
  built-in [Tasks framework](https://docs.djangoproject.com/en/stable/topics/tasks/)
  with the [`django-tasks-db`](https://github.com/RealOrangeOne/django-tasks-db)
  worker (no Celery or Redis).
- **Frontend:** Flutter web app, built to static files and served by NGINX.
- **Deployment:** one `docker compose up`.

```
            ┌──────────────── nginx (:8080) ────────────────┐
browser ──▶ │  /            Flutter web app (static files)   │
            │  /api /admin /static  ──▶  web (Django, gunicorn)
            └────────────────────────────────────────────────┘
                                   web ──▶ db (Postgres) ◀── worker (db_worker)
                                                              │
                                                  GitHub / GitLab APIs
```

## What it does for each student

A course can create **GitHub repos, GitLab repos, or both**.

**GitHub**
1. Creates a team named "First Last" in the course org and invites the student.
2. Creates a private repo, e.g. `CSCI440-F26-Ada-Lovelace`, with optional starter code.
3. Gives the student's team the course's permission (default *Maintain*) and,
   if the org has a `TA` team, gives it *Write*.

**GitLab**
1. Creates (or reuses) a private subgroup `CSCI644-Ada-Lovelace` under the course's
   parent group.
2. Creates the semester's project in it, with optional starter code.
3. Adds the student as Maintainer, with an optional expiry date.

**GitHub + GitLab**: the student works in GitHub, and their GitLab project (same
name) is filled from their GitHub repo. The course's *GitLab sync* setting picks
how:
- **Mirror** (default): a GitLab pull mirror of the GitHub repo that stays in
  sync and runs GitLab CI on each update. Needs GitLab Premium/Ultimate (GitLab
  for Education qualifies).
- **Copy once**: a one-time copy, for any GitLab tier.

**Starter code** can be the name of a GitHub template repo (GitHub courses) or any
git URL. With a URL, the worker clones it and pushes it into each new repo (GitHub's
old source-import API no longer exists). Private starters on your GitHub or GitLab
host are read with the configured tokens.

**Returning students** (retaking a course, or continuing a sequence in the same org
or group) are handled per course with the **Returning students** setting:

- **Create a new repo** (default): they get a fresh repo for this term, with starter
  code if the course has any. Their existing team or subgroup is reused.
- **Rename their previous repo**: their most recent repo for this course from an
  earlier term is renamed to this term's name and unarchived, so their earlier work
  carries over and no starter code is added. On GitLab, the matching project is
  renamed too and its mirror is pointed at the renamed GitHub repo. If no earlier
  repo is found, a new one is created as usual.

Requests are queued and handled by the worker. The web app shows progress and
links to the new repo(s) when they're done. Each GitHub/GitLab account can have
one live request per course. If a request fails partway (say, GitHub worked and
GitLab didn't), **Retry** in the admin only redoes the missing part.

## Quick start

```bash
cp .env.example .env      # then edit: secret key, passwords, tokens, hosts
docker compose up -d --build
```

- Student app: <http://localhost:8080/>
- Admin: <http://localhost:8080/admin/>. Sign in with `DJANGO_SUPERUSER_*` from `.env`.

In the admin, add a **Course**: program, number, name, term, provider, and the
GitHub org (or GitLab parent group). A random course token is filled in for you.
Only *active* courses appear in the student app.

Useful admin actions:
- **Copy to next term**: clone courses for the next semester (created inactive, with new tokens).
- **Regenerate course tokens**.
- **Retry selected failed submissions**.

## Configuration

Everything is set in `.env`. See [`.env.example`](.env.example) for every option.

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required. Long random string. |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | Your hostname(s), e.g. `repos.example.edu` / `https://repos.example.edu`. |
| `GITHUB_TOKEN` | Token from an owner of each course org. Fine-grained: org *Administration* + *Members* read/write and repo *Administration* read/write; or classic `repo` + `admin:org`. |
| `GITHUB_MIRROR_TOKEN` | Optional read-only token (repo *Contents: read*) used to read student GitHub repos for GitLab mirrors/copies. It gets stored in each GitLab mirror, so prefer this over the admin token. Defaults to `GITHUB_TOKEN`. |
| `GITHUB_API_URL`, `GITHUB_WEB_URL` | Change for GitHub Enterprise Server. |
| `GITLAB_TOKEN`, `GITLAB_URL` | `api`-scoped token with Owner on each parent group; self-hosted GitLab works. |
| `REPO_NAME_PATTERN` | Default `{program}{number}-{semester_code}{yy}-{first}-{last}`. Each course can override it. |
| `APP_TITLE` | Title of the student app (set at build time). |
| `API_BASE_URL` | Leave empty unless the API is on a different origin than the app. |
| `HTTP_PORT` | Host port for NGINX (default 8080). |
| `PUBLIC_URL` | Public address, e.g. `https://repos.example.edu`. Used for sign-in callback URLs. |
| `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `GITLAB_OAUTH_CLIENT_ID`, `GITLAB_OAUTH_CLIENT_SECRET` | Optional student sign-in; see below. |

### Student sign-in (recommended)

By default students type their GitHub/GitLab username, and nothing stops them
typing someone else's. With sign-in turned on for a host, they click **Sign in
with GitHub** (or GitLab) instead, and the username comes from their own account.
The server ignores typed usernames for that host, keeps only the username and
numeric account ID (the access token is used once to read the profile and then
dropped), and forgets the sign-in after a successful request or after
`OAUTH_SIGNIN_MAX_AGE` seconds, so the next student on a lab computer starts fresh.

1. **GitHub:** Settings → Developer settings → OAuth Apps → New OAuth App (on
   your account or an org). Homepage: your `PUBLIC_URL`. Callback URL:
   `<PUBLIC_URL>/api/auth/github/callback`. No scopes are requested. Copy the
   client ID and a new client secret into `GITHUB_OAUTH_CLIENT_ID` /
   `GITHUB_OAUTH_CLIENT_SECRET`.
2. **GitLab:** User (or group) Settings → Applications → Add new application.
   Callback URL: `<PUBLIC_URL>/api/auth/gitlab/callback`, Confidential on, scope
   `read_user` only. Copy the ID and secret into `GITLAB_OAUTH_CLIENT_ID` /
   `GITLAB_OAUTH_CLIENT_SECRET`.
3. Set `PUBLIC_URL` and restart: `docker compose up -d web worker`.

Each host is independent: one with no keys keeps the typed username field. The
admin's submission list shows whether each request was signed in. Sign-in needs
the app and API on the same origin (the bundled NGINX setup).

### HTTPS

The bundled NGINX serves plain HTTP. Put it behind your campus load balancer or a
TLS proxy (Caddy, Traefik, nginx-proxy + Let's Encrypt) that sets
`X-Forwarded-Proto`. Then set `SECURE_COOKIES=true`, and optionally
`SECURE_SSL_REDIRECT=true` and `SECURE_HSTS_SECONDS`.

## Troubleshooting

- **`password authentication failed for user "provisioner"`**: Postgres only
  reads `POSTGRES_PASSWORD` when it first creates its data volume. If you change
  the password later, either change it inside the database too
  (`docker compose exec db psql -U provisioner -c "ALTER USER provisioner PASSWORD '...'"`)
  or, on a fresh install with no data worth keeping, delete the volume with
  `docker compose down -v`.
- **`Bind for 0.0.0.0:8080 failed: port is already allocated`**: another service
  is using the port. Set `HTTP_PORT` in `.env` to a free port.

## API

The JSON API used by the Flutter app. It's anonymous and rate-limited; token
checks have a stricter limit.

| Method | Path | Body | Result |
| --- | --- | --- | --- |
| GET | `/api/courses` |  | Active courses (`github`, `gitlab`, `githuburl`, `gitlaburl`, `gitlabsync`) |
| POST | `/api/test/token` | `id`, `coursetoken` | 200 / 403 |
| POST | `/api/test/github/username` | `githubusername` | 200 / 404 |
| POST | `/api/test/gitlab/username` | `gitlabusername` | 200 / 404 |
| GET | `/api/auth/me` |  | `available` (which hosts have sign-in) and the signed-in `github` / `gitlab` account |
| GET | `/api/auth/<host>/login?next=/` |  | Redirects to GitHub/GitLab sign-in, then back to `next` |
| POST | `/api/auth/logout` | `provider` (optional) | Forgets one or both sign-ins |
| POST | `/api/submissions` | `id`, `firstname`, `lastname`, `githubusername` and/or `gitlabusername` (per course, unless that host uses sign-in), `coursetoken` | 202 queued (401 if sign-in is needed, 409 if it already exists) |
| GET | `/api/submissions/<id>` |  | `status`: `queued` / `running` / `succeeded` / `failed`, plus `message`, `github_repo_url`, `gitlab_repo_url` |
| GET | `/api/health` |  | `{"status": "ok"}` |

## Development

Backend (SQLite, tasks run inline):

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DJANGO_DEBUG=1 TASKS_BACKEND=django.tasks.backends.immediate.ImmediateBackend
python manage.py migrate && python manage.py createsuperuser
python manage.py runserver        # http://127.0.0.1:8000/admin/
python manage.py test
```

Frontend (Flutter 3.50+):

```bash
cd frontend
flutter pub get
flutter run -d chrome --dart-define=API_BASE_URL=http://127.0.0.1:8000
flutter test
```

When running the app this way, also set
`CORS_ALLOWED_ORIGINS=http://localhost:<flutter port>` for the backend.

## Project layout

```
backend/            Django project (config/) and app (provisioner/)
  provisioner/
    models.py       Course, Submission
    admin.py        Admin screens and actions
    api.py          JSON API for the Flutter app
    oauth.py        Student sign-in with GitHub/GitLab
    providers.py    GitHub and GitLab logic
    gitops.py       git clone/push for starter code and GitHub -> GitLab copies
    tasks.py        Background task run by the worker
frontend/           Flutter web app + NGINX config
docker-compose.yml  db, web, worker, nginx
```

## License

[MIT](LICENSE)
