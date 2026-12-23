import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:class_repo_provisioner/api.dart';
import 'package:class_repo_provisioner/main.dart';

void main() {
  testWidgets('lists courses from the API', (WidgetTester tester) async {
    final client = MockClient((request) async {
      expect(request.url.path, '/api/courses');
      return http.Response(
        jsonEncode([
          {
            'id': 1,
            'coursename': 'Operating Systems',
            'program': 'CSCI',
            'number': 440,
            'semester': 'Fall',
            'year': 2026,
            'github': true,
            'gitlab': false,
            'orgurl': 'https://github.com/Example-CSCI440',
          }
        ]),
        200,
        headers: {'content-type': 'application/json'},
      );
    });

    await tester.pumpWidget(MyApp(api: ApiClient(client: client)));
    await tester.pumpAndSettle();

    expect(find.text('CSCI 440 Operating Systems'), findsOneWidget);
    expect(find.text('Fall 2026 · GitHub'), findsOneWidget);
  });

  testWidgets('shows a message when no courses are open', (tester) async {
    final client = MockClient((_) async => http.Response('[]', 200));
    await tester.pumpWidget(MyApp(api: ApiClient(client: client)));
    await tester.pumpAndSettle();
    expect(find.textContaining('No courses'), findsOneWidget);
  });

  testWidgets('shows both hosts for a GitHub + GitLab course', (tester) async {
    final client = MockClient((_) async => http.Response(
          jsonEncode([
            {
              'id': 2,
              'coursename': 'Mobile Apps',
              'program': 'CSCI',
              'number': 467,
              'semester': 'Spring',
              'year': 2027,
              'github': true,
              'gitlab': true,
              'orgurl': 'https://github.com/Example-CSCI467',
              'githuburl': 'https://github.com/Example-CSCI467',
              'gitlaburl': 'https://gitlab.com/Example/CSCI467',
              'gitlabsync': 'mirror',
            }
          ]),
          200,
        ));
    await tester.pumpWidget(MyApp(api: ApiClient(client: client)));
    await tester.pumpAndSettle();
    expect(find.text('Spring 2027 · GitHub + GitLab'), findsOneWidget);

    await tester.tap(find.text('CSCI 467 Mobile Apps'));
    await tester.pumpAndSettle();
    expect(find.text('GitHub Username *'), findsOneWidget);
    expect(find.text('GitLab Username *'), findsOneWidget);
  });

  test('API errors surface the server detail message', () async {
    final client = MockClient((_) async =>
        http.Response(jsonEncode({'detail': 'Invalid course token.'}), 403));
    final api = ApiClient(client: client);
    expect(
      () => api.createSubmission({'id': 1}),
      throwsA(isA<ApiException>()
          .having((e) => e.message, 'message', 'Invalid course token.')
          .having((e) => e.statusCode, 'statusCode', 403)),
    );
  });
}
