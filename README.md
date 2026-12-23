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

**GitHub course**
1. Creates a team named "First Last" in the course org and invites the student.
2. Creates a private repo, e.g. `CSCI440-F26-Ada-Lovelace`: empty, or generated
   from a template repo.
3. Gives the student's team the course's permission (default *Maintain*) and,
   if the org has a `TA` team, gives it *Write*.

**GitLab course**
1. Creates (or reuses) a private subgroup `CSCI644-Ada-Lovelace` under the course's
   parent group.
2. Creates the semester's project in it, optionally importing a starter repo.
3. Adds the student as Maintainer, with an optional expiry date.

Requests are queued and handled by the worker. The web app shows progress and
links to the new repo when it's done. Each student can have one live request per
course; failed requests can be retried by the student or from the admin.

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
| `GITHUB_API_URL`, `GITHUB_WEB_URL` | Change for GitHub Enterprise Server. |
| `GITLAB_TOKEN`, `GITLAB_URL` | `api`-scoped token with Owner on each parent group; self-hosted GitLab works. |
| `REPO_NAME_PATTERN` | Default `{program}{number}-{semester_code}{yy}-{first}-{last}`. Each course can override it. |
| `APP_TITLE` | Title of the student app (set at build time). |
| `API_BASE_URL` | Leave empty unless the API is on a different origin than the app. |
| `HTTP_PORT` | Host port for NGINX (default 8080). |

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
| GET | `/api/courses` |  | Active courses |
| POST | `/api/test/token` | `id`, `coursetoken` | 200 / 403 |
| POST | `/api/test/github/username` | `githubusername` | 200 / 404 |
| POST | `/api/test/gitlab/username` | `gitlabusername` | 200 / 404 |
| POST | `/api/submissions` | `id`, `firstname`, `lastname`, `githubusername` or `gitlabusername`, `coursetoken` | 202 queued (409 if it already exists) |
| GET | `/api/submissions/<id>` |  | `status`: `queued` / `running` / `succeeded` / `failed`, plus `message`, `repo_url` |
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
    providers.py    GitHub and GitLab logic
    tasks.py        Background task run by the worker
frontend/           Flutter web app + NGINX config
docker-compose.yml  db, web, worker, nginx
```

## License

[MIT](LICENSE)
