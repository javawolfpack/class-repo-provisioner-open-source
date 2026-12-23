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

  String _str(Map<String, dynamic>? map, String key) =>
      (map?[key] as String?) ?? '';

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

  Widget _note(String text) {
    return Padding(
      padding: const EdgeInsets.all(8.0),
      child: Text(text,
          textAlign: TextAlign.center, style: const TextStyle(fontSize: 18.0)),
    );
  }

  @override
  Widget build(BuildContext context) {
    final useGitHub = course['github'] == true;
    final useGitLab = course['gitlab'] == true;
    final label = '${course['program']} ${course['number']}';
    final githubOrg = _str(course, 'githuburl').isNotEmpty
        ? _str(course, 'githuburl')
        : (useGitHub ? _str(course, 'orgurl') : '');
    final gitlabGroup = _str(course, 'gitlaburl').isNotEmpty
        ? _str(course, 'gitlaburl')
        : (!useGitHub ? _str(course, 'orgurl') : '');
    final githubRepo = _str(submission, 'github_repo_url');
    final gitlabRepo = _str(submission, 'gitlab_repo_url');
    final sync = course['gitlabsync'];
    final renamed = _str(submission, 'message').contains('Renamed');

    return Scaffold(
      appBar: AppBar(
        backgroundColor: Theme.of(context).colorScheme.inversePrimary,
        title: const Text('Success!'),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(32.0),
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 640),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Text(
                    'You have successfully generated '
                    '${useGitHub && useGitLab ? 'repos' : 'a repo'} for',
                    textAlign: TextAlign.center,
                    style: const TextStyle(fontSize: 20.0)),
                Text('${course['coursename']}',
                    textAlign: TextAlign.center,
                    style: const TextStyle(fontSize: 24.0)),
                if (renamed)
                  _note('You already had a repo from an earlier term of this '
                      'course, so it was renamed for this term. Your earlier '
                      'work is still in it.'),
                if (useGitHub)
                  _note('Make sure to visit the $label organization on GitHub '
                      'within a week (7 days) to accept your invitation.'),
                if (useGitHub && useGitLab && sync == 'mirror')
                  _note('Your GitLab project mirrors your GitHub repo. Push your '
                      'work to GitHub; GitLab picks it up automatically and runs CI.'),
                if (useGitHub && useGitLab && sync == 'copy')
                  _note('Your GitLab project started as a copy of your GitHub repo. '
                      'The two are not kept in sync.'),
                if (githubRepo.isNotEmpty)
                  _button('Open your repo on GitHub', () => _open(githubRepo)),
                if (gitlabRepo.isNotEmpty)
                  _button('Open your project on GitLab', () => _open(gitlabRepo)),
                if (githubOrg.isNotEmpty)
                  _button('Go to the $label organization on GitHub',
                      () => _open(githubOrg)),
                if (gitlabGroup.isNotEmpty)
                  _button('Go to the $label group on GitLab',
                      () => _open(gitlabGroup)),
                _button('Return to Courses Page', () {
                  Navigator.of(context).popUntil((route) => route.isFirst);
                }),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
