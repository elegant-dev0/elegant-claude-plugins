#!/usr/bin/env python3
"""Tests for post_review.py's payload: what lands on GitHub. No network: build_review takes the diff and threads as data.

Usage: python3 test_post_review.py [path/to/post_review.py]
"""
import importlib.util, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'post_review.py')


def main():
    sys.path.insert(0, os.path.dirname(PATH))
    spec = importlib.util.spec_from_file_location('post_review', PATH)
    P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)
    hunks = {'lib/a.ts': [set(range(10, 31))]}
    data = {'summary': 'One sentence on the change.\n\nGates: not run.', 'findings': [
        {'fingerprint': 'app:lib/a.ts:f:inside', 'path': 'lib/a.ts', 'line': 20, 'startLine': 18, 'body': '**1. Inside the diff**'},
        {'fingerprint': 'app:lib/b.ts:g:outside', 'path': 'lib/b.ts', 'line': 5, 'body': '**2. Outside the diff**'},
        {'fingerprint': 'app:lib/a.ts:f:open', 'path': 'lib/a.ts', 'line': 12, 'body': '**3. Already open**'},
    ]}
    payload, outside, skipped = P.build_review(data, hunks, {'app:lib/a.ts:f:open'}, 'abc123')
    body, comments = payload['body'], payload['comments']
    first_line = body.split('\n', 1)[0]
    checks = [
        ('never approves or blocks', payload['event'] == 'COMMENT' and payload['commit_id'] == 'abc123'),
        ('the review starts with the tag and counts what is posted', first_line == '[✈️ Preflight] 2 findings, each checked against the code'),
        ('the footer names Code Preflight and how to decline', 'Code Preflight, from the elegant plugin' in body and 'decline one with evidence' in body),
        ('a finding in the diff is an inline thread, with its range', len(comments) == 1 and comments[0]['line'] == 20 and comments[0]['start_line'] == 18),
        ('each thread starts with the tag', comments[0]['body'].startswith('[✈️ Preflight] **1. Inside the diff**')),
        ('the hidden marker is the new one', '<!-- preflight:fp=app:lib/a.ts:f:inside -->' in comments[0]['body']),
        ('a finding outside the diff goes in the body, with its marker', len(outside) == 1 and 'Outside the diff (1)' in body
         and '<!-- preflight:fp=app:lib/b.ts:g:outside -->' in body),
        ('a finding with an open thread is skipped', skipped == ['app:lib/a.ts:f:open'] and 'Already open' not in body),
    ]
    named = P.build_review({'summary': '## Preflight: claude/x (full, a..b)\n\nText.', 'findings': []}, {}, set(), 'h')[0]['body']
    checks.append(("the report's heading becomes a plain second line", named.startswith('[✈️ Preflight] 0 findings')
                   and named.split('\n')[2] == 'claude/x (full, a..b)'))
    checks.append(('one finding reads singular', P.build_review({'summary': 'x', 'findings': data['findings'][:1]}, hunks, set(), 'h')[0]
                   ['body'].startswith('[✈️ Preflight] 1 finding,')))

    import io, contextlib, threads as T
    checks.append(('a reply is tagged once', T.tagged('✅ Addressed in abc1234') == '[✈️ Preflight] ✅ Addressed in abc1234'
                   and T.tagged('[✈️ Preflight] Fine.') == '[✈️ Preflight] Fine.'))
    checks.append(('a tagged fix reply still counts as fixed', bool(T.FIXED.search(T.tagged('✅ Addressed in abc1234')))))
    checks.append(('an older marker name still counts as ours', T.MARK.search('x <!-- oldname:fp=a:b:c -->').group(1) == 'a:b:c'
                   and T.MARK.search('<!-- preflight:fp=d:e -->').group(1) == 'd:e'))
    # A real fingerprint is <repo>:<path>:<anchor>:<slug>, so it holds slashes, and the anchor may hold spaces or parentheses.
    fps = [f['fingerprint'] for f in data['findings']] + ['kit:packages/kit/src/run.ts:useRun():stale key']
    checks.append(('every fingerprint reads back whole from its marker',
                   all(getattr(T.MARK.search(f'text\n\n{T.MARKER.format(fp)}\n'), 'group', lambda _: None)(1) == fp for fp in fps)))
    posted = comments[0]['body']  # exactly what build_review sends to GitHub
    page = {'data': {'viewer': {'login': 'me'}, 'repository': {'pullRequest': {'reviewThreads': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [
        {'id': 'T9', 'isResolved': False, 'isOutdated': False, 'path': 'lib/a.ts', 'line': 20, 'originalLine': 20,
         'comments': {'nodes': [{'databaseId': 9, 'author': {'login': 'me'}, 'createdAt': 't', 'body': posted}]}},
        {'id': 'T10', 'isResolved': False, 'isOutdated': False, 'path': 'lib/a.ts', 'line': 20, 'originalLine': 20,
         'comments': {'nodes': [{'databaseId': 10, 'author': {'login': 'someone'}, 'createdAt': 't', 'body': posted}]}}]}}}}}
    real_gh = T.gh
    T.gh = lambda args, input_text=None: json.dumps(page)
    seen = T.list_threads('o/n', 1)
    T.gh = real_gh
    checks.append(('a posted thread is ours on the next run, with its fingerprint, so it is not posted again',
                   seen[0]['ours'] and seen[0]['fingerprint'] == 'app:lib/a.ts:f:inside'
                   and P.build_review({'summary': 'x', 'findings': data['findings'][:1]}, hunks,
                                      {t['fingerprint'] for t in seen if t['ours']}, 'h')[2] == ['app:lib/a.ts:f:inside']))
    checks.append(('a thread is mine only when my account wrote its first comment, marker or not',
                   seen[0]['mine'] and seen[1]['ours'] and not seen[1]['mine']))

    # A finding outside the diff lives only in the review body, so the next run must read the bodies too.
    # A teammate's Preflight review carries the tag and a marker, but was not posted from this account.
    teammate = '[✈️ Preflight] 1 finding <!-- preflight:fp=app:lib/a.ts:f:inside -->'
    reviews = (json.dumps([{'body': body, 'user': 'me'}, {'body': teammate, 'user': 'someone'},
                           {'body': 'Untagged <!-- preflight:fp=app:lib/a.ts:f:inside -->', 'user': 'me'}]) + '\n'
               + json.dumps([{'body': None, 'user': 'me'}]) + '\n')
    P.gh = lambda args, input_text=None: reviews
    in_bodies = P.body_fps('o/n', 1, 'me')
    checks.append(("a finding posted in a review body is not posted again; a marker in a teammate's Preflight review doesn't count",
                   in_bodies == {'app:lib/b.ts:g:outside'}
                   and P.build_review({'summary': 'x', 'findings': data['findings'][1:2]}, hunks, in_bodies, 'h')[2] == ['app:lib/b.ts:g:outside']))
    import tempfile
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as fh:
        json.dump({'summary': 'x', 'findings': data['findings'][:2]}, fh)
    # The inside finding also has an open marked thread, but a teammate started it: it is posted again from this account.
    P.list_threads = lambda repo, pr: [{'fingerprint': 'app:lib/a.ts:f:inside', 'ours': True, 'mine': False, 'isResolved': False}]
    P.gh = lambda args, input_text=None: ('me\n' if args[1] == 'graphql' else reviews if args[1].endswith('/reviews') else '[]')
    sys.argv = ['post_review.py', '--repo', 'o/n', '--pr', '1', '--head', 'h', '--findings', fh.name, '--dry-run']
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        P.main()
    os.unlink(fh.name)
    checks.append(("a run reads this account's review bodies and threads before posting, and only those",
                   json.loads(buf.getvalue())['skipped_already_open'] == ['app:lib/b.ts:g:outside']))

    # gh --paginate --jq prints one array per page, each on its own line. A patch may itself contain "][".
    pages = (json.dumps([{'filename': 'a.ts', 'patch': '@@ -1,2 +1,3 @@\n x\n+y = m[0]][1]\n w'}]) + '\n'
             + json.dumps([{'filename': 'b.ts', 'patch': '@@ -5 +5,2 @@\n-a\n+b\n+c'}, {'filename': 'img.png'}]) + '\n')
    P.gh = lambda args, input_text=None: pages
    try:
        got = P.diff_lines('o/n', 1)
    except Exception as e:  # the old code raised here
        got = repr(e)
    checks.append(('files from every page are read, and a patch with "][" is left intact',
                   got == {'a.ts': [{1, 2, 3}], 'b.ts': [{5, 6}], 'img.png': []}))
    mine = {'ours': True, 'mine': True, 'comments': [{'author': 'me', 'body': '[✈️ Preflight] **1. A finding**'}]}
    fake = [{'id': 'T1', 'firstCommentId': 7, **mine}, {'id': 'T2', 'ours': False, 'mine': True, 'firstCommentId': 8},
            {'id': 'T3', 'ours': True, 'mine': False, 'firstCommentId': 9},
            {'id': 'T4', 'firstCommentId': 10, **mine, 'comments': mine['comments'] + [
                {'author': 'author', 'body': 'Fixed in abc1234, thanks'}, {'author': 'me', 'body': '[✈️ Preflight] ✅ Addressed in abc1234'}]},
            {'id': 'T5', 'firstCommentId': 11, **mine, 'comments': mine['comments'] + [{'author': 'author', 'body': 'Addressed in abc1234'}]}]
    T.list_threads = lambda repo, pr: fake
    def run(*argv):
        sys.argv = ['threads.py', *argv]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                T.main()
        except SystemExit as e:
            return str(e)
        return buf.getvalue()
    base = ['--repo', 'o/n', '--pr', '1', '--thread']
    r1, r2 = run('reply', *base, 'T1', '--reply', 'The guard is two lines up.', '--dry-run'), run('resolve', *base, 'T1', '--reply', 'x', '--dry-run')
    checks += [
        ('reply leaves the thread open', '"would_resolve": null' in r1 and '[\\u2708\\ufe0f Preflight] The guard' in r1),
        ('resolve resolves it', '"would_resolve": "T1"' in r2),
        ('both refuse a thread we did not start', 'refusing' in run('reply', *base, 'T2', '--reply', 'x', '--dry-run')),
        ('both refuse a marked thread another account started', 'refusing' in run('resolve', *base, 'T3', '--reply', 'x', '--dry-run')),
        ('a resolve retried after its reply went through does not reply again',
         '"reply": null' in run('resolve', *base, 'T4', '--reply', 'x', '--dry-run')),
        ("someone else's \"Addressed in\" still gets our reply", '"reply": "[' in run('resolve', *base, 'T5', '--reply', 'x', '--dry-run')),
    ]
    failed = 0
    for name, ok in checks:
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print(f'\n{len(checks) - failed} passed, {failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
