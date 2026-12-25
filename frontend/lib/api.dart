import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import 'config.dart';

/// An error with a message that is safe to show to students.
class ApiException implements Exception {
  ApiException(this.message, {this.statusCode, this.body});

  final String message;
  final int? statusCode;
  final Map<String, dynamic>? body;

  @override
  String toString() => message;
}

class ApiClient {
  ApiClient({http.Client? client}) : _http = client ?? http.Client();

  final http.Client _http;

  static const _jsonHeaders = {
    'Content-Type': 'application/json; charset=UTF-8',
    'Accept': 'application/json',
  };

  Future<dynamic> _send(Future<http.Response> request) async {
    final http.Response response;
    try {
      response = await request.timeout(const Duration(seconds: 30));
    } on TimeoutException {
      throw ApiException('The server took too long to respond. Please try again.');
    } catch (_) {
      throw ApiException('Could not reach the server. Please try again.');
    }
    dynamic decoded;
    try {
      decoded = response.body.isEmpty ? null : jsonDecode(response.body);
    } catch (_) {
      decoded = null;
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return decoded;
    }
    final body = decoded is Map<String, dynamic> ? decoded : null;
    var message = body?['detail']?.toString();
    if (message == null && body != null && body.isNotEmpty) {
      // DRF field validation errors: {"field": ["msg"]}
      final first = body.values.first;
      message = first is List && first.isNotEmpty ? first.first.toString() : '$first';
    }
    throw ApiException(
      message ?? 'Request failed (${response.statusCode}).',
      statusCode: response.statusCode,
      body: body,
    );
  }

  Future<List<dynamic>> getCourses() async {
    final data = await _send(_http.get(apiUri('courses'), headers: _jsonHeaders));
    return data is List ? data : const [];
  }

  Future<void> testToken(int courseId, String token) async {
    try {
      await _send(_http.post(apiUri('test/token'),
          headers: _jsonHeaders,
          body: jsonEncode({'id': courseId, 'coursetoken': token})));
    } on ApiException catch (e) {
      if (e.statusCode == 403 || e.statusCode == 404) {
        throw ApiException(
            'Course Token failure - check that you entered the Course Token given in lecture.');
      }
      rethrow;
    }
  }

  /// [provider] is "github" or "gitlab".
  Future<void> testUsername(String provider, String username) async {
    try {
      await _send(_http.post(apiUri('test/$provider/username'),
          headers: _jsonHeaders,
          body: jsonEncode({'${provider}username': username})));
    } on ApiException catch (e) {
      if (e.statusCode == 404) {
        final host = provider == 'github' ? 'GitHub' : 'GitLab';
        throw ApiException(
            '$host Username failure - check that the username you entered matches your $host username exactly.');
      }
      rethrow;
    }
  }

  /// Which hosts have sign-in enabled, and who is signed in to each:
  /// {"available": {"github": bool, "gitlab": bool}, "github": {"username": ..}|null, ...}
  /// Any failure counts as "no sign-in", and the form falls back to typed
  /// usernames (the server still insists on sign-in where it's enabled).
  Future<Map<String, dynamic>> getAuth() async {
    try {
      final data = await _send(_http.get(apiUri('auth/me'), headers: _jsonHeaders));
      if (data is Map && data['available'] is Map) {
        return Map<String, dynamic>.from(data);
      }
    } catch (_) {}
    return const {'available': <String, dynamic>{}};
  }

  /// The address that starts signing in with [provider] and comes back to [returnPath].
  Uri signInUri(String provider, String returnPath) =>
      apiUri('auth/$provider/login').replace(queryParameters: {'next': returnPath});

  Future<void> signOut(String provider) async {
    await _send(_http.post(apiUri('auth/logout'),
        headers: _jsonHeaders, body: jsonEncode({'provider': provider})));
  }

  Future<Map<String, dynamic>> createSubmission(Map<String, dynamic> body) async {
    final data = await _send(_http.post(apiUri('submissions'),
        headers: _jsonHeaders, body: jsonEncode(body)));
    return Map<String, dynamic>.from(data as Map);
  }

  Future<Map<String, dynamic>> getSubmission(String id) async {
    final data = await _send(_http.get(apiUri('submissions/$id'), headers: _jsonHeaders));
    return Map<String, dynamic>.from(data as Map);
  }

  /// Polls until the background job finishes. Returns the final submission.
  Future<Map<String, dynamic>> waitForSubmission(
    String id, {
    Duration interval = const Duration(seconds: 2),
    Duration timeout = const Duration(minutes: 3),
    void Function(Map<String, dynamic>)? onUpdate,
  }) async {
    final deadline = DateTime.now().add(timeout);
    while (true) {
      final sub = await getSubmission(id);
      onUpdate?.call(sub);
      final status = sub['status'];
      if (status == 'succeeded' || status == 'failed') return sub;
      if (DateTime.now().isAfter(deadline)) {
        throw ApiException(
            'Your request is still being processed. Check back in a few minutes '
            'or contact your instructor.');
      }
      await Future<void>.delayed(interval);
    }
  }
}
