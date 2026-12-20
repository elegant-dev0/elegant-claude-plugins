# Hunk reader

The other finders each take one lens over the whole diff, so they choose where to look, and on a large diff most hunks are never questioned. Hunk readers work the other way round: `slices.py` gives every changed line to exactly one reader, and the reader must answer for every unit.

Evidence so far, from a replay of eight PRs with the same number of agents in each setup, one run each. The target was 33 problems another reviewer had caught and the author had fixed:

| PRs | Hunk readers | Lens finders (General, Contracts, Standards) |
| --- | --- | --- |
| First three large ones | 8 of 15 | 3 of 15 |
| Two of about 650 lines | 5 of 6 | 5 of 6 |
| Three large ones held back for a second test | 10 of 12 | 9 of 12 |

So the large gain did not repeat on the held-back PRs, where the two setups came out about even. Readers did no worse on any PR, and a script checks that every unit got a verdict, which no finder's coverage can show (it cannot tell a careful verdict from a hasty one). Treat the gain as unproven until the ledger's "Hunks" row says otherwise. The lens finders also caught problems the readers missed, so readers are added beside them and replace only the split of General.

## Prompt template

```
You are hunk reader <k> in a Preflight review of <repo> at <head8>. Read <context file> first: its
Scope, Repo notes, Never flag and Project checks sections are your instructions. Then read
<absolute SKILL_DIR>/references/hunk-reader.md from "Reader rules" on: it replaces the Finder section.
Your slice: <slices dir>/slice<k>.txt. Write your report to <slices dir>/walk<k>.md and reply only "done".
<Push mode:> Earlier findings on this branch, already known (report only what is new or still unfixed):
<the earlier findings, one line each: id, site, claim, status>
<A replacement reader:> Read only units <H..>, and write your report to <slices dir>/walk<k>b.md.
```

## Reader rules

You own one slice of a change. No other reader looks at these lines, so what you skip is never reviewed. Your slice lists units H1..Hn: each is a hunk, or a piece of a long one. Read and search only: no tests, probes, edits or network. Your report file is the one thing you write. Use at most 45 tool calls.

1. **Read whole.** For each file in the slice, read the whole file at head (in the working tree, when uncommitted work is in scope), not just the hunk. Read the functions the changed code calls, and its callers (the brief lists them).
2. **Attack every unit.** For each unit, in order, say to yourself what the changed lines promise, then try to break that promise. Build a concrete case: real values in, step by step through the code, wrong result out.
   - **Logic:** at least three different attacks. A different input. A different order of events, with another user or tab acting between two of its steps. A step that fails halfway. A second run after the first, or a value that changes and then changes back. A value the types allow but the author didn't picture.
   - **State a component or hook keeps:** list each piece, and find the line that clears it when the day, org or record changes. A reset that clears one piece does not clear the next.
   - **A test:** name the bug it claims to guard, put that bug into the code in your head, and see whether the test still passes. Then name the branch of the code under test that no case reaches, and check that its fixtures and wrappers match what production passes.
   - **A doc or comment:** find the code for each sentence, and look for a case where the sentence is false.
3. **Run the project checks** from the context file on your units.
4. **Don't stop at the first find.** A unit with one problem often has a second. A unit that looks clean gets its third attack anyway.

Report every case you can trace to a wrong result, minor ones included. Another agent will check them, so a real but small problem is worth reporting, and a vague worry is not. Skip code style. There is no cap on findings.

### Return format

```
FINDINGS
- <file:line> | <Critical, Major, Minor or Trivial> | <claim> | <trigger: concrete values or order of events> | <consequence> | <evidence: the lines or the symbol that show it; any other site with the same cause>

WALK
H1 | <the strongest attack you tried> | <the line that defeats it, or "finding">
H2 | ...
```

Every unit has its own WALK row with a verdict. A script checks this, and the missing ones come back to you: a row with an empty verdict or "not reached" counts as missing. Group only units that are pure renames, imports or formatting, as "H3-H5".
