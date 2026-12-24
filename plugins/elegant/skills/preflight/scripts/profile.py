"""Project profiles: what Preflight knows about a family of repos beyond what each repo says about itself.

Profiles are read from ~/.claude/preflight/profiles/ first, then from the plugin's own profiles/ folder,
so a private profile never has to live in the plugin. A name found in both is taken from the first.
PREFLIGHT_PROFILES (folders joined by the OS path separator) replaces both, for tests.

A profile is a folder <profiles>/<name>/:
- profile.json: its repos (GitHub slug, a list of the slugs it had before under "formerly", folder, generated paths), extra
  generated globs, signal patterns, whether the gate holds `gh pr create` and `git push` to an open PR in its repos, and whether the team shares
  review results through the profile's own repo ("sharedResults", see shared.py);
- repos.md: notes per repo (guidance files, gates, mirrors), under "## <repo>" headings;
- checks.md: extra checks per repo, the same way;
- never-flag.md: what not to report, the same way, plus "## All repos".

Take a slug out of "formerly" once a new repo uses that name and has no entry of its own: a name alone cannot tell a
checkout of the new repo from an old clone of the moved one.

A repo with no profile gets the defaults: guidance from its own rules files (AGENTS.md, CLAUDE.md, CONTRIBUTING, other tools' rules),
generated files from lockfiles and .gitattributes, no sibling repos, and no PR gate.
"""
import functools, glob, json, os, re, subprocess
from collections import namedtuple

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER_PROFILES = os.path.expanduser('~/.claude/preflight/profiles')
BUNDLED_PROFILES = os.path.join(SKILL_DIR, 'profiles')
STATE_DIRS = ('preflight',)  # where reviews keep state in .git

DEFAULT_GENERATED = [r'(^|/)bun\.lockb?$', r'(^|/)package-lock\.json$', r'(^|/)pnpm-lock\.yaml$', r'(^|/)yarn\.lock$',
                     r'(^|/)(Cargo|poetry|Gemfile|composer)\.lock$', r'(^|/)go\.sum$', r'\.snap$', r'\.min\.(js|css)$',
                     r'(^|/)dist/', r'\.generated\.']
DEFAULT_GLOBS = ['**/*.lock', '**/bun.lock', '**/package-lock.json', '**/pnpm-lock.yaml', '**/go.sum', '**/dist/**',
                 '**/*.min.js', '**/*.snap']
DEFAULT_SIGNALS = {
    'security': r'(auth|session|middleware|/api/|routes?/|webhook|fetch|signing|secret|token|cors|redirect|permission|policy|migrations?/|\.env)',
    'data': r'(migrations?/|schema|/db/|models?/|/store)',
    'performance': r'(realtime|stream|worker|queue|hooks/use-|components/.*(list|table|grid|feed))',
    'contracts': r'(specs?/|adrs?/|CHANGELOG\.md$|\.changeset/|/api/|routes?/|openapi|\.proto$|package\.json$|types?\.ts$)',
    'docs': r'(\.mdx?$|README|AGENTS\.md|CLAUDE\.md|CONTRIBUTING)',
    'dependencies': r'(^|/)(package\.json|bun\.lockb?|requirements[^/]*\.txt|pyproject\.toml|go\.mod|Cargo\.toml)$',
    'ci': r'^\.github/',
    'shell': r'\.sh$',
    'client': r'(components/|app/.*\.tsx$|hooks/|pages/)',
}

Match = namedtuple('Match', 'profile repo entry github')


def git(root, *args):
    r = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ''


def slug_of(url):
    m = re.search(r'github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$', url or '')
    return f'{m.group(1)}/{m.group(2)}' if m else None


def profile_dirs():
    env = os.environ.get('PREFLIGHT_PROFILES')
    return [d for d in env.split(os.pathsep) if d] if env else [USER_PROFILES, BUNDLED_PROFILES]


def load_all():
    out, names = [], set()
    for d in profile_dirs():
        for f in sorted(glob.glob(os.path.join(d, '*', 'profile.json'))):
            try:
                with open(f) as fh:
                    p = json.load(fh)
            except (OSError, ValueError):
                continue  # a broken profile is skipped, not fatal: the review falls back to the defaults
            if not isinstance(p, dict) or not isinstance(p.get('repos', {}), dict) \
                    or not all(isinstance(r, dict) for r in p.get('repos', {}).values()):
                continue  # valid JSON of the wrong shape is broken too
            if p.get('name') in names:
                continue
            names.add(p.get('name'))
            p['dir'] = os.path.dirname(f)
            out.append(p)
    return out


def slugs(entry):
    """Every GitHub name a repo has had, in lower case: the one it has now, and those from before a move ("formerly")."""
    old = entry.get('formerly') or []
    return {str(s).lower() for s in [entry.get('github'), *([old] if isinstance(old, str) else old)] if s}


def has_slug(entry, slug):
    return bool(slug) and slug.lower() in slugs(entry)


@functools.lru_cache(maxsize=None)
def current_slug(slug):
    """The name GitHub has for `slug` now: it answers for a renamed or transferred repo with the new one.
    None when it can't say (gh missing or signed out, offline, no such repo)."""
    try:
        r = subprocess.run(['gh', 'api', f'repos/{slug}', '--jq', '.full_name'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def moved(root, slug):
    """The profile repo that `slug`, a name no profile lists, is the new name of. None when there is none.
    GitHub is asked only about a profile repo whose name or folder is this checkout's main folder or the slug's own
    name, so a checkout that looks like no profile's repo costs no call: a renamed repo cloned under its new name is not
    recognized until the profile lists that name. With no root, only the slug's own name counts."""
    if not slug:
        return None
    looks = {slug.split('/')[-1]}
    if root:
        looks.add(os.path.basename(os.path.dirname(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))))
    for p in load_all():
        for name, r in p.get('repos', {}).items():
            if r.get('github') and not has_slug(r, slug) and looks & {name, r.get('folder')} \
                    and (current_slug(r['github']) or '').lower() == slug.lower():
                return Match(p, name, r, slug)
    return None


def detect(root, ask=True):
    """The profile and repo entry for the checkout at root, matched by GitHub slug in any profile, then by name, then
    by asking GitHub whether a profile's repo moved here (not when `ask` is false)."""
    origin = git(root, 'remote', 'get-url', 'origin')
    slug = slug_of(origin)
    from_origin = re.sub(r'\.git$', '', origin.rstrip('/').rsplit('/', 1)[-1]) if origin else ''
    folder = os.path.basename(os.path.abspath(root))
    hit = by_slug(slug)
    if hit:
        return hit
    for p in load_all():
        for name, r in p.get('repos', {}).items():
            if from_origin in (name, r.get('folder')) or (not slug and folder in (name, r.get('folder'))):
                return Match(p, name, r, slug or r.get('github'))
    return (moved(root, slug) if ask else None) or Match(None, from_origin or folder, {}, slug)


def by_slug(slug):
    """The repo with this GitHub name. A repo that has it now wins over one that had it before."""
    hits = [Match(p, name, r, r.get('github') or slug) for p in load_all() for name, r in p.get('repos', {}).items() if has_slug(r, slug)]
    return next((m for m in hits if m.github.lower() == slug.lower()), hits[0] if hits else None)


def gated(match):
    return bool(match and match.profile and match.profile.get('gate'))


def attr_rx(pat):
    """A .gitattributes path pattern as git matches it: with no slash it matches a name at any depth,
    with one it is anchored at the root; * and ? stay inside one folder, ** spans folders.
    Later lines that unset the attribute are not followed."""
    anchored = '/' in pat.rstrip('/')
    pat, out, i = pat.lstrip('/'), '', 0
    while i < len(pat):
        if pat.startswith('**/', i):
            out, i = out + '(?:.*/)?', i + 3
        elif pat.startswith('**', i):
            out, i = out + '.*', i + 2
        elif pat[i] == '*':
            out, i = out + '[^/]*', i + 1
        elif pat[i] == '?':
            out, i = out + '[^/]', i + 1
        elif pat[i] == '[' and pat.find(']', i + 2) > i:
            j = pat.find(']', i + 2)
            body = pat[i + 1:j]
            out, i = out + '[' + ('^' + body[1:] if body[:1] == '!' else body).replace('\\', '\\\\') + ']', j + 1
        else:
            out, i = out + re.escape(pat[i]), i + 1
    return ('^' if anchored else '(^|/)') + out + '$'


def generated_regexes(match, root=None):
    pats = DEFAULT_GENERATED + list(match.entry.get('generated', []))
    if root:  # .gitattributes: path linguist-generated
        try:
            with open(os.path.join(root, '.gitattributes')) as f:
                for line in f:
                    parts = line.split()
                    if len(parts) > 1 and any(a in ('linguist-generated', 'linguist-generated=true') for a in parts[1:]):
                        pats.append(attr_rx(parts[0]))
        except OSError:
            pass
    return [re.compile(p) for p in pats]


def generated_globs(match):
    return DEFAULT_GLOBS + list((match.profile or {}).get('generatedGlobs', []))


def signals(match):
    return {**DEFAULT_SIGNALS, **(match.profile or {}).get('signals', {})}


def siblings(root, match):
    """The profile's other repos that sit next to this checkout, under their folder or their repo name. None without a profile."""
    if not match.profile:
        return []
    parent = os.path.dirname(os.path.abspath(root))
    out = []
    for name, r in match.profile.get('repos', {}).items():
        if name == match.repo:
            continue
        for folder in dict.fromkeys((r.get('folder', name), name)):
            path = os.path.join(parent, folder)
            # .git is a folder in a clone and a file in a linked worktree.
            if os.path.abspath(path) != os.path.abspath(root) and os.path.exists(os.path.join(path, '.git')):
                out.append(path)
                break
    return out


def section(match, filename, *titles):
    """The '## <title>' sections of a profile file, joined, for each title that has one."""
    if not match.profile:
        return ''
    try:
        with open(os.path.join(match.profile['dir'], filename)) as f:
            text = f.read()
    except OSError:
        return ''
    parts, out = re.split(r'(?m)^## ', text), []
    for t in titles:
        hit = next((p for p in parts[1:] if p.split('\n', 1)[0].strip().split(' ', 1)[0] == t), None)
        if hit:
            out.append('### ' + hit.strip())
    return '\n\n'.join(out)


def state_dir(common):
    return os.path.join(common, STATE_DIRS[0])


def state_file(common, key):
    """Where a branch's state is: the new folder first, then the old one."""
    for d in STATE_DIRS:
        f = os.path.join(common, d, f'{key}.json')
        if os.path.exists(f):
            return f
    return os.path.join(common, STATE_DIRS[0], f'{key}.json')
