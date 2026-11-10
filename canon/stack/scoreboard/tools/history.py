#!/usr/bin/env python3
"""Scoreboard history (lab 4 L4-0126): one line per run, a trend PNG, run-to-run diffs and a flip (flake) report.

  history.py append RUN.json [--history H] [--kit-label NAME] [--kit-home DIR]   add a run (idempotent on the run ts)
  history.py diff [--history H] [--a TS] [--b TS]          what changed between two runs (default: the last two)
  history.py trend OUT.png [--history H] [--last N]        usable/core % per run + per-app strip
  history.py flakes RUN.json... [--md OUT.md]              apps whose result flipped across these runs, with the reasons
  history.py flakerate [--history H] [--last N] [--md OUT.md] [--json]   per-app flake rates from the flake-retry outcomes (L4-0137)

History line (JSON): {"ts", "date", "host", "devices", "kit": {...}, "apps", "usable", "usable_pct", "core", "core_pct",
  "core_pct_excl_all_gated", "mac_valid": {"apps", "usable", "usable_pct", "core", "core_pct", "excluded", "usable_flaky", "core_flaky"},
  "per_app": {app: {"u": 0|1, "c": "pass"|"fail"|"gated"|"gated/pass"|"not-run"|..., "why": str,
                    "uo"/"co": "pass"|"flaky-pass"|"fail" (L4-0137, runs with a flake-retry pass; u/c stay the first try)}},
  "flake": {"retried", "usable_flaky", "core_flaky", "usable_fail", "core_fail"} (app names)}
Only result-level facts go in: no paths under the state dir, no fixture values (the run JSON is already scrubbed).
Needs Pillow for `trend` only.
"""
import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
DEFAULT_HISTORY = HERE / 'history.jsonl'


def core_state(r):
    c = r.get('core') or 'not-run'
    if c == 'gated' and r.get('preview') == 'pass':
        return 'gated/pass'
    return c


def reason(r):
    if not r.get('usable'):
        return ((r.get('usable_detail') or {}).get('why') or r.get('launch_error') or '?')[:160]
    if r.get('core') == 'fail':
        return (r.get('core_why') or '?')[:160]
    return ''


def load_run(p):
    d = json.loads(Path(p).read_text())
    reg = {}
    try:
        reg = {a['name']: a for a in json.loads(Path(d.get('registry', '')).read_text()).get('apps', [])}
    except (OSError, ValueError):
        pass
    if not reg:   # the registry moved: fall back to this checkout's apps.json for the categories
        try:
            reg = {a['name']: a for a in json.loads((HERE / 'apps.json').read_text()).get('apps', [])}
        except (OSError, ValueError):
            pass
    rows = d.get('final') or []
    per = {}
    twins = {}
    for r in rows:
        if r.get('twin_of'):   # L4-0139: a Linux-built twin is compared, never scored
            twins[r['twin_of']] = {'u': 1 if r.get('usable') else 0, 'c': core_state(r), 'ui': r.get('first_ui_s')}
            continue
        if reg.get(r['app'], {}).get('category', 'app') != 'app':
            continue   # probes are not scored
        per[r['app']] = {'u': 1 if r.get('usable') else 0, 'c': core_state(r), 'why': reason(r)}
        oc = r.get('outcome') or {}
        if oc:   # L4-0137: the flake-retry outcome; u and c stay the first try (the headline)
            per[r['app']].update(uo=oc.get('usable'), co=oc.get('core'))
    for app, t in twins.items():
        if app in per:
            per[app]['linux'] = t
            per[app]['ui'] = next((r.get('first_ui_s') for r in rows if r['app'] == app), None)
    return d, per


def registry():
    try:
        return {a['name']: a for a in json.loads((HERE / 'apps.json').read_text()).get('apps', [])}
    except (OSError, ValueError):
        return {}


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def mac_valid(e, reg=None):
    """lab 4 L4-0136: the Mac-valid counts of a history line (the headline). Lines written before L4-0136 have none: they are
    computed from per_app with this checkout's apps.json (`mac_valid: false` = a build that does not launch on the Mac iOS 26.5
    simulator while its twin does), so the trend shows the headline for old runs too."""
    if e.get('mac_valid'):
        return e['mac_valid']
    reg = registry() if reg is None else reg
    per = e.get('per_app') or {}
    keep = [k for k in per if (reg.get(k) or {}).get('mac_valid', True) is not False]
    u, c = sum(per[k]['u'] for k in keep), sum(1 for k in keep if per[k]['c'] == 'pass')
    return {'apps': len(keep), 'usable': u, 'usable_pct': pct(u, len(keep)), 'core': c, 'core_pct': pct(c, len(keep)),
            'excluded': sorted(set(per) - set(keep)), 'derived': True}


def kit_identity(home, label):
    k = {'label': label or None}
    if home:
        h = Path(home)
        try:
            core = json.loads((h / 'stack' / 'core.json').read_text())
            k['recipe_content'] = ((core.get('kit') or {}).get('recipe_content_sha256') or '')[:12] or None
            k['provider_head'] = (core.get('provider_head') or '')[:12] or None
        except (OSError, ValueError):
            pass
        m = h / 'KIT-MANIFEST.sha256'
        if m.exists():
            k['manifest'] = hashlib.sha256(m.read_bytes()).hexdigest()[:12]
    return k


def entry(run_json, kit):
    d, per = load_run(run_json)
    s = d.get('summary') or {}
    ts = d['ts']
    date = ts[:4] + '-' + ts[4:6] + '-' + ts[6:8] + 'T' + ts[9:11] + ':' + ts[11:13] + ':' + ts[13:15] + 'Z'
    kit = dict(kit, recipe=d.get('recipe'), cli_mode=d.get('cli_mode'))
    fx = {f.get('name'): f.get('ok') for f in d.get('fixtures') or [] if f.get('stage', 'up') == 'up' and f.get('name')}
    mv = s.get('mac_valid')
    mv = {'apps': mv['apps'], 'usable': mv['usable'], 'usable_pct': mv['usable_pct'], 'core': mv['core_pass'], 'core_pct': mv['core_pct'],
          'excluded': mv.get('excluded') or [], 'usable_flaky': mv.get('usable_flaky'), 'core_flaky': mv.get('core_flaky')} if mv else mac_valid({'per_app': per})
    fk = s.get('flake') or {}
    return {'ts': ts, 'date': date, 'host': d.get('host'), 'devices': d.get('devices'), 'wall_s': d.get('wall_s'), 'kit': kit,
            'apps': s.get('apps'), 'usable': s.get('usable'), 'usable_pct': s.get('usable_pct'),
            'core': s.get('core_pass'), 'core_pct': s.get('core_pct_all'), 'core_pct_excl_all_gated': s.get('core_pct_excl_all_gated'),
            'mac_valid': mv,
            'fixtures_up': fx or None, 'secret_scrub': d.get('secret_scrub'), 'per_app': per,
            'flake': {k: fk.get(k) for k in ('retried', 'usable_flaky', 'core_flaky', 'usable_fail', 'core_fail')} if fk.get('counted') else None,
            # L4-0128: how cold launches were scheduled, and the disk the run saw (run.py's 1 Hz sampler)
            'sched': {k: (d.get('scheduler') or {}).get(k) for k in ('order', 'cold_max', 'io_some_max')} if d.get('scheduler') else None,
            'disk': d.get('io'),
            'builds': {k: s['builds'][k] for k in ('apps_with_linux', 'xcode', 'linux', 'differ')} if s.get('builds') else None}


def read_history(p):
    out = []
    p = Path(p)
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def cmd_append(a):
    e = entry(a.run, kit_identity(a.kit_home, a.kit_label))
    if a.host_io:
        e['host_io'] = json.loads(a.host_io)
    hist = read_history(a.history)
    if any(h['ts'] == e['ts'] for h in hist):
        print(json.dumps({'ok': True, 'appended': False, 'ts': e['ts'], 'why': 'already in history'}))
        return 0
    with open(a.history, 'a') as f:
        f.write(json.dumps(e, sort_keys=True) + '\n')
    print(json.dumps({'ok': True, 'appended': True, 'ts': e['ts'], 'usable': e['usable'], 'core': e['core'], 'apps': e['apps'],
                      'mac_valid': e['mac_valid']}))
    return 0


IO_END_MAX = 30   # % "full" avg60 at the end of a run: above this the run saturated the disk itself (turn 30: 70-90%)


SATURATED_MAX_S = 60   # L4-0128: seconds with IO full avg10 >= 50% (run.py's sampler) above which the run was IO-bound


def io_flag(e):
    """Why this run's host was IO-bound, or ''."""
    hio = e.get('host_io') or {}
    sat = (e.get('disk') or {}).get('saturated_s')
    if sat is not None and sat > SATURATED_MAX_S:
        return 'the disk was saturated for %s s of the run (IO full avg10 >= 50%%)' % sat
    if not hio:
        return ''
    if not hio.get('quiet', True):
        return 'the run started under IO pressure (full avg60 %s%% after waiting %s s)' % (
            hio.get('io_full_avg60_go', hio.get('io_full_avg60_during')), hio.get('waited_s'))
    end = hio.get('io_full_avg60_end')
    if end is not None and end > IO_END_MAX:
        return 'the disk was saturated by the end of the run (IO full avg60 %s%%)' % end
    return ''


def diff(ea, eb):
    """What changed from run A (older) to run B (newer)."""
    pa, pb = ea['per_app'], eb['per_app']
    ok = lambda c: c == 'pass'   # noqa: E731  (as the summary counts it: a gated preview pass is not a core pass)
    out = {'from': ea['ts'], 'to': eb['ts'],
           'usable': [ea['usable'], eb['usable']], 'core': [ea['core'], eb['core']], 'apps': [ea['apps'], eb['apps']],
           'mac_valid': [mac_valid(ea), mac_valid(eb)],
           'newly_usable': [], 'newly_unusable': [], 'core_newly_passing': [], 'core_newly_failing': [],
           'added': sorted(set(pb) - set(pa)), 'removed': sorted(set(pa) - set(pb)), 'reason_changed': [],
           'flake_b': eb.get('flake'),
           # L4-0139: per app in B with a Linux-built twin in either run: (xcode B, linux B, linux A)
           'linux_b': {app: (pb[app], pb[app].get('linux'), (pa.get(app) or {}).get('linux'))
                       for app in pb if pb[app].get('linux') or (pa.get(app) or {}).get('linux')} or None}
    w = io_flag(eb)
    if w:
        out['io_warning'] = w + ', so launch timeouts in it may be the host, not the apps'
    for app in sorted(set(pa) & set(pb)):
        x, y = pa[app], pb[app]
        if not x['u'] and y['u']:
            out['newly_usable'].append(app)
        if x['u'] and not y['u']:
            out['newly_unusable'].append({'app': app, 'why': y['why']})
        if not ok(x['c']) and ok(y['c']):
            out['core_newly_passing'].append(app)
        if ok(x['c']) and not ok(y['c']):
            out['core_newly_failing'].append({'app': app, 'core': y['c'], 'why': y['why']})
        if x['why'] and y['why'] and x['why'][:40] != y['why'][:40] and x['u'] == y['u'] and x['c'] == y['c']:
            out['reason_changed'].append({'app': app, 'was': x['why'], 'now': y['why']})
    return out


def diff_md(d):
    L = ['# Scoreboard diff: %s → %s' % (d['from'], d['to']), '']
    if d.get('io_warning'):
        L += ['**Host warning:** %s' % d['io_warning'], '']
    ma, mb = d.get('mac_valid') or [{}, {}]
    L += ['**Mac-valid builds (headline):** usable %s/%s → %s/%s, core %s/%s → %s/%s.' % (
        ma.get('usable'), ma.get('apps'), mb.get('usable'), mb.get('apps'), ma.get('core'), ma.get('apps'), mb.get('core'), mb.get('apps')), '',
         'All builds: usable %s → %s, core %s → %s (apps %s → %s).' % (d['usable'][0], d['usable'][1], d['core'][0], d['core'][1],
                                                         d['apps'][0], d['apps'][1]), '']
    sec = [('Newly usable', d['newly_usable']), ('Newly NOT usable', d['newly_unusable']),
           ('Core newly passing', d['core_newly_passing']), ('Core newly failing', d['core_newly_failing']),
           ('Added apps', d['added']), ('Removed apps', d['removed'])]
    quiet = True
    for title, items in sec:
        if not items:
            continue
        quiet = False
        L.append('**%s:**' % title)
        for x in items:
            L.append('- ' + (x if isinstance(x, str) else '%s%s: %s' % (x['app'], (' (%s)' % x['core']) if 'core' in x else '', x['why'])))
        L.append('')
    if d['reason_changed']:
        L.append('**Same result, different reason:**')
        L += ['- %s: was "%s", now "%s"' % (x['app'], x['was'], x['now']) for x in d['reason_changed']]
        L.append('')
    if quiet:
        L.append('No app changed result.')
    if d.get('linux_b'):   # L4-0139: run B's Xcode vs Linux-built column (the Xcode build is the headline above)
        L += ['', '**Xcode vs Linux-built in %s:**' % d['to'], '', '| App | Xcode (usable · core · first UI) | Linux-built | Linux-built in %s |' % d['from'],
              '|---|---|---|---|']
        cell = lambda x: '\u2014' if not x else '%s · %s · %s' % ('yes' if x['u'] else 'no', x['c'], ('%s s' % x['ui']) if x.get('ui') is not None else 'no UI')   # noqa: E731
        for app, (x, lb, la) in sorted(d['linux_b'].items()):
            L.append('| %s | %s | %s | %s |' % (app, cell(x), cell(lb), cell(la)))
    fb = d.get('flake_b')
    if fb:   # L4-0137: run B's flaky passes (first try failed, the end-of-run retry passed), not in the headline above
        L += ['', '**Flaky passes in %s** (not counted above): usable %s; core %s. Failed again on retry: usable %s; core %s.' % (
            d['to'], ', '.join(fb.get('usable_flaky') or []) or 'none', ', '.join(fb.get('core_flaky') or []) or 'none',
            ', '.join(fb.get('usable_fail') or []) or 'none', ', '.join(fb.get('core_fail') or []) or 'none')]
    return '\n'.join(L) + '\n'


def cmd_diff(a):
    hist = read_history(a.history)
    if len(hist) < 2 and not (a.a and a.b):
        print('# Scoreboard diff\n\nOnly %d run in the history: nothing to compare yet.' % len(hist))
        return 0
    by = {h['ts']: h for h in hist}
    eb = by[a.b] if a.b else hist[-1]
    ea = by[a.a] if a.a else hist[hist.index(eb) - 1]
    d = diff(ea, eb)
    if a.json:
        print(json.dumps(d, indent=1))
    else:
        sys.stdout.write(diff_md(d))
    return 0


# ---- trend PNG (Pillow only; palette: dataviz reference instance, light surface) -------------------------------------
SURF, INK, INK2, GRID = '#fcfcfb', '#0b0b0b', '#52514e', '#e4e3df'
S_USABLE, S_CORE = '#2a78d6', '#eb6834'          # categorical slots 1 and 2
ST = {'pass': '#1baf7a', 'usable': '#eda100', 'down': '#e34948', 'gated': '#b4b2ab', 'absent': SURF}


def font(px):
    from PIL import ImageFont
    for f in ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/dejavu/DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(f, px)
        except OSError:
            pass
    return ImageFont.load_default()


def cell_state(p):
    if p is None:
        return 'absent'
    if not p['u']:
        return 'down'
    if p['c'] == 'pass':
        return 'pass'
    if p['c'].startswith('gated'):
        return 'gated'
    return 'usable'


def cmd_trend(a):
    from PIL import Image, ImageDraw
    hist = read_history(a.history)[-a.last:]
    if not hist:
        print(json.dumps({'ok': False, 'why': 'empty history'}))
        return 1
    apps = sorted({k for h in hist for k in h['per_app']})
    n = len(hist)
    sc = 2   # draw at 2x for a crisp PNG
    W = 1000
    ml, mr, mt = 56, 270, 64
    ph = 260
    cw = max(10, min(36, (W - ml - mr) // max(n, 1)))
    W = ml + mr + cw * n if n * cw + ml + mr > W else W
    ch = 14
    H = mt + ph + 70 + ch * len(apps) + 60
    im = Image.new('RGB', (W * sc, H * sc), SURF)
    d = ImageDraw.Draw(im)
    f12, f13, f16 = font(12 * sc), font(13 * sc), font(17 * sc)
    T = lambda xy, s, f=f12, fill=INK2, anchor='la': d.text((xy[0] * sc, xy[1] * sc), s, font=f, fill=fill, anchor=anchor)   # noqa: E731
    T((ml, 18), 'Scoreboard: usable and core-flow pass rate per run, Mac-valid builds (solid) and all builds (dashed)', f16, INK)
    reg = registry()
    for h in hist:   # lab 4 L4-0136: the headline series (derived from per_app for lines written before it)
        mv = mac_valid(h, reg)
        h['_mv_usable_pct'], h['_mv_core_pct'], h['_mv'] = mv['usable_pct'], mv['core_pct'], mv
    T((ml, 42), '%d runs, %s to %s UTC. Latest kit: %s.' % (n, hist[0]['date'][:16].replace('T', ' '), hist[-1]['date'][:16].replace('T', ' '), (hist[-1].get('kit') or {}).get('label') or (hist[-1].get('kit') or {}).get('recipe')))
    x0, x1 = ml, ml + cw * n
    ystep = lambda v: mt + ph - ph * v / 100.0   # noqa: E731
    for g in (0, 25, 50, 75, 100):
        y = ystep(g)
        d.line([(x0 * sc, y * sc), (x1 * sc, y * sc)], fill=GRID, width=1 * sc)
        T((x0 - 8, y), '%d%%' % g, anchor='rm')
    if any(io_flag(h) for h in hist):
        T((ml, mt + ph - 14), 'Hollow points: the host disk was IO-bound in that run (history host_io).', anchor='lb')
    for tgt, col, name in ((90, S_USABLE, 'usable target 90%'), (80, S_CORE, 'core target 80%')):
        y = ystep(tgt)
        for xx in range(x0, x1, 8):
            d.line([(xx * sc, y * sc), (min(xx + 4, x1) * sc, y * sc)], fill=col, width=1 * sc)
        T((x0 + 6, y - 3), name, anchor='lb')   # L4-0136: left, clear of the end labels
    cx = lambda i: x0 + cw * i + cw / 2   # noqa: E731
    for key, col in (('usable_pct', S_USABLE), ('core_pct', S_CORE)):   # all builds: thin dashed, no markers
        pts = [(cx(i), ystep(h.get(key) or 0)) for i, h in enumerate(hist)]
        for (xa, ya), (xb, yb) in zip(pts, pts[1:]):
            n_d = max(1, int(((xb - xa) ** 2 + (yb - ya) ** 2) ** 0.5 // 6))
            for k in range(0, n_d, 2):
                d.line([((xa + (xb - xa) * k / n_d) * sc, (ya + (yb - ya) * k / n_d) * sc),
                        ((xa + (xb - xa) * (k + 1) / n_d) * sc, (ya + (yb - ya) * (k + 1) / n_d) * sc)], fill=col, width=1 * sc)
    for key, col, name in (('_mv_usable_pct', S_USABLE, 'Usable'), ('_mv_core_pct', S_CORE, 'Core flow')):
        pts = [(cx(i), ystep(h.get(key) or 0)) for i, h in enumerate(hist)]
        if len(pts) > 1:
            d.line([(x * sc, y * sc) for x, y in pts], fill=col, width=2 * sc, joint='curve')
        for (x, y), h in zip(pts, hist):
            r = 4
            d.ellipse([(x - r - 1) * sc, (y - r - 1) * sc, (x + r + 1) * sc, (y + r + 1) * sc], fill=SURF)
            if io_flag(h):   # a host-IO-bound run: hollow marker
                d.ellipse([(x - r) * sc, (y - r) * sc, (x + r) * sc, (y + r) * sc], outline=col, width=2 * sc, fill=SURF)
            else:
                d.ellipse([(x - r) * sc, (y - r) * sc, (x + r) * sc, (y + r) * sc], fill=col)
        last = hist[-1]
        allk = 'usable' if key == '_mv_usable_pct' else 'core'
        T((pts[-1][0] + 10, pts[-1][1]), '%s %s%% (%s/%s; all %s/%s)' % (name, last.get(key), last['_mv'].get(allk), last['_mv'].get('apps'),
                                                                     last.get(allk), last.get('apps')), f13, INK, anchor='lm')
    step = max(1, -(-90 // cw))   # one label per ~90 px
    marks = list(range(0, n, step))
    if marks[-1] != n - 1:
        marks = marks[:-1] + [n - 1] if n - 1 - marks[-1] < step else marks + [n - 1]
    for i in marks:
        T((cx(i), mt + ph + 8), hist[i]['date'][5:16].replace('T', ' '), anchor='ma')
    # per-app strip: one row per app, one cell per run
    ys = mt + ph + 52
    T((ml, ys - 22), 'Per app (columns = runs, oldest left)', f13, INK)
    for j, app in enumerate(apps):
        y = ys + ch * j
        T((x1 + 8, y + ch / 2), app + ('  (not Mac-valid)' if (reg.get(app) or {}).get('mac_valid', True) is False else ''), anchor='lm')
        for i, h in enumerate(hist):
            st = cell_state(h['per_app'].get(app))
            d.rectangle([(x0 + cw * i + 1) * sc, (y + 1) * sc, (x0 + cw * (i + 1) - 1) * sc, (y + ch - 1) * sc], fill=ST[st])
    ly = ys + ch * len(apps) + 18
    lx = ml
    for st, name in (('pass', 'core flow passes'), ('usable', 'usable, core fails'), ('gated', 'usable, core gated (not counted)'),
                     ('down', 'not usable'), ('absent', 'not in that run')):
        d.rectangle([lx * sc, ly * sc, (lx + 12) * sc, (ly + 12) * sc], fill=ST[st], outline=GRID if st == 'absent' else None, width=sc)
        T((lx + 18, ly + 6), name, anchor='lm')
        lx += 30 + int(d.textlength(name, font=f12) / sc)
    im = im.resize((W, H), Image.LANCZOS) if a.scale1 else im
    im.save(a.out, optimize=True)
    print(json.dumps({'ok': True, 'png': str(a.out), 'runs': n, 'apps': len(apps)}))
    return 0


# ---- flakes -------------------------------------------------------------------------------------------------------
def cmd_flakes(a):
    runs = []
    for p in a.runs:
        d, per = load_run(p)
        runs.append((d['ts'], per, d))
    runs.sort(key=lambda x: x[0])
    apps = sorted({k for _, per, _ in runs for k in per})
    rep = []
    for app in apps:
        seen = [(ts, per[app]) for ts, per, _ in runs if app in per]
        us = {x['u'] for _, x in seen}
        cs = {x['c'] for _, x in seen}
        if len(us) > 1 or len(cs) > 1:
            rep.append({'app': app, 'runs': len(seen),
                        'usable': '%d/%d' % (sum(x['u'] for _, x in seen), len(seen)),
                        'core': {c: sum(1 for _, x in seen if x['c'] == c) for c in sorted(cs)},
                        'fails': [{'ts': ts, 'u': x['u'], 'c': x['c'], 'why': x['why']} for ts, x in seen
                                  if x['why'] or not x['u'] or x['c'] not in ('pass', 'gated/pass')]})
    if a.json:
        print(json.dumps({'runs': [ts for ts, _, _ in runs], 'flipped': rep}, indent=1))
    else:
        L = ['# Flips across %d runs (%s → %s)' % (len(runs), runs[0][0], runs[-1][0]), '',
             '| App | Runs | Usable | Core states | Failing runs: reason |', '|---|---|---|---|---|']
        for r in rep:
            L.append('| %s | %d | %s | %s | %s |' % (r['app'], r['runs'], r['usable'],
                                                    ', '.join('%s ×%d' % kv for kv in r['core'].items()),
                                                    '<br>'.join('%s: %s %s' % (f['ts'][9:15], f['c'], f['why'].replace('|', '/')[:110])
                                                                for f in r['fails'])))
        if not rep:
            L.append('| (none) | | | | |')
        out = '\n'.join(L) + '\n'
        if a.md:
            Path(a.md).write_text(out)
        sys.stdout.write(out)
    return 0


# ---- flake rates (lab 4 L4-0137) ---------------------------------------------------------------------------------
def flake_rates(hist, reg=None):
    """Per app, over the history lines that carry flake-retry outcomes (uo/co): how often its first try failed, how often a
    retry then passed (flaky) and how often it failed every try. Older lines (no outcomes) are counted apart as `first_try_only`.
    Rates are per run of the app: flaky / runs. Mac-valid flags come from this checkout's apps.json."""
    reg = registry() if reg is None else reg
    out = {}
    for h in hist:
        for app, x in (h.get('per_app') or {}).items():
            o = out.setdefault(app, {'app': app, 'mac_valid': (reg.get(app) or {}).get('mac_valid', True) is not False,
                                     'runs': 0, 'first_try_only': 0, 'usable': {'pass': 0, 'flaky-pass': 0, 'fail': 0},
                                     'core': {'pass': 0, 'flaky-pass': 0, 'fail': 0, 'other': 0}, 'last_flaky': None})
            if 'uo' not in x:
                o['first_try_only'] += 1
                continue
            o['runs'] += 1
            o['usable'][x['uo']] = o['usable'].get(x['uo'], 0) + 1
            co = x.get('co')
            o['core'][co if co in ('pass', 'flaky-pass', 'fail') else 'other'] += 1
            if 'flaky-pass' in (x['uo'], co):
                o['last_flaky'] = h['ts']
    for o in out.values():
        n = o['runs']
        o['usable_flake_rate'] = pct(o['usable']['flaky-pass'], n)
        scored = n - o['core']['other']
        o['core_flake_rate'] = pct(o['core']['flaky-pass'], scored)
        o['core_scored_runs'] = scored
    return sorted(out.values(), key=lambda o: (-(o['core']['flaky-pass'] + o['usable']['flaky-pass']), o['app']))


def cmd_flakerate(a):
    hist = read_history(a.history)[-a.last:]
    rates = flake_rates(hist)
    counted = [h for h in hist if any('uo' in x for x in (h.get('per_app') or {}).values())]
    if a.json:
        print(json.dumps({'runs': len(hist), 'runs_with_outcomes': len(counted), 'apps': rates}, indent=1))
        return 0
    L = ['# Per-app flake rates (last %d history lines, %d with a flake-retry pass)' % (len(hist), len(counted)), '',
         'A flaky pass: the first try failed and a retry at the end of the same run passed. The headline counts first tries only.', '',
         '| App | Mac-valid | Runs | Usable: pass / flaky / fail | Usable flake rate | Core: pass / flaky / fail | Core flake rate | Last flaky |',
         '|---|---|---|---|---|---|---|---|']
    for o in rates:
        if not o['runs']:
            continue
        L.append('| %s | %s | %d | %d / %d / %d | %s | %d / %d / %d | %s | %s |' % (
            o['app'], 'yes' if o['mac_valid'] else 'no', o['runs'], o['usable']['pass'], o['usable']['flaky-pass'], o['usable']['fail'],
            '%s%%' % o['usable_flake_rate'] if o['usable_flake_rate'] is not None else '-',
            o['core']['pass'], o['core']['flaky-pass'], o['core']['fail'],
            '%s%%' % o['core_flake_rate'] if o['core_flake_rate'] is not None else '-', o['last_flaky'] or '-'))
    if not counted:
        L.append('| (no run with a flake-retry pass yet) | | | | | | | |')
    out = '\n'.join(L) + '\n'
    if a.md:
        Path(a.md).write_text(out)
    sys.stdout.write(out)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('append')
    p.add_argument('run')
    p.add_argument('--history', default=str(DEFAULT_HISTORY))
    p.add_argument('--kit-label')
    p.add_argument('--kit-home')
    p.add_argument('--host-io', help='JSON: the nightly IO-pressure check (stored as host_io)')
    p = sub.add_parser('diff')
    p.add_argument('--history', default=str(DEFAULT_HISTORY))
    p.add_argument('--a')
    p.add_argument('--b')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('trend')
    p.add_argument('out')
    p.add_argument('--history', default=str(DEFAULT_HISTORY))
    p.add_argument('--last', type=int, default=60)
    p.add_argument('--scale1', action='store_true', help='write at 1x (default 2x for crisp text)')
    p = sub.add_parser('flakes')
    p.add_argument('runs', nargs='+')
    p.add_argument('--md')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('flakerate')
    p.add_argument('--history', default=str(DEFAULT_HISTORY))
    p.add_argument('--last', type=int, default=60)
    p.add_argument('--md')
    p.add_argument('--json', action='store_true')
    a = ap.parse_args()
    return {'append': cmd_append, 'diff': cmd_diff, 'trend': cmd_trend, 'flakes': cmd_flakes, 'flakerate': cmd_flakerate}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
