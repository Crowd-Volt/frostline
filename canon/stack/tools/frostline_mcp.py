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
import difflib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

CLI = Path(__file__).resolve().with_name('frostline.py')
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as FC   # noqa: E402  canon4.11 H13: one resolver
import frostline_users as USERS   # noqa: E402
import frostline_mcpimg as PIC   # noqa: E402  round 27: one cap and one fallback for every inline picture
STATE = FC.resolve().agent
STATE_ROOT = FC.resolve().state   # lab 5 r9: run directories (RUN/expect) live under the state root, not the agent folder
KIT_HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])


READ_TOOLS = frozenset(('look', 'status', 'logs', 'find', 'ui_tree', 'screenshot', 'ocr', 'doctor', 'stats', 'ps',
                        'apps', 'devices', 'run_show', 'run_list', 'gc_plan', 'help', 'first_hour', 'skill', 'view_url'))
READ_VERBS = {tool.replace('_', '-') for tool in READ_TOOLS} | {'history'}
QUEUE_LIMIT = 256


def tool_args(request):
    params = request.get('params')
    if not isinstance(params, dict):
        return None, {}
    tool, args = params.get('name'), params.get('arguments')
    return tool if isinstance(tool, str) else None, args if isinstance(args, dict) else {}


def independent(tool, args):
    if args.get('independent') is True or args.get('force') is True or tool in READ_TOOLS or tool == 'control':
        return True
    argv = args.get('argv')
    if tool != 'cli' or not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
        return False
    return argv[0] in (READ_VERBS | {'control'}) or argv[:2] in (['run', 'show'], ['run', 'list'])


# Direction rule 4 (cheap reads never queue behind long work) without losing the serial server's guarantee: an agent that sends [tap, look] in one batch
# must get the screen AFTER the tap. So (1) only an allowlist of verbs that are cheap, read-only and safe beside an action runs on the read worker, with
# the arguments given; everything else, doctor (bisect launches devices) and stats and find with wait and native look/screenshot (one request file
# shared with a native take) included, stays on the action lane; (2) a read that FOLLOWS an input or launch action in the order the client sent them
# waits for it. It overtakes only calls that wait, record or fetch (OVERTAKABLE) and calls that only read.
CONCURRENT_READ_TOOLS = frozenset(('status', 'look', 'logs', 'help', 'skill', 'first_hour', 'view_url', 'ps', 'devices', 'apps', 'run_show',
                                   'run_list', 'gc_plan', 'ui_tree'))
CONCURRENT_READ_VERBS = frozenset(('status', 'look', 'logs', 'help', 'skill', 'ps', 'devices', 'apps', 'ui-tree', 'version'))
OVERTAKABLE = frozenset(('wait', 'wait_for', 'wait_stable', 'record', 'take', 'add', 'report'))   # a read behind one of these need not wait for it


def is_read(tool, args):
    """a call that is cheap, read-only and safe beside a running action with THESE arguments: answered on the read worker"""
    if tool == 'record':
        return args.get('action') == 'status'
    if tool in CONCURRENT_READ_TOOLS:
        if args.get('native') or args.get('wait') or args.get('bisect') or args.get('details'):
            return False
        return True
    argv = args.get('argv')
    if tool == 'cli' and isinstance(argv, list) and len(argv) == 3 and argv[0] == 'record' and argv[1] == '--status':
        return isinstance(argv[2], str) and not argv[2].startswith('-')
    if tool == 'cli' and isinstance(argv, list) and argv and isinstance(argv[0], str) and argv[0] in CONCURRENT_READ_VERBS:
        return not any(isinstance(x, str) and (x == '--native' or x.startswith('--native=') or x in ('--wait', '--bisect') or x.startswith('--wait=')) for x in argv)
    return False


def orders_later_reads(tool, args):
    """a call a later read must wait for: it can change what the read shows (an input, a launch, a relaunch, a down, a flow, a test...)"""
    if is_read(tool, args) or tool in OVERTAKABLE or tool in READ_TOOLS:
        return False
    argv = args.get('argv')
    if tool == 'cli' and isinstance(argv, list) and argv and isinstance(argv[0], str) and (argv[0] in READ_VERBS or argv[0] in ('wait', 'wait-for', 'wait-stable', 'record', 'add', 'report')):
        return False
    return True


def action_failure(record):
    if not isinstance(record, dict):
        return None
    if record.get('ok') is False:
        error = record.get('error')
        return error if isinstance(error, str) and error.isascii() and error.replace('-', '').isalnum() and len(error) <= 48 else 'failed'
    effect = record.get('effect')
    if isinstance(effect, dict):
        if effect.get('covered') is True:
            return 'covered'
        if effect.get('target_hittable') is False:
            return 'not-hittable'
        if effect.get('screen_changed') is False and effect.get('tree_changed') is not True:
            return 'no-effect'
    return None


def tool_failure(result):
    for block in result.get('content', ()):
        if block.get('type') == 'text':
            try:
                reason = action_failure(json.loads(block['text']))
            except (KeyError, ValueError, TypeError):
                continue
            if reason:
                return reason
    return 'failed' if result.get('isError') else None


def usage_message(tool, exc):
    """the text of a refused call: the sentence the check wrote; a TypeError (a bug or a wrong argument kind) says which tool and how to see its arguments"""
    text = ' '.join(str(exc).split())
    if isinstance(exc, TypeError):
        return '%s was given an argument of the wrong kind (%s); tools/list shows each tool\'s argument types' % (tool, text[:200])
    return text[:600] or '%s was refused' % tool


def error_result(error, device=None, **fields):
    import frostline_errors as ERR
    arguments = {'device': device} if device and device != 'auto' else {}
    fields.setdefault('next', {'tool': 'look', 'arguments': arguments})
    fields.setdefault('message', 'the call %s' % {'busy': 'was refused: the queue is full', 'skipped': 'did not run: an earlier call in its batch failed',
                                                  'internal': 'could not be completed', 'timeout': 'timed out'}.get(error, 'failed (%s)' % error))
    return {'isError': True, 'content': [{'type': 'text', 'text': json.dumps(
        ERR.check_result({'ok': False, 'error': error, **fields}), separators=(',', ':'))}]}


class Calls:
    def __init__(self, execute, reply, default_device=None):
        self.execute, self.reply = execute, reply
        self.default_device = default_device
        self.pending = deque()
        self.cv = threading.Condition()
        self.closed = False
        self.seq = 0
        self.ordering = {}   # seq -> tool, for every admitted call a later read must wait for, until it has been answered
        self.reads = deque()   # the allowlisted reads: one worker of their own, so they never wait behind a long action
        self.worker = threading.Thread(target=self.run, name='frostline-mcp-calls')
        self.read_worker = threading.Thread(target=self.run_reads, name='frostline-mcp-reads')
        self.worker.start()
        self.read_worker.start()

    def admit(self, requests):
        rejected = []
        malformed = [r for r in requests if isinstance(r.get('params'), dict) and r['params'].get('arguments') is not None
                     and not isinstance(r['params'].get('arguments'), dict)]
        for request in malformed:   # the spec's own error (2026-07-28 schema): it was read as no arguments at all
            self.reply(request['id'], error={'code': -32602, 'message': "Invalid params for tools/call: 'arguments' must be an object"})
        requests = [r for r in requests if r not in malformed]
        with self.cv:
            for request in requests:
                tool, args = tool_args(request)
                device = args.get('device') or self.default_device
                device = device if isinstance(device, str) else None
                if len(self.pending) + len(self.reads) >= QUEUE_LIMIT:
                    rejected.append(request)
                    continue
                self.seq += 1
                if is_read(tool, args):
                    self.reads.append((request, tool, device, self.seq))
                    continue
                if orders_later_reads(tool, args):
                    self.ordering[self.seq] = tool
                self.pending.append((request, tool, device, independent(tool, args), self.seq))
            self.cv.notify_all()
        for request in rejected:
            self.reply(request['id'], error_result('busy', message='the MCP queue is full'))

    def done(self, seq):
        with self.cv:
            self.ordering.pop(seq, None)
            self.cv.notify_all()

    def run(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.pending or self.closed)
                if not self.pending:
                    return
                request, tool, device, exempt, seq = self.pending.popleft()
            try:
                _, args = tool_args(request)
                result = self.execute(tool, args)
                reason = None if exempt else tool_failure(result)
            except Exception:
                result = error_result('internal', device=device, message='the MCP call could not be completed')
                reason = None if exempt else 'internal'
            skipped = []
            if reason:
                with self.cv:
                    remaining = deque()
                    while self.pending:
                        queued = self.pending.popleft()
                        if queued[2] == device and not queued[3]:
                            skipped.append(queued)
                        else:
                            remaining.append(queued)
                    self.pending = remaining
            self.reply(request['id'], result)
            self.done(seq)
            for queued in skipped:
                self.reply(queued[0]['id'], error_result('skipped', device=device, after={'id': request['id'], 'tool': tool, 'reason': reason}))
                self.done(queued[4])

    def run_reads(self):
        while True:
            with self.cv:
                # the head read runs when no earlier-admitted input or launch action is still unanswered (its answer is the screen AFTER it)
                self.cv.wait_for(lambda: (self.reads and not any(q < self.reads[0][3] for q in self.ordering)) or (self.closed and not self.reads))
                if not self.reads:
                    return
                request, tool, device, _seq = self.reads.popleft()
            try:
                _, args = tool_args(request)
                result = self.execute(tool, args)
            except Exception:
                result = error_result('internal', device=device, message='the MCP call could not be completed')
            self.reply(request['id'], result)

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.worker.join()
        self.read_worker.join()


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
        if ("add_parser('%s'" % command).encode() in CLI.read_bytes():
            return True
        display = CLI.with_name('frostline_posture.py')
        return bool(re.search(rf'add_parser\(\s*"{re.escape(command)}"', display.read_text()))
    except OSError:
        return False


def num(desc):
    return {'type': 'number', 'description': desc}


def tdur(what):
    """lab 5 r5: a duration. Durations are APP time (what the app's clock measures); on a time_scale N device they last N
    times longer on the host. A string may say which: "4s", "800ms", "app:4s", "wall:64s" (host time)."""
    return {'type': ['number', 'string'], 'description': what + '; app time, or a string such as "4s", "app:4s", "wall:64s" (host time on a time_scale device)'}


def obj(props=None, required=()):
    return {'type': 'object', 'properties': props or {}, 'required': list(required), 'additionalProperties': False}


THEN_LOOK_TOOLS = ('tap_label', 'tap', 'type', 'swipe', 'key', 'back', 'wait_for')
DO_STEP = obj({
    'tool': {'type': 'string', 'enum': list(THEN_LOOK_TOOLS)},
    'arguments': {'type': 'object', 'description': 'arguments for this tool'},
    'expect': obj({'visible': {'type': 'array', 'items': {'type': 'string'}},
                   'gone': {'type': 'array', 'items': {'type': 'string'}},
                   'contains': {'type': 'boolean'}, 'timeout': tdur('wait for the labels')}),
}, ('tool',))
CORE_TOOLS = ('up', 'down', 'status', 'add', 'look', 'tap_label', 'tap', 'type', 'swipe', 'key', 'back',
              'wait_for', 'wait_stable', 'logs', 'do', 'run', 'help', 'cli')
DEPENDENT_HINT = ' Use do for dependent steps.'
CORE_FIELDS = {
    'up': 'app name minutes metro app_args clear_state from timeout device verbose',
    'wait_stable': 'ms timeout or_after region ignore whole allow_moving device verbose',
    'logs': 'source tail grep cursor page service run device verbose',
    'swipe': 'x1 y1 x2 y2 ms then only device verbose',
    'add': 'source name no_warm metro_url device verbose',
    # prefix pass: the options an agent used in run 1; the rest stay accepted (help VERB lists them) and are not listed here
    'key': 'name count then only', 'tap': 'x y ref locate hold_ms then only', 'type': 'text via into locate then only', 'back': 'then timeout only',
    'wait_for': 'label gone contains timeout new then', 'tap_label': 'label contains index wait strict then only',
}
CORE_DESCRIPTIONS = {
    'up': 'Launch an app and wait for its first screen. app_args adds launch arguments in order; use cli for the rest.',
    'key': 'Send a key or key combination to the foreground app.',
    'tap_label': 'Tap a visible element by label or text, with an optional expect check.',
    'back': 'Navigate back and report whether the screen changed.',
    'swipe': 'Swipe between two points on the screen.',
    'wait_stable': 'Wait for stillness, or return the still region and moving labels. Use whole to include all pixels, including the status bar.',
    'logs': 'Read logs. Continue with page, or use cursor for new lines.',
    'help': 'List verb options and MCP result schemas.',
    'look': 'Read screen changes, only for refs or image for a PNG.',
    'tap': 'Tap x/y, a ref, or a locator query.',
    'type': 'Type text. Use into or locate to target a field.',
    'do': 'Run checked actions in order. Set only for final rows.',

    'cli': 'Run a Frostline verb from argv.',
    'run': 'Run sandboxed Python with device object d. Returns stdout and an action trace.',
}
TOOLS_MODE = 'all' if '--tools' in sys.argv[1:-1] and sys.argv[sys.argv.index('--tools') + 1] == 'all' else 'core'
DO_STEPS = {'type': 'array', 'maxItems': 20, 'minItems': 1,
            'items': {'type': ['object', 'string'], 'description': 'a tool step, for example {"tool": "tap_label", "arguments": {"label": "General"}, '
                      '"expect": {"visible": ["About"]}} (also accepted: {"tap_label": "General"}), or a Maestro command'}}
DO_TOOLS = THEN_LOOK_TOOLS + ('tap_text', 'hold', 'double_tap', 'pinch', 'multitouch', 'wait_stable', 'find', 'expect')


SCROLL_PROP = {'type': 'integer', 'minimum': 0, 'maximum': 100, 'description': 'when the label is not on screen, scroll up to this many pages (at most 100) '
               'and look again after each (default 0: do not scroll). The largest visible scroll view moves, the way its own content offset says; '
               'the search ends at the end of its content or when a page does not move it. The view stays where the search stops; the result says where (scroll)'}
SCROLL_DIR_PROP = {'type': 'string', 'enum': ['down', 'up'], 'description': 'with scroll: down = later content (default), up = earlier content'}

TOOLS = [
    ('up', 'Launch an iOS simulator app on the Frostline box and return at its first screen (about 30-80 s). app = an added app\'s name '
           '(see apps), "settings" for iOS Settings, or a .app path on the Frostline box. One launch at a time per device: refuses (busy) '
           'while another launch is starting.',
     obj({'app': {'type': 'string', 'description': 'an added app by name (see the apps tool), "settings" for iOS Settings, or the path of a simulator .app on the Frostline box'},
          'metro': {'type': 'boolean', 'description': 'React Native / Expo dev client: connect it to Metro on 127.0.0.1:8081 ON THE BOX. '
                    'Metro on another port or on your laptop: metro_url'},
          'metro_url': {'type': 'string', 'description': 'React Native / Expo dev client: your Metro at HOST:PORT, any port. Metro on your '
                        'laptop: the reach (ADDRESS:PORT) that the forward tool returned. The exact bundle the app asks for is built first '
                        '(metro.prewarm). ok is true only when the app loaded its JavaScript; otherwise error "bundle-failed" with the '
                        'app\'s own error text or "on the dev launcher", Metro\'s side of it, and what to run (the device stays up)'},
          'app_args': {'type': 'array', 'items': {'type': 'string'},
                       'description': 'one more launch argument for the app, in order (repeatable). A leading dash is data, '
                                      'not an option: values are passed with --app-arg= and reach the app as it starts'},
          'ui_timeout': num('seconds to wait for the first UI frame (default 300)'),
          'doctor': {'type': 'boolean', 'description': 'live doctor probes and a report at down'},
          'framestats': {'type': 'boolean', 'description': 'an app that draws with Metal logs its own frame statistics, so the stats tool can report the app\'s frame rate'},
          'appearance': {'type': 'string', 'enum': ['light', 'dark'], 'description': 'scene appearance (as simctl ui appearance)'},
          'software_keyboard': {'type': 'boolean', 'description': 'draw the iOS software keyboard'},
          'name': {'type': 'string', 'description': 'session name ([0-9A-Za-z.-]+); default agent-<UTC time>'},
          'minutes': {'type': 'integer', 'minimum': 1, 'maximum': 1440, 'description': 'how long the session may live, in HOST (wall-clock) minutes whatever time_scale is (default 23). The app\'s clock runs at 1/N of that: minutes 240 with time_scale 6 is 40 app minutes. For A app minutes ask minutes A x time_scale'},
          'variant': {'type': 'string', 'description': 'diagnostic launch variant tokens joined by "+" (default: the standard launch)'},
          'timeout': num('seconds to wait for home (default 240)'),
          'take_over_data': {'type': 'string', 'description': 'end the exact session named in the saved-data busy result'},
          'from': {'type': 'string', 'description': 'a stopped device of yours: start with a copy of its saved data of this app (one login, several agents)'},
          'clear_state': {'type': 'boolean', 'description': 'erase the app\'s saved data first (a fresh install, keychain included; keep_keychain keeps it)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the app\'s keychain items'},
          'cpus': {'type': 'string', 'description': 'devices: CPU budget auto (default: a fair block of the host CPUs), share, '
                   'all, or a list like 0-2,5'},
          'slots': {'type': 'integer', 'description': 'with cpus auto, split the host into at least this many blocks'},
          # lab 3 v132: the screen scale the app sees, as `up --scale` (MCP had no way to ask for 3x)
          'scale': {'type': 'integer', 'enum': [1, 2, 3], 'description': 'the screen scale the app sees (default: 3 = @3x, e.g. '
                    '1206x2622 px on iPhone 17). Screenshots stay in the device\'s points'},
          'device_type': {'type': 'string', 'description': 'device screen size and identity: id (iphone-16, iphone-17, iphone-air, '
                          'iphone-16-plus, iphone-17-pro-max), model name ("iPhone 16 Pro"), or WxH (393x852); default iphone-17 (402x874). '
                          'List with devices(types=true)'},
          # lab 4 L4-0201
          'time_scale': {'type': 'integer', 'description': 'run the device clocks at 1/N (2..1000) so a slow renderer completes every '
                         'frame (slow-motion capture: record with slowmo N)'},
          'secrets_file': {'type': 'string', 'description': 'absolute path ON THE FROSTLINE BOX of a 0600 JSON file {name: value}. Secret '
                           'values never go in tool arguments; name them with secret_env / secret_arg'},
          'secret_env': {'type': 'array', 'items': {'type': 'string'}, 'description': 'with secrets_file: VAR=NAME, the app\'s '
                         'environment variable VAR = the secret NAME'},
          'secret_arg': {'type': 'array', 'items': {'type': 'string'}, 'description': 'with secrets_file: secret NAMEs passed as '
                         'launch arguments, in order (prefer secret_env)'},
          'clear_state': {'type': 'boolean', 'description': 'erase this app\'s saved data on this device first (a fresh install)'},
          'auto_allow_alerts': {'type': 'boolean', 'description': 'answer permission alerts with Allow at once (CI)'},
          'status_bar_941': {'type': 'boolean', 'description': 'a tidy status bar: 9:41, full bars, full battery'},
          'location': {'type': 'string', 'description': 'the simulated location LAT,LON (default: none)'},
          # lab 4 t92
          'language': {'type': 'string', 'description': 'the device language, e.g. fr-FR (default: the device\'s; a new device has en-US)'},
          'locale': {'type': 'string', 'description': 'the device region format, e.g. fr_FR (default: from language, else en_US)'},
          'timezone': {'type': 'string', 'description': 'the device time zone, e.g. America/New_York (default: the caller\'s TZ, else '
                       'the host\'s zone); the status bar clock and the app\'s dates follow it'}})),
    ('apps', 'List your added apps on a shared Frostline box. Set all: true to include other and shared apps.',
     obj({'all': {'type': 'boolean', 'description': 'include all registered apps'}})),
    ('down', 'End the session: PID-scoped teardown of this launch only; reports leftover processes (should be []).', obj()),
    ('relaunch', 'Native app relaunch: kill and restart the app process (with its system host processes) while DNS-SD, the Metro front, the app data and the caches stay warm. Returns when home shows data, '
                 'with relaunch_s and per-phase times. Also recovers an app that died within the last 60 s.',
     obj({'timeout': num('seconds to wait for home after the new app starts (default 120)'),
          'clear_state': {'type': 'boolean', 'description': 'start from the launch-time app data (like Maestro clearState)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the app\'s keychain items'},
          'force': {'type': 'boolean', 'description': 'with clear_state: also delete a shared group container'}})),
    ('control', 'Check who is driving, explicitly take control back, or give it to a watching viewer.',
     obj({'action': {'type': 'string', 'enum': ['take', 'give', 'status']}}, ('action',))),
    ('status', 'Session state, app pid, uptime, remaining launch time (details: true adds the boot timeline and receipts).',
     obj({'details': {'type': 'boolean', 'description': 'the full record (boot timeline, mounts, receipts; a few KB)'}})),
    ('screenshot', 'The current screen as a PNG: the presented frame (1 px = 1 pt; default 402x874) by default; native: true renders it at '
                   'the scale the app sees (e.g. 3x: 1206x2622 on iPhone 17, Apple\'s @3x screenshot size), scale picks 1, 2 or 3 with native.',
     obj({'native': {'type': 'boolean', 'description': 'render at the scale the app sees instead of the presented frame (~0.1-0.5 s)'},
          'scale': {'type': 'integer', 'enum': [1, 2, 3], 'description': 'with native: render at this scale'}})),
    ('tap', 'Tap at a point (points = pixels at 1x, origin top-left; status reports screen.points), or a ref from look only / last action.',
     obj({'x': num('x in points'), 'y': num('y in points'), 'locate': {'type': 'string'}, 'ref': {'type': 'string', 'description': 'instead of x, y: a ref (@e2~s1) from look only or last action'},
          'hold_ms': {'type': 'integer', 'description': 'press duration (default 80)'}},
         ())),
    ('tap_label', 'Tap the visible element whose accessibility label or text matches (from the view tree); tab bar buttons '
                  'are matched by their titles. Use expect to verify this tap or do to run checked sequences.',
     obj({'label': {'type': 'string'}, 'contains': {'type': 'boolean', 'description': 'substring match (default exact)'},
          'index': {'type': 'integer', 'description': 'pick the k-th match (0-based)'},
          'wait': num('seconds to keep looking (default 0)'),
          'scroll': SCROLL_PROP, 'scroll_dir': SCROLL_DIR_PROP,
          'expect': obj({'navigated': {'type': 'boolean'}, 'visible': {'type': 'array', 'items': {'type': 'string'}},
                         'timeout': tdur('app seconds')})}, ('label',))),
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
    ('swipe', 'Swipe from (x1,y1) to (x2,y2) over ms milliseconds of app time (scroll content: swipe up = y1 > y2). The result\'s '
              'time.durations gives the duration in app and host time.',
     obj({'x1': num('start x'), 'y1': num('start y'), 'x2': num('end x'), 'y2': num('end y'),
          'ms': tdur('duration in ms (default 300, 16 ms to 60 s)')}, ('x1', 'y1', 'x2', 'y2'))),
    ('pinch', 'Two-finger pinch centred at (x, y): scale > 1 spreads the fingers (zoom in), < 1 pinches them together (zoom out).',
     obj({'x': num('centre x'), 'y': num('centre y'), 'ref': {'type': 'string'}, 'scale': num('final / initial finger separation'),
          'ms': {'type': 'integer', 'description': 'duration (default 600)'}, 'distance': num('start separation in points (default 60; 160 when scale < 1)'),
          'angle': num('finger axis in degrees (default 0, horizontal)')}, ('scale',))),
    ('multitouch', 'Up to 5 simultaneous fingers: each finger is a list of [t_ms, x, y] samples (down at its first, up at its last); '
                   'frames every frame_ms (default 16) with positions interpolated.',
     obj({'fingers': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}}}},
          'frame_ms': {'type': 'integer'}}, ('fingers',))),
    ('type', 'Type text into the focused field (HID keys for lowercase/digits/space/-, else the text is inserted directly); '
             'returns the field text read back.',
     obj({'text': {'type': 'string'}, 'locate': {'type': 'string'}, 'via': {'type': 'string', 'enum': ['hid', 'text']},
          'into': {'type': 'string', 'description': 'field label or ref (@e2~s1); tapped if unfocused ("<secure field>" for password)'},
          'submit': {'type': 'string', 'description': 'key to press after, e.g. return'},
          'index': {'type': 'integer', 'description': 'with into: the Nth match'},
          'replace': {'type': 'boolean', 'description': 'clear the field first'}}, ('text',))),
    ('hold', 'Hold one finger down at x, y for ms ("20s"), optionally then move to to_x, to_y over move_ms and hold after_ms (joysticks, pedals, long drags).',
     obj({'x': {'type': 'number'}, 'y': {'type': 'number'}, 'ref': {'type': 'string'}, 'ms': {'type': 'string'}, 'to_x': {'type': 'number'},
          'to_y': {'type': 'number'}, 'move_ms': {'type': 'string'}, 'after_ms': {'type': 'string'}}, ())),
    ('key', 'Press a key, a chord (ctrl+left) or hold one (hold "800ms"). Names: return, space, escape, tab, backspace, '
            'left/right/up/down, shift, ctrl, alt, cmd, f1-f12, home, end, pageup, pagedown, a-z, 0-9. down/up press or release '
            'and leave it; timeline "up@0-3000,left@1000-1800" plays overlapping holds (games).',
     obj({'name': {'type': 'string'}, 'count': {'type': 'integer'}, 'hold': {'type': 'string'},
          'down': {'type': 'boolean'}, 'up': {'type': 'boolean'}, 'timeline': {'type': 'string'}}, ())),
    ('back', 'Go back one screen: taps the navigation bar\'s back item (else a visible "Back"/"Go back" control, else one '
             'left-edge swipe); never sends a second navigation input; verifies the screen changed.',
     obj({'timeout': num('seconds (default 15)')})),
    *([('rotate', 'Turn the device: portrait, landscape-left, landscape-right, upside-down, face-up, face-down. The '
                  'app\'s interface follows when the app supports it; returns the interface orientation before and after.',
         obj({'orientation': {'type': 'string', 'enum': ['portrait', 'landscape-left', 'landscape-right', 'upside-down',
                                                         'face-up', 'face-down']},
              'wait': num('seconds to wait for the interface to turn (default 3)')}, ('orientation',)))]
      if cli_has('rotate') else []),   # lab 4 L4-0216: listed only when the kit's CLI has it
    *([('appearance', 'Switch the running device to light or dark, as simctl ui appearance does; the app gets the '
                      'trait change live. Returns how many app scenes took it; it survives relaunch.',
        obj({'style': {'type': 'string', 'enum': ['light', 'dark']},
             'wait': num('app seconds to wait for the app to apply it (default 3)')}, ('style',)))]
      if cli_has('appearance') else []),
    *([('posture', 'Change the foldable posture of the running device (iOS 27.1+, started with up --posture): half grants the '
                   'division scene region the app reads with UIView reservedRegions(kind:); closed and open remove it. No panel switch yet.',
        obj({'state': {'type': 'string', 'enum': ['closed', 'half', 'open']},
             'wait': num('wall seconds to wait for the host to send it (default 3)')}, ('state',)))]
      if cli_has('posture') else []),
    ('ui_tree', 'The app\'s view tree: labelled/texted/identified views with frames and tap centres.',
     obj({'all': {'type': 'boolean', 'description': 'every view, not only labelled ones, and every element of a long list or table, unbanded (the default reads only the visible rows of a long table); still bounded: lists over 4000 elements are not read, slow containers are cut, one read stops after 1.5 s; slow on a long list (about 1 s of the app main thread for 3000 rows)'},
          'compact': {'type': 'boolean', 'description': 'short rows in screen order (default true)'},
          'hit': {'type': 'boolean', 'description': 'also test every visible node for hittable (XCUITest isHittable): a covered node '
                  'gets hit=false and hit_by, the node that receives a touch at its centre (costs ~30 ms per read)'}})),
    ('find', 'Like tap_label without the tap: is a visible element with this label/text on screen, and where.',
     obj({'label': {'type': 'string'}, 'contains': {'type': 'boolean'}, 'wait': tdur('seconds to keep looking'),
          'scroll': SCROLL_PROP, 'scroll_dir': SCROLL_DIR_PROP}, ('label',))),
    ('wait_stable', 'Wait until the screen settles or motion is confined to a region or repeats. Reports still_region, '
                    'moving_labels and covers_last_target when motion continues. whole requires every pixel to settle. '
                    'Use region and ignore to limit the area, or or_after to get motion evidence at a deadline.',
     obj({'ms': tdur('stable time in ms (default 1000)'), 'timeout': tdur('seconds (default 15)'),
          'or_after': tdur('seconds: answer still: false with what is moving after this long, instead of a timeout'),
          'region': {'type': 'array', 'items': {'type': 'string'}, 'description': 'watch only these rectangles, each "X,Y,W,H" in points'},
          'ignore': {'type': 'array', 'items': {'type': 'string'}, 'description': 'do not watch these rectangles, each "X,Y,W,H" in points'},
          'allow_moving': num('percent of the screen that may keep moving (default 12)'),
          'whole': {'type': 'boolean', 'description': 'every pixel must be still, spinners too'}})),
    ('gc_plan', 'Disk: free space against the floor launches refuse below, and what Frostline keeps that can go (old run and launch records) '
                'with sizes, and what each record folder holds (`records`). Read-only (a dry run): removing is `frostline gc --yes` in a shell. Never lists a pinned or live run. Example: {}',
     obj({'older_than': num('only records older than this many hours (default 72)'),
          'free_to': num('beyond the age rule, also list the oldest of the remaining records until this many GB would be free'),
          'keep': {'type': 'integer', 'description': 'always keep the newest N of each kind (default 20)'}})),
    ('look', 'See visible labels and whether the screen changed. The picture is attached for sparse labels or with image: true. '
             'A saved picture path, when available, is on the Frostline box. Example: {"labels": 20}',
     obj({'labels': {'type': 'integer', 'description': 'label limit (default 50, prioritizes controls; 0 skips the tree read)'},
          'all_labels': {'type': 'boolean', 'description': 'show every visible label in the tree'},
          'image': {'type': 'boolean', 'description': 'include the screenshot even when labels describe the screen'},
          'changed_since': {'type': 'string', 'description': 'an earlier look content_sha256 (available with verbose)'},
          'native': {'type': 'boolean', 'description': 'include the screenshot at the scale the app renders'},
          'diff': {'type': 'string', 'description': '"last" or "baseline:NAME": what changed since your last look or a saved baseline (labels added, removed, moved; screen regions changed). Reports, never fails'},
          'mask': {'type': 'array', 'items': {'type': 'string'}, 'description': 'with diff: parts of the screen to leave out: "status-bar", "home-indicator" or "x,y,w,h" in points. The whole frame is compared unless you mask'},
          'save_baseline': {'type': 'string', 'description': 'keep this look as .frostline/baselines/NAME in the project (it can show account data: read it before you commit it)'},
          'only': {'type': 'string', 'enum': ['buttons', 'fields', 'text', 'all'], 'description': 'short rows with @eN~sG refs instead of labels; tap and type take a ref'}})),
    ('stats', 'Measure the running app for a window of wall seconds: app_fps (the app\'s own frame rate, from the Metal '
              'layer\'s frame statistics: only for apps that draw with Metal on a device started with framestats; otherwise '
              'fps is null and why/how say what to do), display (changed frames the screen showed and frames the compositor '
              'rendered per second: NOT the app\'s frame rate), app (CPU, main-thread CPU, busiest threads) and processes '
              '(memory now, peak and change, CPU). Use it instead of sampling /proc or reading frame-timing logs. Example: {"seconds": 5}',
     obj({'seconds': num('the window in wall seconds (default 5, at most 120 here)')})),
    ('forward', 'What this device can reach through its owner\'s laptop (like adb reverse): a forward makes ADDRESS:PORT on the '
                'device carry connections that leave from the laptop, to Metro on localhost:8081 or to a backend only the laptop '
                'can reach (VPN, tailnet). Only the device\'s own processes are admitted; bytes are carried as they are (TLS is not '
                'opened); the laptop keeps an allowlist of targets (frostline forward allow HOST:PORT, in a shell on the laptop). '
                'action ls: live forwards with connections, bytes and refused peers. action address: the device\'s forward '
                'address. action add / rm need the laptop: they work when this server was started by the laptop client '
                '(frostline mcp --context NAME), which answers them itself. React Native / Expo: help with verb "react-native". '
                'Metro: action add with port 8081. Example: {"action": "ls"}',
     obj({'action': {'type': 'string', 'enum': ['ls', 'address', 'add', 'rm'], 'description': 'default ls'},
          'port': {'type': 'integer', 'description': 'add/rm: the port the device connects to (1024-65535 unless the box admin allows lower)'},
          'name': {'type': 'string', 'description': 'add: a host name to list the forward under (and the default target host)'},
          'to': {'type': 'string', 'description': 'add: HOST:PORT as the laptop reaches it (default localhost:PORT, or NAME:PORT); must be on the laptop\'s allowlist'}})),
    ('ps', 'What is up on the Frostline box: each live device with its owner, app, state, age, time left and process count, and any '
           'processes left over from sessions that ended (leftover: they should be empty). Read-only. Use it instead of pgrep. Example: {}',
     obj({})),
    ('down_all', 'Stop every device of yours (on a shared box only your own; never the runtime\'s background device), wait '
                 'until none of their processes is left, and report what was stopped and anything left. Use it at the end '
                 'of a job instead of one down per device. Example: {}',
     obj({'timeout': num('seconds per device and for the leftover check (default 240)')})),
    ('wait', 'Block until something is true, then return what happened (never poll with sleeps). condition: first-ui (the app '
             'drew its first frame), ready (first screen settled), device-gone (nothing of this device is left after down), '
             'cache-ready (the shared cache is built, fails immediately if no build can finish), background-idle (no background '
             'job holds the box: safe to measure), quiet (the whole box: no background job and no device up, held for hold seconds in a row; any activity restarts the hold), run-done (run arg ended: state and cause), file (path arg exists and is '
             'not empty, on the Frostline box), job (arg: one of your jobs from job run or svc up: it ended, or a service is ready). On timeout the result is an error with the last thing seen and what to run next. Example: {"condition": "ready", "timeout": 120}',
     obj({'condition': {'type': 'string', 'enum': ['first-ui', 'ready', 'device-gone', 'cache-ready', 'background-idle', 'quiet', 'run-done', 'file', 'job']},
          'arg': {'type': 'string', 'description': 'run-done: the run name (or last); file: an absolute path on the Frostline box; job: the job name'},
          'hold': num('quiet only: stay quiet this many seconds in a row (the timeout covers the hold)'),
          'timeout': num('wall seconds (default 300)')}, ('condition',))),
    ('run_show', 'What a run was and how it ended, as one object: kit and route, the app, how it was started, boot stages, '
                 'shared-cache state (a launch without the cache is several times slower), screen scale, time scale, renderer '
                 'line, end cause (down, minutes ran out, failed, crashed), how many calls it saw and which logs it kept. '
                 'run = "last" (default: this device\'s last session) or a name from run_list. Read-only. Use it instead of '
                 'reading files under the run directory. Example: {"run": "last"}',
     obj({'run': {'type': 'string', 'description': 'last (default) or a run name'}})),
    ('run_list', 'The run records on the Frostline box, newest first (name, path, last change). Read-only. Example: {"limit": 5}',
     obj({'limit': {'type': 'integer', 'description': 'at most this many (default 20)'},
          'all': {'type': 'boolean', 'description': "also the kit's own launches (warm-up and cache builds)"}})),
    ('logs', 'App logs: js (console/RN errors, default), native (app stderr: NSLog and crashes; the runtime\'s own lines are '
             'hidden unless all or grep is given), app_stdout, launcher (what the launcher wrote), or service (a device '
             'service\'s stderr; service "list" names them). run = "last" or a run name reads a finished '
             'run\'s record instead of the live session; those lines are scrubbed of secrets.',
     obj({'source': {'type': 'string', 'enum': ['js', 'native', 'app_stdout', 'launcher', 'service']},
          'run': {'type': 'string', 'description': 'read this run record: last, or a name from run_list'},
          'service': {'type': 'string', 'description': 'with source service: the service name, or "list"'},
          'all': {'type': 'boolean', 'description': 'native: include the runtime\'s own lines'},
          'since': num('js only: the last S seconds'),
          'tail': {'type': 'integer', 'description': 'last N lines'}, 'grep': {'type': 'string', 'description': 'regex filter'},
          'cursor': {'type': 'integer', 'description': 'byte offset returned by a previous call'},
          'level': {'type': 'string', 'enum': ['trace', 'info', 'warn', 'error', 'fatal'],
                    'description': 'js only: this level and above (React Native boundary-caught errors are error)'}})),
    ('doctor', 'Compatibility report of a run (frostline-doctor): outcome, root-cause signatures and the ranked missing '
               'links (owner, next step). Default: the current or last session; read-only. host = true checks the machine '
               'instead: free disk against the floor launches refuse below, every host tool a verb needs with one install '
               'line, runtime, kit.',
     obj({'run': {'type': 'string', 'description': 'run directory on the Frostline box (default: the session run)'},
          'host': {'type': 'boolean', 'description': 'check the machine, not a run'},
          'last': {'type': 'boolean', 'description': 'check the last run'},
          'bisect': {'type': 'boolean', 'description': 'after a failed launch: find which launch option it was by launching (Settings, '
                     'the app with default options, then one option at a time; up to 8 short launches, each ended again)'}})),
    ('test', 'Run an XCTest bundle from an .xctestrun (xcodebuild test-without-building on Linux): hosted bundles in '
             'their test host app, logic bundles in the xctest agent; relaunches after a crash or hang, skipping tests that already '
             'started. Returns test counts, summary and JUnit paths. A failed run includes the failing step, framework failure '
             'text when recorded, and evidence path. Holds the device like up (one session at a time); minutes per iteration.',
     obj({'target': {'type': 'string', 'description': 'test products directory on the Frostline box (with the .xctestrun), or the .app/.xctest in it'},
          'xctestrun': {'type': 'string', 'description': 'the .xctestrun path (default: the only one next to target)'},
          'test_target': {'type': 'string', 'description': 'TestTarget BlueprintName when the .xctestrun has several'},
          'name': {'type': 'string', 'description': 'run name ([0-9A-Za-z.-]+)'},
          'max_iterations': {'type': 'integer', 'description': 'relaunches after a crash or hang (default 6)'},
          'test_hang': {'type': 'integer', 'description': 'seconds before a test without a result line is stopped (default 150)'},
          'clear_state': {'type': 'boolean', 'description': 'erase the test host app\'s saved data first (a fresh target app)'},
          'keychain': {'type': 'boolean', 'description': 'with clear_state: also delete the host app\'s keychain items (the default)'},
          'keep_keychain': {'type': 'boolean', 'description': 'with clear_state: keep the host app\'s keychain items'},
          'same_path': {'type': 'array', 'items': {'type': 'string'}, 'description': 'directories on the Frostline box '
                        'to expose inside the device as HOST or HOST=GUEST, like test --same-path'},
          'device_type': {'type': 'string', 'description': 'device screen size and identity (as up device_type; list with devices(types=true))'},
          'junit': {'type': 'string', 'description': 'JUnit XML output path on the Frostline box'}}, ('target',))),
    ('snapshot', 'Thread snapshot of the running session (app and runtime) (for a hang: which threads wait '
                 'where). Also taken automatically on the first input timeout and when first UI is missing at +90 s.',
     obj({})),
    ('flow', 'Run a Maestro-format flow (supported subset: docs/agent/SKILL.md). Pass `recipe` (the name of one the project keeps in '
             '.frostline/recipes/, listed by up; "list" lists them), `yaml` (the flow text) or `file` (a path on the Frostline box). '
             'Returns the per-step report; a failed recipe names the step, what it expected and what is on screen. launchApp boots a session when none is up.',
     obj({'recipe': {'type': 'string', 'description': 'a recipe name from .frostline/recipes/ ("list" lists them)'},
          'yaml': {'type': 'string', 'description': 'flow file contents'}, 'file': {'type': 'string', 'description': 'path on the Frostline box'},
          'app': {'type': 'string', 'description': 'the app a cold launchApp starts: an added app\'s name (see apps), "settings", or a .app path on '
                                                    'the Frostline box. A flow on an idle device needs it (appId alone selects nothing); not needed when a device is up'},
          'live': {'type': 'boolean', 'description': 'a scoreboard .json flow: run on the app that is up now (no up, no down)'},
          'dry_run': {'type': 'boolean', 'description': 'only check the file against the supported subset'},
          'env': {'type': 'object', 'description': 'values for ${NAME} in the flow, name -> text. NOT secret: they are on a command line other accounts can read; secrets go in env_file', 'additionalProperties': {'type': 'string'}},
          'env_file': {'type': 'string', 'description': 'KEY=VALUE lines in a mode-600 file of yours on the box (secrets)'}})),
    ('devices', 'List the live devices on the Frostline box: device name, owner, state, app (all: true adds ended ones; types: true lists the supported device types and screen sizes).',
     obj({'all': {'type': 'boolean', 'description': 'also list ended and failed devices'},
          'types': {'type': 'boolean', 'description': 'list the supported device types and screen sizes instead of live devices'}})),
    # lab 4 L4-0201 (design study 11-13, MCP gaps): the CLI commands an agent needs, each one CLI call
    ('double_tap', 'Two taps at (x, y) in one input plan (zoom-to-fit, like/heart gestures).',
     obj({'x': num('x in points'), 'y': num('y in points'), 'ref': {'type': 'string'}, 'hold_ms': {'type': 'integer', 'description': 'each press (default 40)'},
          'gap_ms': {'type': 'integer', 'description': 'between the taps (default 90)'}}, ())),
    ('restart_app', 'React Native dev builds: reload the JS bundle in place (no native relaunch).',
     obj({'timeout': num('seconds (default 90)')})),
    ('record', 'Screen capture of every presented frame with its present time (evidence clips, animations). action run (default): '
               'record for seconds and return the summary; start: return at once, end it with action stop and the same dir; status: '
               'what a started take is doing (state, frames_written, frame_progress when the tree changed during a native frame gap). Fetch retrieves the files from a finished take. The first frame is always kept; '
               'a take in which nothing moved returns error still. slowmo N '
               '(the session must be up with time_scale N) also writes strip.png and the per-frame motion export (see motion, strip). '
               'Returns the directory with frames/, frames.json and summary.json (video.mkv with video).',
     obj({'action': {'type': 'string', 'enum': ['run', 'start', 'stop', 'status', 'fetch']},
          'dir': {'type': 'string', 'description': 'output directory on the Frostline box (omit or give a short name on a shared box to use your member stage; '
                  'stop, status and fetch use the dir the recording returned)'},
          'native': {'type': 'boolean', 'description': 'every frame at the app\'s scale (3x on a 3x device), rendered by the display'},
          'start_on_motion': {'type': 'boolean', 'description': 'keep the still first frame, start the seconds clock at the first '
                              'new frame (start the take, then do the action)'},
          'motion_timeout': num('with start_on_motion: give up after this many app seconds without a new frame (default 30)'),
          'min_frames': {'type': 'integer', 'description': 'default 2: a take in which the screen never changed fails with error '
                         'still (the take is kept); 1 accepts a still take'},
          'seconds': tdur('run/start: at most this many seconds (default 10; at most 600 s on the host)'),
          'region': {'type': 'string', 'description': 'x,y,w,h in points: count frames whose pixels changed there'},
          'video': {'type': 'boolean', 'description': 'also encode video.mkv (VFR H.264) when ffmpeg is present'},
          'video_format': {'type': 'string', 'enum': ['mkv', 'mp4'], 'description': 'encode in this format'},
          'trim_idle': tdur('cap still holds in the encoded video, in app seconds'),
          'raw': {'type': 'boolean', 'description': 'frames.raw instead of PNGs (fastest, largest: 12.6 MB a frame at 3x; never with video)'},
          'quality': {'type': 'string', 'enum': ['fast', 'full'], 'description': 'with native: fast (default) encodes video.mkv as frames arrive (about 22 KB a frame of video; '
                      'the device still writes each frame raw first, 12.6 MB at 3x, and the size stop counts those: a 3x take ends by itself after about 325 frames, '
                      'scale 2 holds four times as many); full keeps every frame as a lossless PNG (about 200 KB at 3x) for strip, motion and published clips'},
          'fps': {'type': 'number', 'description': 'keep at most N presented frames per app second (15 is plenty for UI motion)'},
          'every': {'type': 'number', 'description': 'keep at most one presented frame per this many app milliseconds (not with fps)'},
          'native': {'type': 'boolean', 'description': 'frames at the scale the app sees (3x: 1206x2622) instead of the presented '
                     '402x874 frame'},
          'scale': {'type': 'string', 'enum': ['native', '1', '2', '3'], 'description': 'frame scale: native (the framebuffer '
                    'scale, default) | 1 | 2 | 3 (above native, video upscales)'},
          'slowmo': {'type': 'integer', 'description': 'the session\'s time_scale N; implies strip and motion'},
          'strip': {'type': 'boolean', 'description': 'also write strip.png, a contact sheet at fixed app-time steps'},
          'motion': {'type': 'boolean', 'description': 'also export every frame\'s layer values to DIR/motion'},
          'fetch': {'type': 'boolean', 'description': 'run/stop: also return the results in the reply: strip.png as an image, '
                    'the video as an embedded file when at most 8 MiB'}})),
    ('add', 'Install a simulator build on the Frostline box once (an arm64 iOS simulator .app, or a .zip/.tar.gz holding one, by its path '
            'on the Frostline box); returns its name for up. Re-adding an unchanged build is a no-op.',
     obj({'source': {'type': 'string', 'description': 'path on the Frostline box'},
          'name': {'type': 'string', 'description': 'the name to launch it by (default: the .app name)'},
          'no_warm': {'type': 'boolean', 'description': 'skip the warm-up launch'},
          'metro_url': {'type': 'string', 'description': 'React Native dev client: its Metro at HOST:PORT (kept with the app)'},
          'no_metro': {'type': 'boolean', 'description': 'remove the Metro URL an earlier add stored (a re-add keeps it and says so)'},
          'force': {'type': 'boolean', 'description': 'copy it again even when unchanged'}}, ('source',))),
    ('push_file', 'Put a file or folder (a path on the Frostline box) into an app\'s home on this device: its Documents (default), '
                  'On My iPhone (to files) or its home directory (to home).',
     obj({'app': {'type': 'string', 'description': 'added name, bundle id or .app path'},
          'source': {'type': 'string', 'description': 'file or folder path on the Frostline box'},
          'dest': {'type': 'string', 'description': 'name or relative path inside the place (end with / for a folder)'},
          'to': {'type': 'string', 'enum': ['documents', 'files', 'home']}}, ('app', 'source'))),
    ('wait_for', 'Wait until an element with this label/text is on screen (or, with gone, until none is); returns its node. '
                 'timeout is app seconds (it follows time_scale). It stops early, with error "expectation" and the text on '
                 'screen, when an alert or error label appears, or the screen stays still with the target absent. '
                 'Pass fail_if for app-specific errors.',
     obj({'label': {'type': 'string'}, 'gone': {'type': 'boolean'}, 'contains': {'type': 'boolean'},
          'fail_if': {'type': 'array', 'items': {'type': 'string'}, 'description': 'stop at once when a visible label '
                      'contains one of these (e.g. "Error loading app")'},
          'new': {'type': 'boolean', 'description': 'require a new node since the last action, excluding typed text'},
          'appear_within': tdur('with gone, require the label to appear before this duration'),
          'ignore_alerts': {'type': 'boolean', 'description': 'wait through alerts and built-in error labels'},
          'still_for': tdur('stop after this long with a still screen and no target (default 10; 0 disables)'),
          'timeout': tdur('seconds (default 10)')}, ('label',))),
    ('expect', 'Stop here unless the screen is what the next step assumes: every visible label is on screen, every gone label is '
               'not, the screen changes (change) or shows another screen (navigated), within timeout app seconds. On failure the '
               'result has error "expectation", the step name, what was not met, what is on screen instead, the screenshot '
               'as an image, and a screenshot and tree file. Use it after an action, or put a check in do.',
     obj({'visible': {'type': 'array', 'items': {'type': 'string'}}, 'gone': {'type': 'array', 'items': {'type': 'string'}},
          'pixel': {'type': 'array', 'items': {'type': 'string'}, 'description': 'colour tests for screens without labels, in '
                    'points: "X,Y=RRGGBB" (that point is that colour) or "X,Y,W,H=RRGGBB~T@P" (at least P % of the region is '
                    'within T per channel); "!=" = is not'},
          'change': {'type': 'boolean'}, 'navigated': {'type': 'boolean'}, 'contains': {'type': 'boolean'},
          'timeout': tdur('seconds (default 10)'), 'step': {'type': 'string', 'description': 'a name for this step in the failure'}})),
    ('report', 'Write one scrubbed, audited .tar.gz bug bundle for the last session (never uploads); returns its path on the '
               'Frostline box. Attach it when giving up on a failure.',
     obj({'run': {'type': 'string', 'description': 'a run directory or session id (default: the last session)'},
          'out': {'type': 'string', 'description': 'directory for the bundle on the Frostline box (default: your own folder there)'},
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
    ('explore', 'Crawl an app within a budget (the hand walk as a tool): starts it, taps every hittable element breadth first, '
                'returns with back/dismiss/relaunch, and per screen records screenshot, tree, tap effect, settle time, stats and log '
                'errors, then runs detectors (transparent holes, text in the tree but not in the pixels, blurred text, empty buttons, '
                'error text, taps with no effect, never settles, memory growth). Skips destructive labels. An optional sign-in flow runs before crawling. '
                'Writes explore.json, sheet.md, sheet.html and pictures into out; returns the ranked top findings. Takes minutes.',
     obj({'app': {'type': 'string', 'description': 'an added app by name (see the apps tool)'},
          'out': {'type': 'string', 'description': 'directory on the Frostline box for the sheet, the pictures and explore.json'},
          'screens': {'type': 'integer', 'description': 'record at most this many screens (default 25)'},
          'minutes': num('stop tapping after this many wall minutes (default 10)'),
          'per_screen': {'type': 'integer', 'description': 'taps tried per screen (default 10)'},
          'scale': {'type': 'integer', 'enum': [1, 2, 3], 'description': 'the screen scale for this crawl'},
          'skip': {'type': 'string', 'description': 'regex: labels never tapped, added to the built-in list'},
          'only': {'type': 'string', 'description': 'regex: tap only labels matching this'},
          'alerts': {'type': 'string', 'enum': ['allow', 'deny'], 'description': 'how permission alerts are answered (default allow)'},
          'clear_state': {'type': 'boolean', 'description': 'start from a fresh install of the app'},
          'sign_in_flow': {'type': 'string', 'description': 'path to a Maestro YAML sign-in flow on the box'},
          'signed_in': {'type': 'string', 'description': 'visible label that confirms the local test account is signed in'},
          'sign_in_env': {'type': 'string', 'description': 'absolute path to a private KEY=VALUE file on the box'}}, ('app', 'out'))),
    ('explore_diff', 'Compare two explore crawls (3x against scale 1, or a release against the previous one): findings only in one, '
                     'screens reached in one only, numbers that differ. Returns JSON with a markdown field.',
     obj({'a': {'type': 'string', 'description': 'an explore output directory'}, 'b': {'type': 'string', 'description': 'the other one'},
          'names': {'type': 'string', 'description': 'names for the two crawls, e.g. "3x,1x"'},
          'out': {'type': 'string', 'description': 'directory for diff.json and diff.md (optional)'}}, ('a', 'b'))),
    ('strip', 'Contact sheet of a recording (record dir) at fixed app-time steps; returns the PNG as an image.',
     obj({'recording': {'type': 'string', 'description': 'a record directory on the Frostline box'},
          'out': {'type': 'string', 'description': 'directory for strip.png (default: the recording)'},
          'every': num('one tile every MS of app time'), 'count': {'type': 'integer', 'description': 'tiles (default 12)'},
          'from_ms': num('window start, ms from the first frame'), 'to_ms': num('window end, ms from the first frame'),
          'cols': {'type': 'integer'}, 'crop': {'type': 'string', 'description': 'x,y,w,h in points'},
          'element': {'type': 'string', 'description': 'crop to this element over the window (needs a motion export)'},
          'motion': {'type': 'string', 'description': 'the motion export (default: RECORDING/motion)'}}, ('recording',))),
    ('take', 'One call from the screen as it is to numbers and one picture: starts the recorder, runs the steps (do steps), waits until '
             'the screen has been still, and returns when it changed (still_at_ms, changes), flags as text (flicker, a gap in the motion, '
             'a late layout shift, a blank screen, frames missed), and a contact strip whose tiles are chosen at the change points, as an '
             'image. Frames are the presented 402x874 ones; scale 2 or native costs more (a take of A app seconds costs A x time scale '
             'host seconds, at most 600). Video only with video: true. Paths in the result are on the box: use record fetch for the clip.',
     obj({'steps': DO_STEPS, 'flow': {'type': 'string', 'description': 'a flow file on the box, run while recording'},
          'dir': {'type': 'string', 'description': 'a name for the take (default: a new folder in your recordings)'},
          'until_still': {'type': 'integer', 'description': 'stop when the screen has been still this many app ms (default 800)'},
          'max_s': num('the longest take in app seconds (default up to 30, within the native raw budget)'), 'tail': {'type': 'integer', 'description': 'ms to keep recording after still (default 400)'},
          'tiles': {'type': 'integer', 'description': 'tiles in the strip (default 12)'},
          'assert': {'type': 'array', 'items': {'type': 'string'}, 'description': 'checks, pass or fail per line: still_at<=1500, changes=1, no:flicker, duration:Card=250..350, curve:Card=spring (the element ones need motion)'},
          'motion': {'type': 'array', 'items': {'type': 'string'}, 'description': 'elements to time: duration, curve, overshoot, stutter'},
          'map': {'type': 'boolean', 'description': 'also return the change map: one picture of what changed where, regions boxed and named'},
          'video': {'type': 'boolean'}, 'fps': {'type': 'integer', 'description': 'keep at most this many frames a second (15 covers UI motion)'},
          'scale': {'type': 'string', 'enum': ['2', '3']}, 'native': {'type': 'boolean'}})),
    ('cli', 'Run a Frostline command as a list of arguments. Put the verb first, with no shell syntax. '
            'Use help with a verb for its options. The device is a separate argument. Maestro steps you have in hand go to do, not to flow.',
     obj({'argv': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 100}}, ('argv',))),
    ('do', 'Run dependent steps as tool objects ({"tool": "tap_label", "arguments": {"label": "General"}, "expect": {"visible": ["About"]}}) or inline Maestro flow steps. '
           'Stops at the first failure and returns the last screen.',
     obj({'steps': DO_STEPS, 'only': {'type': 'string', 'enum': ['buttons', 'fields', 'text', 'all']}}, ('steps',))),
    ('run', 'Run a short Python 3 script next to the device inside a bubblewrap sandbox (stdlib only, no network, no home). '
            'The script gets object d: d.tap(ref|label|x,y,wait=), d.type(target,text,submit=), d.swipe, d.key, d.back, '
            'd.wait(label=,gone=,still=,timeout=), d.rows(only=,diff=), d.tree(), d.look(image=), d.locate(q), d.recipe(name), '
            'd.svc(status|logs), d.take(...). Returns capped stdout + call trace (and screen rows on failure).',
     obj({'script': {'type': 'string', 'description': 'Python 3 script using object d (max 64 KiB)'},
          'timeout': num('wall seconds (default 60, cap 600)'),
          'out_tokens': {'type': 'integer', 'description': 'result token cap (256–20000, default 3000)'},
          'wait': num('seconds to queue behind a script on this device (default 0: busy at once)')}, ('script',))),
    ('help', 'The whole Frostline CLI surface as one JSON object, to read once: every verb with its options (type, default, '
             'choices, unit), examples, global flags, units (points, app-time milliseconds, wall minutes), exit codes and '
             'aliases. Pass verb for one verb. Use "time" for units or "react-native" for the laptop Metro and forward path.',
     obj({'verb': {'type': 'string', 'description': 'one verb (up, tap, record, ...), or "loop" for the loop and its one-call forms; omit for all of them'},
          'schema': {'type': 'boolean', 'description': 'return the verb’s MCP result schema'}})),
    ('first_hour', 'Call this first. The first-hour path in order: check the machine, add a build, launch, see the screen, act, '
                   'wait on a condition, check the step, measure, record, clean up, read what the run was. Each step names '
                   'the tool to call with arguments that fit it, the same command for a shell, and how to tell it worked; '
                   'then the three rules that replace helper scripts. Read-only. Example: {}', obj({})),
    ('skill', 'The agent guide shipped with this Frostline kit (SKILL.md): the first hour, the verbs that wait on a condition, '
              'the flow file format, and what is known not to work. Read it once at the start. section: only the part whose '
              'heading contains this text.',
     obj({'section': {'type': 'string', 'description': 'a heading to return alone (case-insensitive substring); omit for all'}})),
    ('view_url', 'Where a human can watch the Frostline box\'s devices live (frostline view): the local URL and whether it is bound to '
                 'loopback only. Never returns the token.', obj({})),
]
# lab 5 r7: the input tools wait until the screen changed and is still again and return `effect`; these two fields are the
# CLI's --strict (error no-effect when nothing changed) and --no-wait (return when the input is delivered)
SETTLE_TOOLS = ('tap', 'tap_label', 'tap_text', 'double_tap', 'swipe', 'hold', 'key', 'type', 'back')
ROW_TOOLS = SETTLE_TOOLS + ('pinch', 'multitouch')
for _t in TOOLS:
    if _t[0] in ROW_TOOLS:
        _t[2]['properties']['only'] = {'type': 'string', 'enum': ['buttons', 'fields', 'text', 'all'],
                                      'description': 'settle and return compact rows and changes'}
    if _t[0] in SETTLE_TOOLS:
        _t[2]['properties'].update(
            strict={'type': 'boolean', 'description': 'fail with error no-effect when neither the screen nor the tree changed'},
            no_wait={'type': 'boolean', 'description': 'return as soon as the input is delivered (no effect, no settle time)'})
    if _t[0] in THEN_LOOK_TOOLS:
        _t[2]['properties']['then'] = {'type': 'string', 'enum': ['look'],
                                      'description': 'wait for the screen to settle and return its labels'}
    if _t[0] == 'logs':
        _t[2]['properties']['page'] = {'type': 'string', 'description': 'the last logs result’s more token'}
# DOGFOOD-3: the in-call checks of the CLI's input verbs (frostline.py EXPECT_ACTIONS: --expect-*), so an agent on MCP
# checks a step in the call that makes it instead of a second `expect` call. tests/test_mcp_schema_vs_cli.py tries each.
EXPECT_TOOLS = ('tap', 'tap_label', 'tap_text', 'double_tap', 'swipe', 'hold', 'key', 'type', 'back', 'pinch')
EXPECT_ARGS = {
    'expect_visible': {'type': 'array', 'items': {'type': 'string'}, 'description': 'these labels are on screen after the action, else the call fails with error "expectation" and what is on screen instead'},
    'expect_gone': {'type': 'array', 'items': {'type': 'string'}, 'description': 'these labels are no longer on screen after the action'},
    'expect_change': {'type': 'boolean', 'description': 'the screen changed (pixels) after the action'},
    'expect_navigated': {'type': 'boolean', 'description': 'another screen: most visible labels are different'},
    'expect_contains': {'type': 'boolean', 'description': 'expect_visible / expect_gone match as substrings'},
    'expect_timeout': {'type': ['number', 'string'], 'description': 'app seconds to wait for the expectation (default 10); "wall:8" = host seconds'},
    'step': {'type': 'string', 'description': 'a name for this step in the failure'},
}
# prefix pass (eval run 1: the tool list is 5.6k tokens on every turn): ONE spelling in the listed schema, the `expect` object, the same
# one `do` steps and tap_label already took. The flat expect_* spellings stay accepted for one release and stay in TOOLS (the CLI-parity
# tests read them) but are hidden from tools/list (HIDDEN_SPELLINGS).
EXPECT_OBJ = {'type': 'object', 'properties': {'visible': {'type': 'array'}, 'gone': {'type': 'array'}, 'contains': {'type': 'boolean'},
                                              'navigated': {'type': 'boolean'}, 'change': {'type': 'boolean'}, 'timeout': {}, 'step': {}}}   # bare: the instructions say what each field is
EXPECT_OBJ_KEYS = {'visible': 'expect_visible', 'gone': 'expect_gone', 'contains': 'expect_contains', 'navigated': 'expect_navigated',
                   'change': 'expect_change', 'timeout': 'expect_timeout', 'step': 'step'}
HIDDEN_SPELLINGS = frozenset(EXPECT_ARGS)
for _t in TOOLS:
    if _t[0] in EXPECT_TOOLS:
        _t[2]['properties'].update(EXPECT_ARGS)
        _t[2]['properties']['expect'] = EXPECT_OBJ


def flat_expect(a):
    """the `expect` object of an input call as the flat spellings the CLI mapping reads (an explicit flat spelling wins)"""
    ex = a.get('expect')
    if not isinstance(ex, dict):
        return a
    a = {k: v for k, v in a.items() if k != 'expect'}
    for key, value in ex.items():
        if key not in EXPECT_OBJ_KEYS:
            raise ValueError('expect has no field %r (visible, gone, contains, navigated, change, timeout, step)' % key)
        a.setdefault(EXPECT_OBJ_KEYS[key], value)
    return a


def expect_flags(a):
    """the --expect-* options of one input call"""
    out = []
    for key in ('expect_visible', 'expect_gone'):
        v = a.get(key)
        for label in ([v] if isinstance(v, str) else v or []):
            out.append('--%s=%s' % (key.replace('_', '-'), label))
    out += ['--' + k.replace('_', '-') for k in ('expect_change', 'expect_navigated', 'expect_contains') if a.get(k)]
    if a.get('expect_timeout') is not None:
        out.append('--expect-timeout=%s' % a['expect_timeout'])
    if a.get('step'):
        out.append('--step=%s' % a['step'])
    return out


# lab 4 L4-0097: every tool may target one device
DEVICE_PROP = {'type': 'string', 'description': 'Usually omit it: your own device. On a shared (team) box your devices are named '
                                                'after you (bob, bob-2, ... bob-16) and other names are refused; "auto" for up = '
                                                'the first free one of yours. On a single-user box: d1, d2, ... or any '
                                                '[0-9A-Za-z-] name; "auto" for up = the first free d1..d16.'}
for _t in TOOLS:
    _t[2]['properties']['device'] = DEVICE_PROP
# lean results: every tool answers with what the next decision needs; verbose = all of it
VERBOSE_PROP = {'type': 'boolean'}   # explained once, in INSTRUCTIONS: a description on each of 50 tools cost 3.6 KB (MEASURED)
for _t in TOOLS:
    _t[2]['properties']['verbose'] = VERBOSE_PROP
    if _t[0] not in READ_TOOLS:
        _t[2]['properties']['independent'] = {'type': 'boolean'}
        _t[2]['properties'].setdefault('force', {'type': 'boolean'})
# lab 4 DOGFOOD-1 #11: an agent passed its own laptop scratch path as record.dir; every path argument says whose disk it is
WHERE = ' (a path on the Frostline box, not the machine you are running on)'
PATH_ARGS = {'dir', 'file', 'target', 'xctestrun', 'junit', 'run', 'source', 'dest', 'secrets_file', 'out', 'plot', 'recording'}
for _t in TOOLS:
    for _k, _v in _t[2]['properties'].items():
        if _k in PATH_ARGS and _v.get('type') == 'string' and WHERE not in _v.get('description', ''):
            _v['description'] = (_v.get('description', '') + WHERE).strip()
[_t for _t in TOOLS if _t[0] == 'up'][0][2]['properties']['details'] = {
    'type': 'boolean', 'description': 'the full launch record (boot timings, mounts, receipts; a few KB) instead of the short result'}
# tooling lane r3: one call that works, for every tool. tools/list shows it at the end of the description; test_surface.py
# checks each against its schema and parses the command line it makes with the CLI's own parser.
EXAMPLES = {
    'up': {'app': 'MyApp', 'minutes': 60}, 'apps': {}, 'down': {}, 'relaunch': {'clear_state': True}, 'control': {'action': 'status'}, 'status': {},
    'screenshot': {}, 'tap': {'x': 201, 'y': 437}, 'tap_label': {'label': 'Sign in', 'wait': 5},
    'tap_text': {'text': 'Continue', 'wait': 5}, 'ocr': {}, 'swipe': {'x1': 200, 'y1': 700, 'x2': 200, 'y2': 200, 'ms': 300},
    'pinch': {'x': 201, 'y': 437, 'scale': 1.5},
    'multitouch': {'fingers': [[[0, 150, 400], [300, 100, 400]], [[0, 250, 400], [300, 300, 400]]]},
    'type': {'text': 'hello', 'into': 'Message', 'submit': 'return'}, 'hold': {'x': 105, 'y': 165, 'ms': '600ms'}, 'key': {'name': 'return'}, 'back': {},
    'rotate': {'orientation': 'landscape-left'}, 'appearance': {'style': 'dark'}, 'posture': {'state': 'half'}, 'ui_tree': {'compact': True},
    'find': {'label': 'Sign in', 'contains': True, 'wait': 5}, 'wait_stable': {'ms': 500, 'or_after': 5},
    'logs': {'source': 'native', 'tail': 40}, 'doctor': {}, 'test': {'target': '/home/me/test-products', 'junit': '/tmp/junit.xml'},
    'snapshot': {}, 'flow': {'file': '/home/me/login.yaml'}, 'devices': {}, 'double_tap': {'x': 201, 'y': 437},
    'restart_app': {}, 'record': {'action': 'run', 'seconds': 5, 'video': True}, 'add': {'source': '/home/me/MyApp.app'},
    'push_file': {'app': 'MyApp', 'source': '/home/me/photo.jpg', 'to': 'documents'},
    'wait_for': {'label': 'Loading', 'gone': True, 'timeout': 20},
    'expect': {'visible': ['Welcome'], 'timeout': 10, 'step': 'signed-in'}, 'report': {'out': '/tmp'},
    'cli': {'argv': ['find', 'General']}, 'run': {'script': 'print(d.rows("buttons"))'},
    'do': {'steps': [{'tool': 'tap_label', 'arguments': {'label': 'General'}},
                     {'tool': 'wait_for', 'arguments': {'label': 'About'}}]},
    'motion': {'action': 'start'}, 'strip': {'recording': '/tmp/take', 'every': 100}, 'explore': {'app': 'Wikipedia', 'out': '/tmp/explore-wikipedia', 'minutes': 10}, 'explore_diff': {'a': '/tmp/x3', 'b': '/tmp/x1', 'names': '3x,1x'}, 'help': {'verb': 'up'}, 'forward': {'action': 'ls'}, 'first_hour': {}, 'view_url': {},
    'skill': {'section': 'first'},
    'take': {'steps': [{'tool': 'tap_label', 'arguments': {'label': 'General'}}]},
}
for _n, _d, _s in TOOLS:   # a tool may carry its example at the end of its own description
    if _n not in EXAMPLES and ' Example: ' in _d:
        EXAMPLES[_n] = json.loads(_d.rsplit(' Example: ', 1)[1])
TOOLS = [(_n, _d if ' Example: ' in _d or _n not in EXAMPLES else '%s Example: %s' % (_d.rstrip(), json.dumps(EXAMPLES[_n])), _s)
         for _n, _d, _s in TOOLS]
if any(name == 'control' for name, _, _ in TOOLS):
    CORE_TOOLS = (*CORE_TOOLS, 'control')
DEFAULT_DEVICE = None
if '--device' in sys.argv[1:-1]:
    DEFAULT_DEVICE = sys.argv[sys.argv.index('--device') + 1]
# lab 4 t95: on a shared box the frostline command (the client, running as the member) makes the member's own MCP output folder
# /var/tmp/frostline-stage-UID/mcp (theirs, shared with the service user by ACL) and names it here
MEMBER_OUT = sys.argv[sys.argv.index('--member-out') + 1] if '--member-out' in sys.argv[1:-1] else None


def log(*a):
    print('frostline-mcp', *a, file=sys.stderr, flush=True)


class _Stdin(threading.local):
    """lab 4 L4-0233: bytes for the next CLI call's stdin (a member's secrets file, read through their stage). Per thread: a read answered
    on the read worker beside a running action must not take or clear the action's bytes."""
    def __init__(self):
        self.items = []

    def pop(self):
        return self.items.pop()

    def __bool__(self):
        return bool(self.items)

    def __setitem__(self, key, value):
        self.items[key] = value

    def __getitem__(self, key):
        return self.items[key]

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def __eq__(self, other):   # a list of bytes, as it always was
        return self.items == (other.items if isinstance(other, _Stdin) else other)

    __hash__ = None


STDIN = _Stdin()


def cli(args, binary=False, timeout=1800):
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', FROSTLINE_OUTPUT='json', FROSTLINE_JOURNAL_VIA='mcp')   # devx: the CLI's JSON contract, explicitly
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


def member():
    """lab 4 L4-0233: the member this server runs for on a shared box (None: an admin, the service user, a single-user box)"""
    import frostline_users as USERS
    who = USERS.caller()
    return who if who is not None and USERS.multi_user() and not USERS.is_admin(who) else None


def secrets_path(p):
    """lab 4 L4-0201: up's secrets come from a file on the Frostline box, never from a tool argument (tool arguments are logged by
    MCP clients). The path must be absolute, a regular file, and readable by its owner only (the CLI's 0600 fixture rule).
    lab 4 L4-0233 (#438 second review N7): for a member it must be their own file in their stage, private to them; it is read
    through a stage fd and handed to the CLI on stdin (--secrets -), as their shell's `frostline up --secrets FILE` does."""
    p = str(p)
    if p == '-' or not os.path.isabs(p):
        raise ValueError('secrets_file must be an absolute path on the Frostline box (not "-", not a value)')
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
        raise ValueError('secrets_file: no such file on the Frostline box')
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


def caller():
    """the account this server runs for (sudo's caller: a member, an admin, or anyone on a box without the users group), or None
    when it runs as the service user itself"""
    import frostline_users as USERS
    return USERS.caller()


def member_out():
    """lab 4 t95: the caller's own MCP output folder (MEMBER_OUT), once verified inside the caller's stage by fd; None for the
    service user or an older client that names none (then the state's own folders, as before). lab 4 DOGFOOD-1 #2: admins and
    callers on a box without the users group too: their recordings went to the service user's 700 state, which they cannot
    read (the agent reported success and `scp` of the path failed)."""
    who = member() or caller()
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
    if mo is None and caller() is not None:
        log('record: no output folder of the caller\'s own (an older client?): writing under the state, which they cannot read')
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
            raise ValueError('on this shared box a recording goes into your own folder on the box, not %s: omit dir (it goes '
                             'under %s) or give a plain name. The files there are yours to read and copy; record with '
                             'fetch=true to get a small video and the contact sheet back in the reply.'
                             % (d, os.path.join(mo or roots[0] + 'mcp', 'records')))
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
        return {'ok': False, 'error': 'not-running', 'message': 'frostline view is not running on the Frostline box',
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


DURATION = __import__('re').compile(r'\s*(?:(?:app|wall)\s*:\s*)?\d+(?:\.\d+)?\s*(?:ms|s)?\s*')


def duration(value):
    """lab 5 r5: a number, or a duration string (800ms, 1.5s, app:4s, wall:64s). Like numeric(): it can never be an option."""
    if isinstance(value, str) and not isinstance(value, bool) and DURATION.fullmatch(value):
        try:
            return numeric(value)
        except ValueError:
            return value.strip()
    return numeric(value)


def argv_for(name, a):
    if name in EXPECT_TOOLS and a.get('expect') is not None:
        a = flat_expect(a)
    checks = expect_flags(a) if name in EXPECT_TOOLS else []
    rows = ['--only=' + pos(a['only'], 'only')] if name in ROW_TOOLS and a.get('only') is not None else []
    if (name in SETTLE_TOOLS and (a.get('strict') or a.get('no_wait'))) or checks or rows:
        rest = {k: v for k, v in a.items() if k not in ('strict', 'no_wait', 'only') and not (name in EXPECT_TOOLS and k in EXPECT_ARGS)}
        argv = _argv_for(name, rest)
        flags = (['--strict'] if a.get('strict') else []) + (['--no-wait'] if a.get('no_wait') else []) + checks + rows
        # DOGFOOD-3 F2: tap_label and type end in `-- TEXT`; an option after that separator is text to the parser
        # ("unrecognized arguments: --strict"), so the two go before it
        k = argv.index('--') if '--' in argv else len(argv)
        return argv[:k] + flags + argv[k:]
    return _argv_for(name, a)


def point_args(a):
    if a.get('ref') is not None:
        if a.get('x') is not None or a.get('y') is not None:
            raise ValueError('provide x and y or a ref')
        return [pos(a['ref'], 'ref')]
    if a.get('x') is None or a.get('y') is None:
        raise ValueError('provide x and y or a ref')
    return [a['x'], a['y']]



def run_input(args):
    script = args.get('script')
    if not isinstance(script, str) or not script.strip():
        raise ValueError('run requires a non-empty script string')
    data = script.encode('utf-8')
    if len(data) > 65536:
        raise ValueError('script exceeds 64 KiB')
    argv = ['run', '-']
    flag(argv, 'timeout', args.get('timeout'))
    flag(argv, 'out-tokens', args.get('out_tokens'))
    flag(argv, 'wait', args.get('wait'))
    return argv, data


def _argv_for(name, a):
    a = dict(a)
    schema = next((schema for tool, _, schema in TOOLS if tool == name), {})
    for key, spec in schema.get('properties', {}).items():
        if key in a and spec.get('type') in ('number', 'integer'):
            a[key] = numeric(a[key])
        elif key in a and spec.get('type') == ['number', 'string']:
            a[key] = duration(a[key])
    if name == 'hold':
        for key in ('ms', 'move_ms', 'after_ms'):
            if key in a:
                a[key] = duration(a[key])
    if name == 'multitouch':
        a['fingers'] = [[[numeric(v) for v in sample] for sample in finger] for finger in a['fingers']]

    if name == 'control':
        return ['control', pos(a['action'], 'action')]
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
        flag(args, 'metro-url', a.get('metro_url'))
        for x in a.get('app_args') or []:   # r27 (DJ ask): the generic app-argument passthrough, '=' form so a leading
            if not isinstance(x, str):      # dash stays data
                raise ValueError('app_args entries are strings (one launch argument each)')
            args.append('--app-arg=' + x)
        flag(args, 'doctor', bool(a.get('doctor')))
        flag(args, 'framestats', bool(a.get('framestats')))   # tooling lane (audit row 8)
        flag(args, 'clear-state', bool(a.get('clear_state')))
        flag(args, 'keychain', bool(a.get('keychain')))
        flag(args, 'keep-keychain', bool(a.get('keep_keychain')))
        v = '+'.join(x for x in [a.get('variant') or '', 'swkbd' if a.get('software_keyboard') else ''] if x)
        flag(args, 'variant', v or None)
        for k in ('cpus', 'slots'):   # lab 4 L4-0100
            flag(args, k, a.get(k))
        if a.get('scale') is not None:   # lab 3 v132
            flag(args, 'scale', int(a['scale']))
        # lab 4 L4-0201: time scale, secrets by file path only, and the CI switches
        if a.get('time_scale') not in (None, 1):
            flag(args, 'time-scale', int(a['time_scale']))
        if a.get('secret_env') or a.get('secret_arg'):
            if not a.get('secrets_file'):
                raise ValueError('secret_env/secret_arg need secrets_file (a 0600 JSON file on the Frostline box)')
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
        flag(args, 'device-type', a.get('device_type'))   # device-sizes step 1
        flag(args, 'take-over-data', a.get('take_over_data'))
        flag(args, 'from', a.get('from'))
        flag(args, 'timezone', a.get('timezone'))   # lab 5 r11
        return args
    if name == 'double_tap':
        args = ['double-tap'] + point_args(a)
        flag(args, 'hold', a.get('hold_ms'))
        flag(args, 'gap', a.get('gap_ms'))
        return args
    if name == 'restart_app':
        args = ['restart-app']
        flag(args, 'timeout', a.get('timeout'))
        return args
    if name == 'take':
        import shlex
        args = ['take', pos(record_dir(a.get('dir')), 'dir')]
        if a.get('steps') is not None:
            plan = step_plan(a['steps'], DEFAULT_DEVICE)
            for action, expectation in plan:   # a step's expect is its own command line right after it
                args += ['--step', shlex.join(str(x) for x in action)]
                if expectation is not None:
                    args += ['--step', shlex.join(str(x) for x in expectation)]
        flag(args, 'flow', a.get('flow'))
        for key in ('until_still', 'max_s', 'tail', 'tiles', 'fps', 'scale'):
            flag(args, key.replace('_', '-'), a.get(key))
        for key in ('video', 'native', 'map'):
            flag(args, key, bool(a.get(key)))
        for element in a.get('motion') or ():
            flag(args, 'motion', element)
        for check in a.get('assert') or ():
            flag(args, 'assert', check)
        return args
    if name == 'record':
        act = a.get('action') or 'run'
        if act not in ('run', 'start', 'stop', 'status', 'fetch'):
            raise ValueError('record action is run, start, stop, status or fetch')
        d = a.get('dir')
        if act in ('status', 'fetch'):
            if not d:
                raise ValueError('record %s needs the dir the recording returned' % act)
            return ['record', pos(record_dir(d), 'dir'), '--status']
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
        if a.get('scale') is not None:
            if str(a['scale']) not in ('native', '1', '2', '3'):
                raise ValueError('record scale is native, 1, 2 or 3')
            flag(args, 'scale', str(a['scale']))
        for k in ('video', 'raw', 'native', 'strip', 'motion'):
            flag(args, k, bool(a.get(k)))
        if a.get('video_format') is not None:
            if a['video_format'] not in ('mkv', 'mp4'):
                raise ValueError('record video_format is mkv or mp4')
            flag(args, 'video-format', a['video_format'])
        flag(args, 'trim-idle', a.get('trim_idle'))
        for k in ('quality', 'fps', 'every'):
            flag(args, k, a.get(k))
        flag(args, 'start-on-motion', bool(a.get('start_on_motion')))   # lab 5 r6
        flag(args, 'motion-timeout', a.get('motion_timeout'))
        flag(args, 'min-frames', a.get('min_frames'))
        flag(args, 'quiet', True)   # the server reads DIR/live.json (action status), not stderr
        return args
    if name == 'add':
        source = pos(a['source'], 'source')
        alias = a.get('name')
        if alias is not None and not isinstance(alias, str):
            raise ValueError('name must be an app alias or MEMBER/ALIAS')
        if alias is None and Path(source).suffix == '.app':
            alias = Path(source).stem
        if alias is not None and (problem := USERS.app_name_error(alias)):
            raise ValueError(problem)
        args = ['add', source]
        flag(args, 'name', a.get('name'))
        flag(args, 'no-warm', bool(a.get('no_warm')))
        flag(args, 'metro-url', a.get('metro_url'))
        flag(args, 'no-metro', bool(a.get('no_metro')))
        flag(args, 'force', bool(a.get('force')))
        return args
    if name == 'push_file':
        if a['source'] == '-':
            raise ValueError('push_file source is a path on the Frostline box (stdin is not available over MCP)')
        args = ['push-file', pos(a['app'], 'app'), pos(a['source'], 'source')] + ([pos(a['dest'], 'dest')] if a.get('dest') else [])
        flag(args, 'to', a.get('to'))
        return args
    if name == 'expect':   # lab 5 r5
        args = ['expect']
        for key in ('visible', 'gone', 'pixel'):
            for label in a.get(key) or []:
                args.append('--%s=%s' % (key, label))   # one argv word: a label can never be read as an option
        for key in ('change', 'navigated', 'contains'):
            flag(args, key, bool(a.get(key)))
        flag(args, 'timeout', a.get('timeout'))
        if a.get('step'):
            args.append('--step=%s' % a['step'])
        return args
    if name == 'wait_for':
        args = ['wait-for']
        flag(args, 'gone', bool(a.get('gone')))
        flag(args, 'contains', bool(a.get('contains')))
        for label in a.get('fail_if') or []:
            args.append('--fail-if=%s' % label)   # one argv word: a label can never be read as an option
        flag(args, 'ignore-alerts', bool(a.get('ignore_alerts')))
        flag(args, 'new', bool(a.get('new')))
        flag(args, 'appear-within', a.get('appear_within'))
        flag(args, 'still-for', a.get('still_for'))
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
    if name == 'explore':
        args = ['explore', pos(a['app'], 'app'), '--quiet-progress']
        for k, f in (('out', 'out'), ('screens', 'screens'), ('minutes', 'minutes'), ('per_screen', 'per-screen'), ('scale', 'scale'),
                     ('skip', 'skip'), ('only', 'only'), ('alerts', 'alerts'), ('sign_in_flow', 'sign-in-flow'),
                     ('signed_in', 'signed-in')):
            flag(args, f, a.get(k))
        if a.get('sign_in_env'):
            flag(args, 'sign-in-env', secrets_path(a['sign_in_env']))
        if a.get('clear_state'):
            args.append('--clear-state')
        return args
    if name == 'explore_diff':
        args = ['explore', 'diff', pos(a['a'], 'a'), pos(a['b'], 'b')]
        flag(args, 'names', a.get('names'))
        flag(args, 'out', a.get('out'))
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
        if a.get('locate') is not None:
            if any(a.get(key) is not None for key in ('x', 'y', 'ref')):
                raise ValueError('provide coordinates, a ref or locate')
            args = ['tap', '--locate=' + a['locate']]
        else:
            args = ['tap'] + point_args(a)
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
        flag(args, 'scroll', a.get('scroll'))
        flag(args, 'scroll-dir', a.get('scroll_dir'))
        return tail(args, a['label'])
    if name == 'swipe':
        return ['swipe', a['x1'], a['y1'], a['x2'], a['y2'], a.get('ms', 300)]
    if name == 'pinch':
        point = point_args(a)
        args = (['pinch', a['scale'], '--ref', point[0], '--duration', a.get('ms', 600)]
                if len(point) == 1 else ['pinch', *point, a['scale'], a.get('ms', 600)])
        flag(args, 'distance', a.get('distance'))
        flag(args, 'angle', a.get('angle'))
        return args
    if name == 'multitouch':
        STDIN[:] = [dumps({'fingers': a['fingers'], 'frame_ms': a.get('frame_ms', 16)}).encode()]
        return ['multitouch', '-']
    if name == 'type':
        args = ['type']
        flag(args, 'via', a.get('via'))
        flag(args, 'locate', a.get('locate'))
        flag(args, 'into', a.get('into'))
        flag(args, 'submit', a.get('submit'))
        flag(args, 'index', a.get('index'))
        flag(args, 'replace', bool(a.get('replace')))
        return tail(args, a['text'])
    if name == 'hold':
        args = ['hold'] + point_args(a)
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
    if name == 'appearance':   # lab 2 t134
        if a['style'] not in ('light', 'dark'):
            raise ValueError('style is light or dark')
        args = ['appearance', a['style']]
        flag(args, 'wait', a.get('wait'))
        return args
    if name == 'posture':   # lab 3 v190
        if a['state'] not in ('closed', 'half', 'open'):
            raise ValueError('state is closed, half or open')
        args = ['posture', a['state']]
        flag(args, 'wait', a.get('wait'))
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
        flag(args, 'hit', bool(a.get('hit')))   # lab 2 t143: the CLI's --hit (lab 5's crawler, the census)
        return args
    if name == 'wait_stable':
        args = ['wait-stable', a.get('ms', 1000)]
        flag(args, 'timeout', a.get('timeout'))
        flag(args, 'or-after', a.get('or_after'))
        for k in ('region', 'ignore'):
            for r in a.get(k) or ():
                flag(args, k, r)
        flag(args, 'allow-moving', a.get('allow_moving'))
        flag(args, 'whole', bool(a.get('whole')))
        return args
    if name == 'logs':
        args = ['logs']
        src = a.get('source', 'js')
        if src == 'service' or a.get('service'):
            flag(args, 'service', a.get('service') or 'list')
        else:
            flag(args, {'js': 'js', 'native': 'native', 'app_stdout': 'app-stdout', 'launcher': 'launcher'}[src], True)
        for k in ('since', 'tail', 'grep', 'cursor', 'level', 'run'):
            flag(args, k, a.get(k))
        flag(args, 'all', bool(a.get('all')))
        return args
    if name == 'gc_plan':   # tooling lane (audit row 12): never --yes from a tool call
        args = ['gc', '--dry-run']
        flag(args, 'older-than', a.get('older_than'))
        flag(args, 'keep', a.get('keep'))
        flag(args, 'free-to', a.get('free_to'))
        return args
    if name == 'ps':   # tooling lane (audit row 7)
        return ['ps']
    if name == 'forward':   # lab 5 r16: the box end only lists; the laptop client's MCP proxy answers add and rm itself
        act = a.get('action') or 'ls'
        if act not in ('ls', 'address'):
            raise ValueError('forward %s runs on your laptop, and this server runs on the box: start it through the laptop client '
                             '(frostline mcp --context NAME) or run `frostline forward ...` in a shell on the laptop' % act)
        return ['forward', act]
    if name == 'stats':   # tooling lane (audit row 8)
        secs = numeric(a.get('seconds', 5))
        if not 0.2 <= secs <= 120:
            raise ValueError('seconds takes 0.2 to 120')
        return ['stats', '--seconds', '%g' % secs]
    if name == 'down_all':
        args = ['down', '--all', '--wait']
        flag(args, 'timeout', a.get('timeout'))
        return args
    if name == 'wait':   # tooling lane (audit row 3)
        args = ['wait']
        flag(args, 'timeout', a.get('timeout'))
        flag(args, 'hold', a.get('hold'))
        return args + ['--for', pos(a['condition'], 'condition')] + ([pos(a['arg'], 'arg')] if a.get('arg') else [])
    if name == 'run_show':   # tooling lane (audit row 1)
        return ['run', 'show'] + ([pos(a['run'], 'run')] if a.get('run') else [])
    if name == 'run_list':
        args = ['run', 'list']
        flag(args, 'limit', a.get('limit'))
        flag(args, 'all', bool(a.get('all')))
        return args
    if name == 'doctor':
        if a.get('host'):   # tooling lane (audit rows 12, 15)
            return ['doctor', '--host']
        args = ['doctor'] + (['--bisect'] if a.get('bisect') else []) + ([pos(a['run'], 'run')] if a.get('run') else [])
        flag(args, 'last', bool(a.get('last')))
        return args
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
        same_path = a.get('same_path', [])
        if not isinstance(same_path, list) or any(not isinstance(path, str) or not path for path in same_path):
            raise ValueError('same_path must be a list of HOST or HOST=GUEST strings')
        for path in same_path:
            flag(args, 'same-path', path)
        flag(args, 'device-type', a.get('device_type'))
        return args
    if name == 'flow':
        if a.get('recipe'):
            if a.get('yaml') or a.get('file'):
                raise ValueError('flow takes one of recipe, yaml or file')
            args = ['recipe', pos(a['recipe'], 'recipe')]
            if a.get('app') is not None:   # the same selector as the flow below (an added app's name, "settings" or a .app path)
                if not isinstance(a['app'], str) or not a['app'].strip():
                    raise ValueError('app is an added app\'s name, "settings" or a .app path')
                flag(args, 'app', a['app'])
            flag(args, 'env-file', a.get('env_file'))
            for k, v in sorted((a.get('env') or {}).items()):
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', str(k)) or not isinstance(v, str):
                    raise ValueError('env is a NAME -> text object')
                args += ['-e', '%s=%s' % (k, v)]
            flag(args, 'dry-run', bool(a.get('dry_run')))
            return args
        if bool(a.get('yaml')) == bool(a.get('file')):
            raise ValueError('flow needs exactly one of recipe, yaml or file')
        path = a.get('file')
        if a.get('yaml'):
            d = area() / 'mcp-flows'
            d.mkdir(parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix=time.strftime('flow-%Y%m%dT%H%M%S-', time.gmtime()), suffix='.yaml', dir=str(d))
            with os.fdopen(fd, 'w') as f:
                f.write(a['yaml'])
        args = ['flow', pos(path, 'file')]
        flag(args, 'env-file', a.get('env_file'))
        for k, v in sorted((a.get('env') or {}).items()):
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', str(k)) or not isinstance(v, str):
                raise ValueError('env is a NAME -> text object')
            args += ['-e', '%s=%s' % (k, v)]
        flag(args, 'dry-run', bool(a.get('dry_run')))
        if a.get('app') is not None:   # the CLI's own selector: cold launch needs it on an idle device (DOGFOOD-4: a 21.9 s detour through `up`)
            if not isinstance(a['app'], str) or not a['app'].strip():
                raise ValueError('app is an added app\'s name, "settings" or a .app path')
            flag(args, 'app', a['app'])
        flag(args, 'live', bool(a.get('live')))
        return args
    if name == 'look':   # agent-loop lane: only a look with diff or save_baseline is built here (the member process runs it as you)
        args = ['look']
        if a.get('labels') is not None:
            flag(args, 'labels', numeric(a['labels']))
        flag(args, 'all-labels', bool(a.get('all_labels')))
        flag(args, 'diff', a.get('diff'))
        for m in a.get('mask') or []:
            flag(args, 'mask', m)
        flag(args, 'save-baseline', a.get('save_baseline'))
        flag(args, 'only', a.get('only'))
        return args
    if name == 'first_hour':   # tooling lane (audit row 14): the path an agent takes before it has read anything
        return ['help', 'first-hour', '--json']
    if name == 'run':
        args, script = run_input(a)
        STDIN[:] = [script]
        return args
    if name == 'help':   # tooling lane (audit row 14)
        return ['help', '--json'] + ([pos(a['verb'], 'verb')] if a.get('verb') else [])
    raise ValueError('unknown tool ' + name)


def call_tool(name, a):
    import frostline_errors as ERR
    t0, u0 = time.monotonic(), time.time()
    result = finish_tool_result(name, a, _call_tool(name, a))
    if ERR.journal_path() and not os.environ.get(ERR.JOURNAL_VIA_ENV):   # direction rule 8: one line per call, written here unless the member's own process wrote it
        try:
            blocks = result.get('content') or ()
            text = next((b.get('text') for b in blocks if b.get('type') == 'text'), '') or ''
            try:
                record = json.loads(text.splitlines()[-1]) if text else {}
            except (ValueError, IndexError):
                record = {}
            if isinstance(record, dict) and 'ok' not in record:
                record = dict(record, ok=not result.get('isError'))
            if result.get('isError') and isinstance(record, dict) and record.get('ok') is not False:
                record = dict(record, ok=False)
            ERR.journal_write(ERR.journal_entry(name, 'mcp', t0, u0, (time.monotonic() - t0) * 1000.0, record,
                                                result_bytes=sum(len((b.get('text') or b.get('data') or '').encode()) for b in blocks),
                                                images=sum(1 for b in blocks if b.get('type') == 'image'), device=(a or {}).get('device')))
        except Exception:   # noqa: BLE001 - a journal never fails a call
            pass
    return result


def _numeric_text(v):   # the server's numeric() reads "100" as 100, so the check does too
    try:
        return isinstance(v, str) and __import__('math').isfinite(float(v))
    except ValueError:
        return False


_JSON_KINDS = {'string': lambda v: isinstance(v, str), 'boolean': lambda v: isinstance(v, bool),
               'integer': lambda v: (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())
               or (_numeric_text(v) and float(v).is_integer()),
               'number': lambda v: (isinstance(v, (int, float)) and not isinstance(v, bool)) or _numeric_text(v),
               'array': lambda v: isinstance(v, list), 'object': lambda v: isinstance(v, dict), 'null': lambda v: v is None}
_KIND_WORD = {'integer': 'a whole number', 'number': 'a number', 'string': 'text', 'boolean': 'true or false', 'array': 'a list', 'object': 'an object'}


def _kind_problem(path, value, spec):
    """the first way VALUE breaks SPEC (the subset of JSON Schema the tool schemas use: type, enum, items), or None"""
    kinds = spec.get('type')
    kinds = [kinds] if isinstance(kinds, str) else list(kinds or ())
    if kinds and not any(_JSON_KINDS.get(k, lambda v: True)(value) for k in kinds):
        return '%s must be %s, not %s' % (path, ' or '.join(_KIND_WORD.get(k, k) for k in kinds), json.dumps(value)[:60])
    if 'enum' in spec and value not in spec['enum']:
        return '%s must be one of %s, not %s' % (path, ', '.join(json.dumps(v) for v in spec['enum']), json.dumps(value)[:60])
    if isinstance(value, list) and isinstance(spec.get('items'), dict):
        for i, item in enumerate(value[:50]):
            if problem := _kind_problem('%s[%d]' % (path, i), item, spec['items']):
                return problem
    return None


def argument_problem(name, a):
    """r25 T4 (eval contract suite): every tool schema says additionalProperties false and types each argument; the server took anything
    and dropped what it did not know (`contians` became an exact match, a mistyped timeout the default, and the call said ok).
    The check is against the full schema, not the shorter list the core mode shows. Returns the sentence of a refused call, or None."""
    schema = next((s for n, _, s in TOOLS if n == name), None)
    props = (schema or {}).get('properties')
    if props is None or not isinstance(a, dict):
        return None
    unknown = sorted(str(k) for k in a if k not in props and k not in ('device', 'verbose', 'independent', 'force'))
    if unknown:
        if any(k in ('_meta', 'inputResponses', 'requestState') for k in unknown):   # protocol fields put inside the tool's own arguments
            return '%s: %s is a protocol field: it goes in the request params beside "arguments", not inside it' % (
                name, ', '.join(repr(k) for k in unknown if k in ('_meta', 'inputResponses', 'requestState')))
        names = sorted(k for k in props if k not in ('device', 'verbose', 'independent', 'force'))
        close = difflib.get_close_matches(unknown[0], props, n=1)
        return '%s takes no argument %s%s; its arguments: %s' % (
            name, ', '.join(repr(k) for k in unknown), ' (did you mean %r?)' % close[0] if close else '', ', '.join(names[:30]) or '(none)')
    for key, value in a.items():
        if key in props and (problem := _kind_problem('%s.%s' % (name, key), value, props[key])):
            return problem
    return None


def _call_tool(name, a):
    known = {t[0] for t in TOOLS}
    if name not in known:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'unknown tool %s' % name})}], 'isError': True}
    if problem := argument_problem(name, a):
        return error_result('usage', message=problem, next={'tool': 'help', 'arguments': {'verb': name.replace('_', '-')}})
    a = dict(a)
    a.pop('independent', None)
    STDIN[:] = []
    verbose = bool(a.pop('verbose', False))   # L1: the full record instead of the lean one
    dev = a.pop('device', None) or DEFAULT_DEVICE   # lab 4 L4-0097
    if problem := USERS.device_name_error(dev, allow_auto=name != 'add'):
        return error_result('usage', message=problem, next={'tool': 'help', 'arguments': {'verb': name.replace('_', '-')}})
    pre = ['--device', dev] if dev else []
    try:
        then = a.pop('then', None)
        if then is not None:
            if name not in THEN_LOOK_TOOLS or then != 'look':
                raise ValueError('then must be "look" on an action that supports it')
            if a.get('no_wait'):
                raise ValueError('then: "look" waits for the screen; omit no_wait')
        if name == 'screenshot':
            extra = ['--native'] if a.get('native') else []
            if a.get('scale') is not None:
                if a['scale'] not in (1, 2, 3) or isinstance(a['scale'], bool):
                    raise ValueError('screenshot scale is 1, 2 or 3 (with native: true)')
                extra += ['--native', '--scale', str(a['scale'])] if not extra else ['--scale', str(a['scale'])]
            code, png, meta = cli(pre + ['screenshot', '-'] + extra, binary=True, timeout=60)
            if code == 0 and png.startswith(b'\x89PNG'):
                fitted, note = PIC.fit_png(png)
                blocks = [PIC.image_block(fitted)] if fitted else []
                if not fitted:
                    note['next'] = 'screenshot with native false (the 1x picture is small), or look'
                return {'content': PIC.with_note(blocks + [{'type': 'text', 'text': meta}], [note])}
            return {'content': [{'type': 'text', 'text': meta or png.decode('utf-8', 'replace')[-2000:]}], 'isError': True}
        if name == 'help' and a.get('schema'):
            r = result_schema(a.get('verb'))
            return {'content': [{'type': 'text', 'text': dumps(r)}]}
        if name == 'logs' and a.get('page') is not None:
            r = resume_logs(pre, a)
            return {'content': [{'type': 'text', 'text': dumps(r)}], 'isError': not r['ok']}
        if name == 'cli':
            argv = passthrough_argv(a.get('argv'))
            code, out, err = cli(pre + argv, timeout=1800)
            text = shape_result(argv[0].replace('-', '_'), dict(a, verbose=verbose, device=dev),
                                out or err[-2000:] or dumps({'ok': code == 0, 'exit': code}), code)
            return {'content': [{'type': 'text', 'text': text}], 'isError': code != 0}
        if name == 'do':
            steps = a.get('steps')
            only = check_only(a.get('only'))
            if uses_flow_steps(steps):
                r = run_inline_flow(pre, steps, only=only) if only else run_inline_flow(pre, steps)
            else:
                r = run_steps(pre, steps, only=only) if only else run_steps(pre, steps)
            if not r.get('ok') and r.get('error') == 'unsupported':   # a step the flow runner does not know: say what a valid one looks like
                r['valid_step'] = json.loads(DO_STEP_EXAMPLE)
                r['message'] = '%s. A tool step is %s (tools: %s); other steps are Maestro commands.' % (
                    str(r.get('message') or 'unsupported step').rstrip('.'), DO_STEP_EXAMPLE, ', '.join(THEN_LOOK_TOOLS))
            format_next(r, dev)
            return {'content': [{'type': 'text', 'text': dumps(r)}], 'isError': not r['ok']}
        if name == 'look':
            return call_look(pre, a, verbose)
        if name == 'skill':
            r = skill_text(a.get('section'))
            return {'content': [{'type': 'text', 'text': r.pop('text', '') or json.dumps(r)}], 'isError': not r.get('ok')}
        if name == 'view_url':
            r = view_url()
            return {'content': [{'type': 'text', 'text': json.dumps(r)}], 'isError': not r.get('ok')}
        args = ['devices', 'types'] if (name == 'devices' and a.get('types')) else (['devices', '--all'] if name == 'devices' else argv_for(name, a))
        if verbose and name in ('tap_label', 'wait_for'):
            args.insert(0, '--verbose')
        timeout = 4 * 3600 if name == 'test' else 1800
        if name == 'wait':
            import math
            seconds = float(a.get('timeout', 300))
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError('timeout must be a finite number of seconds, 0 or greater')
            timeout = seconds + 5  # CLI owns the wait budget. Allow time for its structured result.
        code, out, err = cli(pre + args, timeout=timeout)
        if then == 'look' and code == 0:
            return then_look(pre, out, mcp_output=True)
    except KeyError as e:   # DOGFOOD-2: `KeyError('x1')` told an agent nothing
        req = [k for k in (next((sc for n, _d, sc in TOOLS if n == name), {}) or {}).get('required', ())]
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'usage', 'message': '%s needs the argument %s'
                                                                 % (name, e.args[0] if e.args else '?'), 'required': req,
                                                                 'next': 'tools/list has %s\'s arguments' % name})}], 'isError': True}
    except (ValueError, TypeError) as e:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'usage', 'message': usage_message(name, e),
                                                                 'next': {'tool': 'help', 'arguments': {'verb': name.replace('_', '-')}}})}],
                'isError': True}
    except subprocess.TimeoutExpired:
        return {'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'timeout', 'message': 'CLI call timed out'})}],
                'isError': True}
    if name in ('up', 'test') and out and 'frostline: launching uncached (' in err:
        warnings = list(dict.fromkeys(line for line in err.splitlines() if line.startswith('frostline: launching uncached (')))
        lines = out.splitlines()
        try:
            record = json.loads(lines[-1])
            record['warnings'] = list(dict.fromkeys(record.get('warnings', []) + warnings))
            lines[-1] = dumps(record)
            out = '\n'.join(lines)
        except (IndexError, TypeError, ValueError):
            pass
    text = out or err[-2000:] or json.dumps({'ok': code == 0, 'exit': code})
    if name == 'first_hour' and code == 0:
        guide = json.loads(text)
        for step in guide['steps']:
            if step['tool'] == 'look':
                step['ok_when'] += '. Use image: true for a picture; sparse labels attach it automatically.'
        text = dumps(guide)
    if name == 'help' and code == 0:
        text = help_for_mcp(dict(a, verbose=verbose), text)   # DOGFOOD-2 N1: the help an MCP agent reads names the arguments MCP takes
    log_source = None
    if name == 'logs' and not code:
        try:
            log_result = json.loads(text)
            log_source = log_result.pop('read_source', None)
            text = dumps(log_result)
        except (ValueError, AttributeError):
            pass
    text = shape_result(name, dict(a, verbose=verbose, device=dev), text, code)   # DOGFOOD-1 #11 / #18; L1: lean unless verbose
    if name == 'logs' and not code and not verbose:
        text = start_logs(pre, text, log_source)
    res = {'content': [{'type': 'text', 'text': text}], 'isError': code != 0}
    if code != 0:   # lab 5 r9: an unmet expectation's screenshot is part of the answer, not a path in the service user's state
        res['content'][0]['text'], blocks = expect_evidence(text)
        res['content'][:0] = blocks
    if code == 0 and name in ('strip', 'motion', 'take'):   # lab 4 L4-0201: the contact sheet / curve plot as an image block
        shown = []
        png = image_path(name, a, out)
        if png:
            fitted, note = PIC.fit_png(png)
            shown.append(note)
            if fitted:
                res['content'].insert(0, PIC.image_block(fitted))
        if name == 'take':   # the change map, when asked for, is the second picture
            png = image_path('take_map', a, out)
            if png:
                fitted, note = PIC.fit_png(png)
                shown.append(note)
                if fitted:
                    res['content'].insert(1 if res['content'] and res['content'][0].get('type') == 'image' else 0, PIC.image_block(fitted))
        res['content'] = PIC.with_note(res['content'], shown)
    if code == 0 and name == 'record' and (a.get('action') or 'run') == 'start':
        res['content'][0]['text'] = mcp_stop_hint(text)   # DOGFOOD-1 #1: the way to stop, as this tool (not a shell command)
    if code == 0 and name == 'record':
        action = a.get('action') or 'run'
        if action == 'fetch':
            blocks = record_fetch(out, finished_only=True)
            if not blocks:
                result = {'ok': False, 'error': 'recording-not-ready', 'message': 'No completed video or contact sheet is available.',
                          'next': 'call record with action status and the same dir, or record a take with video or strip'}
                res = {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': True}
            else:
                res['content'][:0] = blocks
        elif a.get('fetch') and action in ('run', 'stop'):
            res['content'][:0] = record_fetch(out)   # lab 4 DOGFOOD-1 #2: the deliverable itself, not only a path on the box
    return res


# Local passthrough invokes the installed CLI as its authenticated OS caller.
# Scoped HTTP validates its own device and argument policy before forwarding.
PASSTHROUGH_VERBS = frozenset((
    'add appearance apps audio back bench capture control data devices doctor double-tap down expect find '
    'dev flow gc help hold job key logs look ls-prep locate motion multitouch ocr pinch prewarm project ps push-file recipe record '
    'relaunch remove report restart-app rotate run screenshot selftest skill snapshot stats status strip svc '
    'swipe take tap tap-label test trust type ui-tree up use version wait wait-for wait-home wait-stable '
).split())


def passthrough_argv(argv):
    if not isinstance(argv, list) or not 1 <= len(argv) <= 100 or any(
            not isinstance(arg, str) or '\0' in arg or len(arg) > 4096 for arg in argv):
        raise ValueError('argv must be a nonempty list of strings')
    if argv[0] not in PASSTHROUGH_VERBS:
        raise ValueError('cli takes a Frostline verb first, then its options: %r is not a verb it runs. For a verb\'s options call the help tool '
                         '(verb: "up", ...); to see the verbs, call help with no argument. Verbs include: look, tap, type, up, down, record, '
                         'logs, doctor, report, wait, flow' % argv[0])
    if argv[0] == 'flow' and '-' in argv[1:]:   # S2: no stdin through cli; the steps go to do
        raise ValueError('flow reads a file on the Frostline machine, not standard input: run steps you have in hand with the do tool '
                         '(Maestro steps such as {"tapOn": "Continue"}) or the flow tool with yaml')
    if any(arg == '--device' or arg.startswith('--device=') for arg in argv):
        raise ValueError('pass the device as the device field')
    return argv


def next_call(hint):
    if not isinstance(hint, str) or not hint.startswith('frostline '):
        return None
    command = hint.split('   ', 1)[0].split(', or ', 1)[0].split(' (', 1)[0]
    try:
        words = shlex.split(command)[1:]
    except ValueError:
        words = []
    if words in (['status'], ['look'], ['screenshot']):
        return {'tool': 'look', 'arguments': {'image': True}} if words == ['screenshot'] else {
            'tool': words[0], 'arguments': {}}
    if TOOLS_MODE == 'all' and words in (['doctor'], ['doctor', '--last']):
        return {'tool': 'doctor', 'arguments': {'last': True} if len(words) == 2 else {}}
    if len(words) == 2 and words[0] == 'help' and not words[1].startswith('-'):
        return {'tool': 'help', 'arguments': {'verb': words[1]}}
    if words and words[0] == 'add':
        return {'tool': 'add', 'arguments': {'source': words[1]}} if len(words) == 2 and words[1].startswith('/') else {
            'tool': 'help', 'arguments': {'verb': 'add'}}
    try:
        if any(word in ('...', '|', ';', '&&', '||', '<', '>') or (word.isupper() and word.isalpha()) for word in words):
            raise ValueError('example command')
        return {'tool': 'cli', 'arguments': {'argv': passthrough_argv(words)}}
    except ValueError:
        return {'tool': 'help', 'arguments': {'verb': words[0]} if words else {}}


def format_next(record, device=None):
    if record.get('error') == 'human-has-control':
        if not any(name == 'control' for name, _, _ in TOOLS):
            return
        following = {'tool': 'control', 'arguments': {'action': 'take'}}
    else:
        following = next_call(record.get('next'))
    if following:
        if device and device != 'auto':
            following['arguments']['device'] = device
        record['next'] = following


def finish_tool_result(name, args, result):
    """Give every MCP tool response one callable follow-up, including binary and non-JSON outputs."""
    content = result.setdefault('content', [])
    device = args.get('device') or DEFAULT_DEVICE
    if not isinstance(device, str) or USERS.device_name_error(device) or device == 'auto':
        device = None
    block = next((item for item in reversed(content) if item.get('type') == 'text'), None)
    lines = block['text'].rstrip('\n').split('\n') if block else []
    try:
        record = json.loads(lines[-1])
    except (ValueError, IndexError):
        record = None
    failed = bool(result.get('isError')) or (isinstance(record, dict) and record.get('ok') is False)
    if not isinstance(record, dict):
        record = {'ok': not failed}
        block = {'type': 'text'}
        content.append(block)
        lines = ['']
    format_next(record, device)
    following = record.get('next')
    tools = CORE_TOOLS if TOOLS_MODE != 'all' else {tool for tool, _, _ in TOOLS}
    if not (isinstance(following, dict) and isinstance(following.get('tool'), str)
            and following['tool'] in tools and isinstance(following.get('arguments'), dict)):
        if isinstance(following, str) and failed:
            record['next_note'] = following
        if name == 'record' and not failed and record.get('out') and (args or {}).get('action') == 'start':
            tool, call = ('record', {'action': 'stop', 'dir': record['out']}) if 'record' in tools else (
                'cli', {'argv': ['record', '--stop', record['out']]})
        elif name == 'logs' and record.get('more'):
            tool, call = 'logs', {'page': record['more']}
        elif failed and str(record.get('error', '')).startswith(('usage', 'unknown tool')):
            verb = name.replace('_', '-') if name in tools and name not in ('help', 'cli') else None
            tool, call = 'help', {'verb': verb} if verb else {}
        elif name == 'down' or (failed and record.get('error') in ('gone', 'no-session', 'not-ready')):
            tool, call = 'status', {}
        elif not failed and name == 'status' and record.get('state') != 'ready':
            tool, call = 'help', {'verb': 'up'}
        elif name == 'look' and not failed:
            tool, call = 'help', {'verb': 'do'}
        elif name == 'help' and not failed:
            tool, call = 'status', {}
        else:
            tool, call = 'look', {}
        if device:
            call['device'] = device
        record['next'] = {'tool': tool, 'arguments': call}
    elif device and 'device' not in following['arguments']:
        following['arguments']['device'] = device
    lines[-1] = dumps(record)
    block['text'] = '\n'.join(lines)
    return result


DO_STEP_EXAMPLE = '{"tool": "tap_label", "arguments": {"label": "General"}, "expect": {"visible": ["About"]}}'
DO_PRIMARY_ARG = {'tap_label': 'label', 'type': 'text', 'key': 'name', 'wait_for': 'label'}   # the one argument a bare value stands for


def normalize_do_step(step):
    """The shapes an agent writes for a step, as the {tool, arguments, expect} step do runs (eval run 1, S3: seven runs sent
    {"tap_label": "Username"} or "tap-label X" and were told only the Maestro command list). {tool: arguments} with the tool name as the
    key, a bare value for the tool's one main argument, and a CLI-style string are accepted; anything else is returned unchanged."""
    tools = set(DO_TOOLS)
    if isinstance(step, str):
        import shlex
        try:
            words = shlex.split(step)
        except ValueError:
            return step
        name = words[0].replace('-', '_') if words else ''
        rest = words[1:]
        if name not in tools:
            return step
        if name in DO_PRIMARY_ARG and len(rest) >= 1:
            return {'tool': name, 'arguments': {DO_PRIMARY_ARG[name]: ' '.join(rest)}}
        if name == 'tap' and len(rest) == 2:
            try:
                return {'tool': 'tap', 'arguments': {'x': float(rest[0]), 'y': float(rest[1])}}
            except ValueError:
                return step
        if name == 'back' and not rest:
            return {'tool': 'back', 'arguments': {}}
        return step
    if not isinstance(step, dict) or 'tool' in step:
        return step
    keys = [k for k in step if k != 'expect']
    if len(keys) != 1 or keys[0].replace('-', '_') not in tools:
        return step
    name, value = keys[0].replace('-', '_'), step[keys[0]]
    if isinstance(value, dict):
        arguments = dict(value)
    elif name in DO_PRIMARY_ARG and isinstance(value, (str, int, float)) and not isinstance(value, bool):
        arguments = {DO_PRIMARY_ARG[name]: value}
    elif name == 'back' and value in (None, True, {}):
        arguments = {}
    else:
        return step
    out = {'tool': name, 'arguments': arguments}
    if 'expect' in step:
        out['expect'] = step['expect']
    return out


def uses_flow_steps(steps):
    if not isinstance(steps, list) or not 1 <= len(steps) <= DO_STEPS['maxItems']:
        raise ValueError('do needs between 1 and 20 steps')
    steps[:] = [normalize_do_step(step) for step in steps]
    native = [isinstance(step, dict) and 'tool' in step for step in steps]
    if any(native) and not all(native):
        raise ValueError('use tool steps or Maestro steps for a sequence, not both. A tool step is %s' % DO_STEP_EXAMPLE)
    return not any(native)


def check_only(only):
    if only is not None and only not in ('buttons', 'fields', 'text', 'all'):
        raise ValueError('only must be buttons, fields, text or all')
    return only


def screen_args(only):
    return ['look', '--only=' + only] if only else ['look']


def run_inline_flow(pre, steps, *, only=None):
    body = dumps({'steps': steps}).encode()
    if len(body) > 1 << 20:
        raise ValueError('do reads at most 1 MiB of JSON')
    STDIN[:] = [body]
    args = ['do', '-']
    flag(args, 'only', only)
    code, out, _ = cli(pre + args, timeout=1800)
    try:
        result = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        result = None
    if not isinstance(result, dict):
        return {'ok': False, 'error': 'invalid-result', 'message': 'inline flow returned no JSON record'}
    if code:
        result['ok'] = False
    return result


def last_screen(pre, only=None):
    try:
        code, out, _ = cli(pre + screen_args(only), timeout=5)
        result = json.loads(out.splitlines()[-1])
        if not code and isinstance(result, dict):
            if only:
                return {key: result[key] for key in ('rows', 'gen', 'rows_error') if key in result}
            return {'labels': result.get('labels', [])}
    except (ValueError, IndexError, OSError, subprocess.TimeoutExpired):
        pass
    return {'rows' if only else 'labels': []}


def last_labels(pre):
    return last_screen(pre).get('labels', [])


def step_plan(steps, device=None):
    uses_flow_steps(steps)
    schemas = {tool: schema for tool, _, schema in TOOLS}
    plan = []
    for index, step in enumerate(steps, 1):
        try:
            if not isinstance(step, dict) or set(step) - set(DO_STEP['properties']):
                raise ValueError('use tool, arguments and expect')
            tool = step.get('tool')
            if tool not in DO_TOOLS:
                raise ValueError('tool must be one of ' + ', '.join(DO_TOOLS))
            a = step.get('arguments', {})
            schema = schemas[tool]
            if not isinstance(a, dict):
                raise ValueError('arguments must be an object')
            if set(a) - set(schema['properties']) or set(schema['required']) - set(a):
                raise ValueError('%s argument names must match tools/list' % tool)
            if a.get('device', device) != device:
                raise ValueError('steps use the device selected on do')
            if a.get('then') not in (None, 'look') or a.get('then') and a.get('no_wait'):
                raise ValueError('then must be "look" and requires waiting')
            expect = step.get('expect')
            if expect is not None:
                allowed = DO_STEP['properties']['expect']['properties']
                if not isinstance(expect, dict) or set(expect) - set(allowed):
                    raise ValueError('expect supports visible, gone, contains and timeout')
                lists = [expect.get(key, []) for key in ('visible', 'gone')]
                if any(not isinstance(v, list) or any(not isinstance(label, str) or not label for label in v) for v in lists):
                    raise ValueError('visible and gone are lists of labels')
                if not any(lists):
                    raise ValueError('expect needs at least one visible or gone label')
            plan.append((argv_for(tool, a), argv_for('expect', expect) if expect else None))
        except (TypeError, ValueError, KeyError) as e:
            raise ValueError('do step %d: %s' % (index, e)) from e
    return plan


def run_steps(pre, steps, *, only=None):
    plan = step_plan(steps, pre[-1] if pre else DEFAULT_DEVICE)
    for index, (action, expectation) in enumerate(plan, 1):
        for stage, argv in [('action', action), ('expect', expectation)]:
            if argv is None:
                continue
            try:
                code, out, err = cli(pre + argv, timeout=1800)
                record = json.loads(out.splitlines()[-1])
                if not isinstance(record, dict):
                    raise ValueError('result is not an object')
            except subprocess.TimeoutExpired:
                code, record = 5, {'error': 'timeout', 'message': 'step timed out'}
            except (ValueError, IndexError):
                code, record = 1, {'error': 'invalid-result', 'message': 'step returned no JSON record'}
            reason = action_failure(record) if stage == 'action' else None
            if code or record.get('ok') is not True or reason:
                if reason:
                    record.setdefault('error', reason)
                context = {} if record.get('error') == 'human-has-control' else last_screen(pre, only)
                return dict(record, **{k: v for k, v in context.items() if k not in record},
                            ok=False, steps_done=index - 1, failed_step=index, failed_at=stage)
            if stage == 'action':
                action_text = out
    result = then_look(pre, action_text, only=only) if only else then_look(pre, action_text)
    return dict(json.loads(result['content'][0]['text']), steps_done=len(plan))


def then_look(pre, action_text, *, mcp_output=False, only=None):
    """The action already ran. If a follow-up fails, identify it so the client knows whether to retry the action."""
    stage = 'settle'
    stale_effect = None
    try:
        action = json.loads(action_text.splitlines()[-1])
        effect = action.get('effect') or {}
        if effect.get('screen_may_be_stale'):
            stale_effect = effect
        reason = action_failure(action)
        if reason:
            return {'content': [{'type': 'text', 'text': dumps(dict(action, ok=False, error=reason, failed_at='action'))}],
                    'isError': True}
        settled = action.get('settled') is True
        for step, argv in [('settle', ['wait-stable', '500', '--or-after', 'wall:5s']), ('look', screen_args(only))]:
            stage = step
            if step == 'settle' and settled:
                continue
            code, out, err = cli(pre + argv, timeout=120)
            record = json.loads(out.splitlines()[-1])
            if code or record.get('ok') is not True:
                record.update(ok=False, failed_at=stage, action_completed=True)
                break
            if step == 'settle':
                settled = record.get('still') is True
        else:
            diagnostics = {key: record[key] for key in ('labels_error', 'labels_note', 'labels_total', 'nodes_total', 'nodes_hidden', 'nodes') if key in record}
            if only:
                screen = {key: record[key] for key in ('gen', 'rows', 'rows_error') if key in record}
                if record.get('rows_error'):
                    screen.update(ok=False, error='rows-unavailable', failed_at='look', action_completed=True)
                if action.get('settle_ms') is not None:
                    screen['settle_ms'] = action['settle_ms']
                record = {'ok': True, 'settled': settled, **screen}
            else:
                record = {'ok': True, 'labels': record.get('labels', []), 'settled': settled, **diagnostics}
    except subprocess.TimeoutExpired:
        record = {'ok': False, 'error': 'timeout', 'message': 'screen follow-up timed out',
                  'failed_at': stage, 'action_completed': True}
    except (ValueError, IndexError, AttributeError):
        record = {'ok': False, 'error': 'invalid-result', 'message': 'screen follow-up returned no JSON record',
                  'failed_at': stage, 'action_completed': True}
    if stale_effect:
        record['effect'] = stale_effect
    if mcp_output:
        mcp_label_note(record)
        format_next(record, pre[-1] if pre else None)
    return {'content': [{'type': 'text', 'text': dumps(record)}], 'isError': not record['ok']}


def look_path(original, png):
    if '--no-look-path' in sys.argv[1:]:
        return None
    who = caller()
    if who is None:
        return original
    dest = member_out()
    if dest is None:
        return None
    import frostline_users as USERS
    name = 'look-%s.png' % secrets.token_hex(8)
    try:
        directory = USERS.stage_open(who, dest, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(base64.b64decode(png))
                    USERS.grant(stream.fileno(), USERS.user_uid(who), False, strict=True, read_only=True)
            except (OSError, ValueError):
                os.unlink(name, dir_fd=directory)
                raise
        finally:
            os.close(directory)
    except (OSError, ValueError):
        return None
    return os.path.join(dest, name)


LOG_PAGE_BYTES = 4096
LOG_PAGE = None


def pack_logs():
    state = LOG_PAGE
    lines, base = state['lines'], state['base']
    token = secrets.token_urlsafe(12)
    call = {'page': token, **({'device': state['device'][-1]} if state['device'] else {})}
    record = dict(base, lines=[], count=0, more=token, next={'tool': 'logs', 'arguments': call})
    while lines:
        line = lines[0]
        record['lines'].append(line)
        record['count'] = len(record['lines'])
        if len(dumps(record).encode()) <= LOG_PAGE_BYTES:
            lines.popleft()
            continue
        record['lines'].pop()
        record['count'] = len(record['lines'])
        if record['lines']:
            break

        if isinstance(line, dict) and set(line) == {'fragment', 'continued', 'encoding'}:
            body, encoding = line['fragment'], line['encoding']
        else:
            body, encoding = (line, 'text') if isinstance(line, str) else (dumps(line), 'json')
        lo, hi = 1, min(len(body), LOG_PAGE_BYTES)
        record['count'] = 1
        while lo <= hi:
            end = (lo + hi) // 2
            record['lines'] = [{'fragment': body[:end], 'continued': end < len(body), 'encoding': encoding}]
            if len(dumps(record).encode()) <= LOG_PAGE_BYTES:
                lo = end + 1
            else:
                hi = end - 1
        record['lines'] = [{'fragment': body[:hi], 'continued': hi < len(body), 'encoding': encoding}]
        lines.popleft()
        if hi < len(body):
            lines.appendleft({'fragment': body[hi:], 'continued': False, 'encoding': encoding})
        break
    if not lines:
        record.pop('more')
        record.pop('next')
    state['token'] = token if lines else None
    return record


def start_logs(pre, text, source):
    global LOG_PAGE
    LOG_PAGE = None
    try:
        original = json.loads(text)
    except ValueError:
        return text
    if not isinstance(original, dict) or not isinstance(original.get('lines'), list):
        return text
    # The last record will still carry a structured follow-up.
    shaped = finish_tool_result('logs', {'device': pre[-1]} if pre else {},
                                {'content': [{'type': 'text', 'text': text}]})
    if len(shaped['content'][-1]['text'].encode()) <= LOG_PAGE_BYTES:
        return text
    base = {k: v for k, v in original.items() if k not in ('lines', 'count')}
    if len(dumps(base).encode()) > 512:
        base = {k: v for k, v in base.items() if k in ('ok', 'cursor', 'start', 'size', 'truncated')}
    if not isinstance(source, dict) or not source.get('run'):
        return dumps({'ok': False, 'error': 'permission', 'message': 'The log source could not be verified.'})
    LOG_PAGE = {'device': pre, 'token': None, 'base': base, 'lines': deque(original['lines']), 'source': source}
    return dumps(pack_logs())


def resume_logs(pre, a):
    global LOG_PAGE
    if (set(a) == {'page'} and isinstance(a['page'], str) and LOG_PAGE is not None and LOG_PAGE['device'] == pre
            and LOG_PAGE['token'] == a['page']):
        source = LOG_PAGE['source']
        args = ['_read-run']
        if source.get('session') is not None:
            args.append('--session=' + source['session'])
        code, _, _ = cli(pre + args + ['--', source['run']], timeout=5)
        if code:
            LOG_PAGE = None
            return {'ok': False, 'error': 'permission', 'message': 'This log source is no longer readable.'}
        return pack_logs()
    return {'ok': False, 'error': 'usage', 'message': 'pass the current more token on the same device, without other filters'}


RESULT_FIELDS = {
    'up': {'state': 'string', 'app': 'object', 'up_s': 'number', 'phases': 'object'},
    'down': {'state': 'string', 'reason': 'string', 'down_s': 'number'},
    'look': {'labels': 'array', 'rows': 'array', 'rows_total': 'integer', 'gen': 'integer', 'changed_vs_last': ['boolean', 'null'], 'changed': 'boolean',
             'verdict': 'string', 'path': 'string', 'content_sha256': 'string',
             'labels_total': 'integer', 'labels_note': 'string', 'nodes_total': 'integer', 'nodes_hidden': 'object', 'nodes': 'array'},
    'wait_stable': {'still': 'boolean', 'stable': 'boolean', 'still_region': 'array',
                    'moving_labels': 'array', 'covers_last_target': ['boolean', 'null']},
    'wait_for': {'label': 'string', 'gone': 'boolean', 'labels': 'array', 'near_matches': 'array'},
    'logs': {'lines': 'array', 'more': 'string', 'cursor': 'number'},
    'do': {'steps_done': 'number', 'failed_step': 'number', 'labels': 'array'},
    'run': {'stdout': 'string', 'trace': 'array', 'calls': 'integer', 'wall_ms': 'number', 'truncated': 'boolean', 'rows': 'array'},
}


def result_schema(verb):
    if not isinstance(verb, str) or (tool := verb.replace('-', '_')) not in {n for n, _, _ in TOOLS}:
        raise ValueError('provide an MCP tool name as verb to read its result schema')
    fields = {'ok': 'boolean', 'error': 'string', 'message': 'string', 'next': 'object'}
    fields.update(RESULT_FIELDS.get(tool, {}))
    if tool in THEN_LOOK_TOOLS:
        fields.update(settled='boolean', settle_ms='number', effect='object', labels='array', gen='integer', changes='object', rows='array')
    return {'ok': True, 'tool': tool, 'schema': {'type': 'object', 'required': ['ok'],
            'properties': {name: {'type': kind} for name, kind in fields.items()}, 'additionalProperties': True}}


def mcp_label_note(record):
    if record.get('labels_note'):
        record['labels_note'] = '%d of %d labels shown. Set all_labels to true to see all.' % (
            len(record['labels']), record['labels_total'])
        record['next'] = {'tool': 'look', 'arguments': {'all_labels': True}}


def call_look(pre, a, verbose):
    previous = a.get('changed_since')
    if previous is not None and not (isinstance(previous, str) and len(previous) == 64
                                     and all(c in '0123456789abcdefABCDEF' for c in previous)):
        raise ValueError('changed_since must be a content_sha256 from look')
    args = ['look', '--inline-png']
    if verbose:
        args.insert(0, '--verbose')
    if a.get('labels') is not None:
        flag(args, 'labels', numeric(a['labels']))
    flag(args, 'all-labels', bool(a.get('all_labels')))
    flag(args, 'native', bool(a.get('native')))
    flag(args, 'only', a.get('only'))
    code, out, err = cli(pre + args, timeout=120)
    try:
        record = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        record = None
    if code or not isinstance(record, dict) or not record.get('png_b64'):
        if isinstance(record, dict):
            format_next(record, pre[-1] if pre else None)
            out = dumps(record)
        return {'content': [{'type': 'text', 'text': out or err[-2000:]}], 'isError': True}
    png = record.pop('png_b64')
    if previous is not None:
        current = record.get('content_sha256')
        changed = previous.lower() != current
        if not changed and not (a.get('image') or a.get('native') or a.get('all_labels') or verbose
                                or record.get('nodes') or record.get('labels_error') or record.get('labels_note')):
            return {'content': [{'type': 'text', 'text': dumps({'ok': True, 'changed': False})}]}
        record['changed'] = changed
    mcp_label_note(record)
    path = look_path(record.pop('path', None), png)
    if path:
        record.update(path=path, where='box')
    format_next(record, pre[-1] if pre else None)
    labels = record.get('labels') or []
    content = []
    if a.get('image') or a.get('native') or (len(labels) < 3 and not a.get('only')):
        fitted, note = PIC.fit_png(base64.b64decode(png)) if isinstance(png, str) else (None, {'inline': False, 'why': 'no picture'})
        if fitted:
            content.append(PIC.image_block(fitted))
        picture_note = note
    else:
        picture_note = None
    shaped = record if verbose else lean('look', record)
    if previous is not None and 'content_sha256' in record:
        shaped['content_sha256'] = record['content_sha256']
    content.append({'type': 'text', 'text': dumps(shaped)})
    return {'content': PIC.with_note(content, [picture_note])}   # the note about a picture comes after the answer, never before it


def _evidence_bytes(path, cap):
    """the bytes of a file an unmet expectation saved (RUN/expect/ under this server's state root), or None"""
    try:
        real = os.path.realpath(path)
        if os.path.islink(path) or os.path.basename(os.path.dirname(real)) != 'expect' or \
                not (real + '/').startswith(os.path.realpath(str(STATE_ROOT)).rstrip('/') + '/') or not os.path.isfile(real) or \
                os.path.getsize(real) > cap:
            return None
        with open(real, 'rb') as f:
            return f.read()
    except OSError:
        return None


def expect_evidence(text, cap=4 << 20):
    """lab 5 r9 (canon on 4.37.5 r1, DOGFOOD-2 #11): a failed expectation named a screenshot and a tree in the run directory,
    which only the service user can read: an agent on MCP got a path it could not open. Returns (text, blocks): the
    screenshot as an image block, and for a caller that is not the service user the two paths become copies in their own
    MCP output folder (or are dropped, with a line saying the image is in this result)."""
    try:
        lines = text.rstrip('\n').split('\n')
        r = json.loads(lines[-1])
    except (ValueError, IndexError):
        return text, []
    if not isinstance(r, dict) or r.get('error') != 'expectation':
        return text, []
    who, blocks = member() or caller(), []
    mo = member_out() if who is not None else None
    for key in ('screenshot', 'tree'):
        src = r.get(key)
        if not isinstance(src, str):
            continue
        data = _evidence_bytes(src, cap)
        if key == 'screenshot' and data and data.startswith(b'\x89PNG'):
            fitted, note = PIC.fit_png(data)
            if fitted:
                blocks.append(PIC.image_block(fitted))
            blocks = PIC.with_note(blocks, [dict(note, path=src)])
        if who is None:
            continue   # the server's own account reads the run directory
        copy = None
        if data is not None and mo:
            import frostline_users as USERS
            dst = os.path.join(mo, 'expect-' + os.path.basename(src))
            try:   # 0660: the folder's default ACL names the caller, and the mode's group bits are that ACL's mask
                fd = USERS.stage_open(who, dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o660)
                with os.fdopen(fd, 'wb') as f:
                    f.write(data)
                copy = dst
            except OSError as e:
                log('expectation evidence not copied:', dst, e)
        if copy:
            r[key] = copy
        else:
            del r[key]   # never a path the caller cannot open
            if data is None:
                r.setdefault('evidence_error', 'the %s could not be read back from the run' % key)
    if blocks and 'screenshot' not in r:
        r['evidence'] = 'the screenshot is the image in this result'
    lines[-1] = json.dumps(r)
    return '\n'.join(lines), blocks
def help_for_mcp(a, text):
    """DOGFOOD-2 N1: `help` prints the CLI surface; over MCP each verb also says which tool runs it and the arguments that tool
    takes, so an agent does not reach for a CLI flag the tool has no argument for"""
    lines = text.rstrip('\n').split('\n')
    try:
        r = json.loads(lines[-1])
    except (ValueError, IndexError):
        return text
    if not isinstance(r, dict):
        return text
    if a.get('verb') and not a.get('verbose') and 'verbs' in r:
        for key in ('global_flags', 'units', 'exit_codes'):
            r.pop(key, None)
    schemas = {tool['name']: tool['inputSchema']['properties'] for tool in listed_tools()}
    for v in r.get('verbs') or []:
        if not isinstance(v, dict) or not v.get('name'):
            continue
        verb = v['name']
        tool = verb.replace('-', '_')
        if tool in schemas:
            v['mcp'] = {'tool': tool, 'arguments': sorted(schemas[tool])}
        else:
            try:
                passthrough_argv([verb])
            except ValueError:
                v['mcp'] = {'tool': None, 'note': 'not available over MCP'}
            else:
                v['mcp'] = {'tool': 'cli', 'arguments': ['argv', 'device']}
    r['mcp_note'] = ('Use the named MCP tool with its listed arguments. For other CLI options or a verb exposed as cli, '
                     'pass a string array starting with the verb to cli.argv. tools/list describes the named tools.')
    lines[-1] = json.dumps(r)
    return '\n'.join(lines)


def skill_text(section=None, cap=64 << 10):
    """N9b: SKILL.md over MCP (an MCP-only agent has no shell to read the kit's docs)"""
    try:
        import frostline_skill
        path = frostline_skill.skill_paths()['skill']
        body = path.read_text(errors='replace')
    except (ImportError, OSError) as e:
        return {'ok': False, 'error': 'not-found', 'message': 'no SKILL.md in this kit (%s)' % e, 'next': 'help'}
    if section:
        parts, cur, keep = [], [], False
        for line in body.splitlines(keepends=True):
            if line.startswith('#'):
                if keep and cur:
                    parts.append(''.join(cur))
                keep, cur = section.lower() in line.lower(), []
            if keep:
                cur.append(line)
        if keep and cur:
            parts.append(''.join(cur))
        if not parts:
            heads = [l.strip() for l in body.splitlines() if l.startswith('#')]
            return {'ok': False, 'error': 'not-found', 'message': 'no heading contains %r' % section, 'headings': heads[:60],
                    'next': 'skill with one of these headings, or without section'}
        body = ''.join(parts)
    return {'ok': True, 'text': body[:cap] + ('\n[truncated at %d KB]' % (cap >> 10) if len(body) > cap else '')}


def mcp_stop_hint(text):
    try:
        lines = text.rstrip('\n').split('\n')
        r = json.loads(lines[-1])
    except (ValueError, IndexError):
        return text
    if isinstance(r, dict) and r.get('out') and 'stop' in r:
        r['stop'] = 'record {"action": "stop", "dir": %s}' % json.dumps(r['out'])
        lines[-1] = json.dumps(r)
    return '\n'.join(lines)


def read_output(path, cap):
    """bytes of an output file the server wrote (a caller's own folder: read through their stage fd), or None"""
    who = member() or caller()
    if who is not None:
        import frostline_users as USERS
        normalized = os.path.normpath(path)
        if any(normalized.startswith(str(root) + '/') for root in USERS.stage_roots(who)):
            try:
                return USERS.read_stage_file(who, path, limit=cap)
            except (OSError, ValueError):
                return None
    if member() is None and os.path.isfile(path) and not os.path.islink(path) and os.path.getsize(path) <= cap:
        with open(path, 'rb') as f:
            return f.read()
    return None


def record_fetch(out, cap=8 << 20, finished_only=False):
    """lab 4 DOGFOOD-1 #2: record ... fetch: strip.png as an image block, video.mkv as an embedded file (both when present and
    small enough), so an agent with only the MCP can hand the recording to its user"""
    try:
        r = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        return []
    d = r.get('out') or r.get('dir')
    if not isinstance(d, str):
        return []
    if finished_only:
        if not read_output(os.path.join(d, 'recording-complete.json'), 16384):
            return []
        try:
            r = json.loads(read_output(os.path.join(d, 'summary.json'), 256 << 10) or b'{}')
        except (ValueError, TypeError):
            return []
    blocks, skipped = [], []
    notes = []
    png = read_output(os.path.join(d, 'strip.png'), 8 << 20)
    if png and png.startswith(b'\x89PNG'):
        fitted, note = PIC.fit_png(png)
        notes.append(dict(note, what='strip', path=os.path.join(d, 'strip.png')))
        if fitted:
            blocks.append(PIC.image_block(fitted))
    clip, note = PIC.clip_from_take(read_output, d)   # a small animated picture of the take, for a client that can show one
    if clip:
        blocks.append(PIC.image_block(clip))
        notes.append(dict(note, what='clip'))
    elif note.get('why') and 'at least two' not in note['why']:
        notes.append(dict(note, what='clip', path=os.path.join(d, 'frames')))
    extension = 'mp4' if str(r.get('video') or '').endswith('/video.mp4') else 'mkv'
    mime = 'video/mp4' if extension == 'mp4' else 'video/x-matroska'
    container = 'MP4' if extension == 'mp4' else 'Matroska'
    vp = os.path.join(d, 'video.' + extension)
    vid = read_output(vp, min(cap, PIC.video_cap()))
    if not vid and os.path.isfile(vp) and member() is None:   # over the inline cap: the file stays where it is, and the answer says so
        notes.append({'what': 'video', 'inline': False, 'why': 'a video of %d bytes is over the %d byte inline cap' % (os.path.getsize(vp), PIC.video_cap()),
                      'path': vp, 'bytes': os.path.getsize(vp)})
    if vid:
        fname = '%s.%s' % (os.path.basename(os.path.normpath(d)) or 'recording', extension)
        blocks.append({'type': 'resource', 'resource': {'uri': 'file://' + vp, 'name': fname, 'title': fname,
                                                        'mimeType': mime, 'blob': base64.b64encode(vid).decode()}})
        blocks.append({'type': 'text', 'text': json.dumps({'video': {'name': fname, 'format': container +
                                                                     ', H.264, variable frame rate', 'save_as': fname}})})
    elif r.get('video') or os.path.basename(vp) in str(r):
        skipped.append('%s could not be returned (missing, unreadable, or over %d MiB)' % (os.path.basename(vp), min(cap, PIC.video_cap()) >> 20))
    blocks = PIC.with_note(blocks, notes)
    if skipped:
        blocks.append({'type': 'text', 'text': json.dumps({'fetch': skipped,
                       'next': 'copy the video from the recording directory on the box'})})
    return blocks


SHORT_KEYS = ('source_checkout', 'ok', 'stale', 'cmd', 'session', 'device', 'default_device', 'device_type', 'screen', 'owner', 'state', 'app', 'app_pid', 'ready_by',
              'up_s', 'phases', 'uptime_s', 'remaining_s',
              'ends_by', 'limits', 'reason', 'app_gone', 'app_exit', 'server_died', 'supervisor_alive', 'moved', 'warnings', 'error', 'message', 'why', 'next', 'holders', 'ms',
              'warning', 'metro', 'shows', 'session_kept', 'project', 'recipes', 'recipes_cut')   # the recipes the folder keeps (frostline_project.py): up and status name them


def has_abs_path(v, depth=0):
    """an absolute path anywhere in a result (dicts and lists, 4 levels deep)"""
    if isinstance(v, str):
        return v.startswith('/') and len(v) > 1 and ' ' not in v[:64]
    if depth < 4 and isinstance(v, dict):
        return any(has_abs_path(x, depth + 1) for x in v.values())
    if depth < 4 and isinstance(v, list):
        return any(has_abs_path(x, depth + 1) for x in v[:50])
    return False


# L1 of DESIGN-mcp-lean.md. MEASURED on the DJ session of 2026-11-18: of 139,664 B of
# result text, 30,932 B were fields no next step used (the `time` block on every action at time scale 1, two sha256 per
# look, plan / injector / settle internals on every tap, cmd and ms everywhere), 5,040 B were `shutdown_resources` on nine
# `down` calls and 4,345 B the full app record on every `up`. A default result leaves them out; verbose: true (or the
# older details: true on up and status) returns the record as the CLI printed it. The CLI's own JSON is unchanged.
ACTION_TOOLS = ('tap', 'tap_label', 'double_tap', 'hold', 'type', 'swipe', 'pinch', 'key', 'back', 'multitouch', 'restart_app', 'view_url')
LEAN_DROP_ALWAYS = ('cmd', 'ms', 'app_ms')
LEAN_DROP = {
    'look': ('w', 'h', 'scale', 'native', 'app_scale', 'png_bytes', 'sha256', 'content_sha256', 'dominant_colour'),   # blank_pct stays: it says a blank screen
    'wait_stable': ('sha256', 'waited_ms', 'stable_ms', 'changes', 'checks', 'polls'),
    'wait_for': ('polls', 'checks'),
    'find': ('polls', 'checks'),
    'down': ('reaped', 'order_records'),
    'up': ('boot', 'ns_prune', 'app_cpus', 'details'),
    'status': ('details',),
}
for _n in ACTION_TOOLS:
    LEAN_DROP[_n] = ('plan', 'injector', 'settle', 'settle_ms', 'frame', 'cls', 'candidates', 'polls', 'checks')
LEAN_KEEP_ON_FAILURE = ('error', 'message', 'next', 'why', 'reason')   # never dropped


def lean(name, r, failed=False):
    """the default MCP result of tool NAME from the CLI's record R (a dict; not changed)"""
    # a failure keeps its whole record (DOGFOOD-1: the agent needs it to see why); only the fields every result repeats go
    drop = set(LEAN_DROP_ALWAYS) | (set() if failed else set(LEAN_DROP.get(name, ())))
    if name in ROW_TOOLS and 'gen' in r:
        drop.discard('settle_ms')
    out = {k: v for k, v in r.items() if k not in drop or k in LEAN_KEEP_ON_FAILURE}
    t = out.get('time')
    if isinstance(t, dict) and t.get('scale') in (1, None):   # app time = host time: the block repeats itself
        out.pop('time')
    if out.get('time_scale') == 1:
        out.pop('time_scale')
    if isinstance(out.get('lifetime'), dict) and out['lifetime'].get('time_scale') == 1:   # one clock: nothing to compare
        out.pop('lifetime')
    e = out.get('effect')
    if isinstance(e, dict):   # did it do anything, and was the target reachable
        out['effect'] = {k: e[k] for k in ('screen_changed', 'covered', 'navigated', 'target_animating') if k in e}
        if e.get('screen_changed') is False and e.get('tree_changed') is True:
            out['effect']['tree_changed'] = True
        if e.get('target_hittable') is False:
            out['effect']['target_hittable'] = False
        if e.get('screen_may_be_stale'):
            out['effect'].update({k: e[k] for k in ('screen_may_be_stale', 'note', 'check') if k in e})
    node = out.get('node')
    if isinstance(node, dict) and name in ('wait_for', 'find', 'tap_label'):
        out['node'] = {k: node[k] for k in ('label', 'c', 'button') if k in node}
    if name == 'down':   # one line unless something was left behind
        sr = out.get('shutdown_resources')
        if isinstance(sr, dict) and not sr.get('errors') and sr.get('cleanup_verified', True):
            out.pop('shutdown_resources')
        for k in ('leftover', 'darling_procs_on_host'):
            if not out.get(k):
                out.pop(k, None)
    app = out.get('app')
    if name in ('up', 'status') and isinstance(app, dict):   # which app, not where its files are
        out['app'] = {k: app[k] for k in ('display', 'bundle_id') if app.get(k)}
    if name == 'up':
        if not out.get('moved'):
            out.pop('moved', None)
        if not failed and out.get('ready_by') == 'ui-ready':
            out.pop('ready_by')
    return out


def dumps(r):
    return json.dumps(r, ensure_ascii=False, separators=(',', ':'))


def app_owner():
    import frostline_users as USERS
    return caller() if USERS.multi_user() else None


def stale_status(record):
    resources = record.get('shutdown_resources')
    if record.get('state') == 'orphaned':
        return 'The session lost its supervisor.'
    if record.get('state') in ('ended', 'failed') and isinstance(resources, dict) and (
            resources.get('errors') or resources.get('cleanup_verified') is False):
        return 'The last session left resources that could not be verified clean.'
    return None


def shape_result(name, a, text, code):
    """lab 4 DOGFOOD-1: what an agent reads. #18: `devices` lists live devices (all: true for every record) and a successful
    `up`/`status` returns a short result (details: true for the full record: it carried a few KB of boot timings and mount
    receipts on every call). #11: a result naming absolute paths says they are on the box (`"where": "box"`), since the agent
    runs elsewhere."""
    lines = text.rstrip('\n').split('\n')
    try:
        r = json.loads(lines[-1])
    except (ValueError, IndexError):
        return text
    if not isinstance(r, dict):
        return text
    full = bool(a.get('verbose') or a.get('details'))
    if name == 'apps' and not a.get('all') and isinstance(r.get('apps'), list):
        owner = app_owner()
        if owner:
            apps = r['apps']
            r['apps'] = [app for app in apps if isinstance(app, dict) and app.get('owner') == owner]
            r['hidden'] = len(apps) - len(r['apps'])
    if name == 'status' and code == 0 and not full:
        if DEFAULT_DEVICE and 'default_device' not in r:
            r['default_device'] = DEFAULT_DEVICE
        stale = stale_status(r)
        if stale:
            arguments = {'device': a.get('device') or r['device']} if a.get('device') or r.get('device') else {}
            r.update(stale=stale, next={'tool': 'down', 'arguments': arguments})
    if name == 'devices' and not a.get('all') and isinstance(r.get('devices'), list):
        n = len(r['devices'])
        r['devices'] = [{k: d.get(k) for k in ('device', 'owner', 'state', 'app', 'session', 'device_type') if k in d}
                        for d in r['devices'] if isinstance(d, dict) and not d.get('internal')
                        and d.get('state') not in ('ended', 'failed', 'orphaned', None)]
        r['not_listed'] = '%d ended or internal (all: true lists them)' % (n - len(r['devices']))
        if 'live' in r:   # DOGFOOD-2 #13: the box's own background jobs (bgcache) are not anyone's live device
            r['live'] = len(r['devices'])
    elif name in ('up', 'status') and code == 0 and not full:
        cache = r.get('shared_cache') or {}
        r = {k: r[k] for k in SHORT_KEYS if k in r}
        if name == 'status' and cache.get('ready'):
            r['shared_cache'] = {k: cache[k] for k in ('ready', 'admitted_key') if k in cache}
        elif name == 'status' and cache.get('background') == 'failed':
            r['shared_cache'] = {k: cache[k] for k in ('background', 'reason', 'note', 'next') if k in cache}
            r.setdefault('next', cache.get('next'))
    if not full:
        r = lean(name, r, failed=code != 0)
    format_next(r, a.get('device'))
    if has_abs_path(r):   # DOGFOOD-2 #11: nested paths too (record takes, test summaries, devices' run dirs)
        r['where'] = 'box'
    lines[-1] = dumps(r)
    return '\n'.join(lines)


def image_path(name, a, out, cap=8 << 20):
    import frostline_users as USERS
    try:
        r = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        r = {}
    cand = [r.get('out')] if name == 'strip' else [(r.get('strip') or {}).get('path')] if name == 'take' else \
        [(r.get('change_map') or {}).get('path')] if name == 'take_map' else [r.get('plot'), a.get('plot')]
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


REPLY_LOCK = threading.Lock()


def reply(mid, result=None, error=None):
    msg = {'jsonrpc': '2.0', 'id': mid}
    if error is not None:
        msg['error'] = error
    else:
        msg['result'] = result
    with REPLY_LOCK:
        sys.stdout.write(json.dumps(msg, separators=(',', ':')) + '\n')
        sys.stdout.flush()


# What a client shows its model before the first call: the order of work, and which tool answers which question.
INSTRUCTIONS = (
    'Frostline runs iOS simulator apps on this ARM64 Linux machine. Call first_hour once: it returns the steps below with '
    'the arguments of each. First hour: doctor (is the machine ready), add (install a '
    'build), up (launch; returns at the first screen), look (labels and screen changes; image: true attaches a picture) or '
    'ui_tree (the screen as text), tap_label / tap / type / swipe / back to drive, expect to check that a step did what you '
    'assumed, record for a clip, stats for frame rate, memory and CPU, report for a bug bundle, down_all when done (it '
    'also checks nothing is left; ps shows what is up). '
    'Repeated sequences are one call: do (steps with checks), tap_label with then "look", flow (a recipe: .frostline/recipes/NAME.yaml in the app repository; up lists them); help with verb "loop" shows each. '
    'Wait on a condition, never on a clock: wait (ready, device-gone, cache-ready, background-idle, quiet, run-done, file), '
    'wait_for (a label appears or goes), find with wait, tap_label with wait, wait_stable (the screen is still). '
    'Durations are app time; the help tool with verb "time" explains units on a slowed device. '
    'Results are short by default; any tool takes verbose: true for the full record (timings, hashes, internals). '
    'Every result has ok; a failure carries error, message and next (what to call next). status says how long the session '
    'has left; run_show says what a run was and how it ended; logs (run "last" for a finished run) and doctor explain a '
    'failure: never read files under the state folder. gc_plan shows disk and what can be removed. '
    'Paths in arguments are paths on this machine, not yours. '
    'A React Native / Expo project on a laptop: call help with verb "react-native" before anything else (Metro stays on the '
    'laptop, forward connects the device to it; no source copy, no shell on the box). '
    'The help tool lists every verb, option and example (each verb names its MCP tool and arguments); the skill tool returns '
    'the agent guide; view_url says where a human can watch.')


CORE_INSTRUCTIONS = (
    'Frostline runs iOS simulator apps on this ARM64 Linux machine. Start with up and look, then act and check what changed. '
    'Use image: true when you need pixels. Use do for sequences and tap_label with expect to verify navigation or labels. '
    'Actions accept then: "look" and do runs a short sequence with checks. Use logs and status to diagnose a failure, '
    'and down when finished. help with a verb lists its options. Use cli with argv for other commands or options, '
    'for example {"argv":["doctor","--host"]}. A failure names a next tool when available. '
    'Queued dependent calls stop after a failed step. Every tool also takes device, verbose (diagnostic fields), independent and force '
    '(true opts a call out of the queue). Input tools take expect {visible, gone, contains, navigated, change, timeout} to check the step '
    'in the same call. Paths are on the Frostline machine. Durations follow the app clock unless marked wall.'
)


ALL_TOOLS_OPTIONS = frozenset({'device', 'verbose', 'independent', 'force'})   # every tool takes them: said once in the instructions, never listed per tool


def shown(schema, hide):
    """the schema a client sees: without what the listing hides AND without `additionalProperties: false`: a client or SDK that validates a call against
    the list must not refuse a spelling the server still accepts (device, verbose, the flat expect_*, an option an agent read in help)"""
    out = dict(schema, properties={k: v for k, v in schema['properties'].items() if k not in hide})
    out.pop('additionalProperties', None)
    return out


def listed_tools():
    if TOOLS_MODE == 'all':
        return [{'name': n, 'description': d + (DEPENDENT_HINT if n not in READ_TOOLS and n not in ('do', 'control') else ''),
                 'inputSchema': shown(s, HIDDEN_SPELLINGS)} for n, d, s in TOOLS]
    table = {n: (d, s) for n, d, s in TOOLS}
    result = []
    for name in CORE_TOOLS:
        description, schema = table[name]
        props = schema['properties']
        keep = CORE_FIELDS.get(name, '').split()
        props = {key: {k: v for k, v in spec.items() if k != 'description'} for key, spec in props.items()
                 if (not keep or key in keep or key == 'expect') and key not in HIDDEN_SPELLINGS and key not in ALL_TOOLS_OPTIONS}
        description = CORE_DESCRIPTIONS.get(name, description.split(' Example: ', 1)[0])
        if name not in READ_TOOLS and name not in ('do', 'control'):
            description += DEPENDENT_HINT
        result.append({'name': name, 'description': description, 'inputSchema': shown(dict(schema, properties=props), ())})
    return result


RUN_TYPES_RESOURCE = {
    'uri': 'frostline://run/fl.d.ts',
    'name': 'fl.d.ts',
    'description': 'Frostline JavaScript code-mode declarations',
    'mimeType': 'text/plain',
}


def handle(msg):
    method, mid, params = msg.get('method'), msg.get('id'), msg.get('params') or {}
    if method == 'initialize':
        want = params.get('protocolVersion')
        reply(mid, {'protocolVersion': want if want in PROTOCOLS else PROTOCOLS[0],
                    'capabilities': {'tools': {'listChanged': False}, 'resources': {}},
                    'serverInfo': SERVER,
                    'instructions': INSTRUCTIONS if TOOLS_MODE == 'all' else CORE_INSTRUCTIONS})
    elif method == 'ping':
        reply(mid, {})
    elif method == 'resources/list':
        reply(mid, {'resources': [RUN_TYPES_RESOURCE]})
    elif method == 'resources/read':
        if not isinstance(params, dict) or params.get('uri') != RUN_TYPES_RESOURCE['uri']:
            reply(mid, error={'code': -32002, 'message': 'resource not found'})
            return
        import frostline_run as RUN
        reply(mid, {'contents': [{'uri': RUN_TYPES_RESOURCE['uri'], 'mimeType': RUN_TYPES_RESOURCE['mimeType'],
                                  'text': RUN.typescript_declaration()}]})
    elif method == 'tools/list':
        reply(mid, {'tools': listed_tools()})
    elif method == 'tools/call':
        t0 = time.time()
        if params.get('arguments') is not None and not isinstance(params.get('arguments'), dict):   # the spec's own error for it
            reply(mid, error={'code': -32602, 'message': "Invalid params for tools/call: 'arguments' must be an object"})
            return
        # `_meta` (progressToken, traceparent, the client's own keys), `inputResponses` and `requestState` sit beside `arguments` in params
        # (spec 2026-07-28, basic and tools pages): they are not tool arguments and are never checked against the tool's schema
        res = call_tool(params.get('name'), params.get('arguments') or {})
        log('call', params.get('name'), 'error' if res.get('isError') else 'ok', '%.1fs' % (time.time() - t0))
        reply(mid, res)
    elif mid is None:
        pass   # notifications (initialized, cancelled, ...)
    else:
        reply(mid, error={'code': -32601, 'message': 'method not found: %s' % method})


def list_tools_report():
    """`frostline mcp --list-tools [--tools all]`: what a client puts in every prompt, measured: tool count, bytes of the compact JSON each tool
    takes in tools/list, the instructions, and a hash of the whole list (the eval lane records it per release)"""
    import hashlib
    tools = listed_tools()
    sizes = {t['name']: len(json.dumps(t, separators=(',', ':')).encode()) for t in tools}
    blob = json.dumps(tools, sort_keys=True, separators=(',', ':')).encode()
    instructions = INSTRUCTIONS if TOOLS_MODE == 'all' else CORE_INSTRUCTIONS
    return {'ok': True, 'cmd': 'mcp --list-tools', 'mode': TOOLS_MODE, 'count': len(tools), 'bytes': sum(sizes.values()),
            'instructions_bytes': len(instructions.encode()), 'schema_sha256': hashlib.sha256(blob).hexdigest(),
            'server': SERVER.get('version'), 'tools': dict(sorted(sizes.items(), key=lambda kv: -kv[1]))}


def main():
    if '--list-tools' in sys.argv[1:]:
        print(json.dumps(list_tools_report(), separators=(',', ':')))
        return
    log('ready', SERVER['version'], 'cli', CLI)
    import frostline_users as USERS
    device = DEFAULT_DEVICE or os.environ.get('FROSTLINE_DEVICE')
    who = caller()
    if not device and who is not None and USERS.multi_user():
        device = USERS.default_device(who)
    calls = Calls(call_tool, reply, device)
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                reply(None, error={'code': -32700, 'message': 'parse error'})
                continue
            requests = msg if isinstance(msg, list) else [msg]
            calls.admit([m for m in requests if isinstance(m, dict) and m.get('method') == 'tools/call' and m.get('id') is not None])
            for m in requests:
                if isinstance(m, dict) and m.get('method') == 'tools/call':
                    continue
                try:
                    handle(m)
                except Exception as e:
                    log('error', repr(e))
                    if isinstance(m, dict) and m.get('id') is not None:
                        reply(m['id'], error={'code': -32603, 'message': 'frostline mcp hit an internal error while handling %s (%s: %s)' % (
                            m.get('method'), type(e).__name__, ' '.join(str(e).split())[:200])})
    finally:
        calls.close()


if __name__ == '__main__':
    main()
