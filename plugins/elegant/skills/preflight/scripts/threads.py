#!/usr/bin/env python3
"""List, reply to and resolve PR review threads for Preflight.

Usage:
  threads.py list    --repo OWNER/NAME --pr N            # every thread, ours and other reviewers'
  threads.py reply   --repo OWNER/NAME --pr N --thread THREAD_ID --reply TEXT [--dry-run]   # answer, leave open
  threads.py resolve --repo OWNER/NAME --pr N --thread THREAD_ID --reply TEXT [--dry-run]   # answer, then resolve

Our threads carry a hidden marker `<!-- preflight:fp=<fingerprint> -->` in their first comment (older ones
carry another name before `:fp=`; they count as ours too).
`list` prints JSON: id, isResolved, isOutdated, path, line, raisedOn (the commit, lines and side it was posted on), ours, fingerprint, fixedMark (a comment says
"Addressed in" or "fixed in <sha>"), declinedMark (a reply turned it down, and none says it was fixed), title, firstCommentId, and
each comment's author, time and body (trimmed), and mine (your gh account wrote the first comment).
Read-only except `reply` and `resolve` without --dry-run.
Every reply starts with TAG, as everything the skill posts does. Both refuse a thread that is not ours and
mine: anyone can paste a marker into a comment, so the marker alone does not prove Preflight posted it.
`resolve` on a thread that already has our "Addressed in" reply only resolves it, so a retry after a failed
resolve does not reply twice.
"""
import json, re, subprocess, sys

TAG = '[✈️ Preflight]'  # starts everything the skill posts
MARK = re.compile(r'<!-- [a-z][a-z-]*:fp=(.+?) -->')  # a fingerprint holds a path, so take all of it
MARKER = '<!-- preflight:fp={} -->'
# Our resolve reply, and CodeRabbit's edit of its own comment ("✅ Addressed in commits abc1234 to def5678").
# Not "should be addressed in a follow-up", which a finding's own text can say.
FIXED = re.compile(r'✅\s*addressed in|(?<!not )(addressed|fixed) in (commits? )?[0-9a-f]{7}', re.I)
# A reply that turns a finding down opens that way ("Fixed; not changed in b.ts" is a fix), or says early on that this
# PR leaves it. Read from how authors word it, so a decline in other words still counts by whether the thread is resolved.
DECLINED = re.compile(r'\W*(?:declin(?:ed|ing)|not (?:chang(?:ed|ing)|fix(?:ed|ing)|taking|applying|adopting)|won[\'’]t (?:fix|change)|wontfix|'
                      r'leaving (?:this|that|these|it|as|the)|no change|skipp(?:ed|ing)|false positive|by design|intentional)\b'
                      r'|.{0,200}?\b(?:not (?:fixed|changed) (?:in this PR|here)|leaving \w+(?: \w+)? as (?:it )?is)\b', re.I | re.S)
TAKEN = re.compile(r'\W*(?:(?:good (?:catch|point)|you[\'’]re right|agreed)\W+)?(?:(?:(?:partly|partially|now) )?(?:fixed|addressed|changed after all)'
                   r'|(?:done|changed) in (?:commits? )?[0-9a-f]{7,40})\b', re.I)
QUERY = """
query($owner:String!, $name:String!, $pr:Int!, $after:String) {
  viewer { login }
  repository(owner:$owner, name:$name) { pullRequest(number:$pr) {
    reviewThreads(first:100, after:$after) {
      pageInfo { hasNextPage endCursor }
      nodes { id isResolved isOutdated path line originalLine originalStartLine diffSide
        comments(first:50) { nodes { databaseId author { login } createdAt body originalCommit { oid } } } } } } } }
"""


def title_of(body):
    """A thread's title. CodeRabbit leads with bold labels (severity, category, effort) and a collapsed
    analysis, then puts its title in bold; others start with the title, sometimes after a badge image."""
    body = re.sub(r'<details>.*?</details>|<!--.*?-->', ' ', body or '', flags=re.S)
    body = re.sub(r'<[^>]+>|!\[[^\]]*\]\([^)]*\)', ' ', body)
    for b in re.findall(r'\*\*(.+?)\*\*', body, flags=re.S):
        if len(re.findall(r'[A-Za-z]{2,}', b)) >= 4:  # labels are one to three words
            return re.sub(r'\s+', ' ', b).strip()[:140]
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', re.sub(r'[*`#>|]', ' ', body))
    return re.sub(r'\s+', ' ', re.split(r'(?<=[.!?])\s', text.strip(), maxsplit=1)[0])[:140]


def declined(bodies):
    """Did the replies turn the finding down? `bodies`: the thread's comments in order, the finding itself first. A fix
    in any reply wins: a finding fixed in part, with the rest declined, was a real one. Only a reply's opening is read:
    a bot's answer can quote a page of code and commits. A reviewer's "✅ Addressed" edit of the finding itself does not
    overrule a decline: CodeRabbit also adds it to findings it withdrew or nobody fixed."""
    replies = [re.sub(r'<!--.*?-->', '', b or '', flags=re.S).replace(TAG, '', 1).strip()[:300] for b in bodies[1:]]
    return any(DECLINED.match(r) for r in replies) and not any(TAKEN.match(r) or FIXED.search(r) for r in replies)


def tagged(text):
    text = text.strip()
    return text if text.startswith(TAG) else f'{TAG} {text}'


def gh(args, input_text=None):
    r = subprocess.run(['gh', *args], capture_output=True, text=True, input=input_text)
    if r.returncode != 0:
        raise SystemExit(f'gh {" ".join(args[:3])} failed: {r.stderr.strip()[:300]}')
    return r.stdout


def list_threads(repo, pr):
    owner, name = repo.split('/')
    threads, after = [], None
    while True:
        args = ['api', 'graphql', '-f', f'query={QUERY}', '-f', f'owner={owner}', '-f', f'name={name}', '-F', f'pr={pr}']
        if after:
            args += ['-f', f'after={after}']
        res = json.loads(gh(args))['data']
        me, data = res['viewer']['login'], res['repository']['pullRequest']['reviewThreads']
        for t in data['nodes']:
            cs = t['comments']['nodes']
            first = cs[0] if cs else {}
            m = MARK.search(first.get('body') or '')
            threads.append({
                'id': t['id'], 'isResolved': t['isResolved'], 'isOutdated': t['isOutdated'],
                'path': t['path'], 'line': t['line'] or t['originalLine'],
                'raisedOn': {'commit': (first.get('originalCommit') or {}).get('oid'), 'side': t.get('diffSide'),
                             'start': t.get('originalStartLine') or t['originalLine'], 'end': t['originalLine']},
                'ours': bool(m), 'fingerprint': m.group(1) if m else None,
                'mine': (first.get('author') or {}).get('login') == me,
                'fixedMark': any(FIXED.search(c['body'] or '') for c in cs),  # before bodies are trimmed
                'declinedMark': declined([c['body'] for c in cs]),
                'title': title_of(first.get('body')),
                'firstCommentId': first.get('databaseId'),
                'comments': [{'author': (c.get('author') or {}).get('login'), 'at': c['createdAt'],
                              'body': re.sub(r'\s+', ' ', re.sub(r'<!--.*?-->', '', c['body'] or '', flags=re.S))[:600]} for c in cs],
            })
        if not data['pageInfo']['hasNextPage']:
            return threads
        after = data['pageInfo']['endCursor']


def main():
    a = sys.argv[1:]
    cmd = a[0]
    repo = a[a.index('--repo') + 1]; pr = int(a[a.index('--pr') + 1])
    if cmd == 'list':
        print(json.dumps(list_threads(repo, pr), indent=1))
        return
    if cmd in ('reply', 'resolve'):
        tid = a[a.index('--thread') + 1]; reply = tagged(a[a.index('--reply') + 1])
        t = next((x for x in list_threads(repo, pr) if x['id'] == tid), None)
        if not t:
            raise SystemExit(f'no thread {tid} on {repo}#{pr}')
        if not (t['ours'] and t['mine']):
            raise SystemExit('refusing: this thread was not started by Preflight from your account')
        resolve = cmd == 'resolve'
        cs = t.get('comments') or []
        if resolve and any(c['author'] == cs[0]['author'] and c['body'].startswith(TAG) and FIXED.search(c['body'])
                           for c in cs[1:]):  # our "Addressed in" reply went through before; only the resolve is left
            reply = None
        if '--dry-run' in a:
            print(json.dumps({'would_reply_to': t['firstCommentId'], 'reply': reply, 'would_resolve': tid if resolve else None}))
            return
        if reply:
            gh(['api', f'repos/{repo}/pulls/{pr}/comments/{t["firstCommentId"]}/replies', '-f', f'body={reply}'])
        if resolve:
            gh(['api', 'graphql', '-f', 'query=mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}', '-f', f'id={tid}'])
        print(json.dumps({'replied': bool(reply), 'resolved': tid if resolve else None}))
        return
    raise SystemExit(__doc__)


if __name__ == '__main__':
    main()
