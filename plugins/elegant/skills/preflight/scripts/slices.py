#!/usr/bin/env python3
"""Split a change into slices, so that every changed line has exactly one hunk reader.

Usage (from the repo root):
  slices.py --base SHA --head SHA [--working-tree] [--cap N] [--unit N] [--max N] [--out DIR]
  slices.py check --out DIR

The first form writes slice1.txt, slice2.txt, ... to DIR (default: the Preflight state folder in
the git common dir) and prints a JSON summary. A slice holds about --cap changed lines (600) and
numbers its units H1..Hn. A unit is a hunk, or a piece of one: a new file is one hunk however long
it is, so a hunk over --unit changed lines (80) is cut where a new function, test or section
starts. In testing, a 400-line migration read as one unit got one verdict and hid three bugs.
Generated files are left out and named in the summary. A change that would need more than --max
slices (12) gets bigger ones instead, and the summary's "cap" says how big. The default DIR is keyed
on the branch and head, so two reviews at one commit on different branches keep apart.

The second form reads the readers' reports, walk1.md, walk2.md, ... in DIR, plus any walk<k>b.md
a replacement reader wrote, and lists every unit with no verdict in a WALK row: no row, an empty
verdict, or "not reached" (with or without a reason). It exits 1 when any is missing, or a report is.

It reads only git, and the files git shows.
"""
import glob
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as prof  # noqa: E402  (generated paths come from the project's profile)

CAP, UNIT, MAX, CONTEXT = 600, 80, 12, 6
# A line that starts something new: a declaration, a test, a markdown heading, a SQL statement.
START = re.compile(
    r'^(?:#{1,4} '
    r'|(?:export|async|function|class|interface|type|enum|def|func|fn|pub|impl|struct|const|let|var)\b'
    r'|\s{0,4}(?:describe|it|test|beforeEach|afterEach)(?:\.\w+)*\('
    r'|(?i:create|alter|drop|grant|revoke|insert|update|delete|comment on)\b|-- |/\*\*|@)')
ROW = re.compile(r'^[\s|*`\[-]*(H\d+(?:\s*(?:-|–|,|to|and)\s*H?\d+)*)\]?')
# No verdict: empty, or a status that says the unit wasn't read, alone or with a reason after a colon,
# dash or bracket ("not reached: out of calls"). "not reached by any caller" is a verdict.
NO_VERDICT = re.compile(r'^\W*(?:(?:not (?:reached|read|done)|skipped|todo|tbd)(?:\s*[:;,(\u2014\u2013-].*)?|n/?a)?\W*$', re.I)
HEADER = re.compile(r'(?m)^(?:rename from|rename to|copy from|copy to|old mode|new mode) .*$')


def git(*args):
    # quotePath off: a path with an accent is otherwise printed in quotes and octal escapes.
    r = subprocess.run(['git', '-c', 'core.quotePath=false', *args], capture_output=True, text=True, errors='replace')
    # Exit 1 is "there are differences" for diff --no-index, unless git says it failed.
    if r.returncode not in (0, 1) or re.search(r'(?m)^(error|fatal):', r.stderr):
        raise SystemExit(f'git {args[0]} failed: {r.stderr.strip()[:300]}')
    return r.stdout


def pieces(hunk, unit):
    """Cut one hunk into (first new line, text, changed lines), each about `unit` changed lines or fewer."""
    lines = hunk.splitlines()
    m = re.match(r'@@ -\d+(?:,\d+)? \+(\d+)', lines[0])
    total = sum(1 for x in lines[1:] if x[:1] in '+-')
    if total <= unit * 1.25:
        return [(int(m.group(1)), hunk.rstrip('\n'), total)]
    out, cur, n, ln, start, left = [], [], 0, int(m.group(1)), int(m.group(1)), total
    for line in lines[1:]:
        fresh = START.match(line[1:])
        blank = not line[1:].strip()
        if left >= unit / 4 and ((n >= unit / 2 and fresh) or (n >= unit and blank) or n >= unit * 1.5):
            out.append((start, '\n'.join(cur), n))
            cur, n, start = [], 0, ln
        cur.append(line)
        if line[:1] in '+-':
            n, left = n + 1, left - 1
        if line[:1] != '-':
            ln += 1
    return out + [(start, '\n'.join(cur), n)]


def units(diff, unit):
    """(path, first new line, text, changed lines) for every unit of a unified diff."""
    for part in re.split(r'(?m)^(?=diff --git )', diff):
        if not part.startswith('diff --git '):
            continue
        hunks = re.split(r'(?m)^(?=@@ )', part)
        head = hunks[0]
        m = re.search(r'(?m)^\+\+\+ b/(.*?)\t?$', head) or re.search(r'(?m)^--- a/(.*?)\t?$', head) \
            or re.search(r'(?m)^rename to (.*)$', head) or re.match(r'diff --git a/.* b/(.*)', head)
        if not m:
            raise SystemExit(f'cannot read the path in: {head.splitlines()[0][:200]}')
        path = m.group(1)
        if len(hunks) == 1:
            yield path, 0, head.strip(), 1  # a rename, a mode change or a binary file
        note = '\n'.join(HEADER.findall(head))  # a rename or mode change, shown on the file's first unit
        for h in hunks[1:]:
            for start, text, n in pieces(h, unit):
                yield path, start, (note + '\n' + text if note else text), n
                note = ''


def stem(path):
    """Sort key that puts a file next to its tests, so one reader sees both."""
    name = re.sub(r'^test_', '', os.path.basename(path))  # Python's test_x.py beside x.py
    return re.sub(r'([._-](test|spec|stories))?\.\w+$', '', name).lower()


def pack(us, cap):
    """Fill slices in order, up to cap. A file moves to the next slice whole when it fits there."""
    groups = []
    for u in us:
        if groups and groups[-1][0][0] == u[0]:
            groups[-1].append(u)
        else:
            groups.append([u])
    out, cur, size = [], [], 0
    for g in groups:
        weight = sum(u[3] for u in g)
        if cur and size + weight > cap and weight <= cap:
            out, cur, size = out + [cur], [], 0
        for u in g:
            if cur and size + u[3] > cap:
                out, cur, size = out + [cur], [], 0
            cur.append(u)
            size += u[3]
    out += [cur] if cur else []
    if len(out) > 1 and sum(u[3] for u in out[-1]) < cap / 5:  # no reader for a handful of lines
        out[-2:] = [out[-2] + out[-1]]
    return out


def rows(report):
    """The unit numbers that have a row in a report's WALK table, with ranges like H3-H5 spread out."""
    m = re.search(r'(?m)^\W*WALK\b.*$', report)
    seen = set()
    for line in report[m.end():].splitlines() if m else []:
        r = ROW.match(line)
        rest = (line[r.end():] if r else '').rstrip()
        cells = rest[:-1 if rest.endswith('|') else None].split('|')[1:]  # "H1 | attack | verdict |"
        if len(cells) < 2 or NO_VERDICT.match(cells[-1]):
            continue
        nums = re.findall(r'(-|–|to)?\s*H?(\d+)', r.group(1))
        prev = None
        for dash, n in nums:
            n = int(n)
            seen.update(range(prev, n + 1) if dash and prev is not None else [n])
            prev = n
    return seen


def check(out):
    slices = sorted(glob.glob(os.path.join(out, 'slice*.txt')), key=lambda p: int(re.search(r'(\d+)\.txt$', p).group(1)))
    if not slices:
        raise SystemExit(f'no slices in {out}')
    missing = {}
    for p in slices:
        k = re.search(r'(\d+)\.txt$', p).group(1)
        with open(p) as f:
            want = int(re.match(r'\d+', f.readline()).group(0))
        walks = sorted(glob.glob(os.path.join(out, f'walk{k}.md')) + glob.glob(os.path.join(out, f'walk{k}[a-z].md')))
        if not walks:
            missing[k] = 'no report'
            continue
        seen = set()
        for w in walks:
            with open(w) as f:
                seen |= rows(f.read())
        gone = sorted(set(range(1, want + 1)) - seen)
        if gone:
            missing[k] = [f'H{n}' for n in gone]
    print(json.dumps({'slices': len(slices), 'missing': missing}))
    return 1 if missing else 0


def main():
    a = sys.argv[1:]
    def opt(name, default=None):
        return a[a.index(name) + 1] if name in a else default
    if a[:1] == ['check']:
        if not opt('--out'):
            raise SystemExit(__doc__)
        sys.exit(check(opt('--out')))
    base, head = opt('--base'), opt('--head')
    if not base or not head:
        raise SystemExit(__doc__)
    root = git('rev-parse', '--show-toplevel').strip()
    os.chdir(root)
    cap, unit = int(opt('--cap', CAP)), int(opt('--unit', UNIT))
    skip = prof.generated_regexes(prof.detect(root), root)
    flags = ['diff', '--no-color', '--no-ext-diff', '-M', f'-U{CONTEXT}', '--src-prefix=a/', '--dst-prefix=b/']
    if '--working-tree' in a:
        diff = git(*flags, git('merge-base', base, 'HEAD').strip())
        for p in git('ls-files', '--others', '--exclude-standard').splitlines():
            diff += git(*flags, '--no-index', '--', '/dev/null', p)
    else:
        diff = git(*flags, f'{base}...{head}')
    us, left_out = [], set()
    for u in units(diff, unit):
        if any(p.search(u[0]) for p in skip):
            left_out.add(u[0])
        else:
            us.append(u)
    us.sort(key=lambda u: (stem(u[0]), u[0]))  # stable: units of one file keep their order
    branch = git('rev-parse', '--abbrev-ref', 'HEAD').strip()
    key = re.sub(r'[^A-Za-z0-9._-]+', '_', branch if branch != 'HEAD' else 'detached')
    out = opt('--out') or os.path.join(os.path.abspath(git('rev-parse', '--git-common-dir').strip()),
                                       'preflight', f'slices-{key}-{head[:8]}')
    os.makedirs(out, exist_ok=True)
    for old in glob.glob(os.path.join(out, 'slice*.txt')) + glob.glob(os.path.join(out, 'walk*.md')):
        os.remove(old)
    most = int(opt('--max', MAX))
    cap = max(cap, -(-sum(u[3] for u in us) // most))
    packed = pack(us, cap)
    while len(packed) > most:  # files move whole, so a fair share per slice can still leave too many
        cap = int(cap * 1.25) + 1
        packed = pack(us, cap)
    summary = []
    for k, s in enumerate(packed, 1):
        text, last = [f'{len(s)} units, H1..H{len(s)}'], None
        for j, (path, start, body, n) in enumerate(s, 1):
            if path != last:
                text.append(f'\n===== {path}')
                last = path
            text.append(f'[H{j}] {path}:{start} ({n} changed)\n{body}')
        with open(os.path.join(out, f'slice{k}.txt'), 'w') as f:
            f.write('\n'.join(text) + '\n')
        summary.append({'slice': k, 'units': len(s), 'changed': sum(u[3] for u in s), 'files': len({u[0] for u in s})})
    print(json.dumps({'out': out, 'changed': sum(u[3] for u in us), 'cap': cap, 'slices': summary, 'leftOut': sorted(left_out)}, indent=1))


if __name__ == '__main__':
    main()
