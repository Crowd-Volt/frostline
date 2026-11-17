#!/usr/bin/env python3
"""frostline MCP server (canon4.6 H08): the frostline agent CLI as Model Context Protocol tools over stdio.

  ssh BOX frostline mcp          (Claude Code: claude mcp add frostline -- ssh BOX frostline mcp)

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
KIT_HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])


def server_version(home=KIT_HOME):
    """lab 4 L4-0201: the kit's release (frostline_config.kit_release, as `frostline version`), e.g. 'canon 4.36' -> '4.36';
    the recipe format version from core.json when no release is recorded; '0' when neither is readable."""
    rel = FC.kit_release(home)
    if rel:
        return rel.split()[-1]
    try:
        return str(json.loads((Path(home) / 'stack/core.json').read_text()).get('version') or '0')
    except (OSError, ValueError, AttributeError):
        return '0'


SERVER = {'name': 'frostline', 'version': server_version()}
PROTOCOLS = ('2025-06-18', '2025-03-26', '2024-11-05')
KEYS = ['return', 'enter', 'escape', 'backspace', 'tab', 'space']   # the common ones; `name` also takes any `frostline key` name or chord (L4-0155)


def cli_has(command):
    """whether this kit's CLI has a subcommand (lab 4 L4-0216: rotate arrives with lab 2 C170)"""
    try:
        return ("add_parser('%s'" % command).encode() in CLI.read_bytes()
    except OSError:
        return False


def num(desc):
    return {'type': 'number', 'description': desc}


def obj(props=None, required=()):
    return {'type': 'object', 'properties': props or {}, 'required': list(required), 'additionalProperties': False}


TOOLS = [
    ('up', 'Launch an iOS simulator app on this host and return at its first screen (about 30-80 s). app = an added app\'s name '
           '(see apps), "settings" for iOS Settings, or a .app path on this host. One launch at a time per device: refuses (busy) '
           'while another launch is starting.',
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
          'slots': {'type': 'integer', 'description': 'lab 4 L4-0100: with cpus auto, split the host into at least this many blocks'},
          # lab 4 L4-0201
          'time_scale': {'type': 'integer', 'description': 'run the device clocks at 1/N (2..1000) so a slow renderer completes every '
                         'frame (slow-motion capture: record with slowmo N)'},
          'secrets_file': {'type': 'string', 'description': 'absolute path ON THIS HOST of a 0600 JSON file {name: value}. Secret '
                           'values never go in tool arguments; name them with secret_env / secret_arg'},
          'secret_env': {'type': 'array', 'items': {'type': 'string'}, 'description': 'with secrets_file: VAR=NAME, the app\'s '
                         'environment variable VAR = the secret NAME'},
          'secret_arg': {'type': 'array', 'items': {'type': 'string'}, 'description': 'with secrets_file: secret NAMEs passed as '
                         'launch arguments, in order (prefer secret_env)'},
          'clear_state': {'type': 'boolean', 'description': 'erase this app\'s saved data on this device first (a fresh install)'},
          'auto_allow_alerts': {'type': 'boolean', 'description': 'answer permission alerts with Allow at once (CI)'},
          'status_bar_941': {'type': 'boolean', 'description': 'a tidy status bar: 9:41, full bars, full battery'},
          'location': {'type': 'string', 'description': 'the simulated location LAT,LON'},
          # lab 4 t92
          'language': {'type': 'string', 'description': 'the device language, e.g. fr-FR (default: the device\'s; a new device has en-US)'},
          'locale': {'type': 'string', 'description': 'the device region format, e.g. fr_FR (default: from language, else en_US)'}})),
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
    ('tap_label', 'Tap the visible element whose accessibility label or text matches (from the view tree); tab bar buttons '
                  'are matched by their titles.',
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
    *([('rotate', 'Turn the device (lab 2 C170): portrait, landscape-left, landscape-right, upside-down, face-up, face-down. The '
                  'app\'s interface follows when the app supports it; returns the interface orientation before and after.',
         obj({'orientation': {'type': 'string', 'enum': ['portrait', 'landscape-left', 'landscape-right', 'upside-down',
                                                         'face-up', 'face-down']},
              'wait': num('seconds to wait for the interface to turn (default 3)')}, ('orientation',)))]
      if cli_has('rotate') else []),   # lab 4 L4-0216: listed only when the kit's CLI has it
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
    ('devices', 'List every device on this host (lab 4 L4-0097): device name, session, state, app.', obj({})),
    # lab 4 L4-0201 (design study 11-13, MCP gaps): the CLI commands an agent needs, each one CLI call
    ('double_tap', 'Two taps at (x, y) in one input plan (zoom-to-fit, like/heart gestures).',
     obj({'x': num('x in points'), 'y': num('y in points'), 'hold_ms': {'type': 'integer', 'description': 'each press (default 40)'},
          'gap_ms': {'type': 'integer', 'description': 'between the taps (default 90)'}}, ('x', 'y'))),
    ('restart_app', 'React Native dev builds: reload the JS bundle in place (no native relaunch).',
     obj({'timeout': num('seconds (default 90)')})),
    ('record', 'Screen capture of every presented frame with its present time (evidence clips, animations). action run (default): '
               'record for seconds and return the summary; start: return at once, end it with action stop and the same dir. slowmo N '
               '(the session must be up with time_scale N) also writes strip.png and the per-frame motion export (see motion, strip). '
               'Returns the directory with frames/, frames.json and summary.json (video.mkv with video).',
     obj({'action': {'type': 'string', 'enum': ['run', 'start', 'stop']},
          'dir': {'type': 'string', 'description': 'output directory on this host (default: a new one under the state\'s mcp-records; '
                  'stop: the dir start returned)'},
          'seconds': num('run/start: at most this long (default 10, max 600)'),
          'region': {'type': 'string', 'description': 'x,y,w,h in points: count frames whose pixels changed there'},
          'video': {'type': 'boolean', 'description': 'also encode video.mkv (VFR H.264) when ffmpeg is present'},
          'raw': {'type': 'boolean', 'description': 'frames.raw instead of PNGs (fastest, largest)'},
          'slowmo': {'type': 'integer', 'description': 'the session\'s time_scale N; implies strip and motion'},
          'strip': {'type': 'boolean', 'description': 'also write strip.png, a contact sheet at fixed app-time steps'},
          'motion': {'type': 'boolean', 'description': 'also export every frame\'s layer values to DIR/motion'}})),
    ('add', 'Install a simulator build on this host once (an arm64 iOS simulator .app, or a .zip/.tar.gz holding one, by its path '
            'on this host); returns its name for up. Re-adding an unchanged build is a no-op.',
     obj({'source': {'type': 'string', 'description': 'path on this host'},
          'name': {'type': 'string', 'description': 'the name to launch it by (default: the .app name)'},
          'no_warm': {'type': 'boolean', 'description': 'skip the warm-up launch'},
          'metro_url': {'type': 'string', 'description': 'React Native dev client: its Metro at HOST:PORT (kept with the app)'},
          'force': {'type': 'boolean', 'description': 'copy it again even when unchanged'}}, ('source',))),
    ('push_file', 'Put a file or folder (a path on this host) into an app\'s home on this device: its Documents (default), '
                  'On My iPhone (to files) or its home directory (to home).',
     obj({'app': {'type': 'string', 'description': 'added name, bundle id or .app path'},
          'source': {'type': 'string', 'description': 'file or folder path on this host'},
          'dest': {'type': 'string', 'description': 'name or relative path inside the place (end with / for a folder)'},
          'to': {'type': 'string', 'enum': ['documents', 'files', 'home']}}, ('app', 'source'))),
    ('wait_for', 'Wait until an element with this label/text is on screen (or, with gone, until none is); returns its node. '
                 'timeout is app seconds (it follows time_scale).',
     obj({'label': {'type': 'string'}, 'gone': {'type': 'boolean'}, 'contains': {'type': 'boolean'},
          'timeout': num('app seconds (default 10)')}, ('label',))),
    ('report', 'Write one scrubbed, audited .tar.gz bug bundle for the last session (never uploads); returns its path on this '
               'host. Attach it when giving up on a failure.',
     obj({'run': {'type': 'string', 'description': 'a run directory or session id (default: the last session)'},
          'out': {'type': 'string', 'description': 'directory for the bundle (default: the state\'s mcp-reports)'},
          'max_mb': num('bundle size cap in MB (default 25)'), 'shots': {'type': 'integer', 'description': 'screenshots to include (default 6)'}})),
    ('motion', 'Per-element motion from the app\'s per-frame layer export: start, then drive the UI, stop DIR writes the export; '
               'list (what moved), timeline (per-frame values of one element), analyze (curve fit: duration, easing or spring; '
               'plot writes a PNG), stutter (missed frames). status shows a running export.',
     obj({'action': {'type': 'string', 'enum': ['start', 'stop', 'status', 'list', 'timeline', 'analyze', 'stutter']},
          'dir': {'type': 'string', 'description': 'the export directory (stop writes it; the others read it; default: the last stop)'},
          'element': {'type': 'string', 'description': 'a label (accessibility label, text or identifier) or a layer id from list'},
          'channel': {'type': 'string', 'description': 'analyze: comma separated of cx,cy,w,h,opacity,eff_opacity,sx,sy,rot'},
          'plot': {'type': 'string', 'description': 'analyze: write the largest move as a PNG at this path (returned as an image)'},
          'every': {'type': 'integer', 'description': 'timeline: every Kth sample'},
          'fields': {'type': 'string', 'description': 'timeline: comma separated fields'},
          'top': {'type': 'integer', 'description': 'list: how many elements (default 15)'},
          'target_fps': num('stutter: the frame rate the app should hold (default: its median tick)'),
          'layers': {'type': 'integer', 'description': 'start: at most this many layers per frame (default 2000)'},
          'frames': {'type': 'integer', 'description': 'start: stop after this many frames (default 36000)'},
          'mb': {'type': 'integer', 'description': 'start: ring size in MB (default 64)'}}, ('action',))),
    ('strip', 'Contact sheet of a recording (record dir) at fixed app-time steps; returns the PNG as an image.',
     obj({'recording': {'type': 'string', 'description': 'a record directory on this host'},
          'out': {'type': 'string', 'description': 'directory for strip.png (default: the recording)'},
          'every': num('one tile every MS of app time'), 'count': {'type': 'integer', 'description': 'tiles (default 12)'},
          'from_ms': num('window start, ms from the first frame'), 'to_ms': num('window end, ms from the first frame'),
          'cols': {'type': 'integer'}, 'crop': {'type': 'string', 'description': 'x,y,w,h in points'},
          'element': {'type': 'string', 'description': 'crop to this element over the window (needs a motion export)'},
          'motion': {'type': 'string', 'description': 'the motion export (default: RECORDING/motion)'}}, ('recording',))),
    ('view_url', 'Where a human can watch this host\'s devices live (frostline view): the local URL and whether it is bound to '
                 'loopback only. Never returns the token.', obj({})),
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
# lab 4 t95: on a shared box the frostline command (the client, running as the member) makes the member's own MCP output folder
# /var/tmp/frostline-stage-UID/mcp (theirs, shared with the service user by ACL) and names it here
MEMBER_OUT = sys.argv[sys.argv.index('--member-out') + 1] if '--member-out' in sys.argv[1:-1] else None


def log(*a):
    print('frostline-mcp', *a, file=sys.stderr, flush=True)


STDIN = []   # lab 4 L4-0233: bytes for the next CLI call's stdin (a member's secrets file, read through their stage)


def cli(args, binary=False, timeout=1800):
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', FROSTLINE_OUTPUT='json')   # devx: the CLI's JSON contract, explicitly
    env.pop('FROSTLINE_GATED', None)   # lab 4 L4-0224: each tool call is checked for the account the server runs for (sudo's)
    data = STDIN.pop() if STDIN else None
    p = subprocess.run([sys.executable, '-B', str(CLI)] + [str(x) for x in args], capture_output=True, timeout=timeout,
                       env=env, **({'input': data} if data is not None else {'stdin': subprocess.DEVNULL}))
    if binary:
        meta = p.stderr.decode('utf-8', 'replace').strip().splitlines()
        return p.returncode, p.stdout, (meta[-1] if meta else '')
    return p.returncode, p.stdout.decode('utf-8', 'replace').strip(), p.stderr.decode('utf-8', 'replace').strip()


def flag(args, name, value):
    if value is None or value is False:
        return
    # lab 4 L4-0252 (4.36 review, #414): one `--name=value` token, so a value that starts with "-" stays this option's value
    args.append('--' + name if value is True else '--%s=%s' % (name, value))


def pos(value, what):
    """L4-0252: a name or path given as a positional CLI argument. One that starts with "-" would be read as an option (an MCP
    `up` with app "--clear-state" cleared the app's data), so it is refused; the CLI has no app, file or folder named like that."""
    v = str(value)
    if v.startswith('-'):
        raise ValueError('%s must not start with "-" (it would be read as a command option): %r' % (what, v[:60]))
    return v


def tail(args, text):
    """L4-0252: free text (typed text, a label) goes last, after `--`: the CLI reads it as text even when it starts with a dash"""
    return args + ['--', str(text)]


DEVICE_ARG = __import__('re').compile(r'auto|[0-9A-Za-z][0-9A-Za-z-]{0,31}')


def member():
    """lab 4 L4-0233: the member this server runs for on a shared box (None: an admin, the service user, a single-user box)"""
    import frostline_users as USERS
    who = USERS.caller()
    return who if who is not None and USERS.multi_user() and not USERS.is_admin(who) else None


def secrets_path(p):
    """lab 4 L4-0201: up's secrets come from a file on this host, never from a tool argument (tool arguments are logged by
    MCP clients). The path must be absolute, a regular file, and readable by its owner only (the CLI's 0600 fixture rule).
    lab 4 L4-0233 (#438 second review N7): for a member it must be their own file in their stage, private to them; it is read
    through a stage fd and handed to the CLI on stdin (--secrets -), as their shell's `frostline up --secrets FILE` does."""
    p = str(p)
    if p == '-' or not os.path.isabs(p):
        raise ValueError('secrets_file must be an absolute path on this host (not "-", not a value)')
    who = member()
    if who is not None:
        import frostline_users as USERS
        try:
            STDIN[:] = [USERS.read_stage_file(who, p, private=True)]
        except OSError as e:
            raise ValueError('secrets_file: %s (on a shared box: a file of yours under /var/tmp/frostline-stage-UID/, mode 600; '
                             'or run frostline up --secrets FILE from your shell)' % (e.strerror or e))
        return '-'
    try:
        st = os.stat(p)
    except OSError:
        raise ValueError('secrets_file: no such file on this host')
    import stat as _st
    if not _st.S_ISREG(st.st_mode):
        raise ValueError('secrets_file is not a regular file')
    if st.st_mode & 0o077:
        raise ValueError('secrets_file must be mode 0600 (chmod 600 it); it is %o' % (st.st_mode & 0o777))
    return p


def area():
    """STATE, or a member's own area of it (lab 4 L4-0233: the CLI writes a member's outputs only there or in their stage)"""
    who = member()
    if who is None:
        return STATE
    import frostline_users as USERS
    return USERS.member_area(STATE, who)


def member_out():
    """lab 4 t95: the member's own MCP output folder (MEMBER_OUT), once verified inside the caller's stage by fd; None for an
    admin, the service user, a single-user box, or an older client that names none (then the member area, as before)"""
    who = member()
    if who is None or not MEMBER_OUT:
        return None
    import frostline_users as USERS
    try:
        os.close(USERS.stage_open(who, MEMBER_OUT, os.O_PATH | os.O_DIRECTORY))
        return MEMBER_OUT
    except OSError as e:
        log('member output folder refused:', MEMBER_OUT, e)
        return None


def record_dir(d):
    """lab 4 t95: where `record` writes. A member's recordings go to their own stage folder (default and bare names: MEMBER_OUT/
    records/NAME), where they can read, copy and scp them; before, the default was the member area under the service user's
    700 state (unreadable to them) and a background recording there was refused. A path outside the member's stage is refused
    here with the way that works: the MCP server runs as the service user, which cannot write a member's home."""
    mo, who = member_out(), member()
    stamp = time.strftime('rec-%Y%m%dT%H%M%S', time.gmtime()) + '-%d' % os.getpid()
    if d is None:
        return os.path.join(mo, 'records', stamp) if mo else new_dir('mcp-records', 'rec')
    d = pos(d, 'dir')   # L4-0252: never an option, also before it becomes a name under the folder
    if not os.path.isabs(d):
        if '..' in Path(d).parts or not str(d).strip('/'):
            raise ValueError('record dir: a name (or a path inside your stage), without ..')
        return os.path.join(mo, 'records', d) if mo else str(area() / 'mcp-records' / d)
    if who is not None:
        import frostline_users as USERS
        roots = [str(r) + '/' for r in USERS.stage_roots(who)]
        if not any(os.path.normpath(d).startswith(r) for r in roots):
            raise ValueError('on this shared box the MCP server writes as the service user, so a recording goes into your '
                                  'own stage, not %s: omit dir (it goes under %s) or give a name; the files there are yours to '
                                  'read, copy or scp. From a shell, `frostline record %s --seconds N` writes there directly.'
                                  % (d, os.path.join(mo or roots[0] + 'mcp', 'records'), d))
    return d


def new_dir(sub, prefix):
    """lab 4 L4-0201: a fresh output path under STATE/<sub> (record and report default here, not the server's cwd)."""
    d = area() / sub
    d.mkdir(parents=True, exist_ok=True)
    return str(d / time.strftime(prefix + '-%Y%m%dT%H%M%S', time.gmtime()) ) + '-%d' % os.getpid()


def report_dir():
    d = area() / 'mcp-reports'
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def view_url():
    """lab 4 L4-0201: frostline view writes STATE/view/status.json (listen address, pid, loopback); never the token."""
    try:
        import frostline_users as USERS   # lab 4 L4-0224: a member's own viewer (STATE/view/users/<caller>/)
        who = USERS.caller()
        vd = STATE / 'view' / 'users' / who if who is not None and USERS.multi_user() else STATE / 'view'
        st = json.loads((vd / 'status.json').read_text())
    except (OSError, ValueError):
        return {'ok': False, 'error': 'not-running', 'message': 'frostline view is not running on this host',
                'next': 'frostline view   (loopback; watch over ssh -L 7447:127.0.0.1:7447)'}
    alive = False
    try:
        os.kill(int(st.get('pid')), 0)
        alive = True
    except (OSError, TypeError, ValueError):
        pass
    if not alive:
        return {'ok': False, 'error': 'not-running', 'message': 'frostline view stopped (stale status)'}
    return {'ok': True, 'url': st.get('url'), 'loopback': st.get('loopback'), 'token': 'in %s (mode 600; not shown)' % st.get('token_file')}


def numeric(value):
    """L4-0255: tool JSON is untrusted; numeric argv can never contain options."""
    import math
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError('expected a finite number')
    try:
        n = float(value)
    except (ValueError, OverflowError):
        raise ValueError('expected a finite number') from None
    if not math.isfinite(n):
        raise ValueError('expected a finite number')
    return int(n) if n.is_integer() else n


def argv_for(name, a):
    a = dict(a)
    schema = next((schema for tool, _, schema in TOOLS if tool == name), {})
    for key, spec in schema.get('properties', {}).items():
        if key in a and spec.get('type') in ('number', 'integer'):
            a[key] = numeric(a[key])
    if name == 'hold':
        for key in ('ms', 'move_ms', 'after_ms'):
            if key in a:
                a[key] = numeric(a[key])
    if name == 'multitouch':
        a['fingers'] = [[[numeric(v) for v in sample] for sample in finger] for finger in a['fingers']]

    if name == 'up':
        args = ['up']
        app = a.get('app')
        if app and not os.path.isdir(app):   # devx: an added app's name (frostline apps) or "settings"
            args.append(pos(app, 'app'))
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
        # lab 4 L4-0201: time scale, secrets by file path only, and the CI switches
        if a.get('time_scale') not in (None, 1):
            flag(args, 'time-scale', int(a['time_scale']))
        if a.get('secret_env') or a.get('secret_arg'):
            if not a.get('secrets_file'):
                raise ValueError('secret_env/secret_arg need secrets_file (a 0600 JSON file on this host)')
        if a.get('secrets_file'):
            flag(args, 'secrets', secrets_path(a['secrets_file']))
            for e in a.get('secret_env') or []:
                if not isinstance(e, str) or '=' not in e:
                    raise ValueError('secret_env entries are VAR=NAME (a secret name, never its value)')
                args.append('--secret-env=' + e)
            for n in a.get('secret_arg') or []:
                args.append('--secret-arg=%s' % n)
        flag(args, 'auto-allow-alerts', bool(a.get('auto_allow_alerts')))
        flag(args, 'status-bar-941', bool(a.get('status_bar_941')))
        flag(args, 'location', a.get('location'))
        flag(args, 'language', a.get('language'))   # lab 4 t92
        flag(args, 'locale', a.get('locale'))
        return args
    if name == 'double_tap':
        args = ['double-tap', a['x'], a['y']]
        flag(args, 'hold', a.get('hold_ms'))
        flag(args, 'gap', a.get('gap_ms'))
        return args
    if name == 'restart_app':
        args = ['restart-app']
        flag(args, 'timeout', a.get('timeout'))
        return args
    if name == 'record':
        act = a.get('action') or 'run'
        if act not in ('run', 'start', 'stop'):
            raise ValueError('record action is run, start or stop')
        d = a.get('dir')
        if act == 'stop':
            if not d:
                raise ValueError('record stop needs the dir that start returned')
            return ['record', pos(record_dir(d), 'dir'), '--stop']
        d = record_dir(d)
        args = ['record', pos(d, 'dir')]
        flag(args, 'seconds', a.get('seconds'))
        flag(args, 'background', act == 'start')
        flag(args, 'region', a.get('region'))
        flag(args, 'slowmo', a.get('slowmo'))
        for k in ('video', 'raw', 'strip', 'motion'):
            flag(args, k, bool(a.get(k)))
        return args
    if name == 'add':
        args = ['add', pos(a['source'], 'source')]
        flag(args, 'name', a.get('name'))
        flag(args, 'no-warm', bool(a.get('no_warm')))
        flag(args, 'metro-url', a.get('metro_url'))
        flag(args, 'force', bool(a.get('force')))
        return args
    if name == 'push_file':
        if a['source'] == '-':
            raise ValueError('push_file source is a path on this host (stdin is not available over MCP)')
        args = ['push-file', pos(a['app'], 'app'), pos(a['source'], 'source')] + ([pos(a['dest'], 'dest')] if a.get('dest') else [])
        flag(args, 'to', a.get('to'))
        return args
    if name == 'wait_for':
        args = ['wait-for']
        flag(args, 'gone', bool(a.get('gone')))
        flag(args, 'contains', bool(a.get('contains')))
        flag(args, 'timeout', a.get('timeout'))
        return tail(args, a['label'])
    if name == 'report':
        args = ['report']
        flag(args, 'run', a.get('run'))
        flag(args, 'out', a.get('out') or report_dir())   # --out is a directory the bundle goes into
        flag(args, 'max-mb', a.get('max_mb'))
        flag(args, 'shots', a.get('shots'))
        return args
    if name == 'motion':
        args = ['motion', pos(a['action'], 'action')] + ([pos(a['dir'], 'dir')] if a.get('dir') else [])
        for k, f in (('element', 'element'), ('channel', 'channel'), ('plot', 'plot'), ('every', 'every'), ('fields', 'fields'),
                     ('top', 'top'), ('target_fps', 'target-fps'), ('layers', 'layers'), ('frames', 'frames'), ('mb', 'mb')):
            flag(args, f, a.get(k))
        return args
    if name == 'strip':
        args = ['strip', pos(a['recording'], 'recording')]
        for k, f in (('out', 'out'), ('every', 'every'), ('count', 'count'), ('from_ms', 'from'), ('to_ms', 'to'), ('cols', 'cols'),
                     ('crop', 'crop'), ('element', 'element'), ('motion', 'motion')):
            flag(args, f, a.get(k))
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
        args = ['tap', '--text=%s' % a['text']]
        flag(args, 'contains', bool(a.get('contains')))
        flag(args, 'nth', a.get('nth'))
        flag(args, 'wait', a.get('wait'))
        flag(args, 'ocr-only', bool(a.get('ocr_only')))
        return args
    if name == 'ocr':
        args = ['ocr']
        if a.get('text'):
            args.append('--text=%s' % a['text'])
        flag(args, 'contains', bool(a.get('contains')))
        return args
    if name in ('tap_label', 'find'):
        args = [name.replace('_', '-')]
        flag(args, 'contains', bool(a.get('contains')))
        flag(args, 'index', a.get('index'))
        flag(args, 'wait', a.get('wait'))
        return tail(args, a['label'])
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
        args = ['type']
        flag(args, 'via', a.get('via'))
        return tail(args, a['text'])
    if name == 'hold':
        args = ['hold', a['x'], a['y']]
        flag(args, 'ms', a.get('ms'))
        if a.get('to_x') is not None and a.get('to_y') is not None:
            args += ['--to', a['to_x'], a['to_y']]
            flag(args, 'move-ms', a.get('move_ms'))
            flag(args, 'after-ms', a.get('after_ms'))
        return [str(x) for x in args]
    if name == 'key':
        args = ['key'] + ([pos(a['name'], 'key name')] if a.get('name') else [])
        flag(args, 'count', a.get('count'))
        flag(args, 'hold', a.get('hold'))
        flag(args, 'down', bool(a.get('down')))
        flag(args, 'up', bool(a.get('up')))
        flag(args, 'timeline', a.get('timeline'))
        return args
    if name == 'rotate':   # lab 4 L4-0216
        if a['orientation'] not in ('portrait', 'landscape-left', 'landscape-right', 'upside-down', 'face-up', 'face-down'):
            raise ValueError('orientation is one of portrait, landscape-left, landscape-right, upside-down, face-up, face-down')
        args = ['rotate', a['orientation']]   # L4-0252: only the schema's values reach the CLI
        flag(args, 'wait', a.get('wait'))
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
        return ['doctor'] + ([pos(a['run'], 'run')] if a.get('run') else [])
    if name == 'snapshot':
        return ['snapshot']
    if name == 'test':
        args = ['test', pos(a['target'], 'target')]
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
            d = area() / 'mcp-flows'
            d.mkdir(parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix=time.strftime('flow-%Y%m%dT%H%M%S-', time.gmtime()), suffix='.yaml', dir=str(d))
            with os.fdopen(fd, 'w') as f:
                f.write(a['yaml'])
        args = ['flow', pos(path, 'file')]
        flag(args, 'dry-run', bool(a.get('dry_run')))
        return args
    raise ValueError('unknown tool ' + name)


def call_tool(name, a):
    known = {t[0] for t in TOOLS}
    if name not in known:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'unknown tool %s' % name})}], 'isError': True}
    a = dict(a)
    STDIN[:] = []
    dev = a.pop('device', None) or DEFAULT_DEVICE   # lab 4 L4-0097
    if dev and not (isinstance(dev, str) and DEVICE_ARG.fullmatch(dev)):   # L4-0252: a device is a name, never an option
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'usage', 'message': 'device must match '
                                                                 '[0-9A-Za-z][0-9A-Za-z-]* or be "auto"'})}], 'isError': True}
    pre = ['--device', dev] if dev else []
    try:
        if name == 'screenshot':
            code, png, meta = cli(pre + ['screenshot', '-'], binary=True, timeout=60)
            if code == 0 and png.startswith(b'\x89PNG'):
                return {'content': [{'type': 'image', 'data': base64.b64encode(png).decode(), 'mimeType': 'image/png'},
                                    {'type': 'text', 'text': meta}]}
            return {'content': [{'type': 'text', 'text': meta or png.decode('utf-8', 'replace')[-2000:]}], 'isError': True}
        if name == 'view_url':
            r = view_url()
            return {'content': [{'type': 'text', 'text': json.dumps(r)}], 'isError': not r.get('ok')}
        code, out, err = cli(pre + (['devices'] if name == 'devices' else argv_for(name, a)), timeout=4 * 3600 if name == 'test' else 1800)
    except (KeyError, ValueError, TypeError) as e:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'usage', 'message': repr(e)})}], 'isError': True}
    except subprocess.TimeoutExpired:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'timeout', 'message': 'CLI call timed out'})}],
                'isError': True}
    text = out or err[-2000:] or json.dumps({'ok': code == 0, 'exit': code})
    res = {'content': [{'type': 'text', 'text': text}], 'isError': code != 0}
    if code == 0 and name in ('strip', 'motion'):   # lab 4 L4-0201: the contact sheet / curve plot as an image block
        png = image_path(name, a, out)
        if png:
            res['content'].insert(0, {'type': 'image', 'data': base64.b64encode(png).decode(), 'mimeType': 'image/png'})
    return res


def image_path(name, a, out, cap=4 << 20):
    import frostline_users as USERS
    try:
        r = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        r = {}
    cand = [r.get('out')] if name == 'strip' else [r.get('plot'), a.get('plot')]
    for c in cand:
        if isinstance(c, str) and c.endswith('.png'):
            who = member()
            if who:
                try:
                    return USERS.read_stage_file(who, c, limit=cap)
                except (OSError, ValueError):
                    continue
            if os.path.isfile(c) and os.path.getsize(c) <= cap:
                with open(c, 'rb') as f:
                    return f.read()
    return None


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
                    'instructions': 'iOS simulator app sessions on this ARM64 Linux host (Frostline). add installs a build; up launches one '
                                    '(or flow with launchApp); then screenshot / ui_tree / tap_label / tap / swipe / type / back / '
                                    'wait_for; record and motion capture evidence; relaunch restarts the app quickly; report '
                                    'bundles a failure; down ends the session. view_url says where a human can watch.'})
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
