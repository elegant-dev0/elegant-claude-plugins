#!/usr/bin/env python3
"""The review ledger: what Preflight posted, what happened to it, and what it missed.

Usage:
  ledger.py sync                      copy the review state files of this repo, and of every repo the
                                      ledger has seen and its profile's siblings, into the ledger
  ledger.py settle [--include-open]   for each reviewed PR that is merged or closed, read its threads
                                      (through gh, posting nothing): which of our findings were fixed, declined or
                                      ignored, which other reviewers' findings were fixed, and whether
                                      a review had already read the code each of those is about
                                      (fetches a commit this clone lacks; writes no branch or ref)
  ledger.py report [--since DATE] [--json] [--mine]
  ledger.py note "TEXT"               record a change to the skill, so reports compare before and after

A finding another reviewer raised, that the author fixed, that sits nowhere near one of ours, and
whose code a review had already read when it was raised, is a miss: the thing to learn from. One on
code no recorded review had read yet is timing, and is counted apart.
The ledger lives at ~/.claude/preflight/ledger.json (PREFLIGHT_LEDGER overrides it).
PREFLIGHT_REPOS (paths joined by the OS path separator) replaces the repo discovery, for tests.

In a profile with "sharedResults": true (shared.py), sync and settle also push this reviewer's runs
to the profile's repo, and report, run in one of its repos, covers everyone's runs unless --mine.
"""
import datetime, fcntl, glob, hashlib, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from threads import TAG, title_of  # noqa: E402
import profile as prof  # noqa: E402
import shared  # noqa: E402
from finders import finder_names  # noqa: E402
LEDGER = os.environ.get('PREFLIGHT_LEDGER') or os.path.expanduser('~/.claude/preflight/ledger.json')
STATUS = {'addressed': 'fixed', 'fixed': 'fixed', 'dismissed': 'declined', 'declined': 'declined',
          'open': 'open', 'obsolete': 'obsolete'}
NEAR = 10  # lines: another reviewer's thread this close to one of our sites counts as the same spot
# Runs before scope.py printed skillVersion wrote the plugin's version instead. Plugin release -> skill VERSION.
PLUGIN_VERSIONS = {'1.0.0': '9', '1.0.1': '9', '1.0.2': '9', '1.0.3': '9', '1.0.4': '10', '1.1.0': '10', '1.1.1': '11'}


def version_of(v):
    v = re.sub(r'^[a-z]+[\s-]*(?=\d)', '', str(v or '').strip())  # an older label carried the plugin's name
    return PLUGIN_VERSIONS.get(v, v) or None


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def load():
    if os.path.exists(LEDGER):
        with open(LEDGER) as f:
            return json.load(f)
    return {'version': 1, 'runs': {}, 'notes': []}


def merge_run(disk, mine, base):
    """One run changed here and maybe by another command since `base` was loaded: field by field, and finding by
    finding, a value this command left alone takes the file's. `settled` is one field, since its parts describe one
    reading of the PR. `reviewed` keeps every commit either side named, and an outcome is worked out again, because its
    status and thread can come from different sides."""
    def pick(d, m, b):
        return {**d, **{k: v for k, v in m.items() if k not in b or v != b[k]}}
    out = pick(disk, mine, base)
    fs = [r.get('findings') or {} for r in (disk, mine, base)]
    out['findings'] = {i: pick(*(f.get(i, {}) for f in fs)) for i in [*fs[0], *(i for i in fs[1] if i not in fs[0])]}
    for f in out['findings'].values():
        if 'outcome' in f and 'status' in f:
            f['outcome'] = outcome_of(f)
    if 'reviewed' in out:
        out['reviewed'] = list({p['commit']: p for r in (mine, disk) for p in r.get('reviewed') or []}.values())
        out['reviewed'].sort(key=lambda p: p.get('at') or '')
    return out


def save(led, base=None):
    """Write the ledger. With `base`, the ledger as this command loaded it, what another command saved meanwhile is
    kept: a run this command left as it loaded it takes the file's copy, a run both changed is merged (merge_run), and
    the file's notes come first.
    A lock file beside the ledger holds read, merge and replace together, so two saves at once cannot both read the
    old file and the second drop the first's changes. flock is POSIX: macOS and Linux, not Windows."""
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
        if base is not None:
            disk = load()
            runs = {**disk['runs'], **{k: merge_run(disk['runs'].get(k, {}), r, base['runs'].get(k, {}))
                                       for k, r in led['runs'].items() if r != base['runs'].get(k)}}
            led.update(disk, runs=runs, notes=disk['notes'] + [n for n in led['notes'] if n not in base['notes']])
        tmp = f'{LEDGER}.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            json.dump(led, f, indent=1)
        os.replace(tmp, LEDGER)


def git(path, *args):
    r = subprocess.run(['git', '-C', path, *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ''


def guess_branch(stem):
    # scope.py writes the state as <branch with / turned into _>.json; most branches here are claude/...
    return None if stem.startswith('detached-') else re.sub(r'^claude_', 'claude/', stem)


def sites_of(f):
    out = []
    for s in f.get('sites') or []:
        m = re.match(r'([^:\s]+):(\d+)', s)
        if m:
            out.append((m.group(1), int(m.group(2))))
    return out


def repo_roots(led):
    """This checkout, every repo the ledger has seen, and their profiles' siblings."""
    if os.environ.get('PREFLIGHT_REPOS'):
        return [p for p in os.environ['PREFLIGHT_REPOS'].split(os.pathsep) if p]
    roots = [git(os.getcwd(), 'rev-parse', '--show-toplevel')]
    for r in led['runs'].values():
        sf = r.get('stateFile') or ''
        roots.append(r.get('repoRoot') or (os.path.dirname(os.path.dirname(os.path.dirname(sf))) if '/.git/' in sf else ''))
    out = []
    for root in roots:
        if root and os.path.isdir(root):
            for p in [root] + prof.siblings(root, prof.detect(root)):
                p = os.path.abspath(p)
                if p not in out:
                    out.append(p)
    return out


def sync(led):
    seen = 0
    for path in repo_roots(led):
        match = prof.detect(path)
        repo = match.repo
        common = git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        files = [f for d in prof.STATE_DIRS for f in sorted(glob.glob(os.path.join(common, d, '*.json')))] if common else []
        for sf in files:
            try:
                with open(sf) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            stem = os.path.basename(sf)[:-5]
            key = f'{repo}:{stem}'
            other = led['runs'].get(key, {})
            was = prof.by_slug(other.get('github'))  # the same entry under the name it had before a move is the same repo
            same_slug = bool(match.github) and ((other.get('github') or '').lower() == match.github.lower() or bool(
                was and prof.has_slug(match.entry, match.github) and (was.profile, was.repo) == (match.profile, match.repo)))
            if other.get('stateFile') not in (None, sf) and not same_slug:
                # another repository with the same name and branch: never mix their findings, or publish one's as the other's
                key += '@' + (match.github or hashlib.sha1(sf.encode()).hexdigest()[:8])
            run = led['runs'].setdefault(key, {'repo': repo, 'findings': {}})
            scope = data.get('scope')
            run.update({k: v for k, v in {
                'stateFile': sf, 'repoRoot': path, 'github': match.github or run.get('github'), 'branch': data.get('branch') or run.get('branch') or guess_branch(stem),
                'pr': data.get('pr') or run.get('pr'), 'lastReviewed': data.get('lastReviewed'),
                'reviewedAt': data.get('reviewedAt'), 'startedAt': data.get('startedAt'),
                'mode': data.get('mode') or (scope if scope not in ('committed', 'working-tree') else None),
                'skillVersion': version_of(data.get('skillVersion')), 'finders': data.get('finders'),
                'refuted': [{k: c.get(k) for k in ('claim', 'sites', 'finders', 'reason')} for c in data.get('refuted') or []] or None,
            }.items() if v is not None})
            for i, f in enumerate(data.get('findings') or []):
                fid = f.get('fingerprint') or f"{f.get('id') or i}:{(f.get('claim') or '')[:40]}"
                old = run['findings'].get(fid, {})
                new = run['findings'][fid] = {**old, **{k: f.get(k) for k in (
                    'id', 'fingerprint', 'claim', 'severity', 'category', 'finders', 'sites', 'threadId', 'statusNote')},
                    'status': STATUS.get(str(f.get('status')).lower(), 'open')}
                if 'outcome' in new:  # settled already: a status changed since must not leave the old outcome
                    new['outcome'] = outcome_of(new)
            # lastReviewed moves on with each review, so keep every commit it has named
            past = run.setdefault('reviewed', [])
            if data.get('lastReviewed') and data['lastReviewed'] not in [p['commit'] for p in past]:
                past.append({'commit': data['lastReviewed'], 'at': data.get('reviewedAt'), 'scope': scope})
            seen += 1
    return seen


def outcome_of(f):
    """A status set in the state wins; an open one takes what its thread showed."""
    return f['status'] if f['status'] != 'open' else f.get('thread', 'open')


def thread_outcome(t):
    if t.get('declinedMark'):  # resolving a thread also closes one the author turned down
        return 'declined'
    if t.get('fixedMark') or (t.get('isResolved') and t.get('isOutdated')):
        return 'fixed'
    if t.get('isResolved'):
        return 'fixed'  # resolved without a word: the author treated it as done
    return 'declined' if len(t.get('comments') or []) > 1 else 'no-reply'


def gh_pr(repo, run):
    fields, slug = 'number,state,mergedAt,url', run.get('github')
    if not slug:
        return None
    if run.get('pr'):
        args = ['pr', 'view', str(run['pr']), '--repo', slug, '--json', fields]
    elif run.get('branch'):
        args = ['pr', 'list', '--repo', slug, '--head', run['branch'], '--state', 'all', '--json', fields, '--limit', '1']
    else:
        return None
    r = subprocess.run(['gh', *args], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    data = json.loads(r.stdout or 'null')
    return (data[0] if data else None) if isinstance(data, list) else data


def posted_reviews(slug, number):
    """The commits our posted reviews name: runs from before the ledger kept every commit have only these.
    None when gh fails, which is not the same as no reviews."""
    ok, out = shared.run(['gh', 'api', f'repos/{slug}/pulls/{number}/reviews?per_page=100', '--paginate', '-q',
                          f'.[] | select(.body | startswith("{TAG}")) | [.commit_id, .submitted_at] | @tsv'])
    if not ok:
        return None
    return [{'commit': c, 'at': at} for c, at in (ln.split('\t') for ln in out.splitlines() if '\t' in ln)]


def when(at):
    try:
        t = datetime.datetime.fromisoformat(str(at).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


_have = {}  # (root, commit) -> whether this clone has it, after at most one fetch


def have(root, commit):
    if (root, commit) not in _have:
        ok = bool(git(root, 'rev-parse', '-q', '--verify', f'{commit}^{{commit}}'))
        if not ok:  # bounded, and never a credential prompt (shared.run)
            shared.git(root, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', 'origin', commit)
            ok = bool(git(root, 'rev-parse', '-q', '--verify', f'{commit}^{{commit}}'))
        _have[(root, commit)] = ok
    return _have[(root, commit)]


def file_at(root, commit, path, later=None):
    """The file's lines at a commit, [] when the commit has no such file, None when the commit can't be had.
    With `later`, a commit where the file is at `path`, a file renamed since `commit` is read under its old name."""
    if not have(root, commit):
        return None
    r = subprocess.run(['git', '-C', root, 'show', f'{commit}:{path}'], capture_output=True, text=True, errors='replace')
    if r.returncode != 0 and later and have(root, later):
        moves, old, i = git(root, 'diff', '-M', '--name-status', '-z', commit, later).split('\0'), None, 0
        while i < len(moves) - 1:  # status, path; a rename or copy has two paths
            two = moves[i][:1] in 'RC' and moves[i] != ''
            if two and moves[i][:1] == 'R' and i + 2 < len(moves) and moves[i + 2] == path:
                old = moves[i + 1]
            i += 3 if two else 2
        if old:
            r = subprocess.run(['git', '-C', root, 'show', f'{commit}:{old}'], capture_output=True, text=True, errors='replace')
    return [ln.strip() for ln in r.stdout.split('\n')] if r.returncode == 0 else []


def already_read(root, t, reviewed, read=file_at, complete=True):
    """Had a review read the lines this thread is about before it was raised? None when that can't be told,
    'later' when it may be told on another try (a commit that couldn't be fetched, a failed gh call).

    It compares text, not history, so a rebase between the two doesn't matter. The lines are widened until
    they say enough to recognize ("}" doesn't) and appear only once in the file, so a new copy of a line
    the file already had is not taken for the old one. Only a review dated before the thread counts, and
    False needs one: a review of uncommitted work read lines its commit lacks, so it can't say False.
    complete=False, when the posted reviews couldn't be looked up: the recorded ones can still say True, nothing else."""
    on, raised = t.get('raisedOn') or {}, when(((t.get('comments') or [{}])[0]).get('at'))
    if not root or not os.path.isdir(root) or not raised or not on.get('commit') or not on.get('end') or on.get('side') == 'LEFT':
        return None
    if reviewed is None:
        return 'later'
    lines = read(root, on['commit'], t['path'])
    if lines is None:
        return 'later'
    if not lines or on['end'] > len(lines):
        return None
    count = lambda text, blk: sum(text[i:i + len(blk)] == blk for i in range(len(text) - len(blk) + 1))
    a, b = on['start'] - 1, on['end']
    while (len(re.findall(r'\w', ''.join(lines[a:b]))) < 20 or count(lines, lines[a:b]) > 1) and (a > 0 or b < len(lines)):
        a, b = max(a - 1, 0), min(b + 1, len(lines))
    block, later, unknown, checked = lines[a:b], False, False, False
    for r in reviewed:
        at = when(r.get('at'))
        if not at or at > raised:
            continue
        then = read(root, r['commit'], t['path'], on['commit'])
        if then is None:
            later = True
        elif count(then, block):
            return True
        elif r.get('scope') == 'working-tree':
            unknown = True
        else:
            checked = True
    return 'later' if later or not complete else None if unknown or not checked else False


def is_miss(t):
    return t['outcome'] == 'fixed' and not t['nearOurs']


def retry(t):
    """Read again: never read, or the last try could only say "later" (three tries, then left as unknown)."""
    return 'alreadyRead' not in t or (t['alreadyRead'] is None and 0 < t.get('readTries', 0) < 3)


READING = 2  # how thread_outcome reads a thread. 2: a declined thread that was resolved is declined, not fixed


def stale(run, settled):
    """Settled by an older reading that could have called a declined thread fixed."""
    return settled.get('reading', 1) < READING and any(
        o == 'fixed' for o in [t.get('outcome') for t in settled.get('others', [])] + [f.get('thread') for f in run['findings'].values()])


def settle(led, include_open=False, pr_fn=gh_pr, threads_fn=None, reviews_fn=posted_reviews):
    if threads_fn is None:
        from threads import list_threads as threads_fn
    done = 0
    for run in once(led['runs'].values()):
        before = run.get('settled', {})
        final = before.get('prState') in ('MERGED', 'CLOSED')
        # settled before alreadyRead existed, when it could only say "try later", or by an older reading of the
        # outcomes: read its threads once more, on the machine that has the repo
        if final and not (run.get('repoRoot') and (stale(run, before) or
                                                   any(is_miss(t) and retry(t) for t in before.get('others', [])))):
            continue
        pr = pr_fn(run['repo'], run)
        if final and not pr:
            continue
        if not pr:
            run['settled'] = {'at': now(), 'prState': 'none'}
            continue
        run['pr'] = pr['number']
        if pr['state'] == 'OPEN' and not include_open:
            continue
        try:
            threads = threads_fn(run['github'], pr['number'])
        except SystemExit as e:  # one failed read must not lose the PRs already read; this one is tried again next time
            print(f"skipped {run['repo']}#{pr['number']}: {e}", file=sys.stderr)
            continue
        ids = {f.get('threadId') for f in run['findings'].values()} - {None}
        mine = [t for t in threads if t.get('ours') or t['id'] in ids]  # older posts carry no marker, only a threadId
        ours = {t.get('fingerprint') or t['id']: t for t in mine}
        spots = [s for f in run['findings'].values() for s in sites_of(f)] + [(t['path'], t['line'] or 0) for t in ours.values()]
        refuted = [s for c in run.get('refuted') or [] for s in sites_of(c)]
        near = lambda t, sites: any(p == t['path'] and abs((t['line'] or 0) - l) <= NEAR for p, l in sites)
        for f in run['findings'].values():
            t = ours.get(f.get('fingerprint')) or next((x for x in mine if x['id'] == f.get('threadId')), None)
            if t:
                f['thread'] = thread_outcome(t)
            f['outcome'] = outcome_of(f)
        others, reviewed, complete = [], False, True
        same = lambda o: (o.get('by'), o.get('path'), o.get('line'), o.get('title'))
        known = {same(o): o for o in before.get('others', [])}
        for t in threads:
            if t in mine:
                continue
            first = (t.get('comments') or [{}])[0]
            others.append({'by': first.get('author'), 'path': t['path'], 'line': t['line'], 'outcome': thread_outcome(t),
                           'title': t.get('title') or title_of(first.get('body')),
                           'nearOurs': near(t, spots), 'nearRefuted': near(t, refuted)})
            was = known.get(same(others[-1]), {})
            if is_miss(others[-1]) and was.get('alreadyRead') is not None:
                others[-1]['alreadyRead'] = was['alreadyRead']  # answered before; the worktree it was read in may be gone
            elif is_miss(others[-1]):
                if reviewed is False:
                    posted = reviews_fn(run['github'], pr['number'])
                    reviewed, complete = (run.get('reviewed') or []) + (posted or []), posted is not None
                o = others[-1]
                seen = already_read(run.get('repoRoot'), t, reviewed, complete=complete)
                if seen == 'later':
                    o['alreadyRead'], o['readTries'] = None, was.get('readTries', 0) + 1
                else:
                    o['alreadyRead'] = seen
        run['settled'] = {'at': before['at'] if final else now(), 'prState': pr['state'], 'url': pr.get('url'), 'others': others,
                          'reading': READING}
        done += 1
    return done


def once(runs):
    """Each review one time. A repo that moved, or a checkout under another name, has its reviews in the ledger under both
    names, read from the same state file: keep the one reviewed last (its state holds the earlier findings too), then the
    settled one. Shared runs carry a digest of the state file's path instead of the path."""
    best = {}
    for i, r in enumerate(runs):
        k = r.get('stateFile') or (r.get('by'), r['state']) if r.get('stateFile') or r.get('state') else i
        rank = (r.get('reviewedAt') or '', r.get('settled', {}).get('prState') in ('MERGED', 'CLOSED'))
        if k not in best or rank > best[k][0]:
            best[k] = (rank, r)
    return [r for _, r in best.values()]


def report(led, since=None):
    runs = [r for r in once(led['runs'].values()) if not since or (r.get('reviewedAt') or '') >= since]
    out = {'reviews': len(runs), 'settled': sum(r.get('settled', {}).get('prState') in ('MERGED', 'CLOSED') for r in runs),
           'outcomes': {}, 'byVersion': {}, 'byFinder': {}, 'bySeverity': {}, 'byReviewer': {}, 'misses': [], 'missesRefuted': 0,
           'missesBy': {}, 'notReadYet': 0, 'readUnknown': 0, 'declined': []}
    def bump(table, name, outcome):
        row = table.setdefault(name or 'unrecorded', {})
        row[outcome] = row.get(outcome, 0) + 1
    for r in runs:
        ver = version_of(r.get('skillVersion')) or 'unrecorded'
        bump(out['byVersion'], ver, 'reviews')
        if r.get('by'):  # only shared runs name their reviewer
            bump(out['byReviewer'], r['by'], 'reviews')
        for f in r['findings'].values():
            o = f.get('outcome') or f['status']
            out['outcomes'][o] = out['outcomes'].get(o, 0) + 1
            bump(out['byVersion'], ver, o)
            if r.get('by'):
                bump(out['byReviewer'], r['by'], o)
            bump(out['bySeverity'], f.get('severity'), o)
            for name in dict.fromkeys(n for x in f.get('finders') or [None] for n in finder_names(x)):
                bump(out['byFinder'], name, o)
            if o == 'declined':
                out['declined'].append(f"{r['repo']}#{r.get('pr')}: {f.get('claim')} ({f.get('statusNote') or 'declined on the thread'})")
        for t in r.get('settled', {}).get('others', []):
            if is_miss(t) and not t.get('alreadyRead'):
                out['notReadYet' if t.get('alreadyRead') is False else 'readUnknown'] += 1
            elif is_miss(t):
                bump(out['byVersion'], ver, 'misses')
                out['missesRefuted'] += bool(t.get('nearRefuted'))
                out['missesBy'][t['by'] or 'unknown'] = out['missesBy'].get(t['by'] or 'unknown', 0) + 1
                mark = ' [a check refuted a candidate here]' if t.get('nearRefuted') else ''
                out['misses'].append(f"{r['repo']}#{r.get('pr')} {t['by']} {t['path']}:{t['line']}{mark}: {t['title']}")
    last = max((n['at'] for n in led['notes']), default='')
    out['settledSinceLastNote'] = sum(r.get('settled', {}).get('at', '') > last and r['settled'].get('prState') in ('MERGED', 'CLOSED') for r in runs)
    out['notes'] = led['notes'][-5:]
    return out


def rate(row):
    """Fixed out of fixed or declined. Findings never posted as a thread have no outcome; they are counted beside it."""
    fixed, declined, unknown = row.get('fixed', 0), row.get('declined', 0), row.get('open', 0)
    out = f"{fixed}/{fixed + declined} fixed" if fixed + declined else 'no outcomes yet'
    return out + (f", {unknown} no outcome" if unknown else '')


def print_report(r):
    o = r['outcomes']
    if r.get('team'):
        t = r['team']
        n = len(r['byReviewer'])
        print(f"Shared results of the {t['profile']} profile, from {n} reviewer{'' if n == 1 else 's'}." + (f" ({t['warning']})" if t.get('warning') else ''))
    print(f"{r['reviews']} reviews, {r['settled']} on merged or closed PRs. Findings: " +
          (', '.join(f'{v} {k}' for k, v in sorted(o.items())) or 'none') + f" ({rate(o)}).")
    tables = (('By reviewer', 'byReviewer'),) if r['byReviewer'] else ()
    for title, key in tables + (('By skill version', 'byVersion'), ('By finder', 'byFinder'), ('By severity', 'bySeverity')):
        print(f'\n{title}:')
        for name, row in sorted(r[key].items()):
            extra = ''.join(f", {row[k]} {k}" for k in ('reviews', 'misses') if row.get(k))
            print(f'  {name}: {rate(row)}{extra}')
    print(f"\nMisses: other reviewers' findings the author fixed, on code a review had already read, nowhere near ours ({len(r['misses'])}, "
          f"{r['missesRefuted']} where a check refuted a candidate):")
    print('\n'.join(f'  {m}' for m in r['misses'][-15:]) or '  none yet')
    if r['missesBy']:
        print('  By the reviewer that raised them: ' + ', '.join(f'{k} {v}' for k, v in sorted(r['missesBy'].items(), key=lambda kv: -kv[1])))
    print(f"  Not counted: {r['notReadYet']} on code no recorded review had read yet, {r['readUnknown']} where that can't be told.")
    print(f"\nOur declined findings, candidates for a Never-flag line ({len(r['declined'])}):")
    print('\n'.join(f'  {d}' for d in r['declined'][-10:]) or '  none yet')
    print(f"\n{r['settledSinceLastNote']} PRs settled since the last recorded change to the skill. At 20, act on this report (SKILL.md, Step 7).")


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else ''
    # Before anything is read or written: `settle --help` once started a real settle.
    known = {'sync': [], 'settle': ['--include-open'], 'report': ['--since', '--json', '--mine'], 'note': []}.get(cmd)
    flags = a[1:2] if cmd == 'note' else a[1:]  # a note's text may hold a dash, but not start with one
    if {'-h', '--help'} & set(a) or known is not None and any(x.startswith('-') and x not in known for x in flags):
        print(__doc__)
        sys.exit(0 if {'-h', '--help'} & set(a) else 2)
    led = load()
    base = json.loads(json.dumps(led))  # as loaded, so save keeps what another command wrote meanwhile
    if cmd in ('sync', 'settle'):
        n = sync(led) if cmd == 'sync' else settle(led, include_open='--include-open' in a)
        save(led, base)
        out = {'synced': n, 'ledger': LEDGER} if cmd == 'sync' else {'settled': n}
        pub = shared.publish(led)
        print(json.dumps({**out, **({'shared': pub} if pub else {})}))
    elif cmd == 'report':
        root = git(os.getcwd(), 'rev-parse', '--show-toplevel')
        p = prof.detect(root).profile if root else None
        team = None
        if p and p.get('sharedResults') and '--mine' not in a:
            team, warning = shared.team(p)
            team['notes'] = led['notes']
            roots = {r['repo']: r['repoRoot'] for r in led['runs'].values() if r.get('repoRoot')}
            for r in team['runs'].values():  # shared runs leave local paths out; this machine's clone reads them
                r.setdefault('repoRoot', roots.get(r['repo']))
            settle(team)  # in memory: PRs that closed since their reviewer last ran settle
        r = report(team or led, a[a.index('--since') + 1] if '--since' in a else None)
        if team:
            r['team'] = {'profile': p['name'], **({'warning': warning} if warning else {})}
        print(json.dumps(r, indent=1)) if '--json' in a else print_report(r)
    elif cmd == 'note' and len(a) > 1:
        led['notes'].append({'at': now(), 'text': a[1]}); save(led, base); print('noted')
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main()
