// Build-time configuration, passed with --dart-define (see frontend/Dockerfile).

/// Base URL of the Django API, e.g. https://repos.example.edu.
/// Leave empty to use the same origin that served this app (the default when
/// the bundled NGINX serves both the app and the API).
const String apiBaseUrl = String.fromEnvironment('API_BASE_URL');

/// Title shown in the app bar and browser tab.
const String appTitle = String.fromEnvironment(
  'APP_TITLE',
  defaultValue: 'Class Repo Provisioner',
);

Uri apiUri(String path) {
  var base = apiBaseUrl;
  if (base.isEmpty) {
    final page = Uri.base;
    base = (page.scheme == 'http' || page.scheme == 'https') ? page.origin : '';
  }
  while (base.endsWith('/')) {
    base = base.substring(0, base.length - 1);
  }
  return Uri.parse('$base/api/$path');
}
