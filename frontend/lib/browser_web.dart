import 'package:web/web.dart' as web;

const _key = 'pendingRepoRequest';

void savePending(String json) => web.window.sessionStorage.setItem(_key, json);

String? takePending() {
  final value = web.window.sessionStorage.getItem(_key);
  web.window.sessionStorage.removeItem(_key);
  return value;
}

/// Leave the app for [url] in this tab (the sign-in page).
void goTo(String url) => web.window.location.assign(url);

Map<String, String> pageQuery() => Uri.base.queryParameters;

/// Drop ?auth_error=… from the address bar so a reload doesn't show it again.
void clearPageQuery() {
  final loc = web.window.location;
  web.window.history.replaceState(null, '', '${loc.pathname}${loc.hash}');
}
