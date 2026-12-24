#!/usr/bin/env python3
"""Tests for profile.py against the bundled example profile, with fake repos in a temp folder.

Usage: python3 test_profile.py
"""
import json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLED = os.path.join(os.path.dirname(HERE), 'profiles')
os.environ['PREFLIGHT_PROFILES'] = BUNDLED  # only the bundled profiles, whatever the machine has
sys.path.insert(0, HERE)
import profile as prof  # noqa: E402


def repo(path, origin=None):
    os.makedirs(path)
    subprocess.run(['git', 'init', '-q', path], check=True)
    if origin:
        subprocess.run(['git', '-C', path, 'remote', 'add', 'origin', origin], check=True)
    return path


def main():
    T = tempfile.mkdtemp(prefix='profile-test-')
    api = repo(os.path.join(T, 'api-server'), 'git@github.com:acme/api.git')
    web = repo(os.path.join(T, 'web'), 'https://github.com/acme/web')
    renamed = repo(os.path.join(T, 'my-web-clone'), 'https://github.com/acme/web.git')
    other = repo(os.path.join(T, 'widgets'), 'https://github.com/someone/widgets.git')
    offline = repo(os.path.join(T, 'case'), '/nonexistent/offline/api-server.git')
    with open(os.path.join(other, '.gitattributes'), 'w') as f:
        f.write('gen/*.ts linguist-generated\n*.md text\n')
    a, o, r, c = prof.detect(api), prof.detect(other), prof.detect(renamed), prof.detect(offline)
    gen = prof.generated_regexes(o, other)
    os.makedirs(os.path.join(T, 'by-name'))  # a teammate who cloned the api under its repo name, not the profile's folder
    web2 = repo(os.path.join(T, 'by-name', 'web'), 'https://github.com/acme/web')
    api2 = repo(os.path.join(T, 'by-name', 'acme-api'), 'git@github.com:acme/api.git')
    checks = [
        ('a GitHub slug finds the profile repo', a.profile and a.profile['name'] == 'example' and a.repo == 'acme-api'),
        ('a clone in a folder of another name still matches by slug', r.repo == 'acme-web' and r.github == 'acme/web'),
        ('an offline copy matches by the folder name in its origin', c.repo == 'acme-api' and c.github == 'acme/api'),
        ('an unknown repo has no profile', o.profile is None and o.repo == 'widgets' and o.github == 'someone/widgets'),
        ('a gated profile gates, no profile does not', prof.gated(a) and not prof.gated(o)),
        ('by_slug finds a gated repo, case-insensitively', prof.gated(prof.by_slug('ACME/web')) and prof.by_slug('someone/widgets') is None),
        ('siblings are the profile repos next to this one', prof.siblings(api, a) == [web]),
        ('a sibling cloned under its repo name is found too', prof.siblings(web2, prof.detect(web2)) == [api2]),
        ('no profile, no siblings', prof.siblings(other, o) == []),
        ('generated: lockfiles always, .gitattributes too', any(g.search('bun.lock') for g in gen)
         and any(g.search('gen/client.ts') for g in gen) and not any(g.search('README.md') for g in gen)),
        ('generated: a .gitattributes * does not cross a folder, as in git', not any(g.search('gen/manual/handler.ts') for g in gen)
         and not any(g.search('sub/gen/client.ts') for g in gen)),
        ("generated: the repo's own patterns from the profile", any(g.search('openapi/client/x.ts') for g in prof.generated_regexes(a))),
        ('signals: the profile overrides a default', 'src/handlers/' in prof.signals(a)['security'] and 'src/handlers/' not in prof.signals(o)['security']),
        ("section: this repo's notes only", 'api-server' in prof.section(a, 'repos.md', 'acme-api')
         and 'React web app' not in prof.section(a, 'repos.md', 'acme-api')),
        ('section: the all-repos section by its first word', 'error code added' in prof.section(a, 'checks.md', 'All')),
        ('section: nothing without a profile', prof.section(o, 'checks.md', 'widgets', 'All') == ''),
    ]

    # A user profile folder comes first, and a broken profile there is skipped.
    user = os.path.join(T, 'user-profiles')
    def write(folder, body):
        os.makedirs(os.path.join(user, folder), exist_ok=True)
        with open(os.path.join(user, folder, 'profile.json'), 'w') as f:
            f.write(body if isinstance(body, str) else json.dumps(body))
    write('mine', {'name': 'mine', 'repos': {'widgets': {'github': 'someone/widgets'}}})
    write('shadow', {'name': 'example', 'repos': {}})  # same name as the bundled one, with no repos
    write('broken', '{not json')
    write('a-list', '[]')
    write('a-null', 'null')
    write('bad-repos', {'name': 'bad', 'repos': ['web']})
    write('a-by-name', {'name': 'by-name', 'repos': {'web': {'github': 'team-a/web'}}})  # sorts first; matches team-b/web by name only
    write('z-by-slug', {'name': 'by-slug', 'repos': {'tb-web': {'github': 'team-b/web'}}})
    os.environ['PREFLIGHT_PROFILES'] = os.pathsep.join([user, BUNDLED])
    try:
        loaded = [p['name'] for p in prof.load_all()]
    except Exception as e:  # noqa: BLE001
        loaded = repr(e)
    team_b = repo(os.path.join(T, 'tb', 'web'), 'https://github.com/team-b/web.git')
    checks += [
        ('a profile in the user folder is found', prof.detect(other).profile and prof.detect(other).profile['name'] == 'mine'),
        ('the first folder wins a name clash', prof.detect(api).profile is None),
        ('a broken profile is skipped, not fatal', isinstance(prof.load_all(), list)),
        ('valid JSON of the wrong shape is skipped too', isinstance(loaded, list) and 'bad' not in loaded, loaded),
        ("an exact slug in a later profile beats a name in an earlier one", prof.detect(team_b).repo == 'tb-web'),
    ]
    os.environ['PREFLIGHT_PROFILES'] = BUNDLED

    # A repo that was renamed or moved to another owner.
    asked = []
    def github(slug):
        asked.append(slug)
        return {'acme/api': 'neworg/platform', 'acme/web': 'acme/web'}.get(slug)
    real, prof.current_slug = prof.current_slug, github
    moved = repo(os.path.join(T, 'mv', 'api-server'), 'https://github.com/neworg/platform.git')
    subprocess.run(['git', '-C', moved, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'b'], check=True)
    linked = os.path.join(T, 'mv', 'some-worktree')
    subprocess.run(['git', '-C', moved, 'worktree', 'add', '-q', linked], check=True, capture_output=True)
    m, w = prof.detect(moved), prof.detect(linked)
    fork = prof.detect(repo(os.path.join(T, 'fork', 'acme-api'), 'https://github.com/someone/thing.git'))
    asked.clear(); prof.moved(None, 'neworg/acme-api')
    with_name = list(asked)
    asked.clear()
    prof.detect(other); prof.detect(api)
    quiet = list(asked)
    bare = prof.moved(None, 'neworg/api-server'), prof.moved('', 'neworg/platform')
    prof.current_slug = real
    write('listed', {'name': 'listed', 'gate': True, 'repos': {'api': {'github': 'neworg/platform', 'formerly': ['acme/api']}}})
    os.environ['PREFLIGHT_PROFILES'] = user
    old = prof.detect(api)
    write('listed', {'name': 'listed', 'gate': True, 'repos': {'platform': {'github': 'neworg/platform', 'formerly': ['acme/api']},
                                                               'new-api': {'github': 'acme/api'}}})
    reused = prof.detect(api).repo, prof.by_slug('acme/api').repo
    write('listed', {'name': 'listed', 'gate': True, 'repos': {'api': {'github': 'neworg/platform', 'formerly': 'acme/api'}}})
    as_text = prof.by_slug('acme/api')
    checks += [
        ('a moved repo keeps its profile, found by its folder and GitHub', m.repo == 'acme-api' and m.github == 'neworg/platform' and prof.gated(m)),
        ('so does a worktree of it, whatever its folder', w.repo == 'acme-api'),
        ('a folder with the same name but another repo does not', fork.profile is None),
        ('GitHub is not asked about a repo that matches, or that looks like none', quiet == [], quiet),
        ('a checkout with the old address matches through "formerly"', old.repo == 'api' and old.github == 'neworg/platform'),
        ('a new repo that took the old name keeps its own entry', reused == ('new-api', 'new-api')),
        ('"formerly" written as text works too', as_text is not None and as_text.repo == 'api'),
        ('with no checkout, only the name itself can point to a moved repo', bare == (None, None) and 'acme/api' in with_name),
        ('by_slug knows the old name, and gives the new one', prof.by_slug('ACME/api').github == 'neworg/platform'),
    ]
    os.environ['PREFLIGHT_PROFILES'] = BUNDLED

    # A sibling that is a linked worktree has a .git file, not a folder.
    os.makedirs(os.path.join(T, 'wt'))
    wt_api = repo(os.path.join(T, 'wt', 'api-server'), 'git@github.com:acme/api.git')
    src = repo(os.path.join(T, 'web-main'), 'https://github.com/acme/web')
    subprocess.run(['git', '-C', src, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'b'], check=True)
    subprocess.run(['git', '-C', src, 'worktree', 'add', '-q', os.path.join(T, 'wt', 'web')], check=True, capture_output=True)
    checks += [('a sibling that is a linked worktree is found', prof.siblings(wt_api, prof.detect(wt_api)) == [os.path.join(T, 'wt', 'web')])]

    common = os.path.join(T, 'common')
    os.makedirs(os.path.join(common, 'preflight'))
    open(os.path.join(common, 'preflight', 'b.json'), 'w').write('{}')
    checks += [
        ('state: an existing file is found', prof.state_file(common, 'b').endswith('preflight/b.json')),
        ('state: a new one goes in the preflight folder', prof.state_file(common, 'new').endswith('preflight/new.json')),
    ]
    failed = 0
    for name, ok, *extra in checks:
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f'  {extra[0]}' if extra and not ok else ''))
    shutil.rmtree(T, ignore_errors=True)
    print(f'\n{len(checks) - failed} passed, {failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
