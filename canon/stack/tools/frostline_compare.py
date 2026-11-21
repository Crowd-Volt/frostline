"""frostline_compare.py (tooling lane, r28): `frostline compare --base REF --head REF --recipe NAME`, the same recipe on two builds as a
pre-merge check.

It runs as you through the installed client, like `dev`, and adds no privilege: every pass is the existing verbs (`dev --ref`,
`relaunch --clear-state`, `recipe NAME --output DIR --observe`). The base runs twice (A1, A2) and the head once (B); what differs
between A1 and A2 is noise and is left out of A against B (the labels that moved, and the pixels that changed, grown by 2 points).

Exit codes (as `flow`): 0 same, or every change approved, or --report-only; 41 changed; 11 the recipe failed on a ref;
40 infrastructure; 2 usage (including a refusal because the head changes native code).
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

import frostline_compare_images as IMG
import frostline_lookdiff as LD

SAME, CHANGED, APPROVED, UNSTABLE, RECIPE_FAILED, INFRA = 'same', 'changed', 'approved', 'unstable', 'recipe-failed', 'infra-failed'
EXIT = {SAME: 0, APPROVED: 0, CHANGED: 41, UNSTABLE: 41, RECIPE_FAILED: 11, INFRA: 40}
MAX_OUT_BYTES = 25 << 20
NOISE_GROW = 2
NATIVE_PATHS = ('ios/', 'android/', 'app.json', 'app.config.', 'Podfile', 'eas.json')
DEP_KEYS = ('dependencies', 'devDependencies')
MASKS = ('status-bar', 'home-indicator')


class CompareError(Exception):
    def __init__(self, kind, message, code=2, **extra):
        super().__init__(message)
        self.kind, self.message, self.code, self.extra = kind, message, code, extra


def parse(rest):
    """the options of `compare` from the words after it"""
    o = {'base': None, 'head': None, 'recipe': None, 'app': None, 'backend': None, 'out': None, 'approve': None, 'report_only': False,
         'pixels': 'measured', 'trust_source': [], 'head_ready': None, 'json': False, 'deadline': None}
    values = {'--base': 'base', '--head': 'head', '--recipe': 'recipe', '--app': 'app', '--backend': 'backend', '--out': 'out',
              '--approve': 'approve', '--pixels': 'pixels', '--trust-source': 'trust_source', '--deadline': 'deadline',
              '--timeout': 'deadline', '--head-ready': 'head_ready'}
    k = 0
    while k < len(rest):
        name, eq, val = rest[k].partition('=')
        if name == '--report-only' and not eq:
            o['report_only'] = True
        elif name in values:
            if not eq:
                k += 1
                val = rest[k] if k < len(rest) else ''
            if not val:
                raise CompareError('usage', '%s needs a value' % name)
            if name == '--trust-source':   # repeatable: the base and the head are two commits
                o['trust_source'].append(val.lower())
            else:
                o[values[name]] = val
        else:
            raise CompareError('usage', 'compare has no option %s' % rest[k])
        k += 1
    if o['deadline'] is not None:
        try:
            o['deadline'] = float(o['deadline'])
        except ValueError:
            o['deadline'] = -1
        if not o['deadline'] > 0:
            raise CompareError('usage', '--deadline takes a number of wall seconds')
    for key in ('base', 'head', 'recipe'):
        if not o[key]:
            raise CompareError('usage', 'compare needs --base REF --head REF --recipe NAME')
    if o['pixels'] not in ('measured', 'off'):
        raise CompareError('usage', '--pixels takes measured or off (pinned comes with the pinned clock)')
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', o['recipe']):
        raise CompareError('usage', '--recipe takes the name of a recipe (frostline recipe list)')
    return o


# ---------------------------------------------------------------------------------------------- refs and native changes

def git(args, cwd=None):
    p = subprocess.run(['git'] + args, capture_output=True, text=True, cwd=cwd, timeout=60)
    if p.returncode != 0:
        raise CompareError('usage', 'git %s: %s' % (' '.join(args[:2]), (p.stderr or p.stdout).strip()[:200]))
    return p.stdout


def resolve(ref, cwd=None):
    if not re.fullmatch(r'[A-Za-z0-9._/@^~-]{1,200}', ref) or ref.startswith('-'):
        raise CompareError('usage', 'a ref is a branch, a tag or a commit id (got %r)' % ref[:60])
    return git(['rev-parse', '--verify', ref + '^{commit}'], cwd).strip()


def package_deps(sha, cwd=None):
    try:
        data = json.loads(git(['show', '%s:package.json' % sha], cwd))
    except (CompareError, ValueError):
        return {}
    return {k: v for key in DEP_KEYS for k, v in (data.get(key) or {}).items()}


def native_changes(base_sha, head_sha, cwd=None):
    """what the head changes that a JavaScript-only compare would not run: native paths, and added, removed or re-versioned packages
    (it cannot know which have native code, so every changed one is listed and counts)"""
    names = git(['diff', '--name-only', base_sha, head_sha], cwd).splitlines()
    native = [n for n in names if any(n.startswith(p) or os.path.basename(n).startswith(p) for p in NATIVE_PATHS)]
    a, b = package_deps(base_sha, cwd), package_deps(head_sha, cwd)
    deps = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return native, deps


# ---------------------------------------------------------------------------------------------- reading a pass

def read_pass(directory):
    """{n: {'png': bytes, 'meta': {...}, 'labels': [{label, x, y}]}} from DIRECTORY/observe"""
    out = {}
    obs = Path(directory) / 'observe'
    for j in sorted(obs.glob('*.json')) if obs.is_dir() else ():
        try:
            meta = json.loads(j.read_text())
            png = j.with_suffix('.png').read_bytes()
        except (OSError, ValueError):
            continue
        labels = [{'label': r.get('label') or '<%s>' % r.get('role'), 'x': float(r['c'][0]), 'y': float(r['c'][1])}
                  for r in meta.get('rows', []) if r.get('c')]
        out[int(meta['n'])] = {'png': png, 'meta': meta, 'labels': labels}
    return out


def grow(regions, w, h, by=NOISE_GROW):
    return [{'x': max(0, g['x'] - by), 'y': max(0, g['y'] - by), 'w': min(w, g['x'] + g['w'] + by) - max(0, g['x'] - by),
             'h': min(h, g['y'] + g['h'] + by) - max(0, g['y'] - by)} for g in regions]


def mask_list(boxes):
    return [('noise', (g['x'], g['y'], g['w'], g['h'])) for g in boxes]


def tree_change(diff, noise_labels):
    """the rows added, removed or moved between A and B, except labels that were already unstable between A1 and A2"""
    shapes = {shape(x) for x in noise_labels if re.search(r'\d', x)}   # a label that carried a number and was unstable: any other value of it is too

    def keep(names):
        return [x for x in names if re.sub(r' x\d+$', '', x) not in noise_labels and shape(re.sub(r' x\d+$', '', x)) not in shapes]
    moved = [m for m in diff['moved'] if m['label'] not in noise_labels]
    return {'added': keep(diff['added']), 'removed': keep(diff['removed']), 'moved': moved}


def noise_label_set(diff):
    return {re.sub(r' x\d+$', '', x) for x in diff['added'] + diff['removed']} | {m['label'] for m in diff['moved']}


def shape(label):
    """a label with its numbers blanked: 'clock 20:42:09' and 'clock 20:42:11' are one thing that changes (a clock, a count, a price)"""
    return re.sub(r'\d+', '#', label)


def compare_steps(a1, a2, b, pixels='measured', masks=('status-bar', 'home-indicator')):
    """per step (the steps B ran, and any A1 had): tree and pixel changes of A1 against B, noise left out"""
    base_masks = LD.parse_masks(list(masks))
    steps, noise_steps = [], 0
    for n in sorted(set(a1) | set(b)):
        row = {'n': n, 'cmd': (b.get(n) or a1.get(n))['meta'].get('cmd'), 'tree': {'added': [], 'removed': [], 'moved': []}, 'pixels': None}
        if n not in a1 or n not in b:
            row.update(verdict=CHANGED, why='the step ran on %s only' % ('the head' if n in b else 'the base'))
            steps.append(row)
            continue
        x, y = a1[n], b[n]
        noise_l, noise_boxes = set(), []
        if n in a2:
            d12 = LD.diff_labels(x['labels'], a2[n]['labels'], base_masks)
            noise_l = noise_label_set(d12)
        row['tree'] = tree_change(LD.diff_labels(x['labels'], y['labels'], base_masks), noise_l)
        if pixels == 'measured':
            dx, dy = LD.decode_png(x['png']), LD.decode_png(y['png'])
            if not dx or not dy or dx[:2] != dy[:2]:
                row['pixels'] = {'comparable': False, 'why': 'a picture cannot be read or the sizes differ'}
            else:
                w, h = dx[0], dx[1]
                if n in a2 and (d2 := LD.decode_png(a2[n]['png'])) and d2[:2] == (w, h):
                    noise_boxes = grow(LD.diff_regions(dx[2], d2[2], w, h, base_masks)['regions'], w, h)
                dd = LD.diff_regions(dx[2], dy[2], w, h, base_masks + mask_list(noise_boxes))
                row['pixels'] = {'comparable': True, 'changed_pct': dd['changed_pct'], 'regions': dd['regions'], 'noise_regions': len(noise_boxes),
                                'noise_pct': round(100.0 * min(1.0, sum(g['w'] * g['h'] for g in noise_boxes) / float(w * h)), 2)}
                row['_rgba'] = (w, h, dx[2], dy[2])
        if noise_l or noise_boxes:
            noise_steps += 1
        changed = bool(row['tree']['added'] or row['tree']['removed'] or row['tree']['moved'] or (row['pixels'] or {}).get('regions'))
        row['verdict'] = CHANGED if changed else SAME
        steps.append(row)
    return steps, noise_steps


# ---------------------------------------------------------------------------------------------- approval

def load_approvals(path):
    """[{step, region?, labels?}] from a JSON or YAML file naming the changes a reviewer accepted"""
    try:
        text = Path(path).read_text()
        try:
            data = json.loads(text)
        except ValueError:
            import yaml
            data = yaml.safe_load(text)
    except (OSError, Exception) as e:   # an unreadable file is a usage error, not a pass
        raise CompareError('usage', '--approve: cannot read %s (%s)' % (path, str(e)[:100])) from None
    items = data.get('approve') if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get('step'), int) for i in items):
        raise CompareError('usage', '--approve takes a list of {step: N, region: [x,y,w,h], labels: [...]} (region and labels optional)')
    return items


def inside(g, box):
    x, y, w, h = box
    return g['x'] >= x and g['y'] >= y and g['x'] + g['w'] <= x + w and g['y'] + g['h'] <= y + h


def approve(step, items):
    """True when every change of the step is covered: no region/labels in an item covers the whole step"""
    mine = [i for i in items if i['step'] == step['n']]
    if not mine:
        return False
    if any(not i.get('region') and not i.get('labels') for i in mine):
        return True
    regions = [i['region'] for i in mine if i.get('region')]
    labels = {l for i in mine for l in i.get('labels') or []}
    ok = all(any(inside(g, r) for r in regions) for g in (step['pixels'] or {}).get('regions', []))
    t = step['tree']
    names = [re.sub(r' x\d+$', '', x) for x in t['added'] + t['removed']] + [m['label'] for m in t['moved']]
    return ok and all(n in labels for n in names)


# ---------------------------------------------------------------------------------------------- result and files

def write_files(out, steps, header):
    out = Path(out)
    tiles = []
    total = 0
    for s in steps:
        rgba = s.pop('_rgba', None)
        d = out / 'steps' / ('%02d' % s['n'])
        d.mkdir(parents=True, exist_ok=True)
        (d / 'tree.txt').write_text('\n'.join(['+ ' + x for x in s['tree']['added']] + ['- ' + x for x in s['tree']['removed']] +
                                              ['~ %s %s -> %s' % (m['label'], m['from'], m['to']) for m in s['tree']['moved']]) + '\n')
        if rgba and s['verdict'] != SAME:
            w, h, old, new = rgba
            files = {'base.png': IMG.write_png(w, h, old), 'head.png': IMG.write_png(w, h, new)}
            diff = IMG.diff_picture(old, new, w, h, s['pixels']['regions'])
            files['diff.png'] = IMG.write_png(w, h, diff)
            sw, sh, sbs = IMG.side_by_side([old, new, diff], w, h)
            files['side-by-side.png'] = IMG.write_png(sw, sh, sbs)
            for name, data in files.items():
                (d / name).write_bytes(data)
                total += len(data)
        if rgba:
            w, h, old, new = rgba
            tw, th, pair = IMG.side_by_side([old, new], w, h)
            tiles.append(IMG.shrink(pair, tw, th, 4))
    sheet = IMG.contact_sheet(tiles)
    if sheet:
        (out / 'contact-sheet.png').write_bytes(sheet)
        total += len(sheet)
    return total


def report_lines(res):
    lines = ['frostline compare %s (%s) -> %s (%s) with recipe %s: %s' % (res['base']['ref'], res['base']['sha'][:8], res['head']['ref'],
                                                                           res['head']['sha'][:8], res['recipe'], res['verdict'].upper())]
    if res.get('noise', {}).get('steps_unstable'):
        lines.append('noise: %d step(s) differed between the two base runs and were left out where they differ' % res['noise']['steps_unstable'])
    bad = [s for s in res.get('steps', []) if s['verdict'] in (CHANGED, APPROVED)]
    for s in bad[:20]:
        t = s['tree']
        what = []
        if t['added']:
            what.append('added %s' % ', '.join(t['added'][:3]))
        if t['removed']:
            what.append('removed %s' % ', '.join(t['removed'][:3]))
        if t['moved']:
            what.append('moved %s' % ', '.join(m['label'] for m in t['moved'][:3]))
        px = (s.get('pixels') or {})
        if px.get('regions'):
            what.append('%d pixel region(s), %.2f%% of the screen' % (len(px['regions']), px['changed_pct']))
        if s.get('why'):
            what.append(s['why'])
        lines.append('step %d (%s) %s: %s' % (s['n'], s.get('cmd'), s['verdict'], '; '.join(what) or 'changed'))
    if len(bad) > 20:
        lines.append('... %d more changed steps (result.json)' % (len(bad) - 20))
    if res.get('error'):
        lines.append(res['error'])
    if res.get('next'):
        lines.append('next: ' + res['next'])
    return lines[:30]


# ---------------------------------------------------------------------------------------------- the run

def default_out(o, base_sha, head_sha):
    return 'frostline-compare-%s-%s-%s' % (o['recipe'], base_sha[:7], head_sha[:7])


def trust_flags(o, sha):
    """`dev --trust-source COMMIT` for the pass whose ref is that commit: every --trust-source of compare names one commit (a prefix is enough)"""
    return ['--trust-source', sha] if sha and any(sha.startswith(t) for t in o.get('trust_source') or []) else []


def passes(o, cli, out, say, clean=True, shas=None, timings=None):
    """run base, base, head: [(label, ref, directory)] in order; returns {label: observations} or raises CompareError"""
    seen = {}
    stop = time.monotonic() + o['deadline'] if o.get('deadline') else None
    for label, ref in (('a1', o['base']), ('a2', o['base']), ('b', o['head'])):
        if stop and time.monotonic() > stop:   # the limit is checked between passes: a pass that has started is not cut
            raise CompareError('timeout', 'the %.0f s limit passed before the %s pass; the passes done so far are in %s' % (o['deadline'], label, out), code=5)
        d = Path(out) / 'runs' / label
        d.mkdir(parents=True, exist_ok=True)
        dev = ['dev', '--ref', ref, '--no-recipe'] + (['--app', o['app']] if o.get('app') else []) + \
              (['--expect-visible', o['head_ready']] if o.get('head_ready') and label == 'b' else []) + \
              (['--backend', o['backend']] if o.get('backend') else []) + trust_flags(o, (shas or {}).get(ref))
        say('compare: %s on %s' % (label, ref))
        began = time.monotonic()
        rc, res = cli(dev)
        took = {'pass': label, 'ref': ref, 'dev_s': round(time.monotonic() - began, 1)}
        pause = res.get('reload_wait_s')
        for stage in res.get('stages') or []:
            if isinstance(stage, dict) and stage.get('settle_wait_s') is not None:
                pause = stage['settle_wait_s']
        if pause is not None:
            took['reload_pause_s'] = pause   # the crash guard between two reloads (dev's settle time)
        if timings is not None:
            timings.append(took)
        if rc != 0 or not res.get('ok', True):
            raise CompareError('infra', 'dev --ref %s failed at %s: %s' % (ref, res.get('stopped_at') or res.get('error') or rc,
                                                                          str(res.get('message') or res.get('next') or '')[:200]), code=40, step='dev', ref=ref)
        if clean:
            rc, res = cli(['relaunch', '--clear-state'])
            if rc != 0:
                raise CompareError('infra', 'relaunch --clear-state failed: %s' % str(res.get('message') or rc)[:200], code=40, step='relaunch', ref=ref)
        began = time.monotonic()
        rc, res = cli(['recipe', o['recipe'], '--output', str(d), '--observe'] + (['--app', o['app']] if o.get('app') else []))
        if rc != 0:
            failure = res.get('failure') or res.get('recipe') or {}
            raise CompareError('recipe-failed', 'the recipe %s failed on %s (%s): %s' % (o['recipe'], ref, label, str(res.get('message') or failure)[:240]),
                               code=11, ref=ref, run=label)
        took['recipe_s'] = round(time.monotonic() - began, 1)
        seen[label] = read_pass(d)
        if not seen[label]:
            raise CompareError('infra', 'the recipe ran but no step left a picture (is this kit older than `recipe --observe`?)', code=40)
    return seen


def compare(o, cli, say, cwd=None, runs=None):
    """returns (exit code, result). `runs` replaces the three passes with {a1, a2, b} observations (tests)"""
    t0 = time.time()
    base_sha, head_sha = resolve(o['base'], cwd), resolve(o['head'], cwd)
    native, deps = native_changes(base_sha, head_sha, cwd)
    if native or deps:
        raise CompareError('unsupported', 'head changes native files (%s): a JavaScript-only compare would run the old native code. '
                           'Build both refs and compare the builds (a later version: --build), or compare a JavaScript-only change' %
                           '; '.join((native[:6] + ['package %s' % d for d in deps[:6]])), code=2,
                           native=native, packages=deps)
    approvals = load_approvals(o['approve']) if o.get('approve') else []
    out = Path(o['out'] or default_out(o, base_sha, head_sha))
    out.mkdir(parents=True, exist_ok=True)
    res = {'ok': False, 'cmd': 'compare', 'recipe': o['recipe'], 'base': {'ref': o['base'], 'sha': base_sha, 'runs': 2},
           'head': {'ref': o['head'], 'sha': head_sha, 'runs': 1}, 'pixels': o['pixels'], 'artifacts': {'dir': str(out)}}
    try:
        timings = []
        seen = runs if runs is not None else passes(o, cli, out, say, shas={o['base']: base_sha, o['head']: head_sha}, timings=timings)
        res['passes'] = timings
    except CompareError as e:
        if e.kind == 'recipe-failed':
            res.update(verdict=RECIPE_FAILED, error=e.message, next='frostline recipe %s on that ref, then compare again' % o['recipe'])
        elif e.kind == 'infra':
            res.update(verdict=INFRA, error=e.message)
        else:
            raise
        return e.code, finish(res, out, [], o, t0)
    steps, noise_steps = compare_steps(seen['a1'], seen['a2'], seen['b'], o['pixels'])
    for s in steps:
        if s['verdict'] == CHANGED and approve(s, approvals):
            s['verdict'] = APPROVED
    changed = [s['n'] for s in steps if s['verdict'] == CHANGED]
    res['noise'] = {'steps_unstable': noise_steps, 'pixel_share_pct': max([(x['pixels'] or {}).get('noise_pct', 0) for x in steps] or [0])}
    res['steps'] = steps
    res['changed_steps'] = changed
    res['verdict'] = CHANGED if changed else (APPROVED if any(s['verdict'] == APPROVED for s in steps) else SAME)
    res['ok'] = not changed
    code = EXIT[res['verdict']]
    if o.get('report_only'):
        code = 0
        res['report_only'] = True
    return code, finish(res, out, steps, o, t0)


def finish(res, out, steps, o, t0):
    size = write_files(out, steps, res) if steps else 0
    if size > MAX_OUT_BYTES:
        res['artifacts']['over_cap'] = True
    res['artifacts']['bytes'] = size
    res['took_s'] = round(time.time() - t0, 1)
    for s in steps:
        s.pop('_rgba', None)
    lines = report_lines(res)
    (Path(out) / 'report.md').write_text('\n'.join(lines) + '\n')
    (Path(out) / 'result.json').write_text(json.dumps(res, indent=1))
    res['report'] = lines
    return res
