#!/usr/bin/env python3
"""Tests for scan.py's built-in checks. Builds a fake repo in a temp folder; touches no real repo.
External scanners are not needed: a fake `shellcheck` on PATH stands in for one.

Usage: python3 test_scan.py [path/to/scan.py]
"""
import json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'scan.py')
fails = []

FAKE_SHELLCHECK = '''#!/bin/bash
[ -n "$FAKE_FAIL" ] && { echo boom >&2; exit 3; }
for f in "$@"; do
  case "$f" in -*|gcc) continue;; esac
  n=0; while IFS= read -r l; do n=$((n+1)); [[ "$l" == *BAD* ]] && echo "$f:$n:1: warning: bad line"; done < "$f"
done
exit 1
'''


def ok(name, cond, extra=''):
    print(('ok   ' if cond else 'FAIL ') + name + (f'  {extra}' if not cond else ''))
    if not cond:
        fails.append(name)


def g(repo, *args):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', *args],
                          cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def write(repo, files):
    for path, body in files.items():
        full = os.path.join(repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w') as f:
            f.write(body)


def commit(repo, msg):
    g(repo, 'add', '-A')
    g(repo, 'commit', '-q', '-m', msg)
    return g(repo, 'rev-parse', 'HEAD')


def run(repo, *args, env=None):
    r = subprocess.run([sys.executable, SCAN, *args], cwd=repo, capture_output=True, text=True, env=env)
    return r.returncode, (json.loads(r.stdout) if r.stdout.startswith('{') else r.stdout + r.stderr)


def found(out, rule, path, line=None):
    return any(h['rule'] == rule and h['file'] == path and (line is None or h['line'] == line) for h in out['hits'])


def main():
    T = tempfile.mkdtemp(prefix='scan-test-')
    repo, fake = os.path.join(T, 'app'), os.path.join(T, 'bin')
    os.makedirs(repo); os.makedirs(fake)
    with open(os.path.join(fake, 'shellcheck'), 'w') as f:
        f.write(FAKE_SHELLCHECK)
    os.chmod(os.path.join(fake, 'shellcheck'), 0o755)
    env = dict(os.environ, PATH=fake + os.pathsep + os.environ['PATH'])
    g(repo, 'init', '-q', '-b', 'main')
    write(repo, {'supabase/migrations/001_init.sql': 'select 1;\n' * 50, 'run.sh': 'echo ok\n', 'gone.txt': 'x\n'})
    base = commit(repo, 'base')

    # Committed: an edited migration (hits land on the source line), a non-ASCII path, a new migration.
    write(repo, {
        'supabase/migrations/001_init.sql': 'select 1;\n' * 50 + 'create table foo (id int);\n' + 'select 2;\n' * 9
        + 'create index concurrently i on foo (id);\n',
        'supabase/migrations/002_new.sql': '-- new\ncreate table bar (id int);\n',
        'café.py': 'k = "AKIAABCDEFGHIJKLMNOP"\n',
        'run.sh': 'echo ok\necho BAD\n',
        'gone.txt': 'x\ny\n',
    })
    head = commit(repo, 'head')
    code, out = run(repo, '--base', base, '--head', head, env=env)
    ok('committed: exits 0 with JSON', code == 0 and isinstance(out, dict), str(out)[:300])
    if not isinstance(out, dict):
        sys.exit(1)
    ok('edited migration: CREATE TABLE hit on its source line', found(out, 'table-without-rls', 'supabase/migrations/001_init.sql', 51), out['hits'])
    ok('edited migration: CONCURRENTLY hit on its source line', found(out, 'concurrently-in-transaction', 'supabase/migrations/001_init.sql', 61), out['hits'])
    ok('new migration: whole-file line kept', found(out, 'table-without-rls', 'supabase/migrations/002_new.sql', 2), out['hits'])
    ok('non-ASCII path: secret found', found(out, 'aws-access-key', 'café.py', 1), out['hits'])
    ok('external scanner: ran and its hit kept', out['tools'].get('shellcheck') == 'ran' and found(out, 'warning', 'run.sh', 2), (out['tools'], out['hits']))

    # Committed mode scans head, not the disk: an uncommitted fix, a local deletion, an uncommitted edit.
    with open(os.path.join(repo, 'supabase/migrations/002_new.sql'), 'a') as f:
        f.write('alter table bar enable row level security;\n')
    os.remove(os.path.join(repo, 'café.py'))
    write(repo, {'run.sh': 'echo ok\n'})
    code, out = run(repo, '--base', base, '--head', head, env=env)
    ok('committed: uncommitted RLS does not hide the hit at head', found(out, 'table-without-rls', 'supabase/migrations/002_new.sql', 2), out['hits'])
    ok('committed: a locally deleted file is still scanned', found(out, 'aws-access-key', 'café.py', 1), out['hits'])
    ok('committed: external scanner reads head, not the disk', found(out, 'warning', 'run.sh', 2), out['hits'])
    g(repo, 'checkout', '-q', '--', '.')

    # Working tree: untracked files are added whole for every added-line check.
    write(repo, {'.github/workflows/ci.yml': 'on: pull_request_target\njobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n',
                 'package.json': '{"dependencies": {"a": "latest"}}\n'})
    code, out = run(repo, '--base', head, '--head', head, '--working-tree', env=env)
    ok('working tree: untracked workflow checked', found(out, 'pull-request-target', '.github/workflows/ci.yml', 1)
       and found(out, 'action-not-pinned', '.github/workflows/ci.yml', 5), out['hits'])
    ok('working tree: untracked package.json checked', found(out, 'unpinned-or-remote-dependency', 'package.json', 1), out['hits'])

    # Failures are reported, never a clean result.
    code, out = run(repo, '--base', 'deadbeef', '--head', head, env=env)
    ok('bad base: non-zero exit, no JSON', code != 0 and isinstance(out, str) and 'git diff failed' in out, (code, str(out)[:200]))
    code, out = run(repo, '--base', base, '--head', head, env=dict(env, FAKE_FAIL='1'))
    ok('failing scanner: reported as failed', out['tools'].get('shellcheck', '').startswith('failed (exit 3)'), out['tools'])

    shutil.rmtree(T, ignore_errors=True)
    print(f'\n{len(fails)} failed' if fails else '\nall passed')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
