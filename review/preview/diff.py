#!/usr/bin/env python3
"""A pull request preview: the head commit's app states against the base commit's, state by state.

  diff.py --base DIR --head DIR --out OUT [--ignore REGEX]... [--pr-url URL] [--run-url URL] [--repo-url URL] [--title T]
  diff.py --base IPHONE --head IPHONE --base IPAD --head IPAD --out OUT    the same app on several devices

DIR is a review bundle (bundle.json) or a state map (map.json); states.py reads either. With several pairs the first --base goes
with the first --head, and the page shows each state on every device beside each other, at one scale. OUT gets:

  diff.json     the result (format frostline.preview-diff/1, README.md)
  index.html    one static page: the states added, removed and changed, before and after pictures, the tree diff, and the
                steps that broke. Open it from the folder; it loads nothing from the network.
  assets/       the pictures it shows
  summary.md    the result as markdown, for a job summary or a pull request comment

States pair up by name (a flow's checkpoint id), then by an equal tree hash, then by the most rows in common (at least half).
Rows of an earlier screen that a state fully covers, such as what lies under an open sheet, are left out first (cover.py).
A pair with one tree hash is unchanged. Every bundle and map is untrusted: the pull request's code wrote its labels, so the
page and the markdown show them as text. Exits 0 when the diff was written, whatever it found; 2 on bad input. Stdlib only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import html
import json
import re
import shutil
import sys
from collections import Counter
from os.path import commonprefix
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cover as C    # noqa: E402
import states as S   # noqa: E402

FORMAT = 'frostline.preview-diff/1'
MATCH_MIN = 0.5
SAFE_ID = re.compile(r'[^a-z0-9-]+')


def pair_states(base: S.StateSet, head: S.StateSet) -> tuple[list[tuple[S.State, S.State]], list[S.State], list[S.State]]:
    """(pairs, head only, base only)"""
    pairs: list[tuple[S.State, S.State]] = []
    b_left = list(base.states)
    h_left = list(head.states)
    bn = base.by_name()
    for h in list(h_left):   # 1. the same name
        b = bn.get(h.name) if h.name else None
        if b is not None and b in b_left:
            pairs.append((b, h))
            b_left.remove(b)
            h_left.remove(h)
    for h in list(h_left):   # 2. the same tree: a state the flow renamed, or a crawled node
        b = next((x for x in b_left if x.key == h.key), None)
        if b is not None:
            pairs.append((b, h))
            b_left.remove(b)
            h_left.remove(h)
    # 3. the most rows in common, best first; two named states with different names are never paired here, since a flow
    # that names both sides means them as different states
    cand = sorted(((S.similarity(b.rows, h.rows), bi, hi) for bi, b in enumerate(b_left) for hi, h in enumerate(h_left)
                   if not (b.name and h.name)), key=lambda x: (-x[0], x[1], x[2]))
    used_b, used_h = set(), set()
    for score, bi, hi in cand:
        if score < MATCH_MIN or bi in used_b or hi in used_h:
            continue
        used_b.add(bi)
        used_h.add(hi)
        pairs.append((b_left[bi], h_left[hi]))
    h_only = [h for i, h in enumerate(h_left) if i not in used_h]
    b_only = [b for i, b in enumerate(b_left) if i not in used_b]
    return pairs, h_only, b_only


def texts(rows: list[dict]) -> list[str]:
    return [r['label'] for r in rows if r.get('label')] + [r['value'] for r in rows if r.get('value')]


def text_change(a: list[dict], b: list[dict]) -> dict:
    pool: dict[str, int] = {}
    for t in texts(a):
        pool[t] = pool.get(t, 0) + 1
    added = []
    for t in texts(b):
        if pool.get(t, 0) > 0:
            pool[t] -= 1
        else:
            added.append(t)
    removed = [t for t, n in pool.items() for _ in range(n)]
    return {'added': added, 'removed': removed}


def only_in(rows: list[dict], others: list[dict], *keys: str) -> list[dict]:
    """the rows that the other screen does not have, by these fields; of three equal ones against two, the last"""
    there, out = Counter(tuple(r.get(k) for k in keys) for r in others), []
    for r in rows:
        what = tuple(r.get(k) for k in keys)
        there[what] -= 1
        if there[what] < 0:
            out.append(r)
    return out


def reworded(a: list[dict], b: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """What became of a screen's text, as a person would say it: (“58.0.9” is now “59.0.2”, …), (“Help”, …) that went and (“Copy”, …) that
    came. A text that both screens have is not said, wherever it stands and whatever its role. One text follows another when its row has
    the same role and stands at the same height; of two such, the nearer one."""
    all_a, all_b = Counter(texts(a)), Counter(texts(b))
    for keys in (('role', 'label', 'value'), ('label', 'value')):
        a, b = only_in(a, b, *keys), only_in(b, a, *keys)

    def word(t: str | None, start: int = 0) -> str:
        return '“%s”' % clip(('…' if start else '') + t[start:], 40) if t else 'empty'

    def became(old: str | None, new: str | None) -> str:   # two long texts from shortly before the place where they part
        start = max(0, len(commonprefix([old or '', new or ''])) - 12) if max(len(old or ''), len(new or '')) > 40 else 0
        return '%s is now %s' % (word(old, start), word(new, start))

    def apart(i: int, j: int) -> int | None:   # how far along the line, None when not on one line or not of one role
        (x, y), (u, v) = a[i].get('at') or (None, None), b[j].get('at') or (None, None)
        return abs((u or 0) - (x or 0)) if y is not None and y == v and a[i]['role'] == b[j]['role'] else None
    pairs: dict[int, int] = {}
    taken: set[int] = set()   # the nearest two first
    for _, i, j in sorted((far, i, j) for i in range(len(a)) for j in range(len(b)) if (far := apart(i, j)) is not None):
        if i not in pairs and j not in taken:
            pairs[i] = j
            taken.add(j)
    now = [(word(a[i]['label']) + ': ' + became(a[i].get('value'), b[j].get('value'))) if a[i]['label'] == b[j]['label'] else became(a[i]['label'], b[j]['label'])
           for i, j in sorted(pairs.items())]
    old, new = Counter(texts([r for i, r in enumerate(a) if i not in pairs])), Counter(texts([r for j, r in enumerate(b) if j not in taken]))
    fewer, more = all_a - all_b, all_b - all_a   # of the whole screens: a text that is there as often as before has not gone
    gone, came = [t for t in old - new if t in fewer], [t for t in new - old if t in more]
    for t in list(gone):   # a long text that moved and changed after its first 40 letters
        alike = next((c for c in came if word(c) == word(t)), None)
        if alike is not None:
            now.append(became(t, alike))
            gone.remove(t)
            came.remove(alike)
    return list(dict.fromkeys(now)), list(dict.fromkeys(map(word, gone))), list(dict.fromkeys(map(word, came)))


def tree_diff(a: list[dict], b: list[dict]) -> list[str]:
    return [line for line in difflib.unified_diff([S.row_line(r) for r in a], [S.row_line(r) for r in b], 'base', 'head',
                                                  n=2, lineterm='')][2:]


KINDS = {'ago': 'an age', 'time': 'a time', 'date': 'a date', 'weekday': 'a date', 'timestamp': 'a date', 'id': 'an id',
         'ignored': 'an ignored text'}
NAMED_MAX = 3   # the line stays one line: this many texts by name, the rest as a number


def not_counted(b: S.State, h: S.State) -> dict | None:
    """The rows that are the same but for what a token stands for: {'rows', 'kinds', 'texts': [{'before', 'after', 'rows'}]}.
    They never make a change. A row that also moved or changed otherwise is the tree diff's, not one of these."""
    said: list[dict[str, list[str]]] = []
    for s in (b, h):
        there, by_line = Counter(S.row_line(r) for r in s.rows), {}
        for line, text in s.tokened:
            if there[line] > 0:
                there[line] -= 1
                by_line.setdefault(line, []).append(text)
        said.append(by_line)
    texts: Counter = Counter()
    kinds = set()
    for line, before in said[0].items():
        after = said[1].get(line, [])
        old, new = Counter(before) - Counter(after), Counter(after) - Counter(before)
        apart = list(zip(old.elements(), new.elements(), strict=False))   # one more of a row on one side is the tree diff's
        texts.update(apart)
        if apart:
            kinds |= {KINDS[k] for k in re.findall('<(%s)>' % '|'.join(KINDS), line)}
    if not texts:
        return None
    return {'rows': texts.total(), 'kinds': [k for k in dict.fromkeys(KINDS.values()) if k in kinds],
            'texts': [{'before': x, 'after': y, 'rows': n} for (x, y), n in texts.items()]}


def not_counted_line(entry: dict) -> str | None:
    """'2 rows differ only in an age and are not counted: “30s” → “60s”, …'"""
    nc = entry.get('not_counted')
    if not nc:
        return None

    def near(t: str, start: int) -> str:   # a long text from shortly before the place where the two part
        return clip(('…' if start else '') + t[start:], 40)
    named = []
    for t in nc['texts'][:NAMED_MAX]:
        start = max(0, len(commonprefix([t['before'], t['after']])) - 12) if max(len(t['before']), len(t['after'])) > 40 else 0
        named.append('“%s” → “%s”%s' % (near(t['before'], start), near(t['after'], start), ' (%d rows)' % t['rows'] if t['rows'] > 1 else ''))
    more = len(nc['texts']) - NAMED_MAX
    return '%s only in %s and %s not counted: %s%s.' % (
        '1 row differs' if nc['rows'] == 1 else '%d rows differ' % nc['rows'], ' or '.join(nc['kinds']),
        'is' if nc['rows'] == 1 else 'are', ', '.join(named), ' and %d more' % more if more > 0 else '')


def side(s: S.State | None) -> dict | None:
    if s is None:
        return None
    return {'name': s.name, 'label': s.label, 'key': s.key, 'step': s.step, 'into': s.into, 'rows': len(s.rows)}


def diff(base: S.StateSet, head: S.StateSet) -> dict:
    pairs, h_only, b_only = pair_states(base, head)
    out = []
    for b, h in pairs:
        b, h, under = C.under(b, h, pairs)
        if b.key == h.key:
            out.append({'class': 'unchanged', 'base': b, 'head': h})
        else:
            out.append({'class': 'changed', 'base': b, 'head': h, 'similarity': round(S.similarity(b.rows, h.rows), 3),
                        'text': text_change(b.rows, h.rows), 'tree_diff': tree_diff(b.rows, h.rows)})
        if under:
            out[-1]['under'] = under
    for h in h_only:
        not_reached = bool(h.name and base.broken and base.declared and h.name in base.declared)
        out.append({'class': 'not-reached-base' if not_reached else 'added', 'base': None, 'head': h})
    for b in b_only:
        # removed only when the head flow no longer declares it; a broken head run just did not get there
        declared = head.declared if head.declared is not None else None
        not_reached = bool(b.name and ((declared and b.name in declared) or (declared is None and head.broken)))
        out.append({'class': 'not-reached' if not_reached else 'removed', 'base': b, 'head': None})
    for e in out:
        if e['base'] and e['head'] and (nc := not_counted(e['base'], e['head'])):
            e['not_counted'] = nc
    rank = {s.name or s.key: s.order for s in head.states}
    out.sort(key=lambda e: (rank.get((e['head'] or e['base']).name or (e['head'] or e['base']).key, 10_000 + (e['base'] or e['head']).order)))
    broken = []
    if head.broken:
        broken.append({'side': 'head', **{k: v for k, v in head.broken.items() if k != 'image_path'}})
    if base.broken and not head.broken:
        broken.append({'side': 'base', 'fixed': True, **{k: v for k, v in base.broken.items() if k != 'image_path'}})
    return {'entries': out, 'broken': broken}


def under_lines(entry: dict) -> list[str]:
    """what lies under a screen, one sentence each: what was set aside, or that a cover came or went"""
    out = []
    for u in entry.get('under') or []:
        if u['base'] == u['head']:
            out.append('%s is under this screen, fully covered: its rows are not compared here.' % u['screen'])
        else:
            out.append('%s is under this screen: %s.' % (u['screen'], 'fully covered before, in sight after' if u['base'] == 'covered'
                                                         else 'in sight before, fully covered after'))
    return out


def counts(entries: list[dict]) -> dict:
    c = {k: 0 for k in ('added', 'removed', 'changed', 'unchanged', 'not-reached', 'not-reached-base')}
    for e in entries:
        c[e['class']] += 1
    return c


def verdict(result: dict) -> str:
    if any(b['side'] == 'head' for b in result['broken']):
        return 'broken'
    c = counts(result['entries'])
    return 'changed' if c['added'] or c['removed'] or c['changed'] or result['broken'] else 'clean'


def sentence(result: dict) -> str:
    c = counts(result['entries'])
    parts = []
    for b in result['broken']:
        if b['side'] == 'head':
            parts.append('The flow broke at step %s%s.' % (b.get('step', '?'), ': %s' % b['error'] if b.get('error') else ''))
        else:
            parts.append('Fixes the flow: the base broke at step %s, the head passes.' % b.get('step', '?'))
    verbs = [('Adds', c['added']), ('changes', c['changed']), ('removes', c['removed'])]
    nz = [(v, n) for v, n in verbs if n]
    if nz:
        words = ['%s %d %s' % (nz[0][0].capitalize(), nz[0][1], 'screen' if nz[0][1] == 1 else 'screens')]
        words += ['%s %d' % (v.lower(), n) for v, n in nz[1:]]
        parts.append(', '.join(words) + '.')
    elif not result['broken']:
        parts.append('No change in %d %s.' % (len(result['entries']), 'state' if len(result['entries']) == 1 else 'states'))
    tail = []
    if c['unchanged'] and (nz or result['broken']):
        tail.append('%d unchanged' % c['unchanged'])
    if c['not-reached']:
        tail.append('%d not reached' % c['not-reached'])
    if tail:
        parts.append(' · '.join(tail) + '.')
    return ' '.join(parts)


# --- markdown (untrusted text shown as typed, by the rule of canon/ci/action/md.sh: every ASCII punctuation escaped, and a
# zero-width space in what GitHub reads all the same: @name, #1, GH-1, $5 … $6) ----------------------------------------
def md(t) -> str:
    t = re.sub(r'[\r\n\t]', ' ', str(t))
    t = re.sub(r'([!-/:-?\[-`{-~])', r'\\\1', t)
    t = re.sub(r'@|\\#|gh\\-(?=\d)', r'\g<0>&#8203;', t, flags=re.I | re.A)
    return t.replace('\\$', '&#8203;\\$&#8203;')


def clip(t: str, n: int = 80) -> str:
    return t if len(t) <= n else t[:n - 1] + '…'


def commits(meta: dict) -> list[tuple[str, str | None]]:
    """(short name, address) of the base and of the head commit; no address without --repo-url or when it is not a commit's hash"""
    repo, out = str(meta.get('repo_url') or '').rstrip('/'), []
    for k in ('base_rev', 'head_rev'):
        rev = str(meta.get(k) or '?')
        known = re.fullmatch(r'https://[^\s"<>()]+', repo) and re.fullmatch(r'[0-9a-f]{7,64}', rev)
        out.append((rev[:12], '%s/commit/%s' % (repo, rev) if known else None))
    return out


RUN = re.compile(r'\b([Rr]un) ([1-9]\d{7,19})\b')


def note(text: str, meta: dict, plain, link) -> str:
    """a note's words, each `run NUMBER` in it a link to that workflow run when --repo-url is known; PLAIN escapes, LINK(address, words) links"""
    repo = str(meta.get('repo_url') or '').rstrip('/')
    if not re.fullmatch(r'https://[^\s"<>()]+', repo):
        return plain(text)
    out, at = '', 0
    for m in RUN.finditer(text):
        out += plain(text[at:m.start()]) + link('%s/actions/runs/%s' % (repo, m[2]), plain(m[0]))
        at = m.end()
    return out + plain(text[at:])


def note_md(text: str, meta: dict) -> str:
    return '_%s_' % note(text, meta, md, lambda url, words: '[%s](%s)' % (words, url))


def commits_md(meta: dict) -> str:
    return 'Base %s, head %s.' % tuple('[`%s`](%s)' % (md(rev), url) if url else '`%s`' % md(rev) for rev, url in commits(meta))


ICON = {'broken': '❌', 'changed': '🔶', 'clean': '✅'}


def in_words(e: dict, most: int = 3) -> str:
    """what became of one state: its texts in words, at most this many, the rest as a number"""
    if e['class'] != 'changed':
        return {'unchanged': 'nothing', 'added': 'new state', 'removed': 'gone from the flow',
                'not-reached': 'the head run did not reach it', 'not-reached-base': 'the base run did not reach it'}[e['class']]
    now, gone, came = reworded(e['base'].rows, e['head'].rows)
    if not now + gone + came:
        return 'the same text, laid out differently (%d lines)' % sum(1 for x in e['tree_diff'] if x[:1] in '+-')
    said, more = [], len(now + gone + came) - most
    for what, words in (('', now), ('gone: ', gone), ('new: ', came)):
        if words[:most]:
            said.append(what + ', '.join(words[:most]))
        most = max(0, most - len(words))
    return '; '.join(said) + (' and %d more' % more if more > 0 else '')


def what_changed(e: dict) -> str:
    """one entry's cell of the summary's table, as markdown"""
    what = md(in_words(e))
    if e.get('under'):
        what = ' '.join([what + '.', *map(md, under_lines(e))])
    return what


def broke_md(b: dict, device: str = '') -> str:
    return '%s**%s** at step %s: %s %s — %s' % (
        md(device) + ': ' if device else '', 'Broke' if b['side'] == 'head' else 'Fixed (the base broke)', md(b.get('step', '?')), md(b.get('cmd') or ''),
        md(clip(str(b.get('target') or ''), 60)), md(clip(str(b.get('error') or ''), 200)))


def summary_md(result: dict, meta: dict) -> str:
    v = verdict(result)
    lines = ['### %s Frostline preview: %s' % (ICON[v], md(sentence(result))), '']
    c = counts(result['entries'])
    lines.append('| State | Base | Head | What changed |')
    lines.append('| --- | --- | --- | --- |')
    for e in result['entries']:
        s = e['head'] or e['base']
        what = what_changed(e)
        lines.append('| %s | %s | %s | %s |' % (md(s.label), '`' + e['base'].key + '`' if e['base'] else '—',
                                                '`' + e['head'].key + '`' if e['head'] else '—', what))
    for b in result['broken']:
        lines += ['', broke_md(b)]
    for n in meta.get('notes') or []:
        lines += ['', note_md(n, meta)]
    aside = sum(1 for e in result['entries'] if e.get('not_counted'))
    if aside:
        lines += ['', 'In %d %s, rows differ only in what changes by itself, such as an age or a time. They are not counted; the page names them.' % (
            aside, 'state' if aside == 1 else 'states')]
    lines += ['', '%d changed · %d added · %d removed · %d unchanged. %s' % (
        c['changed'], c['added'], c['removed'], c['unchanged'], commits_md(meta))]
    return '\n'.join(lines) + '\n'


# --- the page ------------------------------------------------------------------------------------------------------
CSS = '''
:root{--bg:#f7f7f5;--card:#fff;--ink:#1b1c1e;--mute:#62656b;--line:#e4e4e0;--add:#1f7a3d;--add-bg:#e5f4ea;
--del:#b3261e;--del-bg:#fbe9e7;--chg:#9a5b00;--chg-bg:#fdf1dc;--code:#f1f1ee}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#121315;--card:#1b1d20;--ink:#ececea;--mute:#a2a5ab;
--line:#2c2f33;--add:#6fd08e;--add-bg:#173022;--del:#ff8a80;--del-bg:#3a1a18;--chg:#f0b45a;--chg-bg:#33270f;--code:#22252a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px 64px}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:0}
.sub{color:var(--mute);margin:0 0 20px}.what{margin:0 0 20px;padding:0;list-style:none}.sub+.what{margin-top:-12px}.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 24px}
.chip{border-radius:999px;padding:3px 12px;background:var(--card);font-size:13px}
.added{color:var(--add);background:var(--add-bg)}.removed{color:var(--del);background:var(--del-bg)}.changed{color:var(--chg);background:var(--chg-bg)}
section.state{background:var(--card);border-radius:14px;padding:16px;margin:0 0 16px}
.head{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:0 0 12px}.tag{font-size:12px;border-radius:6px;padding:1px 8px}
.key{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--mute)}
.pics{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,280px));gap:16px}
figure{margin:0}figure img{width:100%;border-radius:10px;display:block;background:var(--code)}
figcaption{font-size:13px;color:var(--mute);margin:4px 0 0}.none{aspect-ratio:9/19.5;border-radius:10px;background:var(--code);
display:flex;align-items:center;justify-content:center;color:var(--mute);font-size:13px}
pre{background:var(--code);border-radius:10px;padding:10px 12px;overflow-x:auto;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;margin:12px 0 0}
pre .p{color:var(--add)}pre .m{color:var(--del)}.into{font-size:13px;color:var(--mute);margin:8px 0 0}
details{margin:8px 0 0}summary{cursor:pointer;color:var(--mute);font-size:13px}.unch{display:flex;flex-wrap:wrap;gap:12px}
.unch figure{width:120px}.broke{border-left:4px solid var(--del)}
'''


def _copy(img: Path | None, assets: Path, name: str) -> str | None:
    if img is None:
        return None
    dest = assets / (name + img.suffix.lower())
    shutil.copyfile(img, dest)
    return 'assets/' + dest.name


def _fig(src: str | None, cap: str) -> str:
    if not src:
        return '<figure><div class="none">no picture</div><figcaption>%s</figcaption></figure>' % html.escape(cap)
    return '<figure><img src="%s" alt="%s" loading="lazy"><figcaption>%s</figcaption></figure>' % (
        html.escape(src), html.escape(cap), html.escape(cap))


TOP_MOST = 8   # screens the head of the page names; all are below it


def told(runs: list[tuple[str, dict]]) -> list[str]:
    """each state that is not the same, in words (HTML), for the head of the page; its devices, when it is not so on all of them"""
    lines: dict[tuple[str, str], list[str]] = {}
    for name, result in runs:
        for en in result['entries']:
            if en['class'] != 'unchanged':
                lines.setdefault(((en['head'] or en['base']).label, in_words(en)), []).append(name)
    out = ['<b>%s</b>%s: %s' % (html.escape(label), '' if len(on) == len(runs) else html.escape(' on ' + said_together(on)), html.escape(what))
           for (label, what), on in lines.items()]
    return out[:TOP_MOST] + (['and %d more, below' % (len(out) - TOP_MOST)] if len(out) > TOP_MOST else [])


def _top(meta: dict, said: list[str], what: list[str]) -> list[str]:
    """the head of the page: its title, the result in a line for each of `said`, what changed in words (HTML both), the commits, the links
    and the notes"""
    e = html.escape
    body = ['<h1>%s</h1>' % e(meta.get('title') or 'Preview'), *('<p class="sub">%s</p>' % line for line in said)]
    if what:
        body.append('<ul class="what">%s</ul>' % ''.join('<li>%s</li>' % line for line in what))
    links = []
    for k, label in (('pr_url', 'Pull request'), ('run_url', 'Workflow run')):
        if isinstance(meta.get(k), str) and re.match(r'^https://[^\s"<>]+$', meta[k]):
            links.append('<a href="%s">%s</a>' % (e(meta[k]), label))
    revs = ['<a class="key" href="%s">%s</a>' % (e(url), e(rev)) if url else '<span class="key">%s</span>' % e(rev) for rev, url in commits(meta)]
    body.append('<p class="sub">Base %s · head %s%s</p>' % (*revs, (' · ' + ' · '.join(links)) if links else ''))
    for n in meta.get('notes') or []:
        body.append('<p class="sub">%s</p>' % note(n, meta, e, lambda url, words: '<a href="%s">%s</a>' % (e(url), words)))
    return body


def _broke(b: dict, assets: Path, name: str, device: str = '') -> str:
    e = html.escape
    img = _copy(b.get('_image'), assets, name)
    word = 'The flow broke' if b['side'] == 'head' else 'Fixed: the base broke'
    return '<section class="state broke"><div class="head"><h2>%s at step %s</h2></div><p>%s %s</p><p>%s</p>%s</section>' % (
        e('%s: %s' % (device, word[0].lower() + word[1:])) if device else word, e(str(b.get('step', '?'))), e(str(b.get('cmd') or '')),
        e(str(b.get('target') or '')), e(str(b.get('error') or '')),
        ('<div class="pics">%s</div>' % _fig(img, 'the screen it left')) if img else '')


def _tree(lines: list[str]) -> str:
    out = []
    for ln in lines:
        k = 'p' if ln.startswith('+') else 'm' if ln.startswith('-') else ''
        out.append('<span class="%s">%s</span>' % (k, html.escape(ln)) if k else html.escape(ln))
    return '<pre>%s</pre>' % '\n'.join(out)


def _write(out: Path, body: list[str], css: str) -> None:
    (out / 'index.html').write_text((
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' data:; style-src \'unsafe-inline\'">'
        '<title>Preview diff</title><style>%s</style></head><body><main>%s</main></body></html>\n') % (css, '\n'.join(body)))


TAGS = {'changed': 'changed', 'added': 'added', 'removed': 'removed'}
WORDS = {'not-reached': 'not reached by the head', 'not-reached-base': 'not reached by the base'}


def page(result: dict, meta: dict, out: Path) -> None:
    assets = out / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    e = html.escape
    c = counts(result['entries'])
    body = _top(meta, [e(sentence(result))], told([('', result)]))
    body.append('<div class="chips">%s</div>' % ''.join(
        '<span class="chip %s">%d %s</span>' % (cls, c[k], k.replace('-', ' ')) for k, cls in
        (('changed', 'changed'), ('added', 'added'), ('removed', 'removed'), ('unchanged', ''), ('not-reached', '')) if c[k] or k == 'changed'))
    body += [_broke(b, assets, 'broke-%d' % i) for i, b in enumerate(result['broken'])]
    unchanged, aside = [], []
    for n, en in enumerate(result['entries']):
        s = en['head'] or en['base']
        fid = SAFE_ID.sub('-', (s.name or s.key).lower())[:40] + '-%d' % n
        if en['class'] == 'unchanged':
            unchanged.append(_fig(_copy(en['head'].image, assets, 'same-' + fid), s.label))
            aside += ['<p class="into">%s: %s</p>' % (e(s.label), e(line)) for line in under_lines(en)]
            continue
        cls, word = TAGS.get(en['class'], ''), WORDS.get(en['class'], en['class'])
        keys = ' → '.join(x.key for x in (en['base'], en['head']) if x)
        parts = ['<section class="state" id="%s"><div class="head"><h2>%s</h2><span class="tag %s">%s</span><span class="key">%s</span></div>' % (
            e(fid), e(s.label), cls, e(word), e(keys))]
        parts.append('<div class="pics">%s%s</div>' % (
            _fig(_copy(en['base'].image, assets, 'base-' + fid) if en['base'] else None, 'before (base)'),
            _fig(_copy(en['head'].image, assets, 'head-' + fid) if en['head'] else None, 'after (head)')))
        if s.into:
            parts.append('<p class="into">Reached by: %s</p>' % e(' → '.join(s.into)))
        for line in under_lines(en):
            parts.append('<p class="into">%s</p>' % e(line))
        if en['class'] == 'changed':
            parts.append('<details open><summary>What changed in the screen’s text, and where it stands</summary>%s</details>' % _tree(en['tree_diff']))
        if line := not_counted_line(en):
            parts.append('<p class="into">%s</p>' % e(line))
        parts.append('</section>')
        body.append(''.join(parts))
    quiet = ['<p class="into">%s: %s</p>' % (e(en['head'].label), e(line)) for en in result['entries']
             if en['class'] == 'unchanged' and (line := not_counted_line(en))]
    if quiet:
        quiet = ['<section class="state"><div class="head"><h2>Not counted in the unchanged screens</h2></div>', *quiet, '</section>']
    if unchanged:
        body.append('<section class="state"><div class="head"><h2>Unchanged</h2><span class="key">the same tree hash in both runs</span></div>'
                    '<div class="unch">%s</div>%s</section>' % (''.join(unchanged), ''.join(aside)))
    _write(out, body + quiet, CSS)


# --- several devices ---------------------------------------------------------------------------------------------------
CSS_DEVICES = CSS + '''
main{max-width:1480px}h3{font-size:14px;margin:0;font-weight:600}h3 .tag{font-weight:400;margin-left:8px;background:var(--code)}
h3 .changed{background:var(--chg-bg)}h3 .added{background:var(--add-bg)}h3 .removed{background:var(--del-bg)}
.sub:has(+.sub){margin-bottom:4px}.devices{display:grid;gap:10px 16px;align-items:start}.devices .none{aspect-ratio:auto;min-height:220px}
figure img{box-shadow:0 1px 10px rgba(0,0,0,.16)}
.devices+.devices{margin-top:20px}.devices h3{grid-row:1}.devices figure{grid-row:2}.unch{gap:12px 28px}.unch .pair{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}
@media (max-width:760px){.devices{grid-template-columns:repeat(2,minmax(0,1fr))!important;max-width:none!important}
.devices h3,.devices figure{grid-row:auto;grid-column:auto!important}.devices h3{grid-column:1/-1!important}.devices h3:not(:first-child){margin-top:12px}
.devices .one{grid-column:1/-1!important}}
'''
PHONE_W, SCALE_MOST, SMALL = 402.0, 0.62, 0.28   # points; pixels a point, at most, in a state's row and among the unchanged
ROW_POINTS = 2900   # points a row holds, or the pictures get below half a pixel a point: an iPhone and an iPad, before and after, are 2444
Run = dict   # {'name': the device, 'result': diff()'s, 'base' and 'head': what to_json says of each side}


def device_names(sides: list[tuple[S.StateSet, S.StateSet]]) -> list[str]:
    """what the page calls each pair's device: the name its bundle has, and a number when two have the same"""
    names: list[str] = []
    for i, (base, head) in enumerate(sides):
        said = next((x for x in (head.meta.get('device'), base.meta.get('device')) if isinstance(x, str) and x.strip()), 'Device %d' % (i + 1))
        name = clip(' '.join(said.split()), 40)
        one, k = name, 1
        while one in names:   # (2) and not #2, which GitHub makes a link to issue 2 in the comment
            k += 1
            one = '%s (%d)' % (name, k)
        names.append(one)
    return names


def verdict_of(runs: list[Run]) -> str:
    said = {verdict(r['result']) for r in runs}
    return next(v for v in ('broken', 'changed', 'clean') if v in said)


def said_together(names: list[str]) -> str:
    return ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0]


def sentence_of(runs: list[Run]) -> str:
    """'iPhone 17: Changes 1 screen. iPad (A16): No change in 3 states.', and one sentence for all when it is the same"""
    said: dict[str, list[str]] = {}
    for r in runs:
        said.setdefault(sentence(r['result']), []).append(r['name'])
    return ' '.join('%s: %s' % (said_together(names), line) for line, names in said.items())


def by_state(runs: list[Run]) -> list[tuple[str, dict[str, dict]]]:
    """(label, {device: entry}) for each state, in the order of the first device that has it"""
    rows: dict[str, tuple[str, dict[str, dict]]] = {}
    for r in runs:
        for en in r['result']['entries']:
            s = en['head'] or en['base']
            rows.setdefault(s.name or s.key, (s.label, {}))[1][r['name']] = en
    return list(rows.values())


def summary_md_devices(runs: list[Run], meta: dict) -> str:
    lines = ['### %s Frostline preview on %d devices' % (ICON[verdict_of(runs)], len(runs)), '']
    lines += ['- **%s:** %s %s' % (md(r['name']), ICON[verdict(r['result'])], md(sentence(r['result']))) for r in runs]
    lines += ['', '| State | %s |' % ' | '.join(md(r['name']) for r in runs), '| --- |%s' % (' --- |' * len(runs))]
    for label, on in by_state(runs):
        lines.append('| %s | %s |' % (md(label), ' | '.join(what_changed(on[r['name']]) if r['name'] in on else '—' for r in runs)))
    for r in runs:
        lines += [x for b in r['result']['broken'] for x in ('', broke_md(b, r['name']))]
    for n in meta.get('notes') or []:
        lines += ['', note_md(n, meta)]
    if any(en.get('not_counted') for r in runs for en in r['result']['entries']):
        lines += ['', 'Rows that differ only in what changes by itself, such as an age or a time, are not counted; the page names them.']
    lines += ['', commits_md(meta)]
    return '\n'.join(lines) + '\n'


def in_rows(devices: list[tuple[str, list[str], list[float]]]) -> str:
    """(title, pictures, each one's width in points) of each device, beside each other as far as a row goes. A picture has a column of its
    own, below its device's name; on a narrow screen one device comes after the other. All pictures of a row have one scale."""
    rows: list[list[tuple[str, list[str], list[float]]]] = []
    for one in devices:
        if not rows or sum(w for d in [*rows[-1], one] for w in d[2]) > ROW_POINTS:
            rows.append([])
        rows[-1].append(one)
    out = []
    for row in rows:
        cols, cells = [w for d in row for w in d[2]], []
        at = 1
        for title, figs, widths in row:
            cells.append('<h3 style="grid-column:%d/span %d">%s</h3>' % (at, len(widths), title))
            for i, fig in enumerate(figs):
                cells.append(fig.replace('<figure>', '<figure%s style="grid-column:%d;max-width:%dpx">' % (
                    ' class="one"' if len(figs) == 1 else '', at + i, round(widths[i] * SCALE_MOST)), 1))
            at += len(widths)
        out.append('<div class="devices" style="grid-template-columns:%s;max-width:%dpx">%s</div>' % (
            ' '.join('minmax(0,%gfr)' % w for w in cols), round(sum(cols) * SCALE_MOST + 16 * (len(cols) - 1)), ''.join(cells)))
    return ''.join(out)


def page_devices(runs: list[Run], meta: dict, out: Path) -> None:
    """Each state once, on every device beside each other: an iPad is as much larger as it is."""
    assets = out / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    e = html.escape
    body = _top(meta, ['<b>%s</b> %s' % (e(r['name']), e(sentence(r['result']))) for r in runs],
                told([(r['name'], r['result']) for r in runs]))
    for d, r in enumerate(runs):
        body += [_broke(b, assets, 'broke-%d-%d' % (d, i), r['name']) for i, b in enumerate(r['result']['broken'])]
    same, quiet = [], []
    for n, (label, on) in enumerate(by_state(runs)):
        devices, below, trees = [], {}, []
        for d, r in enumerate(runs):
            en = on.get(r['name'])
            shown = [] if en is None else [(en['head'], '')] if en['class'] == 'unchanged' else [(en['base'], 'before (base)'), (en['head'], 'after (head)')]
            wide = max((s.width or PHONE_W for s, _ in shown if s), default=PHONE_W)
            word = 'no such state' if en is None else WORDS.get(en['class'], en['class'])
            figs = [_fig(_copy(s.image, assets, '%s-%d-%d' % (cap.split(' ')[0] or 'same', n, d)) if s else None, cap or 'before and after') for s, cap in shown]
            devices.append(('%s<span class="tag %s">%s</span>' % (e(r['name']), TAGS.get(en['class'], '') if en else '', e(word)), figs, [wide] * max(1, len(figs))))
            if en is None:
                continue
            lines = ([] if en['class'] == 'unchanged' or not (en['head'] or en['base']).into else [
                'Reached by: %s' % ' → '.join((en['head'] or en['base']).into)]) + under_lines(en) + [x for x in [not_counted_line(en)] if x]
            if en['class'] == 'changed':
                lines.insert(0, in_words(en, 6))
            for line in lines:   # what is said of two devices in the same words is said once
                below.setdefault(line, []).append(r['name'])
            if en['class'] == 'changed':
                trees.append('<details><summary>%s: what changed in the screen’s text, and where it stands</summary>%s</details>' % (e(r['name']), _tree(en['tree_diff'])))
        below = ['<p class="into">%s: %s</p>' % (e(said_together(names)), e(line)) for line, names in below.items()] + trees
        if len(on) == len(runs) and all(en['class'] == 'unchanged' for en in on.values()):
            small = [figs[0].replace('<figure>', '<figure style="width:%dpx">' % round(widths[0] * SMALL)).replace('>before and after<', '>%s<' % e(r['name']))
                     for (_, figs, widths), r in zip(devices, runs, strict=True)]
            same.append('<div><h3>%s</h3><div class="pair">%s</div></div>' % (e(label), ''.join(small)))
            quiet += [line.replace('<p class="into">', '<p class="into">%s, ' % e(label)) for line in below]
            continue
        body.append('<section class="state"><div class="head"><h2>%s</h2></div>%s%s</section>' % (e(label), in_rows(devices), ''.join(below)))
    if same:
        body.append('<section class="state"><div class="head"><h2>Unchanged on every device</h2></div><div class="unch">%s</div>%s</section>' % (''.join(same), ''.join(quiet)))
    _write(out, body, CSS_DEVICES)


def to_json_devices(runs: list[Run], meta: dict) -> dict:
    """the same fields as for one device, each state and each break with its device, and `devices`: one result each"""
    each = [(r['name'], to_json(r['result'], {**meta, 'base': r['base'], 'head': r['head']})) for r in runs]
    total = {k: sum(j['summary'][k] for _, j in each) for k in each[0][1]['summary']}
    return {**each[0][1], 'verdict': verdict_of(runs), 'sentence': sentence_of(runs), 'summary': total,
            'devices': [{'name': n, **{k: j[k] for k in ('verdict', 'sentence', 'summary', 'base', 'head')}} for n, j in each],
            'broken': [{'device': n, **b} for n, j in each for b in j['broken']], 'states': [{'device': n, **s} for n, j in each for s in j['states']]}


def to_json(result: dict, meta: dict) -> dict:
    states = []
    for en in result['entries']:
        d = {'class': en['class'], 'label': (en['head'] or en['base']).label, 'base': side(en['base']), 'head': side(en['head'])}
        for k in ('similarity', 'text', 'tree_diff', 'under'):
            if k in en:
                d[k] = en[k]
        if en.get('not_counted'):
            d['not_counted'] = en['not_counted']
        states.append(d)
    return {'format': FORMAT, 'created': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'verdict': verdict(result), 'sentence': sentence(result), 'summary': counts(result['entries']),
            'base': meta.get('base'), 'head': meta.get('head'), 'normalise': meta.get('normalise'), 'notes': meta.get('notes') or [],
            'broken': [{k: v for k, v in b.items() if k != '_image'} for b in result['broken']], 'states': states}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', type=Path, action='append', required=True, help='the base commit: a review bundle or a state map folder; once per device')
    ap.add_argument('--head', type=Path, action='append', required=True, help='the head commit, for each --base in the same order')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--ignore', action='append', default=[], help='a regular expression for text the app changes by itself')
    ap.add_argument('--note', action='append', default=[], help='a line the page and the summary show, such as a retried run')
    ap.add_argument('--title', default='')
    ap.add_argument('--pr-url', default='')
    ap.add_argument('--run-url', default='')
    ap.add_argument('--repo-url', default='', help="the repository's page: the two commits are links to it")
    a = ap.parse_args(argv)
    try:
        ignore = [re.compile(p) for p in a.ignore]
    except re.error as err:
        print('diff.py: --ignore is not a regular expression: %s' % err, file=sys.stderr)
        return 2
    if len(a.base) != len(a.head):
        print('diff.py: %d --base and %d --head: each device needs one of both' % (len(a.base), len(a.head)), file=sys.stderr)
        return 2
    try:
        sides = [(S.load(b, ignore), S.load(h, ignore)) for b, h in zip(a.base, a.head, strict=True)]
    except (OSError, ValueError) as err:
        print('diff.py: %s' % err, file=sys.stderr)
        return 2
    runs: list[Run] = []
    for name, (base, head) in zip(device_names(sides), sides, strict=True):
        result = diff(base, head)
        for b in result['broken']:
            b['_image'] = (head.broken if b['side'] == 'head' else base.broken or {}).get('image_path')
        runs.append({'name': name, 'result': result, 'base': {'source': base.source, **base.meta, 'states': len(base.states)},
                     'head': {'source': head.source, **head.meta, 'states': len(head.states)}})
    base, head = sides[0]
    bars = sorted({s.bar for side in sides for states in side for s in states.states}) or [S.STATUS_BAR_PT]
    meta = {'notes': a.note, 'title': a.title or 'Preview: %s' % (head.meta.get('app') or head.meta.get('title') or 'app'),
            'base_rev': base.meta.get('revision'), 'head_rev': head.meta.get('revision'), 'pr_url': a.pr_url, 'run_url': a.run_url, 'repo_url': a.repo_url,
            'base': runs[0]['base'], 'head': runs[0]['head'],
            'normalise': {'status_bar_pt': bars if len(bars) > 1 else bars[0], 'grid_pt': S.GRID_PT, 'tokens': sorted({t for t, _ in S.NOISE}),
                          'ignore': a.ignore}}
    a.out.mkdir(parents=True, exist_ok=True)
    if len(runs) > 1:
        page_devices(runs, meta, a.out)
        said, summary = to_json_devices(runs, meta), summary_md_devices(runs, meta)
    else:
        result = runs[0]['result']
        page(result, meta, a.out)
        said, summary = to_json(result, meta), summary_md(result, meta)
    (a.out / 'diff.json').write_text(json.dumps(said, indent=1, ensure_ascii=False) + '\n')
    (a.out / 'summary.md').write_text(summary)
    print(json.dumps({k: said[k] for k in ('verdict', 'sentence', 'summary')}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
