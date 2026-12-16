"""Record the parity fixtures of `frostline compare`: run the OLD Python compare on scripted passes and store inputs + outputs.

The fixtures come only from the Python compare as it was at canon commit 8f8814d56 (the last main before the Go port deleted it):
    git worktree add ~/s/oldcmp 8f8814d56
    python3 record_parity.py ~/s/oldcmp/canon/stack/tools canon/go/cli/compare/testdata/parity
TOOLS_DIR = canon/stack/tools of a tree that still has frostline_compare.py. Never regenerate from anything else.
It also imports frostline_lookdiff.py from TOOLS_DIR: the Go broker's port deleted that module too (it is in 8f8814d56, and in main
8644179780, the last commit with the Python Code Mode broker), so the import only works against such an old tree, never this one.
`{root}` in --out / --flow is the scenario's scratch directory; the Go test substitutes its own."""
import json, os, re, shutil, sys, tempfile
from pathlib import Path

TOOLS, OUT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(TOOLS))
import frostline_compare as C
import frostline_compare_images as IMG
import frostline_lookdiff as LD

W, H = 96, 160


def shot(dots=(), bg=200, w=W, h=H, bar=None):
    px = bytearray(bytes([bg, bg, bg, 255]) * (w * h))
    for (x, y) in dots:
        for dx in range(8):
            for dy in range(8):
                i = ((y + dy) * w + x + dx) * 4
                px[i:i + 3] = bytes([10, 10, 10])
    if bar:   # a status-bar change at the top
        for y in range(0, 20):
            for x in range(0, w):
                i = (y * w + x) * 4
                px[i:i + 3] = bytes([255, 0, 0])
    return IMG.write_png(w, h, bytes(px))


def step(n, labels, dots=(), cmd='tapOn', w=W, h=H, bar=None, role=None):
    rows = [{'label': l, 'role': role or 'text', 'c': [x, y]} for l, x, y in labels]
    return {'n': n, 'png': shot(dots, w=w, h=h, bar=bar), 'meta': {'n': n, 'cmd': cmd, 'rows': rows}}


HOME = [('Feed', 40, 60), ('Profile', 40, 100)]
BUY = HOME + [('Buy', 40, 120)]
S = {}   # name -> {argv, approve, a1, a2, b (lists of steps), replies, head_ready}


def scenario(name, a1, a2, b, argv=None, approve=None, replies=None, out='out', flow='login.yaml'):
    S[name] = dict(argv=argv or [], approve=approve, runs={'a1': a1, 'a2': a2, 'b': b}, replies=replies or [], out=out, flow=flow)


scenario('same_noise',
         [step(1, HOME + [('12:01', 40, 20)], [(10, 50)])], [step(1, HOME + [('12:02', 40, 20)], [(10, 50), (70, 100)])],
         [step(1, HOME + [('12:03', 40, 20)], [(10, 50), (70, 100)])])
scenario('changed_added', [step(1, HOME, [(10, 50)])], [step(1, HOME, [(10, 50)])], [step(1, BUY, [(10, 50), (60, 120)])])
scenario('approved_step', [step(1, HOME, [(10, 50)])], [step(1, HOME, [(10, 50)])], [step(1, BUY, [(10, 50), (60, 120)])],
         approve={'name': 'approve.json', 'content': json.dumps([{'step': 1}])}, argv=['--approve', 'approve.json'])
scenario('approved_region_yaml', [step(1, HOME, [(10, 50)])], [step(1, HOME, [(10, 50)])], [step(1, BUY, [(10, 50), (60, 120)])],
         approve={'name': 'approve.yaml', 'content': 'approve:\n  - step: 1\n    region: [0, 0, 96, 160]\n    labels:\n      - Buy\n'},
         argv=['--approve', 'approve.yaml'])
scenario('approved_partial', [step(1, HOME, [(10, 50)])], [step(1, HOME, [(10, 50)])], [step(1, BUY, [(10, 50), (60, 120)])],
         approve={'name': 'approve.json', 'content': json.dumps([{'step': 1, 'labels': ['Buy']}])}, argv=['--approve', 'approve.json'])
scenario('report_only', [step(1, HOME)], [step(1, HOME)], [step(1, BUY)], argv=['--report-only'])
scenario('pixels_off', [step(1, HOME)], [step(1, HOME)], [step(1, HOME, [(60, 120)])], argv=['--pixels', 'off'])
scenario('step_one_side', [step(1, HOME), step(2, HOME)], [step(1, HOME), step(2, HOME)], [step(1, HOME), step(3, HOME, cmd='swipe')])
scenario('moved_removed_counts',
         [step(1, HOME + [('Item', 10, 10)] * 3 + [('Total 3', 40, 140)], [(10, 50)])], [step(1, HOME + [('Item', 10, 10)] * 3 + [('Total 3', 40, 140)], [(10, 50)])],
         [step(1, [('Feed', 40, 80), ('Item', 10, 10), ('Item', 10, 10), ('Total 4', 40, 140), ('Gone?', 5, 5)], [(10, 50)])])
scenario('number_noise', [step(1, HOME + [('clock 20:42:09', 40, 20)])], [step(1, HOME + [('clock 20:42:11', 40, 20)])],
         [step(1, HOME + [('clock 20:42:20', 40, 20), ('Welcome', 40, 120)])])
scenario('size_mismatch', [step(1, HOME)], [step(1, HOME)], [step(1, HOME, w=64, h=64)])
scenario('mask_real_size', [step(1, HOME, [(10, 300)], w=402, h=874)], [step(1, HOME, [(10, 300)], w=402, h=874)],
         [step(1, HOME, [(10, 300), (200, 500)], w=402, h=874, bar=True)])
scenario('status_bar_only', [step(1, HOME, w=402, h=874)], [step(1, HOME, w=402, h=874)], [step(1, HOME, w=402, h=874, bar=True)])
scenario('many_changed', [step(i, HOME) for i in range(1, 26)], [step(i, HOME) for i in range(1, 26)], [step(i, BUY) for i in range(1, 26)])
scenario('role_label', [step(1, [('', 40, 60)], role='button')], [step(1, [('', 40, 60)], role='button')], [step(1, [('', 40, 60), ('', 10, 10)], role='button')])
scenario('head_ready', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], argv=['--head-ready', 'New headline'])
scenario('needs_down_up', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], argv=['--head-ready', "It's ready"],
         replies=[{}, {}, {}, {}, {'rc': 1, 'res': {'ok': False, 'needs': 'down + up'}}])
scenario('metal_mismatch', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{}, {}, {}, {}, {'rc': 1, 'res': {'error': 'metal-mismatch'}}])
scenario('down_fails', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)],
         replies=[{}, {}, {}, {}, {'rc': 1, 'res': {'needs': 'down + up'}}, {'rc': 3, 'res': {'message': 'cannot stop'}}])
scenario('head_ready_fails', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], argv=['--head-ready', 'New headline'],
         replies=[{}, {}, {}, {}, {}, {'rc': 5, 'res': {'ok': False, 'message': 'timed out waiting'}}])
scenario('up_fails', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{'rc': 1, 'res': {'ok': False, 'message': 'no device'}}])
scenario('up_ok_false', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{'rc': 0, 'res': {'ok': False, 'error': 'busy'}}])
scenario('relaunch_fails', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{}, {}, {'rc': 2, 'res': None}])
scenario('flow_fails_b', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{}, {}, {}, {}, {}, {'rc': 11, 'res': {'message': 'step 3 failed'}}])
scenario('flow_fails_a1', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], replies=[{}, {'rc': 11, 'res': {'message': 'x' * 300}}])
scenario('no_pictures', [], [step(1, HOME)], [step(1, HOME)])
scenario('only_a1_has_n', [step(2, HOME)], [step(2, HOME)], [step(2, HOME), step(1, HOME)])

# an absolute --out, and a flow that brings a tree (the flow is staged with its .maestro directory; the first scenario's output
# is absolute, the second runs a tree flow into the relative default)
scenario('abs_out', [step(1, HOME, [(10, 50)])], [step(1, HOME, [(10, 50)])], [step(1, BUY, [(10, 50), (60, 120)])], out='{root}/abs-out')
scenario('flow_tree_same', [step(1, HOME)], [step(1, HOME)], [step(1, HOME)], flow='.maestro/login.yaml')
scenario('abs_out_flow_tree_changed', [step(1, HOME)], [step(1, HOME)], [step(1, BUY)], out='{root}/abs-out', flow='.maestro/login.yaml')

PARSE = [
    [], ['--base-app'], ['--base-app', 'Base.app'], ['--base-app', 'Base.app', '--head-app', 'Head.app'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'x.txt'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', '-x.yaml'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--pixels', 'pinned'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--deadline', 'soon'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--deadline', '0'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--timeout=900'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--nope'],
    ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', 'l.yaml', '--report-only=1'],
    ['--base-app=Base.app', '--head-app=Head.app', '--flow=l.yml', '--out=o', '--approve=a.json', '--head-ready=ok', '--report-only', '--pixels=off'],
    ['--head-app', 'Head.app', '--flow', 'l.yaml'], ['--base-app', 'B.app', '--head-app', 'H.app', '--flow', 'l.yaml', 'stray'],
    ['--base-app', 'B.app', '--head-app', 'H.app', '--flow', 'l.yaml', '--out'],
]

PATH_RE = re.compile(r'/[^\s\'",]*/([^/\s\'",]+)')


def norm_text(s):
    return PATH_RE.sub(r'\1', s) if isinstance(s, str) else s


def norm_result(res):
    res = json.loads(json.dumps(res))
    for k in ('took_s', 'recipe', 'report'):
        res.pop(k, None)
    res['artifacts'].pop('dir', None)
    res['artifacts'].pop('bytes', None)
    for p in res.get('passes', []):
        p.pop('launch_s', None), p.pop('recipe_s', None)
        p['app'] = norm_text(p['app'])
    for k in ('flow', 'error', 'next'):
        if k in res:
            res[k] = norm_text(res[k])
    for side in ('base', 'head'):
        res[side]['app'] = norm_text(res[side]['app'])
    return res


ROOT = ['']


def norm_call(args):
    out = []
    for a in args:
        a = a.replace(ROOT[0], '{root}') if ROOT[0] else a
        out.append('{flow}' if a.endswith('login.yaml') else '{base}' if a.endswith('Base.app') else '{head}' if a.endswith('Head.app') else a)
    return out


def write_run(dst, steps):
    obs = Path(dst) / 'observe'
    obs.mkdir(parents=True, exist_ok=True)
    for s in steps:
        (obs / ('%03d.png' % s['n'])).write_bytes(s['png'])
        (obs / ('%03d.json' % s['n'])).write_text(json.dumps(s['meta']))


def files_listing(out):
    listing = {}
    for p in sorted(Path(out).rglob('*')):
        rel = p.relative_to(out)
        if p.is_dir() or rel.parts[0] == 'runs':
            continue
        if p.suffix == '.png':
            d = LD.decode_png(p.read_bytes())
            import hashlib
            listing[str(rel)] = 'png %dx%d %s' % (d[0], d[1], hashlib.sha256(d[2]).hexdigest()[:16])
        elif p.name == 'result.json':
            continue
        else:
            listing[str(rel)] = p.read_text()
    return listing


def apps(root):
    for name, body in (('Base.app', b'bin'), ('Head.app', b'bin2')):
        d = Path(root) / name
        d.mkdir()
        (d / 'Info.plist').write_text('<plist/>')
        (d / 'App').write_bytes(body)
        (d / 'Res').mkdir()
        (d / 'Res' / 'a.txt').write_text('a')
    (Path(root) / 'login.yaml').write_text('appId: com.x.App\n---\n- tapOn: "Buy"\n')
    tree = Path(root) / '.maestro'
    (tree / 'sub').mkdir(parents=True)
    (tree / 'login.yaml').write_text('appId: com.x.App\n---\n- runFlow: sub/a.yaml\n')
    (tree / 'sub' / 'a.yaml').write_text('appId: com.x.App\n---\n- tapOn: "Buy"\n')


for name, sc in S.items():
    tmp = Path(tempfile.mkdtemp(prefix='lab-parity-'))
    os.chdir(tmp)
    ROOT[0] = str(tmp)
    apps(tmp)
    out_dir = Path(sc['out'].replace('{root}', str(tmp)))
    if not out_dir.is_absolute():
        out_dir = tmp / out_dir
    if sc['approve']:
        (tmp / sc['approve']['name']).write_text(sc['approve']['content'])
    argv = ['--base-app', 'Base.app', '--head-app', 'Head.app', '--flow', sc['flow'], '--out', sc['out'].replace('{root}', str(tmp))] + sc['argv']
    for label, steps in sc['runs'].items():
        write_run(tmp / 'inputs' / label, steps)
    calls = []

    def cli(args, sc=sc, tmp=tmp, calls=calls):
        i = len(calls)
        calls.append(list(args))
        reply = sc['replies'][i] if i < len(sc['replies']) else {}
        rc, res = reply.get('rc', 0), reply.get('res', {'ok': True})
        if args[0] == 'flow' and rc == 0:
            d = Path(args[args.index('--output') + 1])
            label = d.name
            src = tmp / 'inputs' / label / 'observe'
            if src.is_dir() and any(src.iterdir()):
                shutil.copytree(src, d / 'observe', dirs_exist_ok=True)
        return rc, (res or {})
    try:
        o = C.parse(argv)
        code, res = C.compare(o, cli, lambda s: None, cwd=str(tmp))
        exp = dict(code=code, result=norm_result(json.loads((out_dir / 'result.json').read_text())),
                   report=(out_dir / 'report.md').read_text(), files=files_listing(out_dir), calls=[norm_call(c) for c in calls])
    except C.CompareError as e:
        exp = dict(error={'kind': e.kind, 'message': norm_text(e.message), 'code': e.code}, calls=[norm_call(c) for c in calls])
    d = OUT / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    json.dump(dict(argv=[a.replace(str(tmp), '{root}') for a in argv], approve=sc['approve'], replies=sc['replies']), open(d / 'scenario.json', 'w'), indent=1)
    json.dump(exp, open(d / 'expected.json', 'w'), indent=1, sort_keys=True)
    import base64
    packed = {label: {str(st['n']): {'png': base64.b64encode(st['png']).decode(), 'meta': st['meta']} for st in steps} for label, steps in sc['runs'].items()}
    json.dump(packed, open(d / 'inputs.json', 'w'), sort_keys=True)
    shutil.rmtree(tmp)
    print(name, exp.get('code', exp.get('error')))

parse = []
for argv in PARSE:
    try:
        o = C.parse(argv)
        parse.append({'argv': argv, 'ok': {k: o[k] for k in ('base_app', 'head_app', 'flow', 'out', 'approve', 'head_ready', 'pixels', 'deadline', 'report_only')}})
    except C.CompareError as e:
        parse.append({'argv': argv, 'error': {'kind': e.kind, 'message': e.message, 'code': e.code}})
json.dump(parse, open(OUT / 'parse.json', 'w'), indent=1)
print('parse', len(parse))
