String? _saved;

void savePending(String json) => _saved = json;

String? takePending() {
  final value = _saved;
  _saved = null;
  return value;
}

void goTo(String url) {}

/// Query parameters of the page URL (e.g. auth_error after a failed sign-in).
Map<String, String> pageQuery() => const {};

void clearPageQuery() {}
