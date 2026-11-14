#!/usr/bin/env python3
"""frostline MCP server (canon4.6 H08): the frostline agent CLI as Model Context Protocol tools over stdio.

  ssh rowan-ios-arm-box frostline mcp          (Claude Code: claude mcp add frostline -- ssh rowan-ios-arm-box frostline mcp)

Python stdlib only. JSON-RPC 2.0, one message per line (the MCP stdio transport). Every tool runs the CLI
(stack/tools/frostline.py) as a subprocess, so the CLI's rules hold unchanged: one session at a time under LAUNCH.lock,
the idle gate, PID-scoped teardown, the session transcript (agent-calls.jsonl). The tool result is the CLI's JSON;
`screenshot` returns the PNG as an image block. A failed CLI call (non-zero exit) is a tool result with isError: true.
Nothing but JSON-RPC is written to stdout; diagnostics go to stderr.

lab 4 L4-0097, concurrent devices: every tool takes an optional `device` (a name, or "auto" for up) and acts on that device
only (frostline --device NAME ...); `devices` lists them. The server's default device is `frostline mcp --device NAME` (or
FROSTLINE_DEVICE); without one, tools act on the solo session as before.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLI = Path(__file__).resolve().with_name('frostline.py')
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as FC   # noqa: E402  canon4.11 H13: one resolver
STATE = FC.resolve().agent
def _server_version():
    """canon4.35 (root): the release the kit says it is (as #388's --version: frostline_config.kit_release), not the kit format"""
    try:
        home = os.environ.get('FROSTLINE_HOME') or str(Path(__file__).resolve().parents[2])
        rel = FC.kit_release(home)
        if rel:
            return rel.replace('canon ', '')
    except Exception:   # noqa: BLE001 - the server still starts
        pass
    return '4.35'


SERVER = {'name': 'frostline', 'version': _server_version()}
PROTOCOLS = ('2025-06-18', '2025-03-26', '2024-11-05')
KEYS = ['return', 'enter', 'escape', 'backspace', 'tab', 'space']   # the common ones; `name` also takes any `frostline key` name or chord (L4-0155)


def num(desc):
    return {'type': 'number', 'description': desc}


def obj(props=None, required=()):
    return {'type': 'object', 'properties': props or {}, 'required': list(required), 'additionalProperties': False}


TOOLS = [
    ('up', 'Boot the stack and an iOS simulator app (app = an added app or a .app path on this host); returns at the first UI frame (about 30-80 s). Holds LAUNCH.lock: refuses (busy) while another launch is live.',
     obj({'app': {'type': 'string', 'description': 'an added app by name (see the apps tool), "settings" for iOS Settings, or the path of a simulator .app on this host'},
          'metro': {'type': 'boolean', 'description': 'with app: keep the per-run Metro front (dev-client apps)'},
          'ui_timeout': num('seconds to wait for the first UI frame (default 300)'),
          'doctor': {'type': 'boolean', 'description': 'live doctor probes and a report at down'},
          'appearance': {'type': 'string', 'enum': ['light', 'dark'], 'description': 'scene appearance (as simctl ui appearance)'},
          'software_keyboard': {'type': 'boolean', 'description': 'draw the iOS software keyboard (variant swkbd)'},
          'name': {'type': 'string', 'description': 'session name ([0-9A-Za-z.-]+); default agent-<UTC time>'},
          'minutes': {'type': 'integer', 'enum': [10, 23, 60], 'description': 'launch bound in minutes (default 23)'},
          'variant': {'type': 'string', 'description': 'diagnostic launch variant tokens joined by "+" (default canon)'},
          'timeout': num('seconds to wait for home (default 240)'),
          'clear_state': {'type': 'boolean', 'description': 'erase the app\'s saved data first (a fresh install, keychain included; keep_keychain keeps it)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the app\'s keychain items'},
          'cpus': {'type': 'string', 'description': 'devices: CPU budget auto (default: a fair block of the host CPUs), share, '
                   'all, or a list like 0-2,5'},
          'slots': {'type': 'integer', 'description': 'with cpus auto, split the host into at least this many blocks'}})),
    ('apps', 'List the apps added on this box (frostline add): name, version, bundle id. Pass a name as up\'s app.', obj()),
    ('down', 'End the session: PID-scoped teardown of this launch only; reports leftover processes (should be []).', obj()),
    ('relaunch', 'Native app relaunch: kill and restart the app process (with its DisplayHost/FrontBoard host, daemons and '
                 'darlingserver) while DNS-SD, the Metro front, the app data and the caches stay warm. Returns when home shows data, '
                 'with relaunch_s and per-phase times. Also recovers an app that died within the last 60 s.',
     obj({'timeout': num('seconds to wait for home after the new app starts (default 120)'),
          'clear_state': {'type': 'boolean', 'description': 'start from the launch-time app data (like Maestro clearState)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the app\'s keychain items'},
          'force': {'type': 'boolean', 'description': 'with clear_state: also delete a shared group container'}})),
    ('status', 'Session state, app pid, uptime, remaining launch time, boot timeline.', obj()),
    ('screenshot', 'The current screen as a 402x874 PNG (1 px = 1 pt).', obj()),
    ('tap', 'Tap at a point (points = pixels; 402x874, origin top-left).',
     obj({'x': num('x in points'), 'y': num('y in points'), 'hold_ms': {'type': 'integer', 'description': 'press duration (default 80)'}},
         ('x', 'y'))),
    ('tap_label', 'Tap the visible element whose accessibility label or text matches (from the view tree). Tab bar buttons are '
                  'named Home, Browse, Profile, Map, Search.',
     obj({'label': {'type': 'string'}, 'contains': {'type': 'boolean', 'description': 'substring match (default exact)'},
          'index': {'type': 'integer', 'description': 'pick the k-th match (0-based)'},
          'wait': num('seconds to keep looking (default 0)')}, ('label',))),
    ('tap_text', 'Tap visible text when no label fits: unlabelled buttons, canvas and game UIs. Looks for a '
                 'ui-tree label first (as tap_label), else reads the current frame with on-box OCR and taps the centre of the '
                 'matching words. Refuses when several places show the text unless nth picks one. Order: tap_label, then '
                 'tap_text, then tap with coordinates. Reports via (label/ocr), the matched text, its box and confidence.',
     obj({'text': {'type': 'string'}, 'contains': {'type': 'boolean', 'description': 'the text may be part of a longer label or line'},
          'nth': {'type': 'integer', 'description': 'which match when several places show it (0 = top-left first)'},
          'wait': num('seconds to keep looking (default 0)'),
          'ocr_only': {'type': 'boolean', 'description': 'skip the ui-tree, read the frame only'}}, ('text',))),
    ('ocr', 'Visible text on the current frame (on-box OCR): lines with boxes in points and confidence; with text, '
            'only the places showing it. For screens whose ui-tree has no labels.',
     obj({'text': {'type': 'string'}, 'contains': {'type': 'boolean'}})),
    ('swipe', 'Swipe from (x1,y1) to (x2,y2) over ms milliseconds (scroll content: swipe up = y1 > y2).',
     obj({'x1': num('start x'), 'y1': num('start y'), 'x2': num('end x'), 'y2': num('end y'),
          'ms': {'type': 'integer', 'description': 'duration (default 300)'}}, ('x1', 'y1', 'x2', 'y2'))),
    ('pinch', 'Two-finger pinch centred at (x, y): scale > 1 spreads the fingers (zoom in), < 1 pinches them together (zoom out).',
     obj({'x': num('centre x'), 'y': num('centre y'), 'scale': num('final / initial finger separation'),
          'ms': {'type': 'integer', 'description': 'duration (default 600)'}, 'distance': num('start separation in points (default 60; 160 when scale < 1)'),
          'angle': num('finger axis in degrees (default 0, horizontal)')}, ('x', 'y', 'scale'))),
    ('multitouch', 'Up to 5 simultaneous fingers: each finger is a list of [t_ms, x, y] samples (down at its first, up at its last); '
                   'frames every frame_ms (default 16) with positions interpolated.',
     obj({'fingers': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}}},
          'frame_ms': {'type': 'integer'}}, ('fingers',))),
    ('type', 'Type text into the focused field (HID keys for lowercase/digits/space/-, else the observer insertText); '
             'returns the field text read back.',
     obj({'text': {'type': 'string'}, 'via': {'type': 'string', 'enum': ['hid', 'text']}}, ('text',))),
    ('hold', 'Hold one finger down at x, y for ms ("20s"), optionally then move to to_x, to_y over move_ms and hold after_ms (joysticks, pedals, long drags).',
     obj({'x': {'type': 'number'}, 'y': {'type': 'number'}, 'ms': {'type': 'string'}, 'to_x': {'type': 'number'},
          'to_y': {'type': 'number'}, 'move_ms': {'type': 'string'}, 'after_ms': {'type': 'string'}}, ('x', 'y'))),
    ('key', 'Press a key, a chord (ctrl+left) or hold one (hold "800ms"). Names: return, space, escape, tab, backspace, '
            'left/right/up/down, shift, ctrl, alt, cmd, f1-f12, home, end, pageup, pagedown, a-z, 0-9. down/up press or release '
            'and leave it; timeline "up@0-3000,left@1000-1800" plays overlapping holds (games).',
     obj({'name': {'type': 'string'}, 'count': {'type': 'integer'}, 'hold': {'type': 'string'},
          'down': {'type': 'boolean'}, 'up': {'type': 'boolean'}, 'timeline': {'type': 'string'}}, ())),
    ('back', 'Go back one screen: taps the navigation bar\'s back item (else a visible "Back"/"Go back" control, else one '
             'left-edge swipe); never sends a second navigation input; verifies the screen changed.',
     obj({'timeout': num('seconds (default 15)')})),
    ('ui_tree', 'The app\'s view tree from the in-app observer: labelled/texted/identified views with frames and tap centres.',
     obj({'all': {'type': 'boolean', 'description': 'every view, not only labelled ones'},
          'compact': {'type': 'boolean', 'description': 'short rows (default true)'}})),
    ('find', 'Like tap_label without the tap: is a visible element with this label/text on screen, and where.',
     obj({'label': {'type': 'string'}, 'contains': {'type': 'boolean'}, 'wait': num('seconds to keep looking')}, ('label',))),
    ('wait_stable', 'Wait until the screen content stops changing for ms milliseconds.',
     obj({'ms': {'type': 'integer', 'description': 'stable time (default 1000)'}, 'timeout': num('seconds (default 15)')})),
    ('logs', 'App logs: js (console/RN errors, default), native (app stderr: Darling, observer, NSLog) or app_stdout.',
     obj({'source': {'type': 'string', 'enum': ['js', 'native', 'app_stdout']}, 'since': num('js only: the last S seconds'),
          'tail': {'type': 'integer', 'description': 'last N lines'}, 'grep': {'type': 'string', 'description': 'regex filter'},
          'cursor': {'type': 'integer', 'description': 'byte offset returned by a previous call'},
          'level': {'type': 'string', 'enum': ['trace', 'info', 'warn', 'error', 'fatal'],
                    'description': 'js only: this level and above (React Native boundary-caught errors are error)'}})),
    ('doctor', 'Compatibility report of a run (frostline-doctor): outcome, root-cause signatures and the ranked missing '
               'links (owner, next step). Default: the current or last session; read-only.',
     obj({'run': {'type': 'string', 'description': 'run directory on this host (default: the session run)'}})),
    ('test', 'canon4.9: run an XCTest bundle from an .xctestrun (xcodebuild test-without-building on Linux): hosted bundles in '
             'their test host app, logic bundles in the xctest agent; relaunches after a crash or hang, skipping tests that already '
             'started. Returns run/passed/failed/skipped/crashed and the paths of summary.json and the JUnit XML. Holds LAUNCH.lock '
             'like up (one session at a time); minutes per iteration.',
     obj({'target': {'type': 'string', 'description': 'test products directory on this host (with the .xctestrun), or the .app/.xctest in it'},
          'xctestrun': {'type': 'string', 'description': 'the .xctestrun path (default: the only one next to target)'},
          'test_target': {'type': 'string', 'description': 'TestTarget BlueprintName when the .xctestrun has several'},
          'name': {'type': 'string', 'description': 'run name ([0-9A-Za-z.-]+)'},
          'max_iterations': {'type': 'integer', 'description': 'relaunches after a crash or hang (default 6)'},
          'test_hang': {'type': 'integer', 'description': 'seconds before a test without a result line is stopped (default 150)'},
          'clear_state': {'type': 'boolean', 'description': 'erase the test host app\'s saved data first (a fresh target app)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the host app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the host app\'s keychain items'},
          'junit': {'type': 'string', 'description': 'JUnit XML output path on this host'}}, ('target',))),
    ('snapshot', 'Thread + darlingserver microthread snapshot of the running session (for a hang: which threads wait '
                 'where). Also taken automatically on the first input timeout and when first UI is missing at +90 s.',
     obj({})),
    ('flow', 'Run a Maestro-format flow (supported subset: docs/agent/SKILL.md). Pass `yaml` (the flow text) or `file` '
             '(a path on this host). Returns the per-step report; launchApp boots a session when none is up.',
     obj({'yaml': {'type': 'string', 'description': 'flow file contents'}, 'file': {'type': 'string', 'description': 'path on this host'},
          'dry_run': {'type': 'boolean', 'description': 'only check the file against the supported subset'}})),
    ('devices', 'List every device on this host: device name, session, state, app.', obj({})),
]
# lab 4 L4-0097: every tool may target one device
DEVICE_PROP = {'type': 'string', 'description': 'device name (d1, d2, ... or your own [0-9A-Za-z-]); "auto" for up = the first '
                                                'free device. Omit for the server default (the solo session unless the server '
                                                'was started with --device).'}
for _t in TOOLS:
    _t[2]['properties']['device'] = DEVICE_PROP
DEFAULT_DEVICE = None
if '--device' in sys.argv[1:-1]:
    DEFAULT_DEVICE = sys.argv[sys.argv.index('--device') + 1]


def log(*a):
    print('frostline-mcp', *a, file=sys.stderr, flush=True)


def cli(args, binary=False, timeout=1800):
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', FROSTLINE_OUTPUT='json')   # devx: the CLI's JSON contract, explicitly
    p = subprocess.run([sys.executable, '-B', str(CLI)] + [str(x) for x in args], capture_output=True, timeout=timeout,
                       env=env, stdin=subprocess.DEVNULL)
    if binary:
        meta = p.stderr.decode('utf-8', 'replace').strip().splitlines()
        return p.returncode, p.stdout, (meta[-1] if meta else '')
    return p.returncode, p.stdout.decode('utf-8', 'replace').strip(), p.stderr.decode('utf-8', 'replace').strip()


def flag(args, name, value):
    if value is None or value is False:
        return
    args.append('--' + name)
    if value is not True:
        args.append(str(value))


def argv_for(name, a):
    if name == 'up':
        args = ['up']
        app = a.get('app')
        if app and not os.path.isdir(app):   # devx: an added app's name (frostline apps) or "settings"
            args.append(app)
            app = None
        for k, v in (('name', a.get('name')), ('minutes', a.get('minutes')), ('timeout', a.get('timeout')), ('app', app),
                     ('appearance', a.get('appearance'))):
            flag(args, k, v)
        flag(args, 'ui-timeout', a.get('ui_timeout'))
        flag(args, 'metro', bool(a.get('metro')))
        flag(args, 'doctor', bool(a.get('doctor')))
        flag(args, 'clear-state', bool(a.get('clear_state')))
        flag(args, 'keychain', bool(a.get('keychain')))
        flag(args, 'keep-keychain', bool(a.get('keep_keychain')))
        v = '+'.join(x for x in [a.get('variant') or '', 'swkbd' if a.get('software_keyboard') else ''] if x)
        flag(args, 'variant', v or None)
        for k in ('cpus', 'slots'):   # lab 4 L4-0100
            flag(args, k, a.get(k))
        return args
    if name in ('down', 'status', 'apps'):
        return [name]
    if name == 'relaunch':
        args = ['relaunch']
        flag(args, 'timeout', a.get('timeout'))
        flag(args, 'clear-state', bool(a.get('clear_state')))
        flag(args, 'keychain', bool(a.get('keychain')))
        flag(args, 'keep-keychain', bool(a.get('keep_keychain')))
        flag(args, 'force', bool(a.get('force')))
        return args
    if name == 'tap':
        args = ['tap', a['x'], a['y']]
        flag(args, 'hold', a.get('hold_ms'))
        return args
    if name == 'tap_text':
        args = ['tap', '--text', a['text']]
        flag(args, 'contains', bool(a.get('contains')))
        flag(args, 'nth', a.get('nth'))
        flag(args, 'wait', a.get('wait'))
        flag(args, 'ocr-only', bool(a.get('ocr_only')))
        return args
    if name == 'ocr':
        args = ['ocr']
        if a.get('text'):
            args += ['--text', a['text']]
        flag(args, 'contains', bool(a.get('contains')))
        return args
    if name in ('tap_label', 'find'):
        args = [name.replace('_', '-'), a['label']]
        flag(args, 'contains', bool(a.get('contains')))
        flag(args, 'index', a.get('index'))
        flag(args, 'wait', a.get('wait'))
        return args
    if name == 'swipe':
        return ['swipe', a['x1'], a['y1'], a['x2'], a['y2'], a.get('ms', 300)]
    if name == 'pinch':
        args = ['pinch', a['x'], a['y'], a['scale'], a.get('ms', 600)]
        flag(args, 'distance', a.get('distance'))
        flag(args, 'angle', a.get('angle'))
        return args
    if name == 'multitouch':
        fd, path = tempfile.mkstemp(prefix='frostline-mt-', suffix='.json')
        with os.fdopen(fd, 'w') as f: json.dump({'fingers': a['fingers'], 'frame_ms': a.get('frame_ms', 16)}, f)
        return ['multitouch', path]
    if name == 'type':
        args = ['type', a['text']]
        flag(args, 'via', a.get('via'))
        return args
    if name == 'hold':
        args = ['hold', a['x'], a['y']]
        flag(args, 'ms', a.get('ms'))
        if a.get('to_x') is not None and a.get('to_y') is not None:
            args += ['--to', a['to_x'], a['to_y']]
            flag(args, 'move-ms', a.get('move_ms'))
            flag(args, 'after-ms', a.get('after_ms'))
        return [str(x) for x in args]
    if name == 'key':
        args = ['key'] + ([a['name']] if a.get('name') else [])
        flag(args, 'count', a.get('count'))
        flag(args, 'hold', a.get('hold'))
        flag(args, 'down', bool(a.get('down')))
        flag(args, 'up', bool(a.get('up')))
        flag(args, 'timeline', a.get('timeline'))
        return args
    if name == 'back':
        args = ['back']
        flag(args, 'timeout', a.get('timeout'))
        return args
    if name == 'ui_tree':
        args = ['ui-tree']
        flag(args, 'all', bool(a.get('all')))
        flag(args, 'compact', a.get('compact', True) is not False)
        return args
    if name == 'wait_stable':
        args = ['wait-stable', a.get('ms', 1000)]
        flag(args, 'timeout', a.get('timeout'))
        return args
    if name == 'logs':
        args = ['logs']
        src = a.get('source', 'js')
        flag(args, {'js': 'js', 'native': 'native', 'app_stdout': 'app-stdout'}[src], True)
        for k in ('since', 'tail', 'grep', 'cursor', 'level'):
            flag(args, k, a.get(k))
        return args
    if name == 'doctor':
        return ['doctor'] + ([a['run']] if a.get('run') else [])
    if name == 'snapshot':
        return ['snapshot']
    if name == 'test':
        args = ['test', a['target']]
        for k, f in (('xctestrun', 'xctestrun'), ('test_target', 'target'), ('name', 'name'), ('max_iterations', 'max-iterations'),
                     ('test_hang', 'test-hang'), ('junit', 'junit')):
            flag(args, f, a.get(k))
        flag(args, 'clear-state', bool(a.get('clear_state')))
        flag(args, 'keychain', bool(a.get('keychain')))
        flag(args, 'keep-keychain', bool(a.get('keep_keychain')))
        return args
    if name == 'flow':
        if bool(a.get('yaml')) == bool(a.get('file')):
            raise ValueError('flow needs exactly one of yaml or file')
        path = a.get('file')
        if a.get('yaml'):
            d = STATE / 'mcp-flows'
            d.mkdir(parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix=time.strftime('flow-%Y%m%dT%H%M%S-', time.gmtime()), suffix='.yaml', dir=str(d))
            with os.fdopen(fd, 'w') as f:
                f.write(a['yaml'])
        args = ['flow', path]
        flag(args, 'dry-run', bool(a.get('dry_run')))
        return args
    raise ValueError('unknown tool ' + name)


def call_tool(name, a):
    known = {t[0] for t in TOOLS}
    if name not in known:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'unknown tool %s' % name})}], 'isError': True}
    dev = a.pop('device', None) or DEFAULT_DEVICE   # lab 4 L4-0097
    pre = ['--device', dev] if dev else []
    try:
        if name == 'screenshot':
            code, png, meta = cli(pre + ['screenshot', '-'], binary=True, timeout=60)
            if code == 0 and png.startswith(b'\x89PNG'):
                return {'content': [{'type': 'image', 'data': base64.b64encode(png).decode(), 'mimeType': 'image/png'},
                                    {'type': 'text', 'text': meta}]}
            return {'content': [{'type': 'text', 'text': meta or png.decode('utf-8', 'replace')[-2000:]}], 'isError': True}
        code, out, err = cli(pre + (['devices'] if name == 'devices' else argv_for(name, a)), timeout=4 * 3600 if name == 'test' else 1800)
    except (KeyError, ValueError, TypeError) as e:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'usage', 'message': repr(e)})}], 'isError': True}
    except subprocess.TimeoutExpired:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'timeout', 'message': 'CLI call timed out'})}],
                'isError': True}
    text = out or err[-2000:] or json.dumps({'ok': code == 0, 'exit': code})
    return {'content': [{'type': 'text', 'text': text}], 'isError': code != 0}


def reply(mid, result=None, error=None):
    msg = {'jsonrpc': '2.0', 'id': mid}
    if error is not None:
        msg['error'] = error
    else:
        msg['result'] = result
    sys.stdout.write(json.dumps(msg, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def handle(msg):
    method, mid, params = msg.get('method'), msg.get('id'), msg.get('params') or {}
    if method == 'initialize':
        want = params.get('protocolVersion')
        reply(mid, {'protocolVersion': want if want in PROTOCOLS else PROTOCOLS[0],
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': SERVER,
                    'instructions': 'One iOS simulator app session on this ARM64 Linux host (Frostline). Call up first (app = a .app path; or flow '
                                    'with launchApp), then screenshot / ui_tree / tap_label / tap / swipe / type / back; '
                                    'relaunch restarts the app quickly; down ends the session. One session at a time.'})
    elif method == 'ping':
        reply(mid, {})
    elif method == 'tools/list':
        reply(mid, {'tools': [{'name': n, 'description': d, 'inputSchema': s} for n, d, s in TOOLS]})
    elif method == 'tools/call':
        t0 = time.time()
        res = call_tool(params.get('name'), params.get('arguments') or {})
        log('call', params.get('name'), 'error' if res.get('isError') else 'ok', '%.1fs' % (time.time() - t0))
        reply(mid, res)
    elif mid is None:
        pass   # notifications (initialized, cancelled, ...)
    else:
        reply(mid, error={'code': -32601, 'message': 'method not found: %s' % method})


def main():
    log('ready', SERVER['version'], 'cli', CLI)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error={'code': -32700, 'message': 'parse error'})
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            try:
                handle(m)
            except Exception as e:   # never die on one bad request
                log('error', repr(e))
                if isinstance(m, dict) and m.get('id') is not None:
                    reply(m['id'], error={'code': -32603, 'message': repr(e)[:500]})


if __name__ == '__main__':
    main()
