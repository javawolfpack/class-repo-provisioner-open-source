import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

class SuccessPage extends StatelessWidget {
  const SuccessPage({super.key, required this.course, this.submission});

  final Map<String, dynamic> course;
  final Map<String, dynamic>? submission;

  Future<void> _open(String url) async {
    final uri = Uri.tryParse(url);
    if (uri == null || !await launchUrl(uri)) {
      throw Exception('Could not launch $url');
    }
  }

  Widget _button(String label, VoidCallback onPressed) {
    return Padding(
      padding: const EdgeInsets.all(8.0),
      child: ElevatedButton(
        onPressed: onPressed,
        style: ElevatedButton.styleFrom(
          shadowColor: const Color.fromRGBO(200, 200, 200, 0.8),
        ),
        child: Text(label, style: const TextStyle(fontSize: 16.0)),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final isGitHub = course['github'] == true;
    final host = isGitHub ? 'GitHub' : 'GitLab';
    final orgUrl = (course['orgurl'] as String?) ?? '';
    final repoUrl = (submission?['repo_url'] as String?) ?? '';
    final label = '${course['program']} ${course['number']}';

    return Scaffold(
      appBar: AppBar(
        backgroundColor: Theme.of(context).colorScheme.inversePrimary,
        title: const Text('Success!'),
      ),
      body: Padding(
        padding: const EdgeInsets.all(32.0),
        child: Center(
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              const Text('You have successfully generated a repo for',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 20.0)),
              Text('${course['coursename']}',
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 24.0)),
              if (isGitHub)
                Padding(
                  padding: const EdgeInsets.all(8.0),
                  child: Text(
                    'Make sure to visit the $label organization on GitHub within a '
                    'week (7 days) to accept your invitation.',
                    textAlign: TextAlign.center,
                    style: const TextStyle(fontSize: 18.0),
                  ),
                ),
              if (repoUrl.isNotEmpty)
                _button('Open your repo on $host', () => _open(repoUrl)),
              if (orgUrl.isNotEmpty)
                _button(
                  'Go to the $label ${isGitHub ? 'organization' : 'group'} on $host',
                  () => _open(orgUrl),
                ),
              _button('Return to Courses Page', () {
                Navigator.of(context).popUntil((route) => route.isFirst);
              }),
            ],
          ),
        ),
      ),
    );
  }
}
