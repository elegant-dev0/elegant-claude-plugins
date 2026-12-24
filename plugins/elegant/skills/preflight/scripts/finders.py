"""The finders a review can name, and how to read the labels runs write for them. Used by the ledger, the gate and
scope.py, so all three agree on what counts as a finder."""
import re

FINDERS = ('General', 'Hunks', 'Contracts', 'Security', 'Performance', 'Design', 'Standards', 'Claims')


def parts(name):
    """A label without its parenthesised area, split where it joins finders: "Contracts+Design (round 2)" is two."""
    return [p.strip() for p in re.split(r'\s*(?:\+|,|/|\band\b)\s*', re.sub(r'\s*\(.*?\)', '', name))]


def finder_names(name):
    """The finders a label names. Runs wrote "Claims+Standards", "Perf", "General A", "Contracts (app review)".
    The scanner keeps its own row; any other label that names no finder ("push review 0e4a30ce", "self review") is "other"."""
    if not name:
        return [None]
    out = []
    for part in parts(name):
        word = re.split(r'[\s-]', part)[0].lower()
        hit = next((f for f in FINDERS if len(word) >= 4 and f.lower().startswith(word)), None)
        if hit and hit not in out:
            out.append(hit)
    return out or (['scanner'] if name.strip().lower() == 'scanner' else ['other'])


def names_a_finder(state):
    """Whether a state file's run-level `finders` names at least one finder. Stricter than `finder_names`, which scores old
    labels: only the name, with a number, a letter or "finder" after it ("Hunks 2", "General finder"). So "general-purpose agent" and
    "Security check" name none, like "Fix review"."""
    found = state.get('finders')
    if not isinstance(found, list):
        return False
    return any(re.fullmatch(r'[A-Za-z]+(?: (?:\d+|[A-Za-z]|finder))?', p) and finder_names(p)[0] in FINDERS
               for f in found if isinstance(f, str) for p in parts(f))
