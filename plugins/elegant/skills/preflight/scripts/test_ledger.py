#!/usr/bin/env python3
"""Tests for ledger.py. Builds fake repos and fake PR threads in a temp folder; touches no real repo or GitHub.

Usage: python3 test_ledger.py [path/to/ledger.py]
"""
import importlib.util, json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ['PREFLIGHT_PROFILES'] = os.path.join(os.path.dirname(HERE), 'profiles')  # bundled only
LEDGER_PY = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'ledger.py')


def fake_repo(root, folder, states):
    path = os.path.join(root, folder)
    os.makedirs(path)
    subprocess.run(['git', 'init', '-q', path], check=True)
    sdir = os.path.join(path, '.git', 'preflight')
    os.makedirs(sdir)
    for name, data in states.items():
        with open(os.path.join(sdir, name), 'w') as f:
            json.dump(data, f)


def commit(path, name, text):
    """Write one file, commit it, and return the commit."""
    os.makedirs(os.path.dirname(os.path.join(path, name)), exist_ok=True)
    with open(os.path.join(path, name), 'w') as f:
        f.write(text)
    g = ['git', '-C', path, '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false']
    subprocess.run([*g, 'add', name], check=True)
    subprocess.run([*g, 'commit', '-qm', name], check=True)
    return subprocess.run([*g, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()


def thread(fp, path, line, comments, resolved=False, outdated=False, fixed=False, on=None, at='2026-10-24T12:00:00Z'):
    return {'id': f'T-{path}-{line}', 'ours': fp is not None, 'fingerprint': fp, 'path': path, 'line': line,
            'isResolved': resolved, 'isOutdated': outdated, 'fixedMark': fixed,
            'raisedOn': {'commit': on, 'side': 'RIGHT', 'start': line, 'end': line},
            'comments': [{'author': a, 'at': at, 'body': b} for a, b in comments]}


def main():
    T = tempfile.mkdtemp(prefix='ledger-test-')
    os.environ['PREFLIGHT_REPOS'] = os.pathsep.join(os.path.join(T, d) for d in ('web', 'api-server'))
    os.environ['PREFLIGHT_LEDGER'] = os.path.join(T, 'ledger.json')
    fake_repo(T, 'web', {'claude_offer-check.json': {
        'lastReviewed': 'abc', 'reviewedAt': '2026-10-24T10:00:00+00:00', 'skillVersion': '8', 'mode': 'full',
        'findings': [
            {'id': 'F1', 'fingerprint': 'fp-fixed', 'claim': 'voice kept', 'severity': 'Minor', 'finders': ['Contracts', 'Claims'],
             'sites': ['lib/a.ts:40'], 'status': 'open'},
            {'id': 'F2', 'fingerprint': 'fp-declined', 'claim': 'toast only', 'severity': 'Minor', 'finders': ['Standards'],
             'sites': ['lib/b.ts:10'], 'status': 'open'},
            {'id': 'F3', 'claim': 'spec status', 'severity': 'Minor', 'status': 'fixed', 'statusNote': 'Addressed in f7bcc29'},
            {'id': 'F4', 'fingerprint': 'fp-dismissed', 'claim': 'naming', 'severity': 'Trivial', 'status': 'dismissed',
             'statusNote': 'house style'},
            {'id': 'F5', 'fingerprint': 'fp-old-post', 'claim': 'posted before the marker', 'severity': 'Minor', 'status': 'open',
             'sites': ['lib/e.ts:7'], 'threadId': 'T-lib/e.ts-7'},
        ],
        'refuted': [{'claim': 'the error is swallowed', 'sites': ['lib/c.ts:195'], 'finders': ['General'], 'reason': 'logged by the caller'}]}})
    fake_repo(T, 'api-server', {'claude_kit-branch.json': {'lastReviewed': 'def', 'reviewedAt': '2026-10-24T11:00:00+00:00',
                                                               'scope': 'quick', 'findings': []}})

    web = os.path.join(T, 'web')
    old = ''.join(f'const value_number_{i} = load({i});\n' for i in range(1, 221))
    c1 = commit(web, 'lib/c.ts', old + '}\n')  # reviewed; line 200 is in it
    c2 = commit(web, 'lib/c.ts', '\n// a new first line\n' + old + 'const added_after_review = load();\n}\n')  # not reviewed yet
    state = os.path.join(web, '.git', 'preflight', 'claude_offer-check.json')
    with open(state) as f:
        data = json.load(f)
    data['lastReviewed'] = c1
    with open(state, 'w') as f:
        json.dump(data, f)

    spec = importlib.util.spec_from_file_location('ledger', LEDGER_PY)
    L = importlib.util.module_from_spec(spec); spec.loader.exec_module(L)

    led = L.load()
    n = L.sync(led)
    data.update(lastReviewed=c2, reviewedAt='2026-10-24T13:00:00Z')  # a second review, after the other reviewer's comments
    with open(state, 'w') as f:
        json.dump(data, f)
    L.sync(led); L.sync(led)
    app = led['runs'].get('acme-web:claude_offer-check', {})
    kit = led['runs'].get('acme-api:claude_kit-branch', {})
    checks = [
        ('sync reads both repos', n == 2 and app and kit),
        ('branch guessed from the state file name', app.get('branch') == 'claude/offer-check'),
        ('folder api-server is recorded as acme-api', kit.get('repo') == 'acme-api'),
        ("the profile supplies the GitHub repo", app.get('github') == 'acme/web'),
        ('a mode written into scope is kept as mode', kit.get('mode') == 'quick'),
        ('fixed and dismissed are normalized', app['findings'].get('fp-dismissed', {}).get('status') == 'declined'
         and any(f['status'] == 'fixed' for f in app['findings'].values())),
    ]

    threads = {('acme/web', 172): [
        thread('fp-fixed', 'lib/a.ts', 40, [('author', 'finding'), ('author', '✅ Addressed in 1234567')], resolved=True),
        thread('fp-declined', 'lib/b.ts', 10, [('author', 'finding'), ('author', 'design.md allows a toast here')]),
        thread(None, 'lib/c.ts', 200, [('coderabbitai', 'Missing log. Return value hides the error.')], fixed=True, on=c2),
        thread(None, 'lib/c.ts', 223, [('coderabbitai', 'New since the review.')], fixed=True, on=c2),
        thread(None, 'lib/c.ts', 90, [('coderabbitai', 'On a commit nobody has.')], fixed=True, on='0' * 40),
        thread(None, 'lib/a.ts', 45, [('coderabbitai', 'Same voice issue.')], fixed=True),
        thread(None, 'lib/d.ts', 5, [('gemini-code-assist', 'Style nit.'), ('author', 'No: house style.')]),
        thread(None, 'lib/e.ts', 7, [('author', '1. posted before the marker'), ('author', 'Addressed in 89abcde')], fixed=True),
        thread(None, 'lib/f.ts', 3, [('coderabbitai', '**<picture><img src="x"></picture> Minor** · **Data Integrity & Integration** · **Quick win** <details><summary>Supported by static analysis</summary>**Script executed in the sandbox**</details> **Guard the empty list before reading it.** The loop')]),
    ]}
    prs = {'acme-web': {'number': 172, 'state': 'MERGED', 'url': 'u'}, 'acme-api': {'number': 9, 'state': 'OPEN', 'url': 'v'}}
    done = L.settle(led, pr_fn=lambda repo, run: prs.get(repo), threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: [])
    fs = app['findings']
    others = app.get('settled', {}).get('others', [])
    checks += [
        ('settle reads the merged PR only', done == 1 and 'settled' not in kit),
        ('our thread with "Addressed in" is fixed', fs['fp-fixed'].get('outcome') == 'fixed'),
        ('our thread with a reply and no fix is declined', fs['fp-declined'].get('outcome') == 'declined'),
        ('a status set in the state wins over the thread', fs['fp-dismissed'].get('outcome') == 'declined'),
        ('every other-reviewer thread is recorded', len(others) == 6),
        ('an old post without a marker is matched by its thread id', fs['fp-old-post'].get('outcome') == 'fixed'),
        ("a CodeRabbit title is its bold line", any(o['title'] == 'Guard the empty list before reading it.' for o in others)),
        ('a fixed bot thread near our site is not a miss', any(o['path'] == 'lib/a.ts' and o['nearOurs'] for o in others)),
        ('a fixed bot thread away from ours is a miss', any(o['path'] == 'lib/c.ts' and not o['nearOurs'] and o['outcome'] == 'fixed' for o in others)),
        ('a miss beside a refuted candidate is marked', any(o['path'] == 'lib/c.ts' and o['nearRefuted'] for o in others)
         and not any(o['path'] == 'lib/d.ts' and o['nearRefuted'] for o in others)),
    ]

    read = {o['line']: o.get('alreadyRead', 'unset') for o in others if o['path'] == 'lib/c.ts'}
    runs = [{'commit': c1, 'at': '2026-10-24T10:00:00Z'}]
    t = lambda line, **kw: thread(None, 'lib/c.ts', line, [('bot', 'x')], on=c2, **kw)
    left = t(202); left['raisedOn']['side'] = 'LEFT'
    checks += [
        ('sync keeps every commit a review named, once', [p['commit'] for p in app['reviewed']] == [c1, c2]),
        ('code a review had read is marked, though its line moved', read[200] is True),
        ('code added after the review is not, though a later review read it', read[223] is False),
        ('a commit that cannot be had is unknown', read[90] is None),
        ('a line that says little is judged with its neighbours', L.already_read(web, t(224), runs) is False),
        ('a thread on a deleted line is unknown', L.already_read(web, left, runs) is None),
        ('a run with no recorded commit is unknown', L.already_read(web, t(202), []) is None),
        ('a missing reviewed commit means try later', L.already_read(web, t(223), runs + [{'commit': 'f' * 40, 'at': '2026-10-24T10:00:00Z'}]) == 'later'),
        ('a failed lookup of posted reviews means try later', L.already_read(web, t(200), None) == 'later'),
        ('a review dated after the thread cannot say False', L.already_read(web, t(223), [{'commit': c1, 'at': '2026-10-25T00:00:00Z'}]) is None),
        ('a review of uncommitted work cannot say False', L.already_read(web, t(223), [{**runs[0], 'scope': 'working-tree'}]) is None),
        ('a review of uncommitted work can still say True', L.already_read(web, t(200), [{**runs[0], 'scope': 'working-tree'}]) is True),
        ('no local repo is unknown', L.already_read(None, t(202), runs) is None),
    ]
    # A run settled before alreadyRead existed is read once more, keeps its settle date, and survives a failed lookup.
    s = app['settled']
    s['at'] = '2026-10-25T00:00:00+00:00'
    for o in others:
        o.pop('alreadyRead', None)
    again = lambda pr_fn: L.settle(led, pr_fn=pr_fn, threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: [])
    again(lambda repo, run: None)
    kept = app['settled'] is s
    redone = tuple(again(lambda repo, run: prs.get(repo)) for _ in range(4))
    checks += [
        ('a failed lookup keeps the earlier outcome', kept),
        ('an older settled run is read once more, and an unfetchable commit three times in all', redone == (1, 1, 0, 0)),
        ('reading it again keeps its settle date', app['settled']['at'] == '2026-10-25T00:00:00+00:00'
         and any(o.get('alreadyRead') is True for o in app['settled']['others'])),
    ]

    # A gh failure is not "no reviews": nothing is decided, and the next settle tries again.
    for o in app['settled']['others']:
        o.pop('alreadyRead', None); o.pop('readTries', None)
    app['reviewed'] = [{'commit': c1, 'at': '2026-10-25T00:00:00Z'}]  # only a late entry, as old runs have
    L.settle(led, pr_fn=lambda repo, run: prs.get(repo), threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: None)
    gh_down = {o['line']: (o.get('alreadyRead'), o.get('readTries')) for o in app['settled']['others'] if o['path'] == 'lib/c.ts'}
    L.settle(led, pr_fn=lambda repo, run: prs.get(repo), threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: runs)
    gh_up = {o['line']: o.get('alreadyRead') for o in app['settled']['others'] if o['path'] == 'lib/c.ts'}
    # A failed gh call still lets the commits sync recorded say True; it can't say anything else.
    for o in app['settled']['others']:
        o.pop('alreadyRead', None); o.pop('readTries', None)
    late, app['reviewed'] = app['reviewed'], list(runs)
    L.settle(led, pr_fn=lambda repo, run: prs.get(repo), threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: None)
    gh_down_recorded = {o['line']: (o.get('alreadyRead'), o.get('readTries')) for o in app['settled']['others'] if o['path'] == 'lib/c.ts'}
    app['reviewed'] = late
    L.settle(led, pr_fn=lambda repo, run: prs.get(repo), threads_fn=lambda repo, pr: threads.get((repo, pr), []), reviews_fn=lambda repo, pr: runs)
    real_run = L.shared.run
    L.shared.run = lambda args, cwd=None: (False, 'HTTP 502')
    failed = L.posted_reviews('acme/web', 172)
    L.shared.run = lambda args, cwd=None: (True, f'{c1}\t2026-10-24T10:00:00Z\n')
    posted = L.posted_reviews('acme/web', 172)
    L.shared.run = real_run
    # A renamed file is read under its old name; a new copy of an old line is not the old line.
    c3 = commit(web, 'lib/g.ts', open(os.path.join(web, 'lib/c.ts')).read())
    subprocess.run(['git', '-C', web, 'rm', '-q', 'lib/c.ts'], check=True)
    subprocess.run(['git', '-C', web, '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                    'commit', '-qm', 'rename'], check=True)
    c3 = subprocess.run(['git', '-C', web, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    moved = thread(None, 'lib/g.ts', 200, [('bot', 'x')], on=c3)
    copy = old + '}\n// new block\nconst value_number_5 = load(5);\n'
    c4 = commit(web, 'lib/c.ts', copy)
    dup = thread(None, 'lib/c.ts', len(copy.splitlines()), [('bot', 'x')], on=c4)
    fetches = []
    real_git = L.shared.git
    L.shared.git = lambda d, *a: fetches.append(a) or (False, '')
    for _ in range(3):
        L.already_read(web, t(202), [{'commit': 'e' * 40, 'at': '2026-10-24T10:00:00Z'}])
    L.shared.git = real_git
    checks += [
        ('a failed gh call decides nothing, and is tried again', gh_down[200] == (None, 1) and gh_up[200] is True),
        ('a failed gh call keeps what the recorded commits show', gh_down_recorded[200] == (True, None)
         and gh_down_recorded[223] == (None, 1)),
        ('posted_reviews says None when gh fails, not []', failed is None and posted == [{'commit': c1, 'at': '2026-10-24T10:00:00Z'}]),
        ('a file renamed since the review is read under its old name', L.already_read(web, moved, runs) is True),
        ('a new copy of a line the file had is not taken for it', L.already_read(web, dup, runs) is False),
        ('a commit that cannot be had is fetched once', len(fetches) == 1),
    ]

    L.save(led)
    led2 = L.load()
    L.sync(led2)  # a later sync must keep what settle learned
    checks.append(('sync keeps settled outcomes', led2['runs']['acme-web:claude_offer-check']['findings']['fp-fixed'].get('outcome') == 'fixed'))
    r = L.report(led2)
    checks += [
        ('report counts outcomes', r['outcomes'].get('fixed') == 3 and r['outcomes'].get('declined') == 2),
        ('report lists exactly one miss', len(r['misses']) == 1 and 'lib/c.ts:200' in r['misses'][0]),
        ('report counts the rest apart', (r['notReadYet'], r['readUnknown']) == (1, 1)),
        ('report scores finders', r['byFinder'].get('Standards', {}).get('declined') == 1 and r['byFinder'].get('Claims', {}).get('fixed') == 1),
        ('report groups by skill version', r['byVersion'].get('8', {}).get('misses') == 1),
        ('report counts settled PRs since the last note', r['settledSinceLastNote'] == 1),
        ('report marks the miss a check refuted', r['missesRefuted'] == 1 and 'a check refuted' in r['misses'][0]),
        ('old version labels map to the skill VERSION', [L.version_of(v) for v in ('1.0.3', 'oldname 1.1.1', 'oldname-1.1.1', '11', None)]
         == ['9', '11', '11', '11', None]),
        ('finder labels map to the finders they name', [L.finder_names(n) for n in ('Claims+Standards', 'Performance and quality',
         'Security and performance', 'Perf', 'General A', 'Hunks 1', 'General-MCP', 'Contracts (app review)', 'Contracts/Design',
         'scanner', 'push review 0e4a30ce', 'self review', None)]
         == [['Claims', 'Standards'], ['Performance'], ['Security', 'Performance'], ['Performance'], ['General'], ['Hunks'], ['General'],
             ['Contracts'], ['Contracts', 'Design'], ['scanner'], ['other'], ['other'], [None]]),
        ('report counts misses by the reviewer that raised them', r['missesBy'] == {'coderabbitai': 1}),
        ('a rate counts findings with no outcome beside it', L.rate({'fixed': 3, 'declined': 1, 'open': 2}) == '3/4 fixed, 2 no outcome'
         and L.rate({'open': 2}) == 'no outcomes yet, 2 no outcome'),
    ]
    # A thread the author declined and then resolved is declined, for ours and for another reviewer's.
    from threads import declined
    says = lambda *replies: declined(['the finding', *replies])
    checks += [
        ('a reply that turns the finding down is a decline', all(map(says, (
            'Not changed. The caller checks it.', 'Declined: exotic.', '[✈️ Preflight] Declined. The rule allows it.',
            '**Leaving this as is.** One caller.', 'The link is broken, but not fixed in this PR.', "I could not reproduce it, so I'm leaving the code as it is.")))),
        ('a fix is not, also when the rest is declined or the decline came first', not any((says('Fixed in abc1234; not changed in b.ts.'),
            says('Fixed. The handoff now waits.', 'Not changed in code for the other path.'), says('Not changed.', 'Changed after all in abc1234.'),
            says('Good catch, done.'), says(), says('Partly fixed: a.ts now waits. Leaving the rest as is.'), says('Good catch, fixed a.ts; b.ts not changed here.'),
            says('Not changed.', 'Done in abc1234.'), says('Not changed.', 'Good point, changed in abc1234.'), says('Not changed.', "You're right, fixed now.")))),
        ('naming a commit in a decline does not make it a fix', all(map(says, ('Not changed in abc1234, the caller checks it.', 'Not fixed in abc1234.',
            "Skipped: this file wasn't changed in abc1234.", 'By design: this was changed in 3f2a9b1 to support retries.', 'Not changed. The copy is changed in feedback form only.')))),
        ("a bot's long answer cannot turn a decline into a fix", says('Not changed. It is read once.', '<!-- x --> Analysis. ' + 'x ' * 300 + 'fixed in abc1234')),
        ('declined and resolved is declined', L.thread_outcome({'declinedMark': True, 'isResolved': True, 'isOutdated': True, 'comments': [1, 2]}) == 'declined'),
    ]

    # A PR settled by the older reading is read once more; one with nothing it could have got wrong is not.
    reread = {'runs': {}}
    for pr, outcome in ((1, 'fixed'), (2, 'no-reply')):
        reread['runs'][f'r:{pr}'] = {'repo': 'r', 'github': 'o/r', 'pr': pr, 'repoRoot': T, 'stateFile': f's{pr}', 'findings': {}, 'settled': {
            'prState': 'MERGED', 'at': 'then', 'others': [{'by': 'bot', 'path': 'a.ts', 'line': 3, 'title': 'x', 'outcome': outcome, 'nearOurs': True}]}}
    turned = [{**thread(None, 'a.ts', 3, [('bot', 'x'), ('author', 'Declined.')], resolved=True), 'declinedMark': True}]
    pass_ = lambda: L.settle(reread, pr_fn=lambda repo, run: {'number': run['pr'], 'state': 'MERGED'}, threads_fn=lambda repo, pr: turned, reviews_fn=lambda repo, pr: [])
    twice = (pass_(), pass_())
    checks.append(('a PR settled before declines were read is read once more, and only if it called something fixed',
                   twice == (1, 0) and reread['runs']['r:1']['settled']['others'][0]['outcome'] == 'declined'))

    # A repo that moved has each review in the ledger under two names, read from one state file.
    two = {'runs': {'new:b': {'stateFile': 's', 'reviewedAt': '2', 'findings': {}}, 'old:b': {'stateFile': 's', 'reviewedAt': '2', 'findings': {}, 'settled': {'prState': 'MERGED'}},
                    'x': {'findings': {}}, 'y': {'findings': {}}}}
    checks.append(('a review recorded under two repo names counts once, as settled; runs with no state file all count',
                   [r.get('settled') is not None for r in L.once(two['runs'].values())] == [True, False, False]))

    later = {**two['runs']['new:b'], 'reviewedAt': '3'}
    checks.append(('a later review is not hidden by the settled copy', L.once([later, two['runs']['old:b']]) == [later]))

    # One PR whose threads can't be read does not lose the others.
    def flaky(repo, pr):
        if pr == 1:
            raise SystemExit('gh api failed: HTTP 502')
        return []
    some = {'runs': {f'r:{n}': {'repo': 'r', 'github': 'o/r', 'pr': n, 'stateFile': f'f{n}', 'findings': {}} for n in (1, 2)}}
    got = L.settle(some, pr_fn=lambda repo, run: {'number': run['pr'], 'state': 'MERGED'}, threads_fn=flaky, reviews_fn=lambda repo, pr: [])
    checks.append(('a failed read skips that PR and leaves it for next time', got == 1 and 'settled' not in some['runs']['r:1'] and 'settled' in some['runs']['r:2']))

    reads = []
    both = {'runs': {k: {'repo': k, 'github': 'o/r', 'pr': 5, 'stateFile': 's', 'reviewedAt': at, 'findings': {}} for k, at in (('old', '1'), ('new', '2'))}, 'notes': []}
    L.settle(both, pr_fn=lambda repo, run: reads.append(repo) or {'number': 5, 'state': 'MERGED'}, threads_fn=lambda repo, pr: [], reviews_fn=lambda repo, pr: [])
    checks.append(('settle reads such a PR once, and the report counts one review', reads == ['new'] and L.report(both)['reviews'] == 1))

    # --help and an unknown flag write nothing and settle nothing.
    before = open(os.environ['PREFLIGHT_LEDGER']).read()
    asked = [subprocess.run([sys.executable, LEDGER_PY, *a], capture_output=True, text=True)
             for a in (('settle', '--help'), ('sync', '-h'), ('report', '--help'), ('note', '--help'), ('--help',), ('settle', '--dry-run'), ('note', '--dry-run', 'text'))]
    checks.append(('--help prints the usage and does nothing else; so does a flag it does not know',
                   [a.returncode for a in asked] == [0] * 5 + [2, 2] and all(a.stdout.strip().startswith('The review ledger') for a in asked)
                   and open(os.environ['PREFLIGHT_LEDGER']).read() == before))
    out = subprocess.run([sys.executable, LEDGER_PY, 'report'], capture_output=True, text=True)
    checks.append(('report prints', out.returncode == 0 and 'Misses' in out.stdout and '1 PRs settled' in out.stdout))
    subprocess.run([sys.executable, LEDGER_PY, 'note', 'v9: test'], capture_output=True, text=True)
    checks.append(('a note resets the count', L.report(L.load())['settledSinceLastNote'] == 0))

    # Two commands at once: each keeps what the other saved.
    mine = L.load()
    base = json.loads(json.dumps(mine))
    subprocess.run([sys.executable, LEDGER_PY, 'note', 'from another session'], capture_output=True, text=True)
    theirs = L.load(); theirs['runs']['acme-api:claude_kit-branch']['pr'] = 9; L.save(theirs)
    mine['runs']['acme-web:claude_offer-check']['pr'] = 173
    mine['notes'].append({'at': L.now(), 'text': 'from this session'})
    L.save(mine, base)
    both = L.load()
    checks.append(('a save keeps the notes and runs another command saved meanwhile',
                   [n['text'] for n in both['notes']][-2:] == ['from another session', 'from this session']
                   and both['runs']['acme-api:claude_kit-branch'].get('pr') == 9 and both['runs']['acme-web:claude_offer-check']['pr'] == 173))

    # Both change the same run: sync's new review and settle's outcomes are both kept, whichever saves last.
    def overlap(sync_last):
        key, copy = 'acme-web:overlap', lambda x: json.loads(json.dumps(x))
        start = {'version': 1, 'notes': [], 'runs': {key: {'repo': 'acme-web', 'lastReviewed': 'aaa', 'reviewed': [{'commit': 'aaa', 'at': '1'}],
                 'findings': {'f1': {'status': 'open'}, 'f2': {'status': 'open'}}}}}
        L.save(copy(start))
        s, t = copy(start), copy(start)  # as sync and as settle loaded it
        run = s['runs'][key]
        run['lastReviewed'] = 'bbb'; run['reviewed'].append({'commit': 'bbb', 'at': '2'})
        run['findings']['f1']['status'] = 'declined'; run['findings']['f3'] = {'status': 'open'}
        run = t['runs'][key]
        run['settled'] = {'prState': 'MERGED', 'others': []}
        for f in run['findings'].values():
            f.update(thread='fixed', outcome='fixed')
        for led in ((t, s) if sync_last else (s, t)):
            L.save(led, start)
        return L.load()['runs'][key]
    held = L.load()
    results = [overlap(True), overlap(False)]
    L.save(held)
    checks += [
        ('overlapping sync and settle of one run keep the new review and the outcomes', all(
            r['lastReviewed'] == 'bbb' and [p['commit'] for p in r['reviewed']] == ['aaa', 'bbb'] and r.get('settled', {}).get('prState') == 'MERGED'
            and sorted(r['findings']) == ['f1', 'f2', 'f3'] and r['findings']['f2'].get('outcome') == 'fixed' for r in results)),
        ("a merged finding's outcome follows its new status", all(
            r['findings']['f1'].get('status') == 'declined' and r['findings']['f1'].get('outcome') == 'declined' for r in results)),
    ]

    # Two saves that both read the file before either replaces it. A pauses between its read and its replace until
    # B has saved (or 3s pass: with the lock, B cannot save until A is done). Without the lock, A then writes over B's note.
    racer = os.path.join(T, 'racer.py')
    with open(racer, 'w') as f:
        f.write('''import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location('ledger', sys.argv[1]); L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
who, sig = sys.argv[2], sys.argv[3]
def wait(name, secs):
    end = time.time() + secs
    while not os.path.exists(os.path.join(sig, name)) and time.time() < end:
        time.sleep(0.02)
if who == 'B':
    wait('a-read', 10)
led = L.load(); base = {**led, 'notes': list(led['notes'])}
led['notes'].append({'at': L.now(), 'text': 'race ' + who})
if who == 'A':
    real = L.load
    def paused():
        disk = real()
        open(os.path.join(sig, 'a-read'), 'w').close()
        wait('b-done', 3)
        return disk
    L.load = paused
L.save(led, base)
if who == 'B':
    open(os.path.join(sig, 'b-done'), 'w').close()
''')
    sig = os.path.join(T, 'race-signals')
    os.makedirs(sig)
    procs = [subprocess.Popen([sys.executable, '-I', racer, LEDGER_PY, who, sig], env=os.environ) for who in 'AB']
    for p in procs:
        p.wait(timeout=30)
    raced = [n['text'] for n in L.load()['notes'] if n['text'].startswith('race ')]
    checks.append(('two saves that read before either replaces both keep their note', sorted(raced) == ['race A', 'race B']))

    # A status changed after settle replaces the outcome; an open one keeps its thread's.
    data['findings'][0]['status'] = 'dismissed'
    with open(state, 'w') as f:
        json.dump(data, f)
    L.sync(led2)
    fs2 = led2['runs']['acme-web:claude_offer-check']['findings']
    checks.append(('a status changed since settle replaces the old outcome', fs2['fp-fixed'].get('outcome') == 'declined'
                   and fs2['fp-old-post'].get('outcome') == 'fixed'))

    # Another repository with the same name and the same branch file keeps its own record.
    other = os.path.join(T, 'elsewhere')
    os.makedirs(other)
    fake_repo(other, 'web', {'claude_offer-check.json': {'lastReviewed': 'fff', 'reviewedAt': '2026-10-24T10:00:00+00:00',
        'findings': [{'id': 'F1', 'fingerprint': 'fp-elsewhere', 'claim': 'not ours', 'status': 'open'}]}})
    subprocess.run(['git', '-C', os.path.join(other, 'web'), 'remote', 'add', 'origin', 'https://github.com/someone/web.git'], check=True)
    os.environ['PREFLIGHT_REPOS'] = os.pathsep.join([web, os.path.join(other, 'web')])
    L.sync(led2); L.sync(led2)
    mixed = led2['runs']['acme-web:claude_offer-check']
    apart = led2['runs'].get('acme-web:claude_offer-check@someone/web', {})
    checks.append(('a different repo with the same name and branch is never merged into this one',
                   mixed.get('github') == 'acme/web' and 'fp-elsewhere' not in mixed['findings']
                   and apart.get('github') == 'someone/web' and list(apart.get('findings', {})) == ['fp-elsewhere']))

    # The repo was renamed and so was its local folder: one review, under the profile's name for it.
    os.makedirs(os.path.join(T, 'renamed', 'p'))
    with open(os.path.join(T, 'renamed', 'p', 'profile.json'), 'w') as f:
        json.dump({'name': 'p', 'repos': {'api': {'github': 'neworg/platform', 'formerly': ['acme/api']}}}, f)
    kept = os.environ['PREFLIGHT_PROFILES']
    os.environ['PREFLIGHT_PROFILES'] = os.path.join(T, 'renamed')
    fake_repo(os.path.join(T, 'renamed'), 'platform', {'b.json': {'lastReviewed': 'a1', 'findings': []}})
    platform = os.path.join(T, 'renamed', 'platform')
    subprocess.run(['git', '-C', platform, 'remote', 'add', 'origin', 'https://github.com/neworg/platform.git'], check=True)
    os.environ['PREFLIGHT_REPOS'] = platform
    was = {'runs': {'api:b': {'repo': 'api', 'github': 'acme/api', 'stateFile': '/gone/api/.git/preflight/b.json', 'findings': {}}}}
    L.sync(was)
    other_repo = {'runs': {'api:b': {'repo': 'api', 'github': 'someone/api', 'stateFile': '/gone/api/.git/preflight/b.json', 'findings': {}}}}
    L.sync(other_repo)
    # Two profiles that call their repo `api`, one of them by a name the other's had before.
    os.makedirs(os.path.join(T, 'renamed', 'q'))
    with open(os.path.join(T, 'renamed', 'q', 'profile.json'), 'w') as f:
        json.dump({'name': 'q', 'repos': {'api': {'github': 'acme/api'}}}, f)
    clash = {'runs': {'api:b': {'repo': 'api', 'github': 'acme/api', 'stateFile': '/gone/api/.git/preflight/b.json', 'findings': {}}}}
    L.sync(clash)
    checks.append(('a new repo with the old name keeps its own run', len(clash['runs']) == 2))
    os.environ['PREFLIGHT_PROFILES'] = kept
    checks.append(('a rename of the repo and its folder leaves one run; another repo of that name keeps its own',
                   list(was['runs']) == ['api:b'] and was['runs']['api:b']['github'] == 'neworg/platform' and len(other_repo['runs']) == 2))

    failed = 0
    for name, ok in checks:
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    shutil.rmtree(T, ignore_errors=True)
    print(f'\n{len(checks) - failed} passed, {failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
