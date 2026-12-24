#!/usr/bin/env python3
"""Tests for pr_gate.py. Builds fake repos in a temp folder; touches no real repo, and puts a fake `gh` first
on PATH, so no test reaches the network.

Usage: python3 test_pr_gate.py [path/to/pr_gate.py]
"""
import json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, 'pr_gate.py')
PY = sys.executable
os.environ['PREFLIGHT_PROFILES'] = os.path.join(os.path.dirname(HERE), 'profiles')  # bundled only: the example gates acme/*
T = os.path.join(tempfile.mkdtemp(prefix='pr-gate-test-'), 'w')
BIN = os.path.join(os.path.dirname(T), 'bin')
ORIGIN = os.path.join(T, 'remotes', 'acme', 'web.git')  # a bare repo: what `git ls-remote origin` reads
FAKE_GH = f'''#!{PY}
import json, os, sys
if os.environ.get('FAKE_GH_FAIL'):
    sys.stderr.write('fake gh: offline\\n'); sys.exit(1)
if sys.argv[1:3] == ['pr', 'list']:
    by_repo = os.environ.get('FAKE_GH_PRS_BY_REPO')
    if by_repo:
        print(json.loads(by_repo).get(sys.argv[sys.argv.index('--repo') + 1], '[]')); sys.exit(0)
    print(os.environ.get('FAKE_GH_PRS', '[]')); sys.exit(0)
if sys.argv[1] == 'api' and sys.argv[2] == 'repos/acme/web' and os.environ.get('FAKE_GH_MOVED'):
    print(os.environ['FAKE_GH_MOVED']); sys.exit(0)
if sys.argv[1] == 'api':
    sys.stderr.write('gh: Not Found (HTTP 404)\\n'); sys.exit(1)
sys.stderr.write('fake gh: unexpected call\\n'); sys.exit(1)
'''


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def g(repo, *args):
    return sh('git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', *args, cwd=repo)


def setup():
    shutil.rmtree(T, ignore_errors=True)
    os.makedirs(T)
    app, other = os.path.join(T, 'app'), os.path.join(T, 'other')
    for repo, origin in ((app, ORIGIN),
                         (other, 'https://github.com/someone/other.git')):
        os.makedirs(repo)
        g(repo, 'init', '-q', '-b', 'main')
        g(repo, 'remote', 'add', 'origin', origin)
        g(repo, 'commit', '-q', '--allow-empty', '-m', 'one')
    g(app, 'checkout', '-q', '-b', 'claude/test-gate')
    g(app, 'commit', '-q', '--allow-empty', '-m', 'two')
    g(app, 'branch', 'claude/other-branch')
    os.makedirs(ORIGIN)
    g(ORIGIN, 'init', '-q', '--bare')
    g(app, 'push', '-q', ORIGIN, 'main', 'claude/test-gate', 'claude/other-branch')
    os.makedirs(os.path.join(T, 'notgit'))
    os.makedirs(BIN, exist_ok=True)
    with open(os.path.join(BIN, 'gh'), 'w') as f:
        f.write(FAKE_GH)
    os.chmod(os.path.join(BIN, 'gh'), 0o755)
    return app, other


def state(repo, key, last=None, raw=None, folder='preflight'):
    d = os.path.join(sh('git', 'rev-parse', '--path-format=absolute', '--git-common-dir', cwd=repo), folder)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f'{key}.json')
    if last is None and raw is None:
        if os.path.exists(p):
            os.remove(p)
        return
    with open(p, 'w') as f:
        f.write(raw if raw is not None else json.dumps({'lastReviewed': last, 'finders': ['General']}))


def run(cwd, command, env=None, raw_input=None, prs=None):
    """prs: the JSON the fake `gh pr list` prints ('[]' by default), or 'fail' to make gh fail."""
    inp = raw_input if raw_input is not None else json.dumps(
        {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'cwd': cwd, 'tool_input': {'command': command}})
    if env is None:
        env = dict(os.environ, PATH=BIN + os.pathsep + os.environ.get('PATH', ''))
        env.pop('FAKE_GH_FAIL', None)
        if prs == 'fail':
            env['FAKE_GH_FAIL'] = '1'
        elif isinstance(prs, dict):
            env['FAKE_GH_PRS_BY_REPO'] = json.dumps(prs)
        else:
            env['FAKE_GH_PRS'] = prs or '[]'
    r = subprocess.run([PY, GATE], input=inp, capture_output=True, text=True, env=env)
    return r.returncode, (r.stderr + r.stdout).strip()


def main():
    app, other = setup()
    notgit = os.path.join(T, 'notgit')
    head = g(app, 'rev-parse', 'HEAD')
    prev = g(app, 'rev-parse', 'HEAD~1')
    key = 'claude_test-gate'
    cases = []

    def case(name, expect_code, cwd, command, contains='', prep=None, env=None, raw_input=None, prs=None):
        cases.append((name, expect_code, cwd, command, contains, prep, env, raw_input, prs))

    def pr_at(sha, cross=False):
        return json.dumps([{'number': 7, 'headRefOid': sha, 'isCrossRepository': cross}])

    case('not a gh command', 0, app, 'ls -la')
    case('quoted text is not a command', 0, app, 'echo "gh pr create --title x"')
    case('other owner repo', 0, other, 'gh pr create --title x')
    case('not a git repo', 0, notgit, 'gh pr create --title x')
    case('gated repo, no state', 2, app, 'gh pr create --title x', 'has not reviewed this branch',
         prep=lambda: state(app, key))
    case('reviewed at head', 0, app, 'gh pr create --title x', prep=lambda: state(app, key, head))
    case('reviewed at a short sha', 0, app, 'gh pr create --title x', prep=lambda: state(app, key, head[:7]))
    case('reviewed an older commit', 2, app, 'gh pr create --title x', f'last reviewed {prev[:7]}',
         prep=lambda: state(app, key, prev))
    case('corrupt state file', 2, app, 'gh pr create --title x', 'could not be read',
         prep=lambda: state(app, key, raw='{not json'))
    case('unknown last sha', 2, app, 'gh pr create --title x', 'is not in this repo',
         prep=lambda: state(app, key, 'deadbeefdeadbeef'))
    case('skip prefix', 0, app, 'PREFLIGHT_SKIP=1 gh pr create --title x', 'gate skipped',
         prep=lambda: state(app, key))
    case('skip prefix after push', 0, app, 'git push -u origin x && PREFLIGHT_SKIP=1 gh pr create', 'gate skipped')
    case('skip on another command does not count', 2, app, 'PREFLIGHT_SKIP=1 git push && gh pr create',
         'has not reviewed')
    case('cd into a gated repo', 2, other, f'cd {app} && gh pr create --title x', 'has not reviewed')
    case('cd into another repo', 0, app, f'cd {other} && gh pr create --title x')
    case('cd into a missing dir falls back to cwd', 2, app, 'cd "$SOMEWHERE" && gh pr create', 'has not reviewed')
    case('--repo names a gated repo from a foreign checkout', 2, other, 'gh pr create --repo acme/web',
         'Run gh pr create from the acme-web checkout')
    case('--repo with a shell variable', 2, app, 'gh pr create --repo acme/$r --title x', 'cannot tell which repo')
    case('--repo= form, other owner', 0, app, 'gh pr create --repo=someone/else')
    case('--repo another repo of a gated owner', 0, app, 'gh pr create -R acme/not-a-gated-repo')
    case('--head reviewed branch', 0, app, 'gh pr create --head claude/other-branch',
         prep=lambda: state(app, 'claude_other-branch', g(app, 'rev-parse', 'claude/other-branch')))
    case('--head owner:branch form, unreviewed', 2, app, 'gh pr create -H acme:claude/other-branch', 'has not reviewed',
         prep=lambda: state(app, 'claude_other-branch'))
    case('--head in another owner\'s fork is held', 2, app, 'gh pr create -H someone:claude/other-branch', 'someone\'s fork',
         prep=lambda: state(app, 'claude_other-branch', g(app, 'rev-parse', 'claude/other-branch')))
    case('--head missing branch', 2, app, 'gh pr create --head nope/nope', 'cannot find branch')
    case('gh by absolute path', 2, app, '/opt/homebrew/bin/gh pr create --title x', 'has not reviewed')
    case('$( ) substitution', 2, app, 'url=$(gh pr create --title x)', 'has not reviewed')
    case('prose in single quotes', 0, app, "printf '%s\\n' 'run `gh pr create` later' >> notes.md")
    case('heredoc body', 0, app, "cat <<'EOF' > notes.md\ngh pr create --title x\nEOF")
    case('double-quoted prose', 0, app, 'git commit -m "fix it; gh pr create next"')
    case('real command after quoted prose', 2, app, "echo 'gh pr create'; gh pr create --title x", 'has not reviewed')
    case('$( ) inside double quotes runs', 2, app, 'echo "$(gh pr create --title x)"', 'has not reviewed')
    case('skip with a quoted value', 0, app, 'PREFLIGHT_SKIP="1" gh pr create', 'gate skipped')
    case('the new skip name', 0, app, 'PREFLIGHT_SKIP=1 gh pr create --title x', 'gate skipped', prep=lambda: state(app, key))
    case('reviewed at head, new state folder', 0, app, 'gh pr create --title x',
         prep=lambda: (state(app, key), state(app, key, head, folder='preflight')))
    case('an older review in the new folder still blocks', 2, app, 'gh pr create --title x', f'last reviewed {prev[:7]}',
         prep=lambda: state(app, key, prev, folder='preflight'))
    case('a variable in another owner\'s repo passes', 0, app, 'gh pr create --repo someone/$x --title y',
         prep=lambda: state(app, key, folder='preflight'))
    case('quoted cd target', 2, other, f'cd "{app}" && gh pr create', 'has not reviewed')
    case('quoted title with a semicolon', 0, app, 'gh pr create --title "a; b" --head claude/other-branch',
         prep=lambda: state(app, 'claude_other-branch', g(app, 'rev-parse', 'claude/other-branch')))
    case('--head checks origin\'s copy, not a reviewed local branch', 2, app, 'gh pr create --head claude/other-branch',
         f'at {prev[:7]}', prep=lambda: (state(app, 'claude_other-branch', g(app, 'rev-parse', 'claude/other-branch')),
                                         g(app, 'push', '-qf', ORIGIN, f'{prev}:refs/heads/claude/other-branch')))
    tip = g(app, 'rev-parse', 'claude/other-branch')
    ahead = g(app, 'commit-tree', f'{tip}^{{tree}}', '-p', tip, '-m', 'three')
    case('--head reads origin now, not a stale tracking ref', 2, app, 'gh pr create --head claude/other-branch',
         f'at {ahead[:7]}', prep=lambda: (state(app, 'claude_other-branch', tip),
                                          g(app, 'update-ref', 'refs/remotes/origin/claude/other-branch', tip),
                                          g(app, 'push', '-qf', ORIGIN, f'{ahead}:refs/heads/claude/other-branch')))
    case('--head: origin cannot be read, so it is held', 2, app, 'gh pr create --head claude/other-branch',
         'could not read branch claude/other-branch on origin',
         prep=lambda: g(app, 'remote', 'set-url', 'origin', os.path.join(T, 'remotes', 'acme', 'gone', 'web.git')))
    case('a review that read uncommitted edits does not count', 2, app, 'gh pr create --title x', 'uncommitted edits',
         prep=lambda: (g(app, 'remote', 'set-url', 'origin', ORIGIN),
                       g(app, 'update-ref', '-d', 'refs/remotes/origin/claude/other-branch'),
                       state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['General'], 'scope': 'working-tree', 'modified': ['a.ts']}))))
    case('a review that saw only untracked files counts', 0, app, 'gh pr create --title x',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['General'], 'scope': 'working-tree', 'modified': []})))
    case('a review limited to named files does not count', 2, app, 'gh pr create --title x', 'covered only named files',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['General'], 'scope': 'committed', 'named': ['lib/a.ts']})))
    for label, found in (('one agent', ['Fix review']), ('an agent type', ['general-purpose agent']), ('a loose label', ['Security check', 'General review']), ('the main thread', ['main thread']), ('nobody', []), ('null', None)):
        case(f'a review by {label} does not count', 2, app, 'gh pr create --title x', 'names no Preflight finder',
             prep=lambda found=found: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': found})))
    case('a review with no finders field does not count', 2, app, 'gh pr create --title x', 'names no Preflight finder',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head})))
    case('a fix review holds a push to an open PR', 2, app, 'git push', 'names no Preflight finder', prs=pr_at(prev),
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['Fix review']})))
    for label in ('Contracts (auth)', 'Hunks 2', 'General finder', 'Performance and quality'):
        case(f'a review by {label} counts', 0, app, 'gh pr create --title x',
             prep=lambda label=label: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': [label]})))
    case('a labelled finder counts', 0, app, 'gh pr create --title x',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['Fix review', 'contracts+security']})))
    case('an empty named list counts', 0, app, 'gh pr create --title x',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['General'], 'scope': 'committed', 'named': []})))
    case('a committed review counts', 0, app, 'gh pr create --title x',
         prep=lambda: state(app, key, raw=json.dumps({'lastReviewed': head, 'finders': ['General'], 'scope': 'committed'})))
    case('commit then gh pr create in one call, reviewed head', 2, app, 'git commit -qam fix && gh pr create',
         'runs `git commit` before gh pr create', prep=lambda: state(app, key, head))
    case('bad hook input', 1, app, '', 'could not read the hook input', raw_input='not json')
    case('gate error fails closed', 2, app, 'gh pr create --title x', 'gate itself failed',
         env={'PATH': '/nonexistent', 'HOME': os.environ.get('HOME', ''), 'PREFLIGHT_PROFILES': os.environ['PREFLIGHT_PROFILES']})
    case('skip still works when the gate errors', 0, app, 'PREFLIGHT_SKIP=1 gh pr create', 'gate skipped',
         env={'PATH': '/nonexistent', 'HOME': os.environ.get('HOME', ''), 'PREFLIGHT_PROFILES': os.environ['PREFLIGHT_PROFILES']})

    # git push: held only when the branch has an open PR and the pushed commit is unreviewed.
    other_tip = g(app, 'rev-parse', 'claude/other-branch')
    unreviewed = lambda: (state(app, key), state(app, key, folder='preflight'))
    case('push, no open PR', 0, app, 'git push -u origin claude/test-gate', prep=unreviewed)
    case('push, open PR, unreviewed', 2, app, 'git push', 'has an open PR (#7)', prep=unreviewed, prs=pr_at(prev))
    case('push, open PR, reviewed at head', 0, app, 'git push',
         prep=lambda: (unreviewed(), state(app, key, head, folder='preflight')), prs=pr_at(prev))
    case('push, open PR, an older review', 2, app, 'git push', f'last reviewed {prev[:7]}',
         prep=lambda: state(app, key, prev, folder='preflight'), prs=pr_at(prev))
    case('push, nothing new on the PR', 0, app, 'git push', prep=unreviewed, prs=pr_at(head))
    case('push HEAD by refspec', 2, app, 'git push origin HEAD', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('push HEAD:branch', 2, app, 'git push origin HEAD:claude/test-gate', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('push with force and set-upstream flags', 2, app, 'git push -uf origin claude/test-gate', 'has an open PR',
         prep=unreviewed, prs=pr_at(prev))
    case('push another branch, reviewed', 0, app, 'git push origin claude/other-branch',
         prep=lambda: state(app, 'claude_other-branch', other_tip, folder='preflight'), prs=pr_at(prev))
    case('push another branch, unreviewed', 2, app, 'git push origin claude/other-branch', 'claude/other-branch has an open PR',
         prep=lambda: (state(app, 'claude_other-branch'), state(app, 'claude_other-branch', folder='preflight')), prs=pr_at(prev))
    case('git -C into a gated repo', 2, other, f'git -C {app} push', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('quoted git -C target', 2, other, f'git -C "{app}" push origin HEAD', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('cd then push', 2, other, f'cd {app} && git push', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('push after commit in one command', 2, app, 'git commit -qm "fix: x; then git push" && git push',
         'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('push with a redirect', 2, app, 'git push 2>&1 | tail -3', 'has an open PR', prep=unreviewed, prs=pr_at(prev))
    case('push from another owner\'s repo never asks gh', 0, other, 'git push origin main', prs='fail')
    case('quoted git push is prose', 0, app, 'git commit -m "then git push"', prs='fail')
    case('push --delete', 0, app, 'git push origin --delete claude/test-gate', prs='fail')
    case('push a delete refspec', 0, app, 'git push origin :claude/test-gate', prs='fail')
    case('push --dry-run', 0, app, 'git push -n', prs='fail')
    case('push --tags', 0, app, 'git push --tags', prs='fail')
    case('a fork\'s PR on the same branch name', 0, app, 'git push', prep=unreviewed, prs=pr_at(prev, cross=True))
    case('skip the push', 0, app, 'PREFLIGHT_SKIP=1 git push', 'gate skipped for this push', prep=unreviewed, prs=pr_at(prev))
    case('gh fails: the push is held', 2, app, 'git push', 'gate itself failed', prep=unreviewed, prs='fail')
    reviewed = lambda: (unreviewed(), state(app, key, head, folder='preflight'))
    # other's main can equal app's first commit (same tree, same second), so its PR head is a made-up sha.
    case('commit then push in one call, reviewed head', 2, app, 'git add -A && git commit -qm fix && git push',
         'runs `git commit` before the push', prep=reviewed, prs=pr_at(prev))
    case('commit then push, no open PR', 0, app, 'git commit -qm fix && git push -u origin claude/test-gate', prep=reviewed)
    case('git -c option before push', 2, app, 'git -c advice.pushUpdateRejected=false push origin HEAD', 'has an open PR',
         prep=unreviewed, prs=pr_at(prev))
    case('push --repo= names a gated remote', 2, other, 'git push --repo=pub', 'has an open PR',
         prep=lambda: g(other, 'config', 'remote.pub.url', 'https://github.com/acme/web.git'), prs=pr_at('f' * 40))
    case('push --repo names a gated remote', 2, other, 'git push --repo pub', 'has an open PR', prs=pr_at('f' * 40))
    case('a positional remote wins over --repo', 0, other, 'git push --repo=pub origin main', prs='fail')
    case('push to a gated pushurl', 2, other, 'git push alt main', 'has an open PR',
         prep=lambda: (g(other, 'config', 'remote.alt.url', 'https://github.com/someone/alt.git'),
                       g(other, 'config', 'remote.alt.pushurl', 'https://github.com/acme/web.git')), prs=pr_at('f' * 40))
    case('the matching refspec is held: name the branch', 2, app, 'git push origin :', 'Name the branch',
         prep=unreviewed, prs='fail')
    case('every gated push URL is checked, not just the first', 2, other, 'git push both main', 'acme-api main has an open PR',
         prep=lambda: (g(other, 'config', 'remote.both.url', 'https://github.com/acme/web.git'),
                       g(other, 'config', '--add', 'remote.both.pushurl', 'https://github.com/acme/web.git'),
                       g(other, 'config', '--add', 'remote.both.pushurl', 'https://github.com/acme/api.git')),
         prs={'acme/api': pr_at('f' * 40)})
    case('a refspec in a shell variable is held', 2, app, 'b=claude/test-gate; git push origin "$b"', 'cannot tell which branch',
         prep=unreviewed, prs=pr_at(prev))
    case('an explicit refs/heads source beside a same-named tag', 2, app,
         'git push origin refs/heads/claude/test-gate:refs/heads/claude/test-gate', 'has an open PR',
         prep=lambda: (unreviewed(), g(app, 'tag', '-f', 'claude/test-gate')), prs=pr_at(prev))
    case('push and PR in one command, both unreviewed', 2, app, 'git push -u origin claude/test-gate && gh pr create',
         'Not opening this PR yet', prep=lambda: (unreviewed(), g(app, 'tag', '-d', 'claude/test-gate')))


    # The gated repo acme/web, moved to neworg/site: the profile still has the old name.
    site = os.path.join(T, 'web')
    os.makedirs(site)
    g(site, 'init', '-q', '-b', 'feat')
    bare = os.path.join(T, 'github.com', 'neworg', 'site.git')  # reads as GitHub's address, and `git ls-remote` stays local
    os.makedirs(bare)
    g(bare, 'init', '-q', '--bare')
    g(site, 'remote', 'add', 'origin', bare)
    g(site, 'commit', '-q', '--allow-empty', '-m', 'one')
    with_gh = dict(os.environ, PATH=BIN + os.pathsep + os.environ.get('PATH', ''), FAKE_GH_PRS=pr_at('f' * 40))
    now_site = dict(with_gh, FAKE_GH_MOVED='neworg/site')
    case('a moved repo is still gated', 2, site, 'gh pr create --title x', 'has not reviewed acme-web', env=now_site)
    case('a moved repo named with --repo too', 2, site, 'gh pr create --repo neworg/site', 'has not reviewed acme-web', env=now_site)
    # The checkout and the command can use different names for it, and the reviewed commit still passes.
    old_web = os.path.join(T, 'old', 'web')
    os.makedirs(old_web)
    g(old_web, 'init', '-q', '-b', 'feat')
    g(old_web, 'remote', 'add', 'origin', 'https://github.com/acme/web.git')
    g(old_web, 'commit', '-q', '--allow-empty', '-m', 'one')
    unmark = lambda: (state(site, 'feat'), state(old_web, 'feat'))
    for d, name in ((site, 'acme/web'), (old_web, 'neworg/site')):
        case(f'reviewed, and --repo has the other name ({name})', 0, d, f'gh pr create --repo {name}', env=now_site, prep=lambda d=d: state(d, 'feat', g(d, 'rev-parse', 'HEAD')))
    fork = os.path.join(T, 'forked', 'web')
    os.makedirs(fork)
    g(fork, 'init', '-q', '-b', 'feat')
    g(fork, 'remote', 'add', 'origin', 'https://github.com/someone/web.git')
    case('a fork of the gated repo is still another repo', 2, fork, 'gh pr create --repo acme/web', 'but this checkout', env=now_site)
    case('a head named with the old owner is not a fork', 2, site, 'gh pr create --head acme:nope', 'cannot find branch nope on origin', env=now_site)
    case("the old owner's own fork is", 2, site, 'gh pr create --head acme:nope', "acme's fork", env=dict(with_gh, FAKE_GH_MOVED='acme/web', PREFLIGHT_PROFILES=os.path.join(T, 'moved-profiles')))
    listed = os.path.join(T, 'moved-profiles', 'p')
    os.makedirs(listed)
    with open(os.path.join(listed, 'profile.json'), 'w') as f:
        json.dump({'name': 'p', 'gate': True, 'repos': {'site': {'github': 'neworg/site', 'formerly': ['acme/web']}}}, f)
    case('the old owner with the repo in a variable is held too', 2, site, 'gh pr create --repo acme/$R', 'cannot tell which repo',
         env=dict(with_gh, PREFLIGHT_PROFILES=os.path.dirname(listed)))
    case('a moved repo named outside any checkout', 2, notgit, 'gh pr create --repo neworg/web --head feat', 'found no git checkout',
         env=dict(with_gh, FAKE_GH_MOVED='neworg/web'))
    case('a push to a moved repo too', 2, site, 'git push origin feat', 'has an open PR', env=now_site, prep=unmark)
    case('a repo that only shares the folder name is let through', 0, site, 'gh pr create --title x', env=dict(with_gh, FAKE_GH_MOVED='acme/web'))
    case('GitHub cannot be asked whether it moved: held', 2, site, 'gh pr create --title x', 'could not ask GitHub',
         env=dict(with_gh, FAKE_GH_FAIL='1'))
    case('the old name is gone from GitHub: let through', 0, site, 'gh pr create --title x', env=with_gh)

    failed = 0
    for name, code, cwd, command, contains, prep, env, raw_input, prs in cases:
        if prep:
            prep()
        got, out = run(cwd, command, env=env, raw_input=raw_input, prs=prs)
        ok = got == code and contains in out
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}: exit {got}" + ('' if ok else f' (want {code} with {contains!r}): {out[:200]}'))

    # Out of time before the hook timeout: the gate raises, and main() turns that into a block.
    import importlib.util, time
    spec = importlib.util.spec_from_file_location('pr_gate_under_test', GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DEADLINE = time.monotonic()
    try:
        mod.git(app, 'status')
        ok = False
    except TimeoutError:  # what budget() raises; main() turns it into a block
        ok = True
    except Exception:
        ok = False
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  out of time raises before the hook timeout")

    # A stall inside profile.detect() (its own git call) is held to the deadline, so it blocks rather than outlasting
    # the hook's timeout. The fake git stalls on `remote get-url origin`, which only detect() runs.
    stall = os.path.join(os.path.dirname(T), 'stallbin')
    os.makedirs(stall, exist_ok=True)
    with open(os.path.join(stall, 'git'), 'w') as f:
        f.write(f'#!{PY}\nimport os, sys, time\nif "get-url" in sys.argv and "--push" not in sys.argv:\n    time.sleep(8)\n'
                f'os.execv({shutil.which("git")!r}, ["git"] + sys.argv[1:])\n')
    os.chmod(os.path.join(stall, 'git'), 0o755)
    old_path = os.environ['PATH']
    os.environ['PATH'] = stall + os.pathsep + old_path
    mod.DEADLINE = time.monotonic() + 2
    cmd = 'gh pr create --title x'
    t0 = time.monotonic()
    try:
        mod.check(cmd, cmd, mod.GH.search(cmd), app)
        ok = False
    except subprocess.TimeoutExpired:
        ok = time.monotonic() - t0 < 6
    except (Exception, SystemExit):  # block() exits: detect() returned instead of timing out
        ok = False
    finally:
        os.environ['PATH'] = old_path
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  a stall in profile.detect() times out under the deadline")

    # Detached HEAD and a worktree share the same state folder (git common dir).
    g(app, 'checkout', '-q', '--detach')
    dkey = f'detached-{head[:12]}'
    state(app, dkey)
    for name, code, prep in (('detached, unreviewed', 2, None), ('detached, reviewed', 0, lambda: state(app, dkey, head))):
        if prep:
            prep()
        got, out = run(app, 'gh pr create')
        ok = got == code
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}: exit {got}" + ('' if ok else f': {out[:200]}'))
    g(app, 'checkout', '-q', 'claude/test-gate')
    wt = os.path.join(T, 'wt')
    g(app, 'worktree', 'add', '-q', '-b', 'claude/wt', wt)
    state(app, 'claude_wt', g(wt, 'rev-parse', 'HEAD'))
    got, out = run(wt, 'gh pr create')
    ok = got == 0
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  worktree reads the shared state: exit {got}" + ('' if ok else f': {out[:200]}'))

    shutil.rmtree(os.path.dirname(T), ignore_errors=True)
    print(f'\n{len(cases) + 5 - failed} passed, {failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
