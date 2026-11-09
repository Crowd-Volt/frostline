#!/usr/bin/env python3
"""frostline: agent CLI for one iOS simulator app session on ARM64 Linux (setup, up --app, test, mcp, ...; canon4.10).

  frostline up [--name N] [--minutes 10|23|60] [--variant V] [--timeout S]   boot stack + app, hold LAUNCH.lock, wait for home
     [--app PATH.app [--metro]] [--ui-timeout S] [--doctor]   (lab 2 wave 1, H11) any simulator .app: bundle id and executable
                                                           from its Info.plist, no Metro front unless --metro; ready at first UI
                                                           (+ stable frame); --doctor = live probes (stall snapshots, signal trace)
                                                           and a doctor report at down
  frostline snapshot [--timeout S]                         thread snapshot of the session's processes (RUN/stallsnap/)
  frostline down                                           PID-scoped teardown of this session (H03 killrun roots)
  frostline status
  frostline screenshot [PATH|-]                            402x874 PNG ('-' = PNG bytes on stdout, JSON on stderr)
  frostline tap X Y [--hold MS]                            points (= pixels at 1x)
  frostline swipe X1 Y1 X2 Y2 MS
  frostline type TEXT [--via hid|text]
  frostline key return|backspace|escape|tab|space [--count N]
  frostline wait-stable [MS] [--timeout S]                 frame content (rows >= 100) unchanged for MS
  frostline wait-home [--timeout S]
  frostline logs [--js|--native|--app-stdout] [--since S] [--cursor N] [--tail N] [--grep RE]
  frostline ui-tree [--all] [--compact]                    observer view tree (P65): labels, text, frames
  frostline tap-label LABEL [--contains] [--index K] [--wait S]
  frostline find LABEL [--contains] [--wait S]             like tap-label without the tap
  frostline tap --text TEXT [--contains] [--nth K] [--wait S] [--ocr-only]
                                                           tap visible text: a ui-tree label first, else OCR of the frame (L4-0109)
  frostline ocr [--text TEXT] [--contains]                 visible text on the frame (OCR lines, boxes in points; L4-0109)
  frostline back [--timeout S]                             tap the visible back control (+ edge swipe if the pop stalls)
  frostline flow FILE.yaml [--output DIR] [--dry-run]       run a Maestro-format flow (subset; AGENT-INTERFACE.md)
  frostline restart-app [--timeout S]                      JS reload through the per-run Metro front; native stack stays warm
  frostline relaunch [--clear-state] [--timeout S]                         native app relaunch: app, DisplayHost chain, darlingserver re-spawned; rest kept
  frostline mcp                                            MCP server on stdio (tools/frostline_mcp.py; AGENT-INTERFACE.md)
  frostline doctor [RUN] [--stdout]                        compatibility report of a run (tools/frostline_doctor.py)
  frostline devices                                        every device's session and CPU budget (lab 4 L4-0097/L4-0100)

lab 4 L4-0097, concurrent devices: --device NAME (anywhere on the command line) or FROSTLINE_DEVICE=NAME runs any command
against one of several independent devices on this host (own session, state, input and launch lock under
frostline-agent/devices/NAME; own prefix, darlingserver, DisplayHost, DNS-SD daemon). `up --device auto` takes the first
free d1..d16. Without --device nothing changes: the solo session, its state and LAUNCH.lock are as before, and a solo `up`
still refuses while any device is live (devices hold LAUNCH.lock shared; the solo session holds it exclusive).
lab 4 L4-0100, per-device CPU budget: a device `up` takes `--cpus auto|share|all|LIST` (default auto) and `--slots N`
(FROSTLINE_DEVICE_SLOTS): the host's allowed CPUs split into max(N, live devices + 1) equal blocks (devices/CPUS.lock).

Every command prints one JSON object on stdout (exit 0 = ok). Exit codes: 1 error, 2 usage, 3 no session / not ready,
4 busy (LAUNCH.lock held or another launch live), 5 timeout, 6 session ended or app gone, 7 label not found,
8 launch failed, 9 disk below 50 GB, 10 recipe verify failed, 11 flow step failed, 12 flow uses something outside
the supported Maestro subset. Every call is appended to the session's
agent-calls.jsonl (the transcript).
"""
import argparse
import fcntl
import hashlib
import json
import marshal
import os
import re
import signal
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

# canon4.11 H13: paths, mode and host resources come from one resolver (tools/frostline_config.py): FROSTLINE_HOME = an
# installed kit (env, /etc/frostline/home or the kit this file is in), FROSTLINE_STATE = writable state; else the main lab.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as FC   # noqa: E402
CFG = FC.resolve()
INSTALLED, R, CANON, RUNS = CFG.installed, CFG.state, CFG.stack, CFG.runs
RECIPE = CANON / 'core.json'
STATE = R / 'frostline-agent'
SESSION = STATE / 'session.json'
LAUNCH_LOCK = R / 'LAUNCH.lock'
# lab 4 L4-0097: concurrent devices (see the module docstring). HOST_LOCK is the solo LAUNCH.lock: the solo session takes it
# exclusive (unchanged), every device takes it shared, so solo runs (lab perf measurements) never share the host.
AGENT_ROOT = STATE
HOST_LOCK = LAUNCH_LOCK
DEVICE = None
DEVICE_RE = r'[0-9A-Za-z][0-9A-Za-z-]{0,15}'
DEVICE_MAX = 16
# canon4.15: the reserved device that builds the simulator shared cache in the background (never holds the host LAUNCH.lock)
BG_DEVICE = 'bgcache'


def set_device(name):
    global STATE, SESSION, LAUNCH_LOCK, DEVICE
    DEVICE = name
    STATE = AGENT_ROOT / 'devices' / name
    SESSION = STATE / 'session.json'
    LAUNCH_LOCK = STATE / 'LAUNCH.lock'


def _device_from_argv():
    d = os.environ.get('FROSTLINE_DEVICE') or None
    argv = sys.argv
    for i in range(1, len(argv)):
        if argv[i] == '--device' and i + 1 < len(argv):
            d = argv[i + 1]
            del argv[i:i + 2]
            break
        if argv[i].startswith('--device='):
            d = argv[i].split('=', 1)[1]
            del argv[i]
            break
    return d


_DEV_ARG = _device_from_argv()
if _DEV_ARG:
    os.environ['FROSTLINE_DEVICE'] = _DEV_ARG   # children (supervisor, run.sh, the MCP's CLI calls) inherit it
    if _DEV_ARG != 'auto':
        set_device(_DEV_ARG)
SCREEN_W, SCREEN_H = 402, 874
ROW = SCREEN_W * 4
FB_BYTES = ROW * SCREEN_H
STATUS_ROWS = 100           # rows 0..99: status bar (clock) and top inset, excluded from "content unchanged" comparisons
PLAN_MAGIC = 0x4652504c
STEP_DOWN, STEP_MOVE, STEP_UP, STEP_SLEEP, STEP_KEY_DOWN, STEP_KEY_UP = 1, 2, 3, 4, 5, 6
STEP_TOUCH_FRAME, STEP_FINGER = 7, 8   # lab 2 glass phase N (P119): multi-finger frames (iohid_touch_injector.m)
PH_DOWN, PH_MOVE, PH_UP, PH_STAY = 0, 1, 2, 3
USAGES = {'a': 4, 'b': 5, 'c': 6, 'd': 7, 'e': 8, 'f': 9, 'g': 10, 'h': 11, 'i': 12, 'j': 13,
          'k': 14, 'l': 15, 'm': 16, 'n': 17, 'o': 18, 'p': 19, 'q': 20, 'r': 21, 's': 22,
          't': 23, 'u': 24, 'v': 25, 'w': 26, 'x': 27, 'y': 28, 'z': 29, '1': 30, '2': 31,
          '3': 32, '4': 33, '5': 34, '6': 35, '7': 36, '8': 37, '9': 38, '0': 39, ' ': 44, '-': 45}
# lab 4 L4-0108: the rest of a US keyboard for `type --via hid` and `type --secret`, as (usage, shift). `type`'s automatic
# choice still uses USAGES only, so flows that relied on the observer text path for these characters are unchanged.
HID_SHIFT = 225   # Keyboard LeftShift
HID_EXTRA = dict([(c, (USAGES[c.lower()], True)) for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'] +
                 [(c, (u, False)) for c, u in zip('=[]\\;\'`,./', (46, 47, 48, 49, 51, 52, 53, 54, 55, 56))] +
                 [(c, (u, True)) for c, u in zip('!@#$%^&*()_+{}|:"~<>?', (30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 45, 46, 47, 48,
                                                                          49, 51, 52, 53, 54, 55, 56))])
KEYS = {'return': 40, 'enter': 40, 'escape': 41, 'backspace': 42, 'tab': 43, 'space': 44}
EXIT = {'ok': 0, 'error': 1, 'usage': 2, 'no-session': 3, 'busy': 4, 'timeout': 5, 'gone': 6, 'not-found': 7,
        'launch-failed': 8, 'disk': 9, 'verify': 10, 'flow-failed': 11, 'unsupported': 12, 'ambiguous': 13}
T_START = time.time()
CALL = {'argv': sys.argv[1:]}
# devx DX-0004: TTY-aware output. JSON (the agent contract) when stdout is not a terminal or with --json; on a terminal
# the same objects are rendered as a few plain lines by frostline_human.py. --json/-v/-q are accepted anywhere.
import frostline_human as H   # noqa: E402
import frostline_ui as U      # noqa: E402
ARGV, GFLAGS = H.strip_global_flags(sys.argv[1:])
HUMAN = not H.wants_json(GFLAGS['json'])
UIO = U.UI(json_out=not HUMAN, verbose=GFLAGS['verbose'], quiet=GFLAGS['quiet'])


class Fail(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# ------------------------------------------------------------------------------------------------ output / session

def emit(obj, stream=None):
    obj.setdefault('ms', round((time.time() - T_START) * 1000, 1))
    transcript(obj)
    if HUMAN and stream is None:
        if obj.get('ok', True) is False and obj.get('error'):
            lines = H.failure(UIO, obj.get('cmd'), obj.get('error'), obj.get('message'), obj)
            print('\n'.join(lines), file=sys.stderr, flush=True)
        elif not GFLAGS['quiet'] or obj.get('cmd') in ('ui-tree', 'find', 'apps', 'status'):
            lines = H.render(UIO, obj.get('cmd'), obj, CFG)
            if lines:
                print('\n'.join(lines), flush=True)
        return
    text = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    print(text, file=stream or sys.stdout, flush=True)


def transcript(obj):
    try:
        s = json.loads(SESSION.read_text())
        run = Path(s['run'])
        if run.is_dir():
            with open(run / 'agent-calls.jsonl', 'a') as f:
                f.write(json.dumps({'t': round(T_START, 3), 'argv': CALL['argv'], 'result': obj},
                                   ensure_ascii=False, separators=(',', ':')) + '\n')
    except (OSError, ValueError, KeyError):
        pass


def read_session():
    try:
        return json.loads(SESSION.read_text())
    except (OSError, ValueError):
        return None


def write_session(s):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = SESSION.with_suffix('.tmp.%d' % os.getpid())
    tmp.write_text(json.dumps(s, indent=1) + '\n')
    os.rename(tmp, SESSION)


def pid_argv(pid):
    try:
        return open('/proc/%d/cmdline' % pid, 'rb').read().split(b'\0')[:-1]
    except (OSError, TypeError):
        return None


def supervisor_alive(s):
    a = pid_argv(s.get('supervisor_pid'))
    return bool(a) and any(x.endswith(b'frostline.py') for x in a) and b'_supervise' in a and s['id'].encode() in a


def live_session(need_ready=True):
    s = read_session()
    if not s or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        raise Fail('no-session', 'no app is running', state=(s or {}).get('state'))
    if need_ready and s.get('state') != 'ready':
        raise Fail('no-session', 'session is %s, not ready' % s.get('state'), state=s.get('state'))
    return s


def app_pid(s):
    try:
        pid = int((Path(s['frames']) / 'client-pid.txt').read_text().strip())
        return pid if os.path.exists('/proc/%d' % pid) else None
    except (OSError, ValueError, KeyError):
        return None


def frames(s):
    return Path(s['frames'])


def counter_path(s, name):
    return STATE / ('%s-%s.n' % (name, s['id']))


def counter_get(s, name):
    try:
        return int(counter_path(s, name).read_text())
    except (OSError, ValueError):
        return 1


def counter_set(s, name, value):
    tmp = counter_path(s, name).with_suffix('.tmp')
    tmp.write_text(str(value))
    os.rename(tmp, counter_path(s, name))


class Flock:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        STATE.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        os.close(self.fd)


# ------------------------------------------------------------------------------------------------ frames

def frame_bytes(s):
    try:
        with open(frames(s) / 'display.rgba', 'rb') as f:
            raw = f.read(FB_BYTES + 1)
        return raw if len(raw) == FB_BYTES else None
    except OSError:
        return None


def content_sha(raw):
    return hashlib.sha256(raw[STATUS_ROWS * ROW:]).hexdigest() if raw else None


_FIXTURES = {}


def fixture(s=None):
    """canon4.11 H13: the session's app fixture from the lab harness (stack/harness/demoapp.py for the lab's DemoApp
    product session), or None for a generic app and in installed mode. App-specific logic lives only there."""
    s = s if s is not None else (read_session() or {})
    key = bool(s.get('app'))
    if key not in _FIXTURES:
        _FIXTURES[key] = FC.fixture(CFG, s)
    return _FIXTURES[key]


def tabbar(raw, s=None):
    f = fixture(s)
    return bool(f) and f.tabbar(raw, ROW)


def known_frame(full, s=None):
    f = fixture(s)
    return bool(f) and full in f.KNOWN


def app_executable(s):
    f = fixture(s)
    return (s.get('app') or {}).get('executable') or (f.EXECUTABLE if f else None)


def png_bytes(raw, level=1):
    rows = b''.join(b'\x00' + raw[y * ROW:(y + 1) * ROW] for y in range(SCREEN_H))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', SCREEN_W, SCREEN_H, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows, level)) + chunk(b'IEND', b''))


def wait_home(s, timeout, poll=0.5, settle=3, tabbar_grace=120.0):
    """drive.py's home test: content (rows >= 100) equal over `settle` samples 0.5 s apart, not a launcher/splash frame,
    the tab bar drawn (waived after tabbar_grace s)."""
    t0 = time.time()
    deadline = t0 + timeout
    last, same, anchor = None, 0, None
    # lab 4 L4-0100: a generic app's first-launch readiness takes L4-0095's rule too: a frame within HOME_STABLE_SHARE of the
    # streak's first frame counts as unchanged (a spinner or a blinking caret kept apps from byte equality).
    share = HOME_STABLE_SHARE if s.get('app') else 0
    while time.time() < deadline:
        raw = frame_bytes(s)
        if raw:
            cur = content_sha(raw)
            full = hashlib.sha256(raw).hexdigest()
            body = raw[STATUS_ROWS * ROW:]
            steady = cur == last or (share > 0 and anchor is not None and small_change(anchor, body, int(len(body) // 4 * share)))
            if steady and not known_frame(full, s) and (tabbar(raw, s) or time.time() - t0 > tabbar_grace):
                same += 1
                if same >= settle:
                    return time.time() - poll * settle, full
            else:
                same = 0
                if not steady:
                    last, anchor = cur, body
        if s.get('_check_alive') and not s['_check_alive']():
            return None, None
        time.sleep(poll)
    return None, None


def home_tree(s, timeout=3.0):
    """home with data, from the observer tree: the app fixture's criterion (DemoApp: harness/demoapp.py home_ready)."""
    f = fixture(s)
    if not f:
        return False
    try:
        nodes = name_tabs(text_cmd(s, 'tree', '', timeout=timeout).get('nodes', []), s)
    except Fail:
        return False
    return f.home_ready([n.get('label') or n.get('text') or '' for n in nodes if n.get('vis')])


def _milestone_lines(path, offset):
    try:
        with open(path, 'rb') as fh:
            fh.seek(offset)
            data = fh.read()
            return data, offset + len(data)
    except OSError:
        return b'', offset


class ReadyWatch:
    """canon4.11 H13 (causal readiness, audit rank 13): a generic app is ready when it says so: the observer's ui-ready
    milestone (P115: active, a foreground-active scene's visible key window with its root view loaded and laid out, the main
    run loop idle after Core Animation's commit), then the next presented frame. The app's stderr is read from `offset`
    (a relaunch starts at the current end). No marker within `grace` s: frame-stable fallback, with the reason recorded."""
    def __init__(self, s, grace=60.0, from_end=False):
        self.s, self.grace, self.t0 = s, grace, time.time()
        self.path, self.offset, self.from_end = None, 0, from_end
        self.marker = self.detail = None
        self.pixel = self.tree = None   # HomeWatch interface: pixel = frame-stable time, tree = ui-ready time
        self.sha, self.by, self.reason = None, None, None
        self.last, self.same = None, 0
        self.anchor = None   # lab 4 L4-0095: body of the streak's first frame
        self.first_ui = None   # canon4.11 (lab 4 L4-0043): first nonblank frame with a scene context

    def _find(self):
        if self.path is None:
            # canon4.14 (L4-0097): a device's own run, never the newest one on the host. canon4.18: the default device too
            # (the background cache build is a concurrent device); the newest run since t_up only when the link is missing
            own = None if self.s.get('app_run') else own_app_run(self.s)
            if self.s.get('app_run') or own or DEVICE:
                run = self.s.get('app_run') or (str(own) if own else None)
            else:
                run = str(_app_run_since(self.s.get('t_up', self.t0))) if _app_run_since(self.s.get('t_up', self.t0)) else None
            if run and Path(run, 'stderr.log').is_file():
                self.path = Path(run, 'stderr.log')
                if self.from_end:
                    self.offset = self.path.stat().st_size
        return self.path

    def poll(self):
        now = time.time()
        if self.tree is None and self._find():
            data, self.offset = _milestone_lines(self.path, self.offset)
            m = re.search(rb'frostline-milestone name=ui-ready ([^\n]*)', data)
            if m:
                self.marker, self.detail = now, m.group(1).decode(errors='replace')[:300]
                start = content_sha(frame_bytes(self.s))
                for _ in range(10):   # the next presented frame (the settled tree was committed before the marker)
                    time.sleep(0.1)
                    if content_sha(frame_bytes(self.s)) != start:
                        break
                raw = frame_bytes(self.s)
                self.tree, self.sha, self.by = time.time(), hashlib.sha256(raw).hexdigest() if raw else None, 'ui-ready'
        raw = frame_bytes(self.s) if (self.first_ui is None or (self.tree is None and now - self.t0 > self.grace)) else None
        body = raw[STATUS_ROWS * ROW:] if raw else b''
        content = bool(body) and body != body[:4] * (len(body) // 4) and context_id(frames(self.s)) is not None   # L4-0043
        if content and self.first_ui is None:
            self.first_ui = now
        if self.tree is None and now - self.t0 > self.grace:
            if raw and content:
                cur = content_sha(raw)
                # lab 4 L4-0095: a blinking caret or a spinner (L4-0094) is "unchanged" (<= HOME_STABLE_SHARE of the body vs the streak's first frame)
                if cur == self.last or (HOME_STABLE_SHARE > 0 and small_change(self.anchor, body, int(len(body) // 4 * HOME_STABLE_SHARE))):
                    self.same += 1
                    if self.same >= 3 and self.pixel is None:
                        self.pixel, self.sha, self.by = now - 1.5, hashlib.sha256(raw).hexdigest(), 'frame-stable'
                        ms = boot_breakdown(self.s, None).get('milestones') or {}
                        self.reason = 'no ui-ready milestone within %.0f s (seen: %s)' % (self.grace, ', '.join(ms) or 'none')
                else:
                    self.same, self.last, self.anchor = 0, cur, body

    def ready(self):
        return self.tree or self.pixel


def small_change(a, b, limit):
    """lab 4 L4-0095: at most `limit` pixels differ between two equal-length framebuffer bodies (rows compared first, pixels
    only in differing rows; stops at limit + 1)"""
    if a is None or b is None or len(a) != len(b):
        return False
    n = 0
    for y in range(0, len(a), ROW):
        ra, rb = a[y:y + ROW], b[y:y + ROW]
        if ra == rb:
            continue
        for x in range(0, len(ra), 4):
            if ra[x:x + 4] != rb[x:x + 4]:
                n += 1
                if n > limit:
                    return False
    return True


# lab 4 L4-0095: a frame counts as unchanged for the generic home test when at most this share of the body's pixels differ from
# the first frame of the streak. With L4-0094 commit-free animations run as on a device, so a focused text field's caret blinks
# (2x32 px and its fades), a spinner turns, and a glass field's luma follows them: the screen is never byte-identical for 0.75 s
# (MEASURED: three Ice Cubes warm relaunches reached first UI in 4.3 s but timed out at "home not ready within 100 s"). The
# streak is anchored at its first frame, so a slow continuous change still resets it. FROSTLINE_HOME_STABLE_PCT=0 restores
# byte equality.
HOME_STABLE_SHARE = float(os.environ.get('FROSTLINE_HOME_STABLE_PCT', '0.25')) / 100


class HomeWatch:
    """Tracks both home criteria from first UI: 'pixel' = drive.py's (content rows >= 100 equal over 4 samples 0.5 s
    apart, not a launcher/splash frame, tab bar drawn) and 'tree' = home_tree(). ready() = the first one met."""
    def __init__(self, s, tree_period=1.0):
        self.s, self.tree_period = s, tree_period
        self.pixel = self.tree = None
        self.last, self.same, self.next_tree, self.t0 = None, 0, 0.0, time.time()
        self.anchor = None   # lab 4 L4-0095: body of the streak's first frame
        self.sha = None

    def poll(self):
        now = time.time()
        if self.pixel is None:
            raw = frame_bytes(self.s)
            if raw:
                cur = content_sha(raw)
                full = hashlib.sha256(raw).hexdigest()
                if cur == self.last and not known_frame(full, self.s) and (tabbar(raw, self.s) or now - self.t0 > 120):
                    self.same += 1
                    if self.same >= 3:
                        self.pixel, self.sha = now - 1.5, full
                else:
                    self.same, self.last = 0, cur
        if self.tree is None and now >= self.next_tree:
            self.next_tree = now + self.tree_period
            if home_tree(self.s):
                self.tree = now

    def ready(self):
        hits = [t for t in (self.pixel, self.tree) if t]
        return min(hits) if hits else None


def context_id(fr):
    rows = sorted(fr.glob('uis-initialization-*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in rows[:200]:
        try:
            value = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        for holder in (value.get('frame') or {}, value):
            if not isinstance(holder, dict):
                continue
            snap = holder.get('snapshot')
            layers = holder.get('scene_layers') or (snap.get('layers') if isinstance(snap, dict) else None)
            for layer in layers or []:
                if layer.get('is_ca_context') and int(layer.get('level', 0)) == 0 and int(layer.get('context_id') or 0):
                    return int(layer['context_id'])
    return None


# ------------------------------------------------------------------------------------------------ input channels

def step(kind, x=0.0, y=0.0, delay=0, arg=0, reserved=0):
    return struct.pack('<IIddII', kind, int(delay), float(x), float(y), arg, reserved)


def plan_tap(x, y, hold_ms=80):
    return [step(STEP_DOWN, x, y, hold_ms), step(STEP_UP, x, y, 0)]


def plan_swipe(x0, y0, x1, y1, ms):
    # lab 4 L4-0078: moves at the digitizer rate of the iPhone the display models (120 Hz, 8 ms), not at the display rate.
    # UIKit hands touches to the app in one batch just before each frame (MEASURED by lab 4: 0.7-1.6 ms before the display
    # link fires), so 60 Hz moves beat against 60 Hz frames: some frames got two moves and the next none.
    moves = max(4, min(120, int(ms // 8)))
    # lab 4 L4-0076: integer step delays that sum to the plan's own rate (300 ms / 18 moves alternates 16 and 17 ms);
    # one rounded delay (17 ms = 58.8 Hz) drifted against 60 Hz frames. The injector keeps these on an absolute schedule (L4-0073).
    due = lambda i: int(round(i * ms / float(moves)))
    per = lambda i: max(1, due(i + 1) - due(i))
    out = [step(STEP_DOWN, x0, y0, per(0))]
    for i in range(1, moves + 1):
        t = i / float(moves)
        out.append(step(STEP_MOVE, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, per(i)))
    out.append(step(STEP_UP, x1, y1, 0))
    return out


def plan_multitouch(paths, frame_ms=16):
    """lab 2 glass phase N: fingers = [[(t_ms, x, y), ...], ...] (each finger: its samples in time order; down at its first
    sample, up at its last). Frames every frame_ms from the first down to the last up, positions linearly interpolated; every
    finger in contact is in every frame (moved or stationary), as a device reports it."""
    if not paths or len(paths) > 5:
        raise Fail('usage', 'multitouch: 1..5 fingers')
    for f in paths:
        if len(f) < 2 or any(f[i + 1][0] < f[i][0] for i in range(len(f) - 1)):
            raise Fail('usage', 'multitouch: each finger needs >= 2 samples in time order')
    t0 = min(f[0][0] for f in paths); t1 = max(f[-1][0] for f in paths)
    ticks = sorted(set([t0 + k * frame_ms for k in range(int((t1 - t0) // frame_ms) + 1)] + [f[0][0] for f in paths] + [f[-1][0] for f in paths]))

    def at(f, t):
        for (ta, xa, ya), (tb, xb, yb) in zip(f, f[1:]):
            if ta <= t <= tb:
                u = 0.0 if tb == ta else (t - ta) / float(tb - ta)
                return xa + (xb - xa) * u, ya + (yb - ya) * u
        return f[-1][1], f[-1][2]
    out, last = [], {}
    if len(ticks) * (1 + len(paths)) > 500:
        raise Fail('usage', 'multitouch: too many frames (> 500 steps); raise frame_ms')
    for i, t in enumerate(ticks):
        fs = []
        for slot, f in enumerate(paths):
            if t < f[0][0] or t > f[-1][0] or last.get(slot) == 'up':
                continue
            x, y = at(f, t)
            ph = PH_DOWN if slot not in last else (PH_UP if t >= f[-1][0] else (PH_MOVE if (x, y) != last[slot] else PH_STAY))
            last[slot] = 'up' if ph == PH_UP else (x, y)
            fs.append(step(STEP_FINGER, min(max(x, 0.0), SCREEN_W - 0.5), min(max(y, 0.0), SCREEN_H - 0.5), 0, slot, ph))
        if not fs:
            continue
        delay = int(round(ticks[i + 1] - t)) if i + 1 < len(ticks) else 0
        out.append(step(STEP_TOUCH_FRAME, 0, 0, delay, len(fs)))
        out.extend(fs)
    return out


def plan_pinch(x, y, scale, ms, d0=None, angle=0.0):
    """two fingers on a line through (x, y) at angle (degrees), separation d0 -> d0 * scale over ms (scale > 1 spreads = zoom in)"""
    import math
    d0 = d0 or (60.0 if scale >= 1 else 160.0)
    c, s_ = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    n = max(4, min(40, int(ms // 16)))
    fingers = [[], []]
    for k in range(n + 1):
        t = ms * k / float(n)
        d = (d0 + (d0 * scale - d0) * (k / float(n))) / 2.0
        fingers[0].append((t + 30, x - c * d, y - s_ * d))
        fingers[1].append((t + 30, x + c * d, y + s_ * d))
    for f in fingers:   # both fingers rest 30 ms before and after (UIKit's pinch needs both touches down first)
        f.insert(0, (0.0, f[0][1], f[0][2]))
        f.append((f[-1][0] + 30, f[-1][1], f[-1][2]))
    return plan_multitouch(fingers)


def plan_keys(usages, hold_ms=30, gap_ms=40):
    out = []
    for u in usages:
        out.append(step(STEP_KEY_DOWN, delay=hold_ms, arg=0x07, reserved=u))
        out.append(step(STEP_KEY_UP, delay=gap_ms, arg=0x07, reserved=u))
    return out


def hid_keys(text):
    """[(usage, shift)] for every character of text, or None when one has no US-keyboard key (lab 4 L4-0108)."""
    out = []
    for c in text:
        k = (USAGES[c], False) if c in USAGES else HID_EXTRA.get(c)
        if k is None:
            return None
        out.append(k)
    return out


def plan_text_keys(keys, hold_ms=30, gap_ms=40):
    out = []
    for u, shift in keys:
        if shift:
            out.append(step(STEP_KEY_DOWN, delay=10, arg=0x07, reserved=HID_SHIFT))
        out += plan_keys([u], hold_ms, 10 if shift else gap_ms)
        if shift:
            out.append(step(STEP_KEY_UP, delay=gap_ms, arg=0x07, reserved=HID_SHIFT))
    return out


def stall_request(s, trigger, **detail):
    """canon4.7 H09: ask stack/tools/stallsnap.py (started by the supervisor) for a thread + microthread snapshot.
    Automatic triggers use their first occurrence only; the snapshotter caps the rest."""
    try:
        run = Path(s['run'])
        marker = run / ('stallsnap-%s.sent' % trigger)
        if trigger != 'manual' and marker.exists():
            return None
        (run / 'stallsnap.req').write_text(json.dumps(dict(detail, trigger=trigger, wall=time.time())))
        if trigger != 'manual':
            marker.write_text('')
        return str(run / 'stallsnap')
    except (OSError, KeyError):
        return None


def send_plan(s, steps, timeout=10.0):
    """Writes frostline-input-plan-<n>.bin (n = the session's next index, under the input lock) and waits for the
    injector's frostline-plan-result-<n>.json. Retries once with a re-read context id on an abort."""
    fr = frames(s)
    for attempt in (1, 2):
        with Flock(STATE / 'input.lock'):
            n = counter_get(s, 'plan')
            while (fr / ('frostline-input-plan-%d.bin' % n)).exists():
                n += 1
            try:
                ctx = int(counter_path(s, 'context').read_text())
            except (OSError, ValueError):
                # lab 2 wave 1b (H13): a generic app may reach ready before its first uis-initialization row; resolve now
                ctx = s.get('context') or context_id(fr)
                if not ctx:
                    raise Fail('error', 'no CA context id yet (no uis-initialization row with a level-0 context)')
                ctx = int(ctx)
            payload = struct.pack('<IIII', PLAN_MAGIC, 2, ctx, len(steps)) + b''.join(steps)
            fd = os.open(fr / ('frostline-input-plan-%d.bin' % n), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            counter_set(s, 'plan', n + 1)
        result = fr / ('frostline-plan-result-%d.json' % n)
        deadline = time.time() + timeout
        value = None
        while time.time() < deadline:
            try:
                value = json.loads(result.read_text())
                break
            except (OSError, ValueError):
                time.sleep(0.005)
        if value is None:
            if not app_pid(s):
                raise Fail('gone', 'app is not running', plan=n)
            stall_request(s, 'plan-timeout', plan=n)
            raise Fail('timeout', 'no injector result for plan %d' % n, plan=n)
        if value.get('status') == 'done' or attempt == 2:
            return n, value
        ctx = context_id(fr)
        if ctx:
            with Flock(STATE / 'input.lock'):
                counter_set(s, 'context', ctx)
    return n, value


def failure_detail(run):
    """canon4.11 (fresh-VM K4): the last lines of run.sh's log and of the DNS-SD build/patch-check stderr, with paths."""
    out = []
    for p in (run / 'run-sh.log', run / 'run' / 'dns-build.stderr'):
        try:
            lines = [l for l in p.read_text(errors='replace').strip().splitlines() if l.strip()]
        except OSError:
            continue
        if lines:
            out.append('%s: %s' % (p, ' | '.join(lines[-3:])[-400:]))
    return '; '.join(out) or 'see %s' % (run / 'run-sh.log')


def launch_controller_done(run):
    """canon4.10 H13: when the launch unit's worker has written completion.json, the tail of the runner's stderr (else None)."""
    try:
        rows = [json.loads(l) for l in (run / 'run' / 'launch.stdout').read_text().splitlines() if l.startswith('{"controller"')]
        ctl = Path(rows[-1]['controller'])
        if not (ctl / 'completion.json').exists():
            return None
        tail = (ctl / 'app.stderr').read_text(errors='replace')[-700:].strip().splitlines()
        # canon4.11 (fresh-VM K4): the runner's own reason and where it is (result.json of the app run)
        done = json.loads((ctl / 'completion.json').read_text())
        if done.get('app_run') and (Path(done['app_run']) / 'result.json').is_file():
            res = json.loads((Path(done['app_run']) / 'result.json').read_text())
            if res.get('error'):
                return '%s (%s/result.json)' % (res['error'][:600], done['app_run'])
        return ' | '.join(tail[-4:]) or 'runner exited (see %s/app.stderr)' % ctl
    except (OSError, ValueError, IndexError, KeyError):
        return None


def text_cmd(s, verb, argument='', timeout=10.0):
    fr = frames(s)
    with Flock(STATE / 'text.lock'):
        n = counter_get(s, 'text')
        while any((fr / (pat % n)).exists() for pat in ('frostline-text-cmd-%d.txt', 'frostline-text-cmd-%d.taken',
                                                         'frostline-text-result-%d.json')):
            n += 1
        tmp = fr / ('.frostline-text-cmd-%d.tmp' % n)
        tmp.write_text(verb + '\n' + str(argument))
        os.rename(tmp, fr / ('frostline-text-cmd-%d.txt' % n))
        counter_set(s, 'text', n + 1)
    result = fr / ('frostline-text-result-%d.json' % n)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return json.loads(result.read_text())
        except (OSError, ValueError):
            time.sleep(0.005)
    if not app_pid(s):
        raise Fail('gone', 'app is not running', text_cmd=n)
    stall_request(s, 'text-timeout', text_cmd=n, verb=verb)
    raise Fail('timeout', 'no observer result for text command %d (%s)' % (n, verb), text_cmd=n)


def forget_files(fr, names):
    for name in names:
        try:
            (fr / name).unlink()
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------ up / supervisor / down

APPS = R / 'frostline-apps'
GENERIC_KIND = 'frostline-generic-simulator-app-input'


def _verdict_helper():
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location('verdict_store', Path(__file__).resolve().parent / 'verdict_store.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):
        return None


def stage_app(path):
    """lab 2 wave 1 (H11): stage a simulator .app as a generic app input for the runner (P75): APPS/<bundle id>-<digest>/
    receipt.json + expanded/<Name>.app (a copy; the source is only read). The receipt lists every entry (path, kind, mode,
    bytes, sha256, symlink target) the way the DemoApp product receipt does; bundle id and executable come from
    Info.plist. An existing staging dir with the same inventory is reused."""
    import plistlib, shutil, stat as st_
    src = Path(path).resolve(strict=True)
    if not src.is_dir() or src.suffix != '.app':
        raise Fail('usage', '--app must name a .app directory: %s' % src)
    info = plistlib.loads((src / 'Info.plist').read_bytes())
    bid, exe = info.get('CFBundleIdentifier'), info.get('CFBundleExecutable')
    if not bid or not exe or not (src / exe).is_file():
        raise Fail('usage', 'Info.plist lacks CFBundleIdentifier/CFBundleExecutable or the executable is missing', bundle_id=bid, executable=exe)
    entries = []
    verdict_helper = _verdict_helper()
    verdicts = verdict_helper.store() if verdict_helper else None
    for p in sorted(src.rglob('*')):
        rel = str(p.relative_to(src)); m = p.lstat()
        if p.name.startswith('._') or p.name == '.DS_Store':   # canon4.10: macOS tar AppleDouble / Finder files are not bundle content
            continue
        e = {'path': rel, 'mode': st_.S_IMODE(m.st_mode)}
        if st_.S_ISLNK(m.st_mode):
            e.update(kind='symlink', target=os.readlink(p))
        elif st_.S_ISDIR(m.st_mode):
            e.update(kind='directory')
        elif st_.S_ISREG(m.st_mode):
            if verdicts is not None:   # lab 4 L4-0050: identity-keyed full-hash verdict (tools/verdict_store.py)
                e.update(kind='file', bytes=m.st_size, sha256=verdicts.sha(p))
                entries.append(e)
                continue
            h = hashlib.sha256()
            with open(p, 'rb') as f:
                for b in iter(lambda: f.read(1 << 20), b''):
                    h.update(b)
            e.update(kind='file', bytes=m.st_size, sha256=h.hexdigest())
        else:
            raise Fail('usage', 'unsupported entry in the app: %s' % rel)
        entries.append(e)
    receipt = {'kind': GENERIC_KIND, 'app': str(src), 'app_name': src.name, 'bundle_id': bid, 'executable': exe,
               'version': info.get('CFBundleShortVersionString'), 'minimum_os': info.get('MinimumOSVersion'),
               'platforms': info.get('CFBundleSupportedPlatforms'), 'entries': entries,
               'embedded_js_bundle': any(e['path'] == 'main.jsbundle' for e in entries),
               'note': 'staged by frostline up --app (lab 2 wave 1 H11); app bytes unchanged'}
    if verdict_helper:
        verdict_helper.flush()
    body = (json.dumps(receipt, indent=1, sort_keys=True) + '\n').encode()
    digest = hashlib.sha256(body).hexdigest()
    d = APPS / ('%s-%s' % (re.sub(r'[^0-9A-Za-z.-]', '_', bid), digest[:12]))
    if (d / 'receipt.json').is_file() and hashlib.sha256((d / 'receipt.json').read_bytes()).hexdigest() == digest:
        return d, digest, receipt
    tmp = APPS / ('.stage-%d' % os.getpid())
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / 'expanded').mkdir(parents=True)
    shutil.copytree(src, tmp / 'expanded' / src.name, symlinks=True, copy_function=shutil.copy2,
                    ignore=shutil.ignore_patterns('._*', '.DS_Store'))   # canon4.10: as in the receipt
    for e in entries:   # copytree keeps modes; re-check the inventory against the receipt before it is used
        q = tmp / 'expanded' / src.name / e['path']
        assert st_.S_IMODE(q.lstat().st_mode) == e['mode'], e['path']
    (tmp / 'receipt.json').write_bytes(body)
    if d.exists():
        shutil.rmtree(d)
    os.rename(tmp, d)
    return d, digest, receipt


def _bg_processes():
    """canon4.15: pids of the live background shared-cache build (device bgcache): its systemd app unit's processes (by cgroup)
    and every descendant of its supervisor."""
    try:
        s = json.loads((AGENT_ROOT / 'devices' / BG_DEVICE / 'session.json').read_text())
    except (OSError, ValueError):
        return set()
    if s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return set()
    out = set(_descendants(s.get('supervisor_pid')))
    try:
        unit = re.search(r'"unit": "([^"]+)"', (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
    except (OSError, AttributeError, KeyError, TypeError):
        return out
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                if ('/' + unit) in open('/proc/%s/cgroup' % p).read():
                    out.add(int(p))
            except OSError:
                pass
    return out


def _bg_unit():
    """canon4.15: the live background build's systemd app unit, or None"""
    try:
        s = json.loads((AGENT_ROOT / 'devices' / BG_DEVICE / 'session.json').read_text())
        if s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
            return None
        return re.search(r'"unit": "([^"]+)"', (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


BG_FROZEN = AGENT_ROOT / 'bgcache.frozen'
BG_HOLD_S = 300        # canon4.16: during its generation the build stays paused this long after the user's last launch or down
BG_FROZEN_MAX_S = 420  # canon4.16: ... for at most this long in all per build (the builder's wall-clock limit is 900 s)


def _bg_frozen_rec():
    try:
        return json.loads(BG_FROZEN.read_text())
    except (OSError, ValueError):
        return None


def _bg_frozen_write(rec):
    try:
        tmp = BG_FROZEN.with_name('bgcache.frozen.%d' % os.getpid())
        tmp.write_text(json.dumps(rec) + '\n')
        os.replace(tmp, BG_FROZEN)
    except OSError:
        pass


def _bg_freeze():
    """canon4.15: pause the background shared-cache build while a foreground launch boots (same CPUs and disk).
    canon4.16: a build already paused (held) stays paused; the record notes this launch."""
    unit = _bg_unit() if INSTALLED else None
    if not unit:
        return None
    rec = _bg_frozen_rec()
    if not (rec and rec.get('unit') == unit):
        try:
            r = subprocess.run(['systemctl', '--user', 'freeze', unit], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode:
            return None
        rec = {'unit': unit, 'since': time.time()}
    rec.update(t=time.time(), pid=os.getpid(), launching=True)
    _bg_frozen_write(rec)
    return unit


def _bg_thaw():
    """resume the background build now"""
    rec = _bg_frozen_rec()
    if not rec:
        return
    try:
        subprocess.run(['systemctl', '--user', 'thaw', rec['unit']], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired, KeyError):
        pass
    try:
        BG_FROZEN.unlink()
    except OSError:
        pass
    b = _bg_record()   # canon4.16: the build's frozen time so far
    if b and rec.get('since'):
        b['frozen_s'] = round((b.get('frozen_s') or 0) + max(0.0, time.time() - rec['since']), 1)
        _bg_write(b)


def _bg_generating():
    """canon4.16: True while the build is inside its cache generation (the input copy and the builder): a staging directory"""
    try:
        return any(p.name.count('.staging-') for p in (CFG.protected / 'dyld').iterdir())
    except OSError:
        return False


def _bg_hold_end(rec):
    """canon4.16: when the current hold must end: BG_HOLD_S from now, within the build's BG_FROZEN_MAX_S"""
    left = BG_FROZEN_MAX_S - (_bg_record().get('frozen_s') or 0)
    return min(time.time() + BG_HOLD_S, rec.get('since', time.time()) + left)


def _bg_fg_live():
    """canon4.16: True while a foreground session (solo, or a device other than bgcache) is booting or running"""
    paths = [AGENT_ROOT / 'session.json']
    try:
        paths += [d / 'session.json' for d in (AGENT_ROOT / 'devices').iterdir() if d.name != BG_DEVICE]
    except OSError:
        pass
    for p in paths:
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
            return True
    return False


def _bg_hold():
    """canon4.16: after a foreground launch or down, during the build's generation: keep it paused BG_HOLD_S more (the user's next
    launch finds its pages still in memory), within BG_FROZEN_MAX_S per build; otherwise resume it now."""
    rec = _bg_frozen_rec()
    if not rec:
        return
    end = _bg_hold_end(rec)
    if not _bg_generating() or end <= time.time():
        _bg_thaw()
        return
    rec.update(launching=False, hold_until=end)
    _bg_frozen_write(rec)


def _bg_release_if_due():
    """canon4.16 (replaces canon4.15's stale-only thaw): resume the build when no launch is booting (the launching CLI is gone or
    180 s passed) and: it is outside its generation, or its frozen time is used up, or the hold ended with no foreground session."""
    rec = _bg_frozen_rec()
    if not rec:
        return
    now = time.time()
    booting = rec.get('launching') and now - rec.get('t', 0) < 180 and Path('/proc/%s' % rec.get('pid')).exists()
    if booting:
        return
    if not _bg_generating() or now >= _bg_hold_end(rec) or (now >= rec.get('hold_until', 0) and not _bg_fg_live()):
        _bg_thaw()


def preflight():
    avail = os.statvfs(R if R.exists() else '/')   # canon4.11 H13: the state file system, FC.min_free_gb()
    free_gb = avail.f_bavail * avail.f_frsize / 1e9
    need = FC.min_free_gb(CFG)
    if free_gb < need or (not INSTALLED and os.statvfs('/').f_bavail * os.statvfs('/').f_frsize / 1e9 < 50):
        raise Fail('disk', '%s has %.1f GB free (< %.0f; FROSTLINE_MIN_FREE_GB)' % (R, free_gb, need))
    # lab 4 L4-0097: a device shares the host with other devices by design; the solo path still refuses any live launch,
    # and the host LAUNCH.lock (shared by devices, exclusive for the solo session) keeps solo runs alone
    bg = _bg_processes() if not DEVICE else set()   # canon4.15: the background shared-cache build shares the host by design
    for name in (() if DEVICE else (b'mldr', b'DisplayHost')):
        for p in os.listdir('/proc'):
            if p.isdigit() and int(p) not in bg:
                try:
                    if open('/proc/%s/comm' % p, 'rb').read().strip() == name:
                        raise Fail('busy', 'another launch is live (%s pid %s)' % (name.decode(), p))
                except OSError:
                    pass
    return free_gb


def cmd_selftest(a):
    """canon4.10: kit + setup outputs + systemd --user + CPU set + disk, without launching (install.sh step 9)."""
    checks = {}

    def check(name, fn):
        try:
            checks[name] = fn()
        except Exception as e:   # every failure is reported, none hides the others
            checks[name] = {'ok': False, 'error': repr(e)[:400]}

    def kit():
        verifier = CANON / 'tools/kit_verify.py' if INSTALLED else CANON / 'seal.py'
        v = subprocess.run(['python3', '-B', str(verifier), 'verify'], capture_output=True, text=True, cwd=CANON)
        return {'ok': v.returncode == 0, 'tail': (v.stdout + v.stderr).strip().splitlines()[-3:]}

    def machine():
        if not INSTALLED:
            return {'ok': True, 'lab': True}
        m = json.loads((R / 'machine.json').read_text())
        return {'ok': True, 'derived': sorted(m['derived']), 'xctest': 'additions-xct' in m['derived'], 'runtime': m['runtime_base']['path']}

    def systemd_user():
        env = dict(os.environ)
        env.setdefault('XDG_RUNTIME_DIR', '/run/user/%d' % os.getuid())
        p = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, text=True, env=env, timeout=20)
        return {'ok': p.returncode == 0, 'detail': (p.stderr or 'reachable').strip()[:200],
                'hint': None if p.returncode == 0 else 'sudo loginctl enable-linger %s' % os.environ.get('USER', 'frostline')}

    def cpus():
        cpu = FC.app_cpus(set())   # canon4.11 H13
        p = subprocess.run(['taskset', '-c', cpu, 'true'], capture_output=True, text=True)
        # canon4.11 (fresh-VM K2d): the runner itself must accept the set (its --cpu-list check), not only taskset
        runner = CANON / 'runner/run.py'
        if p.returncode == 0 and runner.is_file():
            q = subprocess.run(['python3', '-B', str(runner), '--cpu-list', cpu, '--help'], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, OS_ACTIVITY_MODE='disable'))
            if q.returncode:
                return {'ok': False, 'app_cpus': cpu, 'runner_refused': (q.stderr or q.stdout)[-300:]}
        return {'ok': p.returncode == 0, 'app_cpus': cpu, 'online': Path('/sys/devices/system/cpu/online').read_text().strip()}

    def disk():
        free = shutil.disk_usage(R).free / 1e9
        return {'ok': free >= 20, 'free_gb': round(free, 1), 'path': str(R)}

    import shutil
    def resources():   # canon4.11 H13: what this box gives a launch (CPUs, memory backstop, disk)
        r = FC.resources(CFG)
        return dict(r, ok=r['state_free_gb'] is None or r['state_free_gb'] >= r['min_free_gb'])

    for name, fn in (('kit', kit), ('machine', machine), ('systemd_user', systemd_user), ('cpus', cpus), ('disk', disk),
                     ('resources', resources)):
        check(name, fn)
    ok = all(c.get('ok') for c in checks.values())
    out = dict(ok=ok, state=str(R), home=str(CANON.parent), checks=checks)
    if not ok:
        raise Fail('error', 'selftest failed: ' + ', '.join(k for k, c in checks.items() if not c.get('ok')), **out)
    return out


READAHEAD_TOOL = Path(__file__).resolve().parent / 'readahead.py'


def readahead_dir():
    """lab 4 L4-0051: page working-set records (protected state root); None disables record and replay"""
    if os.environ.get('FROSTLINE_READAHEAD', 'on') == 'off':
        return None
    d = CFG.protected / 'readahead'   # canon4.11: the resolver's protected state root
    try:
        d.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        return None
    return d


def readahead_key(app):
    return hashlib.sha256(str(Path(app).resolve()).encode()).hexdigest()[:32] if app else 'default'


def readahead_order_key(app, variant):
    """lab 4 L4-0081: the first-touch order record is keyed to the app, the runtime base layer record (stack/runtime-base.json)
    and the launch variant (it selects the core and the compose paths)"""
    try:
        rt = hashlib.sha256((CANON / 'runtime-base.json').read_bytes()).hexdigest()
    except OSError:
        rt = 'none'
    src = json.dumps([str(Path(app).resolve()) if app else 'default', rt, variant or ''])
    return 'o' + hashlib.sha256(src.encode()).hexdigest()[:31]


def readahead_start(a):
    """lab 4 L4-0051/L4-0081: started before anything else in `up`. A recording launch (prewarm sets
    FROSTLINE_READAHEAD_TRACE=1) runs the first-touch tracer instead of a replay; it stops TAIL s after the supervisor
    creates the stop file at first UI. Otherwise replay the order record (two bounded readers), or the v1 working set."""
    ra = readahead_dir()
    if ra is None:
        return None
    app = getattr(a, 'app', None)
    v1, order = readahead_key(app), readahead_order_key(app, getattr(a, 'variant', None))
    if os.environ.get('FROSTLINE_READAHEAD_TRACE') == '1':
        stop = ra / ('.trace-%d.stop' % os.getpid())
        seeds = [str(p) for p in (ra / (v1 + '.marshal'), ra / (order + '.order.marshal')) if p.exists()]
        subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'trace', str(ra / (order + '.order.marshal')), str(stop)] + seeds,
                         stdout=open(ra / '.trace-last.json', 'wb'), stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True,
                         env=dict(os.environ, FROSTLINE_READAHEAD_TRACE_PID=str(os.getpid())))
        return str(stop)
    try:
        out = open(ra / '.replay-last.json', 'wb')   # the last replay's own summary (diagnostic)
    except OSError:
        out = subprocess.DEVNULL
    subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'replay-order', str(ra), order, v1],
                     stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return None


def _lock_device(name):
    """lab 4 L4-0097: the device's own LAUNCH.lock (exclusive, non-blocking): fd or None"""
    set_device(name)
    STATE.mkdir(parents=True, exist_ok=True)
    fd = os.open(LAUNCH_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def session_files():
    """lab 4 L4-0097: the solo session file and every device's"""
    out = [AGENT_ROOT / 'session.json']
    try:
        out += sorted(p / 'session.json' for p in (AGENT_ROOT / 'devices').iterdir() if p.is_dir())
    except OSError:
        pass
    return out


def live_sessions():
    out = []
    for p in session_files():
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
            out.append((p, s))
    return out


def host_cpus():
    """lab 4 L4-0099: the CPUs a launch on this host may use (the runner's rule: this cgroup's cpuset.cpus.effective, else
    every online CPU)"""
    def parse(text):
        out = set()
        for part in text.strip().split(','):
            if part:
                x, _, y = part.partition('-')
                out.update(range(int(x), int(y or x) + 1))
        return sorted(out)
    # lab 4 L4-0121: the nearest cgroup that has the cpuset file (a session scope often has none: the cpuset controller is
    # enabled on the slice, not the leaf), always intersected with this process's affinity. MEASURED lab 4 turn 29: with
    # user-1000.slice AllowedCPUs=0-3 the CLI's scope had no cpuset.cpus.effective, this fell back to every online CPU
    # (0-7), the background build was pinned to 6-7 and every build failed in preexec_fn (sched_setaffinity EINVAL).
    # The same holds for a CLI started under taskset or in a cpuset-limited container.
    try:
        affinity = set(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    cpus = None
    try:
        rel = next(l.split(':', 2)[2] for l in Path('/proc/self/cgroup').read_text().splitlines() if l.startswith('0::'))
        d = Path('/sys/fs/cgroup') / rel.strip().lstrip('/')
        while cpus is None and d != Path('/sys/fs'):
            f = d / 'cpuset.cpus.effective'
            if f.is_file() and f.read_text().strip():
                cpus = parse(f.read_text())
            d = d.parent
    except (OSError, StopIteration, ValueError):
        cpus = None
    if not cpus:
        try:
            cpus = parse(Path('/sys/devices/system/cpu/online').read_text())
        except (OSError, ValueError):
            cpus = list(range(os.cpu_count() or 1))
    return sorted(set(cpus) & affinity) or cpus if affinity else cpus


def cpu_text(cpus):
    """[0, 1, 2, 5] -> '0-2,5'"""
    out, cpus = [], sorted(cpus)
    i = 0
    while i < len(cpus):
        j = i
        while j + 1 < len(cpus) and cpus[j + 1] == cpus[j] + 1:
            j += 1
        out.append(str(cpus[i]) if i == j else '%d-%d' % (cpus[i], cpus[j]))
        i = j + 1
    return ','.join(out)


def cpu_blocks(host, n):
    """lab 4 L4-0099: n equal blocks of ceil(len(host)/n) contiguous CPUs (at least 2 when the host has 2 or more), spread
    evenly from the highest-numbered CPU down (CPU 0 takes most interrupts). When n does not divide the host, neighbouring
    blocks overlap by the fewest CPUs (8 CPUs, 3 devices: 5-7, 2-4, 0-2): every device gets the same budget. MEASURED on
    lab 4: a 2-CPU block costs a Wikipedia swipe 14 honest fps against a 3-CPU block, so near-equal disjoint blocks (3,3,2)
    penalise whichever device allocates last."""
    hi = sorted(host, reverse=True)
    n = max(1, min(n, len(hi) // 2 if len(hi) >= 2 else 1))
    size = -(-len(hi) // n)
    out = []
    for k in range(n):
        start = (k * (len(hi) - size) + (n - 1) // 2) // (n - 1) if n > 1 else 0
        b = sorted(hi[start:start + size])
        if b not in out:
            out.append(b)
    return out


def allocate_cpus(want, slots):
    """lab 4 L4-0099: this device's CPU budget. Called with devices/CPUS.lock held. Returns (cpus or None, record)."""
    host = host_cpus()
    if want == 'all':
        return None, {'mode': 'all', 'cpus': cpu_text(host), 'host': cpu_text(host)}
    if want and want not in ('auto', 'share'):
        if not re.fullmatch(r'[0-9]{1,4}(-[0-9]{1,4})?(,[0-9]{1,4}(-[0-9]{1,4})?)*', want):
            raise Fail('usage', '--cpus must be auto, all or a CPU list like 0-2,5')
        cpus = set()
        for part in want.split(','):
            x, _, y = part.partition('-')
            cpus.update(range(int(x), int(y or x) + 1))
        cpus = sorted(cpus)
        if not cpus or not set(cpus) <= set(host):
            raise Fail('usage', '--cpus %s is not within the host CPUs %s' % (want, cpu_text(host)))
        return cpus, {'mode': 'list', 'cpus': cpu_text(cpus), 'pool_cpus': len(cpus), 'host': cpu_text(host)}
    others = []
    for path, x in _sessions_reserving():
        if x.get('device') and x.get('device') != DEVICE and x.get('cpus'):
            others.append(x)
    live = [x for _, x in _sessions_reserving() if x.get('device') and x.get('device') != DEVICE]
    n = max(slots or 0, len(live) + 1)
    blocks = cpu_blocks(host, n)
    if want == 'share':   # shared CPUs, pools sized to the fair share (the smallest block)
        share = min(len(b) for b in blocks)
        return None, {'mode': 'share', 'cpus': cpu_text(host), 'pool_cpus': share, 'host': cpu_text(host), 'slots': n,
                      'live_devices': len(live)}
    # auto: live auto devices that already hold one of the new blocks keep it; the others are moved (re-pinned) to free
    # blocks; this device takes a free block (the largest left). Fixed pins (LIST) are only counted as used CPUs.
    free = list(blocks)
    keep, move = [], []
    for path, x in sorted(_reserving_paths(), key=lambda px: px[1].get('t_up', 0)):
        if not x.get('cpus') or x.get('device') == DEVICE:
            continue
        if (x.get('cpu_budget') or {}).get('mode') != 'auto':
            continue
        if sorted(x['cpus']) in free:
            free.remove(sorted(x['cpus'])); keep.append(x.get('device'))
        else:
            move.append((path, x))
    fixed = {c for x in others if (x.get('cpu_budget') or {}).get('mode') != 'auto' for c in x['cpus']}
    by_use = lambda b: (len(fixed & set(b)), -len(b), blocks.index(b))
    moved = {}
    for path, x in move:
        if not free:
            break
        b = min(free, key=by_use); free.remove(b)
        moved[x.get('device')] = repin_device(path, x, b, n)
    held = lambda b: sum(1 for x in others if set(x['cpus']) & set(b))
    pick = min(free, key=by_use) if free else min(blocks, key=lambda b: (held(b),) + by_use(b))   # more devices than blocks
    return pick, {'mode': 'auto', 'cpus': cpu_text(pick), 'pool_cpus': len(pick), 'host': cpu_text(host), 'slots': n,
                  'blocks': [cpu_text(b) for b in blocks], 'kept': keep, 'moved': moved,
                  'others': {x.get('device'): cpu_text(x['cpus']) for x in others}, 'shared_with_fixed': len(fixed & set(pick))}


def _reserving_paths():
    return _sessions_reserving()


def repin_device(path, x, cpus, n):
    """lab 4 L4-0099: move a live auto device to a new block: every process of its systemd app unit (app, darlingserver,
    DisplayHost, daemons) and every thread (taskset -a), then its session. Called with devices/CPUS.lock held. canon4.15:
    the apps' active CPU count follows (D110: darlingserver's host_info reads its own affinity) and DisplayHost's raster
    pool resizes to it within a second (P203). Limit (INFERRED, documented): a later `relaunch` of that device starts the
    new app on its launch-time CPU list."""
    out = {'from': cpu_text(x['cpus']), 'to': cpu_text(cpus), 'pids': 0, 'failed': 0}
    try:
        u = re.search(r'"unit": "([^"]+)"', (Path(x['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
        cg = subprocess.run(['systemctl', '--user', 'show', u, '-p', 'ControlGroup', '--value'], capture_output=True, text=True,
                            timeout=10).stdout.strip()
        pids = [int(v) for v in (Path('/sys/fs/cgroup' + cg) / 'cgroup.procs').read_text().split()] if cg else []
    except (OSError, AttributeError, KeyError, ValueError, subprocess.TimeoutExpired) as e:
        out['error'] = repr(e)[:200]
        pids = []
    pids += _descendants(x.get('supervisor_pid'))   # the device's processes outside the unit (supervisor, run.sh, monitor)
    for pid in pids:
        r = subprocess.run(['taskset', '-a', '-c', '-p', cpu_text(cpus), str(pid)], capture_output=True, text=True, timeout=10)
        out['pids'] += 1
        out['failed'] += 1 if r.returncode else 0
    try:
        cur = json.loads(path.read_text())
        if cur.get('id') == x.get('id'):
            cur['cpus'] = sorted(cpus)
            cur['cpu_budget'] = dict(cur.get('cpu_budget') or {}, cpus=cpu_text(cpus), slots=n, moved_at=time.time(),
                                     launch_cpus=(cur.get('cpu_budget') or {}).get('launch_cpus') or cpu_text(x['cpus']))
            tmp = path.with_suffix('.tmp-repin')
            tmp.write_text(json.dumps(cur, indent=1) + '\n')
            os.rename(tmp, path)
    except (OSError, ValueError) as e:
        out['session_error'] = repr(e)[:200]
    return out


def _descendants(root):
    """lab 4 L4-0099: root and every descendant process (from /proc/*/stat ppid), or [] without a root"""
    if not root:
        return []
    kids = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                st = open('/proc/%s/stat' % p).read()
                kids.setdefault(int(st[st.rindex(')') + 2:].split()[1]), []).append(int(p))
            except (OSError, ValueError, IndexError):
                pass
    out, todo = [], [int(root)]
    while todo:
        x = todo.pop()
        if x in out:
            continue
        out.append(x)
        todo += kids.get(x, [])
    return out


def _sessions_reserving():
    """lab 4 L4-0099: sessions whose CPU budget counts: live ones, and ones written in the last 10 min whose supervisor has
    not started yet (a concurrent `up` between allocation and the supervisor start)"""
    out = []
    for p in session_files():
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if s.get('state') in ('ended', 'failed'):
            continue
        if supervisor_alive(s) or (not s.get('supervisor_pid') and time.time() - s.get('t_up', 0) < 600):
            out.append((p, s))
    return out


def _unique_sid():
    base = time.strftime('agent-%Y%m%dT%H%M%S', time.gmtime()) + ('-' + DEVICE if DEVICE else '')   # L4-0097
    sid, n = base, 1
    while (RUNS / sid).exists():   # devx: two ups in the same second (or a failed one) no longer collide
        n += 1
        sid = '%s-%d' % (base, n)
    return sid


def _up_phase(s, run):
    """A plain word for where the launch is (live progress on a terminal): from the run's phases and processes."""
    try:
        ph = [json.loads(l).get('phase') for l in (run / 'run' / 'phases.jsonl').read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        ph = []
    names = set()
    for p in os.listdir('/proc'):
        if p.isdigit():
            c = _comm(p)
            if c in (b'darlingserver', b'mldr', b'DisplayHost'):
                names.add(c)
    if b'mldr' in names or b'DisplayHost' in names:
        return 'Starting the app'
    if b'darlingserver' in names:
        return 'Starting iOS'
    if 'launch-start' in ph:
        return 'Preparing the runtime'
    return 'Checking the kit'


def cmd_up(a):
    if getattr(a, 'target', None):
        if a.app:
            raise Fail('usage', 'give the app once: frostline up NAME (or --app PATH)')
        hit = H.resolve_app(CFG, a.target)
        if not hit:
            names = [x['name'] for x in H.list_apps(CFG)]
            raise Fail('not-found', 'no app called %r' % a.target, apps=names,
                       next='frostline add %s.app' % a.target if not names else 'frostline up %s' % (names[0] if ' ' not in names[0] else json.dumps(names[0])),
                       why=('Added apps: %s.' % ', '.join(names)) if names else 'No apps are added yet.')
        a.app = hit
    if getattr(a, 'app', None) and not (getattr(a, 'metro', False) or getattr(a, 'metro_url', None)):
        ls = H.launch_settings(a.app)   # canon4.16: the Metro an added dev-client build was added with
        if ls.get('metro_url'):
            a.metro_url = ls['metro_url']
            if not getattr(a, 'metro_bundle_sha256', None):
                a.metro_bundle_sha256 = ls.get('metro_bundle_sha256')
    lock_fd = host_fd = None
    if _DEV_ARG == 'auto':   # lab 4 L4-0097: first free d1..d16
        for n in range(1, DEVICE_MAX + 1):
            lock_fd = _lock_device('d%d' % n)
            if lock_fd is not None:
                s = read_session()
                if s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
                    os.close(lock_fd)
                    lock_fd = None
                    continue
                break
        if lock_fd is None:
            raise Fail('busy', 'no free device (d1..d%d all live)' % DEVICE_MAX)
    trace_stop = readahead_start(a)   # lab 4 L4-0051/L4-0081: before seal verify (canon4.12 r7)
    s = read_session()
    if s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
        running = Path((s.get('app') or {}).get('app_name') or 'an app').stem
        raise Fail('busy', '%s is already %s' % (running, 'running' if s.get('state') == 'ready' else s.get('state')), session=s.get('id'), device=DEVICE)
    free_gb = preflight()
    if lock_fd is None:
        if DEVICE:
            STATE.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(LAUNCH_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fail('busy', 'LAUNCH.lock is held by another launch' if not DEVICE else 'device %s is held by another launch' % DEVICE)
    if DEVICE and DEVICE != BG_DEVICE:   # lab 4 L4-0097: devices share the host; a solo session holds LAUNCH.lock exclusive and excludes them
        host_fd = os.open(HOST_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(host_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            raise Fail('busy', 'a solo launch holds LAUNCH.lock (devices wait for it to end)')
    # lab 4 L4-0095: launch namespaces left by runs whose runner died before its cleanup (stack/tools/nsprune.py: only
    # unmounted, unused, owned namespaces untouched for 30 min; never another live session's)
    # L4-0097: every live session's namespace (solo and devices) is kept
    keep = sorted({os.path.dirname(x['prefix']) for _, x in live_sessions() if x.get('prefix')})
    try:
        pr = subprocess.run(['python3', '-B', str(CANON / 'tools/nsprune.py'), 'stale', *keep], capture_output=True, text=True, timeout=900,
                            env=dict(os.environ, FROSTLINE_STATE=str(R)))
        ns_prune = json.loads(pr.stdout.strip().splitlines()[-1]) if pr.returncode == 0 and pr.stdout.strip() else {'rc': pr.returncode, 'stderr': pr.stderr[-300:]}
    except (subprocess.TimeoutExpired, ValueError) as e:
        ns_prune = {'error': repr(e)}
    verifier = CANON / 'tools/kit_verify.py' if INSTALLED else CANON / 'seal.py'   # canon4.10 H13: the kit + setup outputs
    v = subprocess.run(['python3', '-B', str(verifier), 'verify'], capture_output=True, text=True, cwd=CANON)
    if v.returncode:
        raise Fail('verify', verifier.name + ' verify failed', output=(v.stdout + v.stderr)[-600:])
    sid = a.name or _unique_sid()
    if not re.fullmatch(r'[0-9A-Za-z.-]+', sid):
        raise Fail('usage', 'name must match [0-9A-Za-z.-]+')
    run = RUNS / sid
    if run.exists():
        raise Fail('usage', 'run directory exists: %s' % run)
    run.mkdir(parents=True)
    app_seconds = {10: 600, 23: 1380, 60: 3600}[a.minutes]
    # canon4.10 H12 (lab 2 H14): scene appearance, the Mac status-bar override and extra app arguments become variant tokens
    extra = (['uis' + a.appearance] if getattr(a, 'appearance', None) else []) + (['sb941'] if getattr(a, 'status_bar_941', False) else []) + \
            ['arg.' + x.encode().hex() for x in (getattr(a, 'app_arg', None) or [])]
    if extra:
        a.variant = '+'.join(([a.variant] if a.variant else []) + extra)
    s = {'id': sid, 'state': 'booting', 'run': str(run), 'variant': a.variant or '', 'app_seconds': app_seconds,
         't_up': T_START, 'recipe_sha256': hashlib.sha256(RECIPE.read_bytes()).hexdigest(), 'sigtrace': bool(a.sigtrace),
         'doctor': bool(getattr(a, 'doctor', False)), 'ui_timeout': float(getattr(a, 'ui_timeout', None) or 300)}
    s['ns_prune'] = ns_prune   # lab 4 L4-0095
    if DEVICE:
        s['device'] = DEVICE   # lab 4 L4-0097
    if trace_stop:
        s['readahead_trace_stop'] = trace_stop   # lab 4 L4-0081: the supervisor creates it at first UI
    if getattr(a, 'app', None) and not getattr(a, 'xct', None) and not Path(a.app).is_dir():
        run.rmdir()
        raise Fail('usage', 'no app at %s' % a.app, next='frostline apps   (or: frostline add PATH.app)')
    if getattr(a, 'xct', None):   # canon4.9 H11: frostline test (an XCTest host / test root input, its run config)
        x = a.xct
        s['app'] = {'source': x['xctestrun'], 'dir': x['dir'], 'receipt_sha256': x['receipt_sha256'], 'bundle_id': x['bundle_id'],
                    'executable': x['executable'], 'app_name': x['app_name'], 'version': None, 'embedded_js_bundle': False, 'metro': False}
        s['xct'] = x['config']
    elif getattr(a, 'app', None):
        try:
            d, digest, rc = stage_app(a.app)
        except Fail:
            run.rmdir()
            raise
        s['app'] = {'display': (H.app_info(a.app) or {}).get('display'),
                    'source': str(Path(a.app).resolve()), 'dir': str(d), 'receipt_sha256': digest, 'bundle_id': rc['bundle_id'],
                    'executable': rc['executable'], 'app_name': rc['app_name'], 'version': rc.get('version'),
                    'embedded_js_bundle': rc['embedded_js_bundle'], 'metro': bool(getattr(a, 'metro', False) or getattr(a, 'metro_url', None)),
                    'metro_url': getattr(a, 'metro_url', None), 'metro_bundle_sha256': getattr(a, 'metro_bundle_sha256', None)}
    # lab 4 L4-0100: the CPU budget. Devices default to auto (a fair block); solo only with an explicit --cpus.
    want = getattr(a, 'cpus', None) or ('auto' if DEVICE else None)
    slots = getattr(a, 'slots', None) or int(os.environ.get('FROSTLINE_DEVICE_SLOTS', '0') or 0)
    cpu_fd = None
    if want:
        (AGENT_ROOT / 'devices').mkdir(parents=True, exist_ok=True)
        cpu_fd = os.open(AGENT_ROOT / 'devices' / 'CPUS.lock', os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(cpu_fd, fcntl.LOCK_EX)   # held until this session (with its budget) is written
        try:
            cpus, s['cpu_budget'] = allocate_cpus(want, slots)
        except Fail:
            os.close(cpu_fd)
            run.rmdir()
            raise
        if cpus is not None:
            s['cpus'] = cpus
    write_session(s)
    if cpu_fd is not None:
        os.close(cpu_fd)
    log = open(run / 'supervisor.log', 'ab')
    env = dict(os.environ, FROSTLINE_LOCK_FD=str(lock_fd), OS_ACTIVITY_MODE='disable')
    if DEVICE:
        env['FROSTLINE_DEVICE'] = DEVICE   # lab 4 L4-0097: the supervisor, run.sh and its children act for this device
    elif _bg_processes():   # canon4.15: the background shared-cache build is live: share UDP/5353 with its mdnsd (run.sh)
        env['FROSTLINE_SHARE_5353'] = '1'
    else:
        env.pop('FROSTLINE_SHARE_5353', None)
    env.pop('FROSTLINE_CPU_LIST', None)
    env.pop('FROSTLINE_CPU_BUDGET', None)
    if s.get('cpus'):
        env['FROSTLINE_CPU_LIST'] = cpu_text(s['cpus'])   # lab 4 L4-0100: run.sh -> launch.py -> the runner's --cpu-list
    elif (s.get('cpu_budget') or {}).get('mode') == 'share':
        env['FROSTLINE_CPU_BUDGET'] = str(s['cpu_budget']['pool_cpus'])   # L4-0100: -> the runner's --cpu-budget (pool size)
    # lab 4 L4-0100: with a pinned budget the supervisor and everything it starts outside the app unit inherit the device's CPUs
    pin = (lambda: os.sched_setaffinity(0, s['cpus'])) if s.get('cpus') else None
    if DEVICE != BG_DEVICE and not a.no_wait:   # canon4.15: the background cache build pauses while this launch boots (held below)
        _bg_release_if_due()
        s['bg_frozen'] = _bg_freeze()
    proc = subprocess.Popen(['python3', '-B', str(Path(__file__).resolve()), '_supervise', sid],
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                            pass_fds=(lock_fd,) + ((host_fd,) if host_fd is not None else ()), env=env, preexec_fn=pin)
    os.close(lock_fd)   # the supervisor's copy of the open file description keeps LAUNCH.lock
    if host_fd is not None:
        os.close(host_fd)   # L4-0097: and its shared hold on the solo LAUNCH.lock
    s['supervisor_pid'] = proc.pid
    write_session(s)
    if a.no_wait:
        return {'ok': True, 'session': sid, 'state': 'booting', 'run': str(run), 'disk_free_gb': round(free_gb, 1), 'device': DEVICE,
                'cpu_budget': s.get('cpu_budget')}
    deadline = time.time() + a.timeout
    stage = None
    frozen = s.get('bg_frozen')
    if UIO.live and not GFLAGS['quiet'] and not os.environ.get('FROSTLINE_NO_PROGRESS'):
        stage = UIO.stage('Launching %s' % ((s.get('app') or {}).get('display') or Path((s.get('app') or {}).get('app_name') or 'the app').stem)).__enter__()
    last_phase = 0.0
    try:
        while time.time() < deadline:
            s = read_session() or {}
            if s.get('state') in ('ready', 'failed', 'ended'):
                break
            if proc.poll() is not None and s.get('state') not in ('ready',):
                break
            if stage and time.time() - last_phase > 0.5:
                last_phase = time.time()
                stage.progress(0, None, '%s · %s' % (_up_phase(s, run), U.human_time(time.time() - T_START)))
            time.sleep(0.25)
    finally:
        if frozen:   # canon4.15; canon4.16: held BG_HOLD_S after the launch (resumed by _bg_release_if_due)
            _bg_hold()
        if stage:
            st = (read_session() or {}).get('state')
            stage.closed = True
            stage._stop.set()
            with UIO.lock:
                UIO.stage_open = None
                if UIO.live:
                    sys.stderr.write('\r\033[K')
                    sys.stderr.flush()
    s = read_session() or {}
    out = {'ok': s.get('state') == 'ready', 'session': sid, 'state': s.get('state'), 'run': str(run),
           'up_s': round(time.time() - T_START, 1), 'boot': s.get('boot'), 'context': s.get('context'),
           'app_seconds': app_seconds, 'disk_free_gb': round(free_gb, 1), 'app': s.get('app'), 'ui': s.get('ui', True),
           'ns_prune': s.get('ns_prune'), 'device': DEVICE, 'cpu_budget': s.get('cpu_budget')}
    if s.get('state') == 'ready' and s.get('ui') is False:
        raise Fail('launch-failed', '%s; the session is kept (screenshot, logs, snapshot, doctor); '
                   'end it with frostline down' % s.get('reason_ui', 'no first UI'), **out)
    if s.get('state') == 'ready':
        out['mcp'] = H.mcp_line(CFG)
        if DEVICE != BG_DEVICE:   # canon4.15: no shared cache for this view yet: build it in the background (bounded retries)
            try:
                bg = _cache_lazy(s, a)
                if bg:
                    out['shared_cache'] = bg
            except Exception:   # noqa: BLE001 - never fails a launch
                pass
        if HUMAN:   # devx: a person gets the first screen as a file at once (agents call screenshot themselves)
            try:
                raw = frame_bytes(s)
                if raw:
                    shots = R / 'shots'
                    shots.mkdir(parents=True, exist_ok=True)
                    p = shots / ('%s-%s.png' % (re.sub(r'[^0-9A-Za-z.-]+', '-', Path((s.get('app') or {}).get('app_name') or 'app').stem),
                                                time.strftime('%H%M%S')))
                    p.write_bytes(png_bytes(raw))
                    out['screenshot'] = str(p)
            except Exception:   # noqa: BLE001 - a screenshot is a convenience here
                pass
        return out
    if s.get('state') in ('failed', 'ended'):
        raise Fail('launch-failed', s.get('reason') or 'launch failed', **out)
    raise Fail('timeout', 'home not ready within %d s (session keeps booting; see status)' % a.timeout, **out)


def _run_created(p):
    """canon4.11: a runner directory's creation time from its name (YYYYMMDDTHHMMSSZ-xxxx). The old mtime >= start - 5 s window
    picked the previous launch's directory once teardown became fast (it is still written during its own down), so
    `frostline test` parsed the wrong log and reported a stall (MEASURED: KsApi 0 tests, app_run = the previous app)."""
    import calendar
    try:
        return calendar.timegm(time.strptime(p.name[:16], '%Y%m%dT%H%M%SZ'))
    except ValueError:
        return p.stat().st_mtime


def own_app_run(s):
    """lab 4 L4-0097: this session's native app run (run/launch.stdout names the controller, whose app.stdout names the
    run), or None. With concurrent devices "the newest run since t_up" may be another device's."""
    try:
        m = re.search(r'"controller": "([^"]+)"', (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace'))
        p = Path((Path(m.group(1)) / 'app.stdout').read_text(errors='replace').splitlines()[0].strip())
        return p if p.is_dir() else None
    except (OSError, AttributeError, IndexError, KeyError, ValueError):
        return None


def _app_run_since(t0):
    try:
        cands = [p for p in (R / 'demoapp-launch/r').iterdir() if p.is_dir() and _run_created(p) >= t0 - 2 and (p / 'stderr.log').exists()]
    except OSError:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def cmd_test(a):
    """canon4.9 H11: run an XCTest bundle (xcodebuild test-without-building emulation, lab 3 verdict24). Each iteration is
    one frostline session whose DisplayHost child is the test host app (hosted bundle) or the xctest agent (logic
    bundle); after a crash or hang the next iteration skips every test that already started (xcodebuild-style relaunch).
    Writes RUN/summary.json and JUnit XML."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import frostline_test as ft
    if INSTALLED:   # canon4.16 (lab 3 v36): without the user's Xcode XCTest files the launcher had no additions-xct (KeyError)
        try:
            derived = json.loads((R / 'machine.json').read_text()).get('derived') or {}
        except (OSError, ValueError):
            derived = {}
        if 'additions-xct' not in derived:
            raise Fail('usage', "frostline test needs Xcode 26.6's XCTest files on this machine",
                       why='They come from your Mac (Apple files are never in the kit).',
                       next='frostline setup --derive --xctest-platform DIR   (DIR = a copy of Xcode.app/Contents/Developer/Platforms/'
                            'iPhoneSimulator.platform/Developer)')
    src = Path(a.target).resolve()
    xr = Path(a.xctestrun).resolve() if a.xctestrun else None
    for want in [x for x in (src, xr) if x is not None]:   # canon4.17: the CLI runs as the service user (installed kit)
        if not os.access(want, os.R_OK):   # was a bare PermissionError (MEASURED: products in a 0750 home directory)
            import getpass
            raise Fail('usage', '%s is not readable by the %s user that runs Frostline' % (want, getpass.getuser()),
                       why='frostline runs as its service user; test products in your home directory are private to you.',
                       next='cp -r %s /var/tmp/ && frostline test /var/tmp/%s   (or chmod -R a+rX the folder)' % (want, want.name))
    if xr is None:
        found = sorted(p for p in (src if src.is_dir() else src.parent).glob('*.xctestrun') if not p.name.startswith('._'))   # AppleDouble
        if len(found) != 1:
            raise Fail('usage', 'pass --xctestrun FILE (found %d .xctestrun files next to %s)' % (len(found), src))
        xr = found[0]
    try:
        d, cfg = ft.prepare(xr, a.target_name)
    except (ValueError, FileNotFoundError, KeyError) as e:
        raise Fail('usage', str(e))
    receipt = json.loads((d / 'receipt.json').read_text())
    name = a.name or time.strftime('test-%Y%m%dT%H%M%S', time.gmtime())
    if not re.fullmatch(r'[0-9A-Za-z.-]+', name):
        raise Fail('usage', 'name must match [0-9A-Za-z.-]+')
    out = RUNS / (name + '.test')
    if out.exists():
        raise Fail('usage', 'test directory exists: %s' % out)
    out.mkdir(parents=True)
    skip = out / 'skip.txt'
    skip.write_text(''.join(x + '\n' for x in cfg.get('skip_identifiers') or []))
    log = open(out / 'test.log', 'a')
    def note(m):
        log.write('%s %s\n' % (time.strftime('%H:%M:%S'), m)); log.flush()
    note('prepared %s target=%s mode=%s input=%s' % (xr, cfg['blueprint'], cfg['mode'], d))
    iterations, t_start = [], time.time()
    for i in range(a.max_iterations):
        iname = name if i == 0 else '%s-r%d' % (name, i)
        c = ft.configure(cfg, skip, a.test_timeout)
        cpath = out / ('config-%d.json' % i)
        cpath.write_text(json.dumps(c, indent=1) + '\n')
        t0 = time.time()
        cmd_up(argparse.Namespace(name=iname, minutes=a.minutes, variant=a.variant or '', timeout=60, no_wait=True, app=None, metro=False,
                                  ui_timeout=60, doctor=False, sigtrace=False, cpus=getattr(a, 'cpus', None), slots=getattr(a, 'slots', None),
                                  xct={'xctestrun': str(xr), 'dir': str(d), 'receipt_sha256': cfg['app_receipt_sha256'],
                                       'bundle_id': receipt['bundle_id'], 'executable': receipt['executable'],
                                       'app_name': receipt['app_name'], 'config': str(cpath)}))
        def alive():
            s2 = read_session() or {}
            return s2.get('id') == iname and s2.get('state') not in ('ended', 'failed') and supervisor_alive(s2)
        app_run = None
        while time.time() < t0 + 240 and alive() and app_run is None:
            # lab 4 L4-0100: a device takes its own run (the newest run may be another device's); solo unchanged
            app_run = own_app_run(read_session() or {}) if DEVICE else (own_app_run(read_session() or {}) or _app_run_since(t0))   # canon4.18
            time.sleep(1)
        bound = t0 + {10: 600, 23: 1380, 60: 3600}[a.minutes] - 30
        stop = ft.watch(app_run, alive, bound, a.test_hang, a.stall, note) if app_run else 'no-runner'
        note('iteration %s stop=%s app_run=%s' % (iname, stop, app_run))
        try:
            cmd_down(argparse.Namespace(timeout=300))
        except Fail as f:
            note('down: %s %s' % (f.kind, f.message))
        st = ft.started(app_run) if app_run else []
        old = set(l for l in skip.read_text().splitlines() if l)
        new = [x for x in dict.fromkeys(st) if x not in old]
        skip.write_text(''.join(x + '\n' for x in sorted(old | set(new))))
        iterations.append({'name': iname, 'app_run': str(app_run) if app_run else None, 'stop': stop, 'new_started': len(new),
                           'seconds': round(time.time() - t0, 1)})
        if stop == 'suite':
            break
        if not new:
            # canon4.12: a hosted test host can stall before its first test starts (MEASURED: 2 of 7 WikipediaUnitTests launches on
            # 2026-11-07, both in the validation queue, no first window within 90 s, cause open); that iteration is retried once
            # (bounded by --max-iterations) instead of ending the run with 0 tests. An iteration that ran nothing new for any
            # other reason still ends it, as before.
            if stop in ('stall', 'no-runner') and not getattr(a, '_startup_retry_used', False):
                a._startup_retry_used = True
                note('iteration %s started no test (%s): retrying once' % (iname, stop))
                continue
            break
    summary = ft.aggregate(iterations)
    summary.update(target=cfg['blueprint'], mode=cfg['mode'], xctestrun=str(xr), input=str(d), iterations_detail=iterations,
                   seconds=round(time.time() - t_start, 1), finished=iterations[-1]['stop'] == 'suite' if iterations else False,
                   recipe_sha256=hashlib.sha256(RECIPE.read_bytes()).hexdigest())
    (out / 'summary.json').write_text(json.dumps(summary, indent=1) + '\n')
    jpath = Path(a.junit).resolve() if a.junit else out / 'junit.xml'
    jpath.write_text(ft.junit(summary, cfg['blueprint']))
    counts = {k: summary[k] for k in ('run', 'passed', 'failed', 'skipped', 'crashed', 'iterations')}
    return {'ok': summary['run'] > 0 and summary['failed'] == 0 and summary['crashed'] == 0, 'target': cfg['blueprint'],
            'mode': cfg['mode'], **counts, 'finished': summary['finished'], 'seconds': summary['seconds'],
            'summary': str(out / 'summary.json'), 'junit': str(jpath), 'run': str(out)}


def phases(run_dir):
    out = {}
    try:
        for line in (run_dir / 'phases.jsonl').read_text().splitlines():
            row = json.loads(line)
            out.setdefault(row['phase'], float(row['t']))
    except (OSError, ValueError):
        pass
    return out


def timeline(run_dir, exe=None):
    ev = {}
    try:
        for line in (run_dir / 'timeline.jsonl').read_text(errors='replace').splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            e = row.get('event')
            if e == 'proc':
                cmd = row.get('cmdline', '')
                if 'darlingserver' in cmd.split(' ')[0]:
                    ev.setdefault('darlingserver', row['wall'])
                if exe and ('/%s' % exe) in cmd:
                    ev.setdefault('app-proc', row['wall'])
            elif e == 'marker':
                ev.setdefault('marker:' + str(row.get('marker')), row['wall'])
            elif e in ('first-ui-frame', 'first-frame', 'stderr-open', 'monitor-start'):
                ev.setdefault(e, row['wall'])
    except OSError:
        pass
    return ev


def front_times(run_dir):
    out = {}
    try:
        for line in (run_dir / 'metro-front.log').read_text(errors='replace').splitlines():
            t, _, rest = line.partition(' ')
            if '.bundle' in rest and 'role=' not in rest:
                if rest.startswith('http-start GET') and 'bundle_req_n' not in out:
                    out.setdefault('bundle-requests', []).append(float(t))
                elif rest.startswith('http GET'):
                    out.setdefault('bundle-sent', []).append(float(t))
                    out.setdefault('bundle-notes', []).append(rest.rsplit('host-rewrites=', 1)[-1][:90])
            elif rest.startswith('http GET / ') or rest.startswith('http-start GET / '):
                out.setdefault('manifest', []).append(float(t))
    except OSError:
        pass
    return out


def boot_breakdown(s, home_wall):
    run_dir = Path(s['run']) / 'run'
    ph, tl, fr = phases(run_dir), timeline(run_dir, app_executable(s)), front_times(run_dir)
    t0 = s['t_up']

    def rel(x):
        return round(x - t0, 2) if x else None
    reqs, sent = fr.get('bundle-requests', []), fr.get('bundle-sent', [])
    app_req = reqs[1] if len(reqs) > 1 else None          # [0] is run.sh's precheck
    app_sent = sent[1] if len(sent) > 1 else None
    b = {'t0': 'frostline up', 'dns_build_start': rel(ph.get('dns-build-start')), 'dns_build_done': rel(ph.get('dns-build-done')),
         'precheck_done': rel(ph.get('precheck-done')), 'launch_start': rel(ph.get('launch-start')),
         'darlingserver': rel(tl.get('darlingserver')), 'app_stderr_open': rel(tl.get('stderr-open')),
         'app_bundle_request': rel(app_req), 'app_bundle_sent': rel(app_sent),
         'evaluate_js': rel(tl.get('marker:evaluateJavaScript')), 'first_ui': rel(tl.get('first-ui-frame')),
         'home_ready': rel(home_wall), 'bundle_transport': (fr.get('bundle-notes') or [None, None])[1:2] or None}
    # lab 2 wave 1 (H11): how far the app got: the mldr process of the app (dyld starts), the P75 observer milestones
    # (observer-installed = dyld loaded the images and runs initializers; main-runloop = main() reached the run loop;
    # did-finish-launching, scene-connect, first-window, did-become-active), the first non-blank frame and first UI.
    b['app_proc'] = rel(tl.get('app-proc'))
    b['first_frame'] = rel(tl.get('first-frame'))
    b['milestones'] = {k[len('marker:ms:'):]: rel(v) for k, v in sorted(tl.items(), key=lambda kv: kv[1]) if k.startswith('marker:ms:')}
    return b


def cmd_supervise(sid):
    s = read_session()
    assert s and s['id'] == sid, 'session mismatch'
    run = Path(s['run'])
    stop_file = STATE / ('stop-' + sid)
    try:
        stop_file.unlink()
    except OSError:
        pass

    def update(**kw):
        cur = read_session() or s
        cur.update(kw)
        write_session(cur)
        s.update(cur)
    recipe_sha = s['recipe_sha256']
    env = dict(os.environ, RECIPE=str(RECIPE), RECIPE_SHA=recipe_sha, OS_ACTIVITY_MODE='disable',
               CANON3_VARIANT=s['variant'], APP_SECONDS=str(s['app_seconds']), CANON3_CENSUS='0',
               RUN_VARIANT=str(CANON / 'runner/run.sh'), FRONT_GZIP='0' if 'nogz' in s['variant'].split('+') else '1')
    env.pop('FROSTLINE_LOCK_FD', None)
    app = s.get('app')
    if app:   # lab 2 wave 1 (H11): a generic app input; no Metro front unless asked
        env.update(APP_DIR=app['dir'], APP_RECEIPT_SHA=app['receipt_sha256'], NO_METRO='0' if app.get('metro') else '1',
                   FROSTLINE_UI_MARKER='ms:did-finish-launching', APP_MATCH='%s/%s' % (app['app_name'], app['executable']))
        if app.get('metro'):   # canon4.11 H13: the app's own packager (--metro-url), its digest only when given, no backend
            env.update(METRO_UPSTREAM=app.get('metro_url') or '127.0.0.1:8081', EXPECT_BUNDLE_SHA=app.get('metro_bundle_sha256') or '',
                       METRO_PRECHECK='none', BACKEND_PRECHECK_URL='')
    else:   # canon4.11 H13: the lab DemoApp product: its fixture names the Metro route, bundle digest and backend precheck
        f = fixture(s)
        if f:
            env.update(METRO_UPSTREAM=f.METRO['upstream'], EXPECT_BUNDLE_SHA=f.METRO['bundle_sha256'], METRO_PRECHECK=f.METRO['precheck'],
                       BACKEND_PRECHECK_URL=f.METRO['backend_precheck_url'], FROSTLINE_FIXTURE=str(CANON / 'harness/demoapp.py'))
    if s.get('xct'):   # canon4.9 H11: run.sh -> launch.py --xct (the XCTest runner and additions-xct)
        env['XCT_CONFIG'] = s['xct']
    runlog = open(run / 'run-sh.log', 'wb')
    # run.sh must not inherit LAUNCH.lock's fd beyond this process (close_fds default)
    proc = subprocess.Popen(['bash', str(CANON / 'runner/run.sh'), str(run / 'run'), str(s['app_seconds'])],
                            stdout=runlog, stderr=runlog, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    update(runsh_pid=proc.pid)
    prefix = None
    for _ in range(600):
        m = re.search(r'prefix=(\S+) build_sha=(\S+)', (run / 'run-sh.log').read_text(errors='replace'))
        if m:
            prefix = m.group(1)
            break
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    if not prefix:
        why = failure_detail(run)   # canon4.11 (fresh-VM K4): the failing step's own output and its path
        update(state='failed', reason='run.sh exited before the launch prefix: %s' % why, ended=time.time())
        return 8
    update(prefix=prefix, frames=prefix + '/frames', state='launching')
    # canon4.11 H13k: counters are keyed by the session name and outlive a session; a reused name (validate.sh, smoke and gate
    # scripts, agents re-running a named session) kept the last plan/text index, so the CLI wrote plan 6 while the new app's
    # injector waited for plan 1 (MEASURED: every tap and text command timed out, c4.11-ism-*). Fresh frames/ = start at 1,
    # as relaunch already does.
    for name in ('plan', 'text', 'context', 'reload'):
        try:
            counter_path(s, name).unlink()
        except OSError:
            pass
    subprocess.Popen(['bash', str(CANON / 'tools/sample.sh'), prefix, str(run / 'sample.jsonl'), '15'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    # canon4.7 H09: stall snapshots (first plan/text timeout, no first UI at +90 s, relaunch without app, on request)
    # and the optional signal trace. Both are bounded by the session length and exit with run.sh.
    bound = str(s['app_seconds'] + 300)
    subprocess.Popen(['sudo', '-n', 'python3', '-B', str(CANON / 'tools/stallsnap.py'), prefix, str(run), bound, str(proc.pid)],
                     stdout=open(run / 'stallsnap.log', 'ab'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    if s.get('sigtrace') or s.get('doctor'):   # lab 2 H11 --doctor also turns the signal trace on
        sig = subprocess.Popen(['sudo', '-n', 'bash', str(CANON / 'tools/sigtrace.sh'), str(proc.pid), bound, str(run / 'sigtrace.txt')],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        update(sigtrace_pid=sig.pid)
    tl_path = run / 'run' / 'timeline.jsonl'
    first_ui = None
    deadline = time.time() + (s.get('ui_timeout') or 300)
    while time.time() < deadline and proc.poll() is None and not stop_file.exists():
        ev = timeline(run / 'run')
        if 'first-ui-frame' in ev:
            first_ui = ev['first-ui-frame']
            break
        ctl_done = launch_controller_done(run)   # canon4.10 H13: the launch unit's worker ended before any UI: stop waiting
        if ctl_done is not None:
            update(app_exited_before_ui=time.time(), runner_error=ctl_done)
            break
        if app and (Path(s['frames']) / 'client-pid.txt').exists() and app_pid(s) is None:
            time.sleep(2)
            if app_pid(s) is None:   # generic app exited before its first UI (e.g. dyld): stop waiting
                update(app_exited_before_ui=time.time())
                break
        time.sleep(0.25)
    if first_ui is None and app and proc.poll() is None and not stop_file.exists():
        # lab 2 wave 1 (H11): a generic app without UI keeps its session (screenshots, logs, snapshot, doctor) to the bound
        s = read_session() or s
        boot = boot_breakdown(s, None)
        update(state='ready', ui=False, ready_at=time.time(), boot=boot, reason_ui=(('app exited before first UI' + (': runner: ' + s['runner_error'] if s.get('runner_error') else '')) if s.get('app_exited_before_ui') else 'no first UI within %d s' % s['ui_timeout']),
               bound_end=(phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'])
        (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        ra = readahead_dir()   # lab 4 L4-0051: the pages this launch touched up to first UI, for the next replay
        if ra is not None and s.get('prefix'):
            app_key = readahead_key((s.get('app') or {}).get('source'))
            subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'record', str(ra / (app_key + '.marshal')), s['prefix']],
                             stdout=open(run / 'readahead-record.json', 'wb'), stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        return supervise_tail(s, proc, stop_file, update, run, None)
    if first_ui is None:
        reason = 'stop requested' if stop_file.exists() else 'no first UI frame within 300 s' if proc.poll() is None else 'run.sh exited before first UI'
        update(state='failing', reason=reason)
        stop_run(s, proc)
        update(state='failed', ended=time.time())
        return 8
    update(state='first-ui', first_ui=first_ui)
    if s.get('readahead_trace_stop'):   # lab 4 L4-0081: the first-touch tracer stops TAIL s after first UI
        try:
            Path(s['readahead_trace_stop']).touch()
        except OSError:
            pass
    if app:
        # canon4.11 H13: generic app: ready at the app's own ui-ready milestone (P115) and the next frame; without it
        # within 60 s of first UI, frame-stable (1.5 s) with the reason recorded (was: frame-stable, or 60 s anyway)
        rw = ReadyWatch(s, grace=60.0)
        limit = time.time() + 120
        while time.time() < limit and proc.poll() is None and rw.ready() is None and not stop_file.exists():
            rw.poll()
            time.sleep(0.25)
        t_home, home_sha = rw.ready(), rw.sha
        update(ready_by=rw.by or 'timeout', ready_detail=rw.detail, ready_reason=rw.reason)
        ctx = None
        for _ in range(40):   # lab 2 wave 1b (H13): as the DemoApp path, wait up to 10 s for the context id
            ctx = context_id(Path(s['frames']))
            if ctx:
                break
            time.sleep(0.25)
        boot = boot_breakdown(s, t_home)
        update(state='ready', ui=True, ready_at=time.time(), home_wall=t_home, home_sha=home_sha, boot=boot,
               context=ctx,
               bound_end=(phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'])
        (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        return supervise_tail(s, proc, stop_file, update, run, None)
    watch = HomeWatch(s)   # the lab DemoApp product session (harness/demoapp.py criteria)
    deadline = time.time() + 300
    while time.time() < deadline and proc.poll() is None and not stop_file.exists() and watch.ready() is None:
        watch.poll()
        time.sleep(0.5)
    home_wall, home_sha = watch.ready(), watch.sha
    if home_wall is None:
        update(state='failing', reason='home not stable within 300 s of first UI')
        stop_run(s, proc)
        update(state='failed', ended=time.time())
        return 8
    ctx = None
    for _ in range(40):
        ctx = context_id(Path(s['frames']))
        if ctx:
            break
        time.sleep(0.25)
    own = own_app_run(s)   # canon4.18: every session's own run first (lab 4 L4-0097 did devices only)
    if DEVICE or own:   # lab 4 L4-0097: its own run, not the newest
        app_run = str(own) if own else None
    else:
        app_runs = sorted((p for p in (R / 'demoapp-launch/r').iterdir() if p.is_dir() and _run_created(p) >= s['t_up'] - 2),
                          key=_run_created)
        app_run = str(app_runs[-1]) if app_runs else None
    front = None
    try:
        front = json.loads((run / 'run' / 'metro-front.json').read_text())
    except (OSError, ValueError):
        pass
    boot = boot_breakdown(s, home_wall)
    boot['home_pixel'] = round(watch.pixel - s['t_up'], 2) if watch.pixel else None
    boot['home_tree'] = round(watch.tree - s['t_up'], 2) if watch.tree else None
    update(state='ready', ready_at=time.time(), home_wall=home_wall, home_sha=home_sha, context=ctx, app_run=app_run,
           front=front, boot=boot, bound_end=(phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'])
    (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
    return supervise_tail(s, proc, stop_file, update, run, watch)


def supervise_tail(s, proc, stop_file, update, run, watch):
    own = None if s.get('app_run') else own_app_run(s)   # canon4.18: every session's own run first
    if not s.get('app_run') and (DEVICE or own):   # lab 4 L4-0097
        if own:
            update(app_run=str(own))
    elif not s.get('app_run'):
        app_runs = sorted((p for p in (R / 'demoapp-launch/r').iterdir() if p.is_dir() and _run_created(p) >= s['t_up'] - 2),
                          key=_run_created)
        if app_runs:
            update(app_run=str(app_runs[-1]))
    boot = s.get('boot') or {}
    late = time.time() + 60   # keep timing the criterion that was not met yet (boot record only)
    next_b = 0.0
    while proc.poll() is None:
        if watch is None:
            if time.time() >= next_b:   # generic: milestones that come after ready (every 5 s, to the bound)
                next_b = time.time() + 5
                b2 = boot_breakdown(s, s.get('home_wall'))
                if b2.get('milestones') != boot.get('milestones') or b2.get('first_ui') != boot.get('first_ui'):
                    boot.update({k: b2[k] for k in ('milestones', 'first_ui', 'first_frame', 'app_proc', 'evaluate_js')})
                    update(boot=boot)
                    (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
            if stop_file.exists():
                update(state='stopping')
                stop_run(s, proc)
                break
            time.sleep(0.5)
            continue
        if time.time() < late and (watch.pixel is None or watch.tree is None):
            watch.poll()
            if watch.pixel and watch.tree:
                boot['home_pixel'] = round(watch.pixel - s['t_up'], 2)
                boot['home_tree'] = round(watch.tree - s['t_up'], 2)
                update(boot=boot)
                (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        if stop_file.exists():
            update(state='stopping')
            stop_run(s, proc)
            break
        time.sleep(0.5)
    try:
        proc.wait(timeout=240)
    except subprocess.TimeoutExpired:
        killrun(s, 'KILL')
    left = killrun(s, None)
    update(state='ended', ended=time.time(), runsh_exit=proc.poll(), leftover=left,
           reason=s.get('reason') or ('down' if stop_file.exists() else 'app bound reached'))
    try:
        stop_file.unlink()
    except OSError:
        pass
    return 0


def roots(s):
    prefix = s.get('prefix')
    if not prefix:
        return []
    ns = os.path.dirname(prefix)
    return [prefix, ns, str(R / 'arm-dnssd' / ('task7-' + os.path.basename(ns)))]


def killrun(s, sig):
    rs = roots(s)
    if not rs:
        return []
    argv = ['sudo', '-n', 'python3', '-B', str(CANON / 'tools/killrun.py')] + (['--state', str(R)] if INSTALLED else []) + (['--list', 'LIST'] if sig is None else [sig]) + rs
    p = subprocess.run(argv, capture_output=True, text=True)
    return [l for l in p.stdout.splitlines() if l.startswith(('owned', sig or 'owned'))][:40]


def stop_run(s, proc):
    """End the launch early the way the app bound does: stop this run's frame monitor (exact argv: monitor.py PREFIX
    RUN/run ...), so run.sh continues into its own PID-scoped cleanup (stop_front, killrun on the run's roots)."""
    prefix = s.get('prefix')
    monitor = str(CANON / 'tools/monitor.py')
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        a = [x.decode(errors='replace') for x in (pid_argv(int(p)) or [])]
        if monitor in a and prefix in a and str(Path(s['run']) / 'run') in a:
            try:
                os.kill(int(p), signal.SIGTERM)
            except OSError:
                pass
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        killrun(s, 'KILL')


def cmd_down(a):
    _bg_release_if_due()   # canon4.15/4.16
    try:
        return _cmd_down(a)
    finally:
        _bg_hold()   # canon4.16: the hold counts from the user's last down


def _cmd_down(a):
    s = read_session()
    if not s:
        raise Fail('no-session', 'no frostline session')
    if s.get('state') in ('ended', 'failed') and not supervisor_alive(s):
        left = killrun(s, None)
        out = {'ok': not left, 'session': s['id'], 'state': s['state'], 'already': True, 'leftover': left}
        if s.get('doctor') and not os.path.exists(os.path.join(s['run'], 'doctor', 'doctor.json')):
            out['doctor'] = run_doctor(s)
        return out
    (STATE / ('stop-' + s['id'])).write_text(str(time.time()))
    deadline = time.time() + a.timeout
    while time.time() < deadline and supervisor_alive(s):
        time.sleep(0.25)
    if supervisor_alive(s):
        raise Fail('timeout', 'supervisor still running after %d s' % a.timeout, session=s['id'])
    s = read_session() or s
    if s.get('state') not in ('ended', 'failed'):
        killrun(s, 'KILL')
        s['state'], s['ended'] = 'ended', time.time()
        write_session(s)
    left = killrun(s, None)
    mldr = [p for p in os.listdir('/proc') if p.isdigit() and _comm(p) in (b'mldr', b'DisplayHost', b'darlingserver')]
    out = {'ok': not left, 'session': s['id'], 'state': s.get('state'), 'down_s': round(time.time() - T_START, 1),
           'leftover': left, 'darling_procs_on_host': len(mldr), 'reason': s.get('reason')}
    if s.get('doctor'):   # lab 2 wave 1 (H11): every --doctor session ends with its report in RUN/doctor/
        out['doctor'] = run_doctor(s)
    try:   # lab 4 L4-0122: an order-record pass that left apps pending starts again (it waits for a quiet host)
        kick = _cache_reorder_kick()
    except Exception as error:   # noqa: BLE001 - advisory, never fails down
        kick = {'error': repr(error)[:200]}
    if kick:
        out['order_records'] = kick
    return out


def run_doctor(s):
    if True:
        p = subprocess.run(['python3', '-B', str(Path(__file__).resolve().with_name('frostline_doctor.py')), s['run'], '-o',
                            os.path.join(s['run'], 'doctor')], capture_output=True, text=True, timeout=300)
        try:
            r = json.loads(p.stdout.strip().splitlines()[-1])['runs'][0]
            return {'outcome': r.get('outcome'), 'report': r.get('report'), 'findings': r.get('findings')}
        except (ValueError, IndexError, KeyError):
            return {'rc': p.returncode, 'stderr': p.stderr[-400:]}


def cmd_snapshot(a):
    """thread snapshot of the session's processes (canon4.7 H09 stallsnap, started by up --doctor) into RUN/stallsnap/"""
    s = live_session(need_ready=False)
    run = Path(s['run'])
    if not s.get('doctor'):
        raise Fail('usage', 'the session was not started with --doctor (no stall snapshotter)')
    before = set(p.name for p in (run / 'stallsnap').glob('*')) if (run / 'stallsnap').is_dir() else set()
    (run / 'stallsnap.req').write_text(json.dumps({'trigger': 'manual', 'wall': time.time()}))
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        new = [p for p in (run / 'stallsnap').glob('*') if p.name not in before and (p / 'done').exists()] \
            if (run / 'stallsnap').is_dir() else []
        if new:
            return {'ok': True, 'snapshot': str(new[0]), 'summary': json.loads((new[0] / 'summary.json').read_text())}
        time.sleep(0.2)
    raise Fail('timeout', 'no snapshot within %.0f s (see RUN/stallsnap.log)' % a.timeout)


def _comm(p):
    try:
        return open('/proc/%s/comm' % p, 'rb').read().strip()
    except OSError:
        return None


def cmd_status_config():
    return dict(CFG.as_dict(), resources=FC.resources(CFG))


def cmd_devices(a):
    """lab 4 L4-0097: every device's session (and the solo one)"""
    rows = []
    for p in session_files():
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        alive = supervisor_alive(s)
        rows.append({'device': s.get('device') or (None if p.parent == AGENT_ROOT else p.parent.name), 'session': s.get('id'),
                     'state': s.get('state') if alive or s.get('state') in ('ended', 'failed') else 'orphaned',
                     'app': (s.get('app') or {}).get('app_name') or ('demoapp' if s.get('id') else None),
                     'prefix': s.get('prefix'), 'run': s.get('run'),
                     'cpu_budget': {k: (s.get('cpu_budget') or {}).get(k) for k in ('mode', 'cpus', 'pool_cpus')}
                     if s.get('state') not in ('ended', 'failed') and s.get('cpu_budget') else None})
    fr = _bg_frozen_rec()   # canon4.16: the background build waits while the user works
    for r in rows:
        if r.get('device') == BG_DEVICE and fr and r['state'] not in ('ended', 'failed'):
            r['paused'] = {'why': 'an app is starting' if fr.get('launching') else 'waiting while you use frostline',
                          'until': None if fr.get('launching') else time.strftime('%H:%M:%S', time.localtime(fr.get('hold_until', 0)))}
    return {'ok': True, 'devices': rows, 'host_cpus': cpu_text(host_cpus()), 'live': sum(1 for r in rows if r['state'] not in ('ended', 'failed', 'orphaned'))}


def cmd_status(a):
    s = read_session()
    if not s:
        return {'ok': True, 'session': None, 'state': 'none', 'config': cmd_status_config()}
    alive = supervisor_alive(s)
    out = {'ok': True, 'session': s['id'], 'state': s.get('state') if alive or s.get('state') in ('ended', 'failed') else 'orphaned',
           'run': s['run'], 'variant': s.get('variant'), 'supervisor_alive': alive, 'reason': s.get('reason'),
           'ready_by': s.get('ready_by'), 'config': cmd_status_config(), 'device': DEVICE}
    if s.get('frames'):
        pid = app_pid(s)
        out['app_pid'] = pid
        out['app_alive'] = bool(pid)
    if s.get('ready_at'):
        out['uptime_s'] = round(time.time() - s['ready_at'], 1)
        out['remaining_s'] = round(s['bound_end'] - time.time(), 1) if s.get('bound_end') else None
        out['up_s'] = round(s['ready_at'] - s['t_up'], 1)
    out['boot'] = s.get('boot')
    out['context'] = s.get('context')
    try:
        rb = json.loads(RECIPE.read_text()).get('runtime_base')
        out['runtime_base'] = rb and {k: rb.get(k) for k in ('runtime_build', 'receipt_sha256', 'complete', 'entries')}
        out['runtime_base_in_use'] = bool(rb) and 'nortbase' not in (s.get('variant') or '').split('+')
    except (OSError, ValueError):
        pass
    if s.get('front'):
        out['metro_front_port'] = s['front'].get('port')
    return out


# ------------------------------------------------------------------------------------------------ agent commands

def cmd_screenshot(a):
    s = live_session()
    raw = frame_bytes(s)
    if not raw:
        raise Fail('gone', 'no framebuffer')
    png = png_bytes(raw)
    out = {'ok': True, 'w': SCREEN_W, 'h': SCREEN_H, 'sha256': hashlib.sha256(raw).hexdigest(), 'png_bytes': len(png)}
    if a.path == '-':
        sys.stdout.buffer.write(png)
        sys.stdout.flush()
        out['path'] = '-'
        emit(out, sys.stderr)
        return None
    path = Path(a.path) if a.path else Path(s['run']) / 'shots' / ('%s.png' % time.strftime('%H%M%S', time.gmtime()))
    if not a.path:
        path = path.with_name(path.stem + '-%03d.png' % int((time.time() % 1) * 1000))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    out['path'] = str(path)
    return out


def require_app(s):
    if not app_pid(s):
        raise Fail('gone', 'app is not running')


def ocr_frame(s):
    """lab 4 L4-0109: OCR the current frame (tools/frostline_ocr.py)."""
    import frostline_ocr as O
    raw = frame_bytes(s)
    if not raw:
        raise Fail('gone', 'no framebuffer')
    try:
        return O.read(raw, SCREEN_W, SCREEN_H, own_home=R / 'ocr', note=UIO.say)
    except LookupError as e:   # canon4.16: fetched on first use into STATE/ocr (frostline_ocr.fetch)
        raise Fail('unsupported', str(e))
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        raise Fail('error', 'ocr failed: %s' % e)


def _ocr_lines(r):
    return [{'text': ln['text'], 'conf': ln['conf'], 'box': ln['box']} for ln in r['lines']]


def cmd_ocr(a):
    s = live_session()
    r = ocr_frame(s)
    out = {'ok': True, 'ms': r['ms'], 'engine': r['engine']}
    if a.text:
        import frostline_ocr as O
        out['matches'] = O.find(r['lines'], a.text, a.contains)
        out['ok'] = bool(out['matches'])
    else:
        out['lines'] = _ocr_lines(r)
    return out


def cmd_tap_text(a):
    """lab 4 L4-0109: tap visible text. Label first (the ui-tree, as tap-label), then the frame's text (OCR); the caller's
    coordinates are the last resort. An OCR match that is not unique is refused unless --nth picks one (0 = top-left first)."""
    import frostline_ocr as O
    s = live_session()
    deadline = time.time() + (a.wait or 0)
    while True:
        if not a.ocr_only:
            nodes = get_tree(s).get('nodes', [])
            hits = match(nodes, a.text, False) or (match(nodes, a.text, True) if a.contains else [])
            if hits:
                exact = [n for n in hits if O.tokens(a.text) in [O.tokens(str(n.get(k, ''))) for k in ('label', 'text', 'id')]]
                pool = exact or hits
                pick = [n for n in pool if n.get('button')] or pool
                node = pick[a.nth] if a.nth is not None and a.nth < len(pick) else pick[-1]
                x, y = node['c']
                n, r = send_plan(s, plan_tap(x, y, a.hold))
                return {'ok': r.get('status') == 'done', 'via': 'label', 'text': node.get('label') or node.get('text'), 'cls': node['cls'],
                        'tap': [x, y], 'frame': node['f'], 'candidates': len(hits), 'plan': n, 'injector': r.get('status')}
        r = ocr_frame(s)
        ms = O.find(r['lines'], a.text, a.contains)
        if ms or time.time() >= deadline:
            break
        time.sleep(0.5)
    if not ms:
        raise Fail('not-found', 'no visible text %r (ui-tree labels and OCR)' % a.text, ocr_ms=r['ms'],
                   visible=[ln['text'] for ln in r['lines']][:60])
    ms.sort(key=lambda m: (m['c'][1], m['c'][0]))
    if len(ms) > 1 and a.nth is None:
        raise Fail('ambiguous', '%d places show %r; pick one with --nth K (0 = top-left first)' % (len(ms), a.text),
                   matches=ms, ocr_ms=r['ms'])
    if a.nth is not None and a.nth >= len(ms):
        raise Fail('usage', '--nth %d but only %d matches' % (a.nth, len(ms)), matches=ms)
    m = ms[a.nth or 0]
    x, y = m['c']
    n, res = send_plan(s, plan_tap(x, y, a.hold))
    return {'ok': res.get('status') == 'done', 'via': 'ocr', 'text': m['text'], 'how': m['how'], 'conf': m['conf'], 'tap': [x, y],
            'box': m['box'], 'candidates': len(ms), 'ocr_ms': r['ms'], 'plan': n, 'injector': res.get('status')}


def cmd_tap(a):
    if a.text is not None:   # lab 4 L4-0109
        return cmd_tap_text(a)
    if a.x is None or a.y is None:
        raise Fail('usage', 'tap X Y, or tap --text TEXT')
    s = live_session()
    if not (0 <= a.x < SCREEN_W and 0 <= a.y < SCREEN_H):
        raise Fail('usage', 'point outside 402x874')
    n, r = send_plan(s, plan_tap(a.x, a.y, a.hold))
    return {'ok': r.get('status') == 'done', 'x': a.x, 'y': a.y, 'plan': n, 'injector': r.get('status')}


def cmd_double_tap(a):
    """lab 2 P111: two taps in one injector plan (down hold, up, gap, down hold, up), so UIKit sees a double tap."""
    s = live_session()
    if not (0 <= a.x < SCREEN_W and 0 <= a.y < SCREEN_H):
        raise Fail('usage', 'point outside %dx%d' % (SCREEN_W, SCREEN_H))
    plan = [step(STEP_DOWN, a.x, a.y, a.hold), step(STEP_UP, a.x, a.y, a.gap), step(STEP_DOWN, a.x, a.y, a.hold), step(STEP_UP, a.x, a.y, 0)]
    n, r = send_plan(s, plan)
    return {'ok': r.get('status') == 'done', 'x': a.x, 'y': a.y, 'plan': n, 'injector': r.get('status')}


def _frames(plan):
    return sum(1 for p in plan if struct.unpack('<I', p[:4])[0] == STEP_TOUCH_FRAME)


def cmd_pinch(a):
    """lab 2 glass phase N: two-finger pinch centred at (x, y); scale > 1 spreads the fingers (zoom in), < 1 pinches (zoom out)"""
    s = live_session()
    if not (0.05 <= a.scale <= 20):
        raise Fail('usage', 'scale must be in 0.05..20')
    plan = plan_pinch(a.x, a.y, a.scale, a.ms, a.distance, a.angle)
    n, r = send_plan(s, plan, timeout=10 + a.ms / 1000.0)
    return {'ok': r.get('status') == 'done', 'center': [a.x, a.y], 'scale': a.scale, 'duration_ms': a.ms, 'frames': _frames(plan),
            'plan': n, 'injector': r.get('status')}


def cmd_multitouch(a):
    """lab 2 glass phase N: fingers from a JSON file: {"fingers": [[[t_ms, x, y], ...], ...], "frame_ms": 16} (or a bare list)"""
    s = live_session()
    d = json.loads(Path(a.path).read_text())
    fingers = d['fingers'] if isinstance(d, dict) else d
    plan = plan_multitouch([[tuple(map(float, p)) for p in f] for f in fingers], int((d.get('frame_ms') if isinstance(d, dict) else 0) or 16))
    dur = max(f[-1][0] for f in fingers) - min(f[0][0] for f in fingers)
    n, r = send_plan(s, plan, timeout=10 + dur / 1000.0)
    return {'ok': r.get('status') == 'done', 'fingers': len(fingers), 'duration_ms': dur, 'frames': _frames(plan),
            'plan': n, 'injector': r.get('status')}


def cmd_swipe(a):
    s = live_session()
    n, r = send_plan(s, plan_swipe(a.x1, a.y1, a.x2, a.y2, a.ms), timeout=10 + a.ms / 1000.0)
    return {'ok': r.get('status') == 'done', 'from': [a.x1, a.y1], 'to': [a.x2, a.y2], 'duration_ms': a.ms, 'plan': n,
            'injector': r.get('status')}


def cmd_type(a):
    """--secret (lab 4 L4-0108): the text comes from stdin, never from argv, so it is not in `ps` or in the run's
    agent-calls.jsonl transcript, and it is never echoed (`text` reports its length). It is typed as HID key events only:
    the observer's text path and its field query write the field's contents to the app's stderr
    (`frostline-text-cmd ... after=...`), so --secret refuses text HID cannot type and skips the field check. The input
    plan that carried it is deleted from the frames directory once the injector has run it."""
    s = live_session()
    text = a.text
    if a.secret:
        if text not in (None, '-'):
            raise Fail('usage', '--secret reads the text from stdin: frostline type --secret < FILE')
        text = sys.stdin.readline().rstrip('\r\n')
        if not text:
            raise Fail('usage', '--secret: no text on stdin')
    elif text is None:
        raise Fail('usage', 'frostline type TEXT (or --secret with the text on stdin)')
    via = a.via or ('hid' if (a.secret or all(c in USAGES for c in text)) else 'text')
    if a.secret and via != 'hid':
        raise Fail('usage', '--secret types HID key events only: the observer text path logs the field contents to the app stderr')
    out = {'text': ('<secret: %d chars>' % len(text)) if a.secret else text, 'via': via}
    if via == 'hid':
        keys = hid_keys(text)
        if keys is None:
            raise Fail('usage', 'no US-keyboard key for %s; use --via text' % (
                'a character' if a.secret else repr(''.join(c for c in text if hid_keys(c) is None))))
        n, r = send_plan(s, plan_text_keys(keys), timeout=10 + 0.12 * len(text))
        if a.secret:
            forget_files(frames(s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        out.update(plan=n, injector=r.get('status'), ok=r.get('status') == 'done')
        if a.verify:
            time.sleep(0.15)
    else:
        r = text_cmd(s, 'type', text)
        out.update(observer=r.get('status'), ok=r.get('status') == 'ok')
    if a.verify and a.secret:
        out['verify'] = 'skipped: the field query logs the field contents'
    elif a.verify:
        q = text_cmd(s, 'query')
        out['field'] = q.get('after', q.get('field_text'))
        out['responder'] = q.get('responder')
        if q.get('status') == 'no-first-responder':
            out['warning'] = 'no focused text input'
    return out


def cmd_key(a):
    s = live_session()
    if a.name not in KEYS:
        raise Fail('usage', 'key must be one of %s' % ', '.join(sorted(KEYS)))
    n, r = send_plan(s, plan_keys([KEYS[a.name]] * a.count))
    return {'ok': r.get('status') == 'done', 'key': a.name, 'count': a.count, 'plan': n, 'injector': r.get('status')}


def cmd_wait_stable(a):
    s = live_session()
    need = a.ms / 1000.0
    deadline = time.time() + a.timeout
    last, since, changes = None, time.time(), -1
    while time.time() < deadline:
        cur = content_sha(frame_bytes(s))
        now = time.time()
        if cur != last:
            last, since, changes = cur, now, changes + 1
        elif now - since >= need:
            return {'ok': True, 'stable_ms': round((now - since) * 1000), 'changes': changes, 'sha256': cur}
        time.sleep(0.05)
    raise Fail('timeout', 'frame did not settle for %d ms within %.1f s' % (a.ms, a.timeout), changes=changes)


def watch_home(s, timeout, tree_period=0.5):
    watch = HomeWatch(s, tree_period) if fixture(s) else ReadyWatch(s, grace=0.0)   # canon4.11 H13
    deadline = time.time() + timeout
    while time.time() < deadline and watch.ready() is None:
        watch.poll()
        if not app_pid(s):
            raise Fail('gone', 'app is not running')
        time.sleep(0.25)
    return watch


def cmd_wait_home(a):
    s = live_session()
    w = watch_home(s, a.timeout)
    if w.ready() is None:
        raise Fail('timeout', 'home not detected within %.0f s' % a.timeout)
    return {'ok': True, 'by': getattr(w, 'by', None) or ('tree' if w.tree and (not w.pixel or w.tree <= w.pixel) else 'pixel')}


def cmd_logs(a):
    s = live_session(need_ready=False)
    if not s.get('frames'):
        raise Fail('no-session', 'session has no launch prefix yet', state=s.get('state'))
    if a.native or a.app_stdout:
        if not s.get('app_run'):
            raise Fail('no-session', 'app run directory not known yet')
        path = Path(s['app_run']) / ('stdout.log' if a.app_stdout else 'stderr.log')
    else:
        path = frames(s) / 'frostline-js-console.log'
    try:
        size = path.stat().st_size
    except OSError:
        return {'ok': True, 'source': str(path), 'lines': [], 'cursor': 0}
    start = a.cursor if a.cursor is not None else max(0, size - (1 << 20))
    with open(path, 'rb') as f:
        f.seek(start)
        data = f.read(min(8 << 20, size - start))
    end = start + len(data)
    if a.cursor is None and start > 0:
        data = data[data.find(b'\n') + 1:]
    lines = data.decode('utf-8', 'replace').splitlines()
    if data and not data.endswith(b'\n'):
        end -= len(data) - (data.rfind(b'\n') + 1)
        lines = lines[:-1]
    if not (a.native or a.app_stdout):
        rows = []
        for l in lines:
            try:
                rows.append(json.loads(l))
            except ValueError:
                continue
        if a.since is not None:
            cut = time.time() - a.since
            rows = [r for r in rows if (r.get('t') or 0) >= cut]
        lines = [{'t': r.get('t'), 'level': r.get('level'), 'kind': r.get('kind'), 'message': (r.get('message') or '')[:2000]} for r in rows]
    if a.grep:
        rx = re.compile(a.grep)
        lines = [l for l in lines if rx.search(l if isinstance(l, str) else l['message'])]
    if a.tail:
        lines = lines[-a.tail:]
    return {'ok': True, 'source': 'app-stdout' if a.app_stdout else 'native' if a.native else 'js', 'path': str(path), 'cursor': end, 'count': len(lines),
            'lines': lines}


def name_tabs(nodes, s=None):
    """canon4.11 H13: synthetic tab-slot labels come from the app fixture (harness/demoapp.py), none for generic apps."""
    f = fixture(s)
    return f.name_tabs(nodes) if f else nodes


def get_tree(s, all_nodes=False):
    r = text_cmd(s, 'tree', 'all' if all_nodes else '')
    if r.get('status') != 'ok':
        raise Fail('error', 'observer tree failed: %s' % r.get('status'), observer=r)
    name_tabs(r.get('nodes', []), s)   # the fixture's synthetic tab-slot names (none for generic apps)
    return r


def compact(nodes):
    out = []
    for n in nodes:
        if not n.get('vis'):
            continue
        name = n.get('label') or n.get('text') or n.get('id')
        if not name:
            continue
        out.append(dict({'i': n['i'], 'label': name, 'c': n.get('c'), 'f': n.get('f'), 'button': n.get('button', False)},
                        **({'synthetic': n['synthetic']} if n.get('synthetic') else {})))
    return out


def cmd_ui_tree(a):
    s = live_session()
    r = get_tree(s, a.all)
    nodes = r.get('nodes', [])
    out = {'ok': True, 'count': len(nodes), 'visited': r.get('visited'), 'run_ms': r.get('run_ms'),
           'queued_ms': r.get('queued_ms'), 'truncated': r.get('truncated'), 'windows': r.get('windows')}
    out['nodes'] = compact(nodes) if a.compact else nodes
    return out


def match(nodes, label, contains):
    want = label.casefold()
    hits = []
    for n in nodes:
        if not n.get('vis') or not n.get('c'):
            continue
        names = [x for x in (n.get('label'), n.get('text'), n.get('id')) if x]
        for x in names:
            v = x.casefold().strip()
            if v == want or (contains and want in v):
                hits.append(n)
                break
    return hits


def find_nodes(s, a):
    deadline = time.time() + (a.wait or 0)
    while True:
        nodes = get_tree(s).get('nodes', [])
        hits = match(nodes, a.label, a.contains)
        if not hits and not a.contains:
            hits = match(nodes, a.label, True)
        if hits or time.time() >= deadline:
            return hits, nodes
        time.sleep(0.3)


def cmd_find(a):
    s = live_session()
    hits, nodes = find_nodes(s, a)
    if not hits:
        raise Fail('not-found', 'no visible node labelled %r' % a.label, visible=[x['label'] for x in compact(nodes)][:60])
    return {'ok': True, 'matches': [{'i': n['i'], 'label': n.get('label') or n.get('text'), 'c': n['c'], 'f': n['f'],
                                     'cls': n['cls'], 'button': n.get('button', False)} for n in hits]}


def cmd_tap_label(a):
    s = live_session()
    hits, nodes = find_nodes(s, a)
    if not hits:
        raise Fail('not-found', 'no visible node labelled %r' % a.label, visible=[x['label'] for x in compact(nodes)][:60])
    # exact matches first, then the topmost (latest in window-level / subview order), button nodes preferred
    exact = [n for n in hits if a.label.casefold() in [str(n.get(k, '')).casefold().strip() for k in ('label', 'text', 'id')]]
    pool = exact or hits
    buttons = [n for n in pool if n.get('button')]
    pick = (buttons or pool)
    node = pick[a.index] if a.index is not None and a.index < len(pick) else pick[-1]
    x, y = node['c']
    n, r = send_plan(s, plan_tap(x, y, a.hold))
    return {'ok': r.get('status') == 'done', 'label': node.get('label') or node.get('text'), 'cls': node['cls'], 'tap': [x, y],
            'frame': node['f'], 'candidates': len(hits), 'plan': n, 'injector': r.get('status')}


BACK_LABELS = ('Go back', 'Back')
RELOAD_SETTLE_S = 20.0


def screen_sig(nodes):
    f = fixture()
    skip = set(BACK_LABELS) | (set(f.TAB_NAMES.values()) if f else set())
    return frozenset((n.get('label') or n.get('text')) for n in nodes
                     if n.get('vis') and (n.get('label') or n.get('text')) and (n.get('label') or n.get('text')) not in skip)


# lab 4 L4-0108: `back` is one navigation step. The navigation bar's back item is named "Back" (AX runtime), by its SF Symbol
# (L4-0105: chevron.backward), or is an unnamed bar button at the bar's leading edge (kits without L4-0105). React Navigation's
# JS headers and web pages use "Go back"/"Back".
BACK_GLYPHS = ('chevron.backward', 'chevron.left', 'arrow.backward', 'arrow.left', 'chevron.backward.circle',
               'chevron.left.circle', 'arrow.uturn.backward')
BAR_BUTTON_CLS = ('_UIButtonBarButton', 'UINavigationBarBackButton', '_UINavigationBarBackIndicatorView')
NAV_ZONE = (0, 0, 130, 150)    # points: x, y, w, h of the leading end of the status bar + navigation bar
BACK_CHANGE_SHARE = 0.15       # a navigation step repaints at least this share of the sampled body pixels
BACK_FIRST_S = 3.0             # time for the step's own change to show before the pending-pop nudge


def _name(n):
    return n.get('label') or n.get('text') or ''


def back_nodes(nodes):
    """The navigation bar's back item first (the topmost last), then any visible control labelled Back / Go back."""
    vis = [n for n in nodes if n.get('vis') and n.get('c')]
    x0, y0, w, h = NAV_ZONE

    def in_nav(n):
        return x0 <= n['c'][0] <= x0 + w and y0 <= n['c'][1] <= y0 + h
    nav_named = [n for n in vis if in_nav(n) and (_name(n) in BACK_LABELS or _name(n) in BACK_GLYPHS)]
    nav_bare = [n for n in vis if in_nav(n) and n.get('cls') in BAR_BUTTON_CLS and not _name(n)]
    labelled = [n for n in vis if _name(n) in BACK_LABELS]
    for group, kind in ((nav_named, 'nav-back'), (labelled, 'back-label'), (nav_bare, 'nav-bar-button')):
        if group:
            buttons = [n for n in group if n.get('button')] or group
            return buttons, kind
    return [], None


def body_change(a, b):
    """Share of sampled body pixels (every 4th pixel of every 4th row, below the status rows) that differ by more than 24
    in any channel; 1.0 when a frame is missing."""
    if a is None or b is None or len(a) != len(b):
        return 1.0
    n = d = 0
    for y in range(STATUS_ROWS, SCREEN_H, 4):
        ra, rb = a[y * ROW:(y + 1) * ROW], b[y * ROW:(y + 1) * ROW]
        if ra == rb:
            n += (SCREEN_W + 3) // 4
            continue
        for x in range(0, ROW, 16):
            n += 1
            if abs(ra[x] - rb[x]) > 24 or abs(ra[x + 1] - rb[x + 1]) > 24 or abs(ra[x + 2] - rb[x + 2]) > 24:
                d += 1
    return d / float(n or 1)


def cmd_back(a):
    """One navigation step back, never two. Tap the navigation bar's back item (else a visible "Back"/"Go back"
    control); with none on screen, send one left-edge swipe instead. Then wait for the screen to change: the body's pixels
    (>= BACK_CHANGE_SHARE) or its labels (Jaccard < 0.6). lab 4 L4-0108: the old fallback sent an edge swipe whenever the
    labels still looked alike after 2.5 s, and when the tap had already popped (DemoApp: the event page and home share most
    labels) that swipe popped a second screen. A pop that starts on the tap and completes only on the next input
    (drive.py, lab 3 canon1/2) now gets a non-navigating input: a tap on the status bar (at most scroll-to-top)."""
    s = live_session()
    nodes = get_tree(s).get('nodes', [])
    hits, kind = back_nodes(nodes)
    before_sig = screen_sig(nodes)
    before_raw = frame_bytes(s)
    t0 = time.time()
    if hits:
        x, y = hits[-1]['c']
        n, r = send_plan(s, plan_tap(x, y))
        how, target = kind, {'tap': [x, y], 'label': _name(hits[-1]) or None, 'cls': hits[-1].get('cls')}
    else:
        n, r = send_plan(s, plan_swipe(2, 437, 276, 437, 200))
        how, target = 'edge-swipe', {'swipe': [2, 437, 276, 437]}
    if r.get('status') != 'done':
        raise Fail('error', 'input not delivered: %s' % r.get('status'), how=how, **target)

    def changed():
        raw = frame_bytes(s)
        px = body_change(before_raw, raw)
        if px >= BACK_CHANGE_SHARE:
            return 'pixels', px
        now = screen_sig(get_tree(s).get('nodes', []))
        union = before_sig | now
        if union and len(before_sig & now) / float(len(union)) < 0.6:
            return 'labels', px
        return None, px

    def wait_change(limit):
        deadline = time.time() + limit
        last = (None, 0.0)
        while time.time() < deadline:
            last = changed()
            if last[0]:
                return last
            time.sleep(0.2)
        return last
    by, px = wait_change(BACK_FIRST_S)
    nudged = False
    if not by and how != 'edge-swipe':
        send_plan(s, plan_tap(SCREEN_W / 2.0, 12))
        nudged = True
        by, px = wait_change(max(1.0, a.timeout))
    elif not by:
        by, px = wait_change(max(1.0, a.timeout - BACK_FIRST_S))
    out = {'ok': bool(by), 'how': how + ('+nudge' if nudged else ''), 'changed_by': by, 'changed_share': round(px, 3),
           'navigation_inputs': 1, 'back_s': round(time.time() - t0, 2), 'plan': n, **target}
    if by:   # let the transition finish so the next command sees the destination, not the animation
        deadline, last, since = time.time() + 3.0, None, time.time()
        while time.time() < deadline:
            cur = content_sha(frame_bytes(s))
            if cur != last:
                last, since = cur, time.time()
            elif time.time() - since >= 0.4:
                break
            time.sleep(0.05)
        out['settled_s'] = round(time.time() - t0, 2)
    if not by:
        raise Fail('timeout', 'the screen did not change after one back step', **out)
    return out


def cmd_restart_app(a):
    s = live_session()
    port = (s.get('front') or {}).get('port')
    if not port:
        raise Fail('error', 'no Metro front port recorded')
    import urllib.request
    # c4.5-a3: a second reload sent right after the first one reached home crashed the app inside React Native
    # (Scheduler::uiManagerDidFinishTransaction on the JS thread); spaced 30 s apart, 3 of 3 reloads passed (c4.5-a5).
    # Keep RELOAD_SETTLE_S between a reload's home-ready and the next reload.
    try:
        last = float(counter_path(s, 'reload').read_text())
    except (OSError, ValueError):
        last = s.get('ready_at') or 0
    waited = max(0.0, RELOAD_SETTLE_S - (time.time() - last))
    time.sleep(waited)
    t0 = time.time()
    with urllib.request.urlopen('http://127.0.0.1:%d/__frostline/reload' % port, timeout=5) as r:
        sent = json.loads(r.read())
    if not sent.get('reload_sent'):
        raise Fail('error', 'no packager /message socket held by the front', front=sent)
    # the reload has started when the app asks the front for the bundle again
    run_dir = Path(s['run']) / 'run'
    deadline = t0 + 30
    changed = False
    while time.time() < deadline:
        if not app_pid(s):
            raise Fail('gone', 'app exited after the reload', front=sent)
        if any(t >= t0 for t in front_times(run_dir).get('bundle-requests', [])):
            changed = True
            break
        time.sleep(0.2)
    if not changed:
        raise Fail('timeout', 'the app did not re-request the bundle within 30 s of the reload', front=sent)
    w = watch_home(s, a.timeout)
    if w.ready() is None:
        raise Fail('timeout', 'home not ready within %.0f s of the reload' % a.timeout, front=sent)
    counter_set(s, 'reload', w.ready())
    fr = front_times(Path(s['run']) / 'run')
    req = [t for t in fr.get('bundle-requests', []) if t >= t0]
    sent_t = [t for t in fr.get('bundle-sent', []) if t >= t0]
    return {'ok': True, 'restart_s': round(w.ready() - t0, 1), 'settle_wait_s': round(waited, 1), 'home_by': 'tree' if w.tree and (not w.pixel or w.tree <= w.pixel) else 'pixel',
            'bundle_request_s': round(req[0] - t0, 1) if req else None, 'bundle_sent_s': round(sent_t[0] - t0, 1) if sent_t else None,
            'front': sent,
            'kind': 'js-reload (expo-dev-launcher packager reload via the per-run front; native app, DisplayHost, darlingserver and daemons kept)'}


RELAUNCH_MIN_REMAINING_S = 90.0


def _mtime(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return None


# canon4.8 H10: application-home paths a plain relaunch resets to the seed (the named relaunch slow-mode cache; see
# verdict canon4.8). Empty = keep everything (canon4.7 behaviour); --keep-all-state forces that.
RELAUNCH_DEFAULT_RESET = []


def cmd_relaunch(a):
    """canon4.6 (P70): native app relaunch inside the running launch. The DNS-SD daemon, the Metro front, the prefix
    and the caches stay up; the runner kills the app by its exact PID, then starts darlingserver and the DisplayHost chain
    (FrontBoard host, daemons, app) again on a fresh frames/ (the previous one is kept as frames.g<N>). The app data container is kept,
    as when an app is relaunched on a device. Also works within 60 s after the app died on its own."""
    s = live_session(need_ready=False)
    if s.get('state') not in ('ready', 'relaunching') or not s.get('app_run'):
        raise Fail('no-session', 'session is %s, not ready' % s.get('state'), state=s.get('state'))
    if 'norelaunch' in (s.get('variant') or '').split('+'):
        raise Fail('error', 'this session runs variant norelaunch (no P70 generations); use restart-app')
    if s.get('bound_end') and s['bound_end'] - time.time() < RELAUNCH_MIN_REMAINING_S:
        raise Fail('error', 'the launch ends in %.0f s; run down + up instead' % (s['bound_end'] - time.time()))
    app_run, fr = Path(s['app_run']), frames(s)
    lock_fd = os.open(STATE / 'relaunch.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        raise Fail('busy', 'another relaunch is in progress')
    try:
        return _relaunch(s, a, app_run, fr)
    finally:
        os.close(lock_fd)


def _generation(fr):
    # the runner keeps generation N's frames/ as frames.g<N>: the live generation is 1 + the number of archives
    return 1 + sum(1 for p in fr.parent.glob('frames.g*') if p.name[8:].isdigit())


def _new_app(fr, old, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            pid = int((fr / 'client-pid.txt').read_text().strip())
            if pid != old and os.path.exists('/proc/%d' % pid):
                return pid
        except (OSError, ValueError):
            pass
        time.sleep(0.05)
    return None


def _relaunch(s, a, app_run, fr):
    gen = _generation(fr)
    old = app_pid(s)
    t0 = time.time()
    cur = read_session() or s
    cur.update(state='relaunching', relaunch_t0=t0)
    write_session(cur)
    req = app_run / ('frostline-relaunch-%d.req' % (gen + 1))
    tmp = app_run / ('.frostline-relaunch-%d.tmp' % (gen + 1))
    body = {'t': t0, 'from_pid': old, 'generation': gen + 1, 'clear_state': bool(getattr(a, 'clear_state', False))}
    if getattr(a, 'app', None):   # lab 2 C55: the next app on the same device
        if {'nodevice', 'noservices', 'norelaunch'} & set((s.get('variant') or '').split('+')):
            raise Fail('usage', 'relaunch --app needs the device host (a session without nodevice / noservices / norelaunch)')
        if not (Path(a.app) / 'Info.plist').is_file():
            raise Fail('usage', '--app must be an installed .app directory (with Info.plist)')
        body['app'] = str(Path(a.app).resolve())
    # canon4.8 H10 (P79): reset only some application-home paths to the launch-time seed, or start from a prepared tree
    reset = list(getattr(a, 'reset', None) or [])
    if not body['clear_state'] and not getattr(a, 'state_from', None) and not getattr(a, 'keep_all_state', False):
        reset = sorted(set(reset) | set(RELAUNCH_DEFAULT_RESET))
    if reset:
        body['reset'] = reset
    if getattr(a, 'state_from', None):
        body['state_from'] = str(Path(a.state_from).resolve())
    tmp.write_text(json.dumps(body))
    os.rename(tmp, req)
    phase = {}
    out = {'generation': gen + 1, 'from_pid': old, 'clear_state': bool(getattr(a, 'clear_state', False)),
           'reset': body.get('reset', []), 'state_from': body.get('state_from')}

    def fail(kind, msg):
        cur = read_session() or s
        cur.update(state='ready' if supervisor_alive(cur) else cur.get('state'))
        write_session(cur)
        raise Fail(kind, msg, phases=phase, **out)
    archive = fr.parent / ('frames.g%d' % gen)
    deadline = t0 + 40
    while time.time() < deadline:
        if 'request_taken' not in phase and (app_run / req.with_suffix('.taken').name).exists():
            phase['request_taken'] = round(time.time() - t0, 2)
        if old and 'app_exit' not in phase and not os.path.exists('/proc/%d' % old):
            phase['app_exit'] = round(time.time() - t0, 2)
        if archive.exists():
            phase['frames_archived'] = round(time.time() - t0, 2)
            break
        if not supervisor_alive(s):
            fail('gone', 'the session ended during the relaunch')
        time.sleep(0.05)
    else:
        fail('timeout', 'the runner did not take the relaunch request within 40 s (is this a canon4.6 launch?)')
    # the new generation: fresh frames/, so the input/text channels restart at 1 and the context id is re-read
    for name in ('plan', 'text', 'context'):
        try:
            counter_path(s, name).unlink()
        except OSError:
            pass
    new = None
    deadline = time.time() + 30
    while time.time() < deadline and new is None:
        if 'displayhost' not in phase and (fr / 'provider-stage-pid.txt').exists():
            phase['displayhost'] = round(time.time() - t0, 2)
        new = _new_app(fr, old, 0.1)
    if new is None:
        # the runner starts a relaunched generation that dies early once more (P70 auto-retry): a further frames switch
        new = _new_app(fr, old, 90)
        phase['auto_retry'] = _generation(fr) > gen + 1
        if new is None:
            fail('launch-failed', 'no new app process within 120 s of the frames switch')
    phase['app_spawn'] = round(time.time() - t0, 2)
    out['pid'] = new
    first = None
    watch = HomeWatch(s, 0.5) if fixture(s) and not body.get('app') else ReadyWatch(s, grace=30.0, from_end=True)   # canon4.11 H13; lab 2 C55: --app = any app
    deadline = time.time() + a.timeout
    while time.time() < deadline and watch.ready() is None:
        if first is None and frame_bytes(s):
            first = phase['framebuffer'] = round(time.time() - t0, 2)
        watch.poll()
        if not app_pid(s):
            if phase.get('auto_retry_home'):
                fail('gone', 'the relaunched app exited twice')
            nxt = _new_app(fr, new, 90)   # P70 auto-retry of an early death
            if nxt is None:
                fail('gone', 'the relaunched app exited')
            phase['auto_retry_home'] = round(time.time() - t0, 2)
            new = out['pid'] = nxt
            watch = HomeWatch(s, 0.5) if fixture(s) else ReadyWatch(s, grace=30.0, from_end=True)
            first = None
        time.sleep(0.25)
    if watch.ready() is None:
        fail('timeout', 'home not ready within %.0f s of the relaunch' % a.timeout)
    home = watch.ready()
    ctx = None
    for _ in range(40):
        ctx = context_id(fr)
        if ctx:
            break
        time.sleep(0.25)
    fts = front_times(Path(s['run']) / 'run')
    req_t = [t for t in fts.get('bundle-requests', []) if t >= t0]
    sent_t = [t for t in fts.get('bundle-sent', []) if t >= t0]
    phase.update(bundle_request=round(req_t[0] - t0, 2) if req_t else None,
                 bundle_sent=round(sent_t[0] - t0, 2) if sent_t else None,
                 home=round(home - t0, 2))
    if isinstance(watch, ReadyWatch):   # canon4.11 (lab 4 L4-0043): explicit observations, no backdating
        phase.update(first_ui_s=round(watch.first_ui - t0, 2) if watch.first_ui else None, ready_by=watch.by,
                     stable_ready_s=round(watch.ready() - t0, 2) if watch.ready() else None)
    rec = {'generation': _generation(fr), 't0': t0, 'relaunch_s': round(home - t0, 2), 'phases': phase, 'pid': new,
           'clear_state': out['clear_state'],
           'home_by': 'tree' if watch.tree and (not watch.pixel or watch.tree <= watch.pixel) else 'pixel'}
    cur = read_session() or s
    cur.update(state='ready', generation=_generation(fr), context=ctx or cur.get('context'))
    cur.setdefault('relaunches', []).append(rec)
    write_session(cur)
    counter_set(cur, 'reload', home)
    if ctx:
        counter_set(cur, 'context', ctx)
    with open(Path(s['run']) / 'relaunches.jsonl', 'a') as f:
        f.write(json.dumps(rec) + '\n')
    return dict(rec, ok=True, from_pid=old, context=ctx,
                kind='native relaunch (app, DisplayHost chain and darlingserver re-spawned; DNS-SD, Metro front, prefix and caches kept)')


def cmd_snapshot(a):
    """canon4.7 H09: thread + darlingserver microthread snapshot of the running session (RUN/stallsnap/<n>-manual/)."""
    s = read_session()
    if not s or s.get('state') in ('ended', 'failed'):
        raise Fail('no-session', 'no running session')
    run = Path(s['run'])
    before = set(p.name for p in (run / 'stallsnap').glob('*')) if (run / 'stallsnap').is_dir() else set()
    stall_request(s, 'manual')
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        new = [p for p in (run / 'stallsnap').glob('*') if p.name not in before and (p / 'done').exists()] \
            if (run / 'stallsnap').is_dir() else []
        if new:
            summ = json.loads((new[0] / 'summary.json').read_text())
            return {'ok': True, 'snapshot': str(new[0]), 'processes': summ.get('processes'),
                    'darlingserver_microthreads': summ.get('darlingserver_microthreads')}
        time.sleep(0.25)
    raise Fail('timeout', 'no snapshot within %.0f s (is stallsnap running? see RUN/stallsnap.log)' % a.timeout)


def cmd_doctor(a):
    """canon4.6: the compatibility report of one run (stack/tools/frostline_doctor.py = frostline-doctor 1.0.0): ranked
    missing links, root-cause signatures, resource trends. Default RUN = the current/last session's run directory;
    writes RUN/doctor/doctor.{json,md} unless --stdout. Read-only on the run's files."""
    import importlib.util
    run = a.run
    s = read_session()
    live = bool(s) and s.get('state') not in ('ended', 'failed') and supervisor_alive(s)
    failed = bool(s) and s.get('state') == 'failed'
    if getattr(a, 'host', False) or (not run and not live and not failed and not getattr(a, 'last', False)):
        # devx: nothing running and nothing failed -> check this machine and say what to fix
        import frostline_hostcheck as HC
        r = HC.run(CFG, read_session)
        if HUMAN:
            print('\n'.join(HC.render(UIO, r)))
            sys.exit(0 if r['ok'] else EXIT['error'])
        return dict(r, cmd='doctor', mode='host')
    if not run:
        if not s:
            raise Fail('no-session', 'no launch to explain yet', next='frostline doctor --host')
        run = s['run']
    run = str(Path(run).resolve())
    if not os.path.isdir(run):
        raise Fail('usage', 'not a directory: %s' % run)
    spec = importlib.util.spec_from_file_location('fl_doctor', str(Path(__file__).resolve().with_name('frostline_doctor.py')))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    argv = [run, '--stdout'] if a.stdout else [run, '-o', os.path.join(run, 'doctor')]
    if not HUMAN or a.stdout:
        rc = mod.main(argv)   # prints its own JSON (frostline convention) on stdout
        sys.exit(rc or 0)
    import contextlib, io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mod.main(argv)
    try:
        r = json.loads(buf.getvalue().strip().splitlines()[-1])['runs'][0]
    except (ValueError, IndexError, KeyError):
        print(buf.getvalue())
        sys.exit(rc or 0)
    fs = r.get('findings') or []
    print('%s Launch %s: %s' % (UIO.mark('ok' if r.get('outcome') in ('ok', 'ready', 'pass') else 'warn'), Path(run).name, r.get('outcome')))
    for f in (fs if isinstance(fs, list) else [])[:5]:
        t = f.get('title') or f.get('summary') or f.get('id') if isinstance(f, dict) else str(f)
        print('  · %s' % str(t)[:140])
    if r.get('report'):
        print('  Report  %s' % r['report'])
    sys.exit(rc or 0)


# ------------------------------------------------------------------------------------------------ Maestro-compatible flows
# canon4.5: `frostline flow FILE.yaml` runs a subset of Maestro's flow format on the CLI's primitives, so the same flow
# files also run under real Maestro on a Mac or in CI. Selectors come from the observer's view tree (P65): text matches
# accessibilityLabel / visible text, id matches accessibilityIdentifier (React Native testID). The whole file is checked
# before the first step runs; anything outside the subset fails with exit 12 and names the command or key.
FLOW_HEADER_KEYS = {'appId', 'name', 'tags'}
SELECTOR_KEYS = {'text', 'id', 'index', 'point', 'optional', 'label'}
COMMAND_KEYS = {
    'launchApp': {'appId', 'stopApp', 'clearState', 'label', 'optional'},
    'tapOn': SELECTOR_KEYS | {'retryTapIfNoChange', 'waitToSettleTimeoutMs'},
    'inputText': {'text', 'label', 'optional'},
    'eraseText': {'charactersToErase', 'label', 'optional'},
    'pressKey': {'key', 'label', 'optional'},
    'back': {'label', 'optional'},
    'scroll': {'label', 'optional'},
    'scrollUntilVisible': {'element', 'direction', 'timeout', 'speed', 'visibilityPercentage', 'centerElement', 'label', 'optional'},
    'swipe': {'direction', 'start', 'end', 'duration', 'from', 'label', 'optional'},
    'assertVisible': SELECTOR_KEYS,
    'assertNotVisible': SELECTOR_KEYS,
    'waitForAnimationToEnd': {'timeout', 'label', 'optional'},
    'takeScreenshot': {'path', 'label', 'optional'},
    'extendedWaitUntil': {'visible', 'notVisible', 'timeout', 'label', 'optional'},
}
NO_ARG_OK = {'launchApp', 'back', 'scroll', 'waitForAnimationToEnd'}
FLOW_KEYS = {'enter': 'return', 'backspace': 'backspace', 'tab': 'tab', 'escape': 'escape', 'space': 'space'}
FLOW_LOOKUP_S = 10.0     # tapOn / assertVisible wait for their element this long (Maestro also retries for several s)


class FlowSpecError(Exception):
    pass


class StepFailed(Exception):
    pass


def _selector(cmd, value, where):
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return {'text': str(value)}
    if not isinstance(value, dict):
        raise FlowSpecError('%s: %s needs a text or a selector map' % (where, cmd))
    bad = set(value) - SELECTOR_KEYS
    if bad:
        raise FlowSpecError('%s: %s selector key(s) %s not supported by frostline flow (supported: %s)'
                            % (where, cmd, ', '.join(sorted(bad)), ', '.join(sorted(SELECTOR_KEYS))))
    if not ({'text', 'id', 'point'} & set(value)):
        raise FlowSpecError('%s: %s selector needs text, id or point' % (where, cmd))
    return dict(value)


def flow_load(path):
    import yaml
    try:
        docs = [d for d in yaml.safe_load_all(Path(path).read_text()) if d is not None]
    except (OSError, yaml.YAMLError) as e:
        raise FlowSpecError('cannot read flow: %s' % e)
    if len(docs) != 2 or not isinstance(docs[0], dict) or not isinstance(docs[1], list):
        raise FlowSpecError('a flow is a config section (appId: ...), a "---" line, then a list of commands')
    header, raw = docs
    bad = set(header) - FLOW_HEADER_KEYS
    if bad:
        raise FlowSpecError('flow config key(s) %s not supported by frostline flow (supported: %s)'
                            % (', '.join(sorted(bad)), ', '.join(sorted(FLOW_HEADER_KEYS))))
    cur = (read_session() or {}).get('app') or {}
    f = fixture(cur)
    app_id = cur.get('bundle_id') or (cur.get('app') or {}).get('bundle_id') or (f.BUNDLE_ID if f else None)
    if header.get('appId') != app_id:
        raise FlowSpecError('appId %r: this session runs %s' % (header.get('appId'), app_id))
    if '${' in Path(path).read_text():
        raise FlowSpecError('${...} variables (env, outputs, JavaScript) are not supported by frostline flow')
    steps = []
    for n, item in enumerate(raw, 1):
        where = 'step %d' % n
        if isinstance(item, str):
            cmd, arg = item, None
        elif isinstance(item, dict) and len(item) == 1:
            cmd, arg = next(iter(item.items()))
        else:
            raise FlowSpecError('%s: each step is one command (a string or a one-key map), got %r' % (where, item))
        if cmd not in COMMAND_KEYS:
            raise FlowSpecError('%s: Maestro command %r is not supported by frostline flow (supported: %s)'
                                % (where, cmd, ', '.join(sorted(COMMAND_KEYS))))
        if arg is None and cmd not in NO_ARG_OK:
            raise FlowSpecError('%s: %s needs an argument' % (where, cmd))
        if cmd in ('tapOn', 'assertVisible', 'assertNotVisible'):
            arg = _selector(cmd, arg, where)
            if cmd == 'tapOn':
                bad = set(arg) - COMMAND_KEYS['tapOn']
                if bad:
                    raise FlowSpecError('%s: tapOn key(s) %s not supported' % (where, ', '.join(sorted(bad))))
            if 'point' in arg and cmd != 'tapOn':
                raise FlowSpecError('%s: %s takes text or id, not point' % (where, cmd))
        elif isinstance(arg, dict):
            bad = set(arg) - COMMAND_KEYS[cmd]
            if bad:
                raise FlowSpecError('%s: %s key(s) %s not supported by frostline flow (supported: %s)'
                                    % (where, cmd, ', '.join(sorted(bad)), ', '.join(sorted(COMMAND_KEYS[cmd]))))
        if cmd == 'launchApp' and isinstance(arg, dict) and arg.get('appId', header.get('appId')) != header.get('appId'):
            raise FlowSpecError('%s: launchApp appId %r: one app per session (%s)' % (where, arg['appId'], header.get('appId')))
        if cmd == 'pressKey':
            key = arg.get('key') if isinstance(arg, dict) else arg
            if str(key).lower() not in FLOW_KEYS:
                raise FlowSpecError('%s: pressKey %r is not supported (supported: Enter, Backspace, Tab, Escape, Space; '
                                    'Home, Lock, Volume and Power are device buttons the lab does not model)' % (where, key))
        if cmd == 'scrollUntilVisible':
            if not isinstance(arg, dict) or 'element' not in arg:
                raise FlowSpecError('%s: scrollUntilVisible needs element' % where)
            arg = dict(arg, element=_selector(cmd, arg['element'], where))
            if arg.get('centerElement'):
                raise FlowSpecError('%s: scrollUntilVisible centerElement: true is not supported' % where)
            if str(arg.get('direction', 'DOWN')).upper() not in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                raise FlowSpecError('%s: scrollUntilVisible direction must be UP, DOWN, LEFT or RIGHT' % where)
        if cmd == 'extendedWaitUntil':
            if not isinstance(arg, dict) or len({'visible', 'notVisible'} & set(arg)) != 1:
                raise FlowSpecError('%s: extendedWaitUntil needs exactly one of visible / notVisible' % where)
            k = 'visible' if 'visible' in arg else 'notVisible'
            arg = dict(arg, **{k: _selector(cmd, arg[k], where)})
        if cmd == 'swipe':
            if not isinstance(arg, dict) or not ({'direction'} & set(arg) or {'start', 'end'} <= set(arg)):
                raise FlowSpecError('%s: swipe needs direction, or start and end' % where)
            if 'direction' in arg and str(arg['direction']).upper() not in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                raise FlowSpecError('%s: swipe direction must be UP, DOWN, LEFT or RIGHT' % where)
            if 'from' in arg:
                arg = dict(arg, **{'from': _selector(cmd, arg['from'], where)})
        steps.append({'n': n, 'cmd': cmd, 'arg': arg})
    return header, steps


def flow_point(spec):
    """Maestro point: "x,y" in points or "x%,y%" of the screen"""
    parts = [p.strip() for p in str(spec).split(',')]
    if len(parts) != 2:
        raise StepFailed('point %r is not "x,y" or "x%%,y%%"' % spec)
    out = []
    for v, size in zip(parts, (SCREEN_W, SCREEN_H)):
        out.append(float(v[:-1]) * size / 100.0 if v.endswith('%') else float(v))
    x, y = min(max(out[0], 0), SCREEN_W - 1), min(max(out[1], 0), SCREEN_H - 1)
    return x, y


def _name_matches(pattern, name):
    if name is None:
        return False
    if name.casefold() == pattern.casefold():
        return True
    try:
        return re.fullmatch(pattern, name, re.I | re.S) is not None
    except re.error:
        return False


def flow_matches(nodes, sel):
    """visible nodes matching a selector: text = full match (case-insensitive, string or regex) of accessibilityLabel or
    visible text; id = full match of accessibilityIdentifier (RN testID). Ordered by preference: exact text first,
    buttons first, then the topmost (latest in window-level / subview order)."""
    hits = []
    for nd in nodes:
        if not nd.get('vis') or not nd.get('c'):
            continue
        if 'text' in sel and not any(_name_matches(str(sel['text']), nd.get(k)) for k in ('label', 'text')):
            continue
        if 'id' in sel and not _name_matches(str(sel['id']), nd.get('id')):
            continue
        hits.append(nd)
    if 'index' in sel:
        return hits
    want = str(sel.get('text', '')).casefold()
    return sorted(hits, key=lambda nd: (want not in [str(nd.get(k, '')).casefold() for k in ('label', 'text')],
                                        not nd.get('button'), -nd['i']))


def flow_find(s, sel, timeout):
    deadline = time.time() + timeout
    while True:
        nodes = get_tree(s).get('nodes', [])
        hits = flow_matches(nodes, sel)
        if hits:
            k = int(sel.get('index', 0))
            if k < len(hits):
                return hits[k], nodes
        if time.time() >= deadline:
            return None, nodes
        time.sleep(0.3)


def describe(nd):
    return {'label': nd.get('label') or nd.get('text'), 'id': nd.get('id'), 'cls': nd.get('cls'), 'c': nd.get('c'), 'f': nd.get('f')}


def flow_settle(s, ms=500, timeout=3.0):
    """after an input: give the app up to `timeout` s to show `ms` of unchanged content (rows >= 100); never fails"""
    deadline, last, since = time.time() + timeout, None, time.time()
    while time.time() < deadline:
        cur = content_sha(frame_bytes(s))
        if cur != last:
            last, since = cur, time.time()
        elif time.time() - since >= ms / 1000.0:
            return True
        time.sleep(0.05)
    return False


SWIPE_VECTORS = {'UP': ((0.5, 0.7), (0.5, 0.3)), 'DOWN': ((0.5, 0.3), (0.5, 0.7)),
                 'LEFT': ((0.9, 0.5), (0.1, 0.5)), 'RIGHT': ((0.1, 0.5), (0.9, 0.5))}


def flow_swipe(s, direction, duration=400, origin=None):
    (ax, ay), (bx, by) = SWIPE_VECTORS[direction]
    x0, y0, x1, y1 = ax * SCREEN_W, ay * SCREEN_H, bx * SCREEN_W, by * SCREEN_H
    if origin:
        dx, dy = x1 - x0, y1 - y0
        x0, y0 = origin
        x1, y1 = min(max(x0 + dx, 1), SCREEN_W - 2), min(max(y0 + dy, 1), SCREEN_H - 2)
    send_plan(s, plan_swipe(x0, y0, x1, y1, duration), timeout=10 + duration / 1000.0)
    return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]


def flow_step(s, st, out_dir, state):
    cmd, arg = st['cmd'], st['arg']
    a = arg if isinstance(arg, dict) else {}
    if cmd == 'launchApp':
        cur = read_session()
        if not cur or cur.get('state') in ('ended', 'failed') or not supervisor_alive(cur):
            res = cmd_up(argparse.Namespace(name=None, minutes=23, variant='', timeout=240, no_wait=False))
            state['session'] = live_session()
            return {'started': res.get('session'), 'up_s': res.get('up_s')}
        state['session'] = live_session()
        if a.get('stopApp', True) and not state.get('fresh'):
            # canon4.6: Maestro's launchApp stops and starts the app: the native relaunch (P70); JS reload on norelaunch
            if 'norelaunch' in (state['session'].get('variant') or '').split('+'):
                r = cmd_restart_app(argparse.Namespace(timeout=90))
                return {'relaunched': 'js-reload', 'restart_s': r.get('restart_s')}
            r = cmd_relaunch(argparse.Namespace(timeout=120, clear_state=bool(a.get('clearState'))))
            state['session'] = live_session()
            return {'relaunched': 'native', 'relaunch_s': r.get('relaunch_s'), 'generation': r.get('generation')}
        if not app_pid(state['session']):
            raise StepFailed('the app is not running (stopApp: false keeps the current app and screen)')
        return {'relaunched': False}
    s = state.get('session') or live_session()
    state['session'] = s
    if cmd == 'tapOn':
        if 'point' in arg:
            x, y = flow_point(arg['point'])
            send_plan(s, plan_tap(x, y))
            flow_settle(s)
            return {'tap': [round(x, 1), round(y, 1)]}
        nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S)
        if not nd:
            raise StepFailed('no visible element matches %s within %.0f s; visible: %s'
                             % (json.dumps({k: v for k, v in arg.items() if k in ('text', 'id', 'index')}), FLOW_LOOKUP_S,
                                [x['label'] for x in compact(nodes)][:40]))
        x, y = nd['c']
        send_plan(s, plan_tap(x, y))
        flow_settle(s)
        return {'tap': [x, y], 'element': describe(nd)}
    if cmd in ('assertVisible', 'assertNotVisible') or cmd == 'extendedWaitUntil':
        if cmd == 'extendedWaitUntil':
            want = 'visible' in arg
            sel = arg['visible'] if want else arg['notVisible']
            timeout = float(arg.get('timeout', 10000)) / 1000.0
        else:
            want, sel, timeout = cmd == 'assertVisible', arg, FLOW_LOOKUP_S
        deadline = time.time() + timeout
        while True:
            nodes = get_tree(s).get('nodes', [])
            hits = flow_matches(nodes, sel)
            if 'index' in sel:
                hits = hits[int(sel['index']):int(sel['index']) + 1]
            if bool(hits) == want:
                return {'matched': [describe(h) for h in hits[:3]]} if want else {'absent': True}
            if time.time() >= deadline:
                raise StepFailed('%s %s still %s after %.1f s' % (cmd, json.dumps({k: v for k, v in sel.items() if k in ('text', 'id', 'index')}),
                                                                  'not visible' if want else 'visible', timeout))
            time.sleep(0.3)
    if cmd == 'inputText':
        text = str(a.get('text') if isinstance(arg, dict) else arg)
        r = cmd_type(argparse.Namespace(text=text, via=None, verify=True))
        if not r.get('ok'):
            raise StepFailed('typing failed: %s' % json.dumps(r)[:300])
        return {'via': r.get('via'), 'field': r.get('field'), 'warning': r.get('warning')}
    if cmd == 'eraseText':
        count = int(a.get('charactersToErase', 50) if isinstance(arg, dict) else arg)
        send_plan(s, plan_keys([KEYS['backspace']] * count, hold_ms=20, gap_ms=25), timeout=10 + 0.05 * count)
        q = text_cmd(s, 'query')
        return {'erased': count, 'field': q.get('after', q.get('field_text'))}
    if cmd == 'pressKey':
        key = FLOW_KEYS[str(a.get('key') if isinstance(arg, dict) else arg).lower()]
        send_plan(s, plan_keys([KEYS[key]]))
        flow_settle(s)
        return {'key': key}
    if cmd == 'back':
        r = cmd_back(argparse.Namespace(timeout=15))
        return {'how': r.get('how'), 'back_s': r.get('back_s')}
    if cmd == 'scroll':
        v = flow_swipe(s, 'UP', 400)
        flow_settle(s)
        return {'swipe': v}
    if cmd == 'swipe':
        duration = int(a.get('duration', 400))
        if 'start' in a:
            x0, y0 = flow_point(a['start'])
            x1, y1 = flow_point(a['end'])
            send_plan(s, plan_swipe(x0, y0, x1, y1, duration), timeout=10 + duration / 1000.0)
            v = [x0, y0, x1, y1]
        else:
            origin = None
            if 'from' in a:
                nd, nodes = flow_find(s, a['from'], FLOW_LOOKUP_S)
                if not nd:
                    raise StepFailed('swipe from: no visible element matches %s' % json.dumps(a['from']))
                origin = nd['c']
            v = flow_swipe(s, str(a['direction']).upper(), duration, origin)
        flow_settle(s)
        return {'swipe': v}
    if cmd == 'scrollUntilVisible':
        direction = str(a.get('direction', 'DOWN')).upper()
        swipe_dir = {'DOWN': 'UP', 'UP': 'DOWN', 'RIGHT': 'LEFT', 'LEFT': 'RIGHT'}[direction]
        speed = max(1, min(100, int(a.get('speed', 40))))
        duration = int(1000 - speed * 7)   # Maestro speed 0..100 (default 40) -> 993..300 ms per swipe
        deadline = time.time() + float(a.get('timeout', 20000)) / 1000.0
        swipes = 0
        while True:
            nodes = get_tree(s).get('nodes', [])
            hits = flow_matches(nodes, a['element'])
            full = [h for h in hits if 0 <= h['f'][1] and h['f'][1] + h['f'][3] <= SCREEN_H and 0 <= h['f'][0] + h['f'][2] / 2 <= SCREEN_W] \
                if int(a.get('visibilityPercentage', 100)) >= 100 else hits
            if full:
                return {'element': describe(full[0]), 'swipes': swipes}
            if time.time() >= deadline:
                raise StepFailed('scrollUntilVisible: %s not visible after %d swipes' % (json.dumps(a['element']), swipes))
            flow_swipe(s, swipe_dir, duration)
            swipes += 1
            flow_settle(s, 400, 2.0)
    if cmd == 'waitForAnimationToEnd':
        timeout = float(a.get('timeout', 15000)) / 1000.0
        ok = flow_settle(s, 1000, timeout)
        return {'settled': ok} if ok else {'settled': False, 'warning': 'still animating after %.1f s (continuing, as Maestro does)' % timeout}
    if cmd == 'takeScreenshot':
        name = str(a.get('path') if isinstance(arg, dict) else arg)
        name = re.sub(r'[^0-9A-Za-z._-]', '_', name)
        raw = frame_bytes(s)
        if not raw:
            raise StepFailed('no framebuffer')
        path = out_dir / (name if name.endswith('.png') else name + '.png')
        path.write_bytes(png_bytes(raw))
        return {'path': str(path)}
    raise StepFailed('internal: no handler for %s' % cmd)


def cmd_flow(a):
    try:
        header, steps = flow_load(a.file)
    except FlowSpecError as e:
        raise Fail('unsupported', str(e), file=a.file)
    if a.dry_run:
        return {'ok': True, 'file': a.file, 'name': header.get('name'), 'steps': len(steps), 'dry_run': True,
                'commands': [st['cmd'] for st in steps]}
    cur = read_session()
    if steps[0]['cmd'] != 'launchApp':
        live_session()
    run_dir = Path(cur['run']) if cur and cur.get('state') == 'ready' else None
    name = re.sub(r'[^0-9A-Za-z._-]', '_', Path(a.file).stem)
    state = {'fresh': False}
    rows, failed = [], None
    out_dir = None
    t_flow = time.time()
    for st in steps:
        if failed:
            rows.append({'n': st['n'], 'cmd': st['cmd'], 'status': 'skipped'})
            continue
        if out_dir is None and st['cmd'] != 'launchApp':
            s0 = live_session()
            out_dir = Path(a.output) if a.output else Path(s0['run']) / 'flows' / ('%s-%s' % (name, time.strftime('%H%M%S', time.gmtime())))
            out_dir.mkdir(parents=True, exist_ok=True)
        t = time.time()
        row = {'n': st['n'], 'cmd': st['cmd'], 'arg': st['arg']}
        optional = isinstance(st['arg'], dict) and st['arg'].get('optional')
        try:
            if st['cmd'] == 'launchApp':
                before = read_session()
                was_live = bool(before and before.get('state') == 'ready' and supervisor_alive(before))
                detail = flow_step(None, st, out_dir, state)
                state['fresh'] = not was_live
            else:
                detail = flow_step(None, st, out_dir, state)
            row.update(status='warned' if detail.get('warning') else 'passed', detail=detail)
        except (StepFailed, Fail) as e:
            msg = e.message if isinstance(e, Fail) else str(e)
            if optional:
                row.update(status='warned', detail={'optional_failed': msg})
            else:
                row.update(status='failed', error=msg)
                failed = row
        row['ms'] = round((time.time() - t) * 1000)
        rows.append(row)
        print(json.dumps({'step': row['n'], 'cmd': row['cmd'], 'status': row['status'], 'ms': row['ms']}), file=sys.stderr, flush=True)
    if out_dir is None:   # the flow ended before it had a session (launchApp failed)
        out_dir = Path(a.output) if a.output else STATE / 'flows' / ('%s-%s' % (name, time.strftime('%H%M%S', time.gmtime())))
        out_dir.mkdir(parents=True, exist_ok=True)
    if failed:
        try:
            raw = frame_bytes(live_session(need_ready=False))
            if raw:
                (out_dir / 'failure.png').write_bytes(png_bytes(raw))
        except Fail:
            pass
    report = {'ok': not failed, 'file': str(Path(a.file).resolve()), 'name': header.get('name'), 'appId': header.get('appId'),
              'flow_s': round(time.time() - t_flow, 1), 'passed': sum(r['status'] == 'passed' for r in rows),
              'warned': sum(r['status'] == 'warned' for r in rows), 'failed': 1 if failed else 0,
              'skipped': sum(r['status'] == 'skipped' for r in rows), 'output': str(out_dir), 'steps': rows}
    (out_dir / 'report.json').write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n')
    if failed:
        raise Fail('flow-failed', 'step %d (%s) failed: %s' % (failed['n'], failed['cmd'], failed['error']), **{k: v for k, v in report.items() if k != 'ok'})
    return report


# ------------------------------------------------------------------------------------------------ main

def budget_args(p):
    """lab 4 L4-0100"""
    p.add_argument('--cpus', help='CPU budget: auto (devices: a fair block of the host CPUs; live devices are re-split), share '
                   '(shared CPUs, pools sized to the fair share), all, or a list like 0-2,5')
    p.add_argument('--slots', type=int, choices=range(1, 65), metavar='N',
                   help='with --cpus auto: split the host into at least N blocks (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)')


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        if HUMAN:
            print('\n'.join(H.failure(UIO, self.prog.replace('frostline ', ''), 'usage', message)), file=sys.stderr, flush=True)
            print(self.format_usage().strip(), file=sys.stderr)
        else:
            print(json.dumps({'ok': False, 'error': 'usage', 'message': message, 'usage': self.format_usage().strip()}), flush=True)
        sys.exit(EXIT['usage'])


ADVANCED = '--help-all' in sys.argv


def adv(text):
    """help for diagnostic / lab options: shown by --help-all only (progressive disclosure)"""
    return text if ADVANCED else argparse.SUPPRESS


def parser():
    p = JsonParser(prog='frostline', description=__doc__.split('\n\n')[0],
                   epilog='also: frostline setup [--status|--verify|--derive|--xctest-platform DIR] (the iOS runtime, once); '
                          'frostline mcp (the tools over MCP stdio). See QUICKSTART.md.')
    sub = p.add_subparsers(dest='cmd', required=True, parser_class=JsonParser)
    ex = lambda *lines: dict(formatter_class=argparse.RawDescriptionHelpFormatter, epilog='examples:\n' + '\n'.join('  ' + l for l in lines))
    pw = sub.add_parser('prewarm', help=argparse.SUPPRESS)   # canon4.12 (lab 4 L4-0060): setup and add call it
    pw.add_argument('--app', action='append', required=True, help='simulator .app; repeatable')
    pw.add_argument('--variant', default='')
    pw.add_argument('--timeout', type=float, default=420)
    pw.add_argument('--shot', help='save a screenshot of the first app\'s first screen here')
    pw.add_argument('--cache', choices=('now', 'later', 'off'), default='now', help='canon4.15: the simulator shared cache: build it in '
                    'the first launch (now), in the background after these launches (later; setup), or not at all (off)')
    budget_args(pw)   # lab 4 L4-0100
    ad = sub.add_parser('add', help='install a simulator build (once per build)', **ex(
        'frostline add MyApp.app', 'frostline add ~/Downloads/MyApp.zip', 'frostline add build.tar.gz --name MyApp',
        'frostline add MyApp.app --no-warm      skip the first launch (it does the app\'s one-time work)'))
    ad.add_argument('source', help='MyApp.app, or a .zip/.tar.gz holding one (an arm64 iOS simulator build)')
    ad.add_argument('--name', help='the name to launch it by (default: the .app name)')
    ad.add_argument('--no-warm', action='store_true', help='skip the warm-up launch')
    ad.add_argument('--metro-url', help='React Native dev client: launch it against your Metro at HOST:PORT (kept with the app)')
    ad.add_argument('--metro-bundle-sha256', help=adv('refuse its launches unless Metro serves this JS bundle (kept with the app)'))
    ad.add_argument('--replace', action='store_true', default=True, help=argparse.SUPPRESS)
    ad.add_argument('--from-name', help=argparse.SUPPRESS)
    sub.add_parser('apps', help='list installed apps', **ex('frostline apps', 'frostline apps --json'))
    tr = sub.add_parser('trust', help="the device's user trust store: root certificates every launch trusts", **ex(
        'frostline trust add-root lab-ca.pem   trust a local CA (PEM or DER) in every later launch',
        'frostline trust list', 'frostline trust remove-root 8ddf7ef4'))
    tr.add_argument('action', choices=['add-root', 'remove-root', 'list'])
    tr.add_argument('target', nargs='?', help='add-root: a certificate file; remove-root: 8+ hex digits of its sha256')
    sub.add_parser('help', help='all commands')
    u = sub.add_parser('up', help='launch an app and wait for its first screen', **ex(
        'frostline up "Ice Cubes"            an added app, by name', 'frostline up settings                iOS Settings (no app needed)',
        'frostline up --app /path/to/MyApp.app', 'frostline up MyApp --appearance dark', 'frostline up MyApp --json    (agents: one JSON object)',
        'frostline up --help-all           every option, including diagnostics'))
    u.add_argument('target', nargs='?', help='an added app by name (frostline apps), "settings", or a .app path')
    u.add_argument('--name', help=adv('session name ([0-9A-Za-z.-]+); default agent-<UTC time>'))
    u.add_argument('--minutes', type=int, choices=(10, 23, 60), default=23, help=adv('how long the session may live (default 23)'))
    u.add_argument('--variant', default='', help=adv('diagnostic launch variant tokens joined by +'))
    u.add_argument('--timeout', type=float, default=240, help=adv('seconds to wait for ready (default 240)'))
    u.add_argument('--no-wait', action='store_true', help=adv('return at once; poll frostline status'))
    u.add_argument('--app', help='the path of a simulator .app (or give its name as NAME)')
    u.add_argument('--metro', action='store_true', help='React Native dev client: connect it to Metro on 127.0.0.1:8081')
    u.add_argument('--metro-url', help='React Native dev client: your Metro at HOST:PORT')
    u.add_argument('--metro-bundle-sha256', help=adv('refuse the launch unless Metro serves this JS bundle'))
    u.add_argument('--ui-timeout', type=float, default=300, help='seconds to wait for the first screen (default 300)')
    u.add_argument('--app-arg', action='append', default=[], help='one more launch argument for the app (repeatable)')
    u.add_argument('--appearance', choices=('light', 'dark'), help='light or dark mode')
    u.add_argument('--status-bar-941', action='store_true', help='a tidy status bar: 9:41, full bars, full battery')
    u.add_argument('--doctor', action='store_true', help='record extra diagnostics; frostline down writes a report')
    u.add_argument('--sigtrace', action='store_true', help=adv('bpftrace signal trace into RUN/sigtrace.txt (capped at 2 MB)'))
    budget_args(u)   # lab 4 L4-0100
    te = sub.add_parser('test', help='canon4.9: run an XCTest bundle (JUnit XML + summary)')
    te.add_argument('target', help='the test products directory (with the .xctestrun) or the .app / .xctest in it')
    te.add_argument('--xctestrun', help='the .xctestrun file (default: the only one next to TARGET)')
    te.add_argument('--target', dest='target_name', help='TestTarget (BlueprintName) when the .xctestrun has several')
    te.add_argument('--name')
    te.add_argument('--minutes', type=int, choices=(10, 23, 60), default=10, help='bound of each iteration')
    te.add_argument('--max-iterations', type=int, default=6, help='relaunches after a crash or hang (each skips started tests)')
    te.add_argument('--test-hang', type=int, default=150, help='a test with no result line after this many seconds is stopped (0 = off)')
    te.add_argument('--test-timeout', type=int, default=0, help='XCTest per-test execution allowance (FROSTLINE_XCT_TIMEOUT; 0 = off)')
    te.add_argument('--stall', type=int, default=240, help='stop when the test process printed no suite line after this many seconds')
    te.add_argument('--junit', help='JUnit XML output path (default RUN.test/junit.xml)')
    te.add_argument('--variant', default='', help='diagnostic launch variant tokens (as up; e.g. a bisect core-<name>)')
    budget_args(te)   # lab 4 L4-0100
    sub.add_parser('selftest', help='canon4.10: check the kit, the derived inputs, systemd --user, the CPU set and disk')
    sn = sub.add_parser('snapshot')
    sn.add_argument('--timeout', type=float, default=20)
    d = sub.add_parser('down', **ex('frostline down'))
    d.add_argument('--timeout', type=float, default=240)
    sub.add_parser('status')
    sub.add_parser('devices', help='every device on this host: session, state, CPU budget (lab 4 L4-0097)')
    sc = sub.add_parser('screenshot', **ex('frostline screenshot', 'frostline screenshot /var/lib/frostline/shots/home.png', 'frostline screenshot - > s.png   (PNG on stdout)'))
    sc.add_argument('path', nargs='?')
    t = sub.add_parser('tap', **ex('frostline tap 200 400', 'frostline tap 200 400 --hold 600   (long press)',
                                   'frostline tap --text "Continue"   (a ui-tree label, else OCR of the frame; L4-0109)'))
    t.add_argument('x', type=float, nargs='?')
    t.add_argument('y', type=float, nargs='?')
    t.add_argument('--hold', type=int, default=80)
    t.add_argument('--text', help='tap this visible text: a ui-tree label first, else OCR of the current frame (lab 4 L4-0109)')
    t.add_argument('--contains', action='store_true', help='with --text: the text may be part of a longer label or line')
    t.add_argument('--nth', type=int, help='with --text: which match when several places show it (0 = top-left first)')
    t.add_argument('--wait', type=float, default=0, help='with --text: keep looking up to S seconds')
    t.add_argument('--ocr-only', action='store_true', help='with --text: skip the ui-tree, read the frame only')
    oc = sub.add_parser('ocr', help='visible text on the current frame: OCR lines with boxes in points (lab 4 L4-0109)')
    oc.add_argument('--text', help='only the places showing this text')
    oc.add_argument('--contains', action='store_true')
    dt = sub.add_parser('double-tap', help='two taps in one injector plan (lab 2 P111)')
    dt.add_argument('x', type=float)
    dt.add_argument('y', type=float)
    dt.add_argument('--hold', type=int, default=40)
    dt.add_argument('--gap', type=int, default=90)
    pz = sub.add_parser('pinch', help='two-finger pinch at (x, y): scale > 1 zooms in, < 1 out (lab 2 glass phase N)')
    pz.add_argument('x', type=float)
    pz.add_argument('y', type=float)
    pz.add_argument('scale', type=float)
    pz.add_argument('ms', type=int, nargs='?', default=600)
    pz.add_argument('--distance', type=float, help='start separation in points (default 60, or 160 for scale < 1)')
    pz.add_argument('--angle', type=float, default=0.0, help='finger axis, degrees (0 = horizontal)')
    mt = sub.add_parser('multitouch', help='up to 5 fingers from a JSON path list (lab 2 glass phase N)')
    mt.add_argument('path')
    sw = sub.add_parser('swipe', **ex('frostline swipe 200 700 200 200   (scroll down)'))
    for k in ('x1', 'y1', 'x2', 'y2'):
        sw.add_argument(k, type=float)
    sw.add_argument('ms', type=int, nargs='?', default=300)
    ty = sub.add_parser('type', **ex('frostline type "hello"', 'frostline type "hello" --via hid',
                                     'frostline type --secret < password.txt   (from stdin; never echoed or logged)'))
    ty.add_argument('text', nargs='?')
    ty.add_argument('--via', choices=('hid', 'text'))
    ty.add_argument('--no-verify', dest='verify', action='store_false')
    ty.add_argument('--secret', action='store_true', help='read the text from stdin; never echo or log it (lab 4 L4-0108)')
    k = sub.add_parser('key')
    k.add_argument('name')
    k.add_argument('--count', type=int, default=1)
    ws = sub.add_parser('wait-stable')
    ws.add_argument('ms', type=int, nargs='?', default=1000)
    ws.add_argument('--timeout', type=float, default=15)
    wh = sub.add_parser('wait-home')
    wh.add_argument('--timeout', type=float, default=60)
    lg = sub.add_parser('logs', **ex('frostline logs --native --tail 40', 'frostline logs --grep Error'))
    g = lg.add_mutually_exclusive_group()
    g.add_argument('--js', action='store_true')
    g.add_argument('--native', action='store_true', help='the app process stderr (Darling, observer, NSLog)')
    g.add_argument('--app-stdout', action='store_true', help='the app process stdout')
    lg.add_argument('--since', type=float, help='js only: the last S seconds')
    lg.add_argument('--cursor', type=int, help='byte offset from a previous call')
    lg.add_argument('--tail', type=int)
    lg.add_argument('--grep')
    tr = sub.add_parser('ui-tree', **ex('frostline ui-tree', "frostline ui-tree --json | jq '.nodes[] | .label'"))
    tr.add_argument('--all', action='store_true')
    tr.add_argument('--compact', action='store_true')
    for name in ('tap-label', 'find'):
        tl = sub.add_parser(name, **ex('frostline %s "Settings"' % name, 'frostline %s "Sign" --contains --wait 5' % name))
        tl.add_argument('label')
        tl.add_argument('--contains', action='store_true')
        tl.add_argument('--index', type=int)
        tl.add_argument('--wait', type=float, default=0)
        tl.add_argument('--hold', type=int, default=80)
    bk = sub.add_parser('back')
    bk.add_argument('--timeout', type=float, default=15)
    ra = sub.add_parser('restart-app')
    ra.add_argument('--timeout', type=float, default=90)
    dc = sub.add_parser('doctor', **ex('frostline doctor            check this machine (no app running) or explain the last launch', 'frostline doctor RUN_DIR'))
    dc.add_argument('run', nargs='?')
    dc.add_argument('--host', action='store_true', help='check this machine even when a launch could be explained')
    dc.add_argument('--last', action='store_true', help='explain the last launch even if it ended normally')
    sh = sub.add_parser('_shot')
    sh.add_argument('name')
    dc.add_argument('--stdout', action='store_true')
    rl = sub.add_parser('relaunch')
    rl.add_argument('--timeout', type=float, default=120)
    rl.add_argument('--clear-state', action='store_true', help='start from the launch-time app data (Maestro clearState)')
    rl.add_argument('--reset', action='append', help='canon4.8: reset this application-home path (relative to /Users/runner) '
                    'to the launch-time seed; repeatable')
    rl.add_argument('--state-from', help='canon4.8 lab bisect: start the next generation from this tree (a directory under the run)')
    rl.add_argument('--keep-all-state', action='store_true', help='canon4.8: do not apply the default resets')
    rl.add_argument('--app', help='lab 2 C55 (variant device): start this installed .app directory instead (the next app on the '
                    'same device; the device jobs and LaunchServices stay up)')
    fw = sub.add_parser('flow')
    fw.add_argument('file')
    fw.add_argument('--output', help='directory for screenshots and report.json (default RUN/flows/<name>-<time>)')
    fw.add_argument('--dry-run', action='store_true', help='check the file against the supported subset only')
    lp = sub.add_parser('ls-prep', help='lab 2 C58: seed the LaunchServices store and keep an app\'s registration (one services launch)')
    lp.add_argument('app', help='an app name from frostline apps, or an .app directory')
    lpb = sub.add_parser('_ls-prep')   # lab 2 C58 (hidden): the background form `add` starts
    lpb.add_argument('--app', required=True)
    cb = sub.add_parser('_cache-build')   # canon4.15 (hidden): the background shared-cache build
    cb.add_argument('--app', required=True)
    cb.add_argument('--variant', default='')
    cb.add_argument('--why', default='')
    cb.add_argument('--reorder-only', action='store_true')   # lab 4 L4-0122: the pending order-record pass only
    sv = sub.add_parser('_supervise')
    sv.add_argument('sid')
    return p


def _launch_caches(app_run):
    """canon4.12 (lab 4 L4-0060): what a launch did with the first-on-state caches, from canon's own run record
    (the session's app_run/result.json): base-layer custody and the generation resource view."""
    try:
        r = json.loads((Path(app_run) / 'result.json').read_text())
    except (OSError, ValueError, TypeError):
        return {}
    lc = r.get('runtime_base_layer_cache') or {}
    vc = r.get('view_cache') or {}
    dc = r.get('dyld_cache') or {}
    return {'custody': lc.get('cache'), 'custody_established': lc.get('custody_established'), 'view': vc.get('state'),
            'view_mounted': bool(vc.get('mount')),
            'dyld_cache': {k: dc.get(k) for k in ('state', 'key', 'reason', 'generated', 'images')} if dc else None,
            'dyld_cache_build_s': (r.get('dyld_cache_generation') or {}).get('total_s')}


def cmd_prewarm(a):
    """canon4.12 (lab 4 L4-0060, B16): do every first-on-state job before a user's first `up`. One ordinary launch per app
    to its first screen, then down: on a new state root that is the base-layer fingerprint and custody record, the runtime
    tree verdict, the generation resource view, the DNS-SD template and the compile cache; per app its content verdicts
    and its readahead record. A launch whose record shows neither custody in use nor a fresh custody record is repeated
    (at most 3 launches per app). Nothing is trusted that a launch would not itself have recorded; every check still runs
    on a miss."""
    cur = read_session()
    if cur and cur.get('state') not in ('ended', 'failed') and supervisor_alive(cur):
        raise Fail('busy', 'a session is live', next='frostline down')
    me = [sys.executable, '-B', str(Path(__file__).resolve())]
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    # lab 4 L4-0100: device mode. up/down inherit FROSTLINE_DEVICE; the budget options pass through. The first-touch tracer
    # watches every new process of this user, so with other devices live the order recording is skipped.
    budget = (['--cpus', a.cpus] if getattr(a, 'cpus', None) else []) + (['--slots', str(a.slots)] if getattr(a, 'slots', None) else [])
    def shared():   # checked right before each traced launch
        return bool(DEVICE) and any(x.get('device') != DEVICE for _, x in live_sessions())
    rows = []
    for i, app in enumerate(a.app):
        path = Path(app).resolve()
        if not (path / 'Info.plist').is_file():
            raise Fail('usage', '%s is not a simulator .app bundle' % app)
        for attempt in (1, 2, 3):
            t = time.time()
            name = 'prewarm-%s-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime()), hashlib.sha256(str(path).encode()).hexdigest()[:6])
            # canon4.12 (lab 4 L4-0067): prewarm also builds the simulator shared cache when none matches (the runner does it in
            # the prefix before the provider starts, so this launch's first UI includes the one-time 2.5-4 min build)
            # canon4.12 r7: only an installed layout can admit the cache (lab route: tmpfs view, generation always refused)
            gen = INSTALLED and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off' and getattr(a, 'cache', 'now') == 'now'
            wait = a.timeout + (900 if gen else 0)
            p = subprocess.run(me + ['up', '--name', name, '--app', str(path), '--minutes', '23' if gen else '10',
                                     '--ui-timeout', str(wait), '--timeout', str(wait)] + (['--variant', a.variant] if a.variant else []) + budget,
                               capture_output=True, text=True, env=dict(env, FROSTLINE_DYLD_CACHE_GENERATE='1' if gen else '0',
                                                                        **({} if shared() else {'FROSTLINE_READAHEAD_TRACE': '1'})),   # L4-0081/L4-0100
                               timeout=wait + 120)
            try:
                up = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                up = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
            s = read_session() or {}
            caches = _launch_caches(s.get('app_run'))
            shot = None
            if up.get('ok') and a.shot and i == 0 and attempt == 1:
                subprocess.run(me + ['screenshot', a.shot], capture_output=True, env=env, timeout=60)
                shot = a.shot if Path(a.shot).exists() else None
            lsd_wait = _prewarm_lsd_store(s.get('app_run')) if up.get('ok') else None   # canon4.12 r18
            d = subprocess.run(me + ['down'], capture_output=True, text=True, env=env, timeout=180)
            caches['lsd_store'] = lsd_wait
            rows.append(dict({'app': str(path), 'attempt': attempt, 'ok': bool(up.get('ok')), 'seconds': round(time.time() - t, 1),
                              'first_frame_s': (up.get('boot') or {}).get('first_frame'), 'screenshot': shot,
                              'message': None if up.get('ok') else (up.get('message') or up.get('error') or 'up failed'),
                              'down_ok': d.returncode == 0}, **caches))
            # base-layer cache 'custody' = custody used, 'hit' = a verify-cache hit, 'miss' = this launch walked the layer and
            # recorded it; a view 'fallback' (no mount right) is reported, not retried. Anything else (no record yet, a
            # revoked custody) gets one more launch so the user's first `up` is not the one that pays.
            # lab 4 L4-0122: a launch that built the shared cache is followed by one plain launch before the order record:
            # the first launch after a build still did one-time work that the order launch recorded (MEASURED lab 4 turn 29,
            # Ice Cubes: 4.09 GB record, 1.9 GB of whole framework images; 1.43 GB after one more launch)
            built = up.get('ok') and attempt == 1 and (caches.get('dyld_cache') or {}).get('generated')
            if not built and (not up.get('ok') or caches.get('custody') in ('custody', 'hit', 'miss') or not caches):
                break
        if rows[-1]['ok'] and shared():
            rows.append({'app': str(path), 'attempt': 'first-touch-order', 'ok': True, 'skipped': 'other devices are live (L4-0100)'})
        elif rows[-1]['ok']:
            rows.append(_prewarm_order(me, env, path, a, budget))   # lab 4 L4-0081
    out = {'ok': all(r['ok'] for r in rows), 'apps': rows}
    if getattr(a, 'cache', 'now') == 'later' and out['ok'] and INSTALLED and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off':
        out['shared_cache'] = _cache_spawn(a.app[0], a.variant or '', why='setup')   # canon4.15
    return out


BG_RECORD = AGENT_ROOT / 'bgcache.json'
BG_LOCK = AGENT_ROOT / 'bgcache.lock'


def _bg_record():
    try:
        return json.loads(BG_RECORD.read_text())
    except (OSError, ValueError):
        return {}


def _bg_write(rec):
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = BG_RECORD.with_name('bgcache.json.%d' % os.getpid())
    tmp.write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, BG_RECORD)


def _bg_busy():
    """True while a background build holds BG_LOCK"""
    try:
        fd = os.open(BG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _bg_cpus():
    """canon4.15: the background build's CPUs: the last quarter of the host's (at least one), so the user's launches keep the rest"""
    host = host_cpus()
    return cpu_text(host[-max(1, len(host) // 4):])


def _cache_spawn(app, variant, why, reorder_only=False):
    """canon4.15: start `frostline _cache-build` detached (own session; output in STATE/frostline-agent/bgcache.log).
    lab 4 L4-0122: reorder_only = only the order-record pass for the admitted generation (no build launch)."""
    if _bg_busy():
        return {'state': 'building', 'note': 'a background build is already running'}
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    log = open(AGENT_ROOT / 'bgcache.log', 'ab')
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable')
    env.pop('FROSTLINE_DEVICE', None)
    # lab 4 L4-0117: a traced launch (prewarm, add's warm-up) that spawns the build must not hand it the tracer switch: the
    # build's own launch then traced the whole build and wrote a record for its app (MEASURED c415p: Settings, 8.4 GB).
    env.pop('FROSTLINE_READAHEAD_TRACE', None)
    p = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '_cache-build', '--app', str(app), '--variant', variant,
                          '--why', why] + (['--reorder-only'] if reorder_only else []),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True, env=env)
    log.close()
    return {'state': 'building', 'pid': p.pid, 'cpus': _bg_cpus(), 'log': str(AGENT_ROOT / 'bgcache.log')}


def _cache_lazy(s, a):
    """canon4.15: after an installed launch is ready: no generation matched this launch's view and none is being built ->
    start the background build for that view (Settings, this launch's variant), at most twice per generation key."""
    if not INSTALLED or os.environ.get('FROSTLINE_DYLD_CACHE', 'on') == 'off':
        return None
    dc = (_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}
    if dc.get('state') != 'not-admitted' or not dc.get('key') or _bg_busy():
        return None
    rec = _bg_record()
    tries = (rec.get('tries') or {}).get(dc['key'], 0)
    if tries >= 2 or not rec.get('app') or not Path(rec['app']).is_dir():
        return None
    return dict(_cache_spawn(rec['app'], s.get('variant') or '', why='no generation for key %s' % dc['key'][:12]), key=dc['key'][:12])


def cmd_cache_build(a):
    """canon4.15 (hidden): build the shared cache in the background: one launch of APP on the reserved device `bgcache` with
    generation on (run.py builds and publishes the generation atomically before the app starts, then the app checks that it
    admits), then down. One build at a time (BG_LOCK); the record says what happened (frostline devices shows the device)."""
    fd = os.open(BG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {'ok': True, 'skipped': 'another background build is running'}
    rec = _bg_record()
    me = [sys.executable, '-B', str(Path(__file__).resolve()), '--device', BG_DEVICE]
    env = dict(os.environ, FROSTLINE_OUTPUT='json', FROSTLINE_DYLD_CACHE_GENERATE='1', OS_ACTIVITY_MODE='disable',
               FROSTLINE_BACKGROUND_BUILD='1')   # canon4.16: launch.py gives its unit CPUWeight=idle
    if getattr(a, 'reorder_only', False):   # lab 4 L4-0122: a pending order-record pass for the admitted generation
        env.pop('FROSTLINE_DEVICE', None)
        key = ((rec.get('result') or {}).get('dyld_cache') or {}).get('key') if rec.get('state') == 'done' else None
        t = time.time()
        rows = _bg_reorder(me, env, key) if key and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off' else None
        rec = _bg_record()
        rec.update(reorder=rows, reorder_s=round(time.time() - t, 1), reorder_pending=_reorder_pending(rows), reorder_why=a.why)
        _bg_write(rec)
        return {'ok': True, 'reorder': rows, 'pending': rec['reorder_pending']}
    rec.update(state='building', pid=os.getpid(), app=a.app, variant=a.variant, why=a.why, started=time.time(), finished=None, result=None,
               frozen_s=0)
    _bg_write(rec)
    import threading

    def watchdog():   # a foreground launch that died while it held the freeze must not stall the build
        while True:
            time.sleep(5)
            _bg_release_if_due()
    threading.Thread(target=watchdog, daemon=True).start()
    env.pop('FROSTLINE_DEVICE', None)
    t = time.time()
    name = 'bgcache-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    p = subprocess.run(me + ['up', '--name', name, '--app', a.app, '--minutes', '23', '--ui-timeout', '1500', '--timeout', '1500',
                             '--cpus', _bg_cpus()] + (['--variant', a.variant] if a.variant else []),
                       capture_output=True, text=True, env=env, timeout=1700)
    try:
        up = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        up = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
    try:
        bs = json.loads((AGENT_ROOT / 'devices' / BG_DEVICE / 'session.json').read_text())
    except (OSError, ValueError):
        bs = {}
    caches = _launch_caches(own_app_run(bs)) if bs.get('id') == name else {}
    subprocess.run(me + ['down'], capture_output=True, text=True, env=env, timeout=240)
    dc = caches.get('dyld_cache') or {}
    rec = _bg_record()
    if dc.get('key'):
        tries = rec.setdefault('tries', {})
        tries[dc['key']] = tries.get(dc['key'], 0) + 1
    ok = dc.get('state') == 'admitted'
    rec.update(state='done' if ok else 'failed', finished=time.time(), seconds=round(time.time() - t, 1),
               result={'up_ok': bool(up.get('ok')), 'dyld_cache': dc, 'build_s': caches.get('dyld_cache_build_s'),
                       'message': None if up.get('ok') else (up.get('message') or up.get('error'))})
    _bg_write(rec)
    if ok and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off':
        t1 = time.time()
        rows = _bg_reorder(me, env, dc.get('key'))
        rec = _bg_record()
        rec.update(reorder=rows, reorder_s=round(time.time() - t1, 1), reorder_pending=_reorder_pending(rows))   # L4-0122
        _bg_write(rec)
    return {'ok': ok, 'shared_cache': rec}


def _reorder_pending(rows):
    """lab 4 L4-0122: the apps the order-record pass left without a record of the admitted generation because the host was
    busy (skipped, or discarded twice); the next foreground `down` starts the pass again for them. A recording that failed
    on its own is not pending (the next build's pass or `prewarm` records it), so a broken app never makes every `down`
    start a launch."""
    return [r['app'] for r in rows or () if isinstance(r, dict) and r.get('app') and (r.get('skipped') or r.get('discarded'))]


REORDER_QUIET_S = 20     # lab 4 L4-0122: no foreground session started, ended or live for this long before a recording
REORDER_WAIT_S = 1800    # lab 4 L4-0122: the most one pass waits for such a quiet host in all; then the rest stays pending


def _fg_quiet(since):
    """lab 4 L4-0122: (quiet, last foreground session activity): quiet = no foreground session live and none of their session
    files written in the last REORDER_QUIET_S s (a test runner's next `up` usually follows its `down` within seconds)"""
    last = 0.0
    for sp in session_files():
        try:
            s = json.loads(sp.read_text())
            if s.get('device') == BG_DEVICE:
                continue
            if s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
                return False, time.time()
            last = max(last, sp.stat().st_mtime)
        except (OSError, ValueError):
            continue
    return time.time() - last >= REORDER_QUIET_S, last


def _wait_fg_quiet(deadline):
    while time.time() < deadline:
        if _fg_quiet(0)[0]:
            return True
        time.sleep(2)
    return False


def _cache_reorder_kick():
    """lab 4 L4-0122: after a foreground `down`: an order-record pass left apps pending -> start it again (detached; it waits
    for a quiet host itself). Reads only bgcache.json; never while a background job holds the lock."""
    if not INSTALLED or DEVICE == BG_DEVICE or os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off':
        return None
    rec = _bg_record()
    if rec.get('state') != 'done' or not rec.get('reorder_pending') or _bg_busy():
        return None
    return _cache_spawn(rec.get('app') or '', rec.get('variant') or '', why='reorder pending (%d apps)' % len(rec['reorder_pending']),
                        reorder_only=True)


def _bg_reorder(me, env, gen_key):
    """lab 4 L4-0117: after a new shared-cache generation is admitted, record again the first-touch order of every added app
    whose record does not map it. An app added while the build ran (canon4.15's QUICKSTART order: setup, add, up) was
    recorded without a shared cache: its replay then read the view's framework images the app no longer maps and none of
    the cache pages it does (MEASURED c415p Wikipedia: 1.36 GB of view images, 0 cache bytes). On the background device,
    nothing live in the foreground; a record taken while a foreground session started is discarded (the tracer follows
    every new process of this user), so the next add/prewarm or this pass after the next build records it."""
    ra = readahead_dir()
    if ra is None or not gen_key or not INSTALLED:
        return None
    gen_dir = str(CFG.protected / 'dyld' / gen_key) + '/'
    env = {k: v for k, v in env.items() if k not in ('FROSTLINE_DYLD_CACHE_GENERATE', 'FROSTLINE_READAHEAD_TRACE')}
    # lab 4 L4-0122: the generation's own files are seeds of every recording: evicted first, so the first recording is cold for
    # the cache too. Before, the cache was still resident from its build (or from the previous app's recording), every first
    # recording was mostly uncovered and each app was recorded twice (MEASURED lab 4 turn 29, 4 CPUs: 5 of 5 apps
    # `repeated`, 51-69% uncovered, ~46 s per app).
    try:
        gen_seeds = sorted(str(p) for p in Path(gen_dir).iterdir() if p.is_file() and p.name.startswith('dyld_sim_shared_cache'))
    except OSError:
        gen_seeds = []
    gen_rec = ra / ('.gen-seed-%s.marshal' % gen_key[:16])   # seeds are records (readahead._seed_files): a v1 record of them
    try:
        if gen_seeds:
            gen_rec.write_bytes(marshal.dumps({'version': 1, 'files': [(x,) for x in gen_seeds]}))
            os.chmod(gen_rec, 0o600)
            gen_seeds = [str(gen_rec)]
    except OSError:
        gen_seeds = []
    try:
        return _bg_reorder_apps(me, env, ra, gen_dir, gen_seeds)
    finally:
        try:
            gen_rec.unlink()
        except OSError:
            pass


def _bg_reorder_apps(me, env, ra, gen_dir, gen_seeds):
    """lab 4 L4-0122: _bg_reorder's per-app pass (gen_seeds: a seed record naming the admitted generation's files)"""
    rows = []
    try:
        apps = H.list_apps(CFG)
    except Exception as error:   # noqa: BLE001 - advisory work, never fails the build record
        return [{'error': repr(error)[:200]}]
    deadline = time.time() + REORDER_WAIT_S
    for app in apps:
        path = Path(app['path']).resolve()
        rp = ra / (readahead_order_key(str(path), None) + '.order.marshal')
        try:
            old = rp.read_bytes()
            rec = marshal.loads(old)
        except (OSError, EOFError, ValueError, TypeError):
            old, rec = None, {}   # L4-0122: no record (a discarded or failed one before): record it too
        if any(isinstance(e, (list, tuple)) and len(e) == 7 and str(e[1]).startswith(gen_dir) for e in rec.get('order') or ()):
            continue
        row = None
        for attempt in (1, 2):   # L4-0122: a recording a foreground session interrupted is retried once on a quiet host
            if not _wait_fg_quiet(deadline):   # L4-0122: wait for a quiet host instead of giving up the whole pass
                row = {'app': str(path), 'skipped': 'the host stayed busy (%d s)' % REORDER_WAIT_S}
                break
            t = time.time()
            row = _prewarm_order(me, env, path, argparse.Namespace(variant=None, timeout=400), ['--cpus', _bg_cpus()],
                                 extra_seeds=gen_seeds)
            row['attempt'] = attempt
            touched = []   # any foreground session file written since the recording started (started, ended or live)
            for sp in session_files():
                try:
                    if sp.stat().st_mtime >= t - 1 and json.loads(sp.read_text()).get('device') != BG_DEVICE:
                        touched.append(str(sp))
                except (OSError, ValueError):
                    continue
            if not touched:
                break
            # L4-0122: put the previous record back (before: unlinked, and the pass skipped apps without a record, so the
            # app had no record until the user ran prewarm; MEASURED turn 29: Ice Cubes, KickDebug)
            try:
                if old is not None:
                    tmp = rp.with_name(rp.name + '.%d' % os.getpid())
                    tmp.write_bytes(old)
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, rp)
                else:
                    rp.unlink()
            except OSError:
                pass
            row = dict(row, discarded='a foreground session started while recording')
        rows.append({k: row.get(k) for k in ('app', 'ok', 'seconds', 'order', 'coverage', 'discarded', 'skipped', 'message', 'attempt')})
        if row.get('skipped'):
            rows += [{'app': str(Path(x['path']).resolve()), 'skipped': 'the host stayed busy'} for x in apps[apps.index(app) + 1:]]
            break
    return rows


def _prewarm_lsd_store(app_run, limit=240.0):
    """canon4.12 r18: when this launch seeded the hosted lsd's system store (run.py lsd_system_store source 'seed'), wait until
    run.py's keeper saved it (<cache>/complete.json), at most `limit` s. Returns {'source', 'waited_s', 'saved'} or None."""
    try:
        st = json.loads((Path(app_run) / 'result.json').read_text()).get('lsd_system_store') or {}
    except (OSError, ValueError, TypeError):
        return None
    if st.get('source') != 'seed' or not st.get('cache'):
        return {'source': st.get('source')} if st else None
    t0, done = time.time(), Path(st['cache']) / 'complete.json'
    while not done.is_file() and time.time() - t0 < limit:
        time.sleep(2)
    return {'source': 'seed', 'waited_s': round(time.time() - t0, 1), 'saved': done.is_file()}


def _readahead_tracers():
    """canon4.12 r7: pids of this user's running first-touch tracers (exact argv match on readahead.py trace)."""
    out = []
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                argv = Path('/proc', d, 'cmdline').read_bytes().split(b'\0')
            except OSError:
                continue
            if str(READAHEAD_TOOL).encode() in argv and b'trace' in argv:
                out.append(int(d))
    return out


ORDER_UNCOVERED_MAX = 0.25   # lab 4 L4-0117: see _prewarm_order


def _prewarm_order(me, env, path, a, budget=(), extra_seeds=()):
    """lab 4 L4-0081: one recording launch for the first-touch order. The files the earlier launches recorded are evicted
    from the page cache first (posix_fadvise DONTNEED: clean, unmapped pages of files this user can read; no root), so
    the tracer sees them become resident in the order this launch first touches them, as after a cache drop."""
    ra = readahead_dir()
    t = time.time()
    row = {'app': str(path), 'attempt': 'first-touch-order', 'ok': False}
    if ra is None:
        return dict(row, ok=True, skipped='readahead off')
    order = readahead_order_key(str(path), a.variant)
    # lab 4 L4-0112: up to the tracer's own deadline (readahead.TRACE_DEADLINE, 240 s) plus its tail. 120 s was shorter than
    # a prewarm launch that builds the shared cache (MEASURED c414p: 170-249 s); that launch's tracer then finished after the
    # order launch and overwrote its record (12.7 GB, stop_ms 207,217).
    def settle():
        for _ in range(500):   # canon4.12 r7: earlier launches' tracers (prewarm traces every launch) finish first
            if not _readahead_tracers():
                break
            time.sleep(0.5)
        return [str(p) for p in (ra / (readahead_key(str(path)) + '.marshal'), ra / (order + '.order.marshal')) if p.exists()] + \
            [x for x in extra_seeds if os.path.exists(x)]   # lab 4 L4-0122: e.g. the admitted generation's cache files

    def once(tag):
        t1 = time.time()
        p = subprocess.run(me + ['up', '--name', 'prewarm-order%s-%s-%d' % (tag, hashlib.sha256(str(path).encode()).hexdigest()[:8], int(t1)),
                                 '--app', str(path), '--timeout', str(a.timeout), '--ui-timeout', str(a.timeout), '--minutes', '10'] +
                           (['--variant', a.variant] if a.variant else []) + list(budget),
                           capture_output=True, text=True, timeout=a.timeout + 120, env=dict(env, FROSTLINE_READAHEAD_TRACE='1'))
        try:
            up = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            up = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
        stats = None
        for _ in range(60):   # the tracer writes TAIL s after first UI
            try:
                with open(ra / (order + '.order.marshal'), 'rb') as f:
                    rec = marshal.load(f)
                if rec.get('recorded', 0) >= t1:
                    stats = rec.get('stats')
                    break
            except (OSError, EOFError, ValueError, TypeError, AttributeError):
                pass
            time.sleep(0.5)
        d = subprocess.run(me + ['down'], capture_output=True, text=True, env=env, timeout=180)
        return up, stats, d

    seeds = settle()
    # the order record is overwritten by the launch below: keep its file list for the coverage check
    snap = ra / ('.seed-%d.order.marshal' % os.getpid())
    cov_seeds = list(seeds)
    if str(ra / (order + '.order.marshal')) in seeds:
        try:
            snap.write_bytes((ra / (order + '.order.marshal')).read_bytes())
            cov_seeds = [x for x in seeds if x != str(ra / (order + '.order.marshal'))] + [str(snap)]
        except OSError:
            cov_seeds = [x for x in seeds if x != str(ra / (order + '.order.marshal'))]
    ev = subprocess.run([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'evict'] + seeds, capture_output=True, text=True, timeout=300)
    up, stats, d = once('')
    again = None
    if up.get('ok') and stats is not None:
        # lab 4 L4-0117: a record made mostly of files the eviction did not cover is a warm record: those files were found
        # as an earlier process left them (a fresh add has no seed record at all; after a new shared-cache generation the
        # seeds never named the cache, still resident from its build). MEASURED c415p: 3.17 GB with `seeds: 0`, and 2.67 GB
        # with 1.34 GB of shared cache on the first launch after a rebuild; 1.57 GB (cache 0.52 GB) once covered. Evict
        # what this launch recorded and record once more.
        cov = subprocess.run([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'coverage', str(ra / (order + '.order.marshal'))] + cov_seeds,
                             capture_output=True, text=True, timeout=120)
        try:
            again = json.loads(cov.stdout)
        except ValueError:
            again = None
        if again and again.get('uncovered_frac', 0) > ORDER_UNCOVERED_MAX:
            seeds = settle()
            ev = subprocess.run([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'evict'] + seeds, capture_output=True, text=True, timeout=300)
            up, stats, d = once('-again')
            again['repeated'] = True
    try:
        snap.unlink()
    except OSError:
        pass
    return dict(row, ok=bool(up.get('ok')) and stats is not None, seconds=round(time.time() - t, 1),
                first_frame_s=(up.get('boot') or {}).get('first_ui'), evicted=(ev.stdout.strip() or ev.stderr.strip())[-300:],
                order=stats, down_ok=d.returncode == 0, coverage=again,
                message=None if up.get('ok') else (up.get('message') or up.get('error') or 'up failed'))


LS_DEVICE = 'bgls'   # lab 2 C58: the reserved device of the LaunchServices prep
LS_LOCK = AGENT_ROOT / 'lsprep.lock'


def _ls_kept(app, t0=0.0):
    """lab 2 C58: the kept LaunchServices store that names APP (run.py writes lsd-store/app-<key>/complete.json)"""
    for c in Path(FC.protected_dir(CFG, 'lsd-store')).glob('app-*/complete.json'):
        try:
            d = json.loads(c.read_text())
        except (OSError, ValueError):
            continue
        # run.py keys on the launch's own copy of the bundle (its path differs from STATE/apps): match the bundle's name
        if Path(d.get('app', '')).name == Path(app).name and d.get('saved_wall', 0) >= t0:
            return str(c.parent)
    return None


def _ls_spawn(app):
    """lab 2 C58: start `frostline _ls-prep` detached (own session; output in STATE/frostline-agent/lsprep.log)"""
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    log = open(AGENT_ROOT / 'lsprep.log', 'ab')
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable')
    env.pop('FROSTLINE_DEVICE', None)
    env.pop('FROSTLINE_READAHEAD_TRACE', None)
    p = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '_ls-prep', '--app', str(app)],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True, env=env)
    log.close()
    return {'state': 'preparing', 'pid': p.pid, 'log': str(AGENT_ROOT / 'lsprep.log')}


def cmd_ls_prep(a):
    """lab 2 C58: one services launch of APP that seeds the LaunchServices store (first time per runtime) and keeps APP's
    registration with it (run.py, lsd-store/app-<key>), then down; the first `up APP --variant services` then neither seeds nor
    registers. One prep at a time (LS_LOCK); on the reserved device `bgls`, at the background build's CPUs."""
    app = Path(a.app).expanduser()
    if not app.is_dir():   # an app name from `frostline apps`
        app = Path(next((i['path'] for i in H.list_apps(CFG) if a.app in (i.get('name'), Path(i['path']).stem)), a.app))
    app = app.resolve()
    if not (app / 'Info.plist').is_file():
        raise Fail('usage', 'not an app: %s' % app, next='frostline ls-prep NAME   (an app from frostline apps)')
    if _ls_kept(app):
        return {'ok': True, 'app': str(app), 'kept': _ls_kept(app), 'skipped': 'already kept'}
    fd = os.open(LS_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {'ok': True, 'skipped': 'another LaunchServices prep is running'}
    t = time.time()
    me = [sys.executable, '-B', str(Path(__file__).resolve()), '--device', LS_DEVICE]
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable', FROSTLINE_BACKGROUND_BUILD='1')
    env.pop('FROSTLINE_DEVICE', None)
    tries = []
    for attempt in (1, 2):   # lab 2 t20: a second launch (fresh device host and lsd) when lsd's first-ever seed stalled (2 of 6)
        tries.append(_ls_prep_once(app, me, env))
        if tries[-1]['ok']:
            break
    return dict(tries[-1], attempts=len(tries), seconds=round(time.time() - t, 1))


def _ls_prep_once(app, me, env):
    t = time.time()
    p = subprocess.run(me + ['up', '--name', 'lsprep-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime()), '--app', str(app),
                             '--minutes', '10', '--ui-timeout', '400', '--timeout', '600', '--cpus', _bg_cpus(), '--variant', 'services'],
                       capture_output=True, text=True, env=env, timeout=900)
    try:
        up = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        up = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
    kept, deadline = None, time.time() + 90
    while time.time() < deadline and not kept:
        kept = _ls_kept(app, t)
        time.sleep(1)
    subprocess.run(me + ['down'], capture_output=True, env=env, timeout=300)
    return {'ok': bool(kept), 'app': str(app), 'kept': kept, 'up_ok': bool(up.get('ok')), 'seconds': round(time.time() - t, 1),
            'message': None if kept else (up.get('message') or 'no kept registration within 90 s')}


def cmd_add(a):
    """devx: copy a simulator build into STATE/apps once, checked; then one warm-up launch does its one-time work."""
    src = Path(a.source).expanduser()
    if a.source == '-':   # the client streams a tar from the caller's account (frostline_client.py)
        tmp = R / 'tmp' / ('add-stdin-%d.tar' % os.getpid())
        tmp.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, 'wb') as f:
            shutil_copy = __import__('shutil').copyfileobj
            shutil_copy(sys.stdin.buffer, f, 1 << 20)
        src = tmp
    elif not src.exists():
        raise Fail('usage', 'no file or folder at %s' % src, next='frostline add path/to/MyApp.app')
    try:
        label = a.name or (getattr(a, 'from_name', None) or src.name).split('.')[0]
        with (UIO.stage('Add %s' % label) if UIO.live and not GFLAGS['quiet'] else _Null()):
            launch = None
            if a.metro_url or a.metro_bundle_sha256:   # canon4.16: kept beside the app, used by every `up` of it
                if a.metro_url and not re.fullmatch(r'[0-9A-Za-z.-]+:[0-9]{1,5}', a.metro_url):
                    raise Fail('usage', '--metro-url takes HOST:PORT, for example 127.0.0.1:8081')
                if a.metro_bundle_sha256 and not re.fullmatch(r'[0-9a-f]{64}', a.metro_bundle_sha256):
                    raise Fail('usage', '--metro-bundle-sha256 takes a 64-digit hex sha256')
                launch = {'metro_url': a.metro_url or '127.0.0.1:8081', 'metro_bundle_sha256': a.metro_bundle_sha256}
            info = H.add_app(CFG, src, a.name, shown=getattr(a, 'from_name', None), launch=launch)
    except H.AddError as e:
        raise Fail('usage', e.what, why=e.why, next=e.nxt)
    except PermissionError as e:
        raise Fail('usage', "frostline can't read %s" % src, why=str(e),
                   next='run it from your own account: frostline add %s   (the frostline command copies it for you)' % src)
    finally:
        if a.source == '-':
            src.unlink(missing_ok=True)
    out = dict(info, ok=True)
    if not a.no_warm:
        s = read_session()
        if s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
            out['warm'] = {'skipped': 'another app is running; it warms up on its first launch'}
        else:
            t = time.time()
            env = dict(os.environ, FROSTLINE_OUTPUT='json')
            cli = [sys.executable, '-B', str(Path(__file__).resolve())]
            stage = UIO.stage('First launch of %s' % info['name']).__enter__() if UIO.live and not GFLAGS['quiet'] else None
            # lab 4 L4-0117: the warm-up launch is traced (as prewarm traces its launches), so the order launch below has a
            # record of this app's files to evict first. Untraced, a fresh add had no seed record: nothing was evicted and the
            # order launch recorded every already-resident page of each file it opened (MEASURED c415p: Ice Cubes 3.17 GB,
            # 1.32 GB of it shared cache, `seeds: 0`; the replay then spent its whole 60 s deadline on it).
            shared = bool(DEVICE) and any(x.get('device') != DEVICE for _, x in live_sessions())
            p = subprocess.run(cli + ['up', '--app', info['path'], '--ui-timeout', '150', '--timeout', '400', '--minutes', '10'],
                               capture_output=True, text=True, env=env if shared else dict(env, FROSTLINE_READAHEAD_TRACE='1'))
            try:
                r = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                r = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
            w = {'ok': bool(r.get('ok')), 'message': r.get('message'), 'first_frame_s': (r.get('boot') or {}).get('first_frame'),
                 'run': r.get('run')}
            if r.get('ok'):
                shot = R / 'shots' / ('%s-first.png' % re.sub(r'[^0-9A-Za-z.-]+', '-', info['name']))
                shot.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(cli + ['screenshot', str(shot)], capture_output=True, env=env)
                w['screenshot'] = str(shot) if shot.exists() else None
            subprocess.run(cli + ['down'], capture_output=True, env=env)
            w['seconds'] = round(time.time() - t, 1)
            if w['ok']:   # canon4.12 r7 (lab 4 L4-0081): record the first-touch order (one evicted launch, ~15-20 s)
                o = _prewarm_order(cli, env, Path(info['path']), argparse.Namespace(variant=None, timeout=400))
                w['order'] = {k: o.get(k) for k in ('ok', 'seconds', 'first_frame_s', 'order', 'message', 'skipped', 'coverage')}
                w['seconds'] = round(time.time() - t, 1)
            if stage:
                (stage.ok('first screen in %s' % U.human_time(w['first_frame_s'] or w['seconds'])) if w['ok'] else stage.warn('no first screen'))
            out['warm'] = w
    # lab 2 C58: the LaunchServices store and this app's registration, in the background. canon4.18: opt-in
    # (FROSTLINE_LS_PREP=on): the prep held LAUNCH.lock, so the `up` right after `add` failed busy (MEASURED, r3 seal VM); for a
    # later `up --variant services`, run `frostline ls-prep APP` first
    if os.environ.get('FROSTLINE_LS_PREP', 'off') == 'on':
        out['ls_prep'] = {'kept': _ls_kept(info['path'])} if _ls_kept(info['path']) else _ls_spawn(info['path'])
    return out


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def cmd_shot(a):
    """devx: the bytes of a screenshot frostline saved in STATE/shots (the client copies it next to the caller)."""
    p = R / 'shots' / Path(a.name).name
    if p.suffix != '.png' or not p.is_file():
        raise Fail('not-found', 'no saved screenshot %s' % p.name)
    sys.stdout.buffer.write(p.read_bytes())
    sys.stdout.flush()
    return None


def cmd_apps(a):
    return {'ok': True, 'apps': H.list_apps(CFG), 'dir': str(H.apps_dir(CFG))}


TRUST_ROOTS = R / 'trust' / 'roots'   # lab 4 L4-0123 (launch.py passes it to the runner: --trust-roots)


def cmd_trust(a):
    """lab 4 L4-0123: `frostline trust add-root CERT | remove-root SHA256 | list`: the simulated device's user trust store
    (the `simctl keychain add-root-cert` equivalent). Roots are kept in STATE/trust/roots and seeded into every later launch's
    device home; a live session keeps the store it started with."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('frostline_trust_roots', Path(__file__).resolve().with_name('trust_roots.py'))
    trm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trm)
    if a.action == 'list':
        return {'ok': True, 'roots': trm.listing(TRUST_ROOTS), 'dir': str(TRUST_ROOTS)}
    if not a.target:
        raise Fail('usage', '%s needs %s' % (a.action, 'a certificate file' if a.action == 'add-root' else 'a sha256 prefix'))
    try:
        if a.action == 'add-root':
            info = trm.add(TRUST_ROOTS, Path(a.target).expanduser().read_bytes())
            out = {'ok': True, 'added': info, 'next': 'frostline up APP (the next launch trusts it)'}
            if not info['self_issued']:
                out['warning'] = 'not self-issued: trusted as an anchor anyway (as simctl does)'
            return out
        return {'ok': True, 'removed': trm.remove(TRUST_ROOTS, a.target)}
    except (OSError, ValueError) as error:
        raise Fail('usage', 'trust %s: %s' % (a.action, error))


def main():
    argv = ['--help' if x == '--help-all' else x for x in ARGV]
    if argv[:1] == ['setup']:   # canon4.8: frostline setup (stack/tools/frostline_setup.py; setup --help)
        setup = Path(__file__).resolve().with_name('frostline_setup.py')
        os.execv(sys.executable, [sys.executable, '-B', str(setup)] + sys.argv[2:])
    if argv[:1] == ['mcp']:   # canon4.6: stdio MCP server wrapping this CLI
        if argv[1:2] == ['--connect']:   # devx: the one line that connects Claude Code to this box
            print(H.mcp_line(CFG))
            sys.exit(0)
        mcp = Path(__file__).resolve().with_name('frostline_mcp.py')
        os.execv(sys.executable, [sys.executable, '-B', str(mcp)] + sys.argv[2:])
    if not argv:   # devx: a short overview, not a usage error
        if HUMAN:
            print('\n'.join(H.overview(UIO, CFG, read_session)))
        else:
            emit({'ok': True, 'cmd': 'overview', 'apps': [x['name'] for x in H.list_apps(CFG)],
                  'runtime_ready': (R / 'machine.json').is_file(), 'session': (read_session() or {}).get('state')})
        sys.exit(0)
    if argv[:1] == ['help'] or (argv[:1] in (['-h'], ['--help']) and len(argv) == 1):
        print('\n'.join(H.help_lines(UIO)))
        sys.exit(0)
    try:
        a = parser().parse_args(argv)
    except SystemExit as e:
        sys.exit(EXIT['usage'] if e.code else 0)
    if a.cmd == '_supervise':
        sys.exit(cmd_supervise(a.sid))
    if _DEV_ARG and _DEV_ARG != 'auto' and not re.fullmatch(DEVICE_RE, _DEV_ARG):   # lab 4 L4-0097
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': 'device must match %s' % DEVICE_RE})
        sys.exit(EXIT['usage'])
    if _DEV_ARG == 'auto' and a.cmd != 'up':   # lab 4 L4-0097
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': '--device auto is for up; name the device'})
        sys.exit(EXIT['usage'])
    fn = {'prewarm': cmd_prewarm, 'add': cmd_add, 'apps': cmd_apps, 'trust': cmd_trust, '_shot': cmd_shot, 'up': cmd_up, 'down': cmd_down, 'status': cmd_status, 'screenshot': cmd_screenshot, 'tap': cmd_tap, 'double-tap': cmd_double_tap, 'pinch': cmd_pinch, 'multitouch': cmd_multitouch,
          'swipe': cmd_swipe, 'type': cmd_type, 'key': cmd_key, 'wait-stable': cmd_wait_stable, 'wait-home': cmd_wait_home,
          'logs': cmd_logs, 'ui-tree': cmd_ui_tree, 'tap-label': cmd_tap_label, 'find': cmd_find, 'ocr': cmd_ocr,
          'restart-app': cmd_restart_app, 'relaunch': cmd_relaunch, 'doctor': cmd_doctor, 'back': cmd_back, 'flow': cmd_flow,
          'snapshot': cmd_snapshot, 'test': cmd_test, 'selftest': cmd_selftest, 'devices': cmd_devices,
          '_cache-build': cmd_cache_build, 'ls-prep': cmd_ls_prep, '_ls-prep': cmd_ls_prep}[a.cmd]
    try:
        out = fn(a)
        if out is not None:
            emit(dict(out, cmd=a.cmd))
            sys.exit(0 if out.get('ok', True) else EXIT['error'])
        sys.exit(0)
    except Fail as f:
        emit(dict(f.extra, ok=False, cmd=a.cmd, error=f.kind, message=f.message))
        sys.exit(EXIT[f.kind])
    except H.AddError as e:
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': e.what, 'why': e.why, 'next': e.nxt})
        sys.exit(EXIT['usage'])
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:   # unexpected: still one JSON line
        emit({'ok': False, 'cmd': a.cmd, 'error': 'error', 'message': repr(e)[:500]})
        sys.exit(EXIT['error'])


if __name__ == '__main__':
    main()
