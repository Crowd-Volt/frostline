#!/usr/bin/env python3
"""Make a review bundle (FORMAT.md) from one capture.py folder: the flow's report, its observe folder, its named
screenshots, the step stamps and the native recording.

  pack.py CAPTURE_DIR --into STORE --app-name ParityLab --bundle-id dev.frostline.parity.lab --app PATH.app \
      --revision SHA [--repo OWNER/NAME] [--label main] [--fixture NAME:VERSION] [--device NAME] [--title T]

Each `takeScreenshot: <name>` step of the flow is a checkpoint. The steps between two checkpoints are the actions into
the second, and the recording between their stamps is the clip. Stdlib plus ffmpeg, so a Mac runner can run it too.
Prints the bundle id.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bundle_store as BS   # noqa: E402

VIEW_W, THUMB_W, CLIP_W, CLIP_MAX_S = 720, 180, 540, 8.0
UNSAFE = re.compile(r'\b(buy|purchase|pay|checkout|place order|send|transfer|delete|withdraw|confirm payment)\b', re.I)
SKIP = {'takeScreenshot', 'startRecording', 'stopRecording', 'waitForAnimationToEnd'}
WAIT = {'assertVisible', 'extendedWaitUntil', 'assertNotVisible'}


def device_name(status: dict) -> str | None:
    """the device the run used, as `frostline status` named it (beats --device, which is only for runners without it)"""
    t = status.get('device_type')
    return t.get('name') if isinstance(t, dict) and isinstance(t.get('name'), str) else None


def slug(name: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:48]
    return s or 'state'


def label_of(name: str) -> str:
    s = re.sub(r'[-_]+', ' ', name).strip()
    return s[:1].upper() + s[1:]


def ffmpeg(*args) -> bytes:
    return subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True, capture_output=True,
                          timeout=300).stdout


def png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    if head[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('not a PNG: %s' % path)
    return int.from_bytes(head[16:20], 'big'), int.from_bytes(head[20:24], 'big')


def dhash(path: Path) -> str:
    """64-bit difference hash (9x8 grey, left > right), hex."""
    raw = ffmpeg('-i', path, '-vf', 'scale=9:8:flags=area,format=gray', '-f', 'rawvideo', '-')
    bits = 0
    for y in range(8):
        row = raw[y * 9:(y + 1) * 9]
        for x in range(8):
            bits = (bits << 1) | (row[x] > row[x + 1])
    return '%016x' % bits


def tree_digest(app: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(app.rglob('*')):
        if p.is_file() and not p.is_symlink():
            h.update(p.relative_to(app).as_posix().encode() + b'\0')
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return 'sha256:' + h.hexdigest()


def shot_name(arg) -> str | None:
    if isinstance(arg, str):
        return arg
    if isinstance(arg, dict):
        return arg.get('path') or arg.get('name')
    return None


def target_of(cmd: str, arg) -> dict:
    if isinstance(arg, str):
        return {'text': arg}
    if isinstance(arg, dict):
        t = {}
        for k_in, k_out in (('text', 'text'), ('id', 'id'), ('label', 'label'), ('visible', 'text')):
            v = arg.get(k_in)
            if isinstance(v, str):
                t[k_out] = v
            elif isinstance(v, dict) and isinstance(v.get('text'), str):
                t[k_out] = v['text']
        return t
    return {}


def action_of(i: int, row: dict, stamp: dict | None, t0: int | None) -> dict:
    cmd, arg, det = row['cmd'], row.get('arg'), row.get('detail') or {}
    a: dict = {'i': i, 'flow': {'cmd': cmd, 'arg': arg}}
    if stamp and t0:
        a['t_ms'] = round((stamp['end_mono_ns'] - t0) / 1e6)
    target = target_of(cmd, arg)
    if cmd == 'tapOn':
        a['verb'] = 'tap'
        if isinstance(det.get('tap'), list) and len(det['tap']) == 2:
            a['point'] = [round(float(v), 1) for v in det['tap']]
        el = det.get('element')
        if isinstance(el, dict) and isinstance(el.get('label'), str) and 'label' not in target:
            target['label'] = el['label']
    elif cmd == 'inputText':
        a['verb'] = 'type'
        if isinstance(arg, str) and arg != '<redacted>':
            a['text'] = arg
        else:
            a['secret'] = True
    elif cmd == 'launchApp':
        a['verb'] = 'launch'
    elif cmd == 'openLink':
        a['verb'] = 'open-url'
        a['url'] = arg if isinstance(arg, str) else (arg or {}).get('link')
    elif cmd.startswith('swipe') or cmd.startswith('scroll'):
        a['verb'] = 'swipe'
        a['direction'] = (arg or {}).get('direction', '') if isinstance(arg, dict) else ''
    elif cmd in ('pressKey', 'back'):
        a['verb'] = 'key'
        a['key'] = arg if isinstance(arg, str) else cmd
    elif cmd in WAIT:
        a['verb'] = 'wait'
    else:
        a['verb'] = cmd
    if target:
        a['target'] = target
    words = ' '.join(str(v) for v in target.values())
    a['safe'] = not (a['verb'] in ('tap', 'type') and UNSAFE.search(words or ''))
    return a


# UIKit's own elements (a sheet's dimming view, a menu's backdrop): not the app's, and not in every screen read
SYSTEM_LABELS = {'dismiss popup', 'dismiss context menu'}


IDENTIFIER_LIKE = re.compile(r'\b(View|Button|Cell|Item|Container|Controller)\b')


def anchor_labels(rows: list, prev: set, proven: list | tuple = ()) -> list[str]:
    """Up to 3 labels that mark this state: the ones the run's own flow found here with assertVisible (a replay finds them
    too); when it found none, labels new since the previous state, a name built like an accessibility identifier ("App
    Onboarding Languages View") last, because a later read can hide it"""
    def status_bar(r):   # the clock and radios change between runs: never an anchor
        c = r.get('c')
        return isinstance(c, list) and len(c) == 2 and isinstance(c[1], (int, float)) and c[1] < 54
    labels = [r.get('label') for r in rows if isinstance(r, dict) and isinstance(r.get('label'), str) and r.get('label').strip()
              and not status_bar(r)]
    labels = [x for x in labels if len(x) <= 60 and x.strip().lower() not in SYSTEM_LABELS and not re.search(r'\d{1,2}:\d{2}|^[\d%. ]+$|Wi-Fi bars|[Bb]attery', x)]
    fresh = [x for x in labels if x not in prev and labels.count(x) == 1] or [x for x in labels if labels.count(x) == 1]
    fresh.sort(key=lambda x: len(x.split()) >= 3 and bool(IDENTIFIER_LIKE.search(x)))
    pick: list[str] = []
    seen = [y for y in proven if y in labels]
    for x in seen or fresh:      # what the flow proved here, when it proved anything: other labels of live content come and go
        if x not in pick:
            pick.append(x)
    return pick[:3]


class Recording:
    def __init__(self, rec: Path):
        self.video = rec / 'video.mp4'
        meta = json.loads((rec / 'frames.json').read_text()) if (rec / 'frames.json').is_file() else {}
        frames = meta.get('frames') or []
        self.origin = meta.get('origin_ns')
        self.first_ms = frames[0].get('t_ms', 0) if frames else 0
        self.ok = self.video.is_file() and isinstance(self.origin, int) and bool(frames)
        self.end_ms = frames[-1].get('t_ms') if frames else None

    def seconds(self, mono_ns: int) -> float:
        return max(0.0, (mono_ns - self.origin) / 1e9 - self.first_ms / 1000)

    def cut(self, a_ns: int, b_ns: int, dest: Path) -> int:
        s, e = self.seconds(a_ns), self.seconds(b_ns)
        s = max(s, e - CLIP_MAX_S)
        if self.end_ms is not None:
            e = min(e, self.end_ms / 1000)
        if e - s < 0.15:
            raise ValueError('the recording does not cover this step')
        ffmpeg('-ss', '%.3f' % s, '-to', '%.3f' % e, '-i', self.video, '-an', '-vf', 'scale=%d:-2' % CLIP_W,
               '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', dest)
        return round((e - s) * 1000)


def _scalar(text: str) -> str:
    """a plain or quoted YAML scalar on one line, its comment left out"""
    t = text.strip()
    if t[:1] in ('"', "'"):
        q = t[0]
        end = t.find(q, 1)
        while q == "'" and end + 1 < len(t) and t[end + 1] == "'":   # '' is a quote inside single quotes
            end = t.find(q, end + 2)
        body = t[1:end] if end > 0 else t[1:]
        return body.replace("''", "'") if q == "'" else body.replace('\\"', '"')
    return re.split(r'\s+#', t, maxsplit=1)[0].strip()


def flow_plan(text: str) -> list[dict] | None:
    """The top-level steps of a Maestro flow file, read before the run: [{'n', 'cmd', 'shot'?}], numbered as `frostline test flow`
    numbers them (its report's `n`). Only the shape a flow has needs reading: the commands section (after `---`) is a list,
    one command per item, and a takeScreenshot names its state inline or as `path:`. None when the file is not that shape."""
    lines = text.splitlines()
    body = lines
    for i, line in enumerate(lines):
        if line.rstrip() == '---':
            body = lines[i + 1:]
            break
    steps: list[dict] = []
    indent = None
    for line in body:
        bare = line.split('#', 1)[0] if line.lstrip().startswith('#') else line
        if not bare.strip():
            continue
        lead = len(line) - len(line.lstrip(' '))
        if indent is None:
            if not line.lstrip().startswith('- '):
                return None
            indent = lead
        if lead == indent and line.lstrip().startswith('-'):
            item = line.lstrip()[1:].strip()
            if item.startswith(('{', '[')):
                return None   # flow style: not read here
            cmd, colon, rest = item.partition(':')
            step = {'n': len(steps) + 1, 'cmd': _scalar(cmd) if not colon else cmd.strip()}
            if colon and rest.strip() and step['cmd'] == 'takeScreenshot':
                step['shot'] = _scalar(rest)
            steps.append(step)
        elif lead <= indent:
            return None
        elif steps and steps[-1]['cmd'] == 'takeScreenshot' and 'shot' not in steps[-1]:
            key, colon, rest = line.strip().partition(':')
            if colon and key in ('path', 'name') and lead > indent:
                steps[-1]['shot'] = _scalar(rest)
    return steps or None


def checkpoint_id(name: str, n, taken: list[str]) -> str:
    """the id of the state a takeScreenshot step names: its file name as a slug, with the step number when the flow named it twice (and a
    number more when that is another state's name): an id has one state, or a page shows one of them and not the other"""
    first = cid = slug(Path(name).name)
    more = 1
    while cid in taken:
        cid = '%s-%s' % (first[:40], n) + ('-%d' % more if more > 1 else '')
        more += 1
    return cid


def target_text(arg) -> str:
    t = target_of('', arg)
    for k in ('label', 'text', 'id'):
        if t.get(k):
            return t[k]
    return ''


def read_flow(cap: Path, report: dict, rows: list[dict], missing: list) -> dict:
    """the bundle's flow record (FORMAT.md): the states the flow file declares, read before the run (capture.py copied it as
    flow.yaml), how many top-level steps it has and ran, and where the run broke. A plan that does not match the steps the run
    reported is not trusted: then the declared states are the ones the run reached, and `missing` says so."""
    top = [r for r in rows if '.' not in str(r.get('n'))]
    plan = None
    if (cap / 'flow.yaml').is_file():
        plan = flow_plan((cap / 'flow.yaml').read_text(errors='replace'))
    if plan is not None:
        by_n = {str(s['n']): s for s in plan}
        if any(by_n.get(str(r.get('n')), {}).get('cmd') != r.get('cmd') for r in top):
            plan = None
    if plan is None:
        missing.append({'what': 'flow plan', 'why': 'the flow file could not be read before the run: its declared states are '
                        'the ones the run reached'})
        plan = [{'n': int(r['n']), 'cmd': r['cmd'], **({'shot': shot_name(r.get('arg'))} if r['cmd'] == 'takeScreenshot' else {})}
                for r in top if str(r.get('n')).isdigit()]
    declared: list[dict] = []
    for s in plan:
        if s['cmd'] == 'takeScreenshot' and s.get('shot'):
            cid = checkpoint_id(s['shot'], s['n'], [d['id'] for d in declared])
            declared.append({'id': cid, 'label': label_of(Path(s['shot']).stem), 'step': s['n']})
    failed = next((r for r in top if r.get('status') == 'failed'), None)
    rec = {'file': (report.get('file') and Path(report['file']).name) or 'flow.yaml', 'steps_total': len(plan),
           'steps_run': len(top), 'result': 'passed' if report.get('ok') and failed is None else 'broken', 'declared': declared,
           'broke_at': None}
    if rec['result'] == 'broken':
        inner = failed
        for r in rows:   # the innermost failed step says what went wrong; its top-level step says where
            if failed and r.get('status') == 'failed' and str(r.get('n')).startswith(str(failed['n']) + '.'):
                inner = r
        last = top[-1] if top else None
        at = failed or {'n': int(last['n']) + 1 if last and str(last.get('n')).isdigit() else 1, 'cmd': '',
                        'error': report.get('error') or 'the flow stopped without a failed step (it timed out or the CLI exited)'}
        inner = inner or at
        rec['broke_at'] = {'step': int(at['n']), 'cmd': at.get('cmd') or '', 'target': target_text(at.get('arg')),
                           'error': str(inner.get('error') or '')[:600]}
        if inner is not at:
            rec['broke_at'].update(at=str(inner['n']), cmd=inner.get('cmd') or '', target=target_text(inner.get('arg')))
        if report.get('visible'):
            rec['broke_at']['visible'] = [str(x)[:80] for x in report['visible'][:40]]
    return rec


def broke_screen(cap: Path, report: dict, work: Path, rec: dict, missing: list) -> None:
    """the screen a broken run left: the flow's failure picture, else the last step it observed"""
    out = cap / 'flow'
    png = out / 'failure.png' if report.get('screenshot') and (out / 'failure.png').is_file() else None
    if png is None:
        seen = sorted((out / 'observe').glob('[0-9][0-9][0-9].png')) if (out / 'observe').is_dir() else []
        png = seen[-1] if seen else None
    if png is None:
        missing.append({'what': 'image', 'checkpoint': None, 'why': 'the broken run left no picture of its last screen'})
        return
    (work / 'broke').mkdir()
    shutil.copyfile(png, work / 'broke' / 'screen.png')
    pw, _ = png_size(png)
    ffmpeg('-i', png, '-vf', 'scale=%d:-2:flags=lanczos' % min(VIEW_W, pw), '-q:v', '3', work / 'broke' / 'screen.jpg')
    ffmpeg('-i', png, '-vf', 'scale=%d:-2:flags=lanczos' % THUMB_W, '-q:v', '4', work / 'broke' / 'screen.thumb.jpg')
    rec['broke_at'].update(image='broke/screen.png', view='broke/screen.jpg', thumb='broke/screen.thumb.jpg')


def base_of(spec: str | None) -> dict:
    """source.base from --base REVISION[@RUN]: the base's revision and the workflow run whose bundle holds its states"""
    if not spec:
        return {}
    rev, _, run = spec.partition('@')
    return {'base': {'revision': rev, **({'run': run} if run else {})}}


def build(cap: Path, work: Path, meta: dict) -> dict:
    flow_out = cap / 'flow'
    if (flow_out / 'report.json').is_file():
        report = json.loads((flow_out / 'report.json').read_text())
    else:   # the flow was stopped (capture's timeout) or the CLI died: its step lines are the record of what ran
        rows = [json.loads(x) for x in (cap / 'steps.jsonl').read_text().splitlines()] if (cap / 'steps.jsonl').is_file() else []
        report = {'ok': False, 'error': 'the flow ended without a report (capture timed out or the CLI exited)',
                  'steps': [{'n': r['step'], 'cmd': r.get('cmd'), 'status': r.get('status')} for r in rows]}
    stamps = {}
    if (cap / 'steps.jsonl').is_file():
        for line in (cap / 'steps.jsonl').read_text().splitlines():
            r = json.loads(line)
            stamps[str(r['step'])] = r
    capture = json.loads((cap / 'capture.json').read_text()) if (cap / 'capture.json').is_file() else {}
    t0 = capture.get('started_mono_ns')
    recs = sorted(cap.glob('rec*'))
    rec = Recording(recs[-1] if recs else cap / 'rec')
    (work / 'cp').mkdir(parents=True)
    run: dict = {'format': BS.FORMAT, 'created': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    checkpoints, actions, transitions, missing = [], [], [], []
    given: list[str] = []       # every state's id, also of one that lost its picture: the flow's declared ids count it too
    pending: list[int] = []
    proven: list[str] = []      # labels the flow's own assertVisible steps found since the previous state
    prev_labels: set = set()
    prev_cp = None
    viewport = None
    for row in report.get('steps') or []:
        n = str(row.get('n'))
        if '.' in n or row.get('status') not in ('passed', 'warned'):
            continue   # a failed step is the flow record's broke_at
        cmd = row['cmd']
        if cmd in WAIT:
            proven += [m['label'] for m in (row.get('detail') or {}).get('matched') or []
                       if isinstance(m, dict) and isinstance(m.get('label'), str)]
        if cmd != 'takeScreenshot':
            if cmd not in SKIP:
                actions.append(action_of(len(actions), row, stamps.get(n), t0))
                pending.append(actions[-1]['i'])
            continue
        name = shot_name(row.get('arg'))
        if not name:
            continue
        cid = checkpoint_id(name, n, given)
        given.append(cid)
        png = flow_out / (Path(name).name if name.endswith('.png') else Path(name).name + '.png')
        if not png.is_file():
            missing.append({'what': 'image', 'checkpoint': cid, 'why': 'no %s in the flow output' % png.name})
            continue
        cp = {'id': cid, 'label': label_of(Path(name).stem), 'step': n}
        if n in stamps and t0:
            cp['t_ms'] = round((stamps[n]['end_mono_ns'] - t0) / 1e6)
        shutil.copyfile(png, work / 'cp' / (cid + '.png'))
        pw, ph = png_size(png)
        ffmpeg('-i', png, '-vf', 'scale=%d:-2:flags=lanczos' % min(VIEW_W, pw), '-q:v', '3', work / 'cp' / (cid + '.jpg'))
        ffmpeg('-i', png, '-vf', 'scale=%d:-2:flags=lanczos' % THUMB_W, '-q:v', '4', work / 'cp' / (cid + '.thumb.jpg'))
        cp.update(image='cp/%s.png' % cid, view='cp/%s.jpg' % cid, thumb='cp/%s.thumb.jpg' % cid)
        obs = flow_out / 'observe' / ('%03d.json' % int(n))
        rows = []
        if obs.is_file():
            o = json.loads(obs.read_text())
            rows = o.get('rows') or []
            if not rows:
                missing.append({'what': 'accessibility tree', 'checkpoint': cid, 'why': 'the tree read at this step returned no elements'})
            (work / 'cp' / (cid + '.tree.json')).write_text(json.dumps({'w': o.get('w'), 'h': o.get('h'), 'rows': rows}))
            cp['tree'] = 'cp/%s.tree.json' % cid
            if viewport is None and o.get('w'):
                viewport = {'w': pw, 'h': ph, 'scale': round(pw / o['w'], 2)}
        else:
            missing.append({'what': 'accessibility tree', 'checkpoint': cid, 'why': 'the flow observed no tree at this step'})
        cp['anchor'] = {'labels': anchor_labels(rows, prev_labels, proven), 'dhash': dhash(png)}
        proven = []
        prev_labels = {r.get('label') for r in rows if isinstance(r, dict)}
        for i in pending:
            actions[i]['into'] = cid
        if prev_cp is not None:
            tr = {'from': prev_cp['id'], 'to': cid, 'actions': pending}
            a_ns = stamps.get(prev_cp['step'], {}).get('end_mono_ns')
            b_ns = stamps.get(n, {}).get('end_mono_ns')
            if rec.ok and a_ns and b_ns:
                (work / 'clips').mkdir(exist_ok=True)
                name_clip = '%s--%s.mp4' % (prev_cp['id'], cid)
                try:
                    tr['clip_ms'] = rec.cut(a_ns, b_ns, work / 'clips' / name_clip)
                    tr['clip'] = 'clips/' + name_clip
                except (ValueError, subprocess.CalledProcessError) as e:
                    missing.append({'what': 'clip', 'to': cid, 'why': str(e)[:200]})
            else:
                missing.append({'what': 'clip', 'to': cid, 'why': 'the run had no native recording with timestamps for this step'})
            transitions.append(tr)
        elif pending:
            transitions.append({'from': None, 'to': cid, 'actions': pending})
        pending = []
        checkpoints.append(cp)
        prev_cp = cp
    flow = read_flow(cap, report, report.get('steps') or [], missing)
    if not flow['declared']:
        raise BS.BundleError('the flow named no states: add takeScreenshot steps')
    if flow['broke_at']:
        broke_screen(cap, report, work, flow, missing)
    if viewport is None:   # broke before its first state: the size comes from any step the run observed
        for obs in sorted((flow_out / 'observe').glob('[0-9][0-9][0-9].json')) if (flow_out / 'observe').is_dir() else []:
            o = json.loads(obs.read_text())
            png = obs.with_suffix('.png')
            if o.get('w') and png.is_file():
                pw, _ = png_size(png)
                viewport = {'w': pw, 'h': png_size(png)[1], 'scale': round(pw / o['w'], 2)}
                break
    status = capture.get('status') or {}
    version = capture.get('frostline_version') or ''
    m = re.search(r'(\d+\.\d+\.\d+(?:\.\d+)?)', version)
    run.update(
        title=meta.get('title') or report.get('name'),
        app={'name': meta['app_name'], 'bundle_id': meta.get('bundle_id') or report.get('appId'), 'digest': meta.get('app_digest'),
             'launch': meta.get('launch') or meta['app_name']},
        source={'repo': meta.get('repo'), 'revision': meta.get('revision'), 'label': meta.get('label'), **({'run': meta['run']} if meta.get('run') else {}),
                **base_of(meta.get('base'))},
        fixture={'name': meta.get('fixture_name') or report.get('name'), 'version': meta.get('fixture_version')},
        viewport={**(viewport or {}), 'device': device_name(status) or meta.get('device')},
        kit={'version': meta.get('kit') or (m.group(1) if m else None), 'about': version[:200]},
        runner={'kind': meta.get('runner_kind', 'frostline-linux'), 'host': meta.get('host'), 'driver': 'frostline test flow',
                'flow_ok': bool(report.get('ok')), 'flow_s': report.get('flow_s')},
        flow=flow, checkpoints=checkpoints, actions=actions, transitions=transitions, missing=missing,
    )
    (work / 'bundle.json').write_text(json.dumps(run, indent=1))
    return run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('capture', type=Path)
    ap.add_argument('--into', type=Path, required=True, help='the bundle store (the review server root)')
    ap.add_argument('--app-name', required=True)
    ap.add_argument('--bundle-id')
    ap.add_argument('--app', type=Path, help='the .app that ran: its digest goes into the bundle')
    ap.add_argument('--app-digest')
    ap.add_argument('--launch-name', help='the name the app was added under on the runner (frostline up NAME)')
    ap.add_argument('--revision', required=True)
    ap.add_argument('--repo')
    ap.add_argument('--label')
    ap.add_argument('--run', help='the number of the workflow run that recorded it (FORMAT.md source.run)')
    ap.add_argument('--base', help='REVISION[@RUN]: the base this run is compared with (FORMAT.md source.base)')
    ap.add_argument('--fixture', help='NAME:VERSION')
    ap.add_argument('--device')
    ap.add_argument('--kit')
    ap.add_argument('--host')
    ap.add_argument('--title')
    a = ap.parse_args(argv)
    meta = {'app_name': a.app_name, 'bundle_id': a.bundle_id, 'revision': a.revision, 'repo': a.repo, 'label': a.label, 'run': a.run,
            'device': a.device, 'kit': a.kit, 'host': a.host, 'title': a.title,
            'base': a.base, 'app_digest': a.app_digest or (tree_digest(a.app) if a.app else None), 'launch': a.launch_name}
    if a.fixture:
        meta['fixture_name'], _, meta['fixture_version'] = a.fixture.partition(':')
    store = BS.Store(a.into)
    with tempfile.TemporaryDirectory(dir=store.root, prefix='.new-') as tmp:
        work = Path(tmp) / 'b'
        work.mkdir()
        build(a.capture, work, meta)
        BS.write_sums(work)
        bid = store.add(work)
    print(bid)
    return 0


if __name__ == '__main__':
    sys.exit(main())
