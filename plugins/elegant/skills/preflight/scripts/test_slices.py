#!/usr/bin/env python3
"""Tests for slices.py. Builds a fake repo in a temp folder; touches no real repo.

Usage: python3 test_slices.py [path/to/slices.py]
"""
import json, os, re, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SLICES = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'slices.py')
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
    r = subprocess.run([sys.executable, SLICES, *args], cwd=repo, capture_output=True, text=True)
    return r.returncode, (json.loads(r.stdout) if r.stdout.startswith('{') else r.stdout + r.stderr)


def body(out):
    return ''.join(open(os.path.join(out, f'slice{i}.txt')).read()
                   for i in range(1, 1 + sum(n.startswith('slice') for n in os.listdir(out))))


def main():
    T = tempfile.mkdtemp(prefix='slices-test-')
    repo, out = os.path.join(T, 'app'), os.path.join(T, 'out')
    os.makedirs(repo)
    g(repo, 'init', '-q', '-b', 'main')
    write(repo, {'lib/a.ts': ''.join(f'line {i}\n' for i in range(100)), 'old name.md': 'same\n' * 5, 'gone.ts': 'x\ny\n',
                 'sub/keep.ts': 'k\n'})
    base = commit(repo, 'base')
    fn = lambda k: f'CREATE FUNCTION f{k}() AS $$\n' + ''.join(f'  step {k}.{i};\n' for i in range(48)) + '$$;\n'
    a = open(os.path.join(repo, 'lib/a.ts')).read().replace('line 10\n', 'ten\n').replace('line 90\n', 'ninety\n')
    g(repo, 'mv', 'old name.md', 'new name.md')
    os.remove(os.path.join(repo, 'gone.ts'))
    write(repo, {'lib/a.ts': a, '__tests__/a.test.ts': "test('a', () => {})\n", 'bun.lock': 'l\n' * 900,
                 'db/048.sql': ''.join(fn(k) for k in range(8)), 'flat.txt': ''.join(f'row {i}\n' for i in range(500))})
    head = commit(repo, 'change')

    code, r = run(repo, '--base', base, '--head', head, '--out', out)
    ok('runs', code == 0, r)
    text = body(out)
    added = re.findall(r'(?m)^\+(?!\+)(.*)$', text)
    ok('every added line is in exactly one unit', len(added) == 2 + 1 + 400 + 500, len(added))
    ok('removed lines are kept', '-x' in text and '-line 10' in text)
    ok('a rename has a unit', 'new name.md' in text)
    ok('generated files are left out and named', r['leftOut'] == ['bun.lock'] and 'bun.lock' not in text, r['leftOut'])
    sizes = [int(n) for n in re.findall(r'(?m)^\[H\d+\] .* \((\d+) changed\)$', text)]
    ok('no unit is far over the limit, even without section starts', max(sizes) <= 120, sizes)
    starts = [m for m in re.findall(r'(?m)^\[H\d+\] db/048\.sql:\d+ .*\n(?:@@.*\n)?(.*)$', text)]
    ok('a long hunk is cut where a function starts', len(starts) > 3 and all('CREATE' in s for s in starts), starts)
    sql = open(os.path.join(repo, 'db/048.sql')).read().splitlines()
    at = re.findall(r'(?m)^\[H\d+\] db/048\.sql:(\d+) .*\n(?:@@.*\n)?\+(.*)$', text)
    ok('line numbers point at the new file', all(sql[int(n) - 1] == s for n, s in at), at[:3])
    ok('slices keep to the cap', all(s['changed'] <= 720 for s in r['slices']) and len(r['slices']) >= 2, r['slices'])
    ok('a file sits with its test', any('===== lib/a.ts' in s and '===== __tests__/a.test.ts' in s for s in
                                       (open(os.path.join(out, f'slice{x["slice"]}.txt')).read() for x in r['slices'])))

    code, c = run(repo, 'check', '--out', out)
    ok('a missing report fails the check', code == 1 and c['missing']['1'] == 'no report', c)
    for s in r['slices']:
        with open(os.path.join(out, f"walk{s['slice']}.md"), 'w') as f:
            f.write('FINDINGS\n- a.ts:1 | Minor | H1 is named here too\n\nWALK\n'
                    + ''.join(f'| H{i} | attack | defeated by x |\n' for i in range(1, s['units'] + 1)))
    code, c = run(repo, 'check', '--out', out)
    ok('a full table passes', code == 0 and not c['missing'], c)
    n = r['slices'][0]['units']
    with open(os.path.join(out, 'walk1.md'), 'w') as f:
        f.write(f'FINDINGS\nnone\n\n**WALK**\nH1-H2 | renames | no behaviour change\nH3 was clean\n' +
                ''.join(f'H{i} | a | b\n' for i in range(4, n + 1)))
    code, c = run(repo, 'check', '--out', out)
    ok('a range counts, and a unit without its row is named', code == 1 and c['missing'] == {'1': ['H3']}, c)

    code, few = run(repo, '--base', base, '--head', head, '--cap', '100', '--max', '2', '--out', out)
    ok('a huge change gets bigger slices, not more of them', len(few['slices']) <= 2 and few['cap'] > 400, few)

    with open(os.path.join(out, 'walk1.md'), 'w') as f:
        f.write('WALK\n' + ''.join(f'H{i} | a | b\n' for i in range(1, n - 2)) + f'H{n - 2} | a |\n'
                + f'H{n - 1}-H{n} | not reached |\n')
    code, c = run(repo, 'check', '--out', out)
    ok('an empty or "not reached" verdict is not a verdict', c['missing'].get('1') == [f'H{i}' for i in (n - 2, n - 1, n)], c)
    with open(os.path.join(out, 'walk1.md'), 'w') as f:
        f.write('WALK\n' + ''.join(f'H{i} | a | b\n' for i in range(1, n - 1))
                + f'H{n - 1} | attack | not reached: budget exhausted\n' + f'H{n} | attack | not reached by any caller, so safe\n')
    code, c = run(repo, 'check', '--out', out)
    ok('"not reached" with a reason is not a verdict either', c['missing'].get('1') == [f'H{n - 1}'], c)
    with open(os.path.join(out, 'walk1b.md'), 'w') as f:
        f.write(f'WALK\n[H{n - 2}] | a | b\nH{n - 1} | a | b\nH{n} | a | b\n')
    code, c = run(repo, 'check', '--out', out)
    ok("a replacement reader's report adds to the first one", '1' not in c['missing'], c)

    write(repo, {'lib/new.ts': 'fresh\n', 'sub/keep.ts': 'k\nedited\n'})
    code, r = run(os.path.join(repo, 'sub'), '--base', base, '--head', head, '--working-tree', '--out', out)
    text = body(out)
    ok('the working tree adds untracked and uncommitted work, from a subfolder too', '+fresh' in text and '+edited' in text)
    ok('a new run clears the old reports', not any(x.startswith('walk') for x in os.listdir(out)))

    big = {f'm{i:02}.ts': ''.join(f'v{i}.{j}\n' for j in range(350)) for i in range(20)}
    write(repo, big)
    big_head = commit(repo, 'twenty files')
    code, r = run(repo, '--base', head, '--head', big_head, '--out', out)
    ok('--max caps the slice count even when files move whole', code == 0 and len(r['slices']) <= 12, r.get('slices'))

    write(repo, {'docs/café.md': 'é\n', 'ledger.py': 'a = 1\n', 'test_ledger.py': 'b = 2\n', 'zz.py': 'z\n'})
    g(repo, 'mv', 'lib/a.ts', 'lib/b.ts')
    write(repo, {'lib/b.ts': open(os.path.join(repo, 'lib/b.ts')).read().replace('line 50\n', 'fifty\n')})
    write(repo, {'sub/keep.ts': 'k\nedited\nagain\n'})
    os.chmod(os.path.join(repo, 'sub/keep.ts'), 0o755)
    odd = commit(repo, 'odd shapes')
    write(repo, {'notas/señal.ts': 'n\n'})
    code, r = run(repo, '--base', big_head, '--head', odd, '--working-tree', '--cap', '100000', '--out', out)
    text = body(out)
    ok('paths with accents are read, committed or untracked', code == 0 and '===== docs/café.md' in text
       and '===== notas/señal.ts' in text, r if code else '')
    ok('a renamed and edited file says it was renamed', 'rename from lib/a.ts' in text and '+fifty' in text)
    ok('a mode change shows on the edited file', 'new mode 100755' in text)
    names = re.findall(r'(?m)^===== (.*)$', text)
    ok('test_x.py sits next to x.py', names.index('test_ledger.py') == names.index('ledger.py') + 1, names)
    code, r = run(repo, '--base', big_head, '--head', odd)
    ok('the default folder is keyed on branch and head', code == 0 and r['out'].endswith(f'slices-main-{odd[:8]}'), r)
    ok('a bad SHA is an error', run(repo, '--base', 'nope', '--head', head, '--out', out)[0] != 0)
    shutil.rmtree(T)
    print(f'\n{len(fails)} failed' if fails else '\nall passed')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
