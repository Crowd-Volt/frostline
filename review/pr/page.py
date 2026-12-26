"""The page behind the comment: one phone that comes apart only where the two apps differ, and what was not looked at. One folder, opened from
the disk or from any address: index.html and pictures/SUM.png, each picture named by its own SHA-256. It loads nothing from the network,
and no word of an app, a flow or a pull request becomes markup or script. Stdlib only."""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import tell  # noqa: E402
from answer import LIST, SUM, SUM_BY_HAND, sum_of, text  # noqa: E402
from diff import commits  # noqa: E402
from tell import Result, Told, count  # noqa: E402

HERE = Path(__file__).resolve().parent
PREDICATE = 'https://github.com/crowd-volt/frostline/review-verdict/v1'   # what preview/say/action.yml signs
ONE_PAGE = 3         # so many differences of one page stand open, the others behind a line
FRAMES_MOST = 150      # pictures of one movement, each side
e = html.escape
ARROW = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="%s"/></svg>'
LEFT, RIGHT = ARROW % 'M12.8 4.3 7.1 10l5.7 5.7-1.5 1.4L4.2 10l7.1-7.1z', ARROW % 'm7.2 15.7 5.7-5.7-5.7-5.7 1.5-1.4 7.1 7.1-7.1 7.1z'


class Pictures:
    """copies a picture once and names it by its sum"""

    def __init__(self, out: Path) -> None:
        self.out, self.known = out / 'pictures', {}
        self.out.mkdir(parents=True, exist_ok=True)

    def put(self, path: Path | None) -> str | None:
        if path is None:
            return None
        if path not in self.known:
            data = path.read_bytes()
            name = sum_of(data) + '.png'
            (self.out / name).write_bytes(data)
            self.known[path] = 'pictures/' + name
        return self.known[path]


def _percent(box: list[float] | None, points: list[float]) -> list[float] | None:
    if not box:
        return None
    (x0, x1), (y0, y1) = ((min(max(box[k], 0), points[k]), min(max(box[k] + box[k + 2], 0), points[k])) for k in (0, 1))   # what of it is on the screen
    return [round(100 * v, 3) for v in (x0 / points[0], y0 / points[1], (x1 - x0) / points[0], (y1 - y0) / points[1])]


def _flows(answers: list[dict], pictures: Pictures) -> list[dict]:
    out = []
    for n, a in enumerate(answers):
        screens = [{'title': s['title'], 'into': s['into'], 'differs': []} for s in a['screens']]
        for d in a['differences']:
            for at in sorted({*d['screens'], d['look']['screen']}) if d['group'] != 'restless' and screens else []:
                screens[at]['differs'].append('f%d-%s' % (n + 1, d['id']))
        for shown, s in zip(screens, a['screens'], strict=True):
            shown['after'] = pictures.put(s['after'])
            shown['before'] = shown['after'] if s['before'] and s['after'] and not shown['differs'] else pictures.put(s['before'])
        if (stop := a['stopped']) and screens:
            screens[stop['screen']]['last'] = stop['side']
        moves = {}
        for m in a['motions']:
            same = m['group'] == 'same'
            sides = {k: [[ms, pictures.put(p)] for ms, p in (m[k] or {'frames': []})['frames'][:FRAMES_MOST]] for k in ('before', 'after')}
            apart = not same or screens[m['screen']]['differs'] or (m['screen'] and screens[m['screen'] - 1]['differs'])
            moves[str(m['screen'])] = {'same': same, 'before': sides['before'] if apart else [], 'after': sides['after']}
        out.append({'name': a['name'], 'tall': round(a['points'][1] / a['points'][0], 4), 'screens': screens or [
            {'title': 'Nothing was shown', 'into': '', 'before': None, 'after': None, 'differs': []}], 'moves': moves})
    return out


def _crop(src: str | None, box: list[float] | None, at: tuple[float, float, float, float], points: list[float], words: str) -> str:
    x, y, w, h = at
    if not src:
        return '<span><span class="crop none" style="aspect-ratio:%g/%g">Not there</span><span class="where">%s</span></span>' % (w, h, words)
    mark = '<i style="left:%.2f%%;top:%.2f%%;width:%.2f%%;height:%.2f%%"></i>' % (
        100 * (box[0] - x) / w, 100 * (box[1] - y) / h, 100 * box[2] / w, 100 * box[3] / h) if box else ''
    return ('<span><span class="crop" style="aspect-ratio:%g/%g"><img src="%s" alt="%s" loading="lazy" style="width:%.2f%%;left:%.2f%%;top:%.2f%%">%s</span>'
            '<span class="where">%s</span></span>') % (w, h, e(src), words, 100 * points[0] / w, -100 * x / w, -100 * y / h, mark, words)


def _around(boxes: list[list[float]], points: list[float]) -> tuple[float, float, float, float]:
    """the part of the screen that shows these places and some of what is around them"""
    x0, y0, x1, y1 = min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    w, h = min(points[0], max(180, x1 - x0 + 40)), min(points[1], max(110, y1 - y0 + 48))
    h = min(points[1], max(h, w * .5))
    return max(0, min(points[0] - w, (x0 + x1 - w) / 2)), max(0, min(points[1] - h, (y0 + y1 - h) / 2)), w, h


def _item(t: Told, answers: list[dict], pictures: Pictures, shown: bool) -> str:
    a, d = answers[t.flow], t.d
    where = 'On ' + t.where + t.seen + (', %s' % a['name'] if len(answers) > 1 else '')
    more = len(d['screens']) - 1
    parts = ['<b>%s</b> %s' % (e(t.line[0]), e(t.line[1])), '<span class="where">%s</span>' % e(
        where + (' and %s' % count(more, 'more screen') if more else '') + (', and in %s' % count(len(t.again), 'more flow') if t.again else ''))]
    if d.get('because'):
        parts.append('<span class="where">Named in the pull request: %s</span>' % e(text(d['because'], 160)))
    look = d['look']
    boxes = [b for b in (look['before'], look['after']) if b]
    if shown and boxes and a['screens']:
        s, at = a['screens'][look['screen']], _around(boxes, a['points'])
        parts.append('<span class="crops">%s%s</span>' % tuple(
            _crop(pictures.put(p), look[k], at, a['points'], word) for k, p, word in (
                ('before', s['before'], 'Before'), ('after', d['shown'] or s['after'], 'After, for a moment' if d['shown'] else 'After'))))
    return '<li><button class="item" type="button" data-pick="%s">%s</button></li>' % (e(t.ref), ''.join(parts))


def _group(title: str, told: list[Told], answers: list[dict], pictures: Pictures, cls: str = '', shown: bool = True, fold: bool = False, extra: str = '') -> str:
    if not told:
        return ''
    rows: dict[tuple[int, int], list[str]] = {}
    for t in told:
        rows.setdefault((t.flow, t.at), []).append(_item(t, answers, pictures, shown))
    items = ''.join(row for r in rows.values() for row in (r if fold or len(r) <= ONE_PAGE + 1 else [
        *r[:ONE_PAGE], '<li><details><summary>%s on this page</summary><ul class="list">%s</ul></details></li>' % (count(len(r) - ONE_PAGE, 'more', 'more'), ''.join(r[ONE_PAGE:]))]))
    items = '<ul class="list">%s</ul>%s' % (items, extra)
    if fold:
        return '<section class="%s"><details><summary>%s</summary>%s</details></section>' % (cls, e(title), items)
    return '<section class="%s"><h2>%s</h2>%s</section>' % (cls, e(title), items)


def _times(told: list[Told], answers: list[dict]) -> str:
    rows = []
    for t in told:
        for x in answers[t.flow]['times']:
            if x['slower'] and x['screen'] == t.at and x['before'] and x['after']:
                rows.append('<li>%s: %d ms, was %d ms. The old app took %s to %s ms in %s.</li>' % (
                    e(x['what'] or t.where), x['after']['middle'], x['before']['middle'], *('%d' % x['before'][k] if x['before'][k] is not None else '?' for k in ('low', 'high')),
                    count(x['before']['plays'], 'play')))
    return '<ul class="plain rest">%s</ul><p class="rest">%s</p>' % (''.join(rows), e(tell.TIME_NOTE)) if rows else ''


def _rows(rows: list[tuple[str, str]]) -> str:
    return '<dl>%s</dl>' % ''.join('<dt>%s</dt><dd>%s</dd>' % (e(k), v) for k, v in rows if v)


def _came(answers: list[dict], came: dict, number: str) -> str:
    links = commits({'base_rev': came.get('base_revision'), 'head_rev': came.get('head_revision'), 'repo_url': came.get('repo_url')})
    rows = []
    for (rev, url), side, word in zip(links, ('before', 'after'), ('Old app', 'New app'), strict=True):
        known = came.get(side) if isinstance(came.get(side), dict) else {}
        commit = '<a href="%s">%s</a>' % (e(url), e(rev)) if url else e(rev)
        built = text(known.get('built'), 200)
        files = SUM.fullmatch(str(known.get('files') or ''))
        rows.append((word, 'Commit %s, files <code>%s</code>.%s' % (commit, files[1][:12] if files else answers[0][side]['app'][:12], ' ' + e(built) if built else '')))
    rows += [('Phone', e(', '.join(dict.fromkeys(a['device'] for a in answers if a['device'])))), ('Frostline', e(', '.join(dict.fromkeys(a['kit']['version'].removeprefix('canon ') for a in answers)))),
             ('Steps', '; '.join('%s%s' % (e(a['name']), ' <code>%s</code>' % e(a['steps']['file']) if a['steps']['file'] else '') for a in answers)
              + ('. ' + e(text(came.get('flows_from'), 200)) if came.get('flows_from') else '')),
             ('Played', 'Each flow at least %s on the old app and %s on the new one' % tuple(tell.times(min(a[k]['plays'] for a in answers)) for k in ('before', 'after'))
              if all(a[k]['plays'] for a in answers for k in ('before', 'after')) else ''),
             ('Recordings', e(' '.join(dict.fromkeys(a['proof'] for a in answers if a['proof'])))), ('Evidence', '<code>%s</code>' % number)]
    return '<section class="card"><h2>Where this comes from</h2>%s</section>' % _rows(rows)


def _check(came: dict) -> str:
    repo, signer = text(came.get('repository'), 140), text(came.get('signer'), 300)
    say = ['<p>Every picture here has its own sum as its name, and the evidence holds the list of all sums. The evidence’s number is the sum of that list.</p>',
           '<pre>sha256sum evidence/%s</pre>' % LIST, '<p>An app’s number is the sum of its files, taken before it ran:</p>', '<pre>%s</pre>' % e(SUM_BY_HAND)]
    if re.fullmatch(r'[\w.-]+/[\w.-]+', repo, re.A) and (by := re.fullmatch(r'([\w./-]+\.ya?ml)@(refs/heads/[\w./-]+)', signer, re.A)):
        say += ['<p>GitHub signed that number for this project’s own workflow on %s. This asks GitHub, not this page:</p>' % e(by[2].removeprefix('refs/heads/')),
                '<pre>gh attestation verify evidence/%s --repo %s --signer-workflow %s --source-ref %s --predicate-type %s</pre>' % (LIST, e(repo), e(by[1]), e(by[2]), PREDICATE)]
    else:
        say.append('<p>This evidence is not signed: the sums show that nothing was changed after it was written, and not who wrote it.</p>')
    return '<section class="card"><h2>Check it yourself</h2>%s</section>' % ''.join(say)


def _not_looked(r: Result) -> str:
    rows = [x for x in r.not_looked if not x.endswith(tell.ONE_SIDED)] + ['Pages that these flows do not open, and what lies below the edge of a page', 'Other phones than this one'] + (['%s: only one of the two apps came there' % x for x in r.one_sided])
    return '<section class="card"><h2>Not looked at</h2><ul class="plain">%s</ul></section>' % ''.join('<li>%s</li>' % e(x) for x in dict.fromkeys(rows))


def _stage(answers: list[dict], r: Result) -> str:
    chips = ''
    if len(answers) > 1:
        n = [sum(1 for t in r.surprises + r.slower if t.flow == i) for i in range(len(answers))]
        chips = '<div class="flows">%s</div>' % ''.join('<button type="button" data-flow="%d">%s%s</button>' % (i, e(a['name']), '<em>%d</em>' % n[i] if n[i] else '')
                                                        for i, a in enumerate(answers))
    phone = '<figure class="phone" id="%s"><div class="glass"><img alt="%s" hidden><p class="lost" hidden>This app did not come here</p></div><figcaption>%s</figcaption></figure>'
    return ''.join(['<div class="stage" id="stage">', chips, '<p class="here"><strong id="name"></strong><span id="way"></span></p><div class="phones" id="phones">',
                    phone % ('before', 'The screen in the old app', 'Before'), phone % ('after', 'The screen in the new app', 'After'), '</div><div class="under">'
                    '<div class="film" id="film" hidden><button type="button" id="less" aria-label="One picture back">', LEFT,
                    '</button><input type="range" id="slide" min="0" value="0" aria-label="The movement, picture by picture"><button type="button" id="plus" aria-label="One picture on">', RIGHT,
                    '</button><p><span id="when"></span></p></div><div class="go"><button type="button" id="back">Back</button><button type="button" id="again">Play</button>'
                    '<button type="button" class="next" id="next">Next</button></div><div class="strip" id="strip"></div></div></div>'])


def write(out: Path, r: Result, answers: list[dict], came: dict, number: str, pull: dict) -> None:
    """OUT/index.html and OUT/pictures. PULL is the pull request as GitHub gives it: title, url, number."""
    pictures = Pictures(out)
    everything = r.surprises + r.slower + r.asked + r.moved
    differences = {t.ref: {'flow': t.flow, 'screen': t.at, 'group': t.d['group'], 'kind': t.d['kind'], 'before': _percent(t.d['look']['before'], answers[t.flow]['points']),
                           'after': _percent(t.d['look']['after'], answers[t.flow]['points']), 'shown': pictures.put(t.d['shown'])} for t in everything}
    differences |= {ref: {**differences[t.ref], 'same': t.ref} for t in everything for ref in t.again}   # the same one in another flow
    first = next(iter(r.surprises + r.slower + r.asked), None)
    data = {'flows': _flows(answers, pictures), 'differences': differences, 'first': first.ref if first else None}
    title, url = text(pull.get('title'), 300), pull.get('url')
    called = e(title or 'This change')
    if isinstance(url, str) and re.fullmatch(r'https://[^\s"<>]+', url):
        called = '<a href="%s">%s</a>' % (e(url), called)
    words = [_group('Surprises', r.surprises, answers, pictures), _group('Slower', r.slower, answers, pictures, extra=_times(r.slower, answers)),
             _group('As asked', r.asked, answers, pictures, 'asked') or '<section><h2>As asked</h2><p class="rest">Nothing that changed here is named in the pull request.</p></section>',
             '<section class="rest"><p>%s</p></section>' % e(tell.rest_of_it(r)),
             '<section><h2>Not certain</h2><ul class="plain rest">%s</ul></section>' % ''.join('<li>%s</li>' % e(x) for x in r.unsure) if r.unsure else '',
             _group('Only moved (%d)' % len(r.moved), r.moved, answers, pictures, 'quiet', False, True),
             _group('Not in every play, so not counted (%d)' % len(r.restless), r.restless, answers, pictures, 'quiet', False, True)]
    script = (HERE / 'page.js').read_text()
    body = ['<div class="sheet"><header class="top"><h1>%s</h1><p class="pr">%s</p></header><div class="words">%s</div>' % (e(r.sentence), called, ''.join(words)),
            _stage(answers, r), '<div class="more">', _not_looked(r), _came(answers, came, number), _check(came), '</div></div>',
            '<script type="application/json" id="data">%s</script>' % json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c'),
            '<script>%s</script>' % script]
    allowed = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    (out / 'index.html').write_text(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' file:; style-src \'unsafe-inline\'; script-src \'sha256-%s\'; '
        'base-uri \'none\'; form-action \'none\'"><meta name="referrer" content="no-referrer"><title>%s</title><style>%s</style></head><body>%s</body></html>\n' % (
            allowed, e(text(r.sentence, 60)), (HERE / 'page.css').read_text(), ''.join(body)))
