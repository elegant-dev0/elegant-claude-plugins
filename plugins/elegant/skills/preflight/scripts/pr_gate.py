#!/usr/bin/env python3
"""PreToolUse hook: in the repos of a gated profile (profile.json "gate": true), hold
- `gh pr create` until Preflight has reviewed the commit the PR would propose, and
- `git push` of a branch that has an open PR until Preflight has reviewed the commit being pushed,
so that fix commits are reviewed too. Push mode reviews only what changed since the last review.
A push of a branch with no open PR (the first push, before `gh pr create`) is not held. Other repos are not held, except that
one with the same name or folder as a gated repo can be taken for it, for example while GitHub can't be asked.

Wired by the elegant plugin's hooks/hooks.json as Bash hooks filtered by `"if": "Bash(gh pr create *)"` and
`"Bash(git *)"` (any git command, so `git -c x=y push` reaches it too; the others pass in a few ms). It reads the
hook input on stdin and the review's state file, <git common dir>/preflight/<branch>.json, which Preflight saves on
every run. The command runs (exit 0) when that file's `lastReviewed` is the commit the PR would propose or the
push would send, and the review was of that commit (a `working-tree` review that read uncommitted edits to tracked
files does not count; untracked files alone are fine, since they are never pushed). Otherwise it is blocked (exit 2), and stderr tells the session why. To find an open PR it runs
`gh pr list`, and to tell whether a checkout is a gated repo under a new name, `gh api repos/<listed name>`. `gh pr create --head` is checked at the branch as origin has it now (`git ls-remote`; held when that
cannot be read), and a head in another owner's fork is held. A push to a remote with several gated push URLs is
checked against each. A review limited to named files does not count, nor does one whose `finders` names no finder
(a "fix review" by one agent, or a read by the main thread). The gate reads what the session wrote: it cannot tell
whether that finder ran.
A command that runs `git commit` (or another command that moves the branch) before the push or PR in the same
call is held when the gate would matter: the gate cannot see the commit it will send.

Skip: `PREFLIGHT_SKIP=1 gh pr create ...` or `PREFLIGHT_SKIP=1 git push ...`. A session uses it only when the user asked.
An error inside the gate blocks too, so a broken gate gets noticed; the skip still works then. So does running
out of time: the gate stops itself before the hook's 30 s timeout, which would otherwise let the command run.

Text inside quotes and heredoc bodies is prose, not a command, so it is ignored, except `$( )`
and backticks inside double quotes, which run.

Limits: the command is read best-effort. A `gh pr create` or `git push` inside `bash -c`, `eval`, an alias
or a script, a PR opened through `gh api`, a `cd` into a shell variable, `$( )` inside an unquoted heredoc body,
and the scope of a `cd` inside `( )` are not followed. `git push --all` and `--mirror` are
checked for the current branch only, and the matching refspec `:` is held; `remote.<name>.push` refspecs and `push.default=matching` are not read, and
wildcard refspecs are not checked. A moved repo is recognized by its name or main folder, so a fresh clone under its
new name, or `--repo <new owner>/$VAR`, passes until the profile lists the new name. A refspec written as a shell variable is held: write the branch out.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as prof  # noqa: E402  (which repos are gated comes from the profiles)
from finders import names_a_finder  # noqa: E402

START = r'(?:^|[;&|(\n`]|\$\()\s*'
ASSIGN = r'[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|\'[^\']*\'|[^\s;&|]*)\s+'
GH = re.compile(START + r'(?P<env>(?:' + ASSIGN + r')*)(?:\S*/)?gh\s+pr\s+create\b')
CD = re.compile(START + r'cd\s+(?:"([^"]*)"|\'([^\']*)\'|([^\s;&|)]+))')
GIT_OPT = r'(?:\s+(?:-C\s+(?:"[^"]*"|\'[^\']*\'|[^\s;&|)]+)|-c\s+[^\s;&|)]+|--no-pager|--(?:git-dir|work-tree)=[^\s;&|)]+))'
PUSH = re.compile(START + r'(?P<env>(?:' + ASSIGN + r')*)(?:\S*/)?git(?P<gopts>' + GIT_OPT + r'*)\s+push\b')
GIT_C = re.compile(r'-C\s+(?:"([^"]*)"|\'([^\']*)\'|([^\s;&|)]+))')
SKIP = re.compile(r'(?:^|\s)PREFLIGHT_SKIP=(?:1|"1"|\'1\')\s')
SKIP_HINT = ('Skip the review only if the user asked for that for this PR: rerun the command as '
             '`PREFLIGHT_SKIP=1 gh pr create ...`.')
PUSH_SKIP_HINT = ('Skip the review only if the user asked for that for this push: rerun the command as '
                  '`PREFLIGHT_SKIP=1 git push ...`.')
PUSH_VALUE_OPTS = {'-o', '--push-option', '--receive-pack', '--exec', '--repo'}
# Commands that move or switch the branch: one before a push or PR in the same call changes what is sent.
MOVES = re.compile(START + r'(?:' + ASSIGN + r')*(?:\S*/)?git' + GIT_OPT + r'*\s+(?P<verb>commit|merge|rebase|pull|reset|'
                   r'cherry-pick|revert|am|checkout|switch)\b')
DEADLINE = time.monotonic() + 25  # under the hook's 30 s timeout, which would let the command run


def budget(cap):
    """Seconds a subprocess may take: `cap`, cut to what is left before DEADLINE. Out of time raises, which blocks."""
    left = DEADLINE - time.monotonic()
    if left < 1:
        raise TimeoutError('the gate ran out of time before the hook timeout')
    return min(cap, left)


def prof_git(root, *args):
    """profile.py's git, held to the same deadline: profile.detect() runs it, and a stall there must block, not
    outlast the hook's timeout."""
    r = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True, timeout=budget(10))
    return r.stdout.strip() if r.returncode == 0 else ''


def prof_current_slug(slug):
    """profile.py's current_slug, held to the same deadline. "No such repo" is an answer; any other failure raises, which
    blocks: a checkout that looks like a gated repo under a new name must not pass because GitHub could not be asked."""
    if not prof.gated(prof.by_slug(slug)):
        return None  # nothing to hold, whatever its name is now
    r = subprocess.run(['gh', 'api', f'repos/{slug}', '--jq', '.full_name'], capture_output=True, text=True, timeout=budget(10))
    if r.returncode == 0:
        return r.stdout.strip() or None
    if 'HTTP 404' in r.stderr:
        return None
    raise RuntimeError(f'could not ask GitHub whether {slug} has moved: {r.stderr.strip()[:200]}')


prof.git, prof.current_slug = prof_git, prof_current_slug


def mask_literals(cmd):
    """`cmd` with the text of single-quoted strings, plain double-quoted strings and heredoc
    bodies blanked, at the same length, so prose that mentions gh pr create is not a command.
    A double-quoted string holding `$(` or a backtick is kept: that part runs."""
    out, i, n = list(cmd), 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c == '\\':
            i += 2
        elif c == "'":
            j = cmd.find("'", i + 1)
            if j < 0:
                break
            out[i + 1:j] = ' ' * (j - i - 1)
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and cmd[j] != '"':
                j += 2 if cmd[j] == '\\' else 1
            if j >= n:
                break
            if '$(' not in cmd[i + 1:j] and '`' not in cmd[i + 1:j]:
                out[i + 1:j] = ' ' * (j - i - 1)
            i = j + 1
        elif cmd.startswith('<<', i) and (h := re.match(r'<<-?\s*([\'"]?)([A-Za-z_]\w*)\1', cmd[i:])):
            body = cmd.find('\n', i)
            if body < 0:
                break
            end = re.compile(r'^\s*' + re.escape(h.group(2)) + r'\s*$', re.M).search(cmd, body + 1)
            stop = end.start() if end else n
            out[body + 1:stop] = [ch if ch == '\n' else ' ' for ch in cmd[body + 1:stop]]
            i = stop
        else:
            i += 1
    return ''.join(out)


def git(root, *args):
    r = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True, timeout=budget(10))
    return r.stdout.strip() if r.returncode == 0 else None


def block(msg, what='opening this PR'):
    print(f'Not {what} yet: {msg}', file=sys.stderr)
    sys.exit(2)


def gh_flags(cmd, masked, end):
    """--repo and --head of the gh pr create that ends at `end`, up to the next separator."""
    stop = end + len(re.split(r'[;&|\n]', masked[end:], maxsplit=1)[0])
    rest = cmd[end:stop]
    try:
        toks = shlex.split(rest)
    except ValueError:
        toks = rest.split()
    out = {}
    for i, t in enumerate(toks):
        for name, short, long in (('repo', '-R', '--repo'), ('head', '-H', '--head')):
            if t in (short, long) and i + 1 < len(toks):
                out[name] = toks[i + 1]
            elif t.startswith(long + '='):
                out[name] = t.split('=', 1)[1]
    return out


def directory(cmd, masked, m, cwd):
    """The folder the command at `m` runs in, after the `cd`s before it."""
    where = cwd
    for c in CD.finditer(masked[:m.start()]):
        gi = next(i for i in (1, 2, 3) if c.group(i) is not None)
        d = cmd[c.start(gi):c.end(gi)]
        target = os.path.join(where, os.path.expanduser(os.path.expandvars(d)))
        if d != '-' and os.path.isdir(target):
            where = os.path.normpath(target)
    return where


def last_reviewed(common, key):
    """The state file's lastReviewed for a branch key, and a note when the file could not be read."""
    state_file = prof.state_file(common, key)
    if not os.path.exists(state_file):
        return None, ''
    try:
        with open(state_file) as f:
            state = json.load(f)
    except (OSError, ValueError) as e:
        return None, f'; its state file could not be read ({e})'
    if state.get('named'):  # it read only the files it was given
        return None, (f'; its last review, at {str(state.get("lastReviewed"))[:7]}, covered only named files '
                      f'({", ".join(map(str, state["named"]))[:120]}), not the whole commit. Run a full review, with no FILE arguments')
    if state.get('scope') == 'working-tree' and state.get('modified'):  # it read edits the commit does not hold
        return None, (f'; its last review, at {str(state.get("lastReviewed"))[:7]}, read uncommitted edits to tracked files, '
                      'which do not count for a commit. Commit them and review again, or review with --commits-only')
    if state.get('lastReviewed') and not names_a_finder(state):  # one agent or the main thread, not Preflight's finders
        return None, (f'; its last review, at {str(state["lastReviewed"])[:7]}, names no Preflight finder in `finders`. '
                      'Review again with the finders SKILL.md Step 3 lists, and record the ones that ran')
    return state.get('lastReviewed'), ''


def seen_note(root, last, problem):
    last_full = git(root, 'rev-parse', '--verify', '--quiet', f'{last}^{{commit}}') if last else None
    if last_full:
        return last_full, f'it last reviewed {last_full[:7]}'
    if last:
        return None, f'its last review, {str(last)[:7]}, is not in this repo'
    return None, 'it has not reviewed this branch' + problem


def moved_before(masked, m):
    """The git verb of a command before `m` in the same call that moves or switches the branch, or None."""
    mv = None
    for mv in MOVES.finditer(masked[:m.start()]):
        pass
    return mv.group('verb') if mv else None


def same_repo(a, b):
    """Two GitHub names for one repo: the same name, or one is what GitHub now calls the other."""
    a, b = (a or '').lower(), (b or '').lower()
    return a == b or bool(a and b) and ((prof.current_slug(a) or '').lower() == b or (prof.current_slug(b) or '').lower() == a)


def check(cmd, masked, m, cwd):
    where = directory(cmd, masked, m, cwd)
    flags = gh_flags(cmd, masked, m.end())

    named = None  # the gated repo the command names
    if 'repo' in flags:
        mm = re.match(r'^(?:https?://github\.com/)?([^/\s]+)/([^/\s]+?)(?:\.git)?/?$', flags['repo'])
        if not mm:
            return
        owners = {s.split('/')[0] for p in prof.load_all() if p.get('gate') for r in p.get('repos', {}).values() for s in prof.slugs(r)}
        if re.search(r'[$`]', flags['repo']):
            if re.search(r'[$`]', mm.group(1)) or mm.group(1).lower() in owners:
                block(f'the review gate cannot tell which repo `{flags["repo"]}` is. '
                      'Run gh pr create once per repo, with the repo written out. ' + SKIP_HINT)
            return
        slug = f'{mm.group(1)}/{mm.group(2)}'
        there = git(where, 'rev-parse', '--show-toplevel')
        named = prof.by_slug(slug) or prof.moved(there, slug)
        if not prof.gated(named):
            return  # no profile gates that repo

    root = git(where, 'rev-parse', '--show-toplevel')
    if root is None:
        if named:
            block(f'the review gate found no git checkout at {where}. '
                  f'Run gh pr create from the {named.repo} checkout. ' + SKIP_HINT)
        return  # not a git repo, and no gated repo named
    here = prof.detect(root)
    if named is None:
        if not prof.gated(here):
            return
        named = here
    elif not same_repo(here.github, named.github):
        block(f'the PR is for {named.repo}, but this checkout ({root}) is {here.repo if here.profile else "not one of its repos"}. '
              f'Run gh pr create from the {named.repo} checkout. ' + SKIP_HINT)

    verb = moved_before(masked, m)
    if verb:
        block(f'this command runs `git {verb}` before gh pr create, so the review gate cannot see the commit the PR '
              f'would propose. Run the {verb} as its own command, then gh pr create. ' + SKIP_HINT)
    head = flags.get('head', '')
    owner, _, branch = head.rpartition(':')
    # Its owner may be an old one, but only while GitHub still sends that name here: a former owner can have a fork now.
    if owner and not any(s and s.split('/')[0].lower() == owner.lower() and same_repo(here.github, s)
                         for s in (here.github, named.github, *prof.slugs(named.entry))):
        block(f'the PR head is in {owner}\'s fork, which the review gate cannot read. ' + SKIP_HINT)
    if branch:
        # gh does not push with --head: the PR proposes the branch as origin has it now, not a local tracking ref.
        r = subprocess.run(['git', '-C', root, 'ls-remote', 'origin', f'refs/heads/{branch}'], capture_output=True,
                           text=True, timeout=budget(15), env=dict(os.environ, GIT_TERMINAL_PROMPT='0'))
        if r.returncode != 0:
            block(f'the review gate could not read branch {branch} on origin ({(r.stderr or "").strip()[:200]}), '
                  'so it cannot tell which commit the PR would propose. ' + SKIP_HINT)
        commit = (r.stdout.split() or [None])[0]
        if not commit:
            block(f'the review gate cannot find branch {branch} on origin. Push it first. ' + SKIP_HINT)
    else:
        branch = git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD')
        commit = git(root, 'rev-parse', 'HEAD')

    # The same name scope.py gives the state file.
    key = re.sub(r'[^A-Za-z0-9._-]+', '_', branch or f'detached-{commit[:12]}')
    common = git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    last, problem = last_reviewed(common, key)
    last_full, seen = seen_note(root, last, problem)
    if last_full == commit:
        return
    block(f'Preflight has not reviewed {named.repo} {branch or "(detached HEAD)"} at {commit[:7]} ({seen}). '
          'Run /elegant:preflight on this branch, then run this command again. ' + SKIP_HINT)


def push_args(cmd, masked, end):
    """The flags and positional arguments of the git push that ends at `end`, up to the next separator."""
    stop = end + len(re.split(r'[;&|\n)`]', masked[end:], maxsplit=1)[0])
    try:
        toks = shlex.split(cmd[end:stop])
    except ValueError:
        toks = cmd[end:stop].split()
    flags, pos, repo, i = set(), [], None, 0
    while i < len(toks):
        t = toks[i]
        if t == '--repo' and i + 1 < len(toks) or t.startswith('--repo='):
            repo = toks[i + 1] if t == '--repo' else t.split('=', 1)[1]
        if t == '--':
            pos.extend(toks[i + 1:])
            break
        if re.match(r'^\d*[<>]', t):  # a redirect, and its target when it stands apart
            i += 2 if re.fullmatch(r'\d*(?:>>?|<)', t) else 1
            continue
        if t in PUSH_VALUE_OPTS:
            i += 2
            continue
        if t.startswith('--repo='):
            i += 1
            continue
        if t.startswith('--'):
            flags.add(t.split('=', 1)[0])
        elif t.startswith('-') and len(t) > 1:
            flags.update('-' + ch for ch in t[1:])  # -uf is -u and -f
        else:
            pos.append(t)
        i += 1
    return flags, pos, repo


def open_pr(slug, branch):
    """The open PR whose head is `branch` in `slug` itself (not a fork), or None."""
    r = subprocess.run(['gh', 'pr', 'list', '--repo', slug, '--head', branch, '--state', 'open',
                        '--json', 'number,headRefOid,isCrossRepository'], capture_output=True, text=True, timeout=budget(20))
    if r.returncode != 0:
        raise RuntimeError(f'gh pr list failed: {(r.stderr or r.stdout).strip()[:200]}')
    prs = [p for p in json.loads(r.stdout or '[]') if not p.get('isCrossRepository')]
    return prs[0] if prs else None


def short_branch(ref):
    return ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref


def check_push(cmd, masked, m, cwd):
    where = directory(cmd, masked, m, cwd)
    g0 = m.start('gopts')
    for c in GIT_C.finditer(masked[g0:m.end('gopts')]):
        gi = next(i for i in (1, 2, 3) if c.group(i) is not None)
        d = cmd[g0 + c.start(gi):g0 + c.end(gi)]
        where = os.path.normpath(os.path.join(where, os.path.expanduser(os.path.expandvars(d))))
    root = git(where, 'rev-parse', '--show-toplevel')
    if root is None:
        return  # not a git checkout: git push fails on its own
    flags, pos, repo = push_args(cmd, masked, m.end())
    if flags & {'-n', '--dry-run', '-d', '--delete'}:
        return
    current = git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD')

    # The remote: as named, or the one git push picks for the current branch.
    remote = pos[0] if pos else repo  # a positional repository wins over --repo, as in git
    if remote is None:
        remote = next((r for r in ((current and git(root, 'config', f'branch.{current}.pushRemote')),
                                   git(root, 'config', 'remote.pushDefault'),
                                   (current and git(root, 'config', f'branch.{current}.remote'))) if r), 'origin')
    origin = git(root, 'remote', 'get-url', '--push', 'origin')
    targets = {}  # every gated repo the push reaches: a remote can have several push URLs
    for url in (git(root, 'remote', 'get-url', '--push', '--all', remote) or remote).splitlines():  # where git sends it
        slug = prof.slug_of(url)
        target = (prof.by_slug(slug) or prof.moved(root, slug)) if slug else (prof.detect(root) if url == origin else None)
        if prof.gated(target) and target.github:
            targets.setdefault(target.github.lower(), target)
    if not targets:
        return

    # What is pushed: (state key, commit, remote branch) for each refspec.
    items = []
    refspecs = pos[1:]
    if not refspecs:
        if flags & {'--tags'} and not flags & {'--all', '--mirror'}:
            return  # tags only
        if not current:
            return  # detached HEAD with no refspec: git push refuses on its own
        pushed = git(root, 'rev-parse', '--symbolic-full-name', '@{push}') or ''
        dst = pushed.split('/', 3)[3] if pushed.startswith('refs/remotes/') and pushed.count('/') >= 3 else current
        items.append((current, git(root, 'rev-parse', 'HEAD'), dst))
    for r in refspecs:
        r = r.lstrip('+')
        if r == ':':  # matching: every branch that exists on both sides, which the gate cannot list
            block('`:` pushes every branch that also exists on the remote, and the review gate checks one branch '
                  'at a time. Name the branch: `git push <remote> <branch>`. ' + PUSH_SKIP_HINT, what='pushing')
        if not r or r.startswith(':'):
            continue  # a delete
        src, _, dst = r.partition(':')
        if src in ('HEAD', '@'):
            key, commit = current, git(root, 'rev-parse', 'HEAD')
            dst = dst or current
        else:
            name = short_branch(src)
            if src.startswith('refs/tags/') or (not src.startswith('refs/heads/') and
                                                git(root, 'rev-parse', '--verify', '--quiet', f'refs/tags/{name}')):
                continue  # a tag
            commit = git(root, 'rev-parse', '--verify', '--quiet', f'{src}^{{commit}}')
            if not commit and re.search(r'[$`]', src):
                block(f'the review gate cannot tell which branch `{src}` is. Write the branch name out in the push. '
                      + PUSH_SKIP_HINT, what='pushing')
            if not commit:
                continue  # git push refuses an unknown ref on its own
            key = name if git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{name}') else None
            dst = dst or name
        dst = short_branch(dst or '')
        if dst and not dst.startswith('refs/'):
            items.append((key or dst, commit, dst))

    common = git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    verb = moved_before(masked, m)
    for target, (key_branch, commit, dst) in ((t, i) for t in targets.values() for i in items):
        pr = open_pr(target.github, dst)
        if pr and verb:
            block(f'{target.repo} {dst} has an open PR (#{pr.get("number")}), and this command runs `git {verb}` before '
                  'the push, so the review gate cannot see the commit it sends. Run the '
                  f'{verb} as its own command, then the push. ' + PUSH_SKIP_HINT, what='pushing')
        if not pr or (pr.get('headRefOid') or '') == commit:
            continue  # no open PR yet, or nothing new to push
        key = re.sub(r'[^A-Za-z0-9._-]+', '_', key_branch)
        last, problem = last_reviewed(common, key)
        last_full, seen = seen_note(root, last, problem)
        if last_full == commit:
            continue
        block(f'{target.repo} {dst} has an open PR (#{pr.get("number")}), and Preflight has not reviewed {commit[:7]}, '
              f'the commit this push sends ({seen}). Run /elegant:preflight on this branch: push mode reviews only '
              'what changed since the last review that counts. Then run this command again. ' + PUSH_SKIP_HINT, what='pushing')


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError as e:
        print(f'Preflight gate: could not read the hook input ({e}); the command was not checked.',
              file=sys.stderr)
        sys.exit(1)
    cmd = (data.get('tool_input') or {}).get('command') or ''
    try:
        masked = mask_literals(cmd)
    except Exception:  # unmasked is stricter, never looser
        masked = cmd
    hits = sorted([(m.start(), 'pr', m) for m in GH.finditer(masked)] +
                  [(m.start(), 'push', m) for m in PUSH.finditer(masked)], key=lambda h: h[0])
    skipped = []
    for _, kind, m in hits:
        if SKIP.search(cmd[m.start('env'):m.end('env')]):
            skipped.append('this PR' if kind == 'pr' else 'this push')
            continue
        try:
            (check if kind == 'pr' else check_push)(cmd, masked, m, data.get('cwd') or os.getcwd())
        except Exception as e:  # fail closed: a broken gate must not pass PRs or pushes silently
            block(f'the review gate itself failed ({type(e).__name__}: {e}). Tell the user. '
                  + (SKIP_HINT if kind == 'pr' else PUSH_SKIP_HINT), what='opening this PR' if kind == 'pr' else 'pushing')
    if skipped:
        print(json.dumps({'systemMessage': f'Preflight gate skipped for {" and ".join(dict.fromkeys(skipped))} (PREFLIGHT_SKIP=1).'}))


if __name__ == '__main__':
    main()
