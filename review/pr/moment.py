#!/usr/bin/env python3
"""The one answer about a change, for whoever shows it to a person: was it reached, the step where the two versions part, what else differs in order
of harm, what was not checked. The format is `frostline.review-moment/1` in review/FORMAT.md.

  moment.py EVIDENCE [--pull PULL.json] [--marks MARKS.json] [--place PREFIX] [--memory DIR] [--out FILE]

It reads the evidence of play.py and needs no phone. The words of an app, a flow and a pull request are only ever text here. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer  # noqa: E402
import asked as ask  # noqa: E402
import memory  # noqa: E402

FORMAT = 'frostline.review-moment/1'
HARM = {'crash': 0, 'error': 0, 'stuck': 1, 'dead': 1, 'place': 2, 'gone': 3, 'only_new': 4, 'new': 5, 'text': 5, 'look': 6, 'motion': 7, 'moved': 7, 'slower': 8}
KIND = {'crash': 'crash', 'error': 'error', 'noeffect': 'dead', 'stopped': 'stuck', 'gone': 'gone', 'new': 'new', 'text': 'text', 'look': 'look', 'size': 'look', 'area': 'look',
        'timing': 'motion', 'flash': 'motion', 'moved': 'moved', 'spacing': 'moved', 'slower': 'slower'}
NEVER_MOST = 20


def label(words: str) -> str:
    """an element's words without what only a font can draw"""
    return answer.text(re.sub(r'[\ue000-\uf8ff]', '', words).strip(' ,'), 120)


def place_of(words: list[str], prefix: str) -> str | None:
    return next((w[len(prefix):] for w in words if w.startswith(prefix) and len(w) > len(prefix)), None) if prefix else None


def called(place: str | None, title: str) -> str:
    """what a person would call a page: the last part of its place, or its title"""
    if not place:
        return label(title) or 'the page'
    path, _, query = place.partition('?')
    last = query.rpartition('=')[2] or path.rstrip('/').rpartition('/')[2]
    return re.sub(r'[-_]+', ' ', last).strip().capitalize() or 'the first page'


class Flow:
    """one flow's answer with the questions that are asked of it"""

    def __init__(self, a: dict, prefix: str) -> None:
        self.a, self.key = a, a['key']
        self.places = [[place_of(words, prefix) for words in s['words']] for s in a['screens']]
        self.ran = a['ran']

    def act(self, at: int) -> dict | None:
        """the input that led to this screen, in the words of the thing it touched"""
        if not 0 < at < len(self.a['screens']):
            return None
        s = self.a['screens'][at]
        verb, _, target = s['into'].partition(' ')
        by = s['by'] or {}
        # the name that a flow calls a thing by may be an id: only what stands on the screen is a label
        words = {label(w) for side in self.a['screens'][at - 1]['words'] for w in side}
        said = label(by.get('label') or '') or (label(target) if label(target) in words else '')
        return {'verb': 'link' if verb in ('openUrl', 'open') else verb, 'label': said, 'frame': by.get('frame'), 'point': by.get('point'), 'screen': at - 1}

    def ran_before(self, at: int) -> bool:
        """whether a marked place ran on the way to this screen or to one before it"""
        return any(self.ran[:at + 1])

    def sides(self, at: int) -> dict:
        s = self.a['screens'][at] if at < len(self.a['screens']) else {'before': None, 'after': None, 'title': ''}
        out = {}
        for n, side in enumerate(('before', 'after')):
            place = self.places[at][n] if at < len(self.places) else None
            out[side] = {'place': place, 'title': called(place, s['title']), 'picture': 'flows/%s/%s' % (self.key, s[side].relative_to(s[side].parents[1]).as_posix())} if s[side] else None
        return out

    def both_stop(self) -> bool:
        """Whether the new version stopped with the old one. The answer names the old one then, and only what came after says that the new one went on."""
        stop = self.a['stopped']
        return bool(stop) and stop['side'] == 'before' and not any(s['after'] and not s['before'] for s in self.a['screens'][stop['screen']:])

    def missed(self, at: int, found: list[dict]) -> str | None:
        """What the steps looked for and a person only reads, on a page that stands there as full as the old one: then the page is another, and nobody is stuck.
        A button that is gone is no such thing: who wanted it cannot go on."""
        stop = self.a['stopped']
        want = re.match(r'“(.+)” is not on the screen', stop['says'])
        old, new = self.a['screens'][at]['words'] if at < len(self.a['screens']) else ([], [])
        if not want or self.parts(at) or len(new) < 3 or 2 * len(new) < len(old) or want[1] not in old or want[1] in new:
            return None
        button = want[1] + ' button'
        return None if any(d['what'] == button or '“%s”' % button in d['says'] for d in found) else want[1]

    def parts(self, at: int) -> bool:
        """whether the two versions are on different pages here, by the names the app gives them"""
        old, new = self.places[at] if at < len(self.places) else (None, None)
        return bool(old and new and old != new)


def boxes(found: list[dict], side: str) -> list[float] | None:
    """the box around what differs on this side"""
    all_ = [d[side] for d in found if d[side]]
    if not all_:
        return None
    x, y = min(b[0] for b in all_), min(b[1] for b in all_)
    return [round(v, 1) for v in (x, y, max(b[0] + b[2] for b in all_) - x, max(b[1] + b[3] for b in all_) - y)]


def sentence(d: dict) -> str:
    what, says = label(d['what']), label(d['says']).rstrip('.')
    if d['kind'] == 'text' and d['was'] and d['now']:
        return '“%s” was “%s”.' % (label(d['now']), label(d['was']))
    if d['kind'] in ('gone', 'new') and not says.startswith(('Another screen', '“')):
        return '%s %s.' % (ask_quote(what), 'is gone' if d['kind'] == 'gone' else 'is new')
    if re.match(r'\d+ things|The spacing changed|A flash on', what):
        return says + '.'
    return '%s: %s.' % (ask_quote(what), says) if what and says else (says or what) + '.'


def ask_quote(words: str) -> str:
    return words if words.startswith(('“', 'The app', 'The new')) else '“%s”' % words


def weak(d: dict) -> bool:
    """a picture that differs in no way that has a name: one that was still loading, most often"""
    return d['kind'] in ('look', 'area') and d['says'].rstrip('.') in ('It looks different', 'looks different') or bool(re.match(r'\d+ things$', d['what'])) and d['kind'] == 'look'


def moments(f: Flow, aside: list[dict], marks: dict, known: memory.Known | None, said: list | None = None, sometimes: list[dict] | None = None) -> list[dict]:
    """The places of one flow where the two versions part, one for each cause: what differs on a screen belongs together, and after another page, a stop or a
    dead button all that follows does too."""
    a = f.a
    sometimes = [] if sometimes is None else sometimes   # the old version does it by itself as well, and the change is about just that
    stop = None if f.both_stop() else a['stopped']
    real: dict[int, list[dict]] = {}
    sure = bool(marks.get('whole') and marks['marks'])   # every line of the change that can run would have said so

    def leave(d: dict, at: int, why: str) -> None:
        aside.append({'what': sentence(d), 'why': why, 'flow': f.key, 'step': at})
    for d in a['differences']:
        at = d['screen']
        if d['group'] == 'restless':
            if said and at and not d['once'] and f.ran_before(at) and (because := ask.asked(d, said)):
                sometimes.append({'what': sentence(d), 'asked': because, 'flow': f.key, 'step': at})
            leave(d, at, 'it comes and goes by itself')
        elif sure and not f.ran_before(at):
            leave(d, at, 'nothing that the change wrote had run before it')
        elif d['group'] == 'moved' and not any(x['group'] in ('surprise', 'asked') and x['screen'] == at for x in a['differences']):
            real.setdefault(at, []).append(d)
        elif known and (times := known.times(f.a, d)):
            leave(d, at, 'it has come and gone by itself on the old version %s' % times)
        else:
            real.setdefault(at, []).append(d)
    out: list[dict] = []
    apart = next((at for at in range(len(a['screens'])) if f.parts(at) and not (sure and not f.ran_before(at))), None)
    if apart is not None:
        real.setdefault(apart, [])
    if stop:
        real.setdefault(stop['screen'], [])
    for at in sorted(real):
        found = sorted(real[at], key=lambda d: (HARM[KIND[d['kind']]], weak(d)))
        strong = [d for d in found if not weak(d)]
        side, here = f.sides(at), bool(stop) and stop['screen'] == at
        act = f.act(at)
        does = ('After “%s” ' % act['label'] if act['label'] else 'Here ') if act else 'At the start '
        end = False
        if f.parts(at):
            kind, end = 'place', True
            says = '%sthe new version goes to %s. The old one goes to %s.' % (does, side['after']['title'] if side['after'] else '?', side['before']['title'] if side['before'] else '?')
        elif here and stop['side'] == 'before':
            kind, end, says = 'only_new', True, ('The old version ends by itself at “%s”. The new one goes on.' if stop['why'] == 'crash' else 'The old version cannot get further than “%s”. The new one goes on.') % (label(stop['step']) or 'the start')
        elif here and not any(KIND[d['kind']] in ('crash', 'error', 'dead') for d in found) and (lacks := f.missed(at, found)):
            strong.sort(key=lambda d: d['kind'] != 'gone')
            kind, end, says = 'gone', True, '“%s” is gone.' % label(lacks)
        elif here and not any(KIND[d['kind']] in ('crash', 'error', 'dead') for d in found):
            kind, end, says = 'stuck', True, 'The new version cannot get further than “%s”. The old one goes on.' % (label(stop['step']) or 'the start')
        elif not strong:
            for d in found:
                leave(d, at, 'only a picture differs, and nothing says how')
            continue
        else:
            kind, says = KIND[strong[0]['kind']], sentence(strong[0])
            end = kind in ('crash', 'dead') or strong[0]['says'].startswith('Another screen')
            kind = 'place' if strong[0]['says'].startswith('Another screen') else kind
        because = next((d['because'] for d in found if d.get('because')), None)
        same = [d for d in strong if KIND[d['kind']] == KIND[strong[0]['kind']]] if strong else []
        whole = kind in ('place', 'only_new', 'stuck', 'crash')
        rest = [sentence(d) for d in strong if sentence(d) != says]
        out.append({'id': '%s-s%d' % (f.key.partition('-')[0], at), 'kind': kind, 'harm': HARM[kind], 'asked': because, 'flow': {'key': f.key, 'name': a['name'], 'file': a['steps']['file']}, 'step': at,
                    'way': [x for x in (f.act(k) for k in range(1, at)) if x], 'act': act, **side, 'part': {'before': None, 'after': None} if whole else {k: boxes(same, k) for k in ('before', 'after')},
                    'says': says, 'with': list(dict.fromkeys(rest)), 'also': [], 'plays': {k: a[k]['plays'] for k in ('before', 'after')}, 'screens': sorted({k for d in found for k in d['screens']} | {at})})
        if end:   # what comes after it is another path: it says nothing by itself
            for later in [k for k in real if k > at]:
                out[-1]['with'] += [s for s in dict.fromkeys(sentence(d) for d in real[later] if not weak(d)) if s not in out[-1]['with']]
            break
    return out


def reached(flows: list[Flow], marks: dict | None) -> dict:
    stops = [f for f in flows if f.a['stopped']]
    stopped = None
    if stops:
        s, a = stops[0].a['stopped'], stops[0].a
        act = stops[0].act(s['screen'])
        stopped = {'flow': a['name'], 'step': s['screen'], 'label': act['label'] if act else '', 'says': label(s['says']), 'side': 'both' if stops[0].both_stop() else s['side']}
    if not marks or not marks.get('marks'):
        return {'known': False, 'yes': False, 'marks': 0, 'ran': 0, 'uses': False, 'never': [], 'stopped': stopped}
    ran = {name for f in flows for names in f.ran for name in names}
    never = [m for m in marks['marks'] if m.get('id') not in ran]
    return {'known': True, 'yes': len(never) < len(marks['marks']), 'marks': len(marks['marks']), 'ran': len(marks['marks']) - len(never),
            'uses': all(str(m.get('why')).startswith('uses ') for m in marks['marks'] if m.get('id') in ran) and len(never) < len(marks['marks']),   # no line of the change itself, only what uses it
            'never': [{'file': answer.text(m.get('file'), 200), 'line': m.get('line'), 'in': answer.text(m.get('in'), 80), 'code': answer.text(m.get('code'), 120)} for m in never[:NEVER_MOST]], 'stopped': stopped}


def merged(found: list[dict]) -> list[dict]:
    """one for each cause, the worst first: the same on two paths, or on the next page of one, is one"""
    out: dict[tuple, dict] = {}
    for m in sorted(found, key=lambda m: (m['harm'], m['asked'] is None, m['flow']['key'], m['step'])):
        key = (m['kind'], re.sub(r'\d+', '0', m['says']))
        if was := out.get(key):
            if m['flow']['name'] != was['flow']['name'] and m['flow']['name'] not in was['also']:
                was['also'].append(m['flow']['name'])
            was['with'] += [s for s in m['with'] if s not in was['with']]
        else:
            out[key] = m
    return list(out.values())


def moment(answers: list[dict], came: dict, pull: dict, marks: dict | None = None, prefix: str = '', known: memory.Known | None = None) -> dict:
    ask.sort(answers, str(pull.get('title') or ''), str(pull.get('body') or ''))
    flows, aside = [Flow(a, prefix) for a in answers], []
    sign = (marks or {}).get('sign')   # what the app says all the time: where that was not heard, "it never ran" is not known
    deaf = bool(sign) and not any(sign in names for f in flows for names in f.ran)
    full = any('...' in names for f in flows for names in f.ran)   # the app named more than an answer holds: a name that is missing says nothing
    if full and marks:
        named = {n for f in flows for names in f.ran for n in names}
        marks = {**marks, 'whole': False, 'marks': [m for m in marks['marks'] if m.get('id') in named]}
    marks = None if deaf else marks
    for f in flows:
        f.ran = [[n for n in names if n != sign] for names in f.ran]
    words, sometimes = ask.sentences(str(pull.get('title') or ''), ''), []   # the title says what it is about, a long text names everything
    found = merged([m for f in flows for m in moments(f, aside, marks or {}, known, words, sometimes)])
    there = reached(flows, marks)
    through = sum(not (a['stopped'] and a['stopped']['side'] == 'before') for a in answers)
    if there['known'] and not there['yes'] or not there['known'] and not found and not through:
        aside += [{'what': m['says'], 'why': 'the changed code never ran', 'flow': m['flow']['key'], 'step': m['step']} for m in found]
        state, found = 'not_reached', []
    else:
        looked = [f for f in flows if not there['known'] or f.ran_before(len(f.a['screens']))]   # the steps in which the change ran
        state = 'broke' if any(m['harm'] < HARM['place'] for m in found) else 'changed' if found else 'part' if there['never'] or there['uses'] or looked and all(f.both_stop() for f in looked) else 'same'
    for m in found:
        m.pop('screens')
    left = [answer.text(x, 300) for x in came.get('not_looked') or [] if isinstance(x, str)]
    left += ['which changed places ran: nothing was heard from the app'] if deaf else []
    left += ['which changed places ran: the app named more than an answer holds'] if full else []
    left += list(dict.fromkeys(x for a in answers for x in a['not_looked'] if all(x in b['not_looked'] for b in answers)))
    left += list(dict.fromkeys(x for a in answers for x in a['unsure']))
    return {'format': FORMAT, 'state': state, 'reached': there, 'changes': found, 'sometimes': [x for k, x in enumerate(sometimes) if x['what'] not in [y['what'] for y in sometimes[:k]]], 'set_aside': aside, 'not_checked': left, 'flows': {'played': len(answers), 'through': through}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('evidence', type=Path)
    ap.add_argument('--pull', type=Path)
    ap.add_argument('--marks', type=Path)
    ap.add_argument('--place', default='', help='the beginning of the label in which the app names its page')
    ap.add_argument('--memory', type=Path, help="what earlier runs said, as play.py --memory keeps it")
    ap.add_argument('--out', type=Path)
    a = ap.parse_args(argv)
    try:
        _, came, answers = answer.evidence(a.evidence)
        said = moment(answers, came, answer.read_json(a.pull) if a.pull else {}, answer.read_json(a.marks) if a.marks else None, a.place, memory.Known(a.memory) if a.memory else None)
    except (answer.Wrong, OSError) as err:
        print('moment.py: refused: %s' % err, file=sys.stderr)
        return 2
    text = json.dumps(said, indent=1, ensure_ascii=False) + '\n'
    if a.out:
        a.out.write_text(text)
    else:
        print(text, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
