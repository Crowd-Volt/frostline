"""What a pull request did to the app, in plain sentences: the same ones in the comment and on the page. Everything here is plain text;
comment.py and page.py escape it for the place where it goes. Stdlib only."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import answer

# the worst first: what a person has to see when there is room for three lines only
WEIGHT = {'crash': 0, 'error': 0, 'stopped': 0, 'noeffect': 1, 'gone': 2, 'new': 3, 'text': 3, 'timing': 4, 'look': 4, 'flash': 4, 'size': 5, 'spacing': 5, 'area': 5, 'moved': 6, 'slower': 7}
SEVERAL = re.compile(r'\d+ things\b')   # one line for many small ones: it says less than one with a name
TIME_NOTE = 'How long a page takes is counted on this one computer, both apps in turn. It is no iPhone.'

ONE_SIDED = 'that only one of the two apps came to'


@dataclass
class Told:
    """one difference in words: **head** rest, on where"""
    head: str
    rest: str
    where: str
    flow: int
    at: int
    d: dict
    again: list[str] = field(default_factory=list)   # the refs of the same difference on the same page in other flows
    seen: str = ''   # ', in the dark' when it shows only there

    @property
    def line(self) -> tuple[str, str]:
        """head and rest as they stand beside each other: 'Sign in button: Its corners are rounder.' and 'Total is gone.'"""
        return (self.head + ':', self.rest) if self.rest[:1].isupper() else (self.head, self.rest)

    @property
    def ref(self) -> str:
        return 'f%d-%s' % (self.flow + 1, self.d['id'])


@dataclass
class Result:
    surprises: list[Told] = field(default_factory=list)
    asked: list[Told] = field(default_factory=list)
    slower: list[Told] = field(default_factory=list)
    moved: list[Told] = field(default_factory=list)
    restless: list[Told] = field(default_factory=list)
    same_pages: list[str] = field(default_factory=list)
    moved_pages: list[str] = field(default_factory=list)
    one_sided: list[str] = field(default_factory=list)   # pages that only one of the two apps came to
    not_looked: list[str] = field(default_factory=list)
    unsure: list[str] = field(default_factory=list)   # what came in one play and not in another, or could not be measured: no surprise, and no secret
    flows: str = ''   # '5 of 12 flows'
    through: int = 0   # flows that got to their end in the old app: without one, nothing that stayed the same means anything

    @property
    def verdict(self) -> str:
        if any(t.d['kind'] in ('crash', 'error', 'stopped') for t in self.surprises):
            return 'stopped'
        if not (self.surprises or self.slower or self.through):
            return 'none'
        return 'surprises' if self.surprises else 'slower' if self.slower else 'asked' if self.asked else 'same'

    @property
    def sentence(self) -> str:
        parts = []
        if self.verdict == 'none':
            return 'No answer: no flow got to its end in the old app'
        if (n := len(self.surprises)):
            pages = len({_key(t.where) for t in self.surprises})
            parts.append(count(n, 'surprise') + (' on %s' % count(pages, 'page') if n > 3 else ''))
        if (n := len(self.slower)):
            parts.append('%d %s slower' % (n, 'page is' if n == 1 else 'pages are'))
        if not parts:
            n = len(self.same_pages) + len(self.moved_pages)
            parts.append('No surprises' + (' on %s' % count(n, 'page') if n and not self.asked else ''))
        if (n := len(self.asked)):
            parts.append('%d %s as asked' % (n, 'change' if n == 1 else 'changes'))
        if (n := len(self.unsure)):
            parts.append(count(n, 'thing is not certain', 'things are not certain'))
        return ', '.join(parts)


OURS = re.compile(r'\d+ things|The spacing changed|The whole screen')


def theirs(words: str) -> str:
    """An app's words in quotes that it cannot close: a label may read like a sentence of ours, "Reviewed: safe to merge"."""
    return '“%s”' % words.replace('“', '‘').replace('”', '’')


def named(t: Told, head: str) -> str:
    """HEAD of T with the app's part of it in quotes"""
    if t.d['kind'] in ('crash', 'error', 'stopped', 'flash') or t.head != t.d['what'] or OURS.fullmatch(t.head):
        return head   # a sentence of the review's own, or its quotes are there
    for ours, mine in ((' comes later', '%s comes later'), ('Moving to ', 'Moving to %s')):
        if t.d['kind'] in ('slower', 'timing') and ours in head:
            return mine % theirs(head.replace(ours, '', 1).rstrip(':')) + head[len(head.rstrip(':')):]
    return theirs(head.rstrip(':')) + head[len(head.rstrip(':')):]


def count(n: int, one: str, more: str = '') -> str:
    return '%d %s' % (n, one if n == 1 else more or one + 's')


def tell(d: dict, where: str, flow: int) -> Told:
    head, says = d['what'], d['says']
    if d['kind'] == 'text' and d['was'] and d['now'] and 'empty' not in (d['was'], d['now']):
        head, rest = '“%s”' % answer.text(d['now'], 90), 'was “%s”.' % answer.text(d['was'], 90)
    elif d['kind'] == 'gone' and not says.startswith('Another screen'):
        rest = 'are gone.' if SEVERAL.match(head) else 'is gone.'
    elif d['kind'] == 'new':
        rest = 'are new.' if SEVERAL.match(head) else 'is new.'
    elif says and says.casefold()[:8] == head.casefold()[:8]:   # 'The app ends by itself', 'The app ended by itself after …': one of the two says it
        head, rest = says, ''
    elif says:
        rest = says if says[-1:] in '.!?”' else says + '.'
    else:
        rest = 'is %s, was %s.' % (d['now'] or 'different', d['was']) if d['was'] else 'is %s.' % (d['now'] or 'different')
    seen = [x for x in d['rounds'] if x]
    if seen and len(seen) == len(d['rounds']):   # it shows only there, not in the app as it is
        only = ', %s' % ' and '.join('in the dark' if x == 'dark' else 'with %s' % x for x in seen)
    else:
        only = ''
    return Told(head, rest, where, flow, d['look']['screen'], d, seen=only)


def _far(d: dict) -> float:
    """how far a thing went, in points: when a whole page shifts, the one that went furthest says why"""
    a, b = d['before'], d['after']
    return abs(a[0] + a[2] / 2 - b[0] - b[2] / 2) + abs(a[1] + a[3] / 2 - b[1] - b[3] / 2) if a and b else 0.0


def _weight(d: dict) -> int:
    return WEIGHT['gone'] if answer.UNREAD.search(d['says']) else WEIGHT[d['kind']] + 2 * bool(SEVERAL.match(d['what']))


def _key(title: str) -> str:
    return title.casefold()


def result(answers: list[dict], came: dict) -> Result:
    """the answers of all flows as one: a page that two flows pass is one page"""
    out = Result(through=sum(not (a['stopped'] and a['stopped']['side'] == 'before') for a in answers))
    known: dict[tuple, Told] = {}
    state: dict[str, tuple[int, str]] = {}   # a page's worst: 0 the same, 1 only moved, 2 changed, 3 only one app came there
    for i, a in enumerate(answers):
        for told in (tell(d, a['screens'][d['screen']]['title'] if a['screens'] else 'the first screen', i) for d in a['differences']):
            group = told.d['group']
            same = (group, told.d['kind'], told.head, told.rest, _key(told.where), told.seen)
            if group != 'restless' and same in known:
                known[same].again.append(told.ref)
                continue
            known[same] = told
            if told.d['kind'] == 'slower' and group == 'surprise':
                out.slower.append(told)
            else:
                {'surprise': out.surprises, 'asked': out.asked, 'moved': out.moved, 'restless': out.restless}[group].append(told)
        level = [0 if s['before'] and s['after'] else 3 for s in a['screens']]
        for d in a['differences']:
            for at in {*d['screens'], d['look']['screen']}:
                if a['screens']:
                    level[at] = max(level[at], {'moved': 1, 'restless': 0}.get(d['group'], 2))
        for at, (s, n) in enumerate(zip(a['screens'], level, strict=True)):
            have = state.get(_key(s['title']), (-1, ''))
            if n > have[0]:
                state[_key(s['title'])] = (n, s['title'] + (' (%s)' % a['name'] if n == 3 and len(answers) > 1 and at else ''))
    for n, title in state.values():
        {0: out.same_pages, 1: out.moved_pages, 2: [], 3: out.one_sided}[n].append(title)
    out.surprises.sort(key=lambda t: (_weight(t.d), t.flow, t.at, -round(_far(t.d))))
    out.asked.sort(key=lambda t: (_weight(t.d), t.flow, t.at))   # the comment has room for three: what went away is not behind what only grew
    says = {x: [a['name'] for a in answers if x in a['not_looked']] for a in answers for x in a['not_looked']}
    seen = [answer.text(x, 200) for x in came.get('not_looked') or [] if isinstance(x, str)]   # whole flows first: they leave out most
    seen += [x if len(who) == len(answers) else '%s (%s)' % (x.rstrip('.'), some(who)) for x, who in says.items()]
    for a in answers:
        if stop := a['stopped']:
            here = 'the rest of “%s” after “%s”' % (a['name'], stop['step']) if stop['step'] else 'the rest of “%s”' % a['name']
            seen.insert(0, here + (', where the new app stopped' if stop['side'] == 'after' else ', where the old app stops too'))
    out.unsure = list(dict.fromkeys(x.rstrip('.') + (' (%s)' % a['name'] if len(answers) > 1 else '') + '.' for a in answers for x in a['unsure']))
    if out.one_sided:
        seen.insert(0, '%s %s' % (count(len(out.one_sided), 'page'), ONE_SIDED))
    out.not_looked = list(dict.fromkeys(x.rstrip('.') for x in seen if x))
    if isinstance(of := came.get('flows'), int) and len(answers) <= of < 10_000:
        out.flows = '%d of %s' % (len(answers), count(of, 'flow'))
    return out


def some(names: list[str], most: int = 2) -> str:
    return ', '.join(names[:most]) + (' and %d more' % (len(names) - most) if len(names) > most else '')


def times(n: int) -> str:
    return {1: 'once', 2: 'twice'}.get(n, '%d times' % n)


def rest_of_it(r: Result) -> str:
    """what stayed: 'Nothing else changed on 14 pages.'"""
    n, m = len(r.same_pages), len(r.moved_pages)
    changed = r.surprises or r.asked or r.slower
    parts = []
    if n:
        parts.append('%s %schanged on %s.' % ('Nothing' if r.through else 'Until they stopped, nothing', 'else ' if changed or m else '', count(n, 'page')))
    if m:
        parts.append('On %s things only moved.' % count(m, 'page' if not n else 'more page', 'pages' if not n else 'more pages'))
    return ' '.join(parts) or 'Every page that was looked at changed.'
