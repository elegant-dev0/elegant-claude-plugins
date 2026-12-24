# State and push mode

## The state file

`scope.py` prints the path as `stateFile`. It lives in the git common directory, so it is never committed and is shared by every worktree of the repo. The report goes beside it as `reportFile`. Create the folder with `mkdir -p <stateDir>` before the first write.

```json
{
  "lastReviewed": "<head sha>",
  "base": "<base sha>",
  "scope": "committed | working-tree",
  "modified": ["<scope.py's uncommitted.modified: tracked files edited but not committed>"],
  "named": ["<scope.py's named: the FILE arguments the review was limited to; [] for a whole-branch review>"],
  "reviewedAt": "<ISO time>",
  "startedAt": "<ISO time the review began>",
  "branch": "<branch name>",
  "pr": "<PR number, or null>",
  "mode": "full | push | spec | quick",
  "skillVersion": "<scope.py's skillVersion, copied as is>",
  "finders": ["General", "Contracts", "Security", "Design", "Standards", "Claims"],
  "findings": [
    {
      "id": "F3",
      "sites": ["lib/x.ts:120-134"],
      "anchor": "functionName · `const y = …`",
      "claim": "one sentence",
      "severity": "Major",
      "category": "Functional Correctness",
      "finders": ["Contracts", "Claims"],
      "status": "open | addressed | dismissed | obsolete",
      "statusNote": "addressed in abc1234 | the user's reason | …",
      "rounds": 1,
      "raisedAt": "<startedAt of the run that first raised it>",
      "fingerprint": "<repo>:<path>:<anchor symbol>:<short claim slug>",
      "threadId": "<GitHub review thread id once posted, else null>"
    }
  ],
  "refuted": [
    {"claim": "one sentence", "sites": ["lib/x.ts:88"], "finders": ["General"], "reason": "the check's one-line reason"}
  ]
}
```

- Store confirmed findings, nits included. Store each refuted candidate too, one line in `refuted`: it is never posted, and the ledger uses it to tell a miss no finder raised from one a check threw out. Unverified and capped candidates are not stored.
- `finders` on a finding names every finder that proposed it before triage merged them; the run-level `finders` lists the finders that ran. The ledger (SKILL.md, Step 7) scores each finder from these, so leave none out. Use the names in SKILL.md, Step 3, with the area in parentheses or a number after the name: "Contracts (auth)", "Hunks 2". A label such as "fix review", "general-purpose agent" or "main thread" names no finder, and the gate and `scope.py` treat a run that names none as no review. A pass you ran yourself because subagents were missing or failed twice (SKILL.md, Steps 3 and 4) goes under its finder's name. `fixed` and `declined` are read as `addressed` and `dismissed`.
- **Merge, never overwrite.** On every write, keep every earlier finding and update its status. A full review of a branch with a state file still keeps `dismissed` and `addressed` entries, so they are not raised again.
- Match a new finding to an earlier one by meaning: the same anchor, or the same claim at a nearby site. Titles change between runs; anchors and claims mostly do not.
- Step 6 (a declined finding) rewrites the state file right away with `status: dismissed` and the user's reason.
- When the scope was `working-tree`, `lastReviewed` is still head, but the next run will see the uncommitted files as changed. That is expected. The gate (`scripts/pr_gate.py`) does not accept a `working-tree` review whose `modified` list is not empty for a push or a PR, because it read edits the commit does not hold: commit, then review again (or review with `--commits-only`). Untracked files alone don't count against it: they are never pushed. `scope.py` does not use such a review as the push-mode baseline either: it reports why in `noBaseline` and reviews in full.
- Copy `named` from `scope.py` on every write. A review limited to named files did not read the rest of the commit, so the gate refuses a state whose `named` is not empty, and `scope.py` does not use it as the push-mode baseline. Run a full review (no FILE arguments) before a push or a PR.

## Push mode

`scope.py` puts the increment in `increment`: the files whose PR diff changed since `last` (compared by patch-id, so a merge from main or a clean rebase does not count), and the commits the author added (`--no-merges`).

1. **Same as last** (`sameAsLast: true`): set `lastReviewed` to head, report the earlier findings' status, and stop. One exception, as in SKILL.md Step 1: when `headOnPr` is true and an open finding has no `threadId`, post the open findings first. The gate (`scripts/pr_gate.py`) reads `lastReviewed` before `gh pr create` and before each push to a branch with an open PR, so a merge from main that changed nothing still needs this write.
2. **Re-check open findings first.** For each `open` finding, read its anchor at head. Mark it `addressed` (name the commit that fixed it), still `open`, or `obsolete` (the code is gone). This comes first in the report, because it is what the author needs next. When the PR has threads, the GitHub thread is the record: resolve our addressed threads (SKILL.md, Step 6). An author's reply on a thread counts like a decline in chat.
3. **Review the increment.** Run Steps 2-4 of SKILL.md over `increment.files`, sized by their lines, with finders and checks as subagents even when the increment is small (SKILL.md, Step 3, Push mode). One general-purpose agent with a prompt you wrote yourself is not a finder: launch each one from its template (`finder.md`, or `hunk-reader.md` for a hunk reader), with the context file. The table in SKILL.md, Step 3, says which finders run, read against the files the increment changes; the ones marked "always" run on a docs or lockfile increment too, and one that adds a migration or changes a database function gets every finder in the table. Set the run-level `finders` to the ones that ran on this increment, not the ones from an earlier run; only a `sameAsLast` run keeps the earlier list. Give each finder the earlier findings. When a fix changes what a limit counts (rows to people, items to batches, requests to pages), every bound downstream must be derived again in the new unit: the API's row cap, the provider's batch size, the caller's loop. A fix this review suggested is no exception: a fix from an earlier finding once traded a per-row claim for a per-person one, and a call could then claim more rows than the API returns. The fix commits deserve the closest look: two thirds of later-round bot findings on the PRs this review was built from were bugs in the fixes, and they were accepted more often than first-round findings.
4. **Repeat check.** Before reporting, match every new finding against all earlier findings. Drop it if it matches a `dismissed` one, unless the code got worse. Drop it if it matches an `addressed` one, unless the fix was reverted. Increment `rounds` when a finding comes back on the same block.
5. **Cap follow-ups.** When a block reaches `rounds: 3`, list its remaining edge cases as one line for the author to decide, instead of new findings.
   - **One mechanism that keeps breaking** (a map, a save path, a state machine) is a separate case, even when its bugs sit in different blocks. When three runs (three different `raisedAt` values; skip findings without one) have each confirmed a new bug in it, add one finding about its design. Name the rule the mechanism must keep, list the bugs that broke it, and say which shape would make them impossible. Its category is Maintainability & Code Quality. Its severity is the highest among those bugs that are still open, or Minor when none is.
   - Report each new bug in that mechanism at its own severity, even on a block at the cap. While the design finding is open, the bug's Fix line points to it. Once the author dismisses it, propose fixes as usual and do not raise it again.
   - On one library PR, about 15 rounds went on fixing the same few mechanisms, and later bugs were often in the earlier fixes.
6. **Rebased or force-pushed** (`rebasedOrForced: true`): the patch-id comparison still finds the files whose content changed. Review those, and match earlier findings by anchor.
