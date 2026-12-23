# syntax=docker/dockerfile:1
# Stage 1: build the Flutter web app. The output is static files, so building
# on amd64 is fine whatever platform NGINX runs on (the image is amd64-only).
ARG FLUTTER_VERSION=3.50.4
FROM --platform=linux/amd64 gmeligio/flutter-web:${FLUTTER_VERSION} AS build

# Empty API_BASE_URL = call the API on the same origin (bundled NGINX).
ARG API_BASE_URL=""
ARG APP_TITLE="Class Repo Provisioner"

WORKDIR /home/flutter/app
COPY --chown=flutter:flutter pubspec.yaml pubspec.lock ./
RUN flutter pub get
# Copy only the app sources so NGINX config edits don't trigger a Flutter rebuild.
COPY --chown=flutter:flutter analysis_options.yaml ./
COPY --chown=flutter:flutter lib ./lib
COPY --chown=flutter:flutter web ./web
RUN sed -i "s|<title>.*</title>|<title>${APP_TITLE}</title>|" web/index.html \
 && flutter build web --release \
      --dart-define=API_BASE_URL="${API_BASE_URL}" \
      --dart-define=APP_TITLE="${APP_TITLE}"

# Stage 2: serve the static files and proxy /api, /admin and /static to Django.
FROM nginx:1.29-alpine
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /home/flutter/app/build/web /usr/share/nginx/html
ENV BACKEND_UPSTREAM=web:8000
EXPOSE 80
