#!/usr/bin/env python3
"""Tests for scope.py. Builds a fake repo in a temp folder; touches no real repo.

Usage: python3 test_scope.py [path/to/scope.py]
"""
import json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPE = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'scope.py')
fails = []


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


def run(repo, *args):
    r = subprocess.run([sys.executable, SCOPE, '--offline', '--base', 'main', *args], cwd=repo, capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else {'error': r.stderr[-500:]}


def main():
    T = tempfile.mkdtemp(prefix='scope-test-')
    os.makedirs(os.path.join(T, 'profiles'))
    os.environ['PREFLIGHT_PROFILES'] = os.path.join(T, 'profiles')  # no profiles, whatever the machine has
    repo = os.path.join(T, 'app')
    os.makedirs(repo)
    g(repo, 'init', '-q', '-b', 'main')
    write(repo, {'lib/a.ts': 'a\n', 'lib/b.ts': 'b\n', 'lib/r.ts': 'r\n' * 20, 'lib/s.ts': 's\n' * 20,
                 'README.md': 'hi\n', 'docs/adrs/001-x.md': 'adr\n'})
    commit(repo, 'base')

    # Docs only: spec mode, a README and an ADR below docs/ included.
    g(repo, 'switch', '-q', '-c', 'docs')
    write(repo, {'README.md': 'hello\n', 'docs/adrs/001-x.md': 'adr 2\n'})
    commit(repo, 'docs')
    ok('auto mode: README and docs/adrs only is spec', run(repo).get('mode') == 'spec')
    write(repo, {'lib/a.ts': 'a2\n'})
    commit(repo, 'code')
    ok('auto mode: a source file makes it full', run(repo).get('mode') == 'full')

    # Odd names and renames come through as their real paths.
    g(repo, 'switch', '-q', '-c', 'feat', 'main')
    write(repo, {'lib/a.ts': 'a2\n', 'lib/b.ts': 'b2\n', 'docs/例.md': 'x\n'})
    g(repo, 'mv', 'lib/r.ts', 'lib/r2.ts')
    first = commit(repo, 'change a and b')
    s = run(repo)
    paths = [f['path'] for f in s.get('files', [])]
    ok('an accented path is not quoted', 'docs/例.md' in paths, paths)
    ok('a rename is its new path', 'lib/r2.ts' in paths and not any('=>' in p for p in paths), paths)

    # Uncommitted work: a staged rename and an untracked file.
    g(repo, 'mv', 'lib/s.ts', 'lib/s2.ts')
    write(repo, {'scratch.ts': 'one\ntwo\n'})
    s = run(repo)
    paths = [f['path'] for f in s.get('files', [])]
    ok('working tree: the untracked file is in scope', s.get('scope') == 'working-tree' and 'scratch.ts' in paths, paths)
    ok('status: a staged rename is its new path alone', s.get('uncommitted', {}).get('modified') == ['lib/s2.ts'], s.get('uncommitted'))
    s = run(repo, '--commits-only')
    paths = [f['path'] for f in s.get('files', [])]
    ok('commits only: the untracked file is left out', s.get('scope') == 'committed' and 'scratch.ts' not in paths, paths)
    ok('commits only: it is still listed as uncommitted', 'scratch.ts' in s.get('uncommitted', {}).get('untracked', []))
    g(repo, 'mv', 'lib/s2.ts', 'lib/s.ts')
    os.remove(os.path.join(repo, 'scratch.ts'))

    # Push mode: a file the last review saw changed, now back as at base, is part of the increment.
    common = g(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    os.makedirs(os.path.join(common, 'preflight'), exist_ok=True)
    base = g(repo, 'merge-base', 'main', 'HEAD')
    with open(os.path.join(common, 'preflight', 'feat.json'), 'w') as f:
        json.dump({'lastReviewed': first, 'finders': ['General'], 'base': base}, f)
    write(repo, {'lib/a.ts': 'a\n'})
    commit(repo, 'restore a')
    inc = run(repo).get('increment') or {}
    ok('increment: a reverted file counts as changed', 'lib/a.ts' in inc.get('files', []) and inc.get('sameAsLast') is False, inc)
    ok('increment: an untouched file does not', 'lib/b.ts' not in inc.get('files', []), inc)

    # A review that read uncommitted edits to tracked files did not attest its commit: no baseline, full scope.
    with open(os.path.join(common, 'preflight', 'feat.json'), 'w') as f:
        json.dump({'lastReviewed': first, 'finders': ['General'], 'base': base, 'scope': 'working-tree', 'modified': ['lib/a.ts']}, f)
    s = run(repo)
    ok('a working-tree review with edits is no baseline', s.get('increment') is None and s.get('mode') == 'full'
       and 'uncommitted edits' in (s.get('noBaseline') or ''), {k: s.get(k) for k in ('mode', 'increment', 'noBaseline')})
    with open(os.path.join(common, 'preflight', 'feat.json'), 'w') as f:
        json.dump({'lastReviewed': first, 'finders': ['General'], 'base': base, 'scope': 'working-tree', 'modified': []}, f)
    s = run(repo)
    ok('a working-tree review with only untracked files is still a baseline', s.get('increment') and s.get('noBaseline') is None)

    # A review limited to named files says so, and is no baseline for the next one.
    s = run(repo, 'lib/b.ts')
    ok('named files are echoed in the output', s.get('named') == ['lib/b.ts'], s.get('named'))
    ok('no FILE arguments: named is empty', run(repo).get('named') == [])
    with open(os.path.join(common, 'preflight', 'feat.json'), 'w') as f:
        json.dump({'lastReviewed': first, 'finders': ['General'], 'base': base, 'scope': 'committed', 'named': ['lib/b.ts']}, f)
    s = run(repo)
    ok('a named-files review is no baseline', s.get('increment') is None and 'named files' in (s.get('noBaseline') or ''),
       {k: s.get(k) for k in ('mode', 'increment', 'noBaseline')})

    # A run that names no finder was not Preflight's review. The gate refuses it, so calling it "same as last" would leave no way out.
    for found in (['Fix review'], ['general-purpose agent'], [], None):
        with open(os.path.join(common, 'preflight', 'feat.json'), 'w') as f:
            json.dump({'lastReviewed': first, 'finders': found, 'base': base, 'scope': 'committed'}, f)
        s = run(repo)
        ok(f'finders {found} is no baseline', s.get('increment') is None and s.get('mode') == 'full'
           and 'names no Preflight finder' in (s.get('noBaseline') or ''), {k: s.get(k) for k in ('mode', 'increment', 'noBaseline')})

    shutil.rmtree(T, ignore_errors=True)
    print('all passed' if not fails else f'{len(fails)} failed')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
