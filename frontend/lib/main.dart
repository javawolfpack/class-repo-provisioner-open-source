import 'dart:convert';

import 'package:flutter/material.dart';

import 'api.dart';
import 'browser.dart' as browser;
import 'config.dart';
import 'repo_form.dart';

void main() {
  runApp(MyApp(api: ApiClient()));
}

class MyApp extends StatelessWidget {
  const MyApp({super.key, required this.api});

  final ApiClient api;

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: appTitle,
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(
          seedColor: Colors.deepPurple,
          brightness: Brightness.dark,
        ),
        useMaterial3: true,
      ),
      home: MyHomePage(title: appTitle, api: api),
    );
  }
}

class MyHomePage extends StatefulWidget {
  const MyHomePage({super.key, required this.title, required this.api});

  final String title;
  final ApiClient api;

  @override
  State<MyHomePage> createState() => _MyHomePageState();
}

class _MyHomePageState extends State<MyHomePage> {
  late Future<List<dynamic>> courses;

  @override
  void initState() {
    super.initState();
    courses = widget.api.getCourses();
    _resumeAfterSignIn();
  }

  /// Back from signing in with GitHub/GitLab: reopen the form the student was
  /// filling in, with what they had typed.
  void _resumeAfterSignIn() {
    final saved = browser.takePending();
    if (saved == null) return;
    final authError = browser.pageQuery()['auth_error'];
    browser.clearPageQuery();
    Map<String, dynamic> pending;
    try {
      pending = Map<String, dynamic>.from(jsonDecode(saved) as Map);
    } catch (_) {
      return;
    }
    courses.then((list) {
      final match = list
          .map((c) => Map<String, dynamic>.from(c as Map))
          .where((c) => c['id'] == pending['course']);
      if (match.isEmpty || !mounted) return;
      Navigator.push(
        context,
        MaterialPageRoute(
          builder: (context) => RepoForm(
            course: match.first,
            api: widget.api,
            initial: pending,
            authError: authError,
          ),
        ),
      );
    }, onError: (_) {});
  }

  void _reload() {
    setState(() {
      courses = widget.api.getCourses();
    });
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        backgroundColor: Theme.of(context).colorScheme.inversePrimary,
        title: Text(widget.title),
      ),
      body: FutureBuilder<List<dynamic>>(
        future: courses,
        builder: (context, snapshot) {
          if (snapshot.connectionState != ConnectionState.done) {
            return const Center(child: CircularProgressIndicator());
          }
          if (snapshot.hasError) {
            return Center(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text('Error: ${snapshot.error}'),
                  const SizedBox(height: 12),
                  ElevatedButton(onPressed: _reload, child: const Text('Retry')),
                ],
              ),
            );
          }
          final data = snapshot.data ?? const [];
          if (data.isEmpty) {
            return const Center(
              child: Text('No courses are accepting repo requests right now.',
                  style: TextStyle(fontSize: 18)),
            );
          }
          return ListView.builder(
            padding: const EdgeInsets.all(20.0),
            itemCount: data.length,
            itemBuilder: (BuildContext context, int index) {
              final course = Map<String, dynamic>.from(data[index] as Map);
              return Card(
                shadowColor: Colors.white70,
                child: ListTile(
                  title: Text(
                    '${course['program']} ${course['number']} ${course['coursename']}',
                    style: const TextStyle(
                      fontSize: 20.0,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  subtitle: Text(
                    '${course['semester']} ${course['year']} · '
                    '${[
                      if (course['github'] == true) 'GitHub',
                      if (course['gitlab'] == true) 'GitLab',
                    ].join(' + ')}',
                    style: const TextStyle(fontSize: 16),
                  ),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: () {
                    Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (context) =>
                            RepoForm(course: course, api: widget.api),
                      ),
                    );
                  },
                ),
              );
            },
          );
        },
      ),
    );
  }
}
