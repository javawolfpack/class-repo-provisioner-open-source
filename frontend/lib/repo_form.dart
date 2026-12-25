// Flow:
//   sign in with GitHub/GitLab where the server offers it (otherwise the
//   student types their username, checked with test/<host>/username)
//   test/token
//   -> POST submissions (202, queued)
//   -> poll GET submissions/<id> until "succeeded" or "failed".
// The repo is created by a background worker on the server.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:font_awesome_flutter/font_awesome_flutter.dart';

import 'api.dart';
import 'browser.dart' as browser;
import 'success.dart';

class RepoForm extends StatefulWidget {
  const RepoForm({
    super.key,
    required this.course,
    required this.api,
    this.initial = const {},
    this.authError,
  });

  final Map<String, dynamic> course;
  final ApiClient api;

  /// Form values saved before leaving to sign in, restored on return.
  final Map<String, dynamic> initial;

  /// Error from a failed sign-in, shown when the form reopens.
  final String? authError;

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
  Map<String, dynamic> _auth = const {'available': <String, dynamic>{}};
  bool _authLoaded = false;

  @override
  void initState() {
    super.initState();
    _fnamecontroller.text = '${widget.initial['first'] ?? ''}';
    _lnamecontroller.text = '${widget.initial['last'] ?? ''}';
    _tokencontroller.text = '${widget.initial['token'] ?? ''}';
    _error = widget.authError;
    _loadAuth();
  }

  Future<void> _loadAuth() async {
    final auth = await widget.api.getAuth();
    if (mounted) {
      setState(() {
        _auth = auth;
        _authLoaded = true;
      });
    }
  }

  static const _labels = {'github': 'GitHub', 'gitlab': 'GitLab'};

  /// Whether the server wants students to sign in with [host] instead of typing.
  bool _usesSignIn(String host) => (_auth['available'] as Map?)?[host] == true;

  /// The signed-in username for [host], or null.
  String? _signedInAs(String host) {
    final who = _auth[host];
    return who is Map ? who['username'] as String? : null;
  }

  void _signIn(String host) {
    browser.savePending(jsonEncode({
      'course': widget.course['id'],
      'first': _fnamecontroller.text,
      'last': _lnamecontroller.text,
      'token': _tokencontroller.text,
    }));
    browser.goTo(widget.api.signInUri(host, Uri.base.path).toString());
  }

  Future<void> _signOut(String host) async {
    try {
      await widget.api.signOut(host);
    } catch (_) {}
    await _loadAuth();
  }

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

    for (final host in [if (_useGitHub) 'github', if (_useGitLab) 'gitlab']) {
      if (_usesSignIn(host) && _signedInAs(host) == null) {
        throw ApiException('Sign in with ${_labels[host]} first.');
      }
    }

    _setProgress('Checking course token…');
    await api.testToken(courseId, token);

    if (_useGitHub && !_usesSignIn('github')) {
      _setProgress('Checking GitHub username…');
      await api.testUsername('github', githubUsername);
    }
    if (_useGitLab && !_usesSignIn('gitlab')) {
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
        if (_useGitHub && !_usesSignIn('github')) 'githubusername': githubUsername,
        if (_useGitLab && !_usesSignIn('gitlab')) 'gitlabusername': gitlabUsername,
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
        // 401: the sign-in expired; show the sign-in button again.
        if (e.statusCode == 401) await _loadAuth();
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

  // Brand marks for the sign-in buttons (logo, logo color).
  static const _brands = {
    'github': (FontAwesomeIcons.github, Color(0xFF181717)),
    'gitlab': (FontAwesomeIcons.gitlab, Color(0xFFFC6D26)),
  };

  // Compact, side by side, lined up with the text fields (which have an icon
  // on the left).
  Widget _signInSection() {
    final hosts = [
      if (_useGitHub && _usesSignIn('github')) 'github',
      if (_useGitLab && _usesSignIn('gitlab')) 'gitlab',
    ];
    final wrongAccountHint = hosts
        .where((h) => _signedInAs(h) != null)
        .map((h) => _labels[h]!)
        .toList();
    return Padding(
      padding: const EdgeInsets.only(top: 20.0, left: 40.0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Sign in to confirm your account *',
              style: Theme.of(context).textTheme.bodyMedium),
          const SizedBox(height: 8.0),
          Wrap(
            spacing: 12.0,
            runSpacing: 8.0,
            children: [for (final h in hosts) _signInButton(h)],
          ),
          if (wrongAccountHint.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 6.0),
              child: Text(
                'Wrong account? Click it to sign out. If ${wrongAccountHint.join(' or ')} '
                'signs you straight back in as the wrong one, sign out there first.',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ),
        ],
      ),
    );
  }

  Widget _signInButton(String host) {
    final label = _labels[host]!;
    final (logo, logoColor) = _brands[host]!;
    final who = _signedInAs(host);
    return SizedBox(
      height: 40.0,
      child: ElevatedButton(
        onPressed: _busy ? null : () => who == null ? _signIn(host) : _signOut(host),
        style: ElevatedButton.styleFrom(
          backgroundColor: Colors.white,
          foregroundColor: Colors.black87,
          disabledBackgroundColor: Colors.white70,
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6.0)),
          padding: const EdgeInsets.symmetric(horizontal: 14.0),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            FaIcon(logo, color: logoColor, size: 20.0),
            const SizedBox(width: 10.0),
            Text(
              who == null ? 'Sign in with $label' : '$label: @$who',
              style: const TextStyle(fontSize: 14.0, fontWeight: FontWeight.w600),
            ),
            if (who != null) ...[
              const SizedBox(width: 8.0),
              const Icon(Icons.check_circle, color: Colors.green, size: 18.0),
            ],
          ],
        ),
      ),
    );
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
                        if (_useGitHub && _authLoaded && !_usesSignIn('github'))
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
                        if (_useGitLab && _authLoaded && !_usesSignIn('gitlab'))
                          TextFormField(
                            controller: _gitlabcontroller,
                            enabled: !_busy,
                            decoration: const InputDecoration(
                              icon: Icon(Icons.code),
                              labelText: 'GitLab Username *',
                            ),
                            validator: _textValidator,
                          ),
                        if ((_useGitHub && _usesSignIn('github')) ||
                            (_useGitLab && _usesSignIn('gitlab')))
                          _signInSection(),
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
