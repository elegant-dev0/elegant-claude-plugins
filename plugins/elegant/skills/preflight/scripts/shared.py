"""Shared results: a profile with "sharedResults": true keeps every reviewer's results in the profile's own repo.

The profile's folder is then a clone of a repo the team shares. After `ledger.py sync` or `settle`, each of this
reviewer's reviews of the profile's repos is written to <profile>/results/<login>/<repo>/<branch key>.json, then
committed and pushed. A reviewer writes only their own folder, so two people never change the same file, and only
that folder is committed, so a profile edit in progress is never pushed for them; an unpushed commit that changes
anything else stops the push. `ledger.py report`, run in one of the profile's repos, pulls and reports on everyone's files.

The login is the reviewer's GitHub login (`gh api user`), or PREFLIGHT_LOGIN. Local paths stay out of the files; "state"
is a digest of the state file's path, so a review in the ledger under two repo names still counts once in the team's report.
A pull or push that fails (offline, no access, a conflict) is reported, and the commit waits for the next sync.
"""
import glob, hashlib, json, os, re, subprocess

import profile as prof

LOCAL_ONLY = ('stateFile', 'repoRoot')
TIMEOUT = 60  # seconds per git or gh call: a hung credential prompt must not hold up the review


def run(args, cwd=None):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT,
                           env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr or r.stdout).strip()


def git(d, *args):
    return run(['git', '-C', d, *args])


def login():
    if os.environ.get('PREFLIGHT_LOGIN'):
        return os.environ['PREFLIGHT_LOGIN']
    ok, out = run(['gh', 'api', 'user', '-q', '.login'])
    return out if ok and out else None


def sharing():
    return [p for p in prof.load_all() if p.get('sharedResults')]


def belongs(p, run):
    """Is this run's repo one of the profile's, under a name it lists or the one GitHub now has for it? A name another
    profile lists is that profile's: a repo handed over, or a new one with the old name, must not reach this team."""
    slug, repos = (run.get('github') or '').lower(), p.get('repos', {})
    if slug and any((r.get('github') or '').lower() == slug for r in repos.values()):
        return True
    owner = prof.by_slug(slug)
    if owner:
        return owner.profile['name'] == p['name']
    listed = repos.get(run.get('repo'), {}).get('github')
    return bool(slug and listed) and (prof.current_slug(listed) or '').lower() == slug


def safe(name):
    """A file name for name. One that had to change gets a digest of the original, so feat+x and feat_x stay two files."""
    out = re.sub(r'[^\w.@-]+', '_', str(name))
    return out if out == str(name) else f"{out}-{hashlib.sha1(str(name).encode()).hexdigest()[:8]}"


def write(path, text):
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    return True


def push(d, mine):
    """Commit this reviewer's folder, then pull and push. Only the network calls that are needed. A push sends every
    commit the clone has not pushed, so one that changes anything outside that folder stops it: a profile change
    goes through its own PR."""
    if not os.path.isdir(os.path.join(d, '.git')):
        return {'pushed': False, 'error': 'the profile folder is not a git clone'}
    git(d, 'add', '--', mine)
    if not git(d, 'diff', '--cached', '--quiet', '--', mine)[0]:
        ok, msg = git(d, '-c', 'commit.gpgsign=false', 'commit', '-q', '-m',
                      f'Review results from {os.path.basename(mine)}', '--', mine)
        if not ok:
            return {'pushed': False, 'error': f'commit failed: {msg}'}
    ok, ahead = git(d, 'rev-list', '--count', '@{u}..HEAD')
    if ok and ahead == '0':
        return {'pushed': False}
    # What a push would send, two ways. The tree diff from where HEAD left the upstream shows the net change, including
    # one a merge made by dropping the upstream's side. The log shows what each commit touched, so an edit a later
    # commit reverted counts too: the push would still publish it. -c lists a merge's files only where it differs from
    # every parent, so merging the upstream in is not a change. Renames off: a file moved into the folder shows its old path.
    ok2, names = git(d, 'diff', '--name-only', '--no-renames', '@{u}...HEAD')
    ok3, touched = git(d, 'log', '-c', '--format=', '--name-only', '--no-renames', '@{u}..HEAD')
    if not (ok and ok2 and ok3):
        return {'pushed': False, 'error': f'could not tell what a push would send: {ahead if not ok else names if not ok2 else touched}'}
    folder = os.path.relpath(mine, d).replace(os.sep, '/') + '/'
    others = sorted({n for n in (names + '\n' + touched).splitlines() if n and not n.startswith(folder)})
    if others:
        return {'pushed': False, 'error': 'the profile clone has unpushed commits that change ' + ', '.join(others[:5])
                + ': push those through a PR, then the results go with the next sync'}
    ok, msg = git(d, 'pull', '--rebase', '--autostash', '-q')
    if not ok:
        git(d, 'rebase', '--abort')
        return {'pushed': False, 'error': f'pull failed: {msg}'}
    ok, msg = git(d, 'push', '-q')
    return {'pushed': ok} if ok else {'pushed': False, 'error': f'push failed: {msg}'}


def publish(led):
    """Write this reviewer's runs into every profile that shares results, and push them."""
    profiles = sharing()
    if not profiles:
        return {}
    who = login()
    if not who:
        return {p['name']: {'error': 'no GitHub login: run `gh auth login`, or set PREFLIGHT_LOGIN'} for p in profiles}
    out = {}
    for p in profiles:
        mine, written = os.path.join(p['dir'], 'results', safe(who)), 0
        for key, r in led['runs'].items():
            if not belongs(p, r):
                continue
            body = {**{k: v for k, v in r.items() if k not in LOCAL_ONLY}, 'by': who}
            if r.get('stateFile'):
                body['state'] = hashlib.sha1(r['stateFile'].encode()).hexdigest()[:12]
            path = os.path.join(mine, safe(r['repo']), safe(key.split(':', 1)[-1]) + '.json')
            written += write(path, json.dumps(body, indent=1, sort_keys=True) + '\n')
        out[p['name']] = {'written': written, **push(p['dir'], mine)}
    return out


def team(p):
    """Everyone's runs in a sharing profile, after a pull. A failed pull still reports on the files already here."""
    ok, msg = git(p['dir'], 'pull', '--rebase', '--autostash', '-q')
    if not ok:
        git(p['dir'], 'rebase', '--abort')
    runs = {}
    for f in sorted(glob.glob(os.path.join(p['dir'], 'results', '*', '*', '*.json'))):
        try:
            with open(f) as fh:
                r = json.load(fh)
        except (OSError, ValueError):
            continue
        r.setdefault('findings', {})
        runs[os.path.relpath(f, os.path.join(p['dir'], 'results'))[:-5]] = r
    return {'version': 1, 'runs': runs, 'notes': []}, (None if ok else f'pull failed, so this is the copy on this machine: {msg}')
