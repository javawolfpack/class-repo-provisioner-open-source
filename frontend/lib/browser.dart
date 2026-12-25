// Browser helpers for the sign-in round trip. Signing in leaves the app for
// GitHub/GitLab and comes back, so the form is saved in sessionStorage first.
// Tests run outside a browser and get the no-op stub.
export 'browser_stub.dart' if (dart.library.js_interop) 'browser_web.dart';
