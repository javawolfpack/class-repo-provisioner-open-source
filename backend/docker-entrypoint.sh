#!/bin/sh
set -e

# Only the web container runs migrations and creates the first admin user.
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    python manage.py migrate --noinput
    if [ -n "$DJANGO_SUPERUSER_USERNAME" ] && [ -n "$DJANGO_SUPERUSER_PASSWORD" ]; then
        python manage.py createsuperuser --noinput \
            --username "$DJANGO_SUPERUSER_USERNAME" \
            --email "${DJANGO_SUPERUSER_EMAIL:-admin@example.com}" 2>/dev/null \
            && echo "Created admin user '$DJANGO_SUPERUSER_USERNAME'." \
            || echo "Admin user '$DJANGO_SUPERUSER_USERNAME' already exists."
    fi
fi

exec "$@"
