#!/usr/bin/env python3
"""Tests for scan.py's built-in checks. Builds a fake repo in a temp folder; touches no real repo.
External scanners are not needed: fake `shellcheck`, `gitleaks`, `bun` and `git` on PATH stand in for them.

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

FAKE_GITLEAKS = '''#!/bin/bash
case "$FAKE_GITLEAKS" in
  leak) echo '[{"RuleID":"fake-rule","File":"leak.txt","StartLine":3}]'; exit 1;;
  error) echo 'gitleaks: could not read the repo' >&2; exit 1;;
  *) echo '[]'; exit 0;;
esac
'''

# Answers from ./package.json, so a test can tell which copy of it was audited.
FAKE_BUN = '''#!/bin/bash
[ -n "$FAKE_BUN_GARBAGE" ] && { echo 'error: lockfile not found'; exit 0; }
[ -f bun.lock ] || [ -f bun.lockb ] || { echo 'error: no lockfile' >&2; exit 1; }
[ -f bun.lockb ] && ! head -c4 bun.lockb | od -An -tx1 | tr -s ' ' | grep -q '00 ff 01 fe' && { echo 'error: bad lockb' >&2; exit 1; }
grep -q '"evil"' package.json 2>/dev/null || { echo '{}'; exit 0; }
echo '{"evil":[{"severity":"high","title":"bad","url":"u"}]}'; exit 1
'''

# Wraps the real git; FAKE_SHOW_FAIL makes `git show` fail as a timeout or broken object would.
FAKE_GIT = '''#!/bin/bash
[ "$1" = show ] && [ -n "$FAKE_SHOW_FAIL" ] && { echo 'fatal: boom' >&2; exit 128; }
exec %s "$@"
'''


def tool(folder, name, body):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), 'w') as f:
        f.write(body)
    os.chmod(os.path.join(folder, name), 0o755)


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

    # git show failing on a blob that exists at head is a failure, not an empty file.
    gitdir = os.path.join(T, 'gitbin')
    tool(gitdir, 'git', FAKE_GIT % shutil.which('git'))
    genv = dict(env, PATH=gitdir + os.pathsep + env['PATH'], FAKE_SHOW_FAIL='1')
    code, out = run(repo, '--base', base, '--head', head, env=genv)
    ok('git show failing: non-zero exit, no JSON', code != 0 and isinstance(out, str) and 'git show' in out, (code, str(out)[:200]))

    # The same for a name git reads as a pathspec: ls-tree must look for that exact file.
    odd = ':(literal)demo.sh'
    write(repo, {odd: 'echo hi\n'})
    ohead = commit(repo, 'odd name')
    code, out = run(repo, '--base', head, '--head', ohead, env=genv)
    ok('git show failing on a pathspec-like name: non-zero exit, no JSON', code != 0 and isinstance(out, str) and odd in out, (code, str(out)[:200]))
    g(repo, 'reset', '-q', '--hard', head)

    # gitleaks: exit 1 is findings only with a report; without one it is a failure.
    tool(os.path.join(T, 'bunbin'), 'bun', FAKE_BUN)
    lkdir = os.path.join(T, 'leakbin')
    tool(lkdir, 'gitleaks', FAKE_GITLEAKS)
    lenv = dict(env, PATH=lkdir + os.pathsep + env['PATH'])
    code, out = run(repo, '--base', base, '--head', head, env=dict(lenv, FAKE_GITLEAKS='leak'))
    ok('gitleaks exit 1 with a report: ran, hit kept', out['tools'].get('gitleaks') == 'ran' and found(out, 'fake-rule', 'leak.txt', 3), out['tools'])
    code, out = run(repo, '--base', base, '--head', head, env=dict(lenv, FAKE_GITLEAKS='error'))
    ok('gitleaks exit 1 without a report: failed', out['tools'].get('gitleaks', '').startswith('failed'), out['tools'])

    # bun audit: committed mode audits head's package.json, and non-JSON output is a failure.
    write(repo, {'package.json': '{"dependencies": {"evil": "1.0.0"}}\n'})
    nolock = commit(repo, 'deps without a lockfile')
    code, out_nolock = run(repo, '--base', head, '--head', nolock, '--online',
                    env=dict(env, PATH=os.path.join(T, 'bunbin') + os.pathsep + env['PATH']))
    with open(os.path.join(repo, 'bun.lockb'), 'wb') as f:
        f.write(bytes([0, 0xff, 1, 0xfe, 0x80, 0x81]))  # not valid UTF-8: a text copy would mangle it
    phead = commit(repo, 'binary lockfile')
    write(repo, {'package.json': '{"dependencies": {}}\n'})  # an uncommitted fix must not hide head's advisory
    bundir = os.path.join(T, 'bunbin')
    benv = dict(env, PATH=bundir + os.pathsep + env['PATH'])
    code, out = run(repo, '--base', head, '--head', phead, '--online', env=benv)
    ok('bun audit: no loadable lockfile is failed, not a clean run', out_nolock['tools'].get('bun audit', '').startswith('failed'), out_nolock['tools'])
    ok("bun audit: committed mode audits head's package.json and binary bun.lockb", out['tools'].get('bun audit') == 'ran' and found(out, 'high', 'bun.lock'), (out['tools'], out['hits']))
    code, out = run(repo, '--base', head, '--head', phead, '--online', env=dict(benv, FAKE_BUN_GARBAGE='1'))
    ok('bun audit: non-JSON output is failed', out['tools'].get('bun audit', '').startswith('failed: output was not JSON'), out['tools'])
    g(repo, 'checkout', '-q', '--', '.')

    # A submodule (gitlink) has no blob: read as empty, not a failure.
    g(repo, 'update-index', '--add', '--cacheinfo', '160000,' + '1' * 40 + ',mod.sh')
    g(repo, 'commit', '-q', '-m', 'gitlink')
    code, out = run(repo, '--base', phead, '--head', g(repo, 'rev-parse', 'HEAD'), env=env)
    ok('gitlink: read as empty, scan completes', code == 0 and isinstance(out, dict) and out['tools'].get('shellcheck') == 'ran', (code, str(out)[:300]))

    shutil.rmtree(T, ignore_errors=True)
    print(f'\n{len(fails)} failed' if fails else '\nall passed')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
