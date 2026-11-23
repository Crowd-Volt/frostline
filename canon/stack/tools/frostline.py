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
  frostline flow FILE.yaml [--output DIR] [--dry-run]       run a Maestro-format flow (subset; docs/agent/SKILL.md)
  frostline restart-app [--timeout S] [--settle S]         JS reload through the per-run Metro front; native stack stays warm
  frostline relaunch [--clear-state] [--timeout S]                         native app relaunch: app, DisplayHost chain, darlingserver re-spawned; rest kept
  frostline mcp                                            MCP server on stdio (tools/frostline_mcp.py; docs/agent/SKILL.md)
  frostline view                                           watch and touch the devices in a browser (loopback + token; tools/frostline_view.py)
  frostline doctor [RUN] [--stdout]                        compatibility report of a run (tools/frostline_doctor.py)
  frostline devices                                        every device's session and CPU budget (lab 4 L4-0097/L4-0100)
  frostline bench [--quick] [--app NAME] [--budgets FILE]  time launch, start-up, ui-tree, screenshot and tap; pass or fail against the budgets

lab 4 L4-0097, concurrent devices: --device NAME (anywhere on the command line) or FROSTLINE_DEVICE=NAME runs any command
against one of several independent devices on this host (own session, state, input and launch lock under
frostline-agent/devices/NAME; own prefix, darlingserver, DisplayHost, DNS-SD daemon). `up --device auto` takes the first
free d1..d16. Without --device nothing changes: the solo session, its state and LAUNCH.lock are as before, and a solo `up`
still refuses while any device is live (devices hold LAUNCH.lock shared; the solo session holds it exclusive).
lab 4 L4-0100, per-device CPU budget: a device `up` takes `--cpus auto|share|all|LIST` (default auto) and `--slots N`
(FROSTLINE_DEVICE_SLOTS): the host's allowed CPUs split into max(N, live devices + 1) equal blocks (devices/CPUS.lock).

Every command prints one JSON object on stdout (exit 0 = ok). Exit codes: 1 error, 2 usage (or an output path it may not write), 3 no session / not ready,
4 busy (LAUNCH.lock held or another launch live), 5 timeout, 6 session ended or app gone, 7 label not found,
8 launch failed, 9 disk below 50 GB, 10 recipe verify failed, 11 flow step failed, 12 flow uses something outside
the supported Maestro subset. Every call is appended to the session's
agent-calls.jsonl (the transcript).
"""
import argparse
import base64
import collections
import contextlib
import fcntl
import hashlib
import json
import marshal
import os
import re
import shutil
import shlex
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import math
import zlib
from decimal import Decimal
from pathlib import Path

# canon4.11 H13: paths, mode and host resources come from one resolver (tools/frostline_config.py): FROSTLINE_HOME = an
# installed kit (env, /etc/frostline/home or the kit this file is in), FROSTLINE_STATE = writable state; else the main lab.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from functools import partial as _warm_partial
import frostline_warm_pool as WP
import frostline_type_secret as TS   # cv-ci r2: flow secrets into React Native fields
from frostline_type_secret import _alnum, _subseq
from frostline_commands import tap as TAP_COMMAND, up_effects as UP_EFFECTS  # noqa: E402
from frostline_commands import host_reads  # noqa: E402
from frostline_commands import observation  # noqa: E402
from frostline_commands import input as INPUT  # noqa: E402
from frostline_commands.input import KICK_MS, KICK_PT, SCROLL_MAX_PAGES  # noqa: E402
from frostline_commands import conditions as CONDITIONS, logs as LOGS  # noqa: E402
from frostline_commands.conditions import EXPECT_TIMEOUT_S, LOOP_SHARE  # noqa: E402
from frostline_commands import lifecycle as LIFECYCLE  # noqa: E402
from frostline_commands.host import Host as CommandHost  # noqa: E402
from frostline_commands.registry import COMMANDS  # noqa: E402
from frostline_commands.schema import Converter as CommandConverter  # noqa: E402
from frostline_commands.status import COMMAND as STATUS_SPEC  # noqa: E402
from frostline_commands.tap import COMMAND as TAP_SPEC  # noqa: E402
from frostline_commands.up import COMMAND as UP_SPEC  # noqa: E402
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
DEVICE_MAX = 16
# canon4.15: the reserved device that builds the simulator shared cache in the background (never holds the host LAUNCH.lock)
BG_DEVICE = 'bgcache'


def set_device(name):
    global STATE, SESSION, LAUNCH_LOCK, DEVICE
    DEVICE = name
    STATE = AGENT_ROOT / 'devices' / name
    SESSION = STATE / 'session.json'
    LAUNCH_LOCK = STATE / 'LAUNCH.lock'


def busy_next():
    """canon4.35.1 (build stream, team box): several people share the service user, and a plain `up` takes the one default
    device, so everyone after the first got `busy`. Point a caller who is not the service user at a device of their own
    (per-caller devices by default: canon4.36)."""
    caller = os.environ.get('FROSTLINE_CALLER') or ''
    if DEVICE:
        return 'frostline --device %s down   (or another device: frostline --device NAME up ...)' % DEVICE
    # the busy session is the solo one (no --device): it holds the whole host, so no device can start beside it (MEASURED
    # canon4.35.1 r12 VM: a second login's FROSTLINE_DEVICE up waited 30 s, then "a solo launch holds LAUNCH.lock")
    if caller and caller != (os.environ.get('USER') or '') and re.fullmatch(DEVICE_RE, caller):
        return ('the default session takes the whole host: devices start when it ends (frostline down, by whoever started it). '
                'On a shared box everyone uses their own device: FROSTLINE_DEVICE=%s frostline up ...' % caller)
    return 'frostline down   (the default session takes the whole host; devices start when it ends)'


def host_busy_next():
    """canon4.35.1: a plain `up` while devices are live (the default session needs the whole host)"""
    caller = os.environ.get('FROSTLINE_CALLER') or ''
    me = caller if caller and re.fullmatch(DEVICE_RE, caller) else 'NAME'
    return 'devices are running (frostline devices); use one of your own: FROSTLINE_DEVICE=%s frostline up ...' % me


def _device_from_argv():
    d = os.environ.get('FROSTLINE_DEVICE') or None
    argv = sys.argv
    for i in range(1, len(argv)):
        if argv[i] == '--' or argv[i:i + 2] == ['view', 'visitor']:
            break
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


def _take_flag(name):
    """remove this CLI's own NAME (before any `--`) from sys.argv; True when it was there"""
    for i in range(1, len(sys.argv)):
        if sys.argv[i] == '--':
            break
        if sys.argv[i] == name:
            del sys.argv[i]
            return True
    return False


# goru review finding 4: every inner call of a code-mode run carries this mark; on a team box it reaches only a device the
# caller owns (a share admits ordinary reads, never a run's)
RUN_OWNER_ONLY = _take_flag('--run-owner-only')
# a command a code-mode run started (through the service, or directly on a single-owner box): it may not start a session that
# would outlive the run (goru review finding 5)
IN_RUN = RUN_OWNER_ONLY or bool(os.environ.get('FROSTLINE_RUN_ID'))
# lab 4 L4-0232 (team decision a): the solo (whole-box) session only on an explicit --solo
# lab 4 L4-0237 (#443 review P4): only a --solo that is this CLI's: before `--`, and for exec before its PROGRAM (a tool's own
# --solo argument was taken away and the member refused)
EXEC_VALUE_OPTS = {'--map', '--same-path', '--env', '--timeout', '--cwd', '--report', '--diag', '--umask'}


def _take_solo(argv):
    cmd, i = None, 1
    while i < len(argv):
        x = argv[i]
        if x == '--':
            return False
        if x == '--solo':
            del argv[i]
            return True
        if cmd is None:
            if not x.startswith('-'):
                cmd = x
        elif cmd == 'exec':
            if x in EXEC_VALUE_OPTS or (x == '--up' and i + 1 < len(argv) and not argv[i + 1].startswith('-')):
                i += 1   # its value
            elif not x.startswith('-'):
                return False   # PROGRAM: everything after it is the tool's
        i += 1
    return False


SOLO = _take_solo(sys.argv)
# lab 4 L4-0224: several people on one box (frostline_users.py). The caller is the account sudo names; in multi-user mode a
# caller's commands default to their own device instead of the solo session. Only the top-level CLI decides: its children
# (the supervisor, background jobs, add's warm-up) inherit GATE_ENV and keep the device they are given, as before.
import frostline_users as USERS   # noqa: E402
DEVICE_RE = USERS.DEVICE_RE
CALLER = USERS.caller()
MULTI = CALLER is not None and USERS.multi_user()
GATED = USERS.GATE_ENV in os.environ
_DEV_GIVEN = bool(_DEV_ARG)   # r13: a device the caller (or the client, for its agent session) named, not the account's default one
READ_GATE = False
READ_SOURCES = {}
if MULTI and not GATED and not _DEV_ARG and not SOLO and not any(x in ('setup', 'update') for x in sys.argv[1:2]):
    _DEV_ARG = USERS.default_device(CALLER)
os.environ[USERS.GATE_ENV] = CALLER or '-'
if _DEV_ARG:
    os.environ['FROSTLINE_DEVICE'] = _DEV_ARG   # children (supervisor, run.sh, the MCP's CLI calls) inherit it
    if _DEV_ARG != 'auto':
        set_device(_DEV_ARG)
import frostline_devices as DEV   # noqa: E402  (device-sizes step 1: profiles and per-run screen size)
SCREEN_W, SCREEN_H = 402, 874
ROW = SCREEN_W * 4
FB_BYTES = ROW * SCREEN_H
STATUS_ROWS = 100           # rows 0..99: status bar (clock) and top inset, excluded from "content unchanged" comparisons
PLAN_MAGIC = 0x4652504c
STEP_DOWN, STEP_MOVE, STEP_UP, STEP_SLEEP, STEP_KEY_DOWN, STEP_KEY_UP = 1, 2, 3, 4, 5, 6
STEP_TOUCH_FRAME, STEP_FINGER = 7, 8   # lab 2 glass phase N (P119): multi-finger frames (iohid_touch_injector.m)
STEP_DEVICE_ORIENTATION = 9   # lab 2 C170: the device's orientation (the plan's only step)
STEP_APPEARANCE = 10   # lab 2 t134: the device's appearance, 1 light / 2 dark (the plan's only step)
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
# lab 4 L4-0155: game and navigation keys for `frostline key` (HID keyboard page 0x07). Arrows, the modifiers, the editing
# block and F1-F12, plus every letter and digit by name (WASD games). `type` still uses USAGES/HID_EXTRA for text.
KEYS.update({'esc': 41, 'delete': 42, 'right': 79, 'left': 80, 'down': 81, 'up': 82,
             'home': 74, 'pageup': 75, 'forwarddelete': 76, 'end': 77, 'pagedown': 78, 'capslock': 57,
             'ctrl': 224, 'control': 224, 'shift': 225, 'alt': 226, 'option': 226, 'cmd': 227, 'command': 227,
             'rctrl': 228, 'rshift': 229, 'ralt': 230, 'roption': 230, 'rcmd': 231})
KEYS.update({'f%d' % i: 57 + i for i in range(1, 13)})
KEYS.update({c: u for c, u in USAGES.items() if c.isalnum()})
KEY_ALIASES = {'arrowleft': 'left', 'arrowright': 'right', 'arrowup': 'up', 'arrowdown': 'down', 'leftarrow': 'left',
               'rightarrow': 'right', 'uparrow': 'up', 'downarrow': 'down', 'spacebar': 'space', 'meta': 'cmd',
               'super': 'cmd', 'lctrl': 'ctrl', 'lshift': 'shift', 'lalt': 'alt', 'lcmd': 'cmd', 'ret': 'return'}
EXIT = {'ok': 0, 'error': 1, 'session': 3, 'device-failed': 20, 'tool-failed': 21, 'internal': 22, 'usage': 2, 'no-session': 3, 'busy': 4, 'full': 4, 'timeout': 5, 'gone': 6, 'not-found': 7,
        'launch-failed': 8, 'disk': 9, 'verify': 10, 'flow-failed': 11, 'unsupported': 12, 'ambiguous': 13, 'selection-changed': 13, 'audit': 14,
        'metal-mismatch': 1, 'not-navigated': 15,   # lab 4 t95: back changed the screen but did not navigate
        'expectation': 16,   # lab 5 r5: a step's expected result did not happen (frostline expect, --expect-*); canon4.37.5: 16, 15 is not-navigated
        'still': 17,   # lab 5 r6: a recording in which the screen never changed (canon4.37.5: 15 not-navigated, 16 expectation)
        'no-effect': 18,   # lab 5 r6: --strict on an input verb whose action changed nothing (16 expectation, 17 still recording)
        'human-has-control': 19,
        'dev-partial': 23,   # r25 T5: frostline dev ran some stages and one failed (its answer names it: stopped_at, stage_exit)
        'stage': 125,   # r25 T8: the client could not stage an input as you (a path that is not there is `usage`, a second staged call `busy`)
        'permission': 2}   # lab 4 L4-0189: an output path the CLI may not write (a usage problem: pick another path)
T_START = time.time()
# direction rule 8: THIS process writes the journal line of its own call (unless an MCP server or an outer CLI already counts it); the CLI children it starts
# (flow, test, up spawning frostline) are told so, and write none: one line per call the caller made
JOURNAL_MINE = bool(os.environ.get('FROSTLINE_JOURNAL')) and not os.environ.get('FROSTLINE_JOURNAL_VIA')
if JOURNAL_MINE:
    os.environ['FROSTLINE_JOURNAL_VIA'] = 'cli'
CALL = {'argv': sys.argv[1:]}
# devx DX-0004: TTY-aware output. JSON (the agent contract) when stdout is not a terminal or with --json; on a terminal
# the same objects are rendered as a few plain lines by frostline_human.py. --json/-v/-q are accepted anywhere.
import frostline_posture as POSTURE  # noqa: E402
import frostline_net_probe as NP  # noqa: E402
import frostline_open_url as URL  # noqa: E402
from frostline_report import js_http_endpoint, js_redact  # noqa: E402
import frostline_human as H   # noqa: E402
H.RECIPE_GATED = GATED
H.CALLER = CALLER if MULTI else None   # lab 4 L4-0224: resolve_app looks in the caller's apps, then the shared ones
import frostline_ui as U      # noqa: E402
import frostline_cliux as CU   # noqa: E402  (tooling lane, audit row 14: aliases, did-you-mean, --minutes, help --json)
import frostline_guard as G   # noqa: E402  (tooling lane: stdin only for verbs that read it; --timeout on every verb)
import frostline_errors as ERR   # noqa: E402  (tooling lane, audit section 7: errors that say what to do next)
ARGV, GFLAGS = H.strip_global_flags(sys.argv[1:])
ARGV = CU.canonical(ARGV)   # `frostline list` = `frostline apps`, `ui` = `ui-tree`
HUMAN = not H.wants_json(GFLAGS['json'])
UIO = U.UI(json_out=not HUMAN, verbose=GFLAGS['verbose'], quiet=GFLAGS['quiet'])


class Fail(Exception):
    def __init__(self, kind, message, **extra):
        if kind in ('busy', 'full') and not extra.get('next'):
            extra['next'] = 'frostline devices'
        if kind == 'launch-failed' and not extra.get('reason'):
            extra['reason'] = message or 'supervisor ended before readiness'
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# lab 4 L4-0197 (ERGONOMICS-PROPOSAL #2): the next step for an error that does not name its own. Agents act on `next` without
# reading help; every kind a command can raise has one here (tests/test_motion.py checks the kinds raised in this file).
NEXT_BY_KIND = {
    'capture-start': 'frostline record --status DIR',
    'cleanup-failed': 'ask the administrator to check cleanup helper permissions and retry down',
    'no-session': 'frostline up NAME   (frostline apps lists the names; frostline status says what is running)',
    'busy': 'frostline down   (or use another device: --device d2)',
    'expectation': 'open the screenshot named in this error; the step before it did not do what the drive assumed',
    'timeout': 'frostline screenshot, then frostline wait-for LABEL --timeout 20 (or wait-stable --timeout 20)',
    'not-navigated': 'frostline ui-tree --compact   (where you are), then tap the screen\'s own close/back control (tap-label NAME)',
    'not-found': 'frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10',
    'session-ended': 'frostline up NAME --minutes N   (a take records one session: start it with more --minutes; frostline status shows the time left)',
    'gone': 'frostline doctor --last   (why the app exited), then frostline up NAME',
    'bundle-failed': 'frostline logs   (what Metro answered), fix it, then frostline relaunch   (same device, no new boot)',
    'metro-forward-missing': 'On your laptop: frostline forward PORT, then retry up. Use the same port as the Metro URL.',
    'usage': 'frostline %s --help',
    'error': 'frostline doctor --last',
    'permission': 'write under /tmp, e.g. frostline %s /tmp/out',
    'unsupported': 'frostline update   (a newer kit may have it)',
    'still': 'frostline record DIR --start-on-motion --background, then the action, then frostline record --stop DIR   '
             '(--min-frames 1 keeps a take of a still screen)',
    'no-effect': 'frostline screenshot and frostline ui-tree --compact   (is the target there and uncovered?), then the action again',
    'occluded': 'frostline key return (dismiss the keyboard), or --allow-occluded',
    'mismatch': 'frostline ui-tree --compact   (check what the field holds), then type again',
    'not-drawn': 'frostline screenshot   (is it on screen?), or tap --text LABEL (OCR)',
    'launch-failed': 'frostline doctor --last',
    'verify': 'frostline doctor',
    'flow-failed': 'frostline screenshot and frostline ui-tree --compact at the failing step',
    'disk': 'free disk space (frostline doctor lists what Frostline keeps), then retry',
    'ambiguous': 'add --index N or a longer label', 'selection-changed': 'read the current tree and retry',
    'ownership': 'record into a new output directory (the existing take is kept as it is)',
    'publication': 'keep the recording named in the message and ask the administrator to check the outputs directory',
    'session': 'frostline status   (the session changed), then start the recording again',
    'device-failed': 'frostline status   (is the app still up?), then repeat; frostline doctor --last if it repeats',
    'tool-failed': 'frostline doctor --host   (a host tool failed or is missing)',
    'internal': 'frostline report --out /tmp   (a bundle to attach)',
    'stale-ref': 'frostline look --only buttons   (or use the fresh @eN~sG refs returned in rows)',
}


def default_next(kind, cmd):
    if kind == 'full':
        return 'frostline devices'
    n = ('frostline down; frostline up APP   (restart with the Metal renderer)' if kind == 'metal-mismatch' else NEXT_BY_KIND.get(kind))
    return n % (cmd or 'CMD') if n and '%s' in n else n


# ------------------------------------------------------------------------------------------------ output / session

def session_time_scale(s=None):
    """lab 3 v61 L3-0331: the live session's device time scale N (frostline up --time-scale N; 1 = real time)."""
    try:
        s = s if s is not None else json.loads(SESSION.read_text())
        n = int((s.get('time_scale') or {}).get('n') or 1)
        return n if n > 1 and s.get('state') not in ('ended', 'failed') else 1
    except (OSError, ValueError, TypeError, AttributeError):
        return 1


# ------------------------------------------------------------------------------------------------ time units (lab 5 r5)
# Every duration and timeout an agent gives to a live device is APP time: what the app's own clock measures. On a device
# started with --time-scale N that lasts N times longer on the host (MEASURED on a lab box, 4.37.2, N=8: swipe 1000 ms = 8.1 s
# wall, wait-for --timeout 2 = 16.6 s). A value may say so: "app:4s" (the default, same as "4s") or "wall:64s" (host time,
# divided by N). Limits are checked in app time and the message gives both. Every duration a command resolved is echoed in
# its result as time.durations.NAME = {app_ms, wall_ms, given} with time.scale and time.base, so nobody converts by hand.
# Launch-type timeouts (up, restart-app, relaunch, down, prewarm, snapshot) stay host seconds and say so in their help.
DUR_RE = CU.DUR_RE
DUR_ECHO = {}
dur_syntax = CU.dur_syntax


def dur_ms(v):
    return dur_syntax(v, int)


def parse_dur(v, what='duration', unit='ms'):
    """'800', '800ms', '1.5s', 'app:4s', 'wall:64s' -> (milliseconds, 'app' | 'wall'); a bare number is in UNIT (ms or s)"""
    m = DUR_RE.fullmatch(str(v))
    if not m:
        raise Fail('usage', '%s %r: use a number of %s, 800ms, 1.5s, app:4s or wall:64s' % (what, v, 'ms' if unit == 'ms' else 'seconds'),
                   next='frostline help time   (durations are app time; wall: gives host time)')
    k = {'ms': 1.0, 's': 1000.0}[m.group(3) or unit]
    return float(m.group(2)) * k, m.group(1) or 'app'


def _dur_text(ms):
    return ('%g ms' % round(ms, 3)) if ms < 1000 else ('%g s' % round(ms / 1000.0, 3))


def dur(v, what, unit='ms', lo=None, hi=None, n=None):
    """the duration V in app time, as a number of UNIT ('ms' or 's'). LO and HI (in UNIT) limit the app-time value."""
    ms, base = parse_dur(v, what, unit)
    n = session_time_scale() if n is None else max(1, int(n))
    app = ms / n if base == 'wall' else ms
    k = 1.0 if unit == 'ms' else 1000.0
    if (lo is not None and app < lo * k - 1e-9) or (hi is not None and app > hi * k + 1e-9):
        both = ('%s of app time' % _dur_text(app)) if n == 1 else (
            '%s of app time = %s on the host at time scale %d' % (_dur_text(app), _dur_text(app * n), n))
        raise Fail('usage', '%s must be %s..%s of app time; %r is %s' % (
            what, _dur_text((lo or 0) * k), _dur_text(hi * k) if hi is not None else 'any', v, both),
            limit_app_ms=[None if lo is None else lo * k, None if hi is None else hi * k], app_ms=round(app, 3),
            wall_ms=round(app * n, 3), time_scale=n,
            next='frostline help time   (durations are app time; wall:64s gives host time)')
    DUR_ECHO[what.lstrip('-').replace(' ', '_').replace('-', '_')] = {'app_ms': round(app, 3), 'wall_ms': round(app * n, 3), 'given': str(v)}
    return app / k


TIME_HELP = """
frostline help time: durations on a --time-scale device

  Every duration and timeout you give to a running device is APP time: the time the app's own clock measures.
  On a device started with `frostline up APP --time-scale N` the app's clock runs at 1/N, so the same duration
  lasts N times longer on the host. You never convert by hand.

    frostline swipe 200 600 200 300 4s          4 s for the app (64 s on the host at --time-scale 16)
    frostline swipe 200 600 200 300 wall:64s    the same swipe, given in host time
    frostline wait-for "Done" --timeout 10      10 app seconds
    frostline record /tmp/take --seconds 5      5 app seconds of frames

  Spellings: 800 (the argument's own unit: ms for gestures, seconds for timeouts), 800ms, 1.5s, app:4s, wall:64s.
  Limits (a swipe is 16 ms to 60 s) are checked in app time; the error gives the value in app and host time.
  Every result carries time: {base: "app", scale: N, durations: {NAME: {app_ms, wall_ms, given}}}, and ms / app_ms
  for how long the command itself took.

  App time: tap, double-tap, swipe, pinch, hold, key --hold, multitouch, wait-for, wait-stable, wait-home, find --wait,
  tap-label --wait, tap --text --wait, rotate --wait, record --seconds, and every wait and timeout inside a flow.
  Host time (the device is not running yet, or is being restarted): up --timeout, restart-app, relaunch, down, prewarm,
  snapshot.
"""

def direct_timer_reads(app_dir):
    """lab 3 v61 L3-0331: arm64 `mrs Xt, CNT[VP]CT[SS]_EL0` instructions in an app bundle's own code (__TEXT,__text of every
    thin or fat Mach-O). They read the hardware counter directly, so they do not follow --time-scale. {relative path: count}."""
    import struct
    ops, out = (0xD53BE040, 0xD53BE020, 0xD53BE0C0, 0xD53BE0A0), {}
    def texts(d, base=0):
        if struct.unpack_from('<I', d, base)[0] == 0xfeedfacf:
            off = base + 32
            for _ in range(struct.unpack_from('<I', d, base + 16)[0]):
                cmd, size = struct.unpack_from('<II', d, off)
                if cmd == 0x19:
                    for i in range(struct.unpack_from('<I', d, off + 64)[0]):
                        sct = off + 72 + i * 80
                        if d[sct:sct + 16].rstrip(b'\0') == b'__text' and d[sct + 16:sct + 32].rstrip(b'\0') == b'__TEXT':
                            size64, offset = struct.unpack_from('<QI', d, sct + 40)
                            yield base + offset, size64
                off += size
        elif struct.unpack_from('>I', d, base)[0] == 0xcafebabe:
            for i in range(struct.unpack_from('>I', d, 4)[0]):
                cpu, _, offset, _, _ = struct.unpack_from('>IIIII', d, 8 + i * 20)
                if cpu == 0x0100000c:
                    yield from texts(d, offset)
    for root, _, names in os.walk(app_dir):
        for n in names:
            p = os.path.join(root, n)
            try:
                if os.path.islink(p) or os.path.getsize(p) < 4096:
                    continue
                with open(p, 'rb') as f:
                    if f.read(4) not in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
                        continue
                d = open(p, 'rb').read()
                c = sum(1 for off, size in texts(d) for (w,) in struct.iter_unpack('<I', d[off:off + (size & ~3)]) if (w & 0xFFFFFFE0) in ops)
            except (OSError, struct.error):
                continue
            if c:
                out[os.path.relpath(p, app_dir)] = c
    return out


# lab 4 L4-0189 (dogfood 4.34 #10): the runner keeps each app run under STATE/demoapp-launch/r/ (an internal name the sealed
# runner, the derive guest roots and the gc timer all use, and lab records live there), so the directory itself stays. Users see
# STATE/launch/r/... instead: `launch` is a relative symlink to it, made on first use, and every path the CLI prints is rewritten
# to it. Both spellings resolve to the same files.
LAUNCH_INTERNAL, LAUNCH_PUBLIC = 'demoapp-launch', 'launch'


def launch_alias(root=None):
    """(internal prefix, public prefix) when STATE/launch is (or could be made) the alias of STATE/demoapp-launch, else None"""
    root = Path(root or R)
    real, pub = root / LAUNCH_INTERNAL, root / LAUNCH_PUBLIC
    try:
        if not real.is_dir():
            return None
        if not os.path.lexists(pub):
            tmp = root / ('.%s.%d' % (LAUNCH_PUBLIC, os.getpid()))
            os.symlink(LAUNCH_INTERNAL, tmp)
            os.replace(tmp, pub)
        if pub.is_symlink() and os.readlink(pub) == LAUNCH_INTERNAL:
            return str(real), str(pub)
    except OSError:
        pass
    return None


def public_paths(obj, alias):
    """OBJ with every STATE/demoapp-launch path spelled STATE/launch (strings in dicts/lists/tuples, recursively)"""
    if not alias:
        return obj
    src, dst = alias

    def fix(v):
        if isinstance(v, str):
            return dst if v == src else (v.replace(src + '/', dst + '/') if src + '/' in v else v)
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return type(v)(fix(x) for x in v)
        return v
    return fix(obj)


def emit(obj, stream=None):
    import frostline_errors as _GATE
    obj = _GATE.check_result(obj)   # rule 2: one gate for every error result (a class on the list, a message that says something)
    if OUTS is not None and OUTS.map:   # lab 4 L4-0233: the member sees the paths they named, not the service user's scratch
        recovery = obj.get('recovery', []) + getattr(OUTS, 'recovery', [])
        recovery_message = any(r['path'] in obj.get('message', '') for r in recovery)
        obj = json.loads(OUTS.public(json.dumps({k: v for k, v in obj.items() if k != 'recovery'})))
        if recovery:
            obj['recovery'] = recovery
            if obj.get('error') == 'publication' or recovery_message:
                obj['message'] = 'output publication failed; inspect recovery locations'
    recovery = obj.pop('recovery', None)
    obj = public_paths(obj, launch_alias())
    if recovery is not None:
        obj['recovery'] = recovery
    obj.setdefault('ms', round((time.time() - T_START) * 1000, 1))
    n = session_time_scale()   # lab 3 v61 L3-0331: wall time, and the device (app) time it was
    if n > 1 and isinstance(obj.get('ms'), (int, float)):
        obj.setdefault('app_ms', round(obj['ms'] / n, 1))
        obj.setdefault('time_scale', n)
    if DUR_ECHO and isinstance(obj, dict):   # lab 5 r5: every duration this command was given, in app and host time
        obj.setdefault('time', {'base': 'app', 'scale': n, 'durations': dict(DUR_ECHO)})
    transcript(obj)
    if JOURNAL_MINE:   # direction rule 8 (the MCP server writes its own lines)
        try:
            import frostline_errors as ERR
            took = (time.time() - T_START) * 1000.0
            ERR.journal_write(ERR.journal_entry((CALL['argv'] or [''])[0], 'cli', time.monotonic() - took / 1000.0, T_START, took, obj,
                                                result_bytes=len(json.dumps(obj, ensure_ascii=False).encode()), device=DEVICE))
        except Exception:   # noqa: BLE001 - a journal never fails a call
            pass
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
                # tap-label and OCR report raw display points. Record the orientation when the CLI wrote them.
                orientation = scene_orientation(s) if s.get('frames') and obj.get('cmd') in ('tap', 'tap-label', 'double-tap') else None
                argv = CALL['argv']
                result = {k: v for k, v in obj.items() if k != '_surprise'} if '_surprise' in obj else obj
                if obj.get('cmd') == 'open-url':
                    argv = ['open-url']
                    if isinstance(obj.get('frame'), dict):
                        result = dict(result, frame={k: v for k, v in obj['frame'].items() if k != 'png_b64'})
                entry = {'t': round(T_START, 3), 'argv': argv, 'result': result}
                if orientation and orientation != 1:
                    entry['orientation'] = orientation
                f.write(json.dumps(entry,
                                   ensure_ascii=False, separators=(',', ':')) + '\n')
    except (OSError, ValueError, KeyError):
        pass


def read_session():
    try:
        s = json.loads(SESSION.read_text())
        # L4-0160: a reboot must not make a saved session reserve a live slot.
        boot = _boot_id()
        rebooted = bool(s.get('boot_id') and boot and s['boot_id'] != boot)
        stale = s.get('supervisor_pid') and not supervisor_alive(s)
        abandoned = not s.get('supervisor_pid') and time.time() - s.get('t_up', 0) >= 600
        if s.get('state') not in ('ended', 'failed') and (rebooted or stale or abandoned):
            s = dict(s, previous_state=s.get('state'), state='failed',
                     orphaned=True, why='previous boot' if rebooted else 'supervisor exited before cleanup')
        return s
    except (OSError, ValueError):
        return None


def _boot_id(_cache={}):
    if 'v' in _cache:
        return _cache['v']
    try:
        _cache['v'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return _cache['v']
    except OSError:
        return None


def _mirror_session(s):
    """tooling lane (audit row 1): the session record also stays in its run (RUN/session.json), so `frostline run show NAME`
    answers after the next `up` replaced the single session file. Advisory."""
    try:
        import frostline_runs
        frostline_runs.mirror_session(s)
        if s.get('state') in ('ended', 'failed') and DEVICE != BG_DEVICE:
            frostline_runs.remember_viewer_end(s, STATE, USERS.read_owner(STATE) if DEVICE else None)
    except Exception:   # noqa: BLE001 - advisory
        pass


def _write_session(s):
    s.setdefault('boot_id', _boot_id())
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = SESSION.with_suffix('.tmp.%d' % os.getpid())
    tmp.write_text(json.dumps(s, indent=1) + '\n')
    os.rename(tmp, SESSION)
    _mirror_session(s)


def write_session(s, fields=None, expect=None):
    """Publish a new record, or merge only the caller's explicitly owned fields. EXPECT (lab 3 v196, lifecycle N2): {field:
    value} the stored record must still hold under the session lock, else nothing is written; returns whether it wrote."""
    STATE.mkdir(parents=True, exist_ok=True)
    with session_lock(SESSION):
        if fields is not None:
            try:
                cur = json.loads(SESSION.read_text())
            except (OSError, ValueError):
                return False
            if cur.get('id') != s.get('id') or any(cur.get(k) != v for k, v in (expect or {}).items()):
                return False
            cur.update({k: s[k] for k in fields if k in s and (k != 'stop_by' or cur.get(k) is None)})
        else:
            cur = dict(s)
        cur.setdefault('boot_id', _boot_id())
        tmp = SESSION.with_suffix('.tmp.%d' % os.getpid())
        tmp.write_text(json.dumps(cur, indent=1) + '\n')
        os.rename(tmp, SESSION)
        try:   # tooling lane (audit row 1): the record also stays in its run (inline: test_session_merge runs this function alone)
            import frostline_runs
            frostline_runs.mirror_session(cur)
            if cur.get('state') in ('ended', 'failed') and DEVICE != BG_DEVICE:
                frostline_runs.remember_viewer_end(cur, STATE, USERS.read_owner(STATE) if DEVICE else None)
        except Exception:   # noqa: BLE001 - advisory
            pass
    return True


def pid_argv(pid):
    try:
        with open('/proc/%d/cmdline' % pid, 'rb') as f:
            return f.read().split(b'\0')[:-1]
    except (OSError, TypeError):
        return None


# lab 4 L4-0250 (build stream, sealed 4.34, 1 in 3,541 ups): `up --clear-state --dev` returned launch-failed with no reason
# and boot null in 120 ms while its supervisor lived on and ran the launch (wrapper-exit=0). The first poll after the
# supervisor started did not see the supervise command line in /proc/<pid>/cmdline and read_session() called the session
# orphaned. For a supervisor started less than SUPERVISOR_GRACE_S ago, a live (not zombie) process at that pid counts as
# alive; the command-line rule applies from then on (it still guards against pid reuse for every older session).
SUPERVISOR_GRACE_S = 3.0


def _pid_running(pid):
    """True when /proc/<pid> exists and is not a zombie (a finished supervisor waiting to be reaped is not alive)"""
    try:
        with open('/proc/%d/stat' % pid, 'rb') as f:
            stat = f.read()
    except (OSError, TypeError):
        return False
    return stat[stat.rfind(b')') + 2:][:1] not in (b'Z', b'X', b'')


def supervisor_alive(s):
    if s.get('boot_id') and _boot_id() and s['boot_id'] != _boot_id():
        return False
    a = pid_argv(s.get('supervisor_pid'))
    if bool(a) and any(x.endswith(b'frostline.py') for x in a) and b'_supervise' in a and s['id'].encode() in a:
        return True
    t = s.get('supervisor_t')   # L4-0250: the grace window for a supervisor that was just started
    return bool(isinstance(t, (int, float)) and 0 <= time.time() - t < SUPERVISOR_GRACE_S and _pid_running(s.get('supervisor_pid')))


def read_session_raw():
    """L4-0250: the session file as written, without read_session()'s orphan rewrite (for writers that merge into it)"""
    try:
        return json.loads(SESSION.read_text())
    except (OSError, ValueError):
        return None


def require_read(session, device=None):
    device = device if device is not None else (session or {}).get('device', DEVICE)
    if denied := USERS.code_read_denial(AGENT_ROOT, device, session, DEVICE, RUN_OWNER_ONLY):
        raise Fail('permission', denied)
    if USERS.multi_user():
        READ_SOURCES[(device, (session or {}).get('id'), (session or {}).get('run'))] = session
    return session


def check_read_sources():
    for (device, _, _), session in READ_SOURCES.items():
        if denied := USERS.code_read_denial(AGENT_ROOT, device, session, DEVICE, RUN_OWNER_ONLY):
            raise Fail('permission', denied)


def visible_session():
    s = read_session()
    return None if USERS.read_denial(AGENT_ROOT, DEVICE, s) else s


def live_session(need_ready=True):
    s = read_session()
    if READ_GATE:
        require_read(s, DEVICE)
    if not s or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        msg, extra = ERR.no_session(s, bool(s) and supervisor_alive(s), DEVICE, CU.session_limit(CANON))   # tooling lane: why, and the up line
        extra.setdefault('state', None)
        raise Fail('no-session', msg, **extra)
    if need_ready and s.get('state') != 'ready':
        raise Fail('no-session', 'session is %s, not ready' % s.get('state'), state=s.get('state'))
    return s


def app_pid(s):
    try:
        pid = int((Path(s['frames']) / 'client-pid.txt').read_text().strip())
        import frostline_runs as FRU
        return pid if os.path.exists('/proc/%d' % pid) and FRU.below_session(s, pid) else None   # lab 3 v163: a device-written receipt
    except (OSError, ValueError, KeyError):
        return None


def app_exit_scrubber(s):
    def scrub(raw):
        import frostline_report as FR
        secrets = FR.gather_secrets(CFG, s.get('run'))
        return FR.scrub_bytes(raw, secrets, redact_ip_email=False)

    return scrub


def _raise_if_app_exited(s):
    import frostline_runs as FRU
    gone = FRU.app_gone(s, scrub=app_exit_scrubber(s))
    if gone:
        raise Fail('gone', gone['what'], **{k: v for k, v in gone.items() if k != 'what'})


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
    def __init__(self, path, deadline=None, cancelled=None):
        """deadline (a time.monotonic() instant) and cancelled() bound the wait: the device control socket's calls share one
        deadline for every lock they take, and a busy or abandoned lock is a typed refusal before anything was sent"""
        self.path = path
        self.deadline = deadline
        self.cancelled = cancelled

    def __enter__(self):
        STATE.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        if self.deadline is None:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
            return self
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= self.deadline or (self.cancelled and self.cancelled()):
                    os.close(self.fd)
                    raise Fail('busy', 'the device input is busy; nothing was sent') from None
                time.sleep(0.005)

    def __exit__(self, *a):
        os.close(self.fd)


# ------------------------------------------------------------------------------------------------ frames

def _devices_dir():
    d = CANON / 'devices'
    return d if d.is_dir() else DEV.devices_dir()


def screen_size(s=None, raw=None):
    """device-sizes step 1: (w, h) in display points from result.json, display.present, session device_type/variant,
    or the raw RGBA length; falls back to (SCREEN_W, SCREEN_H) = (402, 874) for older runs."""
    return DEV.screen_size(s, raw=raw, devices=_devices_dir(), default=(SCREEN_W, SCREEN_H))


def session_device_type(s=None):
    """device-sizes step 1: compact device_type dict {id, name, points, scale, profile_sha256} for status/up/devices."""
    info = DEV.read_run_device(s, devices=_devices_dir(), default=(SCREEN_W, SCREEN_H))
    return {k: info[k] for k in ('id', 'name', 'points', 'scale', 'profile_sha256')}


def frame_bytes(s):
    w, h = screen_size(s)
    fb = w * h * 4
    try:
        with open(frames(s) / 'display.rgba', 'rb') as f:
            raw = f.read(fb + 1)
        return raw if len(raw) == fb else None
    except (OSError, KeyError):
        return None


# lab 2 C119: interface orientation at the CLI's edge. A landscape-only app's scene is landscape (C90) and DisplayHost rotates it
# onto the portrait display (display.rgba stays portrait WxH; DisplayHost writes the scene's current orientation to
# FRAMES/scene-orientation: 1 Portrait, 2 PortraitUpsideDown, 3 LandscapeRight, 4 LandscapeLeft, as UIInterfaceOrientation). A Mac
# simulator shows such an app in landscape (wave 6 G1 Glide, SuperTuxKart: 2622x1206 shots), so what a caller sees and sends is in
# interface orientation: screenshots are upright, ui-tree/find frames and centres are interface points, and tap/swipe/pinch/
# multitouch coordinates are interface points, mapped here onto the display the injector takes. Internals (tap-label, OCR, ink)
# keep display points. Orientation 1 (every portrait app) is the identity. FROSTLINE_INTERFACE_COORDS=0 = display points, as before.
def scene_orientation(s):
    if os.environ.get('FROSTLINE_INTERFACE_COORDS', '1') == '0':
        return 1
    try:
        v = int((frames(s) / 'scene-orientation').read_text().split()[0])
    except (OSError, KeyError, ValueError, IndexError):
        return 1
    return v if v in (1, 2, 3, 4) else 1


def interface_size(o, size=None):
    sw, sh = size or (SCREEN_W, SCREEN_H)
    return (sh, sw) if o in (3, 4) else (sw, sh)


def to_display(o, x, y, size=None):
    """an interface point onto the portrait display (the compositor turns LandscapeRight's top to the display's right edge)"""
    sw, sh = size or (SCREEN_W, SCREEN_H)
    if o == 3:
        return sw - y, x
    if o == 4:
        return y, sh - x
    if o == 2:
        return sw - x, sh - y
    return x, y


def to_interface(o, x, y, size=None):
    sw, sh = size or (SCREEN_W, SCREEN_H)
    if o == 3:
        return y, sw - x
    if o == 4:
        return sh - y, x
    if o == 2:
        return sw - x, sh - y
    return x, y


def rect_to_interface(o, f, size=None):
    if o == 1 or not f or len(f) < 4:
        return f
    sw, sh = size or (SCREEN_W, SCREEN_H)
    x, y, w, h = f[:4]
    if o == 3:
        return [y, sw - x - w, h, w]
    if o == 4:
        return [sh - y - h, x, h, w]
    return [sw - x - w, sh - y - h, w, h]


def nodes_to_interface(o, nodes, size=None):
    if o == 1:
        return nodes
    out = []
    for n in nodes:
        n = dict(n)
        if n.get('f'):
            n['f'] = rect_to_interface(o, list(n['f']), size=size)
        if n.get('c'):
            n['c'] = list(to_interface(o, *n['c'][:2], size=size))
        out.append(n)
    return out


def interface_frame(raw, o, size=None):
    """(bytes, width, height) upright for orientation o"""
    sw, sh = size or screen_size(raw=raw)
    return rotate_upright(raw, sw, sh, o)


def content_sha(raw, w=None):
    if not raw:
        return None
    sw = w or screen_size(raw=raw)[0]
    return hashlib.sha256(raw[STATUS_ROWS * sw * 4:]).hexdigest()

_FIXTURES = {}


def fixture(s=None):
    """canon4.11 H13: the session's app fixture from the lab harness (the lab harness's app fixture for the lab's React Native
    product session), or None for a generic app and in installed mode. App-specific logic lives only there."""
    s = s if s is not None else (read_session() or {})
    key = bool(s.get('app'))
    if key not in _FIXTURES:
        _FIXTURES[key] = FC.fixture(CFG, s)
    return _FIXTURES[key]


def tabbar(raw, s=None):
    f = fixture(s)
    sw = screen_size(s, raw=raw)[0]
    return bool(f) and f.tabbar(raw, sw * 4)


def known_frame(full, s=None):
    f = fixture(s)
    return bool(f) and full in f.KNOWN


def app_executable(s):
    f = fixture(s)
    return (s.get('app') or {}).get('executable') or (f.EXECUTABLE if f else None)


def png_bytes(raw, level=1, w=None, h=None):
    from frostline_record import png
    if w is None or h is None:
        iw, ih = screen_size(raw=raw)
        w = iw if w is None else w
        h = ih if h is None else h
    return png(raw, w, h, level)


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
            sw = screen_size(s, raw=raw)[0]
            cur = content_sha(raw, w=sw)
            full = hashlib.sha256(raw).hexdigest()
            body = raw[STATUS_ROWS * sw * 4:]
            steady = cur == last or (share > 0 and anchor is not None and small_change(anchor, body, int(len(body) // 4 * share), w=sw))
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


def ready_frame_wait(s):
    """Wait for a pixel change, with the original one-second readiness budget."""
    # DisplayHost timestamps the end of a render and its framebuffer copy.
    # A render spanning the marker may still contain the scene from before the app's ready commit.
    raw = frame_bytes(s)
    width = screen_size(s, raw=raw)[0] if raw else SCREEN_W
    start = content_sha(raw, w=width)
    for _ in range(50):
        time.sleep(0.02)
        raw = frame_bytes(s)
        if content_sha(raw, w=screen_size(s, raw=raw)[0] if raw else width) != start:
            return 'changed'
    return 'timeout'


def home_tree(s, timeout=3.0):
    """home with data, from the observer tree: the app fixture's criterion (the lab's React Native app: its harness's home_ready)."""
    f = fixture(s)
    if not f:
        return False
    try:
        # lab 4 L4-0130: noax = a views-only read; the readiness poll must not switch the lazy AX runtime on during the launch
        nodes = name_tabs(text_cmd(s, 'tree', 'noax', timeout=timeout).get('nodes', []), s)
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
    (a relaunch starts at the current end). No marker within `grace` s: frame-stable fallback, with the reason recorded.
    canon4.21 (goal 2, settle): an app that is drawn but never reports ui-ready (MEASURED canon4.20 VMs: iSH 3 of 8 `up`s,
    milestones up to main-runloop at 8.2 s, then 120 s; lab route: Kickstarter's onboarding, up 80-98 s with first UI at 10-15 s)
    no longer waits out the grace. A native app (no React Native: no embedded JS bundle, no Metro, no rn-detected milestone) is
    ready once `early` s have passed since its first UI without ui-ready and its frame has been quiet (L4-0095's small change)
    for `quiet` s (ready_by "settled"), and at `cap` s whatever the frame does ("settle-cap"). React Native apps keep `grace`:
    their JS mounts long after the native tree (the observer's own rn timeout is 45 s). FROSTLINE_READY_EARLY_S /
    FROSTLINE_READY_QUIET_S / FROSTLINE_READY_CAP_S (0 = off: the canon4.20 behaviour).
    lab 5 r9: an app that asks for a permission while it launches gets a system alert before it has ever been active, and
    since 4.37.5 the alert deactivates its scene as on a device, so ui-ready (which needs an active app) cannot come until
    someone answers the alert. `up` then waited out EARLY_S (MEASURED on a lab box, NetNewsWire: 10.4 s on 4.37.4, 18.8 s on
    4.37.5, ready_by settled). The alert on screen IS the app's first state: ready ALERT_S after the alert was shown, once
    there is a first UI (ready_by "system-alert", the title in ready_reason). FROSTLINE_READY_ALERT_S=0: off."""
    try:   # lab 3 v166: a caller's value now crosses sudo; one that is not a number keeps the default
        ALERT_S = float(os.environ.get('FROSTLINE_READY_ALERT_S', '0.5'))
    except ValueError:
        ALERT_S = 0.5
    EARLY_S = float(os.environ.get('FROSTLINE_READY_EARLY_S', '10'))
    QUIET_S = float(os.environ.get('FROSTLINE_READY_QUIET_S', '2'))
    CAP_S = float(os.environ.get('FROSTLINE_READY_CAP_S', '25'))
    # canon4.23 (first app <= 15 s): while poll() only reads new stderr lines for the ui-ready marker (before the settle and
    # grace phases sample frames), the supervisor polls every POLL_FAST_S instead of 0.25 s, and the next presented frame
    # after the marker is looked for every 20 ms (still at most 1 s). The criterion is unchanged: the app's own ui-ready, then
    # the next frame; the settle/settle-cap/frame-stable phases keep their 0.25 s sampling (frame-stable counts 3 samples).
    # MEASURED c422 r1b VMs: ui-ready -> `up` returned 0.63-0.87 s on the first app. FROSTLINE_READY_POLL_FAST_S=0.25: as before.
    POLL_FAST_S = float(os.environ.get('FROSTLINE_READY_POLL_FAST_S', '0.05'))

    def __init__(self, s, grace=60.0, from_end=False, settle=True):
        self.s, self.grace, self.t0 = s, grace, time.time()
        app = s.get('app') or {}
        # canon4.21: React Native known from the bundle up front; the rn-detected milestone also flips it (below)
        self.rn = bool(app.get('embedded_js_bundle') or app.get('metro') or s.get('metro'))
        self.settle = settle and self.EARLY_S > 0 and grace > 0
        self.path, self.offset, self.from_end = None, 0, from_end
        self.marker = self.detail = None
        self.pixel = self.tree = None   # HomeWatch interface: pixel = frame-stable time, tree = ui-ready time
        self.sha, self.by, self.reason = None, None, None
        self.last, self.same = None, 0
        self.anchor = None   # lab 4 L4-0095: body of the streak's first frame
        self.first_ui = None   # canon4.11 (lab 4 L4-0043): first nonblank frame with a scene context
        self.alert = None   # lab 5 r9: (time, title) of a system alert shown before the app reported ui-ready
        self.frame_wait = None   # flow-speed r1: how the marker's frame was met (ready_frame_wait)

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

    def poll_first(self):
        """lab 4 L4-0140 (relaunch --until first-ui): only the first-UI check (poll() can spend up to 1 s on ui-ready's next frame)"""
        if self.first_ui is None:
            now, raw = time.time(), frame_bytes(self.s)
            sw = screen_size(self.s, raw=raw)[0] if raw else SCREEN_W
            body = raw[STATUS_ROWS * sw * 4:] if raw else b''
            if body and body != body[:4] * (len(body) // 4) and context_id(frames(self.s)) is not None:
                self.first_ui = now
        return self.first_ui

    def poll(self):
        now = time.time()
        if self.tree is None and self._find():
            data, self.offset = _milestone_lines(self.path, self.offset)
            if not self.rn and b'frostline-milestone name=rn-detected' in data:
                self.rn = True
            if self.alert is None and self.ALERT_S > 0:
                al = re.search(rb'frostline-system-alert show [^\n]*?title="([^"\n]*)"', data)
                if al:
                    self.alert = (now, al.group(1).decode(errors='replace')[:120])
            m = re.search(rb'frostline-milestone name=ui-ready ([^\n]*)', data)
            if m:
                self.marker, self.detail = now, m.group(1).decode(errors='replace')[:300]
                self.frame_wait = ready_frame_wait(self.s)
                raw = frame_bytes(self.s)
                self.tree, self.sha, self.by = time.time(), hashlib.sha256(raw).hexdigest() if raw else None, 'ui-ready'
        early = self.settle and not self.rn and self.tree is None and self.pixel is None and now - self.t0 > min(self.EARLY_S, self.grace)
        raw = frame_bytes(self.s) if (self.first_ui is None or early or (self.tree is None and now - self.t0 > self.grace)) else None
        sw = screen_size(self.s, raw=raw)[0] if raw else SCREEN_W
        body = raw[STATUS_ROWS * sw * 4:] if raw else b''
        content = bool(body) and body != body[:4] * (len(body) // 4) and context_id(frames(self.s)) is not None   # L4-0043
        if content and self.first_ui is None:
            self.first_ui = now
        if self.alert and self.tree is None and self.pixel is None and self.first_ui is not None and now - self.alert[0] >= self.ALERT_S:
            raw = raw or frame_bytes(self.s)
            self.pixel, self.sha, self.by = now, hashlib.sha256(raw).hexdigest() if raw else None, 'system-alert'
            self.reason = ('a system alert is on screen (%s): the app is inactive behind it until it is answered, so it '
                           'has not reported ui-ready. Answer it: frostline ui-tree --compact, then tap-label a button' % self.alert[1])
            return
        if self.tree is None and now - self.t0 > self.grace:
            if raw and content:
                cur = content_sha(raw, w=sw)
                # lab 4 L4-0095: a blinking caret or a spinner (L4-0094) is "unchanged" (<= HOME_STABLE_SHARE of the body vs the streak's first frame)
                if cur == self.last or (HOME_STABLE_SHARE > 0 and small_change(self.anchor, body, int(len(body) // 4 * HOME_STABLE_SHARE), w=sw)):
                    self.same += 1
                    if self.same >= 3 and self.pixel is None:
                        self.pixel, self.sha, self.by = now - 1.5, hashlib.sha256(raw).hexdigest(), 'frame-stable'
                        ms = boot_breakdown(self.s, None).get('milestones') or {}
                        self.reason = 'no ui-ready milestone within %.0f s (seen: %s)' % (self.grace, ', '.join(ms) or 'none')
                else:
                    self.same, self.last, self.anchor = 0, cur, body
        elif early and raw and content:   # canon4.21 goal 2: settled (quiet frame) or settle-cap, native apps only
            cur = content_sha(raw, w=sw)
            if cur == self.last or (HOME_STABLE_SHARE > 0 and small_change(self.anchor, body, int(len(body) // 4 * HOME_STABLE_SHARE), w=sw)):
                self.same += 1
            else:
                self.same, self.last, self.anchor, self.quiet_t0 = 0, cur, body, now
            quiet_for = now - (getattr(self, 'quiet_t0', None) or now)
            by = 'settled' if self.same and quiet_for >= self.QUIET_S else 'settle-cap' if self.CAP_S > 0 and now - self.t0 >= self.CAP_S else None
            if by:
                self.pixel, self.sha, self.by = now, hashlib.sha256(raw).hexdigest(), by
                ms = boot_breakdown(self.s, None).get('milestones') or {}
                self.reason = 'no ui-ready milestone %.1f s after first UI; %s (frame quiet %.1f s; seen: %s)' % (
                    now - self.t0, by, quiet_for, ', '.join(ms) or 'none')

    def ready(self):
        return self.tree or self.pixel

    def interval(self):
        """canon4.23: the supervisor's sleep between polls: POLL_FAST_S while only the marker is awaited, 0.25 s once the
        settle (native, after EARLY_S) or grace (frame-stable) phase samples frames"""
        window = min(self.EARLY_S, self.grace) if (self.settle and not self.rn) else self.grace
        if self.tree is None and self.pixel is None and time.time() - self.t0 < window:
            return max(0.01, min(self.POLL_FAST_S, 0.25))
        return 0.25


def small_change(a, b, limit, w=None):
    """lab 4 L4-0095: at most `limit` pixels differ between two equal-length framebuffer bodies (rows compared first, pixels
    only in differing rows; stops at limit + 1)"""
    if a is None or b is None or len(a) != len(b):
        return False
    if w is None:
        inferred = DEV.size_for_body_bytes(len(a), STATUS_ROWS, devices=_devices_dir())
        w = inferred[0] if inferred else SCREEN_W
    row = w * 4
    n = 0
    for y in range(0, len(a), row):
        ra, rb = a[y:y + row], b[y:y + row]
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
                cur = content_sha(raw, w=screen_size(self.s, raw=raw)[0])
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


def context_id(fr, *, bounded=False):
    from frostline_framelogs import context_id as frame_context_id
    return frame_context_id(fr, read_receipt=_control_receipt if bounded else None)


# ------------------------------------------------------------------------------------------------ input channels

def step(kind, x=0.0, y=0.0, delay=0, arg=0, reserved=0):
    return struct.pack('<IIddII', kind, int(delay), float(x), float(y), arg, reserved)


def plan_tap(x, y, hold_ms=80):
    return [step(STEP_DOWN, x, y, hold_ms), step(STEP_UP, x, y, 0)]


EASES = {'linear': None, 'ease': (0.25, 0.1, 0.25, 1.0), 'ease-in': (0.42, 0.0, 1.0, 1.0), 'ease-out': (0.0, 0.0, 0.58, 1.0),
         'ease-in-out': (0.42, 0.0, 0.58, 1.0)}   # lab 4 L4-0152: the CSS timing functions


def ease_curve(name):
    """lab 4 L4-0152: a swipe's easing as progress(t) for t in [0, 1]: a name in EASES or "cubic-bezier(x1,y1,x2,y2)" /
    "x1,y1,x2,y2". Pure arithmetic (bisection on the bezier's x), so a flow's swipe is the same plan every run."""
    if name in (None, '', 'linear'):
        return lambda t: t
    c = EASES.get(name)
    if c is None:
        m = re.fullmatch(r'(?:cubic-bezier\()?\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*\)?', str(name))
        if not m:
            raise Fail('usage', 'ease: one of %s or cubic-bezier(x1,y1,x2,y2)' % ', '.join(EASES))
        c = tuple(float(g) for g in m.groups())
        if not (0 <= c[0] <= 1 and 0 <= c[2] <= 1):
            raise Fail('usage', 'ease: cubic-bezier x1 and x2 must be in 0..1')
    x1, y1, x2, y2 = c
    bz = lambda a, b, u: 3 * a * u * (1 - u) ** 2 + 3 * b * u * u * (1 - u) + u ** 3

    def progress(t):
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if bz(x1, x2, mid) < t else (lo, mid)
        return bz(y1, y2, (lo + hi) / 2)
    return progress


# lab 5 r6 (root wishlist 11-17, lab 3 ft3/ft4): a drag that rests near its start is a long press to iOS (0.5 s within
# 10 pt), and then nothing pans: an ease-in-out 56 s swipe never moved the map and the take recorded nothing; at time
# scale 1 eased 3-30 s drags never panned, a linear 6 s one missed. So unless asked otherwise a swipe that would not
# have left the slop within KICK_MS covers KICK_PT in its first KICK_MS (linearly), and its curve shapes the rest. Fast
# swipes already do that and keep their plan bytes.

def swipe_progress(dist, ms, ease=None, kick=True):
    """(progress(t in 0..1) -> share of the way, kicked?) for a swipe of DIST points over MS"""
    curve = ease_curve(ease)
    if not kick or ms <= 2 * KICK_MS or dist < 2 * KICK_PT or curve(KICK_MS / ms) * dist >= KICK_PT:
        return curve, False
    s0, t0 = KICK_PT / dist, KICK_MS / ms
    return (lambda t: s0 * t / t0 if t <= t0 else s0 + (1 - s0) * curve((t - t0) / (1 - t0))), True


def plan_swipe(x0, y0, x1, y1, ms, ease=None, kick=True):
    # lab 4 L4-0152: ease (default linear = constant speed, the plan every flow had) shapes the positions only; the moves keep the
    # 8 ms digitizer schedule below, so an eased swipe is as deterministic as a constant one.
    curve, _kicked = swipe_progress(math.hypot(x1 - x0, y1 - y0), ms, ease, kick)
    # lab 4 L4-0078: moves at the digitizer rate of the iPhone the display models (120 Hz, 8 ms), not at the display rate.
    # UIKit hands touches to the app in one batch just before each frame (MEASURED by lab 4: 0.7-1.6 ms before the display
    # link fires), so 60 Hz moves beat against 60 Hz frames: some frames got two moves and the next none.
    # lab 3 v122 (L3-0434): every move on the 8 ms schedule, however long the swipe. The cap of 120 moves made a swipe longer
    # than 960 ms coarser (10 s: one move per 83 ms, 12 Hz), so a scroll stepped and a game following the finger drew at the
    # move rate (MEASURED lab 3 v121: Bevy 13.7 distinct frames/s under a drag while rendering 36 fps). Swipes up to 960 ms
    # are unchanged (same plan bytes).
    cap = int(os.environ.get('FROSTLINE_SWIPE_MAX_MOVES') or PLAN_MAX_STEPS - 2)   # 120 = the old plans (A/B)
    moves = max(4, min(cap, PLAN_MAX_STEPS - 2, int(ms // 8)))
    # lab 4 L4-0076: integer step delays that sum to the plan's own rate (300 ms / 18 moves alternates 16 and 17 ms);
    # one rounded delay (17 ms = 58.8 Hz) drifted against 60 Hz frames. The injector keeps these on an absolute schedule (L4-0073).
    due = lambda i: int(round(i * ms / float(moves)))
    per = lambda i: max(1, due(i + 1) - due(i))
    out = [step(STEP_DOWN, x0, y0, per(0))]
    for i in range(1, moves + 1):
        t = curve(i / float(moves))
        out.append(step(STEP_MOVE, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, per(i)))
    out.append(step(STEP_UP, x1, y1, 0))
    return out


def plan_multitouch(paths, frame_ms=16, size=None):
    """lab 2 glass phase N: fingers = [[(t_ms, x, y), ...], ...] (each finger: its samples in time order; down at its first
    sample, up at its last). Frames every frame_ms from the first down to the last up, positions linearly interpolated; every
    finger in contact is in every frame (moved or stationary), as a device reports it."""
    if not paths or len(paths) > 5:
        raise Fail('usage', 'multitouch: 1..5 fingers')
    sw, sh = size or (SCREEN_W, SCREEN_H)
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
    held_since = None   # lab 4 L4-0155: the start of a run of frames in which every finger is stationary
    for i, t in enumerate(ticks):
        fs = []
        for slot, f in enumerate(paths):
            if t < f[0][0] or t > f[-1][0] or last.get(slot) == 'up':
                continue
            x, y = at(f, t)
            ph = PH_DOWN if slot not in last else (PH_UP if t >= f[-1][0] else (PH_MOVE if (x, y) != last[slot] else PH_STAY))
            last[slot] = 'up' if ph == PH_UP else (x, y)
            fs.append(step(STEP_FINGER, min(max(x, 0.0), sw - 0.5), min(max(y, 0.0), sh - 0.5), 0, slot, ph))
        if not fs:
            continue
        delay = int(round(ticks[i + 1] - t)) if i + 1 < len(ticks) else 0
        # lab 4 L4-0155: a hold is not a stream of identical frames. Frames where every finger is stationary merge into the
        # previous frame's delay, keeping one keep-alive frame every HOLD_FRAME_MS, so a 20 s hold is ~80 frames, not 1,250.
        still = all(struct.unpack('<IIddII', f)[5] == PH_STAY for f in fs)
        if still and out and held_since is not None and t - held_since < HOLD_FRAME_MS:
            k = max(j for j in range(len(out)) if struct.unpack('<IIddII', out[j])[0] == STEP_TOUCH_FRAME)
            kind, d0, x0, y0, arg0, res0 = struct.unpack('<IIddII', out[k])
            out[k] = step(kind, x0, y0, d0 + delay, arg0, res0)
            continue
        held_since = t if still else None
        out.append(step(STEP_TOUCH_FRAME, 0, 0, delay, len(fs)))
        out.extend(fs)
    return out


HOLD_FRAME_MS = 250   # lab 4 L4-0155: a held finger's keep-alive frame period
SWIPE_MAX_MS = 60000   # lab 3 v122: one swipe plan at 8 ms moves (7500 moves) fits PLAN_MAX_STEPS
PLAN_MAX_STEPS = 8192   # the injector's CV_PLAN_MAX_STEPS (lab 3 v122: was 512, which forced a 6.5 s drag to 27 ms frames)


# lab 2 t120: XCTest's own pointer-path playback, so a gesture an agent sends to Apple's simulator through XCTest (agent-device's
# swipe, XCUICoordinate drags) reaches the app as the same touch samples on Frostline. MEASURED (testmanagerd and Recap.framework of
# runtime 23F77, disassembly; Apple's BikeShare trace inbox/lab2/mac-swipe-trace-results, 13/13 samples within 0.2 pt):
# - testmanagerd plays a path of exactly down, move, up as ONE move from the down point to the lift point over the whole
#   down-to-lift time (XCTouchGesturePerformer: the middle event's offset is not used). agent-device's swipe (down, move at 100 ms,
#   lift at 100 + hold ms) therefore moves for the full 200 ms on Apple and has no resting finger at all.
# - any other path is played state by state: at every distinct offset each finger in contact moves from its previous position to
#   the new one over the time between the offsets (a stationary stretch is a move to the same point, so it has samples too).
# - a move is Recap's -[RCPSyntheticEventStream moveToPoints:...duration:]: one sample per touch-scan interval (the simulator
#   screen's touchScanRate, 60 Hz) eased by Recap's touch curve, cubic-bezier(0.2621, 0.1795, 0.7583, 0.8902)
#   (RCPMediaTimingFunctionForInputType(0, 0)), then the destination; the lift carries the last point. Every sample is a move event
#   (-[RCPSyntheticEventStream _updateTouchPoints:count:] event type 2), also when the finger has not moved: a finger resting before
#   its lift reaches UIKit as samples (PH_MOVE at the same point), unlike plan_multitouch's merged PH_STAY keep-alive frames.
RECAP_TOUCH_HZ = 60.0
RECAP_TOUCH_CURVE = (0.2621, 0.1795, 0.7583, 0.8902)


def xctest_pointer_frames(paths, hz=RECAP_TOUCH_HZ):
    """paths: per finger [(t_ms, x, y), ...] as XCPointerEventPath events (down at the first, lift at the last). Returns
    [(t_ms, [(slot, x, y, phase), ...]), ...] with phase PH_DOWN/PH_MOVE/PH_STAY/PH_UP, in time order."""
    curve = ease_curve('cubic-bezier(%s)' % ','.join(str(c) for c in RECAP_TOUCH_CURVE))
    iv = 1000.0 / hz
    if all(len(f) == 3 for f in paths):   # testmanagerd: down, move, up = one move to the lift point over the whole time
        paths = [[f[0], f[2]] for f in paths]
    offsets = sorted(set(t for f in paths for t, _, _ in f))

    def pos(f, t):   # the finger's point at offset t (an event there, or interpolated between its neighbours, as testmanagerd does)
        for (ta, xa, ya), (tb, xb, yb) in zip(f, f[1:]):
            if ta <= t <= tb:
                u = 0.0 if tb == ta else (t - ta) / float(tb - ta)
                return xa + (xb - xa) * u, ya + (yb - ya) * u
        return f[-1][1], f[-1][2]
    frames, cur, now = [], {}, offsets[0]   # cur: slot -> (x, y) while in contact; now: Recap's stream time
    for k, t in enumerate(offsets):
        downs = [i for i, f in enumerate(paths) if f[0][0] == t]
        ups = [i for i, f in enumerate(paths) if f[-1][0] == t and i in cur]
        movers = {i: pos(f, t) for i, f in enumerate(paths) if i in cur}
        if movers and k:
            d = t - offsets[k - 1]
            start = dict(cur)
            n = 1
            while d > iv and n * iv <= d - iv + 1e-6:   # Recap: a sample per interval while elapsed < duration - interval
                e = curve(n * iv / d)
                fs = []
                for i in sorted(cur):
                    if i in movers:
                        (x0, y0), (x1, y1) = start[i], movers[i]
                        x, y = x0 + (x1 - x0) * e, y0 + (y1 - y0) * e
                    else:
                        x, y = cur[i]
                    fs.append((i, x, y, PH_MOVE)); cur[i] = (x, y)   # Recap: every sample is a move event, moved or not
                frames.append((now + n * iv, fs)); n += 1
            now = now + (n * iv if d > iv else 0)
            fs = []
            for i in sorted(cur):   # then the destination (a lifting finger's destination rides on its lift)
                if i in ups:
                    continue
                x, y = movers.get(i, cur[i])
                fs.append((i, x, y, PH_MOVE)); cur[i] = (x, y)
            if fs:
                frames.append((now, fs))
        if downs or ups:
            fs = [(i, cur[i][0], cur[i][1], PH_STAY) for i in sorted(cur) if i not in ups]
            for i in ups:
                x, y = movers.get(i, cur[i]); fs.append((i, x, y, PH_UP)); del cur[i]
            for i in downs:
                cur[i] = (paths[i][0][1], paths[i][0][2]); fs.append((i, cur[i][0], cur[i][1], PH_DOWN))
            frames.append((now, sorted(fs)))
    return frames


def plan_xctest_paths(paths, hz=RECAP_TOUCH_HZ, size=None):
    """lab 2 t120: xctest_pointer_frames as an injector plan (frame delays rounded on the absolute schedule, like plan_swipe)."""
    if not paths or len(paths) > 5:
        raise Fail('usage', 'multitouch: 1..5 fingers')
    sw, sh = size or (SCREEN_W, SCREEN_H)
    for f in paths:
        if len(f) < 2 or any(f[i + 1][0] < f[i][0] for i in range(len(f) - 1)):
            raise Fail('usage', 'multitouch: each finger needs >= 2 samples in time order')
    frames = xctest_pointer_frames(paths, hz)
    t0 = frames[0][0]
    out = []
    for j, (t, fs) in enumerate(frames):
        delay = int(round(frames[j + 1][0] - t0)) - int(round(t - t0)) if j + 1 < len(frames) else 0
        out.append(step(STEP_TOUCH_FRAME, 0, 0, max(0, delay), len(fs)))
        out.extend(step(STEP_FINGER, min(max(x, 0.0), sw - 0.5), min(max(y, 0.0), sh - 0.5), 0, i, ph) for i, x, y, ph in fs)
    if len(out) > PLAN_MAX_STEPS:
        raise Fail('usage', 'multitouch: %d injector steps at %d Hz exceed %d; split the gesture' % (len(out), hz, PLAN_MAX_STEPS))
    return out


def plan_multitouch_fit(paths, frame_ms=16, size=None):
    """lab 4 L4-0155: plan_multitouch within the injector's PLAN_MAX_STEPS steps. Stationary stretches are merged (holds of any length
    fit); a gesture that still moves too long for its frame_ms is resampled at a coarser frame_ms (reported), not refused."""
    import math
    fm = max(4, int(frame_ms))
    for _ in range(12):
        out = plan_multitouch(paths, fm, size=size)
        if len(out) <= PLAN_MAX_STEPS:
            return out, fm
        fm = int(math.ceil(fm * len(out) / float(PLAN_MAX_STEPS - 16)))
    raise Fail('usage', 'multitouch: the gesture needs more than %d injector steps even at frame_ms %d; split it' % (PLAN_MAX_STEPS, fm))


def plan_pinch(x, y, scale, ms, d0=None, angle=0.0, size=None):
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
    return plan_multitouch(fingers, size=size)


# lab 4 L4-0138 (TRIAGE #30 follow-up): a key's up goes right behind its down. UIKit opens the hardware-keyboard press-and-hold
# accent popover when a letter's repeat timer fires before its key-up is handled; the next digit 1-8 then picks an accent and is
# eaten ("u1e2" held 1.5 s types "ùé", MEASURED turn 38). A 30 ms hold left the key-up 30 ms behind the down: when the app's main
# thread was busy rendering the key-down (SwiftUI, React Native), the key-up was handled after the timer. With both events
# published together the key-up is in UIKit's event queue before the key-down's handler returns. FROSTLINE_KEY_HOLD_MS sets a
# hold for an A/B (30 = the old pacing).
KEY_HOLD_MS = max(0, int(os.environ.get('FROSTLINE_KEY_HOLD_MS', '0') or 0))


def plan_keys(usages, hold_ms=None, gap_ms=40):
    hold_ms = KEY_HOLD_MS if hold_ms is None else hold_ms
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


def plan_text_keys(keys, hold_ms=None, gap_ms=40):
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


INPUT_COMMANDS = {
    'tap', 'double-tap', 'tap-label', 'swipe', 'hold', 'pinch', 'multitouch',
    'key', 'type', 'back', 'rotate', 'appearance', 'posture', 'open-url', 'restart-app', 'relaunch', 'test',
}
_control_depth = 0


def _control_for(s):
    if s and s.get('id') and s.get('state') not in ('ended', 'failed'):
        from frostline_view import ControlLease
        return ControlLease(STATE, s, DEVICE)
    return None


def _control_check(s):
    lease = _control_for(s)
    if lease:
        from frostline_view import CONTROL_ENV, ControlRefused
        try:
            lease.check(os.environ.get(CONTROL_ENV))
        except ControlRefused as e:
            _control_fail(e)


def _control_fail(e):
    details = dict(e.result)
    details.pop('ok')
    raise Fail(details.pop('error'), details.pop('message'), **details)


@contextlib.contextmanager
def _control_input(s):
    global _control_depth
    lease = None if _control_depth else _control_for(s)
    if not lease:
        yield
        return
    from frostline_view import CONTROL_ENV, ControlRefused
    try:
        with lease.input(os.environ.get(CONTROL_ENV)):
            _control_depth += 1
            try:
                yield
            finally:
                _control_depth -= 1
    except ControlRefused as e:
        _control_fail(e)


def _control_command(fn):
    from functools import wraps

    @wraps(fn)
    def guarded(*args, **kwargs):
        with _control_input(read_session()):
            return fn(*args, **kwargs)
    return guarded


def cmd_control(a):
    from frostline_view import ControlRefused

    lease = _control_for(live_session(need_ready=False))
    if not lease:
        raise Fail('no-session', 'No session to control.')
    try:
        result = lease.status() if a.action == 'status' else lease.change(a.action)
    except ControlRefused as e:
        _control_fail(e)
    return dict(result, ok=True)


def send_plan(s, steps, timeout=10.0, retry=True, sensitive=False):
    _raise_if_app_exited(s)
    with _control_input(s):
        expire_rows(s)
        return _send_plan(s, steps, timeout, retry, sensitive)


# The device control socket serves a guest-writable frames directory: the searches for the next free mailbox name are bounded
# (a guest that occupies names can delay its own device, not walk the service forever) and end with a typed refusal.
CONTROL_NAME_PROBES = 256


def _probe_free(fr, patterns, n, bounded):
    """the first index >= n for which none of the names exists; bounded mode gives up after CONTROL_NAME_PROBES occupied ones"""
    start = n
    while any((fr / (pat % n)).exists() for pat in patterns):
        n += 1
        if bounded and n - start > CONTROL_NAME_PROBES:
            raise Fail('busy', 'the device mailbox has too many occupied names; nothing was sent')
    return n


def _control_stopping(cancelled):
    if cancelled and cancelled():
        raise Fail('no-session', 'the device control server is stopping; nothing was sent')


def _send_plan(s, steps, timeout, retry, sensitive, *, pinned_frames=None, deadline=None, cancelled=None):
    """Writes frostline-input-plan-<n>.bin (n = the session's next index, under the input lock) and waits for the
    injector's frostline-plan-result-<n>.json. Retries once with a re-read context id on an abort."""
    fr = frames(s) if pinned_frames is None else pinned_frames
    for attempt in ((1, 2) if retry else (1,)):
        with Flock(STATE / 'input.lock', deadline, cancelled):
            n = counter_get(s, 'plan')
            n = _probe_free(fr, ('frostline-input-plan-%d.bin',), n, pinned_frames is not None)
            if not 1 <= n <= 2147483646:
                raise Fail('session', 'plan sequence exhausted (the input plan numbers ran out at %d); start a new session' % n, next='frostline down; frostline up APP')
            try:
                ctx = int(counter_path(s, 'context').read_text())
            except (OSError, ValueError):
                # lab 2 wave 1b (H13): a generic app may reach ready before its first uis-initialization row; resolve now
                ctx = s.get('context') or (context_id(fr, bounded=True) if pinned_frames else context_id(fr))
                if not ctx:
                    raise Fail('not-found', 'no CA context id yet (the app has not logged a uis-initialization row with a level-0 context)', next='frostline wait-stable, then repeat the call')
                ctx = int(ctx)
            payload = struct.pack('<IIII', PLAN_MAGIC, 2, ctx, len(steps)) + b''.join(steps)
            fd = os.open(fr / ('frostline-input-plan-%d.bin' % n), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            counter_set(s, 'plan', n + 1)
        try:
            result = fr / ('frostline-plan-result-%d.json' % n)
            wait_until = time.time() + timeout
            value = None
            while time.time() < wait_until:
                try:
                    value = _control_receipt(result, 64 * 1024) if pinned_frames else json.loads(result.read_text())
                    break
                except (OSError, ValueError):
                    time.sleep(0.005)
                if pinned_frames is not None:
                    _control_stopping(cancelled)
                    if deadline is not None and time.monotonic() >= deadline:
                        break
            if value is None:
                if pinned_frames is None:
                    if not app_pid(s):
                        raise Fail('gone', ERR.app_gone(s, DEVICE)[0], plan=n, **ERR.app_gone(s, DEVICE)[1])
                    stall_request(s, 'plan-timeout', plan=n)
                raise Fail('timeout', 'no injector result for plan %d' % n, plan=n)
            if pinned_frames is not None and not (type(value.get('status')) is str and 0 < len(value['status']) <= 64):
                raise Fail('device-failed', 'the injector result for plan %d has no usable status' % n, plan=n)
            if value.get('status') == 'done' or attempt == 2 or not retry:
                return n, value
        finally:
            if sensitive:
                forget_files(fr, ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        ctx = context_id(fr, bounded=True) if pinned_frames else context_id(fr)
        if ctx:
            with Flock(STATE / 'input.lock', deadline, cancelled):
                counter_set(s, 'context', ctx)
    return n, value


def _test_launch_blocked(s, name, app_run):
    """Evidence that the current launch stopped before its tests started."""
    if s.get('id') != name:
        return None
    stage_failure = None
    if app_run:
        path = Path(app_run) / 'result.json'
        try:
            res = json.loads(path.read_text())
        except (OSError, ValueError):
            res = None
        if isinstance(res, dict):
            status = res.get('status')
            if status in ('blocked', 'refused', 'error') or (res.get('error') and status not in (None, 'ok', 'pass', 'pass-ui')):
                return '%s (%s: status %s)' % (str(res.get('error') or res.get('reason') or 'no reason given')[:600], path, status)
            stage = res.get('launch')
            if isinstance(stage, dict) and isinstance(stage.get('exit'), int) and stage['exit']:
                stage_failure = 'device launch exited with status %s (%s)' % (stage['exit'], path)
    if s.get('state') in ('failed', 'failing'):
        return str(s.get('reason') or 'the launch failed')[:700]
    controller = launch_controller_done(Path(s['run'])) if s.get('run') else None
    return controller or stage_failure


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


def _keep_launch_helper_logs(run):
    """DJ trace audit 2026-11-18 (row 9): after a launch that failed in a helper daemon, `logs --service list` said "this run
    kept no service logs". The helpers' stderr files of the app run (dns-sd.stderr, ...) are copied into RUN/frames-logs,
    where the owner reads them with `frostline logs --service NAME` for as long as the run record lives. Advisory."""
    try:
        rows = [json.loads(l) for l in (run / 'run' / 'launch.stdout').read_text().splitlines() if l.startswith('{"controller"')]
        done = json.loads((Path(rows[-1]['controller']) / 'completion.json').read_text())
        import frostline_runs as FRU
        return FRU.keep_helper_logs(done.get('app_run'), run / 'frames-logs')
    except Exception:   # noqa: BLE001 - never fails a launch
        return []


def launch_controller_done(run):
    """canon4.10 H13: when the launch unit's worker has written completion.json, the tail of the runner's stderr (else None)."""
    try:
        rows = [json.loads(l) for l in (run / 'run' / 'launch.stdout').read_text().splitlines() if l.startswith('{"controller"')]
        ctl = Path(rows[-1]['controller'])
        done = json.loads((ctl / 'completion.json').read_text())
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        return None
    if not isinstance(done, dict):
        return None
    code = done.get('actual_native_exit')
    ended = 'runner exited' if code is None else 'runner exited with status %s' % code
    if done.get('app_run'):
        app_run = Path(done['app_run'])
        try:
            res = json.loads((app_run / 'result.json').read_text())
        except (OSError, ValueError):
            res = {}
        if isinstance(res, dict) and isinstance(res.get('error'), str) and res['error']:
            helper = ERR.helper_stderr_line(str(app_run), res['error'])
            return '%s: %s (%s/result.json)%s' % (ended, res['error'][:600], app_run,
                                                  '; its own last line: ' + helper if helper else '')
    stderr = ctl / 'app.stderr'
    line = _last_diagnostic_line(stderr, 450)
    return '%s%s (%s)' % (ended, ': ' + line if line else '', stderr if line else ctl / 'completion.json')


TEXT_CMD_TIMEOUT_DEFAULT_S = 10.0   # how long a text command waits for the app's answer
TEXT_CMD_TIMEOUT_MAX_S = 3600.0
_text_cmd_timeout_warned = set()


def text_cmd_timeout(environ=None):
    """Seconds a text command waits for the app's answer: FROSTLINE_TEXT_CMD_TIMEOUT_S (tests with no device set it low) when it is a finite
    number above 0 and at most an hour, else 10. An unset or empty variable is the default; any other value that is not such a number is the
    default too, with ONE line on stderr naming it. Read when a command is sent, never at import: a bad value must not stop `frostline --help`."""
    raw = (os.environ if environ is None else environ).get('FROSTLINE_TEXT_CMD_TIMEOUT_S')
    if raw is None or not raw.strip():
        return TEXT_CMD_TIMEOUT_DEFAULT_S
    try:
        v = float(raw)
    except ValueError:
        v = None
    if v is None or not math.isfinite(v) or v <= 0 or v > TEXT_CMD_TIMEOUT_MAX_S:
        if raw not in _text_cmd_timeout_warned:
            _text_cmd_timeout_warned.add(raw)
            print('frostline: FROSTLINE_TEXT_CMD_TIMEOUT_S=%r is not a number of seconds above 0 and at most %d; using %g'
                  % (raw, TEXT_CMD_TIMEOUT_MAX_S, TEXT_CMD_TIMEOUT_DEFAULT_S), file=sys.stderr)
        return TEXT_CMD_TIMEOUT_DEFAULT_S
    return v


def text_cmd(s, verb, argument='', timeout=None, forget=False, *, pinned_frames=None, deadline=None, cancelled=None):
    """forget (lab 4 L4-0175): remove the command and its result once read (type's keyed-hash reads)"""
    if timeout is None:
        timeout = text_cmd_timeout()
    if pinned_frames is None:
        _raise_if_app_exited(s)
    fr = frames(s) if pinned_frames is None else pinned_frames
    with Flock(STATE / 'text.lock', deadline, cancelled):
        n = counter_get(s, 'text')
        n = _probe_free(fr, ('frostline-text-cmd-%d.txt', 'frostline-text-cmd-%d.taken', 'frostline-text-result-%d.json'), n,
                        pinned_frames is not None)
        command = fr / ('frostline-text-cmd-%d.txt' % n)
        body = verb + '\n' + str(argument)
        if pinned_frames is None:
            tmp = fr / ('.frostline-text-cmd-%d.tmp' % n)
            tmp.write_text(body)
            os.rename(tmp, command)
        else:
            with tempfile.NamedTemporaryFile(mode='w', dir=fr, prefix='.frostline-text-', delete=False) as tmp:
                try:
                    tmp.write(body)
                    tmp.close()
                    os.replace(tmp.name, command)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        counter_set(s, 'text', n + 1)
    result = fr / ('frostline-text-result-%d.json' % n)
    wait_until = time.time() + timeout
    while time.time() < wait_until:
        try:
            out = _control_receipt(result, 4 * 1024 * 1024) if pinned_frames else json.loads(result.read_text())
        except (OSError, ValueError):
            time.sleep(0.005)
            if pinned_frames is not None:
                _control_stopping(cancelled)
                if deadline is not None and time.monotonic() >= deadline:
                    break
            continue
        if forget:   # the counter has moved past n, so nothing reuses it
            forget_files(fr, ['frostline-text-cmd-%d.txt' % n, 'frostline-text-cmd-%d.taken' % n, result.name])
        return out
    if pinned_frames is None:
        if not app_pid(s):
            raise Fail('gone', ERR.app_gone(s, DEVICE)[0], text_cmd=n, **ERR.app_gone(s, DEVICE)[1])
        stall_request(s, 'text-timeout', text_cmd=n, verb=verb)
    # lab 2 t135 (DOGFOOD-2 N2): say which side stopped and what to do. `.taken` = the in-app observer picked the command up
    # and the app's main thread never answered (the app is stuck: Settings > Developer before #709); no `.taken` = the
    # observer is not polling. Either way later commands time out the same way until the app is relaunched.
    taken = (fr / ('frostline-text-cmd-%d.taken' % n)).exists()
    why = ('the app took it but its main thread did not answer in %gs (the app looks stuck)' % timeout if taken
           else 'the in-app observer did not pick it up in %gs (it is not running)' % timeout)
    raise Fail('timeout', 'no observer result for text command %d (%s): %s' % (n, verb, why), text_cmd=n, taken=taken,
               next='frostline screenshot (to see the screen), then frostline relaunch (restarts the app, keeps its data)')


def forget_files(fr, names):
    for name in names:
        try:
            (fr / name).unlink()
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------ up / supervisor / down

APPS = R / 'frostline-apps'
from frostline_appstage import GENERIC_KIND, app_inventory  # noqa: E402


def _verdict_helper():
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location('verdict_store', Path(__file__).resolve().parent / 'verdict_store.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):
        return None


def unreadable_why(path):
    """lab 3 v50: why PATH exists but this CLI's user cannot use it (an installed kit runs as its service user, which
    cannot enter a mode-750 home), or None when it is readable or simply absent"""
    import getpass
    p = Path(path).expanduser()
    for d in list(reversed(p.absolute().parents)) + [p.absolute()]:
        try:
            os.stat(d)
        except PermissionError:
            return ('%s is not readable by the %s user that runs Frostline (cannot enter %s: a mode-750 home?). Run `frostline` '
                    'from your own account (it copies the path for the service user), or put it under /var/tmp'
                    % (path, getpass.getuser(), d.parent))
        except OSError:
            return None
        if d != p.absolute() and not os.access(d, os.X_OK):
            return ('%s is not readable by the %s user that runs Frostline (cannot enter %s: a mode-750 home?). Run `frostline` '
                    'from your own account (it copies the path for the service user), or put it under /var/tmp'
                    % (path, getpass.getuser(), d))
    if not os.access(p, os.R_OK):
        return '%s is not readable by the %s user that runs Frostline' % (path, getpass.getuser())
    return None


def stage_app(path, *, staging: Path | None = None):
    from frostline_appstage import stage_app as stage

    if staging is not None:
        return stage(path, staging, None, lambda path: rmtree_staged(path, private=True), Fail)
    return stage(path, APPS, _verdict_helper(), rmtree_staged, Fail)


def rmtree_staged(path, *, private: bool = False):
    """lab 4 L4-0209: remove a staged app copy. copytree keeps the source's modes, so a system app (Settings: 0555
    directories) stages read-only and a plain rmtree fails half way (MEASURED lab 4: PermissionError on every later
    `--device d2 up settings`, the staged copy left without its receipt, and one .stage-PID copy left per attempt). A refused
    unlink or rmdir makes only its own directory owner-writable and is retried, inside `path` only. Then this host's dead
    stagers' .stage-PID leftovers go the same way."""
    import stat

    def force(root):
        root = Path(root).resolve()

        def onexc(fn, p, exc):
            parent = Path(os.path.dirname(p))
            if not (isinstance(exc, PermissionError) and fn in (os.unlink, os.rmdir) and parent.resolve().is_relative_to(root)):
                raise exc
            os.chmod(parent, stat.S_IMODE(os.lstat(parent).st_mode) | 0o700)
            fn(p)
        shutil.rmtree(root, onexc=onexc)
    force(path)
    for old in () if private else APPS.glob('.stage-*'):
        try:
            pid = int(old.name.rsplit('-', 1)[1])
        except ValueError:
            continue
        if pid != os.getpid() and not os.path.exists('/proc/%d' % pid):
            force(old)


def live_slot(bid):
    """lab 4 L4-0140: this device's stable live slot for one bundle id (APPS/<bid>-live-<device>): the edit loop's staged copy.
    Its path stays the same across `up --dev` and every `relaunch --app`, so LaunchServices keeps its registration (the
    runner re-registers only when the slot's Info.plist set changes) and the order record keeps its app entries' paths."""
    return APPS / ('%s-live-%s' % (re.sub(r'[^0-9A-Za-z.-]', '_', bid), DEVICE or 'solo'))


class _LiveIds:
    """lab 4 L4-0141: the live slot's own hash cache: build path -> (dev, inode, size, mtime_ns, ctime_ns, sha256), kept beside
    the slot. An edit loop stages one small tree again and again, and loading the whole content-verdict store for it cost
    0.35 s per relaunch (MEASURED: 32 marshal files, 6.8 MB). A file whose identity (ctime included) is unchanged keeps its
    sha256; any other file is hashed. The runner still checks every byte against the receipt (verify_app) before it runs it."""

    def __init__(self, path):
        self.path, self.new = path, {}
        try:
            self.old = json.loads(path.read_text())
        except (OSError, ValueError):
            self.old = {}

    def sha(self, p):
        m = os.stat(p)
        ident = [m.st_dev, m.st_ino, m.st_size, m.st_mtime_ns, m.st_ctime_ns]
        hit = self.old.get(str(p))
        if hit and hit[:5] == ident:
            self.new[str(p)] = hit
            return hit[5]
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            for b in iter(lambda: f.read(1 << 20), b''):
                h.update(b)
        self.new[str(p)] = ident + [h.hexdigest()]
        return h.hexdigest()

    def flush(self):
        try:
            tmp = self.path.with_name(self.path.name + '.%d' % os.getpid())
            tmp.write_text(json.dumps(self.new))
            os.replace(tmp, self.path)
        except OSError:
            pass


def stage_live(path):
    """lab 4 L4-0140: stage a .app into its live slot. Same receipt contract as stage_app (every entry with its sha256), but an
    entry whose path, sha256 and mode equal the slot's current one is hard-linked from it, so an executable-only edit copies one
    file. The new tree is built beside the slot and swapped in by two renames; the slot's previous tree is then unlinked (a
    process still running from it keeps its open files). Returns (slot, receipt sha256, receipt, stats)."""
    import plistlib, shutil, stat as st_
    t0 = time.time()
    src = Path(path).resolve(strict=True)
    if not src.is_dir() or src.suffix != '.app':
        raise Fail('usage', '--app must name a .app directory: %s' % src)
    info = plistlib.loads((src / 'Info.plist').read_bytes())
    bid, exe = info.get('CFBundleIdentifier'), info.get('CFBundleExecutable')
    if not bid or not exe or not (src / exe).is_file():
        raise Fail('usage', 'Info.plist lacks CFBundleIdentifier/CFBundleExecutable or the executable is missing', bundle_id=bid, executable=exe)
    APPS.mkdir(parents=True, exist_ok=True)
    ids = _LiveIds(APPS / ('.%s.ids.json' % live_slot(bid).name))   # L4-0141 (was the whole verdict store: 0.35 s)
    entries = app_inventory(src, ids, Fail)
    ids.flush()
    t_hash = time.time()
    receipt = {'kind': GENERIC_KIND, 'app': str(src), 'app_name': src.name, 'bundle_id': bid, 'executable': exe,
               'version': info.get('CFBundleShortVersionString'), 'minimum_os': info.get('MinimumOSVersion'),
               'platforms': info.get('CFBundleSupportedPlatforms'), 'entries': entries,
               'embedded_js_bundle': any(e['path'] == 'main.jsbundle' for e in entries),
               'note': 'staged by frostline into the live slot (lab 4 L4-0140); app bytes unchanged'}
    body = (json.dumps(receipt, indent=1, sort_keys=True) + '\n').encode()
    digest = hashlib.sha256(body).hexdigest()
    slot = live_slot(bid)
    stats = {'slot': str(slot), 'entries': len(entries), 'linked': 0, 'copied': 0, 'hash_s': round(t_hash - t0, 3)}
    try:
        cur = json.loads((slot / 'receipt.json').read_bytes())
        if hashlib.sha256((slot / 'receipt.json').read_bytes()).hexdigest() == digest:
            stats.update(reused=True, seconds=round(time.time() - t0, 3))
            return slot, digest, receipt, stats
    except (OSError, ValueError):
        cur = None
    prev = {}
    if cur and cur.get('kind') == GENERIC_KIND:
        base = slot / 'expanded' / cur['app_name']
        prev = {e['path']: (base / e['path'], e['sha256'], e['mode']) for e in cur.get('entries', []) if e.get('kind') == 'file'}
    APPS.mkdir(parents=True, exist_ok=True)
    nxt = APPS / ('.%s.next-%d' % (slot.name, os.getpid()))
    if nxt.exists():
        shutil.rmtree(nxt)
    root = nxt / 'expanded' / src.name
    root.mkdir(parents=True)
    dirs = []
    for e in entries:
        q = root / e['path']
        if e['kind'] == 'directory':
            q.mkdir()
            dirs.append((q, e['mode']))
        elif e['kind'] == 'symlink':
            os.symlink(e['target'], q)
        else:
            old = prev.get(e['path'])
            if old and old[1] == e['sha256'] and old[2] == e['mode']:
                try:
                    os.link(old[0], q)
                    stats['linked'] += 1
                    continue
                except OSError:
                    pass
            shutil.copy2(src / e['path'], q)
            os.chmod(q, e['mode'])
            stats['copied'] += 1
    for q, mode in reversed(dirs):
        os.chmod(q, mode)
    os.chmod(root, st_.S_IMODE(src.stat().st_mode))
    for e in entries:   # as stage_app: the inventory is re-checked against the receipt before it is used (the runner verifies the bytes)
        q = root / e['path']
        assert st_.S_IMODE(q.lstat().st_mode) == e['mode'], e['path']
    (nxt / 'receipt.json').write_bytes(body)
    old_tree = None
    if slot.exists():
        old_tree = APPS / ('.%s.old-%d' % (slot.name, os.getpid()))
        os.rename(slot, old_tree)
    os.rename(nxt, slot)
    if old_tree is not None:
        shutil.rmtree(old_tree, ignore_errors=True)
    stats.update(reused=False, seconds=round(time.time() - t0, 3))
    return slot, digest, receipt, stats


def _session_app_dirs():
    """staged app dirs used by a live session on any device (solo and d1..dN)"""
    out = set()
    for _, x in live_sessions():
        d = (x.get('app') or {}).get('dir')
        if d:
            out.add(str(Path(d)))
    return out


def prune_staged(bid=None, keep=2, also_keep=()):
    """lab 4 L4-0140 (contract §4c step 6): content-addressed staged copies (APPS/<bid>-<d12>) are never deleted, and each `up`
    of a new build adds one (build stream: 32 dirs, 205 MB after ~3 h). Keep the newest KEEP per bundle id and every dir a live
    session uses; live slots (APPS/<bid>-live-<device>) are kept while their device has a live session. Then the kept
    LaunchServices stores (PROT/lsd-store/app-<key>, ~9 MB each): drop those whose app path no longer exists, and keep the
    newest KEEP per app path. Returns counts; errors are counted, never raised."""
    import shutil
    used = _session_app_dirs() | {str(Path(x)) for x in also_keep}
    out = {'staged_removed': 0, 'lsd_removed': 0, 'bytes': 0, 'errors': 0}
    groups = {}
    try:
        cands = [d for d in APPS.iterdir() if d.is_dir() and not d.name.startswith('.') and (d / 'receipt.json').is_file()]
    except OSError:
        cands = []
    for d in cands:
        m = re.fullmatch(r'(.+)-([0-9a-f]{12})', d.name)
        if not m:
            continue
        if bid is not None and m.group(1) != re.sub(r'[^0-9A-Za-z.-]', '_', bid):
            continue
        try:
            groups.setdefault(m.group(1), []).append((d.stat().st_mtime, d))
        except OSError:
            pass
    def du(p):
        n = 0
        for q in p.rglob('*'):
            try:
                if q.is_file() and not q.is_symlink():
                    n += q.stat().st_size
            except OSError:
                pass
        return n
    for _, ds in groups.items():
        for _, d in sorted(ds, reverse=True)[keep:]:
            if str(d) in used:
                continue
            try:
                n = du(d)
                tmp = APPS / ('.prune-%s-%d' % (d.name, os.getpid()))
                os.rename(d, tmp)
                shutil.rmtree(tmp)
                out['staged_removed'] += 1
                out['bytes'] += n
            except OSError:
                out['errors'] += 1
    try:
        store = Path(FC.protected_dir(CFG, 'lsd-store'))
        by_app = {}
        for c in store.glob('app-*/complete.json'):
            try:
                rec = json.loads(c.read_text())
                by_app.setdefault(rec.get('app') or '', []).append((c.stat().st_mtime, c.parent))
            except (OSError, ValueError):
                continue
        for app, ds in by_app.items():
            gone = not app or not Path(app).is_dir()
            for i, (_, d) in enumerate(sorted(ds, reverse=True)):
                if gone or i >= keep:
                    try:
                        n = du(d)
                        shutil.rmtree(d)
                        out['lsd_removed'] += 1
                        out['bytes'] += n
                    except OSError:
                        out['errors'] += 1
    except (OSError, AttributeError, NameError):
        out['errors'] += 1
    return out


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
# canon4.37.9 (root's decision of 2026-11-19, values from the runtime lane's measurement): 25 s and 120 s. With 300 s and 420 s four
# launches of about 60 s in all kept one build paused for 376 s, and the shared cache landed 678 s after its start instead of
# about 300 s. An uncached launch costs seconds (13.0 to 20.8 s against 10.1 to 17.7 s cached, 8 CPUs), a late cache costs minutes.
BG_HOLD_S = 25         # canon4.16: during its generation the build stays paused this long after the user's last launch or down
BG_FROZEN_MAX_S = 120  # canon4.16: ... for at most this long in all per build (the builder's wall-clock limit is 900 s)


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


def _bg_stop_recording():
    """lab 2 t114: a foreground launch ends the background order recording (device bgcache, outside the cache generation)
    instead of pausing it. _bg_restale discards a record a foreground session overlapped anyway (it stays queued for the next
    quiet down), and the paused recording was thawed once the foreground launch had booted, so it ran beside the foreground
    app. MEASURED lab 2 t114: a failing OpenGpxTracker order record re-queued at every down, and Ice Cubes' sign-in sheet
    (SafariViewService) missed its 30 s launch window in 3 of 3 runs (CPU pressure some avg10 mean 19, max 46; 8 and 22
    without it, 4 of 4 passes). The cache generation itself keeps canon4.16's freeze/hold. FROSTLINE_BG_STOP_ON_UP=0 = off."""
    if not INSTALLED or os.environ.get('FROSTLINE_BG_STOP_ON_UP', '1') == '0' or _bg_generating():
        return None
    try:
        s = json.loads((AGENT_ROOT / 'devices' / BG_DEVICE / 'session.json').read_text())
    except (OSError, ValueError):
        return None
    if s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return None
    # lab 4 t95: the cache build's own launch (session bgcache-*, record 'building') is not a recording, also before its
    # generation has a staging directory: stopping it there ended the installer's build at the user's first `add` (MEASURED
    # on 3 fresh 4-vCPU VMs: 'stop requested' 4 s in, then every lazy retry stopped the same way; no cache 31 min later)
    if str(s.get('id') or '').startswith('bgcache-') and _bg_record().get('state') == 'building':
        return None
    t = time.time()
    try:
        p = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--device', BG_DEVICE, 'down', '--json',
                            '--session', str(s.get('id')), '--why', 'a foreground up ends the background order recording'],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)   # down-by-session: only the recording it read
        rc = p.returncode
    except (OSError, subprocess.TimeoutExpired):
        rc = None
    return {'session': s.get('id'), 'rc': rc, 'seconds': round(time.time() - t, 1)}


def _bg_freeze():
    """canon4.15: pause the background shared-cache build while a foreground launch boots (same CPUs and disk).
    canon4.16: a build already paused (held) stays paused; the record notes this launch."""
    unit = _bg_unit() if INSTALLED else None
    if not unit:
        return None
    # lab 4 t95: FROSTLINE_BG_FREEZE=off: a foreground launch never pauses the build (the builder's 900 s cap runs on wall-clock
    # time, so 420 s of pauses beside a slow build could end it)
    if os.environ.get('FROSTLINE_BG_FREEZE', 'on') == 'off':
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


def _bg_fg_booting():
    """canon4.37.9 (setup 4c): True while a foreground session (solo, or a device other than the two internal ones) is before its
    first screen: its record is written, it is not ready yet, and its supervisor is alive (or not started yet and under 10 min old)"""
    paths = [AGENT_ROOT / 'session.json']
    try:
        paths += [d / 'session.json' for d in (AGENT_ROOT / 'devices').iterdir() if d.name not in (BG_DEVICE, 'bgls')]   # 'bgls' = LS_DEVICE (defined below)
    except OSError:
        pass
    now = time.time()
    for p in paths:
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(s, dict) or s.get('state') in ('ready', 'stopping', 'ended', 'failed'):
            continue
        if supervisor_alive(s) or (not s.get('supervisor_pid') and now - (s.get('t_up') or 0) < 600):
            return True
    return False


def _bg_build_cpus(booting=None):
    """canon4.37.9 (setup 4c, root's decision of 2026-11-19): the shared-cache BUILD's CPUs: every host CPU (its unit runs at
    CPUWeight=idle, so anything else wins the CPU), the background quarter only while a foreground launch is before its first
    screen. MEASURED by the runtime lane on 8 CPUs, one idle build per arm: 362.3 s on the quarter (2 CPUs), 255.0 s on all 8.
    FROSTLINE_BG_CPUS=quarter keeps the canon4.15 rule (always the quarter)."""
    host = host_cpus()
    quarter = host[-max(1, len(host) // 4):]
    if os.environ.get('FROSTLINE_BG_CPUS', 'auto') == 'quarter':
        return quarter
    return quarter if (_bg_fg_booting() if booting is None else booting) else host


def _bg_retune(booting=None):
    """canon4.37.9 (setup 4c): move the live build's processes (every thread: taskset -a) to the CPUs _bg_build_cpus names now.
    Called every 5 s by the build's own watchdog, and by a foreground launch that could not pause the build. Only this user's
    processes; a process that ended meanwhile is skipped. Returns the number moved (None: no live build, or the canon4.15 rule)."""
    if os.environ.get('FROSTLINE_BG_CPUS', 'auto') == 'quarter':
        return None
    pids = _bg_processes()
    if not pids:
        return None
    want = _bg_build_cpus(booting)
    moved = 0
    for pid in sorted(pids):
        try:
            if os.stat('/proc/%d' % pid).st_uid != os.getuid() or set(os.sched_getaffinity(pid)) == set(want):
                continue
            r = subprocess.run(['taskset', '-a', '-c', '-p', cpu_text(want), str(pid)], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        moved += 0 if r.returncode else 1
    return moved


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
                        busy_another_launch(name.decode(), p)   # L4-0247 (was: 'another launch is live (mldr pid N)')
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
        need = 1.5 if INSTALLED and FC.image_profile(CFG) else 20   # canon4.26: a runtime image host (SLIM-PROFILE)
        return {'ok': free >= need, 'free_gb': round(free, 1), 'path': str(R), 'need_gb': need}

    import shutil
    def resources():   # canon4.11 H13: what this box gives a launch (CPUs, memory backstop, disk)
        r = FC.resources(CFG)
        return dict(r, ok=r['state_free_gb'] is None or r['state_free_gb'] >= r['min_free_gb'])

    def indium_metal():   # lab 3 0249: opt-in variant indiummetal; never fails the selftest, says whether it can run
        lib = CANON.parent / 'derive/additions/files/resources/usr/lib'
        lvp = lib / 'frostline-vulkan/libvulkan_lvp.so'
        if not (lib / 'libFrostlineIndiumMetal.dylib').is_file() or not lvp.is_file():
            return {'ok': True, 'provisioned': False, 'detail': 'variant indiummetal is not in this kit'}
        p = subprocess.run(['ldd', str(lvp)], capture_output=True, text=True, timeout=30)
        missing = sorted({l.split()[0] for l in p.stdout.splitlines() if 'not found' in l})
        q = subprocess.run(['/sbin/ldconfig', '-p'], capture_output=True, text=True, timeout=30)
        if 'libLLVM.so.19.1 ' not in q.stdout:
            missing.append('libLLVM.so.19.1 (Iridium)')
        msl = {'usable': False, 'detail': 'flmslc is not in this kit'}   # lab 3 v46 L3-0268: newLibraryWithSource: service
        try:
            sys.path.insert(0, str(CANON.parent / 'frostline/runtime/indium-metal/msl'))
            import flmsl_service
            msl = flmsl_service.check(CANON.parent / 'frostline/runtime/indium-metal/msl')
        except Exception as e:
            msl = {'usable': False, 'detail': repr(e)}
        return {'ok': True, 'provisioned': True, 'usable': p.returncode == 0 and not missing, 'missing_host_libraries': missing,
                'hint': None if not missing else 'variant indiummetal needs these host libraries: sudo apt install mesa-vulkan-drivers libllvm19',
                'msl_source_compilation': msl}

    def shared_cache():   # canon4.24 (lab 3 v52 item 5): say when launches run without the shared cache (advisory: ok stays true)
        return dict(ok=True, **_shared_cache_state())

    def cpu_features():   # gpu trial: a CPU below the build baseline (Neoverse N1: no RCPC2) ends every launch with SIGILL
        import frostline_hostcheck as HC
        c = HC.cpu_check()
        return {'ok': c['status'] != 'fail', 'model': c['model'], 'detail': c['saw'], 'missing_required': c['missing_required'],
                'missing_expected': c['missing_expected'], 'hint': c['fix']}

    for name, fn in (('kit', kit), ('machine', machine), ('systemd_user', systemd_user), ('cpus', cpus), ('cpu_features', cpu_features),
                     ('disk', disk), ('resources', resources), ('indium_metal', indium_metal), ('shared_cache', shared_cache)):
        check(name, fn)
    ok = all(c.get('ok') for c in checks.values())
    out = dict(ok=ok, state=str(R), home=str(CANON.parent), checks=checks)
    im = checks.get('indium_metal') or {}
    msl = im.get('msl_source_compilation') or {}
    if im.get('provisioned') and msl and not msl.get('usable'):   # lab 4 L4-0197 (ERGONOMICS-PROPOSAL #7, dogfood 4.34)
        out['warnings'] = [{'check': 'indium_metal.msl_source_compilation', 'detail': msl.get('detail'),
                            'message': 'run-time shader compilation is unavailable: apps that compile Metal shaders while running '
                                       '(React Native Skia, some games) come up ready but draw blank',
                            'next': 'sudo apt install clang-19 llvm-19 llvm-19-dev'}]
    if not ok:
        raise Fail('verify', 'selftest failed: ' + ', '.join(k for k, c in checks.items() if not c.get('ok')), next='frostline doctor --host   (each failed check names its fix)', **out)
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
    # lab 2 t175: the device profile only changes which services start early, not which of the app's pages are read
    variant = '+'.join(t for t in (variant or '').split('+') if t and t != 'lean')
    src = json.dumps([str(Path(app).resolve()) if app else 'default', rt, variant])
    return 'o' + hashlib.sha256(src.encode()).hexdigest()[:31]


def _trace_stop_sweep(ra, max_age_s=6 * 3600):
    """a tracer that died leaves its STOP / STOP.abort pair; a live one polls for at most minutes, so a pair this old is nobody's"""
    now = time.time()
    try:
        names = [n for n in os.listdir(ra) if n.startswith('.trace-') and (n.endswith('.stop') or n.endswith('.stop.abort'))]
    except OSError:
        return
    for n in names:
        try:
            if now - os.stat(ra / n).st_mtime > max_age_s:
                os.unlink(ra / n)
        except OSError:
            pass


def readahead_start(a):
    """lab 4 L4-0051/L4-0081: started before anything else in `up`. A recording launch (prewarm sets
    FROSTLINE_READAHEAD_TRACE=1) runs the first-touch tracer instead of a replay; it stops TAIL s after the supervisor
    creates the stop file at first UI. Otherwise replay the order record (two bounded readers), or the v1 working set."""
    ra = readahead_dir()
    if ra is None:
        return None
    app = getattr(a, 'app', None)
    v1, order = readahead_key(app), readahead_order_key(app, getattr(a, 'variant', None))
    fg = os.environ.get('FROSTLINE_READAHEAD_TRACE') != '1' and INSTALLED and _order_fg_record(app, getattr(a, 'variant', None))
    if fg:   # L4-0140: this launch takes the item (a recording that is discarded or fails is queued again by the next check)
        want = (str(Path(app).resolve()), getattr(a, 'variant', None) or '')
        _order_stale_edit(lambda items: [x for x in items if (x.get('app'), x.get('variant') or '') != want])
    if os.environ.get('FROSTLINE_READAHEAD_TRACE') == '1' or fg:
        # active density r2 review (#1180): one stop path per trace, not per process. The pid alone was reused by a later `up` in the
        # same process or after pid reuse, so its cleanup could clear a pending abort of an older, still polling tracer (or share the
        # marker with it); the token keeps every trace's STOP and STOP.abort its own.
        stop = ra / ('.trace-%d-%s.stop' % (os.getpid(), os.urandom(6).hex()))
        _trace_stop_sweep(ra)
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
    order = _order_replay_key(ra, app, getattr(a, 'variant', None), order)   # lab 4 L4-0134
    gen = _order_gen_last(ra, getattr(a, 'variant', None)) if os.environ.get('FROSTLINE_READAHEAD_GEN_FILTER', 'on') != 'off' else None
    # lab 4 L4-0133: no reads of another generation's cache (the generation the variant's last launch admitted)
    subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'replay-order', str(ra), order, v1] + ([gen] if gen else []),
                     stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return None


_RA_MOD = None


def _ra():
    """lab 4 L4-0133: readahead.py in process (the freshness check is a marshal load and a stat per file)"""
    global _RA_MOD
    if _RA_MOD is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location('frostline_readahead', READAHEAD_TOOL)
        _RA_MOD = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_RA_MOD)
    return _RA_MOD


def _order_gen_last(ra, variant):
    """lab 4 L4-0133: the shared-cache generation directory the last launch of this variant admitted, if it still exists"""
    try:
        key = json.loads((ra / '.gen-last.json').read_text()).get(variant or '')
    except (OSError, ValueError, AttributeError):
        return None
    d = CFG.protected / 'dyld' / str(key or '')
    if key == 'none':   # lab 4 L4-0140: the last launch ran uncached: a directory no cache file is in, so every cache range is skipped
        return str(d)
    return str(d) if key and re.fullmatch(r'[0-9a-f]{64}', key) and d.is_dir() else None


def _order_gen_note(ra, variant, key):
    """lab 4 L4-0133: remember the generation this variant's launches admit (written only when it changes)"""
    p = ra / '.gen-last.json'
    try:
        cur = json.loads(p.read_text())
    except (OSError, ValueError):
        cur = {}
    if not isinstance(cur, dict) or cur.get(variant or '') == key:
        return
    cur[variant or ''] = key
    tmp = p.with_name('.gen-last.%d.tmp' % os.getpid())
    tmp.write_text(json.dumps(cur))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def _order_stale_edit(fn):
    """lab 4 L4-0133: read-modify-write the stale-record queue (readahead/.stale.json: [{app, variant, key, why, at}]) under
    its lock; fn(items) -> new items. Returns the new items."""
    return _ra_json_edit('.stale', fn, list)


def _ra_json_edit(name, fn, kind):
    """lab 4 L4-0133 (L4-0134: any readahead/NAME.json of KIND list or dict): read-modify-write under readahead/.stale.lock"""
    ra = readahead_dir()
    if ra is None:
        return kind()
    fd = os.open(ra / '.stale.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        p = ra / (name + '.json')
        try:
            items = json.loads(p.read_text())
        except (OSError, ValueError):
            items = kind()
        new = fn(kind(items) if isinstance(items, kind) else kind())
        if new != items:
            if new:
                tmp = p.with_name('%s.%d.tmp' % (name, os.getpid()))
                tmp.write_text(json.dumps(new))
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
            else:
                try:
                    p.unlink()
                except OSError:
                    pass
        return new
    finally:
        os.close(fd)


def _order_check(s, a):
    """lab 4 L4-0133: at a ready foreground launch: is the first-touch order record this launch replayed current for the shared-
    cache generation it admitted (readahead.freshness)? A stale record goes on the queue the next `down` hands to the background
    order-record pass (it records again on the bgcache device once the host is quiet; it never holds this device's launch
    lock). Before, only a newly admitted generation started that pass, so after a key change back to a generation that already
    existed every cold launch replayed the other generation's cache until someone ran `prewarm` (MEASURED lab 4 turn 34/35)."""
    ra = readahead_dir()
    if ra is None or not INSTALLED or os.environ.get('FROSTLINE_READAHEAD_TRACE') == '1' or s.get('readahead_trace_stop'):
        return None   # L4-0140: nor in a launch that records the order itself (its record is written TAIL s after first UI)
    app, variant = getattr(a, 'app', None), getattr(a, 'variant', None) or ''
    dc = (_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}
    key = dc.get('key') if dc.get('state') == 'admitted' else None
    # lab 4 L4-0140: a launch that recorded its cache state but did not admit one ran uncached ('none'): its replay must skip
    # every cache range, and the record is judged against "no cache"
    if not key and dc.get('state'):
        key = 'none'
    if key:
        _order_gen_note(ra, variant, key)
    rp = ra / (readahead_order_key(app, variant or None) + '.order.marshal')
    out, qvariant = {}, variant
    if variant and not rp.exists() and app:   # lab 4 L4-0134: a variant without its own record
        v = _order_variant(ra, app, variant, key, s.get('prefix'))
        out['variant'] = v
        if v.get('decided') == 'same':   # it replays the default record: keep that one current
            rp, qvariant = ra / (readahead_order_key(app, None) + '.order.marshal'), ''
        elif v.get('decided') == 'own':
            _order_queue(app, variant, key, 'variant')
            return dict(out, state='missing', queued=True)
    if not rp.exists():
        # add and prewarm record it; a launch alone does not start a recording, except (lab 4 L4-0136) for an added app (STATE/apps,
        # launched by name) whose default record is missing: an `add` that kept an unchanged build, an `add --no-warm`, or a new
        # runtime base (it is in the order key) leaves none, and nothing else would record it. It goes on the background pass's
        # queue like a stale record (the default; a variant is decided against it later, L4-0134).
        base = ra / (readahead_order_key(app, None) + '.order.marshal')
        if app and not base.exists() and _is_added_app(app) and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off':
            _order_queue(app, '', key, 'missing')
            return dict(out, state='missing', queued=True)
        return dict(out, state='missing')
    f = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key)
    out.update({'state': 'stale' if f['stale'] else 'current', 'why': f['stale'], 'ident_ok': f['ident_ok'], 'check_ms': f['ms']})
    if f.get('cache'):
        out['cache'] = f['cache']
    if f['stale'] and app and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off':
        _order_queue(app, qvariant, key, f['stale'])
        out['queued'] = True
    elif not f['stale'] and app:   # L4-0140: current again (re-recorded by a foreground launch, or a prewarm): off the queue
        item = (str(Path(app).resolve()), qvariant or '')
        _order_stale_edit(lambda items: [x for x in items if (x.get('app'), x.get('variant') or '') != item])
    return out


def _order_fg_record(app, variant):
    """lab 4 L4-0140: True when this launch should record APP's order record itself: it is queued stale for the cache it maps
    ('generation' or 'cache'), so replaying it reads a cache the launch does not use. The background pass waits for a quiet host
    (20 s without a foreground session), which back-to-back cold launches never give it (lab 3 v48: 5 launches, never
    rewritten), so the next foreground launch records instead: one launch without prefetch, then the record is current.
    FROSTLINE_ORDER_FG_RECORD=off leaves it to the background pass."""
    if not app or os.environ.get('FROSTLINE_ORDER_FG_RECORD', 'on') == 'off' or os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off':
        return False
    try:
        want = (str(Path(app).resolve()), variant or '')
        return any((x.get('app'), x.get('variant') or '') == want and x.get('why') in ('generation', 'cache')
                   for x in _order_stale_edit(lambda items: items))
    except Exception:
        return False


def _is_added_app(app):
    """lab 4 L4-0136: APP is a build `add` copied into STATE/apps (not a caller's path, which may be temporary)"""
    try:
        top = H.apps_dir(CFG).resolve()   # L4-0224: or a caller's namespace folder, apps/<caller>/
        return Path(app).resolve().parent == top or Path(app).resolve().parent.parent == top
    except OSError:
        return False


def _order_queue(app, variant, key, why):
    """lab 4 L4-0133 (factored out by L4-0134): queue APP (VARIANT) for the background order-record pass"""
    if os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off':
        return
    item = {'app': str(Path(app).resolve()), 'variant': variant or '', 'key': key, 'why': why, 'at': round(time.time())}
    _order_stale_edit(lambda items: [x for x in items if (x.get('app'), x.get('variant') or '') != (item['app'], item['variant'])] + [item])


# lab 4 L4-0134: a variant launch reuses the default record unless it maps a different set (measured, per app and variant).
# Thresholds from lab 4 turn 36 (MEASURED, Wikipedia, Ice Cubes, Bluesky, warm, canon4.19): a default launch against its own
# record (the noise floor) and axlazy/axswitch miss 0.5-1.2 % with 41-53 % of the record unmapped (files read, not mapped);
# axrt (AX code before first UI) misses 5.9-12.7 %; nodyldcache misses 12.5-33.6 % with 89-91 % unmapped.
VARIANT_MISS_MAX = float(os.environ.get('FROSTLINE_VARIANT_MISS_MAX', 0.03))
VARIANT_UNMAPPED_MAX = float(os.environ.get('FROSTLINE_VARIANT_UNMAPPED_MAX', 0.75))


def _order_variant(ra, app, variant, key, prefix):
    """lab 4 L4-0134: the order-record decision for VARIANT of APP, made once per order key (app, runtime base, variant) at its
    first launch without a record of its own: the live launch's present pages against the default record (readahead.compare).
    'same': the launch maps what the default record names (L4-0132's axlazy = the default; a token that changes only the
    harness): its launches replay the default record, nothing is recorded. 'own': it maps a different set (code loaded before
    first UI, another cache): it is queued for the background pass like a stale record and gets its own record. Before, every
    variant launch (all 14 axlazy scoreboard flows) had no record at all and replayed the app-only v1 set or nothing, and
    nothing ever recorded one (MEASURED lab 4 turn 35). Undecided (no default record yet, a stale one, no live pages) is not
    stored and is asked again at the next launch."""
    own = readahead_order_key(app, variant)
    cur = (_ra_json_edit('.variants', lambda m: m, dict) or {}).get(own)
    if cur:
        return cur
    base = ra / (readahead_order_key(app, None) + '.order.marshal')
    if not base.exists() or not prefix:
        return {'decided': None, 'why': 'no default record' if prefix else 'no launch prefix'}
    f = _ra().freshness(str(base), str(CFG.protected / 'dyld'), key)
    if f['stale']:   # compared with a record of another generation every variant would look different
        _order_queue(app, '', key, f['stale'])
        return {'decided': None, 'why': 'default record stale: %s (queued)' % f['stale']}
    c = _ra().compare(str(base), prefix)
    if not c['launch_bytes']:
        return {'decided': None, 'why': 'no live launch pages'}
    same = c['miss_frac'] <= VARIANT_MISS_MAX and c['unmapped_frac'] <= VARIANT_UNMAPPED_MAX
    row = {'decided': 'same' if same else 'own', 'variant': variant, 'app': str(Path(app).resolve()), 'miss_frac': c['miss_frac'],
           'unmapped_frac': c['unmapped_frac'], 'launch_mb': round(c['launch_bytes'] / 1e6, 1), 'compare_ms': c['ms'],
           'at': round(time.time())}

    def put(m):
        m[own] = row
        return m
    _ra_json_edit('.variants', put, dict)
    return row


def _order_replay_key(ra, app, variant, order):
    """lab 4 L4-0134: the order record a launch replays: its own, or for a variant decided 'same' without one, the default's"""
    if not variant or (ra / (order + '.order.marshal')).exists():
        return order
    try:
        row = json.loads((ra / '.variants.json').read_text()).get(order) or {}
    except (OSError, ValueError, AttributeError):
        return order
    return readahead_order_key(app, None) if row.get('decided') == 'same' else order


def _order_check_spawn(s, a):
    """lab 4 L4-0134: run _order_check detached after first UI (`frostline _order-check`, nice 10; its result is RUN/order-check.json)
    instead of on `up`'s return path (L4-0133 measured 47-60 ms there; the variant comparison walks the launch's page tables).
    FROSTLINE_ORDER_CHECK=sync keeps the in-line check."""
    ra = readahead_dir()
    if ra is None or not INSTALLED or os.environ.get('FROSTLINE_READAHEAD_TRACE') == '1' or s.get('readahead_trace_stop'):
        return None
    if os.environ.get('FROSTLINE_ORDER_CHECK', 'async') == 'sync':
        return _order_check(s, a)
    res = Path(s['run']) / 'order-check.json'
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable')
    if DEVICE:
        env['FROSTLINE_DEVICE'] = DEVICE
    with open(res, 'wb') as out:
        p = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '_order-check', '--sid', s['id'],
                              '--app', str(getattr(a, 'app', None) or ''), '--variant', getattr(a, 'variant', None) or ''],
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                             close_fds=True, env=env, preexec_fn=lambda: os.nice(10))
    return {'state': 'checking', 'pid': p.pid, 'result': str(res)}


def cmd_order_check(a):
    """lab 4 L4-0134 (hidden): the detached form of _order_check for the live session SID"""
    s = read_session()
    if not s or s.get('id') != a.sid or s.get('state') != 'ready':
        return {'ok': True, 'skipped': 'session %s is no longer the live one' % a.sid}
    oc = _order_check(s, argparse.Namespace(app=a.app or None, variant=a.variant or None)) or {}
    return dict(oc, ok=True, sid=a.sid)


def _auto_names():
    """lab 4 DOGFOOD-1 #3: the names `--device auto` tries. On a shared box only the caller's own devices (bob, bob-2 ...):
    before, auto took the first free shared d1..d16, and a member's agent landed on (and left running) a device named for
    everyone. The service user and single-user boxes keep d1..d16."""
    if MULTI and CALLER:
        return USERS.own_devices(CALLER)
    return ['d%d' % n for n in range(1, DEVICE_MAX + 1)]


def _another_device_text():
    """the busy messages' "start another" hint: a named free device of the caller's own on a shared box (an agent copies the
    hint; it must never be a device of someone else's, nor `auto` on a team box)"""
    if MULTI and CALLER:
        live = {_session_device(p) for p, _ in live_sessions()}
        free = [n for n in USERS.own_devices(CALLER) if n not in live and n != DEVICE]
        return 'another device of yours with `--device %s`' % free[0] if free else 'another device of yours (all are in use)'
    return 'a free device with `--device auto`'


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


# lab 4 L4-0247: busy refusals say what is running, whose it is, since when, and what to do (they used to name lock files and
# pids: "a solo launch holds LAUNCH.lock (devices wait for it to end)", "another launch is live (mldr pid N)"). Exit code 4 and
# error "busy" are unchanged; `holders` and `next` are added to the JSON.
def _clock(t):
    return time.strftime('%H:%M', time.localtime(t)) if t else None


def _me():
    return globals().get('CALLER') or os.environ.get('SUDO_USER') or os.environ.get('USER') or ''


def _session_device(path):
    """the device a session file belongs to (None for the solo session)"""
    return path.parent.name if path.parent.parent.name == 'devices' else None


def _holder(path, x):
    """one live session for a busy message: device (None = solo), app, state, started (HH:MM), minutes up, ends by (HH:MM) and,
    on a team box, its owner (owner.json next to the session)"""
    t = x.get('t_up')
    row = {'device': _session_device(path), 'app': Path((x.get('app') or {}).get('app_name') or 'an app').stem,
           'state': x.get('state'), 'started': _clock(t), 'minutes_up': round((time.time() - t) / 60) if t else None,
           'ends_by': _clock(x.get('bound_end') or (t + x['app_seconds'] if t and x.get('app_seconds') else None))}
    try:
        o = json.loads((path.parent / 'owner.json').read_text())
        owner = (o.get('user') or o.get('owner')) if isinstance(o, dict) else None
        if owner:
            row['owner'] = owner
    except (OSError, ValueError):
        pass
    return row


def _holder_text(h):
    """'Settings (alice's, started 14:02, 12 min ago, ends by 14:25)'"""
    bits = []
    if h.get('owner'):
        bits.append('you' if h['owner'] == _me() else h['owner'] + "'s")
    if h.get('started'):
        bits.append('started %s, %s min ago' % (h['started'], h['minutes_up']))
    if h.get('ends_by'):
        bits.append('ends by %s' % h['ends_by'])
    where = '' if h.get('device') is None else 'on %s ' % h['device']
    return '%s%s%s' % (where, h['app'], ' (%s)' % ', '.join(bits) if bits else '')


def _team_admin():
    # #460 also runs before #443 has introduced these globals.
    return bool(globals().get('MULTI') and USERS.is_admin(CALLER))


def _ask(h, cmd):
    if globals().get('MULTI') and not _team_admin() and h.get('device') is None:
        return 'ask %s to end the solo session (`frostline devices` shows ownership)' % (h.get('owner') or 'an admin')
    if h.get('owner') and h['owner'] != _me() and not _team_admin():
        return 'ask %s to run `%s`' % (h['owner'], cmd)
    return 'run `%s`' % cmd


def _down_cmd(h):
    if h.get('device') is None:
        return 'frostline --solo down' if globals().get('MULTI') else 'frostline down'
    return 'frostline --device %s down' % h['device']


def _next_down(h):
    cmd = _down_cmd(h)
    action = _ask(h, cmd)
    return cmd if action.startswith('run `') else action


def _same_up_on_device():
    """this command again, on a free device"""
    import shlex
    return 'frostline --device auto ' + ' '.join(shlex.quote(x) for x in sys.argv[1:])


def _proc_launch(pid):
    """(session file, session) whose launch a stray mldr/DisplayHost belongs to (its __mldr_vchroot names the session's prefix),
    else (None, None)"""
    try:
        with open('/proc/%s/environ' % pid, 'rb') as fh:
            env = fh.read().split(b'\0')
    except OSError:
        return None, None
    roots = {e[len(b'__mldr_vchroot='):].decode(errors='replace') for e in env if e.startswith(b'__mldr_vchroot=')}
    for path in session_files():
        try:
            x = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if x.get('prefix') and x['prefix'] in roots:
            return path, x
    return None, None


def busy_if_devices():
    """L4-0247: a solo launch refused because device sessions are live: list them and point at --device auto"""
    devs = [_holder(p, x) for p, x in live_sessions() if _session_device(p) not in (None, BG_DEVICE)]
    if devs:
        listed = '; '.join(_holder_text(h) for h in devs[:4]) + ('; and %d more' % (len(devs) - 4) if len(devs) > 4 else '')
        raise Fail('busy', '%d device session%s %s running on this box: %s. A solo launch needs the whole box, so it waits for '
                   'them to end. Start yours on a device instead (`--device auto`), or end them first (%s).' % (
                       len(devs), '' if len(devs) == 1 else 's', 'is' if len(devs) == 1 else 'are', listed,
                       '; '.join(_ask(h, _down_cmd(h)) for h in devs[:4])),
                   holders=devs, why='Devices share the box; a solo launch runs alone.', next=_same_up_on_device())


def _proc_started(pid):
    """a process's start time (epoch s) from /proc/<pid>/stat field 22 and the boot time"""
    try:
        with open('/proc/%s/stat' % pid) as fh:
            st = fh.read().rsplit(')', 1)[1].split()
        with open('/proc/stat') as fh:
            btime = next(int(l.split()[1]) for l in fh if l.startswith('btime '))
        return btime + int(st[19]) / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def busy_another_launch(name, pid):
    """L4-0247: the solo path found an mldr/DisplayHost process that is not the background build: say whose launch it is"""
    busy_if_devices()
    path, x = _proc_launch(pid)
    try:
        import pwd
        user = pwd.getpwuid(os.stat('/proc/%s' % pid).st_uid).pw_name
    except (OSError, KeyError):
        user = None
    since = _clock(_proc_started(pid))
    if path is not None:
        h = _holder(path, x)
        cmd = _down_cmd(h)
        raise Fail('busy', 'A launch that did not shut down cleanly is still running (%s %s, its %s process %s pid %s). '
                   'Clean it up: %s, then try again.' % (
                       'device ' + h['device'] if h['device'] else 'the solo session', x.get('id'), name, 'is', pid, _ask(h, cmd)),
                   holders=[h], pid=int(pid), why='Its processes outlived the session; down reaps them.', next=_next_down(h))
    raise Fail('busy', 'Another launch is running on this box that this Frostline does not know about (%s pid %s%s%s). It may '
               'belong to another install or to lab work. See what it is with `ps -o pid,user,lstart,args -p %s`; when it has '
               'ended, try again.' % (name, pid, ', user ' + user if user else '', ', since ' + since if since else '', pid),
               pid=int(pid), user=user, why='A solo launch runs alone on the box.', next='ps -o pid,user,lstart,args -p %s' % pid)


def busy_solo_holds_box():
    """L4-0247: a device `up` while the solo session holds the box (the host LAUNCH.lock exclusive)"""
    solo = [(p, x) for p, x in live_sessions() if _session_device(p) is None]
    if solo:
        h = _holder(*solo[0])
        raise Fail('busy', 'A solo session of %s is using the whole box; devices can start once it ends. Wait for it, or %s '
                   'and try again.' % (_holder_text(h), _ask(h, _down_cmd(h))),
                   holders=[h], why='A solo session runs alone; devices share the box only with each other.',
                   next=_next_down(h))
    hint = 'frostline status'
    if globals().get('MULTI'):
        hint = ('frostline --solo status' if _team_admin() else
                'ask an admin to check the solo session (`frostline devices` shows ownership)')
    raise Fail('busy', 'A solo launch is starting or stopping and is using the whole box; devices can start once it ends. '
               'Try again in a minute. Next: %s.' % hint, why='A solo session runs alone on the box.', next=hint)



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


DEVICE_RAM_GB = 1.5   # lab 4 L4-0245: MEASURED t81 ~1.0-1.1 GB per idle Settings device; 1.5 leaves room for a heavier app (INFERRED)
RAM_RESERVE_GB = 1.0


def _mem_available_gb():
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) / 1048576
    except (OSError, ValueError, IndexError):
        pass
    return None


def device_budget():
    """lab 4 L4-0245: how many devices this box takes. CPU: FROSTLINE_MAX_DEVICES, else 5 per 8 allowed CPUs (MEASURED lab 4 t81,
    8 CPUs / 31 GiB: 5 Settings devices all ready in 12-26 s; fps per device drops from the 4th as blocks shrink to 2 CPUs).
    RAM: MemAvailable must keep DEVICE_RAM_GB for the new device plus RAM_RESERVE_GB."""
    ncpu = len(host_cpus())
    env = os.environ.get('FROSTLINE_MAX_DEVICES', '')
    limit = int(env) if env.isdigit() and int(env) > 0 else max(1, ncpu * 5 // 8)
    return {'cpus': ncpu, 'max_devices': limit, 'max_from': 'FROSTLINE_MAX_DEVICES' if env.isdigit() and int(env) > 0 else 'cpus',
            'ram_needed_gb': DEVICE_RAM_GB + RAM_RESERVE_GB, 'mem_available_gb': _mem_available_gb()}


def _holders():
    """live user devices (not the internal background ones): device, app, state, since, owner (team boxes: owner.json)"""
    out = []
    for path, x in _sessions_reserving():
        d = x.get('device')
        if not d or d == DEVICE or d in (BG_DEVICE, LS_DEVICE):
            continue
        row = _holder(path, x)
        row['device'] = d
        row['up_for_min'] = round((time.time() - x.get('t_up', time.time())) / 60, 1)
        if x.get('exec_host'):
            row['exec_host'] = True
        if x.get('standby') and not (x['standby'] or {}).get('claimed_at'):
            row['pool'] = True   # lab 3 v197: a free standby: the host's memory, evicted before a real up is refused
        out.append(row)
    return sorted(out, key=lambda r: r['device'])


def _capacity_why(b, held):
    if len(held) >= b['max_devices']:
        return 'this box takes %d devices (%s) and %d are up' % (b['max_devices'], '%d CPUs' % b['cpus'] if b['max_from'] == 'cpus'
                                                                   else 'FROSTLINE_MAX_DEVICES', len(held))
    if b['mem_available_gb'] is not None and b['mem_available_gb'] < b['ram_needed_gb']:
        return 'only %.1f GB of memory is free; a device needs about %.1f GB' % (b['mem_available_gb'], b['ram_needed_gb'])
    return None


def capacity_check(evict=True):
    """lab 4 L4-0245: refuse a new device at once when the box is full (CPU budget or free RAM), naming who holds which device
    and how to free one, instead of starting a device that then starves (t80: a 4th device that never reached home in 300 s).
    lab 3 v197: free warm-pool standbys yield first (EVICT; a standby's own boot never evicts another)."""
    if not DEVICE or DEVICE in (BG_DEVICE, LS_DEVICE):
        return None
    b = device_budget()
    held = _holders()
    why = _capacity_why(b, held)
    if why is not None and evict and any(h.get('pool') for h in held):
        evicted = _pool_evict_for_capacity(why)   # the standbys yield themselves (their own supervisors); none is stopped here
        if evicted:
            b, held = device_budget(), _holders()
            why = _capacity_why(b, held)
            b['pool_yielded'] = evicted   # lab 3 v198 (REVIEW-1266 P1-1/P3): how many, never whose
    if why is None:
        return b
    held = [h for h in held if not h.get('pool')]   # a standby is the host's: never "ask bob to free a device" for one
    mine = [h['device'] for h in held if h.get('owner') in (None, _me())]
    nxt = [_next_down(h) for h in held if h['device'] in mine][:1]
    others = [h for h in held if h['device'] not in mine]
    if others:
        why += '; ask %s to free a device' % ', '.join(sorted({h.get('owner') or h['device'] for h in others}))
    nxt.append('frostline devices   (who holds what)')
    # lab 4 L4-0254 (4.36 review): `next` is one actionable command, as in every other refusal (human output printed the
    # list's Python repr); the alternatives go in next_options
    raise Fail('full', 'the box is full: ' + why, budget=b, holders=held, next=nxt[0], next_options=nxt)


def allocate_cpus(want, slots):
    """lab 4 L4-0099: this device's CPU budget. Called with devices/CPUS.lock held. Returns (cpus or None, record)."""
    host = host_cpus()
    if want == 'all':
        return None, {'mode': 'all', 'cpus': cpu_text(host), 'host': cpu_text(host)}
    if want and re.fullmatch(r'[0-9]{1,3}', want) and not re.fullmatch(r'[0-9]{1,4}(-[0-9]{1,4})?(,[0-9]{1,4}(-[0-9]{1,4})?)+', want) \
            and os.environ.get('FROSTLINE_CPUS_COUNT', '1') != '0':
        # lab 3 v131: `--cpus N` = N dedicated CPUs, chosen once and never re-split (a motion or timing review needs the same
        # budget every run; `auto` blocks shrink and move as devices come and go, and a solo run's default depends on the
        # caller's environment). The highest-numbered CPUs no other device holds (CPU 0/1 serve the host first). Refused when
        # N CPUs are not free. A plain number is a count; a single CPU is still `--cpus 3-3`. FROSTLINE_CPUS_COUNT=0: old parse.
        n = int(want)
        if n < 1 or n > len(host):
            raise Fail('usage', '--cpus %d: this host allows %d CPUs (%s)' % (n, len(host), cpu_text(host)))
        live = [(path, x) for path, x in sorted(_reserving_paths(), key=lambda px: px[1].get('t_up', 0))
                if x.get('device') and x.get('device') != DEVICE and x.get('cpus')]
        auto = [(path, x) for path, x in live if (x.get('cpu_budget') or {}).get('mode') == 'auto']
        fixed = {c for _, x in live if (x.get('cpu_budget') or {}).get('mode') != 'auto' for c in x['cpus']}
        free = [c for c in host if c not in fixed]
        # auto devices give way (they are re-split anyway); fixed budgets (a list or another count) are never taken
        need_rest = 1 if auto else 0
        if n + need_rest > len(free):
            raise Fail('full', '--cpus %d: only %d CPUs are free of fixed budgets (%s; fixed: %s)%s' % (
                n, len(free), cpu_text(free) or '-', cpu_text(fixed) or '-', '; live auto devices keep at least one' if auto else ''),
                next='frostline devices   (who holds what)')
        cpus = sorted(free[-n:])
        rest = [c for c in free if c not in cpus]
        moved = {}
        if auto:
            blocks = cpu_blocks(rest, len(auto))
            for k, (path, x) in enumerate(auto):
                b = blocks[k % len(blocks)]
                if sorted(x['cpus']) != b:
                    moved[x.get('device')] = repin_device(path, x, b, len(auto))
        return cpus, {'mode': 'count', 'count': n, 'cpus': cpu_text(cpus), 'pool_cpus': n, 'host': cpu_text(host), 'moved': moved}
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
        # L4-0245: the block that keeps most of this device's CPUs (it shrinks in place rather than moving to new CPUs)
        b = min(free, key=lambda b: (-len(set(b) & set(x['cpus'])),) + by_use(b)); free.remove(b)
        moved[x.get('device')] = repin_device(path, x, b, n)
    held = lambda b: sum(1 for x in others if set(x['cpus']) & set(b))
    pick = min(free, key=by_use) if free else min(blocks, key=lambda b: (held(b),) + by_use(b))   # more devices than blocks
    return pick, {'mode': 'auto', 'cpus': cpu_text(pick), 'pool_cpus': len(pick), 'host': cpu_text(host), 'slots': n,
                  'blocks': [cpu_text(b) for b in blocks], 'kept': keep, 'moved': moved,
                  'others': {x.get('device'): cpu_text(x['cpus']) for x in others}, 'shared_with_fixed': len(fixed & set(pick))}


_CPU_ENV = ('FROSTLINE_CPUS', 'FROSTLINE_RESERVED_CPUS', 'FROSTLINE_RESERVE_ON_8', 'FROSTLINE_DEVICE_SLOTS', 'FROSTLINE_CPU_LIST')


def app_cpus_stated(s, run=None):
    """lab 3 v131: the CPUs this launch's app, DisplayHost and daemons run on, and why. A solo `up` without --cpus printed
    cpu_budget null while the runner picked its own list from the caller's environment and affinity (2-7 or 4-7 on an
    8-CPU box, depending on FROSTLINE_RESERVE_ON_8; capped without workloop-gate-handoff), so two runs could differ without
    saying so. Read from the runner's own record (result.json cpu_list) when it exists; written to RUN/cpu-budget.json."""
    b = s.get('cpu_budget') or {}
    mode = b.get('mode') or 'runner-default'
    cpus = None
    app_run = s.get('app_run')
    try:
        if app_run and (Path(app_run) / 'result.json').is_file():
            cpus = (json.loads((Path(app_run) / 'result.json').read_text()).get('cpu_list') or {}).get('cpus')
    except (OSError, ValueError):
        cpus = None
    cpus = cpus or b.get('cpus') or (cpu_text(s['cpus']) if s.get('cpus') else None)
    count = None
    if cpus:
        count = sum(int(y) - int(x) + 1 for x, _, y in (p.partition('-') if '-' in p else (p, '', p) for p in str(cpus).split(',') if p))
    how = {'count': 'a fixed count of dedicated CPUs (--cpus N); never re-split',
           'list': 'a fixed CPU list (--cpus LIST); never re-split',
           'all': 'every host CPU (--cpus all); shared with everything else',
           'share': 'shared CPUs; pools sized to the fair share (--cpus share)',
           'auto': 'a fair block of the host CPUs (--cpus auto); re-split and moved when devices come and go',
           'runner-default': 'the runner default: the unreserved CPUs of this process (FROSTLINE_RESERVE_ON_8, FROSTLINE_CPUS, '
                             'FROSTLINE_RESERVED_CPUS and the caller\'s affinity decide); pass --cpus N for a stated budget'}[mode]
    out = {'cpus': cpus, 'count': count, 'mode': mode, 'how': how, 'stable': mode in ('count', 'list'),
           'env': {k: os.environ[k] for k in _CPU_ENV if os.environ.get(k)}}
    if run:
        with contextlib.suppress(OSError):
            (Path(run) / 'cpu-budget.json').write_text(json.dumps(out, indent=1) + '\n')
    return out


def _reserving_paths():
    return _sessions_reserving()


def repin_device(path, x, cpus, n):
    """lab 4 L4-0099: move a live auto device to a new block: every process of its systemd app unit (app, darlingserver,
    DisplayHost, daemons) and every thread (taskset -a), then its session. Called with devices/CPUS.lock held. canon4.15:
    the apps' active CPU count follows (D110: darlingserver's host_info reads its own affinity) and DisplayHost's raster
    pool resizes to it within a second (P203). Limit (INFERRED, documented): a later `relaunch` of that device starts the
    new app on its launch-time CPU list."""
    out = {'from': cpu_text(x['cpus']), 'to': cpu_text(cpus), 'pids': 0, 'failed': 0}
    pids, err = _device_pids(x)
    if err:
        out['error'] = err   # canon4.20: no unit yet (the device is still starting); its supervisor follows the new list (_repin_follow)
    for pid in pids:
        try:   # L4-0245: root's helpers under the supervisor (sudo stallsnap/sigtrace) are not moved (they were "failed: 2")
            if os.stat('/proc/%d' % pid).st_uid != os.getuid():
                out['skipped'] = out.get('skipped', 0) + 1
                continue
        except OSError:
            continue
        r = subprocess.run(['taskset', '-a', '-c', '-p', cpu_text(cpus), str(pid)], capture_output=True, text=True, timeout=10)
        out['pids'] += 1
        out['failed'] += 1 if r.returncode else 0
    try:
        with session_lock(path):   # L4-0245: the device's supervisor rewrites this file too (update()); no lost write either way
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


@contextlib.contextmanager
def session_lock(path):
    """lab 4 L4-0245: an exclusive lock for a read-modify-write of a session file (PATH + '.lock'), shared by the device's own
    supervisor (update) and another device's `up` re-pinning it (repin_device)"""
    fd = os.open(str(path) + '.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _device_pids(x):
    """(pids, error): every process of a device's systemd app unit (its unit name from RUN/run/launch.stdout) and its
    supervisor with every descendant (run.sh, monitor, launch.py, the runner)"""
    err = None
    try:
        u = re.search(r'"unit": "([^"]+)"', (Path(x['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
        cg = subprocess.run(['systemctl', '--user', 'show', u, '-p', 'ControlGroup', '--value'], capture_output=True, text=True,
                            timeout=10).stdout.strip()
        pids = [int(v) for v in (Path('/sys/fs/cgroup' + cg) / 'cgroup.procs').read_text().split()] if cg else []
    except (OSError, AttributeError, KeyError, ValueError, subprocess.TimeoutExpired) as e:
        err = repr(e)[:200]
        pids = []
    return pids + _descendants(x.get('supervisor_pid')), err


def frame_rate_status(s, frames_dir=None):
    """lane active-density r3: {'hz', 'mode', 'text', ...}: the supervisor's decision (session) and, while the device runs, the rate
    DisplayHost actually uses (display.present + 128)"""
    import frostline_rate as RATE
    fr = dict(s.get('frame_rate') or {'hz': RATE.FAST, 'mode': 'fixed' if s.get('frame_rate_mode') == 'fixed' else 'adaptive'})
    eff = RATE.read_effective(frames_dir) if frames_dir else None
    if eff is not None:
        fr['display_hz'] = eff['hz']
        fr['display_changes'] = eff['changes']
    hz = fr.get('display_hz', fr.get('hz', RATE.FAST))
    if fr.get('mode') == 'fixed' or fr.get('state') == 'off':
        fr['text'] = '%d Hz (fixed%s)' % (hz, ': ' + fr['why'] if fr.get('why') else '')
    elif hz == RATE.SLOW:
        fr['text'] = '30 Hz (adaptive: CPU pressure %s)' % fr.get('pressure', '?')
    else:
        fr['text'] = '%d Hz (adaptive)' % hz
    return fr


def _unit_cgroup(x):
    """lane active-density r3: the cgroup directory of a device's systemd app unit, or None until the unit exists"""
    try:
        u = re.search(r'"unit": "([^"]+)"', (Path(x['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
        cg = subprocess.run(['systemctl', '--user', 'show', u, '-p', 'ControlGroup', '--value'], capture_output=True, text=True,
                            timeout=10).stdout.strip()
    except (OSError, AttributeError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None
    d = Path('/sys/fs/cgroup' + cg) if cg else None
    return d if d is not None and (d / 'cpu.pressure').is_file() else None


def _start_rate_controller(s, update):
    """lane active-density r3: the device's adaptive frame rate controller, a thread of
    this supervisor (frostline_rate.py), or None when it is off for this device (the reason goes to the session for `status`)"""
    import frostline_rate as RATE
    off = RATE.why_off(s)
    if off is not None:
        update(frame_rate={'hz': RATE.FAST, 'mode': 'fixed', 'state': 'off', 'why': off})
        return None
    ctl = RATE.Controller(s['id'], STATE, lambda: s.get('frames'), lambda: _unit_cgroup(s), lambda st: update(frame_rate=st))
    ctl.start()
    return ctl


REPIN_FOLLOW_S = 600   # canon4.20 goal 3: how long after a move a device's supervisor keeps its late processes on the new list


_FOLLOW = {}


def _repin_follow(sid, state=_FOLLOW):
    """canon4.20 goal 3: a device moved to a new block by another device's `up` (repin_device) before its own processes existed
    kept its launch-time CPUs: run.sh, launch.py and the runner start later with the old FROSTLINE_CPU_LIST and the supervisor's
    old affinity, and the runner pins the app unit to that list (MEASURED canon4.19 VM r6v10: d1 Ice Cubes stayed on 0-3 after
    d2's `up` moved it, d2's Bluesky on an overlapping block stalled 223 s after observer-installed; repin_device had found no
    unit). Called from the supervisor loop every 2 s: while the session was moved in the last REPIN_FOLLOW_S, every process of
    the device whose affinity differs from the session's list is moved too (taskset -a: all threads), from launch to down."""
    if time.time() < state.get('t', 0):
        return
    state['t'] = time.time() + 2
    try:
        st = os.stat(SESSION)
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    if sig is not None and sig == state.get('session_sig') and not state.get('active'):
        return
    cur = read_session() or {}
    state['session_sig'] = sig
    moved = (cur.get('cpu_budget') or {}).get('moved_at')
    if cur.get('id') != sid or not cur.get('cpus') or not moved or time.time() - moved > REPIN_FOLLOW_S:
        state['active'] = False
        return
    state['active'] = True
    want = set(cur['cpus'])
    pids, _ = _device_pids(cur)
    n = 0
    for pid in pids:
        try:
            if set(os.sched_getaffinity(pid)) == want:
                continue
        except OSError:
            continue
        r = subprocess.run(['taskset', '-a', '-c', '-p', cpu_text(cur['cpus']), str(pid)], capture_output=True, text=True, timeout=10)
        n += 0 if r.returncode else 1
    if n:
        state['followed'] = state.get('followed', 0) + n
        print('%s repin-follow: %d processes to %s (%d so far)' % (time.strftime('%H:%M:%S'), n, cpu_text(cur['cpus']),
                                                                   state['followed']), flush=True)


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
        if s.get('boot_id') and _boot_id() and s['boot_id'] != _boot_id():
            continue
        if supervisor_alive(s) or (not s.get('supervisor_pid') and time.time() - s.get('t_up', 0) < 600):
            out.append((p, s))
    return out


def _unique_sid():
    base = time.strftime('agent-%Y%m%dT%H%M%S', time.gmtime()) + '-%09d' % (time.time_ns() % 1000000000) + ('-' + DEVICE if DEVICE else '')   # L4-0097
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
    if 'prewarm-start' in ph and 'prewarm-done' not in ph:   # lab 5 r19: Metro builds the app's bundle before the app starts
        try:
            pw = json.loads((run / 'run' / 'metro-prewarm.json').read_text())
        except (OSError, ValueError):
            pw = {}
        if pw.get('modules_total'):
            return 'Metro is building the JavaScript bundle (%s of %s modules)' % (pw.get('modules_done'), pw['modules_total'])
        return 'Asking Metro for the app manifest' if pw.get('state') == 'manifest' else 'Metro is building the JavaScript bundle'
    if b'mldr' in names or b'DisplayHost' in names:
        return 'Starting the app'
    if b'darlingserver' in names:
        return 'Starting iOS'
    if 'launch-start' in ph:
        return 'Preparing the runtime'
    return 'Checking the kit'


UP_QUIET_S, UP_EVERY_S = 15.0, 10.0


def up_progress(s, run, now=None):
    """DOGFOOD-2 (run-1 21): where a launch is, for `status` and for up's stderr line: {'phase', 'elapsed_s', 'note'?}"""
    now = now or time.time()
    out = {'phase': _up_phase(s, run), 'elapsed_s': round(now - (s.get('t_up') or T_START), 1)}
    if out['elapsed_s'] >= UP_QUIET_S:
        out['note'] = ('longer than a usual launch: the first launch after an install or update prepares files once '
                       '(about a minute); later launches reuse them')
    return out


def up_progress_line(s, run, last, now=None, stream=None):
    """without a live terminal a launch is silent for UP_QUIET_S, then says where it is every UP_EVERY_S on stderr (the
    JSON result on stdout is untouched; --quiet turns it off). -> the time of the last line"""
    now = now or time.time()
    if now - T_START < UP_QUIET_S or now - last < UP_EVERY_S:
        return last
    pr = up_progress(s, run, now)
    print('frostline up: %s, %d s so far%s' % (pr['phase'].lower(), now - T_START,
                                              ' (%s)' % pr['note'] if pr.get('note') and not last else ''),
          file=stream or sys.stderr, flush=True)
    return now


APP_DATA = R / 'appdata'   # canon4.25 goal 1: <state>/appdata/<device>/<bundle id>/home (+ meta.json)
BUNDLE_ID_RE = r'[0-9A-Za-z][0-9A-Za-z._-]{0,254}'


def app_data_device(device='__current__'):
    """canon4.25 goal 1: the device whose data an `up` uses: the name given with --device, else 'default' (a solo launch and
    --device auto share it, so an app finds its data again whichever free slot it got). lab 4 L4-0224: in multi-user mode a
    caller's --device auto (and numbered slots) use the caller's own data, not the shared 'default'.
    On a team box the key is the account ('@' is never in a device name or an account name), and, for any device other than
    the account's own default one, the account and the device: '@bob' for bob's default device (what was saved before devices
    had data of their own stays there), '@bob@bob-2' for bob's second device. One member can run the same app on several
    devices at once, each with its own data; two sessions on ONE device's data are still refused (app_data_holder)."""
    named = DEVICE if device == '__current__' else device   # r13: `up --from DEVICE` asks for the key of another device of the caller
    if MULTI:   # lab 4 L4-0228 (#438 review H4): keyed on the account, whatever --device says
        owner = USERS.read_owner(AGENT_ROOT / 'devices' / named) if named and device == '__current__' else None
        # only an admin's --force reaches another member's device, and then acts on that member's data
        who = owner if owner and OWNER_FORCE and USERS.is_admin(CALLER) else CALLER
        if not named or named == USERS.default_device(who):
            return '@' + who
        return '@%s@%s' % (who, named)
    if device != '__current__':
        return device or 'default'
    return _DEV_ARG if _DEV_ARG and _DEV_ARG != 'auto' else 'default'


def _snapshot_member_dir():
    """the caller's own snapshots; nothing here names another account"""
    return APP_DATA.parent / 'appdata-snapshots' / ('@' + CALLER if MULTI else 'local')


def _snapshot_path(name):
    if not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z-]{0,63}', name):
        raise Fail('usage', 'snapshot names use 1 to 64 ASCII letters, digits or hyphens and start with a letter or digit')
    return _snapshot_member_dir() / name


def _snapshot_source(name):
    source = _snapshot_path(name)
    try:
        bundle = json.loads((source / 'meta.json').read_text())['snapshot_bundle']
    except FileNotFoundError:
        if not source.exists():
            return None, None
        raise Fail('internal', 'snapshot %s has no receipt' % name) from None
    except (OSError, ValueError, TypeError, KeyError):
        raise Fail('internal', 'snapshot %s has an invalid receipt' % name) from None
    if not isinstance(bundle, str) or app_data_store(bundle) is None:
        raise Fail('internal', 'snapshot %s has an invalid bundle ID' % name)
    return source, bundle


SNAPSHOT_MAX_COUNT, SNAPSHOT_MAX_MIB = 16, 8192   # per account (per local user without accounts): how many, and their saved bytes in all


def _snapshot_quota():
    """-> (count, MiB). FROSTLINE_SNAPSHOT_MAX_COUNT and FROSTLINE_SNAPSHOT_MAX_MIB (the service's environment) raise or lower them.
    A snapshot is a full logical copy: a reflink shares blocks only until either side is written, and a non-reflink filesystem
    copies every byte, so the quota counts bytes as saved, not blocks."""
    def read(name, default):
        try:
            value = int(os.environ.get(name) or default)
        except ValueError:
            return default
        return value if value > 0 else default
    return read('FROSTLINE_SNAPSHOT_MAX_COUNT', SNAPSHOT_MAX_COUNT), read('FROSTLINE_SNAPSHOT_MAX_MIB', SNAPSHOT_MAX_MIB)


def _snapshot_rows(member_dir):
    """the caller's snapshots: [{name, bundle_id, bytes, files, saved_at, clone_mode}], by name (hidden stages are not snapshots)"""
    rows = []
    try:
        names = sorted(n for n in os.listdir(member_dir) if not n.startswith('.'))
    except OSError:
        return rows
    for name in names:
        path = member_dir / name
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            meta = json.loads((path / 'meta.json').read_text())
            meta = meta if isinstance(meta, dict) else {}
        except (OSError, ValueError):
            meta = {}
        rows.append({'name': name, 'bundle_id': meta.get('snapshot_bundle'), 'bytes': int(meta.get('bytes') or 0),
                     'files': int(meta.get('files') or 0), 'saved_at': meta.get('forked_at'), 'clone_mode': meta.get('clone_mode'),
                     **({} if meta.get('snapshot_bundle') else {'problem': 'no receipt'})})
    return rows


def _clone_app_data(src, dst, limit_mib, *, snapshot_bundle=None, limit_flag='--from-limit-mib', quota_bytes=None, replace=False):
    """Clone one saved home. QUOTA_BYTES (snapshot save): what is left of the member's snapshot quota; the clone stops there."""
    import appdata
    limit = (int(limit_mib) if limit_mib else 2048) << 20   # 0 or absent: the default, as before snapshots
    quota_hit = quota_bytes is not None and quota_bytes < limit
    if quota_hit:
        limit = quota_bytes
    try:
        return appdata.fork(src, dst, limit, snapshot_bundle=snapshot_bundle, replace=replace)
    except appdata.ForkError as error:
        kinds = {'exists': 'usage', 'too-big': 'usage', 'not-found': 'not-found'}
        extra = error.extra
        if error.kind == 'too-big' and quota_hit:
            count, mib = _snapshot_quota()
            raise Fail('full', 'this snapshot would go over your snapshot quota (%d MiB of saved data in total)' % mib,
                       next='frostline snapshot list   (what you hold), then frostline snapshot rm NAME', **extra) from None
        if error.kind == 'too-big':
            extra = dict(extra, next='retry with %s N (the data is at least %d bytes)' % (limit_flag, extra['bytes']))
        raise Fail(kinds.get(error.kind, 'internal'), error.message, **extra) from None


def _saved_app_data_in_use(store):
    return any((o.get('app_data') or {}).get('store') == str(store) for _, o in live_sessions())


def app_data_fork(source, store, bundle_id, limit_mib=None):
    """Seed an empty store from the caller's named snapshot or stopped device."""
    snapshot, snapshot_bundle = _snapshot_source(source)
    if snapshot is not None:
        if snapshot_bundle != bundle_id:
            raise Fail('usage', 'snapshot %s belongs to %s, not %s' % (source, snapshot_bundle, bundle_id))
        return dict(_clone_app_data(snapshot, store, limit_mib), snapshot=source)
    if problem := USERS.device_name_error(source, allow_auto=False):
        raise Fail('usage', '--from: ' + problem)
    if source == DEVICE:
        raise Fail('usage', '--from names this device: it needs another device of yours')
    src = app_data_store(bundle_id, app_data_device(source))
    if not any((src / name).is_dir() for name in ('home', 'home.old')):
        raise Fail('not-found', 'device %s has no saved data for %s to copy' % (source, bundle_id),
                   next='frostline --device %s up APP   (log in there first, then down), or leave out --from' % source)
    if _saved_app_data_in_use(src):
        raise Fail('busy', 'device %s is running %s: its data is saved when it ends, so a copy now would miss the login in progress' % (source, bundle_id),
                   next='frostline --device %s down   (then this up again)' % source)
    if (store / 'home').is_dir() or (store / 'home.old').is_dir():
        raise Fail('usage', 'device %s already has saved data for %s: --from never overwrites it' % (DEVICE or 'default', bundle_id),
                   next='frostline data clear %s   (on this device, then this up again), or leave out --from' % bundle_id)
    return dict(_clone_app_data(src, store, limit_mib), device=source)


def _snapshot_app_target(name):
    _, bundle = _snapshot_source(name)
    if bundle is None:
        raise Fail('usage', 'give the app to launch with --from DEVICE, or name a saved snapshot')
    candidates = [app['name'] for app in H.list_apps(CFG) if app['bundle_id'] == bundle
                  and (not MULTI or app.get('owner') == CALLER or app.get('shared'))]
    if len(candidates) != 1:
        raise Fail('usage', 'pass the app for snapshot %s explicitly (bundle ID %s)' % (name, bundle))
    return candidates[0]


def _snapshot_listing(member_dir):
    rows = _snapshot_rows(member_dir)
    count, mib = _snapshot_quota()
    used = sum(r['bytes'] for r in rows)
    return {'ok': True, 'action': 'list', 'snapshots': rows, 'count': len(rows), 'bytes': used,
            'quota': {'max_count': count, 'max_mib': mib, 'used_count': len(rows), 'used_mib': round(used / (1 << 20), 1)},
            'next': 'frostline snapshot rm NAME   (frees one)' if rows else 'frostline snapshot save NAME APP   (after frostline down)'}


def cmd_app_data_snapshot(a):
    """save / restore / list / rm named app-data snapshots. Snapshots belong to the caller (appdata-snapshots/@CALLER/NAME):
    list and rm only ever see the caller's own. A save refuses to replace one unless --force, and stops at the caller's
    quota (SNAPSHOT_MAX_COUNT snapshots, SNAPSHOT_MAX_MIB MiB of saved data in all; _snapshot_quota)."""
    import appdata
    if a.action == 'list':
        return _snapshot_listing(_snapshot_member_dir())
    snapshot = _snapshot_path(a.snapshot_name)
    if a.action == 'rm':
        if _snapshot_source(a.snapshot_name)[0] is None:
            raise Fail('not-found', 'no snapshot called %s' % a.snapshot_name, next='frostline snapshot list')
        try:
            appdata.remove_store(snapshot)
        except (appdata.ForkError, OSError) as error:
            raise Fail('internal', 'could not remove snapshot %s: %s' % (a.snapshot_name, getattr(error, 'message', error))) from None
        return dict(_snapshot_listing(snapshot.parent), action='rm', removed=a.snapshot_name)
    if a.action == 'save':
        hit = _resolve_caller_app(a, a.snapshot_app)
        bundle = (H.app_info(hit) or {}).get('bundle_id') if hit else a.snapshot_app
        store = app_data_store(bundle)
        if store is None:
            raise Fail('usage', 'give an added app name or a valid bundle ID')
        if _saved_app_data_in_use(store):
            raise Fail('busy', 'stop the app before saving its data snapshot', next='frostline down')
        member = snapshot.parent
        member.mkdir(mode=0o700, parents=True, exist_ok=True)
        with appdata.store_lock(member / '_quota'):   # one account's saves count and publish one at a time
            rows = _snapshot_rows(member)
            exists = any(r['name'] == a.snapshot_name for r in rows)
            if exists and not getattr(a, 'force', False):
                raise Fail('usage', 'snapshot %s already exists' % a.snapshot_name,
                           next='frostline snapshot save %s %s --force   (replaces it), or frostline snapshot rm %s' % (a.snapshot_name, a.snapshot_app, a.snapshot_name))
            others = [r for r in rows if r['name'] != a.snapshot_name]
            max_count, max_mib = _snapshot_quota()
            left = (max_mib << 20) - sum(r['bytes'] for r in others)
            if len(others) >= max_count or left <= 0:
                raise Fail('full', 'you hold %d snapshots (%.0f MiB): the quota is %d snapshots and %d MiB of saved data'
                           % (len(others), sum(r['bytes'] for r in others) / (1 << 20), max_count, max_mib),
                           next='frostline snapshot list   (what you hold), then frostline snapshot rm NAME')
            result = _clone_app_data(store, snapshot, a.limit_mib, snapshot_bundle=bundle, limit_flag='--limit-mib',
                                     quota_bytes=left, replace=exists)
        result = dict(result, replaced=exists)
    else:
        _, bundle = _snapshot_source(a.snapshot_name)
        if bundle is None:
            raise Fail('not-found', 'no snapshot called %s' % a.snapshot_name, next='frostline snapshot list')
        store = app_data_store(bundle)
        LAUNCH_LOCK.parent.mkdir(parents=True, exist_ok=True)
        with open(LAUNCH_LOCK, 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fail('busy', 'the target device is in use', next='frostline down') from None
            if _saved_app_data_in_use(store):
                raise Fail('busy', 'the target app data is in use', next='frostline down')
            result = _clone_app_data(snapshot, store, a.limit_mib, limit_flag='--limit-mib')
    return dict(result, ok=True, action=a.action, snapshot=a.snapshot_name, bundle_id=bundle, device=app_data_device())


def app_data_busy_next(other):
    """DOGFOOD-2 #14: what to do when another session holds this app's saved data. On a team box the data is the caller's own
    whatever --device says, so "--device NAME" (which the caller may have passed already) does not help there"""
    down = 'frostline down' if other == 'solo' else 'frostline --device %s down' % other
    if MULTI:
        alt = next((n for n in USERS.own_devices(CALLER) if n != other), None) if CALLER else None
        return ('end that session first (%s); each of your devices has its own saved app data, so the same app can run on %s. '
                'To run a second copy on this device anyway, add --ephemeral (starts with empty data and saves nothing)'
                % (down, 'another device of yours (frostline --device %s up ...)' % alt if alt else 'another device of yours'))
    if _DEV_ARG and _DEV_ARG != 'auto':
        return 'end that session first (%s), or pass a --device name other than %s (each name has its own data)' % (down, _DEV_ARG)
    return 'end that session first (%s), or give this one its own data with --device NAME' % down


def app_data_store(bundle_id, device=None):
    if not re.fullmatch(BUNDLE_ID_RE, bundle_id or '') or '..' in bundle_id:
        return None
    return APP_DATA / (device or app_data_device()) / bundle_id


KEYCHAIN_REL = Path('Library/Keychains')   # canon4.33 L4-0184: the simulator keychain (simctl keeps it across a reinstall)
SYSTEM_GROUP_CONTAINER = 'group.com.apple.FileProvider.LocalStorage'   # the system File Provider, recreated fresh every launch


def _home_group_ids(home):
    """The app's own application-groups identifiers, from its home's group-container directory (the app's real group
    containers; the system File Provider container and any class-directory symlink are not app-group state)."""
    try:
        gc = home / 'Library/Group Containers'
        if not gc.is_dir():
            return set()
        return {g.name for g in gc.iterdir() if g.name.startswith('group.') and g.name != SYSTEM_GROUP_CONTAINER and g.is_dir() and not g.is_symlink()}
    except OSError:
        return set()


def _shared_group_ids(store):
    """Group ids this app's saved home uses that another app on the same device also stored: deleting them would touch
    another installed app's shared container. Frostline keeps each app's group containers under its own home, so this only
    matches when two apps on the device declare the same application-groups id (canon4.33 L4-0184)."""
    home = store / 'home'
    mine = _home_group_ids(home)
    if not mine:
        return set()
    device = store.parent
    if device is None or not device.is_dir():
        return set()
    shared = set()
    try:
        others = [o for o in device.iterdir() if o.is_dir() and not o.name.startswith('.') and o.name != store.name]
    except OSError:
        others = []
    for other in others:
        shared |= mine & _home_group_ids(other / 'home')
    return shared


def _clear_keychain(a):
    """canon4.35: --clear-state removes the keychain by default, as 4.34's clear did (its whole store); --keep-keychain keeps it
    (the Mac simulator keeps the keychain across a reinstall). MEASURED canon4.35 PR gate #341: with L4-0184's keep-by-default,
    Ice Cubes and T3 Code kept their accounts across --clear-state (keychain) and their login flows failed 2/2."""
    return not bool(getattr(a, 'keep_keychain', False))


def app_data_clear(store, keychain=True, force=False):
    """Wipe one app's saved data on one device (up/relaunch --clear-state, `frostline data clear`). Moved aside first, so a
    launch never sees half a tree. canon4.33 L4-0184: like `simctl uninstall` + install on a Mac, this resets the data
    container, the app-group containers, Library/Preferences (group.* suites included), cookies and HTTP storage, caches and
    tmp. canon4.35: the keychain goes too unless keychain=False (--keep-keychain: the Mac simulator keeps the keychain across
    a reinstall). A group container another installed app on this device also uses is kept (with a warning) unless --force."""
    store = Path(store)
    if not store.exists():
        return {'cleared': False, 'why': 'no saved data', 'store': str(store)}
    home = store / 'home'
    out = {'cleared': True, 'store': str(store), 'keychain': 'removed' if keychain else 'kept'}
    shared = _shared_group_ids(store)
    keep = []   # relative Path entries moved out of the aside home and back into a fresh home (they survive the clear)
    if not keychain and (home / KEYCHAIN_REL).is_dir():
        keep.append(KEYCHAIN_REL)
    if shared:
        if not force:
            for gid in sorted(shared):
                rel = Path('Library/Group Containers') / gid
                if (home / rel).exists():
                    keep.append(rel)
            out['shared'] = {'kept': sorted(str(rel) for rel in keep if str(rel).startswith('Library/Group Containers')),
                             'groups': sorted(shared),
                             'why': 'another installed app on this device also uses this group; pass --force to delete it'}
        else:
            out['shared'] = {'deleted': sorted(shared)}
    aside = store.with_name('.%s.clear-%d' % (store.name, os.getpid()))
    import appdata
    with appdata.store_lock(store):   # canon4.36 (lab 2 t104): never under a save in progress, and the kept entries back before one
        os.rename(store, aside)
        try:
            if keep:   # canon4.33 L4-0184: a fresh home, then the kept entries moved back (the keychain and any shared group container)
                store.mkdir(mode=0o700)
                for rel in keep:
                    src = aside / 'home' / rel
                    if os.path.lexists(src):
                        dst = store / 'home' / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(src), str(dst))
                out['kept'] = sorted(str(rel) for rel in keep)
            shutil.rmtree(aside, ignore_errors=True)
        except OSError:
            shutil.rmtree(aside, ignore_errors=True)
    return out


def app_data_info(store):
    try:
        meta = json.loads((store / 'meta.json').read_text())
    except (OSError, ValueError):
        meta = {}
    return {'store': str(store), 'saved': (store / 'home').is_dir(), 'saved_at': meta.get('saved_at'),
            'files': meta.get('files'), 'bytes': meta.get('bytes')}


EXEC_HOST_BOUND_S = 86400   # canon4.25 goal 6: the exec-host device's hard cap (24 h); --idle ends it sooner
EXEC_ACTIVITY = 'exec-activity'   # canon4.25 goal 6: frostline exec touches STATE/exec-activity at each tool's start and end


class _SecretRef(str):
    """canon4.26 goal 2: a --secret-arg NAME in the ordered app-argument list (the value is looked up in --secrets)"""


class _OrderedArg(argparse.Action):
    """--app-arg VALUE and --secret-arg NAME share one ordered list"""
    def __call__(self, parser, ns, values, option_string=None):
        cur = list(getattr(ns, self.dest, None) or [])
        cur.append(_SecretRef(values) if option_string == '--secret-arg' else values)
        setattr(ns, self.dest, cur)


SECRETS_DIR = R / 'secrets'   # canon4.26 goal 2: one 0600 file per launch, read once and deleted by the runner


def _launch_secrets(a, sid):
    """canon4.26 goal 2: --secret-env VAR=NAME / --secret-arg NAME from --secrets (a JSON object; - = stdin). Writes the values
    for the runner to a 0600 file; returns (path, what the session may keep: names only). Values are never printed."""
    args_all = list(getattr(a, 'app_arg', None) or [])
    if any(CU.app_arg_exposes_url(value) for value in args_all if not isinstance(value, _SecretRef)):
        raise Fail('usage', CU.APP_ARG_URL_ERROR, next='frostline help up')
    sec_env = list(getattr(a, 'secret_env', None) or [])
    refs = [x for x in args_all if isinstance(x, _SecretRef)]
    if not refs and not sec_env:
        if getattr(a, 'secrets', None):
            raise Fail('usage', '--secrets needs --secret-env VAR=NAME or --secret-arg NAME')
        return None, None
    if not getattr(a, 'secrets', None):
        raise Fail('usage', '--secret-env / --secret-arg need --secrets FILE (a JSON object of name -> value; - = stdin)')
    try:
        raw = sys.stdin.read() if a.secrets == '-' else Path(a.secrets).expanduser().read_text()
        table = json.loads(raw)
    except (OSError, ValueError) as error:
        raise Fail('usage', 'cannot read --secrets as a JSON object (%s)' % type(error).__name__)
    if not isinstance(table, dict):
        raise Fail('usage', '--secrets must be a JSON object of name -> value')

    def value(name):
        v = table.get(name)
        if v is None and '.' in name:   # fixture style "fixture.key" also matches {"fixture": {"key": ...}}
            head, _, rest = name.partition('.')
            v = (table.get(head) or {}).get(rest) if isinstance(table.get(head), dict) else None
        if not isinstance(v, (str, int, float)) or isinstance(v, bool):
            raise Fail('usage', 'no secret named %r in --secrets' % name)
        return str(v)
    body = {'env': {}, 'args': None, 'redact': {}}
    for spec in sec_env:
        var, eq, name = spec.partition('=')
        if not eq or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', var) or not name:
            raise Fail('usage', '--secret-env takes VAR=NAME (got %r)' % var)
        body['env'][var] = value(name)
        body['redact'][name] = body['env'][var]
    if refs:
        body['args'] = [value(x) if isinstance(x, _SecretRef) else str(x) for x in args_all]
        for x in refs:
            body['redact'][str(x)] = value(x)
    SECRETS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    for old in SECRETS_DIR.glob('*.json'):   # a launch that never reached its runner: gone after 10 min (down drops its own at once)
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > 600:
                old.unlink()
    path = SECRETS_DIR / ('%s.json' % sid)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(body, f)
    return path, {'env': sorted(body['env']), 'args': [str(x) for x in refs], 'file': str(path)}


def _drop_launch_secrets(s):
    p = ((s or {}).get('secrets') or {}).get('file')
    if p:
        with contextlib.suppress(OSError):
            os.unlink(p)


def _run_up_preparation(argv, deadline, limit=None, **kwargs):
    """C152: stale cleanup and kit verification share the caller's host budget."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Fail('timeout', 'launch preparation exhausted the host timeout')
    try:
        return subprocess.run(argv, timeout=min(remaining, limit) if limit is not None else remaining, **kwargs)
    except subprocess.TimeoutExpired:
        raise Fail('timeout', 'launch preparation exhausted the host timeout',
                   preparation=Path(argv[2]).name if len(argv) > 2 else Path(argv[0]).name)


def _launch_lock(fd, mode, timeout=30):
    """L4-0160: allow a finishing background build to release its lock, with a hard bound."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(.1, remaining))


DEFAULT_UP_TIMEOUT = CU.DEFAULT_UP_TIMEOUT
DEFAULT_UI_TIMEOUT = CU.DEFAULT_UI_TIMEOUT
up_readiness_budget = CU.up_readiness_budget

_LANG_RE = r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}'
_LOCALE_RE = r'[A-Za-z]{2,3}(_[A-Za-z0-9]{2,8}){0,3}'


_PROFILES = ('warm', 'lean')


def _profile_variant(a):
    """lab 2 t175: --profile warm|lean, or FROSTLINE_DEVICE_PROFILE when the flag is absent, = the variant token `lean` (warm adds
    none). The default is warm: the keyboard, the document picker's extension and sharingd start after the first screen.
    lean leaves them to their first use (about 330-400 MiB less per idle device, a first keyboard, picker or share sheet 0.9-3 s
    slower; ALPHA-KNOWN-ISSUES.md has the measurements). The profile is in `status` ('profile') and the session's variant."""
    asked = getattr(a, 'profile', None)
    if asked is None:
        env = (os.environ.get('FROSTLINE_DEVICE_PROFILE') or '').strip().lower()
        if env and env not in _PROFILES:
            raise Fail('usage', 'FROSTLINE_DEVICE_PROFILE wants one of %s (got %r)' % (', '.join(_PROFILES), env))
        asked = env or None
    toks = [t for t in (a.variant or '').split('+') if t]
    if asked == 'warm' and 'lean' in toks:
        raise Fail('usage', '--profile warm conflicts with the variant token lean')
    if asked == 'lean' and 'lean' not in toks:
        a.variant = '+'.join(toks + ['lean'])


def _locale_variant(a):
    """lab 4 t92: --language LANG / --locale LOCALE = the device's language and region format (launch.py tokens lang.<LANG>,
    locale.<LOCALE>; written to the device's global domain, as Settings > Language & Region does on the Mac simulator).
    Without them the device keeps what it has; a device that has none gets a new simulator device's en-US / en_US."""
    lang, loc = getattr(a, 'language', None), getattr(a, 'locale', None)
    if not (lang or loc):
        return
    if lang and not re.fullmatch(_LANG_RE, lang):
        raise Fail('usage', '--language wants a language ID such as en-US, fr-FR, zh-Hans or ja')
    if loc and not re.fullmatch(_LOCALE_RE, loc):
        raise Fail('usage', '--locale wants a locale ID such as en_US, de_DE or fr_CA')
    if re.search(r'(^|\+)(lang|locale)\.', a.variant or ''):
        raise Fail('usage', 'give the language once (--language/--locale or a lang./locale. variant token)')
    a.variant = '+'.join(x for x in (a.variant, 'lang.' + lang if lang else '', 'locale.' + loc if loc else '') if x)


def _device_type_variant(a):
    """device-sizes step 1: --device-type NAME -> launch.py token devicetype.<id>; returns the profile summary for session.json."""
    dt = getattr(a, 'device_type', None)
    if dt:
        if re.search(r'(^|\+)devicetype\.', a.variant or ''):
            raise Fail('usage', 'give the device type once (--device-type or a devicetype. variant token)')
        try:
            prof = DEV.resolve_type(dt, _devices_dir())
        except ValueError as e:
            raise Fail('usage', str(e), next='frostline devices types') from None
        a.variant = '+'.join(x for x in (a.variant, 'devicetype.' + prof['id']) if x)
        return DEV.profile_summary(prof, scale=getattr(a, 'scale', None))
    m = re.search(r'(?:^|\+)devicetype\.([a-z0-9][a-z0-9-]{1,40})(?:$|\+)', a.variant or '')
    if m:
        try:
            prof = DEV.resolve_type(m.group(1), _devices_dir())
            return DEV.profile_summary(prof, scale=getattr(a, 'scale', None))
        except ValueError as e:
            raise Fail('usage', str(e), next='frostline devices types') from None
    try:
        prof = DEV.resolve_type(DEV.DEFAULT_ID, _devices_dir())
        return DEV.profile_summary(prof, scale=getattr(a, 'scale', None))
    except ValueError:
        return None


_TZ_RE = r'[A-Za-z0-9_-]{1,32}(/[A-Za-z0-9_-]{1,32}){0,2}'
_TZ_DB = Path('/usr/share/zoneinfo')
_TZ_UTC = {'UTC', 'UCT', 'GMT', 'Zulu', 'Universal', 'Greenwich', 'GMT0', 'Etc/UTC', 'Etc/UCT', 'Etc/GMT', 'Etc/Zulu', 'Etc/Universal',
           'Etc/Greenwich', 'Etc/GMT0'}


def _tz_known(name):
    """a time zone name this host's zone database has (a compiled zone file, not a directory or a table)"""
    if not name or not re.fullmatch(_TZ_RE, name):
        return False
    try:
        with open(_TZ_DB / name, 'rb') as f:
            return f.read(4) == b'TZif'
    except OSError:
        return False


def host_timezone(env=None):
    """The zone a new device takes when --timezone is not given: the caller's TZ (sudo keeps it), else this host's zone
    (/etc/localtime, /etc/timezone), else None (the device stays on UTC). Only names of the host's zone database count."""
    env = os.environ if env is None else env
    names = [(env.get('TZ') or '').lstrip(':')]
    try:
        link = os.readlink('/etc/localtime')
        names.append(link.split('zoneinfo/', 1)[1] if 'zoneinfo/' in link else '')
    except OSError:
        pass
    try:
        names.append(Path('/etc/timezone').read_text().strip())
    except (OSError, UnicodeDecodeError):
        pass
    for n in names:
        if n and (n in _TZ_UTC or _tz_known(n)):
            return n
    return None


def _timezone_variant(a):
    """lab 5 r11: --timezone NAME = the device's time zone (launch.py token tz.<NAME with . for />; run.py gives the device
    /etc/localtime and the zone database, which is where an Apple simulator device reads its Mac's zone). Without the flag the
    device follows the caller's TZ, else the host's zone, as a simulator follows its Mac. UTC needs no token: a device without
    zone files is on UTC, so launches on a UTC host are unchanged."""
    name = getattr(a, 'timezone', None)
    if re.search(r'(^|\+)tz\.', a.variant or ''):
        if name:
            raise Fail('usage', 'give the time zone once (--timezone or a tz. variant token)')
        return
    if name is not None:
        if name not in _TZ_UTC and not _tz_known(name):
            raise Fail('usage', '--timezone wants a time zone name such as America/New_York, Europe/Paris or UTC%s' % (
                '' if _TZ_DB.is_dir() else ' (this host has no zone database at %s: install tzdata)' % _TZ_DB))
    else:
        name = host_timezone()
    if not name or name in _TZ_UTC:
        return
    a.variant = '+'.join(x for x in (a.variant, 'tz.' + name.replace('/', '.')) if x)


devmenu_default_args, devmenu_launch_args = H.devmenu_default_args, H.devmenu_launch_args


def _checked_member_app_path(a, path):
    if not MULTI or USERS.is_admin(CALLER) or path == getattr(a, '_flow_app_selection', None):
        return path
    resolved = str(Path(path).expanduser().resolve())
    if resolved != getattr(a, '_member_app_snapshot', None):
        try:
            USERS.member_may_read(CALLER, resolved)
        except USERS.StageError as error:
            raise Fail('permission', error.strerror, next='run Frostline from your account to stage the app') from None
    return resolved


def _resolve_caller_app(a, name):
    if IN_RUN:
        return H.resolve_registry_app(CFG, name)
    if MULTI and not USERS.is_admin(CALLER):
        return H.resolve_app(CFG, name, check_path=lambda path: _checked_member_app_path(a, path))
    return H.resolve_app(CFG, name)


# Pass the current CLI state and operations to the warm-pool module.
_warm_cli = WP.CLI(lambda: dict(
    AGENT_ROOT=AGENT_ROOT, APPS=APPS, BG_DEVICE=BG_DEVICE, CALLER=CALLER, CANON=CANON, CFG=CFG,
    DEFAULT_UI_TIMEOUT=DEFAULT_UI_TIMEOUT, DEFAULT_UP_TIMEOUT=DEFAULT_UP_TIMEOUT, DEVICE=DEVICE,
    DEVICE_MAX=DEVICE_MAX, DEVICE_RAM_GB=DEVICE_RAM_GB, Fail=Fail, H=H, LS_DEVICE=LS_DEVICE, MULTI=MULTI, R=R,
    RAM_RESERVE_GB=RAM_RESERVE_GB, RECIPE=RECIPE, RELAUNCH_MIN_REMAINING_S=RELAUNCH_MIN_REMAINING_S, STATE=STATE,
    USERS=USERS, _boot_id=_boot_id, _capacity_why=_capacity_why, _checked_member_app_path=_checked_member_app_path,
    _claim_bound_check=_claim_bound_check, _clear_keychain=_clear_keychain,
    _device_trust_roots=_device_trust_roots, _holders=_holders, _launch_lock=_launch_lock,
    _launch_module=_launch_module, _learned_all=_learned_all, _mem_available_gb=_mem_available_gb,
    _member_view=_member_view, _pool_cancel_request=_pool_cancel_request,
    _pool_cgroup_headroom_gb=_pool_cgroup_headroom_gb, _pool_discard=_pool_discard, _pool_epoch=_pool_epoch,
    _pool_lock=_pool_lock, _pool_memory=_pool_memory, _pool_psi_some10=_pool_psi_some10,
    _pool_reclaim_path=_pool_reclaim_path, _pool_refill_decision=_pool_refill_decision,
    _pool_refill_eligible=_pool_refill_eligible, _pool_request_path=_pool_request_path,
    _pool_should_yield=_pool_should_yield, _pool_staged_app=_pool_staged_app, _pool_standbys=_pool_standbys,
    _pool_wait_standby=_pool_wait_standby, _pool_withdraw=_pool_withdraw, _proc_start_wall=_proc_start_wall,
    _process_age_s=_process_age_s, _resolve_caller_app=_resolve_caller_app, _session_bound_end=_session_bound_end,
    _session_device=_session_device, _standby_decisions=_standby_decisions, _standby_expire=_standby_expire,
    _standby_idle_s=_standby_idle_s, _standby_lock=_standby_lock, _standby_refusal=_standby_refusal,
    _standby_rules_key=_standby_rules_key, _standby_stop=_standby_stop, _up_warm=_up_warm,
    _warm_app_settings_why=_warm_app_settings_why, _warm_env_settings=_warm_env_settings, _warm_given=_warm_given,
    _warm_kit_id=_warm_kit_id, _warm_mismatch=_warm_mismatch, _warm_trust_digest=_warm_trust_digest,
    app_data_clear=app_data_clear, app_data_device=app_data_device, app_data_holder=app_data_holder,
    app_data_store=app_data_store, launch_up=_launch_up, control_dir=control_dir, control_write=control_write,
    device_budget=device_budget, down_mismatch=down_mismatch, host_timezone=host_timezone, killrun=killrun,
    launch_controller_done=launch_controller_done, live_sessions=live_sessions, own_app_run=own_app_run,
    parser=parser, phases=phases, read_session=read_session, reap_leftovers=reap_leftovers, stage_app=stage_app,
    stop_by_brief=stop_by_brief, stop_run=stop_run, supervisor_alive=supervisor_alive,
    warm_pool_config=warm_pool_config, warm_pool_file_read=warm_pool_file_read, write_session=write_session,
))
_claim_bound_check = _warm_partial(WP._claim_bound_check, _warm_cli)
_claim_ui_deadline = _warm_partial(WP._claim_ui_deadline, _warm_cli)
_device_trust_roots = _warm_partial(WP._device_trust_roots, _warm_cli)
_member_view = _warm_partial(WP._member_view, _warm_cli)
_pool_cancel_request = _warm_partial(WP._pool_cancel_request, _warm_cli)
_pool_cgroup_headroom_gb = _warm_partial(WP._pool_cgroup_headroom_gb, _warm_cli)
_pool_discard = _warm_partial(WP._pool_discard, _warm_cli)
_pool_down_cancel = _warm_partial(WP._pool_down_cancel, _warm_cli)
_pool_epoch = _warm_partial(WP._pool_epoch, _warm_cli)
_pool_evict_for_capacity = _warm_partial(WP._pool_evict_for_capacity, _warm_cli)
_pool_lock = _warm_partial(WP._pool_lock, _warm_cli)
_pool_memory = _warm_partial(WP._pool_memory, _warm_cli)
_pool_psi_some10 = _warm_partial(WP._pool_psi_some10, _warm_cli)
_pool_reclaim_path = _warm_partial(WP._pool_reclaim_path, _warm_cli)
_pool_refill = _warm_partial(WP._pool_refill, _warm_cli)
_pool_refill_decision = _warm_partial(WP._pool_refill_decision, _warm_cli)
_pool_refill_eligible = _warm_partial(WP._pool_refill_eligible, _warm_cli)
_pool_request_path = _warm_partial(WP._pool_request_path, _warm_cli)
_pool_request_refill = _warm_partial(WP._pool_request_refill, _warm_cli)
_pool_should_yield = _warm_partial(WP._pool_should_yield, _warm_cli)
_pool_staged_app = _warm_partial(WP._pool_staged_app, _warm_cli)
_pool_standbys = _warm_partial(WP._pool_standbys, _warm_cli)
_pool_up = _warm_partial(WP._pool_up, _warm_cli)
_pool_wait_standby = _warm_partial(WP._pool_wait_standby, _warm_cli)
_pool_withdraw = _warm_partial(WP._pool_withdraw, _warm_cli)
_pool_withdraw_all = _warm_partial(WP._pool_withdraw_all, _warm_cli)
_proc_start_wall = _warm_partial(WP._proc_start_wall, _warm_cli)
_process_age_s = _warm_partial(WP._process_age_s, _warm_cli)
_session_bound_end = _warm_partial(WP._session_bound_end, _warm_cli)
_standby_decisions = _warm_partial(WP._standby_decisions, _warm_cli)
_standby_expire = _warm_partial(WP._standby_expire, _warm_cli)
_standby_idle_s = _warm_partial(WP._standby_idle_s, _warm_cli)
_standby_lock = _warm_partial(WP._standby_lock, _warm_cli)
_standby_profile_decisions = _warm_partial(WP._standby_profile_decisions, _warm_cli)
_standby_refusal = _warm_partial(WP._standby_refusal, _warm_cli)
_standby_rules_key = _warm_partial(WP._standby_rules_key, _warm_cli)
_standby_stop = _warm_partial(WP._standby_stop, _warm_cli)
_standby_variant_refused = _warm_partial(WP._standby_variant_refused, _warm_cli)
_supervise_standby = _warm_partial(WP._supervise_standby, _warm_cli)
_up_warm = _warm_partial(WP._up_warm, _warm_cli)
_visible_holders = _warm_partial(WP._visible_holders, _warm_cli)
_warm_app_settings_why = _warm_partial(WP._warm_app_settings_why, _warm_cli)
_warm_env_settings = _warm_partial(WP._warm_env_settings, _warm_cli)
_warm_given = _warm_partial(WP._warm_given, _warm_cli)
_warm_kit_id = _warm_partial(WP._warm_kit_id, _warm_cli)
_warm_mismatch = _warm_partial(WP._warm_mismatch, _warm_cli)
_warm_pool_args = _warm_partial(WP._warm_pool_args, _warm_cli)
_warm_trust_digest = _warm_partial(WP._warm_trust_digest, _warm_cli)
warm_pool_config = _warm_partial(WP.warm_pool_config, _warm_cli)
warm_pool_file_read = _warm_partial(WP.warm_pool_file_read, _warm_cli)


def _launch_up(a):
    return UP_EFFECTS.execute(a, CommandHost(globals(), entry_file=__file__))


def up_poll_verdict(s, sid, supervisor_running):
    """L4-0250: what one poll of `up` means. 'stop' ends the wait; 'orphan_reads' / 'foreign_reads' are transient reads to
    ignore while the supervisor this up started (its Popen) still runs; 'wait' keeps polling.
    - orphaned: read_session()'s liveness rule missed a supervisor that is in fact running (the build stream's 1 in 3,541).
    - foreign: the file holds another session's record."""
    if supervisor_running and s.get('id') not in (None, sid):
        return 'foreign_reads'
    if supervisor_running and s.get('orphaned'):
        return 'orphan_reads'
    if s.get('state') in ('ready', 'failed', 'ended') or (s.get('state') == 'standby' and s.get('standby')):   # lab 3 v193
        return 'stop'
    if not supervisor_running and s.get('state') != 'ready':
        return 'stop'
    return 'wait'


def supervisor_merge(sid, s, kw):
    """L4-0250: the supervisor's session update. It merges into the file as written (never read_session()'s orphan view), and
    only while the file is still this session's: a supervisor that outlives its session must not overwrite the next one's.
    Returns True when it wrote."""
    with session_lock(SESSION):
        cur = read_session_raw()
        if cur is None or cur.get('id') != sid:
            s.update(kw)
            return False
        cur.update(kw)
        _write_session(cur)
        s.update(cur)
        return True


def early_exit_loader_line(s):
    """tooling r8: (dyld's complaint, what to do) from the stderr of the app this session launched, or (None, None). The
    Bitwarden case: `up` said only "app exited before first UI"; "code signature invalid" was in logs --native."""
    try:
        run = Path(s['app_run']) if s.get('app_run') else own_app_run(s)
        if run is None:
            return None, None
        with open(run / 'stderr.log', 'rb') as f:
            text = f.read(4 << 20).decode('utf-8', 'replace')   # the loader speaks first: the head of the log is enough
        return ERR.loader_line(text)
    except (OSError, KeyError, TypeError):
        return None, None


def launch_failed_reason(s, proc, run):
    """L4-0250: every launch-failed says why. The supervisor's reason when it wrote one; else read_session()'s orphan verdict;
    else what the CLI can see (the supervisor's exit status, the session state) and where to look."""
    if s.get('reason'):
        return s['reason']
    rc = proc.poll() if proc is not None else None
    if s.get('orphaned'):
        why = s.get('why') or 'supervisor not running'
        return '%s (session was %s%s); see %s' % (why, s.get('previous_state') or 'starting',
                                                 '' if rc is None else ', supervisor exit status %s' % rc, Path(run) / 'supervisor.log')
    return 'session %s with no reason recorded%s; see %s' % (s.get('state') or 'unknown', '' if rc is None else
                                                             ' (supervisor exit status %s)' % rc, Path(run) / 'supervisor.log')


def _run_created(p):
    """canon4.11: a runner directory's creation time from its name (YYYYMMDDTHHMMSSZ-xxxx). The old mtime >= start - 5 s window
    picked the previous launch's directory once teardown became fast (it is still written during its own down), so
    `frostline test` parsed the wrong log and reported a stall (MEASURED: KsApi 0 tests, app_run = the previous app)."""
    import calendar
    try:
        return calendar.timegm(time.strptime(p.name[:16], '%Y%m%dT%H%M%SZ'))
    except ValueError:
        return p.stat().st_mtime


def launch_controller(run):
    """The controller named by this launch's own stdout."""
    try:
        m = re.search(r'"controller": "([^"]+)"', (Path(run) / 'run/launch.stdout').read_text(errors='replace'))
        return Path(m.group(1)) if m else None
    except (OSError, TypeError):
        return None


def own_app_run(s):
    """lab 4 L4-0097: this session's native app run (run/launch.stdout names the controller, whose app.stdout names the
    run), or None. With concurrent devices "the newest run since t_up" may be another device's."""
    ctl = launch_controller(s.get('run'))
    if ctl is None:
        return None
    try:
        p = Path((ctl / 'app.stdout').read_text(errors='replace').splitlines()[0].strip())
        return p if p.is_dir() else None
    except (OSError, IndexError):
        return None


def _app_run_since(t0):
    try:
        cands = [p for p in (R / 'demoapp-launch/r').iterdir() if p.is_dir() and _run_created(p) >= t0 - 2 and (p / 'stderr.log').exists()]
    except OSError:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def _unreadable_below(path, limit=200000):
    """lab 3 v58: the first file or directory at or below PATH this user cannot read (or enter), else None"""
    p = Path(path)
    if not os.access(p, os.R_OK):
        return None   # the caller's own check names it
    if not p.is_dir():
        return None
    n = 0
    for r, ds, fs in os.walk(p, onerror=lambda e: None):
        for x in ds + fs:
            q = os.path.join(r, x)
            n += 1
            if n > limit:
                return None
            if os.path.islink(q):
                continue
            if not os.access(q, os.R_OK) or (os.path.isdir(q) and not os.access(q, os.X_OK)):
                return '%s is not readable' % q
    return None


def _tool_session(s):
    """an exec-host device (build tools) or a test device: sessions a person's plain `up` should not have to wait for. Only a
    device counts: a solo session (no device) holds the host exclusively, so no device can start beside it."""
    dev = s.get('device') or ''
    return bool(dev) and bool(s.get('exec_host') or s.get('xct') or re.fullmatch(r't[0-9]+', dev))


def _up_free_device():
    """canon4.35.1 (root): a plain `up` (no --device) while only tool devices (exec-host, tests) are live takes the first
    free device instead of failing busy (the solo session needs the whole host: LAUNCH.lock exclusive, which every device
    holds shared). The background shared-cache device does not count (a solo up already runs beside it). The result's
    `device` names the device for the next commands."""
    if _DEV_ARG or DEVICE:
        return False
    live = [x for _, x in live_sessions() if (x.get('device') or '') != BG_DEVICE]
    return bool(live) and all(_tool_session(x) for x in live)


def _test_device():
    """lab 3 v58 (L3-0321): a hosted `frostline test` with no --device runs on a device of its own (the first free tN) when any
    other session is live (an exec-host device, another app): it was refused ("busy: Preferences is already running")."""
    if _DEV_ARG:
        return None
    if not live_sessions():
        return None
    base = AGENT_ROOT / 'devices'
    for n in range(1, DEVICE_MAX + 1):
        name = 't%d' % n
        try:
            s = json.loads((base / name / 'session.json').read_text())
        except (OSError, ValueError):
            s = None
        if s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
            continue
        set_device(name)
        os.environ['FROSTLINE_DEVICE'] = name
        return name
    raise Fail('busy', 'All %d test devices are in use by other test runs. Wait for one to finish (`frostline devices`), then try '
               'again.' % DEVICE_MAX, next='frostline devices   (which test runs are live)')   # L4-0247


def cmd_test(a):
    return LIFECYCLE.run_test(a, CommandHost(globals(), entry_file=__file__))


def _test_session_plan(a, ft, xr, cfg, skip, note):
    """lab 2 C173: None (one session, relaunches as before) or the session plan of --max-tests-per-session."""
    want = getattr(a, 'max_tests_per_session', None)
    if not want:
        return None
    auto = want == 'auto'
    if not auto and not (want.isdigit() and int(want) > 0):
        raise Fail('usage', '--max-tests-per-session wants a positive number or auto')
    try:
        lt = ft.list_tests(xr, getattr(a, 'target_name', None))
    except Exception as e:
        raise Fail('usage', '--max-tests-per-session needs the static test list: %s' % e)
    tests, swift_testing = lt.get('selected') or [], bool(lt.get('swift_testing'))
    if not tests:
        if swift_testing:   # lab 2 t64: a Swift Testing-only bundle runs as one session (its tests cannot be selected, below)
            note('sessions: the bundle lists no XCTest cases (Swift Testing only): one session')
            return None
        raise Fail('usage', '--max-tests-per-session: the bundle lists no tests')
    n = 7 if auto else int(want)
    plan = {'tests': tests, 'n': 'auto' if auto else n, 'size': n, 'auto': auto, 'measured': [], 'dropped': [],
            'bound_s': a.minutes * 60 - 30, 'limit': len(tests),
            # lab 2 t64: Swift Testing @Test functions are not in the static list and this runtime's test selection does not
            # reach Swift Testing (MEASURED tests round 9: its skip ids are ignored), so they are not split: they run in whichever
            # sessions the host runs them. Reported in summary sessions.swift_testing_not_split.
            'swift_testing': swift_testing}
    note('sessions: %d tests, %s per session (bound %d s)%s' % (len(tests), plan['n'], plan['bound_s'],
                                                               '; Swift Testing tests are not split' if swift_testing else ''))
    return plan


def _test_id_key(x):
    """C173: a test identifier without its module: the run logs and the skip list name Swift classes Module.Class
    (WikipediaUITests.ArticleControlsUITests/testX, MEASURED), the bundle's static list Class/method"""
    c, _, m = x.partition('/')
    return c.rsplit('.', 1)[-1] + ('/' + m if m else '')


def _test_session_chunk(plan, skip, note):
    """C173: the next session's tests: not started, not dropped, not in a skipped class; auto sizing from the measured time."""
    done = {_test_id_key(l) for l in skip.read_text().splitlines() if l} | {_test_id_key(x) for x in plan['dropped']}
    left = [x for x in plan['tests'] if _test_id_key(x) not in done and _test_id_key(x.split('/', 1)[0]) not in done]
    if plan['auto'] and plan['measured']:
        ran = sum(k for k, _ in plan['measured'])
        secs = sum(s for k, s in plan['measured'] if k)
        if ran:
            per = secs / ran   # wall seconds per started test, the session's start-up included (conservative)
            plan['size'] = max(1, min(2 * plan['size'], int(0.75 * plan['bound_s'] / per)))
    chunk = left[:plan['size']]
    if chunk:
        note('session: %d of %d remaining tests' % (len(chunk), len(left)))
    return chunk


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
            if rest.startswith('bundle-ok '):
                out.setdefault('bundle-success', []).append(float(t))
            elif '.bundle' in rest and 'role=' not in rest:
                if rest.startswith('http-start GET') and 'bundle_req_n' not in out:
                    out.setdefault('bundle-requests', []).append(float(t))
                elif rest.startswith('http GET'):
                    out.setdefault('bundle-sent', []).append(float(t))
                    out.setdefault('bundle-notes', []).append(rest.rsplit(' down=', 1)[-1][:90])
            elif rest.startswith('http GET / ') or rest.startswith('http-start GET / '):
                out.setdefault('manifest', []).append(float(t))
    except OSError:
        pass
    return out


def metro_front(s):
    if s.get('front'):
        return s['front']
    try:
        front = json.loads((Path(s['run']) / 'run' / 'metro-front.json').read_text())
        port = front.get('port')
        return front if type(port) is int and 1 <= port <= 65535 else None
    except (AttributeError, KeyError, OSError, ValueError):
        return None


def boot_breakdown(s, home_wall):
    run_dir = Path(s['run']) / 'run'
    ph, tl, fr = phases(run_dir), timeline(run_dir, app_executable(s)), front_times(run_dir)
    t0 = s['t_up']

    def rel(x):
        return round(x - t0, 2) if x else None
    reqs, sent = fr.get('bundle-requests', []), fr.get('bundle-sent', [])
    launch = ph.get('launch-start')
    app_req = next((t for t in reqs if launch and t >= launch), None)
    app_sent = next((t for t in sent if app_req and t >= app_req), None)
    b = {'t0': 'frostline up', 'dns_build_start': rel(ph.get('dns-build-start')), 'dns_build_done': rel(ph.get('dns-build-done')),
         'precheck_done': rel(ph.get('precheck-done')), 'launch_start': rel(ph.get('launch-start')),
         'darlingserver': rel(tl.get('darlingserver')), 'app_stderr_open': rel(tl.get('stderr-open')),
         'app_bundle_request': rel(app_req), 'app_bundle_sent': rel(app_sent),
         'evaluate_js': rel(tl.get('marker:evaluateJavaScript')), 'first_ui': rel(tl.get('first-ui-frame')),
         'home_ready': rel(home_wall), 'bundle_ok': rel(next((t for t in fr.get('bundle-success', []) if app_req and t >= app_req), None)), 'bundle_transport': (fr.get('bundle-notes') or [None, None])[1:2] or None}
    # lab 2 wave 1 (H11): how far the app got: the mldr process of the app (dyld starts), the P75 observer milestones
    # (observer-installed = dyld loaded the images and runs initializers; main-runloop = main() reached the run loop;
    # did-finish-launching, scene-connect, first-window, did-become-active), the first non-blank frame and first UI.
    b['app_proc'] = rel(tl.get('app-proc'))
    b['first_frame'] = rel(tl.get('first-frame'))
    b['milestones'] = {k[len('marker:ms:'):]: rel(v) for k, v in sorted(tl.items(), key=lambda kv: kv[1]) if k.startswith('marker:ms:')}
    return b


def up_phase_times(s=None, run=None):
    """Wall seconds spent in each measured phase. Missing marks leave their intervals unknown."""
    result = dict(prepare_s=None, device_boot_s=None, install_s=None, launch_s=None, first_frame_s=None,
                  settle_s=None, cache_admitted=None)
    if not s or not s.get('t_up'):
        return result
    boot = s.get('boot')
    if not boot:
        try:
            boot = boot_breakdown(s, s.get('home_wall'))
        except (KeyError, ValueError):
            boot = {}
    ctl = launch_controller(run)
    preparation = {}
    if ctl is not None:
        try:
            with (ctl / 'app.stderr').open(errors='replace') as log:
                for line in log.read(128 * 1024).splitlines():
                    if line.startswith('frostline-preparation '):
                        try:
                            mark = json.loads(line.partition(' ')[2])
                            preparation[mark['stage']] = float(mark['elapsed_s'])
                        except (KeyError, TypeError, ValueError):
                            continue
        except OSError:
            pass

    def elapsed(start, end):
        return round(end - start, 2) if start is not None and end is not None and end >= start else None

    install = elapsed(preparation.get('prefix-created'), preparation.get('app-view-ready'))
    startup = elapsed(boot.get('launch_start'), boot.get('app_proc'))
    finished = (boot.get('milestones') or {}).get('did-finish-launching')
    ready = s.get('ready_at')
    result.update(prepare_s=boot.get('launch_start'), install_s=install,
                  device_boot_s=elapsed(install, startup),
                  launch_s=elapsed(boot.get('app_proc'), finished),
                  first_frame_s=elapsed(finished, boot.get('first_frame')),
                  settle_s=elapsed(boot.get('first_frame'), ready - s['t_up'] if ready and s.get('ui') else None))
    cache = ((_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}).get('state')
    marks = ('dyld-cache-admitted', 'dyld-cache-not-admitted', 'dyld-cache-unavailable')
    if cache:
        result['cache_admitted'] = cache == 'admitted'
    elif any(mark in preparation for mark in marks):
        result['cache_admitted'] = marks[0] in preparation
    return result


def metro_upstream_refused(upstream):
    """A refused Metro connection would leave only the dev launcher's UI."""
    import socket

    host, _, port = upstream.rpartition(':')
    if not re.fullmatch(r'[0-9A-Za-z.-]+', host) or not re.fullmatch(r'[0-9]{1,5}', port):
        return False
    if not 0 < int(port) <= 65535:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return False
    except ConnectionRefusedError:
        return True
    except OSError:
        # A timeout or resolution error is a different diagnosis. Leave the
        # launch and the front's existing handling in charge of these cases.
        return False


def cmd_supervise(sid, step=None, resume_fd=None, resume_sha256=None, overlay_source=None):
    if step:
        return _supervise_step(sid, step)
    if resume_fd is not None:
        return _supervise_resume(sid, resume_fd, resume_sha256)
    if overlay_source is not None:
        import frostline_overlay as overlay

        try:
            overlay.require_local(INSTALLED)
        except overlay.Refused as error:
            _refuse('_supervise', (str(error), None))
    s = read_session()
    assert s and s['id'] == sid, 'session mismatch'
    run = Path(s['run'])
    stop_file = STATE / ('stop-' + sid)
    if stop_file.exists():   # lab 3 v198 (REVIEW-1266 P1-4): a down or discard accepted before this supervisor ran: honour it
        supervisor_merge(sid, s, {'state': 'ended', 'ended': time.time(), 'reason': 'stopped before the launch started'})
        return

    def update(**kw):
        supervisor_merge(sid, s, kw)   # L4-0250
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
            upstream = env['METRO_UPSTREAM']
            if _metro_is_forward(app.get('metro_url')):   # lab 5 r18: only the device reaches its forward address: no front
                env.update(METRO_DIRECT=app['metro_url'])
            elif metro_upstream_refused(upstream):
                update(state='failed', ended=time.time(),
                       reason='Metro upstream %s refused the connection. Start Metro there or set --metro-url HOST:PORT.' % upstream)
                return 4
    else:   # canon4.11 H13: the lab's React Native product: its fixture names the Metro route, bundle digest and backend precheck
        f = fixture(s)
        if f:
            env.update(METRO_UPSTREAM=f.METRO['upstream'], EXPECT_BUNDLE_SHA=f.METRO['bundle_sha256'], METRO_PRECHECK=f.METRO['precheck'],
                       BACKEND_PRECHECK_URL=f.METRO['backend_precheck_url'], FROSTLINE_FIXTURE=str(CANON / 'harness/demoapp.py'))
    if s.get('xct'):   # canon4.9 H11: run.sh -> launch.py --xct (the XCTest runner and additions-xct)
        env['XCT_CONFIG'] = s['xct']
    runlog = open(run / 'run-sh.log', 'wb')
    # run.sh must not inherit LAUNCH.lock's fd beyond this process (close_fds default)
    run_argv = ['bash', str(CANON / 'runner/run.sh'), str(run / 'run'), str(s['app_seconds'])]
    if s.get('dev_overlay') and overlay_source is None:
        update(state='failed', reason='overlay source missing from supervisor handoff')
        return 8
    if overlay_source is not None:
        env.update(overlay.worker_environment(s['dev_overlay']['requested']))
        env.pop('FROSTLINE_APP_DATA_STORE', None)
        env.pop('FROSTLINE_GEO_CACHE_DIR', None)
        run_argv += ['off', overlay_source]
    proc = subprocess.Popen(run_argv,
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
    _frame_logs_start(prefix, run)   # frames/*.stderr follow into RUN/frames-logs from here on (they are gone at teardown)
    if s.get('standby'):   # lab 3 v193 (Wave 2C): state standby until an `up` claims the device (v197: no flag), then on as a normal up
        if not _supervise_standby(s, proc, stop_file, update):
            return supervise_tail(read_session() or s, proc, stop_file, update, run, None)   # down (or the end) before any claim; keeps its reason
        s = read_session() or s   # the claim named the app
        app = s.get('app')
        env['APP_MATCH'] = '%s/%s' % (app['app_name'], app['executable'])
    # canon4.7 H09: stall snapshots (first plan/text timeout, no first UI at +90 s, relaunch without app, on request)
    # and the optional signal trace. Both are bounded by the session length and exit with run.sh.
    bound = str(s['app_seconds'] + 300)
    # go-device-worker r4: the kill switch as an argument (sudo keeps no environment for its root helpers)
    no_go = ['--no-go-worker'] if os.environ.get('FROSTLINE_GO_WORKER', '1') == '0' else []
    subprocess.Popen(['sudo', '-n', 'python3', '-B', str(CANON / 'tools/stallsnap.py'), *no_go, prefix, str(run), bound, str(proc.pid),
                      env.get('APP_MATCH', 'DemoAppDev.app/DemoAppDev')],
                     stdout=open(run / 'stallsnap.log', 'ab'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    if s.get('sigtrace') or s.get('doctor'):   # lab 2 H11 --doctor also turns the signal trace on
        sig = subprocess.Popen(['sudo', '-n', 'bash', str(CANON / 'tools/sigtrace.sh'), str(proc.pid), bound, str(run / 'sigtrace.txt')],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        update(sigtrace_pid=sig.pid)
    tl_path = run / 'run' / 'timeline.jsonl'
    first_ui = None
    deadline = (_claim_ui_deadline(s, time.time()) if (s.get('standby') or {}).get('claimed_at')   # lab 3 v198 (P2-9)
                else time.time() + (s.get('ui_timeout') or 300))
    while time.time() < deadline and proc.poll() is None and not stop_file.exists():
        if DEVICE:
            _repin_follow(s['id'])   # canon4.20 goal 3: moved while booting
        ev = timeline(run / 'run')
        if 'first-ui-frame' in ev:
            first_ui = ev['first-ui-frame']
            break
        ctl_done = launch_controller_done(run)   # canon4.10 H13: the launch unit's worker ended before any UI: stop waiting
        if ctl_done is not None:
            update(app_exited_before_ui=time.time(), runner_error=ctl_done)
            _keep_launch_helper_logs(run)   # DJ trace audit: the failed helper's own stderr stays in the run record
            break
        if app and (Path(s['frames']) / 'client-pid.txt').exists() and app_pid(s) is None:
            time.sleep(2)
            if app_pid(s) is None:   # generic app exited before its first UI (e.g. dyld): stop waiting
                update(app_exited_before_ui=time.time())
                break
        time.sleep(0.25)
    if overlay_source is not None:
        try:
            native_run = own_app_run(s)
            if native_run is None:
                raise overlay.Refused('overlay launch has no native receipt')
            fd, _ = control_dir(native_run)
            try:
                requested = s['dev_overlay']['requested']
                applied = overlay.read_applied(fd, requested)
            finally:
                os.close(fd)
        except (OSError, ValueError, Fail) as error:
            update(state='failing', reason=str(error))
            stop_run(s, proc)
            update(state='failed', ended=time.time())
            return 8
        update(dev_overlay={'requested': requested, 'applied': applied})
    _claim_bound_check(s, stop_file, update)
    if first_ui is None and app and proc.poll() is None and not stop_file.exists():
        # lab 2 wave 1 (H11): a generic app without UI keeps its session (screenshots, logs, snapshot, doctor) to the bound
        s = read_session() or s
        boot = boot_breakdown(s, None)
        loader = early_exit_loader_line(s) if s.get('app_exited_before_ui') else (None, None)   # tooling r8: dyld's own words
        update(state='ready', ui=False, ready_at=time.time(), boot=boot, reason_ui=(('app exited before first UI' + (': runner: ' + s['runner_error'] if s.get('runner_error') else '') + (': ' + loader[0] if loader[0] else '')) if s.get('app_exited_before_ui') else 'no first UI within %d s' % s['ui_timeout']),
               **({'loader_line': loader[0], 'loader_next': loader[1]} if loader[0] else {}),
               bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds']))
        (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        ra = readahead_dir() if overlay_source is None else None   # lab 4 L4-0051: stock pages touched up to first UI
        if ra is not None and s.get('prefix'):
            app_key = readahead_key((s.get('app') or {}).get('source'))
            subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), 'record', str(ra / (app_key + '.marshal')), s['prefix']],
                             stdout=open(run / 'readahead-record.json', 'wb'), stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        return supervise_tail(s, proc, stop_file, update, run, None)
    if first_ui is None:
        reason = (s.get('reason') or 'stop requested') if stop_file.exists() else 'no first UI frame within 300 s' if proc.poll() is None else 'run.sh exited before first UI'
        if reason.startswith('run.sh exited'):
            # tooling lane (wishlist 11-18, lab 5 and tooling): the launcher's own last line is the cause (an option it does not
            # take, a missing file); it was only in RUN/run/launch.stderr, which the caller cannot read, and doctor found nothing
            why = launcher_last_line(run)
            if why:
                reason += ': the launcher said: ' + why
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
        limit = min(time.time() + 120, deadline) if (s.get('standby') or {}).get('claimed_at') else time.time() + 120
        while time.time() < limit and proc.poll() is None and rw.ready() is None and not stop_file.exists():
            if DEVICE:
                _repin_follow(s['id'])   # canon4.20 goal 3 (self-limited to every 2 s)
            rw.poll()
            time.sleep(rw.interval())   # canon4.23: 0.05 s while the marker is awaited (was 0.25 s)
        t_home, home_sha = rw.ready(), rw.sha
        update(ready_by=rw.by or 'timeout', ready_detail=rw.detail, ready_reason=rw.reason)
        ctx = None
        for _ in range(40):   # lab 2 wave 1b (H13): as the React Native path, wait up to 10 s for the context id
            if (s.get('standby') or {}).get('claimed_at') and (time.time() >= limit or stop_file.exists()):
                break
            ctx = context_id(Path(s['frames']))
            if ctx:
                break
            time.sleep(0.25)
        _claim_bound_check(s, stop_file, update)
        if stop_file.exists():
            return supervise_tail(s, proc, stop_file, update, run, None)
        boot = boot_breakdown(s, t_home)
        update(state='ready', ui=True, ready_at=time.time(), home_wall=t_home, home_sha=home_sha, boot=boot,
               context=ctx, front=metro_front(s),
               bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds']))
        (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        return supervise_tail(s, proc, stop_file, update, run, None)
    watch = HomeWatch(s)   # the lab's React Native product session (its harness's criteria)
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
    front = metro_front(s)
    boot = boot_breakdown(s, home_wall)
    boot['home_pixel'] = round(watch.pixel - s['t_up'], 2) if watch.pixel else None
    boot['home_tree'] = round(watch.tree - s['t_up'], 2) if watch.tree else None
    update(state='ready', ready_at=time.time(), home_wall=home_wall, home_sha=home_sha, context=ctx, app_run=app_run,
           front=front, boot=boot, bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds']))
    (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
    return supervise_tail(s, proc, stop_file, update, run, watch)


def _app_data_period(raw):
    """canon4.26: seconds between periodic saves; 0 = teardown save only. lab 3 v166: the installed command now passes the
    setting through sudo, so a caller's value is read here as the service user: a value that is not a number keeps the
    default instead of failing every command, and a positive value is held at 10 s or more (a save copies the app's home)."""
    if raw is None:
        return 300.0
    try:
        v = float(raw or 0)
    except ValueError:
        return 300.0
    if v != v:
        return 300.0
    if v <= 0:
        return 0.0
    return max(v, 10.0)


APP_DATA_PERIOD_S = _app_data_period(os.environ.get('FROSTLINE_APP_DATA_PERIOD'))


class _PeriodicSave:
    """canon4.26 (housekeeping): while the app runs, save its home every APP_DATA_PERIOD_S (appdata.py save --periodic, a
    background child at low priority), so a session killed without its teardown keeps a recent save, not only the last one."""
    def __init__(self, s, run):
        self.store = (s.get('app_data') or {}).get('store')
        self.prefix = s.get('prefix')
        self.run = run
        self.s, self.control = s, None
        self.next = time.time() + APP_DATA_PERIOD_S
        self.proc = None
        self.on = bool(self.store and self.prefix and APP_DATA_PERIOD_S > 0)

    def tick(self):
        if not self.on or time.time() < self.next or (self.proc and self.proc.poll() is None):
            return
        self.next = time.time() + APP_DATA_PERIOD_S
        if not os.path.exists(os.path.join(self.prefix, '.frostline-appdata.json')):
            return   # the runner has not restored yet (or never will): nothing to save
        self.resolve_control()
        if self.control is None:
            return   # appdata.py would refuse a periodic save it cannot order against the final one
        self.proc = subprocess.Popen(self.argv() + [str(self.control)],
                                     stdout=open(self.run / 'appdata-periodic.json', 'wb'), stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL)

    def resolve_control(self):
        if self.control is None:   # lab 3 v163: the markers are in the app run's host-owned control folder
            app_run = self.s.get('app_run') or own_app_run(self.s)
            try:
                fd, self.control = control_dir(app_run) if app_run else (None, None)
                if fd is not None:
                    os.close(fd)
            except Fail:
                pass
        return self.control

    def argv(self):
        return ['nice', '-n', '10', sys.executable, '-B', str(Path(__file__).resolve().with_name('appdata.py')),
                'save', self.prefix, self.store, '--periodic', '--control']

    def finish(self, timeout=30):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass


def release_free_heap():
    """lab 2 t174: the supervisor imports this whole module and prepares the launch before it settles into its wait loop; glibc keeps
    the freed pages. One malloc_trim when it settles (about 1 ms; MEASURED lab 2 t173: -6.2 MiB USS). FROSTLINE_RUNNER_TRIM=0 = off."""
    if os.environ.get('FROSTLINE_RUNNER_TRIM') == '0':
        return False
    try:
        import ctypes
        import gc
        gc.collect()
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes, trim.restype = (ctypes.c_size_t,), ctypes.c_int
        return bool(trim(0))
    except (OSError, AttributeError):   # not glibc: nothing to trim
        return False


def _control_receipt(path, limit):
    """Read a guest reply without following links, blocking on a FIFO or reading past the cap."""
    import stat
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as receipt:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError('device reply is not a regular file')
        data = receipt.read(limit + 1)
    if len(data) > limit:
        raise ValueError('device reply exceeded the read limit')
    parsed = json.loads(data)
    if not isinstance(parsed, dict):
        raise ValueError('device reply is not a JSON object')
    return parsed


def _control_session_key(s, pid):
    return json.dumps([s['id'], s.get('boot_id'), s.get('t_up'), pid], separators=(',', ':'))


def _control_socket_enabled():
    return INSTALLED and os.environ.get('FROSTLINE_CTRL_SOCKET') != '0' and not USERS.multi_user()


def _control_socket_call(s, method, **params):
    pid = s.get('supervisor_pid')
    if not _control_socket_enabled() or type(pid) is not int or pid <= 0 or s.get('state') != 'ready':
        return None
    import frostline_ctrl_sock as CTRL
    if not CTRL.native_process(os.getpid()):
        return None
    try:
        with CTRL.Client(STATE, _control_session_key(s, pid), pid) as client:
            return client.call(method, **params)
    except CTRL.Unavailable:
        return None
    except CTRL.RemoteError as exc:
        if exc.code == 'unavailable':   # refused before anything ran (a generation switch): the file route serves this call
            return None
        raise Fail(exc.code, str(exc), **exc.data) from exc
    except (OSError, EOFError, CTRL.ProtocolError) as exc:
        raise Fail('internal', 'device control socket interrupted', reason=str(exc),
                   next='frostline status   (check the device before repeating the command)') from exc


@contextlib.contextmanager
def _control_server(s):
    if not _control_socket_enabled() or os.environ.get('FROSTLINE_CTRL_SOCKET') != '1':
        yield
        return
    import threading
    import frostline_ctrl_sock as CTRL
    from frostline_view import ControlRefused

    if not CTRL.native_process(os.getpid()):
        # a supervisor an extension started inherits NoNewPrivs (frostline_ext.py): the CLI refuses such a server, so publishing an
        # endpoint would only let a native peer discover a listener nothing can use (review of #1135)
        yield
        return

    live = frames(s)
    start_generation = _generation(live)
    bind_lock = threading.Lock()
    binding = {'fd': None, 'key': None, 'closed': False}

    def unavailable(why):
        # raised before anything was executed: the CLI falls back to the file route for this call
        return CTRL.RemoteError('unavailable', why, {})

    def generation_fd(current):
        """A descriptor of the frames directory of the generation the session is in now, or a refusal.

        The directory is pinned once per generation. A relaunch (and the runner's early-death retry) renames frames/ to frames.g<N>
        and creates a fresh one, and resets the plan/text/context counters; a descriptor kept across that would serve the archived
        directory. So every call validates, with host-owned facts only: the session is the one this supervisor serves, it is
        `ready` (a relaunch marks it `relaunching` until the new generation is up), the session's generation equals the one the
        filesystem shows (1 + the frames.g* archives next to frames/), and the directory behind the path is the one pinned;
        when it is not, the old pin is retired and the new directory pinned for this generation."""
        if current.get('id') != s['id'] or current.get('t_up') != s.get('t_up'):
            raise CTRL.RemoteError('no-session', 'the device session changed or ended', {})
        if current.get('state') == 'relaunching':
            raise unavailable('the device is relaunching')
        if current.get('state') != 'ready':
            raise CTRL.RemoteError('no-session', 'the device session changed or ended', {})
        if (current.get('generation') or start_generation) != _generation(live):
            raise unavailable('the device is switching generations')
        try:
            with CTRL.directory_fd(live) as fresh:
                info = os.fstat(fresh)
                key = (_generation(live), info.st_dev, info.st_ino)
                with bind_lock:
                    if binding['closed']:
                        raise CTRL.RemoteError('no-session', 'the device supervisor is stopping', {})
                    if binding['key'] != key:
                        if binding['fd'] is not None:
                            os.close(binding['fd'])
                        binding['fd'], binding['key'] = os.dup(fresh), key
                    return os.dup(binding['fd'])
        except OSError as exc:
            raise unavailable('the device frames directory is not available (%s)' % exc.strerror) from exc

    @contextlib.contextmanager
    def pinned_frames(current):
        fd = generation_fd(current)
        try:
            yield CTRL.fd_path(fd)
        finally:
            os.close(fd)

    def sample_present():
        # a cheap per-poll check: the directory behind the path is still the pinned one (one stat); otherwise no event until the
        # next call re-pins the new generation
        try:
            info = os.stat(live)
        except OSError:
            return None
        with bind_lock:
            if binding['closed'] or binding['key'] is None or binding['key'][1:] != (info.st_dev, info.st_ino):
                return None
            fd = os.dup(binding['fd'])
        try:
            return present_count(s, pinned_frames=CTRL.fd_path(fd))
        finally:
            os.close(fd)

    def dispatch(method, params, deadline, cancelled):
        try:
            current = read_session_raw() or {}
            with pinned_frames(current) as fr:
                if method in ('tree', 'look'):
                    argument = ('all' if params['all_nodes'] else '') + (' hit' if params['hit'] else '')
                    return text_cmd(current, 'tree', argument, pinned_frames=fr, deadline=deadline, cancelled=cancelled)
                x, y = params['x'], params['y']
                point_check(SCREEN_W, SCREEN_H, (x, y))
                with _control_for(current).input(deadline=deadline):
                    expire_rows(current)
                    n, result = _send_plan(current, plan_tap(x, y, params['hold_ms']), 10.0,
                                           True, False, pinned_frames=fr, deadline=deadline, cancelled=cancelled)
                return {'plan': n, 'injector': result.get('status')}
        except ControlRefused as exc:
            details = dict(exc.result)
            details.pop('ok')
            raise CTRL.RemoteError(details.pop('error'), details.pop('message'), details) from exc
        except TimeoutError as exc:
            raise CTRL.RemoteError('busy', str(exc) + '; nothing was sent', {}) from exc
        except Fail as exc:
            raise CTRL.RemoteError(exc.kind, exc.message, exc.extra) from exc

    with contextlib.ExitStack() as resources:
        try:
            # first pin: the generation this supervisor starts in (a later one is pinned by its first call)
            with bind_lock:
                with CTRL.directory_fd(live) as first:
                    info = os.fstat(first)
                    binding['fd'], binding['key'] = os.dup(first), (start_generation, info.st_dev, info.st_ino)
            resources.callback(_control_retire, binding, bind_lock)
            resources.enter_context(CTRL.Server(STATE, _control_session_key(s, os.getpid()), dispatch,
                                               sample_present=sample_present))
        except (OSError, ValueError) as exc:
            print('control socket unavailable: %s' % exc, file=sys.stderr)
            yield_active = False
        else:
            yield_active = True
        yield yield_active


def _control_retire(binding, lock):
    """the generation's pinned directory goes after the server has drained its calls (Server.__exit__ runs first)"""
    with lock:
        binding['closed'] = True
        if binding['fd'] is not None:
            os.close(binding['fd'])
            binding['fd'] = None


def supervise_tail(s, proc, stop_file, update, run, watch, park=True, psave_state=None):
    release_free_heap()   # the first statement (test_heap_trim): the trim runs as the supervisor settles, before the control socket opens
    with _control_server(s) as control_active:
        # Exec parking would drop the Python control listener and its pinned generation.
        return _supervise_tail(s, proc, stop_file, update, run, watch, park=park and not control_active,
                               psave_state=psave_state)


def _supervise_tail(s, proc, stop_file, update, run, watch, park=True, psave_state=None):
    from frostline_forward import repair_names
    import frostline_watch as FW
    psave = _PeriodicSave(s, run)
    if psave_state:   # back from a parked Go supervisor that hit a panic: its periodic save state carries over
        _psave_adopt(psave, psave_state)
    prefix, forward_dir = s.get('prefix'), _forward_dir()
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
    import frostline_runs as FRU

    app_pfd = {'pid': None, 'fd': None, 'ticks': None, 'sig': None}

    def _close_app_pfd():
        if app_pfd['fd'] is not None:
            try:
                os.close(app_pfd['fd'])
            except OSError:
                pass
            app_pfd['pid'] = app_pfd['fd'] = app_pfd['ticks'] = app_pfd['sig'] = None

    def _receipt_path():
        return (Path(s['frames']) / 'client-pid.txt') if s.get('frames') else None

    def _receipt_sig(rp):
        if rp is None:
            return None
        try:
            st = os.stat(rp)
            return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _bind_app_pfd(rp, sig):
        if not hasattr(os, 'pidfd_open') or rp is None:
            return
        try:
            pid = int(rp.read_text().strip())
        except (OSError, ValueError):
            _close_app_pfd()
            return
        if pid <= 1 or not FRU.below_session(s, pid):
            _close_app_pfd()
            return
        ticks = _start_ticks(pid)
        if ticks is None:
            _close_app_pfd()
            return
        if app_pfd['fd'] is not None and app_pfd['pid'] == pid and app_pfd['ticks'] == ticks:
            app_pfd['sig'] = sig
            return
        _close_app_pfd()
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return
        if _start_ticks(pid) != ticks or not FRU.below_session(s, pid):
            os.close(fd)
            return
        app_pfd.update(pid=pid, fd=fd, ticks=ticks, sig=sig)

    def record_app_exit(track=True):
        if stop_file.exists() or s.get('state') != 'ready' or time.time() >= (s.get('bound_end') or float('inf')):
            return
        rp = _receipt_path()
        sig = _receipt_sig(rp)
        # Re-read and rebind whenever the device-written PID receipt changes so a new PID's exit is never hidden by a stale pidfd.
        if track and sig is not None and (app_pfd['fd'] is None or sig != app_pfd['sig']):
            _bind_app_pfd(rp, sig)
        known_pid = None
        if app_pfd['fd'] is not None:
            if FW.poll_fds([app_pfd['fd']], 0.0):
                known_pid = app_pfd['pid']
            elif sig == app_pfd['sig']:
                return   # validated current app process is still alive in the kernel
            _close_app_pfd()
        if _record_dead_app(s, update, known_pid=known_pid) is None and track and sig is not None:
            _bind_app_pfd(rp, sig)

    runsh_pfd = None
    if hasattr(os, 'pidfd_open') and isinstance(getattr(proc, 'pid', None), int) and proc.pid > 0:
        try:
            runsh_pfd = os.pidfd_open(proc.pid)
        except OSError:
            runsh_pfd = None
    state_watch = FW.PathWatch([(stop_file.parent, FW.IN_CREATE | FW.IN_MOVED_TO)]) if runsh_pfd is not None else None
    if state_watch is not None and _receipt_path() is not None:
        state_watch.add(_receipt_path(), FW.IN_MODIFY, optional=True)

    def _tail_wait(idle_s):
        idle_s = max(0, _session_bound_end(s, time.time() + idle_s) - time.time())
        if runsh_pfd is None:
            time.sleep(min(0.5, idle_s))
            return
        extra = [runsh_pfd]
        if app_pfd['fd'] is not None:
            extra.append(app_pfd['fd'])
        if state_watch is not None:
            state_watch.wait(extra_fds=extra, armed_timeout=idle_s, unarmed_timeout=0.5)
        else:
            FW.poll_fds(extra, min(idle_s, 0.5))

    rate_ctl = _start_rate_controller(s, update)   # lane active-density r3: adaptive frame rate
    try:
      while proc.poll() is None:
        if state_watch is not None:
            state_watch.drain()
        record_app_exit()
        if prefix:
            repair_names(prefix, forward_dir)
        if DEVICE:
            _repin_follow(s['id'])   # canon4.20 goal 3
        if watch is None:
            if time.time() >= next_b:   # generic: milestones that come after ready (every 5 s, to the bound)
                next_b = time.time() + 5
                b2 = boot_breakdown(s, s.get('home_wall'))
                if b2.get('milestones') != boot.get('milestones') or b2.get('first_ui') != boot.get('first_ui'):
                    boot.update({k: b2[k] for k in ('milestones', 'first_ui', 'first_frame', 'app_proc', 'evaluate_js')})
                    update(boot=boot)
                    (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
            _exec_idle_check(s, stop_file, update)   # canon4.25 goal 6
            _claim_bound_check(s, stop_file, update)   # lab 3 v197
            psave.tick()
            if stop_file.exists():
                update(state='stopping')
                psave.finish()
                stop_run(s, proc)
                break
            if park:   # go-device-worker: after one full iteration the waits go to the Go worker (same PID)
                park = False
                why = _park_supervisor(s, proc, stop_file, run, psave, (app_pfd, state_watch, runsh_pfd))
                if why:
                    print('frostline-resident: supervisor stays in Python: %s' % why, flush=True)
            _tail_wait(5.0)
            continue
        if time.time() < late and (watch.pixel is None or watch.tree is None):
            watch.poll()
            if watch.pixel and watch.tree:
                boot['home_pixel'] = round(watch.pixel - s['t_up'], 2)
                boot['home_tree'] = round(watch.tree - s['t_up'], 2)
                update(boot=boot)
                (run / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
        _exec_idle_check(s, stop_file, update)   # canon4.25 goal 6
        _claim_bound_check(s, stop_file, update)   # lab 3 v197
        psave.tick()
        if stop_file.exists():
            update(state='stopping')
            psave.finish()
            stop_run(s, proc)
            break
        watching_late = time.time() < late and (watch.pixel is None or watch.tree is None)
        _tail_wait(0.5 if watching_late else 5.0)
    finally:
        if rate_ctl is not None:
            rate_ctl.stop()
        _close_app_pfd()
        if state_watch is not None:
            state_watch.close()
        if runsh_pfd is not None:
            try:
                os.close(runsh_pfd)
            except OSError:
                pass
    try:
        record_app_exit(track=False)
    finally:
        _close_app_pfd()
    return _supervise_end(s, proc, stop_file, update)


def _record_dead_app(s, update, known_pid=None):
    """Record the exit of the session's app (frames/client-pid.txt) once its PID is dead: the supervisor's loop, the
    parked Go supervisor's app-exit step, and the end of life all decide here. KNOWN_PID: the parked supervisor saw this
    PID (bound after the same below-session check as _bind_app_pfd) die through its pidfd, so the receipt is not read
    again (a relaunch's auto-retry may already have moved frames/). Returns the dead PID or None."""
    import frostline_runs as FRU
    pid = known_pid or FRU.dead_app_pid(s)
    if pid is None:
        return None
    last = s.get('app_exit') or {}
    if last.get('pid') == pid and last.get('verified') is True and ('exit_status' in last or 'exit_signal' in last):
        return pid
    current = read_session_raw() or {}
    if current.get('id') != s['id'] or current.get('state') != 'ready' or (known_pid is None and FRU.dead_app_pid(current) != pid):
        return pid
    evt = dict(FRU.app_exit(current, pid, app_exit_scrubber(current)), verified=True)
    if evt != last:
        update(app_exit=evt)
    return pid


def _supervise_end(s, proc, stop_file, update):
    """The supervisor's end of life after its loop (run.sh exited, or the stop path ran): wait for run.sh, reap the launch's
    leftovers, record state=ended."""
    import frostline_runs as FRU
    try:
        proc.wait(timeout=240)
    except subprocess.TimeoutExpired:
        killrun(s, 'KILL')
    left, reaped = reap_leftovers(s)   # lab 3 v53 L3-0299
    update(state='ended', ended=time.time(), runsh_exit=proc.poll(), leftover=left, reaped=reaped, frame_logs=_frame_logs_finish(),
           reason=s.get('reason') or ('down' if stop_file.exists() else
                                      'app exited' if s.get('app_exit') and FRU.dead_app_pid(s) == s['app_exit']['pid']
                                      else 'app bound reached'))
    try:
        stop_file.unlink()
    except OSError:
        pass
    return 0


# ---- go-device-worker: the parked supervisor (canon/stack/tools/resident-worker, frostline_resident.py)
def _framelogs_state(fl):
    """The frame-log follower's state without its tail bytes (they are on disk after a final sync)."""
    if fl is None or not fl.on:
        return {'on': False}
    return {'on': True, 'frames': str(fl.frames), 'out': str(fl.out), 'file_cap': fl.file_cap, 'total_cap': fl.total_cap,
            'head': fl.head, 'period': fl.period, 'kept': fl.kept, 'errors': list(fl.errors),
            'files': {n: {'ino': f['ino'], 'pos': f['pos'], 'seen': f['seen'], 'kept': f['kept'], 'head_used': f['head_used'],
                          'truncated': f['truncated'], 'restarts': f['restarts'], 'tail_len': len(f['tail']),
                          'tail_next': f['tail_next']} for n, f in fl.files.items()}}


def _framelogs_restore(state):
    """A FrameLogs that continues from STATE (written by the parked Go follower or by _framelogs_state), not started."""
    import frostline_framelogs as FL
    if not state or not state.get('on'):
        return None
    fl = FL.FrameLogs(state['frames'], state['out'], file_cap=state['file_cap'], total_cap=state['total_cap'], period=state['period'])
    fl.head, fl.kept, fl.errors = state['head'], state['kept'], list(state.get('errors') or [])
    for name, f in (state.get('files') or {}).items():
        tail = bytearray()
        if f.get('tail_len'):
            try:
                tail = bytearray(Path(state['out'], name + '.tail').read_bytes()[-f['tail_len']:])
            except OSError:
                tail = bytearray()
        fl.files[name] = {'ino': f['ino'], 'pos': f['pos'], 'seen': f['seen'], 'kept': f['kept'], 'head_used': f['head_used'],
                          'truncated': f['truncated'], 'restarts': f['restarts'], 'tail': tail, 'tail_dirty': False,
                          'tail_next': f.get('tail_next') or 0.0}
    return fl


def _park_supervisor(s, proc, stop_file, run, psave, owned):
    """Exec the Go supervisor in place (same PID) for the idle waits of a generic app's session. Returns why not when it
    stays in Python (the loop then goes on exactly as before)."""
    global _FRAME_LOGS
    import frostline_resident as FR
    import frostline_runs as FRU
    from frostline_fwdnames import REAL
    standby = s.get('standby') or {}
    if standby and not standby.get('claimed_at'):
        return 'unclaimed standby stays with its Python supervisor'
    if not FR.enabled():
        return 'FROSTLINE_GO_WORKER=0'
    if not isinstance(getattr(proc, 'pid', None), int):
        return 'no run.sh PID'
    fl = _FRAME_LOGS
    flstate = {'on': False}
    if fl is not None and fl.on:
        fl.stop.set()
        if fl.thread is not None:
            fl.thread.join(timeout=10)
            if fl.thread.is_alive():
                fl.stop.clear()
                return 'frame-log follower did not stop'
        fl.finish()   # every tail on disk; the Go follower continues from these offsets
        flstate = _framelogs_state(fl)
        try:   # the 'stay' fallback restores from here when the Go worker cannot read its record
            (Path(fl.out) / '.resident-state.json').write_text(json.dumps(flstate) + '\n')
        except OSError:
            pass
    prefix = s.get('prefix') or ''
    me = str(Path(__file__).resolve())
    keep_fds = FR.inherited_fds()   # before the app pidfd is made inheritable: that one is the worker's, not a lock
    # #1184 review 4: one boot check now; the worker follows the timeline from the size it had before this check, so a
    # milestone written during the handoff still asks for a boot step
    tl = Path(run) / 'run' / 'timeline.jsonl'
    try:
        tl_offset = tl.stat().st_size
    except OSError:
        tl_offset = 0
    try:
        boot = s.get('boot') or {}
        b2 = boot_breakdown(s, s.get('home_wall'))
        if b2.get('milestones') != boot.get('milestones') or b2.get('first_ui') != boot.get('first_ui'):
            boot.update({k: b2[k] for k in ('milestones', 'first_ui', 'first_frame', 'app_proc', 'evaluate_js')})
            supervisor_merge(s['id'], s, {'boot': boot})
            (Path(run) / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
    except (KeyError, ValueError, OSError):
        tl_offset = 0   # the worker reads the whole timeline then
    # #1184 review 5: the app pidfd this loop bound and verified goes with the worker (its death is the evidence)
    app_pfd = owned[0] if owned else {}
    app = None
    if app_pfd.get('fd') is not None and app_pfd.get('sig') is not None:
        os.set_inheritable(app_pfd['fd'], True)
        app = {'fd': app_pfd['fd'], 'pid': app_pfd['pid'], 'ticks': app_pfd['ticks'], 'sig': list(app_pfd['sig'])}
    rec = {'sid': s['id'], 'app': app, 'timeline_offset': tl_offset, 'stop_file': str(stop_file), 'state_dir': str(stop_file.parent), 'session_file': str(SESSION),
           'receipt': str(Path(s['frames']) / 'client-pid.txt') if s.get('frames') else '',
           'app_unit': FRU.launch_unit(s) if s.get('run') else None,
           'app_stderr': str(Path(s['app_run']) / 'stderr.log') if s.get('app_run') else '',
           'repair_real': os.path.join(prefix, 'var', 'run', REAL) if prefix else '',
           'timeline': str(Path(run) / 'run' / 'timeline.jsonl'), 'device': bool(DEVICE), 'runsh_pid': proc.pid,
           'keep_fds': keep_fds, 'step_argv': [sys.executable, '-B', me, '_supervise', s['id'], '--step'],
           'framelogs': flstate, 'claim_bound_end': standby.get('claim_bound_end'),
           # go-device-worker r4: stop_run's first signal, sent by the worker itself on a stop (9.6)
           'stop_monitor': ([str(CANON / 'tools/monitor.py'), prefix, str(Path(s['run']) / 'run')] if prefix and s.get('run') else None),
           'psave': {'on': psave.on, 'period': APP_DATA_PERIOD_S, 'next': psave.next,
                     'argv': psave.argv() if psave.on else [], 'control': str(psave.control) if psave.control else '',
                     'marker': os.path.join(prefix, '.frostline-appdata.json') if prefix else '',
                     'out': str(Path(run) / 'appdata-periodic.json')},
           'exec_host': ({'idle_s': s['exec_host']['idle_s'], 'base': s.get('ready_at') or s.get('t_up') or time.time(),
                          'activity': str(STATE / EXEC_ACTIVITY), 'slots': str(STATE / 'exec-slots')}
                         if s.get('exec_host') else None)}
    if psave.proc is not None and psave.proc.poll() is None:
        why = 'a periodic save is running'
    else:   # OWNED (the loop's pidfds and inotify) are close-on-exec except the app pidfd above: the worker opens its own
        why = FR.park('supervise', rec, [sys.executable, '-B', me, '_supervise', s['id']])
    if app is not None:   # still here: the loop keeps its pidfd to itself again
        os.set_inheritable(app['fd'], False)
    if fl is not None and fl.on:   # still here: the follower goes on in Python
        fl.stop.clear()
        fl.thread = None
        fl.start()
    return why


def _psave_adopt(psave, rec):
    """the periodic save's state as the parked Go supervisor left it (a save it started is this PID's child)"""
    import frostline_resident as FR
    psave.next = rec.get('psave_next') or psave.next
    psave.control = rec.get('psave_control') or None
    if rec.get('psave_pid'):
        psave.proc = FR.AdoptedChild(int(rec['psave_pid']))


def _supervise_step(sid, event):
    """One decision for the parked Go supervisor; prints a JSON reply. Same checks as the Python loop."""
    s = read_session_raw() or {}
    reply = {'event': event}
    if s.get('id') != sid:
        reply['gone'] = True
        print(json.dumps(reply), flush=True)
        return 0
    stop_file = STATE / ('stop-' + sid)

    def update(**kw):
        supervisor_merge(sid, s, kw)
    if event == 'app-exit' or event.startswith('app-exit:'):
        known = int(event.split(':', 1)[1]) if ':' in event else None
        if not (stop_file.exists() or s.get('state') != 'ready' or time.time() >= (s.get('bound_end') or float('inf'))):
            _record_dead_app(s, update, known_pid=known)
        last = (read_session_raw() or {}).get('app_exit') or {}
        reply['done'] = 'exit_status' in last or 'exit_signal' in last
    elif event == 'boot':
        boot = s.get('boot') or {}
        b2 = boot_breakdown(s, s.get('home_wall'))
        if b2.get('milestones') != boot.get('milestones') or b2.get('first_ui') != boot.get('first_ui'):
            boot.update({k: b2[k] for k in ('milestones', 'first_ui', 'first_frame', 'app_proc', 'evaluate_js')})
            update(boot=boot)
            (Path(s['run']) / 'boot.json').write_text(json.dumps(boot, indent=1) + '\n')
            reply['changed'] = True
    elif event == 'repair':
        from frostline_forward import repair_names
        if s.get('prefix'):
            repair_names(s['prefix'], _forward_dir())
    elif event == 'repin':
        if DEVICE:
            _repin_follow(sid)
        reply['active'] = bool(_FOLLOW.get('active'))
    elif event == 'exec-idle':
        _exec_idle_check(s, stop_file, update)
    elif event == 'psave-control':
        c = _PeriodicSave(s, Path(s['run'])).resolve_control()
        reply['control'] = str(c) if c else ''
    else:
        reply['error'] = 'unknown event'
    print(json.dumps(reply), flush=True)
    return 0


def _supervise_resume(sid, fd, digest):
    """Back from the parked Go supervisor (same PID): 'stop' and 'runsh-exited' run the end of life exactly as the Python
    loop does; 'stay' (the worker could not use its record) goes on with the Python loop."""
    global _FRAME_LOGS
    import frostline_resident as FR
    rec = FR.read_sealed(int(fd), digest or '', 'supervise-resume')
    s = read_session()
    assert s and s['id'] == sid, 'session mismatch'
    run = Path(s['run'])
    stop_file = STATE / ('stop-' + sid)

    def update(**kw):
        supervisor_merge(sid, s, kw)
    proc = FR.AdoptedChild(int(s['runsh_pid']))
    if rec.get('event') == 'stay':
        print('frostline-resident: supervisor back in Python: %s' % rec.get('why'), flush=True)
        state = rec.get('framelogs')   # #1184 review 6: a panic hands over the follower and the periodic save as they are
        if state is None:
            try:
                state = json.loads((run / 'frames-logs' / '.resident-state.json').read_text())
            except (OSError, ValueError):
                state = None
        _FRAME_LOGS = _framelogs_restore(state)
        if _FRAME_LOGS is not None:
            _FRAME_LOGS.start()
        return supervise_tail(s, proc, stop_file, update, run, None, park=False, psave_state=rec if 'psave_next' in rec else None)
    _FRAME_LOGS = _framelogs_restore(rec.get('framelogs'))
    psave = _PeriodicSave(s, run)
    _psave_adopt(psave, rec)
    if rec.get('event') == 'claim-bound':
        _claim_bound_check(s, stop_file, update)
    if rec.get('event') in ('stop', 'claim-bound') and proc.poll() is None:
        update(state='stopping')
        psave.finish()
        stop_run(s, proc, monitor_signalled=bool(rec.get('monitor_signalled')))
    if not stop_file.exists() and s.get('state') == 'ready' and time.time() < (s.get('bound_end') or float('inf')):
        _record_dead_app(s, update)
    return _supervise_end(s, proc, stop_file, update)


def exec_busy(state=None):
    """canon4.25 goal 6: True while a `frostline exec` tool runs on this device (it holds one of the device's exec slot locks)"""
    d = (state or STATE) / 'exec-slots'
    try:
        names = [p for p in d.iterdir() if p.name.endswith('.lock')]
    except OSError:
        return False
    for p in names:
        try:
            fd = os.open(p, os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)   # an exec holds LOCK_EX
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            return True
        finally:
            os.close(fd)
    return False


def _start_ticks(pid):
    try:
        with open('/proc/%d/stat' % int(pid)) as fh:
            return int(fh.read().rsplit(')', 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def stop_execs(grace=3.0, sid=None):
    """lab 4 t86: end every `frostline exec` that still holds one of this device's slots (a tool that never returns held a
    CI runner's device 72 min and blocked `down`). The holder is the PID in exec-slots/N.json, trusted only while its /proc
    start time matches; it and its descendants get SIGTERM, then SIGKILL after GRACE s, exact PIDs only.
    REVIEW-1286 F6: with SID (the session a down stops) only that session's execs: a slot recorded for another session is left,
    and a slot from before the tagging only while the device still runs SID."""
    d = STATE / 'exec-slots'
    out = []
    try:
        locks = sorted(p for p in d.iterdir() if p.name.endswith('.lock'))
    except OSError:
        return out

    def held(p):
        try:
            fd = os.open(p, os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except OSError:
            return True
        finally:
            os.close(fd)
    for lock in locks:
        if not held(lock):
            continue
        slot = lock.name[:-len('.lock')]
        row = {'slot': slot}
        try:
            rec = json.loads((d / (slot + '.json')).read_text())
            pid, start = int(rec['pid']), rec.get('start')
        except (OSError, ValueError, KeyError, TypeError):
            row['error'] = 'holder-unknown'
            out.append(row)
            continue
        row.update(pid=pid, program=rec.get('program'))
        if sid is not None and (rec.get('session') or (read_session() or {}).get('id')) != sid:
            row.update(left_alone=True, session=rec.get('session'))   # another session's exec: not this down's to end
            out.append(row)
            continue
        if start is None or _start_ticks(pid) != start:
            row['error'] = 'holder-changed'
            out.append(row)
            continue
        victims = [pid] + [x for x in _descendants(pid) if x != pid]
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
            for v in victims:
                if v == pid and _start_ticks(pid) != start:
                    continue
                with contextlib.suppress(OSError):
                    os.kill(v, sig)
            t_end = time.time() + wait
            while time.time() < t_end and held(lock):
                time.sleep(0.1)
            if not held(lock):
                break
        row.update(killed=victims, released=not held(lock))
        out.append(row)
    return out


APP_DATA_INPUT_VERBS = {'tap', 'tap-label', 'double-tap', 'hold', 'swipe', 'pinch', 'multitouch', 'key', 'type',
                        'back', 'scroll', 'clear-text', 'rotate'}


def saved_data_holder(path, session, now=None):
    now = time.time() if now is None else now
    device = session.get('device') or _session_device(path) or 'solo'
    owner = USERS.read_owner(path.parent) if device != 'solo' else None
    last_input = None
    if session.get('run'):
        try:
            with (Path(session['run']) / 'agent-calls.jsonl').open('rb') as transcript:
                offset = max(0, transcript.seek(0, os.SEEK_END) - (256 << 10))
                transcript.seek(offset)
                for line in reversed(transcript.read().splitlines()):
                    try:
                        row = json.loads(line)
                        result = row['result']
                        if result['cmd'] in APP_DATA_INPUT_VERBS and (result.get('ok') is True or result.get('injector') == 'done'):
                            last_input = round(max(0, now - float(row['t'])), 1)
                            break
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            pass
    started = session.get('t_up')
    return {'owner': owner, 'device': device, 'session': session['id'],
            'age_s': round(max(0, now - started), 1) if started else None, 'last_input_age_s': last_input}


def stop_saved_data_holder(path, holder, store, timeout=120):
    """Send the existing supervisor stop request only to the exact session selected by the caller."""
    sid = holder['session']
    with session_lock(path):
        try:
            current = json.loads(path.read_text())
        except (OSError, ValueError):
            return False
        if (current.get('id') != sid or (current.get('app_data') or {}).get('store') != str(store)
                or (MULTI and USERS.read_owner(path.parent) != holder['owner'])):
            return False
        if supervisor_alive(current):
            by = dict(stop_requester('up: take over the saved app data this session holds', 'up'), addressed={'session': sid})
            (path.parent / ('stop-' + sid)).write_text(json.dumps(by, default=str) + '\n')
            if not current.get('stop_by'):   # REVIEW-1286 F9: the stopped session's record names who asked (the lock is held)
                tmp = path.with_name(path.name + '.tmp.%d' % os.getpid())
                tmp.write_text(json.dumps(dict(current, stop_by=by), indent=1) + '\n')
                os.rename(tmp, path)
            note_stop(current, dict(by, action='stop', session=sid))
    deadline = time.monotonic() + timeout
    while supervisor_alive(current) and time.monotonic() < deadline:
        time.sleep(0.2)
    if supervisor_alive(current):
        raise Fail('timeout', 'the stop request for %s on %s is still in progress' % (sid, holder['device']),
                   holder=holder, next=app_data_busy_next(holder['device']))
    try:
        saved = json.loads((Path(current['run']) / 'run' / 'appdata-save.json').read_text()).get('saved')
    except (OSError, ValueError, KeyError):
        saved = False
    if not saved:
        raise Fail('busy', 'session %s stopped, but Frostline could not verify that it saved its app data' % sid,
                   holder=holder, next='frostline run show %s   (inspect the stopped session before starting again)' % sid)
    return True


def app_data_holder(store, sid, bundle_id, take_over=None):
    """canon4.36 (lab 2 t104): one live session per saved home. lab 4 t96: an idle build helper of the caller's own that holds
    it is ended first (-> what was ended, or None); any other holder is refused (busy) with what to run"""
    took = None
    for _p, o in live_sessions():
        if (o.get('app_data') or {}).get('store') == str(store) and o.get('id') != sid:
            # lab 4 t96 (build note 11-17): flb's build helper (an exec-host device, Settings as host app) held a member's
            # Settings data for its 10 idle minutes and `up Preferences` answered busy. An idle helper of the caller's own
            # is ended (its data saved back first) and this launch goes on, saying so; a helper running a tool is not.
            took = take_over_exec_host(_p, o)
            if took and took.get('ended'):
                continue
            holder = saved_data_holder(_p, o)
            dev = holder['device']
            if o.get('exec_host'):
                why = ('running a build tool now' if (took or {}).get('busy') else
                       'another user\'s' if (took or {}).get('not_yours') else 'it could not be ended: %s' % (took or {}).get('error'))
                raise Fail('busy', "%s's saved data on device %s is held by flb's build helper (device %s, %s)"
                           % (bundle_id, app_data_device(), dev, why), holder=holder,
                           next='flb end-own-exec-host   (ends the helper), or wait for the build tool and run this again')
            owns = not MULTI or bool(CALLER and holder['owner'] == CALLER)
            if take_over == holder['session'] and owns and stop_saved_data_holder(_p, holder, store):
                return dict(holder, ended=True)
            age = 'age unknown' if holder['age_s'] is None else 'up %.0f s' % holder['age_s']
            idle = ('no recent input recorded' if holder['last_input_age_s'] is None else
                    'last input %.0f s ago' % holder['last_input_age_s'])
            next_step = app_data_busy_next(dev)
            if owns:
                next_step += '; retry the same up with --take-over-data %s to end that session and use its data' % holder['session']
            raise Fail('busy', "%s's saved data is in use by another session on %s (owner %s, %s, %s)"
                       % (bundle_id, dev, holder['owner'] or ('unknown' if MULTI else 'local user'), age, idle),
                       holder=holder, next=next_step)
    if take_over:
        raise Fail('busy', 'the selected session no longer holds this app data. Retry up without --take-over-data',
                   next='retry frostline up without --take-over-data')
    return took



EXEC_TAKEOVER_DOWN_S = 120   # lab 4 t96: how long `up` waits for an idle build helper it ends


def take_over_exec_host(path, o):
    """lab 4 t96: end the caller's own idle exec-host device O (session file PATH) so a launch can have the app data it holds.
    -> None (not an exec host), {'busy': True} (a tool runs on it), {'not_yours': True}, {'error': ...} or {'ended': True, ...}.
    Idle = no exec slot lock is held (checked by taking each one); a tool that starts in the moment before `down` is ended by
    down's own stop_execs, as for any down."""
    if not o.get('exec_host'):
        return None
    devdir = Path(path).parent
    if devdir.parent.name != 'devices':
        return {'error': 'not a named device'}
    if MULTI and CALLER and USERS.read_owner(devdir) != CALLER:
        return {'not_yours': True}
    slots, fds = devdir / 'exec-slots', []
    try:
        for p in (sorted(slots.iterdir()) if slots.is_dir() else []):
            if not p.name.endswith('.lock'):
                continue
            fd = os.open(p, os.O_RDONLY | os.O_CLOEXEC)
            fds.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)   # an exec holds LOCK_EX while its tool runs
            except OSError:
                return {'busy': True, 'device': devdir.name}
        last = o.get('ready_at') or o.get('t_up') or time.time()
        with contextlib.suppress(OSError):
            last = max(last, (devdir / EXEC_ACTIVITY).stat().st_mtime)
        idle = round(time.time() - last, 1)
        for fd in fds:   # released before down: down's stop_execs reads a held slot as a running tool
            os.close(fd)
        fds = []
        env = dict(os.environ)
        env.pop('FROSTLINE_DEVICE', None)
        t0 = time.time()
        try:   # down-by-session: the stop names the helper's own session, never whatever runs on that device by then
            r = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--device', devdir.name, 'down', '--json',
                                '--session', str(o.get('id')), '--why', 'up: take over the idle exec host for its saved app data'],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env, timeout=EXEC_TAKEOVER_DOWN_S)
            res = json.loads((r.stdout.strip().splitlines() or ['{}'])[-1])
        except (subprocess.TimeoutExpired, ValueError, OSError) as e:
            return {'error': 'frostline --device %s down: %s' % (devdir.name, type(e).__name__)}
        if res.get('not_current'):
            return {'error': 'device %s runs session %s now, not the helper %s: left alone' % (devdir.name, res.get('current'), o.get('id'))}
        if not res.get('ok'):
            return {'error': 'frostline --device %s down: %s' % (devdir.name, str(res.get('message') or res.get('error'))[:200])}
        return {'ended': True, 'device': devdir.name, 'idle_s': idle, 'down_s': round(time.time() - t0, 1)}
    except OSError as e:
        return {'error': '%s: %s' % (slots, e.strerror)}
    finally:
        for fd in fds:
            os.close(fd)


def exec_idle_left(s):
    """canon4.25 goal 6: seconds until an exec-host device's idle timeout (None: not an exec host, or a tool runs now)"""
    eh = s.get('exec_host')
    if not eh or exec_busy():
        return None
    last = s.get('ready_at') or s.get('t_up') or time.time()
    with contextlib.suppress(OSError):
        last = max(last, (STATE / EXEC_ACTIVITY).stat().st_mtime)
    return eh['idle_s'] - (time.time() - last)


def _exec_idle_check(s, stop_file, update):
    if not s.get('exec_host') or s.get('state') != 'ready' or stop_file.exists():
        return
    left = exec_idle_left(s)
    if left is not None and left <= 0:
        update(reason='exec-host idle for %d s' % s['exec_host']['idle_s'])
        stop_file.write_text(str(time.time()))


def roots(s):
    prefix = s.get('prefix')
    if not prefix:
        return []
    ns = os.path.dirname(prefix)
    return [prefix, ns, str(R / 'arm-dnssd' / ('task7-' + os.path.basename(ns)))]


def reap_leftovers(s):
    """lab 3 v53 L3-0299: the launch's processes still alive after its teardown (killrun --list: argv roots, descendants, and
    the device's __mldr_vchroot environment entry) are killed by exact PID, then listed again; returns (left, reaped)."""
    left = killrun(s, None)
    if not left:
        return left, []
    killrun(s, 'KILL')
    return killrun(s, None), left


def killrun(s, sig):
    rs = roots(s)
    if not rs:
        return []
    argv = ['sudo', '-n', 'python3', '-B', str(CANON / 'tools/killrun.py')] + (['--state', str(R)] if INSTALLED else []) + (['--list', 'LIST'] if sig is None else [sig]) + rs
    p = subprocess.run(argv, capture_output=True, text=True)
    if p.returncode:
        raise Fail('cleanup-failed', 'launch cleanup could not be verified; runtime processes may remain',
                   session=s.get('id'), operation=sig or 'LIST', returncode=p.returncode,
                   shutdown_resources={'runtime_stopped': None, 'private_mounts': 'unknown',
                       'retained_shared_caches': [], 'errors': ['process-inspection-or-signal-failed'],
                       'cleanup_verified': False},
                   next='ask the administrator to check cleanup helper permissions and retry down')
    return [l for l in p.stdout.splitlines() if l.startswith(('owned', sig or 'owned'))][:40]


_FRAME_LOGS = None   # this supervisor's follower of the device's service logs (frostline_framelogs.FrameLogs)


def _frame_logs_start(prefix, run):
    """The device prefix's frames/*.stderr (notifyd, pkd, tccd, kbd, hosted helpers) and *-status.txt exist only until the
    teardown, and notifyd's dropped-reply line (the first-screen stall, D228) is written nowhere else: on 2026-11-17 two
    conclusions were drawn from run records that could not contain it. The supervisor follows them into RUN/frames-logs
    (size-capped) so a stall can be read from the run record after `down`. Advisory: it never changes the session."""
    global _FRAME_LOGS
    try:
        import frostline_framelogs as FL
        _FRAME_LOGS = FL.FrameLogs(str(prefix) + '/frames', Path(run) / 'frames-logs').start()
    except Exception:   # noqa: BLE001 - advisory
        _FRAME_LOGS = None


def _frame_logs_finish():
    try:
        return _FRAME_LOGS.finish() if _FRAME_LOGS is not None else None
    except Exception as error:   # noqa: BLE001 - advisory
        return {'error': repr(error)[:200]}


def stop_run(s, proc, monitor_signalled=False):
    """End the launch early the way the app bound does: stop this run's frame monitor (exact argv: monitor.py PREFIX
    RUN/run ...), so run.sh continues into its own PID-scoped cleanup (stop_front, killrun on the run's roots).
    MONITOR_SIGNALLED (go-device-worker r4): the parked supervisor already took the last log copy and sent that SIGTERM."""
    _frame_logs_finish()   # the last copy of the device's service logs, before the teardown removes the prefix
    prefix = s.get('prefix')
    monitor = str(CANON / 'tools/monitor.py')
    for p in ([] if monitor_signalled else os.listdir('/proc')):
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


SERVICES_LEARNED = AGENT_ROOT / 'services-learned.json'   # canon4.19 goal 4


def _learned_all():
    try:
        return json.loads(SERVICES_LEARNED.read_text())
    except (OSError, ValueError):
        return {}


def _learned_forget(bid):
    """canon4.27: drop one app's learned row (up --clear-state); returns the row that was there, or None"""
    d = _learned_all()
    row = d.pop(bid, None) if bid else None
    if row is None:
        return None
    try:
        tmp = SERVICES_LEARNED.with_name('services-learned.json.%d' % os.getpid())
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True) + '\n')
        os.replace(tmp, SERVICES_LEARNED)
    except OSError:
        return None
    return row


def _learned_put(bid, row):
    d = _learned_all()
    d[bid] = dict(row, t=time.time())
    try:
        AGENT_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = SERVICES_LEARNED.with_name('services-learned.json.%d' % os.getpid())
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True) + '\n')
        os.replace(tmp, SERVICES_LEARNED)
    except OSError:
        pass


def _learn_services_at_down(s, alive):
    """canon4.19 goal 4: the learned per-app services fallback. Services stay off by default (cost +5-8 s cold). An app launched
    without them (no explicit services token) whose app process is gone by `down` is marked pending: its next launch gets them
    (FROSTLINE_SERVICES_LEARNED -> launch.py). If that launch's app is still alive at its `down`, the app keeps them (on);
    otherwise they did not help and it goes back to off for good (one retry per app, no cost for apps that live)."""
    if s.get('dev_overlay') or DEVICE in (BG_DEVICE, LS_DEVICE) or not s.get('app') or s.get('xct'):
        return None
    bid = (s.get('app') or {}).get('bundle_id')
    toks = set(re.split(r'[,+ ]+', s.get('variant') or ''))
    if not bid or toks & {'services', 'noservices', 'noautoservices'}:
        return None
    try:
        lo = (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')
    except (OSError, KeyError):
        return None
    m = re.search(r'canon4\.19 launch: services=(True|False) auto=(True|False)', lo)
    if not m or not s.get('ready_at'):
        return None
    # lab 3 v197: a launch that never ran its app teaches nothing. The supervisor writes ready (ui false, ready_at) for a launch
    # whose launch unit ended before any UI (runner_error: v196's kit missing display-link trained a row), and an unclaimed
    # standby's app is a profile it never started.
    if s.get('runner_error') or (s.get('standby') and not (s['standby'] or {}).get('claimed_at')):
        return None
    cur = _learned_all().get(bid) or {}
    on = m.group(1) == 'True'
    if s.get('services_learned') == 'pending':
        row = dict(cur, state='on' if alive else 'off', checked=s['id'])
    elif not on and not alive and not cur:
        row = {'state': 'pending', 'why': 'the app exited without the services (session %s)' % s['id']}
    else:
        return None
    _learned_put(bid, row)
    return row


def _ps_sessions(include_internal=True, *, readable=False):
    """tooling lane (audit row 7): every live session as a row for ps / down --all"""
    rows = []
    for path, s in live_sessions():
        dname = s.get('device') or _session_device(path)
        if readable and USERS.read_denial(AGENT_ROOT, dname, s):
            continue
        if dname == BG_DEVICE and not include_internal:
            continue
        rows.append({'device': dname, 'owner': USERS.read_owner(path.parent) if dname else None, 'session': s.get('id'),
                     'app': (s.get('app') or {}).get('app_name'), 'state': s.get('state'), 'prefix': s.get('prefix'),
                     't_up': s.get('t_up'), 'bound_end': s.get('bound_end'), 'supervisor_pid': s.get('supervisor_pid'),
                     'internal': dname == BG_DEVICE})
    return rows


def _forward_rows(devdir, rows):
    """review 9 I1: the host names a member maps (api.corp.internal, an SSO host) are shown to the device's owner and to
    admins only. status and ps are open to every member of a box; they keep the id, the address and the counters."""
    try:
        mine = not MULTI or USERS.is_admin(CALLER) or USERS.read_owner(Path(devdir)) == CALLER
    except Exception:   # noqa: BLE001
        mine = False
    if mine:
        return rows
    return [{k: v for k, v in r.items() if k not in ('name', 'name_mapped', 'name_why', 'names_limited')} for r in rows]


def cmd_ps(a):
    return host_reads.ps(a, CommandHost(globals(), entry_file=__file__))


def cmd_down(a):
    return LIFECYCLE.down(a, CommandHost(globals(), entry_file=__file__))


def shutdown_resources(s, left=None):
    """Report the selected session only; ended is not evidence of resource cleanup."""
    import frostline_shutdown as shutdown
    runtime_stopped = None
    errors = []
    try:
        if roots(s):
            runtime_stopped = not (killrun(s, None) if left is None else left)
        else:
            errors.append('process-roots-unavailable')
    except (Fail, OSError):
        errors.append('process-inspection-unavailable')
    run = own_app_run(s)
    if run and ((s.get('boot_id') and s['boot_id'] != _boot_id())
                or _run_created(run) < s.get('t_up', float('inf')) - 2):
        run = None
    out = shutdown.inspect(R, s, run, runtime_stopped, custody=bool(globals().get('INSTALLED', True)))   # canon4.36: the lab route keeps no protected views (strict when unknown)
    out['errors'].extend(errors)
    out['cleanup_verified'] = out['cleanup_verified'] and not errors
    return out


def _same_session(s):
    """lab 3 v198 (REVIEW-1266 P2-6): the current record when it is still S's session, else S (a successor is not this down's)"""
    cur = read_session()
    return cur if cur and cur.get('id') == s.get('id') else s



# ---- down-by-session (REVIEW-1263 F4/F5, the B8 "stop requested" kill): a stop names the session it means, and says who asked
STOP_REQUESTS = 'stop-requests.jsonl'   # RUN/: one line per stop asked of the session, honoured or refused
STOP_REQUESTS_MAX_BYTES = 256 << 10   # REVIEW-1286 F7: a retry loop of refused stops cannot fill the state filesystem


def _proc_ppid_uid(pid):
    try:
        text = Path('/proc/%d/status' % pid).read_text()
        f = dict(line.split(':', 1) for line in text.splitlines() if ':' in line)
        return int(f['PPid'].split()[0]), int(f['Uid'].split()[0])
    except (OSError, ValueError, KeyError, IndexError):
        return None, None


def _proc_comm(pid):
    try:
        return re.sub(r'[^\w.+-]', '?', Path('/proc/%d/comm' % pid).read_text().strip())[:16] or None
    except (OSError, TypeError):
        return None


def _why_text(why):
    """--why in a stop record: one capped line, secret shapes scrubbed (the internal callers pass fixed words)"""
    if not why:
        return None
    text = ' '.join(str(why).split())[:160]
    with contextlib.suppress(Exception):
        import frostline_report as FR
        text = FR.scrub_text(text)[:160]
    return text or None


def stop_requester(why=None, verb='down'):
    """who asks for a stop, in as little as names it (REVIEW-1286 F4: no command lines, which carry tokens and signed URLs, and
    no ancestors beyond the parent's command name): this process's pid and uid, the command and verb, the parent's command
    name, the member on a shared box, and why in the caller's words. Kept in the session record (stop_by) and in
    RUN/stop-requests.jsonl, so a stop nobody expected names its source (B8: the session keeper of an earlier MCP connection)"""
    me = os.getpid()
    ppid, uid = _proc_ppid_uid(me)
    return {'t': round(time.time(), 3), 'why': _why_text(why), 'caller': CALLER, 'pid': me, 'uid': uid,
            'command': (os.path.basename(sys.argv[0] if sys.argv else '') or 'frostline')[:40], 'verb': verb,
            'parent': _proc_comm(ppid) if ppid else None}


def stop_by_brief(by):
    """the stop record in one short dict for an answer (up's launch-failed, status)"""
    if not isinstance(by, dict):
        return None
    return {k: by.get(k) for k in ('why', 'addressed', 'pid', 'uid', 'caller', 'command', 'verb', 'parent')}


def own_launch_session(answer):
    """REVIEW-1286 F8: the session a child `up` of this command started, from its answer, or None when it started none (refused
    busy or for any other reason before a launch, no answer). A command stops only a session it started, and by that id
    (`down --session SID`): never the device after its own `up` failed, which would stop whoever made it fail"""
    if not isinstance(answer, dict) or not (answer.get('ok') or answer.get('error') in ('launch-failed', 'timeout')):
        return None
    sid = answer.get('session')
    return sid if isinstance(sid, str) and sid else None


def down_own(sid, why):
    """the argv tail of a `down` of a session this command started (see own_launch_session); None: there is nothing of its own"""
    return ['down', '--session', sid, '--why', why] if sid else None


def note_stop(s, entry):
    """append one stop request (honoured or refused) to the session's run folder; advisory, never fails the caller.
    REVIEW-1286 F7: 0600, never through a symlink or onto anything but a regular file, and capped at STOP_REQUESTS_MAX_BYTES"""
    run = (s or {}).get('run')
    if not run:
        return
    with contextlib.suppress(OSError, TypeError, ValueError):
        line = (json.dumps(entry, separators=(',', ':'), default=str) + '\n').encode()
        fd = os.open(os.path.join(run, STOP_REQUESTS), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and st.st_size + len(line) <= STOP_REQUESTS_MAX_BYTES:
                os.write(fd, line)
        finally:
            os.close(fd)


def session_started(s):
    """when the session's present occupant began: its `up`, or the warm claim that turned a standby into this app's session"""
    return max(s.get('t_up') or 0, (s.get('standby') or {}).get('claimed_at') or 0)


def _epoch_text(t):
    try:
        return time.strftime('%H:%M:%S', time.gmtime(t))
    except (OverflowError, OSError, ValueError):
        return str(t)


def down_mismatch(a, s):
    """why a down that names its session (--session SID), its time (--started-before T, the keeper) or an unclaimed standby
    (--only-unclaimed, down --all's row of one) must leave the device's present session alone; None when it is the one meant (or the
    down names none of these: a person's `down` means whatever is there)"""
    want, before = getattr(a, 'session', None), getattr(a, 'started_before', None)
    dev = DEVICE or 'default'
    if want and (not s or s.get('id') != want):
        return 'session %s is not on device %s now (%s)' % (want, dev, ('it runs session %s' % s['id']) if s else 'no session')
    if before is not None and s and session_started(s) > before:
        return 'session %s on device %s began at %s, after %s: a stop meant for an earlier session leaves it alone' % (
            s.get('id'), dev, _epoch_text(session_started(s)), _epoch_text(before))
    if getattr(a, 'unclaimed', False) and s and (s.get('standby') or {}).get('claimed_at'):
        return 'the standby %s on device %s was claimed for %s at %s: a stop meant for the unclaimed standby leaves it alone' % (
            s.get('id'), dev, (s['standby'].get('claim_bundle_id') or 'an app'), _epoch_text(s['standby']['claimed_at']))
    return None


def _down_addressed(a):
    out = {}
    if getattr(a, 'session', None):
        out['session'] = a.session
    if getattr(a, 'started_before', None) is not None:
        out['started_before'] = a.started_before
    if getattr(a, 'unclaimed', False):
        out['unclaimed'] = True
    return out or {'device': DEVICE or 'default'}


@contextlib.contextmanager
def _standby_claim_held(s, timeout):
    """REVIEW-1286 F2: `up --warm` holds STATE/standby-claim.lock while it stages and claims the standby (same session id, a new
    app). A down of a standby session takes it too, so it sees a claim whole: not begun (it stops the standby) or done (a claimed
    app with claimed_at, which a stop meant for the standby leaves alone), never half-staged. Other sessions: no lock."""
    if not (s or {}).get('standby'):
        yield False
        return
    fd = os.open(STATE / 'standby-claim.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        deadline = time.monotonic() + max(float(timeout or 0), 1.0)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Fail('busy', 'a warm claim of the standby on this device is in progress: nothing was stopped',
                               next='frostline %sdown   (again, once the claim is done)' % ('--device %s ' % DEVICE if DEVICE else ''))
                time.sleep(0.1)
        yield True
    finally:
        os.close(fd)


def _down_ask(a, s, by):
    """the part of `down` that decides and asks: -> (answer, None) when it is done here (not the session meant, or already ended),
    else (None, (s, stopped_execs, alive_at_down, out_audio)) once the stop is asked of the session S"""
    miss = down_mismatch(a, s)
    if miss:   # down-by-session: a stop for a session that is no longer current is a no-op that says so
        note_stop(s, dict(by, action='refused', session=(s or {}).get('id'), message=miss))
        return {'ok': True, 'already': True, 'not_current': True, 'session': getattr(a, 'session', None), 'current': (s or {}).get('id'),
                'current_state': (s or {}).get('state'), 'message': miss + ': nothing was stopped'}, None
    if not s:
        raise Fail('no-session', 'no frostline session', shutdown_resources={
            'runtime_stopped': None, 'private_mounts': 'unknown', 'retained_shared_caches': [],
            'errors': ['no-session'], 'cleanup_verified': False})
    if s.get('state') in ('ended', 'failed') and not supervisor_alive(s):
        stopped_execs = stop_execs(sid=s['id'])   # lab 4 t86; REVIEW-1286 F6: only this session's
        left, reaped = reap_leftovers(s)   # lab 3 v53 L3-0299
        out = {'ok': not left, 'session': s['id'], 'state': s['state'], 'already': True, 'leftover': left, 'reaped': reaped}
        if stopped_execs:
            out['execs_stopped'] = stopped_execs
            out['ok'] = out['ok'] and all(r.get('released') or r.get('left_alone') for r in stopped_execs)
        out['shutdown_resources'] = shutdown_resources(s, left)
        out['ok'] = out['ok'] and out['shutdown_resources']['cleanup_verified']
        if s.get('doctor') and not os.path.exists(os.path.join(s['run'], 'doctor', 'doctor.json')):
            out['doctor'] = run_doctor(s)
        return out, None
    stopped_execs = stop_execs(sid=s['id'])   # lab 4 t86: a stuck exec must not keep the device (or this down) waiting; F6: this session's
    alive_at_down = app_pid(s) is not None   # canon4.19 goal 4 (learned services)
    out_audio = _keep_audio(s)   # lab 2 C109: before the stop (the teardown removes the device's frames)
    if s.get('standby') and (own := own_app_run(s)) is not None:
        try:
            cfd, _ = control_dir(own)
            try:
                fcntl.flock(cfd, fcntl.LOCK_EX)
                control_write(cfd, 'teardown', {'t': time.time()})
            finally:
                os.close(cfd)
        except (Fail, OSError):
            pass   # run.sh also publishes teardown when the supervisor stops it
    (STATE / ('stop-' + s['id'])).write_text(json.dumps(by, default=str) + '\n')
    # REVIEW-1286 F9: the first stop asked is the one that ended it; a second down during the teardown does not rename it
    write_session(dict(s, stop_by=by), fields=('stop_by',))   # merged only while the record is still this session's
    note_stop(s, dict(by, action='stop', session=s['id']))
    return None, (s, stopped_execs, alive_at_down, out_audio)


def _keep_audio(s):
    """lab 2 C109: the device's audio capture (frames/audio, removed with the device's frames at teardown) is copied to RUN/audio
    at down, before the stop: device.wav is copied with its header rewritten for the bytes on disk (frostline_audio.copy)"""
    try:
        src = Path(s['frames']) / 'audio'
        if not (src / 'device.wav').is_file() or not s.get('run'):
            return None
        dst = Path(s['run']) / 'audio'
        dst.mkdir(exist_ok=True)
        import frostline_audio as FA
        FA.copy(src, dst / 'device.wav')
        if (src / 'device.json').is_file():
            shutil.copyfile(src / 'device.json', dst / 'device.json')
        return {'dir': str(dst), 'bytes': (dst / 'device.wav').stat().st_size}
    except (OSError, KeyError) as error:   # advisory, never fails down
        return {'error': repr(error)[:200]}


def _trace_abort(s):
    """lab 4 L4-0143: a session that started a first-touch tracer and ends without having created its stop file (no first UI)
    tells the tracer to quit without a record (readahead.trace polls STOP.abort)"""
    stop = s.get('readahead_trace_stop')
    if stop and not s.get('first_ui') and not os.path.exists(stop):
        try:
            Path(stop + '.abort').touch()
        except OSError:
            pass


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


def _metro_is_forward(metro_url):
    """lab 5 r18: is HOST of --metro-url this device's own forward address (frostline forward 8081 on the laptop)?"""
    try:
        import frostline_forward as FWD
        return bool(metro_url) and metro_url.rsplit(':', 1)[0] == FWD.device_address(str(AGENT_ROOT), DEVICE)
    except Exception:   # noqa: BLE001  (a kit without forward)
        return False


def _require_metro_forward(metro_url):
    """Reject a launch aimed at this device's forward address if the forward is absent."""
    if not _metro_is_forward(metro_url):
        return
    import frostline_forward as FWD
    address, port = metro_url.rsplit(':', 1)
    if any(row['address'] == address and row['port'] == int(port) for row in FWD.listing(SESSION.parent / 'forward')):
        return
    raise Fail('metro-forward-missing', 'No live forward for Metro at %s on this device.' % metro_url,
               next='On your laptop: frostline forward %s, then retry up.' % port)


def metro_route(run, live=False):
    """lab 5 r18 (founder report 11-18): how this launch reaches Metro and whether Metro answers, for the launch result
    and `status`. None for a launch without Metro. live=True asks the front again now (status); otherwise the answer run.sh
    recorded when the front started."""
    run = Path(run) / 'run'
    try:
        d = json.loads((run / 'metro-direct.json').read_text())
        return {'route': 'direct', 'url': 'http://' + d['direct'], 'answering': None,
                'note': 'the app goes straight to %s (your forward): only the device can reach it, so the box cannot check it. '
                        'On the laptop: frostline forward ls shows its connections' % d['direct']}
    except (OSError, ValueError, KeyError):
        pass
    try:
        front = json.loads((run / 'metro-front.json').read_text())
    except (OSError, ValueError):
        return None
    out = {'route': 'front', 'front_port': front.get('port'), 'upstream': front.get('upstream'),
           'device': front.get('device'), 'answering': None}
    try:   # lab 5 r19: the prewarm of the exact bundle variant (run.sh waits for it before the app starts)
        pw = json.loads((run / 'metro-prewarm.json').read_text())
        out['prewarm'] = {k: pw[k] for k in ('state', 'seconds', 'bytes', 'modules_total', 'variant', 'error', 'reason') if pw.get(k) is not None}
    except (OSError, ValueError):
        pass
    try:   # lab 5 r24: the front's ready signal (the manifest it holds; run.sh opens the launcher only after it)
        rd = json.loads((run / 'metro-ready.json').read_text())
        out['ready'] = {k: rd[k] for k in ('state', 'detail') if rd.get(k) is not None}
    except (OSError, ValueError):
        pass
    got = None
    if live:
        try:
            import urllib.request
            with urllib.request.urlopen('http://127.0.0.1:%d/__frostline/upstream' % int(front['port']), timeout=8) as r:
                got = json.loads(r.read().decode())
        except Exception:   # noqa: BLE001  (the front ends with the launch's monitor bound, or is an older kit's)
            got = None
    if got is None:
        try:
            got = json.loads((run / 'metro-upstream.json').read_text())
            if live:
                out['checked'] = 'at launch'
        except (OSError, ValueError):
            got = None
    if got:
        out.update(answering=bool(got.get('answering')), packager=got.get('packager'))
        if live and isinstance(got.get('app'), dict):   # lab 5 r19: what the app's own manifest and bundle requests came to
            for k in ('bundle', 'manifest'):
                v = got['app'].get(k)
                if v:
                    out[k] = {x: v[x] for x in ('state', 'seconds', 'bytes', 'status', 'error', 'closed_by_app') if v.get(x) is not None}
        if not got.get('answering'):
            up = str(front.get('upstream') or '')
            out['error'] = got.get('error') or 'Metro does not answer at %s' % up
            out['next'] = ('start Metro at %s (npx expo start --dev-client --port %s), or launch against the address it really listens on: '
                           'frostline up APP --metro-url HOST:PORT. Metro on your laptop: frostline forward PORT there, then '
                           '--metro-url ADDRESS:PORT with the address it prints (frostline help react-native)' % (up, up.rsplit(':', 1)[-1]))
        elif got.get('packager') is False:
            out['note'] = 'something answers HTTP at %s but it does not look like Metro (no packager-status:running)' % front.get('upstream')
    return out


DEV_LAUNCHER_LABELS = {'Development Build', 'DEVELOPMENT SERVERS', 'Enter URL manually', 'No development servers found'}
BUNDLE_ALERT_RX = re.compile(r'(?i)error loading app|failed to connect to|could not connect to (the )?development server|'
                             r'no bundle url present|no script url provided|unable to load script')
BUNDLE_REDBOX_RX = re.compile(r'(?i)could not connect to (the )?development server|no bundle url present|no script url provided|'
                              r'unable to load script')
METRO_LAUNCHER_CONFIRM_S, METRO_FIRST_REQUEST_S = 2.0, 8.0


def metro_screen(nodes):
    """lab 5 r19 (DJ trace audit L5-1/L5-2): what a React Native dev client shows, from its tree.
    {'alert': 'Title: message'} = an error sheet about the bundle (expo-dev-launcher's "Error loading app / Failed to connect
    to ...", React Native's "Could not connect to development server"); {'launcher': True} = expo-dev-launcher's home (the app's
    JavaScript is not loaded; with a start URL that failed it shows no error at all); {} = anything else (the app)."""
    vis = [n for n in nodes if n.get('vis', True)]
    labels = [str(n.get('label') or n.get('text') or '') for n in vis]
    out = {}
    if len(DEV_LAUNCHER_LABELS.intersection(labels)) >= 2:
        out['launcher'] = True
    alerts = {n.get('i') for n in vis if 'AlertController' in (n.get('cls') or '')}
    if alerts:
        by_i = {n.get('i'): n for n in nodes}
        text = []
        for n in vis:
            p, hops = n.get('p'), 0
            while p is not None and p != -1 and p not in alerts and hops < 40:
                p, hops = (by_i.get(p) or {}).get('p'), hops + 1
            t = str(n.get('label') or n.get('text') or '')
            if p in alerts and t and not n.get('button') and t not in text and 'ActionView' not in (n.get('cls') or ''):
                text.append(t)
        if not text:
            text = [str(n.get('label') or '') for n in vis if n.get('i') in alerts and n.get('label')][:1]
        joined = ': '.join(text[:2])
        if joined and (BUNDLE_ALERT_RX.search(joined) or out.get('launcher')):
            out['alert'] = joined[:400]
    if 'alert' not in out:
        red = [t for t in labels if BUNDLE_REDBOX_RX.search(t)]
        if red:
            out['alert'] = red[0][:400]
    return out


def _metro_front_app(port):
    """what the per-run Metro front saw of the app's manifest and bundle requests (None: an older front, or it has ended)"""
    try:
        import urllib.request
        with urllib.request.urlopen('http://127.0.0.1:%d/__frostline/app' % int(port), timeout=5) as r:
            d = json.loads(r.read().decode())
        return d if isinstance(d, dict) and 'bundle_active' in d else None
    except Exception:   # noqa: BLE001
        return None


def metro_event(run, level, kind, message):
    """one row in the run's metro-events.jsonl (shown by `frostline logs`)"""
    try:
        with open(Path(run) / 'run' / 'metro-events.jsonl', 'a') as f:
            f.write(json.dumps({'t': round(time.time(), 3), 'level': level, 'kind': kind, 'message': message[:1000]}) + '\n')
    except OSError:
        pass


def metro_events(run):
    rows = []
    try:
        for l in (Path(run) / 'run' / 'metro-events.jsonl').read_text(errors='replace').splitlines()[-400:]:
            try:
                r = json.loads(l)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get('message'):
                rows.append({'t': r.get('t'), 'level': r.get('level') or 'info', 'kind': r.get('kind') or 'metro', 'message': str(r['message'])[:2000]})
    except OSError:
        pass
    return rows


def _logs_metro_rows(s, a, filtered=True):
    """lab 5 r19 (DJ audit L5-2): the run's Metro events as `logs` rows (not with --cursor: that is a byte offset in the
    app's console file). filtered: apply --since/--level/--grep/--tail here (the caller has no rows of its own)."""
    if a.cursor is not None or not s.get('run'):
        return []
    ev = metro_events(s['run'])
    if a.since is not None:
        ev = [r for r in ev if (r.get('t') or 0) >= time.time() - a.since]
    if filtered:
        if getattr(a, 'level', None):
            rank = {v: k for k, v in JS_LEVELS.items()}
            ev = [r for r in ev if rank.get(r['level'], -1) >= rank[a.level]]
        if a.grep:
            rx = re.compile(a.grep)
            ev = [r for r in ev if rx.search(r['message'])]
        if a.tail:
            ev = ev[-a.tail:]
    return ev


def _logs_on_screen(s, out):
    """lab 5 r19 (L5-2): the dev launcher logs nothing when a bundle does not load; `logs` says what the screen shows then"""
    try:
        if s.get('state') == 'ready' and s.get('run') and metro_route(s['run']):
            scr = metro_screen(get_tree(s).get('nodes', []))
            if scr:
                out['on_screen'] = scr.get('alert') or ('the dev launcher: the app\'s JavaScript is not loaded (a start URL that '
                                                        'fails shows no error there)')
    except Exception:   # noqa: BLE001
        pass


def metro_app_check(s, run, m, deadline, read_tree=None, front=None, sleep=None, clock=None):
    """lab 5 r19 (DJ trace audit L5-1): after first UI of a Metro launch, did the app load its JavaScript?
    -> {'loaded': True, 'metro': {...}} or {'loaded': False, 'shows', 'message', 'next', 'metro': {...}}. The DJ session got ok
    from `up` four times with the app on the dev launcher. The tree says what the app shows (metro_screen); the front says
    whether a download is still running, so a slow bundle is waited for and a finished failure is not."""
    read_tree = read_tree or (lambda: get_tree(s).get('nodes', []))
    is_front = m.get('route') == 'front' and m.get('front_port')
    front = front or ((lambda: _metro_front_app(m['front_port'])) if is_front else (lambda: None))
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    t0, since = clock(), None
    while True:
        app = front()
        scr = metro_screen(read_tree())
        asked = bool(app and (app.get('manifest') or app.get('bundle')))
        busy = bool(app and (app.get('bundle_active') or (app.get('manifest') or {}).get('state') == 'loading'))
        now = clock()
        info = {}
        if app:
            info = {k: {x: v[x] for x in ('state', 'seconds', 'bytes', 'status', 'error', 'closed_by_app') if v.get(x) is not None}
                    for k, v in (('bundle', app.get('bundle')), ('manifest', app.get('manifest'))) if v}
        if scr.get('alert') and not busy:
            break
        if scr.get('launcher'):
            if busy:
                since = None
            else:
                since = since if since is not None else now
                grace = METRO_FIRST_REQUEST_S if (app is not None and not asked) else METRO_LAUNCHER_CONFIRM_S
                if now - since >= grace:
                    break
        elif not scr.get('alert') and not busy:
            b = (app or {}).get('bundle') or {}
            if b.get('state') == 'failed' and b.get('status') and not b.get('closed_by_app'):
                # Metro itself refused the bundle (a module that does not resolve, a syntax error): the screen is React
                # Native's red error screen, whose first label is Metro's sentence
                scr['alert'] = ' '.join(next((str(n.get('label') or n.get('text')) for n in read_tree() if n.get('vis', True)
                                              and (n.get('label') or n.get('text')) and not n.get('button')), 'an error screen')
                                        .split('\n\n')[0].split())[:300]
                break
            return {'loaded': True, 'metro': dict(info, app='loaded')}
        if now >= deadline:
            break
        sleep(0.5)
    url = m.get('url') or ('http://%s' % m.get('upstream') if m.get('upstream') else 'Metro')
    if m.get('route') == 'direct' and not scr.get('alert'):   # the box cannot see the laptop: name the usual cause
        m = dict(m, error='this address is your forward: it carries nothing unless the forward is up on the laptop and Metro runs '
                          'there (a forward ends at frostline down). On the laptop: frostline forward ls, then frostline forward PORT')
    why = ((app or {}).get('bundle') or {}).get('error') or ((app or {}).get('manifest') or {}).get('error') \
        or (m.get('prewarm') or {}).get('error') or m.get('error')
    if busy:
        shows = 'still downloading the bundle'
        msg = ('the app is still downloading its JavaScript from %s after %d s' % (url, now - t0))
        nxt = 'frostline wait-for LABEL --timeout 120   (a label of your first screen); frostline status shows metro.bundle'
    else:
        shows = scr.get('alert') or 'the dev launcher ("No development servers found" / its server list), with no error on screen'
        msg = ('the app did not load its JavaScript from %s: it shows "%s"' % (url, scr['alert']) if scr.get('alert') else
               'the app did not load its JavaScript from %s and is on the dev launcher (expo-dev-launcher shows no error when its '
               'start URL fails)' % url)
        if why:
            msg += '. Metro\'s side: %s' % why
        nxt = ((m.get('next') + '; then frostline relaunch   (same device, no new boot)') if m.get('answering') is False and m.get('next')
               else 'frostline logs   (what Metro answered); fix it, then frostline relaunch   (same device, no new boot)')
        metro_event(run, 'error', 'dev-launcher', 'the app shows: %s%s' % (shows, ('. ' + why) if why else ''))
    return {'loaded': False, 'shows': shows, 'message': msg, 'next': nxt, 'metro': dict(info, app='loading' if busy else 'not-loaded')}


def cmd_status_config():
    return dict(CFG.as_dict(), resources=FC.resources(CFG))


def cmd_devices(a):
    return host_reads.devices(a, CommandHost(globals(), entry_file=__file__))


CACHE_RETRY = 'frostline setup   (retry the shared cache build), then frostline wait --for cache-ready'
CACHE_TOOLS_REPAIR = 'frostline setup --runtime-tools --runtime-tools-dmg /path/to/runtime.dmg'
CACHE_WARNING_PREFIX = 'frostline: launching uncached ('


def _cache_tools_problem():
    if INSTALLED:
        try:
            base = json.loads((R / 'machine.json').read_text())['runtime_base']['path']
            tools = Path(base + '.tools')
            if not tools.is_dir() or not os.access(tools, os.R_OK | os.X_OK):
                return 'runtime cache tools missing or unreadable at %s' % tools
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None


def _cache_failure(rec):
    result = rec.get('result') or {}
    reason = (result.get('message') or (result.get('dyld_cache') or {}).get('reason')
              or 'the shared cache was not admitted and the build recorded no reason')
    return ' '.join(str(reason).split())[:400]


def _cache_launch_warning(variant, xct=False, ui_test=False, generic_app=True):
    if DEVICE in (BG_DEVICE, LS_DEVICE):
        return None
    tokens = set((variant or '').split('+'))
    if 'nodyldcache' in tokens:
        reason, fix = 'nodyldcache variant', 'remove nodyldcache from --variant'
    elif 'nortbase' in tokens:
        reason, fix = 'nortbase variant', 'remove nortbase from --variant'
    elif not generic_app:
        reason, fix = 'this launch does not request a shared cache', 'launch an added app or pass --app'
    elif any(os.environ.get(k) == 'off' for k in ('FROSTLINE_DYLD_CACHE', 'FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CACHE')):
        reason, fix = 'FROSTLINE_DYLD_CACHE=off', 'enable the shared cache and run frostline setup'
    elif xct and os.environ.get('FROSTLINE_XCT_DYLD_CACHE', os.environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_XCT_DYLD_CACHE')) == 'off':
        reason, fix = 'FROSTLINE_XCT_DYLD_CACHE=off', 'enable the XCTest shared cache'
    elif not INSTALLED:
        return None
    elif missing := _cache_tools_problem():
        reason, fix = missing, CACHE_TOOLS_REPAIR
    else:
        rec = _bg_record()
        if rec.get('state') == 'done' or ((rec.get('result') or {}).get('dyld_cache') or {}).get('state') == 'admitted':
            return None
        if rec.get('state') == 'failed':
            reason, fix = _cache_failure(rec), (rec.get('result') or {}).get('next') or CACHE_RETRY
        elif _bg_building() or BG_WANT.exists() or _bg_starting():
            reason, fix = 'the shared-cache build has not finished', 'frostline wait --for cache-ready'
        else:
            reason, fix = 'no completed shared-cache build', CACHE_RETRY
    risk = '; UI tests can fail with "has not loaded accessibility"' if ui_test else ''
    warning = '%s%s)%s. Fix: %s' % (CACHE_WARNING_PREFIX, reason, risk, fix)
    print(warning, file=sys.stderr, flush=True)
    return warning


def _admitted_shared_cache():
    """Read the same current-kit admission index that the native runner records after admit()."""
    if any(os.environ.get(key) == 'off' for key in ('FROSTLINE_DYLD_CACHE', 'FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CACHE')):
        return None
    if _cache_tools_problem():
        return None
    root = CFG.protected / 'dyld'
    try:
        machine = json.loads((R / 'machine.json').read_text())
        kit = json.loads(RECIPE.read_text())
        if machine['kit_recipe_sha256'] != kit['kit']['recipe_content_sha256']:
            return None
        derived = machine['derived']['runtime']
        base = machine['runtime_base']['receipt_sha256']
        manifest = (CFG.home / 'KIT-MANIFEST.sha256').read_bytes()
        kit_id = 'manifest:' + hashlib.sha256(manifest).hexdigest()
        key = json.loads((root / 'kit-generations.json').read_text())[kit_id]['key']
        if not re.fullmatch(r'[0-9a-f]{64}', key):
            return None
        directory = root / key
        receipt_path = directory / 'receipt.json'
        if receipt_path.is_symlink():
            return None
        receipt = json.loads(receipt_path.read_text())
        generation = receipt['generation']
        if receipt['kind'] != 'frostline-derived-dyld-cache':
            return None
        runtime_receipt = (Path(derived['path']) / 'receipt.json').read_bytes()
        if hashlib.sha256(runtime_receipt).hexdigest() != derived['receipt_sha256']:
            return None
        if (generation['runtime_manifest'], generation['base_receipt']) != (
                json.loads(runtime_receipt)['manifest_sha256'], base):
            return None
        if hashlib.sha256(json.dumps(generation, sort_keys=True, separators=(',', ':')).encode()).hexdigest() != key:
            return None
        files = receipt['files']
        if not files or any(Path(row['name']).name != row['name'] or
                            (directory / row['name']).stat().st_size != row['bytes'] for row in files):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return key


def _shared_cache_state(s=None):
    """Current admission and historical launch state, alongside background job status."""
    if not INSTALLED:
        return {'state': 'lab route'}
    out = {}
    try:
        runs = [s] if s else []
        if not runs:
            for sp in sorted(session_files(), key=lambda p: p.stat().st_mtime, reverse=True):
                x = json.loads(sp.read_text())
                if x.get('device') != BG_DEVICE and x.get('app_run'):
                    runs = [x]
                    break
        dc = ((_launch_caches(own_app_run(runs[0])) or {}).get('dyld_cache') or {}) if runs else {}
        out['last_launch'] = dc.get('state')
    except (OSError, ValueError, KeyError, TypeError):
        out['last_launch'] = None
    rec = _bg_record()
    out['background'] = rec.get('state')
    if rec.get('state') == 'building' and not _bg_building():   # canon4.25: a killed build's record; the holder says what runs
        out['background'] = 'interrupted' if not _bg_busy() else 'order pass'
    out['build_queued'] = BG_WANT.exists()
    if admitted := _admitted_shared_cache():
        out.update(admitted_key=admitted, note='the shared cache is admitted for new launches')
    elif rec.get('state') in ('failed', 'unavailable'):
        result = rec.get('result') or {}
        missing = _cache_tools_problem() if result.get('up_ok') and not result.get('dyld_cache') and not result.get('message') else None
        reason = missing or _cache_failure(rec)
        repair = result.get('next') or (CACHE_TOOLS_REPAIR if missing else CACHE_RETRY)
        out.update(background='failed', uncached=True, reason=reason, note='cache: failed (%s), launches are uncached' % reason, next=repair)
    else:
        out['uncached'] = True
        out['note'] = ('launches run without the shared cache (slower) until the background build finishes'
                       if _bg_building() or out['build_queued'] else
                       'launches run without the shared cache (slower); the next `frostline up` starts its build')
    return out


def _background_state():
    """tooling lane (audit row 11): the background job for status and wait: which one runs, since when, an eta from the last
    one, and whether launches use the shared cache now"""
    import frostline_wait as FW
    if not INSTALLED:
        return {'job': None, 'running': False, 'queued': False, 'note': 'lab route: no background jobs'}
    try:
        holder = json.loads(BG_HOLDER.read_text())
    except (OSError, ValueError):
        holder = None
    rec = _bg_record()
    busy = _bg_busy()
    bg = FW.background(holder, busy, rec, BG_WANT.exists())
    if _bg_starting() and not busy:
        bg.update(job='shared-cache build', running=True)
    # The cache result is final even if this process still holds the lock for order or registration work.
    bg['build_running'] = bool(bg.get('job') == 'shared-cache build' and bg['running'] and not (
        holder and holder.get('pid') == rec.get('pid') and rec.get('state') in ('done', 'failed')))
    return bg


def _cache_build_running(bg):
    return bg.get('build_running', bg.get('running') and (bg.get('job') or '').startswith('shared-cache'))


def _cache_ready(sc):
    if sc.get('state') == 'lab route':
        return None
    return bool(sc.get('admitted_key'))

WAIT_GRACE_S = 8.0   # how long `wait --for first-ui|ready` lets an `up` started beside it publish its session


def cmd_wait(a):
    return CONDITIONS.wait(a, CommandHost(globals(), entry_file=__file__))


# render cost of a native frame, ms (typical for an 8-core arm64 box: lab 3 v152 measured 56-57 at 3x and 27 at 2x; tooling measured 41-43 at 3x on
# lab-clean2, 2026-11-19; presented frames are the compositor's own, under 5): an agent plans a take with these before it starts one
STATUS_RENDER_MS = {'presented': 5, 'native_2x': 27, 'native_3x': 43}


def status_limits(s=None):
    """rule 5 (direction note): what a take and the session can still do, as data the agent reads before it plans: time left (host and app
    seconds), the take limit (the host cap, and what it is in app seconds at this scale), the size of a frame at each scale and the default
    --max-mb, what a frame costs to render, and the kit release"""
    import frostline_record as REC
    n = session_time_scale(s) if s else 1
    sw, sh = screen_size(s)
    px = sw * sh * 4
    out = {'take': {'max_host_s': REC.MAX_SECONDS, 'max_app_s': round(REC.MAX_SECONDS / float(n), 1), 'max_mb_default': 4096,
                    'frame_mb': {'presented': round(px / 1e6, 2), 'native_2x': round(px * 4 / 1e6, 1), 'native_3x': round(px * 9 / 1e6, 1)},
                    'render_ms_typical': dict(STATUS_RENDER_MS)},
           'time_scale': n, 'kit': kit_version().get('release')}
    bound = (s or {}).get('bound_end')
    if bound and (s or {}).get('state') not in ('ended', 'failed'):
        left = max(0.0, bound - time.time())
        out['time_left'] = {'host_s': round(left, 1), 'app_s': round(left / float(n), 1)}
    return out


def _probe() -> NP.Probe:
    return NP.Probe(live_session, text_cmd, Fail, DEVICE, USERS.user_uid(CALLER) if CALLER else os.getuid())


def net(a: argparse.Namespace) -> NP.Record:
    return _probe().run(a)


# ------------------------------------------------------------------------------------------------ agent commands

def native_frame(s, scale=0, timeout=30.0):
    """lab 3 v126: one render of the current screen at N (1..3; 0 = the scale the app sees) by DisplayHost's render lane:
    (rgba, w, h, info). It writes /frames/frostline-native-shot.req and waits for frostline-native-shot-<seq>.json/.bgra
    (genuine_ca_output.m renderNativeShot). The presented frame, recordings and the 1x screenshot are untouched."""
    fr = frames(s)
    seq = time.time_ns() // 1000 % 2000000000
    tmp = fr / ('.frostline-native-shot-%d.req' % seq)
    tmp.write_text('%d %d\n' % (seq, scale))
    os.replace(tmp, fr / 'frostline-native-shot.req')
    js, data = fr / ('frostline-native-shot-%d.json' % seq), fr / ('frostline-native-shot-%d.bgra' % seq)
    deadline = time.time() + timeout
    while not js.exists():
        if time.time() > deadline:
            with contextlib.suppress(OSError):
                (fr / 'frostline-native-shot.req').unlink()
            raise Fail('timeout', 'DisplayHost did not answer the native screenshot in %.0f s (a kit before lab 3 v126 has no '
                       'native screenshots)' % timeout)
        time.sleep(0.05)
    info = json.loads(js.read_text())
    try:
        if not info.get('ok'):
            raise Fail('device-failed', 'native screenshot failed: the device answered %s' % info.get('error'), next='frostline status   (is the app still up?), then frostline screenshot without --native')
        raw = data.read_bytes()
        w, h = int(info['w']), int(info['h'])
        if len(raw) != w * h * 4:
            raise Fail('device-failed', 'native screenshot is %d bytes, not %dx%d (%d expected)' % (len(raw), w, h, w * h * 4), next='frostline screenshot without --native, then frostline doctor --last')
        rgba = bytearray(raw)
        rgba[0::4], rgba[2::4] = raw[2::4], raw[0::4]   # BGRA -> RGBA
        return bytes(rgba), w, h, info
    finally:
        for f in (js, data):
            with contextlib.suppress(OSError):
                f.unlink()


def rotate_upright(raw, w, h, o):
    """interface_frame for any size: (bytes, width, height) upright for orientation o"""
    if o == 1 or not raw:
        return raw, w, h
    mv = memoryview(raw).cast('I')
    if o == 3:
        return b''.join(mv[w - 1 - iy::w].tobytes() for iy in range(w)), h, w
    if o == 4:
        return b''.join(mv[iy::w][::-1].tobytes() for iy in range(w)), h, w
    return mv[::-1].tobytes(), w, h


def native_raw_orphans(remove=False):
    """the scratch folders (and switches) of native takes whose recorder is gone, from STATE/tmp: what gc lists and removes, status and
    doctor count (inbox/tooling/FROM-root-killed-recorder-raw-leak.md)"""
    import frostline_record as REC
    found = REC.native_orphans(R / 'tmp', remove=remove)
    return {'count': len(found), 'bytes': sum(f['bytes'] for f in found), 'gb': round(sum(f['bytes'] for f in found) / 1e9, 2),
            'folders': found[:8], 'rule': 'a native take\'s scratch folder whose recorder process is gone (killed): nothing writes or reads it'}


def cmd_gc(a):
    return host_reads.gc(a, CommandHost(globals(), entry_file=__file__))


def launcher_last_line(run, cap=300):
    return _last_diagnostic_line(Path(run) / 'run' / 'launch.stderr', cap)


def _last_diagnostic_line(path, cap):
    """A bounded, scrubbed line from a failing launcher, preferring its own error over trailing chatter."""
    try:
        with path.open('rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
    except OSError:
        return None
    if not lines:
        return None
    line = next((line for line in reversed(lines) if re.search(rb'(?:^|: )(?:error|blocked|refused):', line, re.I)),
                lines[-1])   # scrub whole, cut after (canon's audit of #695, F1)
    try:
        import frostline_report as FR
        line = FR.scrub_bytes(line, (), redact_ip_email=False)
    except Exception:   # noqa: BLE001 - no scrubber, no line
        return None
    return line.decode('utf-8', 'replace')[:cap]


def _forward_dir(device_dir=None):
    """the folder of a device's live forwards (lab 5 r16)"""
    return (device_dir or SESSION.parent) / 'forward'


def _forward_session():
    """for the forward agent: the device's live session as {'id', 'unit'} once its app unit exists, {'id', 'starting'} while
    `up` is on its way, None when no session is live"""
    s = read_session()
    if not s or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return None
    try:
        unit = re.search(r'"unit": "([^"]+)"', (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')).group(1)
    except (OSError, AttributeError, KeyError, TypeError):
        return {'id': s['id'], 'starting': True}
    return {'id': s['id'], 'unit': unit, 'prefix': s.get('prefix')}


def cmd_forward(a):
    """lab 5 r16: the box end of `frostline forward` (frostline_forward.py). `ls` lists this device's forwards; `agent` is
    started by the laptop client over its own channel and speaks frames on stdin/stdout until the laptop or the device goes"""
    import frostline_forward as FWD
    if a.action == 'ls':
        ended = []
        out = {'ok': True, 'device': DEVICE, 'forwards': FWD.listing(_forward_dir(), stopped=ended),
               'next': 'forwards are added from the laptop client: frostline forward 8081   (frostline help react-native)'}
        if ended:
            out['ended'] = ended
        return out
    if a.action == 'ended':
        # lab 5 r22 (review 10): the root forward supervisor, as the service user, after the agent died: the record says why
        # (status / forward ls show it) and the device's DNS socket is put back now, not at the next status (N5)
        if not a.id or not a.why:
            raise Fail('usage', 'forward ended --id ID --why TEXT is run by the forward supervisor')
        bad = FWD.mark_ended(_forward_dir(), a.id, a.why)
        s = read_session() or {}
        repaired = FWD.repair_names(s['prefix'], _forward_dir()) if s.get('prefix') else None
        return {'ok': bad is None, 'id': a.id, 'refused': bad, 'dns': repaired}
    if a.action == 'address':
        return {'ok': True, 'device': DEVICE, 'address': FWD.device_address(str(AGENT_ROOT), DEVICE),
                'note': 'this device reaches its forwards at this address; nothing listens there until a forward is added'}
    if a.port is None or not a.id:
        raise Fail('usage', 'forward agent --id ID --port N [--name HOST] is started by the laptop client',
                   next='on your laptop: frostline forward 8081   (frostline help react-native)')
    owner_ok = None
    if MULTI:
        # review 8 H2: on a team box every device runs as one service user, and an unguarded process of that user can move
        # itself into another device's cgroup and would be admitted there. Guarded app and exec code reaches such a process
        # only where the guard helper (frostline_nsguard.py, 4.37.7.1) is missing: so no forward on a team box without it.
        # No switch turns this off: a process that got out as the service user is exactly who would set one.
        guard = Path(__file__).resolve().parent / 'frostline_nsguard.py'
        try:   # the helper is in this kit AND the box's sudo rule for it is installed
            guarded = guard.exists() and subprocess.run(['sudo', '-n', '-l', '/usr/bin/python3', '-B', str(guard), 'check'], stdin=subprocess.DEVNULL,   # never the frame stream
                                                        capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            guarded = False
        if not guarded:
            raise Fail('unsupported', 'forward is switched off on a shared box until its kit has the guard helper (4.37.7.1 or later): '
                       'without it another member\'s app could reach your forward',
                       next='ask the box admin: frostline update   (then repeat; on a single-user box forward works today)')
        me, devdir = CALLER, SESSION.parent
        owner_ok = lambda: USERS.read_owner(devdir) == me   # noqa: E731  (review 8 H1: asked again for every new session)
    lease = os.environ.pop('FROSTLINE_FORWARD_FDS', '').split()
    if INSTALLED and len(lease) != 2:
        if not USERS.multi_user() and CALLER is None:
            helper = str(Path(__file__).resolve().with_name('frostline_mount.py'))
            device = ['--device', DEVICE] if DEVICE else []
            name = ['--name', a.name] if a.name else []
            os.execv('/usr/bin/sudo', ['sudo', '-n', '/usr/bin/python3', '-I', '-B', helper,
                                      'forward-run', *device, '--id', a.id, '--port', str(a.port), *name])
        raise Fail('permission', 'an installed forward needs the privileged listener supervisor',
                   next='start the forward from your laptop via the installed frostline command')
    sys.stdout.flush()
    rc = FWD.agent({'id': a.id, 'port': a.port, 'name': a.name}, _forward_session, _forward_dir(), str(AGENT_ROOT), DEVICE,
                   owner_ok=owner_ok, lease=tuple(map(int, lease)) if lease else None)
    sys.stdout.flush()
    os._exit(rc)


def cmd_do(a):
    import frostline_do as DO
    return DO.command(a, _DEV_ARG, cmd_flow, Fail, FOCUSED_TAP_NOTE)


ROWS_KEEP_S = 3600


def rows_path(s):
    if not s:
        return None
    if s.get('run'):
        return Path(s['run']) / 'rows.json'
    if s.get('id'):
        return STATE / ('rows-%s.json' % s['id'])
    return None


def _rows_doc(s):
    p = rows_path(s)
    if p is None:
        return {}
    try:
        doc = json.loads(p.read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_rows(path, doc):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.rows-', delete=False) as tmp:
        staging = Path(tmp.name)
        try:
            json.dump(doc, tmp, separators=(',', ':'))
            tmp.close()
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


def next_rows_generation(doc):
    # Independent sessions (and missing or unreadable frames) never restart at e1~s1.
    gen = doc.get('gen')
    return gen + 1 if isinstance(gen, int) and gen > 0 else int.from_bytes(os.urandom(6), 'big') + 1


def _save_rows(s, rows, gen, scope='full', active=True):
    p = rows_path(s)
    if p is None or (not s.get('run') and not p.parent.is_dir()):
        return False
    try:
        _write_rows(p, {'t': time.time(), 'gen': gen, 'active': active, 'scope': scope,
                        'rows': {x['base']: x for x in rows}})
        return True
    except OSError:
        return False


def expire_rows(s):
    """invalidate the session's active ref frame before any mutating input, preserving the monotonic generation counter"""
    if not s or not s.get('run'):
        return
    p = rows_path(s)
    if not p.is_file():
        return
    doc = _rows_doc(s)
    if doc.get('active'):
        doc['active'] = False
        try:
            _write_rows(p, doc)
        except OSError as e:
            raise Fail('internal', 'could not invalidate the screen ref frame', next='frostline look --only buttons') from e


@contextlib.contextmanager
def rows_read(s):
    lease = None if _control_depth else _control_for(s)
    if lease is None:
        yield
        return
    from frostline_view import ControlRefused
    try:
        with lease._lock():
            yield
    except ControlRefused as e:
        _control_fail(e)


def screen_rows(s, *, return_tree=False, scope='full'):
    """Publish a generation of rows under the same lock used by input."""
    import frostline_look as LK
    with rows_read(s):
        r = get_tree(s, False)
        o = scene_orientation(s)
        nodes = nodes_to_interface(o, r.get('nodes', []))
        gen = next_rows_generation(_rows_doc(s))
        rows = LK.rows_of(nodes, *interface_size(o), gen=gen, only=scope if scope in LK.ONLY_ROLES else 'all')
        if not (MULTI and CALLER and not GATED and USERS.device_check('tap', DEVICE, STATE, CALLER, True, False)):
            _save_rows(s, rows, gen, scope=scope)
    return (rows, gen, r) if return_tree else (rows, gen)


def resolve_ref(s, ref):
    """Validate a pinned row against the active frame and the live tree under the input lock."""
    import frostline_look as LK
    parsed = LK.parse_ref(ref)
    if not parsed:
        raise Fail('usage', 'invalid ref %r (use a ref like @e2~s1 from `look --only`)' % ref)
    base, want_gen = parsed
    doc = _rows_doc(s)
    saved_gen = int(doc.get('gen') or 0)
    fresh = bool(doc) and (time.time() - float(doc.get('t') or 0) <= ROWS_KEEP_S)
    active = fresh and bool(doc.get('active'))
    saved = (doc.get('rows') or {}).get(base) if fresh else None

    r = get_tree(s, False)
    nodes = r.get('nodes', [])
    o = scene_orientation(s)
    if o != 1:
        nodes = nodes_to_interface(o, nodes)
    scope = doc.get('scope')
    live = LK.rows_of(nodes, *interface_size(o), only=scope if scope in LK.ONLY_ROLES else 'all')
    now = next((x for x in live if x['base'] == base), None)

    why = None
    if not fresh:
        why = 'no ref %s: run frostline look --only buttons first' % ref
    elif want_gen is None:
        why = 'a ref must include its screen generation: use %s~s%d from the last response' % (base, saved_gen)
    elif want_gen != saved_gen:
        why = '%s is from screen generation %d (current is %d): the screen changed' % (ref, want_gen, saved_gen)
    elif not active:
        why = '%s expired after a mutating action: use a ref from the last response or run look --only' % ref
    elif saved is None:
        why = 'no ref %s in screen generation %d: run frostline look --only buttons first' % (ref, saved_gen)
    elif want_gen is None and doc.get('scope') != 'full':
        why = 'bare %s needs a full look --only; use %s~s%d from the last response' % (ref, base, saved_gen)
    elif now is None or not LK.same_row(saved, now):
        why = '%s was %s at %g,%g and is not there now: the screen changed' % (
            ref, repr(saved.get('label')) if saved.get('label') else 'an unlabeled %s' % saved.get('role'),
            saved['c'][0], saved['c'][1])
    if why:
        new_gen = next_rows_generation(doc)
        fresh_rows = LK.rows_of(nodes, *interface_size(o), gen=new_gen)
        _save_rows(s, fresh_rows, new_gen, scope='full', active=True)
        extra = {'gen': new_gen, 'rows': [LK.public_row(x) for x in fresh_rows[:60]],
                 'next': 'the rows above are the screen now; use their refs'}
        if len(fresh_rows) > 60:
            extra['rows_total'] = len(fresh_rows)
        raise Fail('stale-ref', why, **extra)
    return dict(now, ref='%s~s%d' % (base, saved_gen))


_link_scheme = URL.link_scheme
registered_url_schemes = URL.registered_url_schemes
url_routes = URL.url_routes


def deliver_url(s: URL.Record, url: str) -> str:
    return URL.deliver(s, url, text_cmd, Fail)


@_control_command
def open_url(a: argparse.Namespace) -> URL.Record:
    return URL.run(a, live_session, flow_frame, deliver_url, scene_orientation, interface_frame, png_bytes, Fail)


def cmd_look(a):
    return observation.look(a, CommandHost(globals(), entry_file=__file__))


def cmd_screenshot(a, *, on_frame=None):
    return observation.screenshot(a, CommandHost(globals(), entry_file=__file__), on_frame=on_frame)


def _record_identity(s, out):
    """lab 4 L4-0171: which session (and which audio capture) a record take belongs to, so `audio --mux` later uses that
    capture or refuses, instead of whatever session is current."""
    import frostline_audio as FA
    ident = {'session': s.get('id', s.get('session')), 'run': s.get('run'), 'frames': s.get('frames')}
    d = FA.find(s.get('frames'), s.get('run'))
    if d:
        ident['audio_epoch_monotonic_ns'] = (FA.meta(d).get('epoch') or {}).get('monotonic_ns')
    (Path(out) / 'session.json').write_text(json.dumps(ident, indent=1))
    return ident


def _mux_window(FA, d, frames_dir):
    """the audio window a mux places against the take: audio start/end in video seconds, the take's length, the overlap"""
    m = FA.meta(d)
    fj = json.loads((Path(frames_dir) / 'frames.json').read_text())
    rows = fj.get('frames') if isinstance(fj.get('frames'), list) else None
    times = [r['present_ns'] / 1e9 for r in rows] if rows and 'present_ns' in rows[0] else fj.get('mono') or []
    if not times:
        return None
    t0 = times[0] if rows and 'present_ns' in rows[0] else fj.get('t0_mono', times[0])
    if fj.get('origin_ns'):   # L4-0231: the take starts at the recording's start (frame 0 may predate it)
        t0 = fj['origin_ns'] / 1e9
    n, rate = FA._frames(Path(d) / 'device.wav', m)
    a0 = m['epoch']['monotonic_ns'] / 1e9 - t0
    a1 = a0 + n / float(rate)
    video = fj['window_ms'] / 1000.0 if fj.get('window_ms') else times[-1] - t0
    return {'audio_start_s': round(a0, 3), 'audio_end_s': round(a1, 3), 'video_s': round(video, 3),
            'overlap_s': round(max(0.0, min(video, a1) - max(0.0, a0)), 3), 'epoch_monotonic_ns': m['epoch']['monotonic_ns'],
            'basis': 'seconds from the take\'s first frame on the device CLOCK_MONOTONIC'}


def _take_source(folder):
    """A take names a session. Only trusted run records provide source paths."""
    p = Path(folder) / 'session.json'
    try:
        with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
            ident = json.loads(handle.read(32769))
    except FileNotFoundError:
        raise Fail('permission', 'The recording has no verifiable source session.') from None
    except (OSError, ValueError):
        raise Fail('permission', 'The recording source could not be verified.') from None
    if not isinstance(ident, dict) or not isinstance(ident.get('session'), str) or not ident['session']:
        raise Fail('permission', 'The recording source could not be verified.')
    if not USERS.multi_user():
        return ident, dict(ident, id=ident['session'])
    if not isinstance(ident.get('run'), str) or not ident['run']:
        raise Fail('permission', 'The recording source could not be verified.')
    try:
        _, _, _, session = _run_arg(ident['run'])
    except Fail as failure:
        if failure.kind != 'not-found':
            raise
        session = None
    if not session or session.get('id') != ident['session']:
        raise Fail('permission', 'The recording source could not be verified.')
    return ident, session


def cmd_audio(a):
    """Return or mux device audio from the authorized source session. A take folder named with --mux is read from a private, checked copy."""
    if not a.mux:
        return _cmd_audio(a)
    original = a.mux
    with _read_copy(original) as copy:
        a.mux = copy
        try:
            return _unmask(_cmd_audio(a), copy, original)
        except Fail as f:
            raise Fail(f.kind, f.message.replace(copy, str(original)), **{k: _unmask(v, copy, original) for k, v in f.extra.items()})
        finally:
            a.mux = original


def _cmd_audio(a):
    import frostline_audio as FA
    ident, src = _take_source(a.mux) if a.mux else ({}, require_read(read_session(), DEVICE))
    if not src:
        raise Fail('no-session', 'no frostline session')
    d = FA.find(src.get('frames'), src.get('run'))
    if not d:
        msg, extra = ERR.no_audio(src.get('frames'), src.get('run'), os.environ.get('FROSTLINE_AUDIO_CAPTURE'))
        raise Fail('not-found', msg, **extra)   # tooling lane: which of the three it is
    out = {'ok': True, 'dir': str(d), 'session': src.get('id'),
           'capture': 'live' if src.get('frames') and Path(d) == Path(src['frames']) / 'audio' else 'run copy (after down)'}
    if a.mux:
        if not a.out:
            raise Fail('usage', '--mux needs --out FILE.mp4 (or .mkv)')
        try:
            win = _mux_window(FA, d, a.mux)
        except (LookupError, KeyError, ValueError, OSError, TypeError) as error:
            raise Fail('tool-failed', 'mux failed: %s' % error, next='frostline doctor --host   (is ffmpeg installed?), then frostline audio --window 1')
        want = (ident or {}).get('audio_epoch_monotonic_ns')
        if want and win and win['epoch_monotonic_ns'] != want:
            raise Fail('mismatch', 'this audio capture is not the one the take was recorded with (capture epoch %s, take %s): '
                       'mux while the take\'s session is up, or use the take\'s own video.mkv' % (win['epoch_monotonic_ns'], want),
                       window=win, dir=str(d))
        if win and win['overlap_s'] <= 0:
            raise Fail('mismatch', 'the audio capture does not overlap the take (audio %.1f..%.1f s, video 0..%.1f s)' % (
                win['audio_start_s'], win['audio_end_s'], win['video_s']), window=win, dir=str(d))
        try:
            check_read_sources()
            out['mux'] = FA.mux(d, a.mux, a.out, fps=a.fps)
        except (LookupError, ValueError, OSError) as error:
            raise Fail('tool-failed', 'mux failed: %s' % error, next='frostline doctor --host   (is ffmpeg installed?), then frostline audio --window 1')
        out['ok'] = out['mux']['ok']
        out['window'] = win
    elif a.out:
        out['copy'] = FA.copy(d, a.out)
    st = FA.stats(d, window=a.window)
    if not a.per_window:
        st.pop('per_window')
    out['stats'] = st
    return out


def require_app(s):
    _raise_if_app_exited(s)
    if not app_pid(s):
        raise Fail('gone', ERR.app_gone(s, DEVICE)[0], **ERR.app_gone(s, DEVICE)[1])


def ocr_frame(s):
    """lab 4 L4-0109: OCR the current frame (tools/frostline_ocr.py)."""
    import frostline_ocr as O
    raw = frame_bytes(s)
    if not raw:
        raise Fail('gone', 'no framebuffer')
    try:
        sw, sh = screen_size(s, raw=raw)
        return O.read(raw, sw, sh, own_home=R / 'ocr', note=UIO.say)
    except LookupError as e:   # canon4.16: fetched on first use into STATE/ocr (frostline_ocr.fetch)
        raise Fail('unsupported', str(e))
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        raise Fail('tool-failed', 'ocr failed: %s' % e, next='frostline doctor --host   (the OCR helper), or read the screen with frostline ui-tree --compact')


def _ocr_lines(r):
    return [{'text': ln['text'], 'conf': ln['conf'], 'box': ln['box']} for ln in r['lines']]


def cmd_ocr(a):
    s = live_session()
    r = ocr_frame(s)
    out = {'ok': True, 'ms': r['ms'], 'engine': r['engine']}
    if a.text:
        import frostline_ocr as O
        out['matches'] = O.find(r['lines'], a.text, a.contains)
        if not out['matches']:   # r25 T3: the ordinary "not there" answer has a class, a sentence and a next step, as `find` and `tap --text` give
            raise Fail('not-found', 'no visible text %r in the OCR of the current frame (%d lines read)' % (a.text, len(r['lines'])),
                       matches=[], ocr_ms=r['ms'], engine=r['engine'], visible=[ln['text'] for ln in r['lines']][:30],
                       next='frostline ocr   (every line the OCR read), or frostline ui-tree --compact   (the labels the app declares)')
    else:
        out['lines'] = _ocr_lines(r)
    return out


def cmd_tap_text(a):
    """lab 4 L4-0109: tap visible text. Label first (the ui-tree, as tap-label), then the frame's text (OCR); the caller's
    coordinates are the last resort. An OCR match that is not unique is refused unless --nth picks one (0 = top-left first)."""
    import frostline_ocr as O
    s = live_session()
    deadline = time.time() + dur(a.wait or 0, '--wait', 's', n=session_time_scale(s)) * session_time_scale(s)   # lab 5 r5: app time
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
                return {'ok': r.get('status') == 'done', 'via': 'label',
                        'text': None if node.get('secure') else node.get('label') or node.get('text'), 'cls': node['cls'],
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


def slowmo_summary(scale, kept, composed_fps, new_fps, missed, strip=None):
    """the one-line summary of a slow-motion take. DOGFOOD-3 F28: a native take has no composed rate (nothing is composed:
    the frames are rendered at the app's scale), and the line said "composed None fps"; a number that was not measured
    is left out."""
    rates = ' and '.join(x for x in ('composed %s fps' % composed_fps if composed_fps is not None else None,
                                     '%s new fps' % new_fps if new_fps is not None else None) if x)
    return 'time scale %s: %s frames kept%s%s%s' % (scale, kept, (', ' + rates + ' in app time') if rates else '',
                                                   ', %s missed' % missed if missed is not None else '',
                                                   ('; strip ' + strip) if strip else '')


def point_check(iw, ih, *points, verb='tap'):
    """DOGFOOD-3 F6 / F26: a point outside the screen is a usage error that says so, for every verb that takes points, and
    says the likely reason: numbers read off a 3x picture (1206x2622 pixels) where points (402x874) are wanted."""
    for x, y in points:
        if 0 <= x < iw and 0 <= y < ih:
            continue
        msg = 'point %g,%g is outside the %dx%d screen (points, not pixels)' % (x, y, iw, ih)
        if all(0 <= px / 3.0 < iw and 0 <= py / 3.0 < ih for px, py in points):
            fixed = ' '.join('%d %d' % (round(px / 3.0), round(py / 3.0)) for px, py in points)
            raise Fail('usage', msg + ': these look like pixels of a 3x picture; in points they are ' + fixed,
                       next='frostline %s %s   (pixels / 3; ui-tree and look --labels give points)' % (verb, fixed), screen=[iw, ih])
        raise Fail('usage', msg, next='frostline ui-tree --compact   (the frames of what is on screen, in points)', screen=[iw, ih])


def coord_or_ref(v):
    import frostline_look as LK
    if LK.is_ref(v):
        return LK.norm_ref(v)
    try:
        return float(v)
    except ValueError:
        raise argparse.ArgumentTypeError('invalid coordinate or ref %r (a ref is @e1~s1 from `look --only`)' % v)


def action_point(s, a, verb):
    if isinstance(a.x, str) and a.y is None:
        row = resolve_ref(s, a.x)
        return *row['c'], {'ref': row['ref'], 'label': row.get('label')}
    if isinstance(a.x, str) or a.x is None or a.y is None:
        raise Fail('usage', '%s takes X Y or REF' % verb)
    return a.x, a.y, {}


def _locate_on_screen(s, query, *, target=None):
    """Run deterministic locator over the current screen rows; returns (result_dict, rows)."""
    import frostline_locate as LOC
    rows, gen = screen_rows(s)
    o = scene_orientation(s)
    res = LOC.locate(rows, query, *interface_size(o, size=screen_size(s)), gen=gen, target=target)
    if not res.get('ok'):
        raise Fail(res.get('error', 'usage'), res.get('message', 'locate failed'))
    return res, rows


def cmd_locate(a):
    """agent-loop lane (DESIGN-code-mode.md section 7): deterministic locator over current rows (no model fallback)"""
    s = live_session()
    res, _ = _locate_on_screen(s, a.query)
    return res


# lab 2 C170: UIDeviceOrientation names (XCUIDevice's values). The device turns; the app's interface follows when the app supports
# that orientation (device landscape-left = interface landscape-right), as on the Mac simulator's Device > Rotate.
DEVICE_ORIENTATIONS = {'portrait': 1, 'upside-down': 2, 'landscape-left': 3, 'landscape-right': 4, 'face-up': 5, 'face-down': 6}


def posture(a):
    return POSTURE.run(a, lambda: frames(live_session()), Fail)


def cmd_appearance(a):
    """lab 2 t134 (DOGFOOD-1 5): switch the running device between light and dark, as `simctl ui appearance` does: the injector
    publishes it and the FrontBoard host updates every app scene's settings (UIKit sends traitCollectionDidChange). lab 2 t135
    (lab 4 review): the host writes FRAMES/scene-appearance (scenes sent / already in it / pending / refused) and this waits for
    it, so "ok" means an app scene took the style; then it waits for the screen to settle (a push animation still running is not
    the change). The device keeps the style across `relaunch` (the runner carries FRAMES/appearance)."""
    style = {'light': 1, 'dark': 2}.get(a.style.lower())
    if style is None:
        raise Fail('usage', 'appearance is light or dark', next='frostline appearance dark')
    s = live_session()
    fr = frames(s)
    readback = fr / 'scene-appearance'
    try:
        readback.unlink()
    except OSError:
        pass
    before = content_sha(frame_bytes(s))
    n, r = send_plan(s, [step(STEP_APPEARANCE, arg=style)])
    ts = session_time_scale(s)
    deadline = time.time() + dur(a.wait, '--wait', 's', n=ts) * ts
    got = None
    while r.get('status') == 'done' and time.time() < deadline:
        try:
            got = dict(kv.split('=', 1) for kv in readback.read_text().split())
            break
        except (OSError, ValueError):
            time.sleep(0.05)
    counts = {k: int(got.get(k, 0)) for k in ('scenes', 'sent', 'same', 'pending', 'refused', 'completed', 'failed', 'timeout')} if got else None
    # lab 2 t137 (#744 defect 1): a sent diff counts once the app answered it (the host waits up to 2 s for each completion);
    # a host without the completion fields (older DisplayHost) keeps the sent count.
    answered = 'completed' in got if got else False
    applied = ((counts['completed'] if answered else counts['sent']) + counts['same']) if counts else 0
    after, last, still_since = before, before, time.time()
    if counts and counts['sent']:   # settle: the frame unchanged for 0.3 s, bounded by --wait (the trait change redraws)
        while time.time() < deadline:
            cur = content_sha(frame_bytes(s))
            if cur != last:
                last, still_since = cur, time.time()
            elif time.time() - still_since >= 0.3 * ts:
                break
            time.sleep(0.05)
        after = last
    out = {'ok': r.get('status') == 'done' and applied > 0, 'appearance': a.style.lower(), 'applied_scenes': applied,
           'host': counts, 'screen_changed': after != before, 'plan': n, 'injector': r.get('status')}
    if counts and answered and counts['sent'] and (counts['failed'] or counts['timeout']):
        out['ok'] = False
        out['error'] = 'no-effect'
        out['next'] = ('frostline appearance %s   (the app did not confirm %d of %d scene update(s) in 2 s; send it again once the screen is still)'
                       % (a.style.lower(), counts['sent'] - counts['completed'], counts['sent']))
    elif not out['ok']:
        out['next'] = ('frostline down, then frostline up APP --appearance %s   (this device\'s host did not apply it: %s)'
                       % (a.style.lower(), 'no answer' if counts is None else 'no app scene took it'))
        out['error'] = 'no-effect'   # canon4.37.10: an ok:false answer names its class (the contract suite found none; the style did not change)
    else:
        out['next'] = 'frostline screenshot'
    return out

def _frames(plan):
    return sum(1 for p in plan if struct.unpack('<I', p[:4])[0] == STEP_TOUCH_FRAME)


GESTURE_SHAPE = ('A gesture is {"fingers": [FINGER, ...], "frame_ms": 16} or just the list of fingers; a finger is its samples in time order, '
                 'each [t_ms, x, y]: for example {"fingers": [[[0, 100, 300], [300, 100, 200]]]} is one finger moving up 100 points in 300 ms.')


def _check_fingers(fingers):
    """r25 T6: bad input is a usage error that shows the shape (it ended in `internal`: a missing list index)"""
    if not isinstance(fingers, list) or not fingers:
        raise Fail('usage', 'multitouch: no fingers. ' + GESTURE_SHAPE)
    for n, finger in enumerate(fingers, 1):
        if not isinstance(finger, list) or not finger:
            raise Fail('usage', 'multitouch: finger %d is not a list of samples. %s' % (n, GESTURE_SHAPE))
        for m, sample in enumerate(finger, 1):
            ok = isinstance(sample, (list, tuple)) and len(sample) == 3 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample)
            if not ok:
                raise Fail('usage', 'multitouch: sample %d of finger %d is %s, not [t_ms, x, y] (three numbers). %s'
                           % (m, n, json.dumps(sample)[:60], GESTURE_SHAPE))


def cmd_multitouch(a):
    """lab 2 glass phase N: fingers from a JSON file: {"fingers": [[[t_ms, x, y], ...], ...], "frame_ms": 16} (or a bare list)"""
    s = live_session()
    sz = screen_size(s)
    try:
        d = json.load(sys.stdin) if a.path == '-' else json.loads(Path(a.path).read_text())
    except FileNotFoundError:
        raise Fail('not-found', 'no file %s on the machine frostline runs on' % a.path, next='frostline help multitouch')
    except ValueError as e:
        raise Fail('usage', 'multitouch: %s is not JSON (%s). %s' % (a.path, e, GESTURE_SHAPE))
    fingers = d.get('fingers') if isinstance(d, dict) else d
    _check_fingers(fingers)
    o = scene_orientation(s)   # lab 2 C119: finger points in interface points
    fingers = [[(float(p[0]),) + tuple(map(float, to_display(o, float(p[1]), float(p[2]), size=sz))) for p in f] for f in fingers]
    want = int((d.get('frame_ms') if isinstance(d, dict) else 0) or 16)
    semantics = (d.get('semantics') if isinstance(d, dict) else None) or getattr(a, 'semantics', None) or 'frames'
    if semantics not in ('frames', 'xctest'):
        raise Fail('usage', 'multitouch: semantics is frames (default) or xctest')
    if semantics == 'xctest':   # lab 2 t120: XCTest's pointer-path playback (plan_xctest_paths)
        plan, fm = plan_xctest_paths(fingers, size=sz), want
    else:
        plan, fm = plan_multitouch_fit(fingers, want, size=sz)
    dur = max(f[-1][0] for f in fingers) - min(f[0][0] for f in fingers)
    n, r = send_plan(s, plan, timeout=10 + dur / 1000.0 * session_time_scale(s))
    out = {'ok': r.get('status') == 'done', 'fingers': len(fingers), 'duration_ms': dur, 'frames': _frames(plan),
           'plan': n, 'injector': r.get('status'), 'semantics': semantics}
    if fm != want:
        out['frame_ms_used'] = fm   # L4-0155: resampled to fit the injector's 512 steps
    return out


def cmd_swipe(a):
    return INPUT.swipe(a, CommandHost(globals(), entry_file=__file__))


def _record_time_scale(s):
    """lab 4 L4-0155: (N, epoch_monotonic_ns) for a --time-scale session, else None. The epoch is run.py's record
    (app_run/result.json time_scale, written at launch); without it the recorder estimates it from the present record."""
    n = session_time_scale(s)
    if n <= 1:
        return None
    epoch = None
    try:
        app_run = s.get('app_run') or (read_session() or {}).get('app_run')
        epoch = int(json.loads((Path(app_run) / 'result.json').read_text())['time_scale']['epoch_monotonic_ns'])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return (n, epoch)


def _record_publish_receipt(out):
    """Completed admin takes write directly to a caller stage, outside Outputs.

    mkstemp deliberately keeps the worker receipt private during capture. Only
    after completion, use the same identity-checked ACL preparation as Outputs
    to let the authenticated caller copy it. Never widen modes as a fallback.
    """
    if not MULTI or GATED or not CALLER or not USERS.is_admin(CALLER) or OUTS is not None:
        return
    out = Path(out)
    if not os.path.lexists(out / 'recorder-identity.json'):
        return   # Legacy recordings have no private worker receipt.
    try:
        fd = USERS.stage_open(CALLER, out, os.O_RDONLY | os.O_DIRECTORY)
    except USERS.StageError:
        return   # Direct admin paths outside authenticated client stages.
    try:
        USERS.Outputs(CALLER, AGENT_ROOT / 'outputs', strict_acl=True)._prepare(
            fd, 'recorder-identity.json', read_only=True)
    except OSError as e:
        raise Fail('publication', 'recording receipt publication failed; retain %s (%s)' % (out, e),
                   recovery=[{'path': str(out), 'role': 'recording', 'state': 'retained; publication incomplete',
                              'authorization': 'service-administrator'}]) from e
    finally:
        os.close(fd)


SESSION_END_WORDS = {'app bound reached': 'its --minutes limit ran out', 'bound': 'its --minutes limit ran out',
                     'down': 'it was taken down (frostline down)', 'app exited': 'the app exited and took the session with it'}


def record_frame_mb(s, a, frames_dir):
    """(raw megabytes of one frame of this take, the scale it is at): the recording scale x the 402x874-point screen, 4 bytes a pixel"""
    h = None
    try:
        import frostline_record as REC
        h = REC.read_header(Path(frames_dir) / 'display.present') if frames_dir else None
    except (OSError, ValueError):
        pass
    fb_scale = max(1, int((h or {}).get('scale') or 1))
    sw, sh = screen_size(s)
    pts_w = max(1, int(((h or {}).get('width') or sw)) // fb_scale)
    pts_h = max(1, int(((h or {}).get('height') or sh)) // fb_scale)
    if getattr(a, 'native', False):
        if a.scale in ('1', '2', '3'):
            sc = int(a.scale)
        else:
            m = re.search(r'screenscale\.(\d)', (s or {}).get('variant') or '')
            sc = int(m.group(1)) if m else 3
    else:
        sc = fb_scale
    return pts_w * sc * pts_h * sc * 4 / 1e6, sc


def record_stream(a):
    """(config for the native recorder's encode-as-they-arrive stream, a note for the result): None for a take that keeps raw frames
    (--raw), is not --native, or has no ffmpeg to encode with. fast needs no PNGs; --strip, --slowmo, --trim-idle and --video-format
    work from the frames, so they make the take full (the note says so)."""
    import frostline_record as REC
    if not getattr(a, 'native', False) or a.raw:
        return None, None
    quality = getattr(a, 'quality', None) or 'fast'
    note = None
    if quality == 'fast' and (a.strip or a.slowmo or getattr(a, 'trim_idle', None) is not None or getattr(a, 'video_format', None)):
        quality, note = 'full', '--strip, --slowmo, --trim-idle and --video-format read every frame: this take is --quality full (lossless PNG per frame)'
    if not REC.ffmpeg():
        return None, 'ffmpeg is not installed: the frames stay raw until the take ends and are converted then (install ffmpeg for encode-as-they-arrive)'
    return {'mode': quality, 'release': bool(getattr(a, 'release_raw', False))}, note


def record_interval_ms(a):
    """the --fps / --every cap as app milliseconds between kept frames, or None"""
    fps, every = getattr(a, 'fps', None), getattr(a, 'every', None)
    if fps is not None and every is not None:
        raise Fail('usage', '--fps and --every both cap the frame rate: give one')
    if fps is not None:
        if not math.isfinite(fps) or not (0 < fps <= 240):
            raise Fail('usage', '--fps is a number above 0 and at most 240 (frames per app second)')
        return 1000.0 / fps
    if every is not None:
        if not math.isfinite(every) or not every >= 1:
            raise Fail('usage', '--every is at least 1 (milliseconds of app time between kept frames)')
        return float(every)
    return None


def native_pacing_rate(s):
    """Configured app-clock display cadence, matching runner/launch.py's frame-pacing selection."""
    tokens = set(((s or {}).get('variant') or '').split('+'))
    if tokens & {'pace60', 'pacediag', 'nopace'}:
        return 60
    return 120 if 'pace120' in tokens or session_time_scale(s or {}) > 1 else 60


def native_seconds_fit(max_mb, frame_mb, start_on_motion=False, *, rate=60):
    # Reserve the initial render and the 100 ms poll that discovers the first present.
    reserved = 1 + (rate // 10 if start_on_motion else 0)
    frame_bytes = round(frame_mb * 1e6)
    available = max(0, max_mb * 1_000_000 // frame_bytes - reserved)
    return available * 1000 // rate / 1000, reserved


def native_fit(seconds, flag, max_mb, frame_mb, scale, start_on_motion=False, *, rate=60):
    fits, reserved = native_seconds_fit(max_mb, frame_mb, start_on_motion, rate=rate)
    count = math.ceil(Decimal(str(seconds)) * rate) + reserved
    frame_bytes = round(frame_mb * 1e6)
    need = count * frame_bytes
    if need > max_mb * 1_000_000:
        suggestion = '%s %g' % (flag, fits) if fits else 'no positive duration at this budget'
        message = ('native take is estimated to exceed --max-mb %d: %g app s × %d presents/s + %d reserved frames = %d frames '
                   '× %s B at %dx = %.3f MB. --fps only thins kept frames. Fits: %s at this rate, or --max-mb %d'
                   % (max_mb, seconds, rate, reserved, count, format(frame_bytes, ',d'), scale,
                      need / 1e6, suggestion, math.ceil(need / 1e6)))
        raise Fail('usage', message, counted='presents', estimated_frames=count, presents_per_app_s=rate,
                   frame_bytes=frame_bytes, need_mb=math.ceil(need / 1e6), max_mb=max_mb, fits_seconds=fits)
    return {'counted': 'presents', 'presents_per_app_s': rate, 'estimated_frames': count,
            'estimated_mb': round(need / 1e6, 3), 'frame_bytes': frame_bytes, 'fits_seconds': fits}


def record_fit(a, s, n, frames_dir, interval_ms, now=None, stream=None):
    """Refuse up front, with the arithmetic, a take that cannot fit; return what it costs. The three limits: the 600 s host cap
    (seconds x time scale), the session's remaining host time, and (with a frame-rate cap, which fixes the frame count) frames x
    bytes against --max-mb. An uncapped screen that moves all the time presents 60 frames a second: that is a warning, not a
    refusal, because most screens are still most of the time."""
    import frostline_record as REC
    secs = a.seconds
    host = secs * n
    frame_mb, sc = record_frame_mb(s, a, frames_dir)
    fit = {'frame_mb': round(frame_mb, 1), 'frame_scale': sc, 'host_s': round(host, 1), 'host_cap_s': REC.MAX_SECONDS,
           'max_mb': a.max_mb, 'max_frames_in_max_mb': int(a.max_mb // frame_mb) if frame_mb else None}
    if host > REC.MAX_SECONDS:
        fits = REC.MAX_SECONDS / float(n)
        lower = max(1, int(REC.MAX_SECONDS // secs)) if secs else 1
        raise Fail('usage', 'this take cannot fit: --seconds %g x time scale %d = %g host seconds, over the %d s a take may last on the host. '
                   'Fits: --seconds %g at this scale%s' % (secs, n, host, REC.MAX_SECONDS, math.floor(fits * 10) / 10,
                                                          '; or a time scale of at most %d for %g s' % (lower, secs) if n > lower else ''),
                   host_s=round(host, 1), host_cap_s=REC.MAX_SECONDS, fits_seconds=math.floor(fits * 10) / 10)
    bound = (s or {}).get('bound_end')
    if bound:
        left = bound - (now or time.time())
        if left < host + 5:
            raise Fail('usage', 'this take cannot fit in the session: --seconds %g x time scale %d = %g host seconds, and the session has %g host '
                       'seconds left (%g app s). Fits: --seconds %g now, or frostline down and up with more --minutes (host minutes)'
                       % (secs, n, host, max(0, round(left)), max(0, round(left / n, 1)), max(0, math.floor((left - 5) / n * 10) / 10)),
                       remaining_s=round(left, 1), host_s=round(host, 1))
        fit['session_remaining_s'] = round(left, 1)
    if getattr(a, 'native', False):
        fit.update(native_fit(secs, '--seconds', a.max_mb, frame_mb, sc, getattr(a, 'start_on_motion', False),
                              rate=native_pacing_rate(s)))
        fit['frame_mb'] = round(frame_mb, 3)
        if stream and stream.get('release'):
            fit['stream'] = stream['mode']
        return fit

    expect_rate = 1000.0 / interval_ms if interval_ms else 60.0
    frames = secs * expect_rate
    fit.update(frame_mb=round(frame_mb, 3), expected_frames_max=int(math.ceil(frames)), expected_mb_max=round(frames * frame_mb))
    if interval_ms and frames * frame_mb > a.max_mb:
        fits_s = a.max_mb / (frame_mb * expect_rate)
        raise Fail('usage', 'this take cannot fit --max-mb: %g app s at %g frames/s = %d frames x %.3g MB (a %dx raw frame) = %d MB, over --max-mb %d. '
                   'Fits: --max-mb %d, or --seconds %g, or --fps %g'
                   % (secs, expect_rate, math.ceil(frames), frame_mb, sc, round(frames * frame_mb), a.max_mb, math.ceil(frames * frame_mb),
                      math.floor(fits_s * 10) / 10, math.floor(a.max_mb / (frame_mb * secs) * 10) / 10),
                   expected_mb=round(frames * frame_mb), max_mb=a.max_mb)
    if not interval_ms and frames * frame_mb > a.max_mb:
        fit['warning'] = ('a screen that moves all the time presents 60 frames a second: %.1f MB x 60 = %d MB per app second, so --max-mb %d is '
                          'full after %.1f app s and the take ends there with the frames kept. Cap it with --fps 15 (%d MB for %g s), or '
                          'raise --max-mb' % (frame_mb, round(frame_mb * 60), a.max_mb, a.max_mb / (frame_mb * 60), round(secs * 15 * frame_mb), secs))
    return fit


def _recorder_alive(out):
    """True/False for the take's recorder process from DIR/recorder.pid; None when that is not known"""
    try:
        pid = int((Path(out) / 'recorder.pid').read_text())
    except (OSError, ValueError):
        return None
    try:
        state = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != 'Z'


def session_end_info(session_id, home=None):
    """None while the session SESSION_ID is up; else {state, reason, ended_unix}: it ended (the --minutes limit, down, a crash, the
    supervisor gone) or the file that held it now holds another session or is gone (the device was started again, or removed).
    HOME is the session file that held it (found by id when not given). A session no file ever held cannot be watched: None.
    A take records one session; once that is over nothing more can be captured, and a recorder that kept saying "recording"
    cost the founder's agent a whole take."""
    if not session_id:
        return None
    path = home
    if path is None:
        for candidate in session_files():
            try:
                cur = json.loads(candidate.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(cur, dict) and cur.get('id') == session_id:
                path = candidate
                break
        else:
            return None
    try:
        cur = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        cur = None
    if not isinstance(cur, dict) or cur.get('id') != session_id:
        return {'state': 'gone', 'reason': "the device's session record is gone: it was taken down and started again, or removed",
                'ended_unix': None}
    state = cur.get('state')
    if state in ('ended', 'failed') or not supervisor_alive(cur):
        reason = cur.get('reason') or ''
        return {'state': state if state in ('ended', 'failed') else 'orphaned',
                'reason': SESSION_END_WORDS.get(reason, reason or 'its supervisor stopped'), 'ended_unix': cur.get('ended')}
    return None


def _take_ended(session_end, owner_gone):
    """a recorder's end check: the session's end, else (with --owner) the starting run's end"""
    if owner_gone is None:
        return session_end
    return lambda: session_end() or owner_gone()


def session_watch(session_id):
    """a callable for a recorder: session_end_info for SESSION_ID against the file that holds it now (None when none does)"""
    home = next((c for c in session_files() if _session_file_id(c) == session_id), None) if session_id else None
    return (lambda: session_end_info(session_id, home)) if home is not None else (lambda: None)


def _session_file_id(path):
    try:
        cur = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return cur.get('id') if isinstance(cur, dict) else None


def remaining_fields(s, now=None):
    """how much of the session is left: remaining_s in HOST time and, under a time scale, remaining_app_s on the app's clock"""
    left = round(s['bound_end'] - (now or time.time()), 1) if s.get('bound_end') else None
    out = {'remaining_s': left}
    n = session_time_scale(s)
    if n > 1 and left is not None:
        out['remaining_app_s'] = round(left / n, 1)
        out['remaining_note'] = 'remaining_s is host time; the app clock (time scale %d) has remaining_app_s left' % n
    return out


def session_lifetime(minutes, n):
    """what --minutes means for a session at time scale N, in both clocks (MEASURED lab-clean2 11-19: host minutes, always)"""
    out = {'host_minutes': minutes, 'app_minutes': round(minutes / float(n), 2), 'time_scale': n,
           'unit': '--minutes is host (wall-clock) minutes'}
    if n > 1:
        out['note'] = ('the session lives %d host minutes; the app clock runs at 1/%d, so the app gets %g minutes. For A app minutes ask '
                       '--minutes A*%d; the most is %d host minutes = %g app minutes at this scale'
                       % (minutes, n, out['app_minutes'], n, CU.MINUTES_MAX, CU.MINUTES_MAX / float(n)))
    return out


def record_tree_changed(s, since, until):
    """Compare existing accessibility replies sampled within a gap. Never send another host request."""
    import stat
    fr = frames(s)
    n = counter_get(s, 'text')
    newest = None
    for index in range(n - 1, max(-1, n - 9), -1):
        path = fr / ('frostline-text-result-%d.json' % index)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as file:
                st = os.fstat(file.fileno())
                if not stat.S_ISREG(st.st_mode) or not since <= st.st_mtime <= until or st.st_size > 2 * 1024 * 1024:
                    continue
                result = json.loads(file.read(2 * 1024 * 1024))
            nodes = result.get('nodes')
            if result.get('status') != 'ok' or not isinstance(nodes, list):
                continue
            signature = _tree_signature(nodes)
        except (AttributeError, OSError, TypeError, ValueError):
            continue
        if newest is None:
            newest = signature
        elif signature != newest:
            return True
    return False


def _record_rate_hold(s, adaptive):
    """lane active-density r3: a take holds the device at 60 Hz (DESIGN-adaptive-frame-rate.md) unless --adaptive-rate. Writes the
    hold marker the device's rate controller honours and waits up to 1 s for DisplayHost to report 60 Hz."""
    import frostline_rate as RATE
    out = {'held': False, 'adaptive': bool(adaptive)}

    def start():
        with contextlib.suppress(Exception):
            out['start'] = RATE.read_effective(frames(s))
        return out
    if adaptive or not s.get('id') or (s.get('frame_rate') or {}).get('state') == 'off':
        return start()
    marker = RATE.hold_path(STATE, s['id'])
    try:
        marker.parent.mkdir(mode=0o755, exist_ok=True)
        marker.touch()
    except OSError as e:
        out['hold_error'] = repr(e)[:160]
        return start()
    out.update(held=True, marker=str(marker))
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        eff = None
        with contextlib.suppress(Exception):
            eff = RATE.read_effective(frames(s))
        if eff is None or eff['hz'] == RATE.FAST:
            break
        time.sleep(0.02)
    return start()


def _record_rate_end(s, hold):
    """the take's frame_rate metadata: held at 60 Hz or adaptive, and the display rate at start and end with its change count"""
    import frostline_rate as RATE
    end = None
    with contextlib.suppress(Exception):
        end = RATE.read_effective(frames(s))
    st = hold.get('start') or {}
    fr = {'held_60hz': hold.get('held', False), 'adaptive': hold.get('adaptive', False),
          'hz_start': st.get('hz'), 'hz_end': (end or {}).get('hz'),
          'changes_during_take': (end['changes'] - st['changes']) if end and st.get('changes') is not None else None}
    if hold.get('hold_error'):
        fr['hold_error'] = hold['hold_error']
    return fr


def cmd_record(a, *, session=None, redact=lambda value: value):
    """lab 4 L4-0152: every presented frame kept once with its present time (frostline_record.py). --stop DIR ends a
    --background recording and prints its summary."""
    import frostline_record as REC
    if USERS.multi_user() and (getattr(a, 'status', False) or a.stop):
        _take_source(a.out)
    try:   # a switch whose recorder was killed keeps the device writing raw frames: whoever looks first removes it
        _s0 = read_session()
        if _s0 and _s0.get('frames') and (not USERS.multi_user() or not USERS.read_denial(AGENT_ROOT, DEVICE, _s0)):
            REC.reap_switch(frames(_s0), own_pid=os.getpid())
    except Exception:   # noqa: BLE001 - advisory
        pass
    if getattr(a, 'status', False):   # lab 5 r6: what a running (or finished) take is doing, without stopping it
        try:
            live = json.loads((Path(a.out) / 'live.json').read_text())
        except (OSError, ValueError):
            raise Fail('not-found', 'no recording status at %s (live.json): not a recording directory, or the take has not '
                       'started' % a.out, next='frostline record DIR --background ..., then frostline record --status DIR')
        live = dict(live)
        if live.get('state') in ('recording', 'waiting-for-motion'):   # the worker says so while it can; this says it when it cannot
            ident = {}
            try:
                ident = json.loads((Path(a.out) / 'session.json').read_text())
            except (OSError, ValueError):
                pass
            gone = session_end_info(ident.get('session')) if isinstance(ident, dict) else None
            alive = _recorder_alive(a.out)
            if gone:
                live.update(state='session-ended', session_ended=gone, note='the device session is over (%s): the take ends with the '
                            'frames it has; frostline record --stop %s returns them' % (gone['reason'], a.out))
            elif alive is False:
                live.update(state='recorder-gone', note='the recorder process is no longer running and wrote no summary: frostline '
                            'record --stop %s returns what is on disk' % a.out)
        return dict(live, ok=True, out=str(Path(a.out).resolve()))
    if a.stop:
        try:
            summ = REC.stop(a.out, wait=60)
        except (REC.OwnershipError, OSError, ValueError, TypeError) as e:
            if OUTS is not None:
                OUTS.forget(a.out)
            raise Fail('ownership', str(e), recovery=[{'path': str(a.out), 'role': 'recording',
                       'state': 'retained; stop incomplete', 'authorization': 'service-administrator'}])
        _record_publish_receipt(a.out)
        if summ.get('already_ended'):   # lab 5 r11: nothing was stopped; the answer is the ended take's own result
            summ['note'] = 'this recording had already ended; this is its result (nothing was stopped)'
        if summ.get('failure'):   # lab 5 r6: the worker's verdict (a still take) is this command's result too
            return dict(summ, ok=False, error=summ['failure']['kind'], message=summ['failure']['message'],
                        next=NEXT_BY_KIND.get(summ['failure']['kind']), out=str(Path(a.out).resolve()))
        if summ.get('recovered') and not summ.get('kept'):   # a recorder that died without frames: say so, never a bare failure
            return dict(summ, ok=False, error='recorder-gone', message=summ['note'], out=str(Path(a.out).resolve()))
        return dict(summ, ok=not summ.get('error') and summ.get('encode_status') != 'failed' and summ.get('kept', 0) > 0,
                    out=str(Path(a.out).resolve()))
    import frostline_region_record as REGION
    element = getattr(a, 'element', None)
    rect = getattr(a, 'rect', None)
    crop = bool(element is not None or rect is not None)
    if crop:
        try:
            if element is not None:
                REGION.target_args(element)
            if rect is not None:
                rect = REGION.point_rect(rect)
        except REGION.RegionError as error:
            raise Fail(error.code, str(error)) from error
        if a.raw or a.region or (element is not None and rect is not None):
            raise Fail('usage', 'choose one crop target, with PNG frames and without --region')
    region = None
    if a.region:
        try:
            region = [int(float(v)) for v in a.region.split(',')]
            assert len(region) == 4
        except (ValueError, AssertionError):
            raise Fail('usage', '--region x,y,w,h (points)')
    # lab 5 r5: --seconds is app time (wall:S = host time); the recorder itself runs at most MAX_SECONDS on the host
    default_duration = a.seconds is None
    a.seconds = 10.0 if default_duration else dur(a.seconds, '--seconds', 's')
    if not 0 < a.seconds < math.inf:
        raise Fail('usage', '--seconds must be more than 0')
    if a.scale not in ('native', '1', '2', '3'):
        raise Fail('usage', '--scale native|1|2|3')
    video_format = getattr(a, 'video_format', None)
    trim_idle = getattr(a, 'trim_idle', None)
    if trim_idle is not None:
        trim_idle = dur(trim_idle, '--trim-idle', 's', n=session_time_scale(session))
        if trim_idle < 0.001:
            raise Fail('usage', '--trim-idle caps frame holds at a duration of at least 1 ms')
    if a.raw and (video_format or trim_idle is not None):
        raise Fail('usage', '--video-format and --trim-idle encode PNG frames. Drop --raw.')
    a.video = a.video or bool(video_format or trim_idle is not None)
    video_format = video_format or 'mkv'
    min_frames = getattr(a, 'min_frames', 1)   # the CLI default is 2; a caller that builds its own arguments keeps every take
    start_on_motion, motion_timeout = getattr(a, 'start_on_motion', False), getattr(a, 'motion_timeout', REC.MOTION_TIMEOUT)
    if min_frames < 1:
        raise Fail('usage', '--min-frames is 1 or more (1 keeps a take of a still screen; the default 2 fails it)')
    if not (0 < motion_timeout <= REC.MAX_SECONDS):
        raise Fail('usage', '--motion-timeout must be in (0, %d] app seconds' % REC.MAX_SECONDS)
    owner_gone = None
    if getattr(a, 'owner', None):   # goru re-review finding 5: the take ends when the run that started it is gone
        try:
            owner_gone = REC.owner_lease(a.owner)
        except ValueError as e:
            raise Fail('usage', str(e), next='frostline record DIR --background   (without --owner)')
    s = require_read(session if session is not None else live_session(), DEVICE)
    if expected := os.environ.get('FROSTLINE_RECORD_SESSION'):
        if expected != s.get('id'):
            raise Fail('permission', 'The recording source session changed.')
    if os.environ.get('FROSTLINE_VIEW_LEASE'):
        _control_check(s)

    def authorize():
        if USERS.multi_user():
            require_read(s, DEVICE)
            if (read_session_raw() or {}).get('id') != s.get('id'):
                raise Fail('permission', 'The recording source session changed.')

    if a.raw and a.video:
        raise Fail('usage', '--raw writes unencoded frames and --video encodes PNGs: drop --raw (PNG is the default; a 3x raw frame is 12.6 MB)')
    interval_ms = record_interval_ms(a)
    if crop and getattr(a, 'native', False):
        a.quality = 'full'
    stream_cfg, quality_note = record_stream(a)
    if (default_duration or getattr(a, 'watch_window', False)) and a.native:
        frame_mb, _ = record_frame_mb(s, a, frames(s))
        max_s, _ = native_seconds_fit(a.max_mb, frame_mb, start_on_motion, rate=native_pacing_rate(s))
        a.seconds = min(a.seconds, max_s or 0.001)
    fit = record_fit(a, s, session_time_scale(s), frames(s), interval_ms, stream=stream_cfg) if not os.environ.get('FROSTLINE_RECORD_WORKER') else None
    if fit and fit.get('warning'):
        print('frostline record: %s' % fit['warning'], file=sys.stderr, flush=True)
    slowmo_check(a, s)   # lab 4 L4-0197
    out = Path(a.out).resolve()
    _stage_umask(out)
    if a.video and not a.raw and not a.stop and not REC.ffmpeg():   # lab 4 L4-0189 (dogfood 4.34 #5): say so before recording
        print('frostline record: --video needs ffmpeg, which is not installed: %s (recording the frames only)' % FFMPEG_INSTALL,
              file=sys.stderr, flush=True)
    try:
        out.mkdir(parents=True, exist_ok=True)
        probe = out / ('.frostline-write-%d' % os.getpid())
        probe.write_bytes(b'')
        probe.unlink()
    except PermissionError:
        raise Fail('permission', 'cannot write the recording into %s (permission denied)' % out, path=str(out),
                   next='frostline record /tmp/take ...   (a directory you and Frostline can both write)')
    st = os.statvfs(str(out))
    if st.f_bavail * st.f_frsize < (a.max_mb + 2048) * 1e6:
        raise Fail('disk', 'less than --max-mb + 2 GB free under %s (%.1f GB free, %.1f GB needed)' % (out, st.f_bavail * st.f_frsize / 1e9, (a.max_mb + 2048) / 1e3), next='frostline gc --dry-run, or a smaller --max-mb, or another directory')
    if any(os.path.lexists(out / x) for x in ('recorder.pid', 'session.json', 'recorder-identity.json',
            'recording-complete.json', 'summary.json', 'frames', 'frames.raw', 'frames.json')):
        raise Fail('ownership', 'recording evidence already exists; use a new output directory')
    if a.background:   # the same command in its own session; --stop DIR (or DIR/stop) ends it
        raw = getattr(a, 'raw_out', None)   # L4-0233: a member's recorder writes the service user's scratch, not the stage
        argv = [sys.executable, '-B', str(Path(__file__).resolve())] + [str(out) if raw and x == raw else x
                                                                        for x in sys.argv[1:] if x != '--background']
        if default_duration:
            argv += ['--seconds', str(a.seconds)]
        with open(out / 'recorder.json', 'wb') as record_log:
            # the worker's progress lines would land in recorder.json (its stdout): it reports through DIR/live.json only
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=record_log, stderr=subprocess.STDOUT,
                                 start_new_session=True, close_fds=True,
                                 env=dict(os.environ, FROSTLINE_RECORD_WORKER='1', FROSTLINE_RECORD_SESSION=s['id']))
        # The worker publishes its own PID with the rest of the take identity.
        # A parent-created PID file would collide with repeat-start refusal.
        deadline = time.time() + 5
        while time.time() < deadline and not (out / 'frames.json').exists() and p.poll() is None:
            if crop:
                if (out / 'capture-ready').exists():
                    break
                time.sleep(0.05)
                continue
            if (out / 'frames').exists() or (out / 'frames.raw').exists() or (out / 'live.json').exists():
                break
            time.sleep(0.05)
        if crop and not (out / 'capture-ready').exists():
            raise Fail('capture-start', 'region recorder did not become ready; stop this take to collect any evidence')
        return {'ok': p.poll() is None, 'pid': p.pid, 'out': str(out), 'stop': 'frostline record --stop %s' % out,
                'status': 'frostline record --status %s   (frames written, last present age; also %s/live.json)' % (out, out),
                'error': None if p.poll() is None else (out / 'recorder.json').read_text()[-300:]}
    try:
        with (out / 'recorder.pid').open('x') as pid_file:
            pid_file.write(str(os.getpid()))
    except FileExistsError:
        raise Fail('ownership', 'recording output was claimed; retain the original take')
    ident = _record_identity(s, out)
    REC.publish_identity(out, ident)
    motion_on = bool(a.motion or a.slowmo or element is not None)   # lab 4 L4-0197: the layer export rides along with the frames
    if (a.strip or a.slowmo) and a.raw:
        raise Fail('usage', '--strip reads PNG frames; drop --raw', next='frostline record DIR --slowmo N --strip')
    if crop and motion_on and _motion_state(s).exists():
        raise Fail('busy', 'the device already has a motion capture; finish it before the region take')
    work = None
    frame_out = out
    if crop:
        (R / 'tmp').mkdir(parents=True, exist_ok=True)
        work = tempfile.TemporaryDirectory(prefix='region-record-', dir=R / 'tmp')
        frame_out = Path(work.name)
    if motion_on:
        if crop:
            motion_start(s, layers=1200, frames_cap=2400, mb=16)
        else:
            motion_start(s)
    progress = None   # lab 5 r6: one stderr line every 2 s (a --background worker and the MCP server read DIR/live.json)
    if not os.environ.get('FROSTLINE_RECORD_WORKER') and not getattr(a, 'quiet', False):
        progress = lambda line: print(line, file=sys.stderr, flush=True)
    if getattr(a, 'native', False):   # lab 2 t131 (#678): DisplayHost renders every presented frame at the app's scale
        if region:
            raise Fail('usage', '--region is not supported with --native', next='frostline record DIR --native --seconds 5')
        host = R / 'tmp' / ('native-rec-%d-%d' % (os.getpid(), int(time.time())))   # DisplayHost's write boundary (Landlock)
        try:
            (R / 'tmp').mkdir(parents=True, exist_ok=True)
            hs = os.statvfs(str(R / 'tmp'))
        except OSError as e:
            raise Fail('permission', 'cannot use the state tmp dir for the native take: %s' % e, next='frostline doctor --host')
        if hs.f_bavail * hs.f_frsize < (a.max_mb + 2048) * 1e6:
            raise Fail('disk', 'less than --max-mb + 2 GB free under %s (%.1f GB free, %.1f GB needed)' % (R / 'tmp', hs.f_bavail * hs.f_frsize / 1e9, (a.max_mb + 2048) / 1e3), next='frostline gc --yes   (raw frames of a killed native take), then a smaller --max-mb or --scale 2')
        nscale = 0 if a.scale == 'native' else int(a.scale)

        def first_frame():   # frame 0: the screen as it is, the same render as `screenshot --native` (not rotated: nor is the take)
            timeout = 2.0 if USERS.multi_user() else 10.0 + 2.0 * session_time_scale(s)
            rgba, w, h, info = native_frame(s, scale=nscale, timeout=timeout)
            return rgba, w, h, info.get('scale')
        rec = REC.NativeRecorder(frames(s), host, frame_out, a.seconds, scale=nscale, raw=a.raw,
                                 max_mb=a.max_mb, time_scale=_record_time_scale(s), redact=redact, first_frame=first_frame,
                                 start_on_motion=start_on_motion, motion_timeout=motion_timeout, progress=progress,
                                 ended=_take_ended(session_watch(s.get('id')), owner_gone), interval_ms=interval_ms, stream=stream_cfg,
                                 tree_changed=lambda since, until: record_tree_changed(s, since, until), authorize=authorize,
                                 **({'control_out': out} if crop else {}))
    else:
        rec = REC.Recorder(frames(s), frame_out, a.seconds, region=region, raw=a.raw, max_mb=a.max_mb, size=screen_size(s),
                           time_scale=_record_time_scale(s), redact=redact, start_on_motion=start_on_motion,
                           motion_timeout=motion_timeout, progress=progress, ended=_take_ended(session_watch(s.get('id')), owner_gone),
                           interval_ms=interval_ms, authorize=authorize, **({'control_out': out} if crop else {}))
    old = signal.signal(signal.SIGTERM, lambda *x: setattr(rec, 'stop', True))
    old_int = signal.signal(signal.SIGINT, lambda *x: setattr(rec, 'stop', True))
    rate_hold = _record_rate_hold(s, getattr(a, 'adaptive_rate', False))   # lane active-density r3
    try:
        authorize()
        summ = rec.run()
        authorize()
        summ['frame_rate'] = _record_rate_end(s, rate_hold)
        if crop:
            import frostline_motion as MO
            export = None
            if motion_on:
                motion_dir = frame_out / 'motion'
                motion_on = False
                motion_stop(s, motion_dir, max_mb=32, transient=True)
                if element is not None:
                    export = MO.Motion(motion_dir)
            try:
                summ.update(REGION.crop_take(frame_out, out, element=element, rect=rect, export=export,
                                             native=a.native, summary=summ))
            except (REGION.RegionError, MO.MotionError) as error:
                raise Fail(getattr(error, 'code', 'tracking'), str(error)) from error
            (out / 'summary.json').write_text(json.dumps(redact(summ), indent=1))
    except Fail as error:
        if isinstance(rec, REC.NativeRecorder):
            rec._cleanup()
        if crop:
            (out / 'summary.json').write_text(json.dumps(redact({'frames': 0, 'kept': 0,
                'failure': {'kind': error.kind, 'message': error.message}})))
            REC.complete_identity(out)
            _record_publish_receipt(out)
        raise
    except ValueError as e:
        raise Fail('usage', str(e))
    except REC.SessionEndedEmpty as e:
        msg = 'nothing was captured: the device session ended (%s) before the first frame was kept' % e.info['reason']
        # a background take has no caller waiting: its verdict is its summary, which `record --stop` returns
        (out / 'summary.json').write_text(json.dumps(redact({'frames': 0, 'kept': 0, 'ended_by': 'session-ended', 'session_ended': e.info,
                                                             'failure': {'kind': 'session-ended', 'message': msg}}), indent=1))
        REC.complete_identity(out)
        _record_publish_receipt(out)
        raise Fail('session-ended', msg, session_ended=e.info, next=NEXT_BY_KIND['session-ended'])
    except REC.NativeUnsupported as e:
        raise Fail('unsupported', str(e), next='frostline update   (record --native needs a kit with the native recorder, #678)')
    finally:
        signal.signal(signal.SIGTERM, old)
        signal.signal(signal.SIGINT, old_int)
        if rate_hold.get('marker'):
            with contextlib.suppress(OSError):
                os.unlink(rate_hold['marker'])
        if work is not None:
            if motion_on:
                with contextlib.suppress(Fail, OSError):
                    motion_stop(s, frame_out / 'motion', max_mb=32, transient=True)
            work.cleanup()
    # lab 5 r6 (plan part C, audit row 6): a take in which nothing moved is a failure, said in one sentence, with the take kept.
    # Before, `record` returned ok with one frame (or, --native, "unsupported") and the caller found out at the encode.
    failure = None
    if summ.get('ended_by') == 'session-ended':   # cut short, not still: the take returns what it kept and says why it is short
        summ['note'] = ('the device session ended after %.1f app s (%s): the take holds the %d frames captured until then' % (
            summ.get('seconds') or 0.0, (summ.get('session_ended') or {}).get('reason'), summ.get('frames', 0)))
    elif summ.get('frames', summ.get('kept', 0)) < min_frames or (summ.get('still') and min_frames > 1):
        waited = bool(start_on_motion and not (summ.get('start') or {}).get('motion_seen'))
        n = session_time_scale(s)
        if summ.get('still'):
            msg = REC.still_message(motion_timeout if waited else summ.get('seconds') or a.seconds, n, summ.get('frames', 0), waited)
        else:
            msg = 'the take has %d frames, fewer than --min-frames %d' % (summ.get('frames', 0), min_frames)
        failure = {'kind': 'still', 'message': msg}
        summ['failure'] = failure
        (out / 'summary.json').write_text(json.dumps(redact(summ), indent=1))
    if quality_note:
        summ['quality_note'] = quality_note
    if a.video and not a.raw and not failure and not summ.get('video_live'):
        ad = None
        if not a.no_audio:   # lab 4 L4-0155: the device audio capture (lab 2 C109), when the session has one
            import frostline_audio as FA
            ad = FA.find(s.get('frames'), s.get('run'))
        summ.update(REC.encode(out, None if a.scale == 'native' else int(a.scale), summ['scale'], audio_dir=ad, redact=redact,
                               video_format=video_format, trim_idle=trim_idle))
        summ['video_wanted'] = True
        if summ.get('encode_status') == 'unavailable':   # lab 4 L4-0189: name the fix
            summ['why'] = 'ffmpeg is not installed. The frames and frames.ffconcat are kept. To encode video.%s, install ffmpeg.' % video_format
            summ['next'] = FFMPEG_INSTALL
        (out / 'summary.json').write_text(json.dumps(redact(summ), indent=1))
    elif a.scale not in ('native', str(summ['scale'])):
        summ['scale_note'] = 'frames are native %dx; --scale %s applies to --video (nearest neighbour), native %sx needs DisplayHost phase 2' % (
            summ['scale'], a.scale, a.scale)
    if motion_on or a.strip:
        a.strip = a.strip or bool(a.slowmo)
        record_extras(a, s, out, summ, motion_on)
        (out / 'summary.json').write_text(json.dumps(redact(summ), indent=1))
    if summ['clock'] == 'observed':
        summ['note'] = 'this kit has no present record (FRAMES/display.present): times are when each frame was first seen, presented frames uncounted'
    REC.complete_identity(out)
    _record_publish_receipt(out)
    if failure:
        return dict(summ, ok=False, error=failure['kind'], message=failure['message'], next=NEXT_BY_KIND[failure['kind']],
                    out=str(out))
    return dict(summ, ok=not summ.get('error') and summ.get('encode_status') != 'failed' and summ['kept'] > 0, out=str(out))


# ------------------------------------------------------------------------------------------- capture (lab 5 r6, plan part D)
# One command for "a smooth clip of this flow at 3x": rehearse the flow at time scale 1 with the native recorder on (the
# flow must pass; the recorder's per-frame render + write cost is the measurement), pick the smallest time scale at which
# that cost fits a 60 Hz frame slot with head-room, launch again at that scale, record every presented frame at the
# native scale from the first motion, run the flow, and encode the take on the app's clock at --fps. Lab 3's 11-17
# Factory Town takes did each of these by hand (ftcap.sh) and lost three to a still screen, a hand-converted duration
# and a scale that was too low. Each step is this CLI's own verb, run as a child, so capture adds no second code path.
CAPTURE_SCALES = (1, 2, 4, 8, 16, 32)
CAPTURE_HEADROOM = 0.7   # a frame's cost may use this share of its slot


def capture_rehearses(a):
    """r27: real time (the default, --time-scale 1) needs no rehearsal: the take is the same run. A slowed clock (auto or N) rehearses first
    unless --no-rehearse; --rehearse asks for it at real time too"""
    return not a.no_rehearse and (a.time_scale != '1' or bool(a.rehearse))


def capture_max_missed(a):
    """r27: at real time the missed frames are the answer (the clip shows what this box presented), so they are reported, not failed;
    a slowed clock is asked for a smooth clip, so it fails on any (0), unless --max-missed says otherwise"""
    if a.max_missed is not None:
        return a.max_missed
    return 0 if a.time_scale != '1' else 1 << 30


def capture_pick_scale(cost_ms, hz=60.0, headroom=CAPTURE_HEADROOM):
    """the smallest time scale at which a frame costing COST_MS of host time fits its slot (1000/hz x N) with head-room;
    None when even the largest does not"""
    for n in CAPTURE_SCALES:
        if cost_ms <= headroom * 1000.0 / hz * n:
            return n
    return None


def capture_cost(frames):
    """the p90 of render + write ms over a rehearsal take's recorded frames (frames.json rows), or None without any"""
    c = sorted(r['render_ms'] + r.get('write_ms', 0.0) for r in frames if r.get('render_ms') is not None)
    return round(c[min(len(c) - 1, int(len(c) * 0.9))], 3) if c else None


def _capture_child(args, timeout, log, shown=None):
    """one frostline verb as a child of this CLI: (exit code, its JSON result or {})"""
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve())] + [str(x) for x in args],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        rc, text = p.returncode, p.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired as e:
        rc, text = 124, (e.stdout or b'').decode('utf-8', 'replace')
    out = {}
    for line in reversed(text.strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except ValueError:
            continue
    label = [str(x) for x in (shown if shown is not None else args)]   # what is written down: a step's typed text never is
    log.append({'verb': ' '.join(label[:3]), 'rc': rc, 'wall_s': round(time.time() - t0, 2),
                'error': out.get('error'), 'message': (out.get('message') or '')[:300] or None})
    print('frostline capture: %s -> %s (%.1f s)' % (' '.join(label[:2]), 'ok' if rc == 0 else 'exit %d' % rc,
                                                    time.time() - t0), file=sys.stderr, flush=True)
    return rc, out if isinstance(out, dict) else {}


def _capture_steps(flow_out, n):
    """per-step timings of a flow result on the app clock (the flow ran at time scale N)"""
    rows = flow_out.get('steps') or flow_out.get('rows') or []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        ms = r.get('ms') if r.get('ms') is not None else r.get('wall_ms')
        out.append({'step': r.get('step') or r.get('name') or r.get('cmd') or r.get('command'), 'ok': r.get('ok', r.get('status')),
                    'wall_ms': ms, 'app_ms': None if ms is None else round(ms / float(n), 1)})
    return out


CAPTURE_PAUSE_MS = 100.0   # a gap longer than this between two presents is a pause in the motion, not a slow frame
CAPTURE_LATE = 1.5         # a present interval over this many slots is late
CAPTURE_LATE_SHARE = 0.10  # more late intervals than this share: the time scale was too low for this scene
CAPTURE_PACE_MIN = 20      # fewer motion intervals than this say nothing


def capture_pace(frames, fps=60.0):
    """how the app paced its presents during a take, on the app clock (frames.json rows): the intervals between presents
    that belong to one motion (pauses excluded), how many were late for FPS, and the verdict `too_low` = the picked time
    scale did not give the app room to draw every frame"""
    t = [r['t_ms'] for r in frames if r.get('t_ms') is not None and not r.get('before_start')]
    iv = sorted(b - a for a, b in zip(t, t[1:], strict=False) if 0 < b - a <= CAPTURE_PAUSE_MS)
    if not iv:
        return {'intervals': 0, 'late': 0, 'late_share': None, 'p50_ms': None, 'p90_ms': None, 'motion_fps': None, 'too_low': False}
    slot = 1000.0 / fps
    late = sum(1 for x in iv if x > CAPTURE_LATE * slot)
    share = late / float(len(iv))
    return {'intervals': len(iv), 'late': late, 'late_share': round(share, 4), 'p50_ms': round(iv[len(iv) // 2], 2),
            'p90_ms': round(iv[min(len(iv) - 1, int(len(iv) * 0.9))], 2), 'motion_fps': round(1000.0 * len(iv) / sum(iv), 1),
            'too_low': len(iv) >= CAPTURE_PACE_MIN and share > CAPTURE_LATE_SHARE}


def capture_take_seconds(seconds, n):
    """lab 5 r8: the take's --seconds (app time) that the recorder accepts at time scale n"""
    import frostline_record as REC
    return round(min(float(seconds), REC.MAX_SECONDS / float(n)), 3)


def capture_cut_short(summ, max_mb, seconds):
    """lab 5 r8: why the recorder ended on its own before the flow did (None when it did not), with what to give next time.
    MEASURED: a 16 s flow at 3x filled the default 8192 MB after 650 frames (9.7 s); capture reported ok."""
    by = (summ or {}).get('ended_by')
    if by == 'max_mb':
        got = float(summ.get('footage_s') or 0)
        return ('the take filled --max-mb %d after %d frames (%.1f s) while the flow was still running, so the clip would stop '
                'early; nothing was encoded. A frame at this scale is about %.0f MB before encoding: give --max-mb %d or more '
                'for a flow twice as long' % (max_mb, summ.get('frames') or 0, got,
                                              max_mb / max(1, summ.get('frames') or 1), int(max_mb * 2.5)))
    if by in ('seconds', 'time'):
        return ('the take reached its longest length (%g app s) while the flow was still running; give --seconds more, or a '
                'lower --time-scale (a take is at most 600 s on the host)' % seconds)
    return None


def capture_next_scale(n):
    """the next time scale above N that capture tries, or None"""
    return next((x for x in CAPTURE_SCALES if x > n), None)


def capture_check_args(checks, timeout=None, step='capture-check'):
    """--check visible:LABEL | gone:LABEL | pixel:COND, as the arguments of one `frostline expect`"""
    args = ['expect', '--step', step]
    for c in checks or ():
        kind, _, val = str(c).partition(':')
        if kind not in ('visible', 'gone', 'pixel') or not val:
            raise Fail('usage', '--check is visible:LABEL, gone:LABEL or pixel:X,Y=RRGGBB (see frostline expect --help): got %r' % c,
                       next='frostline capture OUT --app NAME --setup go.yaml --check "visible:Fly to Factory Town" --flow fly.yaml')
        if kind == 'pixel':
            pixel_spec(val)
        args += ['--' + kind, val]
    if timeout is not None:
        args += ['--timeout', timeout]
    return args


def cmd_capture(a):
    import frostline_record as REC
    out = Path(a.out).resolve()

    def flow_file(path, what):
        f = Path(path).resolve()
        try:
            readable = f.is_file() and os.access(f, os.R_OK)
        except OSError:
            readable = False
        if not readable:
            raise Fail('usage', 'no %s Frostline can read at %s (it runs as the service user: /tmp or /var/tmp works)' % (what, f),
                       next='frostline capture OUT --app NAME --flow /tmp/FLOW.yaml')
        return f

    frame_mb, scale = record_frame_mb({}, argparse.Namespace(native=True, scale=str(a.scale)), None)
    max_s, _ = native_seconds_fit(a.max_mb, frame_mb, start_on_motion=True)
    seconds = min(120.0, max_s) if a.seconds is None else a.seconds
    if not 0 < seconds < math.inf:
        raise Fail('usage', 'capture needs a positive --seconds within its recording budget')
    native_fit(seconds, '--seconds', a.max_mb, frame_mb, scale, start_on_motion=True)
    flow = flow_file(a.flow, 'flow')
    setup = flow_file(a.setup, 'setup flow') if a.setup else None
    check = capture_check_args(a.check, a.check_timeout) if a.check else None
    if a.time_scale != 'auto' and (not str(a.time_scale).isdigit() or not 1 <= int(a.time_scale) <= 64):
        raise Fail('usage', '--time-scale auto, or 1..64')
    a.max_missed = capture_max_missed(a)
    retries = a.retries if a.retries is not None else (1 if a.time_scale == 'auto' else 0)
    if retries < 0:
        raise Fail('usage', '--retries is 0 or more')
    if not REC.ffmpeg():
        raise Fail('unsupported', 'capture encodes with ffmpeg, which is not installed', next=FFMPEG_INSTALL)
    cur = read_session() or {}
    if cur.get('state') in ('ready', 'launching'):
        raise Fail('busy', 'a device is up (%s): capture launches the app itself, twice' % cur.get('state'),
                   next='frostline down, then frostline capture again')
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise Fail('usage', '%s is not empty: capture writes a new directory' % out)
    except PermissionError:
        raise Fail('permission', 'cannot write into %s' % out, next='frostline capture /tmp/clip --app NAME --flow FLOW.yaml')
    log, t_all = [], time.time()
    up = ['up', a.app, '--scale', a.scale, '--minutes', 60] + list(a.up_arg or [])
    mine = {}   # REVIEW-1286 F8: the session this capture's own `up` started; the only one its downs stop

    def own_down():
        argv = down_own(mine.pop('sid', None), 'capture: the app launch it made')
        if argv:
            _capture_child(argv, 120, log)

    def run_flow(f, n, where):
        return _capture_child((['flow', f, '--live'] if f.suffix == '.json' else ['flow', f]) + ['--output', where], 900 * n, log)

    def fail(kind, message, **more):
        own_down()
        (out / 'capture.json').write_text(json.dumps(dict(more, ok=False, error=kind, message=message, log=log), indent=1))
        raise Fail(kind, message, out=str(out), log=log, **more)

    def reach(n, tag):
        """bring the app up at time scale N, run --setup, and hold the --check conditions: only then may a recorder start"""
        rc, r = _capture_child(up + (['--time-scale', n] if n > 1 else []), 600 + 60 * n, log)
        mine['sid'] = own_launch_session(r)
        if rc:
            fail('launch-failed', '%s: the app did not come up at time scale %d: %s' % (tag, n, r.get('message') or r.get('error')))
        if setup is not None:
            rc, fo = run_flow(setup, n, out / ('%s-setup' % tag))
            if rc:
                fail('flow-failed', '%s: the setup flow failed at time scale %d, nothing was recorded: %s' % (
                    tag, n, fo.get('message') or fo.get('error') or 'exit %d' % rc), time_scale=n, report=str(out / ('%s-setup' % tag)))
        if check is not None:
            rc, r = _capture_child(check, 120 + 60 * n, log)
            if rc:
                shot = None
                try:   # the evidence lives in the run record, which `down` may fold away: keep a copy beside the result
                    shot = out / ('%s-check-failed.png' % tag)
                    shutil.copyfile(r['screenshot'], shot)
                except (OSError, KeyError, TypeError):
                    shot = None
                fail('expectation', '%s: the screen is not the one to record (nothing was recorded): %s' % (
                    tag, r.get('message') or r.get('error') or 'expect exit %d' % rc), time_scale=n, unmet=r.get('unmet'),
                    visible=r.get('visible'), screenshot=str(shot) if shot else r.get('screenshot'))
            return r
        return None

    # 1. rehearsal at time scale 1, native recorder on: does the flow pass, and what does a frame cost?
    rehearsal = None
    if capture_rehearses(a):
        rehearsal_mb = 2048
        reach(1, 'rehearsal')
        rehearsal_s, _ = native_seconds_fit(rehearsal_mb, frame_mb, start_on_motion=True,
                                            rate=native_pacing_rate(read_session()))
        rc, r = _capture_child(['record', out / 'rehearsal', '--native', '--scale', a.scale, '--raw', '--background', '--seconds', rehearsal_s,
                                '--start-on-motion', '--motion-timeout', 300, '--max-mb', rehearsal_mb], 60, log)
        if rc:
            fail('error', 'rehearsal: the native recorder did not start: %s' % (r.get('message') or r.get('error')))
        rc_f, fo = run_flow(flow, 1, out / 'rehearsal-flow')
        rc, rs = _capture_child(['record', '--stop', out / 'rehearsal'], 180, log)
        own_down()
        if rc_f:
            fail('flow-failed', 'rehearsal: the flow failed at time scale 1, nothing was recorded: %s' % (
                fo.get('message') or fo.get('error') or 'exit %d' % rc_f), flow=fo.get('failure') or fo.get('failed'),
                report=str(out / 'rehearsal-flow'))
        try:
            frames_r = json.loads((out / 'rehearsal' / 'frames.json').read_text()).get('frames', [])
        except (OSError, ValueError):
            frames_r = []
        cost = capture_cost(frames_r)
        (out / 'rehearsal' / 'frames.raw').unlink(missing_ok=True)   # the rehearsal's pixels are not the product
        if cost is None:
            fail('still', 'rehearsal: the flow passed but the screen never changed, so there is nothing to capture',
                 report=str(out / 'rehearsal-flow'))
        rehearsal = {'frames': len(frames_r), 'frame_cost_ms_p90': cost, 'footage_s': rs.get('footage_s'),
                     'steps': _capture_steps(fo, 1)}
    if a.time_scale == 'auto':
        if rehearsal is None:
            raise Fail('usage', '--time-scale auto needs the rehearsal (drop --no-rehearse, or give --time-scale N)')
        n = capture_pick_scale(rehearsal['frame_cost_ms_p90'])
        if n is None:
            fail('unsupported', 'a frame costs %.0f ms here: even time scale %d leaves no head-room for 60 fps' % (
                rehearsal['frame_cost_ms_p90'], CAPTURE_SCALES[-1]), rehearsal=rehearsal)
    else:
        n = int(a.time_scale)

    # 2. the take; when the app's own present rate shows the scale was too low, once more at the next scale
    def take_at(n, take):
        reach(n, 'take-ts%d' % n)
        # lab 5 r8: the recorder runs at most REC.MAX_SECONDS on the host, so at scale n the take is at most that / n app seconds.
        # The default 120 app s was refused at scale 16 ("--seconds must be ... at most 600 s on the host") after a 5 minute setup.
        duration = capture_take_seconds(seconds, n)
        rate = native_pacing_rate(read_session())
        if a.seconds is None:
            fits, _ = native_seconds_fit(a.max_mb, frame_mb, start_on_motion=True, rate=rate)
            duration = min(duration, fits or 0.001)
        try:
            native_fit(duration, '--seconds', a.max_mb, frame_mb, scale, start_on_motion=True, rate=rate)
        except Fail as e:
            fail(e.kind, e.message, **e.extra)
        rc, r = _capture_child(['record', take, '--native', '--scale', a.scale, '--background', '--seconds', duration,
                                '--start-on-motion', '--motion-timeout', 600, '--max-mb', a.max_mb, '--quality', 'full'], 60 + 10 * n, log)   # capture encodes the PNGs itself
        if rc:
            fail('error', 'the native recorder did not start: %s' % (r.get('message') or r.get('error')))
        rc_f, fo = run_flow(flow, n, out / ('flow-ts%d' % n))
        rc_s, summ = _capture_child(['record', '--stop', take], 300 + 20 * n, log)
        own_down()
        if rc_f:
            fail('flow-failed', 'the flow failed at time scale %d%s: %s' % (
                n, ' (it passed the rehearsal)' if rehearsal else '', fo.get('message') or fo.get('error') or 'exit %d' % rc_f),
                time_scale=n, report=str(out / ('flow-ts%d' % n)), take=str(take))
        if rc_s:
            fail(summ.get('error') or 'error', 'the take: %s' % (summ.get('message') or 'record --stop exit %d' % rc_s), time_scale=n,
                 take=str(take))
        cut = capture_cut_short(summ, a.max_mb, duration)
        if cut:   # lab 5 r8: a take that ended before its flow did is not a clip of the flow; it said ok with 9.7 s of 16.3
            fail('error', cut, time_scale=n, take=str(take), frames=summ.get('frames'), footage_s=summ.get('footage_s'))
        try:
            rows = json.loads((take / 'frames.json').read_text()).get('frames', [])
        except (OSError, ValueError):
            rows = []
        pace = capture_pace(rows, a.fps)
        missed = summ.get('missed') or 0
        return {'time_scale': n, 'take': str(take), 'frames': summ.get('frames'), 'missed': missed, 'app_fps': summ.get('fps'),
                'pace': pace, 'too_low': pace['too_low'] or missed > a.max_missed, 'summ': summ, 'flow': fo}

    tries = [take_at(n, out / ('take-ts%d' % n))]
    while tries[-1]['too_low'] and len(tries) <= retries:
        nxt = capture_next_scale(tries[-1]['time_scale'])
        if nxt is None:
            break
        print('frostline capture: at time scale %d the app presented %s fps in motion (%s %% of intervals late, %d missed): '
              'once more at %d' % (tries[-1]['time_scale'], tries[-1]['pace']['motion_fps'],
                                   round(100 * (tries[-1]['pace']['late_share'] or 0), 1), tries[-1]['missed'], nxt),
              file=sys.stderr, flush=True)
        tries.append(take_at(nxt, out / ('take-ts%d' % nxt)))

    def badness(t):
        return (t['missed'] > a.max_missed, t['pace']['late_share'] if t['pace']['late_share'] is not None else 1.0)
    best = min(tries, key=badness)   # the earlier (faster) take wins a tie
    for t in tries:
        if t is not best:
            shutil.rmtree(Path(t['take']) / 'frames', ignore_errors=True)   # keep its numbers, not its pixels
    n, take, summ, fo = best['time_scale'], Path(best['take']), best.pop('summ'), best.pop('flow')
    for t in tries:
        t.pop('summ', None), t.pop('flow', None)
    # 3. encode on the app's clock at a constant --fps
    video = out / 'capture.mp4'
    enc = subprocess.run([REC.ffmpeg(), '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', str(take / 'frames.ffconcat'),
                          '-vf', 'fps=%d,scale=trunc(iw/2)*2:trunc(ih/2)*2' % a.fps, '-c:v', 'libx264', '-preset', 'medium', '-crf', '16',
                          '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(video)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if enc.returncode or not video.exists():
        fail('error', 'the encode failed: %s' % enc.stderr.decode('utf-8', 'replace')[-300:], take=str(take))
    missed = best['missed']
    how = 'given'
    if a.time_scale == 'auto':
        how = 'auto: p90 frame cost %.1f ms needs %d (slot %.1f ms x %.0f %%)' % (
            rehearsal['frame_cost_ms_p90'], tries[0]['time_scale'], 1000.0 / 60 * tries[0]['time_scale'], CAPTURE_HEADROOM * 100)
    if len(tries) > 1:
        how += '; retried at %d because the app presented %s fps in motion at %d (%.0f %% of intervals late); kept %d' % (
            tries[1]['time_scale'], tries[0]['pace']['motion_fps'], tries[0]['time_scale'],
            100 * (tries[0]['pace']['late_share'] or 0), n)
    result = {'ok': missed <= a.max_missed, 'out': str(out), 'video': str(video), 'take': str(take), 'time_scale': n,
              'time_scale_how': how, 'scale': int(a.scale), 'fps': a.fps, 'width': summ.get('width'), 'height': summ.get('height'),
              'frames': summ.get('frames'), 'presented': summ.get('presented'), 'missed': missed,
              'footage_s': summ.get('footage_s'), 'seconds': summ.get('seconds'), 'app_fps': summ.get('fps'), 'pace': best['pace'],
              'tries': tries, 'checked': list(a.check or []) or None,
              'steps': _capture_steps(fo, n), 'rehearsal': rehearsal, 'wall_s': round(time.time() - t_all, 1), 'log': log}
    if best['pace']['too_low']:
        result['pace_note'] = ('the app still presented %s fps in motion at time scale %d (%.0f %% of intervals late): either the '
                               'scene needs a higher scale (--time-scale %s) or the app itself draws below %d fps' % (
                                   best['pace']['motion_fps'], n, 100 * best['pace']['late_share'],
                                   capture_next_scale(n) or n, a.fps))
    if missed > a.max_missed:
        result.update(error='missed-frames', message='%d presented frames were not recorded (--max-missed %d): the clip would '
                      'stutter; a higher --time-scale gives the recorder more room' % (missed, a.max_missed))
    (out / 'capture.json').write_text(json.dumps(result, indent=1))
    return result


# ------------------------------------------------------------------------------------------------------------ take (tooling lane)
# One call from "the screen is as it is" to numbers, anomaly flags and one contact strip:
# start the recorder, run the steps, wait until the screen has been still, stop, and say what happened as text. Video only on request. v1
# applies the session's own time scale throughout (lab 3's live switch is not in the kit yet) and reads change points from the frame rows.
TAKE_TILES = 12
TAKE_PIXEL_TOKENS = 750.0   # about one token per this many pixels of a picture


def take_steps(a):
    import shlex
    steps = []
    for text in a.step or []:
        words = shlex.split(text)
        if words[:1] == ['frostline']:
            words = words[1:]
        if not words or words[0].startswith('-'):
            raise Fail('usage', '--step takes a frostline command line without the word frostline, e.g. --step \'tap-label "General"\'')
        if words[0] in ('up', 'down', 'take', 'record', 'relaunch'):
            raise Fail('usage', '--step %s would change the session the take is recording: bring the app to its start first, then take' % words[0],
                       next='frostline take OUT --step \'tap-label "General"\'')
        steps.append(words)
    for flow in a.flow or []:
        steps.append(['flow', str(Path(flow).resolve())])
    return steps


def take_fit(a, n, frame_mb=None, native=None, *, native_rate=60):
    """Check the host time and disk budgets before starting a take."""
    import frostline_record as REC
    host = a.max_s * n
    if host > REC.MAX_SECONDS:
        fits = math.floor(REC.MAX_SECONDS / float(n) * 10) / 10
        raise Fail('usage', 'this take cannot fit: --max-s %g x time scale %d = %g host seconds, over the %d s a take may last on the host. '
                   'Fits: --max-s %g at this scale%s' % (a.max_s, n, host, REC.MAX_SECONDS, fits,
                                                       '; or a time scale of at most %d for %g s' % (max(1, int(REC.MAX_SECONDS // a.max_s)), a.max_s)
                                                       if n > max(1, int(REC.MAX_SECONDS // a.max_s)) else ''),
                   host_s=round(host, 1), host_cap_s=REC.MAX_SECONDS, fits_seconds=fits)
    if native:
        native_fit(a.max_s, '--max-s', a.max_mb, frame_mb, native, rate=native_rate)
    elif frame_mb:
        rate = min(60.0, float(a.fps)) if a.fps else 60.0
        need = a.max_s * rate * frame_mb
        if need > a.max_mb:
            fits_s = math.floor(a.max_mb / (rate * frame_mb) * 10) / 10
            raise Fail('usage', 'this take cannot fit --max-mb: --max-s %g x about %g %s a second x %.1f MB a frame = %d MB, over --max-mb %d. '
                       'Fits: --max-s %g, or --max-mb %d%s' % (
                           a.max_s, rate, 'frames', frame_mb, need, a.max_mb, fits_s, math.ceil(need),
                           ', or --fps 15 (%d MB)' % (a.max_s * 15 * frame_mb) if not a.fps else ''),
                       need_mb=math.ceil(need), max_mb=a.max_mb, fits_seconds=fits_s)
    return host


def _take_recorder_alive(out):
    """whether the take's background recorder process (DIR/recorder.pid) still runs; False when that is not known"""
    try:
        pid = int((Path(out) / 'recorder.pid').read_text())
        return Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0] not in ('Z', 'X')
    except (OSError, ValueError, IndexError):
        return False


def take_element_namer(nodes):
    """(x, y, w, h) in points -> the label of the smallest labelled on-screen element that holds that box's centre (the ui-tree names the change map's
    regions), else the one it overlaps most, or None"""
    cands = []
    for n in nodes or ():
        f, label = n.get('f'), n.get('label') or n.get('text')
        if label and n.get('vis', True) and isinstance(f, (list, tuple)) and len(f) == 4 and f[2] > 0 and f[3] > 0:
            cands.append((f[2] * f[3], label, f))

    def name(x, y, w, h):
        cx, cy = x + w / 2.0, y + h / 2.0
        for area, label, (fx, fy, fw, fh) in sorted(cands, key=lambda c: c[0]):   # the smallest labelled element that holds the region's centre
            if fx <= cx <= fx + fw and fy <= cy <= fy + fh:
                return label
        best, best_overlap = None, 0.0
        for area, label, (fx, fy, fw, fh) in cands:   # none holds it: the one it overlaps most
            ov = max(0.0, min(x + w, fx + fw) - max(x, fx)) * max(0.0, min(y + h, fy + fh) - max(y, fy))
            if ov > best_overlap:
                best, best_overlap = label, ov
        return best
    return name


def take_native_scale(a):
    """None = the presented frames (402x874 at 1x: cheap, the default); 2 = the middle option; 3 = the app's own scale (opt-in)"""
    if a.scale:
        return int(a.scale)
    return 3 if a.native else None


def cmd_take(a):
    import frostline_motion as MO
    import frostline_look as LK
    out = Path(a.out).resolve()
    cur = read_session() or {}
    if cur.get('state') != 'ready':
        raise Fail('no-session', 'take records a running device, and none is ready (%s): bring the app to the screen the take starts from first' %
                   (cur.get('state') or 'no session'), next='frostline up APP')
    n = session_time_scale(cur)
    steps = take_steps(a)
    native = take_native_scale(a)
    frame_mb, _ = record_frame_mb(cur, argparse.Namespace(native=bool(native), scale=str(native)), cur.get('frames'))
    native_rate = native_pacing_rate(cur)
    if a.max_s is None:
        limit, _ = native_seconds_fit(a.max_mb, frame_mb, rate=native_rate) if native else (30.0, 0)
        a.max_s = min(30.0, limit or 0.001)
    if not 0 < a.until_still <= 60000 or not 0 < a.max_s < math.inf or not 1 <= a.tiles <= 24:
        raise Fail('usage', '--until-still is 1..60000 ms, --max-s above 0, --tiles 1..24')
    try:
        checks = MO.parse_assertions(a.assertion)   # a check that cannot be read is refused before anything starts: it must not pass by default
    except MO.MotionError as e:
        raise Fail('usage', str(e), next='frostline take --help')
    take_fit(a, n, frame_mb, native, native_rate=native_rate)
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise Fail('usage', '%s is not empty: take writes a new directory' % out)
    except PermissionError:
        raise Fail('permission', 'cannot write into %s' % out, next='frostline take /tmp/take1 --step \'tap-label "General"\'')
    log, t0 = [], time.time()
    rec = out / 'take'
    rec_args = ['record', rec, '--seconds', a.max_s, '--background', '--min-frames', 1, '--max-mb', a.max_mb]
    if native:
        rec_args += ['--native', '--scale', native] + (['--quality', 'full'] if a.quality == 'full' else [])   # fast is the recorder's default (kits before it have no flag)
    if a.video:
        rec_args += ['--video']
    if a.fps:
        rec_args += ['--fps', a.fps]
    rc, r = _capture_child(rec_args, 90, log)
    if rc:   # the recorder's own refusal carries the arithmetic: pass it on, nothing was started
        raise Fail(r.get('error') or 'error', r.get('message') or 'record did not start (exit %d)' % rc, next=r.get('next'), take=str(rec))
    # From here a recorder (and maybe a motion capture) is running: every way out of this function stops them: a step that fails, a Ctrl-C, a SIGTERM
    # (an MCP client's timeout), an exception. A SIGKILL cannot be caught: the recorder ends at --max-s by itself, and a native one's switch is removed
    # by its watchdog.
    state = {'motion': False, 'recorder_stopped': False, 'motion_stopped': False}
    interrupted = None
    summ, rc_s, still, moves = {}, 1, None, None
    ran, failed = [], None

    def _terminate(signum, _frame):
        raise KeyboardInterrupt('signal %d' % signum)
    old_term = signal.signal(signal.SIGTERM, _terminate)
    try:
        if a.motion:
            rc, r = _capture_child(['motion', 'start'], 60, log)
            state['motion'] = rc == 0
        for words in steps:
            t1 = time.time()
            shown = ['type', '<text>'] if words[:1] == ['type'] else words   # typed text (a password) is never copied into the result or a log line
            rc, r = _capture_child(words, 120 + 30 * n, log, shown=shown)
            ran.append({'cmd': ' '.join(shown), 'ok': rc == 0, 'wall_s': round(time.time() - t1, 1)})
            if rc:
                failed = {'step': ran[-1]['cmd'], 'error': r.get('error') or 'error', 'message': r.get('message') or 'exit %d' % rc}
                break
        if not failed:
            left = max(1.0, a.max_s - (time.time() - t0) / float(n))
            rc, r = _capture_child(['wait-stable', a.until_still, '--timeout', round(left, 1), '--or-after', round(left, 1)], 60 + left * n, log)
            still = bool(r.get('still', rc == 0)) if rc == 0 else False
            if still and a.tail > 0:
                time.sleep(a.tail / 1000.0 * n)   # the recorder keeps going a moment: a change after "still" is a late shift
    except KeyboardInterrupt as e:
        interrupted = str(e) or 'interrupted'
    finally:
        try:
            rc_s, summ = _capture_child(['record', '--stop', rec], 300 + 20 * n, log)
            state['recorder_stopped'] = rc_s == 0
            if rc_s and _take_recorder_alive(rec):   # the stop failed and the recorder is still going: one more try, never a silent leak
                rc_s, summ = _capture_child(['record', '--stop', rec], 120, log)
                state['recorder_stopped'] = rc_s == 0 or not _take_recorder_alive(rec)
        finally:
            try:
                if state['motion']:
                    rc_m, _ = _capture_child(['motion', 'stop', out / 'motion'], 120, log)
                    state['motion_stopped'] = rc_m == 0
            finally:
                signal.signal(signal.SIGTERM, old_term)
    if interrupted:
        failed = {'step': ran[-1]['cmd'] if ran else '(before the first step)', 'error': 'cancelled', 'message': 'the take was interrupted (%s)' % interrupted}
    if state['motion']:
        moves = []
        try:
            mo_all = MO.Motion(out / 'motion')
        except (MO.MotionError, OSError):
            mo_all = None
        jumps = []
        for element in a.motion:
            if mo_all is not None:
                try:
                    for t_j, d_j in MO.position_jumps(mo_all, MO.resolve(mo_all, element)):
                        jumps.append('position jump of %.0f pt at %.0f ms (%s: a snap or a missed frame, not an animation)' % (d_j, t_j, element))
                except (MO.MotionError, KeyError, ValueError):
                    pass
            rc_a, ra = _capture_child(['motion', 'analyze', out / 'motion', '--element', element], 120, log)
            if rc_a:
                moves.append({'element': element, 'error': ra.get('error') or 'analyze failed', 'message': ra.get('message')})
                continue
            moves.append({'element': element, 'moves': [   # the numbers, not the fit's whole record
                {'channel': m.get('channel'), 'from': m.get('from'), 'to': m.get('to'), 'curve': m.get('curve'),
                 'duration_ms': None if m.get('duration_s') is None else round(m['duration_s'] * 1000.0), 'overshoot_pct': m.get('overshoot_pct'),
                 'settle_ms': None if m.get('settle_s') is None else round(m['settle_s'] * 1000.0)} for m in (ra.get('moves') or [])][:8]})
    try:
        frames_doc = json.loads((rec / 'frames.json').read_text())
        rows = frames_doc.get('frames', []) if isinstance(frames_doc, dict) else frames_doc
    except (OSError, ValueError):
        rows = []
    an = MO.take_analysis(rows, a.until_still)
    take_ms = float(summ.get('seconds') or 0) * 1000.0
    flags = []
    if still is False and not failed:
        flags.append('never still: the screen was still changing after --max-s %g app s (--until-still %d ms)' % (a.max_s, a.until_still))
    late = [sg for sg in an['changes'] if take_ms and still and sg['end_ms'] > take_ms - a.tail - 100]
    if late and a.tail > 0 and an['change_source'] == 'pixels':   # a native take counts every present as a change: an app that keeps presenting (a cursor) would always "shift late"
        flags.append('late change: the screen moved again at %.0f ms, after it had been still for %d ms (a late layout shift)' % (late[-1]['end_ms'], a.until_still))
    for t in an['flicker_ms']:
        flags.append('flicker at %.0f ms (two buffers alternating: A B A)' % t)
    if an['gaps']:   # one line, not one per frame: how many, how long, where it started
        gl = an['gaps']
        flags.append('%d gaps of %.0f-%.0f ms between presents during motion (first at %.0f ms; a 60 Hz present is 17 ms)' % (
            len(gl), min(g['gap_ms'] for g in gl), max(g['gap_ms'] for g in gl), gl[0]['t_ms']))
    if summ.get('ended_by') == 'seconds' and not failed:
        flags.append('the take ended at --max-s %g app s (ended_by: seconds), not because the screen was still: more may have happened after it' % a.max_s)
    if (summ.get('missed') or 0) > 0:
        flags.append('%d presented frames were not recorded (the recorder could not keep up)' % summ['missed'])
    strip = None
    cmap = None
    blank = []
    if len(rows) > 1 and (rec / 'frames').is_dir():
        tiles = MO.take_tiles(an, a.tiles, first_ms=float(rows[0].get('t_ms') or 0.0))
        try:
            sr = MO.strip(rec, out / 'strip.png', times=tiles, cols=min(len(tiles), 6))
            sw, sh, _px = MO.png_read(out / 'strip.png')
            strip = {'path': str(out / 'strip.png'), 'tiles_ms': tiles, 'width': sw, 'height': sh, 'tile': sr.get('tile'),
                     'image_tokens_estimate': int(sw * sh / TAKE_PIXEL_TOKENS)}
        except MO.MotionError as e:
            strip = {'error': str(e)}
        for t in tiles:
            j = max((k for k, r in enumerate(rows) if float(r.get('t_ms') or 0) <= t), default=0)
            try:
                w, h, px = MO.png_read(rec / 'frames' / ('%06d.png' % rows[j]['i']))
                pct, _colour = LK.blank_pct(px, w, h)
                if pct is not None and pct >= 99.9:
                    blank.append(round(t, 1))
            except (OSError, ValueError, KeyError, MO.MotionError):
                pass
    if getattr(a, 'map', False) and len(rows) > 1 and (rec / 'frames').is_dir():
        try:
            names = None
            try:
                cur2 = read_session() or {}
                names = take_element_namer(get_tree(cur2, False).get('nodes', [])) if cur2.get('state') == 'ready' else None
            except Exception:   # noqa: BLE001 - the device may be gone: the regions are then unnamed
                names = None
            cm = MO.change_map(rec, rows, out / 'change-map.png', cell_px=8 * (int(native) if native else 1), names=names, scale_w=screen_size(cur)[0])
            if cm:
                cm['image_tokens_estimate'] = int(cm['width'] * cm['height'] / TAKE_PIXEL_TOKENS)
                cmap = cm
        except (MO.MotionError, OSError, ValueError) as e:
            cmap = {'error': 'the change map could not be made: %s' % e}
    if blank:
        flags.append('blank screen in the tile(s) at %s ms (one colour: it may be what the app shows)' % ', '.join('%.0f' % t for t in blank[:4]))
    result = {'ok': not failed and rc_s == 0, 'out': str(out), 'seconds_app': summ.get('seconds'), 'seconds_host': round(time.time() - t0, 1),
              'time_scale': n, 'time_scale_note': "the session's time scale (%d) applies throughout: a take of A app seconds costs A x %d host seconds" % (n, n),
              'frames': {'kept': summ.get('frames'), 'presented': summ.get('presented'), 'missed': summ.get('missed'),
                         'dropped_by_fps': (summ.get('fps_cap') or {}).get('dropped')},
              'still_at_ms': an['still_at_ms'], 'ended_still': still, 'changes': an['changes'][:12], 'late_frames': an['late'],
              'change_source': an['change_source'], 'flags': flags, 'blank_frames': blank, 'steps': ran, 'strip': strip,
              'frame_size': {'scale': native or 1, 'quality': a.quality if native else None},
              'paths': {'frames': str(rec / 'frames'), 'summary': str(rec / 'summary.json'),
                        **({'video': str(rec / 'video.mkv')} if a.video and (rec / 'video.mkv').exists() else {})}}
    if summ.get('frame_gap'):
        result['frame_gap'] = summ['frame_gap']
        flags.append('no new frame for %.1f app s while the tree changed' % summ['frame_gap']['app_s'])
    if cmap is not None:
        result['change_map'] = cmap
    if moves is not None:
        result['motion'] = moves
    if state['motion'] and jumps:
        flags.extend(jumps[:6])
    if summ.get('ended_by') in ('max_mb', 'session-ended'):
        result['stopped_by'] = summ['ended_by']
        flags.append('the take ended early (%s) with the frames it had' % summ['ended_by'])
    if checks:   # pass or fail per line: a check needs no picture to be read
        result['assertions'] = MO.check_assertions(checks, result)
        result['assertions_ok'] = all(r['ok'] for r in result['assertions'])
    if failed:
        if failed['error'] == 'cancelled':
            result.update(error='cancelled', message='%s (at step "%s"): the recorder and the motion capture were stopped, and the take kept what it recorded' % (
                failed['message'], failed['step']), failed_step=failed['step'])
        else:
            result.update(error='step-failed', message='step "%s" failed (%s): %s. The take kept what it recorded.' % (
                failed['step'], failed['error'], failed['message']), failed_step=failed['step'])
    elif rc_s:
        result.update(error=summ.get('error') or 'device-failed', message='the take could not be stopped cleanly: %s' % (summ.get('message') or 'exit %d' % rc_s))
    if checks and not result['assertions_ok'] and not result.get('error'):
        bad = [r for r in result['assertions'] if not r['ok']]
        result.update(ok=False, error='expectation', message='%d of %d assertions failed: %s' % (
            len(bad), len(result['assertions']), '; '.join('%s (%s)' % (r['assert'], r.get('why') or 'failed') for r in bad[:4])))
    (out / 'take.json').write_text(json.dumps(result, indent=1))
    return result


# ------------------------------------------------------------------------------------------- motion (lab 4 L4-0196, L4-0197)
MOTION_LAST = 'motion-last.json'


def _motion_state(s):
    return STATE / ('motion-live-%s.json' % s['id'])


def motion_start(s, layers=2000, frames_cap=36000, mb=64):
    """switch the app's per-frame layer export on (text_input.m verb motion) and keep a ui-tree for labels"""
    r = text_cmd(s, 'motion', 'start layers=%d frames=%d bytes=%d' % (layers, frames_cap, int(mb) << 20), timeout=15)
    if r.get('status') != 'ok':
        if 'unknown' in str(r.get('status')) or r.get('status') is None or r.get('verb') != 'motion' or 'on' not in r:
            raise Fail('unsupported', "this kit's observer has no motion export (status %r)" % r.get('status'),
                       next='frostline update   (motion needs canon 4.36 or later)')
        raise Fail('device-failed', 'motion start: the observer answered %s' % r.get('status'), next='frostline motion status')
    tree = None
    try:
        tree = get_tree(s)
    except Fail:
        pass
    _motion_state(s).write_text(json.dumps({'started': time.time(), 't_start': r.get('t_start'), 'tree': tree}))
    return r


def motion_stop(s, out, max_mb=512, *, transient=False):
    import frostline_motion as M
    r = text_cmd(s, 'motion', 'stop', timeout=15)
    out = Path(out).resolve()
    _stage_umask(out)
    try:
        path, size = M.collect(frames(s), out, max_mb)
    except PermissionError:
        raise Fail('permission', 'cannot write the motion export into %s (permission denied)' % out, path=str(out),
                   next='frostline motion stop /tmp/motion')
    except M.MotionError as e:
        raise Fail('usage', str(e), next='frostline motion start, then the interaction, then frostline motion stop DIR')
    live = {}
    try:
        live = json.loads(_motion_state(s).read_text())
        _motion_state(s).unlink()
    except (OSError, ValueError):
        pass
    if live.get('tree'):
        (out / 'tree-start.json').write_text(json.dumps(live['tree']))
    try:
        (out / 'tree-stop.json').write_text(json.dumps(get_tree(s)))
    except Fail:
        pass
    for p in M.segment_files(frames(s)):   # the export lives on the prefix's tmpfs: do not leave megabytes behind
        try:
            p.unlink()
        except OSError:
            pass
    if transient:
        return None
    mo = M.Motion(out)
    # L4-0231: a still screen exports one frame (span 0); the span is the capture window (app seconds)
    window_s = None
    if live.get('started'):
        window_s = round((time.time() - float(live['started'])) / max(1, session_time_scale(s)), 4)
        try:
            (out / 'motion-window.json').write_text(json.dumps({'window_s': window_s, 'basis': 'motion start to stop, app seconds'}))
        except OSError:
            pass
    stats = {k: r.get(k) for k in ('frames', 'bytes', 'segments', 'layers', 'walked_per_frame', 'changes', 'walk_us_mean',
                                   'walk_us_max', 'truncated_layers', 'stop_reason')}
    summ = dict(stats, ok=True, out=str(out), frames_kept=len(mo.frames), span_s=M.span_s(mo, window_s), window_s=window_s,
                time_base='app' if session_time_scale(s) > 1 else 'device', time_scale=session_time_scale(s),
                moved=M.moved(mo, 12))
    if summ['moved']:
        top = summ['moved'][0]
        summ['next'] = 'frostline motion analyze %s --element %s' % (out, json.dumps(top['label']) if top.get('label') else top['id'])
    (out / 'summary.json').write_text(json.dumps(summ, indent=1))
    try:
        (STATE / MOTION_LAST).write_text(json.dumps({'dir': str(out)}))
    except OSError:
        pass
    return summ


READ_COPY_CAP_ENTRIES = 50000
READ_COPY_PIN_BYTES = 256 << 20   # a file this large (frames.raw) is not copied: its verified descriptor is pinned and read through /proc/<pid>/fd
READ_COPY_MAX_BYTES = 2 << 30     # the most one private copy may hold: a member's 40 GB folder must not push a shared box under its disk floor


@contextlib.contextmanager
def _read_copy(path, cap=READ_COPY_CAP_ENTRIES):
    """A recording or motion folder a caller names is read by this process, which holds the service account's permissions, and what is
    inside it may be a link to another member's frames, or become one the moment after it was checked (the folder is the caller's: they can
    swap a file between a check and the read). For a caller that is not the service account (admins too) the folder is therefore COPIED
    into a private folder of the service account, and the verb reads only the copy: every entry is opened without following links, relative
    to the descriptor of the folder above it, and checked on the open descriptor (a plain file or folder owned by the caller) before one byte
    is taken. A file over READ_COPY_PIN_BYTES is not copied: the verified descriptor stays open and the copy holds a link to /proc/<pid>/fd/N,
    the same open file whatever the caller does to the name. Yields the copy's path (the original path when the caller is the service
    account or the box has one user); the copy is removed on exit."""
    if not USERS.multi_user():
        yield str(path)
        return
    actor, service = USERS.read_actor()
    if service:
        yield str(path)
        return
    uid = USERS.user_uid(actor) if actor else None
    refuse = Fail('permission', 'That folder holds something that is not yours to read: every file in a recording you name must be a '
                  'plain file or folder owned by your account (no links).', next='copy the take into your own folder, then run it again')
    if uid is None:
        raise refuse
    (R / 'tmp').mkdir(parents=True, exist_ok=True)
    import frostline_gc as _GC
    _GC.read_copies(R / 'tmp', older_than_s=3600, remove=True)   # a copy an earlier call left behind (killed by SIGTERM or SIGKILL) goes first
    floor = (FC.min_free_gb(CFG) if INSTALLED else 2.0) * 1e9   # the installed box's own disk floor; a checkout keeps 2 GB
    try:
        vfs = os.statvfs(str(R / 'tmp'))
        room = vfs.f_bavail * vfs.f_frsize - floor   # what may still be written before the box is under its disk floor
    except OSError:
        room = READ_COPY_MAX_BYTES
    limit = int(min(READ_COPY_MAX_BYTES, max(0, room)))
    work = Path(tempfile.mkdtemp(prefix='fl-read-', dir=str(R / 'tmp')))   # mode 0700, the service account's
    held, seen, copied = [], [0], [0]
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK

    def take(dirfd, name, dest, want_dir):
        seen[0] += 1
        if seen[0] > cap:
            raise Fail('usage', 'that folder holds more than %d entries' % cap)
        fd = os.open(name, flags | (os.O_DIRECTORY if want_dir else 0), dir_fd=dirfd)   # a link, a swap to a link: ELOOP
        try:
            info = os.fstat(fd)
            if info.st_uid != uid or stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode) != want_dir or \
                    not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise refuse
            if want_dir:
                dest.mkdir(mode=0o700)
                with os.scandir(fd) as it:
                    entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
                for entry, is_dir in entries:
                    take(fd, entry, dest / entry, is_dir)
            elif info.st_size > READ_COPY_PIN_BYTES:
                held.append(fd)
                os.symlink('/proc/%d/fd/%d' % (os.getpid(), fd), dest)
                fd = None
            else:
                copied[0] += info.st_size
                if copied[0] > limit:   # refuse with the numbers: the cap, or the disk floor, whichever is lower
                    why = ('over the %d MB one private copy may hold' % (READ_COPY_MAX_BYTES >> 20) if limit == READ_COPY_MAX_BYTES else
                           'which would leave %.1f GB free, under the %.0f GB floor (%.1f GB room)' % (
                               (room + floor - copied[0]) / 1e9, floor / 1e9, max(0, room) / 1e9))
                    raise Fail('disk' if limit != READ_COPY_MAX_BYTES else 'usage',
                               'that folder holds more than %d MB of files to read (%d MB so far at %s), %s' % (limit >> 20, copied[0] >> 20, name, why),
                               next='name a smaller folder: copy the take you need (frames.json and the frames) into your own folder, or strip it in parts with --from/--to')
                with open(dest, 'wb') as out:
                    while True:
                        block = os.read(fd, 1 << 20)
                        if not block:
                            break
                        out.write(block)
        finally:
            if fd is not None:
                os.close(fd)

    try:
        try:
            rootfd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise refuse from None
        try:
            info = os.fstat(rootfd)
            if info.st_uid != uid:
                raise refuse
            with os.scandir(rootfd) as it:
                entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
            for entry, is_dir in entries:
                take(rootfd, entry, work / entry, is_dir)
        except OSError:
            raise refuse from None
        finally:
            os.close(rootfd)
        yield str(work)
    finally:
        for fd in held:
            with contextlib.suppress(OSError):
                os.close(fd)
        shutil.rmtree(work, ignore_errors=True)


def _unmask(value, copy, original):
    """a result that names the private copy names the folder the caller gave instead"""
    if isinstance(value, str):
        return value.replace(copy, str(original))
    if isinstance(value, list):
        return [_unmask(v, copy, original) for v in value]
    if isinstance(value, dict):
        return {k: _unmask(v, copy, original) for k, v in value.items()}
    return value


def _motion_dir(a):
    if getattr(a, 'dir', None):
        # lab 5 r6 (dogfood 1 item 14): a recording directory (record --motion / --slowmo) keeps its export in DIR/motion;
        # `motion list TAKE` now reads it instead of "no motion export in TAKE"
        d = Path(a.dir)
        if not (d / 'motion.jsonl').exists() and (d / 'motion' / 'motion.jsonl').exists():
            return str(d / 'motion')
        return a.dir
    try:
        d = json.loads((STATE / MOTION_LAST).read_text())['dir']
        if Path(d).is_dir():
            return d
    except (OSError, ValueError, KeyError):
        pass
    s = read_session()
    if s and s.get('frames') and (Path(s['frames']) / 'frostline-motion.jsonl').exists():
        return s['frames']   # a live export, read in place
    raise Fail('usage', 'no motion export: name its directory', next='frostline motion start ... frostline motion stop /tmp/motion')


def cmd_motion(a):
    """lab 4 L4-0197: per-element motion from the app's per-frame layer export (frostline_motion.py). The readers read a private, checked copy of
    the folder the caller names (_read_copy)"""
    if a.action in ('start', 'stop', 'status') or not getattr(a, 'dir', None):
        return _cmd_motion(a)
    with _read_copy(a.dir) as copy:
        original = a.dir
        a.dir = copy
        try:
            return _unmask(_cmd_motion(a), copy, original)
        except Fail as f:
            raise Fail(f.kind, f.message.replace(copy, str(original)), **{k: _unmask(v, copy, original) for k, v in f.extra.items()})
        finally:
            a.dir = original


def _cmd_motion(a):
    import frostline_motion as M
    act = a.action
    if act == 'start':
        s = live_session()
        r = motion_start(s, a.layers, a.frames, a.mb)
        return {'ok': True, 'on': True, 't_start': r.get('t_start'), 'time_scale': session_time_scale(s),
                'next': 'do the interaction, then: frostline motion stop /tmp/motion'}
    if act == 'stop':
        s = live_session()
        if not a.dir:
            raise Fail('usage', 'motion stop DIR: where to write the export', next='frostline motion stop /tmp/motion')
        return motion_stop(s, a.dir, a.max_mb)
    if act == 'status':
        s = live_session()
        r = text_cmd(s, 'motion', 'status')
        return dict({k: v for k, v in r.items() if k not in ('n', 'verb', 'queued_ms', 'run_ms')}, ok=r.get('status') == 'ok')
    d = _motion_dir(a)
    try:
        mo = M.Motion(d)
        if act == 'list':
            return {'ok': True, 'dir': str(d), 'frames': len(mo.frames), 'span_s': M.span_s(mo),
                    'moved': M.moved(mo, a.top), 'layers': len(mo.layers)}
        if act == 'stutter':
            lid = M.resolve(mo, a.element) if a.element else None
            r = M.stutter(mo, lid, period_s=(1.0 / a.target_fps) if a.target_fps else None)
            return dict(r, ok=True, dir=str(d), hitch_count=len(r['hitches']))
        lid = M.resolve(mo, a.element)
        if act == 'timeline':
            rows = M.timeline(mo, lid, max(1, a.every))
            keep = a.fields.split(',') if a.fields else None
            if keep:
                rows = [{k: v for k, v in r.items() if k in keep or k == 't'} for r in rows]
            return {'ok': True, 'dir': str(d), 'element': mo.describe(lid), 'time_base': 's from motion start (app clock)',
                    'samples': len(rows), 'timeline': rows}
        if act == 'analyze':
            chans = a.channel.split(',') if a.channel else None
            moves = M.analyze(mo, lid, chans)
            out = {'ok': True, 'dir': str(d), 'element': mo.describe(lid), 'moves': moves}
            if not moves:
                out['note'] = 'this element did not move in the export'
                out['next'] = 'frostline motion list %s' % d
            if a.plot and moves:
                pick = max(moves, key=lambda m: abs(m['to'] - m['from']) * (1 if m['channel'] in ('cx', 'cy', 'w', 'h') else 300))
                try:
                    out['plot'] = M.plot(mo, lid, pick, a.plot)
                except PermissionError:
                    raise Fail('permission', 'cannot write %s' % a.plot, next='--plot /tmp/curve.png')
            return out
    except M.MotionError as e:
        raise Fail('not-found' if 'no element' in str(e) or 'no layer' in str(e) else 'usage', str(e),
                   next='frostline motion list %s   (what moved, with labels and ids)' % d)
    raise Fail('usage', 'motion start|stop DIR|status|list|timeline|analyze|stutter')


def _read_crawl(path):
    """A saved crawl is read only when the caller owns it. On a shared box this process holds the service account's
    permissions, so a member naming another member's (or the service's) explore.json would otherwise read it."""
    f = Path(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        if f.is_dir() and not f.is_symlink():
            dfd = os.open(f, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open('explore.json', flags, dir_fd=dfd)
            finally:
                os.close(dfd)
        else:
            fd = os.open(f, flags)
    except OSError as e:
        raise OSError(2, 'no crawl at that path') from None   # one answer for a missing and an unreadable path: not a way to ask whether it exists
    with os.fdopen(fd, 'rb') as handle:
        if USERS.multi_user() and not USERS.read_actor()[1]:
            actor = USERS.read_actor()[0]
            if actor is None or USERS.user_uid(actor) != os.fstat(handle.fileno()).st_uid:
                raise OSError(2, 'no crawl at that path') from None   # the same answer as a missing one
        return json.loads(handle.read(64 * 1024 * 1024))


def cmd_explore(a):
    """lab 5 r14: the hand walk as a tool (frostline_explore.py): crawl an app within a budget, record every screen, run the
    detectors, write explore.json + sheet.md + sheet.html; `explore diff A B` compares two crawls"""
    import frostline_explore as X
    if a.app == 'diff':
        if len(a.more) != 2:
            raise Fail('usage', 'frostline explore diff A B: two explore output directories (or their explore.json)',
                       next='frostline explore diff /tmp/x3 /tmp/x1')
        docs = []
        for d in a.more:
            try:
                docs.append(_read_crawl(d))
            except (OSError, ValueError) as e:
                raise Fail('not-found', 'no crawl at %s' % d, next='frostline explore APP --out %s' % d)
        names = [x.strip() for x in (a.names or 'A,B').split(',')][:2]
        r = X.diff(docs[0], docs[1], *names)
        r['markdown'] = X.diff_md(r)
        if a.out:
            _stage_umask(Path(a.out).resolve())
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / 'diff.json').write_text(json.dumps(r, indent=1))
            (Path(a.out) / 'diff.md').write_text(r['markdown'])
        return r
    if a.app == 'board':   # lab 5 r15: many crawls, one ranking across apps and the findings clustered by kind
        named = []
        for d in a.more:
            f = Path(d)
            f = f / 'explore.json' if f.is_dir() else f
            try:
                named.append((f.parent.name, _read_crawl(d)))
            except (OSError, ValueError):
                continue   # a crawl that left no explore.json (stopped from outside) is not in the board
        if not named:
            raise Fail('usage', 'frostline explore board DIR [DIR ...]: explore output directories', next='frostline explore board /tmp/x/*')
        r = X.board(named)
        r['markdown'] = X.board_md(r)
        if a.out:
            _stage_umask(Path(a.out).resolve())
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / 'board.json').write_text(json.dumps(r, indent=1))
            (Path(a.out) / 'board.md').write_text(r['markdown'])
            return {'ok': True, 'out': a.out, 'apps': len(r['apps']), 'findings': len(r['findings']), 'clusters': r['clusters'][:8]}
        return r
    if a.more:
        raise Fail('usage', 'frostline explore APP --out DIR (one app)')
    if not a.out:
        raise Fail('usage', 'frostline explore APP --out DIR: where the sheet, the pictures and explore.json go',
                   next='frostline explore %s --out /tmp/explore-%s' % (a.app, re.sub(r'[^0-9A-Za-z.-]', '-', a.app)))
    if bool(a.sign_in_flow) != bool(a.signed_in) or (a.sign_in_env and not a.sign_in_flow):
        raise Fail('usage', 'Use --sign-in-flow LOGIN.yaml with --signed-in LABEL and optional --sign-in-env FILE.',
                   next='frostline help explore')
    sign_in = []
    sign_in_input = None
    if a.sign_in_flow:
        if Path(a.sign_in_flow).suffix.lower() not in ('.yaml', '.yml'):
            raise Fail('usage', '--sign-in-flow takes a Maestro YAML flow.', next='frostline help flow')
        sign_in = ['flow', '--', a.sign_in_flow]
        if a.sign_in_env:
            # Use the flow command's private-file rules and pass raw credentials through stdin.
            if a.sign_in_env == '-':
                sign_in_input = sys.stdin.read()
                sign_in = ['flow', '--env-file', '-', '--', a.sign_in_flow]
            else:
                sign_in = ['flow', '--env-file', a.sign_in_env, '--', a.sign_in_flow]
    out = Path(a.out).resolve()
    _stage_umask(out)
    for rx, what in ((a.skip, '--skip'), (a.only, '--only')):
        if rx:
            try:
                re.compile(rx)
            except re.error as e:
                raise Fail('usage', '%s %r is not a regular expression: %s' % (what, rx, e))
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise Fail('permission', 'cannot write into %s (%s)' % (out, e.strerror or e), next='frostline explore %s --out /tmp/explore' % a.app)
    me = [sys.executable, '-B', str(Path(__file__).resolve())] + (['--device', _DEV_ARG] if _DEV_ARG and _DEV_ARG != 'auto' else [])

    def call(argv, timeout=120):
        if argv[:2] == ['screenshot', '--native']:
            # Analyze the very frame we save. Keep compositor alpha in memory for the holes detector.
            frame = []
            try:
                result = cmd_screenshot(argparse.Namespace(path=argv[2], native=True),
                                        on_frame=lambda raw, w, h: frame.append((w, h, raw)))
            except Fail as e:
                return {'ok': False, 'error': e.kind, 'message': e.message}
            except OSError as e:
                return {'ok': False, 'error': 'stage', 'message': str(e), 'next': 'frostline explore --help'}
            return dict(result, _frame=frame[0])
        try:
            input_args = {'stdin': subprocess.DEVNULL}
            env = None
            if argv == sign_in:
                # The flow and env-file names were supplied by the caller, so the child must check them itself.
                env = os.environ.copy()
                env.pop(USERS.GATE_ENV, None)
                if sign_in_input is not None:
                    input_args = {'input': sign_in_input}
            p = subprocess.run(me + argv, capture_output=True, text=True, timeout=timeout + 60, env=env, **input_args)
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': 'timeout', 'message': 'frostline %s did not answer in %d s' % (argv[0], timeout + 60)}
        for line in reversed(p.stdout.splitlines()):
            if line.startswith('{'):
                try:
                    return json.loads(line)
                except ValueError:
                    break
        return {'ok': False, 'error': 'invalid-result', 'message': (p.stderr or p.stdout)[-300:], 'next': 'frostline doctor --last'}
    note = (lambda m: (sys.stderr.write('explore: %s\n' % m), sys.stderr.flush())) if not a.quiet_progress else None
    ex = X.Explorer(call, out, a.app, screens=a.screens, minutes=a.minutes, per_screen=a.per_screen, scale=a.scale, skip=a.skip,
                    only=a.only, alerts=a.alerts, clear_state=a.clear_state, note=note, depth=a.depth,
                    sign_in=sign_in, signed_in=a.signed_in, device_type=getattr(a, 'device_type', None))
    r = ex.run()
    if r['run']['stop'] == 'sign-in failed':
        raise Fail('flow-failed', 'The crawl stopped because the sign-in flow did not reach the signed-in screen.',
                   next='Check the sign-in flow and its signed-in label.', out=str(out))
    top = [{k: f.get(k) for k in ('rank', 'detector', 'confidence', 'screens', 'what')} for f in r['findings'][:10]]
    return {'ok': True, 'out': str(out), 'json': str(out / 'explore.json'), 'sheet': str(out / 'sheet.md'), 'html': str(out / 'sheet.html'),
            'run': r['run'], 'counts': r['counts'], 'top_findings': top,
            'next': 'read %s/sheet.md; compare two crawls with: frostline explore diff DIR_A DIR_B' % out}


def cmd_strip(a):
    """lab 4 L4-0197: a contact sheet of a recording at fixed app-time steps, written with the kit's own PNG code. The recording and the
    motion export are read from private, checked copies (_read_copy); the strip is written where the caller said (or into the recording)"""
    with contextlib.ExitStack() as stack:
        mapping = {}   # copy -> the folder the caller named
        original = (a.recording, a.motion)
        a.recording = stack.enter_context(_read_copy(original[0]))
        mapping[a.recording] = original[0]
        if original[1]:
            a.motion = stack.enter_context(_read_copy(original[1]))
            mapping[a.motion] = original[1]
        try:
            return _unmask_all(_cmd_strip(a, original[0]), mapping)
        except Fail as f:
            raise Fail(f.kind, _unmask_all(f.message, mapping), **{k: _unmask_all(v, mapping) for k, v in f.extra.items()})
        finally:
            a.recording, a.motion = original


def _unmask_all(value, mapping):
    for copy, original in mapping.items():
        value = _unmask(value, copy, original)
    return value


def _cmd_strip(a, shown):
    import frostline_motion as M
    rec = Path(a.recording).resolve()
    out = Path(a.out).resolve() if a.out else Path(shown).resolve()   # no --out: next to the recording the caller named, not in the copy
    _stage_umask(out)
    crop = None
    if a.crop:
        try:
            crop = [float(v) for v in a.crop.split(',')]
            assert len(crop) == 4
        except (ValueError, AssertionError):
            raise Fail('usage', '--crop x,y,w,h (points)')
    mdir = a.motion or ((rec / 'motion') if (rec / 'motion' / 'motion.jsonl').is_file() else None)
    if a.element and not mdir:
        raise Fail('usage', '--element needs a motion export (--motion DIR, or record --strip, which keeps one in DIR/motion)')
    try:
        out.mkdir(parents=True, exist_ok=True)
        r = M.strip(rec, out / (a.name or 'strip.png'), every_ms=a.every, count=a.count, start_ms=getattr(a, 'from'), end_ms=a.to,
                    cols=a.cols, crop=crop, motion=mdir if a.element else None, element=a.element)
    except PermissionError:
        raise Fail('permission', 'cannot write the strip into %s' % out, next='frostline strip %s --out /tmp' % rec)
    except M.MotionError as e:
        raise Fail('usage', str(e), next='frostline record /tmp/take --seconds 2, then frostline strip /tmp/take')
    return dict(r, ok=True)


def record_extras(a, s, out, summ, motion_on):
    """record --strip / --slowmo / --motion (lab 4 L4-0197): the motion export and the strip next to the frames"""
    import frostline_motion as M
    if motion_on:
        try:
            m = motion_stop(s, out / 'motion')
            summ['motion'] = {'dir': str(out / 'motion'), 'frames': m.get('frames_kept'), 'moved': m.get('moved', [])[:6],
                              'walk_us_mean': m.get('walk_us_mean')}
        except Fail as f:
            summ['motion'] = {'error': f.message}
    if a.strip and summ.get('kept'):
        try:
            r = M.strip(out, out / 'strip.png', every_ms=a.strip_every, count=a.strip_count)
            summ['strip'] = r['out']
            summ['strip_times_ms'] = r['times_ms']
        except M.MotionError as e:
            summ['strip_error'] = str(e)
    if a.slowmo or a.strip:
        app_fps = summ.get('capture_fps')
        comp = (summ.get('composed') or {}).get('fps')
        summ['summary_line'] = slowmo_summary(session_time_scale(s), summ.get('kept'), comp, app_fps, summ.get('missed'), summ.get('strip'))
    if summ.get('pace_line') and summ.get('summary_line'):   # lab 5 r9 (DOGFOOD-2 N5): presented against expected, what to try
        summ['summary_line'] += '. ' + summ['pace_line']


def slowmo_check(a, s):
    if not a.slowmo:
        return
    n = session_time_scale(s)
    if n != a.slowmo:
        raise Fail('usage', 'the session runs at time scale %d; --slowmo %d needs the device clocks at 1/%d, set at launch' % (n, a.slowmo, a.slowmo),
                   time_scale=n, next='frostline down; frostline up %s --time-scale %d   (then trigger the animation and record again)' % (
                       s.get('session') or 'NAME', a.slowmo))


# ------------------------------------------------------------------------------------ wait-for, ui-tree --diff (L4-0197)
ALERT_CLS = re.compile(r'AlertController|FrostlineSystemAlert|RCTRedBox|RedBox|LogBoxView')
ALERT_WORDS = re.compile(r"\b(error|errors|failed|failure|fatal|unable to|could ?n[o']t|couldn’t|can ?not|can['’]t|not found|"
                         r"timed out|went wrong|try again|denied|invalid|no (?:internet|connection|network)|offline|crashed)\b", re.I)
WAIT_FAILURE_PREFIXES = re.compile(r"^(?:error loading app\b|failed to connect\b|couldn['’]t load your feed\b)", re.I)


def node_name(n):
    return n.get('label') or n.get('text') or n.get('id')


def screen_alerts(nodes):
    """the alerts in a tree (best with every view: get_tree(s, True)): [{title, text: [...], buttons: [...]}], topmost last.
    An alert is a visible view whose class is an alert container (UIAlertController's views, the system alert DisplayHost
    draws, React Native's red box) with the labelled views under it."""
    by_i = {n.get('i'): n for n in nodes}
    groups, order = {}, []
    for n in nodes:
        if not n.get('vis') or not node_name(n):
            continue
        root, cur, hops = None, n, 0
        while cur is not None and hops < 200:
            if ALERT_CLS.search(str(cur.get('cls') or '')):
                root = cur
            par = cur.get('p', -1)
            cur, hops = (by_i.get(par) if isinstance(par, int) and par >= 0 else None), hops + 1
        if root is None:
            continue
        key = 'system' if n.get('synthetic') == 'system-alert' else root.get('i')
        if key not in groups:
            groups[key] = {'title': None, 'text': [], 'buttons': []}
            order.append(key)
        g, name = groups[key], str(node_name(n))[:200]
        if n.get('button') or 'ActionView' in str(n.get('cls') or ''):
            if name not in g['buttons']:
                g['buttons'].append(name)
        elif name not in g['text']:
            g['text'].append(name)
    out = []
    for key in order:
        g = groups[key]
        g['text'] = [t for t in g['text'] if t not in g['buttons']][:6]
        g['title'] = g['text'][0] if g['text'] else None
        g['error'] = bool(ALERT_WORDS.search(' '.join(g['text'])))
        out.append(g)
    return out


def alert_line(alerts):
    al = alerts[-1]
    return '%s%s' % (' / '.join(json.dumps(t) for t in al['text'][:3]) or 'no text',
                     (' [%s]' % ', '.join(al['buttons'][:4])) if al['buttons'] else '')


class WaitWatch:
    """what else came on screen while a wait ran: labels that were not there at the first read, --fail-if matches, alerts"""

    def __init__(self, fail_if=(), clock=None):
        self.fail_if = [x for x in (fail_if or ()) if x]
        self._clock = clock or (lambda: time.time())   # the wait's own clock (a test replaces time.time)
        self.t0, self.first, self.new = self._clock(), None, {}
        self.checked_alert = ()
        self.still_signature, self.still_since = None, None

    def see(self, nodes):
        """-> the --fail-if label on screen now and the node name it matched, or None"""
        now = self._clock()
        names = [str(node_name(n)) for n in nodes if n.get('vis') and node_name(n)]
        if self.first is None:
            self.first = set(names)
        else:
            for x in names:
                if x not in self.first and x not in self.new:
                    self.new[x] = round(now - self.t0, 1)
        for want in self.fail_if:
            hits = match(nodes, want, True)
            if hits:
                return want, str(node_name(hits[0]))
        return None

    def alert_hint(self, nodes):
        return tuple((n.get('cls'), str(node_name(n) or '')) for n in nodes if n.get('vis')
                     and (ALERT_CLS.search(str(n.get('cls') or '')) or ALERT_WORDS.search(str(node_name(n) or ''))))

    def still_for(self, nodes, frame):
        now = self._clock()
        labels = tuple((node_name(node), node.get('f')) for node in nodes if node.get('vis') and node_name(node))
        signature = (content_sha(frame), labels)
        if not frame or signature != self.still_signature:
            self.still_signature, self.still_since = signature, now
        return now - self.still_since

    def appeared(self, nodes):
        """labels that came during the wait and are on screen now, error-like ones first: [{label, after_s}]"""
        on = {str(node_name(n)) for n in nodes if n.get('vis') and node_name(n)}
        rows = [{'label': k[:200], 'after_s': v} for k, v in self.new.items() if k in on]
        rows.sort(key=lambda r: (not ALERT_WORDS.search(r['label']), r['after_s']))
        return rows[:20]


def wait_alerts(s, nodes):
    """the alerts on screen for a wait's answer: from one read of every view (an alert's title is a plain label; its container
    is not in the labelled tree), else from the labelled tree"""
    try:
        return screen_alerts(get_tree(s, True).get('nodes', []))
    except Exception:   # noqa: BLE001 - the observer did not answer: the labelled tree the wait already holds
        return screen_alerts(nodes)


def wait_alert_extra(s, nodes, watch):
    """(alerts, appeared, sentence, next) for a wait that ends unmet; sentence and next are None when nothing explains it"""
    alerts, appeared = wait_alerts(s, nodes), watch.appeared(nodes)
    errors = [r['label'] for r in appeared if ALERT_WORDS.search(r['label'])]
    if alerts:
        btn = alerts[-1]['buttons'][0] if alerts[-1]['buttons'] else None
        return alerts, appeared, 'an alert is on screen: ' + alert_line(alerts), (
            'frostline look   (read the alert)%s; a longer wait cannot help while it is up' % (
                ', then frostline tap-label %s to answer it' % json.dumps(btn) if btn else ''))
    if errors:
        return alerts, appeared, 'this came on screen while waiting: ' + ' / '.join(json.dumps(x) for x in errors[:3]), \
            'frostline look   (read what the app says); a longer wait will not help if that is an error'
    return alerts, appeared, None, None


def action_evidence_path(s):
    return Path(s['run']) / 'last-action.json'


def read_action_evidence(s):
    try:
        return json.loads(action_evidence_path(s).read_text())
    except (KeyError, OSError, ValueError):
        return None


def evidence_digest(value, salt):
    return hashlib.sha256((salt + value).encode()).hexdigest()


def evidence_node_key(node, salt):
    return evidence_digest(json.dumps([fold_label(node_name(node)), node.get('cls'), node.get('id')]), salt)


def remember_action(s, nodes, typed=None, *, carry_echo=False, target=None, kind=None, typed_scope=None, salt=None):
    """Keep only private fingerprints of the labels and input, scoped to this run."""
    if s is None:
        return
    previous = read_action_evidence(s) if carry_echo else None
    echo = previous.get('echo') if previous else None
    salt = salt or (previous['salt'] if echo else os.urandom(16).hex())
    fp = collections.Counter(evidence_node_key(n, salt) for n in (nodes or ()) if n.get('vis') and node_name(n))
    record = {'before': fp if nodes is not None else None, 'salt': salt}
    if typed:
        value = fold_label(typed)
        echo = [len(value), evidence_digest(value, salt)]
    if echo:
        record['echo'] = echo
    if target is not None:
        record['target'] = target
    if kind is not None:
        record['kind'] = kind
    if typed_scope is not None:
        record['typed_scope'] = typed_scope
    path = action_evidence_path(s)
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
            try:
                json.dump(record, f)
                f.flush()
                os.replace(f.name, path)
            finally:
                Path(f.name).unlink(missing_ok=True)
    except OSError:
        pass


def fresh_nodes(nodes, evidence):
    salt, counts = evidence['salt'], dict(evidence['before'])
    echo_len, echo_digest = evidence.get('echo', (0, ''))
    result = []
    for node in nodes:
        if not node.get('vis') or not node_name(node):
            continue
        key = evidence_node_key(node, salt)
        if counts.get(key, 0):
            counts[key] -= 1
            continue
        names = (fold_label(node[k]) for k in ('label', 'text', 'value') if node.get(k))
        if echo_len and any(evidence_digest(name[i:i + echo_len], salt) == echo_digest
                            for name in names for i in range(len(name) - echo_len + 1)):
            continue
        result.append(node)
    return result


def editable_nodes(nodes):
    from frostline_look import FIELD_CLASSES

    return [n for n in (nodes or ()) if n.get('vis') and n.get('c') and len(n.get('f') or ()) == 4
            and (n.get('field') or n.get('secure') or n.get('isSecure') or
                 any(part in str(n.get('cls')) for part in FIELD_CLASSES))]


def field_surface(node):
    return node.get('pid'), tuple(node['f'])


def typed_echo_scope(before, after, out, typed, secret, *, salt=None):
    """Identify one editable surface without storing its text or accessibility identifier."""
    old = {field_surface(n): n for n in editable_nodes(before)}
    into = (out.get('into') or {}).get('c')
    wanted = fold_label(typed) if typed else ''
    candidates = {}

    def value(node):
        return str(node.get('value') or node.get('text') or node.get('label') or '')

    for node in editable_nodes(after):
        surface = field_surface(node)
        x, y, w, h = node['f']
        secure = bool(node.get('secure') or node.get('isSecure'))
        if secret and not secure:
            continue
        if not secret and (not wanted or wanted not in fold_label(value(node))):
            continue
        if into:
            if not (x <= into[0] <= x + w and y <= into[1] <= y + h):
                continue
        elif surface not in old or value(old[surface]) == value(node):
            continue
        entry = {'f': list(node['f']), 'pid': node.get('pid'), 'secure': secure}
        if secure and salt is not None:
            entry['id_hash'] = evidence_digest(fold_label(node.get('id') or ''), salt)
            entry['label_hash'] = evidence_digest(fold_label(node.get('label') or ''), salt)
        candidates[surface] = entry
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    return None


def _within_rect(rect, scope_rect):
    x, y, w, h = scope_rect
    nx, ny, nw, nh = rect
    return x - 2 <= nx and y - 2 <= ny and nx + nw <= x + w + 2 and ny + nh <= y + h + 2


def _text_matches(text, want, contains):
    return bool(text) and (text == want or (contains and want in text))


def is_typed_echo(node, evidence, label, contains, nodes=None):
    scope = evidence['typed_scope']
    rect = node.get('f') or ()
    if node.get('pid') != scope['pid'] or len(rect) != 4 or not _within_rect(rect, scope['f']):
        return False
    # A non-editable replacement at the old rect (e.g. a static label after submit) is never echo.
    if nodes is not None:
        if not any(e.get('pid') == scope['pid'] and _within_rect(e['f'], scope['f']) for e in editable_nodes(nodes)):
            return False
    elif node.get('cls') and not editable_nodes([node]):
        return False
    want = fold_label(label)
    ident = fold_label(node.get('id') or '')
    if _text_matches(ident, want, contains):
        return False
    if scope['secure']:
        if not (node.get('secure') or node.get('isSecure')):
            return False
        salt = evidence.get('salt') or ''
        if 'id_hash' in scope and evidence_digest(ident, salt) != scope['id_hash']:
            return False
        lbl = fold_label(node.get('label') or '')
        if 'label_hash' in scope and evidence_digest(lbl, salt) != scope['label_hash']:
            return False
        if _text_matches(lbl, want, contains) or want == SECURE_FIELD_LABEL:
            return False
        return _text_matches(fold_label(node.get('text') or ''), want, contains)
    size, digest = evidence.get('echo', (0, ''))
    if not size or not want:
        return False
    salt = evidence['salt']
    matched_any = False
    for key in ('label', 'text'):
        name = fold_label(node.get(key) or '')
        if not _text_matches(name, want, contains):
            continue
        matched_any = True
        echo_spans = [(i, i + size) for i in range(len(name) - size + 1) if evidence_digest(name[i:i + size], salt) == digest]
        if not echo_spans:
            return False
        if not contains:
            occ = [(0, len(name))]
        else:
            occ, pos = [], 0
            while True:
                idx = name.find(want, pos)
                if idx < 0:
                    break
                occ.append((idx, idx + len(want)))
                pos = idx + 1
        # Only hide if every occurrence of `want` in this text lies within a typed-echo span.
        if any(not any(s <= a and b <= e for s, e in echo_spans) for a, b in occ):
            return False
    return matched_any


def typed_wait_failure(label, contains):
    return 'the only match is the text just typed into the input field; use --include-typed to accept it', (
        'frostline wait-for %s%s --include-typed' % (json.dumps(label), ' --contains' if contains else ''))


def wait_label_hints(nodes, label, contains):
    """Suggest visible selector spellings after a positive wait fails."""
    from difflib import get_close_matches

    wanted = fold_label(label)
    if len(wanted) < 3:
        return {}
    labels = {}
    for n in nodes:
        if not n.get('vis') or not n.get('c') or n.get('secure') or n.get('isSecure'):
            continue
        for name in (n.get('label'), n.get('text'), n.get('id')):
            if name and (folded := fold_label(name)) != wanted:
                labels.setdefault(folded, name)
    extensions = [name for name in labels if wanted in name] if not contains else []
    matches = (extensions or get_close_matches(wanted, labels, n=3, cutoff=0.74))[:3]
    if not matches:
        return {}
    names = [labels[matched] for matched in matches]
    command = ('frostline wait-for %s --contains' % json.dumps(label) if extensions else
               'frostline wait-for %s' % json.dumps(names[0]))
    return {'near_matches': names, 'next': command}


def cmd_wait_for(a):
    return CONDITIONS.wait_for(a, CommandHost(globals(), entry_file=__file__))


def tree_diff(prev, cur):
    """added / removed / changed (moved or resized by > 1 pt, or text) visible nodes, keyed by (label, class, occurrence)"""
    def keyed(nodes):
        out, seen = {}, {}
        for n in nodes:
            if not n.get('vis'):
                continue
            name = n.get('label') or n.get('text') or n.get('id')
            if not name:
                continue
            base = (name, n.get('cls'))
            k = seen.get(base, 0)
            seen[base] = k + 1
            out[base + (k,)] = n
        return out
    a, b = keyed(prev), keyed(cur)
    slim = lambda n: {'label': n.get('label') or n.get('text') or n.get('id'), 'cls': n.get('cls'), 'f': n.get('f'), 'c': n.get('c'),
                      'i': n.get('i')}
    added = [slim(b[k]) for k in b if k not in a]
    removed = [slim(a[k]) for k in a if k not in b]
    changed = []
    for k in b:
        if k in a:
            fa, fb = a[k].get('f') or [0] * 4, b[k].get('f') or [0] * 4
            if any(abs(x - y) > 1 for x, y in zip(fa, fb)):
                changed.append(dict(slim(b[k]), was=fa))
    return {'added': added, 'removed': removed, 'changed': changed, 'same': len([k for k in b if k in a]) - len(changed)}

FFMPEG_INSTALL = 'sudo apt install ffmpeg'
CLIENT_STAGE = '/var/tmp/frostline-stage-'


def _stage_umask(out):
    """lab 4 L4-0189 (dogfood 4.34 #1/#3): an output directory the installed client staged for its caller
    (/var/tmp/frostline-stage-UID/..., frostline_client.py) is written with umask 000, so the caller can copy everything back
    as their own files and then remove the stage (a 0755 frames/ made here would be the service user's and stay behind)."""
    if str(out).startswith(CLIENT_STAGE):
        os.umask(0)


RETURN_KEY_NAMES = ('return', 'go', 'search', 'done', 'next', 'send', 'join', 'continue', 'enter', 'route', 'yahoo', 'google', 'emergency call')


def _type_target(s, a):
    """`type --into LABEL`: find the field (the label `look` prints, `<secure field>` included), tap it unless it is the field that
    has focus now, and wait for the focus. Returns what was done."""
    import frostline_look as LK
    ref_used = None
    if LK.is_ref(a.into):   # a ref from `look --only`: the row is checked against the screen now, and tapped by its centre
        row = resolve_ref(s, a.into)
        if row['role'] != 'field':
            raise Fail('usage', '%s is a %s, not a text field' % (row['ref'], row['role']), next='frostline look --only fields')
        ref_used = row['ref']
        cur = get_tree(s, False).get('nodes', [])
        o = scene_orientation(s)
        if o != 1:
            cur = nodes_to_interface(o, cur)
        cx, cy = row['c']
        near = [n for n in cur if n.get('c') and abs(n['c'][0] - cx) <= 3 and abs(n['c'][1] - cy) <= 3 and n.get('vis') is not False]
        node = next((n for n in near if n.get('field') or n.get('secure') or 'Text' in str(n.get('cls'))), None) or {'c': row['c'], 'secure': row.get('label') == SECURE_FIELD_LABEL, 'cls': 'field'}
        fields = [node]

        def tap_it():
            return TAP_COMMAND.run(TAP_COMMAND.TapArgs(x=cx, y=cy), CommandHost(globals(), entry_file=__file__))
    else:
        ns = parser().parse_args(['tap-label', a.into, '--wait', str(a.into_wait)] + (['--index', str(a.index)] if a.index is not None else []))
        hits, nodes = find_nodes(s, ns)
        if not hits:
            raise Fail('not-found', 'no visible node labelled %r to type into' % a.into, visible=[x['label'] for x in compact(nodes)][:60],
                       next='frostline look   (type --into takes a label it prints; a password field is "%s")' % SECURE_FIELD_LABEL)
        fields = [n for n in hits if n.get('field') or n.get('secure') or n.get('isSecure') or 'TextField' in str(n.get('cls')) or 'TextView' in str(n.get('cls'))]
        if not fields:
            raise Fail('usage', '%r is on the screen but is not a text field (%s)' % (a.into, ', '.join(sorted({str(n.get('cls')) for n in hits})[:3])),
                       next='frostline ui-tree   (the field has its own label, or use --index)')
        if a.index is None and len(fields) > 1 and any(n.get('secure') or n.get('isSecure') for n in fields) and a.into.lower() == SECURE_FIELD_LABEL:
            raise Fail('usage', '%d secure fields are on the screen: say which with --index N (0 is the first)' % len(fields), count=len(fields))
        node = fields[a.index] if a.index is not None and a.index < len(fields) else fields[0]

        def tap_it():
            return cmd_tap_label(ns)
    secure = bool(node.get('secure') or node.get('isSecure'))
    info = {'label': (row.get('label') or row.get('desc') or ref_used) if ref_used else a.into, 'secure': secure, 'cls': node.get('cls'), 'c': node.get('c')}
    if ref_used:
        info['ref'] = ref_used
    focused = False
    q = text_cmd(s, 'query', forget=True)
    if q.get('status') == 'ok' and q.get('still_first_responder') and not secure:
        have = q.get('after', q.get('field_text'))
        want = node.get('value') if node.get('value') is not None else node.get('text')
        same = [n for n in fields if (n.get('value') if n.get('value') is not None else n.get('text')) == want]
        focused = have is not None and want is not None and str(have) == str(want) and len(same) == 1
    info['tapped'] = not focused
    if not focused:
        r = tap_it()
        info['tap'] = {k: r.get(k) for k in ('ok', 'strategy') if k in r}
        end = time.time() + TYPE_FOCUS_WAIT_S
        while time.time() < end:   # the keyboard and the focus come a moment after the tap
            q = text_cmd(s, 'query', forget=True)
            if q.get('status') == 'ok' and q.get('still_first_responder'):
                break
            time.sleep(0.25)
        else:
            raise Fail('no-effect', 'tapped %r but no text input has focus' % a.into, next='frostline look')
    return info


def _submit_key(s, key):
    """press KEY (default return) as a hardware key, and say whether the screen answered; a keyboard with no return key
    (a number pad) is said, not guessed"""
    try:
        nodes = get_tree(s, False).get('nodes', [])
    except Fail:
        nodes = []
    soft = [n for n in nodes if n.get('vis') and str(n.get('label') or '').strip().lower() in RETURN_KEY_NAMES and 'Key' in str(n.get('cls', '')) + str(n.get('trait', 'Key'))]
    before = field_values(s)
    r = cmd_key(argparse.Namespace(name=key, count=1, hold=None, gap=None, down=False, up=False, timeline=None))
    time.sleep(0.4)
    after = field_values(s)
    out = {'key': key, 'ok': bool(r.get('ok')), 'return_key_on_keyboard': bool(soft)}
    if r.get('ok') and key.lower() == 'return' and not soft and before == after:
        out['note'] = 'the keyboard shows no return key and nothing changed: the app may not take a submit here'
    return out


def _classify_focused_field_secure(s, focus=None, info=None, query_if_missing=True):
    """Classify the currently focused text field for the journal: True (secure), False (proved non-secure), or 'unknown'.
    Fail-closed: recipe save emits literal text ONLY when field_secure is False."""
    if info:
        if info.get('secure') or str(info.get('label') or '').strip().lower() == SECURE_FIELD_LABEL:
            return True
        if 'secure' in str(info.get('cls') or '').lower():
            return True
        if info.get('secure') is False:
            return False
    if focus is None and query_if_missing:
        try:
            focus = text_cmd(s, 'query', forget=True)
        except (Fail, OSError):
            return 'unknown'
    if isinstance(focus, dict):
        if focus.get('secure') is True or focus.get('isSecure') is True:
            return True
        cls = focus.get('responder') or focus.get('field_class')
        if cls and 'secure' in str(cls).lower():
            return True
        if _secure(focus.get('after') or focus.get('field_text') or ''):
            return True
        has_focus_proof = focus.get('status') == 'ok' and bool(focus.get('still_first_responder') or cls)
    else:
        cls = None
        has_focus_proof = False
    try:
        tree = get_tree(s, all_nodes=True, extra=' noweb', forget=True)
    except (Fail, OSError, KeyError, TypeError):
        return 'unknown'
    if not isinstance(tree, dict) or tree.get('truncated'):
        return 'unknown'
    nodes = [n for n in (tree.get('nodes') or []) if n.get('vis') is not False and not n.get('synthetic')]
    fields = [n for n in nodes if n.get('field') or n.get('secure') or n.get('isSecure')
              or 'TextField' in str(n.get('cls') or '') or 'TextView' in str(n.get('cls') or '')]
    if not fields:
        return 'unknown'
    matched = [n for n in fields if cls and n.get('cls') == cls] if cls else fields
    if not matched:
        return 'unknown'
    if any(n.get('secure') or n.get('isSecure') or 'secure' in str(n.get('cls') or '').lower() for n in matched):
        return True
    # Only return False when focus is proved and every visible field of that class in a complete tree is non-secure.
    return False if has_focus_proof else 'unknown'


@_control_command
def cmd_type(a, *, secret_text=None):
    return INPUT.type_text(a, CommandHost(globals(), entry_file=__file__), secret_text=secret_text)


def _type_text(a, *, secret_text=None):
    """Secret text comes from stdin or an in-memory flow value, uses HID only,
    deletes sensitive plans on success/failure, and reports its length. Flows skip
    field checks so raw command/query/before-after files are never created.
    """
    TS.FORGET_READS[0] = bool(a.secret)   # cv-ci r2: until the next type (a --submit reads the secret field too)
    s = live_session()
    text = a.text
    if a.secret:
        if text not in (None, '-'):
            raise Fail('usage', '--secret reads the text from stdin: frostline type --secret < FILE')
        text = secret_text if secret_text is not None else sys.stdin.readline().rstrip('\r\n')
        if not text:
            raise Fail('usage', '--secret: no text on stdin')
    elif text is None:
        raise Fail('usage', 'frostline type TEXT (or --secret with the text on stdin)')
    via = a.via or ('hid' if (a.secret or all(c in USAGES for c in text)) else 'text')
    if a.secret and via != 'hid':
        raise Fail('usage', '--secret types HID key events only: the observer text path logs the field contents to the app stderr')
    out = {'text': ('<secret: %d chars>' % len(text)) if a.secret else text, 'via': via}
    focus = None
    if via == 'hid':
        if not a.secret:
            focus = text_cmd(s, 'query', forget=True)
            if focus.get('status') != 'ok' or not focus.get('still_first_responder'):
                raise Fail('no-effect', 'nothing was typed: no focused text input. Tap the field first',
                           next='frostline look')
        elif RN_TYPE_ON and getattr(a, 'responder_hint', None):
            # flow-speed r2 (MEASURED board1, DemoApp buy/list: the flow's ${PHONE} comes from flow.env, so it is typed as a
            # secret, and a secret had no responder class: 10 digits at 40 ms in 0.41 s, the RN pace never applied). A secret is
            # typed without any query (review 8), so the flow passes the class of the text input it last tapped; it sets only
            # the pace (a wrong hint types slower, never differently). Secret inputs are never learned from.
            focus = {'responder': str(a.responder_hint)}
        field_secure = True if a.secret else _classify_focused_field_secure(s, focus=focus)
        keys = hid_keys(text)
        if keys is None:
            raise Fail('usage', 'no US-keyboard key for %s; use --via text' % (
                'a character' if a.secret else repr(''.join(c for c in text if hid_keys(c) is None))))
        # lab 4 L4-0138: every HID type checks the field (L4-0137 did it for --secret only); --no-check skips it
        check = getattr(a, 'check', True)
        paced = check and getattr(a, 'paced_check', False)   # cv-ci r2: a flow secret into a React Native field
        before = (TS.settled(lambda: field_values(s)) if paced else field_values(s)) if check else None
        if check and not paced and type_echo_enabled(before, a.secret):
            out.update(type_echo(s, text, keys, before))
            out['field_secure'] = True if out.get('compare') in ('hash', 'length') else field_secure
            return out
        cls = (focus or {}).get('responder') or (focus or {}).get('field_class')
        scope = _type_scope(s)
        gap = first_key_gap(cls, scope=scope)   # flow-speed r1
        if gap != 40:
            out['key_gap_ms'] = gap
        n, r = send_plan(s, plan_text_keys(keys, gap_ms=gap), timeout=10 + (0.08 + gap / 1000.0) * len(text), sensitive=bool(a.secret))
        if a.secret:
            forget_files(frames(s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        out.update(plan=n, injector=r.get('status'), ok=r.get('status') == 'done')
        if check and not out['ok'] and before is not None:
            # L4-0138: the plan did not finish (MEASURED turn 39 stress: 2 of 61 strings, nothing arrived). When the field is
            # unchanged, nothing was typed: send it once more.
            time.sleep(0.5)
            if field_values(s) == before:
                n, r = send_plan(s, plan_text_keys(keys, gap_ms=gap), timeout=10 + (0.08 + gap / 1000.0) * len(text), sensitive=bool(a.secret))
                if a.secret:
                    forget_files(frames(s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
                out.update(plan=n, injector=r.get('status'), ok=r.get('status') == 'done', resent=True)
        if check and out['ok']:
            out.update(secret_check(s, text, keys, before, secret=a.secret))
            if out.get('retype_gap_ms'):   # flow-speed r1: the next fill of this kind of field starts at the pace that worked
                learn_key_gap(cls, scope, out['retype_gap_ms'], secret=bool(a.secret))
        if a.verify:
            time.sleep(0.15)
    else:
        # canon4.33: #275's observer timeout (30 s, type_observer) with #296's recorded focus wait (L4-0177); both retry only an
        # explicit no-first-responder answer, which guarantees nothing was inserted
        expire_rows(s)
        r = text_cmd(s, 'type', text, timeout=30.0)
        # lab 4 L4-0177: no field has focus yet (nothing was typed, so asking again is safe). MEASURED canon4.32 + L4-0176, wave 4
        # at 4 devices: Home Assistant's URL field, in a sheet that "Enter address manually" opens, had no focus 1.66 s after the
        # tap and the step failed; the app focuses it on its own a moment later. Wait for it, up to TYPE_FOCUS_WAIT_S.
        end = time.time() + TYPE_FOCUS_WAIT_S
        while r.get('status') == 'no-first-responder' and time.time() < end:
            time.sleep(0.25)
            r = text_cmd(s, 'type', text, timeout=30.0)
            out['focus_wait_s'] = round(TYPE_FOCUS_WAIT_S - (end - time.time()), 2)
        if r.get('status') in ('no-first-responder', 'responder-not-key-input'):
            raise Fail('no-effect', 'nothing was typed: no focused text input. Tap the field first',
                       next='frostline look')
        out.update(observer=r.get('status'), ok=r.get('status') == 'ok')
        # Observer text path does not issue extra tree/query commands: fail closed ('unknown', or True on explicit secure signal).
        cls = r.get('responder') or r.get('field_class')
        field_secure = True if (r.get('secure') is True or r.get('isSecure') is True
                                or (cls and 'secure' in str(cls).lower())) else 'unknown'
    if a.verify and a.secret:
        out['verify'] = 'skipped: the field query logs the field contents'
    elif a.verify:
        q = text_cmd(s, 'query')
        out['field'] = q.get('after', q.get('field_text'))
        out['responder'] = q.get('responder')
        if q.get('status') == 'no-first-responder':
            out['warning'] = 'no focused text input'
    if out.get('compare') in ('hash', 'length') or _secure(out.get('field') or ''):
        field_secure = True
    out['field_secure'] = field_secure
    return out


# lab 4 L4-0137 (TRIAGE #30): `type --secret` checks the field. A HID key held past UIKit's press-and-hold delay opens the
# accent popover (UIPressAndHoldPopoverController), and the next digit 1-8 picks a variant and is eaten: "u1e2" held 1.5 s
# types "ùé" (MEASURED, stock canon4.19). The keys are 30 ms taps, but when the app's main thread is busy between a key's down
# and up, the popover timer wins: Swiftfin's sign-in sent a 21-character password with "û" and "ũ" for the fixture's
# 23 (MEASURED, a loopback capture compared in-process), and Jellyfin answered 401. The check reads the accessibility tree
# (the observer's tree command logs counts, not values) before and after, finds the field whose value changed and compares in
# this process: a secure field by its bullet count, any other field exactly. On a mismatch it deletes what arrived and types
# again (at most SECRET_RETYPES times). Only the result goes out: "ok", "retyped N", "mismatch" or "unverified" with a reason.
SECRET_RETYPES = 2
# lab 5 r14: ms between keys for the first and the second retype (the first try keeps plan_text_keys' 40 ms, 25 keys a second).
# MEASURED canon 4.37.6 r2, T3 Code's search bars (a UISearchBar whose text React Native sets back from JavaScript), 10 words,
# right at 3x / at 1x: 40 ms 0/10, 1/10; 80 ms 9/10, 7/10; 120, 160 and 250 ms 10/10, 10/10. Every retype at 40 ms lost keys
# the same way ("mismatch ... after 2 retypes", 12 of 12). FROSTLINE_RETYPE_GAPS_MS=40,40: the old pacing, for an A/B.
try:
    RETYPE_GAPS_MS = tuple(max(0, int(v)) for v in os.environ.get('FROSTLINE_RETYPE_GAPS_MS', '120,250').split(',')) or (120, 250)
except ValueError:
    RETYPE_GAPS_MS = (120, 250)
SECURE_DOT = '\u2022'


# lab 2 C99 (C96 safe by default): with hosted sheets in the tree (C96), `type`'s field check also reads the web form of a hosted
# SafariViewService sign-in sheet, through WEB_TREE_JS in its WebContent process. MEASURED canon4.25 r3b (2 scoreboards, 4
# devices): every failure was that step's e-mail field (a plain web field) reported as "held 19..26 of 27 characters and could
# not be cleared". The check judged after a fixed 1.5 s and the clear after a fixed 0.4 s, while WebKit was still applying the
# keys: the UI process hands key events to WebContent one at a time, and under load that runs seconds behind the injector. Its
# backspaces then hit a field still filling, so the step failed with the field in a mixed state. Three changes:
#  - the check's reads pass "noax": a check read never switches the accessibility runtime on (L4-0130's lazy switch, with
#    UIKit's AccessibilityBundles: a synchronous 0.2-0.4 s on the main thread plus ~2 s of bundle loads, and in a hosted WebKit
#    sheet it turns on accessibility in WebContent too) right before or between the keys. Values come from views and
#    WEB_TREE_JS, which need no accessibility runtime;
#  - it judges a field's value only once it has settled: ok, or unchanged for TYPE_SETTLE_S (a hosted field: TYPE_HOSTED_STILL_S),
#    or past a deadline (an app field keeps the old 1.5 s; a field in a hosted process gets TYPE_HOSTED_BASE_S +
#    TYPE_HOSTED_PER_CHAR_S per character); the clear waits for the field to empty the same way before it is judged;
#  - a field in a hosted process is re-read from that process alone (no app tree, no other hosted process each time).
# FROSTLINE_TYPE_SETTLE=0: the old fixed timing.
TYPE_SETTLE = os.environ.get('FROSTLINE_TYPE_SETTLE', '1') != '0'
TYPE_TRACE = os.environ.get('FROSTLINE_TYPE_TRACE') == '1'   # diagnostic: [s after the injector, characters held, read ms] per read
TYPE_SETTLE_S = 1.0
# lab 4 L4-0175: a secure field is judged by its text (the observer's keyed hash), not only by its bullet count. A kit whose
# observer predates L4-0175 sends no hash and the check stays a count ('compare': 'length'). FROSTLINE_TYPE_HASH=0: off.
TYPE_HASH = os.environ.get('FROSTLINE_TYPE_HASH', '1') != '0'
TYPE_FOCUS_WAIT_S = float(os.environ.get('FROSTLINE_TYPE_FOCUS_WAIT_S', '3'))   # L4-0177: text path, no focused field yet
TYPE_HOSTED_BASE_S, TYPE_HOSTED_PER_CHAR_S, TYPE_HOSTED_MAX_S, TYPE_HOSTED_STILL_S = 3.0, 0.25, 15.0, 3.0


def _value_key(n):
    if n.get('synthetic') == 'hosted' and n.get('pid') is not None:
        return ('h', int(n['pid']), int(n.get('hi', n.get('i', 0))))
    return ('a', n.get('i'))


class Masked(str):
    """lab 4 L4-0175: a secure field's value (its bullets) with the observer's keyed hash of its text (vh), when the read
    asked for one. Compares as its bullets, so a field's change is seen as before. L4-0176: web marks a web view's DOM field."""
    vh = None
    web = False


def field_values(s, only_pid=None, key=None):
    """{node key: value} for every node with a value, or None when the tree cannot be read. Keys are ('a', i) for the app's
    nodes and ('h', pid, i) for a hosted process's (its own index), so a read of one hosted process alone (only_pid) compares
    with a full read. key (L4-0175, type's check only): secure values also carry vh, HMAC-SHA256(key, text)[:8] in hex."""
    extra = 'noax' if TYPE_SETTLE else ''
    if key:
        extra += ' hash=' + key
    try:
        if only_pid is not None and TYPE_SETTLE:
            h = [x for x in hosted_trees(s, False, extra, only_pid=only_pid)]
            if not h:
                return None
            nodes = [dict(n, synthetic='hosted', pid=x['pid'], hi=int(n.get('i', 0))) for x in h for n in x['nodes']]
        else:
            nodes = get_tree(s, False, extra, forget=bool(key) or TS.FORGET_READS[0]).get('nodes', [])
    except Fail:
        return None
    out = {}
    for n in nodes:
        if n.get('value') in (None, ''):
            continue
        v = str(n['value'])
        web = bool(n.get('web')) or n.get('cls') == 'WKWebElement'
        if n.get('vh') or web:
            v = Masked(v)
            v.vh = str(n['vh']) if n.get('vh') else None
            v.web = web
        out[_value_key(n)] = v
    return out


def value_hash(key, text):
    """the observer's vh (L4-0175): the first 8 bytes of HMAC-SHA256(key, text) in hex"""
    import hmac
    return hmac.new(key.encode(), text.encode('utf-8'), hashlib.sha256).hexdigest()[:16]


def _hosted_pid(key):
    return key[1] if isinstance(key, tuple) and key and key[0] == 'h' else None


def _async_field(key, value=None):
    """lab 4 L4-0176: a field whose keys another process applies after the injector: a hosted process's, or a web view's DOM
    field in the app (WebContent applies them, as for a hosted sheet). MEASURED canon4.32 + L4-0175, wave 4 at 4 devices: Home
    Assistant's in-app web password field still grew 13 -> 16 -> 19 -> 22 of 23 characters when the app-field deadline (1.5 s)
    judged it, and the clear then met keys still arriving."""
    return _hosted_pid(key) is not None or bool(getattr(value, 'web', False))


def _settle_deadline(key, n_chars, value=None):
    if not TYPE_SETTLE or not _async_field(key, value):
        return 1.5
    return min(TYPE_HOSTED_MAX_S, TYPE_HOSTED_BASE_S + TYPE_HOSTED_PER_CHAR_S * n_chars)


def _secure(v):
    return bool(v) and set(v) == {SECURE_DOT}


def _accented(v, text):
    """L4-0138: the field holds a letter with a diacritic the typed text did not have (the press-and-hold popover's pick)"""
    import unicodedata
    return any(unicodedata.decomposition(c) and c not in text for c in v)


# flow-speed r1: the first HID try's pace for a React Native text input. A controlled RN field (its JavaScript sets the value back
# on every change, and a formatter reshapes it) drops keys that arrive faster than the app's JS round trip: the value JS sets
# back overwrites keys the native field took meanwhile. MEASURED lab 5 r14 (T3 Code's search bars, React Native): 40 ms 0-1/10
# words right, 80 ms 7-9/10, 120 ms 10/10; cv-ci r1: DemoApp's formatted phone field kept 3-5 of 10 digits at 40 ms. Maestro's
# iOS driver types at 30 keys/s (33 ms) after a slower first key; on a Mac the app's JS keeps up with that, here it does not. An
# RN responder (class RCT...) is typed at RN_KEY_GAP_MS from the first key; any other field keeps 40 ms. An RN field that needed a
# retype raises the pace for the same responder class to the gap that worked (learn_key_gap), so the next fill in the same flow
# does not lose keys first.
# r2 (review of #1200): learning is fenced to one device session and app generation (_type_scope) and to RN responder classes
# only (never a secret input or an unknown responder), and every gap is capped at KEY_GAP_CAP_MS. FROSTLINE_RN_KEY_GAP_MS=40
# (or less) is the rollback: the old 40 ms pace, no learning, and the old verification (no formatting-field rules).
KEY_GAP_CAP_MS = 250
try:
    RN_KEY_GAP_MS = min(KEY_GAP_CAP_MS, max(0, int(os.environ.get('FROSTLINE_RN_KEY_GAP_MS', '120'))))
except ValueError:
    RN_KEY_GAP_MS = 120
RN_TYPE_ON = RN_KEY_GAP_MS > 40
LEARNED_KEY_GAP_MS = {}   # (scope, responder class) -> gap (ms) a retype needed


def _type_scope(s):
    """the device session and app generation a learned pace belongs to: frames directory and the app pid it names"""
    try:
        return str(s['frames']), (Path(s['frames']) / 'client-pid.txt').read_text().strip()
    except (OSError, KeyError, TypeError):
        return None


def _rn_class(cls):
    return bool(cls) and str(cls).startswith('RCT')


def first_key_gap(cls, default=40, scope=None):
    """ms between keys for the first try into a field of responder class CLS"""
    if not RN_TYPE_ON or not _rn_class(cls):
        return default
    gap = max(default, RN_KEY_GAP_MS)
    if scope is not None:
        gap = max(gap, LEARNED_KEY_GAP_MS.get((scope, str(cls)), 0))
    return min(gap, KEY_GAP_CAP_MS)


def learn_key_gap(cls, scope, gap, secret=False):
    """remember the gap a retype needed for this RN responder class in this session and generation (nothing else is learned)"""
    if not RN_TYPE_ON or secret or scope is None or not _rn_class(cls):
        return
    k = (scope, str(cls))
    LEARNED_KEY_GAP_MS[k] = min(KEY_GAP_CAP_MS, max(LEARNED_KEY_GAP_MS.get(k, 0), int(gap)))


# Only an observed formatting character enables the relaxed comparison.
# The caller must have typed only letters and digits, so typed punctuation is never ignored.
FORMAT_CHARS = frozenset(' ()-+./')


def _format_verdict(got, text):
    """Compare the alphanumeric content of an observed formatted value."""
    if not RN_TYPE_ON or not text.isalnum() or not any(c in FORMAT_CHARS for c in got):
        return None
    if any(not c.isalnum() and c not in FORMAT_CHARS for c in got):
        return None
    g, t = _alnum(got), _alnum(text)
    if g == t:
        return 'same'
    if g and len(g) < len(t) and _subseq(g, t):
        return 'lost'
    return 'wrong'


def _phone_mask(got, text):
    """Recognize a complete or partial North American phone mask in digit-only input."""
    if not (text.isascii() and text.isdecimal()):
        return False
    if len(text) == 7:
        return bool(re.fullmatch(r'[0-9]{3}[- ][0-9]{0,4}', got))
    if len(text) == 10:
        return bool(re.fullmatch(r'\([0-9]{1,3}|\([0-9]{3}\) ?[0-9]{0,3}(?:-[0-9]{0,4})?|'
                                 r'[0-9]{3}([- ])[0-9]{0,3}(?:\1[0-9]{0,4})?', got))
    return False


def _key_loss(before, value, text):
    """L4-0138: does the field look like keys were dropped or doubled (retype), rather than text the app changed (keep)?
    Dropped: what arrived is a shorter subsequence of the typed text. Doubled: the typed text is a subsequence of a longer
    arrival. An accent the text did not have is the press-and-hold popover's pick (it also eats the next key)."""
    got = value[len(before):] if before and value.startswith(before) else value
    if _accented(got, text):
        return True
    # flow-speed r1: a field that formats what it is given (a phone number "(205) 012-3456" for the typed "2050123456") adds
    # characters that were not typed. Before, that read as "doubled keys" (retyped twice and failed), and "(205) 01" as "the app
    # changed the text" (answered ok while the field kept 3-5 of 10 digits, MEASURED cv-ci r1, DemoApp's phone field every run).
    verdict = _format_verdict(got, text)
    if verdict == 'same':
        return False
    # A mismatch needs independent formatting evidence. Punctuation alone can be native autocorrect.
    if verdict is not None and _phone_mask(got, text):
        return True
    if (len(got) < len(text) and _subseq(got, text)) or (len(got) > len(text) and _subseq(text, got)):
        return True
    # lab 5 r14: dropped AND doubled keys in one text ("appear" arrived as "aapear", "mississippi" as "mmisisippi": MEASURED
    # canon 4.37.6 r2, T3 Code's search bars, 3 of 15 wrong results answered ok "the app changed the text"). What arrived is
    # made only of characters that were typed, yet is not the text: keys were lost. Text an app changes on purpose (smart
    # dashes, capitals, formatting) holds a character that was not typed.
    return bool(got) and got != text and all(c in text for c in got)


def _arrived(before, after, text, key=None):
    """(field index, state) for the field the text went into: state 'ok', or ('short'|'long'|'differs', typed length)"""
    return _arrived_how(before, after, text, key)[:2]


def _arrived_how(before, after, text, key=None):
    """_arrived plus how the field was compared (lab 4 L4-0175): 'content' (a plain field: its text), 'hash' (a secure field
    with the observer's keyed hash: its text, compared in this process) or 'length' (a secure field without one, or one that
    held text before: its bullet count only)"""
    changed = [i for i in after if after[i] != before.get(i)]
    # lab 4 #275: exact plaintext is stronger evidence than an unrelated secure field's changed bullet count.
    for i in changed:
        if after[i] == text or after[i] == before.get(i, '') + text:
            return i, 'ok', 'content'
    # L4-0176: a field read twice (a web view's DOM node and its accessibility twin) is judged by the read that has the hash
    changed.sort(key=lambda i: not getattr(after[i], 'vh', None))
    for i in changed:
        b, v = before.get(i, ''), after[i]
        if _secure(v):
            base = len(b) if _secure(b) else 0   # an empty secure field shows its placeholder as its value
            n = len(v) - base
            if key and not base and getattr(v, 'vh', None) and len(text) <= 32:
                # the whole text is what was typed: compare it, not only its length (canon4.31: a 4-device Home Assistant
                # login was rejected with the right number of bullets)
                if v.vh == value_hash(key, text):
                    return i, 'ok', 'hash'
                return i, ('differs' if n == len(text) else 'short' if n < len(text) else 'long', n), 'hash'
            return i, ('ok' if n == len(text) else ('short' if n < len(text) else 'long', n)), 'length'
        if v == text or v == b + text:
            return i, 'ok', 'content'
    for i in changed:   # a plain field that changed but does not hold the text
        b, v = before.get(i, ''), after[i]
        typed = len(v) - len(b) if v.startswith(b) else len(v)
        return i, ('differs', max(typed, 0)), 'content'
    return None, None, None


def type_echo_enabled(before, secret):
    if before is None:
        return False
    if os.environ.get('FROSTLINE_TYPE_ECHO') == '1':
        return True
    # A terminal's accessibility cells do not expose an appendable field. Preserve its bulk path.
    if not secret and not any(_hosted_pid(key) is not None for key in before):
        return False
    return sum(not row.get('internal') for _, row in live_sessions()) > 1


def type_observer(s, text):
    """Retry only an explicit no-first-responder result: it guarantees no insertion occurred."""
    end = time.monotonic() + 3.0
    while True:
        result = text_cmd(s, 'type', text, timeout=30.0)
        if result.get('status') != 'no-first-responder' or time.monotonic() >= end:
            return result
        time.sleep(0.2)


def type_unobserved(s, text, keys, before):
    """The first character was sent once but this input exposes no echo. Never replay that prefix."""
    if len(keys) > 1:
        _, result = send_plan(s, plan_text_keys(keys[1:]), timeout=10 + 0.12 * len(keys), retry=False, sensitive=True)
        if result.get('status') != 'done':
            return {'ok': False, 'error': 'verify', 'check': 'opaque input: injector did not finish; input not replayed',
                    'confirmed_chars': 0}
    end = time.monotonic() + TYPE_HOSTED_MAX_S
    while True:
        after = field_values(s)
        if after is None:
            return {'ok': False, 'error': 'verify', 'check': 'opaque input: field unavailable; input not replayed',
                    'confirmed_chars': 0}
        i, status = _arrived(before, after, text)
        if status == 'ok':
            return {'ok': True, 'check': 'ok', 'pacing': 'bulk-after-unobserved-prefix', 'confirmed_chars': len(keys)}
        if time.monotonic() >= end:
            if i is not None:
                return {'ok': False, 'error': 'verify', 'check': 'opaque input: final echo mismatch; input not replayed',
                        'confirmed_chars': 0}
            return {'ok': True, 'check': 'unverified: no observable field echo; remainder sent once without replay',
                    'pacing': 'bulk-after-unobserved-prefix', 'confirmed_chars': 0}
        time.sleep(0.25)


def _formatted_echo(before, after, prefix, text, field=None):
    """Find one formatted field that echoes PREFIX after its starting content."""
    if not RN_TYPE_ON or not text.isalnum() or any(_secure(v) and v != before.get(i) for i, v in after.items()):
        return None
    hits = []
    for i in (after if field is None else (field,)):
        v, base = after.get(i), before.get(i, '')
        if not v or any(not c.isalnum() and c not in FORMAT_CHARS for c in base):
            continue
        # A formatter can move punctuation around the starting value. Its letters and digits
        # still have to be present ahead of the newly typed prefix.
        if _format_verdict(v, _alnum(base) + prefix) == 'same':
            hits.append(i)
    return hits[0] if len(hits) == 1 else None


def type_echo(s, text, keys, before):
    """L4-0163: one outstanding character under concurrent device load. Never replay uncertain input.
    Secure values are compared only by length in memory; no value, key usage or prefix is returned.
    """
    field = None
    formatted = False
    started = time.monotonic()
    for offset, key in enumerate(keys, 1):
        n, result = send_plan(s, plan_text_keys([key]), retry=False, sensitive=True)
        if result.get('status') != 'done':
            return {'ok': False, 'error': 'verify', 'check': 'echo: injector did not finish; input not replayed',
                    'confirmed_chars': offset - 1}
        end = time.monotonic() + 15.0
        while True:
            after = field_values(s, _hosted_pid(field))
            if after is None:
                return {'ok': False, 'error': 'verify', 'check': 'echo: field unavailable; input not replayed',
                        'confirmed_chars': offset - 1}
            # A confirmed formatted echo identifies the field for the rest of this input.
            candidates = ({field: after[field]} if field in after else {}) if formatted else after
            i, status = _arrived(before, candidates, text[:offset])
            if status != 'ok' and not (i is not None and _secure(after.get(i))):
                # flow-speed r1: a formatting field ("(2" for "2") echoes the typed letters and digits
                j = _formatted_echo(before, after, text[:offset], text, field)
                if j is not None:
                    i, status = j, 'ok'
                    formatted = True
            if status == 'ok':
                field = i
                break
            if time.monotonic() >= end:
                if offset == 1 and i is None:
                    return type_unobserved(s, text, keys, before)
                return {'ok': False, 'error': 'verify', 'check': 'echo: character not confirmed; input not replayed',
                        'confirmed_chars': offset - 1, 'echo_lengths': sorted(len(v) for v in after.values()),
                        **({'echo_changed_fields': sum(v != before.get(k) for k, v in after.items()),
                            'echo_casefold_matches': sum(v.casefold() == text[:offset].casefold() for v in after.values()),
                            'echo_secure_lengths': sorted(len(v) for v in after.values() if _secure(v))} if TYPE_TRACE else {})}
            time.sleep(0.02)
    return {'ok': True, 'check': 'ok', 'pacing': 'echo', 'confirmed_chars': len(keys),
            'settle_s': [round(time.monotonic() - started, 3)]}


def secret_check(s, text, keys, before, secret=True):
    if before is None:
        return {'check': 'unverified: the tree could not be read before typing'}
    import secrets as _secrets
    key = _secrets.token_hex(16) if TYPE_HASH else None   # L4-0175: this check's own key, never written to a report
    retyped, pid, waited, trace, how = 0, None, [], [], None
    gap = None
    while True:
        after, i, st = None, None, None
        t0 = time.time()
        deadline, last, since = t0 + 1.5, object(), t0
        while True:   # the field updates on the app's (or the hosted process's) main thread: allow it a moment
            time.sleep(0.5 if pid is not None else 0.25)   # C99: a hosted web field's read runs a script in WebContent
            tr0 = time.time()
            after = field_values(s, pid, key)
            if TYPE_TRACE and after is not None:   # lengths only: never a value
                j, _ = _arrived(before, after, text)
                trace.append([round(tr0 - t0, 2), len(after.get(j) or '') if j is not None else -1, round((time.time() - tr0) * 1000)])
            if after is None:
                return {'check': 'unverified: the tree could not be read after typing'}
            i, st, how = _arrived_how(before, after, text, key)
            if st == 'ok':
                r = {'check': 'ok' if not retyped else 'ok after %d retype%s' % (retyped, 's' if retyped > 1 else ''), 'compare': how}
                if retyped:   # lab 5 r14: the pace that worked, so a caller can see this field needs slow keys
                    r['retype_gap_ms'] = gap
                if TYPE_SETTLE:
                    r['settle_s'] = waited + [round(time.time() - t0, 2)]
                if TYPE_TRACE:
                    r['settle_trace'] = trace
                return r
            if TYPE_SETTLE and i is not None:
                if pid is None and _hosted_pid(i) is not None:   # C99: the field is a hosted process's: read it alone
                    pid = _hosted_pid(i)
                deadline = t0 + _settle_deadline(i, len(text), after.get(i))
                v = after.get(i)
                if v != last:
                    last, since = v, time.time()
                elif time.time() - since >= (TYPE_HOSTED_STILL_S if _async_field(i, v) else TYPE_SETTLE_S):
                    break   # a field that stopped changing: judge it now (an app field as before C99, within 1.5 s)
            if time.time() >= deadline:
                break
        waited.append(round(time.time() - t0, 2))
        if i is None:
            return {'check': 'unverified: no field in the tree changed (a web view or a field outside the tree)'}
        if not secret and st[0] == 'differs' and not _secure(after[i]) and not _key_loss(before.get(i) or '', after[i], text):
            # L4-0138: plain text the app changed (smart dashes "--" -> en dash, autocorrect, formatting): not a lost key
            # (MEASURED turn 39 stress: Swiftfin's username field turned "--" into an en dash)
            r = {'check': 'ok: the app changed the text (%d characters arrived)' % st[1]}
            if retyped:   # r2: a retype that ended in a formatted value still tells the pace that worked
                r['retype_gap_ms'] = gap
            return r
        if secret and isinstance(st, tuple) and not _secure(after[i]) and (  # cv-ci r2: frostline_type_secret.formatted
                r := TS.formatted(before.get(i), after[i], text, retyped, gap, _format_verdict)):
            return r
        if retyped >= SECRET_RETYPES:
            return {'ok': False, 'check': 'mismatch: the field holds %s characters where %d were typed, after %d retypes%s' % (
                st[1], len(text), retyped, ' (other characters)' if st[0] == 'differs' else ''), 'compare': how, 'error': 'verify',
                    **({'settle_s': waited} if TYPE_SETTLE else {}),
                    **({'settle_trace': trace} if TYPE_TRACE else {})}
        b = before.get(i) or ''
        # L4-0138: a plain field that held text before keeps it: delete only what arrived (else 2 more, for a placeholder)
        retyped += 1
        # lab 5 r14: the retype and the backspaces before it are paced slower than the first try (RETYPE_GAPS_MS): at 40 ms the
        # same field that lost keys lost backspaces too ("held 9 of 11 characters and could not be cleared", MEASURED 3 of 20)
        gap = min(KEY_GAP_CAP_MS, RETYPE_GAPS_MS[min(retyped, len(RETYPE_GAPS_MS)) - 1])
        nback = st[1] + (0 if b and not _secure(b) and after[i].startswith(b) else 2)
        n, _ = send_plan(s, plan_keys([KEYS['backspace']] * nback, gap_ms=gap), timeout=10 + gap / 1000.0 * nback)
        time.sleep(0.4)
        cleared = field_values(s, pid)
        if TYPE_SETTLE:   # C99: the backspaces are applied as late as the keys were: wait for the field to empty
            end = time.time() + _settle_deadline(i, st[1] + 2, after.get(i))
            while (cleared is not None and cleared.get(i) not in (None, '', before.get(i))) and time.time() < end:
                time.sleep(0.25)
                cleared = field_values(s, pid)
            left = cleared.get(i) if cleared is not None else None
            if left not in (None, '', before.get(i)) and (_secure(left) or not b):
                # L4-0176: keys still landing after the judgment (MEASURED: canon4.32 Voyager "held 22 of 23 and could not be
                # cleared") leave more than was counted: delete what the field holds now, once, and wait again
                send_plan(s, plan_keys([KEYS['backspace']] * (len(left) + 2), gap_ms=gap), timeout=10 + gap / 1000.0 * (len(left) + 2))
                end = time.time() + _settle_deadline(i, len(left) + 2, after.get(i))
                while time.time() < end:
                    time.sleep(0.25)
                    cleared = field_values(s, pid)
                    if cleared is None or cleared.get(i) in (None, '', before.get(i)):
                        break
        if cleared is None or cleared.get(i) not in (None, '', before.get(i)):   # back to what it held (or its placeholder)
            return {'ok': False, 'check': 'mismatch: the field held %s of %d characters and could not be cleared' % (st[1], len(text)),
                    'compare': how, 'error': 'verify', **({'settle_s': waited} if TYPE_SETTLE else {}),
                    **({'settle_trace': trace} if TYPE_TRACE else {})}
        n, r = send_plan(s, plan_text_keys(keys, gap_ms=gap), timeout=10 + (0.08 + gap / 1000.0) * len(text), sensitive=bool(secret))
        forget_files(frames(s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        if r.get('status') != 'done':
            return {'ok': False, 'check': 'retype: injector %s' % r.get('status'), 'error': 'verify'}


def parse_ms(v, what='duration'):
    """lab 4 L4-0155: '800ms', '1.5s', '800' (ms) -> int ms of app time. lab 5 r5: also app:4s and wall:64s (dur)."""
    return int(round(dur(v, what, 'ms')))


def key_usage(name):
    n = str(name).strip().lower()
    n = KEY_ALIASES.get(n, n)
    if n not in KEYS:
        raise Fail('usage', 'unknown key %r: one of %s (letters and digits by name; chords join keys with +)'
                   % (name, ', '.join(sorted(k for k in KEYS if len(k) > 1))))
    return n, KEYS[n]


def key_chord(spec):
    """'ctrl+left' -> [('ctrl', 224), ('left', 80)] (pressed in this order, released in reverse). A lone '+' is not a key."""
    parts = [p for p in str(spec).split('+') if p.strip()]
    if not parts:
        raise Fail('usage', 'empty key %r' % spec)
    return [key_usage(p) for p in parts]


def plan_key_timeline(events):
    """lab 4 L4-0155: [(t_ms, down, usage)] on one absolute schedule (the injector keeps step delays absolute, L4-0073), so
    overlapping holds (accelerate while steering) and chords keep their timing in one plan. Returns (steps, total_ms)."""
    # at one instant: first the ups of keys pressed earlier (u@0-1000,u@1000-2000 re-presses), then downs in the order
    # given (a chord's modifier first), then the ups of keys pressed at that same instant (a zero-hold chord), in reverse
    # press order. A plain "ups first" order left a zero-hold chord's keys down (MEASURED t56: cmd+left stayed held).
    down_at, ranked = {}, []
    for i, (t, down, u) in enumerate(events):
        ranked.append((t, i, down, u))
    ranked.sort(key=lambda e: (e[0], e[1]))
    order = []
    for t, i, down, u in sorted(ranked, key=lambda e: (e[0], 0 if e[2] else 1, e[1])):   # downs first to learn press times
        if down:
            down_at.setdefault(u, []).append(t)
    pending = {u: sorted(v) for u, v in down_at.items()}
    for t, i, down, u in ranked:
        if down:
            order.append((t, 1, i, down, u))
        else:
            starts = [s for s in pending.get(u, []) if s <= t]
            same = bool(starts) and max(starts) == t and not any(s < t for s in starts)
            if starts:
                pending[u].remove(min(starts))
            order.append((t, 2 if same else 0, i, down, u))   # the caller lists a chord's ups in release order
    order.sort(key=lambda e: e[:3])
    events = [(t, down, u) for t, _, _, down, u in order]
    out = []
    for i, (t, down, u) in enumerate(events):
        nxt = events[i + 1][0] if i + 1 < len(events) else t
        out.append(step(STEP_KEY_DOWN if down else STEP_KEY_UP, delay=max(0, nxt - t), arg=0x07, reserved=u))
    return out, (events[-1][0] if events else 0)


def parse_key_timeline(spec):
    """'up@0-3000,left@1000-1800' (key@start-end ms; durations accept ms/s) -> [(t, down, usage)], names."""
    events, names = [], []
    for item in [x for x in re.split(r'[,\s]+', str(spec)) if x]:
        m = re.fullmatch(r'([^@]+)@([0-9.]+(?:ms|s)?)-([0-9.]+(?:ms|s)?)', item)
        if not m:
            raise Fail('usage', 'timeline item %r: use KEY@START-END, for example up@0-3000 or ctrl+left@1s-1.8s' % item)
        t0, t1 = parse_ms(m.group(2), 'start'), parse_ms(m.group(3), 'end')
        if t1 <= t0:
            raise Fail('usage', 'timeline item %r ends before it starts' % item)
        chord = key_chord(m.group(1))
        for k, (n, u) in enumerate(chord):
            events.append((t0, True, u))
            events.append((t1, False, u))
        names.append({'key': '+'.join(n for n, _ in chord), 'from_ms': t0, 'to_ms': t1})
    if not events:
        raise Fail('usage', 'empty timeline')
    return events, names


def _held_path(s):
    return Path(s['run']) / 'held-keys.json'


def _held(s):
    try:
        return dict(json.loads(_held_path(s).read_text()))
    except (OSError, ValueError, TypeError):
        return {}


def cmd_key(a):
    return INPUT.key(a, CommandHost(globals(), entry_file=__file__))


def still_rectangles(rect, watch, size=None):
    """Tile-aligned rectangles in the watched area outside the movement bounds."""
    visible = set(range(TILE_COLS * TILE_ROWS)) if watch is None else watch
    still = visible - tiles_in(rect, size=size)
    groups = {}
    previous = {}
    for row in range(TILE_ROWS):
        columns = [x for x in range(TILE_COLS) if row * TILE_COLS + x in still]
        runs = []
        for col in columns:
            if runs and runs[-1][-1] == col - 1:
                runs[-1].append(col)
            else:
                runs.append([col])
        current = {}
        for run in runs:
            key = (run[0], run[-1])
            first = previous.get(key, row)
            current[key] = first
            groups[(first, key)] = row
        previous = current
    return [_tiles_rect([first * TILE_COLS + left, last * TILE_COLS + right], size=size)
            for (first, (left, right)), last in groups.items()]


def _moving_report(s, w, watch=None):
    """what kept a screen from settling: the moving rectangle, its share of the watched screen, the period when the same
    frames come back, and the visible labels inside it (so the caller can tell a spinner from a map from a video)"""
    sz = screen_size(s)
    sw, sh = sz
    mv = w.get('moving') or {'tiles': [], 'pct': 0.0}
    out = {'moving_pct': mv['pct'], 'still_region': []}   # always present: an animating screen with no moving tile named raised KeyError('still_region') (eval run 1, S4)
    if mv['tiles']:
        out['animating'] = rect = w.get('animating') or _tiles_rect(mv['tiles'], size=sz)
        out['still_region'] = still_rectangles(rect, watch, size=sz) if w.get('settled') or w.get('regional') else []
        target = (read_action_evidence(s) or {}).get('target')
        out['covers_last_target'] = point_in_rect(target, rect) if target is not None else None
        out['moving_labels'] = []
        try:
            labels = []
            for nd in compact(get_tree(s).get('nodes', [])):
                c, f = nd.get('c'), nd.get('f') or [0, 0, 0, 0]
                if f[2] * f[3] > 0.5 * sw * sh or nd.get('label') in labels:
                    continue   # a container the size of the screen names nothing; a label once
                if nd.get('label') and point_in_rect(c, rect):
                    labels.append(nd['label'])
            if labels:
                out['moving_labels'] = labels[:8]
        except (Fail, OSError, KeyError, TypeError):
            pass
    if w.get('loop_ms'):
        out['loop_ms'] = w['loop_ms']
    return out


def _moving_words(m, part=False):
    if 'animating' not in m:
        return 'it changed, then nothing moved in the last second'
    return '%g %% of %s keeps moving, inside %s%s%s' % (
        m['moving_pct'], 'the watched area' if part else 'the screen', ','.join(str(v) for v in m['animating']),
        ' (%s)' % ', '.join('"%s"' % x for x in m['moving_labels'][:4]) if m.get('moving_labels') else '',
        ', the same frames every %d ms (a loop)' % m['loop_ms'] if m.get('loop_ms') else '')


def cmd_wait_stable(a):
    return CONDITIONS.wait_stable(a, CommandHost(globals(), entry_file=__file__))


def watch_home(s, timeout, tree_period=0.5):
    watch = HomeWatch(s, tree_period) if fixture(s) else ReadyWatch(s, grace=0.0)   # canon4.11 H13
    deadline = time.time() + timeout
    while time.time() < deadline and watch.ready() is None:
        watch.poll()
        if not app_pid(s):
            raise Fail('gone', ERR.app_gone(s, DEVICE)[0], **ERR.app_gone(s, DEVICE)[1])
        time.sleep(0.25)
    return watch


def cmd_wait_home(a):
    return CONDITIONS.wait_home(a, CommandHost(globals(), entry_file=__file__))


# the runtime's own stderr lines, and the pieces of its multi-line dumps (xpc dictionaries: tab-indented "KEY" => ..., lone braces)
# DOGFOOD-3 F23 (open since dogfood 1 #15): the rest of what a new user saw instead of the app's lines: the write guard's
# one-line JSON, "Unimplemented syscall (N)", FLIndiumMetal's lines, `frostline-NAME:` with a colon, and objc's duplicate
# class warning when BOTH copies are in the simulator runtime (an app's own duplicate class is still shown).
_RT = r'\S*/(?:RuntimeRoot|runtime-resources)/\S+'
RUNTIME_LINE = re.compile(r'^(?:(?:linux-display|linux-ui-observer|frostline-[a-z0-9-]+:?|darling:|MEASURED)(?=\s|$)|\t+"|\s*[{}]\s*$|<dictionary: 0x'
                          r'|\{"source_write_guard":|Unimplemented syscall \(\d+\)|\[?FLIndiumMetal\b|\) fence=\d+ suppression=\d+'
                          r'|objc\[\d+\]: Class \S+ is implemented in both ' + _RT + r' \(0x[0-9a-f]+\) and ' + _RT + r')')


def _run_source(run, current=None):
    """Identify the exact run shown, including records predating the session mirror."""
    import frostline_runs as FRU
    root = AGENT_ROOT / 'devices'
    cands = [AGENT_ROOT / 'session.json']
    if root.is_dir():
        cands.extend(p / 'session.json' for p in root.iterdir() if p.is_dir())
    actual = Path(run).resolve()
    saved = current if current and Path(current.get('run') or '.').resolve() == actual else FRU.session_of(actual, cands)[0]
    if saved and Path(saved.get('run') or '.').resolve() != actual:
        saved = None
    device = (saved or {}).get('device')
    if not device and saved:
        for candidate in cands[1:]:
            if candidate.is_file() and FRU.session_of(actual, [candidate])[1] == 'session file':
                device = candidate.parent.name
                break
    return saved, {**(saved or {}), 'run': str(actual), 'device': device or 'solo'}


def _run_arg(name):
    """Resolve the read source first. Fallback only considers runs the caller may read."""
    import frostline_runs as FRU
    current = read_session()
    if USERS.multi_user() and name in (None, '', 'last'):
        if current and current.get('run') and Path(current['run']).is_dir() and not FRU.is_internal(Path(current['run']).name):
            d = Path(current['run'])
            _, source = _run_source(d, current)
            if not USERS.code_read_denial(AGENT_ROOT, source['device'], source, DEVICE, RUN_OWNER_ONLY):
                require_read(source, source['device'])
                return FRU, d.resolve(), "this device's last session", current
        rows = _readable_runs(1, own=True)   # the implicit "last" never lands on a run that was only shared with the caller
        d, how = (Path(rows[0]['path']), 'the newest run record of yours') if rows else (None, 'no run records of yours yet')
    else:
        d, how = FRU.resolve(name, RUNS, current)
    if d is None:
        raise Fail('not-found', how, next='frostline run list')
    saved, source = _run_source(d, current)
    try:
        require_read(source, source['device'])
    except Fail as failure:
        if failure.kind == 'permission' and name not in (None, '', 'last') and USERS.multi_user() and not USERS.read_actor()[1]:
            # a run the caller cannot read answers exactly as a run that does not exist: a guessed name confirms nothing
            raise Fail('not-found', 'no run named %s' % name, next='frostline run list') from None
        raise
    return FRU, d.resolve(), how, saved


def _readable_runs(limit, internal=False, own=False):
    import frostline_runs as FRU
    if not USERS.multi_user() or USERS.read_actor()[1]:
        return FRU.list_runs(RUNS, limit, internal=internal)
    rows = []
    actor = USERS.read_actor()[0]
    for row in FRU.list_runs(RUNS, None, internal=internal):
        _, source = _run_source(row['path'])
        if own and USERS.read_owner(Path(row['path'])) != actor:
            continue
        if not USERS.code_read_denial(AGENT_ROOT, source['device'], source, DEVICE, RUN_OWNER_ONLY):
            rows.append(row)
            if len(rows) >= limit:
                break
    return rows


def cmd_run(a):
    """tooling lane (audit row 1): `frostline run show [last|NAME]` and `frostline run list`; agent-loop lane: `frostline run (-|-c SCRIPT)`"""
    if a.action not in ('show', 'list'):
        raise Fail('usage', 'run executes scripts as you, through the installed frostline command, never as the service account or root',
                   next='frostline help run')
    if a.action == 'list':
        rows = _readable_runs(a.limit, a.all)
        return {'ok': True, 'runs': rows, 'count': len(rows), 'next': 'frostline run show NAME'}
    FRU, d, how, s = _run_arg(a.name)
    v = kit_version()
    import frostline_report as FR
    secrets = FR.gather_secrets(CFG, d)
    return FRU.show(d, s, how, {'release': v.get('release'), 'kit_content': v.get('kit_content')},
                    'installed' if INSTALLED else 'lab', str(Path(__file__).resolve()), device=(s or {}).get('device') or DEVICE,
                    alive=supervisor_alive(s) if s else None,
                    scrub=lambda b: FR.scrub_bytes(b, secrets, redact_ip_email=False))


def cmd_read_run(a):
    """Authorize an MCP continuation without loading any log text."""
    _, run, _, s = _run_arg(a.run)
    if a.session != (s or {}).get('id'):
        raise Fail('permission', 'The log source session changed.')
    return {'ok': True}


def _log_source(run, session):
    return {'run': Path(run).name, 'session': (session or {}).get('id')} if run else None


def _logs_of_run(a):
    """Read the selected run's logs through the same grant check as live logs."""
    import frostline_report as FR
    FRU, d, _, s = _run_arg(a.run or 'last')
    source = 'launcher' if a.launcher else 'app-stdout' if a.app_stdout else 'native'
    if a.js:
        raise Fail('usage', 'the JS console lives on the running device: frostline logs --js (without --run)',
                   next='frostline logs --run %s --native   (the app process stderr of that run)' % d.name)
    try:
        drop = (lambda l: bool(RUNTIME_LINE.match(l))) if not a.grep and not a.all else None
        out = FRU.logs(d, s, source, a.service, a.tail, a.grep, FR.gather_secrets(CFG, d), FR.scrub_bytes, drop, head=getattr(a, 'head', None))
    except LookupError as e:
        raise Fail('not-found', e.args[0], next=e.args[1], **e.args[2])
    return dict(out, read_source=_log_source(d, s))


def cmd_logs(a):
    return LOGS.logs(a, CommandHost(globals(), entry_file=__file__))


# L4-0170: rows carry RCTLogLevel numbers (rctlog) or nothing (older exception rows); `logs` names the level so an agent can
# filter on 'error'. Exceptions are errors (fatal ones 'fatal'); an HTTP failure is a warning.
JS_LEVELS = {0: 'trace', 1: 'info', 2: 'warn', 3: 'error', 4: 'fatal'}
JS_KIND_LEVEL = {'js-error': 3, 'js-exception': 3, 'soft-exception': 3, 'http-failure': 2}
def js_log_line(r, secrets=()):
    """One js log row for `frostline logs`: named level, redacted message, and for exceptions the error name and the first JS
    stack frames as 'method (file:line:column)'."""
    level = r.get('level')
    if not isinstance(level, int):
        level = JS_KIND_LEVEL.get(r.get('kind'))
    if r.get('fatal') and r.get('kind') in ('js-error', 'js-exception'):
        level = 4
    out = {'t': r.get('t'), 'level': JS_LEVELS.get(level, level), 'kind': r.get('kind'),
           'message': js_redact((r.get('message') or '')[:2000])}
    if out['kind'] == 'http-failure' and (url := js_http_endpoint(r.get('url'), secrets)):
        out['url'] = url
        method = r.get('method')
        if isinstance(method, str) and re.fullmatch(r'[A-Z]{1,16}', method):
            out['method'] = method
    if r.get('name'):
        out['name'] = r['name']
    frames = r.get('stack')
    if isinstance(frames, list) and frames:
        out['stack'] = ['%s (%s:%s:%s)' % (f.get('methodName') or '?', js_redact(str(f.get('file') or '?')).rsplit('?', 1)[0][-120:],
                                           f.get('lineNumber', '?'), f.get('column', '?'))
                        for f in frames[:12] if isinstance(f, dict)]
    if r.get('component_stack'):
        out['component_stack'] = js_redact(r['component_stack'])[:600]
    return out


LOG_WINDOW = 1 << 20      # logs without --tail or --cursor: the last 1 MiB (the old view; now reported as truncated)
LOG_TAIL_MAX = 256 << 20  # logs --tail: read back at most this much


def read_log_window(path, size, cursor):
    """The old view: from cursor (max 8 MiB), or the last LOG_WINDOW bytes starting at a line boundary. -> (lines, start, end)"""
    start = cursor if cursor is not None else max(0, size - LOG_WINDOW)
    with open(path, 'rb') as f:
        f.seek(start)
        data = f.read(min(8 << 20, max(0, size - start)))
    end = start + len(data)
    if cursor is None and start > 0:
        cut = data.find(b'\n') + 1
        data, start = data[cut:], start + cut
    lines = data.decode('utf-8', 'replace').splitlines()
    if data and not data.endswith(b'\n'):
        end -= len(data) - (data.rfind(b'\n') + 1)
        lines = lines[:-1]
    return lines, start, end


def read_log_tail(path, size, want, keep=None, block=1 << 20, cap=None):
    """L4-0141: the last `want` complete lines that keep() accepts (every line without keep), read backwards in blocks, at
    most `cap` bytes (LOG_TAIL_MAX). A partial last line (still being written) is left for the next cursor.
    -> (lines, start, end, cut): start = offset of the earliest line examined, end = the cursor, cut = the cap stopped it
    before `want` lines were found and before the file's start."""
    cap = LOG_TAIL_MAX if cap is None else cap
    got = []
    with open(path, 'rb') as f:
        end, p = 0, size
        while p > 0:   # the cursor: just after the last newline
            n = min(block, p)
            p -= n
            f.seek(p)
            i = f.read(n).rfind(b'\n')
            if i >= 0:
                end = p + i + 1
                break
        pos, buf, start = end, b'', end
        while pos > 0 and len(got) < want and end - pos < cap:
            n = min(block, pos, cap - (end - pos))
            pos -= n
            f.seek(pos)
            buf = f.read(n) + buf
            if pos > 0:
                i = buf.find(b'\n')
                if i < 0:
                    continue   # no line starts inside what was read yet
                head, done = buf[:i + 1], buf[i + 1:]
            else:
                head, done = b'', buf
            off = pos + len(head) + len(done)
            for raw in reversed(done.split(b'\n')[:-1]):   # done ends with a newline: drop the empty last piece
                off -= len(raw) + 1
                start = off
                l = raw.decode('utf-8', 'replace')
                if keep is None or keep(l):
                    got.append(l)
                    if len(got) >= want:
                        break
            buf = head
    got.reverse()
    return got, start, end, len(got) < want and start > 0


def name_tabs(nodes, s=None):
    """canon4.11 H13: synthetic tab-slot labels come from the app fixture (the lab harness), none for generic apps."""
    f = fixture(s)
    return f.name_tabs(nodes) if f else nodes


def system_alert(s):
    """lab 2 C47's state file: the system alert DisplayHost draws above the app (permission prompts: notifications, camera, ...)
    while it waits for a tap; None when no alert is up"""
    try:
        d = json.loads((frames(s) / 'frostline-system-alert.json').read_text())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return d if d.get('state') == 'visible' else None   # system_alert.m: visible | answered | cancelled


HOSTED_TREE_TIMEOUT_S = 4.0


def hosted_cmd(s, pid, verb, argument='', timeout=HOSTED_TREE_TIMEOUT_S):
    """lab 2 C96: one text-channel command to hosted process <pid> (FrostlineHostedTree.dylib in a view-service job), or None"""
    fr = frames(s)
    base = 'frostline-hosted-%d-text' % pid
    with Flock(STATE / 'text.lock'):
        n = 1
        while any((fr / ('%s-%s-%d%s' % (base, k, n, x))).exists() for k, x in (('cmd', '.txt'), ('cmd', '.taken'), ('result', '.json'))):
            n += 1
        tmp = fr / ('.%s-cmd-%d.tmp' % (base, n))
        tmp.write_text(verb + '\n' + str(argument))
        os.rename(tmp, fr / ('%s-cmd-%d.txt' % (base, n)))
    result = fr / ('%s-result-%d.json' % (base, n))
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return json.loads(result.read_text())
        except (OSError, ValueError):
            time.sleep(0.01)
    # left in place: the process claims its commands strictly in order, so removing an unclaimed one would stall its channel
    # for good (it answers this one late, to nobody)
    return None


def hosted_trees(s, all_nodes=False, extra='', only_pid=None):
    """lab 2 C96 (W4-16): the trees of the hosted view-service processes that show something now. A sheet a view service draws
    above the app (iOS's "Save Password?" from SafariViewService, share sheets, hosted pickers, view-service alerts, extensions
    DisplayHost launched) is that process's window, not the app's, so it was missing from ui-tree and tap-label could not answer
    it (flows used tap_hosted at fixed points). Each hosted process with FrostlineHostedTree.dylib announces itself with
    /frames/frostline-hosted-<pid>.ready and answers the same `tree` verb; it reports only windows of a foreground scene.
    MEASURED lab 2 t25: a hosted scene's windows are screen-sized (0,0,402,874), so its frames are display points as they are,
    and DisplayHost's hit test routes a tap at them to that process (C69). FROSTLINE_HOSTED_TREE=0 = off."""
    if os.environ.get('FROSTLINE_HOSTED_TREE', '1') == '0':
        return []
    jobs = []
    for rd in sorted(frames(s).glob('frostline-hosted-*.ready')):
        try:
            pid = int(rd.name[len('frostline-hosted-'):-len('.ready')])
            if only_pid is not None and pid != only_pid:
                continue
            os.kill(pid, 0)
        except (ValueError, ProcessLookupError):
            continue
        except PermissionError:
            pass
        try:
            proc = Path(rd.read_text(errors='replace').strip()).name or 'pid-%d' % pid
        except OSError:
            continue
        jobs.append((pid, proc))
    # lab 2 C99: every hosted process is asked at once (the read costs the slowest one, not the sum of all)
    arg = ('all' if all_nodes else '') + extra
    if len(jobs) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as ex:
            answers = list(ex.map(lambda j: hosted_cmd(s, j[0], 'tree', arg), jobs))
    else:
        answers = [hosted_cmd(s, j[0], 'tree', arg) for j in jobs]
    out = []
    for (pid, proc), r in zip(jobs, answers):
        if r and r.get('status') == 'ok' and r.get('nodes'):
            out.append({'pid': pid, 'process': proc, 'nodes': r['nodes'], 'windows': r.get('windows'), 'run_ms': r.get('run_ms')})
    return out


def hosted_occlusion(s, r):
    """lab 2 t61 C169: a hosted node the app covers is not visible. A view service draws through a remote view in the app's own
    hierarchy, and the app can put its own content above it (MEASURED t61 ShapeScript: the app's menu alert over the hosted document
    browser; the browser's "Search" and "Create Document" were listed visible and topmost, so tap-label would tap the alert's backdrop).
    The app hit-tests each visible hosted node's centre (verb hitremote): where its topmost window answers app content, the node gets
    vis false and occluded 'app'. An app that shows no remote view (a sheet another process presents) leaves the nodes as they are,
    and so does an app observer without the verb. FROSTLINE_HOSTED_OCCLUSION=0 = off."""
    if os.environ.get('FROSTLINE_HOSTED_OCCLUSION', '1') == '0':
        return
    hn = [n for n in r.get('nodes', []) if n.get('synthetic') == 'hosted' and n.get('vis') and n.get('c')]
    if not hn:
        return
    pts = sorted({(round(float(n['c'][0]), 1), round(float(n['c'][1]), 1)) for n in hn})[:400]
    o = scene_orientation(s)
    # the app hit-tests in display points; hosted centres are display points too (C96), before nodes_to_interface (C119)
    try:
        a = text_cmd(s, 'hitremote', ';'.join('%g,%g' % p for p in pts), timeout=4.0)
    except Exception as e:   # never fails a tree read
        r['hosted_occlusion'] = {'error': repr(e)[:120]}
        return
    if not isinstance(a, dict) or a.get('status') != 'ok' or len(a.get('answers') or []) != len(pts):
        r['hosted_occlusion'] = {'skipped': 'no answer', 'status': (a or {}).get('status') if isinstance(a, dict) else None}
        return
    if not a.get('remote_views'):
        r['hosted_occlusion'] = {'skipped': 'the app shows no remote view'}
        return
    ans = dict(zip(pts, a['answers']))
    hidden = 0
    for n in hn:
        if ans.get((round(float(n['c'][0]), 1), round(float(n['c'][1]), 1))) == 0:
            n['vis'] = False
            n['occluded'] = 'app'
            hidden += 1
    r['hosted_occlusion'] = {'checked': len(hn), 'occluded': hidden, 'remote_views': a.get('remote_views'), 'orientation': o}


def place_hosted(s, r, trees):
    """lab 2 t116: a remote view controller's window (a custom keyboard extension's _UIHostedWindow) is the size of the app's
    _UIRemoteView and starts at (0,0) in its own process, so its hosted tree lists nodes relative to that window (MEASURED t116,
    Scribe: key "H" listed at y=127, drawn at y=658). The app answers where each remote layer host sits (verb remotehosts: context
    id, frame in display points); a hosted window that is smaller than the display and whose context the app hosts gets its nodes
    moved by that host's origin. Screen-sized scene windows (sheets, the document picker) are left as they are. An app observer
    without the verb leaves every node as before. FROSTLINE_HOSTED_PLACE=0 = off."""
    if os.environ.get('FROSTLINE_HOSTED_PLACE', '1') == '0':
        return
    dw = max([float(w['f'][2]) for w in r.get('windows') or [] if len(w.get('f') or []) == 4] or [0])
    dh = max([float(w['f'][3]) for w in r.get('windows') or [] if len(w.get('f') or []) == 4] or [0])
    small = [(h['pid'], k, int(w['ctx']), w['f']) for h in trees for k, w in enumerate(h.get('windows') or [])
             if w.get('ctx') and len(w.get('f') or []) == 4 and (float(w['f'][2]) < dw - 0.5 or float(w['f'][3]) < dh - 0.5)]
    if not small:
        return
    try:
        a = text_cmd(s, 'remotehosts', '', timeout=4.0)
    except Exception as e:   # never fails a tree read
        r['hosted_placed'] = {'error': repr(e)[:120]}
        return
    if not isinstance(a, dict) or a.get('status') != 'ok':
        r['hosted_placed'] = {'skipped': 'no answer'}
        return
    hosts = {int(x['ctx']): x['f'] for x in a.get('hosts') or [] if x.get('ctx') and len(x.get('f') or []) == 4}
    moves, placed = {}, []
    for pid, k, ctx, f in small:
        if ctx in hosts:
            dx, dy = float(hosts[ctx][0]) - float(f[0]), float(hosts[ctx][1]) - float(f[1])
            moves[(pid, k)] = (dx, dy)
            placed.append({'pid': pid, 'window': k, 'ctx': ctx, 'dx': round(dx, 2), 'dy': round(dy, 2)})
    for n in r.get('nodes', []):
        m = moves.get((n.get('pid'), n.get('wi'))) if n.get('synthetic') == 'hosted' else None
        if not m:
            continue
        if len(n.get('f') or []) == 4:
            n['f'] = [round(float(n['f'][0]) + m[0], 2), round(float(n['f'][1]) + m[1], 2), n['f'][2], n['f'][3]]
        if len(n.get('c') or []) == 2:
            n['c'] = [round(float(n['c'][0]) + m[0], 2), round(float(n['c'][1]) + m[1], 2)]
    r['hosted_placed'] = placed or {'unmatched': len(small)}


def hit_annotate(s, nodes, cands):
    """lab 2 t115: XCUITest's isHittable for the nodes a selector may tap (the observer's verb hitnodes on the latest tree read):
    sets hit (true/false), hit_by (the node that receives a touch at c, when not this one) or hit_by_cls on CANDS. A full pass on
    every read cost 26-30 ms of Ice Cubes' 105-135 ms tree read (MEASURED t115), so reads skip it and `ui-tree --hit` asks for
    all. Hosted (view service) nodes and an observer without the verb are left as they are (absent = unknown, never a guess)."""
    idx = sorted({n['i'] for n in cands if isinstance(n.get('i'), int) and n.get('vis') and n.get('c') and not n.get('synthetic')
                  and 'hit' not in n})[:64]
    if not idx:
        return
    try:
        r = text_cmd(s, 'hitnodes', ','.join(str(i) for i in idx), timeout=4.0)
    except Exception:   # never fails a selector
        return
    if not isinstance(r, dict) or r.get('status') != 'ok':
        return
    got = r.get('hits') or {}
    for n in cands:
        h = got.get(str(n.get('i')))
        if isinstance(h, dict):
            n.update({k: h[k] for k in ('hit', 'hit_by', 'hit_by_cls') if k in h})


def get_tree(s, all_nodes=False, extra='', forget=False):
    r = None
    if not forget and extra in ('', ' hit'):
        r = _control_socket_call(s, 'tree', all_nodes=bool(all_nodes), hit=bool(extra))
    if r is None:
        r = text_cmd(s, 'tree', ('all' if all_nodes else '') + extra, forget=forget)
    if r.get('status') != 'ok':
        raise Fail('device-failed', 'observer tree failed: the observer answered %s' % r.get('status'), next='frostline status   (is the app still up?), then repeat', observer=r)
    name_tabs(r.get('nodes', []), s)   # the fixture's synthetic tab-slot names (none for generic apps)
    # lab 2 C96 (W4-16): hosted sheets above the app, as nodes after the app's (topmost), each with its process and pid
    trees = hosted_trees(s, all_nodes, extra)
    for h in trees:
        nodes = r.setdefault('nodes', [])
        base = len(nodes)
        for n in h['nodes']:
            m = dict(n)
            m['hi'] = int(n.get('i', 0))   # lab 2 C99: the node's index in its own process's tree (field_values keys)
            m['i'] = base + int(n.get('i', 0))
            m['p'] = -1 if int(n.get('p', -1)) < 0 else base + int(n['p'])
            m.update({'synthetic': 'hosted', 'process': h['process'], 'pid': h['pid']})
            nodes.append(m)
        r.setdefault('hosted', []).append({'process': h['process'], 'pid': h['pid'], 'nodes': len(h['nodes']), 'run_ms': h.get('run_ms')})
    if r.get('hosted'):
        place_hosted(s, r, trees)   # lab 2 t116: before the occlusion check, which hit-tests display points
        hosted_occlusion(s, r)   # lab 2 t61 C169
    # canon4.20: a system alert is modal and drawn by DisplayHost, outside the app's tree, so an agent could not see or answer it
    # (MEASURED r3 scoreboard: with C72's LaunchServices on the default route NetNewsWire, Bluesky and Kickstarter ask for
    # notifications; the prompt covered the app and every flow step tapped beneath it). Its title, message and buttons are added
    # as the topmost nodes (cls FrostlineSystemAlert, synthetic system-alert); tap-label "Allow" answers it like a user.
    al = system_alert(s)
    if al:
        nodes = r.setdefault('nodes', [])
        r['system_alert'] = {k: al.get(k) for k in ('title', 'message', 'serial')}
        r['system_alert']['buttons'] = [b.get('title') for b in al.get('buttons') or []]
        # lab 2 t117: the title is the alert element (its frame the platter, as XCUITest's Alert), the message its own text
        for name, frame, button in [(al.get('title'), al.get('platter'), False), (al.get('message'), al.get('message_frame'), False)] + \
                [(b.get('title'), b.get('frame'), True) for b in al.get('buttons') or []]:
            if not name:
                continue
            f = [float(x) for x in frame] if frame and len(frame) == 4 else [51.0, 330.0, 300.0, 60.0]
            nodes.append({'i': len(nodes), 'p': -1, 'd': 0, 'cls': 'FrostlineSystemAlert', 'synthetic': 'system-alert',
                          'label': name, 'f': f, 'c': [f[0] + f[2] / 2, f[1] + f[3] / 2], 'vis': True, 'button': button})
    return r


# --------------------------------------------------------------------------------------- expectations (lab 5 r5)
# A drive that assumes ("tap, sleep 5, carry on") records a whole take of nothing when the assumption is wrong (lab 3 ft2: a
# search result came later than the fixed wait; the drive carried on). A step now says what it expects and the run stops
# there, with a name, a screenshot and the tree:
#   frostline tap-label "Search" --expect-visible "Factory Town" --expect-timeout 20 --step search
#   frostline tap 64 230 --expect-change                 the screen must change after the tap
#   frostline back --expect-gone "Buy"                   the label must leave the screen
#   frostline expect --visible "24 events nearby" --timeout 30 --step feed-loaded      (after any other command)
# Timeouts are app time (frostline help time). A failed expectation exits 16 with error "expectation": step, expected,
# unmet, waited_app_ms, screenshot and tree (files in RUN/expect/), and what is on screen instead.
EVIDENCE_NAME = re.compile(r'[0-9]{6}-[A-Za-z0-9_.-]{1,40}\.(png|tree\.json)')   # what Expect._evidence writes
EXPECT_NAV_JACCARD = 0.6   # the same rule `back` uses for "another screen"


def _jaccard(a, b):
    return 1.0 if not (a or b) else len(a & b) / float(len(a | b))


# ------------------------------------------------------------------------------- settle and effect (lab 5 r6)
# Audit rows 2 and 4: agents put 1,648 fixed sleeps beside input verbs because a verb
# returned when the injector was done, not when the app had answered, and its `ok` said nothing about whether anything
# happened. Every input verb now waits for "changed, then still" and returns what it saw:
#   effect: {screen_changed, tree_changed, target_hittable, covered, note}, settled, settle_ms (app time), animating
# The screen is compared in tiles (TILE_COLS x TILE_ROWS below the status bar), so a spinner, a blinking caret or a
# looping banner does not keep a wait from ending: when the same small set of tiles (<= LOOP_SHARE of the screen) keeps
# changing and everything else has been still for the quiet time, the screen counts as settled and the moving rectangle
# is returned as `animating` (dogfood 1, item 12: wait-stable timed out on spinners 4 of 4). All times are app time.
TILE_COLS, TILE_ROWS = 6, 12
SETTLE_QUIET_S = 0.25      # nothing moved this long = still
SETTLE_NO_CHANGE_S = 0.7   # nothing changed this long after the action = it had no visible effect
SETTLE_MAX_S = 5.0         # give up waiting for still (settled: false); --settle-timeout
REGIONAL_SHARE = 0.5      # an unproven loop must stay in one rectangle no larger than half the content
LOOP_HOLD_S = 1.0          # ... and must have been the only thing moving this long
SETTLE_ACTIONS = ('tap', 'double-tap', 'swipe', 'hold', 'key', 'type', 'tap-label', 'back')
ROW_ACTIONS = SETTLE_ACTIONS + ('pinch', 'multitouch')


def action_rows_requested(a):
    if a.cmd not in ROW_ACTIONS:
        return False
    if (getattr(a, 'only', None) or isinstance(getattr(a, 'x', None), str)
            or getattr(a, 'ref', None) or getattr(a, 'between', None) or getattr(a, 'locate', None)
            or getattr(a, 'surprise_config', None)):
        return True
    if a.cmd == 'type':
        from frostline_look import is_ref
        return is_ref(getattr(a, 'into', None)) or (
            (getattr(a, 'text2', None) is not None or getattr(a, 'secret', False)) and is_ref(a.text))
    return False


def tile_hashes(raw, *, full_frame=False, clock_rect=None, size=None):
    """one small hash per screen tile of a display.rgba frame (None without a frame). Full-frame mode includes every pixel"""
    if not raw:
        return None
    sw, sh = size or screen_size(raw=raw)
    row_bytes = sw * 4
    mv = memoryview(raw)
    start_row = 0 if full_frame else STATUS_ROWS
    rows = sh - start_row
    th, tw = rows // TILE_ROWS, sw // TILE_COLS
    out = []
    for ty in range(TILE_ROWS):
        y0 = start_row + ty * th
        y1 = sh if ty == TILE_ROWS - 1 else y0 + th
        crcs = [0] * TILE_COLS
        for y in range(y0, y1, 1 if full_frame else 2):
            base = y * row_bytes
            for tx in range(TILE_COLS):
                x1 = sw if tx == TILE_COLS - 1 else (tx + 1) * tw
                x0 = tx * tw
                if clock_rect and clock_rect[1] <= y < clock_rect[3]:
                    left = min(x1, max(x0, clock_rect[0]))
                    right = min(x1, max(x0, clock_rect[2]))
                    crcs[tx] = zlib.crc32(mv[base + x0 * 4:base + left * 4], crcs[tx])
                    x0 = right
                crcs[tx] = zlib.crc32(mv[base + x0 * 4:base + x1 * 4], crcs[tx])
        out.extend(crcs)
    return out


def _tiles_rect(idx, start_row=STATUS_ROWS, size=None):
    """the bounding rectangle [x, y, w, h] (points) of a set of tile indexes"""
    sw, sh = size or (SCREEN_W, SCREEN_H)
    rows = sh - start_row
    th, tw = rows // TILE_ROWS, sw // TILE_COLS
    xs, ys = [i % TILE_COLS for i in idx], [i // TILE_COLS for i in idx]
    x0, y0 = min(xs) * tw, start_row + min(ys) * th
    x1 = sw if max(xs) == TILE_COLS - 1 else (max(xs) + 1) * tw
    y1 = sh if max(ys) == TILE_ROWS - 1 else start_row + (max(ys) + 1) * th
    return [x0, y0, x1 - x0, y1 - y0]


class ScreenWatch:
    """watch the screen until it has changed and is still again (or only a small loop keeps moving). Pure bookkeeping over
    (time, tiles) samples, so tests drive it with a fake frame source and clock."""

    def __init__(self, base, quiet_s=SETTLE_QUIET_S, loops=True, watch=None, loop_share=LOOP_SHARE, early_regions=False, start_row=STATUS_ROWS, size=None):
        # watch: the tile indexes that count (None: all). lab 5 r9: wait-stable --region / --ignore
        self.base, self.quiet, self.loops, self.watch, self.share = base, quiet_s, loops, watch, loop_share
        self.early_regions = early_regions
        self.start_row = start_row
        self.size = size
        self.motion_times = collections.deque()
        self.last, self.changed_at, self.t0 = base, {}, None
        self.changed, self.changes, self.loop_set = False, 0, None
        self.seen, self.gaps, self.key, self.t = {}, [], None, 0.0

    def moving(self, window_s=1.0):
        """lab 5 r9: what moved in the last WINDOW_S app seconds: {'tiles': [...], 'pct': share of the watched screen}"""
        tiles = sorted(i for i, at in self.changed_at.items() if self.t - at < window_s)
        total = len(self.watch) if self.watch is not None else len(self.last or ())
        return {'tiles': tiles, 'pct': round(100.0 * len(tiles) / total, 1) if total else 0.0}

    def loop_ms(self):
        """the period, in app ms, when the same frames keep coming back (a looping animation), else None"""
        g = sorted(self.gaps)
        if len(g) < 4 or g[(3 * len(g)) // 4] > 1.3 * g[len(g) // 4] + 0.06:
            return None
        return round(g[len(g) // 2] * 1000)

    def regional(self, t):
        if not self.loops or not self.early_regions or t - self.t0 < LOOP_HOLD_S or not self.motion_times:
            return None
        if t - self.motion_times[-1] >= SETTLE_QUIET_S:
            return None
        loop_ms = self.loop_ms()
        if len(self.motion_times) < 3 and not loop_ms:
            return None
        motion = self.moving()
        if not motion['tiles']:
            return None
        rect = _tiles_rect(motion['tiles'], self.start_row, size=self.size)
        area = (set(range(len(self.last))) if self.watch is None else self.watch)
        covered = tiles_in(rect, self.start_row, size=self.size) & area
        if len(covered) <= REGIONAL_SHARE * len(area) or loop_ms:
            return {'still': bool(area - covered), 'animating': rect, 'regional': True, 'moving': motion, 'loop_ms': loop_ms}
        return None

    def feed(self, t, tiles):
        """one sample at app time t; returns None (keep watching) or {'still': True, 'animating': rect|None}"""
        if tiles is None:
            return None
        if self.t0 is None:
            self.t0 = t
        if self.last is None:
            self.last = self.base = tiles
        self.t = t
        moved = [i for i, (a, b) in enumerate(zip(self.last, tiles)) if a != b and (self.watch is None or i in self.watch)]
        key = hash(tuple(tiles) if self.watch is None else tuple(tiles[i] for i in sorted(self.watch)))
        if key != self.key:   # a frame seen before, after other frames: one turn of a loop
            if key in self.seen:
                self.gaps = (self.gaps + [t - self.seen[key]])[-64:]
            if len(self.seen) < 4096:
                self.seen[key] = t
            elif key in self.seen:
                self.seen[key] = t
            self.key = key
        if self.early_regions:
            while self.motion_times and t - self.motion_times[0] >= LOOP_HOLD_S:
                self.motion_times.popleft()
            if moved:
                self.motion_times.append(t)
        if moved:
            self.changes += 1
            for i in moved:
                self.changed_at[i] = t
        self.last = tiles
        if not self.changed and (moved if self.watch is not None else tiles != self.base):
            self.changed = True
        active = frozenset(i for i, at in self.changed_at.items() if t - at < self.quiet)
        if not active:
            return {'still': True, 'animating': None} if t - max(list(self.changed_at.values()) + [self.t0]) >= self.quiet else None
        regional = self.regional(t)
        if regional:
            return regional
        if not self.loops or len(active) > self.share * len(tiles):
            self.loop_set = None
            return None
        # a small region keeps moving: a loop once nothing outside it has moved for LOOP_HOLD_S (and the quiet time)
        region = (self.loop_set or frozenset()) | active
        if len(region) > self.share * len(tiles):
            region = active
        self.loop_set = region
        hold = max(self.quiet, LOOP_HOLD_S)
        outside = [at for i, at in self.changed_at.items() if i not in region]
        if t - max(outside + [self.t0]) >= hold:
            return {'still': True, 'animating': _tiles_rect(region, self.start_row, size=self.size)}
        return None


def tiles_in(rect, start_row=STATUS_ROWS, size=None):
    """the tile indexes a rectangle [x, y, w, h] (points) touches"""
    sw, sh = size or (SCREEN_W, SCREEN_H)
    x, y, w, h = rect
    rows = sh - start_row
    th, tw = rows // TILE_ROWS, sw // TILE_COLS
    out = set()
    for ty in range(TILE_ROWS):
        y0 = start_row + ty * th
        y1 = sh if ty == TILE_ROWS - 1 else y0 + th
        for tx in range(TILE_COLS):
            x0 = tx * tw
            x1 = sw if tx == TILE_COLS - 1 else x0 + tw
            if x < x1 and x + w > x0 and y < y1 and y + h > y0:
                out.add(ty * TILE_COLS + tx)
    return out


def watch_screen(s, quiet_s, limit_s, base=None, no_change_s=None, loops=True, poll=0.05, watch=None,
                 loop_share=LOOP_SHARE, early_regions=False, full_frame=False, verify=False, clock_rect=None):
    """block until the screen is still (see ScreenWatch). quiet_s / limit_s / no_change_s are app seconds. With
    no_change_s: return early when nothing at all changed in that time (an action with no visible effect). When it does
    not settle the result says what kept moving (`moving`: tiles and share, `loop_ms`)."""
    n = session_time_scale(s)
    if verify:
        full_frame = True
    sz = screen_size(s)
    w = ScreenWatch(base, quiet_s, loops, watch, loop_share, early_regions, 0 if full_frame else STATUS_ROWS, size=sz)
    clock = time.monotonic if full_frame else time.time
    t0 = clock()
    pending_at = pending_since = None
    prev_changes = w.changes
    while True:
        t = (clock() - t0) / n
        raw = frame_bytes(s)
        if full_frame and raw is None:
            # A gap cannot count toward a continuous hold.
            w.t0 = None
            w.changed_at.clear()
        pending_now = False
        if verify:
            pending_now = animation_pending(s)
            if pending_now:
                pending_at = t
                if pending_since is None:
                    pending_since = t
            else:
                pending_since = None
            tiles = tile_hashes(raw, full_frame=True, clock_rect=clock_rect, size=sz)
        else:
            tiles = tile_hashes(raw, full_frame=full_frame, size=sz)
        r = w.feed(t, tiles)
        if w.changes != prev_changes:
            prev_changes = w.changes
            pending_since = t if pending_now else None
        # Only a proven repeating/looping animation (blinking caret, spinner with loop_ms) bypasses animation-pending=1.
        # Non-repeating pending transitions (one-shots with pauses, delayed starts, or non-repeating small regions) stay
        # unsettled until animation-pending clears for quiet_s or the wait budget runs out.
        repeating = bool(r is not None and r['animating'] and (r.get('loop_ms') or w.loop_ms()))
        anim_ok = (pending_at is None or t - pending_at >= quiet_s or repeating)
        if (r and (not verify or t < limit_s) and anim_ok
                and (w.changed or no_change_s is None or t >= no_change_s)):
            result = {'settled': r['still'], 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                      'wall_ms': round(t * 1000 * n), 'animating': r['animating']}
            if r['animating']:
                result.update(moving=r.get('moving') or w.moving(), loop_ms=r.get('loop_ms') or w.loop_ms())
                if r.get('regional'):
                    result['regional'] = True
            return result
        if t >= limit_s:
            moving = w.moving()
            rect = _tiles_rect(moving['tiles'], start_row=0, size=sz) if full_frame and moving['tiles'] else None
            return {'settled': False, 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                    'wall_ms': round(t * 1000 * n), 'animating': rect, 'moving': moving, 'loop_ms': w.loop_ms()}
        time.sleep(min(poll, (limit_s - t) * n) if full_frame else poll)


def action_target(out, orientation, size=None):
    tap = out.get('tap') or (out.get('target') or {}).get('tap')
    if tap:
        return tap   # label, OCR and back targets use display coordinates
    point = out.get('to') or out.get('at')
    if point is None and out.get('x') is not None and out.get('y') is not None:
        point = (out['x'], out['y'])
    return to_display(orientation, *point, size=size) if isinstance(point, (list, tuple)) and len(point) == 2 else None


def _point_target(nodes, x, y):
    """what is under an interface point in a ui-tree: (the innermost visible named or tappable node there, covered?)"""
    best = None
    for nd in nodes:
        f = nd.get('f')
        if not nd.get('vis') or not f or len(f) < 4:
            continue
        if not (f[0] <= x < f[0] + f[2] and f[1] <= y < f[1] + f[3]):
            continue
        if not (nd.get('button') or nd.get('label') or nd.get('text')):
            continue
        if best is None or f[2] * f[3] <= best['f'][2] * best['f'][3]:
            best = nd
    if best is None:
        return None, None
    return best, (best.get('hit') is False)


def animation_pending(s):
    try:
        return (frames(s) / 'animation-pending').read_bytes() == b'1\n'
    except OSError:
        return False


def settle_clock(nodes):
    for node in nodes:
        label, rect = node.get('label') or '', node.get('f') or ()
        if (len(rect) == 4 and 0 <= rect[1] < rect[1] + rect[3] <= 54 and rect[2] < 85
                and re.fullmatch(r'\d{1,2}:\d{2}(?:\s*[AP]M)?', label, re.IGNORECASE)):
            x, y, w, h = rect
            return math.floor(x), math.floor(y), math.ceil(x + w), math.ceil(y + h)
    return None


class Settle:
    """armed before an input verb, finished after it: waits for the screen and says what the action did"""

    def __init__(self, s, a):
        self.s, self.a, self.cmd = s, a, a.cmd
        self.rows_requested = action_rows_requested(a)
        self.only = getattr(a, 'only', None)
        self.n = session_time_scale(s)
        self.limit = dur(getattr(a, 'settle_timeout', None) or SETTLE_MAX_S, '--settle-timeout', 's', n=self.n)
        self.base = self.sig = None
        self.nodes = []
        self.after_nodes = []
        self.orientation = 1
        self.verify = getattr(a, 'verify_settle', False)
        self.clock_rect = None
        self.surprise_config = getattr(a, 'surprise_config', None)
        self.before_complete = self.after_complete = False

    def tiles(self):
        raw = frame_bytes(self.s)
        return tile_hashes(raw, full_frame=self.verify, clock_rect=self.clock_rect, size=screen_size(self.s))

    def tree(self):
        orientation = scene_orientation(self.s)
        observed = get_tree(self.s)
        self.after_complete = not observed.get('truncated')
        return orientation, nodes_to_interface(orientation, observed.get('nodes', []), size=screen_size(self.s))

    @classmethod
    def from_args(cls, a):
        if getattr(a, 'no_wait', False) or os.environ.get('FROSTLINE_NO_WAIT') == '1':
            return None
        if a.cmd not in SETTLE_ACTIONS and not action_rows_requested(a):
            return None
        if a.cmd == 'tap' and getattr(a, 'text', None) is None and getattr(a, 'locate', None) is None and not isinstance(a.x, str) and (a.x is None or a.y is None):
            return None   # the verb's own usage error
        try:
            return cls(live_session(), a).arm()
        except Fail:
            return None   # no session etc.: the verb says so itself

    def arm(self):
        sz = screen_size(self.s)
        try:
            self.orientation = scene_orientation(self.s)
            observed = get_tree(self.s)
            self.before_complete = not observed.get('truncated')
            nodes = observed.get('nodes', [])
            if self.verify:
                self.clock_rect = settle_clock(nodes)
            self.nodes = nodes_to_interface(self.orientation, nodes, size=sz)
            self.sig = _tree_signature(self.nodes)
        except Fail:
            self.nodes, self.sig = [], None
        self.base = self.tiles()
        return self

    def verified_wait(self):
        start = time.monotonic()

        def available():
            return max(0, self.limit - (time.monotonic() - start) / self.n)

        watch = {'verify': True, 'clock_rect': self.clock_rect}
        w = watch_screen(self.s, SETTLE_QUIET_S, available(), base=self.base, no_change_s=SETTLE_NO_CHANGE_S, **watch)
        observed = None
        try:
            observed = self.tree()
            if self.sig is None or not available():
                w['settled'] = False
            if w['settled'] and self.sig != _tree_signature(observed[1]):
                remaining = available()
                if remaining >= SETTLE_QUIET_S:
                    repeat = watch_screen(self.s, SETTLE_QUIET_S, remaining, base=self.tiles(), **watch)
                    final = self.tree()
                    w.update(settled=bool(repeat['settled'] and available() and _tree_signature(observed[1]) == _tree_signature(final[1])),
                             changed=w['changed'] or repeat['changed'], animating=repeat['animating'])
                    observed = final
                else:
                    w['settled'] = False
        except Fail:
            w['settled'] = False
        elapsed = time.monotonic() - start
        w.update(app_ms=round(elapsed * 1000 / self.n), wall_ms=round(elapsed * 1000))
        return w, observed

    def finish(self, out):
        """the verb's result plus effect / settled / settle_ms; never raises (the action already happened)"""
        if not isinstance(out, dict) or out.get('ok') is False:
            return out
        sz = screen_size(self.s)
        observed = None
        if self.verify:
            w, observed = self.verified_wait()
        else:
            w = watch_screen(self.s, SETTLE_QUIET_S, self.limit, base=self.base, no_change_s=SETTLE_NO_CHANGE_S)
        moving = w['animating']
        screen_changed = w['changed']
        if moving and self.base is not None:
            after_tiles = self.tiles()
            if after_tiles is not None:
                ignored = tiles_in(moving, start_row=0 if self.verify else STATUS_ROWS, size=sz)
                screen_changed = any(a != b for i, (a, b) in enumerate(zip(self.base, after_tiles)) if i not in ignored)
        motion = rect_to_interface(self.orientation, moving, size=sz)
        effect = {'screen_changed': screen_changed, 'tree_changed': None, 'navigated': None,
                  'target_hittable': None, 'covered': None}
        settled_changes = settled_rows = settled_gen = settled_rows_total = surprise = None
        pinned = False
        ao = after_rows = None
        try:
            ao, after = observed if observed is not None else self.tree()
            self.after_nodes = after
            if self.sig is not None:
                effect['tree_changed'] = _tree_signature(after) != self.sig
                effect['navigated'] = bool(nav_changed(self.nodes, after, motion, min_label_changes=2))
            if self.rows_requested:
                import frostline_look as LK
                settled_gen = next_rows_generation(_rows_doc(self.s))
                settled_changes, after_rows, settled_rows, settled_rows_total = LK.settled_diff(
                    self.nodes, after, *interface_size(ao, size=sz), gen=settled_gen, only=self.only)
                if self.s.get('run') and Path(self.s['run']).is_dir():
                    pinned = _save_rows(self.s, after_rows, settled_gen, scope=self.only or 'settled', active=True)
        except Fail:
            pass
        pt = out.get('tap') if isinstance(out.get('tap'), (list, tuple)) else (
            [out['x'], out['y']] if out.get('x') is not None and out.get('y') is not None else out.get('at'))
        if pt and self.cmd == 'tap-label':
            pt = to_interface(self.orientation, *pt, size=sz)
        if pt and (out.get('target_animating') or point_in_rect(pt, motion)):
            effect['target_animating'] = True
        if pt and self.nodes:
            nd, covered = _point_target(self.nodes, pt[0], pt[1])
            effect['target_hittable'] = bool(nd is not None and not covered)
            effect['covered'] = covered
            if nd is not None:
                effect['target'] = nd.get('label') or nd.get('text') or nd.get('cls')
        if self.cmd == 'tap-label':
            receiver = out.get('occluded_receiver')
            if receiver:
                effect.update(target=receiver.get('label') or receiver['cls'], covered=True, target_hittable=False)
            elif out.get('label'):
                effect['target'] = out['label']
                if out.get('selected_hittable'):
                    effect.update(covered=False, target_hittable=True)
        if screen_changed is False and self.base is not None and w['settled'] and effect['tree_changed'] is True:
            run = Path(self.s.get('run') or 'last').name
            effect.update(screen_may_be_stale=True, note='Screen may be stale. The tree changed while the pixels stayed the same.',
                          check="frostline logs --run %s --native --grep 'frostline-host-request throttled'" % shlex.quote(run))
        none = not screen_changed and not effect['tree_changed']
        if none:
            if self.cmd == 'swipe':
                effect['note'] = ('no movement recognised: the screen did not change. A drag that starts slowly is read as a '
                                  'long press' + ('' if out.get('kick') else ' (this one was sent without the start kick)'))
            elif effect['covered']:
                effect['note'] = 'no effect: another view covers the target'
            elif pt and effect['target_hittable'] is False:
                effect['note'] = 'no effect: nothing tappable is at that point'
            else:
                effect['note'] = 'no effect: neither the screen nor the tree changed'
        submit = out.get('submit')
        submit_bad = submit is False or (isinstance(submit, dict) and (
            submit.get('ok') is False or bool(submit.get('error')) or bool(submit.get('note'))))
        type_degraded = bool(out.get('warning')) or (isinstance(out.get('check'), str) and out['check'].startswith('unverified'))
        if (pinned and self.surprise_config and w['settled'] and not w['animating'] and self.before_complete and self.after_complete
                and not getattr(self.a, 'secret', False) and not none and not effect.get('covered')
                and effect.get('target_hittable') is not False and not effect.get('screen_may_be_stale')
                and not effect.get('note') and not submit_bad and not type_degraded and ao is not None and after_rows is not None):
            surprise = self.surprise(out, ao, after_rows, settled_changes)
        out = dict(out, effect=effect, settled=w['settled'], settle_ms=w['app_ms'])
        if settled_gen is not None:
            out['gen'] = settled_gen
        if surprise is not None:
            out['_surprise'] = surprise
        if settled_changes:
            out['changes'] = settled_changes
        if settled_rows:
            out['rows'] = settled_rows
            if settled_rows_total and settled_rows_total > len(settled_rows):
                out['rows_total'] = settled_rows_total
        if self.n > 1:
            out['settle_wall_ms'] = w['wall_ms']
        if w['animating']:
            out['animating'] = w['animating']   # a region that keeps moving (spinner, caret): the rest is still
        if not w['settled']:
            out['settle_note'] = 'still changing after %g app s (an animation or a load): wait-for LABEL, or --settle-timeout' % self.limit
        if none and getattr(self.a, 'strict', False):
            raise Fail('no-effect', effect['note'], effect=effect, settle_ms=w['app_ms'],
                       **{k: out[k] for k in ('x', 'y', 'tap', 'label', 'from', 'to') if k in out})
        return out


    def surprise(self, out, orientation, after, changes):
        import frostline_look as LK
        import frostline_surprise as S

        config = self.surprise_config
        before = LK.rows_of(self.nodes, *interface_size(self.orientation))
        full_after = LK.rows_of(self.after_nodes, *interface_size(orientation))
        if orientation != self.orientation or max(len(before), len(full_after)) >= LK.MAX_ROWS:
            return None
        app = self.s.get('app') or {}
        if not app.get('bundle_id') or not app.get('receipt_sha256'):
            return None
        pixels = None
        if config['visual']:
            raw, width, height = interface_frame(frame_bytes(self.s), orientation)
            pixels = S.pixels_digest(raw, width, height, config['masks'])
        action = {k: out[k] for k in ('x', 'y', 'tap', 'at', 'to', 'from', 'label', 'key', 'name',
                                    'text', 'events', 'fingers', 'scale', 'hold_ms') if k in out}
        return S.observe(before, after, changes, config, S.tree_digest(before, config['masks']),
                         [self.cmd, action], [DEVICE, app['bundle_id'], app['receipt_sha256'], self.n, self.only], pixels,
                         full_after=full_after)


def surprise_config(value):
    try:
        config = json.loads(value)
        masks, keep = config['masks'], config['keep']
        if (not isinstance(config['visual'], bool) or not isinstance(masks, list) or not isinstance(keep, list)
                or len(masks) > 64 or any(not isinstance(rect, list) or len(rect) != 4
                                         or any(type(n) is not int or n < 0 for n in rect) for rect in masks)
                or len(keep) > 6 or any(not isinstance(label, str) or len(label) > 120 for label in keep)):
            raise ValueError
        return config
    except (TypeError, ValueError, KeyError) as error:
        raise argparse.ArgumentTypeError('invalid surprise configuration') from error


def add_settle_args(p, default):
    from frostline_look import ONLY_ROLES
    mode = 'on by default' if default else 'on when using a ref or --only'
    g = p.add_argument_group('waiting (%s: return when the screen has changed and is still again)' % mode)
    g.add_argument('--only', choices=tuple(ONLY_ROLES), help='return compact screen rows of the selected roles and what changed')
    g.add_argument('--no-wait', action='store_true', help='return as soon as the input is delivered (no effect, no settle_ms)')
    g.add_argument('--settle-timeout', type=dur_syntax, default=None,
                   help='app seconds to wait for the screen to be still (default %g); wall:S = host seconds' % SETTLE_MAX_S)
    g.add_argument('--surprise-key', help='acknowledge repeated results using this project baseline key')
    g.add_argument('--keep-target', action='append', help='keep a fresh pin for this exact label in acknowledgements')
    g.add_argument('--surprise-config', type=surprise_config, help=argparse.SUPPRESS)
    g.add_argument('--verify-settle', action='store_true', help='also watch the upper screen and recheck the tree and compositor before returning')
    g.add_argument('--strict', action='store_true', help='exit 18 (no-effect) when neither the screen nor the tree changed')


PIXEL_TOL, PIXEL_SHARE = 24, 50.0
_PIXEL_RE = re.compile(r'^\s*(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?),(\d+(?:\.\d+)?))?\s*(!?=)\s*#?([0-9a-fA-F]{6})'
                       r'(?:~(\d+))?(?:@(\d+(?:\.\d+)?)%?)?\s*$')


def pixel_spec(text, size=None):
    """lab 5 r7: a pixel condition, `X,Y=RRGGBB` (the point is that colour) or `X,Y,W,H=RRGGBB@P` (at least P % of the
    region is), in display points; `~T` = per-channel tolerance (default 24), `!=` = is NOT that colour / fewer than P %."""
    sw, sh = size or (SCREEN_W, SCREEN_H)
    m = _PIXEL_RE.match(str(text))
    if not m:
        raise Fail('usage', 'a pixel condition is X,Y=RRGGBB or X,Y,W,H=RRGGBB@SHARE (points; ~T tolerance, != for "not"): got %r' % text,
                   next='frostline expect --pixel 200,300=ff3b30   or   --pixel 0,400,402,200=ff3b30~40@2')
    x, y, w, h = (float(v) if v is not None else None for v in m.group(1, 2, 3, 4))
    region = w is not None
    if x >= sw or y >= sh or (region and (w < 1 or h < 1)):
        raise Fail('usage', 'pixel condition %r is off the %dx%d pt screen' % (text, sw, sh))
    return {'text': str(text).strip(), 'x': int(x), 'y': int(y), 'w': int(min(w, sw - int(x))) if region else 1,
            'h': int(min(h, sh - int(y))) if region else 1, 'region': region, 'want': m.group(5) == '=',
            'rgb': tuple(int(m.group(6)[i:i + 2], 16) for i in (0, 2, 4)), 'tol': int(m.group(7) or PIXEL_TOL),
            'share': float(m.group(8)) if m.group(8) is not None else (PIXEL_SHARE if region else 100.0)}


def pixel_look(raw, spec, size=None):
    """(holds, what was there) for one pixel condition on a display.rgba frame"""
    if not raw:
        return False, 'no frame'
    sw = size[0] if size else screen_size(raw=raw)[0]
    row_bytes = sw * 4
    r0, g0, b0 = spec['rgb']
    tol, hit, n = spec['tol'], 0, spec['w'] * spec['h']
    for yy in range(spec['y'], spec['y'] + spec['h']):
        row = raw[yy * row_bytes + spec['x'] * 4: yy * row_bytes + (spec['x'] + spec['w']) * 4]
        if spec['w'] == 1:
            hit += abs(row[0] - r0) <= tol and abs(row[1] - g0) <= tol and abs(row[2] - b0) <= tol
        else:
            rs, gs, bs = row[0::4], row[1::4], row[2::4]
            hit += sum(1 for i in range(len(rs)) if abs(rs[i] - r0) <= tol and abs(gs[i] - g0) <= tol and abs(bs[i] - b0) <= tol)
    share = 100.0 * hit / n
    is_colour = share >= spec['share'] and hit > 0
    if spec['region']:
        seen = '%.1f %% of the region is within %d of #%02x%02x%02x' % (share, tol, r0, g0, b0)
    else:
        o = spec['y'] * row_bytes + spec['x'] * 4
        seen = 'the pixel is #%02x%02x%02x' % (raw[o], raw[o + 1], raw[o + 2])
    return is_colour == spec['want'], seen


class Expect:
    def __init__(self, s, visible=(), gone=(), change=False, navigated=False, timeout=None, step=None, contains=False, pixel=()):
        self.size = screen_size(s)
        self.pixels = [pixel_spec(t, size=self.size) for t in (pixel or ())]
        self.s, self.visible, self.gone = s, list(visible or ()), list(gone or ())
        self.change, self.navigated, self.contains = bool(change), bool(navigated), bool(contains)
        self.n = session_time_scale(s)
        self.timeout = dur(EXPECT_TIMEOUT_S if timeout is None else timeout, 'expect timeout', 's', n=self.n)
        self.step = step or 'step'
        self.base_sha = None
        self.base_nodes = None
        self.ignore_motion = None
        self.busy = False

    @classmethod
    def from_args(cls, a, s=None):
        """the --expect-* options of an action command (None when it has none)"""
        vis, gone = getattr(a, 'expect_visible', None), getattr(a, 'expect_gone', None)
        change, nav = getattr(a, 'expect_change', False), getattr(a, 'expect_navigated', False)
        pix = getattr(a, 'expect_pixel', None)
        if not (vis or gone or change or nav or pix):
            return None
        return cls(s or live_session(), vis, gone, change, nav, getattr(a, 'expect_timeout', None), getattr(a, 'step', None),
                   getattr(a, 'expect_contains', False), pix)

    def wanted(self):
        return (['visible %r' % v for v in self.visible] + ['gone %r' % g for g in self.gone] +
                ['pixel %s' % p['text'] for p in self.pixels] +
                (['the screen changes'] if self.change else []) + (['another screen (navigated)'] if self.navigated else []))

    def arm(self):
        """before the action: what the screen is now"""
        if self.change:   # two looks 50 ms apart: a screen that is already moving makes "it changed" prove nothing
            first = content_sha(frame_bytes(self.s))
            time.sleep(0.05)
            self.base_sha = content_sha(frame_bytes(self.s))
            self.busy = first != self.base_sha
        if self.navigated:
            self.base_nodes = get_tree(self.s).get('nodes', [])
        return self

    def _unmet(self, nodes):
        out = []
        for v in self.visible:
            if not (match(nodes, v, self.contains) or (not self.contains and len(fold_label(v)) >= SUBSTRING_MIN and match(nodes, v, True))):
                out.append('visible %r' % v)
        for g in self.gone:
            if match(nodes, g, self.contains):
                out.append('gone %r' % g)
        if self.navigated and not nav_changed(self.base_nodes, nodes, self.ignore_motion, min_label_changes=2):
            out.append('another screen (navigated)')
        return out

    def check(self):
        """after the action: wait (app time) until everything expected holds; else Fail('expectation') with the evidence"""
        t0 = time.time()
        deadline = t0 + self.timeout * self.n
        need_tree = bool(self.visible or self.gone or self.navigated)
        changed, nodes, unmet, reads, seen = not self.change, [], [], 0, {}
        while True:
            if not changed:
                changed = content_sha(frame_bytes(self.s)) != self.base_sha
            unmet = []
            if need_tree:
                nodes = get_tree(self.s).get('nodes', [])
                reads += 1
                unmet = self._unmet(nodes)
            if self.pixels:
                raw = frame_bytes(self.s)
                for p in self.pixels:
                    holds, seen[p['text']] = pixel_look(raw, p, size=self.size)
                    if not holds:
                        unmet.append('pixel %s (%s)' % (p['text'], seen[p['text']]))
            if changed and not unmet:
                return dict({'met': self.wanted(), 'step': self.step, 'waited_app_ms': round((time.time() - t0) * 1000 / self.n),
                             'waited_wall_ms': round((time.time() - t0) * 1000)}, **({'pixels': seen} if seen else {}),
                            **({'note': 'the screen was already changing before the action, so "the screen changes" proves '
                                        'little here: wait-stable first, or expect a label'} if self.busy else {}))
            if time.time() >= deadline:
                break
            time.sleep(0.3 if need_tree else 0.05)
        unmet = unmet + ([] if changed else ['the screen changes'])
        ev = self._evidence(nodes if need_tree else None)
        raise Fail('expectation', 'step %r: expected %s within %g s of app time; not met: %s' % (
            self.step, ' and '.join(self.wanted()), self.timeout, ', '.join(unmet)),
            step=self.step, expected=self.wanted(), unmet=unmet, waited_app_ms=round(self.timeout * 1000),
            waited_wall_ms=round((time.time() - t0) * 1000), time_scale=self.n, **ev)

    def _evidence(self, nodes):
        out = {}
        try:
            raw = frame_bytes(self.s)
            if raw:
                orientation = scene_orientation(self.s)
                if orientation == 1:
                    png = png_bytes(raw)
                else:
                    rgba, w, h = interface_frame(raw, orientation)
                    png = png_bytes(rgba, w=w, h=h)
                out['image_reason'] = 'failed-expectation'
                out['png_b64' if RUN_OWNER_ONLY else 'image_b64'] = base64.b64encode(png).decode()
            if not RUN_OWNER_ONLY:
                d = Path(self.s['run']) / 'expect'
                d.mkdir(parents=True, exist_ok=True)
                stem = '%s-%s' % (time.strftime('%H%M%S', time.gmtime()), re.sub(r'[^A-Za-z0-9_.-]+', '_', self.step)[:40])
                if raw:
                    (d / (stem + '.png')).write_bytes(png)
                    out['screenshot'] = str(d / (stem + '.png'))
            if nodes is None:
                nodes = get_tree(self.s).get('nodes', [])
            out['visible'] = [x['label'] for x in compact(nodes)][:40]
            if not RUN_OWNER_ONLY:
                (d / (stem + '.tree.json')).write_text(json.dumps(nodes))
                out['tree'] = str(d / (stem + '.tree.json'))
        except (OSError, Fail, KeyError) as e:   # the evidence must never hide the failure itself
            out['evidence_error'] = ('evidence not saved: ' + ERR.oserror_where(e, 'saving the failed step\'s screenshot and tree', locals().get('d'))[0]
                                     if isinstance(e, OSError) else str(e)[:200])[:300]
        return out


def cmd_expect(a):
    return CONDITIONS.expect(a, CommandHost(globals(), entry_file=__file__))


EXPECT_ACTIONS = ('tap', 'double-tap', 'swipe', 'hold', 'key', 'type', 'tap-label', 'back', 'pinch')


def add_expect_args(p):
    g = p.add_argument_group('expectation (the command fails, exit 16, with a screenshot, unless this happens after it)')
    g.add_argument('--expect-visible', action='append', metavar='LABEL', help='this label is on screen afterwards (repeatable)')
    g.add_argument('--expect-gone', action='append', metavar='LABEL', help='this label is no longer on screen afterwards (repeatable)')
    g.add_argument('--expect-pixel', action='append', metavar='COND',
                   help='X,Y=RRGGBB (that point is that colour) or X,Y,W,H=RRGGBB@P (P %% of the region is); see frostline expect --help')
    g.add_argument('--expect-change', action='store_true', help='the screen changed (pixels) after the action')
    g.add_argument('--expect-navigated', action='store_true', help='another screen: most visible labels are different')
    g.add_argument('--expect-contains', action='store_true', help='labels match as substrings')
    g.add_argument('--expect-timeout', type=dur_syntax, default=None, help='app seconds to wait for it (default %g); wall:S = host seconds' % EXPECT_TIMEOUT_S)
    g.add_argument('--step', help='a name for this step in the failure (default "step")')


def compact(nodes):
    out = []
    for n in nodes:
        if not n.get('vis'):
            continue
        name = n.get('label') or n.get('text') or n.get('id')
        if not name:
            continue
        out.append(dict({'i': n['i'], 'label': name, 'c': n.get('c'), 'f': n.get('f'), 'button': n.get('button', False)},
                        **({k: n[k] for k in ('hit', 'hit_by', 'hit_by_cls') if n.get('hit') is False and k in n}),   # lab 2 t115
                        **({'synthetic': n['synthetic']} if n.get('synthetic') else {}),
                        **({'process': n['process']} if n.get('process') else {})))
    return out


def scrollers_to_interface(o, scrollers):
    """the observer's scrollers (display points) as interface points: the visible frame f, and each axis's direction d (the way the
    content offset grows) turned with the screen"""
    if o == 1:
        return scrollers
    ox, oy = to_interface(o, 0, 0)
    out = []
    for sc in scrollers:
        sc = dict(sc)
        if sc.get('f'):
            sc['f'] = rect_to_interface(o, list(sc['f']))
        sc['axes'] = [dict(ax, d=[round(to_interface(o, *ax['d'])[0] - ox, 3), round(to_interface(o, *ax['d'])[1] - oy, 3)]) for ax in sc.get('axes') or []]
        out.append(sc)
    return out


def cmd_ui_tree(a):
    return observation.ui_tree(a, CommandHost(globals(), entry_file=__file__))


# lab 4 L4-0135: typographic quotes and no-break spaces compare as their plain forms. An app's text and the accessibility
# label of the same control differ there: Loop's onboarding button draws "Let’s Go!" and its tree label is "Let's Go!" (MEASURED
# lab 4 turn 36, canon4.19 with the AccessibilityBundles at the first read), so a flow written from either missed the other.
LABEL_FOLD = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'", '\u02bc': "'",
                            '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201f': '"', '\u2033': '"',
                            '\u00a0': ' ', '\u2007': ' ', '\u2009': ' ', '\u202f': ' '})


SECURE_LABEL = '<secure field>'   # what `look` prints for a secure field (frostline_look.py)


def fold_label(x):
    """lab 4 L4-0135: the form labels are compared in (casefold, plain quotes and spaces, outer whitespace stripped)"""
    return str(x).translate(LABEL_FOLD).casefold().strip()


SECURE_FIELD_LABEL = '<secure field>'   # what `look` prints for a password field (its own label is hidden): a name that selects it


def match(nodes, label, contains):
    want = fold_label(label)
    hits = []
    secure_wanted = want == SECURE_FIELD_LABEL
    for n in nodes:
        if not n.get('vis') or not n.get('c'):
            continue
        if secure_wanted:   # `tap-label "<secure field>"`, `type --into "<secure field>"`: the secure fields on the screen
            if n.get('secure') or n.get('isSecure'):
                hits.append(n)
            continue
        names = [x for x in (n.get('label'), n.get('text'), n.get('id')) if x]
        for x in names:
            v = fold_label(x)
            if v == want or (contains and want in v):
                hits.append(n)
                break
    return hits


# lab 4 L4-0138 (TRIAGE #35): a label in the accessibility tree is not proof the app drew it. Habo and Open Food Facts (Flutter
# without Metal) list their onboarding labels over a white screen (MEASURED, canon4.20 runs), and taps on them passed. --drawn
# needs one match with ink inside its frame on the current frame: pixels that differ from the box's own dominant colour
# (text, an icon, a control's edge); every match stays a candidate and carries its own `drawn`. With none, OCR of the frame is
# asked once the wait is over (a frame the accessibility model places wrongly); with no drawn match the command fails
# 'not-drawn'.
INK_DELTA, INK_MIN, INK_PX = 40, 0.004, 6


def node_ink(raw, f, size=None):
    """(share, pixels) of ink in frame f (points = pixels on the presented frame, below the status bar), or None off screen"""
    if not raw or not f:
        return None
    sw, sh = size or screen_size(raw=raw)
    row_bytes = sw * 4
    x, y, w, h = [float(v) for v in f[:4]]
    x0, y0 = max(0, int(x)), max(54, int(y))
    x1, y1 = min(sw, int(x + w + 0.999)), min(sh, int(y + h + 0.999))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    counts, px = {}, []
    for row in range(y0, y1):
        b = raw[row * row_bytes + x0 * 4:row * row_bytes + x1 * 4]
        for k in range(0, len(b), 4):
            p = (b[k], b[k + 1], b[k + 2])
            px.append(p)
            q = (p[0] >> 4, p[1] >> 4, p[2] >> 4)
            counts[q] = counts.get(q, 0) + 1
    q = max(counts, key=counts.get)
    d0, d1, d2 = [(c << 4) + 8 for c in q]
    n = sum(1 for p in px if max(abs(p[0] - d0), abs(p[1] - d1), abs(p[2] - d2)) > INK_DELTA)
    return round(n / float(len(px)), 4), n


def node_drawn(raw, n, size=None):
    r = node_ink(raw, n.get('f'), size=size)
    return bool(r) and r[0] >= INK_MIN and r[1] >= INK_PX


def ocr_shows(s, label):
    import frostline_ocr as O
    try:
        return bool(O.find(ocr_frame(s)['lines'], label, True))
    except Fail:
        return False


SUBSTRING_MIN = 3   # lab 2 t115: a label shorter than this (a key letter, a digit) never matches inside another name without --contains


def find_nodes(s, a):
    hits, nodes, _tree = find_nodes_tree(s, a)
    return hits, nodes


def find_nodes_tree(s, a):
    """find_nodes, and the tree read it matched in (perf(ax): its scrollers, for tap-label --scroll)"""
    deadline = time.time() + dur(a.wait or 0, '--wait', 's', n=session_time_scale(s)) * session_time_scale(s)   # lab 5 r5: app time
    want_drawn = getattr(a, 'drawn', False)
    tw = TreeWait(s, 0.3)   # lab 5 r5
    while True:
        tree = tw.last() if time.time() >= deadline else tw.read()
        nodes = tree.get('nodes', [])
        hits = match(nodes, a.label, a.contains)
        if not hits and not a.contains and len(fold_label(a.label)) >= SUBSTRING_MIN:
            hits = match(nodes, a.label, True)
        # lab 2 t115: a label shorter than SUBSTRING_MIN (a key letter, a digit) matches only exactly, polled for the whole --wait.
        # A third-party keyboard's keys are a hosted tree; with them missing from a read, tap-label "H" took the app's "Search"
        # field and "I" the status bar's "Wi-Fi" (MEASURED lab 2 t115, Scribe's keyboard). --contains keeps the old behaviour.
        if hits and want_drawn:   # L4-0138
            raw = frame_bytes(s)
            for n in hits:
                n['drawn'] = node_drawn(raw, n)
            if any(n['drawn'] for n in hits):
                # every match stays a candidate: an empty text field has no ink of its own while its caption does (MEASURED
                # turn 39, Bluesky: dropping the RCTUITextField made tap-label "Password" tap the caption, and the password
                # went nowhere); the drawn rule only asks that what the label names is on screen
                return hits, nodes, tree
            if time.time() >= deadline:
                if ocr_shows(s, a.label):
                    for n in hits:
                        n['drawn'] = 'ocr'
                    return hits, nodes, tree
                ink = [node_ink(raw, n.get('f')) for n in hits]
                raise Fail('not-drawn', '%r is in the ui-tree but not drawn: no ink in its frame%s and OCR does not show it' % (
                    a.label, '' if len(hits) == 1 else 's'), ink=[i[0] if i else None for i in ink][:8],
                    frames=[n.get('f') for n in hits][:8])
        elif hits or time.time() >= deadline:
            return hits, nodes, tree
        tw.pause()



SCROLL_PAGE = 0.6            # a page = this share of the scroll view's visible extent
SCROLL_MIN_MOVE = 1.0        # points of content offset that count as progress


def pick_scroller(tree, later):
    """the scroll view a `--scroll` page moves: of the visible scroll views that can still go that way, the one with the most
    screen area (the page's main list, not a carousel inside a row), its vertical axis before its horizontal one.
    Returns (scroller, axis) or (None, None); axes need the observer's `scrollers`."""
    best, best_area = (None, None), -1.0
    for sc in (tree or {}).get('scrollers') or []:
        f = sc.get('f') or [0, 0, 0, 0]
        area = float(f[2]) * float(f[3])
        axes = sorted(sc.get('axes') or [], key=lambda x: x.get('a') != 'y')
        for ax in axes:
            room = (float(ax['max']) - float(ax['pos'])) if later else (float(ax['pos']) - float(ax['min']))
            if room > SCROLL_MIN_MOVE and area > best_area:
                best, best_area = (sc, ax), area
                break
    return best


def scroll_state(tree, ref):
    """the scroller and axis of REF (cls, id, axis name) in a later tree read: the nearest in frame to where it was"""
    if not ref:
        return None, None
    cls, ident, name, frame = ref
    found = []
    for sc in (tree or {}).get('scrollers') or []:
        if sc.get('cls') != cls or sc.get('id') != ident:
            continue
        for ax in sc.get('axes') or []:
            if ax.get('a') == name:
                f = sc.get('f') or [0, 0, 0, 0]
                found.append((sum(abs(float(f[i]) - float(frame[i])) for i in range(4)), sc, ax))
    found.sort(key=lambda x: x[0])
    return (found[0][1], found[0][2]) if found else (None, None)


def scroll_plan(sc, ax, later):
    """a page: a drag along the axis's display direction `d` (the way the offset grows, so the viewport moves over the content), the
    opposite way for later content (the content, and the finger, go against it), through the middle of the visible part, 60% of its extent;
    it ends at rest (no fling: MEASURED on a 3000-row table a 300 ms swipe with the kick moved the content ~40 rows, 2.5 screens)"""
    x, y, w, h = [float(v) for v in sc['f']]
    dx, dy = [float(v) for v in ax['d']]
    extent = abs(dx) * w + abs(dy) * h
    half = SCROLL_PAGE * extent / 2.0
    sign = -1.0 if later else 1.0
    cx, cy = x + w / 2.0, y + h / 2.0
    x0, y0 = cx - sign * dx * half, cy - sign * dy * half
    x1, y1 = cx + sign * dx * half, cy + sign * dy * half
    clamp = lambda v, hi: min(max(v, 1.0), hi - 1.0)
    return (clamp(x0, SCREEN_W), clamp(y0, SCREEN_H), clamp(x1, SCREEN_W), clamp(y1, SCREEN_H))


def scroll_find(s, a, tree=None):
    """perf(ax): tap-label / find --scroll N. The default tree lists what is on screen (a long list's off-screen rows are not read), so a
    label further down is found by scrolling to it: up to N pages (at most SCROLL_MAX_PAGES), the visible tree read after each, until a node
    matches. Which way and when to stop come from the scroll view itself (the observer's `scrollers`: its content offset, its range and the
    display direction the offset grows along, in the current interface orientation), not from the labels: the search ends when a page moves
    the offset by less than a point (the end of the content), however often a label repeats. Only the largest visible scroll view moves.
    The viewport stays where the search stopped, found or not. Returns (hits, nodes, report); report = {pages, stopped, ...} where it stopped:
    stopped is found, limit (N pages), end (no room left that way), stuck (a page did not move it) or no-scroller."""
    limit = min(max(int(getattr(a, 'scroll', 0) or 0), 0), SCROLL_MAX_PAGES)
    later = getattr(a, 'scroll_dir', 'down') != 'up'
    report = {'pages': 0, 'stopped': 'limit' if limit else 'none', 'requested': int(getattr(a, 'scroll', 0) or 0)}
    nodes, ref = [], None
    if limit and tree is None:
        tree = get_tree(s)
        nodes = tree.get('nodes', [])
    for _ in range(limit):
        sc, ax = scroll_state(tree, ref) if ref else pick_scroller(tree, later)
        if sc is None:
            sc, ax = pick_scroller(tree, later)
        if sc is None:
            every = sorted(((float((c.get('f') or [0, 0, 0, 0])[2]) * float((c.get('f') or [0, 0, 0, 0])[3]), i, c, x)
                            for i, (c, x) in enumerate((c, x) for c in (tree or {}).get('scrollers') or [] for x in c.get('axes') or [])),
                           key=lambda e: (-e[0], e[1]))
            report['stopped'] = 'end' if every else 'no-scroller'
            if every:   # nothing has room that way: say where the biggest one is
                _, _, c, x = every[0]
                report.update(container=c.get('cls'), axis=x['a'], offset=x['pos'], range=[x['min'], x['max']])
            break
        report.update(container=sc.get('cls'), axis=ax['a'], offset=ax['pos'], range=[ax['min'], ax['max']])
        if sc.get('id'):
            report['id'] = sc['id']
        room = (float(ax['max']) - float(ax['pos'])) if later else (float(ax['pos']) - float(ax['min']))
        if room <= SCROLL_MIN_MOVE:
            report['stopped'] = 'end'
            break
        before = float(ax['pos'])
        x0, y0, x1, y1 = scroll_plan(sc, ax, later)
        send_plan(s, plan_swipe(x0, y0, x1, y1, 700, ease='ease-out', kick=False))
        report['pages'] += 1
        time.sleep(0.5)
        hits, nodes, tree = find_nodes_tree(s, argparse.Namespace(**dict(vars(a), wait=0)))
        ref = (sc.get('cls'), sc.get('id'), ax['a'], sc['f'])
        sc2, ax2 = scroll_state(tree, ref)
        if sc2 is not None:
            report.update(offset=ax2['pos'], range=[ax2['min'], ax2['max']])
        if hits:
            report['stopped'] = 'found'
            return hits, nodes, report
        if sc2 is None or abs(float(ax2['pos']) - before) < SCROLL_MIN_MOVE:
            report['stopped'] = 'stuck'
            break
        if ((float(ax2['max']) - float(ax2['pos'])) if later else (float(ax2['pos']) - float(ax2['min']))) <= SCROLL_MIN_MOVE:
            report['stopped'] = 'end'   # this page reached the end of the content
            break
    return [], nodes, report


def scroll_note(report):
    """the words for where a --scroll search stopped"""
    if not report or not report.get('pages') and report.get('stopped') in (None, 'none'):
        return ''
    why = {'limit': 'the page limit', 'end': 'the end of the content', 'stuck': 'a page that did not move the content',
           'no-scroller': 'no scrollable view on screen', 'found': 'the match'}.get(report.get('stopped'), report.get('stopped'))
    where = ''
    if report.get('offset') is not None and report.get('range'):
        where = ' at offset %g of %g..%g' % (report['offset'], report['range'][0], report['range'][1])
    return ' after scrolling %d page(s), stopped at %s%s' % (report.get('pages', 0), why, where)


def cmd_find(a):
    s = live_session()
    hits, nodes = find_nodes(s, a)
    report = None
    unique = getattr(a, 'unique', False)
    if not hits and not unique and getattr(a, 'scroll', 0):
        hits, nodes, report = scroll_find(s, a)
    if not hits:
        raise Fail('not-found', 'no visible node labelled %r%s' % (a.label, scroll_note(report)), visible=[x['label'] for x in compact(nodes)][:60],
                   **({'scroll': report} if report else {}))
    if unique and len(hits) != 1:
        raise Fail('ambiguous', 'expected one visible match', count=len(hits), candidates=CU.selection_candidates(hits))
    hit_annotate(s, nodes, hits[:64])   # lab 2 t115
    hits = nodes_to_interface(scene_orientation(s), hits, size=screen_size(s))   # lab 2 C119
    return {'ok': True, 'matches': [dict({'i': n['i'], 'label': n.get('label') or n.get('text'), 'c': n['c'], 'f': n['f'],
                                          'cls': n['cls'], 'button': n.get('button', False)},
                                         **({k: n[k] for k in ('hit', 'hit_by', 'hit_by_cls') if n.get('hit') is False and k in n}),   # lab 2 t115
                                         **({'drawn': n['drawn']} if 'drawn' in n else {})) for n in hits],
            **({'scroll': report} if report else {})}


TAP_SETTLE_S = 1.5   # lab 2 C60: the longest tap-label waits for the screen to stop moving
# canon4.24 (wave 4: PocketDex+, Amperfy): the keyboard's own views, in its window or as the in-app host of a remote keyboard
KEYBOARD_CLS = ('UIKB', 'KBKey', 'UIKeyboard', 'UIInputSetHostView', 'UIInputSetContainerView', '_UIRemoteKeyboardPlaceholderView',
                'UIRemoteKeyboardWindow', 'TUIKeyplane', 'UISystemKeyboardDockController', '_UIKBCompatInputView')


def _root_of(nodes, n):
    """the index of n's root (its window): follow 'p' to -1 (bounded)"""
    by_i = {x.get('i'): x for x in nodes}
    cur, seen = n, 0
    while cur.get('p', -1) not in (-1, None) and seen < 200:
        nxt = by_i.get(cur.get('p'))
        if nxt is None:
            break
        cur, seen = nxt, seen + 1
    return cur.get('i')


def occluders(nodes, size=None):
    """canon4.24: [(rect, window index, why)] that cover content below them: the keyboard (any visible keyboard view, in any
    window), and opaque full-width views of a window above another one (a sheet window, an overlay). Synthetic system-alert
    nodes are already the topmost targets and occlude nothing here (DisplayHost draws the alert; its buttons are matched)."""
    _, sh = size or (SCREEN_W, SCREEN_H)
    out = []
    roots = [x.get('i') for x in nodes if x.get('p', -1) in (-1, None) and not x.get('synthetic')]
    order = {r: k for k, r in enumerate(roots)}
    for x in nodes:
        f = x.get('f')
        if not x.get('vis') or not f or len(f) != 4 or x.get('synthetic') or f[2] <= 0 or f[3] <= 0:
            continue
        cls = str(x.get('cls', ''))
        if any(k in cls for k in KEYBOARD_CLS) and f[3] < sh * 0.8:
            out.append((f, order.get(_root_of(nodes, x), 1 << 30), 'keyboard'))
    return out


def _covered(nodes, n, occ):
    c = n.get('c')
    if not c:
        return None
    w = {r: k for k, r in enumerate(x.get('i') for x in nodes if x.get('p', -1) in (-1, None) and not x.get('synthetic'))}
    mine = w.get(_root_of(nodes, n), -1)
    cls = str(n.get('cls', ''))
    if n.get('synthetic') or any(k in cls for k in KEYBOARD_CLS):
        return None
    for f, win, why in occ:
        if f[0] <= c[0] <= f[0] + f[2] and f[1] <= c[1] <= f[1] + f[3] and (win >= mine or why == 'keyboard'):
            return why
    return None


def _tap_receiver(nodes, node):
    receiver = next((n for n in nodes if node.get('hit_by') is not None and n.get('i') == node['hit_by']), None)
    if receiver is None:
        return {'cls': node.get('hit_by_cls') or 'unknown view'}
    out = {'cls': receiver.get('cls') or 'unknown view', 'frame': receiver.get('f')}
    if not (receiver.get('secure') or receiver.get('isSecure')):
        label = _name(receiver)
        if label:
            out['label'] = label[:120]
    return out


def _tap_actionable(node):
    cls = str(node.get('cls', ''))
    return (node.get('button') or cls in ('UISwitch', 'UIControl', 'UISegmentedControl', 'UISlider')
            or cls.endswith(('Button', 'Switch'))) and not (node.get('noint') or node.get('disabled'))


def cmd_tap_label(a):
    return INPUT.tap_label(a, CommandHost(globals(), entry_file=__file__))


BACK_LABELS = ('Go back', 'Back')
RELOAD_SETTLE_S = 20.0


def screen_sig(nodes):
    f = fixture()
    skip = set(BACK_LABELS) | (set(f.TAB_NAMES.values()) if f else set())
    # The status clock can be relabelled independently of both the app and the frame.
    return frozenset(_name(n) for n in nodes if n.get('vis') and _name(n) and _name(n) not in skip
                     and not (n.get('c') and n['c'][1] < NAV_TITLE_ZONE[1] and STATUS_CLOCK.fullmatch(_name(n))))


# lab 4 L4-0108: `back` is one navigation step. The navigation bar's back item is named "Back" (AX runtime), by its SF Symbol
# (L4-0105: chevron.backward), or is an unnamed bar button at the bar's leading edge (kits without L4-0105). React Navigation's
# JS headers and web pages use "Go back"/"Back".
BACK_GLYPHS = ('chevron.backward', 'chevron.left', 'arrow.backward', 'arrow.left', 'chevron.backward.circle',
               'chevron.left.circle', 'arrow.uturn.backward')
BAR_BUTTON_CLS = ('_UIButtonBarButton', 'UINavigationBarBackButton', '_UINavigationBarBackIndicatorView')
NAV_ZONE = (0, 0, 130, 150)    # points: x, y, w, h of the leading end of the status bar + navigation bar
STATUS_CLOCK = re.compile(r'\d{1,2}:\d{2}(?:\s?[AP]M)?', re.I)
NAV_TITLE_ZONE = (0, 40, 402, 80)   # lab 4 t95: the navigation bar's band, full width (its inline title)
# lab 4 L4-0131: with the AccessibilityBundles loaded (axrt/axlazy) UIKit names an image-only bar button after its image asset
# (MEASURED Kickstarter: the project page's leading _UIButtonBarButton is "icon  cross", from icon--cross), so it is no longer
# "unnamed" and `back` fell through to an edge swipe the page ignores. A leading bar button whose name has one of these words
# is a back/dismiss item too (after the named back item, a Back label and an unnamed bar button).
BACK_WORDS = frozenset(('back', 'backward', 'close', 'cross', 'dismiss', 'xmark', 'cancel'))
BACK_CHANGE_SHARE = 0.15       # a navigation step repaints at least this share of the sampled body pixels
BACK_FIRST_S = 3.0             # time for the step's own change to show before the pending-pop nudge
# flow-speed r2: `back` took 1.2-1.9 s per step (median 1.49 s, 96 steps, Settings suite, MEASURED r1 lab-g1 4.37.12). Its wait
# read the UI tree, then slept 0.2 s, in a loop, and after the navigation showed it waited 0.4 s of identical frames. Now the wait
# samples pixels every BACK_SAMPLE_S and reads the tree as soon as the screen changed since the last read (else every
# BACK_TREE_EVERY_S). After navigation, wait for 400 ms of matching valid frames. A repaint can pause between transition phases.
# Success requires the tree's navigation evidence (nav_changed).
# FROSTLINE_BACK_FAST=0: the old loop (0.2 s sleeps, 0.4 s quiet).
BACK_FAST = os.environ.get('FROSTLINE_BACK_FAST', '1') != '0'
BACK_SAMPLE_S, BACK_TREE_EVERY_S, BACK_QUIET_S = 0.03, 0.5, 0.4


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
    nav_worded = [n for n in vis if in_nav(n) and n.get('cls') in BAR_BUTTON_CLS and _name(n) and
                  BACK_WORDS & set(re.split(r'[^a-z]+', _name(n).lower()))]
    labelled = [n for n in vis if _name(n) in BACK_LABELS]
    for group, kind in ((nav_named, 'nav-back'), (labelled, 'back-label'), (nav_bare, 'nav-bar-button'),
                        (nav_worded, 'nav-bar-button-named')):
        if group:
            buttons = [n for n in group if n.get('button')] or group
            return buttons, kind
    return [], None


def nav_sig(nodes):
    """lab 4 t95: the navigation evidence of a screen in its tree: its back controls (name and frame, 8 pt grid) and the
    titles in the navigation-bar zone. A pop removes or renames the back control or changes the title; a highlight, a
    ripple, a scroll or a spinner changes none of them."""
    hits, _ = back_nodes(nodes)
    x0, y0, w, h = NAV_TITLE_ZONE
    titles = [_name(n) for n in nodes if n.get('vis') and n.get('c') and not n.get('button') and _name(n)
              and x0 <= n['c'][0] <= x0 + w and y0 <= n['c'][1] <= y0 + h and _name(n) not in BACK_LABELS]
    return (frozenset((_name(n) or '', tuple(int(v // 8) for v in (n.get('f') or [0, 0, 0, 0]))) for n in hits),
            frozenset(titles))


def point_in_rect(point, rect):
    return bool(point and rect and rect[0] <= point[0] < rect[0] + rect[2] and rect[1] <= point[1] < rect[1] + rect[3])


def nav_changed(before_nodes, after_nodes, ignore_motion=None, min_label_changes=0):
    """A changed nav bar or a substantial change to the visible labels outside a continuous animation."""
    if ignore_motion:
        before_nodes = [n for n in before_nodes if not point_in_rect(n.get('c'), ignore_motion)]
        after_nodes = [n for n in after_nodes if not point_in_rect(n.get('c'), ignore_motion)]
    if nav_sig(before_nodes) != nav_sig(after_nodes):
        return 'navigation'
    a, b = screen_sig(before_nodes), screen_sig(after_nodes)
    if min(len(a - b), len(b - a)) >= min_label_changes and _jaccard(a, b) < EXPECT_NAV_JACCARD:
        return 'labels'
    return None


def body_change(a, b, size=None):
    """Share of sampled body pixels (every 4th pixel of every 4th row, below the status rows) that differ by more than 24
    in any channel; 1.0 when a frame is missing."""
    if a is None or b is None or len(a) != len(b):
        return 1.0
    sw, sh = size or screen_size(raw=a)
    row_bytes = sw * 4
    n = d = 0
    for y in range(STATUS_ROWS, sh, 4):
        ra, rb = a[y * row_bytes:(y + 1) * row_bytes], b[y * row_bytes:(y + 1) * row_bytes]
        if ra == rb:
            n += (sw + 3) // 4
            continue
        for x in range(0, row_bytes, 16):
            n += 1
            if abs(ra[x] - rb[x]) > 24 or abs(ra[x + 1] - rb[x + 1]) > 24 or abs(ra[x + 2] - rb[x + 2]) > 24:
                d += 1
    return d / float(n or 1)


def back_edge(o, size=None):
    iw, ih = interface_size(o, size=size)
    edge = [2, ih / 2, min(276, iw * .7), ih / 2]
    return edge, (*to_display(o, *edge[:2], size=size), *to_display(o, *edge[2:], size=size))


def cmd_back(a):
    return INPUT.back(a, CommandHost(globals(), entry_file=__file__))


@_control_command
def cmd_restart_app(a):
    settle = getattr(a, 'settle', None)
    if settle is None:
        settle = RELOAD_SETTLE_S
    if not 0 <= settle <= 300:
        raise Fail('usage', '--settle is 0 to 300 seconds, not %g' % settle, next='frostline restart-app --settle 20')
    s = live_session()
    if s.get('dev_overlay'):
        raise Fail('unsupported', 'an overlay requires a fresh local up for every launch')
    port = (metro_front(s) or {}).get('port')
    if not port:
        raise Fail('not-found', 'no Metro front port recorded for this session (it was not started with Metro)',
                   next='frostline up APP --metro URL', reload_unavailable=True)
    expire_rows(s)
    import urllib.request
    # c4.5-a3: a second reload sent right after the first one reached home crashed the app inside React Native
    # (Scheduler::uiManagerDidFinishTransaction on the JS thread); spaced 30 s apart, 3 of 3 reloads passed (c4.5-a5).
    # Keep RELOAD_SETTLE_S between a reload's home-ready and the next reload.
    try:
        last = float(counter_path(s, 'reload').read_text())
    except (OSError, ValueError):
        last = s.get('ready_at') or 0
    waited = max(0.0, settle - (time.time() - last))   # `last` is the previous reload's app-ready (counter_set below), not its start
    time.sleep(waited)
    t0 = time.time()
    with urllib.request.urlopen('http://127.0.0.1:%d/__frostline/reload' % port, timeout=5) as r:
        sent = json.loads(r.read())
    if not sent.get('reload_sent'):
        raise Fail('not-found', 'no packager /message socket held by the front (Metro is not connected)',
                   next='frostline restart-app', front=sent, reload_unavailable=True)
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
    expected = getattr(a, 'expect_visible', None)
    if expected:
        while time.time() < deadline:
            if any(t >= t0 for t in front_times(run_dir).get('bundle-success', [])):
                break
            time.sleep(0.2)
        else:
            raise Fail('timeout', 'missing successful bundle response after reload', front=sent)
        try:
            cmd_wait_for(argparse.Namespace(label=expected, contains=False, gone=False, timeout=a.timeout))
        except Fail as failure:
            raise Fail(failure.kind, 'missing app-ready observation after reload: ' + str(failure), front=sent) from failure
        ready, home_by = time.time(), 'expected label'
    else:
        w = watch_home(s, a.timeout)
        if w.ready() is None:
            raise Fail('timeout', 'home not ready within %.0f s of the reload' % a.timeout, front=sent)
        ready = w.ready()
        home_by = 'tree' if w.tree and (not w.pixel or w.tree <= w.pixel) else 'pixel'
    counter_set(s, 'reload', ready)
    fr = front_times(run_dir)
    req = [t for t in fr.get('bundle-requests', []) if t >= t0]
    sent_t = [t for t in fr.get('bundle-sent', []) if t >= t0]
    return {'ok': True, 'restart_s': round(ready - t0, 3), 'settle_wait_s': round(waited, 1), 'settle_s': settle, 'home_by': home_by,
            'bundle_request_s': round(req[0] - t0, 1) if req else None, 'bundle_sent_s': round(sent_t[0] - t0, 1) if sent_t else None,
            'bundle_ok_s': next((round(t - t0, 3) for t in fr.get('bundle-success', []) if t >= t0), None),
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


def _relaunch_metro_checked(s, out):
    """lab 5 r19: a relaunch of a Metro launch is ok only when the app loaded its JavaScript (the same rule as `up`:
    up's bundle-failed tells the caller to fix Metro and relaunch, so relaunch must say whether that worked)"""
    try:
        m = metro_route(s['run']) if isinstance(out, dict) and out.get('ok', True) and s.get('run') else None
        chk = metro_app_check(read_session() or s, s['run'], m, time.monotonic() + 60) if m else None
    except Exception:   # noqa: BLE001  (the tree could not be read: the relaunch result stands)
        chk = None
    if chk:
        out['metro'] = dict(m, **(chk.get('metro') or {}))
        if not chk['loaded']:
            extra = {k: v for k, v in out.items() if k not in ('kind', 'message', 'ok')}   # a relaunch result has its own 'kind'
            raise Fail('bundle-failed', chk['message'], **dict(extra, state='app-error', session_kept=True, shows=chk.get('shows'),
                                                                next=chk['next']))
    return out


@_control_command
def cmd_relaunch(a):
    return LIFECYCLE.relaunch(a, CommandHost(globals(), entry_file=__file__))


def _generation(fr):
    # the runner keeps generation N's frames/ as frames.g<N>: the live generation is 1 + the number of archives
    return 1 + sum(1 for p in fr.parent.glob('frames.g*') if p.name[8:].isdigit())


def _new_app(s, old, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        pid = app_pid(s)
        if pid is not None and pid != old:
            return pid
        time.sleep(0.05)
    return None


def control_dir(app_run):
    """lab 3 v163: the app run's host-owned control folder R/control/<run name>/ (run.py makes it before the first generation;
    no guest write root contains it). Relaunch requests go there, never into the run folder, which the device can write.
    Returns an O_DIRECTORY|O_NOFOLLOW descriptor and the path; raises Fail when the folder is not this user's 0700 directory."""
    name = Path(app_run).name
    d = R / 'control' / name
    try:
        if not re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{4}', name):
            raise OSError('unexpected run name')
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o7777 != 0o700:
            os.close(fd)
            raise OSError('not a private folder of this user')
    except OSError as e:
        raise Fail('no-session', 'this launch has no host-owned control folder (%s: %s); start it again with this kit\'s `up`'
                   % (d, e.strerror or e))
    return fd, d


def control_write(fd, name, body):
    """write NAME into the control folder FD by a temporary file and a rename, following no link"""
    tmp = '.%s.tmp' % name
    try:
        os.unlink(tmp, dir_fd=fd)
    except FileNotFoundError:
        pass
    w = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    with os.fdopen(w, 'w') as f:
        f.write(json.dumps(body))
    os.rename(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)


def _relaunch_done(s, a, fr, old, new, t0, phase, out, watch, first_ui, staged, until):
    """lab 4 L4-0140: `relaunch --until first-ui`: record and return at the first UI frame of the new generation"""
    phase.update(first_ui_s=round(first_ui - t0, 2), ready_by=None, stable_ready_s=None)
    rec = {'generation': _generation(fr), 't0': t0, 'relaunch_s': round(first_ui - t0, 2), 'phases': phase, 'pid': new,
           'clear_state': out['clear_state'], 'until': until, 'first_ui_s': round(first_ui - t0, 2)}
    cur = read_session() or s
    cur.update(state='ready', generation=_generation(fr))
    cur.setdefault('relaunches', []).append(rec)
    write_session(cur, fields=('state', 'generation', 'relaunches'))
    counter_set(cur, 'reload', first_ui)
    with open(Path(s['run']) / 'relaunches.jsonl', 'a') as f:
        f.write(json.dumps(rec) + '\n')
    extra = _relaunch_after(s, staged) if staged else {}
    return dict(rec, ok=True, from_pid=old, **extra, next='frostline wait-stable (the app may still be settling)',
                kind='native relaunch, returned at the first UI frame')


def _device_host(s):
    """True when this session's launch runs the lab 2 C55 device host (its prefix has device/host.present; device/gen-1.req
    before lab 3 v160). A hint only: the runner refuses device-host requests when it has none."""
    try:
        d = Path(s['prefix']) / 'device'
        return (d / 'host.present').exists() or (d / 'gen-1.req').exists()
    except (KeyError, TypeError, OSError):
        return False


def _launch_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('frostline_launch_rules', CANON / 'runner' / 'launch.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _session_metal_on(s):
    """canon4.33 L4-0184: whether the running session's device turned the Indium Metal layer on. An explicit indiummetal
    variant token; else the auto rule's one-line marker launch.py prints when it turns Metal on. False = a noindiummetal
    token, or a ready launch whose stdout has no marker (the device runs without Metal). None when it cannot be read."""
    toks = set((s.get('variant') or '').split('+'))
    if 'noindiummetal' in toks:
        return False
    if 'indiummetal' in toks:
        return True
    try:
        lo = (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')
    except (KeyError, OSError):
        return None
    return 'canon4.22 launch: indiummetal on for this' in lo


def _metal_mismatch(device_metal_on, want_metal):
    """canon4.33 L4-0184: a `relaunch --app` switch into an app the Metal auto rule would turn on is refused when the running
    device has Metal off (the app would draw blank / show its own no-Metal alert). The reverse is fine. Not refused when the
    device state cannot be told (None)."""
    return want_metal is True and device_metal_on is False


def _new_app_metal_on(L, app, recipe):
    """The Metal auto rule's decision for a fresh .app path, in the same staged layout launch.py asks for (a probe
    expanded/<app>.app). Reuses launch.py's flutter_metal_auto (canon4.33 L4-0184; never copies the rule). None on error."""
    import tempfile
    APPS.mkdir(parents=True, exist_ok=True)
    probe = Path(tempfile.mkdtemp(prefix='.fl-metal-', dir=str(APPS)))
    try:
        (probe / 'expanded').mkdir()
        os.symlink(str(Path(app).resolve()), probe / 'expanded' / Path(app).resolve().name)
        expanded = L.expand(recipe) if hasattr(L, 'expand') else recipe   # the kit recipe names ${STATE}/...: expand before the rule
        return bool(L.flutter_metal_auto(str(probe), expanded).get('on'))
    except Exception:
        return None
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def _relaunch_stage(s, a):
    """lab 4 L4-0140 (contract §4c steps 1, 3, 5, 8): `relaunch --app PATH` restages PATH into the device's live slot (hard links
    for unchanged entries) and hands the runner its receipt; refused, never silently ignored, when the session cannot run it."""
    if not _device_host(s):
        raise Fail('usage', 'relaunch --app needs the device host, and this session runs without it (its darlingserver and device '
                   'jobs restart each generation); start it with `frostline up APP --dev` (or --variant device / services)',
                   variant=s.get('variant'), needs='down + up', next='frostline down; frostline up --dev --app %s' % a.app)
    a.app = _checked_member_app_path(a, a.app)
    if not (Path(a.app) / 'Info.plist').is_file():
        why = unreadable_why(a.app)   # lab 3 v50 (hand-ported onto lab 4 L4-0140's _relaunch_stage)
        if why:
            raise Fail('usage', why)
        raise Fail('usage', '--app must be a .app directory (with Info.plist)')
    # step 8: what launch.py decided once per `up` from the bundle. A need the running build did not have (a File Provider
    # extension: the services; a WebKit or view-service link: the bridge) means a full `down` + `up`; a need that went away does not.
    cur = s.get('app') or {}
    checks = (('services', lambda L, d: L.app_services_need(d)), ('webkit', lambda L, d: L.app_links_webkit(d)),
              ('view services', lambda L, d: L.app_links_webkit(d, (b'/SafariServices.framework/', b'/AuthenticationServices.framework/'))))
    try:
        L = _launch_module()
        was = {w: fn(L, cur['dir']) for w, fn in checks} if cur.get('dir') and Path(cur['dir'], 'receipt.json').is_file() else None
    except Exception as e:   # the rules could not be read: say so, do not guess
        L, was = None, None
        check_note = 'skipped: %r' % e
    else:
        check_note = 'checked' if was is not None else 'skipped: the session has no staged dir'
    if was is not None and was.get('services') is None and 'services' in (s.get('variant') or '').split('+'):
        was['services'] = 'variant services'
    if L is not None and was is not None:   # checked on the new build before the slot is touched
        import tempfile
        APPS.mkdir(parents=True, exist_ok=True)
        probe = Path(tempfile.mkdtemp(prefix='.fl-probe-', dir=str(APPS)))
        try:
            (probe / 'expanded').mkdir()
            os.symlink(str(Path(a.app).resolve()), probe / 'expanded' / Path(a.app).resolve().name)
            for w, fn in checks:
                now = fn(L, str(probe))
                if now and not was.get(w):
                    raise Fail('usage', 'the new build needs what this session did not start with (%s: %s); run frostline down, then up'
                               % (w, now), needs='down + up')
        finally:
            import shutil
            shutil.rmtree(probe, ignore_errors=True)
    # canon4.33 L4-0184: `relaunch --app` re-checks the Metal auto rule for the new app (decided only at `up`). A Metal app
    # switched into a device that started without Metal would show its own no-Metal alert, so refuse with a `next`, the same
    # shape as the no-device-host answer. The reverse (a Metal device, a non-Metal app) is fine.
    if L is not None and _metal_mismatch(_session_metal_on(s), _new_app_metal_on(L, a.app, json.loads((CANON / 'core.json').read_text()))):
        raise Fail('metal-mismatch', 'this app needs the Metal renderer (the auto rule would turn it on), but the running '
                   'device started without it; the switch would leave the app with its own no-Metal alert',
                   variant=s.get('variant'), needs='down + up', next='frostline down; frostline up --dev --app %s' % a.app)
    slot, digest, rc, stats = stage_live(a.app)
    stats['decision_check'] = check_note
    return {'app': str(slot / 'expanded' / rc['app_name']), 'dir': str(slot), 'receipt_sha256': digest, 'receipt': rc, 'stats': stats}


def _macho_slice(data):
    """the arm64 slice of a thin or fat Mach-O (bytes), or None"""
    import struct as st
    if len(data) < 8:
        return None
    magic = st.unpack('>I', data[:4])[0]
    if magic in (0xcafebabe, 0xcafebabf):   # fat (32- or 64-bit offsets)
        n, wide = st.unpack('>I', data[4:8])[0], magic == 0xcafebabf
        for i in range(min(n, 16)):
            if wide:
                cpu, _, off, size = st.unpack('>iiQQ', data[8 + 32 * i:8 + 32 * i + 24])
            else:
                cpu, _, off, size = st.unpack('>iiII', data[8 + 20 * i:8 + 20 * i + 16])
            if cpu == 0x0100000c:
                return data[off:off + size]
        return None
    return data if st.unpack('<I', data[:4])[0] == 0xfeedfacf else None


def entitlements_digest(exe):
    """lab 4 L4-0141: sha256 of what the runtime reads as entitlements (D69/D80/D116): the __TEXT,__entitlements section and the
    code signature's entitlement blobs (slot 5 XML, slot 7 DER) of the arm64 slice. None when the file is not a Mach-O."""
    import struct as st
    try:
        m = _macho_slice(Path(exe).read_bytes())
    except OSError:
        return None
    if not m:
        return None
    ncmds, off, parts = st.unpack('<I', m[16:20])[0], 32, []
    for _ in range(ncmds):
        cmd, size = st.unpack('<II', m[off:off + 8])
        if cmd == 0x19 and m[off + 8:off + 24].rstrip(b'\0') == b'__TEXT':   # LC_SEGMENT_64
            nsects = st.unpack('<I', m[off + 64:off + 68])[0]
            for k in range(nsects):
                sec = off + 72 + 80 * k
                if m[sec:sec + 16].rstrip(b'\0') == b'__entitlements':
                    sz, so = st.unpack('<QI', m[sec + 40:sec + 52])
                    parts.append(b'sect:' + m[so:so + sz])
        elif cmd == 0x1d:   # LC_CODE_SIGNATURE
            doff, dsize = st.unpack('<II', m[off + 8:off + 16])
            blob = m[doff:doff + dsize]
            if len(blob) >= 12 and st.unpack('>I', blob[:4])[0] == 0xfade0cc0:
                for i in range(st.unpack('>I', blob[8:12])[0]):
                    typ, bo = st.unpack('>II', blob[12 + 8 * i:20 + 8 * i])
                    if typ in (5, 7) and bo + 8 <= len(blob):
                        ln = st.unpack('>I', blob[bo + 4:bo + 8])[0]
                        parts.append(b'slot%d:' % typ + blob[bo:bo + ln])
        off += size
    return hashlib.sha256(b'\0'.join(parts)).hexdigest()


def _app_only_refusal(s, a, fr):
    """lab 4 L4-0141: why this relaunch needs a full generation (DisplayHost, the FrontBoard host and the per-generation jobs
    restarted), or None. The app process alone can be replaced when the scene setup, the LaunchServices registration and the
    services the generation started with stay valid: the same bundle id, Info.plist set (the app's and every appex's), and
    entitlements; the services / WebKit / view-service needs are checked by _relaunch_stage as for every relaunch --app."""
    import plistlib
    if not _device_host(s):
        return 'the session runs without the device host; start it with `frostline up APP --dev`'
    if not (fr / 'app-only.ready').is_file():
        return "this generation's DisplayHost cannot replace its app (a kit without L4-0141, or not a device generation)"
    if getattr(a, 'clear_state', False) or getattr(a, 'state_from', None) or getattr(a, 'reset', None):
        return '--app-only keeps the app data container as it is; --clear-state, --reset and --state-from need a full relaunch'
    try:   # MEASURED (50-cycle stress): DisplayHost keeps ~3.5 fds (pipes) per replaced app; a full relaunch starts a fresh one
        prov = json.loads((fr / 'app-only.ready').read_text())['provider_pid']
        nfd = len(os.listdir('/proc/%d/fd' % prov))
        soft = next(int(l.split()[3]) for l in open('/proc/%d/limits' % prov) if l.startswith('Max open files'))
        if nfd > 0.75 * soft:
            return 'DisplayHost holds %d of its %d fds after many app-only cycles; a full relaunch starts a fresh one' % (nfd, soft)
    except (OSError, ValueError, KeyError, StopIteration):
        pass
    if not getattr(a, 'app', None):
        return None   # the same build again
    cur = s.get('app') or {}
    if not cur.get('dir') or not cur.get('app_name'):
        return 'the session does not name its staged app (start it with `frostline up APP --dev`)'
    old, new = Path(cur['dir']) / 'expanded' / cur['app_name'], Path(a.app)
    try:
        oi, ni = plistlib.loads((old / 'Info.plist').read_bytes()), plistlib.loads((new / 'Info.plist').read_bytes())
    except (OSError, ValueError) as e:
        return 'Info.plist could not be read (%s)' % e
    if oi.get('CFBundleIdentifier') != ni.get('CFBundleIdentifier'):
        return 'another bundle id (%s -> %s): a new app needs a full relaunch' % (oi.get('CFBundleIdentifier'), ni.get('CFBundleIdentifier'))

    def plist_set(root):
        return {str(f.relative_to(root)): f.read_bytes() for f in [root / 'Info.plist'] + sorted(root.glob('PlugIns/*.appex/Info.plist'))}
    a_set, b_set = plist_set(old), plist_set(new)
    if a_set != b_set:
        changed = sorted(k for k in set(a_set) | set(b_set) if a_set.get(k) != b_set.get(k))
        return 'Info.plist changed (%s): scene setup and the LaunchServices registration come from it' % ', '.join(changed[:4])
    e_old = entitlements_digest(old / oi.get('CFBundleExecutable', ''))
    e_new = entitlements_digest(new / ni.get('CFBundleExecutable', ''))
    if e_old != e_new:
        return 'the entitlements changed: the generation\'s services and containers were set up for the old ones'
    return None


def _relaunch_after(s, staged):
    """lab 4 L4-0140: the session names its new app (status, the next relaunch's step 8), then prune (§4c step 6)"""
    rc = staged['receipt']
    cur = read_session() or s
    app = dict(cur.get('app') or {})
    try:
        L = _launch_module()
        cur['relaunch_app_decisions'] = {'services': L.app_services_need(staged['dir']), 'webkit': L.app_links_webkit(staged['dir']),
                                         'view services': L.app_links_webkit(staged['dir'], (b'/SafariServices.framework/', b'/AuthenticationServices.framework/'))}
    except Exception:
        pass
    app.update(source=rc['app'], dir=staged['dir'], receipt_sha256=staged['receipt_sha256'], bundle_id=rc['bundle_id'],
               executable=rc['executable'], app_name=rc['app_name'], version=rc.get('version'), embedded_js_bundle=rc['embedded_js_bundle'])
    cur['app'] = app
    write_session(cur, fields=('app', 'relaunch_app_decisions'))
    return {'app': {k: app.get(k) for k in ('display', 'source', 'dir', 'bundle_id', 'receipt_sha256')},
            'pruned': prune_staged(rc['bundle_id'], also_keep=(staged['dir'],))}


def cmd_snapshot(a):
    """canon4.7 H09: thread + darlingserver microthread snapshot of the running session (RUN/stallsnap/<n>-manual/).
    With a subcommand: save, restore, list or remove named app-data snapshots."""
    if getattr(a, 'action', None):
        return cmd_app_data_snapshot(a)
    s = require_read(read_session(), DEVICE)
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
            if a.out:
                from frostline_artifacts import save_snapshot
                save_snapshot(new[0], Path(a.out), _stage_umask, Fail)
            return {'ok': True, 'snapshot': str(new[0]), 'processes': summ.get('processes'),
                    'darlingserver_microthreads': summ.get('darlingserver_microthreads')}
        time.sleep(0.25)
    raise Fail('timeout', 'no snapshot within %.0f s (is stallsnap running? see RUN/stallsnap.log)' % a.timeout)


def cmd_doctor(a):
    return host_reads.doctor(a, CommandHost(globals(), entry_file=__file__))


def doctor_disk(run, s):
    """free space and inodes of every file system the run wrote to (the run record, the device's prefix tmpfs, its frames folder, the state's tmp): lab 4 found a flow
    that died with ENOSPC while the disk had 60 GB free: it was a tmpfs. One row per file system, tmpfs named as such."""
    import frostline_errors as E
    rows, seen = [], set()
    for what, path in (('run record', run), ('device prefix', (s or {}).get('prefix')), ('device frames', (s or {}).get('frames')), ('state tmp', R / 'tmp')):
        if not path:
            continue
        try:
            dev = os.stat(str(path)).st_dev
        except OSError:
            continue
        if dev in seen:
            continue
        seen.add(dev)
        space = E.mount_space(path)
        if space:
            fstype = ''
            try:
                mp = space['path']
                for line in Path('/proc/mounts').read_text().splitlines():
                    f = line.split()
                    if len(f) > 2 and mp.startswith(f[1]) and (not fstype or len(f[1]) >= len(fstype[0])):
                        fstype = (f[1], f[2])
            except OSError:
                pass
            rows.append(dict(space, what=what, fs=fstype[1] if fstype else None, mount=fstype[0] if fstype else None))
    return rows


def _doctor_bisect(a):
    """DJ trace audit 2026-11-18 (item T6): after a failed launch, find which option it was by launching: Settings, this app
    with default options, then one option of the failed launch at a time (ERR.bisect_launch). Each launch is ended again;
    a failed session still kept is ended first. It needs the device free."""
    s = read_session()
    run = Path(a.run).resolve() if a.run else (Path(s['run']) if s and s.get('run') else None)
    try:
        rec = json.loads((run / 'session.json').read_text()) if run else None
    except (OSError, ValueError):
        rec = s if (s and run and str(run) == s.get('run')) else None
    if not rec:
        raise Fail('no-session', 'no launch record to bisect', next='frostline up NAME   (then frostline doctor --bisect when it fails)')
    failed_ui = rec.get('ui') is False or rec.get('state') == 'failed'
    if not failed_ui:
        raise Fail('usage', 'the last launch (%s) reached its first UI: there is nothing to bisect' % Path(rec.get('run') or '?').name,
                   next='frostline doctor --last')
    app = (rec.get('app') or {}).get('source')
    if not app or not os.path.isdir(app):
        raise Fail('usage', 'the failed launch has no app on this box any more (%s)' % (app or 'none recorded'), next='frostline apps')
    tokens = [t for t in (rec.get('variant') or '').split('+') if t]
    failed = {'app': app, 'minutes': round((rec.get('app_seconds') or 0) / 60) or None, 'tokens': tokens,
              'metro_url': (rec.get('app') or {}).get('metro_url')}
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    cli = [sys.executable, '-B', str(Path(__file__).resolve())] + (['--device', DEVICE] if DEVICE else [])
    live = read_session()
    if live and live.get('state') not in ('ended', 'failed') and supervisor_alive(live):
        if live.get('ui') is not False:
            raise Fail('busy', 'a session is running on this device (%s): bisecting needs the device' % live.get('id'),
                       next='frostline down; frostline doctor --bisect %s' % (run or ''))
        subprocess.run(cli + down_own(live['id'], 'doctor --bisect: the failed session that was kept'), capture_output=True, env=env)

    def launch(p):
        args = cli + ['up'] + ([p['app']] if p['app'] == 'settings' else ['--app', p['app']]) + [
            '--minutes', str(p['minutes']), '--ui-timeout', '150', '--timeout', '240'] + (
            ['--variant', '+'.join(p['tokens'])] if p['tokens'] else []) + (['--metro-url', p['metro_url']] if p.get('metro_url') else [])
        q = subprocess.run(args, capture_output=True, text=True, env=env)
        try:
            r = json.loads(q.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            r = {'ok': False, 'message': (q.stderr or q.stdout)[-300:]}
        own = down_own(own_launch_session(r), 'doctor --bisect: its own launch')   # REVIEW-1286 F8: never after a busy refusal
        if own:
            subprocess.run(cli + own, capture_output=True, env=env)
        return bool(r.get('ok')), r.get('message')
    res = ERR.bisect_launch(failed, launch, max_launches=max(3, min(int(getattr(a, 'max_launches', None) or 8), 20)))
    return dict(res, ok=True, cmd='doctor', mode='bisect', run=str(run), failed_launch={k: v for k, v in failed.items() if k != 'app'},
                launches=len(res['tried']))


def _doctor_bundle(a):
    """lab 4 t86: `frostline doctor --bundle`, what a first-run user attaches to an issue. The host check and the last
    launch's doctor report go into the same bundle `frostline report` builds (kit and host facts, scrubbed run records and
    logs, ui-tree with secure fields hashed), which is audited before it is written: a leftover secret refuses the bundle.
    Works on a machine that never launched an app (host facts and the check only)."""
    import importlib.util
    import frostline_hostcheck as HC
    import frostline_report as FR
    out = Path(a.out or '.').resolve()
    _stage_umask(out)
    if not os.access(out, os.W_OK | os.X_OK):
        raise Fail('permission', 'cannot write the bundle into %s (permission denied)' % out, next='frostline doctor --bundle --out /tmp')
    extra = {}
    try:
        extra['host-check.json'] = json.dumps(HC.run(CFG), indent=1, default=str)
    except Exception as e:   # noqa: BLE001 - a broken check is itself worth sending
        extra['host-check.json'] = json.dumps({'error': repr(e)[:300]})
    import frostline_config as FC
    if USERS.multi_user():
        try:
            _, run, _, _ = _run_arg(a.run or 'last')
        except Fail as failure:
            if a.run or failure.kind != 'not-found':
                raise
            run = None  # a host-only bundle never resolves another default
    else:
        s = None if a.run else read_session()
        run = Path(s['run']) if s and s.get('run') and os.path.isdir(s['run']) else FR.find_run(a.run, FC.resolve(export=False))
    if run is not None:
        spec = importlib.util.spec_from_file_location('fl_doctor', str(Path(__file__).resolve().with_name('frostline_doctor.py')))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        import contextlib, io
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                mod.main([str(run), '--stdout'])
        except (Exception, SystemExit) as e:   # noqa: BLE001
            buf.write('\n' + json.dumps({'doctor_error': repr(e)[:300]}))
        extra['doctor-run.json'] = buf.getvalue()
    ns = argparse.Namespace(run=str(run) if run else None, out=str(out), max_mb=25.0, shots=6, redact=getattr(a, 'redact', None),
                            allow_no_run=True, extra=extra)
    try:
        res = FR.run(ns, run_dir=run)
    except PermissionError as e:
        raise Fail('permission', 'cannot write %s (permission denied)' % (e.filename or out), next='frostline doctor --bundle --out /tmp')
    if not res.get('ok'):
        raise Fail(res.get('error', 'error'), res.get('message', 'bundle failed'))
    res.pop('_coll', None)
    res.update(cmd='doctor', mode='bundle', run=str(run) if run else None,
               next='attach %s to the bug report (it is never uploaded)' % res.get('path'))
    if HUMAN:
        print('\n'.join(res.get('summary') or []))
        sys.exit(0)
    return res


def autopsy(a: argparse.Namespace) -> dict:
    import frostline_autopsy as AU
    return AU.cli(a, SESSION, RUNS, R, CFG, DEVICE, CALLER if MULTI and not GATED and not USERS.is_admin(CALLER) else None, Fail)


# ------------------------------------------------------------------------------------------------ Maestro-compatible flows
# canon4.5: `frostline flow FILE.yaml` runs a subset of Maestro's flow format on the CLI's primitives, so the same flow
# files also run under real Maestro on a Mac or in CI. Selectors come from the observer's view tree (P65): text matches
# accessibilityLabel / visible text, id matches accessibilityIdentifier (React Native testID). The whole file is checked
# before the first step runs; anything outside the subset fails with exit 12 and names the command or key.
FLOW_HEADER_KEYS = {'appId', 'name', 'tags', 'env', 'onFlowStart', 'onFlowComplete', 'shard'}   # lab 4 L4-0220: env and hooks
# lab 4 L4-0220: enabled (true skips AX-walk "disabled" nodes, lab 4 t85; false is not checked) and Maestro's relative selectors
SELECTOR_KEYS = {'text', 'id', 'index', 'point', 'optional', 'label', 'enabled', 'below', 'above', 'leftOf', 'rightOf', 'childOf'}
COMMAND_KEYS = {
    'launchApp': {'appId', 'stopApp', 'clearState', 'clearKeychain', 'permissions', 'arguments', 'label', 'optional'},
    'tapOn': SELECTOR_KEYS | {'retryTapIfNoChange', 'waitToSettleTimeoutMs', 'allowOccluded'},
    'inputText': {'text', 'label', 'optional'},
    'eraseText': {'charactersToErase', 'label', 'optional'},
    'pressKey': {'key', 'hold', 'label', 'optional'},   # hold: a Frostline extension (L4-0155)
    'back': {'label', 'optional'},
    'scroll': {'label', 'optional'},
    'scrollUntilVisible': {'element', 'direction', 'timeout', 'speed', 'visibilityPercentage', 'centerElement', 'label', 'optional'},
    'swipe': {'direction', 'start', 'end', 'duration', 'from', 'label', 'optional'},
    'assertVisible': SELECTOR_KEYS,
    'assertNotVisible': SELECTOR_KEYS,
    'waitForAnimationToEnd': {'timeout', 'label', 'optional'},
    'takeScreenshot': {'path', 'label', 'optional'},
    # lab 5 r7, a Frostline extension: a colour test for screens without labels (frostline expect --pixel), usable in retry
    'assertPixel': {'pixel', 'timeout', 'label', 'optional'},
    'extendedWaitUntil': {'visible', 'notVisible', 'timeout', 'appearWithin', 'label', 'optional'},
    # lab 4 L4-0220: Maestro control flow and the rest of the commands the founder's 42 flows use
    'runFlow': {'file', 'commands', 'env', 'when', 'label', 'optional'},
    'retry': {'maxRetries', 'commands', 'file', 'env', 'label', 'optional'},
    'openLink': {'link', 'autoVerify', 'browser', 'label', 'optional'},
    'stopApp': {'appId', 'label', 'optional'},
    'startRecording': {'path', 'label', 'optional'},
    'stopRecording': {'label', 'optional'},
    'copyTextFrom': SELECTOR_KEYS,
    'assertTrue': {'condition', 'label', 'optional'},
    'longPressOn': SELECTOR_KEYS | {'allowOccluded'},
    'doubleTapOn': SELECTOR_KEYS | {'allowOccluded'},
    'twoFingerRotate': {'center', 'degrees', 'radius', 'duration', 'label', 'optional'},   # a Frostline extension (lab 5 r8)
}
NO_ARG_OK = {'launchApp', 'back', 'scroll', 'waitForAnimationToEnd', 'stopApp', 'stopRecording'}
FLOW_MAX_DEPTH = 32       # runFlow / retry nesting (a cycle is refused before this)
FLOW_MAX_STEPS = 20000    # lab 4 L4-0253: steps one flow run may execute, nested ones included (a runFlow loop ends here)
FLOW_WHEN_S = 1.0         # runFlow when visible / notVisible: looked up for this long, as Maestro's condition check
FLOW_LONG_PRESS_MS = 3000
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
    out = dict(value)
    for rel in MAE.RELATIONS:   # lab 4 L4-0220: below / above / leftOf / rightOf / childOf take a selector
        if rel in out:
            out[rel] = _selector(cmd, out[rel], '%s %s' % (where, rel))
    if not ({'text', 'id', 'point'} & set(out)) and not (set(MAE.RELATIONS) & set(out)):
        raise FlowSpecError('%s: %s selector needs text, id, point or a relative selector' % (where, cmd))
    return out


import frostline_maestro as MAE   # noqa: E402  lab 4 L4-0220


def _member_quiet():
    """lab 4 L4-0233 (#438 second review N6): a member's flow errors name places (line, column), never file contents"""
    return MULTI and not GATED and not USERS.is_admin(CALLER)


def _flow_docs(path):
    import yaml
    try:
        if _member_quiet() and not USERS.in_member_area(AGENT_ROOT, CALLER, path):   # a member's flow (and subflows): their stage
            text = USERS.read_stage_file(CALLER, path, limit=4 << 20).decode('utf-8', 'replace')
        else:
            text = Path(path).read_text()
        docs = [d for d in yaml.safe_load_all(text) if d is not None]
    except OSError as e:
        # S2: a path the caller cannot see is not a missing permission to them: say where paths are and where inline steps go
        raise FlowSpecError('cannot read flow %s: %s (a flow path is a file on the Frostline machine, in your own folder when the box is '
                            'shared; for steps you have in hand use the do tool with Maestro steps, or the flow tool\'s yaml)'
                            % (Path(path).name, 'no such file' if isinstance(e, FileNotFoundError)
                               else 'no such file, or not readable by you' if getattr(e, 'errno', None) in (None, 1, 13)
                               else e.strerror or type(e).__name__))
    except yaml.YAMLError as e:   # PyYAML's message quotes the offending line: only the place is reported
        mark = getattr(e, 'problem_mark', None)
        where = ' (line %d, column %d)' % (mark.line + 1, mark.column + 1) if mark is not None else ''
        raise FlowSpecError('cannot read flow %s: not valid YAML%s' % (Path(path).name, where))
    if len(docs) == 2 and isinstance(docs[0], dict) and isinstance(docs[1], list):
        return docs[0], docs[1]
    if len(docs) == 1 and isinstance(docs[0], list):   # a subflow may be a bare command list
        return {}, docs[0]
    raise FlowSpecError('%s: a flow is a config section (appId: ...), a "---" line, then a list of commands'
                        % Path(path).name)


def flow_load(path, app_id=None, selected=None):
    """lab 4 L4-0220: the whole flow tree, checked before the first step runs: every runFlow / retry file (relative to
    the flow that calls it, loaded once), with a cycle and depth guard. A file path built from ${...} is checked when it
    runs. app_id: the flow's appId names this session's app (--app-id)."""
    path = Path(path).resolve()
    try:
        return _flow_load(path, app_id, selected)
    except RecursionError:   # lab 4 L4-0253: a YAML alias that contains itself, or inline commands nested without end
        raise FlowSpecError('%s: nesting too deep or cyclic (a YAML alias that contains itself?)' % path.name) from None


def _flow_load(path, app_id=None, selected=None):
    header, raw = _flow_docs(path)
    bad = set(header) - FLOW_HEADER_KEYS
    if bad:
        raise FlowSpecError('flow config key(s) %s not supported by frostline flow (supported: %s)'
                            % ('(%d)' % len(bad) if _member_quiet() else ', '.join(sorted(map(str, bad))),
                               ', '.join(sorted(FLOW_HEADER_KEYS))))
    cur = (read_session() or {}).get('app') or {}
    f = fixture(cur)
    session_id = cur.get('bundle_id') or (cur.get('app') or {}).get('bundle_id') or (f.BUNDLE_ID if f else None)
    if selected is not None:
        session_id = selected['bundle_id']
    want = header.get('appId')
    if selected is not None and (not isinstance(want, str) or not want or (app_id and app_id != session_id)):
        raise FlowSpecError('YAML requires appId and any --app-id alias must name the selected bundle')
    alias = None
    if want != session_id:
        if app_id and (app_id == session_id or session_id is None):
            alias = {'flow': want, 'session': session_id, 'why': '--app-id'}
        elif selected is None and session_id and want and session_id.startswith(want + '.') and '.' not in session_id[len(want) + 1:]:
            alias = {'flow': want, 'session': session_id, 'why': 'a variant of the flow\'s app (bundle id + one suffix)'}
        else:
            raise FlowSpecError('appId %s: this session runs %s (--app-id %s runs the flow on it)'
                                % ('(the flow\'s)' if _member_quiet() else repr(want), session_id, session_id))
    cache, stats = {}, {'files': 1, 'commands': collections.Counter()}
    steps = flow_parse(raw, path, [path], cache, stats, header)
    for hook in ('onFlowStart', 'onFlowComplete'):
        if header.get(hook) is not None:
            if not isinstance(header[hook], list):
                raise FlowSpecError('%s is a list of commands' % hook)
            header = dict(header, **{hook: flow_parse(header[hook], path, [path], cache, stats, header)})
    if header.get('env') is not None and not isinstance(header['env'], dict):
        raise FlowSpecError('env is a map of NAME: value')
    header = dict(header, _alias=alias, _stats=stats)
    return header, steps


def _flow_file(base, rel, stack, cache, stats, where, inherited_app_id=None):
    p = (base.parent / str(rel)).resolve()
    if p in stack:
        raise FlowSpecError('%s: runFlow cycle: %s' % (where, ' -> '.join(x.name for x in stack + [p])))
    if len(stack) >= FLOW_MAX_DEPTH:
        raise FlowSpecError('%s: runFlow nesting deeper than %d' % (where, FLOW_MAX_DEPTH))
    key = (p, inherited_app_id)
    if key not in cache:
        sub_header, raw = _flow_docs(p)
        bad = set(sub_header) - FLOW_HEADER_KEYS
        if bad:
            raise FlowSpecError('%s: config key(s) %s not supported' % (p.name, '(%d)' % len(bad) if _member_quiet() else
                                                                        ', '.join(sorted(map(str, bad)))))
        if 'appId' not in sub_header:
            sub_header = dict(sub_header, appId=inherited_app_id)
        cache[key] = (sub_header, flow_parse(raw, p, stack + [p], cache, stats, sub_header))
        stats['files'] += 1
    return p, cache[key][0], cache[key][1]


def flow_parse(raw, path, stack, cache, stats, header):
    steps = []
    for n, item in enumerate(raw, 1):
        where = '%s step %d' % (path.name, n)
        if isinstance(item, str):
            cmd, arg = item, None
        elif isinstance(item, dict) and len(item) == 1:
            cmd, arg = next(iter(item.items()))
        else:
            raise FlowSpecError('%s: each step is one command (a string or a one-key map), got %r' % (where, item))
        if cmd not in COMMAND_KEYS:
            raise FlowSpecError('%s: Maestro command %r is not supported by frostline flow (supported: %s)'
                                % (where, cmd, ', '.join(sorted(COMMAND_KEYS))))
        stats['commands'][cmd] += 1
        if arg is None and cmd not in NO_ARG_OK:
            raise FlowSpecError('%s: %s needs an argument' % (where, cmd))
        st = {'n': n, 'cmd': cmd, 'arg': arg}
        dynamic = isinstance(arg, str) and '${' in arg
        if cmd in ('tapOn', 'assertVisible', 'assertNotVisible', 'copyTextFrom', 'longPressOn', 'doubleTapOn'):
            arg = _selector(cmd, arg, where)
            if 'point' in arg and cmd not in ('tapOn', 'longPressOn', 'doubleTapOn'):
                raise FlowSpecError('%s: %s takes text or id, not point' % (where, cmd))
        elif isinstance(arg, dict):
            bad = set(arg) - COMMAND_KEYS[cmd]
            if bad:
                raise FlowSpecError('%s: %s key(s) %s not supported by frostline flow (supported: %s)'
                                    % (where, cmd, ', '.join(sorted(bad)), ', '.join(sorted(COMMAND_KEYS[cmd]))))
        if cmd in ('launchApp', 'stopApp') and isinstance(arg, dict) and arg.get('appId', header.get('appId')) != header.get('appId'):
            raise FlowSpecError('%s: %s appId %r: one app per session (%s)' % (where, cmd, arg['appId'], header.get('appId')))
        if cmd == 'stopApp' and isinstance(arg, str) and arg != header.get('appId'):
            raise FlowSpecError('%s: stopApp %r: one app per session (%s)' % (where, arg, header.get('appId')))
        if cmd == 'pressKey' and not dynamic:
            key = arg.get('key') if isinstance(arg, dict) else arg
            if str(key).lower() not in FLOW_KEYS:
                try:   # lab 4 L4-0155: also the `frostline key` names and chords (Left, ctrl+left, w)
                    key_chord(key)
                except Fail:
                    raise FlowSpecError('%s: pressKey %r is not supported (supported: Enter, Backspace, Tab, Escape, Space, '
                                        'the `frostline key` names and chords such as Left or ctrl+left; Home, Lock, Volume '
                                        'and Power are device buttons the lab does not model)' % (where, key))
            if isinstance(arg, dict) and arg.get('hold') is not None:
                try:
                    parse_ms(arg['hold'], 'hold')
                except Fail as e:
                    raise FlowSpecError('%s: pressKey hold: %s' % (where, e))
        if cmd == 'scrollUntilVisible':
            if not isinstance(arg, dict) or 'element' not in arg:
                raise FlowSpecError('%s: scrollUntilVisible needs element' % where)
            arg = dict(arg, element=_selector(cmd, arg['element'], where))
            if str(arg.get('direction', 'DOWN')).upper() not in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                raise FlowSpecError('%s: scrollUntilVisible direction must be UP, DOWN, LEFT or RIGHT' % where)
        if cmd == 'extendedWaitUntil':
            if not isinstance(arg, dict) or len({'visible', 'notVisible'} & set(arg)) != 1:
                raise FlowSpecError('%s: extendedWaitUntil needs exactly one of visible / notVisible' % where)
            k = 'visible' if 'visible' in arg else 'notVisible'
            if 'appearWithin' in arg:
                if k != 'notVisible':
                    raise FlowSpecError('%s: extendedWaitUntil appearWithin requires notVisible' % where)
                if '${' not in str(arg['appearWithin']):
                    try:
                        millis, _ = parse_dur(arg['appearWithin'], 'appearWithin')
                    except Fail as e:
                        raise FlowSpecError('%s: %s' % (where, e.message)) from e
                    if not 0 < millis < float('inf'):
                        raise FlowSpecError('%s: extendedWaitUntil appearWithin must be a positive duration' % where)
            arg = dict(arg, **{k: _selector(cmd, arg[k], where)})
        if cmd == 'swipe':
            if not isinstance(arg, dict) or not ({'direction'} & set(arg) or {'start', 'end'} <= set(arg)):
                raise FlowSpecError('%s: swipe needs direction, or start and end' % where)
            if 'direction' in arg and str(arg['direction']).upper() not in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                raise FlowSpecError('%s: swipe direction must be UP, DOWN, LEFT or RIGHT' % where)
            if 'from' in arg:
                arg = dict(arg, **{'from': _selector(cmd, arg['from'], where)})
        if cmd in ('runFlow', 'retry'):
            a = {'file': arg} if isinstance(arg, str) else dict(arg)
            if ('file' in a) == ('commands' in a):
                raise FlowSpecError('%s: %s needs a file or commands (one of them)' % (where, cmd))
            if a.get('env') is not None and not isinstance(a['env'], dict):
                raise FlowSpecError('%s: %s env is a map of NAME: value' % (where, cmd))
            if cmd == 'retry':
                try:
                    if not 0 <= int(a.get('maxRetries', 1)) <= 3:
                        raise ValueError
                except (TypeError, ValueError):
                    raise FlowSpecError('%s: retry maxRetries is 0..3 (Maestro\'s bound)' % where)
            when = a.get('when')
            if isinstance(when, dict):   # YAML 1.1 reads the key `true:` as a boolean
                when = {('true' if k is True else k): v for k, v in when.items()}
            if when is not None:
                if not isinstance(when, dict) or not when or set(when) - {'visible', 'notVisible', 'platform', 'true'}:
                    raise FlowSpecError('%s: runFlow when takes visible, notVisible, platform and true' % where)
                when = dict(when)
                for k in ('visible', 'notVisible'):
                    if k in when:
                        when[k] = _selector(cmd, when[k], where + ' when')
                a['when'] = when
            if 'commands' in a:
                if not isinstance(a['commands'], list):
                    raise FlowSpecError('%s: %s commands is a list' % (where, cmd))
                st['sub'] = flow_parse(a['commands'], path, stack, cache, stats, header)
                st['base'] = path
            elif '${' in str(a['file']):
                st['base'] = path   # resolved and checked when it runs
            else:
                p, sub_header, sub = _flow_file(path, a['file'], stack, cache, stats, where, header.get('appId'))
                st.update(sub=sub, file=p, sub_env=sub_header.get('env') or {}, sub_app_id=sub_header.get('appId'))
            arg = a
        if cmd == 'openLink':
            a = {'link': arg} if isinstance(arg, str) else dict(arg)
            if not a.get('link'):
                raise FlowSpecError('%s: openLink needs a link' % where)
            arg = a
        st['arg'] = arg
        if cmd in ('launchApp', 'stopApp'):
            st['flow_app_id'] = header.get('appId')
        steps.append(st)
    return steps


def flow_point(spec, state=None, size=None):
    """Maestro point: "x,y" in points or "x%,y%" of the screen"""
    sw, sh = size or (SCREEN_W, SCREEN_H)
    parts = [p.strip() for p in str(spec).split(',')]
    if len(parts) != 2:
        raise StepFailed('point %s is not "x,y" or "x%%,y%%"' % flow_diagnostic(state or {}, spec))
    out = []
    for v, dim in zip(parts, (sw, sh)):
        out.append(float(v[:-1]) * dim / 100.0 if v.endswith('%') else float(v))
    x, y = min(max(out[0], 0), sw - 1), min(max(out[1], 0), sh - 1)
    return x, y


# An inline image inside text (RN <Text>…<Image/></Text>, any NSTextAttachment) is an
# OBJECT REPLACEMENT CHARACTER in the attributed string, and our tree label keeps it:
# A React Native app's "Connect your account" heading reads "Connect your account\u00a0\ufffc".
# Flows written on iOS match it as "Connect your account[\u00a0 ]?", so XCUITest's
# label has no U+FFFC (INFERRED from the flows passing on the iOS simulator).  Names are
# also tried with it removed; a pattern that names U+FFFC itself still sees it.
ATTACHMENT_CHAR = '\ufffc'


def _name_matches(pattern, name):
    if name is None:
        return False
    names = [name]
    if ATTACHMENT_CHAR in name and ATTACHMENT_CHAR not in pattern:
        names.append(name.replace(ATTACHMENT_CHAR, '').rstrip(' '))
    for n in names:
        if fold_label(n) == fold_label(pattern):   # lab 4 L4-0135
            return True
        try:
            if re.fullmatch(pattern, n, re.I | re.S) is not None:
                return True
        except re.error:
            return False
    return False


def flow_matches(nodes, sel):
    """visible nodes matching a selector: text = full match (case-insensitive, string or regex) of accessibilityLabel or
    visible text; id = full match of accessibilityIdentifier (RN testID). Ordered by preference: exact text first,
    buttons first, then the topmost (latest in window-level / subview order)."""
    hits = []
    anchors = {}
    for rel in MAE.RELATIONS:   # lab 4 L4-0220: Maestro relative selectors, by frames
        if rel in sel:
            found = flow_matches(nodes, sel[rel])
            if rel != 'childOf' and 'index' in sel[rel]:
                # An indexed anchor is one match, not the entire anchor pool.
                value = sel[rel]['index']
                if isinstance(value, bool) or not isinstance(value, (int, str)):
                    return []
                try:
                    index = int(value)
                except ValueError:
                    return []
                found = sorted((a for a in found if a.get('f')), key=lambda a: (a['f'][1], a['f'][0]))
                found = found[index:index+1] if index >= 0 else []
            if not found:
                return []
            # Directional membership accepts any matching anchor, independently
            # for each relation. Keep childOf's existing first-parent behavior.
            anchors[rel] = found[:1] if rel == 'childOf' else found
    for nd in nodes:
        if not nd.get('vis') or not nd.get('c'):
            continue
        if 'text' in sel:
            want_text = str(sel['text'])
            if fold_label(want_text) == fold_label(SECURE_FIELD_LABEL):
                if not (nd.get('secure') or nd.get('isSecure')):
                    continue
            elif not any(_name_matches(want_text, nd.get(k)) for k in ('label', 'text')):
                continue
        if 'id' in sel and not _name_matches(str(sel['id']), nd.get('id')):
            continue
        # lab 4 t85: `enabled: true` skips nodes the tree marks "disabled" (the AX walk's
        # UIAccessibilityTraitNotEnabled). View-walk nodes carry no state, so `enabled: false`
        # cannot be proven and stays unchecked (an app's settings screen asserts a disabled Continue).
        if sel.get('enabled') is True and nd.get('disabled'):
            continue
        if any(not nd.get('f') or not any(a.get('f') and MAE.related(nd, a, rel) for a in candidates)
               for rel, candidates in anchors.items()):
            continue
        hits.append(nd)
    if 'index' in sel:
        return hits
    want = fold_label(sel.get('text', ''))
    # lab 2 t115: a hittable match before one another view covers (XCUITest's isHittable; the tree's "hit": false)
    return sorted(hits, key=lambda nd: (nd.get('hit') is False, want not in [fold_label(nd.get(k, '')) for k in ('label', 'text')],
                                        not nd.get('button'), -nd['i']))


def _grouped_by_labelled_button(n, by_index):
    """lab 4 t127: n is grouped into a button that carries its own label. UIKit lists an accessibility element as a leaf, so Apple's
    tree has the button and not the text views inside it (React Native's accessible Pressable: Appium's "all the elements group
    into one element"); Frostline's view walk lists both. The tree does not say which containers group, so this is decided by what
    grouping does: the button's label is made of its children's text. n counts as grouped only when its own name is part of the label
    of a labelled button above it, and it is not interactive itself (a button or a field inside a card is its own element): an
    independent child of a labelled container (a "Delete" beside the card's title) stays visible, as it is on Apple."""
    if n.get('button') or n.get('field'):
        return False
    names = [fold_label(n.get(k, '')) for k in ('label', 'text') if n.get(k)]
    if not names:
        return False
    p, seen = n.get('p', -1), 0
    while p is not None and p >= 0 and seen < 64:
        a = by_index.get(p)
        if a is None:
            return False
        if a.get('button') and a.get('label'):
            whole = fold_label(a['label'])
            if any(name in whole for name in names):
                return True
        p, seen = a.get('p', -1), seen + 1
    return False


def flow_ax_tree_on():
    return os.environ.get('FROSTLINE_FLOW_AX_TREE', '0') == '1'


def _grouping_dropped(hits, nodes):
    by_index = {n.get('i'): n for n in nodes}
    return [h for h in hits if not _grouped_by_labelled_button(h, by_index)]


def _annotate_all(s, nodes, cands, per_call=64, calls=8):
    """hit_annotate for EVERY candidate (it asks the observer for at most 64 nodes a call): a candidate's place in the list never decides
    whether it is checked"""
    todo = [c for c in cands if 'hit' not in c]
    for _ in range(calls):
        if not todo:
            return
        chunk = todo[:per_call]
        hit_annotate(s, nodes, chunk)
        todo = todo[per_call:]


def _covered_ids(nodes):
    """lab 4 t127: the indexes of the nodes of ONE full hit-annotated tree (`ui-tree --all --hit`) that a dimmed modal presentation
    covers. UIKit presents a sheet, page sheet, form sheet or alert as a later `UITransitionView` in the window (a sibling above the
    presenter's) with a `UIDimmingView` for a child; every node in an earlier sibling's subtree that no touch reaches (hit false: an
    undimmed detent leaves the page hittable) is covered. DemoApp's own flows (sale-detail, whos-interested: "the presented sheet
    hides the page (and its route marker) from the accessibility tree") rely on that, as Maestro reads the tree on Apple's simulator;
    XCUITest's `exists` keeps the page (lab 2 t115), so the tree itself is not changed: only flow visibility (assertVisible,
    extendedWaitUntil, runFlow when). Nodes are named by index in this one read: nothing is matched by frame or name between reads."""
    by_parent = {}
    for n in nodes:
        by_parent.setdefault(n.get('p', -1), []).append(n)
    roots = set()
    for w in nodes:
        if w.get('p', -1) >= 0 or not str(w.get('cls', '')).endswith('Window'):
            continue
        kids = sorted(by_parent.get(w.get('i'), ()), key=lambda k: k.get('i', 0))
        at = None
        for pos, k in enumerate(kids):
            if pos and k.get('cls') == 'UITransitionView' and any(c.get('cls') == 'UIDimmingView' for c in by_parent.get(k.get('i'), ())):
                at = pos
        if at is not None:
            roots.update(k.get('i') for k in kids[:at])
    out, stack = set(), list(roots)
    while stack:
        for c in by_parent.get(stack.pop(), ()):
            if c.get('hit') is False and c.get('vis'):
                out.add(c.get('i'))
            stack.append(c.get('i'))
    return out


def flow_visible_hits(s, nodes, sel):
    """lab 4 t127, opt-in (FROSTLINE_FLOW_AX_TREE=1): (hits, nodes) of a selector as Maestro sees Apple's tree for a presented sheet:
    without (1) the nodes a dimmed modal presentation covers and (2) the views grouped into a labelled button
    (_grouped_by_labelled_button). Both are needed for DemoApp's sale-detail (the sheet's title repeats the row's text): INFERRED
    from the app's own flow comments, not yet measured with Maestro on Apple.

    Every candidate is checked, wherever it is in the list, so an `index` picks among what is really visible: when a candidate
    is not hittable, ONE full hit-annotated tree is read and the candidates, the covered nodes and the grouping are all taken from
    that snapshot, by node, never by matching frames or names between two reads. The nodes returned are the ones the hits belong to."""
    hits = flow_matches(nodes, sel)
    if not hits or not flow_ax_tree_on():
        return hits, nodes
    hits = _grouping_dropped(hits, nodes)
    if not hits:
        return hits, nodes
    _annotate_all(s, nodes, hits)
    if not any(h.get('hit') is False for h in hits):
        return hits, nodes
    try:
        snap = get_tree(s, True, ' hit').get('nodes', [])
        covered = _covered_ids(snap)
        if not covered:
            return hits, nodes
        seen = [h for h in _grouping_dropped(flow_matches(snap, sel), snap) if h.get('i') not in covered]
    except Exception:   # a visibility check never fails on the extra read: keep the plain answer
        return hits, nodes
    return seen, snap


def _tree_signature(nodes):
    """What Maestro compares for retryTapIfNoChange: the visible named elements and where they are."""
    return sorted((str(n.get('label')), str(n.get('id')), str(n.get('text')), str(n.get('value')), tuple(n.get('f') or ()),
                   bool(n.get('disabled')), bool(n.get('selected')))
                  for n in nodes if n.get('vis'))


# lab 4 t87: taps the app received and ignored. A sell button was tapped 48 ms after it appeared, while the
# order book below it was still loading (the app logged touch down/up and opened nothing); Pocket Casts' picker "Browse"
# 0.17 s after its sheet appeared, mid-presentation. Maestro waits for the app to settle before a tap; a blanket wait
# (#572) also delayed taps on the text edit menu and broke a long-press -> Select All -> type sequence. So: the display's
# own present record says whether anything changed in the last QUIET_S (no work in the app); only then wait for pixel
# quiet (a blinking caret ignored), bounded; and never for transient targets (edit menu items, keyboard keys).
TAP_QUIET_S = 0.25
EDIT_MENU_LABELS = {'Select All', 'Select', 'Copy', 'Cut', 'Paste', 'Delete', 'Look Up', 'Translate', 'Share…',
                    'Share...', 'AutoFill', 'Replace…', 'Format', 'Undo', 'Redo', 'Scan Text', 'Insert from iPhone'}
TRANSIENT_CLASSES = ('UIKBKey', 'UIKeyboard', 'EditMenu', 'UICallout', '_UIContextMenu')


def _transient_target(nd, nodes):
    """an edit-menu item or keyboard key: UI that may be gone after a wait, tapped as soon as it is there"""
    if str(nd.get('label') or '') in EDIT_MENU_LABELS:
        return True
    by_i = {n.get('i'): n for n in nodes}
    cur, hops = nd, 0
    while cur is not None and hops < 40:
        if any(c in str(cur.get('cls') or '') for c in TRANSIENT_CLASSES):
            return True
        cur, hops = by_i.get(cur.get('p')), hops + 1
    return False


# ------------------------------------------------------------------------------- waiting on the tree (lab 5 r5)
# Every wait loop used to read the whole ui-tree 3-4 times a second. A tree read walks every view on the app's main thread
# (MEASURED lab 5 r4/r5: 36-43 ms on an 833-view screen = 13-14 % of the main thread at 3.3 reads/s; 7-15 ms on 60 views).
# A view that appears, moves, hides or changes its text is drawn again, and the display counts every frame it presents
# (FRAMES/display.present), so while that count stands still a new read would return the same tree. TreeWait therefore:
#   1. reads the count (a 64-byte file read on the host; nothing runs in the app) every TREE_WAIT_CHECK_S;
#   2. reads the tree only when the count moved since BEFORE the previous read, or TREE_WAIT_FORCE_S after it (a change
#      that draws nothing, e.g. an accessibility label alone, is seen that late at worst);
#   3. while the screen keeps presenting (an animation, a scroll), spaces the reads so they take at most
#      TREE_WAIT_BUDGET of the main thread: run_ms / budget apart, never closer than the old period, never over
#      TREE_WAIT_MAX_S.
# A kit without the present record, or FROSTLINE_TREE_WAIT=0, reads on every check at the old period (rule 3 still off).
TREE_WAIT_CHECK_S = 0.1
TREE_WAIT_FORCE_S = 2.0
TREE_WAIT_BUDGET = 0.06
TREE_WAIT_MAX_S = 1.0


def present_count(s, *, pinned_frames=None):
    """the display's present count (FRAMES/display.present), or None: no record, a torn read, another layout"""
    try:
        fr = frames(s) if pinned_frames is None else pinned_frames
        data, _ = _flow_read_file(fr / 'display.present', _FLOW_PRESENT.size, nofollow=bool(pinned_frames))
        h = _FLOW_PRESENT.unpack(data)
        if h[:2] != (0x52504c46, 1) or h[2] & 1 or not h[3]:
            return None
        return h[3]
    except Exception:   # noqa: BLE001 - no record: every check reads the tree, as before
        return None


class TreeWait:
    """t = TreeWait(s, period); loop: nodes = t.nodes(); ...; if t.expired(deadline): ...; t.pause()"""

    def __init__(self, s, period=0.25, read=None, count=None, clock=None, sleep=None):
        self.s, self.period = s, period
        self._read = read or (lambda: get_tree(s))
        self._count = count or (lambda: present_count(s))
        # canon4.37.5: looked up at call time, not bound when the class is defined, so a caller (or a test) that replaces
        # time.sleep is obeyed (#684's wait-for test ran forever on #681's loop: a fake clock, a real sleep)
        self._clock = clock or (lambda: time.monotonic())
        self._sleep = sleep or (lambda d: time.sleep(d))
        self._subscribe = read is None and count is None and clock is None and sleep is None
        self.on = os.environ.get('FROSTLINE_TREE_WAIT', '1') != '0'
        self.tree, self.seen, self.at, self.run_s = None, None, None, 0.0
        self.reads = self.checks = 0
        self.fresh = False

    def _due(self, now, count):
        if self.tree is None or not self.on or count is None or self.seen is None:
            return True
        if now - self.at >= TREE_WAIT_FORCE_S:
            return True
        return count != self.seen and now - self.at >= self._gap()

    def _gap(self):
        return min(TREE_WAIT_MAX_S, max(self.period, self.run_s / TREE_WAIT_BUDGET))

    def read(self, force=False):
        """the tree: a new read when the display presented since the last one (or FORCE), else the last one"""
        self.checks += 1
        count = self._count() if self.on else None   # BEFORE the read: a frame presented during it is not missed
        now = self._clock()
        self.fresh = bool(force or self._due(now, count))
        if self.fresh:
            self.tree = self._read()
            self.reads += 1
            self.seen, self.at = count, self._clock()
            try:
                self.run_s = float(self.tree.get('run_ms') or 0) / 1000.0
            except (TypeError, ValueError):
                self.run_s = 0.0
        return self.tree

    def nodes(self, force=False):
        return self.read(force).get('nodes', [])

    def last(self):
        """the newest tree for a final answer: one more read if the last check reused an older one"""
        return self.tree if self.fresh else self.read(True)

    def pause(self):
        if self.on and self.seen is not None:
            if self._subscribe and self._clock() - self.at >= self._gap():
                result = _control_socket_call(self.s, 'present_wait', after=self.seen,
                                              timeout_ms=round(TREE_WAIT_CHECK_S * 1000))
                if result is not None:
                    return
            self._sleep(TREE_WAIT_CHECK_S)
        else:
            self._sleep(self.period)

    def stats(self):
        return {'polls': self.reads, 'checks': self.checks}


def _last_present_age(s):
    """seconds since the display last presented a frame (its present record, CLOCK_MONOTONIC), or None if unknown"""
    try:
        if session_time_scale(s) != 1:
            return None   # device time runs at another rate: no cheap comparison
        data, _ = _flow_read_file(frames(s) / 'display.present', _FLOW_PRESENT.size)
        h = _FLOW_PRESENT.unpack(data)
        if h[:2] != (0x52504c46, 1) or not h[4]:
            return None
        return (time.clock_gettime_ns(time.CLOCK_MONOTONIC) - h[4]) / 1e9
    except Exception:   # noqa: BLE001 - no record: fall back to the pixel wait
        return None


def _ready_to_tap(s, timeout):
    age = _last_present_age(s)
    if age is not None and age >= TAP_QUIET_S:
        return {'waited': False}
    t0 = time.monotonic()
    quiet = flow_settle(s, int(TAP_QUIET_S * 1000), timeout)
    return {'waited': True, 'wait_s': round(time.monotonic() - t0, 3), 'quiet': bool(quiet),
            'last_present_s': None if age is None else round(age, 3)}


def _refind(nodes, sel, fallback):
    """the selector's element in a newer tree (it may have moved while the screen settled), else FALLBACK"""
    hits = flow_matches(nodes, sel)
    k = int(sel.get('index', 0))
    return hits[k] if k < len(hits) and hits[k].get('c') else fallback


def _screen_unchanged(before, after, size=None):
    """Same content pixels, allowing only a thin blinking box (the caret of a focused field)."""
    if not before or not after or len(before) != len(after):
        return False
    sw, sh = size or screen_size(raw=before)
    if len(before) != sw * sh * 4:
        return False
    bounds = _flow_change_bounds(before, after, size=(sw, sh))
    return bounds is None or _blink_box(None, bounds) is not None


UI_TRAIT_NOT_ENABLED = 1 << 8   # UIAccessibilityTraitNotEnabled


def _node_disabled(s, nd):
    """True/False when known, None when not. Kits before lab 4 t85 mark only AX-walk nodes; a React Native view
    (RCTViewComponentView with accessibilityState.disabled) carries the trait but no mark, so with the diag verbs
    the trait is read from the latest tree's object (N:i) directly."""
    if 'disabled' in nd:
        return bool(nd['disabled'])
    if nd.get('synthetic') or 'diagverbs' not in (s.get('variant') or '').split('+'):
        return None
    try:
        r = text_cmd(s, 'objc', 'N:%d accessibilityTraits' % int(nd['i']), timeout=5)
        m = re.match(r'\((?:long|int)\) (-?\d+)', ((r.get('lines') or [{}])[0].get('result') or ''))
        return bool(int(m.group(1)) & UI_TRAIT_NOT_ENABLED) if m else None
    except Exception:
        return None


def _container_button(nd, nodes):
    """lab 4 t88: the node a tap on nd reaches. lab 2 t115's `hit_by` names it directly (also when `hit` is true: a
    label folded into its button); without it, the smallest visible button whose frame holds nd's centre."""
    if nd.get('hit_by') is not None:
        return next((b for b in nodes or () if b.get('i') == nd['hit_by'] and b is not nd), None)
    c, best = nd.get('c'), None
    if not c:
        return None
    for b in nodes or ():
        if b is nd or b.get('i') == nd.get('i') or not b.get('button') or not b.get('vis', True) or not b.get('f'):
            continue
        x, y, w, h = b['f']
        if x <= c[0] <= x + w and y <= c[1] <= y + h and (best is None or w * h < best['f'][2] * best['f'][3]):
            best = b
    return best


def _enabled_hits(s, hits, sel, nodes=()):
    """lab 4 t85: Maestro's `enabled: true` waits for an enabled match; drop hits known to be disabled.
    lab 4 t88: a label that is its own element inside a button (a React Native button's text, which iOS folds into the
    button) is as enabled as that button. Without this the wait passed on the label while the button was still disabled
    (a checkout screen's "Continue to delivery": the tap went to the disabled button and was ignored; 4.37: 6 of 16 waits)."""
    if sel.get('enabled') is not True:
        return hits
    out = []
    for h in hits[:4]:
        if h.get('hit') is False or _node_disabled(s, h) is True:   # lab 2 t115: covered (a sheet above it) = not ready
            continue
        if not h.get('button'):
            b = _container_button(h, nodes)
            if b is not None and _node_disabled(s, b) is True:
                continue
        out.append(h)
    return out + hits[4:]


FLOW_UNCOVER_S = 4.0    # a selector's element under the keyboard: wait this long (app time) for the keyboard to leave


def flow_uncovered(s, sel, nd, nodes, state, cmd='tapOn'):
    """lab 5 r8: a flow never presses the keyboard in place of its element (tap-label's canon4.24 rule, which flows lacked).
    MEASURED on a map app's search, 3 of 9 runs: the result row "Fly to Factory Town" was in the tree at (201, 638) with
    the keyboard still up over it; tapOn pressed there, UIKit hit-tested UIKeyboardLayoutStar in UIRemoteKeyboardWindow, a
    letter was typed into the search field, the row went away and nothing flew. The step said passed.
    Waits FLOW_UNCOVER_S for the element to be clear of the keyboard, then fails with what to do. `allowOccluded: true`
    presses anyway. -> (element, nodes, seconds waited or None)"""
    if sel.get('allowOccluded') is True:
        return nd, nodes, None
    why = _covered(nodes, nd, occluders(nodes))
    if not why:
        return nd, nodes, None
    t0 = time.time()
    deadline = t0 + FLOW_UNCOVER_S * session_time_scale(s)
    tw = TreeWait(s, 0.3)
    k = int(sel.get('index', 0))
    while True:
        nodes = (tw.last() if time.time() >= deadline else tw.read()).get('nodes', [])
        hits = _enabled_hits(s, flow_matches(nodes, sel), sel, nodes)
        cur = hits[k] if k < len(hits) else None
        if cur is not None:
            why = _covered(nodes, cur, occluders(nodes)) or None
            if not why:
                return cur, nodes, round(time.time() - t0, 2)
        if time.time() >= deadline:
            raise StepFailed('%s: %s is under the %s and stayed there for %.0f s; a press at its place would go to the %s, not to it. '
                             'Dismiss the keyboard first (pressKey: Enter, or drag the content under it), or set allowOccluded: true'
                             % (cmd, flow_diagnostic(state, {x: v for x, v in sel.items() if x in ('text', 'id', 'index')}),
                                why or 'keyboard', FLOW_UNCOVER_S, why or 'keyboard'))
        tw.pause()


def flow_find(s, sel, timeout):
    deadline = time.time() + timeout * session_time_scale(s)   # lab 5 r5: flow timeouts are app time, like every other wait
    tw = TreeWait(s, 0.3)   # lab 5 r5
    while True:
        nodes = (tw.last() if time.time() >= deadline else tw.read()).get('nodes', [])
        m = flow_matches(nodes, sel)
        if m and 'index' not in sel:   # lab 2 t115: a hittable match first (stable: the selector's own order otherwise)
            hit_annotate(s, nodes, m[:8])
            m = sorted(m, key=lambda nd: nd.get('hit') is False)
        hits = _enabled_hits(s, m, sel, nodes)
        if hits:
            k = int(sel.get('index', 0))
            if k < len(hits):
                return hits[k], nodes
        if time.time() >= deadline:
            return None, nodes
        tw.pause()


def describe(nd):
    return {'label': nd.get('label') or nd.get('text'), 'id': nd.get('id'), 'cls': nd.get('cls'), 'c': nd.get('c'), 'f': nd.get('f')}


# Same v1 wire contract as frostline_record/view; no recorder lifecycle dependency.
_FLOW_PRESENT = struct.Struct('<IIQQQddIIII')


def _flow_read_file(path, limit, *, nofollow=False):
    import stat
    # Validate the opened object, not a path checked before a possible swap.
    # NONBLOCK prevents FIFO open from waiting before fstat can reject it.
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(path, flags | (os.O_NOFOLLOW if nofollow else 0))
    try:
        identity = os.fstat(fd)
        if not stat.S_ISREG(identity.st_mode):
            raise OSError('capture source is not a regular file')
        data = os.read(fd, limit)
    finally:
        os.close(fd)
    current = path.lstat() if nofollow else path.stat()
    key = [identity.st_dev, identity.st_ino]
    if key != [current.st_dev, current.st_ino]:
        raise OSError('source replaced during read')
    return data, key


def flow_frame(s):
    """Bounded equal-even-sequence snapshot. No advancing-count requirement.

    Reopen each time to observe replacement, unlike the long-lived recorder mmap.
    A stable counter establishes coherence, not producer liveness. v1 has no boot
    UUID: an in-place restart that overtakes all previous counters is undetectable.
    """
    fr = frames(s)
    sw, sh = screen_size(s) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H)
    fb = sw * sh * 4
    meta = {'quality': 'unavailable', 'source': None, 'producer_health': 'unknown', 'torn_attempts': 0}
    for attempt in range(3):
        meta['attempts'] = attempt + 1
        try:
            before, hi = _flow_read_file(fr / 'display.present', _FLOW_PRESENT.size)
            if len(before) != _FLOW_PRESENT.size:
                return None, dict(meta, quality='metadata-unavailable')
            h = _FLOW_PRESENT.unpack(before)
            meta.update(seq_before=h[2], count=h[3], present_ns=h[4])
            if h[:2] != (0x52504c46, 1) or not h[3] or not h[4]:
                return None, dict(meta, quality='metadata-unavailable')
            if (h[7], h[8]) != (sw, sh):
                return None, dict(meta, quality='wrong-size')
            if h[2] & 1:
                meta['quality'] = 'torn'
                meta['torn_attempts'] += 1
                continue
            raw, fi = _flow_read_file(fr / 'display.rgba', fb + 1)
            after, hj = _flow_read_file(fr / 'display.present', _FLOW_PRESENT.size)
            meta.update(source={'present': hi, 'rgba': fi}, seq_after=(
                _FLOW_PRESENT.unpack(after)[2] if len(after) == _FLOW_PRESENT.size else None))
            current_fb = (fr / 'display.rgba').stat()
            if before != after or hi != hj or fi != [current_fb.st_dev, current_fb.st_ino]:
                meta['quality'] = 'torn'
                meta['torn_attempts'] += 1
                continue
            if len(raw) != fb:
                return None, dict(meta, quality='wrong-size')
            return raw, dict(meta, quality='valid')
        except OSError:
            return None, dict(meta, quality='missing')
    return None, meta


def _flow_change(previous, raw, size=None):
    """Diagnostic only: exact RGBA pixel bounds, exclusive right/bottom."""
    if previous is None:
        return None
    sw, sh = size or (screen_size(raw=raw) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H))
    row_bytes = sw * 4
    count, x0, y0, x1, y1 = 0, sw, sh, 0, 0
    for y in range(STATUS_ROWS, sh):
        start = y * row_bytes
        if previous[start:start + row_bytes] == raw[start:start + row_bytes]:
            continue
        for x in range(sw):
            i = start + x * 4
            if previous[i:i + 4] != raw[i:i + 4]:
                count += 1
                x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x + 1), max(y1, y + 1)
    return {'pixels': count, 'bounds': [x0, y0, x1, y1] if count else None}


# A blinking text caret (iOS fades it on a ~1 s cycle, so it changes several
# times per second) keeps a thin column of pixels changing forever, and an exact
# "no pixel changed" wait never settles while a text field has focus (a React Native app
# quick-help 27.2: 32 changes in 5 s, every one inside [85,497,87,521]).  Changes
# confined to one thin, fixed box (a caret or an underline cursor) do not reset the
# quiet timer; any change outside the box still does.  FROSTLINE_PIXEL_QUIET_MASK=0
# turns this off.
BLINK_THIN, BLINK_LONG, BLINK_SLACK = 4, 64, 2


def _flow_change_bounds(previous, raw, max_rows=BLINK_LONG, size=None):
    """Exclusive [x0,y0,x1,y1] of changed content pixels, or 'large' when more
    than max_rows rows changed (never a caret; skip the per-pixel scan)."""
    sw, sh = size or (screen_size(raw=raw) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H))
    row_bytes = sw * 4
    rows = [y for y in range(STATUS_ROWS, sh)
            if previous[y * row_bytes:(y + 1) * row_bytes] != raw[y * row_bytes:(y + 1) * row_bytes]]
    if not rows:
        return None
    if rows[-1] - rows[0] + 1 > max_rows:
        return 'large'
    x0, x1 = sw, 0
    for y in rows:
        a, b = previous[y * row_bytes:(y + 1) * row_bytes], raw[y * row_bytes:(y + 1) * row_bytes]
        lo = next(x for x in range(sw) if a[x * 4:x * 4 + 4] != b[x * 4:x * 4 + 4])
        hi = next(x for x in range(sw - 1, -1, -1) if a[x * 4:x * 4 + 4] != b[x * 4:x * 4 + 4])
        x0, x1 = min(x0, lo), max(x1, hi + 1)
    return [x0, rows[0], x1, rows[-1] + 1]


def _blink_box(mask, bounds):
    """New mask if bounds is a thin box that fits the existing mask (or starts one)."""
    if not isinstance(bounds, list):
        return None
    if mask is not None:
        m = mask
        inside = (bounds[0] >= m[0] - BLINK_SLACK and bounds[1] >= m[1] - BLINK_SLACK and
                  bounds[2] <= m[2] + BLINK_SLACK and bounds[3] <= m[3] + BLINK_SLACK)
        if not inside:
            return None
        bounds = [min(m[0], bounds[0]), min(m[1], bounds[1]), max(m[2], bounds[2]), max(m[3], bounds[3])]
    w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
    return bounds if min(w, h) <= BLINK_THIN and max(w, h) <= BLINK_LONG else None


# flow-speed r1 (MEASURED lab-g1 4.37.12, Settings flow under a step profiler: the post-tap settle was 0.72-2.11 s of each
# 0.97-2.24 s tapOn, and waitForAnimationToEnd took 1.0-1.44 s right after a tap that had already settled):
# r2 (review of #1199, then MEASURED on g1: a tree-confirmed 250 ms tap settle cut tapOn 2.09 -> 1.91 s but the next
# waitForAnimationToEnd grew 1.03 -> 1.49 s, the tap ended between animation phases): the tap settle is the old 500 ms again.
#  - quiet_floor: the quiet that already passed counts. The window starts at the display's last present (its present record),
#    never before quiet_floor. r2: the floor is the end of the HID input of the PREVIOUS STEP of this flow, only when that step
#    was a tap whose own settle then watched every frame and settled, in the same app generation (state['_settle_floor']); any other step in between (observer inputText,
#    a relaunch, an assertion) clears it, and without it the wait samples fresh as before.
# FROSTLINE_FLOW_FAST_SETTLE=0: off (the old settle).


def _ui_generation(s):
    """the app generation a settle floor belongs to: the frames directory and the app pid it names (no process checks)"""
    try:
        return str(s['frames']), (Path(s['frames']) / 'client-pid.txt').read_text().strip()
    except (OSError, KeyError, TypeError):
        return None


def _settle_after_flow_tap(s, state):
    sent = time.monotonic()
    evidence = {}
    if flow_settle(s, evidence=evidence):
        counts = evidence.get('counts')
        if counts and not any(counts[kind] for kind in ('missing', 'torn', 'restart')):
            state['_settle_floor'] = (_ui_generation(s), sent)


def flow_settle(s, ms=500, timeout=3.0, *, evidence=None, trace=False, clock=None, frame=None, quiet_floor=None):
    """Return a bool for sampled raw-RGBA quiet; timeout remains nonfatal.

    Clock and sampler overrides are local to this call. The cache-build
    watchdog also uses the module clock, so replacing it in tests can advance
    the detector's deadline from another thread.
    Optional evidence is filled in-place. Diagnostics retain no raw frames and
    cap at 128 records and 8 MiB serialized, including the final summary.
    """
    clock = time if clock is None else clock
    sample = flow_frame if frame is None else frame
    start = clock.monotonic()
    deadline = start + timeout
    last = since = previous = prior_source = None
    last_change = None
    best = quiet = 0.0
    counts = dict(valid=0, missing=0, torn=0, restart=0, changes=0)
    records, trace_bytes, dropped = [], 0, 0
    meta = {'quality': 'unavailable', 'source': None, 'producer_health': 'unknown'}
    settled = False
    use_mask = os.environ.get('FROSTLINE_PIXEL_QUIET_MASK', '1') != '0'
    sw, sh = screen_size(s) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H)
    fb = sw * sh * 4
    row_bytes = sw * 4
    mask, masked, prev_raw = None, 0, None
    seeded = None
    if os.environ.get('FROSTLINE_FLOW_FAST_SETTLE', '1') == '0':
        quiet_floor = None
    while clock.monotonic() < deadline:
        begin = clock.monotonic()
        wall_begin = clock.time() if trace else None
        raw, meta = sample(s)
        now = clock.monotonic()
        torn_attempts = meta.get('torn_attempts', 0)
        if torn_attempts:
            quiet_floor = None
            counts['torn'] += torn_attempts
            last = since = previous = None
        valid = raw is not None and len(raw) == fb and meta['quality'] == 'valid'
        restarted = False
        cur = None
        change = None
        if valid:
            counts['valid'] += 1
            source = (meta['source'], meta['count'], meta['present_ns'], meta['seq_before'])
            restarted = prior_source is not None and (source[0] != prior_source[0] or
                any(source[i] < prior_source[i] for i in (1, 2, 3)))
            prior_source = source
            if restarted:
                quiet_floor = None
                counts['restart'] += 1
                last = since = previous = None
            if last is None:
                prev_raw = None
            cur = content_sha(raw, w=sw) if 'content_sha' in globals() else hashlib.sha256(raw[STATUS_ROWS * row_bytes:]).hexdigest()
            if last is None or cur != last:
                box = (_blink_box(mask, _flow_change_bounds(prev_raw, raw, size=(sw, sh)))
                       if use_mask and last is not None and prev_raw is not None else None)
                if box is not None:
                    mask, masked = box, masked + 1
                else:
                    if last is not None:
                        counts['changes'] += 1
                        last_change = now - start
                    since = now
                    if last is None and quiet_floor is not None and not counts['changes'] and seeded is None:
                        # flow-speed r1: the first frame of this settle has been on screen since its present (device clock =
                        # CLOCK_MONOTONIC at time scale 1), but the window never opens before quiet_floor
                        try:
                            shown = float(meta.get('present_ns')) / 1e9
                        except (TypeError, ValueError):
                            shown = None
                        if shown is not None and shown <= now:
                            since = seeded = min(now, max(quiet_floor, shown))
            prev_raw = raw
            quiet = now - since
            best = max(best, quiet)
            if trace and len(records) < 128:
                change = _flow_change(previous, raw)
            last = cur
            previous = raw if trace else None
            settled = quiet >= ms / 1000.0 and now <= deadline
        else:
            quiet_floor = None
            if meta['quality'] != 'torn' or not torn_attempts:
                counts['torn' if meta['quality'] == 'torn' else 'missing'] += 1
            last = since = previous = prev_raw = None
            quiet = 0.0
        if trace:
            if len(records) < 128:
                rgb = None
                if valid:
                    region = raw[STATUS_ROWS * row_bytes:]
                    rgb = hashlib.sha256(region[0::4] + region[1::4] + region[2::4]).hexdigest()
                record = dict(begin=begin, end=now, wall_begin=wall_begin, wall_end=clock.time(), elapsed=now-start,
                              full_rgba_sha256=hashlib.sha256(raw).hexdigest() if valid else None,
                              status_rgba_sha256=hashlib.sha256(raw[:STATUS_ROWS*row_bytes]).hexdigest() if valid else None,
                              capture=meta, restart=restarted, rgba_sha256=cur, rgb_sha256=rgb,
                              change=change, quiet_ms=round(quiet*1000, 3), last_change_elapsed=last_change)
                size = len(json.dumps(record).encode()) + 2
                if trace_bytes + size <= 8 * 1024 * 1024 - 16384:
                    records.append(record)
                    trace_bytes += size
                else:
                    dropped += 1
            else:
                dropped += 1
        if settled:
            break
        clock.sleep(max(0, min(.05, deadline - clock.monotonic())))
    reason = ('quiet' if settled else 'capture-unavailable' if counts['missing'] or counts['torn'] or counts['restart']
              else 'content-changed' if counts['changes'] else 'deadline')
    if evidence is not None:
        evidence.update(reason=reason, achieved_quiet_ms=round(best*1000, 3),
                        final_quiet_ms=round(quiet*1000, 3), last_change_elapsed=last_change,
                        elapsed=clock.monotonic()-start, counts=counts,
                        region=[0, STATUS_ROWS, sw, sh], source=meta,
                        quiet_ms=ms, timeout_ms=timeout*1000)
        if seeded is not None:
            evidence['quiet_seeded_s'] = round(start - seeded, 3) if seeded < start else 0.0
        if mask is not None:
            evidence['masked'] = dict(bounds=mask, changes=masked, why='thin blinking region (text caret)')
        if trace:
            evidence['trace'] = dict(records=records, truncated=bool(dropped), dropped=dropped,
                                     record_bytes=trace_bytes, max_records=128, max_bytes=8*1024*1024)
    return settled

SWIPE_VECTORS = {'UP': ((0.5, 0.7), (0.5, 0.3)), 'DOWN': ((0.5, 0.3), (0.5, 0.7)),
                 'LEFT': ((0.9, 0.5), (0.1, 0.5)), 'RIGHT': ((0.1, 0.5), (0.9, 0.5))}


def flow_swipe(s, direction, duration=400, origin=None):
    sw, sh = screen_size(s)
    (ax, ay), (bx, by) = SWIPE_VECTORS[direction]
    x0, y0, x1, y1 = ax * sw, ay * sh, bx * sw, by * sh
    if origin:
        dx, dy = x1 - x0, y1 - y0
        x0, y0 = origin
        x1, y1 = min(max(x0 + dx, 1), sw - 2), min(max(y0 + dy, 1), sh - 2)
    send_plan(s, plan_swipe(x0, y0, x1, y1, duration), timeout=10 + duration / 1000.0 * session_time_scale(s))
    return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]


def flow_diagnostic(state, value):
    """Remove secrets from actual values before repr escaping or truncating them."""
    red = state.get('_redact', lambda value: value)
    return str(red(value))[:300]


_FLOW_RECORDERS = set()


def _flow_cancel(signum, frame):
    raise SystemExit(128 + signum)


def _supervise_flow_recording(control, out, args, session, redact):
    """Linux CLI-only ownership boundary. No shared process discovery.

    The supervisor is a subreaper and retains its worker's zombie until the
    group has been killed, so that group's ID cannot be reused. The recorder
    and encoder must not detach from this private process group. SIGKILL of
    the supervisor itself is outside this guarantee.
    """
    import ctypes
    import select
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError('cannot establish recording subreaper')
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ready_r, ready_w = os.pipe()
    worker = os.fork()
    if worker == 0:
        os.close(control)
        os.close(ready_r)
        code = 1
        try:
            os.setpgid(0, 0)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.write(ready_w, b'1')
            os.close(ready_w)
            if (read_session() or {}).get('id') != session.get('id'):
                raise Fail('session', 'recording session changed before start')
            result = cmd_record(args, session=session, redact=redact)
            code = 0 if result.get('ok') else 1
        except BaseException as exc:
            result = {'ok': False, 'error': str(exc)}
        try:
            (out / 'flow-recorder-result.json').write_text(json.dumps(redact(result)))
        finally:
            os._exit(code)
    os.close(ready_w)
    grouped = False
    code = 1
    try:
        # Handshake ensures killpg cannot precede worker group creation.
        grouped = os.read(ready_r, 1) == b'1'
        while not os.waitid(os.P_PID, worker, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            if select.select([control], [], [], .05)[0]:
                break
    finally:
        os.close(ready_r)
        if grouped:
            os.killpg(worker, signal.SIGKILL)
        else:
            os.kill(worker, signal.SIGKILL)
        # All adopted descendants belong to this dedicated supervisor.
        while True:
            try:
                pid, status = os.waitpid(-1, 0)
                if pid == worker:
                    code = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                break
        os.close(control)
    return code if code >= 0 else 1


class _FlowRecorder:
    """A fork of the authorized flow, with a pinned session and private output.

    No CLI flag or environment variable can opt into this handoff. The parent
    owns/reaps the exact child before publishing its output scratch.
    """
    def __init__(self, out, session, redact):
        self.out = Path(out)
        self.out.mkdir(mode=0o700)
        # lab 5 r6: a flow whose screen never changes still gets its (one-frame) recording; the flow's own steps judge it
        args = parser().parse_args(['record', str(out), '--seconds', '600', '--video', '--max-mb', '4096', '--min-frames', '1',
                                    '--quiet'])
        # A pipe detects parent death without the prctl installation/reparenting
        # race. Only the controlling parent retains the write end.
        read_fd, self.control = os.pipe()
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
        try:
            self.pid = os.fork()
        except BaseException:
            os.close(read_fd)
            os.close(self.control)
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            raise
        if self.pid == 0:
            os.close(self.control)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            os.setsid()
            with open(os.devnull, 'r+b') as quiet:
                for fd in (0, 1, 2):
                    os.dup2(quiet.fileno(), fd)
            os.closerange(3, read_fd)
            os.closerange(read_fd + 1, os.sysconf('SC_OPEN_MAX'))
            code = 1
            try:
                code = _supervise_flow_recording(read_fd, self.out, args, session, redact)
            finally:
                os._exit(code)
        os.close(read_fd)
        self.status = None
        _FLOW_RECORDERS.add(self)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def poll(self):
        if self.pid is not None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid, self.status = None, os.waitstatus_to_exitcode(status)
        return self.status

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while self.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        return self.poll()

    def stop(self):
        error = None
        try:
            (self.out / 'stop').touch()
            if self.wait(65) is None:
                error = 'recording completion timed out'
        except OSError:
            error = 'could not request recording completion'
        finally:
            # Closing the lease asks the supervisor to kill and reap every
            # owned worker before the caller can publish or remove scratch.
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
            try:
                if self.control is not None:
                    os.close(self.control)
                    self.control = None
                if self.pid is not None:
                    _, status = os.waitpid(self.pid, 0)
                    self.pid, self.status = None, os.waitstatus_to_exitcode(status)
                _FLOW_RECORDERS.discard(self)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        try:
            result = json.loads((self.out / 'flow-recorder-result.json').read_text())
        except (OSError, ValueError):
            result = {'ok': False, 'error': 'recording ended without a completion result'}
        if self.status != 0 or error:
            result['ok'] = False
        if error:
            result['error'] = error
        return result


def flow_stop_recording(state):
    recorder = state['recording']
    result = recorder.stop()
    state.pop('recording')
    if not result.get('ok'):
        raise StepFailed('recording: ' + flow_diagnostic(state, result.get('error') or result.get('why') or 'recorder failed'))
    return result


FLOW_STRICT_ACTIONS = ('tapOn', 'doubleTapOn', 'longPressOn', 'swipe', 'twoFingerRotate', 'scroll', 'inputText', 'eraseText', 'pressKey', 'back')


FOCUSED_TAP_NOTE = 'The selected text field already had focus.'


def flow_field_at_point(s, x, y):
    """the topmost visible node whose frame holds the point, only when it is an unoccluded text field (a strict tapOn by
    point on a field that already has focus is not a no-effect failure, unless another view covers that point)"""
    try:
        nodes = get_tree(s, forget=True).get('nodes', [])
    except Fail:
        return None
    hits = [n for n in nodes if n.get('vis') is not False and not n.get('synthetic')
            and n.get('f') and n['f'][0] <= x <= n['f'][0] + n['f'][2] and n['f'][1] <= y <= n['f'][1] + n['f'][3]]
    if not hits:
        return None
    top = hits[-1]
    return top if top.get('field') else None


def flow_field_already_focused(s, nd):
    """Match the observer's first responder to the selected field in the full native tree."""
    cls = nd.get('cls')
    if not (cls and nd.get('field')) or nd.get('disabled') or nd.get('hit') is False or nd.get('synthetic'):
        return False
    try:
        focus = text_cmd(s, 'query', timeout=0.5, forget=True)
        if not (focus.get('still_first_responder') and focus.get('status') == 'ok'
                and cls in (focus.get('responder'), focus.get('field_class'))):
            return False
        tree = get_tree(s, all_nodes=True, extra=' noweb', forget=True)
    except Fail:
        return False
    if tree.get('truncated') or nd.get('f') is None:
        return False
    nodes = tree.get('nodes', [])
    fields = [n for n in nodes if n.get('field') and n.get('cls') == cls and not n.get('synthetic')]
    if len(fields) > 1:
        # UIKit attaches the visible field editor to the active text field. When
        # several fields share a responder class, require a unique editor owner.
        editors = {n.get('p') for n in nodes if n.get('cls') == 'UIFieldEditor' and n.get('vis') and not n.get('synthetic')}
        fields = [n for n in fields if n.get('i') in editors]
    return len(fields) == 1 and fields[0].get('f') == nd['f']


def _note_field_cls(out, state):
    """flow-speed r2: remember the class of the text input a tap or long press hit (the pace hint of a secret inputText)"""
    el = out.get('element') if isinstance(out, dict) else None
    cls = el.get('cls') if isinstance(el, dict) else None
    if cls and ('TextField' in cls or 'TextView' in cls):
        state['_field_cls'] = cls
    return out


def flow_step(s, st, out_dir, state):
    """one step; with `flow --strict` (lab 5 r7) an input step after which the screen's pixels are the same fails as
    no-effect instead of passing: the tap that landed on nothing stops the flow at its own row, not three steps later"""
    if not state.get('strict') or st['cmd'] not in FLOW_STRICT_ACTIONS or (isinstance(st['arg'], dict) and st['arg'].get('optional')):
        return _note_field_cls(_flow_step(s, st, out_dir, state), state)
    try:
        before = frame_bytes(live_session(need_ready=False))
    except Fail:
        before = None
    out = _note_field_cls(_flow_step(s, st, out_dir, state), state)
    try:
        after = frame_bytes(live_session(need_ready=False))
    except Fail:
        after = None
    unchanged = _screen_unchanged(before, after) if before and after else None
    focused = out.pop('_already_focused', False) if isinstance(out, dict) else False
    if unchanged and not focused:
        raise StepFailed('no effect: the screen is the same after %s (--strict); is the target there, uncovered and enabled?' % st['cmd'])
    if isinstance(out, dict):
        out['effect'] = {'screen_changed': None if unchanged is None else not unchanged}
        if unchanged and focused:
            out['effect'].update(already_focused=True, note=FOCUSED_TAP_NOTE)
    return out


def _flow_step(s, st, out_dir, state):
    cmd, arg = st['cmd'], st['arg']
    if cmd != 'waitForAnimationToEnd':   # flow-speed r2: a settle floor belongs to the step right before the wait only
        state.pop('_settle_floor', None)
    if cmd in (*FLOW_STRICT_ACTIONS, 'launchApp', 'stopApp', 'openLink', 'scrollUntilVisible'):
        _control_check(s or state.get('session') or read_session())
    if state.get('launch_failed'):
        raise StepFailed('launchApp failed; no further actions are allowed')
    if cmd in ('launchApp', 'stopApp', 'openLink'):
        state.pop('_field_cls', None)   # flow-speed r2: the pace hint belongs to the screen it was tapped on
    if cmd in ('launchApp', 'stopApp') and 'flow_app_id' in state and st.get('flow_app_id') != state['flow_app_id']:
        raise StepFailed('nested flow appId conflicts with the selected flow')
    a = arg if isinstance(arg, dict) else {}
    if cmd == 'launchApp':
        cur = read_session()
        if not cur or cur.get('state') in ('ended', 'failed') or not supervisor_alive(cur):
            if IN_RUN:
                raise StepFailed('launchApp: a code-mode run does not start a session that would outlive it; '
                                 'start one first with frostline up')
            # Use the public parser: launch options evolve beyond this flow adapter.
            argv = ['up', '--timeout', '240']
            selected = state.get('launch_selection')
            if 'launch_selection' in state and selected is None:
                raise StepFailed('YAML cold launch requires --app; the previous session is no longer active')
            if selected and selected.get('app'):
                argv += ['--app', selected['app']]
            if state.get('launch_variant') is not None:
                argv += ['--variant', state['launch_variant']]
            if a.get('clearState'):
                argv.append('--clear-state')
            state['launch_failed'] = True
            up_args = parser().parse_args(argv)
            if selected and selected.get('app') and MULTI and not USERS.is_admin(CALLER):
                up_args._flow_app_selection = selected['app']
            res = _launch_up(up_args)
            if not res.get('ok', False):
                raise StepFailed('launchApp: ' + flow_diagnostic(state, res.get('error') or 'launch failed'))
            state['session'] = live_session()
            state['launch_failed'] = False
            return {'started': res.get('session'), 'up_s': res.get('up_s')}
        selected = state.get('launch_selection')
        if selected:
            app = cur.get('app') or {}
            default = fixture(cur) if not selected.get('app') else None
            current_id = app.get('bundle_id') or (default.BUNDLE_ID if default else None)
            if current_id != selected['bundle_id'] or (selected.get('app') and
                    Path(app.get('source') or '').resolve() != Path(selected['app']).resolve()):
                raise StepFailed('launchApp: active target changed; cross-app switching is unsupported')
        if state.get('launch_variant') is not None and state['launch_variant'] != cur.get('variant'):
            raise StepFailed('launchApp: active variant differs from --variant')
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
    if cmd == 'stopApp':   # lab 4 L4-0220: the next launchApp / openLink starts the app again
        state['stopped'] = True
        return {'stopped': True, 'note': 'the app is relaunched by the next launchApp or openLink'}
    if state.get('stopped') and cmd not in ('openLink', 'startRecording', 'stopRecording', 'assertTrue'):
        raise StepFailed('the app was stopped by stopApp (launchApp starts it again)')
    s = state.get('session') or live_session()
    state['session'] = s
    if cmd == 'openLink':   # lab 4 L4-0220
        return flow_open_link(s, a, state)
    if cmd == 'copyTextFrom':
        nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S)
        if not nd:
            raise StepFailed('copyTextFrom: no visible element matches %s' % flow_diagnostic(state, {k: v for k, v in arg.items() if k in ('text', 'id', 'index')}))
        state['copied'] = str(nd.get('value') or nd.get('text') or nd.get('label') or '')
        return {'copied_chars': len(state['copied']), 'element': {'id': nd.get('id'), 'cls': nd.get('cls')}}
    if cmd in ('longPressOn', 'doubleTapOn'):
        sz = screen_size(s)
        if 'point' in arg:
            x, y = flow_point(arg['point'], state, size=sz)
            nd = None
        else:
            nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S)
            if not nd:
                raise StepFailed('%s: no visible element matches %s' % (cmd, flow_diagnostic(state, {k: v for k, v in arg.items() if k in ('text', 'id', 'index')})))
            nd, nodes, _ = flow_uncovered(s, arg, nd, nodes, state, cmd)   # lab 5 r8
            x, y = nd['c']
        o = scene_orientation(s)
        dx, dy = to_display(o, x, y, size=sz)
        plan = plan_tap(dx, dy, hold_ms=FLOW_LONG_PRESS_MS) if cmd == 'longPressOn' else \
            [step(STEP_DOWN, dx, dy, 50), step(STEP_UP, dx, dy, 100), step(STEP_DOWN, dx, dy, 50), step(STEP_UP, dx, dy, 0)]
        send_plan(s, plan, timeout=10 + FLOW_LONG_PRESS_MS / 1000.0)
        flow_settle(s)
        return dict({'tap': [x, y]}, **({'element': describe(nd)} if nd else {}))
    if cmd == 'startRecording':
        name = re.sub(r'[^0-9A-Za-z._-]', '_', str(a.get('path') if isinstance(arg, dict) else arg))
        rec_dir = out_dir / ('recording-' + name)
        if state.get('recording'):
            raise StepFailed('startRecording while a recording is active')
        recorder = _FlowRecorder(rec_dir, s, state.get('_redact', lambda value: value))
        state['recording'] = recorder
        deadline = time.monotonic() + 5
        while recorder.poll() is None and time.monotonic() < deadline:
            if (rec_dir / 'frames').exists() or (rec_dir / 'frames.raw').exists():
                return {'recording': str(rec_dir), 'started': True}
            time.sleep(0.05)
        if recorder.poll() is None:
            flow_stop_recording(state)
            raise StepFailed('startRecording: recorder did not become ready within 5 seconds')
        if recorder.status != 0:
            flow_stop_recording(state)
        return {'recording': str(rec_dir), 'completed': True}
    if cmd == 'stopRecording':
        if not state.get('recording'):
            raise StepFailed('stopRecording without startRecording')
        r = flow_stop_recording(state)
        return {'frames': r.get('frames'), 'out': r.get('out'), 'video': r.get('video')}
    if cmd == 'tapOn':
        if 'point' in arg:
            x, y = flow_point(arg['point'], state, size=screen_size(s))
            focused = False
            if state.get('strict') and not arg.get('optional') and not arg.get('allowOccluded'):
                # tooling r31: a tap by point on the field that already has focus is not a no-effect failure (checked before tap)
                nd = flow_field_at_point(s, x, y)
                focused = nd is not None and flow_field_already_focused(s, nd)
            send_plan(s, plan_tap(x, y))
            _settle_after_flow_tap(s, state)
            out = {'tap': [round(x, 1), round(y, 1)]}
            if focused:
                out['_already_focused'] = True
            return out
        nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S)
        if not nd:
            raise StepFailed('no visible element matches %s within %.0f s; visible: %s'
                             % (flow_diagnostic(state, {k: v for k, v in arg.items() if k in ('text', 'id', 'index')}), FLOW_LOOKUP_S,
                                flow_diagnostic(state, [x['label'] for x in compact(nodes)][:40])))
        ready = None
        if not _transient_target(nd, nodes):
            ready = _ready_to_tap(s, float(arg.get('waitToSettleTimeoutMs', 2000)) / 1000.0)
            if ready['waited']:
                nodes = get_tree(s).get('nodes', [])
                nd = _refind(nodes, arg, nd)
        nd, nodes, uncovered_s = flow_uncovered(s, arg, nd, nodes, state)   # lab 5 r8: never the keyboard instead of the element
        x, y = nd['c']
        focused = (state.get('strict') and not arg.get('optional')
                   and not arg.get('allowOccluded') and flow_field_already_focused(s, nd))
        retry = not focused and arg.get('retryTapIfNoChange', True) is not False
        before = flow_frame(s)[0] if retry else None
        send_plan(s, plan_tap(x, y))
        _settle_after_flow_tap(s, state)
        out = {'tap': [x, y], 'element': describe(nd)}
        if focused:
            out['_already_focused'] = True
        if ready and ready['waited']:
            out['ready'] = ready
        if uncovered_s is not None:
            out['waited_for_keyboard_s'] = uncovered_s
        # lab 4 t85: Maestro's tapOn defaults retryTapIfNoChange to true: when the hierarchy is the same after the
        # tap settles, it taps once more. A button that becomes enabled a moment after its input is filled (a React Native app
        # "Text me a code") ignores the first tap; Maestro's retry is what makes such flows pass on iOS. Our tree has
        # less state than XCUITest's (no checked/enabled on plain views), so the screen's pixels must be unchanged too:
        # a checkbox that only redraws is never tapped twice (a blinking caret does not count as a change).
        if retry and before:
            after = get_tree(s).get('nodes', [])
            if _screen_unchanged(before, flow_frame(s)[0]) and _tree_signature(after) == _tree_signature(nodes):
                again, _ = flow_find(s, arg, 0)
                if again:
                    x, y = again['c']
                    send_plan(s, plan_tap(x, y))
                    state.pop('_settle_floor', None)
                    _settle_after_flow_tap(s, state)
                    out.update(retried=True, tap=[x, y])
        return out
    if cmd in ('assertVisible', 'assertNotVisible') or cmd == 'extendedWaitUntil':
        if cmd == 'extendedWaitUntil':
            want = 'visible' in arg
            sel = arg['visible'] if want else arg['notVisible']
            timeout = float(arg.get('timeout', 10000)) / 1000.0
        else:
            want, sel, timeout = cmd == 'assertVisible', arg, FLOW_LOOKUP_S
        scale = session_time_scale(s)
        started = time.time()
        deadline = started + timeout * scale
        appearance = arg.get('appearWithin') if cmd == 'extendedWaitUntil' else None
        appear_by = None
        if appearance is not None:
            appearance_ms = dur(appearance, 'appearWithin', 'ms', n=scale)
            if not 0 < appearance_ms < float('inf'):
                raise StepFailed('extendedWaitUntil appearWithin must be a positive duration')
            appear_by = min(deadline, started + appearance_ms * scale / 1000)
        seen = False
        tw = TreeWait(s, 0.3)
        while True:
            nodes = (tw.last() if time.time() >= deadline else tw.read()).get('nodes', [])
            hits, nodes = flow_visible_hits(s, nodes, sel)   # lab 4 t127: opt-in view of a presented sheet, one snapshot
            hits = _enabled_hits(s, hits, sel, nodes)
            if 'index' in sel:
                hits = hits[int(sel['index']):int(sel['index']) + 1]
            seen = seen or bool(hits)
            if bool(hits) == want and (appear_by is None or seen):
                if want:
                    return {'matched': [describe(h) for h in hits[:3]]}
                return {'absent': True, 'seen': True} if appear_by is not None else {'absent': True}
            if appear_by is not None and not seen and time.time() >= appear_by:
                target = flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')})
                raise StepFailed('extendedWaitUntil %s did not appear within %.1f app s' % (target, (appear_by - started) / scale))
            if time.time() >= deadline:
                raise StepFailed('%s %s still %s after %.1f s' % (cmd, flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')}),
                                                                  'not visible' if want else 'visible', timeout))
            tw.pause()
    if cmd == 'inputText':
        text = str(a.get('text') if isinstance(arg, dict) else arg)
        sensitive = bool(MAE.secret_spans(text, state.get('_secrets', [])))
        args = argparse.Namespace(text=None if sensitive else text, via=None,
                                  secret=sensitive, verify=not sensitive, check=not sensitive or TS.flow_secret_check(state, RN_TYPE_ON, _rn_class),
                                  paced_check=sensitive and TS.flow_secret_check(state, RN_TYPE_ON, _rn_class),
                                  responder_hint=state.get('_field_cls') if sensitive else None)   # flow-speed r2
        r = cmd_type(args, secret_text=text) if sensitive else cmd_type(args)
        if not r.get('ok'):
            raise StepFailed('typing failed: %s' % flow_diagnostic(state, r))
        return {'via': r.get('via'), 'field': r.get('field'), 'warning': r.get('warning')}
    if cmd == 'eraseText':
        count = int(a.get('charactersToErase', 50) if isinstance(arg, dict) else arg)
        send_plan(s, plan_keys([KEYS["backspace"]] * count, gap_ms=25), timeout=10 + 0.05 * count)
        q = text_cmd(s, 'query')
        return {'erased': count, 'field': q.get('after', q.get('field_text'))}
    if cmd == 'pressKey':
        raw = str(a.get('key') if isinstance(arg, dict) else arg)
        key = FLOW_KEYS.get(raw.lower())
        hold = parse_ms(a['hold'], 'hold') if a.get('hold') is not None else None
        if key and hold is None:
            send_plan(s, plan_keys([KEYS[key]]))
        else:   # lab 4 L4-0155: arrows, modifiers, chords and holds
            chord = key_chord(key or raw)
            ev = [(0, True, u) for _, u in chord] + [(hold or 0, False, u) for _, u in reversed(chord)]
            steps, total = plan_key_timeline(ev)
            send_plan(s, steps, timeout=10.0 + total / 1000.0 * session_time_scale(s))
            key = '+'.join(k for k, _ in chord)
        flow_settle(s)
        return dict({'key': key}, **({'hold_ms': hold} if hold is not None else {}))
    if cmd == 'back':
        r = cmd_back(argparse.Namespace(timeout=15))
        return {'how': r.get('how'), 'back_s': r.get('back_s'), 'settled_s': r.get('settled_s')}
    if cmd == 'scroll':
        v = flow_swipe(s, 'UP', 400)
        flow_settle(s)
        return {'swipe': v}
    if cmd == 'twoFingerRotate':
        # lab 5 r8, a Frostline extension: two fingers opposite each other on a circle turn by `degrees` (a map's rotate / orbit
        # gesture). Flows had one-finger gestures only, so a capture flow could pan a map but not turn it.
        import math
        if not isinstance(a, dict) or 'center' not in a:
            raise StepFailed('twoFingerRotate needs center: "X,Y" (and degrees, radius, duration)')
        sz = screen_size(s)
        cx, cy = flow_point(a['center'], state, size=sz)
        deg, rad, dur_ms = float(a.get('degrees', 45)), float(a.get('radius', 90)), int(a.get('duration', 2000))
        o = scene_orientation(s)
        n = max(2, dur_ms // 16)
        fingers = [[(dur_ms * i / n,) + tuple(map(float, to_display(
            o, cx + rad * math.cos(math.radians(180 * k + deg * i / n)), cy + rad * math.sin(math.radians(180 * k + deg * i / n)), size=sz)))
            for i in range(n + 1)] for k in (0, 1)]
        plan, _ = plan_multitouch_fit(fingers, 16, size=sz)
        send_plan(s, plan, timeout=10 + dur_ms / 1000.0 * session_time_scale(s))
        flow_settle(s)
        return {'center': [cx, cy], 'degrees': deg, 'radius': rad, 'duration': dur_ms}
    if cmd == 'swipe':
        duration = int(a.get('duration', 400))
        if 'start' in a:
            sz = screen_size(s)
            x0, y0 = flow_point(a['start'], state, size=sz)
            x1, y1 = flow_point(a['end'], state, size=sz)
            send_plan(s, plan_swipe(x0, y0, x1, y1, duration), timeout=10 + duration / 1000.0 * session_time_scale(s))
            v = [x0, y0, x1, y1]
        else:
            origin = None
            if 'from' in a:
                nd, nodes = flow_find(s, a['from'], FLOW_LOOKUP_S)
                if not nd:
                    raise StepFailed('swipe from: no visible element matches %s' % flow_diagnostic(state, a['from']))
                origin = nd['c']
            v = flow_swipe(s, str(a['direction']).upper(), duration, origin)
        flow_settle(s)
        return {'swipe': v}
    if cmd == 'scrollUntilVisible':
        sw, sh = screen_size(s)
        direction = str(a.get('direction', 'DOWN')).upper()
        swipe_dir = {'DOWN': 'UP', 'UP': 'DOWN', 'RIGHT': 'LEFT', 'LEFT': 'RIGHT'}[direction]
        speed = max(1, min(100, int(a.get('speed', 40))))
        duration = int(1000 - speed * 7)   # Maestro speed 0..100 (default 40) -> 993..300 ms per swipe
        deadline = time.time() + float(a.get('timeout', 20000)) / 1000.0 * session_time_scale(s)   # lab 5 r5: app time
        swipes = 0
        while True:
            nodes = get_tree(s).get('nodes', [])
            hits = flow_matches(nodes, a['element'])
            full = [h for h in hits if 0 <= h['f'][1] and h['f'][1] + h['f'][3] <= sh and 0 <= h['f'][0] + h['f'][2] / 2 <= sw] \
                if int(a.get('visibilityPercentage', 100)) >= 100 else hits
            if full:
                out = {'element': describe(full[0]), 'swipes': swipes}
                dy = full[0]['c'][1] - sh / 2.0
                if a.get('centerElement') and abs(dy) > sh * 0.1:   # lab 4 L4-0220: one drag that brings it to the middle
                    x = sw / 2.0
                    y0 = min(max(sh / 2.0 + dy / 2.0, 60), sh - 60)
                    send_plan(s, plan_swipe(x, y0, x, min(max(y0 - dy, 60), sh - 60), 600), timeout=12)
                    flow_settle(s, 400, 2.0)
                    out['centered'] = round(dy)
                return out
            if time.time() >= deadline:
                raise StepFailed('scrollUntilVisible: %s not visible after %d swipes' % (flow_diagnostic(state, a['element']), swipes))
            flow_swipe(s, swipe_dir, duration)
            swipes += 1
            flow_settle(s, 400, 2.0)
    if cmd == 'waitForAnimationToEnd':
        timeout = float(a.get('timeout', 15000)) / 1000.0
        evidence = {}
        # flow-speed r1/r2: the previous step's settled end, only when it was a settled HID tap in this app generation
        prev = state.pop('_settle_floor', None)
        floor = prev[1] if prev and prev[0] is not None and prev[0] == _ui_generation(s) and session_time_scale(s) == 1 else None
        ok = flow_settle(s, 1000, timeout, evidence=evidence, trace=state.pop('_pixel_trace', False), quiet_floor=floor)
        if 'trace' in evidence:
            evidence['trace']['step'] = state.pop('_pixel_trace_step', None)
        result = {'settled': ok, 'pixel_quiet': evidence}
        if not ok:
            result['warning'] = 'sampled pixels did not meet the quiet criterion after %.1f s (%s; continuing)' % (timeout, evidence['reason'])
        return result
    if cmd == 'assertPixel':
        sz = screen_size(s)
        spec_text = a.get('pixel') if isinstance(arg, dict) else arg
        try:
            spec = pixel_spec(spec_text, size=sz)
        except Fail as f:
            raise StepFailed(f.message if hasattr(f, 'message') else str(f))
        deadline = time.time() + float(a.get('timeout', FLOW_LOOKUP_S * 1000)) / 1000.0 * session_time_scale(s)   # app time
        while True:
            holds, seen = pixel_look(frame_bytes(s), spec, size=sz)
            if holds:
                return {'pixel': spec['text'], 'seen': seen}
            if time.time() >= deadline:
                raise StepFailed('assertPixel %s: %s' % (spec['text'], seen))
            time.sleep(0.1)
    if cmd == 'takeScreenshot':
        name = str(a.get('path') if isinstance(arg, dict) else arg)
        name = re.sub(r'[^0-9A-Za-z._-]', '_', name)
        raw = frame_bytes(s)
        if not raw:
            raise StepFailed('no framebuffer')
        sw, sh = screen_size(s, raw=raw)
        path = out_dir / (name if name.endswith('.png') else name + '.png')
        path.write_bytes(png_bytes(raw, w=sw, h=sh))
        return {'path': str(path)}
    raise StepFailed('internal: no handler for %s' % cmd)


@_control_command
def flow_open_link(s, a, state):
    """Use typed delivery for registered schemes. Keep the opt-in legacy diagnostic flow path."""
    url = str(a['link'])
    if state.get('stopped'):
        cmd_relaunch(argparse.Namespace(timeout=120, clear_state=False))
        state['stopped'] = False
        s = state['session'] = live_session()
    if _link_scheme(url) in registered_url_schemes(s) and 'diagverbs' not in (s.get('variant') or '').split('+'):
        return {'opened': deliver_url(s, url) + ':', 'via': 'UIKit'}
    if any(c.isspace() for c in url) or '%20' in url:
        raise StepFailed('openLink: a link with spaces or %20 is not supported by the legacy diagnostic path')
    if 'diagverbs' not in (s.get('variant') or '').split('+'):
        raise StepFailed('openLink needs the session launched with --variant diagverbs (the observer opens the URL '
                         'through UIApplication)')
    script = '\n'.join(['u = C:NSURL URLWithString: s:' + url, 'a = C:UIApplication sharedApplication',
                        '$a openURL:options:completionHandler: o:$u nil nil'])
    r = text_cmd(s, 'objc', script, timeout=15)
    out = json.dumps(r)
    if 'does not respond' in out or 'nil target' in out or r.get('status') not in (None, 'ok', 'done'):
        raise StepFailed('openLink: the app could not ask the system to open the link')
    flow_settle(s, 800, 5.0)
    notes = {k: a[k] for k in ('autoVerify', 'browser') if a.get(k) is not None}
    return dict({'opened': url.split(':', 1)[0] + ':', 'via': 'UIApplication openURL (system URL path)'},
                **({'ignored_on_ios': notes} if notes else {}))


def _flow_when(s, when, env, scope, state=None):
    """runFlow when: every condition must hold (Maestro); visible / notVisible are looked up briefly"""
    for k, v in when.items():
        if k == 'platform':
            if str(MAE.substitute(v, env, scope)).lower() != 'ios':
                return False, 'platform %s' % v
        elif k == 'true':
            if not MAE.truthy(MAE.substitute(v, env, scope) if isinstance(v, str) else v):
                return False, 'true: false'
        else:
            # Control-only conditions can run before a nested launchApp.
            s = live_session() if s is None else s   # an empty session stub is still a session (test_flow_redaction_review8)
            sel = MAE.substitute(v, env, scope)
            deadline = time.time() + FLOW_WHEN_S * session_time_scale(s)   # lab 5 r5: app time
            tw = TreeWait(s, 0.25)   # lab 5 r5
            while True:
                nodes = (tw.last() if time.time() >= deadline else tw.read()).get('nodes', [])
                hits, nodes = flow_visible_hits(s, nodes, sel)   # lab 4 t127
                if bool(hits) == (k == 'visible'):
                    break
                if time.time() >= deadline:
                    return False, '%s %s' % (k, flow_diagnostic(state or {'_redact': lambda value: MAE.redact_values(value, env.secret_values())},
                                                              {x: y for x, y in sel.items() if x in ('text', 'id')}))
                tw.pause()
    return True, None


class _FlowRun:
    """lab 4 L4-0220: runs a flow tree: runFlow (files, inline commands, env, when), retry, ${...} per step, optional
    steps, nested rows numbered 4.2.1. Values from -e / --env-file are redacted in every row."""

    def __init__(self, out_dir_fn, cli_env):
        self.rows, self.state, self.out_dir_fn = [], {'fresh': False}, out_dir_fn
        self.cli_env = cli_env
        self.secrets = cli_env.secret_values()
        # lab 4 L4-0253 (4.36 review, #426): one execution stack for every runFlow / retry, static or ${...}-named, and one step
        # budget. Each ${FILE} include used to start a fresh [base] stack, so two files naming each other recursed to RecursionError.
        self.files, self.executed = [], 0
        self.state['_redact'] = self.red
        self.state['_secrets'] = self.secrets

    def scope(self):
        return {'maestro': {'copiedText': self.state.get('copied', ''), 'platform': 'ios'}, 'output': {}}

    def red(self, x):
        if not self.secrets:
            return x
        return MAE.redact_values(x, self.secrets)

    def run(self, steps, env, prefix=''):
        for st in steps:
            self.step(st, env, prefix)

    def step(self, st, env, prefix):
        sid = '%s%d' % (prefix, st['n'])
        row = {'n': sid, 'cmd': st['cmd'], 'arg': self.red(st['arg'])}
        optional = isinstance(st['arg'], dict) and st['arg'].get('optional')
        t = time.time()
        self.rows.append(row)
        self.executed += 1
        try:
            if self.executed > FLOW_MAX_STEPS:   # L4-0253
                raise StepFailed('the flow ran more than %d steps (a runFlow or retry that never ends?)' % FLOW_MAX_STEPS)
            detail = self.execute(st, env, sid)
            row.update(status='warned' if detail.get('warning') else ('skipped' if detail.get('skipped') else 'passed'),
                       detail=self.red(detail))
        except _FlowStop as stop:   # a step inside this runFlow / retry failed
            if optional and not self.state.get('launch_failed'):
                row.update(status='warned', detail={'optional_failed': 'step %s failed' % stop.row['n']})
            else:
                row.update(status='failed', error='step %s failed' % stop.row['n'])
                raise
        except (StepFailed, Fail, MAE.ExprError, FlowSpecError, RecursionError) as e:
            if isinstance(e, Fail) and e.kind in ('human-has-control', 'agent-has-control'):
                row.update(status='failed', error=e.kind)
                self.state['control_refused'] = True
                e.extra.setdefault('step', sid)
                raise
            if isinstance(e, RecursionError):   # L4-0253: a cyclic YAML alias or runaway nesting fails the step, not the report
                e = FlowSpecError('%s: nesting too deep or cyclic (a YAML alias that contains itself?)' % st['cmd'])
            msg = self.red(e.message if isinstance(e, Fail) else str(e))
            if optional and not self.state.get('launch_failed'):
                row.update(status='warned', detail={'optional_failed': msg})
            else:
                row.update(status='failed', error=msg)
                if isinstance(e, Fail) and e.extra.get('next'):   # the step's own next step (no app running: frostline up NAME)
                    row['next'] = self.red(e.extra['next'])
                row['ms'] = round((time.time() - t) * 1000)
                raise _FlowStop(row)
        finally:
            row.setdefault('ms', round((time.time() - t) * 1000))
            if self.state.get('observe') and not prefix and row.get('status') in ('passed', 'warned'):
                self.observe(st, row)
            print(json.dumps({'step': sid, 'cmd': st['cmd'], 'status': row.get('status', 'failed'), 'ms': row['ms']}),
                  file=sys.stderr, flush=True)

    def observe(self, st, row):
        """r28 (compare): what the screen shows after this top-level step: OUTPUT/observe/NNN.png and NNN.json (the rows `look` lists, with
        their labels and places). Best effort: a picture that cannot be taken is named in the step's row and never fails the step."""
        try:
            import frostline_look as LK
            d = self.out_dir_fn('observe')
            if d is None:
                return
            s = live_session(need_ready=False)
            r = get_tree(s, False)
            o = scene_orientation(s)
            rows = LK.rows_of(nodes_to_interface(o, r.get('nodes', [])), *interface_size(o))
            raw = frame_bytes(s)
            if not raw:
                raise Fail('internal', 'no frame')
            obs = Path(d) / 'observe'
            obs.mkdir(exist_ok=True)
            name = '%03d' % int(st['n'])
            (obs / (name + '.png')).write_bytes(png_bytes(raw))
            w, h = interface_size(o)
            (obs / (name + '.json')).write_text(json.dumps({'n': st['n'], 'cmd': st['cmd'], 'w': w, 'h': h, 'scale': 1,
                                                            'rows': [{k: v for k, v in LK.public_row(x).items() if k != 'ref'} for x in rows]}))
            row['observed'] = name
        except Exception as e:   # the picture is evidence, not a step
            row['observe_error'] = str(e)[:200]

    def execute(self, st, env, sid):
        cmd = st['cmd']
        if cmd in ('runFlow', 'retry', 'assertTrue'):
            self.state.pop('_settle_floor', None)  # runner-handled commands bypass _flow_step
        if cmd in ('runFlow', 'retry'):
            a = st['arg']
            sub, base_env = st.get('sub'), env
            if cmd == 'runFlow' and a.get('when'):
                s = self.state.get('session')
                ok, why = _flow_when(s, a['when'], env, self.scope(), self.state)
                if not ok:
                    return {'skipped': True, 'when': why}
            if len(self.files) >= FLOW_MAX_DEPTH:   # L4-0253: nesting at run time, every kind of include
                raise FlowSpecError('%s nesting deeper than %d' % (cmd, FLOW_MAX_DEPTH))
            here = Path(st['file']).resolve() if st.get('file') else None
            if sub is None:   # a file named with ${...}
                rel = MAE.substitute(a['file'], env, self.scope())
                # L4-0253: checked against every file running now, so A -> ${B} -> ${A} is a cycle, not a recursion
                stack = [st['base']] + [x for x in self.files if x is not None]
                p, sub_header, sub = _flow_file(st['base'], rel, stack, {}, {'files': 0, 'commands': collections.Counter()}, {},
                                               self.state.get('flow_app_id'))
                here = p
                base_env = env.child(sub_header.get('env') or {})
            elif st.get('sub_env'):
                base_env = env.child(st['sub_env'])
            child = base_env.child(MAE.substitute(a.get('env') or {}, env, self.scope()))
            self.files.append(here)
            try:
                if cmd == 'runFlow':
                    self.run(sub, child, sid + '.')
                    return {'file': Path(st['file']).name if st.get('file') else (here.name if here else None), 'steps': len(sub)}
                tries = int(a.get('maxRetries', 1)) + 1
                for k in range(tries):
                    try:
                        self.run(sub, child, '%s.%d.' % (sid, k + 1))
                        return {'attempts': k + 1}
                    except _FlowStop as stop:
                        if self.state.get('launch_failed'):
                            raise
                        stop.row['status'] = 'retried' if k + 1 < tries else 'failed'
                        if k + 1 >= tries:
                            raise StepFailed('retry: all %d attempts failed; last: %s' % (tries, stop.row.get('error')))
            finally:
                self.files.pop()
                self.state.pop('_settle_floor', None)
        arg = MAE.substitute(st['arg'], env, self.scope()) if st['arg'] is not None else None
        if cmd == 'assertTrue':
            v = arg.get('condition') if isinstance(arg, dict) else arg
            ok = v.strip().lower() not in ('', 'false', '0', 'null', 'undefined') if isinstance(v, str) else MAE.truthy(v)
            if not ok:
                raise StepFailed('assertTrue: the condition is false')
            return {'true': True}
        st2 = dict(st, arg=arg)
        # Explicit flow -e option, one matching expanded step, once per runner.
        if cmd == 'waitForAnimationToEnd':
            armed = self.cli_env.cli.get('FROSTLINE_PIXEL_QUIET_TRACE_STEP', '')
            self.state['_pixel_trace'] = armed == sid and not self.state.get('_pixel_trace_used', False)
            if self.state['_pixel_trace']:
                self.state['_pixel_trace_used'] = True
                self.state['_pixel_trace_step'] = sid

        out_dir = self.out_dir_fn(cmd)
        if cmd == 'launchApp':
            before = read_session()
            was_live = bool(before and before.get('state') == 'ready' and supervisor_alive(before))
            a2 = dict(arg) if isinstance(arg, dict) else {}
            if a2.get('clearKeychain'):   # the keychain lives in the app's data here: clearState clears both
                a2['clearState'] = True
            if self.state.pop('stopped', False):
                a2['stopApp'] = True
            detail = flow_step(None, dict(st2, arg=a2 or arg), out_dir, self.state)
            self.state['fresh'] = not was_live
            if isinstance(arg, dict) and arg.get('permissions') is not None:
                v = (self.state.get('session') or {}).get('variant') or ''
                detail['permissions'] = 'alerts answered Allow (alertallow)' if 'alertallow' in v else \
                    'alerts follow the session (frostline up --auto-allow-alerts answers them Allow)'
            return detail
        return flow_step(None, st2, out_dir, self.state)


class _FlowStop(Exception):
    def __init__(self, row):
        self.row = row


def flow_env_file(path):
    """lab 4 L4-0220: KEY=VAL lines from a file only its owner can read (mode 600); values are never printed.
    lab 4 L4-0225: '-' reads them from stdin (the client reads a caller's mode-600 file as the caller and streams it: the
    service user cannot read it, and a value never goes on a command line)"""
    if path == '-':
        text = sys.stdin.read()
    else:
        p = Path(path)
        if CALLER is not None:   # L4-0228 (#438 review M3): this process is the service user, not the caller: their own
            raise Fail('usage', '--env-file PATH is read as the service user; pass the values on stdin (--env-file -), as '
                       'the frostline command does with your file', next='frostline flow F.yaml --env-file %s' % p)
        try:
            st = p.stat()
        except OSError as e:
            raise Fail('usage', 'env file: %s' % e.strerror)
        if st.st_mode & 0o077 or st.st_uid != os.getuid():
            raise Fail('usage', 'env file %s must be yours and mode 600 (chmod 600 %s): it holds secrets' % (p, p))
        text = p.read_text()
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        k, sep, v = line.partition('=')
        k = k.strip()
        if not sep or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k):
            raise Fail('usage', 'env file line %d is not KEY=VALUE' % n)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '\'"':
            v = v[1:-1]
        out[k] = v
    return out


def save_evidence(path, data, failure, what):
    """write a flow's evidence file; a full disk (or any OSError) must not replace the step's own failure: the reason, the path and the room left go into
    FAILURE['evidence_error'] (lab 4: a flow died with "[Errno 28]" and no path), and False is returned"""
    try:
        Path(path).write_bytes(data)
        return True
    except OSError as e:
        failure['evidence_error'] = 'evidence not saved: ' + ERR.oserror_where(e, 'writing ' + what, path)[0]
        return False


def cmd_recipe(a):
    """agent-loop lane: `recipe list`, `recipe NAME` and `recipe save NAME --last N` (frostline_recipes.py). The installed
    client does this as you, because the service user cannot read your repository; this is the same thing for a process
    that can (the CLI run as yourself)."""
    import frostline_project as PJ
    import frostline_recipes as RC
    if a.name == 'save':
        return cmd_recipe_save(a)
    if MULTI:   # a shared box: the installed client reads your repository as you and hands over `flow FILE`
        raise Fail('usage', 'recipe on a shared box runs through the frostline command as yourself, not as the service user',
                   next='frostline recipe list')
    if a.last is not None or a.out or a.include_reads or a.save_name:
        raise Fail('usage', '--last, --out and --include-reads go with `recipe save NAME`', next='frostline recipe save NAME --last 20')
    sm = PJ.summary()
    try:
        if a.name == 'list':
            return RC.listing(sm)
        row = RC.resolve(sm, a.name)
    except RC.RecipeError as e:
        raise Fail(e.kind, e.message, **{k: v for k, v in e.extra.items()}) from None
    opts = []
    for kv in a.env or []:
        opts += ['-e', kv]
    for f in a.env_file or []:
        opts += ['--env-file', f]
    for flag, value in (('--app', a.app), ('--app-id', a.app_id), ('--output', a.output), ('--variant', a.variant)):
        if value:
            opts += [flag, value]
    opts += [f for f, on in (('--strict', a.strict), ('--dry-run', a.dry_run), ('--observe', getattr(a, 'observe', False))) if on]
    base, injected = RC.flow_args(row, opts, sm)

    def run(app):
        ns = parser().parse_args(base + (['--app', app] if app else []))
        try:
            return cmd_flow(ns)
        except Fail as e:
            return dict(e.extra, ok=False, error=e.kind, message=e.message)

    report = run(injected)
    if RC.wants_retry_without_app(report, injected):
        report, injected = run(None), None
    shaped = RC.shape(report, row, injected)
    if shaped.get('ok') is False:
        raise Fail(shaped.get('error') or 'flow-failed', shaped.get('message') or 'the recipe failed',
                   **{k: v for k, v in shaped.items() if k not in ('ok', 'error', 'message', 'cmd')})
    return shaped


def cmd_recipe_save(a):
    """`recipe save NAME --last N` (tooling r31). Two modes: `--emit-steps` (what the installed client asks of the service
    on a shared box: this session's journal becomes step rows, nothing is written — the caller writes its own file) and,
    for a process that can read the caller's folders, the whole save. The journal rows are already redacted (a secret type
    is '<secret: N chars>'), so the recipe never holds a raw secret."""
    import frostline_project as PJ
    import frostline_recipes as RC
    if MULTI and not a.emit_steps:
        raise Fail('usage', 'recipe save on a shared box runs through the frostline command as yourself, not as the service user',
                   next='frostline recipe save NAME --last 20')
    last = a.last if a.last is not None else RC.SAVE_LAST_DEFAULT
    if not 1 <= last <= RC.SAVE_LAST_MAX:
        raise Fail('usage', '--last is 1..%d' % RC.SAVE_LAST_MAX)
    s = read_session()
    journal = Path(s['run']) / 'agent-calls.jsonl' if s and s.get('run') else None
    rows, scanned, complete = RC.rows_from_journal(journal) if journal else ([], 0, True)
    payload = RC.steps_from_rows(rows, last, include_reads=bool(a.include_reads))
    if not any(kind == 'step' for kind, _ in payload['items']):
        raise Fail('no-session', 'this session recorded no actions to save yet (the journal is the CLI calls on this '
                   'device; MCP `do` steps are one call)', next='frostline tap-label "..."   then frostline recipe save NAME --last 20')
    payload['journal'] = {'scanned_bytes': scanned, 'complete': complete}
    app_id = a.app_id or ((s.get('app') or {}).get('bundle_id') if s else None)
    if a.emit_steps:
        return dict({'ok': True, 'cmd': 'recipe', 'action': 'save-steps', 'app_id': app_id}, **payload)
    if not a.save_name:
        raise Fail('usage', 'recipe save needs a name for the recipe', next='frostline recipe save NAME --last 20')
    try:
        dest, where = RC.save_dest(PJ.summary(), a.save_name, a.out)
        size = RC.write_recipe(dest, RC.recipe_document(app_id, payload['items'], payload['secrets']))
    except RC.RecipeError as e:
        raise Fail(e.kind, e.message, **dict(e.extra)) from None
    return dict(RC.save_answer(a.save_name, dest, where, payload, app_id), bytes=size)


def cmd_svc(a, verb=None):
    """agent-loop lane: `svc` and `job` (frostline_svc.py). The installed client runs them as you (your processes, your state folder);
    this is the same thing for a CLI that is already you. Never as the service user: it would own your backend."""
    import frostline_project as PJ
    import frostline_svc as S
    verb = verb or a.cmd
    if INSTALLED or os.geteuid() == 0:   # the installed client answers svc and job as you before the service sees them; a call that reaches
        # here is the service account's (or root's) own: never start a member's command there
        raise Fail('usage', '%s runs as you, through the installed frostline command, never as the service account or root' % verb,
                   next='frostline help %s' % verb)
    sm = PJ.summary()
    defs = PJ.read_services(sm['project'])[0] if sm and sm.get('project') else {}
    try:
        out = S.run(verb, [a.action] + ([a.name] if a.name else []) + list(a.rest or []),
                    project={'services': defs, 'root': (sm or {}).get('project')}, device=DEVICE or None)
    except S.SvcError as e:
        raise Fail(e.kind, e.message, **e.extra) from None
    out['text'] = S.lines_of(out)
    return out


def cmd_dev(a):
    """agent-loop lane: `dev` and `project status` read your repository and start your processes, so the installed client does them as you
    (frostline_dev.py); a call that reaches the service side is the service account's or root's own and is refused"""
    raise Fail('usage', '%s runs as you, through the installed frostline command, never as the service account or root' % a.cmd,
               next='frostline help %s' % a.cmd)


def cmd_flow(a, *, inline=None):
    cli_env = {}
    for path in getattr(a, 'env_file', None) or []:
        cli_env.update(flow_env_file(path))
    for kv in getattr(a, 'env', None) or []:
        k, sep, v = kv.partition('=')
        if not sep or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k):
            raise Fail('usage', '-e takes KEY=VALUE')
        cli_env[k] = v
    # Available before parsing, so YAML excerpts, metadata and all error paths share it.
    secrets = MAE.Env(cli_env).secret_values()
    red = lambda value: MAE.redact_values(value, secrets)
    try:
        old_term = signal.signal(signal.SIGTERM, _flow_cancel)
        try:
            return red(_cmd_flow_loaded(a, cli_env, red, inline=inline))
        finally:
            try:
                for recorder in list(_FLOW_RECORDERS):
                    recorder.stop()
            finally:
                signal.signal(signal.SIGTERM, old_term)
    except Fail as e:
        raise Fail(e.kind, red(e.message), **red(e.extra)) from None
    except Exception as e:
        raise Fail('internal', red(str(e)), next='frostline report --out /tmp   (a bundle to attach)') from None


def flow_selection(a):
    """Resolve only explicit inputs; bundle IDs in YAML are assertions, not a registry."""
    cur = read_session() or {}
    live = bool(cur and cur.get('state') not in ('ended', 'failed') and supervisor_alive(cur))
    app = getattr(a, 'app', None)
    selected = None
    if app:
        path = _resolve_caller_app(a, app)
        if not path:
            raise Fail('usage', 'YAML --app is missing, ambiguous or unsupported; use an added app name or an authorized .app path')
        info = H.app_info(path)
        if not info or not info.get('bundle_id'):
            raise Fail('usage', 'YAML --app has no readable bundle identity')
        selected = {'app': path, 'bundle_id': info['bundle_id']}
    elif not live:
        default = fixture({})
        if default:
            selected = {'app': None, 'bundle_id': default.BUNDLE_ID}
    if live:
        if selected and (cur.get('app') or {}).get('bundle_id') != selected['bundle_id']:
            raise Fail('unsupported', 'YAML cannot switch an active session to another app; stop it and launch with --app',
                       next='frostline down   (stops the device the earlier flow or up left running), then this flow again')
        if selected and Path((cur.get('app') or {}).get('source') or '').resolve() != Path(selected['app']).resolve():
            raise Fail('unsupported', 'YAML cannot replace an active app build; stop it before selecting another --app',
                       next='frostline down   (stops the device the earlier flow or up left running), then this flow again')
        if getattr(a, 'variant', None) is not None and a.variant != cur.get('variant'):
            raise Fail('unsupported', 'YAML cannot change an active session variant; stop it first',
                       next='frostline down   (stops the device the earlier flow or up left running), then this flow again')
    return selected


def inline_flow_parse(raw):
    def check(items, depth=0):
        if depth >= FLOW_MAX_DEPTH or not isinstance(items, list):
            raise FlowSpecError('inline flow needs a bounded list of commands')
        for item in items:
            if not isinstance(item, dict) or len(item) != 1:
                continue
            cmd, value = next(iter(item.items()))
            if cmd in ('runFlow', 'retry'):
                if not isinstance(value, dict) or 'file' in value or 'commands' not in value:
                    raise FlowSpecError('inline flow uses commands for nested steps')
                check(value['commands'], depth + 1)

    check(raw)
    app = live_session().get('app') or {}
    header = {'appId': app.get('bundle_id')}
    stats = {'files': 0, 'commands': collections.Counter()}
    path = Path('inline-do')
    steps = flow_parse(raw, path, [path], {}, stats, header)
    return dict(header, _stats=stats, _alias=None), steps


def _cmd_flow_loaded(a, cli_env, red, *, inline=None):
    selected = flow_selection(a) if inline is None else None
    try:
        if inline is None:
            header, steps = flow_load(a.file, getattr(a, 'app_id', None), selected)
        else:
            header, steps = inline_flow_parse(inline)
    except FlowSpecError as e:
        raise Fail('unsupported', str(e), file=a.file, next=ERR.FLOW_UNSUPPORTED_NEXT)   # DOGFOOD-3 F19
    def check_targets(items):
        for st in items:
            if st['cmd'] in ('runFlow', 'retry') and st.get('sub') is None:
                raise Fail('unsupported', 'YAML dynamic flow filenames cannot be checked for app identity before launch; use a literal filename')
            if 'sub_app_id' in st and st['sub_app_id'] != header.get('appId'):
                raise Fail('unsupported', 'nested flow appId conflicts with the selected flow')
            if st['cmd'] == 'launchApp' and selected is None:
                cur = read_session() or {}
                if not cur or cur.get('state') in ('ended', 'failed') or not supervisor_alive(cur):
                    raise Fail('usage', 'YAML cold launch requires --app NAME or PATH; appId alone does not select an installed app',
                               next='frostline flow FILE --app NAME   (an added app: frostline apps; over MCP: the flow tool\'s app argument)')
            if st['cmd'] in ('launchApp', 'stopApp') and st.get('flow_app_id') != header.get('appId'):
                raise Fail('unsupported', 'nested flow appId conflicts with the selected flow')
            check_targets(st.get('sub') or [])
    check_targets(steps)
    for hook in ('onFlowStart', 'onFlowComplete'):
        check_targets(header.get(hook) or [])
    stats = header.pop('_stats')
    alias = header.pop('_alias')
    if a.dry_run:
        return {'ok': True, 'file': a.file, 'name': header.get('name'), 'steps': len(steps), 'dry_run': True,
                'files': stats['files'], 'commands': dict(stats['commands']), 'app_id_alias': alias,
                'variables': sorted(MAE.names_used([st['arg'] for st in steps]))}
    # The executor admits a session only at launchApp and requires it at device
    # actions. Subflows and start hooks may reach that launch before the main body.
    name = re.sub(r'[^0-9A-Za-z._-]', '_', Path(a.file).stem)
    box = {}

    def out_dir_fn(cmd):
        if 'dir' not in box and cmd != 'launchApp':
            s0 = live_session()
            box['dir'] = Path(a.output) if a.output else Path(s0['run']) / 'flows' / ('%s-%s' % (name, time.strftime('%H%M%S', time.gmtime())))
            box['dir'].mkdir(parents=True, exist_ok=True)
        return box.get('dir')
    env = MAE.Env(cli_env).child(header.get('env') or {})
    runner = _FlowRun(out_dir_fn, MAE.Env(cli_env))
    runner.state['strict'] = bool(getattr(a, 'strict', False))   # lab 5 r7
    runner.state['observe'] = bool(getattr(a, 'observe', False))
    runner.state['flow_app_id'] = header.get('appId')
    runner.state['launch_selection'] = selected
    runner.state['launch_variant'] = getattr(a, 'variant', None)
    failed = None
    t_flow = time.time()
    try:
        if header.get('onFlowStart'):
            runner.run(header['onFlowStart'], env, 'start.')
        runner.run(steps, env)
    except _FlowStop as stop:
        failed = stop.row
    finally:
        try:
            if header.get('onFlowComplete') and not (runner.state.get('launch_failed') or runner.state.get('control_refused')):
                try:
                    runner.run(header['onFlowComplete'], env, 'complete.')
                except _FlowStop as stop:
                    failed = failed or stop.row
        finally:
            if runner.state.get('recording'):
                try:
                    flow_stop_recording(runner.state)
                except (Fail, StepFailed) as exc:
                    row = {'n': 'recording.cleanup', 'cmd': 'stopRecording', 'status': 'failed',
                           'error': flow_diagnostic(runner.state, str(exc))}
                    runner.rows.append(row)
                    failed = failed or row
    rows = runner.rows
    out_dir = box.get('dir')
    if out_dir is None:   # the flow ended before it had a session (launchApp failed)
        out_dir = Path(a.output) if a.output else STATE / 'flows' / ('%s-%s' % (name, time.strftime('%H%M%S', time.gmtime())))
        out_dir.mkdir(parents=True, exist_ok=True)
    failure = {}
    if failed:
        # DOGFOOD-1 #23: what was on screen when the step failed (the labels `find` would list) and a picture the caller can
        # open: in --output when given, else also copied where the installed client asked (--failure-copy: its own stage)
        s1 = None
        try:
            s1 = live_session(need_ready=False)
            raw = frame_bytes(s1)
            if raw:
                png = png_bytes(raw)
                if not save_evidence(out_dir / 'failure.png', png, failure, 'the failure screenshot'):
                    raise Fail('flow-failed', failure['evidence_error'])   # no picture: the labels below are still tried
                failure['screenshot'] = str(out_dir / 'failure.png')
                fc = getattr(a, 'failure_copy', None)
                if fc and not a.output and (not MULTI or USERS.is_admin(CALLER)) and Path(fc).is_dir():
                    try:
                        (Path(fc) / 'failure.png').write_bytes(png)
                        # the client hands the copy over as --failure-as (a path of the caller's): name that one
                        failure['screenshot'] = getattr(a, 'failure_as', None) or str(Path(fc) / 'failure.png')
                    except OSError:
                        pass
                if MULTI and not USERS.is_admin(CALLER) and not a.output:
                    # DOGFOOD-3 F11: a member's flow has no --failure-copy (the service never writes into a member's
                    # folder), so the result named a file in the run record, which the member cannot open. Keep a copy
                    # where `_evidence` serves the caller's own session (as an unmet `expect` does); the client fetches
                    # it and names its own copy (frostline_client.flow_failure_to_caller)
                    try:
                        ev = Path(s1['run']) / 'expect'
                        ev.mkdir(exist_ok=True)
                        shot = ev / ('%s-flow-failure.png' % time.strftime('%H%M%S', time.gmtime()))
                        shot.write_bytes(png)
                        failure['screenshot'] = str(shot)
                    except OSError:
                        pass
                failed['screenshot'] = failure['screenshot']   # lab 5 r7: the failed row names its evidence too
        except Fail:
            pass
        if s1 and not runner.state.get('launch_failed'):
            try:
                seen = []
                for x in compact(get_tree(s1, False).get('nodes', [])):
                    if x.get('label') and x['label'] not in seen:
                        seen.append(x['label'])
                failure['visible'] = seen[:40]
                if len(seen) > 40:
                    failure['visible_more'] = len(seen) - 40
            except Exception:   # noqa: BLE001 - the app may be gone or not answering: the step's own error stands
                pass
    report = {'ok': not failed, 'file': str(Path(a.file).resolve()), 'name': header.get('name'), 'appId': header.get('appId'),
              'app_id_alias': alias, 'files': stats['files'], 'flow_s': round(time.time() - t_flow, 1),
              'passed': sum(r.get('status') == 'passed' for r in rows), 'warned': sum(r.get('status') == 'warned' for r in rows),
              'failed': 1 if failed else 0, 'skipped': sum(r.get('status') == 'skipped' for r in rows),
              'retried': sum(r.get('status') == 'retried' for r in rows), 'output': str(out_dir), 'steps': rows, **failure}
    left = flow_left_up()   # DOGFOOD-2 N6: the device a flow started stays up; say so
    if left:
        report['device'] = left
        if not failed:
            report['next'] = 'frostline down   (this flow left its device up: %s)' % left['note']
    report = red(report)
    # in the file the picture is named relative to it: the folder is copied to the caller, an absolute path would not follow
    try:
        (out_dir / 'report.json').write_text(json.dumps(dict(report, screenshot='failure.png') if report.get('screenshot') else report,
                                                        indent=1, ensure_ascii=False) + '\n')
    except OSError as e:   # the report is evidence too: say where and how much, keep the real result
        report['evidence_error'] = '; '.join(x for x in (report.get('evidence_error'), 'report.json not saved: ' + ERR.oserror_where(e, 'writing the flow report', out_dir / 'report.json')[0]) if x)
    if failed and not failure and not any(r.get('cmd') == 'launchApp' for r in rows) and str(failed.get('error', '')).startswith('no app is running'):
        # DOGFOOD-3 F10: nothing was up and the flow never launched anything: the hint is about this flow and its own app,
        # not `up` of whatever ran here last
        failed['next'] = ERR.flow_no_app_next(a.file, getattr(a, 'app', None), header.get('appId'))
    if failed:
        raise Fail('flow-failed', 'step %s (%s) failed: %s%s' % (failed['n'], failed['cmd'], failed['error'], flow_failure_tail(report, failed['error'])),
                   failure={'step': failed['n'], 'cmd': failed['cmd'], 'error': failed['error'], 'screenshot': failed.get('screenshot')},
                   **{k: v for k, v in report.items() if k != 'ok'},
                   # with nothing seen (no app running) the kind's own next stands
                   **({'next': ('look at %s; ' % report['screenshot'] if report.get('screenshot') else '') +
                               'frostline find TEXT --contains   (is it there under another label?)'} if failure else
                      {'next': failed['next']} if failed.get('next') else {}))
    return report


def flow_left_up():
    """DOGFOOD-2 N6: {'left_up': True, 'app', 'remaining_s', 'note'} when a session is still up after a flow, else None"""
    try:
        s = read_session() or {}
    except Exception:   # noqa: BLE001 - advisory
        return None
    if not s or s.get('state') in (None, 'ended', 'failed') or not supervisor_alive(s):
        return None
    app = (s.get('app') or {}).get('display') or (s.get('app') or {}).get('bundle_id')
    left = round(s['bound_end'] - time.time()) if s.get('bound_end') else None
    return {'left_up': True, 'app': app, 'remaining_s': left,
            'note': '%s keeps running%s; another flow on the same build reuses it, another app or build needs frostline down first'
                    % (app or 'the app', ' for %d s' % left if left and left > 0 else '')}


def flow_failure_tail(report, error='', show=12):
    """DOGFOOD-1 #23: '. On screen: "A", "B" (+N more). Screenshot: PATH' for a failed flow's message ('' when neither is known)"""
    out = ''
    vis = report.get('visible')
    if vis is not None and '; visible: [' not in str(error):   # tapOn and friends already list them
        more = len(vis) - show + (report.get('visible_more') or 0)
        out += '. On screen: %s%s' % (', '.join(json.dumps(v[:40], ensure_ascii=False) for v in vis[:show]) or 'no labelled element',
                                      ' (+%d more)' % more if more > 0 else '')
    if report.get('screenshot'):
        out += '. Screenshot: %s' % report['screenshot']
    return out


def flow_cli():
    """lab 4 L4-0151: the frostline command a scoreboard flow's runner calls back (this kit's bin/frostline, keeping this
    process's FROSTLINE_* environment); FROSTLINE_CLI overrides"""
    if os.environ.get('FROSTLINE_CLI'):
        return os.environ['FROSTLINE_CLI']
    kit = CANON.parent / 'bin/frostline'
    if kit.is_file():
        return str(kit)
    return shutil.which('frostline') or str(Path(__file__).resolve())


# lab 4 L4-0151: the same shapes as scoreboard/run.py (fixture passwords 'Fl-' + token_urlsafe; fixture user names)
SCRUB_SHAPES = (re.compile(rb'Fl-[A-Za-z0-9_-]{12,}'), re.compile(rb'(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?'))
SCRUB_SKIP = {'.png', '.jpg', '.jpeg', '.mp4', '.mov', '.raw', '.rgba', '.gz', '.zst', '.tar'}


def _scrub_allowed():
    """L4-0228 (#438 review H1): the folders a member's _scrub may rewrite: the runs (and their native app runs) of sessions
    on devices the member owns, and of runs recorded as theirs (RUN/owner.json, written by their up)"""
    out = set()
    sessions = []
    try:
        for d in (AGENT_ROOT / 'devices').iterdir():
            if USERS.read_owner(d) == CALLER:
                try:
                    sessions.append(json.loads((d / 'session.json').read_text()))
                except (OSError, ValueError):
                    pass
    except OSError:
        pass
    try:
        for r in RUNS.iterdir():
            if USERS.read_owner(r) == CALLER:
                sessions.append({'run': str(r)})
    except OSError:
        pass
    for s in sessions:
        if s.get('run'):
            out.add(Path(s['run']).resolve())
            own = own_app_run(s)
            if own:
                out.add(Path(own).resolve())
        if s.get('app_run'):
            out.add(Path(s['app_run']).resolve())
    return out


def cmd_scrub(a):
    """lab 4 L4-0151 (hidden): redact the scoreboard's secret values in this state's own run dirs, as the CLI's user. An installed
    kit's runs are its service user's (mode 0700), so the caller's scrub could not read them (the build stream's run.py crashed
    there, canon4.25). stdin: {"paths": [...], "values": [...]}; values never leave this process. Paths outside the state are refused."""
    try:
        req = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        raise Fail('usage', 'stdin: {"paths": [...], "values": [...]}')
    vals = sorted({str(v).encode() for v in req.get('values') or [] if str(v)}, key=len, reverse=True)
    root = R.resolve()
    mine = _scrub_allowed() if MULTI and not USERS.is_admin(CALLER) else None   # L4-0228 (#438 review H1)
    done, refused, unreadable, checked, redacted = [], [], 0, 0, 0
    for raw in req.get('paths') or []:
        try:
            p = Path(raw).resolve()
        except (OSError, RuntimeError):
            refused.append(raw)
            continue
        if p != root and root not in p.parents:
            refused.append(raw)
            continue
        if mine is not None and not any(p == m or m in p.parents for m in mine):
            refused.append(raw)
            continue
        files = [p] if p.is_file() else [Path(d) / n for d, _, ns in os.walk(p) for n in ns] if p.is_dir() else []
        ok = True
        for f in files:
            if f.suffix.lower() in SCRUB_SKIP or f.is_symlink() or f.name == 'owner.json':
                continue
            try:
                if f.stat().st_size > ((1 << 30) if f.suffix == '.log' else (64 << 20)):
                    continue
                b = f.read_bytes()
            except OSError:
                unreadable += 1
                ok = False
                continue
            checked += 1
            new = b
            for v in vals:
                new = new.replace(v, b'<redacted>')
            for rx in SCRUB_SHAPES:
                new = rx.sub(b'<redacted>', new)
            if new != b:
                try:
                    f.write_bytes(new)
                    redacted += 1
                except OSError:
                    unreadable += 1
                    ok = False
        if ok:
            done.append(raw)
    return {'ok': True, 'cmd': '_scrub', 'files_checked': checked, 'files_redacted': redacted, 'scrubbed': done,
            'refused': refused, 'unreadable': unreadable}


def cmd_report(a):
    """L4-0179: one scrubbed, audited .tar.gz bug bundle for the last session (or --run DIR/SID). Never uploads."""
    if getattr(a, 'usage', False) or getattr(a, 'journal', None) or getattr(a, 'tag', None):
        # `report --usage` sums the CALLER's journal (a 0600 file of theirs): the installed client answers it as the caller. This process holds the
        # service account's permissions on a shared box, and must never read a path a member names, nor build a bug bundle when asked for usage.
        if USERS.multi_user():
            raise Fail('usage', 'report --usage is answered by the frostline command on your own account (it reads your own journal); '
                       'this call reached the service account, which never reads a path you name', next='frostline report --usage --journal PATH')
        import frostline_errors as ERR
        path = a.journal or ERR.journal_path()
        if not path:
            raise Fail('usage', 'no journal: set FROSTLINE_JOURNAL (an absolute path) or pass --journal PATH', next='frostline report --usage --journal ~/frostline-journal.jsonl')
        res = ERR.usage_report(path, a.tag or a.run)
        if not res.get('ok'):
            raise Fail(res['error'], res['message'])
        return res
    import frostline_report as FR
    out = Path(a.out or '.').resolve()
    _stage_umask(out)
    if not os.access(out, os.W_OK | os.X_OK):   # lab 4 L4-0189 (dogfood 4.34 #2): a bare PermissionError(13) before
        raise Fail('permission', 'cannot write the report into %s (permission denied)' % out, path=str(out),
                   next='frostline report --out /tmp')
    if USERS.multi_user() or not a.run:
        _, run, _, _ = _run_arg(a.run or 'last')
    else:
        run = FR.find_run(a.run, CFG)
    try:
        res = FR.run(a, run_dir=run)
    except FileNotFoundError as e:
        raise Fail('no-session', str(e))
    except PermissionError as e:
        raise Fail('permission', 'cannot write %s (permission denied)' % (e.filename or out), path=str(e.filename or out),
                   next='frostline report --out /tmp')
    except Exception as e:   # noqa: BLE001 - a failed collection still reports cleanly
        raise Fail('internal', 'report failed: %s: %s' % (type(e).__name__, str(e)[:240]), next='frostline doctor --host, then frostline report --out /tmp again')
    if not res.get('ok'):
        raise Fail(res.get('error', 'error'), res.get('message', 'report failed'), path=res.get('path'))
    res.pop('_coll', None)
    return res


# ------------------------------------------------------------------------------------------------ main

budget_args = CU.budget_args


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        # tooling lane (audit row 14): a guessed verb or flag is answered with what to run instead (did_you_mean, next)
        extra = CU.usage_extra(_ROOT_PARSER[0], ARGV, message) if _ROOT_PARSER else {}
        message = extra.pop('message', message)
        verb = self.prog.replace('frostline ', '') if self.prog != 'frostline' else next((x for x in ARGV if not x.startswith('-')), '')
        if verb not in CU.public_verbs(_ROOT_PARSER[0]) if _ROOT_PARSER else False:
            verb = ''
        usage = (_ROOT_PARSER[0]._subparsers._group_actions[0].choices[verb] if verb else self).format_usage().strip() \
            if _ROOT_PARSER else self.format_usage().strip()
        if not verb:   # the root usage is a 600-character list of every verb: name the two commands that list them instead
            usage = 'usage: frostline VERB [options]   (frostline help; frostline help --json)'
        if HUMAN:
            print('\n'.join(H.failure(UIO, verb, 'usage', message, extra)), file=sys.stderr, flush=True)
            print(usage, file=sys.stderr)
        else:
            print(json.dumps(dict(extra, ok=False, error='usage', message=message, usage=usage,
                                  **({'cmd': verb} if verb else {}))), flush=True)
        sys.exit(EXIT['usage'])


ADVANCED = '--help-all' in sys.argv
_ROOT_PARSER = []   # the built root parser, for did-you-mean in JsonParser.error


def adv(text):
    """help for diagnostic / lab options: shown by --help-all only (progressive disclosure)"""
    return text if ADVANCED else argparse.SUPPRESS


def _minutes_limit_help():
    """tooling r8: the session limit, in `up --help` and `help up`, only while this kit has it (read when help is asked)"""
    if not any(x in ('-h', '--help', '--help-all', 'help') for x in sys.argv[1:]):
        return ''
    lim = CU.session_limit(CANON)
    return ('. ON THIS KIT: 1..%d, or exactly %s (%s)' % (lim['max'], lim['also'][0], lim['why'])) if lim else ''


_MINUTES_LIMIT_HELP = _minutes_limit_help()


# lab 2 C188: device settings, as Settings on a simulator. Each flag is on|off (on when given alone), sets one preference of
# the device and is kept for later launches until set again; unset = the device's current value. Token set.<name>.<on|off>.
DEVICE_SETTING_FLAGS = (('reducemotion', 'reduce_motion'), ('nonblinkingcursor', 'non_blinking_cursor'),
                        ('autocorrect', 'autocorrect'), ('prediction', 'prediction'))


def _add_registered_parser(sub, command, *, name=None, examples=None):
    return command.add_parser(
        sub.add_parser, advanced=ADVANCED, name=name, examples=examples,
        converters={CommandConverter.COORD_OR_REF: coord_or_ref,
                    CommandConverter.DURATION: dur_syntax,
                    CommandConverter.MILLISECONDS: dur_ms,
                    CommandConverter.MINUTES: CU.minutes},
        actions={CommandConverter.ORDERED_ARG: _OrderedArg},
        help_suffixes={'minutes': _MINUTES_LIMIT_HELP} if command is UP_SPEC else {},
    )


def parser():
    p = JsonParser(prog='frostline', allow_abbrev=False, description=__doc__.split('\n\n')[0],
                   epilog='also: frostline setup [--status|--verify|--derive|--xctest-platform DIR] (the iOS runtime, once); '
                          'frostline mcp (the tools over MCP stdio); frostline skill (the agent cheat sheet, docs/agent/SKILL.md). See docs/ALPHA-QUICKSTART.md.')
    p.add_argument('--dev-overlay', metavar='DIR', help='local developer host only: provider artifacts for up (docs/DEV-OVERLAY.md)')
    sub = p.add_subparsers(dest='cmd', required=True, parser_class=JsonParser)
    ex = lambda *lines: dict(formatter_class=argparse.RawDescriptionHelpFormatter, epilog='examples:\n' + '\n'.join('  ' + l for l in lines))
    pw = sub.add_parser('prewarm', help=argparse.SUPPRESS)   # canon4.12 (lab 4 L4-0060): setup and add call it
    pw.add_argument('--app', action='append', required=True, help='simulator .app; repeatable')
    pw.add_argument('--variant', default='')
    pw.add_argument('--timeout', type=float, default=420)
    pw.add_argument('--shot', help='save a screenshot of the first app\'s first screen here')
    pw.add_argument('--cache', choices=('now', 'later', 'off'), default='now', help='canon4.15: the simulator shared cache: build it in '
                    'the first launch (now), in the background after these launches (later; setup), or not at all (off)')
    pw.add_argument('--order', choices=('now', 'later'), default='now', help='canon4.21: the first-touch order record: right after the '
                    'launch (now), or by the background job after the shared cache is built (later; setup)')
    budget_args(pw)   # lab 4 L4-0100
    _add_registered_parser(sub, LIFECYCLE.ADD)
    _add_registered_parser(sub, host_reads.APPS)
    _add_registered_parser(sub, LIFECYCLE.REMOVE)
    _add_registered_parser(sub, LIFECYCLE.DATA)
    pf = sub.add_parser('push-file', help="put a file or folder into an app's home on this device (its Documents by default)", **ex(
        'frostline push-file KeePassium vault.kdbx                Documents/vault.kdbx (On My iPhone > KeePassium)',
        'frostline push-file Delta game.nes --to files             On My iPhone (the document picker lists it)',
        'frostline push-file MyApp seed.json "Library/Application Support/seed.json" --to home'))
    pf.add_argument('app', help='the app (added name, bundle id or .app path)')
    pf.add_argument('source', help='a file or folder (- = a tar on stdin)')
    pf.add_argument('dest', nargs='?', help='the name or relative path inside the place (end with / for a folder); default SOURCE\'s name')
    pf.add_argument('--to', choices=sorted(PUSH_PLACES), default='documents', help='documents (default), files (On My iPhone) or home')
    tr = sub.add_parser('trust', help="root certificates every later launch of the selected device trusts", **ex(
        'frostline trust add-root lab-ca.pem   trust a local CA (PEM or DER) on this device\'s later launches',
        'frostline trust list', 'frostline trust remove-root 8ddf7ef4'))
    tr.add_argument('action', choices=['add-root', 'remove-root', 'list'])
    tr.add_argument('target', nargs='?', help='add-root: a certificate file; remove-root: 8+ hex digits of its sha256')
    bn = sub.add_parser('bench', help='time what an agent cycle pays on this box (launch, start-up, ui-tree, screenshot, tap) and compare with the '
                        'performance budgets: exit 0 = within budget (tools/frostline_bench.py)',
                        **ex('frostline bench --quick', 'frostline bench --json', 'frostline bench --app Hello --as Hello'))
    bn.add_argument('--app', default='settings', help='an added app by name, or settings (default)')
    bn.add_argument('--as', dest='as_name', choices=('Hello', 'Settings', 'T3Code'), help="judge the app with this sample app's budgets")
    bn.add_argument('--reps', type=int, default=5, help='launches (default 5, the number the budgets are written for)')
    bn.add_argument('--quick', action='store_true', help='one launch: a first look')
    bn.add_argument('--scale', type=int, choices=(1, 3), help="the screen scale to launch at (default: the kit's rule for the app)")
    bn.add_argument('--budgets', metavar='FILE', help='budgets from a file ({"rules": [{mode, app, scale, metrics}]}, the release gate\'s format) instead of the built-in budgets')
    bn.add_argument('--allow-busy', action='store_true', help='measure although other devices are up')
    hp = sub.add_parser('help', help='all commands')
    hp.add_argument('topic', nargs='?', help='a command (frostline help up), or time: durations on a --time-scale device')   # canon4.37.5: `help time` parses (main() answers it before the parser)
    permit = sub.add_parser('_read-run', help=argparse.SUPPRESS)
    permit.add_argument('run')
    permit.add_argument('--session')
    u = _add_registered_parser(sub, UP_SPEC)
    NP.add_parser(sub, ex)
    _add_registered_parser(sub, LIFECYCLE.TEST)
    import frostline_artifacts as ART
    ART.add_parser(sub, ex)
    import frostline_region_record as REGION
    REGION.add_parser(sub, ex)
    sub.add_parser('selftest', help='canon4.10: check the kit, the derived inputs, systemd --user, the CPU set and disk')
    sn = sub.add_parser('snapshot', help='capture live threads, or save, restore, list and remove named app-data snapshots')
    sn.add_argument('--timeout', type=float, default=20)
    sn.add_argument('--out', help=argparse.SUPPRESS)
    sn.add_argument('--force', action='store_true', help=argparse.SUPPRESS)   # `snapshot save NAME APP --force` (OWN_FORCE: the parser is checked at this level)
    snap = sn.add_subparsers(dest='action')
    save = snap.add_parser('save', help='save a stopped app’s data as a named snapshot')
    restore = snap.add_parser('restore', help='clone a named snapshot into an empty device store')
    snap.add_parser('list', help='your snapshots: name, app, size, when, and your quota')
    remove = snap.add_parser('rm', help='delete one of your snapshots')
    for variant in (save, restore, remove):
        variant.add_argument('snapshot_name', metavar='NAME')
    for variant in (save, restore):
        variant.add_argument('--limit-mib', type=int, help='refuse a copy above this size (default 2048 MiB)')
    save.add_argument('snapshot_app', metavar='APP')
    save.add_argument('--force', action='store_true', default=argparse.SUPPRESS, help='replace a snapshot of this name (default: refuse)')
    _add_registered_parser(sub, LIFECYCLE.DOWN)
    _add_registered_parser(sub, host_reads.PS)
    _add_registered_parser(sub, STATUS_SPEC)
    ctrl = sub.add_parser('control', help='Check, take or give control of the running device')
    ctrl.add_argument('action', choices=('status', 'take', 'give'))
    _add_registered_parser(sub, host_reads.DEVICES)
    _add_registered_parser(sub, observation.SCREENSHOT)
    _add_registered_parser(sub, host_reads.GC)
    fwp = sub.add_parser('forward', help='what this device can reach through its owner\'s laptop: `forward ls`. A forward is added from the laptop client (frostline forward 8081): the device then reaches ADDRESS:PORT and the connection leaves from the laptop, e.g. to a local dev server or backend only the laptop can reach',
                         **ex('frostline forward ls', 'frostline forward address', 'on the laptop: frostline forward 8081'))
    fwp.add_argument('action', choices=['ls', 'address', 'agent', 'ended'], help='ls: this device\'s live forwards; address: the loopback address this device reaches them at; agent: the box end, started by the laptop client (frames on stdin/stdout)')
    fwp.add_argument('--id', help=argparse.SUPPRESS)
    fwp.add_argument('--port', type=int, help=argparse.SUPPRESS)
    fwp.add_argument('--name', help=argparse.SUPPRESS)
    fwp.add_argument('--why', help=argparse.SUPPRESS)
    _add_registered_parser(sub, observation.STATS)
    do = sub.add_parser('do', help='run a JSON sequence of input actions and label checks from stdin',
                        **ex("frostline do --json - < steps.json"))
    do.add_argument('source', choices=('-',), help='read the JSON step sequence from stdin')
    do.add_argument('--only', choices=('buttons', 'fields', 'text', 'all'), help='return compact rows from the last screen')
    URL.add_parser(sub, ex)
    _add_registered_parser(sub, observation.LOOK)
    _add_registered_parser(sub, TAP_SPEC)
    _add_registered_parser(sub, INPUT.ROTATE)
    POSTURE.add_display_parsers(sub, ex, dur_syntax)
    au = sub.add_parser('audio', help="the device's sound output, captured on the device clock (16-bit WAV): stats, copy, mux with a frame capture (lab 2 C109)")
    au.add_argument('--out', help='copy the WAV here (or, with --mux, the MP4)')
    au.add_argument('--mux', metavar='FRAMES_DIR', help='a frame capture (frames.raw + frames.json, CLOCK_MONOTONIC times) to mux with the audio')
    au.add_argument('--fps', type=int, default=60, help='with --mux: the video grid')
    au.add_argument('--window', type=float, default=1.0, help='stats window in seconds')
    au.add_argument('--per-window', action='store_true', help='list RMS/peak for every window')
    oc = sub.add_parser('ocr', help='visible text on the current frame: OCR lines with boxes in points (lab 4 L4-0109)')
    oc.add_argument('--text', help='only the places showing this text')
    oc.add_argument('--contains', action='store_true')
    _add_registered_parser(sub, INPUT.DOUBLE_TAP)
    _add_registered_parser(sub, INPUT.PINCH)
    mt = sub.add_parser('multitouch', help='up to 5 fingers from a JSON path list ')
    mt.add_argument('path')
    mt.add_argument('--semantics', choices=('frames', 'xctest'),
                    help='frames (default): the samples, linearly interpolated at frame_ms; xctest: play them as XCTest pointer-path '
                         'events, the way Apple\'s simulator does for XCUITest and agent-device (60 Hz, Recap\'s curve)')
    _add_registered_parser(sub, INPUT.SWIPE)
    rc = sub.add_parser('record', **ex('frostline record /tmp/take --seconds 10   (every presented frame + its present time)',
                                       'frostline record /tmp/take --native --seconds 5 --video   (every frame at the app\'s scale: 3x by default)',
                                       'frostline record /tmp/take --background ... frostline record --stop /tmp/take',
                                       'frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video'))
    rc.add_argument('out', help='output directory (frames/, frames.json, timestamps.txt, frames.ffconcat, summary.json)')
    rc.add_argument('--seconds', type=dur_syntax,
                    help='maximum app seconds (default up to 10 within the native raw budget; wall:S = host seconds; at most 600 s on the host)')
    rc.add_argument('--background', action='store_true', help='return at once; end with frostline record --stop DIR')
    rc.add_argument('--stop', action='store_true', help='end a --background recording in DIR and print its summary')
    rc.add_argument('--owner', metavar='PID:START', help='end the take when that process ends (a code-mode run passes its own; '
                    'START is field 22 of /proc/PID/stat)')
    rc.add_argument('--status', action='store_true',
                    help='print what the recording in DIR is doing (DIR/live.json: state, frames written, last present age)')
    rc.add_argument('--start-on-motion', action='store_true',
                    help='keep the still first frame, then start the --seconds clock at the first new presented frame')
    rc.add_argument('--motion-timeout', type=float, default=30.0, metavar='S',
                    help='with --start-on-motion: give up (exit 17, still) after S app seconds without a new frame (default 30)')
    rc.add_argument('--min-frames', type=int, default=2, metavar='K',
                    help='fewer than K frames, or a screen that never changed, is the error `still` (exit 17); the take is '
                         'kept. 1 = a still take is fine (default 2)')
    rc.add_argument('--quiet', action='store_true', help='no progress line on stderr every 2 s (DIR/live.json is still written)')
    crop = rc.add_mutually_exclusive_group()
    crop.add_argument('--element', help='follow one accessibility label, identifier or #layer ID and save the cropped take')
    crop.add_argument('--rect', help='save a fixed crop x,y,w,h in points throughout the take')
    rc.add_argument('--watch-window', action='store_true', help=argparse.SUPPRESS)
    rc.add_argument('--region', help='x,y,w,h in points: count the frames whose pixels changed there (a game viewport)')
    rc.add_argument('--scale', default='native', help='native (the framebuffer scale) | 1 | 2 | 3 (above native: --video upscales)')
    rc.add_argument('--video', action='store_true', help='also encode video.mkv (VFR H.264, each frame at its own ms) with ffmpeg if present')
    rc.add_argument('--video-format', choices=('mkv', 'mp4'), help='encode the take as this format (default with --video is mkv)')
    rc.add_argument('--trim-idle', help='cap still holds in the encoded video at this many app seconds, preserving the original frames')
    rc.add_argument('--no-audio', action='store_true', help='--video without the device audio track (muxed by default when the session captures audio)')
    rc.add_argument('--raw', action='store_true', help='frames.raw (RGBA back to back) instead of PNGs: fastest, largest (a 3x frame is 12.6 MB), '
                    'and no video: leave it off for a take you want to watch (PNG is the default)')
    rc.add_argument('--adaptive-rate', action='store_true', help='let the adaptive frame rate drop the display to 30 Hz during the take when the CPUs '
                    'are oversubscribed (default: the take holds 60 Hz; summary.json frame_rate says which)')
    rc.add_argument('--native', action='store_true',
                    help="every presented frame is rendered again at the app's scale (3x on a 3x device; --scale 1|2|3 "
                         "to choose); --raw is then BGRA. Costs about 40 to 60 ms of render per frame at 3x and about 27 ms at 2x (measured), "
                         "so a moving screen is recorded at 10 to 15 frames a second at 3x")
    rc.add_argument('--max-mb', type=int, default=4096, help='a safety stop: the take ends when what it has written passes this (default 4096; the raw frames the device writes count unless --release-raw frees them: 12.6 MB each at 3x). What a frame costs: '
                    'the 402x874 screen is 1.4 MB raw at 1x, 5.6 MB at 2x, 12.6 MB at 3x (PNG files are about a third of that; --native '
                    'writes every presented frame raw first). A screen that moves all the time presents 60 frames a second: 3x fills 4096 MB '
                    'in about 5 app seconds, 40000 MB in 53. Native preflight budgets the raw writes even with --release-raw. '
                    '--fps reduces kept frames and video.')
    rc.add_argument('--quality', choices=('fast', 'full'), help='--native takes: fast (default) encodes video.mkv as the frames arrive (x264 ultrafast crf 23, '
                    'about 22 KB a frame; the raw frames the device writes meanwhile are removed when the take ends); full keeps every frame lossless as a PNG (about 200 KB a frame at 3x, '
                    'also made as they arrive) for strips, motion and a clip people will watch. --raw keeps the unencoded frames (12.6 MB each at 3x)')
    rc.add_argument('--release-raw', action='store_true', help='advanced, --native: free the disk behind each raw frame once it is encoded (fallocate). '
                    'MEASURED to stall the device frame writer on one kit, so off by default: the raw file keeps its size and --max-mb counts it')
    rc.add_argument('--fps', type=float, metavar='N', help='keep at most N presented frames per APP second (one per 1000/N ms of app time, '
                    'whatever the time scale): 15 fps for 95 s is 1425 frames. The rest are not written or encoded. With --native the device still writes every present raw, so --fps thins the video, not the raw file that --max-mb counts. Not with --every')
    rc.add_argument('--every', type=float, metavar='MS', help='keep at most one presented frame per MS milliseconds of APP time (--fps 10 = --every 100)')
    rc.add_argument('--slowmo', type=int, metavar='N', help='the session must run at --time-scale N; implies --strip and --motion')
    rc.add_argument('--strip', action='store_true', help='also write DIR/strip.png, a contact sheet at fixed app-time steps')
    rc.add_argument('--strip-every', type=float, metavar='MS', help='with --strip: one tile every MS of app time (default: 12 tiles)')
    rc.add_argument('--strip-count', type=int, default=12, help=argparse.SUPPRESS)
    rc.add_argument('--motion', action='store_true', help="also export every frame's layer values to DIR/motion (frostline motion)")
    cp = sub.add_parser('capture', help='one command: run a flow with the recorder on at the native scale and encode at --fps (real time; --time-scale auto picks a slowed clock)',
                        **ex('frostline capture /tmp/clip --app SampleApp --flow pan.yaml --scale 3 --fps 60',
                             'frostline capture /tmp/clip --app SampleApp --setup open-map.yaml --check "visible:Search" --flow pan.yaml',
                             'frostline capture /tmp/clip --app SampleApp --flow pan.yaml --time-scale auto   (a slowed clock for a smooth 60 fps clip)',
                             'frostline capture /tmp/clip --app SampleApp --flow pan.yaml --time-scale 16 --no-rehearse'))
    cp.add_argument('out', help='a new directory: capture.mp4, capture.json, take-tsN/ (frames + times), flow-tsN/ (the flow report)')
    cp.add_argument('--app', required=True, help='the added app name (frostline apps)')
    cp.add_argument('--flow', required=True, help='the flow to capture (.yaml Maestro subset, or .json run with --live)')
    cp.add_argument('--setup', metavar='FLOW', help='a flow that reaches the screen first; it runs before the recorder starts and is not in the clip')
    cp.add_argument('--check', action='append', metavar='COND',
                    help='must hold before the recorder starts (after --setup), else nothing is recorded and capture fails with '
                         'exit 16 and a screenshot: visible:LABEL, gone:LABEL or pixel:X,Y,W,H=RRGGBB@P (frostline expect --help). '
                         'Repeatable; checked in the rehearsal and in every take')
    cp.add_argument('--check-timeout', type=dur_syntax, default=None, help='app seconds to wait for --check (default %g)' % EXPECT_TIMEOUT_S)
    cp.add_argument('--retries', type=int, default=None, metavar='K',
                    help='takes to add at the next time scale when the app\'s own present rate shows the scale was too low '
                         '(more than 10 %% of its motion intervals late) or frames were missed (default 1 with --time-scale auto, 0 with N)')
    cp.add_argument('--scale', default='3', choices=('1', '2', '3'), help='the screen scale the app sees and the clip has (default 3)')
    cp.add_argument('--fps', type=int, default=60, help='the clip\'s frame rate (default 60)')
    cp.add_argument('--time-scale', default='1', help='1 (default): the app\'s clock runs in real time, as for a user; the clip is what a real run looks like, '
                    'with the frames this box could present. N, or auto (from a rehearsal\'s measured frame cost), slows the app\'s clock for a smooth clip: '
                    'opt in, because a slowed clock breaks what an app times (undo windows, debounces, toasts)')
    cp.add_argument('--rehearse', action='store_true', help='with --time-scale 1 or N: also rehearse the flow once first (auto always does)')
    cp.add_argument('--seconds', type=float, help='the longest take in app seconds (default up to 120 within the raw frame budget)')
    cp.add_argument('--max-missed', type=int, default=None, help='presented frames the take may miss before capture fails (default 0 with --time-scale auto or N; with 1 the missed frames are reported, not failed: the clip shows real time)')
    cp.add_argument('--max-mb', type=int, default=24576,
                    help='the take fails when its frames pass this before the flow ends (default 24576: about 30 s of 3x at 60 fps)')
    cp.add_argument('--no-rehearse', action='store_true', help='skip the rehearsal of --time-scale auto (needs --time-scale N)')
    cp.add_argument('--up-arg', action='append', metavar='ARG', help='an extra argument for both launches, repeatable '
                    '(--up-arg=--location --up-arg=25.8,-80.2 --up-arg=--variant --up-arg=alertallow)')
    tk = sub.add_parser('take', help='one call: start the recorder, run the steps, wait until the screen is still, return numbers, flags and one strip',
                        **ex('frostline take /tmp/take1 --step \'tap-label "General"\'',
                             'frostline take /tmp/take1 --flow open-card.yaml --motion "Card" --video',
                             'frostline take /tmp/take1 --step \'tap-label "General"\' --scale 2'))
    tk.add_argument('out', help='a new directory: take/ (frames, frames.json, summary), strip.png, take.json, video.mkv with --video')
    tk.add_argument('--step', action='append', metavar='CMD', help='a frostline command to run while recording, without the word frostline (repeatable, in order)')
    tk.add_argument('--flow', action='append', metavar='FILE', help='a flow file to run while recording (repeatable)')
    tk.add_argument('--until-still', type=int, default=800, metavar='MS', help='stop when the screen has been still this long, app ms (default 800)')
    tk.add_argument('--max-s', type=float, metavar='S', help='the longest take in app seconds (default up to 30 within the native raw budget); at time scale N it costs S x N host seconds, at most 600')
    tk.add_argument('--tail', type=int, default=400, metavar='MS', help='keep recording this long after the screen is still: a change in it is a late layout shift (default 400 app ms)')
    tk.add_argument('--assert', dest='assertion', action='append', metavar='CHECK', help='a check on the take, pass or fail per line, no picture needed (repeatable): still_at<=MS, '
                    'changes=N, late_frames<=N, no:flicker|gap|late-change|blank|missed|position-jump|never-still, moved:ELEMENT, duration:ELEMENT=LO..HI (ms), '
                    'curve:ELEMENT=NAME, overshoot:ELEMENT<=PCT; the element ones need --motion. A failed check makes the take fail with error expectation')
    tk.add_argument('--map', action='store_true', help='also write change-map.png: one frame-sized picture, brightness = how often each part of the screen changed, every changed region boxed and named by the ui-tree element it overlaps (text beside it: element, region, first and last change)')
    tk.add_argument('--tiles', type=int, default=TAKE_TILES, metavar='N', help='tiles in strip.png, chosen at the change points (default 12)')
    tk.add_argument('--motion', action='append', metavar='ELEMENT', help='time this element (needs the app to export layers: duration, curve, overshoot, stutter); repeatable')
    tk.add_argument('--video', action='store_true', help='also write video.mkv (a person will watch it: an agent does not need it)')
    tk.add_argument('--fps', type=int, default=None, help='keep at most this many frames per app second. Native recording budgets every raw present.')
    tk.add_argument('--scale', choices=('2', '3'), help='frames at this scale instead of the presented 402x874: 2 is the middle option (5.6 MB a frame, 27 ms of render), 3 the app\'s own scale')
    tk.add_argument('--native', action='store_true', help='frames at the app\'s own 3x: 12.6 MB and about 43 ms of render each, so a take stops at --max-mb after about 330 frames')
    tk.add_argument('--quality', choices=('fast', 'full'), default='fast', help='with --scale/--native: fast (video as the frames arrive) or full (lossless PNG)')
    tk.add_argument('--max-mb', type=int, default=4096, help='a safety stop for the recorder (default 4096)')

    _add_registered_parser(sub, INPUT.TYPE)
    _add_registered_parser(sub, INPUT.HOLD)
    _add_registered_parser(sub, INPUT.KEY)
    loc = sub.add_parser('locate', help='deterministic element locator over current rows (label, role, position, next-to, ordinals); returns up to 5 candidates with scores and resolved/ambiguous',
                         **ex('frostline locate "the past tab"', 'frostline tap --locate "top right button"', 'frostline type --locate "username field" "alice"'))
    loc.add_argument('query', help='plain description of the element to locate')
    _add_registered_parser(sub, CONDITIONS.WAIT_STABLE)
    _add_registered_parser(sub, CONDITIONS.WAIT_HOME)
    _add_registered_parser(sub, LOGS.LOGS)
    _add_registered_parser(sub, CONDITIONS.WAIT)
    rn = sub.add_parser('run', help='run sandboxed JavaScript or TypeScript next to the device (`run -c SCRIPT | -`), or inspect past runs (`run show|list`)',
                        **ex('frostline run show --json            the last run of this device', 'frostline run list',
                             "frostline run -c 'console.log(d.rows({only: \"buttons\"}))'",
                             'frostline run - --timeout 60 --out-tokens 3000 < script.py'))
    rn.add_argument('action', nargs='?', help='show | list | - (script from stdin) | FILE.js | FILE.ts')
    rn.add_argument('name', nargs='?', default='last', help='show: last (default) or a run name')
    rn.add_argument('-c', dest='code', help='inline script for code mode')
    rn.add_argument('--types', action='store_true', help='print the code-mode TypeScript declaration')
    rn.add_argument('--lang', choices=('js', 'ts'), help='script language (default: file extension or js)')
    rn.add_argument('--timeout', type=float, default=60.0, help='code mode: wall timeout in seconds (default 60, max 600)')
    rn.add_argument('--out-tokens', type=int, default=3000, help='code mode: result cap in tokens (default 3000, range 256 to 20000)')
    rn.add_argument('--wait', type=float, default=0, help='code mode: queue up to this many seconds behind a script already running on this device '
                    '(default 0: answer busy at once; scripts on other devices of your account run in parallel)')
    rn.add_argument('--limit', type=int, default=20, help='list: at most this many (default 20)')
    rn.add_argument('--all', action='store_true', help="list: also the kit's own launches (warm-up and cache builds)")
    _add_registered_parser(sub, observation.UI_TREE)
    _add_registered_parser(sub, CONDITIONS.WAIT_FOR)
    mo = sub.add_parser('motion', help='per-element motion: what moved, timelines, curve fits, stutter (the app\'s per-frame layer export)',
                        **ex('frostline motion start', 'frostline motion stop /tmp/motion',
                             'frostline motion analyze /tmp/motion --element "Card" --plot /tmp/curve.png',
                             'frostline motion timeline /tmp/motion --element "Card" --fields cx,cy,opacity',
                             'frostline motion stutter /tmp/motion'))
    mo.add_argument('action', choices=('start', 'stop', 'status', 'list', 'timeline', 'analyze', 'stutter'))
    mo.add_argument('dir', nargs='?', help='the export directory (stop writes it; the others read it; default: the last stop)')
    mo.add_argument('--element', help='a label (accessibility label, text or identifier) or a layer id from motion list')
    mo.add_argument('--channel', help='analyze: only these, comma separated: cx,cy,w,h,opacity,eff_opacity,sx,sy,rot')
    mo.add_argument('--plot', help='analyze: write the largest move (samples and fitted curve) as a PNG here')
    mo.add_argument('--every', type=int, default=1, help='timeline: every Kth sample')
    mo.add_argument('--fields', help='timeline: only these fields (comma separated)')
    mo.add_argument('--top', type=int, default=15, help='list: how many elements')
    mo.add_argument('--target-fps', type=float, help='stutter: the frame rate the app should hold (default: its median tick)')
    mo.add_argument('--layers', type=int, default=2000, help='start: at most this many layers per frame (default 2000)')
    mo.add_argument('--frames', type=int, default=36000, help='start: stop after this many frames (default 36000)')
    mo.add_argument('--mb', type=int, default=64, help='start: ring size in MB (default 64; the newest half-ring is always kept)')
    mo.add_argument('--max-mb', type=int, default=512, help=argparse.SUPPRESS)
    xp = sub.add_parser('explore', help='crawl an app within a budget and report what looks wrong on every screen',
                        **ex('frostline explore Wikipedia --out /tmp/x3', 'frostline explore Wikipedia --scale 1 --out /tmp/x1',
                             'frostline explore diff /tmp/x3 /tmp/x1 --names 3x,1x'))
    xp.add_argument('app', help='an added app (frostline apps), or "diff" with two explore directories')
    xp.add_argument('more', nargs='*', help=argparse.SUPPRESS)
    xp.add_argument('--out', help='directory for explore.json, sheet.md, sheet.html and the pictures')
    xp.add_argument('--screens', type=int, default=40, help='stop recording new screens after this many (default 40)')
    xp.add_argument('--depth', type=int, default=3, help='tap nothing on screens this many taps from the first screen (default 3); they are still recorded and judged')
    xp.add_argument('--minutes', type=float, default=10, help='stop tapping after this many wall minutes (default 10)')
    xp.add_argument('--per-screen', type=int, default=10, help='taps tried per screen (default 10)')
    xp.add_argument('--scale', type=int, choices=(1, 2, 3), help='the screen scale for this crawl (default: the device default)')
    xp.add_argument('--device-type', metavar='NAME', help='device screen size and identity (as frostline up --device-type)')
    xp.add_argument('--skip', metavar='REGEX', help='also never tap labels matching this (added to the built-in list)')
    xp.add_argument('--only', metavar='REGEX', help='tap only labels matching this')
    xp.add_argument('--alerts', choices=('allow', 'deny'), default='allow', help='how permission alerts are answered (default allow)')
    xp.add_argument('--clear-state', action='store_true', help='start from a fresh install of the app')
    xp.add_argument('--sign-in-flow', metavar='LOGIN.yaml', help='run a Maestro flow before crawling a local test account')
    xp.add_argument('--signed-in', metavar='LABEL', help='visible label that confirms successful sign-in')
    xp.add_argument('--sign-in-env', metavar='FILE', help='private KEY=VALUE credentials file or - for stdin, as for frostline flow')
    xp.add_argument('--names', help='diff: names for the two crawls, e.g. 3x,1x')
    xp.add_argument('--quiet-progress', action='store_true', help='no progress lines on stderr')
    st = sub.add_parser('strip', help='contact sheet of a recording at fixed app-time steps (PNG)',
                        **ex('frostline strip /tmp/take', 'frostline strip /tmp/take --every 50 --from 200 --to 900',
                             'frostline strip /tmp/take --element "Card" --count 8'))
    st.add_argument('recording', help='a frostline record directory')
    st.add_argument('--out', help='directory for strip.png (default: the recording)')
    st.add_argument('--name', help=argparse.SUPPRESS)
    st.add_argument('--every', type=float, help='one tile every MS of app time')
    st.add_argument('--count', type=int, default=12, help='tiles over the window (default 12)')
    st.add_argument('--from', type=float, help='window start, ms from the first frame')
    st.add_argument('--to', type=float, help='window end, ms from the first frame')
    st.add_argument('--cols', type=int)
    st.add_argument('--crop', help='x,y,w,h in points')
    st.add_argument('--element', help="crop to this element's bounds over the window (needs a motion export)")
    st.add_argument('--motion', help='the motion export (default: RECORDING/motion)')
    _add_registered_parser(sub, INPUT.TAP_LABEL)
    _add_registered_parser(sub, INPUT.TAP_LABEL, name='find',
                           examples=('frostline find "Settings"', 'frostline find "Sign" --contains --wait 5'))
    _add_registered_parser(sub, INPUT.BACK)
    for _name in EXPECT_ACTIONS:   # lab 5 r5: every action can say what must happen after it
        add_expect_args(sub.choices[_name])
    for _name in ROW_ACTIONS:   # lab 5 r6
        add_settle_args(sub.choices[_name], default=_name in SETTLE_ACTIONS)
    _add_registered_parser(sub, CONDITIONS.EXPECT)
    ra = sub.add_parser('restart-app')
    ra.add_argument('--expect-visible', help='exact app label that must be visible after a fresh bundle response')
    ra.add_argument('--timeout', type=float, default=90)
    ra.add_argument('--settle', type=float, default=None, metavar='S', help='seconds to keep after the previous reload reached home before this one starts '
                    '(0 to 300; default %g; `frostline dev` takes it from settle_s in the project reload section)' % RELOAD_SETTLE_S)
    _add_registered_parser(sub, host_reads.DOCTOR)
    rp = sub.add_parser('report', help='one scrubbed, audited .tar.gz bug bundle for the last session (never uploads)', **ex(
        'frostline report', 'frostline report --run DIR', 'frostline report --run SID --out /tmp --max-mb 25'))
    rp.add_argument('--run', help='a run directory or session id (default: the last session)')
    rp.add_argument('--out', help='write the bundle into this directory (default: .)')
    rp.add_argument('--max-mb', type=float, default=25.0, help='bundle size cap in MB (default 25)')
    rp.add_argument('--shots', type=int, default=6, help='how many screenshots to include (default 6)')
    rp.add_argument('--redact', help='optional JSON file of extra secret values to redact')
    rp.add_argument('--usage', action='store_true', help='instead of a bundle: sum the call journal (FROSTLINE_JOURNAL) per verb: calls, wall ms, result bytes, images, errors by class; --run TAG (or --tag) picks one FROSTLINE_EVAL_RUN')
    rp.add_argument('--journal', help='with --usage: the journal file (default: $FROSTLINE_JOURNAL)')
    rp.add_argument('--tag', help='with --usage: only the calls of this FROSTLINE_EVAL_RUN tag')
    from frostline_autopsy import add_parser as add_autopsy_parser
    add_autopsy_parser(sub, ex)
    _add_registered_parser(sub, observation.SHOT)
    _add_registered_parser(sub, observation.EVIDENCE)
    sub.add_parser('_front-source')    # lab 5 r24: this kit's metro-ws-front.py bytes, for the client's one-call loop
    _add_registered_parser(sub, LIFECYCLE.RELAUNCH)
    fw = sub.add_parser('flow', help='run a flow: a scoreboard flow (.json, the canonical format) or a Maestro subset (.yaml)', **ex(
        'frostline flow flows/enteauth.json --app "Ente Auth"     its fixtures up, the app up, steps, down',
        'frostline flow flows/enteauth.json --live            the app that is up now (no up/down)',
        'frostline flow flows/x.json --app X --secrets s.json   values for {"secret": "FIXTURE.KEY"} steps (stdin: -)',
        'frostline flow flows/x.json --dry-run                check the file only',
        'frostline flow login.yaml                            a Maestro subset flow on the live session'))
    fw.add_argument('file', help='a scoreboard flow (.json steps; run by the scoreboard next to '
                    'it, see docs/agent/SKILL.md) or a Maestro subset flow (.yaml)')
    fw.add_argument('--output', help='directory for screenshots and report.json (default RUN/flows/<name>-<time>; .json: '
                    'scoreboard/results/flows/<time>-flow-<name>)')
    fw.add_argument('--dry-run', action='store_true', help='check the file against the supported subset only')
    fw.add_argument('--failure-as', help=argparse.SUPPRESS)     # the path the client will give that copy (what the result names)
    fw.add_argument('--failure-copy', help=argparse.SUPPRESS)   # the installed client's own folder for failure.png (no --output)
    fw.add_argument('--observe', action='store_true', help=argparse.SUPPRESS)   # r28 (compare): after each top-level step, OUTPUT/observe/NNN.png and NNN.json
    fw.add_argument('--strict', action='store_true',
                    help='.yaml: an input step (tapOn, swipe, inputText, pressKey, back...) that leaves the screen unchanged fails '
                         'the flow at that step (no effect) instead of passing; optional steps are exempt')
    fw.add_argument('--app', help='added app name or authorized .app path; YAML cold launch requires this unless a lab default is configured (appId asserts identity)')
    fw.add_argument('--live', action='store_true', help='.json: run on the app that is up now (no up, no down)')
    fw.add_argument('--secrets', help='.json: JSON {"FIXTURE.KEY": value} for the flow\'s secret steps ("-" = stdin); never printed')
    fw.add_argument('--no-fixtures', action='store_true', help='.json: do not start the flow\'s fixtures (your own servers)')
    fw.add_argument('--variant', help=adv('launch variant tokens; YAML applies these on cold launch and refuses changes to an active session'))
    fw.add_argument('-e', '--env', action='append', metavar='KEY=VALUE', help='.yaml: a ${KEY} value (Maestro -e); overrides '
                    'the flow\'s env. Put secrets in --env-file instead (a command line is visible to other processes)')
    fw.add_argument('--env-file', action='append', metavar='FILE', help='.yaml: KEY=VALUE lines from a mode-600 file of yours '
                    '(secrets: never printed; redacted in the report)')
    fw.add_argument('--app-id', help='.yaml: the flow\'s appId names this session\'s app (a dev build with another bundle id)')
    dv = sub.add_parser('dev', help='from a fresh session to app running, services up, on the screen you work on, in one call: the project file\'s bundle (added when it '
                                    'changed), services, app and default recipe; --build runs the project\'s own build command; leaves what started running when a stage fails', **ex(
        'frostline dev', 'frostline dev --build', 'frostline dev --recipe open-dev --minutes 60', 'frostline dev --dry-run',
        'frostline dev --ref 123 --backend https://api.test.example/v1   (pull request 123, fetched; then again with --trust-source COMMIT)'))
    dv.add_argument('--build', action='store_true', help='run the project file\'s `build:` command first (never run without this)')
    dv.add_argument('--build-timeout', metavar='S', help='seconds the build may take (default 1800)')
    dv.add_argument('--recipe', metavar='NAME', help='the recipe to end on (default: default_recipe of the project file)')
    dv.add_argument('--no-recipe', action='store_true', help='stop at the app: no recipe')
    dv.add_argument('--minutes', metavar='N', help='session length for the app, like up --minutes')
    dv.add_argument('--dry-run', action='store_true', help='say what each stage would do and do nothing')
    from frostline_dev import UP_VALUE_OPTIONS, UP_SWITCH_OPTIONS
    for label in UP_VALUE_OPTIONS + UP_SWITCH_OPTIONS:
        up_option = u._option_string_actions.get(label)
        if up_option is not None:
            options = {'action': 'store_true'} if label in UP_SWITCH_OPTIONS else {'metavar': up_option.metavar or 'VALUE'}
            help_text = argparse.SUPPRESS if up_option.help is argparse.SUPPRESS else 'passed to up: ' + up_option.help
            dv.add_argument(label, help=help_text, **options)
    dv.add_argument('--source', help='caller-owned worktree on this box')
    dv.add_argument('--repo', help='Git repository to fetch as the caller (default: the origin of this folder)')
    dv.add_argument('--ref', help='a branch, a full commit id or a pull request number (N or pull/N: its head through the repository\'s refs/pull/N/head); '
                                  'another ref of the same repository on this device is a switch that keeps what prepare installed; a switch that changes a '
                                  '`native:` path of the project file is refused until --build rebuilds the bundle')
    dv.add_argument('--app', metavar='NAME', help='the added app to run, instead of `app:` of the project file')
    dv.add_argument('--backend', metavar='URL', help='tell the app its backend the way the project file declares (backend_env or backend_arg); '
                                                      'refused when it declares none')
    dv.add_argument('--trust-source', nargs='?', metavar='COMMIT', help='let this exact commit run repo-declared commands (fetched --repo/--ref or reload: {kind: exec}): dev prints the commit; bare, it refuses and prints it')
    dv.add_argument('--source-limit-mib', type=int, help='maximum fetch size in MiB (default 2048); what prepare installs afterwards is reported, not capped')
    dv.add_argument('--reload', action='store_true', help='run the project\'s configured reload hook (reload: in .frostline/project.yaml) and verify the app screen')
    dv.add_argument('--expect-visible', help='app label used to prove successful loading')
    us = sub.add_parser('use', help='set, show or clear the default device of your agent session (needs one: frostline session start); a session starts on its own device a-ID', **ex(
        'frostline use', 'frostline use d2', 'frostline use --clear'))
    us.add_argument('name', nargs='?', help='device name to make the session\'s default for subsequent commands')
    us.add_argument('--clear', action='store_true', help='back to the session\'s own device a-ID')
    ss = sub.add_parser('session', help='one agent = one session = its own device: start a session (prints the line that makes a shell it), list yours, end one', **ex(
        'eval $(frostline session start)', 'frostline session start --name dj-lane', 'frostline session list', 'frostline session end ID'))
    ss.add_argument('action', nargs='?', default='list', choices=('start', 'list', 'end'))
    ss.add_argument('id', nargs='?', help='the session to end')
    ss.add_argument('--name', help='start: the session\'s name instead of a random id (letters, digits, hyphens, 14 at most); its device is a-NAME')
    ss.add_argument('--keep', action='store_true', help='start: the session is not ended when its connection goes (frostline session end does)')
    ss.add_argument('--grace', metavar='S', help='start: seconds after the connection goes before the device is stopped (default 120)')
    cm = sub.add_parser('compare', help='compare two builds of your app with the same flow or recipe (zero-config --base-app/--head-app, or Git --base/--head): '
                                        'the base runs twice (what differs between those runs is noise), the head once; '
                                        'exit 41 when a step changed, 0 when none did or every change is in --approve FILE, 11 when the flow or recipe failed, 40 infrastructure', **ex(
        'frostline compare --base-app build/Base.app --head-app build/Head.app --flow login.yaml',
        'frostline compare --base main --head my-branch --recipe open-feed',
        'frostline compare --base main --head 123 --recipe open-feed --approve .frostline/approved.json   (changes a reviewer accepted)',
        'frostline compare --base main --head my-branch --recipe open-feed --report-only   (the page, exit 0)'))
    cm.add_argument('--base-app', metavar='PATH.app', help='base simulator .app bundle (zero config; alternative to --base)')
    cm.add_argument('--head-app', metavar='PATH.app', help='head simulator .app bundle (zero config; alternative to --head)')
    cm.add_argument('--max-stage-mb', metavar='MB', type=float, help='maximum total staged input size in MiB for --base-app/--head-app/--flow (default 2048)')
    cm.add_argument('--flow', metavar='FILE.yaml', help='Maestro-subset flow file to run on both builds (alternative to --recipe; needs no .frostline/project.yaml)')
    cm.add_argument('--base', help='the Git ref to compare against (a branch, a tag or a commit of this repository)')
    cm.add_argument('--head', help='the Git ref under review')
    cm.add_argument('--recipe', help='a recipe of the project (frostline recipe list)')
    cm.add_argument('--app', help='added app name for ref compare (default: app in .frostline/project.yaml)')
    cm.add_argument('--backend', metavar='URL', help='the server both ref-compare runs use (like dev --backend)')
    cm.add_argument('--out', metavar='DIR', help='where the pictures and the result go (default frostline-compare-NAME-BASE-HEAD)')
    cm.add_argument('--approve', metavar='FILE', help='a JSON or YAML list of {step, region?, labels?} a reviewer accepted: those changes report approved and do not fail')
    cm.add_argument('--report-only', action='store_true', help='always exit 0; the report and result say what changed')
    cm.add_argument('--pixels', choices=('measured', 'off'), default='measured', help='measured: pictures compared with the noise between the two base runs left out; off: rows only')
    cm.add_argument('--trust-source', metavar='COMMIT', action='append', help='the commit of a fetched source you trust (as dev --trust-source); give it once for the base and once for the head')
    cm.add_argument('--head-ready', metavar='TEXT', help='the label the head shows when it is ready, when the change moves the project file\'s reload.ready (as dev --expect-visible, for the head only)')
    pj = sub.add_parser('project', help='what exists in this project (.frostline/): the app and whether it is added, bundle, build command, recipes, services, baselines, the device; and what to run next', **ex(
        'frostline project status'))
    pj.add_argument('action', nargs='?', default='status', help='status')
    rcp = sub.add_parser('recipe', help='run a recipe (a flow kept in the app repository, .frostline/recipes/NAME.yaml), or list them', **ex(
        'frostline recipe list                         the recipes of this project and your own scratch ones',
        'frostline recipe open-dev                     run one: stops at the first step that no longer matches and says why',
        'frostline recipe save login --last 8           the session\'s last 8 recorded actions as .frostline/recipes/login.yaml',
        'frostline recipe say -e MSG=hello             a ${MSG} value (secrets: --env-file FILE, mode 600)',
        'frostline recipe                              the project file\'s default_recipe'))
    rcp.add_argument('name', nargs='?', help='a recipe name, or "list"; none = default_recipe of .frostline/project.yaml. '
                                             '"save NAME --last N" writes the session\'s last N recorded actions as a new recipe')
    rcp.add_argument('save_name', nargs='?', help=argparse.SUPPRESS)
    rcp.add_argument('-e', '--env', action='append', metavar='KEY=VALUE', help='a ${KEY} value (like flow -e)')
    rcp.add_argument('--env-file', action='append', metavar='FILE', help='KEY=VALUE lines from a mode-600 file of yours (secrets)')
    rcp.add_argument('--app', help='added app name (default: app in .frostline/project.yaml; a session already up is used as it is)')
    rcp.add_argument('--app-id', help='the recipe\'s appId names this session\'s app (a dev build with another bundle id)')
    rcp.add_argument('--output', help='directory for screenshots and report.json')
    rcp.add_argument('--variant', help=adv('launch variant tokens (like flow --variant)'))
    rcp.add_argument('--strict', action='store_true', help='an input step that leaves the screen unchanged fails the recipe (like flow --strict)')
    rcp.add_argument('--dry-run', action='store_true', help='check the recipe file against the supported subset only')
    rcp.add_argument('--observe', action='store_true', help=argparse.SUPPRESS)   # r28: compare's per-step picture and rows, in OUTPUT/observe
    rcp.add_argument('--last', type=int, metavar='N', help='with `recipe save NAME`: this many of the session\'s latest recorded actions (default 20)')
    rcp.add_argument('--out', metavar='PATH', help='with `recipe save`: write the recipe to this file instead of .frostline/recipes/NAME.yaml')
    rcp.add_argument('--include-reads', action='store_true', help='with `recipe save`: keep the looks and screenshots between the actions as comments')
    rcp.add_argument('--emit-steps', action='store_true', help=argparse.SUPPRESS)
    sv = sub.add_parser('svc', help='the things your app needs around it (a backend, a tunnel), started detached with a readiness check and stopped by down. Each belongs to the '
                                    'device that started it (--device NAME; agents that omit it share "default"): a project service marked `shared: true` (one shared server for several devices) is '
                                    'started once, counted by the devices that use it, and stopped with the last of them; status shows the scope; down stops your device\'s, --every-device all of yours. Runs as you; '
                                    'the command, its children and what they start end together, even a daemon that clears its environment and starts a new session (the supervisor adopts it); '
                                    'after a killed supervisor nothing expires until status or down runs; HOST=127.0.0.1 is set; the log hides --env-file values (longest first; '
                                    'not values under 4 characters or ones the command transforms, such as base64; two values that overlap can show the tail of one); '
                                    'the command line is shown, so keep secrets out of it', **ex(
        'frostline svc up backend --port auto --ready http://127.0.0.1:${PORT}/health -- ./run-backend.sh',
        'frostline svc up backend                     a service the project file names (.frostline/project.yaml, services:)',
        'frostline svc up --all --dry-run                what the project file would start, and nothing started',
        'frostline svc status', 'frostline svc logs backend --tail 40', 'frostline svc down backend'))
    sv.add_argument('action', help='up, down, logs or status')
    sv.add_argument('name', nargs='?', help='the service name')
    sv.add_argument('rest', nargs=argparse.REMAINDER, help='--ready SPEC --port auto|N --ttl S --session --env-file F --cwd D --all --tail N --grep RE, then -- COMMAND ARGS')
    jb = sub.add_parser('job', help='run one command detached to its end; frostline wait --for job:NAME returns its exit code and last lines', **ex(
        'frostline job run build -- make -j4', 'frostline wait --for job:build --timeout 900', 'frostline job logs build --tail 40', 'frostline job status'))
    jb.add_argument('action', help='run, down, logs or status')
    jb.add_argument('name', nargs='?', help='the job name')
    jb.add_argument('rest', nargs=argparse.REMAINDER, help='--ttl S --env-file F --cwd D --tail N --grep RE, then -- COMMAND ARGS')
    sc = sub.add_parser('_scrub')   # lab 4 L4-0151 (hidden): the scoreboard's secret scrub of this state's own run dirs
    lp = sub.add_parser('ls-prep', help='seed the LaunchServices store and keep an app\'s registration (one services launch)')
    lp.add_argument('app', help='an app name from frostline apps, or an .app directory')
    lpb = sub.add_parser('_ls-prep')   # lab 2 C58 (hidden): the background form `add` starts
    lpb.add_argument('--app', required=True)
    cb = sub.add_parser('_cache-build')   # canon4.15 (hidden): the background shared-cache build
    cb.add_argument('--app', required=True)
    cb.add_argument('--variant', default='')
    cb.add_argument('--why', default='')
    cb.add_argument('--reorder-only', action='store_true')   # lab 4 L4-0122: the pending order-record pass only
    cb.add_argument('--ls-only', action='store_true')   # canon4.19: the queued LaunchServices preps only
    ww = sub.add_parser('_warm-wait')   # canon4.34 (hidden): frostline update's warm-up on the installed route (kick, then wait)
    ww.add_argument('--since', type=float, default=0)
    ww.add_argument('--timeout', type=float, default=900)
    vg = sub.add_parser('_views-gc')   # canon4.34 (hidden): remove cached resource views of old kits (frostline_views.py)
    vg.add_argument('--keep', type=int, default=None)
    vg.add_argument('--dry-run', action='store_true')
    ck = sub.add_parser('_cache-kick')   # canon4.24 (hidden): setup on an already set-up state starts the shared-cache build
    ck.add_argument('--app', required=True)
    oc = sub.add_parser('_order-check')   # lab 4 L4-0134 (hidden): the detached order-record check after first UI
    oc.add_argument('--sid', required=True)
    oc.add_argument('--app', default='')
    oc.add_argument('--variant', default='')
    sv = sub.add_parser('_supervise')
    sv.add_argument('sid')
    sv.add_argument('--step', default=None)   # go-device-worker: one decision for the parked Go supervisor
    sv.add_argument('--resume-fd', type=int, default=None)   # go-device-worker: back from the parked Go supervisor
    sv.add_argument('--resume-sha256', default=None)
    sv.add_argument('overlay_source', nargs='?', help=argparse.SUPPRESS)
    sv.add_argument('--pool-refill', action='store_true', help=argparse.SUPPRESS)
    G.add_timeouts(sub.choices)   # tooling lane: every verb takes --timeout
    public_help(p)
    _ROOT_PARSER[:] = [p]
    CU.fill_examples(p)   # tooling lane r3: every verb has an example (help VERB, help --json)
    return p


# lab 4 L4-0189 (dogfood 4.34 #10): help text carried where each option came from ("lab 3 v62: ...", "(lab 4 L4-0109)",
# "canon4.24: ..."). Users see the option, not the provenance: it is stripped from every description, epilog and option help
# when the parser is built (the source comments keep it). PROVENANCE is the shape test_public_help checks for.
PROVENANCE = r'(?:lab ?\d(?: (?:v\d+|t\d+|C\d+|P\d+|glass phase \w+))?(?: L\d-\d{4})?|L\d-\d{4}|canon ?4\.\d+(?:\.\d+)?(?: r\d+)?(?: lab bisect)?|devx DX-\d{4})'
_PROV_LEAD = re.compile(r'^(?:' + PROVENANCE + r'(?:, ?' + PROVENANCE + r')*)(?: \([^)]*\))?: ')
_PROV_PAREN = re.compile(r' ?\((?:' + PROVENANCE + r')(?:[;,] ?[^)]*)?\)')
_PROV_ANY = re.compile(r'\b' + PROVENANCE + r'\b')


def public_text(text):
    """strip lab/canon provenance from one help string (see PROVENANCE)"""
    if not isinstance(text, str) or text == argparse.SUPPRESS:
        return text
    t = _PROV_LEAD.sub('', text)
    t = _PROV_PAREN.sub('', t)
    t = re.sub(r'[;,] ?' + PROVENANCE + r'(?=\))', '', t)                 # "(... ; L4-0109)"
    t = re.sub(r'(?m)(?:^|(?<=[.;] ))' + PROVENANCE + r'[:,] ', '', t)   # "... . lab 3 v58: ..."
    return t


def public_help(p, seen=None):
    seen = seen if seen is not None else set()
    if id(p) in seen:
        return
    seen.add(id(p))
    p.description, p.epilog = public_text(p.description), public_text(p.epilog)
    for act in p._actions:
        act.help = public_text(act.help)
        if isinstance(act, argparse._SubParsersAction):
            for ca in act._choices_actions:
                ca.help = public_text(ca.help)
            for sp in act.choices.values():
                public_help(sp, seen)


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
        raise Fail('busy', 'A session is live: %s. End it first, then run this again.' % _holder_text(_holder(SESSION, cur)),
                   next='frostline down')   # L4-0247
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
            p = subprocess.run(me + ['up', '--ephemeral', '--name', name, '--app', str(path), '--minutes', '23' if gen else '10',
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
            d = subprocess.run(me + down_own(name, 'prewarm: its own launch'), capture_output=True, text=True, env=env, timeout=180)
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
        if rows[-1]['ok'] and getattr(a, 'order', 'now') == 'later' and INSTALLED and getattr(a, 'cache', 'now') == 'later':
            # canon4.21 goal 3: the background job records it after its shared-cache build (_bg_reorder_apps reads this list)
            _setup_order_defer(path)
            rows.append({'app': str(path), 'attempt': 'first-touch-order', 'ok': True, 'deferred': 'after the shared cache (background)'})
        elif rows[-1]['ok'] and shared():
            rows.append({'app': str(path), 'attempt': 'first-touch-order', 'ok': True, 'skipped': 'other devices are live (L4-0100)'})
        elif rows[-1]['ok'] and _order_over_budget(rows[-1]):   # lab 4 L4-0140: bounded under host load
            rows.append(_order_provisional(path, a, _order_over_budget(rows[-1])))
        elif rows[-1]['ok']:
            rows.append(_prewarm_order(me, env, path, a, budget))   # lab 4 L4-0081
    out = {'ok': all(r['ok'] for r in rows), 'apps': rows}
    if getattr(a, 'cache', 'now') == 'later' and out['ok'] and INSTALLED and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off':
        out['shared_cache'] = _cache_spawn(a.app[0], a.variant or '', why='setup')   # canon4.15
    return out


BG_RECORD = AGENT_ROOT / 'bgcache.json'
BG_STARTING = AGENT_ROOT / 'bgcache.starting'


def _bg_starting():
    # setup returns after spawning the worker, which may not hold BG_LOCK yet.
    try:
        pid = int(BG_STARTING.read_text())
        argv = pid_argv(pid) or ()
        rec = _bg_record()
        return (b'_cache-build' in argv and rec.get('pid') != pid
                and BG_STARTING.stat().st_mtime > time.time() - 15)
    except (OSError, ValueError):
        return False
SETUP_ORDER = AGENT_ROOT / 'setup-order.json'   # canon4.21 goal 3: apps whose order record setup left to the background job


def _setup_order_defer(path):
    try:
        cur = json.loads(SETUP_ORDER.read_text())
    except (OSError, ValueError):
        cur = []
    if str(path) not in cur:
        AGENT_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = SETUP_ORDER.with_name(SETUP_ORDER.name + '.%d' % os.getpid())
        tmp.write_text(json.dumps(cur + [str(path)]))
        os.replace(tmp, SETUP_ORDER)


def _setup_order_apps():
    try:
        return [{'path': x} for x in json.loads(SETUP_ORDER.read_text()) if Path(x).is_dir()]
    except (OSError, ValueError, TypeError):
        return []
BG_LOCK = AGENT_ROOT / 'bgcache.lock'
BG_WANT = AGENT_ROOT / 'bgcache.want'   # canon4.24 (lab 3 v52 item 5): a shared-cache build waiting for the lock


BG_HOLDER = AGENT_ROOT / 'bgcache.holder'   # canon4.25: who holds BG_LOCK: {"pid", "kind": build | reorder | ls, "at"}


def _bg_holder_write(kind):
    with contextlib.suppress(OSError):
        tmp = BG_HOLDER.with_name('bgcache.holder.%d' % os.getpid())
        tmp.write_text(json.dumps({'pid': os.getpid(), 'kind': kind, 'at': time.time()}) + '\n')
        os.replace(tmp, BG_HOLDER)


def _bg_building():
    """canon4.25 (lab 3 v54 item 4): True only while the lock holder is a shared-cache BUILD that is alive. bgcache.json's
    state said 'building' after a build was killed (a kit upgrade, a reboot, down of the background device), and an order-record
    pass that later held the lock (started by a `down`'s kick) then made every build request answer "already running" instead of
    queueing, so the next kit's cache was never built (MEASURED lab 3 v54: 3 times in one round, setup said already running)."""
    if not _bg_busy():
        return False
    try:
        h = json.loads(BG_HOLDER.read_text())
        return h.get('kind') == 'build' and os.path.exists('/proc/%d' % int(h.get('pid') or 0))
    except (OSError, ValueError, TypeError):
        return _bg_record().get('state') == 'building'   # a holder from before canon4.25


def _bg_want_read():
    try:
        return json.loads(BG_WANT.read_text())
    except (OSError, ValueError):
        return None


def _bg_want_write(app, variant, why):
    try:
        AGENT_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = BG_WANT.with_name('bgcache.want.%d' % os.getpid())
        tmp.write_text(json.dumps({'app': str(app), 'variant': variant or '', 'why': why, 'at': time.time()}) + '\n')
        os.replace(tmp, BG_WANT)
    except OSError:
        pass


def _bg_want_take():
    w = _bg_want_read()
    with contextlib.suppress(OSError):
        BG_WANT.unlink()
    return w


def _bg_yield_to_build():
    """canon4.24: an order-record or LaunchServices pass hands the lock to a queued shared-cache build: started again
    detached once this pass let the lock go (its unrecorded apps stay pending for the next pass)."""
    w = _bg_want_take()
    if not w or not w.get('app'):
        return None
    try:
        return _cache_spawn(w['app'], w.get('variant') or '', why='%s (after a background pass yielded)' % (w.get('why') or 'queued'),
                            _after_release=True)
    except Exception as e:   # noqa: BLE001
        return {'error': repr(e)[:200]}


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


def _cache_spawn(app, variant, why, reorder_only=False, ls_only=False, _after_release=False):
    """canon4.15: start `frostline _cache-build` detached (own session; output in STATE/frostline-agent/bgcache.log).
    lab 4 L4-0122: reorder_only = only the order-record pass for the admitted generation (no build launch).
    canon4.24 (lab 3 v52): a build asked for while an order-record/LaunchServices pass holds the lock is queued (BG_WANT); the
    pass gives the lock up at its next quiet-host wait and starts the build (it used to wait up to 30 min, and launches ran
    uncached meanwhile)."""
    if not _after_release and _bg_busy():
        if not reorder_only and not ls_only and not _bg_building():   # canon4.25: by the holder, not bgcache.json's state
            _bg_want_write(app, variant, why)
            return {'state': 'queued', 'note': 'a background order/LaunchServices pass is yielding to the shared-cache build'}
        return {'state': 'building', 'note': 'a background build is already running'}
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    log = open(AGENT_ROOT / 'bgcache.log', 'ab')
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable')
    env.pop('FROSTLINE_DEVICE', None)
    # lab 4 L4-0117: a traced launch (prewarm, add's warm-up) that spawns the build must not hand it the tracer switch: the
    # build's own launch then traced the whole build and wrote a record for its app (MEASURED c415p: Settings, 8.4 GB).
    env.pop('FROSTLINE_READAHEAD_TRACE', None)
    p = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '_cache-build', '--app', str(app), '--variant', variant,
                          '--why', why] + (['--reorder-only'] if reorder_only else []) + (['--ls-only'] if ls_only else []),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True, env=env)
    log.close()
    if not reorder_only and not ls_only:
        with contextlib.suppress(OSError):
            tmp = BG_STARTING.with_name('bgcache.starting.%d' % os.getpid())
            tmp.write_text(str(p.pid))
            os.replace(tmp, BG_STARTING)
    return {'state': 'building', 'pid': p.pid, 'log': str(AGENT_ROOT / 'bgcache.log'),
            'cpus': _bg_cpus() if reorder_only or ls_only else cpu_text(_bg_build_cpus())}


def _cache_lazy(s, a):
    """canon4.15: after an installed launch is ready: no generation matched this launch's view and none is being built ->
    start the background build for that view (Settings, this launch's variant), at most twice per generation key."""
    if not INSTALLED or os.environ.get('FROSTLINE_DYLD_CACHE', 'on') == 'off':
        return None
    dc = (_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}
    if dc.get('state') != 'not-admitted' or not dc.get('key'):
        return None
    rec = _bg_record()
    if _bg_building():   # canon4.25: a live build holds the lock (an order pass holding it gets the build queued below)
        return {'state': 'building', 'uncached': True, 'note': 'this launch ran without the shared cache (slower) while it builds'}
    tries = (rec.get('tries') or {}).get(dc['key'], 0)
    if tries >= 2 or not rec.get('app') or not Path(rec['app']).is_dir():
        return None
    return dict(_cache_spawn(rec['app'], s.get('variant') or '', why='no generation for key %s' % dc['key'][:12]), key=dc['key'][:12])


def cmd_warm_wait(a):
    """canon4.34: start the background warm-up for the active kit (_cache-kick: the resource view, the shared cache carried or
    built, one Settings launch) and wait until bgcache.json reports a job started after --since as done or failed."""
    t0 = time.time()
    try:
        machine = json.loads((R / 'machine.json').read_text())
        app = Path(machine['runtime_base']['path']) / 'RuntimeRoot/Applications/Preferences.app'
    except (OSError, ValueError, KeyError):
        return {'ok': True, 'skipped': 'no derived runtime'}
    since = a.since or t0
    try:
        d = json.loads(BG_RECORD.read_text())
    except (OSError, ValueError):
        d = {}
    kick = None
    if not (d.get('state') in ('building', 'launching') and (d.get('started') or 0) > since - 5):
        kick = cmd_cache_kick(argparse.Namespace(app=str(app))).get('shared_cache')
    last = 0
    while time.time() - t0 < a.timeout:
        try:
            d = json.loads(BG_RECORD.read_text())
        except (OSError, ValueError):
            d = {}
        if d.get('state') in ('done', 'failed') and (d.get('started') or 0) > since - 5:
            dc = (d.get('result') or {}).get('dyld_cache') or {}
            carry = dc.get('carry')
            return {'ok': True, 'state': d.get('state'), 'seconds': round(time.time() - t0, 1), 'dyld_cache': dc.get('state'),
                    'carry': carry.get('state') if isinstance(carry, dict) else carry, 'kick': kick}
        if HUMAN and time.time() - last >= 15:
            print('  warming up: %d s (%s)' % (time.time() - t0, d.get('state') or 'starting'), file=sys.stderr, flush=True)
            last = time.time()
        time.sleep(3)
    return {'ok': True, 'state': 'still running', 'seconds': round(time.time() - t0, 1), 'kick': kick,
            'note': 'the warm-up goes on in the background; a launch meanwhile is slower'}


def cmd_views_gc(a):
    """canon4.34: the cached resource views of the active kit and the last N kits stay; the rest go (frostline_views.py)."""
    import frostline_views as FV
    out = FV.gc_for(CFG, keep=a.keep, dry_run=a.dry_run)
    return dict(out, ok=not out.get('errors'))


def cmd_cache_kick(a):
    """canon4.24 (lab 3 v52 item 5): `frostline setup` on a set-up state (a kit upgrade with the same core) started no build, so a
    new generation key could stay unbuilt. Start one (or queue it behind a running order pass); a build whose generation already
    exists admits at once and records it."""
    if not INSTALLED or os.environ.get('FROSTLINE_DYLD_CACHE', 'on') == 'off':
        return {'ok': True, 'skipped': 'shared cache off'}
    return {'ok': True, 'shared_cache': _cache_spawn(a.app, _bg_record().get('variant') or '', why='setup (already set up)')}


def _bg_launch(argv, env, timeout):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors='replace', env=env, timeout=timeout)
        return p.stdout, p.stderr, p.returncode, None
    except subprocess.TimeoutExpired as e:
        return ((e.stdout or b'').decode('utf-8', 'replace'), (e.stderr or b'').decode('utf-8', 'replace'),
                124, 'launch command timed out after %d s' % timeout)
    except OSError as e:
        return '', '', None, str(e)


def _bg_cache_diagnostics(up, dc, exit_status, error, stdout, stderr, app_run):
    def tail(text):
        return [line[-400:] for line in text.strip().splitlines()[-8:] if line.strip()]

    builder = []
    if app_run:
        try:
            with (Path(app_run) / 'dyld-cache-builder.log').open('rb') as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 8192))
                builder = tail(f.read(8192).decode('utf-8', 'replace'))
        except OSError:
            pass
    output = {'stdout': tail(stdout), 'stderr': tail(stderr), 'builder': builder}
    reason = (dc.get('reason') or error or up.get('message') or up.get('error')
              or (builder[-1] if builder else None)
              or (output['stderr'][-1] if exit_status and output['stderr'] else None)
              or ('build launch exited %s without admitting the shared cache' % exit_status if exit_status else
                  'the launch reached first UI but did not record a shared cache admission' if up.get('ok') else
                  'the build launch returned no shared cache result'))
    return ' '.join(str(reason).split())[:400], output


def cmd_cache_build(a):
    """canon4.15 (hidden): build the shared cache in the background: one launch of APP on the reserved device `bgcache` with
    generation on (run.py builds and publishes the generation atomically before the app starts, then the app checks that it
    admits), then down. One build at a time (BG_LOCK); the record says what happened (frostline devices shows the device)."""
    fd = os.open(BG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {'ok': True, 'skipped': 'another background build is running'}
    _bg_holder_write('ls' if getattr(a, 'ls_only', False) else 'reorder' if getattr(a, 'reorder_only', False) else 'build')   # canon4.25
    rec = _bg_record()
    me = [sys.executable, '-B', str(Path(__file__).resolve()), '--device', BG_DEVICE]
    env = dict(os.environ, FROSTLINE_OUTPUT='json', FROSTLINE_DYLD_CACHE_GENERATE='1', OS_ACTIVITY_MODE='disable',
               FROSTLINE_BACKGROUND_BUILD='1')   # canon4.16: launch.py gives its unit CPUWeight=idle
    if getattr(a, 'ls_only', False):   # canon4.19 goal 4: the queued LaunchServices preps
        env.pop('FROSTLINE_DEVICE', None)
        done = _bg_ls_drain(env)
        key = ((rec.get('result') or {}).get('dyld_cache') or {}).get('key') if rec.get('state') == 'done' else None
        rows = _bg_reorder(me, {k: v for k, v in env.items() if k != 'FROSTLINE_DYLD_CACHE_GENERATE'}, key) if key and done and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off' else None
        if rows is not None:
            rec = _bg_record(); rec.update(reorder=rows, reorder_pending=_reorder_pending(rows)); _bg_write(rec)
        out = {'ok': True, 'ls_prep': done, 'reorder': rows, 'restale': None if BG_WANT.exists() else _bg_restale_drain(me, env)}
        os.close(fd)   # canon4.24: the lock goes before a queued build starts
        out['yielded_to_build'] = _bg_yield_to_build()
        return out
    if getattr(a, 'reorder_only', False):   # lab 4 L4-0122: a pending order-record pass for the admitted generation
        env.pop('FROSTLINE_DEVICE', None)
        out = {'ok': True}
        key = ((rec.get('result') or {}).get('dyld_cache') or {}).get('key') if rec.get('state') == 'done' else None
        if key and rec.get('reorder_pending') and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off':
            t = time.time()
            rows = _bg_reorder(me, env, key)
            rec = _bg_record()
            rec.update(reorder=rows, reorder_s=round(time.time() - t, 1), reorder_pending=_reorder_pending(rows), reorder_why=a.why)
            _bg_write(rec)
            out.update(reorder=rows, pending=rec['reorder_pending'])
        t = time.time()
        rows = None if BG_WANT.exists() else _bg_restale(me, env)   # lab 4 L4-0133: the records foreground launches found stale
        if rows is not None:
            rec = _bg_record()
            rec.update(restale=rows, restale_s=round(time.time() - t, 1), restale_at=time.time())
            _bg_write(rec)
            out['restale'] = rows
        os.close(fd)   # canon4.24: the lock goes before a queued build starts
        out['yielded_to_build'] = _bg_yield_to_build()
        return out
    with contextlib.suppress(OSError):   # canon4.24: this build is the queued one (or supersedes it)
        BG_WANT.unlink()
    rec.update(state='building', pid=os.getpid(), app=a.app, variant=a.variant, why=a.why, started=time.time(), finished=None, result=None,
               frozen_s=0, exit_status=None)
    _bg_write(rec)
    import threading

    def watchdog():   # a foreground launch that died while it held the freeze must not stall the build
        while True:
            time.sleep(5)
            _bg_release_if_due()
            try:   # canon4.37.9 (setup 4c): every CPU, the quarter while a foreground launch is before its first screen
                n = _bg_retune()
                if n:
                    print('%s build cpus: %d processes to %s' % (time.strftime('%H:%M:%S'), n, cpu_text(_bg_build_cpus())), flush=True)
            except Exception as e:   # noqa: BLE001 - the CPU list never ends a build
                print('%s build cpus: %r' % (time.strftime('%H:%M:%S'), e), flush=True)
    threading.Thread(target=watchdog, daemon=True).start()
    env.pop('FROSTLINE_DEVICE', None)
    t = time.time()
    name = 'bgcache-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    stdout, stderr, up_exit, error = _bg_launch(me + [
        'up', '--ephemeral', '--name', name, '--app', a.app, '--minutes', '23', '--ui-timeout', '1500',
        '--timeout', '1500', '--cpus', cpu_text(_bg_build_cpus())] + (['--variant', a.variant] if a.variant else []), env, 1700)
    try:
        up = json.loads(stdout.strip().splitlines()[-1])
        if not isinstance(up, dict):
            up = {}
    except (ValueError, IndexError):
        up = {'ok': False}
    try:
        bs = json.loads((AGENT_ROOT / 'devices' / BG_DEVICE / 'session.json').read_text())
    except (OSError, ValueError):
        bs = {}
    app_run = own_app_run(bs) if bs.get('id') == name else None
    before = _launch_caches(app_run)
    _, down_stderr, down_exit, down_error = _bg_launch(me + down_own(name, 'cache build: its own launch'), env, 240)
    # Teardown can flush the final native record. Use this session's saved path even after down.
    caches = _launch_caches(app_run) or before
    dc = caches.get('dyld_cache') or {}
    reason, tail = _bg_cache_diagnostics(up, dc, up_exit, error, stdout, stderr, app_run)
    missing = _cache_tools_problem() if up.get('ok') and not dc and 'nodyldcache' not in (a.variant or '').split('+') else None
    rec = _bg_record()
    if dc.get('key') and (up.get('message') or up.get('error')) != 'stop requested':   # lab 4 t95: a stopped build is no try
        tries = rec.setdefault('tries', {})
        tries[dc['key']] = tries.get(dc['key'], 0) + 1
    ok = dc.get('state') == 'admitted'
    rec.update(state='done' if ok else 'failed', finished=time.time(), seconds=round(time.time() - t, 1),
               exit_status=0 if ok else EXIT['error'],
               result={'up_ok': bool(up.get('ok')), 'dyld_cache': dc, 'build_s': caches.get('dyld_cache_build_s'),
                       'exit_status': up_exit, 'output_tail': tail, 'message': None if ok else (missing or reason),
                       **({'next': CACHE_TOOLS_REPAIR} if missing else {}),
                       'down_exit_status': down_exit,
                       **({'down_error': down_error or down_stderr.strip()[-400:]} if down_exit != 0 else {})})
    _bg_write(rec)
    if ok and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off':
        _bg_holder_write('reorder')
        t1 = time.time()
        rows = _bg_reorder(me, env, dc.get('key'))
        rec = _bg_record()
        rec.update(reorder=rows, reorder_s=round(time.time() - t1, 1), reorder_pending=_reorder_pending(rows))   # L4-0122
        _bg_write(rec)
    if _ls_pending():   # canon4.19 goal 4: preps queued while this build ran
        _bg_holder_write('ls')
        _bg_ls_drain(env)
        rec = _bg_record()
    if not BG_WANT.exists() and _bg_restale_drain(me, env) is not None:
        rec = _bg_record()
    # canon4.24 (lab 3 v52/v53): a build (the next kit's key) queued while this build's order pass ran goes next, not after
    # the pass's 30 min quiet-host wait (the pass stops waiting as soon as one is queued: _wait_fg_quiet)
    os.close(fd)
    nxt = _bg_yield_to_build()
    return {'ok': ok, 'shared_cache': rec, 'yielded_to_build': nxt}


def _bg_restale_drain(me, env):
    """lab 4 L4-0136: before a background job (cache build, LaunchServices preps) lets the bgcache lock go, it takes the queued
    stale and missing order records too. A `down` that finds the background device busy only gets 'already running' back, so
    before this the queue waited for the next `down` after that job (MEASURED lab 4 turn 37: a scoreboard's 28 queued records
    sat behind the LaunchServices preps its adds queued, until the next run)."""
    if os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off' or not _order_stale_edit(lambda items: items):
        return None
    t = time.time()
    rows = _bg_restale(me, {k: v for k, v in env.items() if k != 'FROSTLINE_DYLD_CACHE_GENERATE'})
    if rows is not None:
        rec = _bg_record()
        rec.update(restale=rows, restale_s=round(time.time() - t, 1), restale_at=time.time())
        _bg_write(rec)
    return rows


def _reorder_pending(rows):
    """lab 4 L4-0122: the apps the order-record pass left without a record of the admitted generation because the host was
    busy (skipped, or discarded twice); the next foreground `down` starts the pass again for them. A recording that failed
    on its own is not pending (the next build's pass or `prewarm` records it), so a broken app never makes every `down`
    start a launch."""
    return [r['app'] for r in rows or () if isinstance(r, dict) and r.get('app') and (r.get('skipped') or r.get('discarded'))]


REORDER_QUIET_S = 20     # lab 4 L4-0122: no foreground session started, ended or live for this long before a recording
REORDER_WAIT_S = 1800    # lab 4 L4-0122: the most one pass waits for such a quiet host in all; then the rest stays pending
REORDER_LOAD_MAX = float(os.environ.get('FROSTLINE_REORDER_LOAD_MAX', os.environ.get('FROSTLINE_ORDER_LOAD_MAX', 0.75)))   # L4-0143; 0 = off


def _fg_quiet(since):
    """lab 4 L4-0122: (quiet, last foreground session activity): quiet = no foreground session live and none of their session
    files written in the last REORDER_QUIET_S s (a test runner's next `up` usually follows its `down` within seconds).
    lab 4 L4-0143: and the host's 1-minute load per usable CPU at most FROSTLINE_REORDER_LOAD_MAX (default: the bound that made
    `add` keep a provisional record, FROSTLINE_ORDER_LOAD_MAX). The pass recorded under any CPU load, so beside a looping
    compile it re-recorded the provisional records `add` had just queued: each recording a slow second launch that slowed the
    next `add`'s warm launch (MEASURED lab 4 turn 44: first frame 15.0 -> 23.0 s at load 8.4) and was then discarded."""
    if REORDER_LOAD_MAX > 0:
        try:
            if os.getloadavg()[0] / max(1, len(os.sched_getaffinity(0))) > REORDER_LOAD_MAX:
                return False, time.time()
        except (OSError, AttributeError):
            pass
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
        if BG_WANT.exists():   # canon4.24: a queued shared-cache build goes first; this pass stops waiting
            return False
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
    if _bg_busy():
        return None
    if rec.get('state') == 'done' and rec.get('reorder_pending'):
        return _cache_spawn(rec.get('app') or '', rec.get('variant') or '', why='reorder pending (%d apps)' % len(rec['reorder_pending']),
                            reorder_only=True)
    stale = _order_stale_edit(lambda items: items)   # lab 4 L4-0133
    if stale:
        return dict(_cache_spawn(stale[0]['app'], stale[0].get('variant') or '', why='stale order records (%d)' % len(stale),
                                 reorder_only=True), stale=len(stale))
    return None


def _bg_reorder(me, env, gen_key, targets=None):
    """lab 4 L4-0117: after a new shared-cache generation is admitted, record again the first-touch order of every added app
    whose record does not map it. An app added while the build ran (canon4.15's QUICKSTART order: setup, add, up) was
    recorded without a shared cache: its replay then read the view's framework images the app no longer maps and none of
    the cache pages it does (MEASURED c415p Wikipedia: 1.36 GB of view images, 0 cache bytes). On the background device,
    nothing live in the foreground; a record taken while a foreground session started is discarded (the tracer follows
    every new process of this user), so the next add/prewarm or this pass after the next build records it."""
    ra = readahead_dir()
    if ra is None or not gen_key or not INSTALLED:
        return targets([]) if targets and ra is not None and INSTALLED else None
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
        return targets(gen_seeds) if targets else _bg_reorder_apps(me, env, ra, gen_dir, gen_seeds)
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
    apps = _setup_order_apps() + list(apps)   # canon4.21 goal 3: setup's first app (Settings), whose record setup deferred
    deadline = time.time() + REORDER_WAIT_S
    for app in apps:
        path = Path(app['path']).resolve()
        rp = ra / (readahead_order_key(str(path), None) + '.order.marshal')
        try:
            old = rp.read_bytes()
            rec = marshal.loads(old)
        except (OSError, EOFError, ValueError, TypeError):
            old, rec = None, {}   # L4-0122: no record (a discarded or failed one before): record it too
        if _maps_gen(rec, gen_dir):
            continue

        def recheck(rp=rp):   # L4-0141: recorded meanwhile (prewarm, a foreground re-record)?
            try:
                return 'maps the generation now' if _maps_gen(marshal.loads(rp.read_bytes()), gen_dir) else None
            except (OSError, EOFError, ValueError, TypeError):
                return None
        row = _bg_record_one(me, env, rp, old, path, None, gen_seeds, deadline, recheck=recheck)
        rows.append({k: row.get(k) for k in ('app', 'ok', 'seconds', 'order', 'coverage', 'discarded', 'skipped', 'message', 'attempt',
                                             'current')})
        if row.get('skipped'):
            rows += [{'app': str(Path(x['path']).resolve()), 'skipped': 'the host stayed busy'} for x in apps[apps.index(app) + 1:]]
            break
    return rows


def _maps_gen(rec, gen_dir):
    """lab 4 L4-0122/L4-0141: an order record (v2) that has an entry inside the generation directory"""
    return any(isinstance(e, (list, tuple)) and len(e) == 7 and str(e[1]).startswith(gen_dir) for e in (rec or {}).get('order') or ())


def _bg_record_one(me, env, rp, old, path, variant, gen_seeds, deadline, recheck=None):
    """lab 4 L4-0122 (factored out by L4-0133): one background order recording of PATH (VARIANT) on a quiet host. A recording a
    foreground session interrupted is retried once; its record is put back as it was (OLD bytes, or none).
    L4-0141: recheck() runs after each quiet-host wait; a reason (str) means the record no longer needs recording (a
    foreground launch re-recorded it, or a prewarm, while this pass waited), so nothing is recorded."""
    row = None
    for attempt in (1, 2):   # L4-0122: a recording a foreground session interrupted is retried once on a quiet host
        if not _wait_fg_quiet(deadline):   # L4-0122: wait for a quiet host instead of giving up the whole pass
            return {'app': str(path), 'skipped': 'the host stayed busy (%d s)' % REORDER_WAIT_S}
        # L4-0141: the wait can be long (20 s quiet, up to REORDER_WAIT_S): check again before a recording launch. MEASURED
        # turn 41: the pass checked before its wait and recorded Wikipedia a second time after the foreground launch had.
        why = recheck() if recheck else None
        if why:
            return {'app': str(path), 'ok': True, 'current': why, 'attempt': attempt}
        t = time.time()
        row = _prewarm_order(me, env, path, argparse.Namespace(variant=variant or None, timeout=400), ['--cpus', _bg_cpus()],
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
    return row


def _bg_restale(me, env):
    """lab 4 L4-0133: record again, on the background device, the order records foreground launches queued as stale
    (_order_check), grouped by the generation they admitted (its cache files are eviction seeds, as in L4-0122). An item is
    dropped once its record is current (here, or by a prewarm meanwhile), its app is gone, or its recording failed on its own;
    one the host kept busy or a foreground session interrupted stays queued for the next `down`."""
    env = {k: v for k, v in env.items() if k not in ('FROSTLINE_DYLD_CACHE_GENERATE', 'FROSTLINE_READAHEAD_TRACE')}
    rows, deadline, tried = [], time.time() + REORDER_WAIT_S, set()
    while True:   # items queued while this pass waited or recorded are taken too (the next down cannot start a second pass)
        items = [x for x in _order_stale_edit(lambda items: items) if (x.get('app'), x.get('variant') or '', x.get('key')) not in tried]
        if not items or any(r.get('skipped') for r in rows):
            break
        tried |= {(x.get('app'), x.get('variant') or '', x.get('key')) for x in items}
        rows += _bg_restale_items(me, env, items, deadline)
    if not rows:
        return None
    done = {(r['app'], r.get('variant') or '') for r in rows if r.get('dropped')}
    _order_stale_edit(lambda cur: [x for x in cur if (x.get('app'), x.get('variant') or '') not in done])
    return rows


def _bg_restale_items(me, env, items, deadline):
    rows = []
    for key in dict.fromkeys(x.get('key') for x in items):
        if key == 'none':   # L4-0140: queued by an uncached launch; the background device maps the cache, so the app's next
            continue        # foreground launch records it (_order_fg_record), in the state it actually runs in
        group = [x for x in items if x.get('key') == key]

        def run(gen_seeds, group=group, key=key):
            out = []
            for it in group:
                path, variant = Path(it['app']), it.get('variant') or ''
                rp = readahead_dir() / (readahead_order_key(str(path), variant or None) + '.order.marshal')
                if not path.is_dir():
                    out.append({'app': str(path), 'variant': variant, 'dropped': 'app gone'})
                    continue
                f = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                if not f['stale']:
                    out.append({'app': str(path), 'variant': variant, 'dropped': 'current'})
                    continue
                try:
                    old = rp.read_bytes()
                except OSError:
                    old = None

                def recheck(rp=rp, key=key):   # L4-0141: current by now (the app's foreground re-record, a prewarm)?
                    f = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                    return None if f['stale'] else 'current after the wait'
                row = _bg_record_one(me, env, rp, old, path, variant, gen_seeds, deadline, recheck=recheck)
                after = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                row = dict({k: row.get(k) for k in ('app', 'ok', 'seconds', 'coverage', 'discarded', 'skipped', 'message', 'attempt',
                                                    'current')},
                           variant=variant, was=it.get('why'), now=after['stale'] or 'current', order_bytes=(row.get('order') or {}).get('bytes'))
                if row.get('current'):
                    row['dropped'] = 'current'
                elif not (row.get('skipped') or row.get('discarded')):
                    row['dropped'] = 'recorded' if row.get('ok') else 'failed'
                out.append(row)
                if row.get('skipped'):
                    break
            return out
        rows += _bg_reorder(me, env, key, targets=run) or []
        if any(r.get('skipped') for r in rows):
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


def _readahead_tracers(records=None):
    """canon4.12 r7: pids of this user's running first-touch tracers (exact argv match on readahead.py trace).
    lab 4 L4-0143: with RECORDS (order-record paths), only the tracers writing one of them (argv[3], the record a tracer writes).
    Every tracer was waited on, so an `add` under load waited for the background pass's recording of another app (MEASURED lab 4
    turn 44: the order step 10.3 s after its own tracer had exited; the build stream's 29.8 s at load 5.6)."""
    want = {str(r).encode() for r in records} if records else None
    out = []
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                argv = Path('/proc', d, 'cmdline').read_bytes().split(b'\0')
            except OSError:
                continue
            if str(READAHEAD_TOOL).encode() in argv and b'trace' in argv:
                i = argv.index(b'trace')
                if want is None or (len(argv) > i + 1 and argv[i + 1] in want):
                    out.append(int(d))
    return out


ORDER_UNCOVERED_MAX = 0.25   # lab 4 L4-0117: see _prewarm_order
ORDER_FOREIGN_WAIT_S = float(os.environ.get('FROSTLINE_ORDER_FOREIGN_WAIT_S', 30))   # lab 4 L4-0143: see _prewarm_order.settle


ORDER_BUDGET_S = float(os.environ.get('FROSTLINE_ORDER_BUDGET_S', 20))     # lab 4 L4-0140: 0 = never provisional
ORDER_LOAD_MAX = float(os.environ.get('FROSTLINE_ORDER_LOAD_MAX', 0.75))     # loadavg(1 min) per usable CPU


def _order_over_budget(warm_row):
    """lab 4 L4-0140 (root task 3): why the dedicated order-recording launch would blow `add`'s budget, or None. It is a second
    cold launch after the warm one; under host CPU load (a CI job, a compile) both are slow (MEASURED build VM, canon4.20: add
    11.8 s -> 182-255 s beside a niced compile). Over budget when the host's 1-minute load per usable CPU is above
    FROSTLINE_ORDER_LOAD_MAX, or the warm launch's first frame took longer than FROSTLINE_ORDER_BUDGET_S."""
    if ORDER_BUDGET_S <= 0 or os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off':
        return None
    try:
        ncpu = max(1, len(os.sched_getaffinity(0)))
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        ncpu, load = 1, 0.0
    ff = warm_row.get('first_frame_s')
    if load / ncpu > ORDER_LOAD_MAX:
        return 'host load %.1f on %d CPUs (> %.2f per CPU)' % (load, ncpu, ORDER_LOAD_MAX)
    if ff is not None and ff > ORDER_BUDGET_S:
        return 'the warm launch took %.1f s to its first frame (> %.0f s)' % (ff, ORDER_BUDGET_S)
    return None


def _order_provisional(path, a, why):
    """lab 4 L4-0140: instead of the order-recording launch, keep what the warm launch's tracer recorded (prewarm traces every
    launch; it ran warm, so it is incomplete for a cold start) marked provisional, and queue it: freshness() calls a provisional
    record stale, so the background pass records it again once the host is quiet (it drops it when current)."""
    ra = readahead_dir()
    row = {'app': str(path), 'attempt': 'first-touch-order', 'ok': True, 'provisional': why}
    if ra is None:
        return dict(row, provisional=None, skipped='readahead off')
    t = time.time()
    rp = ra / (readahead_order_key(str(path), a.variant) + '.order.marshal')
    for _ in range(120):   # the warm launch's tracer writes TAIL s after its first UI (L4-0143: that tracer only)
        if not _readahead_tracers([rp]):
            break
        time.sleep(0.5)
    try:
        with open(rp, 'rb') as f:
            rec = marshal.load(f)
        rec['provisional'] = {'why': why, 'at': time.time()}
        tmp = rp.with_name('.%s.%d.tmp' % (rp.name, os.getpid()))
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as f:
            marshal.dump(rec, f)
        os.replace(tmp, rp)
        row['order'] = {k: (rec.get('stats') or {}).get(k) for k in ('bytes', 'files', 'processes')}
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        row['order'] = None   # no warm record: the background pass records it from scratch
    gen = _order_gen_last(ra, a.variant)   # the generation this variant's launches admit (the background pass groups by it)
    key = os.path.basename(gen) if gen and re.fullmatch(r'[0-9a-f]{64}', os.path.basename(gen)) else None
    _order_queue(str(path), a.variant or '', key, 'provisional')
    row['seconds'] = round(time.time() - t, 1)
    return row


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
        mine = [ra / (order + '.order.marshal')] + ([ra / (readahead_order_key(str(path), None) + '.order.marshal')] if a.variant else [])
        t_settle = time.time()
        for _ in range(500):   # canon4.12 r7: earlier launches' tracers (prewarm traces every launch) finish first
            # lab 4 L4-0143: those write this app's record. Another app's tracer (the background pass) is waited on for at most
            # ORDER_FOREIGN_WAIT_S: its pages warm the host, but its recording is discarded once this launch starts anyway
            if not _readahead_tracers(mine) and (time.time() - t_settle >= ORDER_FOREIGN_WAIT_S or not _readahead_tracers()):
                break
            time.sleep(0.5)
        # lab 4 L4-0134: a variant's first recording evicts what the default record names too (else it is mostly uncovered
        # and recorded twice)
        base = ra / (readahead_order_key(str(path), None) + '.order.marshal') if a.variant else None
        return [str(p) for p in (ra / (readahead_key(str(path)) + '.marshal'), ra / (order + '.order.marshal'), base) if p and p.exists()] + \
            [x for x in extra_seeds if os.path.exists(x)]   # lab 4 L4-0122: e.g. the admitted generation's cache files

    def once(tag):
        t1 = time.time()
        oname = 'prewarm-order%s-%s-%d' % (tag, hashlib.sha256(str(path).encode()).hexdigest()[:8], int(t1))
        p = subprocess.run(me + ['up', '--ephemeral', '--name', oname,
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
        d = subprocess.run(me + down_own(oname, 'prewarm: its own order launch'), capture_output=True, text=True, env=env, timeout=180)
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


LS_PENDING = AGENT_ROOT / 'lsprep-pending.json'   # canon4.19 goal 4
LS_WAIT_S = 420   # canon4.20 goal 4: the longest an `up` waits for a live LaunchServices prep (a first seed is 120-185 s)


def _ls_prep_live():
    """canon4.20 goal 4: the live LaunchServices prep launch (a session named lsprep-* on the background devices), or None"""
    for p in session_files():
        try:
            x = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if (x.get('device') in (BG_DEVICE, LS_DEVICE) and str(x.get('id', '')).startswith('lsprep-') and
                x.get('state') not in ('ended', 'failed') and supervisor_alive(x)):
            return x
    return None


def _ls_prep_wait(a, deadline=None):
    """canon4.20 goal 4: an `up` of an app that gets the services, while the background LaunchServices prep is launching
    (`add` queued it), waits for that prep instead of racing it. Racing, the foreground launch froze the prep mid-seed and
    seeded the store again itself: MEASURED canon4.19 fresh VMs, `up iSH` right after `add`: 169.8 s, one 300 s timeout; after
    the prep (~185 s after `add`): 22.0-23.5 s. A prep only queued (behind the cache build, not launched) is not waited for: the
    foreground launch pauses the build and seeds once. Returns what it did (session field ls_prep_wait) or None."""
    if not INSTALLED or not getattr(a, 'app', None) or os.environ.get('FROSTLINE_LS_WAIT', 'on') == 'off':
        return None
    tokens = set((a.variant or '').split('+'))
    if {'noservices', 'xct'} & tokens:
        return None
    app = Path(a.app).resolve()
    if _ls_kept(app):
        return None
    if 'services' not in tokens:
        try:
            import plistlib
            bid = plistlib.loads((app / 'Info.plist').read_bytes()).get('CFBundleIdentifier')
        except Exception:   # noqa: BLE001 - an unreadable Info.plist: the launch reports it
            return None
        if not _app_needs_services(app, bid):
            return None
    # canon4.20 r4: the drain `add` spawns takes seconds to write its lsprep session (MEASURED fresh VM r2v1: `up iSH` 1 s after
    # `add` saw no live prep and raced it, 172.6 s). A prep counts as running while this app is still queued and the background
    # job is not a cache build (the drain runs after a build; a build in progress is not waited for, the launch pauses it).
    def running():
        if _ls_prep_live():
            return True
        return str(app) in _ls_pending() and _bg_busy() and _bg_record().get('state') != 'building'
    x = _ls_prep_live()
    if not x and not running():
        return None
    t0, prep_app = time.time(), ((x or {}).get('app') or {}).get('source') or str(app)
    bound = min(time.monotonic() + LS_WAIT_S, deadline) if deadline is not None else time.monotonic() + LS_WAIT_S
    stage = UIO.stage('Waiting for the LaunchServices prep (once per host)').__enter__() if UIO.live and not GFLAGS['quiet'] else None
    host, boosted = host_cpus(), set()
    while time.monotonic() < bound and running() and not _ls_kept(app):
        # the prep runs on the background CPUs (a quarter of the host: 1 of 4 on a 4-CPU VM, MEASURED r2v1: 209.6 s) while this
        # launch would idle: join it, moving its processes onto every host CPU (taskset -a), so it seeds as fast as the launch would
        p = _ls_prep_live()
        for pid in (_device_pids(p)[0] if p else []):
            if time.monotonic() >= bound:
                break
            try:
                if pid in boosted or set(os.sched_getaffinity(pid)) == set(host):
                    continue
                subprocess.run(['taskset', '-a', '-c', '-p', cpu_text(host), str(pid)], capture_output=True,
                               timeout=max(0.001, min(10, bound - time.monotonic())))
                boosted.add(pid)
            except (OSError, subprocess.TimeoutExpired):
                continue
        time.sleep(min(1, max(0, bound - time.monotonic())))
    out = {'seconds': round(time.time() - t0, 1), 'prep_app': prep_app, 'kept': bool(_ls_kept(app)), 'boosted_pids': len(boosted),
           'prep_live': bool(running())}
    if stage:
        stage.ok('%s' % U.human_time(out['seconds']))
    return out


def _app_needs_services(app, bid=None):
    """canon4.19: why an added app needs the hosted services (canon4.18's File Provider rule, or learned on), else None"""
    import plistlib
    for ex in sorted(Path(app).glob('PlugIns/*.appex')):
        try:
            point = (plistlib.loads((ex / 'Info.plist').read_bytes()).get('NSExtension') or {}).get('NSExtensionPointIdentifier')
        except Exception:   # noqa: BLE001 - unreadable plists count as no need
            continue
        if point == 'com.apple.fileprovider-nonui':
            return 'File Provider extension %s' % ex.name
    if bid and (_learned_all().get(bid) or {}).get('state') == 'on':
        return 'learned'
    return None


def _ls_any_kept():
    """canon4.19: True once any app registration is kept with the LaunchServices store (the store was seeded on this host)"""
    try:
        return any(Path(FC.protected_dir(CFG, 'lsd-store')).glob('app-*/complete.json'))
    except OSError:
        return False


def _ls_pending():
    try:
        return [x for x in json.loads(LS_PENDING.read_text()) if isinstance(x, str)]
    except (OSError, ValueError):
        return []


def _ls_pending_write(rows):
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = LS_PENDING.with_name('lsprep-pending.json.%d' % os.getpid())
    tmp.write_text(json.dumps(rows) + '\n')
    os.replace(tmp, LS_PENDING)


def _bg_ls_queue(app):
    """canon4.19: queue APP's LaunchServices prep for the background-build device and start it if no background job runs"""
    rows = _ls_pending()
    if str(app) not in rows:
        _ls_pending_write(rows + [str(app)])
    if _bg_busy():
        return {'state': 'queued', 'behind': 'the background build'}
    return dict(_cache_spawn(app, '', why='LaunchServices prep', ls_only=True), state='preparing')


def _bg_ls_drain(env):
    """canon4.19: every queued LaunchServices prep, on device bgcache (BG_LOCK is held by the caller)"""
    me = [sys.executable, '-B', str(Path(__file__).resolve()), '--device', BG_DEVICE]
    env = dict(env); env.pop('FROSTLINE_DYLD_CACHE_GENERATE', None)
    done = []
    while True:
        rows = _ls_pending()
        if not rows:
            break
        app = rows[0]
        if Path(app).is_dir() and not _ls_kept(app):
            tries = []
            for attempt in (1, 2):   # lab 2 t20: a second launch when lsd's first-ever seed stalled
                tries.append(_ls_prep_once(Path(app), me, env))
                if tries[-1]['ok']:
                    break
            done.append(dict(tries[-1], attempts=len(tries)))
        _ls_pending_write([x for x in _ls_pending() if x != app])
    if done:
        rec = _bg_record(); rec['ls_prep'] = (rec.get('ls_prep') or [])[-8:] + done; _bg_write(rec)
    return done


def _ls_prep_once(app, me, env):
    t = time.time()
    name = 'lsprep-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    p = subprocess.run(me + ['up', '--ephemeral', '--name', name, '--app', str(app),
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
    subprocess.run(me + down_own(name, 'services prep: its own launch'), capture_output=True, env=env, timeout=300)
    return {'ok': bool(kept), 'app': str(app), 'kept': kept, 'up_ok': bool(up.get('ok')), 'seconds': round(time.time() - t, 1),
            'message': None if kept else (up.get('message') or 'no kept registration within 90 s')}


def cmd_add(a):
    return LIFECYCLE.add(a, CommandHost(globals(), entry_file=__file__))


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def warm_shots_dir(member=None):
    base = R / 'shots'
    return base / 'users' / member if member else base


def cmd_evidence(a):
    return observation.evidence(a, CommandHost(globals(), entry_file=__file__))


def cmd_front_source(a):
    """lab 5 r24 (the one-call laptop loop): the bytes of this kit's Metro front (metro-ws-front.py), so the laptop client
    can run the same front here-behind-a-forward. Hidden like _shot: the bytes are the answer; the kit that holds this
    verb is the kit the laptop will run."""
    p = Path(__file__).resolve().with_name('metro-ws-front.py')
    if not p.is_file():
        raise Fail('not-found', 'this kit has no metro-ws-front.py')
    sys.stdout.buffer.write(p.read_bytes())
    sys.stdout.flush()
    return None


def cmd_data(a):
    return LIFECYCLE.data(a, CommandHost(globals(), entry_file=__file__))


PUSH_PLACES = {   # canon4.26 goal 2 (wave 5): where `frostline push-file` puts a file in the app's home (its data container)
    'documents': 'Documents',   # the app's Documents: Files > On My iPhone > <App> when the app shares it (UIFileSharingEnabled)
    'files': 'Library/Group Containers/group.com.apple.FileProvider.LocalStorage/File Provider Storage',   # On My iPhone (root)
    'home': '',   # the home itself: DEST names the place (e.g. Library/Application Support/x)
}


def _app_bundle_id(a, target):
    hit = _resolve_caller_app(a, target)
    if not hit:
        raise Fail('usage', 'no added app %r' % target, next='frostline apps')
    try:
        import plistlib
        return str(hit), plistlib.loads((Path(hit) / 'Info.plist').read_bytes())['CFBundleIdentifier']
    except (OSError, KeyError, ValueError):
        raise Fail('usage', 'cannot read the bundle id of %s' % hit)


def _safe_rel(rel):
    p = Path(rel)
    if p.is_absolute() or any(x in ('..', '') for x in p.parts) or (p.parts and p.parts[0].startswith('.frostline')):
        raise Fail('usage', 'DEST must be a relative path inside the app\'s home without "..": %s' % rel)
    return p


def _push_sources(a, work):
    """The files to push, as [(path in work or on disk, name)]: a tar on stdin (the client streams the caller's files) or paths."""
    import tarfile
    if a.source == '-':
        out = []
        with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as t:
            for ti in t:
                rel = Path(ti.name)
                if rel.is_absolute() or '..' in rel.parts or not (ti.isfile() or ti.isdir()):
                    continue   # only plain files and folders, never outside the stage (no links, devices or ../)
                dst = work / rel
                if ti.isdir():
                    dst.mkdir(parents=True, exist_ok=True)
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(ti) as f, open(dst, 'wb') as g:
                    shutil.copyfileobj(f, g, 1 << 20)
                os.chmod(dst, 0o644)
                if len(rel.parts) == 1:
                    out.append((dst, rel.name))
            for d in sorted(x for x in work.iterdir() if x.is_dir()):
                out.append((d, d.name))
        return out
    src = Path(a.source).expanduser()
    if not src.exists():
        raise Fail('usage', 'no file or folder at %s' % src)
    return [(src, src.name)]


def _copy_into(src, dst):
    """copy a file or a folder to dst (replacing what is there); returns (files, bytes)"""
    if dst.is_dir() and not dst.is_symlink() and not src.is_dir():
        raise Fail('usage', '%s is a folder in the app\'s home' % dst.name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, symlinks=False)
        n = [f.stat().st_size for f in dst.rglob('*') if f.is_file()]
        return len(n), sum(n)
    tmp = dst.with_name('.%s.push-%d' % (dst.name, os.getpid()))
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)
    return 1, dst.stat().st_size


def cmd_push_file(a):
    """canon4.26 goal 2 (wave 5 fixtures): `frostline push-file APP SRC [DEST] [--to documents|files|home]`, the
    `xcrun simctl` way of getting a file into an app (simctl's get_app_container + cp): SRC goes into the app's saved data on
    this device (STATE/appdata/<device>/<bundle id>/home), which the next launch restores, and into the running app's home at
    once when the app is up on this device. --to documents (default): the app's Documents; files: On My iPhone's root (the
    local file provider's storage, what the document picker and Files list there); home: DEST relative to the home."""
    app, bid = _app_bundle_id(a, a.app)
    store = app_data_store(bid)
    if store is None:
        raise Fail('usage', 'bundle id %r cannot name a data store' % bid)
    place = PUSH_PLACES[a.to]
    if a.to == 'home' and not a.dest:
        raise Fail('usage', '--to home needs DEST (a path relative to the app\'s home)')
    import tempfile   # lab 4 L4-0233 (#438 second review N5): a fresh mkdtemp, never a pid name in the shared R/tmp
    (R / 'tmp').mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='push-', dir=str(R / 'tmp')))
    try:
        srcs = _push_sources(a, work)
        if not srcs:
            raise Fail('usage', 'nothing to push (plain files and folders only)')
        if a.dest and len(srcs) > 1 and not a.dest.endswith('/'):
            raise Fail('usage', 'several sources: DEST must be a folder (end it with /)')
        s = read_session()
        live = s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s) and (s.get('app_data') or {}).get('store') == str(store) \
            and s.get('prefix')
        homes = [('saved', store / 'home')] + ([('running', Path(s['prefix']) / 'Users/runner')] if live else [])
        out = []
        for src, name in srcs:
            rel = Path(place) / _safe_rel(a.dest) if a.dest else Path(place) / name
            if a.dest and (a.dest.endswith('/') or len(srcs) > 1):
                rel = rel / name
            rel = _safe_rel(str(rel))
            row = {'name': name, 'path': str(rel)}
            for kind, home in homes:
                import appdata
                with appdata.store_lock(store) if kind == 'saved' else contextlib.nullcontext():   # canon4.36: not under a save
                    if kind == 'saved' and not home.exists():
                        store.mkdir(parents=True, exist_ok=True, mode=0o700)
                        home.mkdir(mode=0o700)
                    n, b = _copy_into(src, home / rel)
                row.update(files=n, bytes=b)
                row[kind] = True
            out.append(row)
        return {'ok': True, 'app': Path(app).name, 'bundle_id': bid, 'device': app_data_device(), 'to': a.to, 'pushed': out,
                'running': bool(live), 'next': None if live else 'frostline up %s (it finds the files in its home)' % shlex_quote(Path(app).stem)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def shlex_quote(x):
    import shlex
    return shlex.quote(x)


def cmd_remove(a):
    return LIFECYCLE.remove(a, CommandHost(globals(), entry_file=__file__))


def apps_with_up_names(apps, caller):
    """DOGFOOD-2 #17: one name per app. On a team box `apps` listed T3Code (shared) next to amelia/T3Code (the caller's) and
    agents picked either. Each row now carries `up`: what to pass to `frostline up` to start exactly that app (the caller's own
    apps by their short name, which `up` looks up first; a shared app that one of them hides: none, with a note)."""
    if caller is None:
        for x in apps:
            x['up'] = x['name']
        return apps
    mine = {H.norm(x['name'].split('/', 1)[1]) for x in apps if x.get('owner') == caller and '/' in x['name']}
    for x in apps:
        if x.get('owner') == caller and '/' in x['name']:
            x['up'] = x['name'].split('/', 1)[1]
        elif x.get('shared') and H.norm(x['name']) in mine:
            x['up'] = None   # a member cannot start it by path either (staging refuses the service's folder: MEASURED 4.37.5)
            x['note'] = ('hidden by your own app %s/%s: up %s starts yours. To start this shared one, remove yours (frostline remove '
                         '%s) or add yours again under another --name' % (caller, x['name'], x['name'], x['name']))
        else:
            x['up'] = x['name']
    return apps


def cmd_trust(a):
    """Manage the selected device's roots. A running session keeps its original trust store."""
    import trust_roots as trm
    try:
        roots_dir = trm.device_roots(R, _DEV_ARG or DEVICE)
    except (OSError, ValueError) as error:
        raise Fail('usage', str(error), next='Use frostline --device NAME trust list.') from None
    s0 = read_session()
    live = s0 if s0 and s0.get('state') not in ('ended', 'failed') and s0.get('prefix') and supervisor_alive(s0) else None
    home = Path(live['prefix']) / 'Users' / 'runner' if live else None
    if live and live.get('device') != DEVICE:
        raise Fail('permission', 'The live session does not belong to the selected device.', next='Use frostline devices.')
    if home:
        try:
            trm.device_store(home)
        except (OSError, ValueError) as error:
            raise Fail('permission', str(error), next='Restart the selected device.') from None

    def in_device(path):
        # lab 5 r17: is the root filed in the live device's store under the subject the device looks up? (the file the
        # device reads, not the device's own answer)
        try:
            return trm.filed(home, Path(path).read_bytes()) if home else None
        except OSError:
            return None
    if a.action == 'list':
        roots = trm.listing(roots_dir)
        for r in roots:
            if 'error' not in r:
                r['in_device'] = in_device(r['path'])
        out = {'ok': True, 'roots': roots, 'dir': str(roots_dir),
               'in_device': 'yes: filed for the device that is up now; no: added after it started (frostline down, then up); '
                            'stale: filed by an older kit under a subject the device does not look up (down, then up); null: no device is up'}
        if any(r.get('in_device') in ('no', 'stale') for r in roots):
            out['next'] = 'frostline down, then frostline up APP   (a device keeps the trust store it started with)'
        return out
    if not a.target:
        raise Fail('usage', '%s needs %s' % (a.action, 'a certificate file' if a.action == 'add-root' else 'a sha256 prefix'))
    try:
        if a.action == 'add-root':
            cert = trm.der_from(Path(a.target).expanduser().read_bytes())
            info = trm.add(roots_dir, cert)
            out = {'ok': True, 'added': info, 'next': 'frostline up APP (the next launch trusts it); then frostline trust list shows in_device: yes'}
            odd = trm.unmeasured_types(cert)
            if odd:   # lab 5 r17: never say a plain ok for a subject whose filing was not compared with the device
                out['warning_subject'] = ('this root\'s subject uses %s, a string type whose handling by the device was never measured: '
                                          'it is filed as written and the device may not find it (the app then reports an invalid '
                                          'certificate). Reissue the root with UTF8String or PrintableString names if that happens' % ', '.join(odd))
            if live:
                out['in_device'] = in_device(info['path'])
                out['next'] = 'the device that is up keeps the store it started with: frostline down, then frostline up APP'
            if not info['self_issued']:
                out['warning'] = 'not self-issued: trusted as an anchor anyway (as simctl does)'
            return out
        return {'ok': True, 'removed': trm.remove(roots_dir, a.target)}
    except (OSError, ValueError) as error:
        raise Fail('usage', 'trust %s: %s' % (a.action, error))


def kit_version():
    """canon4.34: the kit's version and pins, and where the GPL source of the Darling fork it carries is (stack/SOURCE-OFFER.json).
    lab 4 L4-0189 (dogfood 4.34 #9): `release` (canon 4.34) is what users compare with the download; `version` stays the recipe
    format (4.12.0, now `format`; canon4.35.1: `version` = the release number); an unfilled `where` (a TODO) is replaced."""
    home = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
    release = FC.kit_release(home)
    # canon4.35.1 (root, team box): `version` is the release number (4.35), as users compare it with the download; the recipe
    # format (4.12.0, which never moves) is `format`. Nothing reads `version` from this output (frostline_update reads the kit files).
    out = {'ok': True, 'cmd': 'version', 'release': release, 'version': release.split()[-1] if release else None}
    if callable(getattr(USERS, 'read_denial', None)) and not {'status', 'ui-tree', 'wait-stable'} & USERS.READ_ONLY:
        out['private_device_reads'] = True
    try:
        rc = json.loads((home / 'stack/core.json').read_text())
        out.update(format=rc.get('version'), recipe=((rc.get('kit') or {}).get('recipe_content_sha256') or '')[:12] or None)
        if not out['version']:
            out['version'] = rc.get('version')
    except (OSError, ValueError):
        pass
    try:
        out['kit_content'] = (json.loads((home / 'stack/KIT-FILES.json').read_text()).get('content_sha256') or '')[:12] or None
    except (OSError, ValueError):
        pass
    try:
        out['source_offer'] = public_source_offer(json.loads((home / 'stack/SOURCE-OFFER.json').read_text()))
    except (OSError, ValueError):
        out['source_offer'] = None
    return out


SOURCE_OFFER_FALLBACK = 'source offer: see LICENSE in the kit (or ask whoever gave you this kit)'


def public_source_offer(so):
    """lab 4 L4-0189: the source offer as users see it. A placeholder `where` (TODO...) never reaches them."""
    if not isinstance(so, dict):
        return so
    where = str(so.get('where') or '')
    if not where or 'TODO' in where:
        so = dict(so, where=SOURCE_OFFER_FALLBACK)
    return so


def version_lines(v):
    lines = ['frostline %s (kit %s, recipe %s, format %s)' % (v.get('release') or v.get('version') or '?', v.get('kit_content') or '-',
                                                             v.get('recipe') or '-', v.get('format') or '?')]
    so = v.get('source_offer') or {}
    if so:
        lines.append('Source: this kit runs a modified Darling (GPL-3.0, with APSL-2.0 parts). Its complete corresponding source:')
        lines.append('  %s' % so.get('where'))
        lines.append('  %s, sha256 %s (Darling %s + series %s)' % (so.get('tarball'), (so.get('sha256') or '?')[:16],
                                                                   (so.get('darling_base') or '?')[:12], so.get('series')))
        lines.append('  Licences: LICENSE and THIRD-PARTY-NOTICES in this kit.')
    return lines


def _owner_gate(cmd, force, sub=None):
    """lab 4 L4-0224: in multi-user mode another caller's device is theirs (frostline_users.py): one JSON line and exit 2
    when CMD may not run on this command's device; the caller's own unowned device is claimed on first use"""
    if not MULTI or GATED:
        return
    dev = _DEV_ARG if _DEV_ARG and _DEV_ARG != 'auto' else None
    devdir = AGENT_ROOT / 'devices' / dev if dev else None
    if SOLO and dev is None:   # L4-0232 (team decision a): the whole-box session is an admin's, by an explicit --solo
        if not USERS.is_admin(CALLER):
            _refuse(cmd, ('the solo session (the whole box) is for admins (group %s)' % USERS.ADMIN_GROUP,
                          'frostline %s   (on your own device, %s)' % (cmd, USERS.default_device(CALLER))))
        if cmd == 'up':
            others = sorted({(x.get('device') or Path(p).parent.name, USERS.read_owner(Path(p).parent))
                             for p, x in live_sessions() if Path(p).parent.parent.name == 'devices'})
            others = [(d, o) for d, o in others if o and o != CALLER]
            if others and not force:
                _refuse(cmd, ('up --solo takes the whole box, and other members\' devices are up: %s'
                              % ', '.join('%s (%s)' % x for x in others),
                              'frostline up --solo --force   (stops nothing, but their next launches wait), or frostline up'),
                        devices=[d for d, _ in others])
        return
    s0 = read_session()
    live = bool(s0 and s0.get('state') not in ('ended', 'failed') and supervisor_alive(s0))
    refused = USERS.device_check(cmd, dev, devdir, CALLER, live, force, sub=sub)
    if refused:
        emit({'ok': False, 'cmd': cmd, 'error': 'permission', 'message': refused[0], 'next': refused[1],
              'device': dev, 'owner': USERS.read_owner(devdir), 'caller': CALLER})
        sys.exit(EXIT['permission'])
    if dev and dev == USERS.default_device(CALLER) and not live and USERS.read_owner(devdir) is None:
        USERS.claim(devdir, CALLER)   # the caller's own device is theirs from their first command on it


OWN_FORCE = {'add', 'up', 'data', 'relaunch', 'test', 'snapshot'}
OWNER_FORCE = False   # set by main(): an admin's --force on a shared box   # L4-0228: commands whose parser has its own --force (tests/test_users.py checks the parser against it)


OUTS = None   # lab 4 L4-0233: a member's output paths (frostline_users.Outputs), moved into their stage when the command ends


def _own_run(arg):
    """lab 4 L4-0233 (#438 second review N7): a member's report/doctor --run must be one of their own runs (RUN/owner.json,
    written by their `up`), under the state's runs: never any folder or another member's session id"""
    try:   # a session id names a run under the state's runs (never a folder relative to the caller's cwd)
        p = Path(arg) if os.path.isabs(str(arg)) else Path(CFG.runs) / str(arg)
        p = p if p.is_dir() else None
        ok = p is not None and Path(p).resolve().parent == Path(CFG.runs).resolve() and USERS.read_owner(p) == CALLER
    except OSError:
        ok = False
    if not ok:
        raise USERS.StageError(13, 'on a shared box --run names one of your own runs (frostline devices / your up output)', str(arg))
    return str(Path(p).resolve())


def _member_io(a):
    """lab 4 L4-0233 (#438 second review N1/N3/N6/N7): on a shared box every path a member names is the service user's to
    act on, so it goes through one place: output paths must be in the caller's stage and are written to a scratch of the
    service user's own, then moved into the stage by fd (USERS.Outputs); input files are read through a stage fd; runs must be
    the caller's own; secrets and push-file sources come on stdin (the client reads them as you). Admins, the service user and
    single-user boxes are unchanged. Verified admin flow stages use the same private publication boundary."""
    global OUTS
    a._member_app_snapshot = None   # provenance from this invocation, never parsed from argv
    member_route = MULTI and not GATED and not USERS.is_admin(CALLER)
    if MULTI and CALLER and a.cmd == 'record' and os.environ.get('FROSTLINE_VIEW_LEASE'):
        from frostline_view import private_clip_dir
        if private_clip_dir(a.out):
            return  # the viewer creates and owns this exact temporary directory
    staged_admin_flow = False
    if MULTI and not GATED and CALLER and not member_route and a.cmd == 'flow' and a.output:
        # A matching path string alone grants nothing. Authenticate the admin's
        # client output stage before routing it through private publication.
        try:
            fd = USERS.stage_open(CALLER, a.output, os.O_RDONLY | os.O_DIRECTORY)
        except USERS.StageError:
            pass
        else:
            os.close(fd)
            staged_admin_flow = True
    caller_report = (a.cmd == 'report' or (a.cmd == 'doctor' and getattr(a, 'bundle', False))) and CALLER and not GATED
    caller_app = CALLER and not GATED and a.cmd in ('add', 'up', 'relaunch', 'push-file', 'flow') and bool(_member_inputs(a))
    caller_test = CALLER and not GATED and a.cmd == 'test' and getattr(a, 'evidence_dir', None)
    if not (member_route or caller_report or caller_app or staged_admin_flow or caller_test):
        return
    OUTS = USERS.Outputs(CALLER, AGENT_ROOT / 'outputs', None if caller_report else AGENT_ROOT,
                         strict_acl=a.cmd in ('flow', 'report', 'test'))
    cmd = a.cmd
    try:
        if cmd == 'snapshot' and a.out and not a.action:
            a.out = OUTS.dir(a.out)
        elif cmd == 'report' or (cmd == 'doctor' and getattr(a, 'bundle', False)):   # the bundle is written as the caller, like report
            a.out = OUTS.dir(a.out or '.')
            if a.redact:
                body = USERS.read_stage_file(CALLER, a.redact)
                a.redact = str(OUTS.temp('redact.json', body))   # L4-0240 (review #3 R2): removed when the command ends
        elif cmd == 'record':
            raw = a.out
            if getattr(a, 'status', False):   # lab 5 r6: read the running take's live.json where it is; move nothing
                a.out = OUTS.dir(raw, key=True, existing=True)
                OUTS.forget(a.out)
            elif a.stop:
                a.out = OUTS.dir(raw, key=True, existing=True)
            elif a.background:
                a.out = OUTS.dir(raw, key=True)
                OUTS.forget(a.out)   # the recorder keeps writing it; record --stop DIR moves it into the stage
            else:
                a.out = OUTS.dir(raw)
            a.raw_out = raw
        elif cmd == 'audio':
            a.out = OUTS.file(a.out)
            if a.mux:
                os.close(USERS.stage_open(CALLER, a.mux, os.O_PATH | os.O_DIRECTORY))
        elif cmd == 'explore' and a.app != 'diff':
            a.out = OUTS.dir(a.out or '.')
        elif cmd == 'strip':
            os.close(USERS.stage_open(CALLER, a.recording, os.O_PATH | os.O_DIRECTORY))
            a.out = OUTS.dir(a.out or a.recording)
            if a.motion:
                os.close(USERS.stage_open(CALLER, a.motion, os.O_PATH | os.O_DIRECTORY))
        elif cmd == 'motion':
            if a.dir and a.action == 'stop':
                a.dir = OUTS.dir(a.dir)
            elif a.dir:
                os.close(USERS.stage_open(CALLER, a.dir, os.O_PATH | os.O_DIRECTORY))
            a.plot = OUTS.file(a.plot)
        elif cmd == 'flow':
            if member_route and not USERS.in_member_area(AGENT_ROOT, CALLER, a.file):
                os.close(USERS.stage_open(CALLER, a.file, os.O_RDONLY | os.O_NONBLOCK))
            if member_route or staged_admin_flow:
                a.output = OUTS.dir(a.output)
        elif cmd == 'screenshot' and a.path not in (None, '-'):
            a.path = OUTS.file(a.path)
        elif cmd == 'test':
            a.junit = OUTS.file(a.junit)
            a.evidence_dir = OUTS.dir(getattr(a, 'evidence_dir', None))
        elif cmd == 'multitouch':
            os.close(USERS.stage_open(CALLER, a.path, os.O_RDONLY | os.O_NONBLOCK))
        # lab 4 L4-0240 (#438 review #3 R3): input paths are read as the service user: only what the member could read
        inputs = _member_inputs(a)
        for x in inputs:
            USERS.member_may_read(CALLER, x)
        if inputs:
            work = OUTS._scratch()
            OUTS.items.append(('temp', None, work / 'cleanup', False))
            snapshots = {}
            replacements = {str(x): str(USERS.snapshot_input(CALLER, x, work, snapshots)) for x in inputs}
            app_input = getattr(a, 'app', None) or getattr(a, 'target', None)
            a._member_app_snapshot = replacements.get(app_input)
            for original, private in snapshots.items():
                OUTS.map[str(private)] = original
            if getattr(a, 'path_alias', None):
                a.path_alias = [left + '=' + str(snapshots.get(right, right))
                                for left, right in (alias.split('=', 1) for alias in a.path_alias)]
            for key, value in vars(a).items():
                if isinstance(value, str) and value in replacements:
                    setattr(a, key, replacements[value])
        if cmd in ('up', 'relaunch') and getattr(a, 'secrets', None) not in (None, '-'):
            raise USERS.StageError(13, 'on a shared box --secrets comes on stdin (--secrets -): the frostline command reads your '
                                       'file as you and hands it over', a.secrets)
        if cmd == 'push-file' and a.source != '-':
            raise USERS.StageError(13, 'on a shared box push-file reads its source as you: run it through the frostline command '
                                       '(it streams the file on stdin)', a.source)
    except USERS.StageError as e:
        OUTS.discard()
        OUTS = None
        _refuse(cmd, ('%s: %s' % (e.strerror, e.filename), 'frostline %s ...   (through the frostline command, which stages '
                                                            'paths as you)' % cmd))
    except Exception as e:
        OUTS.discard()
        OUTS = None
        _refuse(cmd, ('input snapshot failed: %s' % type(e).__name__, 'retry through the frostline command'))


def _pathish(x):
    """an APP/TARGET argument that names a path (not an added app's name, OWNER/NAME or bundle id)"""
    return bool(x) and x != '-' and (os.path.isabs(x) or x.startswith(('./', '../', '~')) or os.path.lexists(x))


def _member_inputs(a):
    """lab 4 L4-0240 (#438 review #3 R3): the input paths of this command a member names (checked by USERS.member_may_read)"""
    cmd, out = a.cmd, []
    if cmd == 'add' and a.source not in (None, '-'):
        out.append(a.source)
    elif cmd in ('up', 'relaunch', 'flow'):
        out += [x for x in (getattr(a, 'app', None), getattr(a, 'target', None) if cmd == 'up' else None) if _pathish(x)]
    elif cmd == 'test':
        out += [x for x in (a.target, getattr(a, 'xctestrun', None)) if x]
    elif cmd == 'trust' and a.action == 'add-root' and a.target:
        out.append(a.target)
    elif cmd == 'push-file' and _pathish(a.app):
        out.append(a.app)
    elif cmd == 'data' and a.action == 'clear' and _pathish(a.target):
        out.append(a.target)
    return out


CHILD_ENV_PREFIXES = ('FROSTLINE_CHILD_ENV_', 'FROSTLINE_UITEST_')
CHILD_ENV_SWITCH = re.compile(r'[A-Za-z0-9_.,:=+-]{0,64}')


def _member_child_env():
    """lab 4 L4-0240 (#438 review #3 R4): sudo keeps FROSTLINE_CHILD_ENV_* and FROSTLINE_UITEST_* for the service user (UI-test
    overrides and app-child switches). A member's values must be short switches, not paths: a path there pointed shipped
    Frostline code (the Indium cache) at another member's folder. Others are dropped, with one note."""
    if not MULTI or GATED or USERS.is_admin(CALLER):
        return []
    dropped = [k for k, v in os.environ.items() if k.startswith(CHILD_ENV_PREFIXES) and not CHILD_ENV_SWITCH.fullmatch(v)]
    for k in dropped:
        os.environ.pop(k, None)
    if dropped:
        print('frostline: on a shared box these variables take short switch values only (no paths); dropped: %s'
              % ', '.join(sorted(dropped)), file=sys.stderr, flush=True)
    return dropped


def _member_io_finish():
    if OUTS is None:
        return
    # Flow teardown normally reaps these already. Never publish while a
    # supervisor still owns workers, including on an exceptional exit.
    for recorder in list(_FLOW_RECORDERS):
        recorder.stop()
    problems = OUTS.finish()
    if problems:
        print('frostline: could not move %d output(s) into your stage: %s' % (len(problems), '; '.join(problems[:3])),
              file=sys.stderr, flush=True)
    return problems


def _exec_own_force(args):
    """lab 4 L4-0239: an admin's `exec --force` (the owner gate's override, which its refusal suggests) is the CLI's: taken out
    before exec's own parser, which has no --force (it was a usage error); a --force after PROGRAM or `--` stays the tool's"""
    vals = {'--map', '--same-path', '--env', '--timeout', '--cwd', '--report', '--diag', '--umask'}
    i = 0
    while i < len(args):
        x = args[i]
        if x == '--':
            break
        if x == '--force':
            return args[:i] + args[i + 1:] if MULTI else args
        if x in vals or (x == '--up' and i + 1 < len(args) and not args[i + 1].startswith('-')):
            i += 1
        elif not x.startswith('-'):
            break   # PROGRAM
        i += 1
    return args


def run_owner_refusal(device, cmd=None):
    """Recheck device custody before every broker call."""
    if not MULTI:
        return None
    denial = ('a code-mode run reaches only a device its member owns', 'frostline devices')
    actor = USERS.read_actor()[0]
    if not device or device == 'auto' or actor is None:
        return denial
    session = read_session()
    owner = USERS.device_owner(AGENT_ROOT, device, session)
    if owner == actor:
        return None
    if cmd in ('up', 'status', 'devices', 'add', 'apps', 'push-file', 'help', 'skill') and owner is None and session is None:
        if USERS.may_start(actor, device, SESSION.parent):
            return None
    return denial

def _refuse(cmd, refused, **extra):
    emit(dict(extra, ok=False, cmd=cmd, error='permission', message=refused[0], next=refused[1], caller=CALLER))
    sys.exit(EXIT['permission'])


# r13 (root's ruling 1, 11-20): the default device belongs to an agent session, never to the account. A call of a caller with no
# session that names no device works only when exactly one device of the account is live (that one); with two or more it is refused
# and they are listed. `up` is not in the list: it starts the account's own default device, or says it is busy.
ACTS_ON_LIVE_DEVICE = frozenset((
    'net', 'status', 'look', 'tap', 'double-tap', 'swipe', 'type', 'key', 'back', 'hold', 'pinch', 'multitouch', 'tap-label', 'screenshot',
    'ui-tree', 'ocr', 'find', 'wait-for', 'wait-stable', 'wait-home', 'logs', 'down', 'relaunch', 'restart-app', 'record', 'take',
    'capture', 'audio', 'motion', 'rotate', 'appearance', 'posture', 'open-url', 'expect', 'locate', 'do', 'strip', 'stats', 'explore', 'snapshot', 'run'))


def own_live_devices():
    """the devices of the caller that have a live session"""
    out = []
    for p, x in live_sessions():
        if (x.get('standby') or {}).get('pool') and not x['standby'].get('claimed_at'):
            continue   # lab 3 v198 (REVIEW-1266 P1-3): the pool's standby is no device the member acts on
        if p.parent.parent.name == 'devices' and USERS.read_owner(p.parent) == CALLER:
            out.append(p.parent.name)
    return sorted(out)


def _sessionless_device(cmd):
    if not (MULTI and CALLER and not GATED and not _DEV_GIVEN and not SOLO and cmd in ACTS_ON_LIVE_DEVICE):
        return
    live = own_live_devices()
    if len(live) >= 2:
        emit({'ok': False, 'cmd': cmd, 'error': 'usage', 'devices': live,
              'message': 'you have %d devices up (%s) and this call names none: no call lands on a device by guessing' % (len(live), ', '.join(live)),
              'next': 'frostline --device %s %s   (or give this agent its own session: eval $(frostline session start))' % (live[0], cmd)})
        sys.exit(EXIT['usage'])
    if len(live) == 1 and live[0] != DEVICE:
        os.environ['FROSTLINE_DEVICE'] = live[0]
        set_device(live[0])


def main():
    argv = ['--help' if x == '--help-all' else x for x in ARGV]
    G.detach_stdin(argv)   # tooling lane: stdin is /dev/null unless this command reads it (no `< /dev/null` needed)
    # lab 4 L4-0228 (#438 review C3): the device name is checked before anything uses it (exec and test --headless run
    # before the parser, and --device ../x pointed STATE at a folder the caller made)
    if problem := USERS.device_name_error(_DEV_ARG, allow_auto=argv[:1] != ['add']):
        emit({'ok': False, 'cmd': argv[0] if argv else '', 'error': 'usage', 'message': problem})
        sys.exit(EXIT['usage'])
    _member_child_env()   # L4-0240 (review #3 R4): before exec, test and every launch read them
    if MULTI and not GATED and argv:   # lab 4 L4-0228 (#438 review C2/H1): box-wide and runtime commands are an admin's
        refused = USERS.setup_check(argv[0], argv[1:], CALLER) or USERS.hidden_check(argv[0], CALLER)
        if refused:
            _refuse(argv[0], refused)
    if argv[:1] in (['--version'], ['version']):   # canon4.34: the kit, and the GPL source offer for its Darling fork
        v = kit_version()
        if HUMAN:
            print('\n'.join(version_lines(v)))
        else:
            emit(v)
        sys.exit(0)
    if argv[:1] == ['setup']:   # canon4.8: frostline setup (stack/tools/frostline_setup.py; setup --help)
        setup = Path(__file__).resolve().with_name('frostline_setup.py')
        os.execv(sys.executable, [sys.executable, '-B', str(setup)] + sys.argv[2:])
    if argv[:1] == ['update']:   # lab 4 t65 (L4-0180): move to a fixed kit in one command (frostline_update.py)
        upd = Path(__file__).resolve().with_name('frostline_update.py')
        os.execv(sys.executable, [sys.executable, '-B', str(upd)] + sys.argv[2:])
    if argv[:1] == ['exec'] or (argv[:1] == ['test'] and '--headless' in argv):
        _owner_gate(argv[0], '--force' in argv)   # lab 4 L4-0224: these two run before the parser (their own argv)
    if argv[:1] == ['exec']:   # lab 3 v48 (L3-0273): headless tool mode; stdio and exit status are the tool's (EXEC.md)
        import frostline_exec
        raw = sys.argv[1:]   # unstripped: --json/-v/-q after `exec` belong to exec and to the tool, not to this CLI
        sys.exit(frostline_exec.main(_exec_own_force(raw[raw.index('exec') + 1:]), sys.modules[__name__]))
    if argv[:1] == ['test'] and '--headless' in argv:   # lab 3 v48: a logic-test bundle through exec (EXEC.md)
        import frostline_exec
        raw = sys.argv[1:]
        sys.exit(frostline_exec.test_main(raw[raw.index('test') + 1:], sys.modules[__name__]))
    if argv[:1] == ['watch']:
        import frostline_client_main as client
        client.DEVICE_ARG = _DEV_ARG
        sys.exit(client.watch_as_caller(argv[1:], sys.stdin.isatty()))
    if argv[:1] == ['artifacts']:
        from frostline_client_main import artifacts_as_caller
        sys.exit(artifacts_as_caller(argv[1:]))
    if argv[:1] == ['mcp']:   # canon4.6: stdio MCP server wrapping this CLI
        if CU.help_requested(argv[1:]):   # DOGFOOD-1 #7: `frostline mcp --help` started the server
            print(CU.MCP_HELP)
            sys.exit(0)
        if argv[1:2] == ['install']:
            emit({'ok': False, 'cmd': 'mcp install', 'error': 'usage', 'message': 'run MCP install on the laptop client',
                  'next': 'frostline client'})
            sys.exit(EXIT['usage'])
        if argv[1:2] == ['--connect']:
            print(H.mcp_install_line())
            sys.exit(0)
        mcp = Path(__file__).resolve().with_name('frostline_mcp.py')
        if argv[1:2] == ['call']:
            from frostline_mcp_member import one_shot

            server = [sys.executable, '-B', str(mcp)]
            if _DEV_ARG:
                server += ['--device', _DEV_ARG]
            sys.exit(one_shot(server, os.environ, argv[2:], sys.stdout.buffer))
        os.execv(sys.executable, [sys.executable, '-B', str(mcp)] + sys.argv[2:])
    if argv[:1] == ['view']:   # lab 4 L4-0202 (4.36): watch and touch the devices from a browser (frostline_view.py)
        view = Path(__file__).resolve().with_name('frostline_view.py')
        os.execv(sys.executable, [sys.executable, '-B', str(view)] + sys.argv[sys.argv.index('view') + 1:])
    if argv[:1] == ['bench'] and not CU.help_requested(argv[1:]):   # tooling lane: the performance census's user-space part (frostline_bench.py)
        import frostline_bench
        sys.exit(frostline_bench.main(argv[1:], [sys.executable, '-B', str(Path(__file__).resolve())], json_out=not HUMAN))
    if argv[:1] == ['client'] and not CU.help_requested(argv[1:]):   # lab 4: the laptop client, handed out by the box (frostline_laptop.py)
        import frostline_laptop
        sys.exit(frostline_laptop.run(argv[1:], json_out=not HUMAN))
    if argv[:1] == ['skill']:   # the agent cheat sheet shipped in the kit (docs/agent/SKILL.md)
        import frostline_skill
        sys.exit(frostline_skill.run(argv[1:], json_out=not HUMAN))
    if not argv:   # devx: a short overview, not a usage error
        if HUMAN:
            print('\n'.join(H.overview(UIO, CFG, visible_session)))
        else:
            emit({'ok': True, 'cmd': 'overview', 'apps': [x['name'] for x in H.list_apps(CFG)],
                  'runtime_ready': (R / 'machine.json').is_file(), 'session': (visible_session() or {}).get('state')})
        sys.exit(0)
    if argv[:2] == ['help', 'first-hour']:   # tooling lane: the first-hour path, for a shell and (as JSON) for an agent
        if HUMAN:
            print('\n'.join(CU.first_hour_lines(CU.session_limit(CANON), mcp_install=H.mcp_install_line())))
        else:
            print(json.dumps(CU.first_hour(kit_version().get('release'), CU.session_limit(CANON), mcp_install=H.mcp_install_line())), flush=True)
        sys.exit(0)
    if argv[:2] == ['help', 'loop']:   # agent-loop lane: the loop and the one-call forms of the sequences agents write by hand
        if HUMAN:
            print('\n'.join(CU.loop_lines()))
        else:
            print(json.dumps(CU.loop(kit_version().get('release'))), flush=True)
        sys.exit(0)
    if argv[:1] == ['help'] and 'react-native' in argv[1:]:   # lab 5 r16: Metro, forward and the one native build, said once
        if GFLAGS['json']:
            print(json.dumps(CU.react_native(kit_version().get('release'))), flush=True)
        else:
            print('\n'.join(CU.react_native_lines()))
        sys.exit(0)
    if argv[:2] == ['help', 'time']:   # lab 5 r5
        print(TIME_HELP.strip('\n'))
        sys.exit(0)
    if argv[:1] == ['client'] and CU.help_requested(argv[1:]):   # r25 T9: `client --help` has no parser of its own: it is the topic `help client`
        argv = ['help', 'client']
    if argv[:1] == ['help'] and '--all' in argv and not GFLAGS['json']:   # DOGFOOD-1 #7: the short help lists 20 of ~45
        print('\n'.join(CU.help_all(parser())))
        sys.exit(0)
    if argv[:1] == ['help'] and (GFLAGS['json'] or len(argv) > 1):   # tooling lane (audit row 14)
        topic = next((x for i, x in enumerate(argv[1:], 1) if not x.startswith('-') and argv[i - 1] not in ('--deadline', '--timeout')), None)   # r25 T9: not an option's value
        import frostline_skill as SK   # prefix pass: the reference guides moved out of SKILL.md (frostline_skill.GUIDES_MD)
        text = SK.guide(topic) if topic in ('shared', 'releases', 'check', 'trouble') else None
        if text:   # a topic that is not a verb
            if GFLAGS['json']:
                print(json.dumps({'ok': True, 'cmd': 'help', 'topic': topic, 'guide': text}), flush=True)
            else:
                print(text)
            sys.exit(0)
        known = set(CU.public_verbs(parser())) | set(CU.EXTRA_VERBS)
        if topic and CU.ALIASES.get(topic, topic) not in known:
            msg, nxt = CU.suggest_verb(parser(), topic)
            emit({'ok': False, 'cmd': 'help', 'error': 'usage', 'message': msg, 'next': nxt})
            sys.exit(EXIT['usage'])
        if topic is None and not GFLAGS['json']:   # r25 T9: `help --help` and `help --deadline 8` are the short help (read as a topic they were refused as `no verb`)
            print('\n'.join(H.help_lines(UIO)))
            sys.exit(0)
        if GFLAGS['json']:   # the whole surface (or one verb) for an agent to read once
            doc = CU.help_json(parser(), EXIT, kit_version().get('release'), topic, limit=CU.session_limit(CANON))
            if topic and SK.guide(CU.ALIASES.get(topic, topic)):
                for verb in doc['verbs']:
                    verb['guide'] = SK.guide(CU.ALIASES.get(topic, topic))
            print(json.dumps(doc), flush=True)
            sys.exit(0)
        if SK.guide(CU.ALIASES.get(topic, topic)):   # the guide first, then the verb's own options
            print(SK.guide(CU.ALIASES.get(topic, topic)) + '\n')
        if topic in CU.EXTRA_VERBS and topic not in ('setup', 'update', 'exec'):
            print('frostline %s: %s' % (topic, CU.EXTRA_VERBS[topic]))
            print('\nexamples:\n' + '\n'.join('  ' + l for l in CU.EXAMPLES.get(topic, [])))
            sys.exit(0)
        argv = [CU.ALIASES.get(topic, topic), '--help']   # `frostline help up` = `frostline up --help`
        if topic in ('setup', 'update', 'exec'):
            sys.argv = sys.argv[:1] + argv
    elif argv[:1] == ['help'] or (argv[:1] in (['-h'], ['--help']) and len(argv) == 1):
        print('\n'.join(H.help_lines(UIO)))
        sys.exit(0)
    if argv[:1] == ['flow'] and '-h' not in argv and '--help' not in argv:   # lab 4 L4-0151: a scoreboard flow (.json)
        if MULTI and H.scoreboard_file(argv):
            # lab 4 L4-0228 (#438 review C1): on a shared box a scoreboard flow runs as its caller (the client starts the
            # runner as you and hands each step over); the service user never runs a runner a caller can name or plant
            _refuse('flow', ('a scoreboard flow (.json) runs as you on a shared box, not as the service user',
                             'frostline flow %s   (through the frostline command, as yourself)' % H.scoreboard_file(argv)))
        sb = H.scoreboard_flow(argv, flow_cli(), _DEV_ARG)
        if sb and sb.get('error'):
            emit({'ok': False, 'cmd': 'flow', 'error': sb['error'], 'message': sb['message']})
            sys.exit(EXIT.get(sb['error'], 12))
        if sb:
            env = dict(os.environ)
            env.pop(USERS.GATE_ENV, None)   # L4-0228 (#438 review C1): every step the runner starts is decided again
            os.execve(sb['argv'][0], sb['argv'], env)
    force = MULTI and '--force' in argv   # lab 4 L4-0224: an admin's override of another caller's device or app (any command)
    if force and argv[:1] and (argv[0] not in OWN_FORCE or
                                (argv[0] in ('up', 'relaunch', 'test') and '--clear-state' not in argv)):   # L4-0228 (#438 review L2): a command's own --force is kept
        argv = [x for x in argv if x != '--force']
    try:
        a = parser().parse_args(argv)
    except SystemExit as e:
        sys.exit(EXIT['usage'] if e.code else 0)
    if a.dev_overlay is not None and a.cmd != 'up':
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': '--dev-overlay is only for up'})
        sys.exit(EXIT['usage'])
    if a.dev_overlay is not None:
        import frostline_overlay as overlay

        try:
            overlay.session_options(a)
        except overlay.Refused as error:
            emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': str(error)})
            sys.exit(EXIT['usage'])
    if a.cmd == 'add':
        if a.name is not None and (problem := USERS.app_name_error(a.name)):
            emit({'ok': False, 'cmd': 'add', 'error': 'usage', 'message': problem, 'next': 'frostline help add'})
            sys.exit(EXIT['usage'])
        try:
            H.add_metro_settings(a)
        except H.AddError as e:
            emit({'ok': False, 'cmd': 'add', 'error': 'usage', 'message': e.what, 'next': 'frostline help add'})
            sys.exit(EXIT['usage'])
    if a.cmd == 'net':
        CALL['argv'] = ['net', 'probe']
    a.owner_force = force
    global OWNER_FORCE
    OWNER_FORCE = force
    _app_data_snapshot = a.cmd == 'snapshot' and bool(getattr(a, 'action', None))
    if not _app_data_snapshot:
        _sessionless_device(a.cmd)
    global READ_GATE, OUTS
    READ_GATE = (a.cmd in USERS.DEVICE_READS and not _app_data_snapshot) or (a.cmd == 'control' and a.action == 'status')
    read_command = READ_GATE or a.cmd in USERS.RESOLVED_READS or (a.cmd == 'explore' and a.app in ('diff', 'board'))
    if a.cmd == 'doctor' and a.bisect:
        read_command = False
    READ_SOURCES.clear()
    if read_command:
        if USERS.multi_user() and USERS.read_actor()[0] is None:
            _refuse(a.cmd, ('Frostline could not resolve the account requesting this read.', 'frostline devices'))
        if READ_GATE and a.cmd not in ('logs', 'record', 'audio', 'status', 'snapshot'):
            if denied := USERS.read_denial(AGENT_ROOT, DEVICE, read_session()):
                _refuse(a.cmd, (denied, 'frostline devices'))
    if RUN_OWNER_ONLY and (refused := run_owner_refusal(_DEV_ARG, a.cmd)):
        _refuse(a.cmd, refused)
    if not read_command and a.dev_overlay is None and a.cmd != '_supervise' and not (a.cmd == 'up' and _DEV_ARG == 'auto'):
        _owner_gate(a.cmd, force, sub=getattr(a, 'action', None))
    if a.cmd == '_supervise' and not a.pool_refill:
        sys.exit(cmd_supervise(a.sid, step=a.step, resume_fd=a.resume_fd, resume_sha256=a.resume_sha256, overlay_source=a.overlay_source))
    if a.cmd == '_supervise':
        _owner_gate('up', False)
        emit(_pool_refill(a))
        return
    if _DEV_ARG == 'auto' and a.cmd != 'up':   # lab 4 L4-0097
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': '--device auto is for up; name the device'})
        sys.exit(EXIT['usage'])
    registered = next((entry for entry in COMMANDS if entry.name == a.cmd), None)
    disarm = lambda: None   # noqa: E731
    try:
        limit = G.limit_s(a, session_time_scale())
        given = getattr(a, 'hard_timeout', None) is not None or getattr(a, 'deadline', None) is not None
        disarm = G.arm(a.cmd, limit, given, G.waits_of(a))
        if a.cmd in INPUT_COMMANDS and not (a.cmd == 'test' and a.list):
            selected = read_session()
            if selected and selected.get('state') not in ('ended', 'failed'):
                require_read(selected, DEVICE)
            _control_check(selected)
        _member_io(a)
        if a.cmd in INPUT_COMMANDS - {'relaunch', 'test'}:
            _raise_if_app_exited(read_session() or {})
        exp = Expect.from_args(a) if a.cmd in EXPECT_ACTIONS else None   # lab 5 r5: --expect-* (armed before the action)
        if exp:
            exp.arm()
        with _control_input(read_session() if action_rows_requested(a) else None):
            settle = Settle.from_args(a)   # lab 5 r6: input verbs wait for "changed, then still" and report their effect
            action_session = action_nodes = None
            if settle:
                action_session = settle.s
                action_nodes = settle.nodes if settle.sig is not None else None
            elif a.cmd in INPUT_COMMANDS or a.cmd == 'flow':
                try:
                    action_session = live_session()
                    if a.cmd in EXPECT_ACTIONS:
                        action_nodes = get_tree(action_session).get('nodes')
                except Fail:
                    pass
            if registered is not None:
                out = registered.handler(registered.bind(a), CommandHost(globals(), entry_file=__file__))
            else:
                fn = {'prewarm': cmd_prewarm, 'push-file': cmd_push_file, 'trust': cmd_trust, '_front-source': cmd_front_source, 'control': cmd_control, 'appearance': cmd_appearance, 'posture': posture, 'open-url': open_url, 'multitouch': cmd_multitouch,
                      'record': cmd_record, 'capture': cmd_capture, 'take': cmd_take,
                      'run': cmd_run, '_read-run': cmd_read_run, 'do': cmd_do, 'locate': cmd_locate, 'find': cmd_find, 'ocr': cmd_ocr, 'motion': cmd_motion, 'explore': cmd_explore, 'strip': cmd_strip, 'audio': cmd_audio,
                      'restart-app': cmd_restart_app, 'flow': cmd_flow, 'recipe': cmd_recipe, 'svc': cmd_svc, 'job': cmd_svc, 'dev': cmd_dev, 'compare': cmd_dev, 'project': cmd_dev, 'forward': cmd_forward, 'use': cmd_dev, 'session': cmd_dev, '_scrub': cmd_scrub,
                      'net': net, 'snapshot': cmd_snapshot, 'selftest': cmd_selftest, 'report': cmd_report, 'autopsy': autopsy,
                      '_cache-build': cmd_cache_build, '_cache-kick': cmd_cache_kick, '_views-gc': cmd_views_gc, '_warm-wait': cmd_warm_wait, 'ls-prep': cmd_ls_prep, '_ls-prep': cmd_ls_prep, '_order-check': cmd_order_check}[a.cmd]
                out = fn(a)
            action_ok = action_session is not None and isinstance(out, dict) and out.get('ok', True)
            if action_ok:
                typed = None
                if a.cmd == 'type' and not a.secret:
                    typed = a.text2 if a.text2 is not None else a.text
                orientation = settle.orientation if settle else scene_orientation(action_session)
                target = action_target(out, orientation, size=screen_size(action_session))
                # Preserve action evidence even when a later settle assertion fails.
                remember_action(action_session, action_nodes, typed, carry_echo=a.cmd in EXPECT_ACTIONS and a.cmd != 'type',
                                target=target, kind=a.cmd)
            if settle:
                out = settle.finish(out)
            if action_ok and a.cmd == 'type':
                before, after = action_nodes, settle.after_nodes if settle else []
                if not settle:
                    before = nodes_to_interface(orientation, before) if before is not None else None
                    with contextlib.suppress(Fail):
                        after = nodes_to_interface(scene_orientation(action_session), get_tree(action_session).get('nodes', []))
                ev_salt = (read_action_evidence(action_session) or {}).get('salt')
                scope = typed_echo_scope(before, after, out, typed, a.secret, salt=ev_salt)
                if scope is not None:
                    remember_action(action_session, action_nodes, typed, target=target, kind='type', typed_scope=scope, salt=ev_salt)
        if exp:
            if isinstance(out, dict) and out.get('ok') is False:
                out['expect'] = {'skipped': 'the action itself failed'}
            else:
                if out and out.get('animating'):
                    exp.ignore_motion = out['animating']
                try:
                    out = dict(out or {}, expect=exp.check())
                except Fail as failure:
                    if out and 'effect' in out:
                        failure.extra.setdefault('effect', out['effect'])
                    raise
        disarm()
        check_read_sources()
        if OUTS is not None:
            problems = _member_io_finish()
            if problems:
                out = dict(out or {}, ok=False, error='publication', message='; '.join(problems[:3]))
        if out is not None:
            emit(dict(out, cmd=a.cmd))
            kind = out.get('error') if isinstance(out.get('error'), str) else None   # a result that names its failure kind
            sys.exit(0 if out.get('ok', True) else EXIT.get(kind, EXIT['error']))
        sys.exit(0)
    except G.Expired as e:   # tooling lane: the verb's --timeout (or its default) passed
        _member_io_finish()
        emit({'ok': False, 'cmd': a.cmd, 'error': 'timeout', 'message': e.message(), 'timeout_s': round(e.limit, 2),
              'timeout_from': '--timeout' if e.given else 'default', 'next': e.next()})
        sys.exit(EXIT['timeout'])
    except Fail as f:
        disarm()
        try:
            check_read_sources()
        except Fail as denied:
            f = denied
        if f.kind == 'permission' and READ_SOURCES and OUTS is not None:
            OUTS.discard()
            OUTS = None
        _member_io_finish()
        extra = dict(f.extra)
        if not extra.get('next') and default_next(f.kind, a.cmd):   # lab 4 L4-0197: every error says what to do next
            extra['next'] = default_next(f.kind, a.cmd)
        message, hidden = ERR.caller_readable(f.message)   # DJ trace audit: never point at a file the caller cannot open
        for key in ('next', 'reason', 'failure_text'):
            if isinstance(extra.get(key), str):
                extra[key], more = ERR.caller_readable(extra[key])
                hidden += more
        if hidden:
            extra['admin_only'] = sorted(set(hidden))
            extra['admin_only_note'] = 'files this account cannot read (the administrator can); what you can read: frostline logs --service list, frostline doctor --last'
        emit(dict(extra, ok=False, cmd=a.cmd, error=f.kind, message=message))
        sys.exit(EXIT.get(f.kind, EXIT['error']))   # L4-0189: mismatch/not-drawn/occluded had no code (KeyError after the JSON line)
    except H.AddError as e:
        _member_io_finish()
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': e.what, 'why': e.why, 'next': e.nxt})
        sys.exit(EXIT['usage'])
    except KeyboardInterrupt:
        _member_io_finish()
        emit({'ok': False, 'error': 'cancelled', 'cmd': a.cmd, 'message': 'frostline %s was interrupted (Ctrl-C or a signal) before it finished: nothing after the interruption ran' % a.cmd,
              'next': 'frostline status   (what is up now), then repeat the command'})
        sys.exit(130)
    except PermissionError as e:   # tooling lane: the path, its owner and mode, and the fix (was a raw PermissionError(13, ...))
        _member_io_finish()
        msg, extra = ERR.permission(e, a.cmd, os.environ.get('FROSTLINE_SERVICE_USER') or ('frostline' if INSTALLED else None), R)
        emit(dict(extra, ok=False, cmd=a.cmd, error='permission', message=msg))
        sys.exit(EXIT.get('permission', EXIT['error']))
    except subprocess.CalledProcessError as e:   # wishlist: a failed helper as a sentence with its own last line and a next step
        _member_io_finish()
        msg, extra = ERR.helper_failed(e, a.cmd)
        emit(dict(extra, ok=False, cmd=a.cmd, error='tool-failed', message=msg))
        sys.exit(EXIT['error'])
    except Exception as e:   # unexpected: still one JSON line, and a sentence an agent can act on
        _member_io_finish()
        if isinstance(e, OSError) and getattr(e, 'errno', None) in (28, 122, 30):   # a full disk, a quota, a read-only mount: the file, the operation, the room left
            msg, extra = ERR.oserror_where(e, 'running frostline %s' % a.cmd)   # (lab 4: "[Errno 28] No space left on device" alone)
            emit(dict(extra, ok=False, cmd=a.cmd, error='disk', message=msg, next='frostline gc --dry-run   (what can go), then frostline doctor --host'))
            sys.exit(EXIT['disk'])
        msg, extra = ERR.unexpected(e, a.cmd)
        emit(dict(extra, ok=False, cmd=a.cmd, error='internal', message=msg))
        sys.exit(EXIT['error'])
    finally:
        disarm()
        problems = _member_io_finish()
        if problems:
            emit({'ok': False, 'cmd': a.cmd, 'error': 'publication',
                  'message': 'output publication failed; inspect recovery locations'})
            raise SystemExit(EXIT['error'])


if __name__ == '__main__':
    main()
