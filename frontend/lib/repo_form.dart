// Flow:
//   test/token -> test/github/username and/or test/gitlab/username
//   -> POST submissions (202, queued)
//   -> poll GET submissions/<id> until "succeeded" or "failed".
// The repo is created by a background worker on the server.
import 'package:flutter/material.dart';

import 'api.dart';
import 'success.dart';

class RepoForm extends StatefulWidget {
  const RepoForm({super.key, required this.course, required this.api});

  final Map<String, dynamic> course;
  final ApiClient api;

  @override
  State<RepoForm> createState() => _MyRepoFormState();
}

class _MyRepoFormState extends State<RepoForm> {
  // Ref: https://docs.flutter.dev/cookbook/forms/validation
  final _formKey = GlobalKey<FormState>();

  final _fnamecontroller = TextEditingController();
  final _lnamecontroller = TextEditingController();
  final _githubcontroller = TextEditingController();
  final _gitlabcontroller = TextEditingController();
  final _tokencontroller = TextEditingController();

  bool _busy = false;
  String? _progress;
  String? _error;

  bool get _useGitHub => widget.course['github'] == true;
  bool get _useGitLab => widget.course['gitlab'] == true;
  String get _hosts => [
        if (_useGitHub) 'GitHub',
        if (_useGitLab) 'GitLab',
      ].join(' and ');

  @override
  void dispose() {
    _fnamecontroller.dispose();
    _lnamecontroller.dispose();
    _githubcontroller.dispose();
    _gitlabcontroller.dispose();
    _tokencontroller.dispose();
    super.dispose();
  }

  String? _textValidator(String? value) {
    if (value == null || value.trim().isEmpty) {
      return 'This field cannot be empty';
    }
    return null;
  }

  void _setProgress(String message) {
    if (mounted) setState(() => _progress = message);
  }

  Future<Map<String, dynamic>> _createRepo() async {
    final api = widget.api;
    final courseId = widget.course['id'] as int;
    final token = _tokencontroller.text.trim();
    final githubUsername = _githubcontroller.text.trim();
    final gitlabUsername = _gitlabcontroller.text.trim();

    _setProgress('Checking course token…');
    await api.testToken(courseId, token);

    if (_useGitHub) {
      _setProgress('Checking GitHub username…');
      await api.testUsername('github', githubUsername);
    }
    if (_useGitLab) {
      _setProgress('Checking GitLab username…');
      await api.testUsername('gitlab', gitlabUsername);
    }

    _setProgress('Submitting request…');
    Map<String, dynamic> submission;
    try {
      submission = await api.createSubmission({
        'id': courseId,
        'firstname': _fnamecontroller.text.trim(),
        'lastname': _lnamecontroller.text.trim(),
        if (_useGitHub) 'githubusername': githubUsername,
        if (_useGitLab) 'gitlabusername': gitlabUsername,
        'coursetoken': token,
      });
    } on ApiException catch (e) {
      // A request for this student is already in progress: keep waiting on it.
      final existing = e.body;
      if (e.statusCode == 409 &&
          existing != null &&
          (existing['status'] == 'queued' || existing['status'] == 'running')) {
        submission = existing;
      } else if (e.statusCode == 409 && existing?['status'] == 'succeeded') {
        throw ApiException(
            'A repo has already been generated for you for ${widget.course['coursename']}'
            '${existing?['repo_url'] != null && existing!['repo_url'] != '' ? ': ${existing['repo_url']}' : '.'}'
            ' Contact your instructor if you need a new one.');
      } else {
        rethrow;
      }
    }

    _setProgress('Creating your repo… this can take a minute or two.');
    final result = await api.waitForSubmission(
      submission['id'] as String,
      onUpdate: (s) {
        if (s['status'] == 'running') {
          _setProgress('Creating your repo on $_hosts…');
        }
      },
    );
    if (result['status'] != 'succeeded') {
      throw ApiException((result['message'] as String?)?.isNotEmpty == true
          ? result['message'] as String
          : 'Your repo could not be created. Contact your instructor.');
    }
    return result;
  }

  Future<void> _submitForm() async {
    if (_busy || !_formKey.currentState!.validate()) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final result = await _createRepo();
      if (!mounted) return;
      _fnamecontroller.clear();
      _lnamecontroller.clear();
      _githubcontroller.clear();
      _gitlabcontroller.clear();
      _tokencontroller.clear();
      await Navigator.push(
        context,
        MaterialPageRoute(
          builder: (context) =>
              SuccessPage(course: widget.course, submission: result),
        ),
      );
    } catch (e) {
      if (mounted) setState(() => _error = e.toString());
    } finally {
      if (mounted) {
        setState(() {
          _busy = false;
          _progress = null;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        backgroundColor: Theme.of(context).colorScheme.inversePrimary,
        title: const Text('Repo Generation Form'),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(32.0),
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 640),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Text(
                  'Generate a ${widget.course['program']} ${widget.course['number']} Repo',
                  style: const TextStyle(
                    fontSize: 20.0,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                Text('${widget.course['coursename']} · '
                    '${widget.course['semester']} ${widget.course['year']}'),
                Form(
                  key: _formKey,
                  child: AutofillGroup(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        TextFormField(
                          controller: _fnamecontroller,
                          enabled: !_busy,
                          autofillHints: const [AutofillHints.givenName],
                          decoration: const InputDecoration(
                            icon: Icon(Icons.face),
                            labelText: 'First Name *',
                          ),
                          validator: _textValidator,
                        ),
                        TextFormField(
                          controller: _lnamecontroller,
                          enabled: !_busy,
                          autofillHints: const [AutofillHints.familyName],
                          decoration: const InputDecoration(
                            icon: Icon(Icons.person_rounded),
                            labelText: 'Last Name *',
                          ),
                          validator: _textValidator,
                        ),
                        if (_useGitHub)
                          TextFormField(
                            controller: _githubcontroller,
                            enabled: !_busy,
                            autofillHints: const [AutofillHints.username],
                            decoration: const InputDecoration(
                              icon: Icon(Icons.code),
                              labelText: 'GitHub Username *',
                            ),
                            validator: _textValidator,
                          ),
                        if (_useGitLab)
                          TextFormField(
                            controller: _gitlabcontroller,
                            enabled: !_busy,
                            decoration: const InputDecoration(
                              icon: Icon(Icons.code),
                              labelText: 'GitLab Username *',
                            ),
                            validator: _textValidator,
                          ),
                        TextFormField(
                          controller: _tokencontroller,
                          enabled: !_busy,
                          decoration: const InputDecoration(
                            icon: Icon(Icons.token_rounded),
                            labelText: 'Course Token (Given in Lecture) *',
                          ),
                          validator: _textValidator,
                          onFieldSubmitted: (_) => _submitForm(),
                        ),
                        Center(
                          child: Padding(
                            padding: const EdgeInsets.all(16.0),
                            child: ElevatedButton(
                              onPressed: _busy ? null : _submitForm,
                              style: ElevatedButton.styleFrom(
                                shadowColor:
                                    const Color.fromRGBO(200, 200, 200, 0.8),
                              ),
                              child: const Text(
                                'Generate Repo',
                                style: TextStyle(fontSize: 16.0),
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
                if (_busy) ...[
                  const CircularProgressIndicator(),
                  const SizedBox(height: 12),
                  Text(_progress ?? 'Working…', textAlign: TextAlign.center),
                ],
                if (_error != null)
                  Text(
                    _error!,
                    textAlign: TextAlign.center,
                    style: const TextStyle(color: Colors.redAccent),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
