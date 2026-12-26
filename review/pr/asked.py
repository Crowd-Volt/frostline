"""What a pull request asked for, from the words of its title and its text. The words are compared and shown, never followed.

A pull request does not know what an element is called on the screen, so nobody hands us a list of names. A difference was asked for when
the pull request names it: one of its names, or its old or its new words, stands in one sentence of the title or the text, word by word.

- One word alone counts only when it says something by itself ("Checkout", "$12"), not "Add" or "Home".
- What is gone was asked for only when that sentence also says that something goes. "Fix the total" does not ask for a cart without one.
- How long a movement takes was asked for only when the sentence speaks of movement or of time.
- "All buttons" asks for a new look of every button.
- Words that are new in the same row as something new that was asked for came with it: a line "Ready at" brings its time. A button does not.
- A crash, a red error, a button that does nothing, a slower page, text that can no longer be read: nobody asks for these, whatever the text says.

Whatever is asked for is still in the comment and on the page, with its pictures and the sentence that names it, so a pull request that
names everything hides nothing. Stdlib only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import answer

TEXT_MAX = 20_000
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?|[$€£%#]", re.UNICODE)
CAMEL = re.compile(r'(?<=[a-z\d])(?=[A-Z])')
# one word that a title uses for the work itself, or that names a kind of thing rather than one of them
COMMON = frozenset('''a add added adds all also an and app apps are as at back be bug button buttons by change changed changes cancel click close color colour
copy create default delete demo design details done edit empty error false field file first fix fixed fixes for from get go header help hide home icon icons if image
in input is it item items just label layout left line link list load loading log look main make menu more move moved name new next no not now of off ok on one open
option or other page pages path picture pr press remove removed rename right row save screen screens search select send set settings show size skip some something
start state step style submit support tab tabs tap test tests text that the then this title to top true try turn two ui up update updated use used user value
view when with work write yes you your'''.split())
GOES = frozenset('''cut delete deleted deletes deprecate discard disable drop dropped drops eliminate exclude hidden hide hides kill longer omit prune remove removed
removes removing replace replaced replaces rid strip stop swap take turn unneeded unused without rename renamed renames'''.split())
MOVES = frozenset('''animate animated animates animation animations bounce curve delay duration ease easing fade fast faster glide instant jump jumps motion move
movement ms pace push quick quicker second seconds slide slides slow slower smooth smoother snappier speed spring transition transitions'''.split())
CONTROL = re.compile(r' (?:button|field|link|tab|icon|switch)$')   # a thing of its own, whoever stands beside it
MANY = {'button': 'buttons', 'icon': 'icons', 'picture': 'pictures images', 'field': 'fields inputs', 'switch': 'switches toggles', 'tab': 'tabs'}


def words(text: str) -> list[str]:
    return [w.casefold().replace('’', "'") for w in WORD.findall(text)]


@dataclass
class Sentence:
    shown: str
    words: list[str]


def sentences(title: str, body: str) -> list[Sentence]:
    """The title, then each line or sentence of the text, without what a person does not see or did not write for this change: comments of a
    template, boxes that are not ticked, addresses, what a link points to, the words that stand for a picture."""
    said = re.sub(r'<!--.*?(?:-->|\Z)', ' ', body[:TEXT_MAX], flags=re.S)
    said = re.sub(r'^[ >]*\[[^\]\n]+\]:[^\n]*(?:\n[ \t]+["\'(][^\n]*)?', ' ', said, flags=re.M)
    said = re.sub(r'!\[[^\]\n]*\](?:\([^)\n]*\)|\[[^\]\n]*\])', ' ', said)
    said = re.sub(r'\[([^\]\n]*)\]\([^)\n]*\)', r'\1', said)
    said = re.sub(r'<[^>\n]{0,300}>|https?://\S+', ' ', said)
    lines = [title[:400]]
    for line in said.splitlines():
        if re.match(r'\s*[-*]?\s*\[ \]', line):
            continue
        lines += re.split(r'(?<=[.!?])\s+(?=[A-Z“"\'`*])', line)
    return [Sentence(shown, w) for line in lines if (w := words(line)) and (shown := answer.text(re.sub(r'^[\s#>*-]+|[*`]+', '', line), 300))]


def _stands(name: list[str], there: list[str]) -> bool:
    n = len(name)
    return any(there[i:i + n] == name for i in range(len(there) - n + 1))


def _tells(name: list[str]) -> bool:
    """does this name say which thing is meant, by itself?"""
    real = [w for w in name if w not in COMMON and len(w) > 1]
    return bool(real) and (len(name) > 1 or len(name[0]) > 3 or name[0].isdigit())


def names_of(d: dict) -> list[list[str]]:
    """the ways to call it, each as words, the longest first: a label, what a person would call it, an id in any spelling"""
    out: list[list[str]] = []
    for name in (d['what'], *([d['was'], d['now']] if d['kind'] == 'text' else []), *d['names']):
        for form in (name, CAMEL.sub(' ', name), re.sub(r'^The | (?:button|tab|picture|icon|field)$', '', name)):
            w = words(form)
            if w and len(w) <= 40 and w not in out and _tells(w):
                out.append(w)
    return sorted(out, key=len, reverse=True)


def asked(d: dict, said: list[Sentence]) -> str | None:
    """the sentence that asks for this difference, or None"""
    if d['kind'] in answer.FAULTS or answer.UNREAD.search(d['says']):
        return None
    names = names_of(d)
    many = [w for one, more in MANY.items() if d['kind'] in ('look', 'size') and words(d['what'])[-1:] == [one] for w in more.split()]
    for s in said:
        have = set(s.words)
        if d['kind'] == 'gone' and not have & GOES:
            continue
        if d['kind'] == 'timing' and not have & MOVES:
            continue
        if any(_stands(n, s.words) for n in names) or have.intersection(many):
            return s.shown
    return None


def _row(a: dict, b: dict) -> bool:
    """both are new, on one screen and in one line (canon/go/review: along)"""
    p, q = a['after'], b['after']
    return bool(p and q and a['kind'] == b['kind'] == 'new' and not a['before'] and not b['before'] and a['screen'] == b['screen']
                and min(p[1] + p[3], q[1] + q[3]) - max(p[1], q[1]) >= 0.8 * max(p[3], q[3]))


def sort(answers: list[dict], title: str, body: str) -> list[dict]:
    """Moves each surprise that the pull request names to `asked`, with the sentence in `because`. Nothing else is touched: what the tool put
    under `asked`, `moved` or `restless` stays there."""
    said = sentences(title, body)
    for a in answers:
        for d in a['differences']:
            if d['group'] == 'surprise' and (because := asked(d, said)):
                d['group'], d['because'] = 'asked', because
        named = [d for d in a['differences'] if d['group'] == 'asked' and d.get('because')]
        for d in a['differences']:
            if d['group'] == 'surprise' and not CONTROL.search(d['what']) and (with_it := next((n for n in named if _row(n, d)), None)):
                d['group'], d['because'] = 'asked', with_it['because']
    return answers
