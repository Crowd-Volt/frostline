#!/usr/bin/env python3
"""frostline: agent CLI for one iOS simulator app session on ARM64 Linux (setup, up --app, test, mcp, ...; canon4.10).

  frostline up [--name N] [--minutes 10|23|60] [--variant V] [--timeout S]   boot stack + app, hold LAUNCH.lock, wait for home
     [--app PATH.app] [--ui-timeout S]                      (lab 2 wave 1, H11) any simulator .app: bundle id and executable
                                                           from its Info.plist; ready at first UI (+ stable frame)
  frostline autopsy                                        the live device: thread snapshot of the session's processes (RUN/stallsnap/)
  frostline down                                           end this session: its launch unit by cgroup, then its mounts
  frostline status
  frostline look --out PATH|-                              the screen as a PNG ('-' = PNG bytes on stdout, JSON on stderr)
  frostline tap X Y [--hold MS]                            points (= pixels at 1x)
  frostline swipe X1 Y1 X2 Y2 MS
  frostline type TEXT [--via hid|text]
  frostline key return|backspace|escape|tab|space [--count N]
  frostline wait --still [--ms MS] [--timeout S]           frame content (rows >= 100) unchanged for MS
  frostline logs [--js|--native|--app-stdout] [--since S] [--cursor N] [--tail N] [--grep RE]
  frostline look --raw                                     observer view tree (P65): labels, text, frames
  frostline tap LABEL [--contains] [--index K] [--wait S] [--scroll N]
  frostline wait LABEL [--timeout 0]                       the node now (0) or when it appears
  frostline tap --text TEXT [--contains] [--index K] [--wait S]
                                                           tap visible text: a ui-tree label first, else OCR of the frame (L4-0109)
  frostline key back                                       tap the visible back control (+ edge swipe if the pop stalls)
  frostline test flow FILE.yaml [--output DIR] [--dry-run]       run a Maestro-format flow (subset; docs/agent/SKILL.md)
  frostline relaunch [--clear-state] [--timeout S]                         relaunch the app: its process alone, or with the device's services when they must change
                                                           (--clear-state erases the app's saved data, not the running device's map and trust caches)
  frostline mcp                                            MCP server on stdio (the Go front; docs/agent/SKILL.md)
  frostline doctor                                         check this machine (the kit, namespace service, systemd --user, CPUs, disk)
  frostline device list                                        every device's session and CPU budget (lab 4 L4-0097/L4-0100)

lab 4 L4-0097, concurrent devices: --device NAME (anywhere on the command line) or FROSTLINE_DEVICE=NAME runs any command
against one of several independent devices on this host (own session, state, input and launch lock under
frostline-agent/devices/NAME; own prefix, darlingserver, DisplayHost, DNS-SD daemon). `up --device auto` takes the first
free d1..d16. Without --device nothing changes: the solo session, its state and LAUNCH.lock are as before, and a solo `up`
still refuses while any device is live (devices hold LAUNCH.lock shared; the solo session holds it exclusive).
lab 4 L4-0100, per-device CPU budget: a device `up` takes `--cpus share|auto|all|LIST` (default share) and `--slots N`
(FROSTLINE_DEVICE_SLOTS; auto: the host's allowed CPUs split into max(N, live devices + 1) equal blocks, devices/CPUS.lock).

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
import io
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
import time
import math
from pathlib import Path
from types import ModuleType, SimpleNamespace

# canon4.11 H13: paths, mode and host resources come from one resolver (tools/frostline_config.py): FROSTLINE_HOME = an
# installed kit (env, /etc/frostline/home or the kit this file is in), FROSTLINE_STATE = writable state; else the main lab.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from functools import cache as _cache
from functools import partial as _warm_partial
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from typing import Any, TYPE_CHECKING, Protocol
import frostline_frame as FRAME   # noqa: E402
import frostline_type_secret as TS   # cv-ci r2: flow secrets into controlled fields
from frostline_type_secret import _alnum, _subseq
from frostline_commands.host import Host as CommandHost  # noqa: E402
from frostline_commands.defaults import EXPECT_TIMEOUT_S, KICK_MS, KICK_PT, LOOP_SHARE, TEAM_CACHE_WARM_TIMEOUT_S  # noqa: E402

if TYPE_CHECKING:
    LegacySession = collections.abc.Mapping[str, object]

CLI_FILE = str(Path(__file__).resolve().with_name('frostline.py'))
# The installed front: the way to the verbs the Go core answers itself (look, screenshot), which this CLI does not serve.
KIT_FRONT = str(Path(__file__).resolve().parents[2] / 'libexec/frostline-client/frostline-linux-arm64')
# The verbs the Go core serves itself (verbs.json `impl: go`, written to core-dispatch.json by schemagen): this CLI declares their
# arguments and refuses them, so a caller in this tree reaches them through the installed front.
GO_SERVED = frozenset(json.loads(Path(__file__).with_name('core-dispatch.json').read_text(encoding='utf-8'))['go'])
# `app`, `state` and `device` only introduce a leaf: the verb of a call is its path ('device rotate'), as the catalog names it.
PATH_PARENTS = frozenset({'app', 'device', 'state'})


def verb_path(args):
    """the verb a call names: its first word, or the two words of a path verb ('state push')"""
    return ' '.join(args[:2]) if len(args) > 1 and args[0] in PATH_PARENTS else (args[0] if args else '')


def via_front(me, args):
    """the argv that runs the verb ARGS: the installed front for a verb the Go core serves, else this CLI. ME is
    [python, -B, this CLI, --device NAME] (or just the first three)"""
    args = [str(x) for x in args]
    if INSTALLED and args and verb_path(args) in GO_SERVED:
        return [KIT_FRONT, *me[3:], *args]
    return [*me, *args]
import frostline_config as FC   # noqa: E402


def _bb():   # frostline_bgbuild: a shared-cache build's box lease, memory kill and cancellable launch (imported at first use: the CLI's import budget is for the rest)
    import frostline_bgbuild
    return frostline_bgbuild


CFG = FC.resolve(export=False)   # _enter_cli exports it
INSTALLED, R, CANON, RUNS = CFG.installed, CFG.state, CFG.stack, CFG.runs
RECIPE = CANON / 'core.json'
STATE = R / 'frostline-agent'
LAUNCH_LOCK = R / 'LAUNCH.lock'
# lab 4 L4-0097: concurrent devices (see the module docstring). HOST_LOCK is the solo LAUNCH.lock: the solo session takes it
# exclusive (unchanged), every device takes it shared, so solo runs (lab perf measurements) never share the host.
AGENT_ROOT = STATE
HOST_LOCK = LAUNCH_LOCK
DEVICE = None
CORE_STEP = False   # set by main(): this process is a step the core runs itself, not a command a caller typed
DEVICE_MAX = 16
# canon4.15: the reserved device that builds the simulator shared cache in the background (never holds the host LAUNCH.lock)
BG_DEVICE = 'bgcache'
LS_DEVICE = 'bgls'   # lab 2 C58: the reserved device of the kit's own quiet starts (the LaunchServices prep, setup's first start of a second iOS); no HOST_LOCK either
SUPERVISED: list[str | None] = [None, None]   # bet2: the session id this process supervises (cmd_supervise) and the key it started under; a swap may move its record to another key


def set_device(name):
    global STATE, LAUNCH_LOCK, DEVICE
    DEVICE = name
    STATE = AGENT_ROOT / 'devices' / name
    LAUNCH_LOCK = STATE / 'LAUNCH.lock'


def busy_next(session: 'dict[str, Any] | None' = None, same_app: bool = False, exited: bool = False) -> 'ERR.Step':
    """the way on for an `up` of a device that SESSION has. Whoever started what is there may still need it, so no command here ends it; and none
    starts a phone of another name, which stays up and which nobody asked for. SAME_APP: it runs the app that this `up` asked for; EXITED: that app has ended"""
    if (session or {}).get('state') == 'stopping':
        return ERR.Step('wait', '--for', 'device-gone', '--timeout', 120, hint='it is going down: type the same line again when it is gone')
    if same_app and exited:
        return ERR.Step('relaunch', ways=[ERR.Step('autopsy')],
                        hint=f'{DEVICE or "the device"} is still up: this starts the app there again, and autopsy says why it exited')
    if same_app and not DEVICE:   # it has the whole machine
        line = _same_up_in_line([session or {}])
        return ERR.Step('look', ways=[line] if line.commands else [], hint='this app is up already: go on with it there. One more waits in line until it ends')
    if same_app:
        return ERR.Step('look', hint=f'this app is up on {DEVICE} already: go on with it there. For one more, give the up another --device name')
    return ERR.Step('status', hint=f'{DEVICE} is in use: give the up another --device name, or take this one down if you started it, then type the same line again')
def _device_from_argv():
    d = os.environ.get('FROSTLINE_DEVICE') or None
    argv = sys.argv
    for i in range(1, len(argv)):
        if argv[i] == '--':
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
# lab 4 L4-0237 (#443 review P4): only a --solo that is this CLI's: before `--`
def _take_solo(argv):
    for i, x in enumerate(argv[1:], 1):
        if x == '--':
            break
        if x == '--solo':
            del argv[i]
            return True
    return False


SOLO = _take_solo(sys.argv)
# Only the top-level CLI decides the device: its children (the supervisor, background jobs, add's warm-up) inherit GATE_ENV and
# keep the device they are given. Every account runs its own core and its own devices (tenancy P3): there is no caller, no owner
# and no other account's device to refuse here.
import frostline_names as NAMES   # noqa: E402
import frostline_sessions as SS   # noqa: E402
DEVICE_RE = NAMES.DEVICE_RE
GATED = NAMES.GATE_ENV in os.environ   # main() sets it for this command's children
if _DEV_ARG and _DEV_ARG != 'auto':
    set_device(_DEV_ARG)
import frostline_devices as DEV   # noqa: E402  (device-sizes step 1: profiles and per-run screen size)
import frostline_demand as DEMAND   # noqa: E402  (active-density r7: render on demand, activity signal)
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
EXIT = {'ok': 0, 'error': 1, 'session': 3, 'stale-session': 3, 'device-failed': 20, 'tool-failed': 21, 'internal': 22, 'usage': 2, 'no-session': 3, 'busy': 4, 'full': 4, 'timeout': 5, 'gone': 6, 'not-found': 7,
        'launch-failed': 8, 'disk': 9, 'verify': 10, 'flow-failed': 11, 'flow-header-missing': 2, 'flow-invalid': 2, 'unsupported': 12, 'no-first-frame': 12, 'ambiguous': 13, 'selection-changed': 13, 'audit': 14,
        'metal-mismatch': 1, 'app-differs': 1, 'not-navigated': 15,   # lab 4 t95: back changed the screen but did not navigate
        'expectation': 16,   # lab 5 r5: a step's expected result did not happen (frostline expect, --expect-*); canon4.37.5: 16, 15 is not-navigated
        'still': 17,   # lab 5 r6: a recording in which the screen never changed (canon4.37.5: 15 not-navigated, 16 expectation)
        'no-effect': 18,   # lab 5 r6: --strict on an input verb whose action changed nothing (16 expectation, 17 still recording)
        'dev-partial': 23,   # r25 T5: frostline dev ran some stages and one failed (its answer names it: stopped_at, stage_exit)
        'stage': 125,   # r25 T8: the client could not stage an input as you (a path that is not there is `usage`, a second staged call `busy`)
        'permission': 2}   # lab 4 L4-0189: an output path the CLI may not write (a usage problem: pick another path)
T_START = time.time()
# direction rule 8: THIS process writes the journal line of its own call (unless an MCP server or an outer CLI already counts it); the CLI children it starts
# (flow, test, up spawning frostline) are told so, and write none: one line per call the caller made
JOURNAL_MINE = bool(os.environ.get('FROSTLINE_JOURNAL')) and not os.environ.get('FROSTLINE_JOURNAL_VIA')
CALL = {'argv': sys.argv[1:]}
# devx DX-0004: TTY-aware output. JSON (the agent contract) when stdout is not a terminal or with --json; on a terminal
# the same objects are rendered as a few plain lines by frostline_human.py. --json/-v/-q are accepted anywhere.
import frostline_open_url as URL  # noqa: E402
import frostline_openat as OA  # noqa: E402  (SEC-H2: writes below a guest write root, by descriptor)
import frostline_markers as MK  # noqa: E402
import frostline_human as H   # noqa: E402
H.RECIPE_GATED = GATED
import frostline_ui as U      # noqa: E402
import frostline_cliux as CU   # noqa: E402  (tooling lane, audit row 14: did-you-mean, --minutes, help --json)
import frostline_guard as G   # noqa: E402  (tooling lane: stdin only for verbs that read it; --timeout on every verb)
import frostline_errors as ERR   # noqa: E402  (tooling lane, audit section 7: errors that say what to do next)
ARGV, GFLAGS = H.strip_global_flags(sys.argv[1:])
HUMAN = not H.wants_json(GFLAGS['json'])
UIO = U.UI(json_out=not HUMAN, verbose=GFLAGS['verbose'], quiet=GFLAGS['quiet'])


class Fail(Exception):
    def __init__(self, kind, message, **extra):
        if kind in ('busy', 'full') and not extra.get('next'):
            extra['next'] = NEXT_BY_KIND[kind]
        ERR.settled(extra, DEVICE)
        if kind == 'launch-failed' and not extra.get('reason'):
            extra['reason'] = message or 'supervisor ended before readiness'
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# lab 4 L4-0197 (ERGONOMICS-PROPOSAL #2): the next step for an error that does not name its own. Agents act on `next` without
# reading help; every kind a command can raise has one here (tests/test_motion.py checks the kinds raised in this file). Go has the same
# table (domain/nextstep/kinds.go); tests/test_pasted_commands.py holds the two together. No row ends a device: a table cannot know who started it.
NEXT_BY_KIND = {
    'ambiguous': ERR.Step(hint='add --index N, or give a longer label'),
    'app-differs': ERR.Step('status', hint='relaunch --app takes only another build of the app that is up: start this one with up on a device of its own, '
                           'or take this device down if you started it'),
    'busy': ERR.Step('device', 'list', hint='something else is at work there: wait until it ends, or give --device another name'),
    'capture-start': ERR.Step('status', hint="is the app still up? record --status with the take's folder says how far the recording came"),
    'cleanup-failed': ERR.Step(hint='ask the administrator to check the permissions of the cleanup helper, then run down again'),
    'device-failed': ERR.Step('status', ways=[ERR.Step('autopsy')], hint='is the app still up? Then repeat the call; autopsy says more when it fails again'),
    'disk': ERR.Step('doctor', hint='free disk space, then repeat the call: doctor lists what Frostline keeps'),
    'error': ERR.Step('autopsy'),
    'expectation': ERR.Step('look', hint='see what is on the screen now; what only comes later needs a longer timeout'),
    'flow-failed': ERR.Step('look', hint='the screen as the failing step left it'),
    'full': ERR.Step('device', 'list'),
    'gone': ERR.Step('autopsy', hint='autopsy says why the app exited; then start it again'),
    'internal': ERR.Step('report', '--out', '/tmp', hint='it writes one file to attach to a bug report'),
    'launch-failed': ERR.Step('autopsy'),
    'metal-mismatch': ERR.Step('status', hint='only a new start turns the Metal renderer on: take the device down if you started it, then start the app again'),
    'mismatch': ERR.Step('look', hint='check what the field holds, then type again'),
    'no-effect': ERR.Step('look', hint='is the target there and uncovered? Then repeat the action'),
    'no-first-frame': ERR.Step('status', ways=[ERR.Step('look')], hint='check that the device has a display'),
    'no-session': ERR.Step('app', 'list', ways=[ERR.Step('status')], hint='the list has the names that up starts; status says what is running'),
    'not-drawn': ERR.Step('look', hint='is it on the screen? tap --text finds words that are drawn but not in the tree'),
    'not-found': ERR.Step('look', hint='look shows the visible labels; for a label that comes late there is wait, with --timeout'),
    'not-navigated': ERR.Step('look', hint="see where you are, then tap the screen's own close or back control"),
    'occluded': ERR.Step('key', 'dismiss', hint='it puts the keyboard away'),
    'ownership': ERR.Step(hint='record into a new output directory (the existing take is kept as it is)'),
    'permission': ERR.Step(hint='write to a path under /tmp'),
    'publication': ERR.Step(hint='keep the recording named in the message and ask the administrator to check the outputs directory'),
    'selection-changed': ERR.Step('look', hint='the screen changed while it was read: choose again from what it shows now'),
    'session': ERR.Step('status', hint='the session changed: look at it, then repeat the call'),
    'session-ended': ERR.Step('status', hint='a take records one session: start the app with more --minutes; status shows the time left'),
    'stale-ref': ERR.Step('look', '--only', 'buttons', hint='its rows have the fresh @eN~sG refs'),
    'still': ERR.Step(hint='start the take with --start-on-motion --background, do the action, then stop the take; --min-frames 1 keeps a take of a still screen'),
    'timeout': ERR.Step('look', hint='see what is on the screen; when it is only late, give a longer --timeout'),
    'tool-failed': ERR.Step('doctor', hint='a host tool failed or is missing'),
    'unsupported': ERR.update_step('a newer kit may have it'),
    'verify': ERR.Step('doctor'),
}


def default_next(kind: str, cmd: str | None) -> 'ERR.Step | None':
    """the next step after CMD failed with an error of KIND that names none"""
    return ERR.Step(*(cmd or '').split(), '--help') if kind == 'usage' else NEXT_BY_KIND.get(kind)


# ------------------------------------------------------------------------------------------------ output / session

def session_time_scale(s=None):
    """lab 3 v61 L3-0331: the live session's device time scale N (frostline up --time-scale N; 1 = real time)."""
    try:
        s = s if s is not None else (read_session_raw() or {})
        n = int((s.get('time_scale') or {}).get('n') or 1)
        return n if n > 1 and s.get('state') not in ('ended', 'failed') else 1
    except (OSError, ValueError, TypeError, AttributeError):
        return 1


# ------------------------------------------------------------------------------------------------ time units (lab 5 r5)
# Every duration and timeout an agent gives to a live device is APP time: what the app's own clock measures. On a device
# started with --time-scale N that lasts N times longer on the host (MEASURED on a lab box, 4.37.2, N=8: swipe 1000 ms = 8.1 s
# wall, wait --timeout 2 = 16.6 s). A value may say so: "app:4s" (the default, same as "4s") or "wall:64s" (host time,
# divided by N). Limits are checked in app time and the message gives both. Every duration a command resolved is echoed in
# its result as time.durations.NAME = {app_ms, wall_ms, given} with time.scale and time.base, so nobody converts by hand.
# Launch-type timeouts (up, relaunch, down, prewarm, snapshot) stay host seconds and say so in their help.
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
                   next=ERR.Step('help', 'time', hint='durations are app time; wall: gives host time'))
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
            next=ERR.Step('help', 'time', hint='durations are app time; wall: gives host time'))
    DUR_ECHO[what.lstrip('-').replace(' ', '_').replace('-', '_')] = {'app_ms': round(app, 3), 'wall_ms': round(app * n, 3), 'given': str(v)}
    return app / k


TIME_HELP = """
frostline help time: durations on a --time-scale device

  Every duration and timeout you give to a running device is APP time: the time the app's own clock measures.
  On a device started with `frostline up APP --time-scale N` the app's clock runs at 1/N, so the same duration
  lasts N times longer on the host. You never convert by hand.

    frostline swipe 200 600 200 300 4s          4 s for the app (64 s on the host at --time-scale 16)
    frostline swipe 200 600 200 300 wall:64s    the same swipe, given in host time
    frostline wait "Done" --timeout 10      10 app seconds
    frostline record /tmp/take --seconds 5      5 app seconds of frames

  Spellings: 800 (the argument's own unit: ms for gestures, seconds for timeouts), 800ms, 1.5s, app:4s, wall:64s.
  Limits (a swipe is 16 ms to 60 s) are checked in app time; the error gives the value in app and host time.
  Every result carries time: {base: "app", scale: N, durations: {NAME: {app_ms, wall_ms, given}}}, and ms / app_ms
  for how long the command itself took.

  App time: tap, swipe, gesture, key --hold-ms, wait, wait --still, find --wait,
  tap --wait, tap --text --wait, rotate --wait, record --seconds, and every wait and timeout inside a flow.
  Host time (the device is not running yet, or is being restarted): up --timeout, relaunch, down, prewarm,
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


def emit(obj, stream=None):
    import frostline_errors as _GATE
    obj = _GATE.check_result(_GATE.settled(obj, DEVICE))   # rule 2: one gate for every error result (a class on the list, a message that says something)
    if PRIVATE_PATHS:   # the caller sees the paths they named, not the private ones the core handed this call
        recovery = obj.get('recovery') or []
        obj = {k: v for k, v in obj.items() if k != 'recovery'}
        for private, original in sorted(PRIVATE_PATHS.items(), key=lambda item: -len(item[0])):
            obj = _GATE.renamed(obj, private, str(original))
        if recovery:
            obj['recovery'] = recovery
    recovery = obj.pop('recovery', None)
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
        elif not GFLAGS['quiet'] or obj.get('cmd') in ('app list', 'status'):
            lines = H.render(UIO, obj.get('cmd'), obj, CFG)
            if lines:
                print('\n'.join(lines), flush=True)
        return
    if isinstance(obj.get('cmd'), str) and 'schema' not in obj:   # a --json answer names its contract first (canon/go/service/replyschema.go)
        obj = {'schema': 'frostline.%s/1' % obj['cmd'], **obj}
    text = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    print(text, file=stream or sys.stdout, flush=True)


def transcript(obj):
    if obj.get('cmd') == 'status':
        return
    if obj.get('cmd') == 'flow' and '--dry-run' in CALL['argv']:
        return
    try:
        s = read_session_raw() or {}
        run = Path(s['run'])
        if run.is_dir():
            with open(run / 'agent-calls.jsonl', 'a') as f:
                # tap-label and OCR report raw display points. Record the orientation when the CLI wrote them.
                orientation = scene_orientation(s) if s.get('frames') and obj.get('cmd') == 'tap' else None
                # Keep the execution result, but never persist a flow's raw
                # argv. Environment values can appear in several argv forms.
                argv = ['test', 'flow'] if obj.get('cmd') == 'flow' else CALL['argv']
                result = {k: v for k, v in obj.items() if k != '_surprise'} if '_surprise' in obj else obj
                if obj.get('cmd') == 'device open-url':
                    argv = ['device', 'open-url']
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
    """the stored record of this device's session, with the orphan view a reboot or a dead supervisor needs (never written back:
    the core's start reconcile records the same verdict once). A store that cannot answer raises SessionStoreError."""
    s = read_session_raw()
    if s is None:
        return None
    # L4-0160: a reboot must not make a saved session reserve a live slot.
    boot = _boot_id()
    rebooted = bool(s.get('boot_id') and boot and s['boot_id'] != boot)
    stale = s.get('supervisor_pid') and not supervisor_alive(s)
    abandoned = not s.get('supervisor_pid') and time.time() - s.get('t_up', 0) >= 600
    if s.get('state') not in ('ended', 'failed') and (rebooted or stale or abandoned):
        s = dict(s, previous_state=s.get('state'), state='failed',
                 orphaned=True, why='previous boot' if rebooted else 'supervisor exited before cleanup')
    return s


def _boot_id(_cache={}):
    if 'v' in _cache:
        return _cache['v']
    try:
        _cache['v'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return _cache['v']
    except OSError:
        return None


def write_session(s, fields=None, expect=None):
    """Publish a new record, or merge only the caller's explicitly owned fields. EXPECT (lab 3 v196): {field:
    value} the stored record must still hold, else nothing is written (one compare-and-set in the store); returns whether it wrote."""
    try:
        if fields is not None:   # a supervisor names its session's start key: the core follows the session from there only (SEC-3252)
            return SS.merge((SUPERVISED[0] and s.get('id') == SUPERVISED[0] and SUPERVISED[1]) or SS.key(DEVICE), s, fields, expect)
        SS.write(SS.key(DEVICE), dict(s, boot_id=s.get('boot_id') or _boot_id()))
    except SS.TransitionRefused as e:
        raise Fail('session', e.strerror, next=ERR.Step('status')) from e
    return True


def supervisor_alive(s):
    """the record's supervisor runs: this boot's, and its pid is the task its pidfs inode names (frostline_sessions.runs; the core's
    service.Judge is the same rule). No /proc read: the supervisor is not dumpable, and a team box's /proc hides it (#2134)."""
    if s.get('boot_id') and _boot_id() and s['boot_id'] != _boot_id():
        return False
    return SS.runs(s.get('supervisor_pid'), s.get('supervisor_ino'))


def read_session_raw():
    """L4-0250: the stored record as written, without read_session()'s orphan view (for writers that merge into it). In a supervisor,
    its own session's wherever a swap moved it (bet2, the core's `_session get --expect` from the key it started under, the only one
    the core follows it from): the process follows it to that device"""
    s, sid = SS.read(SS.key(DEVICE)), SUPERVISED[0]
    if sid and (s or {}).get('id') != sid and (got := SS._call('get', SUPERVISED[1], expect={'id': sid})).get('key'):
        set_device(None if got['key'] == SS.SOLO else got['key'])
        s = got['doc']
    return s


def live_session(need_ready=True):
    s = read_session()
    if not s or s.get('state') in ('ended', 'failed') or not supervisor_alive(s) or (need_ready and s.get('state') != 'ready'):
        msg, extra = ERR.no_session(s, bool(s) and supervisor_alive(s), DEVICE, CU.session_limit(CANON))   # tooling lane: why, and the way on
        extra.setdefault('state', None)
        raise Fail('no-session', msg, **extra)
    return s


def app_pid(s):
    try:
        import frostline_runs as FRU
        pid = int(FRU.read_guest_file(Path(s['frames']) / 'client-pid.txt', 64))   # no symlink/FIFO: device-written receipt
        there = FRU.walled(s) or os.path.exists('/proc/%d' % pid)
        return pid if there and FRU.below_session(s, pid) else None   # lab 3 v163: a device-written receipt
    except (OSError, ValueError, KeyError):
        return None


def app_process(s: dict) -> int | None:
    """the app's process as this machine numbers it (frostline_runs.process_of), or None. app_pid is what its device calls it"""
    import frostline_runs as FRU
    pid = app_pid(s)
    return FRU.process_of(s, pid) if pid and FRU.walled(s) else pid   # app_pid has asked whether it is this launch's


def app_exit_scrubber(s):
    def scrub(raw):
        import frostline_scrub as FR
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


def guest_root(fr):
    """SEC-H2: the guest write root that holds FRAMES (<root>/p/frames): the anchor of every write the CLI makes in frames/"""
    return Path(fr).parent.parent


def session_folder(s: dict) -> Path:
    """S's start folder (stop_dir), where its resident counts the in-app reads: a take or a bet2 swap moves the name, not the folder"""
    d = Path(str(s.get('stop_dir') or STATE))
    return d if d == AGENT_ROOT or d.parent == AGENT_ROOT / 'devices' else STATE


def counter_path(s, name):
    return session_folder(s) / ('%s-%s.n' % (name, s['id']))


def counter_get(s, name):
    try:
        return int(counter_path(s, name).read_text())
    except (OSError, ValueError):
        return 1


def counter_set(s, name, value):
    tmp = counter_path(s, name).with_suffix('.tmp')
    # never group-writable, whatever the umask: the core refuses a counter that is (a team box runs with 002, so the text
    # command an `up` sends left a counter that failed every later open-url and type of the device as device-failed)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, 'w') as f:
        os.fchmod(fd, 0o644)   # a leftover .tmp keeps the mode it had
        f.write(str(value))
    os.rename(tmp, counter_path(s, name))


class Flock:
    def __init__(self, path, deadline=None, cancelled=None):
        """deadline (a time.monotonic() instant) and cancelled() bound the wait: the device control socket's calls share one
        deadline for every lock they take, and a busy or abandoned lock is a typed refusal before anything was sent"""
        self.path = path
        self.deadline = deadline
        self.cancelled = cancelled

    def __enter__(self):
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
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


_FRAME_WAIT_S = None   # how long the next frame_bytes may wait for DisplayHost's answer (None: frostline_demand.FRESH_TIMEOUT_S)


def _answers_before(s: "LegacySession") -> dict[str, int] | None:
    try:
        return DEMAND.stats(frames(s))
    except (KeyError, TypeError, OSError):
        return None


def _answers_since(s: "LegacySession", before: dict[str, int] | None) -> dict[str, int]:
    """how many of this settle's frame requests DisplayHost answered with a raster and how many it served unchanged (the tree was
    the one already in display.rgba and nothing could have changed it); empty without the record (an older DisplayHost)"""
    after = _answers_before(s) if before is not None else None
    if before is None or after is None:
        return {}
    return {'frames_rendered': max(0, after['rendered'] - before['rendered']),
            'frames_served_unchanged': max(0, after['unchanged'] - before['unchanged'])}


def settle_frame(s: "LegacySession") -> bytes | None:
    """frame_bytes for a settle: one requested frame, waiting at most SETTLE_FRAME_TIMEOUT_S for it"""
    global _FRAME_WAIT_S
    _FRAME_WAIT_S = SETTLE_FRAME_TIMEOUT_S
    try:
        return frame_bytes(s)
    finally:
        _FRAME_WAIT_S = None


def settle_pixels_on() -> bool:
    """whether a tap's settle reads pixels (one frame requested per poll, at most 2 * SETTLE_PIXEL_HZ a second); FROSTLINE_SETTLE_PIXELS=0
    keeps every settle on the signal-only activity record"""
    return os.environ.get('FROSTLINE_SETTLE_PIXELS', '1') != '0'


def flow_settle_legacy(state: "dict[str, Any] | None" = None) -> bool:
    """FROSTLINE_FLOW_SETTLE=legacy (a flow's -e, else the environment): flow taps and waitForAnimationToEnd keep their old waits, for one release"""
    return ((state or {}).get('_flow_settle') or os.environ.get('FROSTLINE_FLOW_SETTLE')) == 'legacy'


def frame_bytes(s, *, timeout=None):
    """the current screen's pixels. active-density r7: DisplayHost draws nothing while no one consumes pixels, so this asks for
    one fresh frame of the current tree (frostline_demand.fresh_frame) before reading. Signal-only waits must not call it:
    they read screen_activity() (tests/test_render_demand_guard.py)."""
    w, h = screen_size(s)
    fb = w * h * 4
    try:
        DEMAND.require_fresh(frames(s), _FRAME_WAIT_S if timeout is None else timeout)   # a request DisplayHost did not answer is "no frame", never the old pixels
        import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
        raw = FRU.read_guest_file(frames(s) / 'display.rgba', fb + 1)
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
# Each of them has to be told the screen's size (screen_size): with an iPhone 17's as a default, a call that forgot it lost what lies
# right of 402 or below 874 points on every other device.
def scene_orientation(s):
    if os.environ.get('FROSTLINE_INTERFACE_COORDS', '1') == '0':
        return 1
    try:
        import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
        v = int(FRU.read_guest_file(frames(s) / 'scene-orientation', 64).split()[0])
    except (OSError, KeyError, ValueError, IndexError):
        return 1
    return v if v in (1, 2, 3, 4) else 1


def interface_size(o, size):
    sw, sh = size
    return (sh, sw) if o in (3, 4) else (sw, sh)


def to_display(o, x, y, size):
    """an interface point onto the portrait display (the compositor turns LandscapeRight's top to the display's right edge)"""
    sw, sh = size
    if o == 3:
        return sw - y, x
    if o == 4:
        return y, sh - x
    if o == 2:
        return sw - x, sh - y
    return x, y


def to_interface(o, x, y, size):
    sw, sh = size
    if o == 3:
        return y, sw - x
    if o == 4:
        return sh - y, x
    if o == 2:
        return sw - x, sh - y
    return x, y


def rect_to_interface(o, f, size):
    if o == 1 or not f or len(f) < 4:
        return f
    sw, sh = size
    x, y, w, h = f[:4]
    if o == 3:
        return [y, sw - x - w, h, w]
    if o == 4:
        return [sh - y - h, x, h, w]
    return [sw - x - w, sh - y - h, w, h]


def nodes_to_interface(o, nodes, size):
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
    """canon4.11 H13: the session's app fixture from the lab harness (the lab harness's app fixture for the lab's fixture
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


def home_tree(s, timeout=3.0):
    """home with data, from the observer tree: the app fixture's criterion (the lab's fixture app: its harness's home_ready)."""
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
    import frostline_runs as FRU
    fd = FRU.open_guest_file(path)   # the app's own stderr.log: a guest symlink is refused, a guest FIFO never blocks
    if fd is None:
        return b'', offset
    try:
        size = os.fstat(fd).st_size
        if size <= offset:
            return b'', offset
        data = os.pread(fd, min(size - offset, 8 << 20), offset)   # bounded: a guest cannot OOM the reader in one pass
        return data, offset + len(data)
    except OSError:
        return b'', offset
    finally:
        os.close(fd)


class ReadyWatch:
    """canon4.11 H13 (causal readiness, audit rank 13): a generic app is ready when it says so: the observer's ui-ready
    milestone (P115: active, a foreground-active scene's visible key window with its root view loaded and laid out, the main
    run loop idle after Core Animation's commit), then a fresh screen request. The app's stderr is read from `offset`
    (a relaunch starts at the current end). For deferred labelled content, the marker is a candidate until the
    presented body moves past launch and settles, or the bounded confirmation wait expires. No marker within
    `grace` s: frame-stable fallback.
    canon4.21 (goal 2, settle): an app that is drawn but never reports ui-ready (MEASURED canon4.20 VMs: iSH 3 of 8 `up`s,
    milestones up to main-runloop at 8.2 s, then 120 s; lab route: Kickstarter's onboarding, up 80-98 s with first UI at 10-15 s)
    no longer waits out the grace. An app without deferred content (no embedded script bundle, no deferred-content milestone)
    is ready once `early` s have passed since its first UI without ui-ready and its frame has been quiet (L4-0095's small
    change) for `quiet` s (ready_by "settled"), and at `cap` s whatever the frame does ("settle-cap"). Apps with deferred
    content keep `grace`: their script mounts long after the native tree (the observer's own content timeout is 45 s).
    lab 5 r9: an app that asks for a permission while it launches gets a system alert before it has ever been active, and
    since 4.37.5 the alert deactivates its scene as on a device, so ui-ready (which needs an active app) cannot come until
    someone answers the alert. `up` then waited out EARLY_S (MEASURED on a lab box, NetNewsWire: 10.4 s on 4.37.4, 18.8 s on
    4.37.5, ready_by settled). The alert on screen IS the app's first state: ready ALERT_S after the alert was shown, once
    there is a first UI (ready_by "system-alert", the title in ready_reason). FROSTLINE_READY_ALERT_S=0: off. 12-18: add's warm-up
    (id add-warm-) of a held app with no embedded script (a dev client) is ready at its quiet first UI, or CAP_S after it.
    12-24: an app that shows a JavaScript error of its own will not mount the content that ui-ready waits for (MEASURED, a
    project whose first import throws: its red page stood at 8 s, `up` waited until 85 s and called it ready without a word). Ready
    once the error is in the app's console log and its text on the screen (ready_by "js-error", the error in ready_reason)."""
    try:   # lab 3 v166: a caller's value now crosses sudo; one that is not a number keeps the default
        ALERT_S = float(os.environ.get('FROSTLINE_READY_ALERT_S', '0.5'))
    except ValueError:
        ALERT_S = 0.5
    EARLY_S = 10.0
    QUIET_S = 2.0
    CAP_S = 25.0
    POLL_FAST_S = 0.05
    DEFERRED_FRAME_S = 0.25
    DEFERRED_STABLE_S = 0.75
    DEFERRED_WAIT_S = 3.0
    DEFERRED_CHANGE_SHARE = 0.01
    DEFERRED_LABEL_TIMEOUT_S = 0.075
    JS_LOOK_S = 0.25
    JS_LABEL_TIMEOUT_S = 0.5   # the app has said that it failed: there is no launch left to disturb

    def __init__(self, s, grace=60.0, from_end=False, settle=True, previous_context=None):
        self.s, self.grace, self.t0 = s, grace, time.time()
        app = s.get('app') or {}
        # canon4.21: deferred content known from the bundle up front; the deferred-content milestone also flips it (below)
        self.deferred = bool(app.get('embedded_js_bundle'))
        self.settle = settle and grace > 0
        self.path, self.offset, self.from_end = None, 0, from_end
        self.marker = self.detail = None
        self.pixel = self.tree = None   # HomeWatch interface: pixel = frame-stable time, tree = ui-ready time
        self.sha, self.by, self.reason = None, None, None
        self.last, self.same = None, 0
        self.anchor = None   # lab 4 L4-0095: body of the streak's first frame
        self.first_ui = None   # canon4.11 (lab 4 L4-0043): first nonblank frame with a scene context
        self.alert = None   # lab 5 r9: (time, title) of a system alert shown before the app reported ui-ready
        self.frame_wait = self.ready_wait_ms = None
        self.previous_context = previous_context
        self.replaced, self.old_screen = False, None   # app_replaced
        self.hold_config = None
        self.hold_started = self.hold_sampled = self.hold_changed_at = 0.0
        self.hold_first = self.hold_last = self.hold_detail = None
        self.deferred_candidate = self.deferred_launch_body = self.deferred_anchor = self.deferred_launch_labels = self.deferred_last_present = None
        self.deferred_past_launch = self.deferred_labels_sampled = self.deferred_saw_blank = False
        self.deferred_candidate_at = self.deferred_sample_at = self.deferred_still_since = 0.0
        self.app_clock_scale = session_time_scale(s)
        self.warm_dev = str(s.get('id') or '').startswith('add-warm-') and not app.get('embedded_js_bundle')
        self.warm_last, self.warm_anchor, self.warm_quiet_t0 = None, None, 0.0
        self.js_log = Path(frames(s)) / 'frostline-js-console.log' if s.get('frames') else None
        self.js_offset, self.js_errors, self.js_look_at = 0, [], 0.0
        if from_end and self.js_log is not None:   # what the app before this one wrote is no error of this one
            with contextlib.suppress(OSError):
                self.js_offset = os.lstat(self.js_log).st_size

    def _js_errors(self) -> list[str]:
        """The first lines of the newest JavaScript errors that would have ended a release of the app, as its own console log has them."""
        if self.js_log is None:
            return self.js_errors
        try:
            if os.lstat(self.js_log).st_size < self.js_offset:   # the full log was put aside
                self.js_offset = 0
        except OSError:
            return self.js_errors
        data, _ = _milestone_lines(self.js_log, self.js_offset)
        data = data[:data.rfind(b'\n') + 1]   # a row that is being written is read whole at the next look
        self.js_offset += len(data)
        for line in data.splitlines():
            if b'"fatal"' not in line:
                continue
            try:
                row = json.loads(line)
                said = row['message'].splitlines()[0].strip() if row.get('fatal') and row.get('kind') in ('js-error', 'js-exception') else ''
            except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                continue
            if len(said) >= 8 and said not in self.js_errors:   # a shorter one could stand on any screen
                self.js_errors = [*self.js_errors, said][-4:]
        return self.js_errors

    def _shows_js_error(self, now: float) -> bool:
        if self.js_log is None or self.first_ui is None or now < self.js_look_at:
            return False
        self.js_look_at = now + self.JS_LOOK_S
        errors = self._js_errors()
        labels = self._ready_labels(*screen_size(self.s), timeout=self.JS_LABEL_TIMEOUT_S) if errors else None
        for said in reversed(errors):
            text = said.removeprefix('[runtime not ready]: ')[:60]
            if any(text in label for label in labels or ()):
                from frostline_scrub import scrub_text
                self._mark_ready(b'', now)
                self.by, self.reason = 'js-error', f'the app shows a JavaScript error: {scrub_text(said)[:300]}'
                return True
        return False

    def _warm_settle(self, raw: bytes, body: bytes, sw: int, now: float) -> None:
        cur = content_sha(raw, w=sw)
        if self.warm_last is None or not (cur == self.warm_last or (HOME_STABLE_SHARE > 0 and small_change(
                self.warm_anchor, body, int(len(body) // 4 * HOME_STABLE_SHARE), w=sw))):
            self.warm_last, self.warm_anchor, self.warm_quiet_t0 = cur, body, now
        quiet_for, since_ui = now - self.warm_quiet_t0, now - (self.first_ui or now)
        if quiet_for >= self.QUIET_S * self.app_clock_scale or since_ui >= self.CAP_S * self.app_clock_scale:
            self.pixel, self.sha, self.by = now, hashlib.sha256(raw).hexdigest(), 'warm-first-ui'
            self.reason = f'add warm-up of a dev client: ready at its first UI (quiet {quiet_for:.1f} s, {since_ui:.1f} s after it)'

    def _mark_ready(self, detail, now, raw: bytes | None = None, *, request_frame=True) -> None:
        self.marker, self.detail = now, detail.decode(errors='replace')[:300]
        # An acknowledged request includes an unchanged screen when the committed tree is already drawn.
        if raw is None and request_frame:
            raw = frame_bytes(self.s, timeout=1.0)
        self.frame_wait = 'served' if raw else 'timeout'
        self.tree, self.sha, self.by = time.time(), hashlib.sha256(raw).hexdigest() if raw else None, 'ui-ready'

    def _ready_labels(self, width: int, height: int, timeout: float = DEFERRED_LABEL_TIMEOUT_S) -> set[str] | None:
        # Read the observer's existing accessibility labels without loading the lazy AX bundles at launch.
        if self.deferred_candidate is not None:
            timeout = min(timeout, self.deferred_deadline() - time.time())
        if timeout <= 0:
            return None
        try:
            tree = text_cmd(self.s, 'tree', 'noax', timeout=timeout, pinned_frames=frames(self.s),
                            deadline=time.monotonic() + timeout)
            if tree.get('status') != 'ok':
                return None
            return {label for node in tree.get('nodes', []) if node.get('vis')
                    and isinstance(label := node.get('label') or node.get('text'), str) and label.strip()
                    and (center := node.get('c')) and 0 <= center[0] < width and STATUS_ROWS <= center[1] < height}
        except (Fail, OSError, ValueError, TypeError, AttributeError, IndexError, KeyError):
            return None

    def _launch_frame_body(self, width: int, height: int) -> bytes | None:
        # Relaunches may reuse the runner and its first-frame record. Never read the previous app's frame.
        if self.from_end or self.s.get('relaunches') or not (run := self.s.get('run')):
            return None
        size = width * height * 4
        try:
            with (Path(run) / 'run' / 'first-presented.rgba').open('rb') as f:
                raw = f.read(size + 1)
            return (raw[STATUS_ROWS * width * 4:] or None) if len(raw) == size else None
        except OSError:
            return None

    def _check_deferred_frame(self, raw: bytes | None, body: bytes, width: int, labels: set[str] | None, now: float) -> None:
        if not body:
            self.deferred_anchor = None
            return
        self.deferred_last_present = raw
        comparable = labels is not None and self.deferred_launch_labels is not None
        labels_changed = comparable and labels != self.deferred_launch_labels
        limit = int(len(body) // 4 * self.DEFERRED_CHANGE_SHARE)
        baseline = self.deferred_launch_body
        moved = baseline is not None and not small_change(baseline, body, limit, w=width)
        past_launch = labels_changed or (moved and (not comparable or not self._same_picture(baseline, body)))
        pixels = len(body) // 4
        if past_launch != self.deferred_past_launch or not small_change(
                self.deferred_anchor, body, int(pixels * HOME_STABLE_SHARE), w=width):
            self.deferred_anchor, self.deferred_still_since = body, now
            self.deferred_past_launch = past_launch
            return
        if past_launch and self._deferred_settled(now):
            self._finish_deferred(now, 'no-baseline' if self.deferred_launch_body is None else None)

    @staticmethod
    def _same_picture(baseline: bytes | None, body: bytes) -> bool:
        """A whole-screen fade changes colors by the same transform everywhere."""
        if baseline is None or len(baseline) != len(body):
            return False
        stride = 4 * max(1, len(body) // (4 * 256))
        for channel in range(3):
            pairs = list(zip(baseline[channel::stride], body[channel::stride], strict=True))
            lo, lo_new = min(pairs)
            hi, hi_new = max(pairs)
            if hi == lo:
                if hi_new - lo_new > 2:
                    return False
            else:
                scale = (hi_new - lo_new) / (hi - lo)
                if scale < 0 or any(abs(lo_new + scale * (before - lo) - after) > 2 for before, after in pairs):
                    return False
        return True

    def _deferred_settled(self, now: float) -> bool:
        return self.deferred_anchor is not None and now - self.deferred_still_since >= self.DEFERRED_STABLE_S * self.app_clock_scale

    def _finish_deferred(self, now, reason=None):
        self._mark_ready(self.deferred_candidate, now, raw=self.deferred_last_present, request_frame=False)
        self.ready_wait_ms = round((self.tree - self.deferred_candidate_at) * 1000 / self.app_clock_scale)
        self.reason = reason

    def deferred_deadline(self):
        return self.deferred_candidate_at + self.DEFERRED_WAIT_S * self.app_clock_scale

    def finish_deferred_wait(self, now):
        if self.ready() is not None or self.deferred_candidate is None:
            return
        if now < self.deferred_deadline():
            return
        if self.deferred_launch_body is None or self.deferred_last_present is None:
            reason = 'no-baseline'
        elif not self._deferred_settled(now):
            reason = 'still-changing'
        else:
            reason = 'static'
        self._finish_deferred(now, reason)

    def hold_deadline(self):
        if self.hold_detail is None or self.hold_config is None:
            return 0.0
        return self.hold_started + self.hold_config['cap_s']

    def _hold_frame(self):
        raw = frame_bytes(self.s)
        return content_sha(raw, w=screen_size(self.s, raw=raw)[0]) if raw else None

    def _poll_hold(self, data, now) -> None:
        config = self.hold_config
        if self.hold_detail is None or config is None:
            return
        marker = config['milestone'].encode()
        if re.search(rb'frostline-milestone name=' + re.escape(marker) + rb'(?:\s|$)', data):
            reason = f'deferred content appeared after {now - self.hold_started:.1f} s'
        else:
            if now - self.hold_sampled >= 0.25:
                self.hold_sampled = now
                current = self._hold_frame()
                if current is not None:
                    if self.hold_first is None:
                        self.hold_first = current
                    if current != self.hold_last:
                        self.hold_last, self.hold_changed_at = current, now
                else:
                    self.hold_changed_at = now
            quiet = config['quiet_s']
            if self.hold_last != self.hold_first and now - self.hold_changed_at >= quiet:
                reason = f'the screen changed and stayed still for {quiet:g} s'
            elif now >= self.hold_deadline():
                reason = f'no deferred-content readiness signal within {config["cap_s"]:g} s'
            else:
                return
        self._mark_ready(self.hold_detail, now)
        self.hold_detail = None
        self.reason = f'ui-ready held: {reason}'

    def _find(self):
        if self.path is None:
            # canon4.14 (L4-0097): a device's own run, never the newest one on the host. canon4.18: the default device too
            # (the background cache build is a concurrent device); the newest run since t_up only when the link is missing
            own = None if self.s.get('app_run') else own_app_run(self.s)
            if self.s.get('app_run') or own or DEVICE:
                run = self.s.get('app_run') or (str(own) if own else None)
            else:
                run = str(_app_run_since(self.s.get('t_up', self.t0))) if _app_run_since(self.s.get('t_up', self.t0)) else None
            cand = Path(run, 'stderr.log') if run else None
            try:   # lstat, not is_file: a guest symlink at stderr.log must not be followed (_milestone_lines refuses it too)
                regular = cand is not None and stat.S_ISREG(os.lstat(cand).st_mode)
            except OSError:
                regular = False
            if regular:
                self.path = cand
                if self.from_end:
                    try:
                        self.offset = os.stat(cand).st_size
                    except OSError:
                        self.offset = 0
        return self.path

    def _screen_context(self):
        context = context_id(frames(self.s))
        if context == self.previous_context:
            return None
        if self.old_screen is not None:
            if present_count(self.s) == self.old_screen:
                return None
            self.old_screen = None
        return context

    def app_replaced(self, cycle: int | None = None) -> None:
        """DisplayHost replaced the app and nothing else: its last picture stays on the screen until the new app draws, also after
        the new app has its context (MEASURED: 0.15-0.3 s). Only a frame drawn from now on is the new app's, and the first one is
        the launch frame that deferred content is told apart from (no blank screen comes before it). What the old app wrote in the
        log is in front of DisplayHost's own line about swap CYCLE (launcher.c), and the log is read from behind that line."""
        self.replaced, self.old_screen = True, present_count(self.s)
        if self._find():
            data, end = _milestone_lines(self.path, self.offset)
            line = data.find(b'linux-display app-only cycle=%d old=' % (cycle or 0))
            stop = data.find(b'\n', line) + 1 if line >= 0 else 0
            self.offset = self.offset + stop if stop else end

    def _said_ready(self) -> bool:
        """the replaced app's own ui-ready: on a still screen its only frame can be drawn before old_screen was read"""
        return self.replaced and self._find() is not None and \
            b'frostline-milestone name=ui-ready ' in _milestone_lines(self.path, self.offset)[0]

    def poll_first(self):
        """Check first UI without waiting for the app's ready milestone."""
        if self.first_ui is None and (self._screen_context() is not None or self._said_ready()):
            raw = frame_bytes(self.s)
            sw = screen_size(self.s, raw=raw)[0] if raw else SCREEN_W
            body = raw[STATUS_ROWS * sw * 4:] if raw else b''
            if body and body != body[:4] * (len(body) // 4):
                self.first_ui = time.time()
        return self.first_ui

    def poll(self):
        now = time.time()
        self.finish_deferred_wait(now)
        if self.ready() is None and self._shows_js_error(now) or self.deferred_candidate is not None and self.ready() is not None:
            return
        early = self.settle and not self.deferred and self.tree is None and self.pixel is None and now - self.t0 > min(self.EARLY_S, self.grace)
        sample_deferred = self.deferred and self.ready() is None and now >= self.deferred_sample_at
        wants_frame = sample_deferred or (self.deferred_candidate is None and self.hold_detail is None and (
            self.first_ui is None or early or (self.tree is None and now - self.t0 > self.grace)))
        raw = None
        if wants_frame and self._screen_context() is not None:
            timeout = self.DEFERRED_FRAME_S if sample_deferred else None
            if sample_deferred and self.deferred_candidate is not None:
                timeout = min(self.DEFERRED_FRAME_S, self.deferred_deadline() - time.time())
            if timeout is None:
                raw = frame_bytes(self.s)
            elif timeout > 0:
                raw = frame_bytes(self.s, timeout=timeout)
        sw, sh = screen_size(self.s, raw=raw) if raw else (SCREEN_W, SCREEN_H)
        body = raw[STATUS_ROWS * sw * 4:] if raw else b''
        content = bool(body) and body != body[:4] * (len(body) // 4)
        if content and self.first_ui is None:
            self.first_ui = time.time()
            if self.replaced and self.deferred_candidate is None:
                self.deferred_launch_body = body
        labels, sample_baseline_labels = None, False
        if sample_deferred:
            self.deferred_sample_at = now + self.DEFERRED_FRAME_S
            if content:
                if self.deferred_launch_body is None:  # density-5 R2.3: a relaunch's first content after a blank or missing sample (a frame timeout too), and before ui-ready, is its launch frame
                    self.deferred_launch_body = self._launch_frame_body(sw, sh) or (
                        body if self.deferred_saw_blank and self.deferred_candidate is None else None)
                sample_baseline_labels = not self.deferred_labels_sampled and (
                    body == self.deferred_launch_body or self.deferred_launch_body is None and self.deferred_candidate is None)
                if sample_baseline_labels or self.deferred_launch_labels is not None:
                    labels = self._ready_labels(sw, sh)
            self.deferred_saw_blank = self.deferred_saw_blank or not content
        # Sample the presented screen before consuming any milestone written during this poll.
        if self.tree is None and self._find():
            data, self.offset = _milestone_lines(self.path, self.offset)
            if b'frostline-milestone name=deferred-content' in data:
                self.deferred = True
            deferred = re.search(rb'frostline-milestone name=deferred-content (\S+)', data)
            if deferred:
                cls = deferred.group(1).decode(errors='replace')
                self.hold_config = next((group.get('ready_hold') for group in MK.load()['deferred_content']
                                         if cls in group['classes']), None)
            if self.alert is None and self.ALERT_S > 0:
                al = re.search(rb'frostline-system-alert show [^\n]*?title="([^"\n]*)"', data)
                if al:
                    self.alert = (now, al.group(1).decode(errors='replace')[:120])
            m = re.search(rb'frostline-milestone name=ui-ready ([^\n]*)', data)
            if m and self.hold_detail is None and self.deferred_candidate is None:
                if self.hold_config and re.search(rb'(?:^| )content=timeout(?: |$)', m.group(1)):
                    self.hold_detail = m.group(1)
                    self.hold_started = self.hold_sampled = self.hold_changed_at = now
                    self.hold_first = self.hold_last = self._hold_frame()
                    data = data[m.end():]
                elif self.deferred and re.search(rb'(?:^| )content=content(?: |$)', m.group(1)):
                    self.deferred_candidate = m.group(1)
                    self.deferred_candidate_at = time.time()
                else:
                    self._mark_ready(m.group(1), now)
            self._poll_hold(data, now)
        if (self.warm_dev and self.hold_config is not None and raw and content and self.ready() is None
                and self.deferred_candidate is None):
            self._warm_settle(raw, body, sw, now)
            if self.ready() is not None:
                return
        if self.hold_detail is not None:
            self.poll_first()
            return
        if sample_baseline_labels and (
            (self.deferred_launch_body is not None and body == self.deferred_launch_body)
            or (self.deferred_launch_body is None and self.deferred_candidate is None)
        ):
            self.deferred_labels_sampled = True
            self.deferred_launch_labels = labels
        if self.alert and self.tree is None and self.pixel is None and self.first_ui is not None and now - self.alert[0] >= self.ALERT_S:
            raw = raw or frame_bytes(self.s)
            self.pixel, self.sha, self.by = now, hashlib.sha256(raw).hexdigest() if raw else None, 'system-alert'
            self.reason = ('a system alert is on screen (%s): the app is inactive behind it until it is answered, so it '
                           'has not reported ui-ready. Answer it: frostline look, then tap a button' % self.alert[1])
            return
        if self.deferred_candidate is not None:
            if sample_deferred:
                self._check_deferred_frame(raw, body if content else b'', sw, labels, time.time())
                self.finish_deferred_wait(time.time())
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
            by = 'settled' if self.same and quiet_for >= self.QUIET_S else 'settle-cap' if now - self.t0 >= self.CAP_S else None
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
        window = min(self.EARLY_S, self.grace) if (self.settle and not self.deferred) else self.grace
        if self.deferred_candidate is not None and self.ready() is None:
            return max(0.0, min(self.DEFERRED_FRAME_S, self.deferred_deadline() - time.time()))
        if self.hold_detail is not None:
            return self.DEFERRED_FRAME_S
        if self.deferred and self.ready() is None:
            return self.DEFERRED_FRAME_S
        if self.tree is None and self.pixel is None and time.time() - self.t0 < window:
            return max(0.01, min(self.POLL_FAST_S, 0.25))
        return 0.25


class AppEnded:
    """Whether the app of a launch still runs, asked while its first screen comes to rest. pid() is the app's process once it has
    been gone for SURE_S: the runner may start the app again at once. MEASURED 12-23 (proof train): an app that crashed 0.1 s after
    its first picture was waited for for 120 s, as only its screen was looked at."""
    LOOK_S = 0.25
    SURE_S = 1.0

    def __init__(self, s: dict) -> None:
        self.s, self.next, self.since = s, 0.0, None

    def pid(self) -> int | None:
        now = time.time()
        if now < self.next:
            return None
        self.next = now + self.LOOK_S
        import frostline_runs as FRU
        try:
            pid = int(FRU.read_guest_file(Path(self.s['frames']) / 'client-pid.txt', 64))
        except (OSError, ValueError, KeyError):   # no app yet, or the receipt is being written
            pid = 0
        if pid <= 1 or app_pid(self.s) is not None:
            self.since = None
            return None
        if self.since is None:
            self.since = now
        return pid if now - self.since >= self.SURE_S else None


def _wait_app_ready(watch, proc, stop_file, limit, claim_deadline=math.inf, on_candidate=None, boost=None, ended: AppEnded | None = None):
    """until the app is ready, the time is up or the launch ends (None); the app's pid when it ended meanwhile"""
    while proc.poll() is None and watch.ready() is None and not stop_file.exists():
        hold_deadline = watch.hold_deadline()
        now = time.time()
        if watch.deferred_candidate is None and now >= max(limit, min(hold_deadline, claim_deadline)):
            if hold_deadline and now >= hold_deadline:
                watch.poll()
            break
        if not (boost and boost.tick()) and DEVICE:
            _repin_follow(watch.s['id'])   # self-limited to every 2 s
        watch.poll()
        if watch.deferred_candidate is not None and on_candidate is not None:
            on_candidate(ready_confirm_until=watch.deferred_deadline())
            on_candidate = None
        if watch.ready() is None:
            if ended is not None and (gone := ended.pid()) is not None:
                return gone
            time.sleep(watch.interval())
    return None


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


def plan_tap(x, y, hold_ms=80):   # perf r1: a flow tapOn passes FLOW_TAP_HOLD_MS (40 ms, 2+ frames); back, long press keep theirs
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


def plan_multitouch(paths, frame_ms=16, *, size):
    """lab 2 glass phase N: fingers = [[(t_ms, x, y), ...], ...] (each finger: its samples in time order; down at its first
    sample, up at its last). Frames every frame_ms from the first down to the last up, positions linearly interpolated; every
    finger in contact is in every frame (moved or stationary), as a device reports it."""
    if not paths or len(paths) > 5:
        raise Fail('usage', 'multitouch: 1..5 fingers')
    sw, sh = size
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


def plan_multitouch_fit(paths, frame_ms=16, *, size):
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


def plan_pinch(x, y, scale, ms, d0=None, angle=0.0, *, size):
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
# thread was busy rendering the key-down (SwiftUI, script-driven UIs), the key-up was handled after the timer. With both events
# published together the key-up is in UIKit's event queue before the key-down's handler returns.


def plan_keys(usages, hold_ms=None, gap_ms=40):
    hold_ms = 0 if hold_ms is None else hold_ms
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


INPUT_COMMANDS = {
    'tap', 'swipe', 'gesture',
    'key', 'type', 'device rotate', 'device appearance', 'device open-url', 'relaunch',
}

def send_plan(s, steps, timeout=10.0, retry=True, sensitive=False):
    _raise_if_app_exited(s)
    held = FRAME.frame_step_hold(_frame_cli(), s)
    expire_rows(s)
    return _send_plan(s, steps, timeout, retry, sensitive, held)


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


def _nothing_took_it(status: str | None, n: int) -> Fail | None:
    """why nothing of plan N was sent, from the injector's answer (iohid_touch_injector.m); None when it was sent"""
    if status == 'no-window':   # nothing on the screen could take it
        return Fail('device-failed', 'nothing took the input: the window it was for is not on the screen', plan=n,
                    next=ERR.Step('look', hint='it shows what is on the screen now', ways=[ERR.Step('status')]))
    if status == 'finger-down':   # a UI test's finger was down all the while
        return Fail('busy', 'nothing took the input: a UI test holds its finger on the screen', plan=n, next=ERR.Step(hint='try again once that finger is up'))
    return None


def _send_plan(s, steps, timeout, retry, sensitive, held=None, *, pinned_frames=None, deadline=None, cancelled=None):
    """Writes frostline-input-plan-<n>.bin (n = the session's next index, under the input lock) and waits for the
    injector's frostline-plan-result-<n>.json. Retries once with a re-read context id on an abort."""
    fr = frames(s) if pinned_frames is None else pinned_frames
    for attempt in ((1, 2) if retry else (1,)):
        with Flock(STATE / 'input.lock', deadline, cancelled):
            n = counter_get(s, 'plan')
            n = _probe_free(fr, ('frostline-input-plan-%d.bin',), n, pinned_frames is not None)
            if not 1 <= n <= 2147483646:
                raise Fail('session', 'plan sequence exhausted (the input plan numbers ran out at %d); start a new session' % n, next=ERR.start_again())
            try:
                ctx = int(counter_path(s, 'context').read_text())
            except (OSError, ValueError):
                # lab 2 wave 1b (H13): a generic app may reach ready before its first uis-initialization row; resolve now
                ctx = s.get('context') or (context_id(fr, bounded=True) if pinned_frames else context_id(fr))
                if not ctx:
                    raise Fail('not-found', 'no CA context id yet (the app has not logged a uis-initialization row with a level-0 context)', next=ERR.Step('wait', '--still', hint='then repeat the call'))
                ctx = int(ctx)
            payload = struct.pack('<IIII', PLAN_MAGIC, 2, ctx, len(steps)) + b''.join(steps)
            d = OA.dir_beneath(guest_root(fr), fr)   # SEC-H2: never into a folder the guest put in frames/' place
            try:
                fd = os.open('frostline-input-plan-%d.bin' % n, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
                ident = mailbox_ident(fr, d)
            finally:
                os.close(d)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            counter_set(s, 'plan', n + 1)
        if held:   # the injector runs it when the take steps on; its result comes after this call
            return n, {'status': 'queued', 'frame_step': {k: held.get(k) for k in ('id', 'state', 'step')}}
        try:
            result = fr / ('frostline-plan-result-%d.json' % n)
            wait_until = time.time() + timeout
            value = None
            while time.time() < wait_until:
                try:
                    value = _control_receipt(result, 64 * 1024)
                    break
                except (OSError, ValueError):
                    time.sleep(0.005)
                if pinned_frames is not None:
                    _control_stopping(cancelled)
                    if deadline is not None and time.monotonic() >= deadline:
                        break
            if value is None:
                if pinned_frames is None and not app_pid(s):
                    what, extra = ERR.app_gone(s, DEVICE, app_exit_scrubber(s))
                    raise Fail('gone', what, plan=n, **extra)
                raise Fail('timeout', 'no injector result for plan %d' % n, plan=n)
            if pinned_frames is not None and not (type(value.get('status')) is str and 0 < len(value['status']) <= 64):
                raise Fail('device-failed', 'the injector result for plan %d has no usable status' % n, plan=n)
            prune_mailbox(fr, 'plan', n, ident)
            if value.get('status') in ('done', 'finger-down') or attempt == 2 or not retry:   # finger-down: the phone has waited already
                why = _nothing_took_it(value.get('status'), n) if retry else None   # without: the caller sends a text in pieces and says how much arrived
                if why:
                    raise why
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
        import frostline_runs as FRU
        path = Path(app_run) / 'result.json'
        res = FRU.read_guest_json(path)   # device-rewritable: no link, no FIFO, bounded
        if isinstance(res, dict):
            status = res.get('status')
            if status in ('blocked', 'refused', 'error') or (res.get('error') and status not in (None, 'ok', 'pass', 'pass-ui')):
                return '%s (%s: status %s)' % (str(res.get('error') or res.get('reason') or 'no reason given')[:600], path, status)
            stage = res.get('launch')
            if isinstance(stage, dict) and isinstance(stage.get('exit'), int) and stage['exit']:
                stage_failure = 'device launch exited with status %s (%s)' % (stage['exit'], path)
    if s.get('state') in ('failed', 'failing'):
        return str(s.get('reason') or 'the launch failed')[:700]
    controller = launch_controller_done(s)
    return controller or stage_failure


def failure_detail(run):
    """The last lines of the startup logs, labelled with file names."""
    out = []
    for p in (run / 'run-sh.log', run / 'run' / 'dns-build.stderr'):
        try:
            lines = [l for l in p.read_text(errors='replace').strip().splitlines() if l.strip()]
        except OSError:
            continue
        if lines:
            out.append('%s: %s' % (p.name, ' | '.join(lines[-3:])[-400:]))
    return '; '.join(out) or 'no startup lines in run-sh.log'


def _keep_launch_helper_logs(s, run):
    """DJ trace audit 2026-11-18 (row 9): after a launch that failed in a helper daemon, `logs --service list` said "this run
    kept no service logs". The helpers' stderr files of the app run (dns-sd.stderr, ...) are copied into RUN/frames-logs,
    where the owner reads them with `frostline logs --service NAME` for as long as the run record lives. Advisory."""
    try:
        done = json.loads(controller_file(s, 'completion.json'))   # SEC-2632 F1: its own controller
        import frostline_runs as FRU
        return FRU.keep_helper_logs(done.get('app_run'), run / 'frames-logs')
    except Exception:   # noqa: BLE001 - never fails a launch
        return []


def launch_controller_done(s):
    """canon4.10 H13: when the launch unit's worker has written completion.json, the tail of the runner's stderr; when the unit
    ended before that (#3053, frostline_launch.launch_refused), why; else None."""
    import frostline_launch as FLA
    ctl = launch_controller(s)   # SEC-2632 F1: the session's own controller, never the one RUN/run/launch.stdout names
    try:
        done = json.loads(controller_file(s, 'completion.json'))
    except (ValueError, TypeError):
        return (FLA.launch_refused(FLA.state_root(), s.get('unit')) or {}).get('reason')
    if ctl is None:
        return None
    if not isinstance(done, dict):
        return None
    code = done.get('actual_native_exit')
    ended = 'runner exited' if code is None else 'runner exited with status %s' % code
    if done.get('app_run'):
        import frostline_runs as FRU
        app_run = Path(done['app_run'])
        res = FRU.read_guest_json(app_run / 'result.json') or {}   # device-rewritable: no link, no FIFO, bounded
        if isinstance(res, dict) and isinstance(res.get('error'), str) and res['error']:
            helper = ERR.helper_stderr_line(str(app_run), res['error'])
            return '%s: %s (%s/result.json)%s' % (ended, res['error'][:600], app_run,
                                                  '; its own last line: ' + helper if helper else '')
    stderr = ctl / 'app.stderr'
    line = FLA.last_diagnostic_line(controller_file(s, 'app.stderr', 8192, tail=True) or b'', 450)
    return '%s%s (%s)' % (ended, ': ' + line if line else '', stderr if line else ctl / 'completion.json')


def _trace_abort(s: Mapping[str, Any]) -> None:
    """A start that ends without a first picture tells its first-touch tracer to quit without a record (readahead.trace polls
    STOP.abort), as the core's stop does (hostfacts traceAbort). Until that `down` nobody else does: the tracer ran on to its deadline
    and wrote the failed start's pages over the app's record. Never through a link."""
    if stop := s.get('readahead_trace_stop'):
        with contextlib.suppress(OSError):
            os.close(os.open(stop + '.abort', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600))


def own_check_reason(s: dict) -> str | None:
    """why Frostline's own check of the files a phone starts from ended this start (app-runner/run.py IntegrityRevoke stops the app and
    says it on the runner's stderr), or None"""
    said = controller_file(s, 'app.stderr', tail=True) or b''
    for line in reversed(said.splitlines()):
        if line.startswith(b'frostline-integrity revoked '):
            try:
                return ' '.join(str(json.loads(line.split(b' ', 2)[2])['reason']).split())[:300] or None
            except (ValueError, KeyError, TypeError):
                return None
    return None


def end_refused_launch(s, proc, update):   # lab 7 12-07, #3053: a unit that ended before its worker completed fails now
    import frostline_launch as FLA
    if (refused := FLA.launch_refused(FLA.state_root(), s.get('unit'), DEVICE)) is None:   # SEC-2632 F1: the unit this supervisor named
        return False
    update(state='failing', **refused)
    _trace_abort(s)
    stop_run(s, proc)
    update(state='failed', ended=time.time())
    return True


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


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate key')
        out[key] = value
    return out


def _marker(path: str) -> tuple[float, float | None] | None:
    """(mtime, queued_ms or None) of the small regular file the in-app observer wrote, or None when it is not there. The file
    is guest-written: a link, pipe or folder is not the observer's mark; it is opened without following a link, read at most
    256 bytes, and only a finite non-negative queued_ms survives (a duplicate key, bad UTF-8 or other text leaves none)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if st.st_mode & 0o170000 != 0o100000:
            return None   # a pipe or folder is not the observer's mark
        raw = os.read(fd, 256) if st.st_size <= 256 else b''
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        queued = json.loads(raw, object_pairs_hook=_no_duplicate_keys).get('queued_ms')
        queued = float(queued) if isinstance(queued, (int, float)) and not isinstance(queued, bool) else None
    except (ValueError, AttributeError):
        queued = None
    if queued is not None and not (math.isfinite(queued) and 0 <= queued <= 86_400_000):
        queued = None
    return st.st_mtime, queued


def text_cmd_stall(fr: 'Path | str', n: int, waited_s: float, timeout: float) -> dict[str, Any]:
    """Why observer command N has no answer after WAITED_S seconds (soak 11-25): the in-app observer claims a command
    (.taken), runs it on the app's main queue and marks the moment it starts (.started, queued_ms), then answers. So:
      no-pickup  no .taken: the observer is not polling
      walking    .started: the app's main thread started the read (after queued_ms) and has not finished it
      blocked    .taken, no .started, and the previous command is in the same state (taken, not started, no result):
                 the main thread has not started two reads in a row, which a busy app does not do for long
      queued     .taken, no .started: the main thread has not started it (busy or blocked)
    Nothing here measures the host's load, so none of these says the host CPU is busy.
    Returns the state, the fields a reply carries (taken, started, queued_ms, waited_ms), the sentence and a next step."""
    base = os.path.join(str(fr), 'frostline-text-cmd-%d' % n)
    taken = os.path.lexists(base + '.taken')
    started = _marker(base + '.started')
    waited_ms = max(0, round(waited_s * 1000))
    queued_ms = None if started is None or started[1] is None else round(started[1])
    relaunch = ERR.Step('relaunch', hint='if reads keep timing out, relaunch restarts the app and keeps its data')
    if not taken and started is None:
        state = 'no-pickup'
        why = 'the in-app observer did not pick it up in %gs (it is not running)' % timeout
        nxt = ERR.Step('relaunch', hint='it restarts the app and keeps its data; a picture shows the screen before that', ways=[ERR.see_screen()])
    elif started is not None:
        state = 'walking'
        walked = min(max(0.0, time.time() - started[0]), max(0.0, waited_s))   # a mark with an old mtime cannot out-wait the wait
        lead = ('started after %.1f s in the main-thread queue and ' % (queued_ms / 1000) if queued_ms is not None else '')
        why = "read %shas not finished walking the tree after %.1f s (the app's main thread is busy or blocked)" % (lead, walked)
        nxt = ERR.Step('look', hint='look reads less; or repeat the call with a longer --timeout', ways=[relaunch])
    elif n > 1 and _stuck_before(base, n):
        state = 'blocked'
        why = "the app's main thread has not started this read or the one before it (blocked)"
        nxt = ERR.Step('relaunch', hint='it restarts the app and keeps its data; a longer --timeout only helps if the app is busy rather than blocked')
    else:
        state = 'queued'
        why = "the app's main thread has not started the read after %.1f s (busy or blocked)" % waited_s
        nxt = ERR.Step('status', hint='it shows how busy the host is; repeat the call with a longer --timeout', ways=[relaunch])
    return {'state': state, 'taken': taken, 'started': started is not None, 'queued_ms': queued_ms,
            'waited_ms': waited_ms, 'why': why, 'next': nxt}


def _stuck_before(base: str, n: int) -> bool:
    """the command before N was claimed, never started and never answered"""
    previous = base[:-len(str(n))] + str(n - 1)
    return (os.path.lexists(previous + '.taken') and _marker(previous + '.started') is None
            and not os.path.lexists(os.path.dirname(base) + '/frostline-text-result-%d.json' % (n - 1)))


def say_wait(verb: str, argument: object, timeout: float, deadline: float | None = None) -> str:
    """A tree command says how long its reader waits: the observer ends the look well before that and says what it had no time for
    (text_input.m, ax_budget). A look that came too late would be lost whole."""
    if verb != 'tree':
        return str(argument)
    left = timeout if deadline is None else min(timeout, deadline - time.monotonic())
    return f'{argument} wait={max(1, int(left * 1000))}'.strip()


def text_cmd(s, verb, argument='', timeout=None, forget=False, *, pinned_frames=None, deadline=None, cancelled=None):
    """forget (lab 4 L4-0175): remove the command and its result once read (type's keyed-hash reads)"""
    if timeout is None:
        timeout = text_cmd_timeout()
    if pinned_frames is None:
        _raise_if_app_exited(s)
    fr = frames(s) if pinned_frames is None else pinned_frames
    with Flock(STATE / 'text.lock', deadline, cancelled):
        if deadline is not None and time.monotonic() >= deadline:
            raise Fail('timeout', 'the deadline elapsed before the observer command was sent')
        argument = say_wait(verb, argument, timeout, deadline)
        n = counter_get(s, 'text')
        n = _probe_free(fr, ('frostline-text-cmd-%d.txt', 'frostline-text-cmd-%d.taken', 'frostline-text-cmd-%d.started',
                            'frostline-text-result-%d.json'), n,
                        pinned_frames is not None)
        ident = mailbox_ident(fr)   # before publishing: a relaunch from here on makes the prune below skip, never misfire
        command = fr / ('frostline-text-cmd-%d.txt' % n)
        body = verb + '\n' + str(argument)
        OA.write_beneath(guest_root(fr), command, body.encode())   # SEC-H2: an O_EXCL temp renamed by the folder's fd
        counter_set(s, 'text', n + 1)
    result = fr / ('frostline-text-result-%d.json' % n)
    clock = time.monotonic if deadline is not None else time.time
    waited_from = clock()
    wait_until = waited_from + timeout
    import frostline_runs as FRU
    alive = [app_pid(s) if pinned_frames is None else None, waited_from + 0.5]   # density-5: a dead app answers nothing
    if deadline is not None:
        wait_until = min(wait_until, deadline)
    while clock() < wait_until:
        try:
            out = _control_receipt(result, 4 * 1024 * 1024)
        except (OSError, ValueError):
            time.sleep(min(0.005, max(0, wait_until - clock())))
            if alive[0] and clock() >= alive[1]:   # checked twice a second: the wait ends once its process is gone
                if FRU.pid_reaped(int(alive[0]), s):   # read again first: a result written as it exited still counts
                    alive[0], wait_until = None, min(wait_until, clock() + 0.05)
                    continue
                alive[1] = clock() + 0.5
            if pinned_frames is not None:
                _control_stopping(cancelled)
                if deadline is not None and time.monotonic() >= deadline:
                    break
            continue
        if forget:   # the counter has moved past n, so nothing reuses it
            forget_files(fr, ['frostline-text-cmd-%d.txt' % n, 'frostline-text-cmd-%d.taken' % n, 'frostline-text-cmd-%d.started' % n, result.name])
        prune_mailbox(fr, 'text', n, ident)
        return out
    if pinned_frames is None and not app_pid(s):
        what, extra = ERR.app_gone(s, DEVICE, app_exit_scrubber(s))
        raise Fail('gone', what, text_cmd=n, **extra)
    # lab 2 t135 (DOGFOOD-2 N2): say which side stopped and what to do. soak 11-25: and where the time went. A read nearly
    # always timed out still queued behind the app's main thread (median queue 3.3 s, the walk 0.13 s).
    stall = text_cmd_stall(fr, n, clock() - waited_from, timeout)
    raise Fail('timeout', 'no observer result for text command %d (%s): %s' % (n, verb, stall['why']), text_cmd=n,
               taken=stall['taken'], started=stall['started'], read_state=stall['state'], queued_ms=stall['queued_ms'],
               waited_ms=stall['waited_ms'], read_why=stall['why'], next=stall['next'])


def forget_files(fr, names):
    for name in names:
        try:
            OA.unlink_beneath(guest_root(fr), fr / name)
        except OSError:
            pass


# density-6: consumed command files grew the guest frames folder ~87 names a flow run and each guest lookup miss lists it all
# (device CPU/step +92 % at ~22k names, MEASURED). Every MAILBOX_PRUNE_EVERY-th answer removes the consumed names of the
# MAILBOX_REACH numbers below n - MAILBOX_KEEP, named from the counter (no listing: a guest flood cannot stop it), by the fd
# of the folder the command was published in (SEC-2957: a link is removed, never followed; a relaunch's new folder is not
# pruned with an old n); never an unclaimed .txt/.bin nor a hosted channel's.
MAILBOX_KEEP, MAILBOX_PRUNE_EVERY, MAILBOX_REACH = 64, 32, 128
MAILBOX_CONSUMED = {'text': ('frostline-text-cmd-%d.taken', 'frostline-text-cmd-%d.started', 'frostline-text-result-%d.json'),
                    'plan': ('frostline-plan-result-%d.json',)}


def mailbox_ident(fr, d=None):
    with contextlib.suppress(OSError):
        fd = OA.dir_beneath(guest_root(fr), fr) if d is None else d
        try:
            st = os.fstat(fd)
            return st.st_dev, st.st_ino
        finally:
            if d is None:
                os.close(fd)


def prune_mailbox(fr, kind, n, ident):
    if n % MAILBOX_PRUNE_EVERY or n <= MAILBOX_KEEP or ident is None:
        return
    with contextlib.suppress(OSError):
        d = OA.dir_beneath(guest_root(fr), fr)
        try:
            if mailbox_ident(fr, d) == ident:
                for k in range(max(1, n - MAILBOX_KEEP - MAILBOX_REACH), n - MAILBOX_KEEP):
                    for name in MAILBOX_CONSUMED[kind]:
                        with contextlib.suppress(OSError):
                            os.unlink(name % k, dir_fd=d)
        finally:
            os.close(d)


# ------------------------------------------------------------------------------------------------ up / supervisor / down

APPS = R / 'frostline-apps'


def _verdict_helper():
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location('verdict_store', Path(CLI_FILE).resolve().parent / 'verdict_store.py')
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


_HELD: dict[str, int] = {}   # the copies this launch step gave out, each under a shared lock until the step ends


def _is_at(fd, path) -> bool:
    """whether PATH still names the folder open as FD: one that was removed and made again has a lock of its own"""
    try:
        return os.path.samestat(os.fstat(fd), os.stat(path, follow_symlinks=False))
    except FileNotFoundError:
        return False


_GIVEN_AHEAD = 3600 * 10**9


def _mark_given(fd: int, locked: bool = True) -> None:
    """Mark the copy open as FD as given to a launch, for _take_copy, which cannot see a lock that was let go again: the time of its folder,
    later than any before. An hour ahead without LOCKED, as nothing else shows that launch until its session names the copy.
    appstore.HoldCopy marks in the same way."""
    given = max(time.time_ns() + (0 if locked else _GIVEN_AHEAD), os.fstat(fd).st_mtime_ns + 1)
    with contextlib.suppress(OSError):   # a copy of another account: that one's cleanup sees the lock alone
        os.utime(fd, ns=(given, given))


def _hold_copy(d, digest) -> bool:
    """Hold the copy at D against prune_staged until this launch step ends: by then its session's record names it. False when the
    cleanup, or a launch of an older kit, took it away first."""
    from frostline_appstage import holds
    until = time.monotonic() + 2
    try:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        mine = locked or time.monotonic() > until   # a lock that stays is not a cleanup's: an app can lock its own folder
        if mine:   # marked, then looked at: a cleanup moves it, then looks at the mark
            _mark_given(fd, locked)
        if not _is_at(fd, d) or not holds(Path(d), digest):   # a cleanup that has it locked moves it away at once
            os.close(fd)
            return False
        if mine:
            break
        time.sleep(0.01)
    if str(d) in _HELD:
        os.close(_HELD[str(d)])
    _HELD[str(d)] = fd
    return True


def stage_app(path, *, staging: Path | None = None):
    """a copy of the app at PATH for this launch, which stays as it is and where it is until the launch's session names it"""
    for _ in range(3):
        d, digest, receipt = _stage_app(path, staging)
        if staging is not None or _hold_copy(d, digest):
            return d, digest, receipt
    raise Fail('busy', 'the copy of the app was taken away as often as it was made; nothing was started', next=ERR.Step(hint='type the same command again'))


def _stage_app(path, staging):
    from frostline_appstage import filed_tree
    from frostline_appstage import stage_app as stage

    if H.OWN_COPY:
        return _stage_own(path, H.OWN_COPY, staging)
    with H.app_install_lock(CFG, shared=True) if H.is_registry_path(CFG, path) else contextlib.nullcontext():
        tree = filed_tree(path, H.FILED_BUILD, Fail)   # an install waits for this lock: what is found here is what is copied
        if staging is not None:
            return stage(path, staging, None, lambda path: rmtree_staged(path, private=True), Fail, tree)
        return stage(path, APPS, _verdict_helper(), rmtree_staged, Fail, tree)


def _stage_own(path: str | Path, copy: tuple[str, str], staging: Path | None) -> tuple[Path, str, dict]:
    """stage_app for a launch that starts the build another one runs: that launch's own copy, which no name can change. It is taken as
    it is, so nothing is read or written twice. A device's live slot is copied first: `relaunch --app` swaps it at any moment."""
    from frostline_appstage import own_copy
    from frostline_appstage import stage_app as stage

    fd = None
    with contextlib.suppress(OSError):   # it is gone: own_copy says so
        fd = os.open(copy[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)   # before the receipt is read, so that no swap goes unseen after it
    try:
        d, receipt = own_copy(APPS, copy, Fail)
        if staging is None and d.name.endswith('-' + copy[1][:12]):
            return d, copy[1], receipt

        remove = rmtree_staged if staging is None else (lambda path: rmtree_staged(path, private=True))
        return stage(path, staging or APPS, _verdict_helper() if staging is None else None, remove, Fail,
                     d / 'expanded' / receipt['app_name'], lambda: fd is not None and _is_at(fd, copy[0]))   # open, so its inode is no other folder's
    finally:
        if fd is not None:
            os.close(fd)


def _force_rmtree(root):
    """Remove the tree ROOT whole. copytree keeps the source's modes, so the copy of a system app (Settings: 0555 directories) is
    read-only and a plain rmtree fails half way (MEASURED lab 4: PermissionError on every later `--device d2 up settings`, the
    staged copy left without its receipt, and one .stage-PID copy left per attempt). A refused unlink or rmdir makes only its own
    directory owner-writable and is retried, inside ROOT only. What another launch removes meanwhile is no error, but a ROOT that is
    not there is."""
    import stat
    root = Path(root).resolve()

    def onexc(fn, p, exc):
        if isinstance(exc, FileNotFoundError) and Path(p) != root:
            return
        parent = Path(os.path.dirname(p))
        if not (isinstance(exc, PermissionError) and fn in (os.unlink, os.rmdir) and parent.resolve().is_relative_to(root)):
            raise exc
        try:
            os.chmod(parent, stat.S_IMODE(os.lstat(parent).st_mode) | 0o700)
            fn(p)
        except FileNotFoundError:
            pass
    shutil.rmtree(root, onexc=onexc)


def rmtree_staged(path, *, private: bool = False):
    """lab 4 L4-0209: remove a staged app copy, and then what ended launches left unfinished beside it"""
    _force_rmtree(path)
    if not private:
        _sweep_unfinished()


# .stage-PID[-PIDFSINODE] while a copy is made, -old for a broken one on its way out; .prune-<bundle id>-<d12>-PID for one the cleanup took;
# .<bundle id>-live-<device>.next-PID while a live slot of `up --dev` is made, and that name or .old-PID for the copy it replaced (swap_slot). A
# bundle id may begin with any of these words.
_UNFINISHED = re.compile(r'\.stage-(?P<pid>\d+)(-(?P<ino>\d+))?(-old)?|\.prune-.+-[0-9a-f]{12}-\d+|\.(?P<slot>.+-live-.+)\.(?P<word>next|old)-(?P<maker>\d+)')


def _there(pid: int) -> bool:
    """whether there is a process of that number, whoever's"""
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def _still_run(left: Path, slot: Path, moved_out: bool, dirs: set[str]) -> bool:
    """Whether a phone may run from LEFT, which an edit that was killed left beside SLOT: the phone follows the folder, not its name. Each
    finished copy counts while a phone that is up has SLOT (DIRS), whatever build: its record names the last edit that came to its end, and
    the phone may be shown a later one. What was MOVED_OUT of a slot that is empty goes back there."""
    from frostline_appstage import one_at_a_time
    if os.path.realpath(slot) not in dirs or not (left / 'receipt.json').is_file():   # written last: without it, it never was in the slot
        return False
    if moved_out:
        with one_at_a_time(slot.parent), contextlib.suppress(OSError):   # refused when a copy is there
            os.rename(left, slot)
    return True


def _sweep_unfinished() -> int:
    """Remove the copies that launches which ended in the middle left behind (killed, a full disk, the machine stopped): .stage-PID-INO
    of one that was made, .prune-NAME of one that was removed, .SLOT.next-PID and .SLOT.old-PID of a live slot that was swapped. Whoever
    still works on one has it locked. A stager is also told by a pidfd and its pidfs inode, never by /proc (#2134 B'): one of a kit before
    the lock has only that. A slot's two names have the number alone, and stay while there is any process of it: such a kit locks neither, and
    a swap that fails puts the old one back. They also stay while a phone may run from them (_still_run), or nobody can say whether one does.
    What cannot be opened, locked or removed (another account's) stays, and is no error of this launch. Finished copies have other names.
    Answers how many went."""
    n, dirs = 0, None
    try:
        left = [(e.path, m) for e in os.scandir(APPS) if (m := _UNFINISHED.fullmatch(e.name))]
    except OSError:
        return 0
    for old, m in left:
        if m['pid'] and (int(m['pid']) == os.getpid() or m['ino'] and SS.runs(int(m['pid']), int(m['ino']))):
            continue
        try:
            if m['maker']:
                if _there(int(m['maker'])):
                    continue
                dirs = _session_app_dirs() if dirs is None else dirs   # asked with nothing locked
            fd = os.open(old, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _is_at(fd, old) and not (m['slot'] and _still_run(Path(old), APPS / m['slot'], m['word'] == 'old', dirs or set())):
                _force_rmtree(old)
                n += 1
        except OSError:   # BlockingIOError: somebody works on it
            pass
        finally:
            os.close(fd)
    return n


def live_slot(bid):
    """lab 4 L4-0140: this device's stable live slot for one bundle id (APPS/<bid>-live-<device>): the edit loop's staged copy.
    Its path stays the same across `up --dev` and every `relaunch --app`, so LaunchServices keeps its registration (the
    runner re-registers only when the slot's Info.plist set changes) and the order record keeps its app entries' paths."""
    return _slot_of(bid, DEVICE)


def _slot_of(bid: str, device: str | None) -> Path:
    return APPS / ('%s-live-%s' % (re.sub(r'[^0-9A-Za-z.-]', '_', bid), device or 'solo'))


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
            self.path.write_text(json.dumps(self.new))   # one that is cut short is no JSON, and counts as none
        except OSError:
            pass


def stage_live(path: str | Path):
    """the device's live slot with the app at PATH in it, held as stage_app's copy is: `gc` takes the slot of a device that is down"""
    for _ in range(3):
        with H.app_install_lock(CFG, shared=True) if H.is_registry_path(CFG, path) else contextlib.nullcontext():
            staged = _stage_live(path)
        _remove_replaced(staged[0])   # the device is down
        if _hold_copy(*staged[:2]):
            return staged
    raise Fail('busy', 'the copy of the app was taken away as often as it was made; nothing was started', next=ERR.Step(hint='type the same command again'))


def _stage_live(path):
    """lab 4 L4-0140: stage a .app into its live slot. Same receipt contract as stage_app (every entry with its sha256), but an
    entry whose path, sha256 and mode equal the slot's current one is hard-linked from it, so an executable-only edit copies one
    file. The new tree is built beside the slot and swapped in. The slot's previous tree is what a running device is still shown: the
    caller removes it (_remove_replaced) once the device is shown the new one. Returns (slot, receipt sha256, receipt, stats)."""
    import shutil, stat as st_
    from frostline_appstage import GENERIC_KIND, app_inventory, filed_tree, lock_folder, own_copy, swap_slot

    t0 = time.time()
    if H.OWN_COPY:
        d, receipt = own_copy(APPS, H.OWN_COPY, Fail)
        if d == live_slot(receipt['bundle_id']):   # a --dev device that starts again: its slot holds the build it ran
            return d, H.OWN_COPY[1], receipt, {'slot': str(d), 'entries': len(receipt['entries']), 'linked': 0, 'copied': 0, 'hash_s': 0.0,
                                               'reused': True, 'seconds': round(time.time() - t0, 3)}
        tree = d / 'expanded' / receipt['app_name']
    else:
        tree = filed_tree(path, H.FILED_BUILD, Fail)   # before the running app's slot is touched; the install lock is held until the end
    src = Path(path).resolve(strict=tree == Path(path))   # what the receipt names; the bytes are read from TREE
    if not tree.is_dir() or src.suffix != '.app':
        raise Fail('usage', '--app must name a .app directory: %s' % src)
    info = H.read_app_plist(tree) or {}
    bid, exe = info.get('CFBundleIdentifier'), info.get('CFBundleExecutable')
    if not bid or not exe or not (tree / exe).is_file():
        raise Fail('usage', 'Info.plist lacks CFBundleIdentifier/CFBundleExecutable or the executable is missing', bundle_id=bid, executable=exe)
    APPS.mkdir(parents=True, exist_ok=True)
    ids = _LiveIds(APPS / ('.%s.ids.json' % live_slot(bid).name))   # L4-0141 (was the whole verdict store: 0.35 s)
    entries = app_inventory(tree, ids, Fail)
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
    _remove_replaced(slot)   # what a launch of this number left
    nxt = APPS / ('.%s.next-%d' % (slot.name, os.getpid()))
    making = lock_folder(nxt, _force_rmtree)   # until it is the slot, so that _sweep_unfinished knows it from one a killed launch left
    try:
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
                shutil.copy2(tree / e['path'], q)
                os.chmod(q, e['mode'])
                stats['copied'] += 1
        for q, mode in reversed(dirs):
            os.chmod(q, mode)
        os.chmod(root, st_.S_IMODE(tree.stat().st_mode))
        for e in entries:   # as stage_app: the inventory is re-checked against the receipt before it is used (the runner verifies the bytes)
            q = root / e['path']
            assert st_.S_IMODE(q.lstat().st_mode) == e['mode'], e['path']
        (nxt / 'receipt.json').write_bytes(body)
        swap_slot(nxt, slot)
    except BaseException:
        if _is_at(making, nxt):   # else it is the slot by now, and NXT names what the phone runs from
            with contextlib.suppress(OSError):
                _force_rmtree(nxt)
        raise
    finally:
        fcntl.flock(making, fcntl.LOCK_UN)
        os.close(making)
    stats.update(reused=False, seconds=round(time.time() - t0, 3))
    return slot, digest, receipt, stats


def _remove_replaced(slot: Path) -> None:
    """remove the copy that _stage_live took out of SLOT in this process; what cannot go now is for _sweep_unfinished"""
    for word in ('next', 'old'):   # swap_slot: in one step, or by two renames
        with contextlib.suppress(OSError):
            _force_rmtree(APPS / ('.%s.%s-%d' % (slot.name, word, os.getpid())))


def _session_app_dirs():
    """staged app dirs used by a live session on any device (solo and d1..dN): the one its record names, and the device's live slot. A record
    names the slot only once an edit came to its end, and one that did not has shown the device the slot, too. A standby that no `up` has
    claimed had no edit: one is made after each down, under the name of the device that is down"""
    out = set()
    for _, x in _sessions_reserving():   # with the ones whose supervisor has not named itself yet
        app = x.get('app') or {}
        if app.get('dir'):
            out.add(os.path.realpath(app['dir']))   # the state folder can have two names
        if app.get('bundle_id') and not _free_standby(x):
            out.add(os.path.realpath(_slot_of(app['bundle_id'], x.get('device'))))
    return out


def _file_bytes(p: Path) -> int:
    n = 0
    for q in p.rglob('*'):
        try:
            if q.is_file() and not q.is_symlink():
                n += q.stat().st_size
        except OSError:
            pass
    return n


def _take_copy(d: Path, needed: Callable[[], bool]) -> int | None:
    """Remove the finished copy at D and answer the bytes that went. None when it stays: a launch was given it (_hold_copy), its device is
    between a down and its next up (appstore.HoldCopy), or NEEDED says that a session has it. NEEDED asks the core, whose answer can take
    longer than a launch waits for this lock. So it is asked with nothing locked, and a launch that was given the copy meanwhile is known by
    its mark, whether it still holds it or has ended."""
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)   # whoever was given it before has ended: its session is there to be asked for
        given = os.fstat(fd).st_mtime_ns
        fcntl.flock(fd, fcntl.LOCK_UN)
        if 0 < given - time.time_ns() <= _GIVEN_AHEAD or needed():
            return None
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def same(path: Path) -> bool:
            return _is_at(fd, path) and os.fstat(fd).st_mtime_ns == given

        if not same(d):
            return None
        # a live slot has no digest in its name: _UNFINISHED must know what is left when this process ends here
        name = d.name if re.fullmatch(r'.+-[0-9a-f]{12}', d.name) else d.name + '-' + '0' * 12
        tmp = APPS / ('.prune-%s-%d' % (name, os.getpid()))
        os.rename(d, tmp)
        if not same(tmp):   # between the two lines: swapped for another, or given to a launch that went on without the lock
            with contextlib.suppress(OSError):   # made again by now: then _sweep_unfinished takes this one
                os.rename(tmp, d)
            return None
        n = _file_bytes(tmp)
        _force_rmtree(tmp)
        return n
    except BlockingIOError:
        return None
    finally:
        os.close(fd)


def _copies_in_use() -> tuple[set[tuple[str, str]], set[str]]:
    """what `gc` leaves of the launches' copies: (folder, its receipt's sha256, '' for any) that a phone, a kept flow run, or a phone's last
    run when that is pinned needs, and the devices whose live slot stays: those that run, and those that ended a moment ago, as an edit goes
    from `down` to `up`"""
    import frostline_gc as GC
    copies, devices, pins = SS.run_copies(), set(), GC.pins(R)
    running = {key for key, _ in _sessions_reserving()}
    for key, s in stored_sessions().items():
        now = key in running or time.time() - _session_touched(s) < GC.MIN_AGE_H * 3600
        if now:
            devices.add(_session_device(key) or 'solo')
        if now or any(p and GC.is_pinned(p, pins) for p in (s.get('run'), s.get('app_run'))):
            copies.add((str((s.get('app') or {}).get('dir') or ''), ''))
    return {(os.path.realpath(d), sha) for d, sha in copies if d}, devices   # the state folder can have two names


def unused_app_copies(remove: set[str] | None = None) -> dict[str, Any]:
    """the launches' copies of apps that nothing needs any more, for `gc` (frostline_gc.app_copies). REMOVE: take those of these paths"""
    import frostline_gc as GC
    filed = {i['bundle_id'] for i in H.list_apps(CFG)}
    try:
        return GC.app_copies(APPS, H.apps_dir(CFG), filed, _copies_in_use, _take_copy, remove)
    except OSError as e:   # a core of an older kit has no `run-copies`: gc does the rest, as it did
        return dict(GC.NO_COPIES, error='left out, as this core did not say which of them a run still needs (%s)' % (e.strerror or str(e))[:120])


def prune_staged(bid=None, keep=2, also_keep=()):
    """lab 4 L4-0140 (contract §4c step 6): content-addressed staged copies (APPS/<bid>-<d12>) are never deleted, and each `up`
    of a new build adds one (build stream: 32 dirs, 205 MB after ~3 h). Keep the KEEP last given to a launch per bundle id and every dir a live
    session uses or a launch holds (locked). Live slots (APPS/<bid>-live-<device>) stay; those of a device that is down are for `gc`.
    What ended launches left unfinished goes too, whatever its app (_sweep_unfinished). Then the kept LaunchServices stores
    (PROT/lsd-store/app-<key>, ~9 MB each): drop those whose app path no longer exists, and keep the newest KEEP per app path. Returns counts; errors are counted, never raised."""
    import shutil
    used = _session_app_dirs() | {os.path.realpath(x) for x in also_keep}
    out = {'staged_removed': 0, 'lsd_removed': 0, 'bytes': 0, 'errors': 0}
    _sweep_unfinished()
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
    for _, ds in groups.items():
        for _, d in sorted(ds, reverse=True)[keep:]:
            here = os.path.realpath(d)
            if here in used:
                continue
            try:
                n = _take_copy(d, lambda here=here: here in _session_app_dirs())   # one that has let go since USED was read has a session by now
            except OSError:
                out['errors'] += 1
                continue
            if n is not None:
                out['staged_removed'] += 1
                out['bytes'] += n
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
                        n = _file_bytes(d)
                        shutil.rmtree(d)
                        out['lsd_removed'] += 1
                        out['bytes'] += n
                    except OSError:
                        out['errors'] += 1
    except (OSError, AttributeError, NameError):
        out['errors'] += 1
    return out


def _bg_processes(devices=(BG_DEVICE, LS_DEVICE)):
    """canon4.15: pids of the kit's own live starts (the shared-cache build on bgcache, a quiet start on bgls): the systemd app unit's processes (by cgroup)
    and every descendant of its supervisor. The unit's processes are read from cgroupfs (its cgroup.procs, every cgroup below
    it), which hidepid does not hide: its supervisor and launch client are not dumpable (#2134 B')."""
    out = set()
    for device in devices:
        s = SS.read(device)
        if s is None or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
            continue
        out |= set(_descendants(s.get('supervisor_pid')))
        if unit := launch_unit(s):
            out |= unit_pids(unit if unit.endswith('.service') else unit + '.service')   # the record names the bare unit; its cgroup is <unit>.service (4.38.38 check 4)
    return out


def unit_pids(unit, cgroup_root=Path('/sys/fs/cgroup')):
    """the processes of this account's systemd user unit UNIT and of every cgroup below it, from cgroupfs (hidepid does not hide
    a cgroup.procs line, #2134 B')"""
    import glob
    manager = cgroup_root / ('user.slice/user-%d.slice/user@%d.service' % (os.getuid(), os.getuid()))
    out = set()
    for top in [*manager.glob('*/' + glob.escape(unit)), *manager.glob('app.slice/app-frostline.slice/' + glob.escape(unit))]:   # launch.py DEVICE_SLICE
        for here, _dirs, _files in os.walk(top):
            with contextlib.suppress(OSError, ValueError):
                out.update(int(x) for x in Path(here, 'cgroup.procs').read_text().split())
    return out


def _bg_unit():
    """canon4.15: the live background build's systemd app unit, or None"""
    try:
        s = SS.read(BG_DEVICE)
        if s is None or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
            return None
        return launch_unit(s)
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
    s = SS.read(BG_DEVICE)
    if s is None or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return None
    # lab 4 t95: the cache build's own launch (session bgcache-*, record 'building') is not a recording, also before its
    # generation has a staging directory: stopping it there ended the installer's build at the user's first `add` (MEASURED
    # on 3 fresh 4-vCPU VMs: 'stop requested' 4 s in, then every lazy retry stopped the same way; no cache 31 min later)
    if str(s.get('id') or '').startswith('bgcache-') and _bg_record().get('state') == 'building':
        return None
    t = time.time()
    try:   # the kit's own stop of its own device inside someone's launch: named for no one, so the core does not decide it as theirs
        p = subprocess.run(via_front([sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', BG_DEVICE],
                                     ['down', '--json', '--session', str(s.get('id')), '--why', 'a foreground up ends the background order recording']),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, env=_cache_worker_env())   # down-by-session: only the recording it read
        rc = p.returncode
    except (OSError, subprocess.TimeoutExpired):
        rc = None
    return {'session': s.get('id'), 'rc': rc, 'seconds': round(time.time() - t, 1)}


def _bg_freeze(preempt: str | None = None):
    """canon4.15: pause the background shared-cache build while a foreground launch boots (same CPUs and disk).
    canon4.16: a build already paused (held) stays paused; the record notes this launch. PREEMPT: this up's session id, when the
    core's `_admit` answered preempt: the pause lasts its device's life (frostline_bgbuild.preempt_hold)."""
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
    rec.update(t=time.time(), pid=os.getpid(), ino=SS.pidfs_inode(os.getpid()), launching=True)   # by pidfd: hidepid hides a step's /proc
    _bg_frozen_write(_bb().preempt_hold(rec, preempt, DEVICE or '') if preempt else rec)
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
    return any(k != BG_DEVICE and supervisor_alive(s) for k, s in stored_sessions(True).items())


def _bg_fg_booting():
    """canon4.37.9 (setup 4c): True while a foreground session (solo, or a device other than the two internal ones) is before its
    first screen: its record is written, it is not ready yet, and its supervisor is alive (or not started yet and under 10 min old)"""
    now = time.time()
    for k, s in stored_sessions(True).items():
        if k in (BG_DEVICE, 'bgls') or s.get('state') in ('ready', 'stopping'):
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
    pids = _bg_processes((BG_DEVICE,))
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
    if not rec or _bb().preempt_live(rec, _preempt_alive):   # onboarding-3: paused for a device's life (released by the build's watchdog)
        return
    end = _bg_hold_end(rec)
    if not _bg_generating() or end <= time.time():
        _bg_thaw()
        return
    rec.update(launching=False, hold_until=end)
    _bg_frozen_write(rec)


def _preempt_alive(sid: str, device: str) -> bool:   # onboarding-3: session SID still runs on DEVICE ('' solo), not as a free standby (the host's)
    s = SS.read(SS.key(device or None)) or {}
    return s.get('id') == sid and s.get('state') not in ('ended', 'failed') and not _free_standby(s) and supervisor_alive(s)


def _bg_preempt_stop(held: dict[str, str], why: str = 'a first up fits only without it') -> None:   # onboarding-3: paused past PREEMPT_MAX_S, or a first up that fits only without it: the build stops (no try), queued for HELD's down
    b, s = _bg_record(), SS.read(BG_DEVICE) or {}
    _bg_want_write(b.get('app') or '', b.get('variant') or '', why, held)
    _bg_thaw()
    if s.get('id'):
        subprocess.run(via_front([sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', BG_DEVICE], ['down', '--json', '--session', s['id'],
                       '--why', 'a device held the paused build too long']), stdin=subprocess.DEVNULL, capture_output=True, timeout=120, env=_cache_worker_env())


def _bg_release_if_due():
    """canon4.16 (replaces canon4.15's stale-only thaw): resume the build when no launch is booting (the launching CLI is gone or
    180 s passed) and: it is outside its generation, or its frozen time is used up, or the hold ended with no foreground session."""
    rec = _bg_frozen_rec()
    if not rec:
        return
    now = time.time()
    booting = rec.get('launching') and now - rec.get('t', 0) < 180 and SS.runs(rec.get('pid'), rec.get('ino'))
    if booting:
        return
    if held := _bb().preempt_live(rec, _preempt_alive):   # onboarding-3: a device holds it until its down, within PREEMPT_MAX_S
        return None if not _bb().preempt_over(rec, _bg_record().get('frozen_s') or 0, now) else _bg_preempt_stop(held, f'paused by a device past {_bb().PREEMPT_MAX_S} s')
    if not _bg_generating() or now >= _bg_hold_end(rec) or (now >= rec.get('hold_until', 0) and not _bg_fg_live()):
        _bg_thaw()


# up to 0.3.0 an app that ended once got the optional services at every later start, by a row in one of these; nothing reads them now
SERVICES_LEARNED_OLD = ('services-learned.json', 'services-learned-2.json')


def auto_gc(budget_s=20.0, force=False, join: bool = False):
    """Bounded retention of run and launch records (frostline_gc.auto): leftover view spills, records past 24 h beyond the newest 20, and
    the oldest records past 4 GiB, and the saved data of ended agent sessions and proofs. At most once in 10 minutes, never on a caller's path: a
    detached job the core starts when one is due after a launch or a stop, and no phone starts beside it (`_cache-kick --retention`, ports.JobRetention); in a
    launch's preflight only when the state disk is below its floor. JOIN: such a caller waits for a pass that runs already, within its budget. Never raises.
    Soak lab 6: 207 launches held 10.4 GiB of records in two hours, and the daily timer only removes records older than 7 days."""
    try:
        for old in SERVICES_LEARNED_OLD:   # one that cannot go holds no pass back
            with contextlib.suppress(OSError):
                (AGENT_ROOT / old).unlink()
        import frostline_gc as GC
        try:
            pins = GC.pins(R)
        except GC.PinsUnreadable as e:
            GC.put_off(R, str(e))
            return {'ran': False, 'error': str(e)}
        sessions = stored_sessions()
        protected, live, devices = GC.held_records(sessions), [], set()   # as `frostline gc` reads them
        for k, s in sessions.items():
            alive = s.get('state') not in ('ended', 'failed') and supervisor_alive(s)
            if alive:
                live += [s.get('run'), s.get('app_run')]
            if alive or GC.keeps_data(k, s, pins):
                devices.add(k.rsplit('@', 1)[-1])   # as a saved-data key names it
        return GC.auto(R, RUNS, GC.launch_roots(R), protected, live, pins, budget_s=budget_s, force=force, appdata_root=APP_DATA, live_devices=devices,
                       icon_sets=CFG.protected / 'icon-sets', join=join)
    except Exception as e:   # noqa: BLE001 - retention never fails a launch or a session end
        return {'ran': False, 'error': repr(e)[:200]}


def _state_free_gb():
    avail = os.statvfs(R if R.exists() else '/')   # canon4.11 H13: the state file system, FC.min_free_gb()
    return avail.f_bavail * avail.f_frsize / 1e9


def _way_out(free_gb: float, need: float) -> tuple[str, 'ERR.Step']:
    """what of Frostline's can go on a full disk, and the command that does it (frostline_gc.way_out)"""
    import frostline_gc as GC
    try:
        return GC.way_out(INSTALLED, free_gb, need, RUNS, GC.launch_roots(R), GC.held_records(stored_sessions()), GC.pins(R))
    except GC.PinsUnreadable as e:
        return f'{e}.', ERR.Step(hint=e.words)
    except Exception:   # noqa: BLE001 - the refusal itself never fails
        return 'Launches need free space for their working copy.', NEXT_BY_KIND['disk']


def preflight():
    free_gb = _state_free_gb()
    need = FC.min_free_gb(CFG)
    if free_gb < need:   # a box at its floor gets its old records back before the launch is refused: only then in process
        auto_gc(budget_s=5.0, join=True)
        free_gb = _state_free_gb()   # whoever cleared it
    if free_gb < need or (not INSTALLED and os.statvfs('/').f_bavail * os.statvfs('/').f_frsize / 1e9 < 50):
        why, way = _way_out(free_gb, need)
        raise Fail('disk', f'{R} has {free_gb:.1f} GB free; a launch asks to find {need:g} GB free', why=why, next=way)
    # lab 4 L4-0097: a device shares the host with other devices by design; the solo path still refuses any live launch,
    # and the host LAUNCH.lock (shared by devices, exclusive for the solo session) keeps solo runs alone
    bg = _bg_processes() if not DEVICE else set()   # canon4.15: the background shared-cache build shares the host by design
    for name in (() if DEVICE else (b'mldr', b'DisplayHost')):
        for p in os.listdir('/proc'):
            if p.isdigit() and int(p) not in bg:
                try:
                    if open('/proc/%s/comm' % p, 'rb').read().strip() == name and os.stat('/proc/%s' % p).st_uid == os.getuid() and (DEVICE or int(p) not in _bg_processes()):   # own processes only; a starting build forks new ones
                        busy_another_launch(name.decode(), p)   # L4-0247 (was: 'another launch is live (mldr pid N)')
                except OSError:
                    pass
    return free_gb


def selftest_checks():
    """canon4.10: kit + setup outputs + systemd --user + CPU set + disk, without launching (install.sh step 9). `frostline doctor`
    adds these to its machine check: (checks by name, warnings)."""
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
        need = FC.min_free_gb(CFG) if INSTALLED else 20   # the floor a launch is refused at (1 GB on a runtime image host, SETUP.md)
        return {'ok': free >= need, 'free_gb': round(free, 1), 'path': str(R), 'need_gb': need, 'detail': f'{free:.1f} GB free; launches refuse below {need:g} GB'}

    import shutil
    def resources():   # canon4.11 H13: what this box gives a launch (CPUs, memory backstop, disk)
        r = FC.resources(CFG)
        return dict(r, ok=r['state_free_gb'] is None or r['state_free_gb'] >= r['min_free_gb'])

    def indium_metal():   # lab 3 0249; first-run-metal 12-14: launch.py's metal_host, the very check `up` refuses a Metal app by
        lib = CANON.parent / 'derive/additions/files/resources/usr/lib'
        if not (lib / 'libFrostlineIndiumMetal.dylib').is_file() or not (lib / 'frostline-vulkan/libvulkan_lvp.so').is_file():
            return {'ok': True, 'provisioned': False, 'detail': 'variant indiummetal is not in this kit'}
        h = _launch_module().metal_host(lib, CANON.parent / 'frostline/runtime/indium-metal/msl', CANON.parent)
        return {'ok': True, 'provisioned': True, 'usable': not h['detail'], 'missing': h['detail'], 'missing_packages': h['missing'],
                'msl_source_compilation': h['msl'] or {'usable': False, 'detail': 'flmslc is not in this kit'}}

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
    warnings = []
    im = checks.get('indium_metal') or {}
    if im.get('provisioned') and not im.get('usable'):   # lab 4 L4-0197 (dogfood 4.34); first-run-metal 12-14: up refuses them
        warnings = [{'check': 'indium_metal', 'detail': '; '.join(im.get('missing') or []), 'next': _packages_next(im.get('missing_packages')),
                     'message': 'Metal is not usable here: `frostline up` refuses apps that draw with Metal (Flutter, Skia canvases, maps, games) until it is'}]
    return checks, warnings


def _packages_next(names: 'Sequence[str] | None') -> 'ERR.Step':
    """the way on when the host lacks what Metal needs: its packages, or the check that says what is missing"""
    return ERR.Step('apt', 'install', *names, program='sudo') if names else ERR.Step('doctor', hint='its row indium_metal says what is missing')


READAHEAD_TOOL = Path(CLI_FILE).resolve().parent / 'readahead.py'
READAHEAD_RECORD = 'record'   # the readahead tool's own verb, not frostline's


def readahead_dir():
    """lab 4 L4-0051: page working-set records (protected state root); None disables record and replay (install.sh SINGLE_USE)"""
    if os.environ.get('FROSTLINE_READAHEAD', 'on') == 'off' or FC._etc('readahead') == 'off':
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
    """lab 4 L4-0081: the first-touch order record is keyed to the app and the launch variant (it selects the core and the
    compose paths). The middle slot named a lab file no kit carries; it stays 'none', so the keys kits wrote stay the same."""
    rt = 'none'
    # lab 2 t175: the device profile only changes which services start early, not which of the app's pages are read; nor does whose localhost it has
    variant = '+'.join(t for t in (variant or '').split('+') if t not in ('', 'lean', 'ownlocalhost', 'machinelocalhost'))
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
        # The background pass names the path itself (one launch, one name): it can kill this `up` before a record names the tracer.
        given = os.environ.get('FROSTLINE_READAHEAD_TRACE_STOP') if not fg else None
        stop = Path(given) if given else ra / ('.trace-%d-%s.stop' % (os.getpid(), os.urandom(6).hex()))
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
    gen = _order_gen_last(ra, getattr(a, 'variant', None))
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


def _order_stale() -> list[dict[str, Any]]:
    """the queue for who only looks (`status`, `wait`, a `down`): it is replaced whole, so this takes no lock and makes no file"""
    ra = readahead_dir()
    try:
        items = json.loads((ra / '.stale.json').read_text()) if ra is not None else []
    except (OSError, ValueError):
        return []
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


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
        # A launch on another runtime queues none: the recording starts the app on the default one, which it may not run on.
        if app and not base.exists() and _is_added_app(app) and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off' and not _runs_elsewhere(variant):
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
    (REORDER_QUIET_S without a foreground session), which back-to-back cold launches never give it (lab 3 v48: 5 launches, never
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


def _runs_elsewhere(variant: str | None) -> bool:
    """VARIANT starts a phone on another iOS than the default one (`up --runtime`): what Frostline starts by itself runs on the default"""
    return any(w.startswith('runtime.') for w in (variant or '').split('+'))


def _too_new_here(app: str | Path) -> str | None:
    """the iOS that APP needs when the default one is older, else None: an `up --runtime` of a later iOS filed it, and no start of
    Frostline's own (they are all on the default) can load it"""
    import plistlib
    try:
        info = plistlib.loads((Path(app) / 'Info.plist').read_bytes())
        here = json.loads((R / 'machine.json').read_text())['generation']['runtime_version']
        needs = str(info.get('MinimumOSVersion') or '0')
        newer, than = (([int(x) for x in v.split('.')] + [0, 0])[:3] for v in (needs, here))   # a part that is left out is a zero
    except (OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException):
        return None   # nothing to compare: the start itself says what is wrong
    return needs if newer > than else None


def _is_added_app(app):
    """lab 4 L4-0136: APP is a build `add` copied into STATE/apps (not a caller's path, which may be temporary)"""
    try:
        top = H.apps_dir(CFG).resolve()   # L4-0224: or a caller's namespace folder, apps/<caller>/
        return Path(app).resolve().parent == top or Path(app).resolve().parent.parent == top
    except OSError:
        return False


ORDER_RECENT_S = float(os.environ.get('FROSTLINE_ORDER_RECENT_DAYS', 7)) * 86400   # w2-prewarm-order: see _order_launches


def _order_launches(app=None):
    """w2-prewarm-order: the launch log (readahead/.launched.json); with APP, note its launch now. {app: last launch} of the last
    FROSTLINE_ORDER_RECENT_DAYS days, or None with no log yet (that pass records every app, as before). Launches before the log are
    unknown: such an app's first launch replays its stale record and queues it, so the pass after that `down` records it.
    MEASURED team box 12-06/07: each kit update (3 in 24 h; the generation key names the kit's host libraries) made the pass after
    the build record every app of every member again, shared ones never opened and idle members' (137 and 28 order
    launches in 24 h). An unlaunched app gains nothing from a record; its next launch queues it stale (_order_check)."""
    now, seen = round(time.time()), {}

    def put(m):
        seen.update(m)
        apps = {k: v for k, v in (m['apps'] if isinstance(m.get('apps'), dict) else {}).items() if isinstance(v, (int, float)) and now - v < ORDER_RECENT_S}
        return {'since': m.get('since') or now, 'apps': dict(apps, **({str(Path(app).resolve()): now} if app else {}))}
    try:
        new = _ra_json_edit('.launched', put, dict)
    except OSError:   # an unreadable log is no log: the pass records every app; a launch is never held up by it
        return None
    return new.get('apps') if seen.get('since') else None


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
VARIANT_MISS_MAX = 0.03
VARIANT_UNMAPPED_MAX = 0.75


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
    import frostline_runs as RUNS   # w2-prewarm-order: a caller's launch (one recording itself too), not the kit's own ones
    if ra is not None and INSTALLED and getattr(a, 'app', None) and os.environ.get('FROSTLINE_READAHEAD_TRACE') != '1' and not RUNS.is_internal(Path(str(s.get('run') or '')).name) \
            and not _runs_elsewhere(getattr(a, 'variant', None)):   # the pass that reads this log starts its apps on the default iOS
        _order_launches(a.app)
    if ra is None or not INSTALLED or os.environ.get('FROSTLINE_READAHEAD_TRACE') == '1' or s.get('readahead_trace_stop'):
        return None
    if os.environ.get('FROSTLINE_ORDER_CHECK', 'async') == 'sync':
        return _order_check(s, a)
    res = Path(s['run']) / 'order-check.json'
    env = G.worker_env('order-check', dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable'))
    if DEVICE:
        env['FROSTLINE_DEVICE'] = DEVICE
    with open(res, 'wb') as out:
        p = subprocess.Popen([sys.executable, '-B', str(Path(CLI_FILE).resolve()), '_order-check', '--sid', s['id'],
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
    """the names `--device auto` tries: d1..d16, never a private device's, which nobody is handed without its key"""
    return [name for n in range(1, DEVICE_MAX + 1) if not _has_word(name := 'd%d' % n)]


def _another_device_text():
    """the busy messages' "start another" hint"""
    return 'a free device with `--device auto`'


def _lock_device(name):
    """lab 4 L4-0097: the device's own LAUNCH.lock (exclusive, non-blocking): fd or None"""
    set_device(name)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(LAUNCH_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def stored_sessions(live=False):
    """lab 4 L4-0097: every stored session record by device key (SS.SOLO for the solo session); LIVE: no ended or failed one"""
    return SS.list_all(live)


def live_sessions():
    return [(k, s) for k, s in stored_sessions(True).items() if supervisor_alive(s)]


def _session_touched(s):
    """when a record last changed (what its file's mtime said): its newest stamp"""
    return max((s.get(k) for k in ('t_up', 'supervisor_t', 'ended') if isinstance(s.get(k), (int, float))), default=0)


# lab 4 L4-0247: busy refusals say what is running, whose it is, since when, and what to do (they used to name lock files and
# pids: "a solo launch holds LAUNCH.lock (devices wait for it to end)", "another launch is live (mldr pid N)"). Exit code 4 and
# error "busy" are unchanged; `holders` and `next` are added to the JSON.
def _clock(t):   # #3073: a time on another day names the day (a 24 h bound read as an end in a minute)
    return time.strftime('%H:%M' if time.localtime(t)[:3] == time.localtime()[:3] else '%a %H:%M', time.localtime(t)) if t else None


def _session_device(key):
    """the device a session key belongs to (None for the solo session)"""
    return None if key == SS.SOLO else key


def _session_dir(key):
    """the folder a session key's device lives in (AGENT_ROOT for the solo session)"""
    return AGENT_ROOT if key == SS.SOLO else AGENT_ROOT / 'devices' / key


PRIVATE_DEVICE = 'a private device'


def _has_word(device: str) -> bool:
    """whether DEVICE is a private one (`up --private`): the core keeps a word for it (canon/go/private). One that cannot be looked for counts"""
    try:
        os.lstat(R / 'private' / 'devices' / f'{device}.json')
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def _reaches(device: str | None) -> bool:
    """whether a command that the core did not see reaches DEVICE: an ordinary one, or one whose key it holds"""
    import frostline_runs as FRU
    return not device or not _has_word(device) or FRU.opens(R, device)


def _shut_name(name: str) -> bool:
    """whether NAME, a word of an answer or a part of a path, is a private device's that a command the core did not see does not reach"""
    return bool(re.fullmatch(DEVICE_RE, name)) and not _reaches(name)


# The front hands every command that the core does not serve to this process (cmd/frostline: CoreRoute is not "public"), so nobody has asked for the
# key of a private device yet. It is asked here (_ask_key), of each of them but these, which say why. The core's own table is keyFree (service/custody.go).
KEY_FREE = {
    'run': 'show and list ask for each run (frostline_runs.hidden_runs); a script asks the core',
    'gc': 'counts and removes what private devices left as any other does, and names none of them',
    'artifacts': 'what scripts published, no device',
    'help': 'no device', 'mcp': 'the front serves it, and its calls ask the core', 'token': 'the front serves it, no device',
    'setup': 'the runtime, no device', 'update': 'the kit, no device', '_shot': "the first screen of an app's own warm-up, no device",
    '_cache-build': "the runtime's own files, on a device of its own", '_cache-kick': "the runtime's own files", '_warm-wait': "the runtime's own files",
    '_views-gc': "the kits' own files", '_ls-prep': "the runtime's own files, on a device of its own",
    '_supervise': 'the start it belongs to was let through; it answers nobody',
    **dict.fromkeys(NAMES.CORE_STEPS, "the core's own steps: nobody can type them, and the core has asked"),
}


def _ask_key(argv: Sequence[str]) -> None:
    """end this command when it names a private device (--device, FROSTLINE_DEVICE) and does not hold its key"""
    verb = verb_path(argv)
    if CORE_STEP or GATED or verb in KEY_FREE or _reaches(DEVICE):   # GATED: a child of a command that was let through
        return
    if verb in json.loads(Path(__file__).with_name('core-dispatch.json').read_text(encoding='utf-8'))['verbs']:
        return   # the core asked before it handed this here
    no = {'ok': False, 'cmd': verb or 'overview', 'error': 'permission', 'refused_by': 'private',
          'message': f'device {DEVICE} is private: only a call with its key reaches it',
          'next': ERR.Step(hint="put FROSTLINE_DEVICE_KEY=FILE before the command, FILE being the key's file it was started with; without the key "
                                f'only its saved data can be thrown away, with `state clear --all --private` on device {DEVICE}')}   # Go's shutDevice
    if verb == '_forward-agent':   # its answers are frames, and so is this one: whoever started it reads the reason there
        import frostline_forward as FWD
        FWD.Mux(sys.stdin.buffer, sys.stdout.buffer).send(FWD.BYE, 0, ERR.settled(no))
    else:
        emit(no)
    sys.exit(EXIT['permission'])


def _private(device: str | None) -> bool:
    """whether DEVICE is a private one and not this command's own. The core alone decides who reaches one (service/custody.go);
    here a message or a record that somebody else reads does not name it."""
    return bool(device) and device != DEVICE and _has_word(device)


def _said(device: str | None) -> str | None:
    """a device as another device's message may name it"""
    return PRIVATE_DEVICE if _private(device) else device


def _holder(key, x):
    """one live session for a busy message: device (None = solo), app, state, started, minutes up and ends by; KEY: a stored key or device.
    A private device is counted and says until when it runs, never its name or its app."""
    key, t = SS.key(key), x.get('t_up')
    hidden = _private(_session_device(key))
    row = {'device': _said(_session_device(key)), **({'started_by': x['started_by']} if x.get('started_by') and not hidden else {}),
           'app': 'an app' if hidden else Path((x.get('app') or {}).get('app_name') or 'an app').stem,
           **({'private': True} if hidden else {}),
           'state': x.get('state'), 'started': _clock(t), 'minutes_up': round((time.time() - t) / 60) if t else None,
           'ends_by': _clock(x.get('bound_end') or (t + x['app_seconds'] if t and x.get('app_seconds') else None))}
    if isinstance(x.get('exec_host'), dict) and (left := exec_idle_left(x, _session_dir(key))) is not None:   # #3073: its idle end
        row['ends_by'] = _clock(min(x.get('bound_end') or float('inf'), time.time() + max(left, 0)))
    return row


def _holder_text(h):
    """'Settings (started 14:02, 12 min ago, ends by 14:25)'"""
    bits = []
    if h.get('started'):
        bits.append('started %s, %s min ago' % (h['started'], h['minutes_up']))
    if h.get('ends_by'):
        bits.append('ends by %s' % h['ends_by'])
    where = '' if h.get('device') is None else 'on %s ' % h['device']
    return '%s%s%s' % (where, h['app'], ' (%s)' % ', '.join(bits) if bits else '')


def _run_text(cmd):
    return 'run `%s`' % cmd


def _down_cmd(h):
    return _next_down(h).said()['next']


def _next_down(h):
    """the end of session H, which need not be on the device of this call"""
    if h.get('device') is None:
        return ERR.Step(*(('--solo',) if DEVICE else ()), 'down')
    if h.get('private'):   # its name is not said
        return ERR.Step('device', 'list', '--private')
    return ERR.Step('--device', h['device'], 'down')


TYPED_UP: list[str] = []   # what was typed after `frostline`, for an up that the core handed over (lifecycle._launch_args): argv says `_runtime up` there


def _same_up_on_device(words: 'Sequence[str] | None' = None, device: str | None = 'auto', hint: str = '') -> 'ERR.Step':
    """this command again, on a free device or the one named (words: what was typed after `up`, when this process runs it for the core). Without
    the command where the app was given arguments: one may be a password, and an answer does not repeat those (Go's lifecycle.upInLine)"""
    typed = (TYPED_UP or sys.argv[1:]) if words is None else ['up', *words]
    if any(str(w).split('=', 1)[0] == '--app-arg' for w in (typed[:typed.index('--')] if '--' in typed else typed)):
        return ERR.Step(hint='; '.join(filter(None, ('type the same line again' + (f' with --device {device}' if device else ''), hint))))
    end = typed.index('--') if '--' in typed else 0   # the core hands the app over behind it, where a `--json` put at the line's end would be an app too
    if end and typed[0][:1] != '-' and not any(x[:1] == '-' for x in typed[end + 1:]):
        typed = [typed[0], *typed[end + 1:], *typed[1:end]]
    return ERR.Step(*(('--device', device) if device else ()), *typed, hint=hint)


QUEUE_MAX_S = 1800   # the longest `up --queue S`
QUEUE_BARE_S = 600   # a bare --queue


def _same_up_in_line(holders: list[dict]) -> 'ERR.Step':
    """this command again, waiting in line until the phones that hold the machine have ended by themselves (as long as --queue goes);
    words alone where the command may hold a password"""
    typed = _same_up_on_device(device=DEVICE)
    if not typed.commands:
        return ERR.Step(hint='type the same line again, with --queue at its end: it waits in line and starts by itself')
    ends = max((x.get('bound_end') or (x.get('t_up') or 0) + (x.get('app_seconds') or 0) for x in holders), default=0)
    seconds = min(QUEUE_MAX_S, max(QUEUE_BARE_S, math.ceil((ends - time.time()) / 60 + 1) * 60))
    words = typed.commands[0][1:]
    end = words.index('--') if '--' in words else len(words)
    asked = next((i for i, x in enumerate(words[:end]) if x == '--queue' or x.startswith('--queue=')), None)
    if asked is not None:   # it waited already: the new time takes the place of the old one
        after = asked + 1 + (words[asked] == '--queue' and asked + 1 < end and words[asked + 1].isdigit())
        words, end = words[:asked] + words[after:], end - (after - asked)
    return ERR.Step(*words[:end], '--queue', seconds, *words[end:])


def _machine_busy(message: str, why: str, holders: list[tuple[str, dict]], beside: 'ERR.Step | None' = None) -> Fail:
    """the refusal of an `up` that phones keep out of the machine. It says `waits_for`: the core's `up --queue` waits for their end and asks
    again. The next step waits for them, or starts BESIDE them; it never ends one, which may be somebody else's work."""
    step = _same_up_in_line([x for _, x in holders])
    if beside:
        step = ERR.Step(ways=[beside, step]) if step.commands else ERR.Step(
            hint='type the same line again with --device auto, or with --queue at its end: then it waits in line and starts by itself')
    return Fail('busy', message, holders=[_holder(p, x) for p, x in holders], why=why, waits_for='machine', next=step)


def _proc_launch(pid):
    """(session key, session) whose launch a stray mldr/DisplayHost belongs to (its __mldr_vchroot names the session's prefix),
    else (None, None)"""
    try:
        with open('/proc/%s/environ' % pid, 'rb') as fh:
            env = fh.read().split(b'\0')
    except OSError:
        return None, None
    roots = {e[len(b'__mldr_vchroot='):].decode(errors='replace') for e in env if e.startswith(b'__mldr_vchroot=')}
    for key, x in stored_sessions().items():
        if x.get('prefix') and x['prefix'] in roots:
            return key, x
    return None, None


def auto_slot(a):
    """lab 4 L4-0097: `--device auto` takes the first free d1..dN: its LAUNCH.lock fd (in a._locks), a dead session cleared. Every
    slot live (root 12-13): the oldest free pool standby among them gives its slot back first (the pool's own discard, bounded)"""
    names, stuck = _auto_names(), {}

    def take(name):
        if (fd := _lock_device(name)) is not None:
            a._locks.append(fd)
            s = read_session()
            if not (s and s.get('state') not in ('ended', 'failed') and supervisor_alive(s)):
                try:   # a slot that cannot be cleaned does not stop the others
                    return clear_dead_session(s) or fd
                except Fail as e:
                    if e.kind != 'cleanup-failed':
                        raise
                    stuck[name] = e.message
            os.close(a._locks.pop())

    if (fd := next((fd for n in names if (fd := take(n)) is not None), None)) is not None:
        return fd
    if stuck:
        raise Fail('cleanup-failed', 'No device could be started. ' + '; '.join('%s: %s' % (n, stuck.get(n, 'in use')) for n in names),
                   next=_next_down({'device': next(iter(stuck)), 'owner': None}))
    live = [(p, x) for p, x in live_sessions() if _session_device(p) not in (None, BG_DEVICE, LS_DEVICE)]
    if pool := sorted((x.get('t_up') or 0, d, x) for p, x in live if (d := _session_device(p)) in names and _free_standby(x) and x['standby'].get('pool')):
        set_device(pool[0][1])
        _pool_discard(pool[0][2], 'every device slot is in use', timeout=20.0)
        if (fd := take(pool[0][1])) is not None:
            return fd
    raise Fail('busy', 'All %d devices are in use. End one you no longer need (`frostline --device dN down`), then try again.' % DEVICE_MAX,
               holders=[dict(_holder(p, x), **({'pool': True} if _free_standby(x) else {})) for p, x in live],   # lab 3 v198 (P3)
               next=ERR.Step('device', 'list', hint='it says who holds which device: end one that you no longer need'))


def _free_standby(x):   # lab 3 v197: an unclaimed standby (a pool one is the host's: it yields to a real up)
    return bool(x.get('standby')) and not (x['standby'] or {}).get('claimed_at')


def busy_if_devices(evict=False):
    """L4-0247: a solo launch refused because device sessions are live: list them and point at --device auto. EVICT (root 12-13: a
    solo up before the host lock): when only free pool standbys are up they yield first (their own supervisors end them, bounded)"""
    if evict:
        devs = [x for p, x in live_sessions() if _session_device(p) not in (None, BG_DEVICE, LS_DEVICE)]
        if not devs or not all(_free_standby(x) and x['standby'].get('pool') for x in devs):
            return   # none, or a real device: the host lock and preflight refuse as before
        _pool_evict_for_capacity('a solo launch needs the whole box')
    held = [(p, x) for p, x in live_sessions() if _session_device(p) not in (None, BG_DEVICE, LS_DEVICE)]
    devs = [_holder(p, x) for p, x in held]
    if devs:
        listed = '; '.join(_holder_text(h) for h in devs[:4]) + ('; and %d more' % (len(devs) - 4) if len(devs) > 4 else '')
        raise _machine_busy('%d device session%s %s running on this box: %s. A solo launch needs the whole box, so it waits for '
                            'them to end. Start yours on a device beside them instead (`--device auto`).' % (
                                len(devs), '' if len(devs) == 1 else 's', 'is' if len(devs) == 1 else 'are', listed),
                            'Devices share the box; a solo launch runs alone.', held, beside=_same_up_on_device())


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
                       h['device'] if h.get('private') else 'device ' + h['device'] if h['device'] else 'the solo session',
                       'whose name is not said' if h.get('private') else x.get('id'), name, 'is', pid, _run_text(cmd)),
                   holders=[h], pid=int(pid), why='Its processes outlived the session; down reaps them.', next=_next_down(h))
    raise Fail('busy', 'Another launch is running on this box that this Frostline does not know about (%s pid %s%s%s). It may '
               'belong to another install or to lab work. See what it is with `ps -o pid,user,lstart,args -p %s`; when it has '
               'ended, try again.' % (name, pid, ', user ' + user if user else '', ', since ' + since if since else '', pid),
               pid=int(pid), user=user, why='A solo launch runs alone on the box.', next=ERR.Step('-o', 'pid,user,lstart,args', '-p', pid, program='ps'))


OWN_FIRST_START = re.compile(r'prewarm-(\d{8}T\d{6}-[0-9a-f]{6}|order(-again)?-[0-9a-f]{8}-\d{1,12})')   # cmd_prewarm's names, as install.sh's KIT_JOBS has them


def own_first_start() -> dict | None:
    """The kit's own first start (setup's prewarm or its order recording, on the whole box), when nothing else holds the box: it ends
    by itself within minutes, so an `up` waits for it, and nobody is told to end it."""
    solo = [x for p, x in live_sessions() if _session_device(p) is None]
    return solo[0] if solo and all(OWN_FIRST_START.fullmatch(str(x.get('id'))) for x in solo) else None


def busy_solo_holds_box():
    """L4-0247: a device `up` while the solo session holds the box (the host LAUNCH.lock exclusive)"""
    if own := own_first_start():
        ago = max(0, int(time.time() - float(own.get('t_up') or time.time())))
        raise _machine_busy(f'Frostline is updating: its own first start of the new kit has run for {ago} s and is not done yet. Nothing is wrong and '
                            'there is nothing to end; it ends by itself. Try again in a minute.', 'The first start of a new kit runs alone on the machine.', [(None, own)])
    solo = [(p, x) for p, x in live_sessions() if _session_device(p) is None]
    if solo:
        raise _machine_busy('A solo session of %s is using the whole box; devices can start once it ends.' % _holder_text(_holder(*solo[0])),
                            'A solo session runs alone; devices share the box only with each other.', solo[:1])
    raise _machine_busy('A solo launch is starting or stopping and is using the whole box; devices can start once it ends.',
                        'A solo session runs alone on the box.', [])


def host_cpus():
    """lab 4 L4-0099: the CPUs a launch on this host may use (the runner's rule: this cgroup's cpuset.cpus.effective, else
    every online CPU)"""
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
                cpus = _cpu_set(f.read_text().strip())
            d = d.parent
    except (OSError, StopIteration, ValueError):
        cpus = None
    if not cpus:
        try:
            cpus = _cpu_set(Path('/sys/devices/system/cpu/online').read_text().strip())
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
UNCACHED_DEVICE_RAM_GB = 2.5   # BUG-cache-build-under-load, MEASURED lab 10 (Wikipedia): 2.27-2.31 GB a device uncached, 0.59-0.63 cached
CACHED_BOOT_RAM_GB = 0.75      # what a cached device still starting reserves (0.59-0.63 GB measured; DEVICE_RAM_GB keeps room for heavy apps)
BUILD_RAM_GB = 6.0             # ... and a shared-cache build: MemAvailable 11.5 -> 6.1 GB at the builder's peak beside 8 devices
ADMIT_WAIT_S, ADMIT_WAIT_MAX_S, PRESSURE_WAIT_S = 600, 1800, 60   # DESIGN-density-6-admission §9c: how long an up waits in line by default, and at most; SEC-3049 F5: for the box's pressure alone
ADMIT_ASK_S = 2   # how often an up in line asks again; after the first time it says that it waits
BOOTING_STATES = ('booting', 'launching', 'launch-pending', 'relaunching')   # domain/lifecycle/document.go, before the first UI


def _mem_available_gb():
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) / 1048576
    except (OSError, ValueError, IndexError):
        pass
    return None


def device_budget(uncached: bool = False):   # UNCACHED: an opt-in runtime's launch (it has no shared cache)
    """DESIGN-density-6-admission PR 3: a new device's memory figures (a team box's arbiter reads them); the count, the memory
    floor and the CPU knee are the core's `_admit`. max_devices is only the administrator's FROSTLINE_MAX_DEVICES=N (None: none)."""
    env = os.environ.get('FROSTLINE_MAX_DEVICES', '')
    per = UNCACHED_DEVICE_RAM_GB if INSTALLED and (uncached or not _admitted_shared_cache()) else DEVICE_RAM_GB   # this kit's cache not admitted: uncached
    return {'max_devices': int(env) if env.isdigit() and int(env) > 0 else None, 'max_from': 'FROSTLINE_MAX_DEVICES' if env.isdigit() else 'load',
            'device_ram_gb': per, 'ram_needed_gb': per + RAM_RESERVE_GB, 'mem_available_gb': _mem_available_gb()}

def _holders():
    """live user devices (not the internal background ones): device, app, state, since, owner (team boxes: the ownership store)"""
    out = []
    for path, x in _sessions_reserving():
        d = x.get('device')
        if not d or d == DEVICE or d in (BG_DEVICE, LS_DEVICE):
            continue
        row = _holder(path, x)
        row['device'] = _said(d)
        row['up_for_min'] = round((time.time() - x.get('t_up', time.time())) / 60, 1)
        if x.get('exec_host'):
            row['exec_host'] = True
        if _free_standby(x):
            row['pool'] = True   # lab 3 v197: a free standby: the host's memory, evicted before a real up is refused
        row.update({'mem_gb': round(_unit_gb(x), 2)} if x.get('state') in BOOTING_STATES else {})   # what it holds so far
        out.append(row)
    return sorted(out, key=lambda r: r['device'])


def _unit_gb(s):   # the GB session S's launch unit holds now (anon + shmem: page cache still counts as MemAvailable); 0 without a unit
    with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
        return sum(int(v) for k, v in (x.split() for x in (FC._unit_cgroup_dir() / ('%s.service' % s['unit']) / 'memory.stat').read_text().splitlines()) if k in ('anon', 'shmem')) / 2 ** 30
    return 0.0


ADMIT_SEEN = {}   # onboarding-3: the last `_admit` answer's preempt: pause or stop the shared-cache build to start


def _admit(app=None, hold=False, uncached: bool = False):
    """DESIGN-density-6-admission PR 3: the core's `_admit` for this device (priced by APP): None to start, else (reason, why). A
    team box's memory is its arbiter's (frostline_arbiter.inside_room). SEC-3049: only `admit: true` starts (F3); a core that is not
    there is ('absent', ...) and one that gave no answer this time ('unanswered', ...): the caller's floor or line decides (F1). A
    refusal or a reply that is no decision stops the up (lab 8 12-14: a misnamed argument was refused, and admitting on it hid that)."""
    args = dict({'for_device': DEVICE, **({'hold': True} if hold else {}), **({'uncached': True} if uncached else {})}, **({'bundle': app['bundle_id'], 'build': app['receipt_sha256']} if app and app.get('receipt_sha256') else {}))
    try:
        r = __import__('frostline_corecall').core_call('_admit', args, 'the load reader', 'admit')
    except OSError as e:
        if not getattr(e, 'unreachable', True) or e.errno == __import__('errno').EPROTO or isinstance(e.__cause__, ValueError):
            raise Fail('internal', str(e)) from e
        return ('absent' if isinstance(e.__cause__, (FileNotFoundError, ConnectionRefusedError)) else 'unanswered', str(e))
    if r.get('admit') is not True and (r.get('admit') is not False or not r.get('reason')):
        raise Fail('internal', 'the load reader gave no decision: %s' % json.dumps(r)[:200])
    ADMIT_SEEN['preempt'] = r.get('preempt') if r.get('preempt') in ('pause', 'stop') else None   # onboarding-3: what this up does to the build (up_effects)
    return None if r['admit'] or (r['reason'] == 'memory' and FC.team_box(unreadable=False)) else (r['reason'], r.get('why'))


def _capacity_why(b, held, app=None, hard=False, hold=False, line=False, uncached: bool = False):   # why one more device waits (None: it starts); HARD: only memory and the count; LINE: no answer waits
    bs = (SS.read(BG_DEVICE) or {}) if INSTALLED and _bg_building() else {}
    booting = [h for h in held if h.get('state') in BOOTING_STATES]
    per = b['device_ram_gb'] if b['device_ram_gb'] == UNCACHED_DEVICE_RAM_GB else CACHED_BOOT_RAM_GB
    build = max(0.0, BUILD_RAM_GB - _unit_gb(bs)) if bs.get('unit') and bs.get('state') not in ('ended', 'failed') and supervisor_alive(bs) else 0.0
    coming = sum(max(0.0, per - h.get('mem_gb', 0.0)) for h in booting) + build
    if FC.team_box(unreadable=False):   # DESIGN-team-mem F1: MemAvailable is a borrower's while one fills the box; the namespace service decides
        os.environ['FROSTLINE_ADMIT_RESERVE'] = '%d%s' % ((b['ram_needed_gb'] + coming) * 2**30, ':uncached' * (per == UNCACHED_DEVICE_RAM_GB))
    got = _admit(app, hold, uncached)   # HOLD: an admitted up keeps its place in the core until its session is written
    if got and got[0] in ('absent', 'unanswered') and not (line and got[0] == 'unanswered'):   # SEC-3049 F1: no decision: the box's own memory floor (main's)
        free = None if b['mem_available_gb'] is None or FC.team_box(unreadable=False) else b['mem_available_gb'] - coming
        got = ('devices', "the administrator's FROSTLINE_MAX_DEVICES=%d devices are up (%s)" % (b['max_devices'], got[1])) if b['max_devices'] and len(held) >= b['max_devices'] else \
            ('memory', 'only %.1f GB of memory is free and a device needs about %.1f GB (%s)' % (max(0.0, free), b['ram_needed_gb'], got[1])) if free is not None and free < b['ram_needed_gb'] else None   # SEC-3049 D2: main's count too
    b['admit'] = {'reason': got[0], 'why': got[1]} if got else None
    return got[1] if got and got[0] != 'pressure' and (not hard or got[0] in ('memory', 'devices')) else None   # F5: the box's pressure alone never refuses

def _arbiter_status():   # root 12-13: a team box's `slot.status` for this member (its slots and memory share count its free standbys)
    return (__import__('frostline_memshare').slot_status() or {}) if FC.team_box(unreadable=False) else {}


def _room_why():   # what keeps a real up out that a free pool standby's end gives back: the box's figures, or a team box's arbiter
    st = _arbiter_status()
    return _capacity_why(device_budget(), _holders()) or ((st.get('why') or 'the arbiter has no room') if st.get('free') is False else None)


def _pool_slot_why():   # root 12-13: a refill never takes the box's last device slot, nor a team member's, nor boots a standby uncached
    b, st, n = device_budget(), _arbiter_status(), len(_holders())
    return ('the box holds %d devices and a standby leaves one free' % b['max_devices'] if b['max_devices'] and n + 2 > b['max_devices'] else
            "the shared cache is not admitted: a standby would take an uncached device's memory" if b.get('device_ram_gb', DEVICE_RAM_GB) > DEVICE_RAM_GB else
            'the arbiter would leave this member or the box no device slot beside a standby' if st.get('free') is False or
            st.get('held', 0) + 2 > st.get('slots', 4096) or st.get('box_held', 0) + 2 > st.get('box_slots', 4096) else None)


def _own_apps_kept(key: str) -> bool:
    return (Path(FC.protected_dir(CFG, 'lsd-store')) / key / 'complete.json').is_file()


def _own_apps_missing(s: dict[str, Any]) -> str | None:
    """the key of the list of iOS's own apps (lsd's system store) that phone S made for itself and that is still not kept. None: it started
    from a kept one, somebody kept one since, or its record names none"""
    import frostline_runs as FRU
    app_run = s.get('app_run') or own_app_run(s)
    store = ((FRU.read_guest_json(Path(app_run) / 'result.json') if app_run else None) or {}).get('lsd_system_store')
    key = store.get('key') if isinstance(store, dict) else None
    return key if isinstance(key, str) and re.fullmatch('[0-9a-f]{24}', key) and not _own_apps_kept(key) else None


def _question_icons_kept(name: str) -> bool:
    return (Path(FC.protected_dir(CFG, 'icon-sets')) / name / 'complete.json').is_file()


def _question_icons_missing(s: dict[str, Any]) -> str | None:
    """the set with the icons of the system's questions that phone S looked for and did not find (run.py questions_start), so that its app
    waited seconds for the first question; None: it had them, somebody drew them since, or its app may ask nothing"""
    import frostline_runs as FRU
    app_run = s.get('app_run') or own_app_run(s)
    icons = ((FRU.read_guest_json(Path(app_run) / 'result.json') if app_run else None) or {}).get('question_icons')
    name = icons.get('set') if isinstance(icons, dict) and icons.get('why') else None
    return name if isinstance(name, str) and re.fullmatch('questions-[0-9a-f]{24}', name) and not _question_icons_kept(name) else None


def _pool_store_why(s: dict[str, Any]) -> str | None:
    """a standby starts lsd from the kept LaunchServices store and never makes one (run.py --standby-claim), so a refill asks whether the phone
    before it (S) started from a kept one or left one"""
    return "the list of iOS's own apps is not kept here yet, and a standby cannot make it" if _own_apps_missing(s) else None


def capacity_check(evict=True, app=None, hard=True, hold=False, line=False, uncached: bool = False):
    """lab 4 L4-0245 / DESIGN-density-6-admission PR 3: refuse at once for memory or the administrator's count (HARD=False: any
    reason), naming who holds which device. lab 3 v197: free warm-pool standbys yield first (EVICT; never for a standby's own boot)."""
    if not DEVICE or DEVICE in (BG_DEVICE, LS_DEVICE):
        return None
    b, held = device_budget(uncached), _holders()
    why = _capacity_why(b, held, app, hard, hold, line, uncached)
    if evict and any(h.get('pool') for h in held) and (asked := why or (b.get('admit') or {}).get('why') or _room_why()):   # root 12-13: or a team box's arbiter
        evicted = _pool_evict_for_capacity(asked)   # the standbys yield themselves (their own supervisors); none is stopped here
        if evicted:
            b, held = device_budget(uncached), _holders()
            why = _capacity_why(b, held, app, hard, hold, line, uncached)
            b['pool_yielded'] = evicted   # lab 3 v198 (REVIEW-1266 P1-1/P3): how many, never whose
    if why is None:
        return b
    reason = (b.get('admit') or {}).get('reason', 'memory')
    lim = {'name': reason, 'scope': 'box', 'value': b['max_devices'] if reason == 'devices' else None, 'used': len(held)}
    held = [h for h in held if not h.get('pool')]   # a standby is the host's: never named as a device to stop
    # lab 4 L4-0254 (4.36 review): one actionable command, as in every other refusal, and the other ways beside it. Never the end of a
    # device: which of them can go is not known here, and the first may be somebody's work
    private = ['--private'] if any(h.get('private') for h in held) else []   # the plain list counts those alone
    nxt = ERR.Step('device', 'list', *private, hint='it says who holds what: end one that you no longer need')
    if reason == 'memory' and b.get('device_ram_gb') == UNCACHED_DEVICE_RAM_GB and _bg_building():   # the cache makes a device ~4x smaller
        nxt = ERR.Step('wait', '--for', 'cache-ready', hint='then the same up: with the shared cache a device needs a quarter of the memory', ways=[nxt])
    raise Fail('full', 'the box is full: ' + why, budget=b, holders=held, next=nxt, next_options=nxt, limit=lim)


def admit_wait(app=None, wait_s=None, evict=True, uncached: bool = False):
    """DESIGN-density-6-admission §9c: wait in line up to WAIT_S (--queue, else ADMIT_WAIT_S; at most ADMIT_WAIT_MAX_S), then refuse saying what held it.
    SEC-3049: the ask that admits is the answer (F4); no answer waits and asks again (F1); the box's pressure alone waits at most PRESSURE_WAIT_S (F5)."""
    t0, limit, said = time.monotonic(), min(int(wait_s or ADMIT_WAIT_S), ADMIT_WAIT_MAX_S), None
    while True:
        b = capacity_check(evict, app, hold=True, line=True, uncached=uncached)
        w, waited = (b or {}).get('admit'), time.monotonic() - t0
        until = min(limit, PRESSURE_WAIT_S) if w and w['reason'] == 'pressure' else limit
        if not w or waited >= until:   # memory and the count refuse in capacity_check itself
            break
        if not said:
            time.sleep(max(0.0, ADMIT_ASK_S - waited))   # the ask itself took its second
        if w['reason'] != said:   # a silent line reads as a hang: say it, and again when what holds it changes
            print(f"frostline up: waiting in line ({w['reason']}), {int(time.monotonic() - t0)} s so far, at most {until} s: {w['why']}", file=sys.stderr, flush=True)
        if said:
            time.sleep(ADMIT_ASK_S)
        said = w['reason']
    if w and w['reason'] == 'pressure':
        print('frostline up: starting under the box\'s CPU pressure after %d s in line: %s' % (waited, w['why']), file=sys.stderr, flush=True)
    if not w or w['reason'] == 'pressure':
        return b
    try:
        return capacity_check(evict, app, hard=False, hold=True, uncached=uncached)
    except Fail as e:
        e.message += ' (waited %d s in line)' % (time.monotonic() - t0)
        raise

CPU_LIST_RX = re.compile(r'[0-9]{1,4}(-[0-9]{1,4})?(,[0-9]{1,4}(-[0-9]{1,4})?)*')


def _cpu_set(text):
    """'0-2,5' -> [0, 1, 2, 5]; '' or None -> []"""
    return sorted({c for p in str(text or '').split(',') if p for x, _, y in [p.partition('-')] for c in range(int(x), int(y or x) + 1)})


def allocate_cpus(want, slots):
    """lab 4 L4-0099: this device's CPU budget. Called with devices/CPUS.lock held. Returns (cpus or None, record)."""
    host = host_cpus()
    if want == 'all':   # density-5 R3: every host CPU (it left the runner's reserved CPUs out like the default list)
        return host, {'mode': 'all', 'cpus': cpu_text(host), 'host': cpu_text(host)}
    if want and re.fullmatch(r'[0-9]{1,3}', want) and not re.fullmatch(r'[0-9]{1,4}(-[0-9]{1,4})?(,[0-9]{1,4}(-[0-9]{1,4})?)+', want) \
            and os.environ.get('FROSTLINE_CPUS_COUNT', '1') != '0':
        # lab 3 v131: `--cpus N` = N dedicated CPUs, chosen once and never re-split (a motion or timing review needs the same
        # budget every run; `auto` blocks shrink and move as devices come and go, and a solo run's default depends on the
        # caller's environment). The highest-numbered CPUs no other device holds (CPU 0/1 serve the host first). Refused when
        # N CPUs are not free. A plain number is a count; a single CPU is still `--cpus 3-3`. FROSTLINE_CPUS_COUNT=0: old parse.
        n = int(want)
        if n < 1 or n > len(host):
            raise Fail('usage', '--cpus %d: this host allows %d CPUs (%s)' % (n, len(host), cpu_text(host)))
        devices = [(p, x) for p, x in sorted(_sessions_reserving(), key=lambda px: px[1].get('t_up', 0)) if x.get('device') not in (None, '', DEVICE)]
        live = [(path, x) for path, x in devices if x.get('cpus')]
        auto = [(path, x) for path, x in live if (x.get('cpu_budget') or {}).get('mode') == 'auto']
        share = [(path, x) for path, x in devices if (x.get('cpu_budget') or {}).get('mode') in ('share', 'all')]
        fixed = {c for _, x in live if (x.get('cpu_budget') or {}).get('mode') not in ('auto', 'share', 'all') for c in x['cpus']}
        free = [c for c in host if c not in fixed]
        # auto and share devices give way (share ones leave these CPUs, so N stays dedicated); fixed budgets are never taken
        need_rest = 1 if auto or share else 0
        if n + need_rest > len(free):
            raise Fail('full', '--cpus %d: only %d CPUs are free of fixed budgets (%s; fixed: %s)%s' % (n, len(free), cpu_text(free)
                       or '-', cpu_text(fixed) or '-', '; live auto and share devices keep at least one' if need_rest else ''),
                next=ERR.Step('device', 'list', hint='it says who holds what'))
        cpus = sorted(free[-n:])
        rest, moved = [c for c in free if c not in cpus], {}
        if auto:
            blocks = cpu_blocks(rest, len(auto))
            for k, (path, x) in enumerate(auto):
                b = blocks[k % len(blocks)]
                if sorted(x['cpus']) != b:
                    moved[_said(x.get('device'))] = repin_device(path, x, b, len(auto))
        for path, x in share:   # off this device's CPUs: the list it runs on now, less them (or every free CPU left)
            now = sorted(x['cpus']) if x.get('cpus') else ([c for c in _cpu_set(app_cpus_stated(x).get('cpus')) if c in host] or host)
            b = [c for c in now if c not in cpus] or rest
            if b != now:
                moved[_said(x.get('device'))] = repin_device(path, x, b, (x.get('cpu_budget') or {}).get('slots'))
        return cpus, {'mode': 'count', 'count': n, 'cpus': cpu_text(cpus), 'pool_cpus': n, 'host': cpu_text(host), 'moved': moved}
    if want and want not in ('auto', 'share'):
        if not CPU_LIST_RX.fullmatch(want):
            raise Fail('usage', '--cpus must be auto, all or a CPU list like 0-2,5')
        cpus = _cpu_set(want)
        if not cpus or not set(cpus) <= set(host):
            raise Fail('usage', '--cpus %s is not within the host CPUs %s' % (want, cpu_text(host)))
        return cpus, {'mode': 'list', 'cpus': cpu_text(cpus), 'pool_cpus': len(cpus), 'host': cpu_text(host)}
    live = [x for _, x in _sessions_reserving() if x.get('device') and x.get('device') != DEVICE]
    others = [x for x in live if x.get('cpus')]
    n = max(slots or 0, len(live) + 1)
    blocks = cpu_blocks(host, n)
    if want == 'share':   # shared CPUs, pools sized to the fair share (the smallest block)
        share = min(len(b) for b in blocks)
        rec = {'mode': 'share', 'cpus': cpu_text(host), 'pool_cpus': share, 'host': cpu_text(host), 'slots': n, 'live_devices': len(live)}
        dedicated = sorted({c for x in others if (x.get('cpu_budget') or {}).get('mode') == 'count' for c in x['cpus']})   # --cpus N
        shared = [c for c in host if c not in dedicated]   # every other host CPU (none dedicated: the runner's default list)
        if dedicated and not shared:
            raise Fail('full', '--cpus share: every host CPU is dedicated to a --cpus N device (%s); --cpus all shares them' % cpu_text(dedicated))
        # density-5 R3: a device that starts alone gets the runner's default list (the host's reserved CPUs: best-effort at start, not a guarantee); beside other devices every CPU (a test app at 8 devices ran 9 % slower on the default list), and share devices still on that list move onto them. Nothing narrows a re-pinned device back: it keeps every CPU until it goes down
        moved = {_said(x.get('device')): repin_device(path, x, shared, n) for path, x in _sessions_reserving() if x.get('device') not in (None, '', DEVICE) and (x.get('cpu_budget') or {}).get('mode') == 'share' and not x.get('cpus')}
        return (shared, dict(rec, cpus=cpu_text(shared), pool_cpus=min(share, len(shared)), dedicated=cpu_text(dedicated), moved=moved)) if dedicated or live else (None, rec)
    # auto: live auto devices that already hold one of the new blocks keep it; the others are moved (re-pinned) to free
    # blocks; this device takes a free block (the largest left). Fixed pins (LIST) are only counted as used CPUs.
    free, keep, move = list(blocks), [], []
    for path, x in sorted(_sessions_reserving(), key=lambda px: px[1].get('t_up', 0)):
        if not x.get('cpus') or x.get('device') == DEVICE or (x.get('cpu_budget') or {}).get('mode') != 'auto':
            continue
        if sorted(x['cpus']) in free:
            free.remove(sorted(x['cpus'])); keep.append(_said(x.get('device')))
        else:
            move.append((path, x))
    fixed = {c for x in others if (x.get('cpu_budget') or {}).get('mode') not in ('auto', 'share', 'all') for c in x['cpus']}
    by_use = lambda b: (len(fixed & set(b)), -len(b), blocks.index(b))
    moved = {}
    for path, x in move:
        if not free:
            break
        # L4-0245: the block that keeps most of this device's CPUs (it shrinks in place rather than moving to new CPUs)
        b = min(free, key=lambda b: (-len(set(b) & set(x['cpus'])),) + by_use(b)); free.remove(b)
        moved[_said(x.get('device'))] = repin_device(path, x, b, n)
    held = lambda b: sum(1 for x in others if set(x['cpus']) & set(b))
    pick = min(free, key=by_use) if free else min(blocks, key=lambda b: (held(b),) + by_use(b))   # more devices than blocks
    return pick, {'mode': 'auto', 'cpus': cpu_text(pick), 'pool_cpus': len(pick), 'host': cpu_text(host), 'slots': n,
                  'blocks': [cpu_text(b) for b in blocks], 'kept': keep, 'moved': moved,
                  'others': {_said(x.get('device')): cpu_text(x['cpus']) for x in others}, 'shared_with_fixed': len(fixed & set(pick))}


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
        if app_run:
            import frostline_runs as FRU
            cpus = ((FRU.read_guest_json(Path(app_run) / 'result.json') or {}).get('cpu_list') or {}).get('cpus')
    except (OSError, ValueError, AttributeError):   # a device-written cpu_list that is not an object
        cpus = None
    if not (isinstance(cpus, str) and len(cpus) <= 512 and CPU_LIST_RX.fullmatch(cpus)):
        cpus = None   # SEC-REV-2519 S4: device-written, so a short list of 4-digit CPUs or nothing ('0-2000000000' ran out of memory)
    cpus = cpus or b.get('cpus') or (cpu_text(s['cpus']) if s.get('cpus') else None)
    count = None
    if cpus:
        count = len(_cpu_set(cpus))
    how = {'count': 'a fixed count of dedicated CPUs (--cpus N); never re-split',
           'list': 'a fixed CPU list (--cpus LIST); never re-split',
           'all': 'every host CPU (--cpus all); shared with everything else',
           'share': 'the host CPUs shared, less those a --cpus N device holds; pools sized to the fair share (--cpus share)',
           'auto': 'a fair block of the host CPUs (--cpus auto); re-split and moved when devices come and go',
           'runner-default': 'the runner default: the unreserved CPUs of this process (FROSTLINE_RESERVE_ON_8, FROSTLINE_CPUS, '
                             'FROSTLINE_RESERVED_CPUS and the caller\'s affinity decide); pass --cpus N for a stated budget'}[mode]
    out = {'cpus': cpus, 'count': count, 'mode': mode, 'how': how, 'stable': mode in ('count', 'list'),
           'env': {k: os.environ[k] for k in _CPU_ENV if os.environ.get(k)}}
    if run:
        with contextlib.suppress(OSError):
            (Path(run) / 'cpu-budget.json').write_text(json.dumps(out, indent=1) + '\n')
    return out


def repin_device(key, x, cpus, n):
    """lab 4 L4-0099: move a live auto device to a new block: every process of its systemd app unit (app, darlingserver,
    DisplayHost, daemons) and every thread (taskset -a), then its session. Called with devices/CPUS.lock held. canon4.15:
    the apps' active CPU count follows (D110: darlingserver's host_info reads its own affinity) and DisplayHost's raster
    pool resizes to it within a second (P203). Limit (INFERRED, documented): a later `relaunch` of that device starts the
    new app on its launch-time CPU list."""
    out = {'from': cpu_text(x['cpus']) if x.get('cpus') else (x.get('cpu_budget') or {}).get('cpus'), 'to': cpu_text(cpus), 'pids': 0, 'failed': 0}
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
    try:   # L4-0245: the device's supervisor rewrites this record too (update()); the merge is one compare-and-set in the store
        cur = SS.read(key)
        if cur and cur.get('id') == x.get('id'):
            budget = dict(cur.get('cpu_budget') or {}, cpus=cpu_text(cpus), slots=n, moved_at=time.time(),
                          launch_cpus=(cur.get('cpu_budget') or {}).get('launch_cpus') or out['from'])
            SS.merge(key, dict(cur, cpus=sorted(cpus), cpu_budget=budget), ('cpus', 'cpu_budget'), {'id': cur.get('id')})
    except (OSError, ValueError) as e:
        out['session_error'] = repr(e)[:200]
    return out


def _unit_cgroup_dir(x: dict[str, Any]) -> Path | None:
    """the systemd app unit's cgroup directory of a device (its recorded unit, launch_unit), or None"""
    try:
        if not (unit := launch_unit(x)):
            return None
        cg = subprocess.run(['systemctl', '--user', 'show', unit, '-p', 'ControlGroup', '--value'], capture_output=True,
                            text=True, timeout=10).stdout.strip()
        return Path('/sys/fs/cgroup' + cg) if cg else None
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired):
        return None


def _set_unit_affinity(unit: Path, cpus: Iterable[int], keep: tuple[str, ...] = ()) -> int:
    """every thread of every process of the unit (that this user owns) allowed on CPUS only: in process, no taskset spawn per
    process (repin_device spawns ~30). A process named in KEEP is left as it is. Returns the number of threads changed."""
    cpus, changed, me = set(cpus), 0, os.getuid()
    try:
        pids = [int(v) for v in (unit / 'cgroup.procs').read_text().split()]
    except (OSError, ValueError):
        return 0
    for pid in pids:
        try:
            if os.stat('/proc/%d' % pid).st_uid != me or (keep and Path('/proc/%d/comm' % pid).read_text().strip() in keep):
                continue
            tids = os.listdir('/proc/%d/task' % pid)
        except OSError:
            continue
        for tid in tids:
            try:
                if os.sched_getaffinity(int(tid)) != cpus:
                    os.sched_setaffinity(int(tid), cpus)
                    changed += 1
            except (OSError, ValueError):
                pass
    return changed


class LaunchBoost:
    """density 12-04: a `--cpus auto` device boots on every host CPU, then goes back to its block. MEASURED 8 vCPU, warm `up` of
    Bark beside three idle ones: 8.4 s on the 2-CPU block, 7.0 s boosted. darlingserver keeps the block (the guest's active CPU
    count is its affinity, D110), and the thread pools stay sized to it."""

    KEEP = ('darlingserver',)
    MAX_S = 60.0   # a launch that never ends gets its block back

    def __init__(self, s: dict[str, Any]) -> None:
        self.s, self.unit, self.until, b = s, None, time.time() + self.MAX_S, s.get('cpu_budget') or {}
        # the host the block was cut from, as the allocation recorded it: this supervisor is itself pinned to the block
        self.host = _cpu_set(b.get('host'))
        self.over = b.get('mode') != 'auto' or not s.get('cpus') or set(s['cpus']) >= set(self.host)

    def tick(self) -> bool:
        """widen what has appeared since the last call; True while the boost holds the device"""
        if time.time() >= self.until:
            self.end()
        if not self.over:
            self.unit = self.unit or _unit_cgroup_dir(self.s)   # none until the runner has started the app unit
            if self.unit is not None:
                _set_unit_affinity(self.unit, self.host, keep=self.KEEP)
        return not self.over

    def end(self) -> None:
        """to the block the session record names now: another device's `up` may have moved this one meanwhile"""
        if not self.over and self.unit is not None:
            try:
                cur = read_session_raw() or {}
            except OSError:
                cur = {}   # the core does not answer: the list the launch was given
            _set_unit_affinity(self.unit, (cur.get('id') == self.s.get('id') and cur.get('cpus')) or self.s['cpus'])
        self.over = True


CPU_BURST_FILE = Path('/etc/frostline/cpu-burst')


def cpu_burst_enabled() -> bool:
    """the hold is opt-in: FROSTLINE_CPU_BURST=1 in the CLI's environment (a direct run), or the admin's switch /etc/frostline/cpu-burst
    holding 1, which the core's CLI processes read (the core strips the caller's environment). FROSTLINE_CPU_BURST=0 wins over the file.
    POLICY (root, 11-25): with the switch on, a member who sends input verbs back to back keeps their device on every host CPU, and
    nothing caps that: it is an admin opt-in for an internal box. The file is opened without following a link and without blocking,
    and read for at most 8 bytes."""
    env = os.environ.get('FROSTLINE_CPU_BURST')
    if env is not None:
        return env == '1'
    try:
        fd = os.open(CPU_BURST_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return os.read(fd, 8).decode('ascii', 'replace').strip() == '1'
    except OSError:
        return False
    finally:
        os.close(fd)


class CpuBurst:
    """W2-tap, lab 4 11-25 (the soak's tap p95 at five devices): the core gives every device one CPU block (allocate_cpus: 2 CPUs
    each at four or five devices) and an input verb that waits for the screen runs the app, DisplayHost, darlingserver and the
    keyboard on that block. MEASURED lab 4, kit 74776173c544, five devices, same run: a device allowed on every CPU tapped at
    p50 2.22 s / p95 3.12 s (n=42) against 2.82 s / 3.72 s (n=42) on a block. An input verb that waits for the screen therefore
    holds every host CPU for its device from arming until its settle ends, then goes back to the block the session record names
    now (the core may have re-split it meanwhile). Off unless the admin opts in (cpu_burst_enabled). Nothing to do when the device
    already has every CPU (one device), has no budget record, or its unit cannot be found.

    A hold the verb never released (SIGKILL, a power cut) leaves the device wide. The next verb finds it so: `on` is set whenever
    the block is smaller than the host, not only when threads changed, so that verb's release narrows it again. A default SIGTERM
    would skip the exit hooks, so while the hold is armed SIGTERM exits with 143 and the hooks run."""

    def __init__(self, s: dict[str, Any]) -> None:
        self.s: dict[str, Any] = s
        self.unit: Path | None = None
        self.on = False
        self._term: Any = None   # the SIGTERM disposition we replaced, or None when we replaced none
        self._handler: Any = None   # the handler we installed, kept so release restores only while it is still the current one

    def start(self) -> "CpuBurst":
        if self.on or not cpu_burst_enabled():
            return self
        try:
            block, host = set(self.s.get('cpus') or ()), set(host_cpus())
            if not block or not host or block >= host or (self.s.get('cpu_budget') or {}).get('mode') == 'share':   # never onto a --cpus N device's CPUs
                return self
            self.unit = _unit_cgroup_dir(self.s)
            if self.unit is None:
                return self
            _set_unit_affinity(self.unit, host)
            import atexit   # lazily: the dispatch import budget allows no atexit before a verb runs
            self.on = True
            atexit.register(self.release)
            self._exit_on_sigterm()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return self

    def _exit_on_sigterm(self) -> None:
        try:
            if signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
                self._handler = lambda signum, frame: sys.exit(143)
                self._term = signal.signal(signal.SIGTERM, self._handler)
        except (ValueError, OSError):   # not the main thread
            self._term = self._handler = None

    def release(self) -> None:
        """Narrow the unit first, and only then stop being armed: a SIGTERM that lands in between still exits 143 and its exit
        hook releases again (narrowing twice is harmless), where the other order would leave the device wide with nothing to
        heal it."""
        if not self.on or self.unit is None:
            return
        try:
            try:
                cur = read_session_raw() or {}
            except OSError:
                cur = {}   # the core does not answer: narrow to this supervisor's own list rather than leave the device wide
            cpus = cur.get('cpus') if cur.get('id') == self.s.get('id') and cur.get('cpus') else self.s.get('cpus')
            if cpus:
                _set_unit_affinity(self.unit, cpus)
        except (OSError, ValueError):
            pass
        self.on = False
        # restore the handler only if it is still ours: a verb or library that installed its own since must keep it
        if self._term is not None:
            try:
                if signal.getsignal(signal.SIGTERM) is self._handler:
                    signal.signal(signal.SIGTERM, self._term)
            except (ValueError, OSError):
                pass
            self._term = self._handler = None
        try:
            import atexit
            atexit.unregister(self.release)
        except Exception:   # noqa: BLE001 - nothing to undo
            pass


@contextlib.contextmanager
def path_lock(path):
    """an exclusive lock on PATH + '.lock' (two `frostline test` runs of one name do not interleave)"""
    fd = os.open(str(path) + '.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _device_pids(x):
    """(pids, error): every process of a device's systemd app unit (its recorded unit, launch_unit) and its
    supervisor with every descendant (run.sh, monitor, launch.py, the runner)"""
    err = None
    try:
        if not (u := launch_unit(x)):
            raise ValueError('no launch unit yet')
        cg = subprocess.run(['systemctl', '--user', 'show', u, '-p', 'ControlGroup', '--value'], capture_output=True, text=True,
                            timeout=10).stdout.strip()
        pids = [int(v) for v in (Path('/sys/fs/cgroup' + cg) / 'cgroup.procs').read_text().split()] if cg else []
    except (OSError, AttributeError, KeyError, ValueError, subprocess.TimeoutExpired) as e:
        err = repr(e)[:200]
        pids = []
    return pids + _descendants(x.get('supervisor_pid')), err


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
    cur = read_session() or {}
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
    for k, s in stored_sessions(True).items():
        if s.get('boot_id') and _boot_id() and s['boot_id'] != _boot_id():
            continue
        if supervisor_alive(s) or (not s.get('supervisor_pid') and time.time() - s.get('t_up', 0) < 600):
            out.append((k, s))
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


APP_DATA = R / 'appdata'   # canon4.25 goal 1: <state>/appdata/<device>/<bundle id>/home (+ meta.json)
BUNDLE_ID_RE = r'[0-9A-Za-z][0-9A-Za-z._-]{0,254}'


def app_data_device(device='__current__'):
    """canon4.25 goal 1: the device whose data an `up` uses: the name given with --device, else 'default' (a solo launch and
    --device auto share it, so an app finds its data again whichever free slot it got). One account can run the same app on
    several devices at once, each with its own data; two sessions on ONE device's data are still refused (app_data_holder)."""
    if device != '__current__':
        return device or 'default'
    return _DEV_ARG if _DEV_ARG and _DEV_ARG != 'auto' else 'default'


def _snapshot_member_dir():
    """the caller's own snapshots; nothing here names another account"""
    return APP_DATA.parent / 'appdata-snapshots' / 'local'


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


CLONE_LIMIT_MIB = 2048   # the most one saved home may carry into a copy (--from, state save) when a caller names no other


def _clone_app_data(src, dst, limit_mib=None, *, snapshot_bundle=None, limit_flag=None, quota_bytes=None, replace=False):
    """Clone one saved home. QUOTA_BYTES (snapshot save): what is left of the member's snapshot quota; the clone stops there."""
    import appdata
    limit = (int(limit_mib) if limit_mib else CLONE_LIMIT_MIB) << 20   # 0 or absent: the default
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
                       next=ERR.Step('state', 'list', hint='the list is what you hold; `state rm` removes a snapshot you no longer need'), **extra) from None
        if error.kind == 'too-big':
            size = 'the data is at least %d bytes' % extra['bytes']
            extra = dict(extra, next=ERR.Step(hint=f'{size}: repeat the call with a larger {limit_flag}, in MiB' if limit_flag else
                                              f'{size}, over the {CLONE_LIMIT_MIB} MiB a copy may carry: start without --from'))
        raise Fail(kinds.get(error.kind, 'internal'), error.message, **extra) from None


def app_data_fork(source, store, bundle_id, limit_mib=None):
    """Seed an empty store from the caller's named snapshot. Another device's data is copied by `fork`, never by --from."""
    snapshot, snapshot_bundle = _snapshot_source(source)
    if snapshot is None:
        raise Fail('not-found', '--from takes a saved snapshot, and there is none called %s' % source,
                   next=ERR.Step('state', 'list', hint="your snapshots; to start from another device's app data there is `fork`, on that device"))
    if snapshot_bundle != bundle_id:
        raise Fail('usage', 'snapshot %s belongs to %s, not %s' % (source, snapshot_bundle, bundle_id))
    return dict(_clone_app_data(snapshot, store, limit_mib), snapshot=source)


def _snapshot_app_target(name):
    _, bundle = _snapshot_source(name)
    if bundle is None:
        raise Fail('not-found', 'no saved snapshot called %s' % name, next=ERR.Step('state', 'list'))
    candidates = [app['name'] for app in H.list_apps(CFG) if app['bundle_id'] == bundle]
    if len(candidates) != 1:
        raise Fail('usage', 'pass the app for snapshot %s explicitly (bundle ID %s)' % (name, bundle))
    return candidates[0]


def app_data_busy_next(other: str) -> 'ERR.Step':
    """DOGFOOD-2 #14: what to do when another session holds this app's saved data"""
    own = (f'give --device a name other than {_DEV_ARG}: each name has its own data' if _DEV_ARG and _DEV_ARG != 'auto' else
           'give this one its own data: --device with a name')
    where = 'the session without a name' if other == 'solo' else other
    return ERR.Step('device', 'list', hint=f'end {where} first if you started it, or {own}')


def app_data_store(bundle_id, device=None):
    if not re.fullmatch(BUNDLE_ID_RE, bundle_id or '') or '..' in bundle_id:
        return None
    return APP_DATA / (device or app_data_device()) / bundle_id


KEYCHAIN_REL = Path('Library/Keychains')   # canon4.33 L4-0184: the simulator keychain (simctl keeps it across a reinstall)
SYSTEM_GROUP_CONTAINER = 'group.com.apple.FileProvider.LocalStorage'   # the system File Provider, recreated fresh every launch


def _store_dir(store, rel):
    """True when REL is a real folder in STORE's saved home, opened below STORE with no component a link: the saved home keeps
    the app's links as links, so one is never followed (out of the store) by a clear"""
    try:
        os.close(OA.dir_beneath(store, store / 'home' / rel))
        return True
    except OSError:
        return False


def _home_group_ids(store):
    """The app's own application-groups identifiers, from its saved home's group-container directory (the app's real group
    containers; the system File Provider container and any class-directory symlink are not app-group state), listed by fd"""
    try:
        fd = OA.dir_beneath(store, store / 'home/Library/Group Containers')
    except OSError:
        return set()
    try:
        return {n for n in os.listdir(fd) if n.startswith('group.') and n != SYSTEM_GROUP_CONTAINER
                and stat.S_ISDIR(os.stat(n, dir_fd=fd, follow_symlinks=False).st_mode)}
    except OSError:
        return set()
    finally:
        os.close(fd)


def _shared_group_ids(store):
    """Group ids this app's saved home uses that another app on the same device also stored: deleting them would touch
    another installed app's shared container. Frostline keeps each app's group containers under its own home, so this only
    matches when two apps on the device declare the same application-groups id (canon4.33 L4-0184)."""
    mine = _home_group_ids(store)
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
        shared |= mine & _home_group_ids(other)
    return shared


def _clear_keychain(a):
    """canon4.35: --clear-state removes the keychain by default, as 4.34's clear did (its whole store); --keep-keychain keeps it
    (the Mac simulator keeps the keychain across a reinstall). MEASURED canon4.35 PR gate #341: with L4-0184's keep-by-default,
    Ice Cubes and T3 Code kept their accounts across --clear-state (keychain) and their login flows failed 2/2."""
    return not bool(getattr(a, 'keep_keychain', False))


def app_data_clear(store, keychain=True, force=False, in_use: bool = False):
    """Wipe one app's saved data on one device (up/relaunch --clear-state, `frostline state clear`). Moved aside first, so a
    launch never sees half a tree. canon4.33 L4-0184: like `simctl uninstall` + install on a Mac, this resets the data
    container, the app-group containers, Library/Preferences (group.* suites included), cookies and HTTP storage, caches and
    tmp. canon4.35: the keychain goes too unless keychain=False (--keep-keychain: the Mac simulator keeps the keychain across
    a reinstall). A group container another installed app on this device also uses is kept (with a warning) unless --force. IN_USE: a
    phone runs on this store (relaunch --clear-state) and keeps its map and trust caches, which it uses where they lie in the store."""
    store = Path(store)
    if not store.exists():
        return {'cleared': False, 'why': 'no saved data', 'store': str(store)}
    out = {'cleared': True, 'store': str(store), 'keychain': 'removed' if keychain else 'kept'}
    shared = _shared_group_ids(store)
    keep = []   # relative Path entries moved out of the aside home and back into a fresh home (they survive the clear)
    if not keychain and _store_dir(store, KEYCHAIN_REL):
        keep.append(KEYCHAIN_REL)
    if shared:
        if not force:
            for gid in sorted(shared):
                rel = Path('Library/Group Containers') / gid
                if _store_dir(store, rel):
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
            if in_use and os.path.lexists(appdata.geo_cache(aside)):
                store.mkdir(mode=0o700)
                os.rename(appdata.geo_cache(aside), appdata.geo_cache(store))
            if keep:   # canon4.33 L4-0184: a fresh home, then the kept entries moved back (the keychain and any shared group container)
                store.mkdir(mode=0o700, exist_ok=True)
                for rel in keep:   # SEC-H2: renamed by folder fd below the aside store, no saved link followed
                    if _store_dir(aside, rel):
                        (store / 'home' / rel.parent).mkdir(parents=True, exist_ok=True)   # the new store: this clear's own
                        src, dst = OA.dir_beneath(aside, aside / 'home' / rel.parent), OA.dir_beneath(store, store / 'home' / rel.parent)
                        try:
                            os.rename(rel.name, rel.name, src_dir_fd=src, dst_dir_fd=dst)
                        finally:
                            os.close(src)
                            os.close(dst)
                out['kept'] = sorted(str(rel) for rel in keep)
        except OSError:
            pass
        with contextlib.suppress(OSError):   # the app made what is in it: a folder it closed goes too, and one nested thousands deep
            OA.remove_folder(aside)
    return out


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


LOADER_ENV_PREFIX = '__mldr_'   # frostline_exec.RESERVED_LAUNCH_ENV: mldr's names, case-sensitive like its strncmp
SECRETS_DIR = R / 'secrets'   # canon4.26 goal 2: one 0600 file per launch, read once and deleted by the runner; each in its own
                              # 0700 folder SECRETS_DIR/<sid>/, the one a device's tree is shown, so the runner can delete it there


NET_FAKES_MAX = 24 << 20


def _net_fakes_waiting() -> Path | None:
    """the fakes that `net fake` took for this device while no app was up (the core's netFakeRows); None: there are none"""
    path = AGENT_ROOT / 'net-fakes' / (app_data_device() + '.json')
    with contextlib.suppress(OSError):
        st = path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_size <= NET_FAKES_MAX:
            return path
    return None


def _net_fakes_text() -> str | None:
    """what waits, as the core wrote it; None too when it is cleared at this moment"""
    with contextlib.suppress(OSError):
        if path := _net_fakes_waiting():
            return path.read_text()
    return None


def _net_fakes_count(text: str | None) -> int:
    """how many fakes TEXT holds: `up` says so, since whoever asked for them may be another agent, or have forgotten"""
    with contextlib.suppress(ValueError, KeyError, TypeError):
        return len(json.loads(text or '{}')['fakes'])
    return 0


def _launch_secrets(a, sid):
    """canon4.26 goal 2: --secret-env VAR=NAME / --secret-arg NAME from --secrets (a JSON object; - = stdin). Writes the values
    for the runner to a 0600 file; returns (path, what the session may keep: names only). Values are never printed. The fakes of
    `net fake` that wait for this start go the same private way."""
    args_all = list(getattr(a, 'app_arg', None) or [])
    if any(CU.app_arg_exposes_url(value) for value in args_all if not isinstance(value, _SecretRef)):
        raise Fail('usage', CU.APP_ARG_URL_ERROR, next=ERR.Step('help', 'up'))
    sec_env = list(getattr(a, 'secret_env', None) or [])
    refs = [x for x in args_all if isinstance(x, _SecretRef)]
    if not refs and not sec_env:
        if getattr(a, 'secrets', None):
            raise Fail('usage', '--secrets needs --secret-env VAR=NAME or --secret-arg NAME')
        fakes = _net_fakes_text()
        return (_private_launch_file(sid, {'net_fakes': fakes}), None) if fakes else (None, None)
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
        if var.startswith(LOADER_ENV_PREFIX):   # SEC-2490 INFO-3: the loader's own words, as exec --env refuses them
            raise Fail('usage', '--secret-env %s is reserved: the runner sets __mldr_* for the device' % var)
        secret = value(name)
        if any(char in secret for char in "\t\n\r"):
            raise Fail('usage', '--secret-env values cannot contain tabs or line breaks')
        body['env'][var] = secret
        body['redact'][name] = body['env'][var]
    if refs:
        body['args'] = [value(x) if isinstance(x, _SecretRef) else str(x) for x in args_all]
        # which arguments are secrets, by position: the runner records them as <secret:NAME> whatever their length
        body['secret_args'] = {str(i): str(x) for i, x in enumerate(args_all) if isinstance(x, _SecretRef)}
        for x in refs:
            body['redact'][str(x)] = value(x)
    if fakes := _net_fakes_text():
        body['net_fakes'] = fakes
    pending = _private_launch_file(sid, body)
    return pending, {'env': sorted(body['env']), 'args': [str(x) for x in refs], 'file': str(pending)}


def _private_launch_file(sid: object, body: Mapping[str, object]) -> '_PendingSecrets':
    """BODY as the launch's private payload, not named yet"""
    SECRETS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    _sweep_launch_secrets()
    folder = SECRETS_DIR / str(sid)
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():
        raise Fail('launch-failed', 'the launch secrets folder is not a directory')
    path = folder / 'launch.json'
    pending = _PendingSecrets.create(path)
    try:
        pending.write(body)
    except BaseException:
        pending.unlink()
        raise
    return pending


LAUNCH_SECRETS_MAX_AGE_S = 600


def _sweep_launch_secrets() -> None:
    """a payload whose launch never reached its runner (the runner deletes it on read; down drops its own): gone after 10 min.
    Every up and down sweeps, so a killed launch's file does not wait for the next launch that uses secrets (REVIEW-1561 P1)."""
    with contextlib.suppress(OSError):
        for old in [*SECRETS_DIR.glob('*.json'), *SECRETS_DIR.glob('*/launch.json')]:
            with contextlib.suppress(OSError):
                if time.time() - old.lstat().st_mtime > LAUNCH_SECRETS_MAX_AGE_S:
                    old.unlink()
        for folder in SECRETS_DIR.iterdir():   # a launch's own folder: empty once the runner read its file
            with contextlib.suppress(OSError):
                if not folder.is_symlink() and folder.is_dir() and time.time() - folder.lstat().st_mtime > LAUNCH_SECRETS_MAX_AGE_S:
                    folder.rmdir()   # refused while it still holds a file


def _publish_launch_secrets(pending: '_PendingSecrets | None', sid: object) -> 'tuple[_PendingSecrets | None, int]':
    """name a staged payload for the runner, with the fakes that wait now: `net fake` and `net clear` may have run while the launch
    was staged, which takes seconds. The payload (one is made when only now something waits; None: the start has none), and how many
    fakes the start has."""
    text = _net_fakes_text()
    if pending is None:
        if text is None:
            return None, 0
        pending = _private_launch_file(sid, {'net_fakes': text})
    pending.take_fakes(text)
    pending.publish()
    if (fakes := _net_fakes_waiting()) and _net_fakes_text() == text:   # they are this start's, and not the next one's too
        fakes.unlink(missing_ok=True)
    return pending, _net_fakes_count(text)


class _PendingSecrets:
    """REVIEW-1561 P1: a launch's secret values stay in an unnamed 0600 file (O_TMPFILE in SECRETS_DIR) until the supervisor
    is about to start, so a launch killed while it stages leaves nothing on disk. publish() gives it its name for the runner,
    which reads it once and deletes it; unlink() drops it, named or not. Without O_TMPFILE the file is named at once."""

    def __init__(self, path: os.PathLike[str] | str, fd: int | None, named: bool) -> None:
        self.path, self.fd, self.named = Path(path), fd, named
        self.fakes: str | None = None   # the fakes of `net fake` that are in it

    @classmethod
    def create(cls, path: os.PathLike[str] | str) -> '_PendingSecrets':
        path = Path(path)
        try:
            fd = os.open(str(path.parent), os.O_WRONLY | os.O_TMPFILE | os.O_CLOEXEC, 0o600)
            return cls(path, fd, False)
        except (AttributeError, OSError):   # no O_TMPFILE on this file system: the named file, created exclusively
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            return cls(path, fd, True)

    def __fspath__(self) -> str:
        return str(self.path)

    def __str__(self) -> str:
        return str(self.path)

    def write(self, body: Mapping[str, object]) -> None:
        """BODY whole, in the place of what the file had"""
        with os.fdopen(os.dup(self.fd), 'w') as f:
            f.seek(0)
            f.truncate()
            json.dump(body, f)
        fakes = body.get('net_fakes')
        self.fakes = fakes if isinstance(fakes, str) else None

    def take_fakes(self, text: str | None) -> None:
        """TEXT in the place of the fakes that were staged (None: no fakes). The secrets are read back from the file: no copy of them is kept"""
        if text == self.fakes:
            return
        body = json.loads(Path('/proc/self/fd/%d' % self.fd).read_text())
        body['net_fakes'] = text
        self.write(body)

    def publish(self) -> None:
        if self.fd is not None:   # its age starts now: the 10-minute sweep never takes a payload a slow launch staged
            os.utime(self.fd)
        if not self.named:
            # linkat(AT_SYMLINK_FOLLOW) on /proc/self/fd names the unnamed file; a directory fd makes os.link use linkat
            parent = os.open(str(self.path.parent), os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                os.link('/proc/self/fd/%d' % self.fd, self.path.name, dst_dir_fd=parent, follow_symlinks=True)
            finally:
                os.close(parent)
            self.named = True
        self.close()

    def close(self) -> None:
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)

    def unlink(self) -> None:
        self.close()
        if self.named:
            with contextlib.suppress(OSError):
                self.path.unlink()
            self.named = False
        if self.path.parent.parent == SECRETS_DIR:   # its own folder, empty now
            with contextlib.suppress(OSError):
                self.path.parent.rmdir()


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


def _launch_lock(fd, mode, timeout=30, solo: bool = False):
    """L4-0160: allow a finishing background build to release its lock, with a hard bound (SOLO: free pool standbys yield)"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            if (remaining := deadline - time.monotonic()) <= 0:
                raise
            if solo:   # a `down` starts a pool standby ~2 s after it returned: after the caller asked the free ones to yield
                busy_if_devices(evict=True)
            time.sleep(min(.1, remaining))


DEFAULT_UP_TIMEOUT = CU.DEFAULT_UP_TIMEOUT
DEFAULT_UI_TIMEOUT = CU.DEFAULT_UI_TIMEOUT
up_readiness_budget = CU.up_readiness_budget

_LANG_RE = r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}'
_LOCALE_RE = r'[A-Za-z]{2,3}(_[A-Za-z0-9]{2,8}){0,3}'


_PROFILES = ('warm', 'lean')


def _profile_variant(a):
    """lab 2 t175: --profile warm|lean, or FROSTLINE_DEVICE_PROFILE when the flag is absent, = the variant token `lean` (warm adds
    none). The default is warm: the keyboard daemon starts after the first screen; lean leaves it to its first use. The
    document picker's extension and sharingd start on first use in both (ALPHA-KNOWN-ISSUES.md has the measurements). The
    profile is in `status` ('profile') and the session's variant."""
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
    if re.search(r'(^|\+)(%s)\.' % '|'.join(k for k, v in (('lang', lang), ('locale', loc)) if v), a.variant or ''):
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
            raise Fail('usage', str(e), next=ERR.Step('device', 'types')) from None
        a.variant = '+'.join(x for x in (a.variant, 'devicetype.' + prof['id']) if x)
        return _device_summary(prof, getattr(a, 'scale', None))
    m = re.search(r'(?:^|\+)devicetype\.([a-z0-9][a-z0-9-]{1,40})(?:$|\+)', a.variant or '')
    if m:
        try:
            prof = DEV.resolve_type(m.group(1), _devices_dir())
            return _device_summary(prof, getattr(a, 'scale', None))
        except ValueError as e:
            raise Fail('usage', str(e), next=ERR.Step('device', 'types')) from None
    try:
        prof = DEV.resolve_type(DEV.DEFAULT_ID, _devices_dir())
        return _device_summary(prof, getattr(a, 'scale', None))
    except ValueError:
        return None


def _app_for_device(app: str | Path, device_type_id: str | None, typed: list[str] | None = None, running: bool = False,
                    test: bool = False, tree: Path | None = None) -> None:
    """An app for iPhone only is refused on an iPad. A real iPad shows it in a window of an iPhone's size, which is not drawn here: across
    the whole screen it would be a picture that no iPad shows. Only an app that says iPhone and nothing else is refused: every other answer
    (none, a list in a form of its own) goes through. What to type instead is what was `typed` after `up`, with the device changed; without
    it, the app by its path. An iPad that is `running` has to go first. `test`: the app of a test run. TREE: the folder of the build that
    starts, where another one can lie under APP by now (frostline_appstage.launch_tree)."""
    if not device_type_id or DEV.resolve_type(device_type_id, _devices_dir()).get('idiom') != 'pad':
        return
    families = (H.read_app_plist(tree or Path(app)) or {}).get('UIDeviceFamily')
    families = families if isinstance(families, list) else [families]
    if families and all(str(f) == '1' for f in families):
        words = [str(app), '--device-type', DEV.DEFAULT_ID]
        given = typed or []
        for i, word in enumerate(given):
            if word == '--device-type' or word.startswith('--device-type='):
                words = [*given[:i], '--device-type', DEV.DEFAULT_ID, *given[i + (1 if '=' in word else 2):]]
        raise Fail('unsupported', '%s is made for iPhone only (UIDeviceFamily). An iPad shows such an app in a window of an iPhone\'s size, and '
                   'Frostline does not draw that window yet.' % Path(app).name,
                   next=ERR.Step(hint=f'the same command with --device-type {DEV.DEFAULT_ID}') if test else
                   ERR.start_again(f'with --device-type {DEV.DEFAULT_ID}', 'this device is an iPad') if running else _same_up_on_device(words, DEVICE))


def _app_for_test(a: argparse.Namespace, folder: str | Path, receipt: dict[str, Any]) -> None:
    """The question of `up`, for a test run: the app under test of a UI test, else the app the tests run in. A test bundle without an app has
    none. FOLDER, RECEIPT: what frostline_test.prepare made of the products."""
    target = receipt.get('ui_target')
    if target or receipt.get('hosted'):
        app = Path(target['path']) if target else Path(folder) / 'expanded' / receipt['app_name']
        kind = _device_type_variant(argparse.Namespace(device_type=getattr(a, 'device_type', None), variant=getattr(a, 'variant', None)))
        _app_for_device(app, (kind or {}).get('id'), test=True)


def _device_summary(prof: dict[str, Any], scale: int | str | None) -> dict[str, Any]:
    """session.json's device_type of a profile. A scale above the device's own is refused: no such device has that screen."""
    own = int(prof['screen']['scale'])
    if scale and int(scale) > own:
        raise Fail('usage', f"{prof.get('name') or prof['id']} has a {own}x screen; --scale {int(scale)} is more than it has",
                   next=ERR.Step(hint=f'the same command with --scale {own}, or without --scale'))
    return DEV.profile_summary(prof, scale=scale)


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


def _asked_runtime(a: argparse.Namespace) -> str | None:
    """The setup key of the iOS runtime this call's app is for, None for the default one: `up --runtime`; for a call that takes no
    --runtime (relaunch, a flow) the one the running device has, its variant token runtime.KEY."""
    if hasattr(a, 'runtime'):
        return a.runtime
    s = read_session() or {}
    if s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return None
    return next((w[8:] for w in (s.get('variant') or '').split('+') if w.startswith('runtime.')), None)


def _resolve_caller_app(a, name):
    runtime = _asked_runtime(a)   # whose Settings app `settings` is
    if route := getattr(a, '_core_registry_app', None):
        if name == getattr(a, '_member_app_snapshot', None):
            return name
        hit = H.resolve_registry_app(CFG, name, runtime)
        if hit is None and route == 'relaunch':
            raise Fail('not-found', 'no added app matches --app', next=ERR.Step('app', 'list'))
        return hit
    if IN_RUN:
        return H.resolve_registry_app(CFG, name, runtime)
    return H.resolve_app(CFG, name, runtime=runtime)


# Pass the current CLI state and operations to the warm-pool module.
@_cache
def _warm_cli():
    from frostline_warm_pool import CLI as WarmPoolCLI

    return WarmPoolCLI(lambda: dict(
        ADMIT_ASK_S=ADMIT_ASK_S, AGENT_ROOT=AGENT_ROOT, APPS=APPS, BG_DEVICE=BG_DEVICE, CANON=CANON, CFG=CFG,
        DEFAULT_UI_TIMEOUT=DEFAULT_UI_TIMEOUT, DEFAULT_UP_TIMEOUT=DEFAULT_UP_TIMEOUT, DEVICE=DEVICE,
        DEVICE_MAX=DEVICE_MAX, DEVICE_RAM_GB=DEVICE_RAM_GB, Fail=Fail, H=H, LAUNCH_LOCK=LAUNCH_LOCK, LS_DEVICE=LS_DEVICE,
        PRESSURE_WAIT_S=PRESSURE_WAIT_S, R=R,
        RAM_RESERVE_GB=RAM_RESERVE_GB, RECIPE=RECIPE, RELAUNCH_MIN_REMAINING_S=RELAUNCH_MIN_REMAINING_S, STATE=STATE,
        _boot_id=_boot_id, _capacity_why=_capacity_why, _pool_slot_why=_pool_slot_why, _pool_store_why=_pool_store_why, _room_why=_room_why,
        _claim_bound_check=_claim_bound_check, _claim_localhost=_claim_localhost, _claimed_localhost=_claimed_localhost,
        _clear_keychain=_clear_keychain,
        _device_trust_roots=_device_trust_roots, _holders=_holders, _launch_lock=_launch_lock,
        _launch_module=_launch_module, _webgl_saved=_webgl_saved, _mem_available_gb=_mem_available_gb,
        _pool_cancel_request=_pool_cancel_request,
        _pool_cgroup_headroom_gb=_pool_cgroup_headroom_gb, _pool_discard=_pool_discard, _pool_epoch=_pool_epoch,
        _pool_lock=_pool_lock, _pool_memory=_pool_memory, _pool_psi_some10=_pool_psi_some10,
        _pool_decision_why=_pool_decision_why, _pool_reclaim_path=_pool_reclaim_path, _pool_refill_decision=_pool_refill_decision,
        _pool_line_why=_pool_line_why, _pool_refill_once=_pool_refill_once, _pool_request_path=_pool_request_path,
        _pool_should_yield=_pool_should_yield, _pool_staged_app=_pool_staged_app, _pool_standbys=_pool_standbys,
        _pool_wait_gone=_pool_wait_gone, _pool_wait_standby=_pool_wait_standby, _pool_withdraw=_pool_withdraw, _proc_start_wall=_proc_start_wall,
        _process_age_s=_process_age_s, _resolve_caller_app=_resolve_caller_app, _session_bound_end=_session_bound_end,
        _session_device=_session_device, _standby_decisions=_standby_decisions, _standby_expire=_standby_expire,
        _standby_idle_s=_standby_idle_s, _standby_lock=_standby_lock, _standby_refusal=_standby_refusal,
        _standby_rules_key=_standby_rules_key, _standby_stop=_standby_stop, _up_warm=_up_warm,
        _warm_env_settings=_warm_env_settings, _warm_given=_warm_given, _net_fakes_waiting=_net_fakes_waiting,
        _warm_kit_id=_warm_kit_id, _warm_mismatch=_warm_mismatch, _warm_trust_digest=_warm_trust_digest,
        app_data_clear=app_data_clear, app_data_device=app_data_device, app_data_holder=app_data_holder, capacity_check=capacity_check, claim_shown=claim_shown,
        show_to_tree=show_to_tree, hide_from_tree=hide_from_tree, metal_refused=metal_refused,
        app_data_store=app_data_store, launch_up=_launch_up, control_dir=control_dir, control_write=control_write,
        device_budget=device_budget, down_mismatch=down_mismatch, host_timezone=host_timezone,
        launch_controller_done=launch_controller_done, live_sessions=live_sessions, own_app_run=own_app_run,
        parser=parser, phases=phases, read_session=read_session, reap_leftovers=reap_leftovers, release_dead_mounts=release_dead_mounts, stage_app=stage_app,
        stop_by_brief=stop_by_brief, stop_run=stop_run, supervisor_alive=supervisor_alive,
        write_session=write_session,
        read_session_raw=read_session_raw,
    ))


def _warm_call(name: str, *args: object, **kwargs: object) -> Any:  # noqa: ANN401 - legacy warm-pool callbacks have different results
    import frostline_warm_pool

    return getattr(frostline_warm_pool, name)(_warm_cli(), *args, **kwargs)


# the warm-pool module's functions as this CLI calls them (_warm_call binds the CLI)
(_claim_bound_check, _claim_ui_deadline, _device_trust_roots, _pool_cancel_request, _pool_cgroup_headroom_gb, _pool_discard,
 _pool_decision_why, _pool_epoch, _pool_evict_for_capacity, _pool_line_why, _pool_lock, _pool_memory, _pool_psi_some10,
 _pool_reclaim_path, _pool_refill, _pool_refill_decision, _pool_refill_once, _pool_request_path, _pool_should_yield, _pool_staged_app,
 _pool_standbys, _pool_up, _pool_wait_gone, _pool_wait_standby, _pool_withdraw, _proc_start_wall, _process_age_s, _session_bound_end,
 _standby_decisions, _standby_expire, _standby_idle_s, _standby_lock, _standby_profile_decisions, _standby_refusal,
 _standby_rules_key, _standby_stop, _standby_variant_refused, _supervise_standby, _up_warm, _warm_env_settings, _warm_given,
 _warm_kit_id, _warm_mismatch, _warm_pool_args, _warm_trust_digest) = (_warm_partial(_warm_call, n) for n in (
    '_claim_bound_check', '_claim_ui_deadline', '_device_trust_roots', '_pool_cancel_request', '_pool_cgroup_headroom_gb',
    '_pool_discard', '_pool_decision_why', '_pool_epoch', '_pool_evict_for_capacity', '_pool_line_why', '_pool_lock', '_pool_memory',
    '_pool_psi_some10', '_pool_reclaim_path', '_pool_refill', '_pool_refill_decision', '_pool_refill_once', '_pool_request_path',
    '_pool_should_yield', '_pool_staged_app', '_pool_standbys', '_pool_up', '_pool_wait_gone', '_pool_wait_standby',
    '_pool_withdraw', '_proc_start_wall', '_process_age_s', '_session_bound_end', '_standby_decisions', '_standby_expire',
    '_standby_idle_s', '_standby_lock', '_standby_profile_decisions', '_standby_refusal', '_standby_rules_key',
    '_standby_stop', '_standby_variant_refused', '_supervise_standby', '_up_warm', '_warm_env_settings', '_warm_given',
    '_warm_kit_id', '_warm_mismatch', '_warm_pool_args', '_warm_trust_digest'))


def _launch_up(a):
    """a launch inside another command, a flow's launchApp or a test's: no person's `up`, so whose localhost the app has stays as it was"""
    from frostline_commands import up_effects

    a._by_frostline = True
    return up_effects.execute(a, CommandHost(globals(), entry_file=CLI_FILE))


def _claim_localhost(a: argparse.Namespace, s: dict[str, Any]) -> str | None:
    """why the ready phone of record S cannot serve the launch A, as to whose localhost it has, or None. It has what it was started with, which
    is not always what the account's file says now, nor what this app was given (a launch of our own)."""
    from frostline_commands import up_effects

    host, app = CommandHost(globals(), entry_file=CLI_FILE), getattr(a, 'app', None)
    if app is None and getattr(a, '_by_frostline', False) and getattr(a, 'target', None):
        app = _resolve_caller_app(a, a.target)
    own = up_effects.whose_localhost(a, host, app).own
    if own == ('ownlocalhost' in (s.get('variant') or '').split('+')):
        return None
    return 'this launch has a localhost of its own, the standby has the machine\'s' if own else \
        'the standby has a localhost of its own, this launch has the machine\'s'


def _claimed_localhost(a: argparse.Namespace, app: str) -> None:
    """A launch that takes a ready phone says as much about APP as one that starts its own."""
    from frostline_commands import up_effects

    host = CommandHost(globals(), entry_file=CLI_FILE)
    up_effects.keep_localhost(a, host, up_effects.whose_localhost(a, host, app))


def up_poll_verdict(s, sid, supervisor_running):
    """L4-0250: what one poll of `up` means. 'stop' ends the wait; 'orphan_reads' / 'foreign_reads' are transient reads to
    ignore while the supervisor this up started (its Popen) still runs; 'wait' keeps polling.
    - orphaned: read_session()'s liveness rule missed a supervisor that is in fact running (the build stream's 1 in 3,541).
    - foreign: the file holds another session's record."""
    if supervisor_running and s.get('id') not in (None, sid):
        return 'foreign_reads'
    if supervisor_running and s.get('orphaned'):
        return 'orphan_reads'
    if s.get('state') in ('ready', 'failed', 'ended', 'launch-pending') or (s.get('state') == 'standby' and s.get('standby')):   # lab 3 v193
        return 'stop'
    if not supervisor_running and s.get('state') != 'ready':
        return 'stop'
    return 'wait'


def supervisor_merge(sid, s, kw, expect=None):
    """L4-0250: the supervisor's session update. It merges into the record as stored (never read_session()'s orphan view), and
    only while the record is still this session's: a supervisor that outlives its session must not overwrite the next one's.
    While the core is down the write is buffered and replayed (root ruling 1), EXPECT checked at the replay. Returns True when
    it wrote or buffered."""
    wrote = SS.supervisor_merge(SS.key(DEVICE), sid, kw, expect)
    s.update(kw)
    with contextlib.suppress(SS.SessionStoreError):
        if (cur := read_session_raw() or {}).get('id') == sid:
            s.update(cur)
    return wrote


def no_picture_why(s: dict[str, Any]) -> dict[str, Any]:
    """tooling r8: what the record of a start without a picture says of the reason: dyld's own words when the app is gone, the kit's while it runs"""
    return _no_picture(s, early_exit_loader_line(s) if s.get('app_exited_before_ui') else early_exit_loader_line(s, ERR.kit_row_line))


def early_exit_loader_line(s, said=ERR.loader_line):
    """tooling r8: (dyld's complaint, what to do) from the stderr of the app this session launched, or (None, None). The
    Bitwarden case: `up` said only "app exited before first UI"; "code signature invalid" was in logs --native.
    SAID: another reader of that text (ERR.kit_row_line)."""
    try:
        run = Path(s['app_run']) if s.get('app_run') else own_app_run(s)
        if run is None:
            return None, None
        import frostline_runs as FRU
        text = FRU.read_guest_file(run / 'stderr.log', 4 << 20).decode('utf-8', 'replace')   # the loader speaks first: the head is enough
        return said(text)
    except (OSError, KeyError, TypeError):
        return None, None


def launch_failed_reason(s, proc, run):
    """L4-0250: every launch-failed says why. The supervisor's reason when it wrote one; else read_session()'s orphan verdict;
    else what the CLI can see (the supervisor's exit status, the session state) and where to look."""
    if s.get('reason'):
        return s['reason']
    rc = proc.poll() if proc is not None else None
    if s.get('orphaned'):   # MEASURED 12-18: a refused device read only "supervisor exited before cleanup"; its unit's refusal says why
        import frostline_launch as FLA  # SEC-2632 F1: the unit this session named
        if (refused := FLA.launch_refused(FLA.state_root(), s.get('unit'))) and refused.get('reason'):
            return refused['reason']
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


def launch_controller(s):
    """SEC-2632 F1: the controller of session S's own launch unit (frostline_launch.launch_controller: from the unit the supervisor
    recorded, never what RUN/run/launch.stdout says), None until launch.py made it"""
    import frostline_launch as FLA
    found = FLA.launch_controller(FLA.state_root(), s.get('unit')) if isinstance(s, dict) else None
    return Path(found[0]) if found else None


def controller_file(s, name, limit=1 << 16, tail=False):   # SEC-2668 NIT-4: through the controller's descriptor, or None
    import frostline_launch as FLA
    return FLA.read_controller(FLA.state_root(), s.get('unit') if isinstance(s, dict) else None, name, limit, tail)


def launch_unit(s):   # SEC-2632 F1: the recorded unit once launch.py made its controller (no launch.stdout); that is before systemd-run: no cgroup yet
    return s.get('unit') if launch_controller(s) else None


def own_app_run(s):
    """lab 4 L4-0097: this session's native app run (its controller's app.stdout names the run, launch_controller), or None.
    With concurrent devices "the newest run since t_up" may be another device's."""
    raw = controller_file(s, 'app.stdout')
    if raw is None:
        return None
    try:
        p = Path(raw.decode(errors='replace').splitlines()[0].strip())
        return p if p.is_dir() else None
    except (OSError, IndexError, ValueError):
        return None


def _app_run_since(t0):
    try:
        cands = [p for p in (R / 'launch/r').iterdir() if p.is_dir() and _run_created(p) >= t0 - 2 and (p / 'stderr.log').exists()]
    except OSError:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def cmd_test_step(a):
    from frostline_commands import lifecycle

    _core_step_only('_test-step')
    return lifecycle.test_step(a, CommandHost(globals(), entry_file=CLI_FILE))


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



def boot_breakdown(s, home_wall):
    run_dir = Path(s['run']) / 'run'
    ph, tl = phases(run_dir), timeline(run_dir, app_executable(s))
    t0 = s['t_up']

    def rel(x):
        return round(x - t0, 2) if x else None
    b = {'t0': "the launch step's own start, after the command and the service's part", 'dns_build_start': rel(ph.get('dns-build-start')), 'dns_build_done': rel(ph.get('dns-build-done')),
         'precheck_done': rel(ph.get('precheck-done')), 'launch_start': rel(ph.get('launch-start')),
         'darlingserver': rel(tl.get('darlingserver')), 'app_stderr_open': rel(tl.get('stderr-open')),
         'evaluate_js': rel(tl.get('marker:evaluateJavaScript')), 'first_ui': rel(tl.get('first-ui-frame')),
         'home_ready': rel(home_wall)}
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
    preparation = {}
    for line in (controller_file(s, 'app.stderr', 128 * 1024) or b'').decode(errors='replace').splitlines():
        if line.startswith('frostline-preparation '):
            try:
                mark = json.loads(line.partition(' ')[2])
                preparation[mark['stage']] = float(mark['elapsed_s'])
            except (KeyError, TypeError, ValueError):
                continue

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



def _finish_unready_launch(s, sid, run, proc, stop_file, started, update):
    from frostline_shutdown import wait_for_launch_stop

    errors = []

    def remember_prefix() -> None:
        try:
            log = (run / 'run-sh.log').read_text(errors='replace')
        except OSError:
            return
        partial = re.search(r'^prefix=(\S+)', log, re.M)
        if partial:
            prefix = partial.group(1)
            s['prefix'] = prefix
            update(prefix=prefix, frames=prefix + '/frames')

    def escalate(sig):
        remember_prefix()
        try:
            reap_leftovers(s)
        except Fail as error:
            errors.append(f'{sig}: {error}')
            update(launcher_cleanup_errors=list(errors))

    _trace_abort(s)
    alive = proc.poll() is None
    detail = failure_detail(run)
    if stop_file.exists():
        kind, reason, state = 'stopped-by-down', 'down stopped the launch before its prefix', 'stopping'
    elif alive:
        age = time.monotonic() - started
        kind, reason, state = 'launch-prefix-timeout', f'launch-prefix still running (pid {proc.pid}, age {age:.1f} s): {detail}', 'launch-pending'
    else:
        kind, reason, state = 'launch-prefix-exit', f'run.sh exited before the launch prefix: {detail}', 'stopping'
    log_next = ERR.Step('report', '--run', sid, '--out', '.')
    if kind == 'launch-prefix-exit' and (held := ERR.bonjour_port_held(detail)):
        reason, log_next = held
    if state == 'launch-pending':
        log_next = ERR.Step('report', '--run', sid, '--out', '.', hint='then take the device down if you started it')
    s['reason'] = reason
    update(state=state, reason=reason, failure_kind=kind, **ERR.failure_fields(log_next, DEVICE))
    stopped = stop_file.exists()
    cleanup_failed = False
    try:
        remember_prefix()
        stopped = wait_for_launch_stop(proc, stop_file, escalate)
    except (OSError, subprocess.TimeoutExpired) as error:
        errors.append(f'process group: {error}')
        update(launcher_cleanup_errors=list(errors))
    finally:
        try:
            remember_prefix()
            _supervise_end(s, proc, stop_file, update, terminal_state='ended' if stopped else 'failed',
                           require_clean=True, wait_timeout=5)
        except (Fail, OSError, subprocess.TimeoutExpired) as error:
            cleanup_failed = True
            errors.append(f'teardown: {error}')
            update(state='failed', ended=time.time(), runsh_exit=proc.poll(),
                   failure_kind='failed-cleanup', reason=f'launch cleanup failed: {error}',
                   launcher_cleanup_errors=errors)
        finally:
            with contextlib.suppress(OSError):
                stop_file.unlink()
    return 0 if stopped and not cleanup_failed else 8


def _keep_last_picture(s: dict, run: Path) -> str | None:
    """The screen as the ended app left it, upright, as RUN/last-picture.png (its path): frames/ goes when the device does. The
    launch's first picture when nothing is on the screen any more; None without either."""
    import frostline_runs as FRU
    try:
        w, h = screen_size(s)
        for path in (frames(s) / 'display.rgba', run / 'run/first-presented.rgba'):
            raw = FRU.read_guest_file(path, w * h * 4 + 1)
            body = raw[STATUS_ROWS * w * 4:]
            if len(raw) == w * h * 4 and body != body[:4] * (len(body) // 4):
                break
        else:
            return None
        rgba, w, h = interface_frame(raw, scene_orientation(s), (w, h))
        kept = run / 'last-picture.png'
        OA.write_beneath(run.parent, kept, png_bytes(rgba, w=w, h=h), 0o600)
        return str(kept)
    except (OSError, KeyError, ValueError):   # no picture is no reason to say less about the crash
        return None


def _how_app_ended(s: dict, pid: int, app_run: object) -> dict:
    """how app process PID, which is gone, ended, by its log: the record's app_exit"""
    import frostline_runs as FRU
    try:
        exit_ = FRU.app_exit(dict(s, app_run=str(app_run) if app_run else None), pid, app_exit_scrubber(s), reaped_before=FRU.pid_reaped(pid, s))
    except Exception as e:   # as _record_dead_app: a line the app shaped never stops the supervisor
        exit_ = {'pid': pid, 'read_error': type(e).__name__}
    return dict(exit_, verified=True)


def _ended_before_picture(s: dict) -> dict:
    """what the record says of an app that ended before it drew anything: {} when nothing is known of its process, or a step of ours failed"""
    import frostline_runs as FRU
    try:
        pid = int(FRU.read_guest_file(Path(s['frames']) / 'client-pid.txt', 64))
    except (OSError, ValueError, KeyError):
        return {}
    app_run = s.get('app_run') or own_app_run(s)
    if s.get('runner_error') or pid <= 1 or FRU.phone_died(s, app_run):
        return {}
    exit_ = _how_app_ended(s, pid, app_run)
    if not {'exit_signal', 'exit_status', 'read_error'} & set(exit_):
        return {}
    return {'app_exit': exit_, 'reason_ui': FRU.app_ended(pid, exit_, 'before its first picture')['what'], **({'app_run': str(app_run)} if app_run else {})}


def _no_picture(s: dict, loader: tuple) -> dict:
    """what the record says of a start without a first picture; LOADER: the line that says why, the loader's own or the kit's while the app
    runs, and what to do about it"""
    own = own_check_reason(s) if s.get('app_exited_before_ui') else None
    said = {'reason_ui': ERR.no_first_ui({**s, 'own_check': own}, loader[0]), **({'own_check': own} if own else {})}
    if loader[0]:
        return {**said, 'loader_line': loader[0], 'loader_next': loader[1]}
    return {**said, **_ended_before_picture(s)} if s.get('app_exited_before_ui') and not own else said   # the check ended the app: not its own end


def _app_ended_at_start(s: dict, proc: subprocess.Popen, stop_file: Path, update: Callable[..., None], run: Path, pid: int):
    """The app drew its first picture and ended before its start was finished. The session is kept as one whose app ended before any
    picture, and its record says at once how the app ended: `up` reads it when the state changes."""
    import frostline_runs as FRU
    app_run = s.get('app_run') or own_app_run(s)
    if died := FRU.phone_died(s, app_run):   # not the app's doing, and nothing is left that a relaunch could use
        update(state='failing', reason=died[1], failure_kind=died[0],
               **ERR.failure_fields(ERR.Step('autopsy', hint='it says what ended the phone; then up starts a new one'), DEVICE))
        stop_run(s, proc)
        return _supervise_end(s, proc, stop_file, update, terminal_state='failed') or 8
    if own := own_check_reason(s):   # as in _no_picture: the check ended the app
        how = {'own_check': own, 'reason_ui': 'app exited right after its first picture: ' + ERR.own_check_text(own)}
    else:
        exit_ = _how_app_ended(s, pid, app_run)
        how = {'app_exit': exit_, 'reason_ui': FRU.app_ended(pid, exit_, 'right after its first picture')['what']}
    now, boot, picture = time.time(), boot_breakdown(s, None), _keep_last_picture(s, run)
    update(state='ready', ui=False, ready_at=now, app_exited_before_ui=now, **({'last_picture': picture} if picture else {}), ready_confirm_until=None, boot=boot,
           **({'app_run': str(app_run)} if app_run else {}),   # with the state: autopsy, asked the moment `up` answers, reads the app's log by it
           **how,
           bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or now) + s['app_seconds'] + int((s.get('queue') or {}).get('waited_s') or 0)))
    SS.boot_write(run.name, boot)
    return supervise_tail(s, proc, stop_file, update, run, None)


def _supervise_app_ready(s: dict, proc: subprocess.Popen, stop_file: Path, update: Callable[..., None],
                         run: Path, deadline: float, boost: LaunchBoost | None = None):
    watch = ReadyWatch(s, grace=60.0)
    claim_deadline = deadline if (s.get('standby') or {}).get('claimed_at') else math.inf
    limit = min(time.time() + 120, claim_deadline)
    gone = _wait_app_ready(watch, proc, stop_file, limit, claim_deadline, on_candidate=update, boost=boost,
                           ended=None if s.get('xct') else AppEnded(s))   # a test runner ends when its tests have run: that is no crash
    if boost:
        boost.end()
    if gone is not None and not stop_file.exists():
        return _app_ended_at_start(s, proc, stop_file, update, run, gone)
    home_wall = watch.ready()
    update(ready_by=watch.by or 'timeout', ready_detail=watch.detail,
           ready_wait_ms=watch.ready_wait_ms,
           **({'ready_reason': watch.reason} if watch.reason else {}),
           **({'ready_hold': watch.hold_config} if watch.hold_started else {}))
    if home_wall is None and watch.deferred_candidate is not None:
        return supervise_tail(s, proc, stop_file, update, run, None)
    ctx = None
    for _ in range(40):   # lab 2 wave 1b (H13): as the fixture path, wait up to 10 s for the context id
        if claim_deadline != math.inf and (time.time() >= limit or stop_file.exists()):
            break
        ctx = context_id(Path(s['frames']))
        if ctx:
            break
        time.sleep(0.25)
    _claim_bound_check(s, stop_file, update)
    if stop_file.exists():
        return supervise_tail(s, proc, stop_file, update, run, None)
    boot = boot_breakdown(s, home_wall)
    milestones = boot['milestones']
    if watch.deferred_candidate is not None and 'ui-ready' in milestones:
        milestones['ui-ready-candidate'] = milestones.pop('ui-ready')
        if watch.by == 'ui-ready':
            milestones['ui-ready'] = boot['home_ready']
    if watch.ready_wait_ms is not None:
        boot['ready_wait_ms'] = watch.ready_wait_ms
        if watch.reason:
            boot['ready_reason'] = watch.reason
    update(state='ready', ui=True, ready_at=time.time(), home_wall=home_wall, home_sha=watch.sha, boot=boot,
           context=ctx, ready_confirm_until=None, **_control_due(s),
           bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'] + int((s.get('queue') or {}).get('waited_s') or 0)))
    SS.boot_write(run.name, boot)
    return supervise_tail(s, proc, stop_file, update, run, None)


def cmd_supervise(sid, step=None, resume_fd=None, resume_sha256=None, overlay_source=None):
    SUPERVISED[:] = [sid, SS.key(DEVICE)]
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
    SS.hold()
    import atexit
    atexit.register(SS.drain)
    s = read_session()
    assert s and s['id'] == sid, 'session mismatch'
    run = Path(s['run'])
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)   # `down`'s stop marker goes here; `add`'s launch can be a new account's first need of it
    stop_file = STATE / ('stop-' + sid)
    if stop_file.exists():   # lab 3 v198 (REVIEW-1266 P1-4): a down or discard accepted before this supervisor ran: honour it
        supervisor_merge(sid, s, {'state': 'ended', 'ended': time.time(), 'reason': 'stopped before the launch started'})
        return
    if G.channel_lost():   # nothing has started yet: no phone is left that no record names or that answers nobody
        with contextlib.suppress(KeyError, OSError):   # no runner comes to read this launch's secrets and delete them
            os.unlink(os.environ['FROSTLINE_LAUNCH_SECRETS'])
        supervisor_merge(sid, s, {'state': 'ended', 'ended': time.time(), 'reason': G.CHANNEL_LOST})
        _trace_abort(s)
        return

    def update(expect=None, **kw):
        return supervisor_merge(sid, s, kw, expect)   # L4-0250
    recipe_sha = s['recipe_sha256']
    env = dict(os.environ, RECIPE=str(RECIPE), RECIPE_SHA=recipe_sha, OS_ACTIVITY_MODE='disable',
               CANON3_VARIANT=s['variant'], APP_SECONDS=str(s['app_seconds']), CANON3_CENSUS='0',
               RUN_VARIANT=str(CANON / 'runner/run.sh'), FRONT_GZIP='1')
    env.pop('FROSTLINE_LOCK_FD', None)
    app = s.get('app')
    if app:   # lab 2 wave 1 (H11): a generic app input
        env.update(APP_DIR=app['dir'], APP_RECEIPT_SHA=app['receipt_sha256'],
                   FROSTLINE_UI_MARKER='ms:did-finish-launching', APP_MATCH='%s/%s' % (app['app_name'], app['executable']))
    else:   # canon4.11 H13: the lab harness's app fixture: it names its own launch environment
        f = fixture(s)
        if f:
            env.update(f.launch_env(), FROSTLINE_FIXTURE=f.__file__)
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
        env.pop('FROSTLINE_DEVICE_DATA', None)
        run_argv += ['off', overlay_source]
    started = time.monotonic()
    import frostline_unit as FUN
    # root ruling 5: the launch unit is named and recorded before anything is spawned, so `down` finds it even when run.sh or
    # this supervisor is killed at any point after
    env['FROSTLINE_LAUNCH_UNIT'] = unit = FUN.new_name()
    update(unit=unit, supervisor_pid=os.getpid(), supervisor_ino=SS.pidfs_inode(os.getpid()), supervisor_t=time.time(),
           supervisor_cli=str(Path(CLI_FILE).resolve()), stop_dir=str(STATE))   # the supervisor records itself: an `up` client killed before its own write left a ready session no judge counted
    proc = subprocess.Popen(FUN.in_helper_scope(unit, 'run', run_argv),
                            stdout=runlog, stderr=runlog, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    update(runsh_pid=proc.pid)
    def launch_prefix() -> str | None:
        match = re.search(r'prefix=(\S+) build_sha=(\S+)', (run / 'run-sh.log').read_text(errors='replace'))
        return match.group(1) if match else None

    prefix = None
    while time.monotonic() - started < 60 and not stop_file.exists():
        prefix = launch_prefix()
        if not s.get('prefix'):
            # run.sh names its prefix before it mounts on it: recorded at once, so that the mounts have an owner record
            # also when this supervisor and the runner are killed before the launch is ready for the line below.
            named = re.search(r'^prefix=(\S+)$', (run / 'run-sh.log').read_text(errors='replace'), re.M)
            if named:
                update(prefix=named.group(1))
        if prefix or proc.poll() is not None:
            break
        time.sleep(0.1)
    if not prefix:
        prefix = launch_prefix() if not stop_file.exists() else None
    if not prefix:
        return _finish_unready_launch(s, sid, run, proc, stop_file, started, update)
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
    subprocess.Popen(FUN.in_helper_scope(unit, 'sample', ['bash', str(CANON / 'tools/sample.sh'), prefix, str(run / 'sample.jsonl'), '15']),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True,
                     env=env)
    _frame_logs_start(prefix, run)   # frames/*.stderr follow into RUN/frames-logs from here on (they are gone at teardown)
    if s.get('standby'):   # lab 3 v193 (Wave 2C): state standby until an `up` claims the device (v197: no flag), then on as a normal up
        if not _supervise_standby(s, proc, stop_file, update):
            return supervise_tail(read_session() or s, proc, stop_file, update, run, None)   # down (or the end) before any claim; keeps its reason
        s = read_session() or s   # the claim named the app
        app = s.get('app')
        env['APP_MATCH'] = '%s/%s' % (app['app_name'], app['executable'])
    tl_path = run / 'run' / 'timeline.jsonl'
    first_ui = None
    deadline = (_claim_ui_deadline(s, time.time()) if (s.get('standby') or {}).get('claimed_at')   # lab 3 v198 (P2-9)
                else time.time() + (s.get('ui_timeout') or 300))
    boost = LaunchBoost(s)
    while time.time() < deadline and proc.poll() is None and not stop_file.exists():
        if not boost.tick() and DEVICE:
            _repin_follow(s['id'])   # canon4.20 goal 3: moved while booting
        ev = timeline(run / 'run')
        if 'first-ui-frame' in ev:
            first_ui = ev['first-ui-frame']
            break
        if 'marker:kit-row' in ev:   # a row of this kit is wrong for this iOS and a check refused it: no picture comes
            break
        if not stop_file.exists() and end_refused_launch(s, proc, update):   # lab 7 12-07: the spawn was refused
            return 8
        if s.get('queue_s'):   # up --queue: in line for a team box's slot, the first-UI clock waits (ARBITER.md "The queue")
            import frostline_launch as FLA
            deadline = FLA.queue_turn(s, FLA.state_root(), update, deadline)
        ctl_done = launch_controller_done(s)   # canon4.10 H13: the launch unit's worker ended before any UI: stop waiting
        if ctl_done is not None:
            update(app_exited_before_ui=time.time(), runner_error=ctl_done)
            _keep_launch_helper_logs(s, run)   # DJ trace audit: the failed helper's own stderr stays in the run record
            break
        if app and (Path(s['frames']) / 'client-pid.txt').exists() and app_pid(s) is None:
            time.sleep(2)
            if app_pid(s) is None:   # generic app exited before its first UI (e.g. dyld): stop waiting
                update(app_exited_before_ui=time.time())
                break
        time.sleep(0.25)
    if first_ui is None:
        _trace_abort(s)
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
        boost.end()
        s = read_session() or s
        boot = boot_breakdown(s, None)
        update(state='ready', ui=False, ready_at=time.time(), boot=boot, **no_picture_why(s), **_control_due(s),
               bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'] + int((s.get('queue') or {}).get('waited_s') or 0)))
        SS.boot_write(run.name, boot)
        ra = readahead_dir() if overlay_source is None else None   # lab 4 L4-0051: stock pages touched up to first UI
        if ra is not None and s.get('prefix'):
            app_key = readahead_key((s.get('app') or {}).get('source'))
            subprocess.Popen([sys.executable, '-B', '-I', str(READAHEAD_TOOL), READAHEAD_RECORD, str(ra / (app_key + '.marshal')), s['prefix']],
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
        return _supervise_app_ready(s, proc, stop_file, update, run, deadline, boost)
    boost.end()
    watch = HomeWatch(s)   # the lab fixture's session (its harness's criteria)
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
        app_runs = sorted((p for p in (R / 'launch/r').iterdir() if p.is_dir() and _run_created(p) >= s['t_up'] - 2),
                          key=_run_created)
        app_run = str(app_runs[-1]) if app_runs else None
    boot = boot_breakdown(s, home_wall)
    boot['home_pixel'] = round(watch.pixel - s['t_up'], 2) if watch.pixel else None
    boot['home_tree'] = round(watch.tree - s['t_up'], 2) if watch.tree else None
    update(state='ready', ready_at=time.time(), home_wall=home_wall, home_sha=home_sha, context=ctx, app_run=app_run,
           boot=boot, bound_end=_session_bound_end(s, (phases(run / 'run').get('launch-start') or time.time()) + s['app_seconds'] + int((s.get('queue') or {}).get('waited_s') or 0)))
    SS.boot_write(run.name, boot)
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
        return ['nice', '-n', '10', sys.executable, '-B', str(Path(CLI_FILE).resolve().with_name('appdata.py')),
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
    """Read a guest reply through the guest-file helper: no link, no FIFO, never past the cap."""
    import frostline_runs as FRU
    data = FRU.read_guest_file(path, limit + 1)
    if not data:
        raise OSError('device reply missing, refused or empty')
    if len(data) > limit:
        raise ValueError('device reply exceeded the read limit')
    try:
        parsed = json.loads(data)
    except RecursionError:   # '[' * 200000 is under the cap and breaks the decoder's stack
        raise ValueError('device reply nests too deep') from None
    if not isinstance(parsed, dict):
        raise ValueError('device reply is not a JSON object')
    return parsed


def _control_session_key(s, pid):
    return json.dumps([s['id'], s.get('boot_id'), s.get('t_up'), pid], separators=(',', ':'))


def _controlled(s: dict[str, Any]) -> bool:
    """whether a control server is to come for this session: only the core's control channel carries one"""
    return bool(INSTALLED and s.get('frames') and G.channel_fd() is not None)


def _control_record(s):
    """The device control server the parked Go supervisor runs for this session (resident-worker ctrlserver.go), or None.
    It serves only the core's control channel (the park record's ctrl_fd, handed to this supervisor at spawn): no endpoint,
    no peer reads. A
    supervisor no core step started has no channel and no server. The key carries this PID, which the exec keeps."""
    if not _controlled(s):
        return None
    try:
        app_scale = int(session_device_type(s).get('scale') or 3)   # native capture's scale 0: the scale the app sees
    except (OSError, KeyError, ValueError, TypeError):
        app_scale = 3
    w, h = screen_size(s)   # the device's own: the server refuses a frame of another size and a tap outside it
    return {'key': _control_session_key(s, os.getpid()), 'state': str(session_folder(s)),
            'app_scale': app_scale if app_scale in (1, 2, 3) else 3,
            'session_key': (SUPERVISED[0] == s['id'] and SUPERVISED[1]) or SS.key(DEVICE), 'sid': s['id'],
            't_up': s.get('t_up'), 'frames': str(s['frames']), 'text_timeout_s': float(text_cmd_timeout()),
            'screen_w': w, 'screen_h': h}


def _control_due(s: dict[str, Any]) -> dict[str, Any]:
    """What a ready record says of the server that answers `look` and `tap`: it starts when this supervisor parks, about half a second
    after the app is ready, and the core calls the phone ready once that server serves (domain/status EffectiveState). Nothing for a
    supervisor that never serves; a kit before this line wrote none, and its record reads as it always did."""
    return {'control_due': True} if _controlled(s) else {}


def supervise_tail(s, proc, stop_file, update, run, watch, park=True, psave_state=None):
    release_free_heap()   # the first statement (test_heap_trim): the trim runs as the supervisor settles
    return _supervise_tail(s, proc, stop_file, update, run, watch, park=park, psave_state=psave_state)


def _supervise_tail(s, proc, stop_file, update, run, watch, park=True, psave_state=None):
    from frostline_forward import listing, repair_names
    import frostline_watch as FW
    psave = _PeriodicSave(s, run)
    if psave_state:   # back from a parked Go supervisor that hit a panic: its periodic save state carries over
        _psave_adopt(psave, psave_state)
    prefix, forward_dir = s.get('prefix'), _forward_dir()
    listing(forward_dir)  # sweep records from previous sessions before parking in Go
    own = None if s.get('app_run') else own_app_run(s)   # canon4.18: every session's own run first
    if not s.get('app_run') and (DEVICE or own):   # lab 4 L4-0097
        if own:
            update(app_run=str(own))
    elif not s.get('app_run'):
        app_runs = sorted((p for p in (R / 'launch/r').iterdir() if p.is_dir() and _run_created(p) >= s['t_up'] - 2),
                          key=_run_created)
        if app_runs:
            update(app_run=str(app_runs[-1]))
    boot = s.get('boot') or {}
    late = time.time() + 60   # keep timing the criterion that was not met yet (boot record only)
    next_b = 0.0
    import frostline_runs as FRU

    app_pfd = {'pid': None, 'fd': None, 'ticks': None, 'sig': None}
    turned = False   # an app ended or came up: a relaunch may be under way, or left by its command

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
        nonlocal turned
        if not hasattr(os, 'pidfd_open') or rp is None:
            return
        try:
            pid = int(rp.read_text().strip())
        except (OSError, ValueError):
            _close_app_pfd()
            return
        here = FRU.process_of(s, pid) if pid > 1 else None   # pid is what the device calls it, and stays that in the record
        if here is None:
            _close_app_pfd()
            return
        ticks = _start_ticks(here)
        if ticks is None:
            _close_app_pfd()
            return
        if app_pfd['fd'] is not None and app_pfd['pid'] == pid and app_pfd['ticks'] == ticks:
            app_pfd['sig'] = sig
            return
        _close_app_pfd()
        try:
            fd = os.pidfd_open(here)
        except OSError:
            return
        if _start_ticks(here) != ticks or FRU.process_of(s, pid) != here:
            os.close(fd)
            return
        turned = True
        app_pfd.update(pid=pid, fd=fd, ticks=ticks, sig=sig)

    def record_app_exit(track=True):
        nonlocal turned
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
                known_pid, turned = app_pfd['pid'], True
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

    try:
      while proc.poll() is None:
        if state_watch is not None:
            state_watch.drain()
        record_app_exit()
        if turned:
            try:
                turned = not _relaunch_left(s)
            except Exception as e:   # as _record_dead_app: nothing of a relaunch ends the loop that keeps the device
                print(f'frostline: a relaunch was not settled: {type(e).__name__}: {e}', file=sys.stderr, flush=True)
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
                    SS.boot_write(run.name, boot)
            _exec_idle_check(s, stop_file, update)   # canon4.25 goal 6
            _claim_bound_check(s, stop_file, update)   # lab 3 v197
            psave.tick()
            if stop_file.exists() or FRU.unit_oom(s, update) or FRU.unit_ended(s, update):
                update(state='stopping')
                psave.finish()
                stop_run(s, proc)
                break
            if park:   # go-device-worker: after one full iteration the waits go to the Go worker (same PID)
                park = False
                why = _park_supervisor(s, proc, stop_file, run, psave, (app_pfd, state_watch, runsh_pfd))
                if why:
                    print('frostline-resident: supervisor stays in Python: %s' % why, flush=True)
                    if s.get('control_due'):   # nothing will answer look and tap: whoever waits for this phone is told so now
                        update(control_due=False, control_why=why)
            _tail_wait(5.0)
            continue
        if time.time() < late and (watch.pixel is None or watch.tree is None):
            watch.poll()
            if watch.pixel and watch.tree:
                boot['home_pixel'] = round(watch.pixel - s['t_up'], 2)
                boot['home_tree'] = round(watch.tree - s['t_up'], 2)
                update(boot=boot)
                SS.boot_write(run.name, boot)
        _exec_idle_check(s, stop_file, update)   # canon4.25 goal 6
        _claim_bound_check(s, stop_file, update)   # lab 3 v197
        psave.tick()
        if stop_file.exists() or FRU.unit_oom(s, update) or FRU.unit_ended(s, update):
            update(state='stopping')
            psave.finish()
            stop_run(s, proc)
            break
        watching_late = time.time() < late and (watch.pixel is None or watch.tree is None)
        _tail_wait(0.5 if watching_late else 5.0)
    finally:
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
    if last.get('pid') == pid and last.get('verified') is True and last.get('settled') is True:
        return pid
    current = read_session_raw() or {}
    if current.get('id') != s['id'] or current.get('state') != 'ready' or (known_pid is None and FRU.dead_app_pid(current) != pid):
        return pid
    relaunches = current.get('relaunches') or []
    if any(r.get('from_pid') == pid for r in relaunches) and relaunches[-1].get('pid') != pid:
        return pid   # `relaunch` ended this app, and has said ready for the next one since this step began
    scrub = app_exit_scrubber(current)
    reaped = FRU.pid_reaped(pid, current)   # looked at before the read
    try:
        got = FRU.app_exit(current, pid, scrub)
        if reaped and not got.get('settled') and ('exit_status' in got or 'exit_signal' in got):
            # SEC-2578 I-b: a clean end read once after the reap may be the app's own line, the launcher's receipt a few
            # microseconds behind it: one more read settles it
            time.sleep(0.1)
            got = FRU.app_exit(dict(current, app_exit=got), pid, scrub, reaped_before=True)
    except Exception as e:   # SEC-2578 S3: the app wrote that log; a line it shaped never stops the loop that records its end
        got = {'pid': pid, 'read_error': type(e).__name__}   # the same every time: recorded and logged once
    if own := own_check_reason(current):   # the runner says it before it ends the app
        got.update(killed_by=FRU.OWN_CHECK, own_check=own)
    evt = dict(got, verified=True)
    if evt != last:
        if 'read_error' in evt:
            print(f"frostline: the app (pid {pid}) exit log was not read: {evt['read_error']}", file=sys.stderr)
        # not when a relaunch has begun since the session was read: it ends this app, and the next one's session does not say so
        update(expect={'relaunch_t0': current.get('relaunch_t0')}, app_exit=evt)
    return pid


def _relaunch_left(s: dict) -> bool:
    """the relaunch that session S's record speaks of is settled when its command is gone; False: ask again (lifecycle.relaunch_left)"""
    cur = read_session_raw() or {}
    if cur.get('id') != s['id'] or cur.get('state') != 'relaunching':
        return True
    from frostline_commands import lifecycle
    return lifecycle.relaunch_left(CommandHost(globals(), entry_file=CLI_FILE), cur)


def _as_recorded(s: dict) -> dict:
    """session S as its record stands: a supervisor's own copy is from its last write, and a relaunch writes into the record alone"""
    with contextlib.suppress(SS.SessionStoreError):
        if (cur := read_session_raw() or {}).get('id') == s.get('id'):
            return {**s, **cur}
    return s


def _supervise_end(s, proc, stop_file, update, *, terminal_state='ended', require_clean=False, wait_timeout=240):
    """The supervisor's end of life after its loop (run.sh exited, or the stop path ran): wait for run.sh, end whatever the
    launch left, record state=ended."""
    import frostline_runs as FRU
    try:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=wait_timeout)
    finally:
        left, reaped = reap_leftovers(s)
    if not left:
        release_dead_mounts(s)
    from frostline_forward import listing
    listing(_forward_dir())
    if require_clean and left:
        raise Fail('cleanup-failed', 'launch processes survived cleanup', leftover=left)
    if not s.get('reason') and not stop_file.exists():   # REV-SEC-2513 F4: run.sh may exit before the loop saw the unit's memory kill
        FRU.unit_oom(s, update)
    update(state=terminal_state, ended=time.time(), runsh_exit=proc.poll(), leftover=left, reaped=reaped, frame_logs=_frame_logs_finish(),
           reason=s.get('reason') or ('down' if stop_file.exists() else FRU.end_reason(_as_recorded(s), time.time())))
    try:
        stop_file.unlink()
    except OSError:
        pass
    try:   # the runner's temporary view lists: gone with the session even when the runner was killed before it could remove them
        import frostline_gc as GC
        app_run = s.get('app_run') or own_app_run(s)
        if app_run:
            GC.drop_spill(app_run, GC.launch_roots(R))
    except Exception:   # noqa: BLE001 - a session end never fails over housekeeping; the next retention pass removes it later
        pass
    return 0   # no retention pass here (auto_gc): `down` waits for this exit (go-port-lifecycle round 8)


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
    me = str(Path(CLI_FILE).resolve())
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
            SS.boot_write(Path(run).name, boot)
    except (KeyError, ValueError, OSError):
        tl_offset = 0   # the worker reads the whole timeline then
    # #1184 review 5: the app pidfd this loop bound and verified goes with the worker (its death is the evidence)
    app_pfd = owned[0] if owned else {}
    app = None
    channel = G.channel_fd()   # the core's control channel rides the exec (ctrl.fd) and nothing else
    if channel is not None:
        os.set_inheritable(channel, True)
    if app_pfd.get('fd') is not None and app_pfd.get('sig') is not None:
        os.set_inheritable(app_pfd['fd'], True)
        app = {'fd': app_pfd['fd'], 'pid': app_pfd['pid'], 'ticks': app_pfd['ticks'], 'sig': list(app_pfd['sig'])}
    rec = {'sid': s['id'], 'app': app, 'timeline_offset': tl_offset, 'stop_file': str(stop_file), 'state_dir': str(stop_file.parent), 'session_key': SS.key(DEVICE), 'session': s,
           'receipt': str(Path(s['frames']) / 'client-pid.txt') if s.get('frames') else '',
           'app_unit': FRU.launch_unit(s) if s.get('run') else None, 'own_numbers': FRU.walled(s), 'unit_record': FRU.unit_record(s),   # fixed at park: a session has one unit (relaunch stays in it)
           'app_stderr': str(Path(s['app_run']) / 'stderr.log') if s.get('app_run') else '',
           'repair_real': os.path.join(prefix, 'var', 'run', REAL) if prefix else '',
           'timeline': str(Path(run) / 'run' / 'timeline.jsonl'), 'device': bool(DEVICE), 'runsh_pid': proc.pid,
           'keep_fds': keep_fds, 'step_argv': [sys.executable, '-B', me, '_supervise', s['id'], '--step'],
           'framelogs': flstate, 'claim_bound_end': standby.get('claim_bound_end'),
           # go-device-worker r4: stop_run's first signal, sent by the worker itself on a stop (9.6)
           'stop_monitor': (str(Path(s['run']) / 'run') if s.get('run') else None),
           'psave': {'on': psave.on, 'period': APP_DATA_PERIOD_S, 'next': psave.next,
                     'argv': psave.argv() if psave.on else [], 'control': str(psave.control) if psave.control else '',
                     'marker': os.path.join(prefix, '.frostline-appdata.json') if prefix else '',
                     'out': str(Path(run) / 'appdata-periodic.json')},
           'exec_host': ({'idle_s': s['exec_host']['idle_s'], 'base': s.get('ready_at') or s.get('t_up') or time.time(),
                          'activity': str(STATE / EXEC_ACTIVITY), 'slots': str(STATE / 'exec-slots')}
                         if s.get('exec_host') else None),
           'ctrl': _control_record(s), 'ctrl_fd': channel}   # the channel rides every park, served or not: the worker adopts it first
    if not SS.drain(0):   # the buffered writes are this process's: an exec would drop them
        why = 'session writes are waiting for the core'
    elif psave.proc is not None and psave.proc.poll() is None:
        why = 'a periodic save is running'
    else:   # OWNED (the loop's pidfds and inotify) are close-on-exec except the app pidfd above: the worker opens its own
        why = FR.park('supervise', rec, [sys.executable, '-B', me, '_supervise', s['id']])
    if app is not None:   # still here: the loop keeps its pidfd to itself again
        os.set_inheritable(app['fd'], False)
    if channel is not None:
        os.set_inheritable(channel, False)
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
    """One decision for the parked Go supervisor; prints a JSON reply. Same checks as the Python loop. It needs the core:
    it waits for it, and replies `retry` (the worker asks again) when it stays down. Both waits fit the worker's 120 s."""
    reply = {'event': event}
    try:
        SS.hold(SS.key(DEVICE), wait_s=60)
    except SS.SessionStoreError:
        print(json.dumps(dict(reply, retry=True)), flush=True)
        return 0
    s = read_session_raw() or {}
    if s.get('id') != sid:
        reply['gone'] = True
        print(json.dumps(reply), flush=True)
        return 0
    stop_file = STATE / ('stop-' + sid)

    def update(expect=None, **kw):
        supervisor_merge(sid, s, kw, expect)
    if event == 'app-exit' or event.startswith('app-exit:'):
        known = int(event.split(':', 1)[1]) if ':' in event else None
        if not (stop_file.exists() or s.get('state') != 'ready' or time.time() >= (s.get('bound_end') or float('inf'))):
            _record_dead_app(s, update, known_pid=known)
        last = (read_session_raw() or {}).get('app_exit') or {}
        reply['done'] = last.get('settled') is True   # a clean end before the reap is asked again (the receipt changes stderr.log)
    elif event == 'boot':
        boot = s.get('boot') or {}
        b2 = boot_breakdown(s, s.get('home_wall'))
        if b2.get('milestones') != boot.get('milestones') or b2.get('first_ui') != boot.get('first_ui'):
            boot.update({k: b2[k] for k in ('milestones', 'first_ui', 'first_frame', 'app_proc', 'evaluate_js')})
            update(boot=boot)
            SS.boot_write(Path(s['run']).name, boot)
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
    elif event == 'relaunch-left':
        reply['done'] = stop_file.exists() or _relaunch_left(s)
    elif event == 'psave-control':
        c = _PeriodicSave(s, Path(s['run'])).resolve_control()
        reply['control'] = str(c) if c else ''
    else:
        reply['error'] = 'unknown event'
    if not SS.drain(40):
        reply = {'event': event, 'retry': True}
    print(json.dumps(reply), flush=True)
    return 0


def _supervise_resume(sid, fd, digest):
    """Back from the parked Go supervisor (same PID): 'stop' and 'runsh-exited' run the end of life exactly as the Python
    loop does; 'stay' (the worker could not use its record) goes on with the Python loop."""
    global _FRAME_LOGS
    import frostline_resident as FR
    import frostline_runs as FRU
    rec = FR.read_sealed(int(fd), digest or '', 'supervise-resume')
    G.adopt_channel(rec.get('ctrl_fd'))   # the core's control channel, back from the Go worker: close-on-exec again
    SS.hold(SS.key(DEVICE), rec.get('session'))
    import atexit
    atexit.register(SS.drain)
    s = read_session()
    assert s and s['id'] == sid, 'session mismatch'
    run = Path(s['run'])
    stop_file = STATE / ('stop-' + sid)

    def update(expect=None, **kw):
        supervisor_merge(sid, s, kw, expect)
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
    if rec.get('event') == 'unit-oom':   # DESIGN-team-mem: the device's unit was killed whole at a memory ceiling
        update(reason=FRU.OOM_REASON)
    if (rec.get('event') in ('stop', 'claim-bound', 'unit-oom') or rec.get('event') == 'unit-ended' and FRU.unit_ended(s, update)) and proc.poll() is None:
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
    CI runner's device 72 min and blocked `down`). The holder is the PID in exec-slots/N.json, trusted only while a pidfd of it
    has the pidfs inode the record names (the holder is a hidden core step: no /proc read finds it, #2134 B'); it gets its
    signals through that pidfd, its descendants by exact PID: SIGTERM, then SIGKILL after GRACE s.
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
            pid, ino = int(rec['pid']), rec.get('ino')
        except (OSError, ValueError, KeyError, TypeError):
            row['error'] = 'holder-unknown'
            out.append(row)
            continue
        row.update(pid=pid, program=rec.get('program'))
        if sid is not None and (rec.get('session') or (read_session() or {}).get('id')) != sid:
            row.update(left_alone=True, session=rec.get('session'))   # another session's exec: not this down's to end
            out.append(row)
            continue
        try:
            holder = os.pidfd_open(pid)
        except OSError:
            holder = None
        if holder is None or not isinstance(ino, int) or SS.fd_inode(holder) != ino:
            if holder is not None:
                os.close(holder)
            row['error'] = 'holder-changed'
            out.append(row)
            continue
        try:
            victims = [pid] + [x for x in _descendants(pid) if x != pid]
            for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
                for v in victims:
                    with contextlib.suppress(OSError):
                        if v == pid:
                            signal.pidfd_send_signal(holder, sig)   # that very process, whatever its pid names by now
                        else:
                            os.kill(v, sig)
                t_end = time.time() + wait
                while time.time() < t_end and held(lock):
                    time.sleep(0.1)
                if not held(lock):
                    break
        finally:
            os.close(holder)
        row.update(killed=victims, released=not held(lock))
        out.append(row)
    return out


APP_DATA_INPUT_VERBS = {'tap', 'swipe', 'gesture', 'key', 'type', 'device rotate'}


def saved_data_holder(key, session, now=None):
    now = time.time() if now is None else now
    device = session.get('device') or _session_device(key) or 'solo'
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
    return {'device': device, 'session': session['id'],
            'age_s': round(max(0, now - started), 1) if started else None, 'last_input_age_s': last_input}


def stop_saved_data_holder(key, holder, store, timeout=120):
    """Send the existing supervisor stop request only to the exact session selected by the caller."""
    sid = holder['session']
    current = SS.read(key)
    if not current or current.get('id') != sid or (current.get('app_data') or {}).get('store') != str(store):
        return False
    if supervisor_alive(current):
        by = dict(stop_requester('up: take over the saved app data this session holds', 'up'), addressed={'session': sid})
        named = Path(str(current.get('stop_dir') or _session_dir(key)))   # bet2: a swapped session watches the folder it started in
        if named.parent != AGENT_ROOT / 'devices' or NAMES.device_name_error(named.name) is not None:   # Go: hostfacts stopDir
            named = _session_dir(key)
        (named / ('stop-' + sid)).write_text(json.dumps(by, default=str) + '\n')
        SS.merge(key, dict(current, stop_by=by), ('stop_by',), {'id': sid})   # REVIEW-1286 F9: the first stop asked is recorded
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
                   holder=holder, next=ERR.Step('run', 'show', sid, hint='inspect the stopped session before starting again'))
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
                           next=ERR.Step(hint="wait until that user's build is done and run this again") if (took or {}).get('not_yours') else
                           ERR.Step('end-own-exec-host', program='flb', hint='it ends the helper; or wait for the build tool and run this again'))
            if take_over == holder['session'] and stop_saved_data_holder(_p, holder, store):
                return dict(holder, ended=True)
            age = 'age unknown' if holder['age_s'] is None else 'up %.0f s' % holder['age_s']
            idle = ('no recent input recorded' if holder['last_input_age_s'] is None else
                    'last input %.0f s ago' % holder['last_input_age_s'])
            next_step = app_data_busy_next(dev)
            next_step.hint += '; the same up with --take-over-data %s ends that session and uses its data' % holder['session']
            raise Fail('busy', "%s's saved data is in use by another session on %s (owner local user, %s, %s)"
                       % (bundle_id, dev, age, idle),
                       holder=holder, next=next_step)
    if take_over:
        raise Fail('busy', 'the selected session no longer holds this app data. Retry up without --take-over-data',
                   next=ERR.Step(hint='repeat the same up without --take-over-data'))
    return took



EXEC_TAKEOVER_DOWN_S = 120   # lab 4 t96: how long `up` waits for an idle build helper it ends


def take_over_exec_host(key, o):
    """lab 4 t96: end the caller's own idle exec-host device O (session key KEY) so a launch can have the app data it holds.
    -> None (not an exec host), {'busy': True} (a tool runs on it), {'not_yours': True}, {'error': ...} or {'ended': True, ...}.
    Idle = no exec slot lock is held (checked by taking each one); a tool that starts in the moment before `down` is ended by
    down's own stop_execs, as for any down."""
    if not o.get('exec_host'):
        return None
    devdir = _session_dir(key)
    if key == SS.SOLO:
        return {'error': 'not a named device'}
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
            r = subprocess.run(via_front([sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', devdir.name],
                                         ['down', '--json', '--session', str(o.get('id')), '--why', 'up: take over the idle exec host for its saved app data']),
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


def exec_idle_left(s, state=None):
    """canon4.25 goal 6: seconds until an exec-host device's idle timeout (None: not an exec host, or a tool runs now); STATE: its folder"""
    eh = s.get('exec_host')
    if not eh or exec_busy(state):
        return None
    last = s.get('ready_at') or s.get('t_up') or time.time()
    with contextlib.suppress(OSError):
        last = max(last, ((state or STATE) / EXEC_ACTIVITY).stat().st_mtime)
    return eh['idle_s'] - (time.time() - last)


def _exec_idle_check(s, stop_file, update):
    if not s.get('exec_host') or s.get('state') != 'ready' or stop_file.exists():
        return
    left = exec_idle_left(s)
    if left is not None and left <= 0:
        update(reason='exec-host idle for %d s' % s['exec_host']['idle_s'])
        stop_file.write_text(str(time.time()))


def reap_leftovers(s):
    """End the launch by cgroup (root ruling 5): its unit and the scopes of the helpers the supervisor started outside it,
    waiting until they are empty. -> (what is left, what was still running)"""
    import frostline_unit as FUN
    try:
        reaped, left = FUN.stop(s.get('unit'))
    except (OSError, subprocess.SubprocessError) as error:
        raise _cleanup_unverified(s, error) from error
    return left, reaped


def _cleanup_unverified(s, error):
    return Fail('cleanup-failed', 'launch cleanup could not be verified; runtime processes may remain',
                session=s.get('id'), detail=str(error)[:200],
                shutdown_resources={'runtime_stopped': None, 'private_mounts': 'unknown', 'retained_shared_caches': [],
                                    'errors': ['process-inspection-or-signal-failed'], 'cleanup_verified': False},
                next=ERR.Step('doctor', hint='it says what is left. If you started this device, taking it down once more tries the cleanup again'))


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
    """End the launch early the way the app bound does: stop this run's frame monitor (the process RUN/run/monitor.id names),
    so run.sh continues into its own cleanup (stop_front, the launch unit ended by its cgroup).
    MONITOR_SIGNALLED (go-device-worker r4): the parked supervisor already took the last log copy and sent that SIGTERM."""
    _frame_logs_finish()   # the last copy of the device's service logs, before the teardown removes the prefix
    if not monitor_signalled:   # the monitor named itself in the run folder (pid + pidfs inode): no /proc listing
        SS.signal_identity(Path(s['run']) / 'run', signal.SIGTERM)
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        reap_leftovers(s)


def _webgl_saved(bid):
    """webgl lane: app BID's saved WebGL setting, a row the core files (canon/go/adapters/hostfacts/webgl_apps_linux.go):
    'learned' (it asked), 'set' or 'off' (a caller's up --variant webgl or nowebgl), '' for none"""
    if not bid or '/' in bid or not (row := AGENT_ROOT / 'webgl-apps' / bid).is_file():
        return ''
    with contextlib.suppress(OSError), row.open('rb') as f:
        return {b'': 'learned', b'on': 'set', b'off': 'off'}.get(f.read(8), '')
    return ''


def _webgl_forget_learned(bid):
    """up --clear-state: drop the row app BID taught (it asked for WebGL); a caller's setting stays.
    The rows' folder is opened without following a link. -> True when a row went"""
    if _webgl_saved(bid) != 'learned':
        return False
    with contextlib.suppress(OSError):
        fd = os.open(AGENT_ROOT / 'webgl-apps', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.unlink(bid, dir_fd=fd)
            return True
        finally:
            os.close(fd)
    return False

def release_dead_mounts(s: dict) -> None:
    """For a session that has ended with no process left: the mounts a runner that was killed could not release. The
    mount helper is the installed kit's; on the lab route nothing is done."""
    if not globals().get('INSTALLED', True):
        return
    import frostline_shutdown as shutdown
    shutdown.release_dead_mounts(R, s, ['/usr/bin/python3', '-B', str(CANON / 'tools/frostline_mount.py'), 'umount'])


def reap_dead_session(s):
    """`down` and `up`, an ended session with no supervisor: execs, processes, mounts. -> (execs stopped, left, reaped)"""
    stopped_execs = stop_execs(sid=s['id'])   # lab 4 t86; REVIEW-1286 F6: only this session's
    left, reaped = reap_leftovers(s)   # lab 3 v53 L3-0299
    if not left:
        release_dead_mounts(s)
    return stopped_execs, left, reaped


def clear_dead_session(s):
    """`up`, under the device lock, before it replaces the record that finds a killed supervisor's processes and mounts
    (lab 5 case 5B): they are cleaned up as `down` does it, and what stays refuses the `up`."""
    if not s or not s.get('prefix') or supervisor_alive(s):
        return
    import frostline_shutdown as shutdown

    def mounted():
        return globals().get('INSTALLED', True) and shutdown.has_mounts(R, s)
    if not (s.get('orphaned') or s.get('leftover') or mounted()):
        return
    _, left, reaped = reap_dead_session(s)
    note_stop(s, dict(stop_requester('a new `up` on this device', 'up'), action='stop', session=s['id'], reaped=reaped, leftover=left))
    if left or mounted():
        raise Fail('cleanup-failed', 'processes or mounts of the earlier session %s on this device could not be removed: '
                   'nothing new was started' % s['id'], session=s['id'], leftover=left,
                   next=_next_down({'device': DEVICE, 'owner': None}))


def shutdown_resources(s, left=None):
    """Report the selected session only; ended is not evidence of resource cleanup."""
    import frostline_shutdown as shutdown
    s = shutdown.launch_record(s)
    runtime_stopped = None
    errors = []
    try:
        if s.get('unit'):
            import frostline_unit as FUN
            runtime_stopped = not (FUN.inspect(s['unit']) if left is None else left)
        else:
            errors.append('process-roots-unavailable')
    except (OSError, subprocess.SubprocessError):
        errors.append('process-inspection-unavailable')
    if 'process-inspection-unavailable' not in errors and (early := shutdown.nothing_to_release(s, runtime_stopped)):
        return early
    run = own_app_run(s)
    if run and ((s.get('boot_id') and s['boot_id'] != _boot_id())
                or _run_created(run) < s.get('t_up', float('inf')) - 2):
        run = None
    out = shutdown.inspect(R, s, run, runtime_stopped, custody=bool(globals().get('INSTALLED', True)))   # canon4.36: the lab route keeps no protected views (strict when unknown)
    out['errors'].extend(errors)
    out['cleanup_verified'] = out['cleanup_verified'] and not errors
    return out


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
        import frostline_scrub as FR
        text = FR.scrub_text(text)[:160]
    return text or None


def stop_requester(why=None, verb='down'):
    """who asks for a stop, in as little as names it (REVIEW-1286 F4: no command lines, which carry tokens and signed URLs, and
    no ancestors beyond the parent's command name): this process's pid and uid, the command and verb, the parent's command
    name, the member on a shared box, and why in the caller's words. Kept in the session record (stop_by) and in
    RUN/stop-requests.jsonl, so a stop nobody expected names its source (B8: the session keeper of an earlier MCP connection)"""
    me = os.getpid()
    ppid, uid = _proc_ppid_uid(me)
    return {'t': round(time.time(), 3), 'why': _why_text(why), 'pid': me, 'uid': uid,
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


def down_own(me, sid, why):
    """the command line of a `down` of a session this command started (see own_launch_session), through the installed front: this CLI
    refuses `down` (r17c: the cache build's own warm-up stayed live its 23 minutes); None: there is nothing of its own"""
    return via_front(me, ['down', '--session', sid, '--why', why]) if sid else None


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
    if want and (not s or s.get('id') != want and want not in (s.get('continues_sessions') if isinstance(s.get('continues_sessions'), list) else ())):   # or a launch it took the place of
        return 'session %s is not on device %s now (%s)' % (want, dev, ('it runs session %s' % s['id']) if s else 'no session')
    if before is not None and s and session_started(s) > before:
        return 'session %s on device %s began at %s, after %s: a stop meant for an earlier session leaves it alone' % (
            s.get('id'), dev, _epoch_text(session_started(s)), _epoch_text(before))
    if getattr(a, 'unclaimed', False) and s and (s.get('standby') or {}).get('claimed_at'):
        return 'the standby %s on device %s was claimed for %s at %s: a stop meant for the unclaimed standby leaves it alone' % (
            s.get('id'), dev, (s['standby'].get('claim_bundle_id') or 'an app'), _epoch_text(s['standby']['claimed_at']))
    return None


def _comm(p):
    try:
        return open('/proc/%s/comm' % p, 'rb').read().strip()
    except OSError:
        return None


def cmd_status_config():
    return dict(CFG.as_dict(), resources=dict(FC.resources(CFG), **{k: v for k, v in device_budget().items() if k in ('max_devices', 'max_from')}))


CACHE_READY = ERR.Step('wait', '--for', 'cache-ready')
CACHE_RETRY = ERR.Step('setup', hint='it tries the shared-cache build again; then wait until the cache is ready', ways=[CACHE_READY])
CACHE_BUILD = ERR.Step('wait', '--for', 'cache-ready', hint='it starts the build, also beside running devices, and waits for it')
CACHE_REPORT = ERR.Step('report', '--out', '/tmp', hint='one file to send us: this should not happen')   # two builds helped no launch: a third is no advice
CACHE_TOOLS_REPAIR = ERR.Step('setup', '--help', hint="the runtime's cache tools are missing: setup --runtime-tools --runtime-tools-dmg takes the runtime's .dmg and puts them back")
CACHE_GC = ERR.Step('gc', hint='it lists the shared cache whose view was built again; its last line is the command that deletes it, and then a new one is built')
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


def _cache_apart() -> str | None:
    """issue #3: why no shared cache built here can be used (the runtime and the launch views on two file systems), or None"""
    return _bb().apart(R / 'machine.json', CFG.protected) if INSTALLED and not _cache_tools_problem() else None   # tools first: a runtime image has none


def _cache_no_room() -> str | None:
    """why no shared cache is made on this disk now (frostline_bgbuild.no_room), or None. A build that runs holds the room it needs."""
    if not INSTALLED or _cache_tools_problem() or _bg_building() or _bg_starting():
        return None
    return _bb().no_room(CFG.protected, FC.min_free_gb(CFG))


def _cache_impossible() -> 'tuple[str, ERR.Step] | None':
    """(why no shared cache can be made here now, what to do about it), or None"""
    if two := _cache_apart():
        return two, _bb().ONE_FILE_SYSTEM
    if full := _cache_no_room():
        return full, _bb().make_room(FC.min_free_gb(CFG))
    return None


def _cache_failure(rec):
    result = rec.get('result') or {}
    reason = (result.get('message') or (result.get('dyld_cache') or {}).get('reason')
              or 'the shared cache was not admitted and the build recorded no reason')
    return ' '.join(str(reason).split())[:400]


def _cache_fix(rec, default=CACHE_RETRY):
    """A failed build's fix: what it recorded, else frostline gc for a stale published generation (the cache's own reason), else default."""
    result = rec.get('result') or {}
    return ERR.step_of(result) or (CACHE_GC if _bb().STALE_PUBLISHED in str((result.get('dyld_cache') or {}).get('reason')) else default)


def _bg_record_is_current(rec: dict[str, Any]) -> bool:
    """True when the background record belongs to the kit running now (kit directory name = version and content id). A record
    names its kit by path; a record without one (very old) counts as current. A failed job of another kit must not be replayed
    as this kit's warning or status: that kit's job may have died for reasons that are gone (a kit folder renamed under it)."""
    kit = rec.get('kit')
    if not kit:
        return True
    try:
        return Path(os.path.realpath(str(kit))).name == Path(os.path.realpath(str(CFG.home))).name
    except (OSError, ValueError):
        return True


def _bg_record_for_this_kit() -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The background record when it is this kit's, else ({}, the other kit's record) so callers can say it is stale."""
    rec = _bg_record()
    if rec and not _bg_record_is_current(rec):
        return {}, rec
    return rec, None


def _legacy_duplicate_cache_failure(rec: dict[str, Any]) -> bool:
    # Older workers recorded the bgcache device's busy refusal as a failed build.
    result = rec.get('result') or {}
    stdout = (result.get('output_tail') or {}).get('stdout') or []
    return (rec.get('state') == 'failed' and rec.get('kit') == str(CFG.home)
            and 'up_error' not in result and result.get('exit_status') == EXIT['busy']
            and result.get('up_ok') is False and result.get('down_exit_status') == 0
            and not result.get('dyld_cache') and not result.get('down_error')
            and ' is already running on device bgcache (' in (result.get('message') or '')
            and any('"error":"busy"' in line for line in stdout))


def _cache_launch_warning(variant, xct=False, ui_test=False, generic_app=True):
    if DEVICE in (BG_DEVICE, LS_DEVICE):
        return None
    tokens = set((variant or '').split('+'))
    if 'nodyldcache' in tokens:
        reason, fix = 'nodyldcache variant', 'remove nodyldcache from --variant'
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
    elif xct and (miss := _uncached_views().get('xct')) and _admitted_shared_cache():
        reason, fix = 'the last XCUITest launch was refused it: %s' % str(miss.get('reason'))[:200], ERR.Step('doctor')
    else:
        rec, other = _bg_record_for_this_kit()
        if _admitted_shared_cache():
            return None   # this kit's cache is admitted: whatever the last record says (another kit's, or a build that failed after it published its key)
        if rec.get('state') == 'done' or ((rec.get('result') or {}).get('dyld_cache') or {}).get('state') == 'admitted':
            return None
        if no := _cache_impossible():
            reason, fix = no
        elif rec.get('state') == 'failed':
            reason, fix = _cache_failure(rec), _cache_fix(rec)
        elif _bg_building() or BG_WANT.exists() or _bg_starting():
            said = _bb().not_finished(rec if rec.get('state') == 'building' and _bg_building() else None, (_bg_frozen_rec() or {}).get('since'))
            reason, fix = said, CACHE_READY
        else:
            reason, fix = 'no completed shared-cache build', CACHE_RETRY
    risk = '; UI tests can fail with "has not loaded accessibility"' if ui_test else ''
    warning = '%s%s)%s. Fix: %s' % (CACHE_WARNING_PREFIX, reason, risk, ERR.in_a_line(fix.said(DEVICE)) if isinstance(fix, ERR.Step) else fix)
    print(warning, file=sys.stderr, flush=True)
    return warning


def _cache_disabled() -> bool:
    return any(os.environ.get(k) == 'off' for k in ('FROSTLINE_DYLD_CACHE', 'FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CACHE'))


def _admitted_shared_cache():
    """Read the same current-kit admission index that the native runner records after admit()."""
    if _cache_disabled():
        return None
    if _cache_tools_problem() or _cache_apart():   # on two disks no launch takes one any more, also before one has tried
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


def _uncached_views():
    """xct-dyld-cache: {view: miss}: views whose last launch was refused the cache (note_miss) on this plain key and derive"""
    try:
        e = json.loads((CFG.protected / 'dyld' / 'kit-generations.json').read_text())['manifest:' + hashlib.sha256((CFG.home / 'KIT-MANIFEST.sha256').read_bytes()).hexdigest()]
        return {str(k): v for k, v in e['misses'].items() if v.get('plain') == e.get('key') and v['at'] >= (R / 'machine.json').stat().st_mtime}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _cache_refusal(dc: dict[str, Any]) -> str:
    """why a launch did not take the shared cache: of the one it wanted when there is one, else of the published one it tried to take over"""
    return ' '.join(str((dc.get('carry') or {}).get('reason') or dc.get('reason') or 'its record gives no reason').split())[:300]


def _refused_shared_cache() -> dict[str, Any] | None:
    """The last ordinary launch on this kit when it was refused the published shared cache, {device, at, key, reason}, else None. Its word counts
    until the generation it wanted is published after it, or a build for the ordinary phone succeeds after it: what a launch wants may have
    changed since. `given_up`: two builds gave no launch a cache. Launches that need another view say nothing here: a test's (_uncached_views), and
    one without the services (`--variant noservices`), whose view has no app bundles as folders. A launch is judged by its start, also when
    it waited as a standby and was claimed later. MEASURED 12-23: `status`, `doctor` and
    `wait --for cache-ready` said ready for a cache that not one of eight phones took."""
    import frostline_runs as FRU
    for x in sorted(stored_sessions().values(), key=lambda x: x.get('t_up') or 0, reverse=True):
        if x.get('device') in (BG_DEVICE, LS_DEVICE) or x.get('xct') or x.get('supervisor_cli') != str(Path(CLI_FILE).resolve()):
            continue
        run = own_app_run(x)
        r = (FRU.read_guest_json(run / 'result.json') if run else None) or {}
        dc = r.get('dyld_cache') or {}
        if not (r.get('resource_view') or {}).get('ls_bundle_dirs') or not dc.get('key') or 'CacheBusy' in str(dc.get('reason')):
            continue
        if dc.get('state') != 'not-admitted':
            return None
        with contextlib.suppress(OSError):
            if (CFG.protected / 'dyld' / dc['key'] / 'receipt.json').stat().st_mtime > (x.get('t_up') or 0):
                return None
        rec = _bg_record()
        if (not rec.get('variant') and _bg_record_is_current(rec) and (rec.get('finished') or 0) > (x.get('t_up') or 0)
                and ((rec.get('result') or {}).get('dyld_cache') or {}).get('state') == 'admitted'):
            return None
        return {'device': _said(x.get('device')), 'at': x.get('t_up'), 'key': dc['key'], 'reason': _cache_refusal(dc),
                **({'given_up': True} if _cache_given_up(dc['key']) else {})}
    return None


def _cache_failure_is_over(rec: dict[str, Any], admitted: str) -> bool:
    """A failed build that says nothing about the cache that launches take now: it never had its turn at it, or that cache was published after the
    build ended, or a launch that began after it took the cache. `wait --for cache-ready` answered such a failure until the next `setup`, beside
    phones that started with the cache. A build that published its cache and then failed is not over: its passes did not run."""
    if _bb().was_busy((rec.get('result') or {}).get('dyld_cache') or {}):
        return True
    ended = rec.get('finished') or 0
    if not ended:
        return False
    with contextlib.suppress(OSError):
        if (CFG.protected / 'dyld' / admitted / 'receipt.json').stat().st_mtime > ended:
            return True
    for x in stored_sessions().values():
        if x.get('device') in (BG_DEVICE, LS_DEVICE) or x.get('xct') or (x.get('t_up') or 0) <= ended:
            continue
        took = (_launch_caches(own_app_run(x)) or {}).get('dyld_cache') or {}
        if (took.get('state'), took.get('key')) == ('admitted', admitted):
            return True
    return False


def _cache_given_up(key: str) -> bool:
    """two builds of this generation on this kit gave no launch a cache: launches ask for no third"""
    return _cache_tries(dict(_bg_record())).get(key, 0) >= 2


def _cache_refused_next(refused: dict[str, Any]) -> 'ERR.Step':
    """the one command after a refused cache: what makes a cache possible here, a failed build's own fix, another build, or, when two did not
    help, a report. Never a command that leads back here."""
    if no := _cache_impossible():
        return no[1]
    rec = _bg_record()
    other = CACHE_REPORT if refused.get('given_up') else CACHE_BUILD
    return _cache_fix(rec, other) if rec.get('state') == 'failed' else other


def _shared_cache_state(s=None):
    """Current admission and historical launch state, alongside background job status."""
    if not INSTALLED:
        return {'state': 'lab route'}
    out = {}
    try:
        runs = [s] if s else []
        if not runs:
            for x in sorted(stored_sessions().values(), key=_session_touched, reverse=True):
                if x.get('device') not in (BG_DEVICE, LS_DEVICE) and x.get('app_run'):
                    runs = [x]
                    break
        dc = ((_launch_caches(own_app_run(runs[0])) or {}).get('dyld_cache') or {}) if runs else {}
        out['last_launch'] = dc.get('state')
    except (OSError, ValueError, KeyError, TypeError):
        out['last_launch'] = None
    rec, other = _bg_record_for_this_kit()
    if other is not None:   # another kit's job (a failed one is not this kit's failure): shown as stale, never as this kit's state
        out['background_other_kit'] = {'kit': Path(str(other.get('kit'))).name, 'state': other.get('state')}
    out['background'] = rec.get('state')
    if rec.get('state') == 'building' and not _bg_building():   # canon4.25: a killed build's record; the holder says what runs
        out['background'] = 'interrupted' if not _bg_busy() else 'order pass'
    out['build_queued'] = BG_WANT.exists()
    if admitted := _admitted_shared_cache():
        out.update(admitted_key=admitted, note='the shared cache is admitted for new launches')
        if _legacy_duplicate_cache_failure(rec) or (rec.get('state') == 'failed' and _cache_failure_is_over(rec, admitted)):
            out['background'] = 'superseded'
        if (miss := _uncached_views().get('xct')) is not None:   # the plain view's admission says nothing of XCUITest launches
            out.update(uncached=True, uncached_views={'xct': miss}, reason=str(miss.get('reason'))[:300], next=ERR.Step('test', 'xctest', '--help', hint='the next XCUITest launch tries again; its record keeps the reason'),
                       note='XCUITest and hosted-test launches run without the shared cache (%s)' % str(miss.get('reason'))[:200])
        if refused := _refused_shared_cache():
            out.update(uncached=True, refused=refused, reason=refused['reason'], next=_cache_refused_next(refused), note=(
                'two builds of the shared cache did not help: phones work, but each one starts slower and takes about four times the memory' if refused.get('given_up') else
                'phones work, but each one starts slower and takes about four times the memory: a shared cache is there, and the last launch could not take it')
                + f" ({refused['reason'][:200]})")
        elif out['background'] == 'failed':   # the build published its key, then failed: launches are cached, its passes did not run
            out.update(reason=_cache_failure(rec), next=_cache_fix(rec))
            out['note'] = 'the shared cache is admitted, but its build failed (%s): its load-order and keyboard passes did not run' % out['reason']
    elif no := _cache_impossible():
        out.update(background='failed', uncached=True, reason=no[0], note=f'phones work, but each one starts slower and takes about four times the memory, without the shared cache: {no[0]}',
                   next=no[1])
    elif rec.get('state') in ('failed', 'unavailable'):
        result = rec.get('result') or {}
        missing = _cache_tools_problem() if result.get('up_ok') and not result.get('dyld_cache') and not result.get('message') else None
        reason = missing or _cache_failure(rec)
        repair = _cache_fix(rec, CACHE_TOOLS_REPAIR if missing else CACHE_RETRY)
        out.update(background='failed', uncached=True, reason=reason, note='cache: failed (%s), launches are uncached' % reason, next=repair)
    else:
        out['uncached'] = True
        out['note'] = ('launches run without the shared cache (slower) until the background build finishes'
                       if _bg_building() or out['build_queued'] else
                       'launches run without the shared cache (slower); the next `frostline up` starts its build')
    return out


NO_CACHE_NO_WEBGL = 'WebGL in web views is off in them'   # FLIndiumMetal.mm fl_webgl_init: Metal's entry must lie in the shared cache


def _doctor_shared_cache() -> dict | None:
    sc = _shared_cache_state()
    if not sc.get('uncached') or _cache_disabled():
        return None
    if _bg_building():
        pending = 'building'
    elif _bg_starting():
        pending = 'starting'
    elif sc.get('build_queued'):
        pending = 'queued'
    else:
        pending = None
    if pending:
        note = f'The shared-cache build is {pending}. New launches are uncached until the cache is admitted; {NO_CACHE_NO_WEBGL}.'
        return dict(sc, note=note, next=ERR.Step('status'), check_status='warn')
    missing = _cache_tools_problem()
    # two file systems, or no room: devices run, only without the cache, and no install mends it. As a failure it would end every install here at its self-test
    failed = sc.get('background') in ('failed', 'interrupted') and not _cache_impossible()
    reason = sc.get('reason') or missing or 'no shared cache has been built and admitted for this kit'
    fix = sc.get('next')
    if fix is None or fix is CACHE_RETRY:
        if missing:
            fix = CACHE_TOOLS_REPAIR
        else:
            wrapper = os.environ.get('FROSTLINE_WRAPPER', '/usr/local/bin/frostline')
            fix = ERR.Step('_warm-wait', '--timeout', TEAM_CACHE_WARM_TIMEOUT_S, '--json', program=wrapper)
    note = 'cache: failed (%s), launches are uncached' % reason if failed else sc['note']
    note += '; ' + NO_CACHE_NO_WEBGL
    return dict(sc, note=note, reason=reason, next=fix, check_status='fail' if failed else 'warn')


def _views_left_aside() -> dict[str, Any] | None:
    """for `status` and `doctor`: iOS's files as this kit lays them out for its phones (a view), when a stored copy of them did not pass the
    check of a running phone and is still there. This account may not remove it: root's clean-up does, once it finds the same."""
    import frostline_gc as GC
    import frostline_views as FV
    rows = FV.left_aside(CFG.protected / 'views') if INSTALLED else []
    if not rows:
        return None
    many = len(rows) > 1
    note = ('%s of iOS did not pass %s check, so the phone that used it was ended. New phones take another copy; the wrong %s about 2 GB on the disk'
            % ('%d stored copies' % len(rows) if many else 'A stored copy', 'their' if many else 'its', 'ones take' if many else 'one takes'))
    return {'views': [r['view'][:16] for r in rows], 'at': max((r['at'] for r in rows if isinstance(r['at'], (int, float))), default=None), 'note': note,
            'next': ERR.Step('gc', hint=GC.LISTS_FIRST)}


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
    if (due := _bg_due()) and not busy:
        bg['due'] = due
    bg['build_running'] = bool(bg.get('job') == 'shared-cache build' and bg['running'] and not (
        holder and holder.get('pid') == rec.get('pid') and rec.get('state') in ('done', 'failed')))
    return bg



def _cache_ready(sc):
    if sc.get('state') == 'lab route':
        return None
    return bool(sc.get('admitted_key')) and not sc.get('uncached_views') and not sc.get('refused')

WAIT_GRACE_S = 8.0   # how long `wait --for first-ui|ready` lets an `up` started beside it publish its session


# render cost of a native frame, ms (typical for an 8-core arm64 box: lab 3 v152 measured 56-57 at 3x and 27 at 2x; tooling measured 41-43 at 3x on
# a clean lab, 2026-11-19; presented frames are the compositor's own, under 5): an agent plans a take with these before it starts one
STATUS_RENDER_MS = {'presented': 5, 'native_2x': 27, 'native_3x': 43}


# ------------------------------------------------------------------------------------------------ agent commands

def native_frame(s, scale=0, timeout=30.0):
    """lab 3 v126: one render of the current screen at N (1..3; 0 = the scale the app sees) by DisplayHost's render lane:
    (rgba, w, h, info). It writes /frames/frostline-native-shot.req and waits for frostline-native-shot-<seq>.json/.bgra
    (genuine_ca_output.m renderNativeShot). The presented frame, recordings and the 1x screenshot are untouched."""
    with Flock(STATE / 'native.lock', time.monotonic() + timeout):   # the control server's lock (CTRL-SPEC): DisplayHost polls one request name
        fr = frames(s)
        seq = time.time_ns() // 1000 % 2000000000
        OA.write_beneath(guest_root(fr), fr / 'frostline-native-shot.req', b'%d %d\n' % (seq, scale))   # SEC-H2
        js, data = fr / ('frostline-native-shot-%d.json' % seq), fr / ('frostline-native-shot-%d.bgra' % seq)
        deadline = time.time() + timeout
        while not js.exists():
            if time.time() > deadline:
                with contextlib.suppress(OSError):
                    OA.unlink_beneath(guest_root(fr), fr / 'frostline-native-shot.req')
                raise Fail('timeout', 'DisplayHost did not answer the native screenshot in %.0f s (a kit before lab 3 v126 has no '
                           'native screenshots)' % timeout)
            time.sleep(0.01)   # flow-slowdown: a flow shot waited 25 ms on average for this poll at 0.05
        import frostline_runs as FRU  # frames/ is the guest's: no link (nor a swapped frames/), no FIFO, bounded
        info = FRU.read_guest_json(js, 64 << 10) or {'error': 'an answer that is not a readable JSON file'}
        try:
            if not info.get('ok'):
                raise Fail('device-failed', 'native screenshot failed: the device answered %s' % info.get('error'), next=ERR.Step('status', hint='is the app still up? Then take the picture again without --native', ways=[ERR.see_screen()]))
            w, h = int(info['w']), int(info['h'])
            raw = FRU.read_guest_file(data, min(w * h * 4, 6000 * 9000 * 4) + 1)   # the largest screen (2000x3000) at 3x
            if len(raw) != w * h * 4:
                raise Fail('device-failed', 'native screenshot is %d bytes, not %dx%d (%d expected)' % (len(raw), w, h, w * h * 4), next=ERR.see_screen('without --native; autopsy says more when that fails too'))
            rgba = bytearray(raw)
            rgba[0::4], rgba[2::4] = raw[2::4], raw[0::4]   # BGRA -> RGBA
            return bytes(rgba), w, h, info
        finally:
            for f in (js, data):
                with contextlib.suppress(OSError):
                    OA.unlink_beneath(guest_root(fr), f)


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
    # the folders by name: glob('*/native/') of Python 3.12 lists every past launch and follows each of its some 80 links, at every `status`
    launches = R / 'launch' / 'r'
    names = sorted(os.listdir(launches)) if launches.is_dir() else []
    found = REC.native_orphans([R / 'tmp', *(launches / n / 'native' for n in names), *(p / 'native' for p in sorted(R.glob('dn-*')))],
                               remove=remove)
    return {'count': len(found), 'bytes': sum(f['bytes'] for f in found), 'gb': round(sum(f['bytes'] for f in found) / 1e9, 2),
            'folders': found[:8], 'rule': 'a native take\'s scratch folder whose recorder process is gone (killed): nothing writes or reads it'}


def launcher_last_line(run, cap=300):
    import frostline_launch as FLA
    return FLA.last_diagnostic_line(Path(run) / 'run' / 'launch.stderr', cap)


def _forward_dir(device_dir=None):
    """the folder of a device's live forwards (lab 5 r16)"""
    return (device_dir or STATE) / 'forward'


def _forward_session():
    """for the forward agent: the device's live session as {'id', 'unit'} once launch.py made its controller (just before
    systemd-run: the agent admits nothing until the unit's cgroup exists), {'id', 'starting'} before, None when none is live"""
    s = read_session()
    if not s or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
        return None
    if not (unit := launch_unit(s)):   # SEC-2632 F1: the recorded unit, once its controller exists
        return {'id': s['id'], 'starting': True}
    return {'id': s['id'], 'unit': unit, 'prefix': s.get('prefix'), 'variant': s.get('variant')}


def cmd_forward_ended(a):
    """`_forward-ended --id ID --why TEXT`: the root forward supervisor's note, as the service user, that the agent died: the record
    says why (status / net status show it) and the device's DNS socket is put back now, not at the next status (review 10 N5)"""
    import frostline_forward as FWD
    if not a.id or not a.why:
        raise Fail('usage', '_forward-ended --id ID --why TEXT is run by the forward supervisor')
    bad = FWD.mark_ended(_forward_dir(), a.id, a.why)
    s = read_session() or {}
    repaired = FWD.repair_names(s['prefix'], _forward_dir()) if s.get('prefix') else None
    return {'ok': bad is None, 'id': a.id, 'refused': bad, 'dns': repaired}


def cmd_forward_agent(a):
    """`_forward-agent`: the box end of `frostline net forward` (frostline_forward.py), started as the account by its forward broker
    (`_forward-agent`). It asks the namespace service for the lease (the address, the marked listener, the rules) and speaks frames on
    stdin/stdout until the laptop or the device goes. `net status` is the Go core's."""
    import frostline_forward as FWD
    bad = FWD.check_spec({'id': a.id, 'port': a.port, 'name': a.name})
    if bad:
        raise Fail(bad[0], bad[1], next=ERR.Step('net', 'status'))
    localhost = getattr(a, 'localhost', False) or FWD.IF_OWN
    sys.stdout.flush()
    rc = FWD.agent({'id': a.id, 'port': a.port, 'name': a.name, 'localhost': localhost}, _forward_session, _forward_dir(), str(AGENT_ROOT), DEVICE)
    sys.stdout.flush()
    os._exit(rc)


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
    import tempfile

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
            raise Fail('internal', 'could not invalidate the screen ref frame', next=ERR.Step('look', '--only', 'buttons')) from e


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
    o, size = scene_orientation(s), screen_size(s)
    if o != 1:
        nodes = nodes_to_interface(o, nodes, size=size)
    scope = doc.get('scope')
    live = LK.rows_of(nodes, *interface_size(o, size=size), only=scope if scope in LK.ONLY_ROLES else 'all')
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
        fresh_rows = LK.rows_of(nodes, *interface_size(o, size=size), gen=new_gen)
        _save_rows(s, fresh_rows, new_gen, scope='full', active=True)
        extra = {'gen': new_gen, 'rows': [LK.public_row(x) for x in fresh_rows[:60]],
                 'next': ERR.Step(hint='the rows here are the screen now; use their refs')}
        if len(fresh_rows) > 60:
            extra['rows_total'] = len(fresh_rows)
        raise Fail('stale-ref', why, **extra)
    return dict(now, ref='%s~s%d' % (base, saved_gen))


_link_scheme = URL.link_scheme
registered_url_schemes = URL.registered_url_schemes
url_routes = URL.url_routes


def deliver_url(s: URL.Record, url: str) -> str:
    return URL.deliver(s, url, text_cmd, Fail)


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
        raise Fail('tool-failed', 'ocr failed: %s' % e, next=ERR.Step('doctor', hint='it checks the OCR helper; or read the screen with look', ways=[ERR.Step('look')]))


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
                       next=ERR.Step('look', hint='the labels the app declares; --raw lists every node', ways=[ERR.Step('look', '--raw')]))
    else:
        out['lines'] = _ocr_lines(r)
    return out


TAP_READY_TIMEOUT_S = 2.0   # as the flow's waitToSettleTimeoutMs default


def _tap_text_pick(O: ModuleType, nodes: list[dict[str, Any]], a: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """the nodes whose label is a.text and the one `tap --text` taps (exact match first, then a button, the last, or --index)"""
    hits = match(nodes, a.text, False) or (match(nodes, a.text, True) if a.contains else [])
    if not hits:
        return [], {}
    exact = [n for n in hits if O.tokens(a.text) in [O.tokens(str(n.get(k, ''))) for k in ('label', 'text', 'id')]]
    pool = exact or hits
    pick = [n for n in pool if n.get('button')] or pool
    return hits, (pick[a.index] if a.index is not None and a.index < len(pick) else pick[-1])


def cmd_tap_text(a):
    """lab 4 L4-0109: tap visible text. Label first (the ui-tree, as tap-label), then the frame's text (OCR); the caller's
    coordinates are the last resort. An OCR match that is not unique is refused unless --index picks one (0 = top-left first)."""
    import frostline_ocr as O
    s = live_session()
    deadline = time.time() + dur(a.wait or 0, '--wait', 's', n=session_time_scale(s)) * session_time_scale(s)   # lab 5 r5: app time
    hold_ms = 40 if a.hold_ms is None else a.hold_ms   # 2+ frames, as a flow tapOn
    while True:
        nodes = get_tree(s).get('nodes', [])
        hits, node = _tap_text_pick(O, nodes, a)
        if hits:
            ready, gone = None, False
            if os.environ.get('FROSTLINE_TAP_READY', '1') != '0' and not _transient_target(node, nodes):
                # W2-tap lab 4 11-25: a tap sent while the screen is still being presented is lost (MEASURED: the welcome
                # screen's Log In, tapped right after `up` returned, did not navigate in 20 % of 74 cycles once the tap
                # arrived early; the status bar was still filling in). The flow's tap-ready rule, now for `tap --text`:
                # wait for a quiet screen, then read the target again.
                ready = _ready_to_tap(s, TAP_READY_TIMEOUT_S)
                if ready['waited']:
                    nodes = get_tree(s).get('nodes', [])
                    again, picked = _tap_text_pick(O, nodes, a)
                    if again:
                        hits, node = again, picked
                        rebase_armed_settle(s, nodes)   # what the app did during the wait is not the tap's effect
                    else:
                        gone = True   # the target left while the screen settled: no tap at the old place; --wait and OCR decide
                        rebase_armed_settle(s, nodes)   # the OCR fallback's tap is measured from this screen, not the one before the wait
            if not gone:
                x, y = node['c']
                set_input_baseline(s, nodes)
                n, r = send_plan(s, plan_tap(x, y, hold_ms))
                out = {'ok': FRAME.plan_done(r), 'via': 'label',
                       'text': None if node.get('secure') else node.get('label') or node.get('text'), 'cls': node['cls'],
                       'tap': [x, y], 'frame': node['f'], 'candidates': len(hits), 'plan': n, 'injector': r.get('status')}
                if ready and ready['waited']:
                    out['ready'] = ready
                    if not ready.get('quiet'):
                        out['next'] = ERR.Step(hint='the screen did not go quiet within %g s (a video, a game or a spinner keeps it moving) and the '
                                               'tap went anyway: FROSTLINE_TAP_READY=0 taps at once, without this wait' % TAP_READY_TIMEOUT_S)
                return out
        r = ocr_frame(s)
        ms = O.find(r['lines'], a.text, a.contains)
        if ms or time.time() >= deadline:
            break
        time.sleep(0.5)
    if not ms:
        raise Fail('not-found', 'no visible text %r (ui-tree labels and OCR)' % a.text, ocr_ms=r['ms'],
                   visible=[ln['text'] for ln in r['lines']][:60])
    ms.sort(key=lambda m: (m['c'][1], m['c'][0]))
    if len(ms) > 1 and a.index is None:
        raise Fail('ambiguous', '%d places show %r; pick one with --index K (0 = top-left first)' % (len(ms), a.text),
                   matches=ms, ocr_ms=r['ms'])
    if a.index is not None and a.index >= len(ms):
        raise Fail('usage', '--index %d but only %d matches' % (a.index, len(ms)), matches=ms)
    m = ms[a.index or 0]
    x, y = m['c']
    n, res = send_plan(s, plan_tap(x, y, hold_ms))
    return {'ok': FRAME.plan_done(res), 'via': 'ocr', 'text': m['text'], 'how': m['how'], 'conf': m['conf'], 'tap': [x, y],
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
    says the likely reason: numbers read off a full picture (3x on an iPhone, 2x on an iPad) where points are wanted."""
    for x, y in points:
        if 0 <= x < iw and 0 <= y < ih:
            continue
        msg = 'point %g,%g is outside the %dx%d screen (points, not pixels)' % (x, y, iw, ih)
        k = DEV.scale_for_size(iw, ih, _devices_dir())
        if all(0 <= px / k < iw and 0 <= py / k < ih for px, py in points):
            fixed = [round(p / k) for point in points for p in point]
            raise Fail('usage', f"{msg}: these look like pixels of a {k}x picture; in points they are {' '.join(map(str, fixed))}",
                       next=ERR.Step(*verb.split(), *fixed, hint=f'the pixels divided by {k}; look gives points'), screen=[iw, ih])
        raise Fail('usage', msg, next=ERR.Step('look', hint='the frames of what is on the screen, in points'), screen=[iw, ih])


def tap_target(v):
    """tap's first positional: a ref (@e1~s1 from `look --only`), a coordinate, or else the label to tap"""
    import frostline_look as LK
    if LK.is_ref(v):
        return LK.norm_ref(v)
    try:
        number = float(v)
    except ValueError:
        return v
    return number if math.isfinite(number) else v


def action_point(s, a, verb):
    if isinstance(a.x, str) and a.y is None:
        row = resolve_ref(s, a.x)
        return *row['c'], {'ref': row['ref'], 'label': row.get('label')}
    if isinstance(a.x, str) or a.x is None or a.y is None:
        raise Fail('usage', '%s takes X Y or REF' % verb)
    return a.x, a.y, {}


# lab 2 C170: UIDeviceOrientation names (XCUIDevice's values). The device turns; the app's interface follows when the app supports
# that orientation (device landscape-left = interface landscape-right), as on the Mac simulator's Device > Rotate.
DEVICE_ORIENTATIONS = {'portrait': 1, 'upside-down': 2, 'landscape-left': 3, 'landscape-right': 4, 'face-up': 5, 'face-down': 6}




def cmd_appearance(a):
    """lab 2 t134 (DOGFOOD-1 5): switch the running device between light and dark, as `simctl ui appearance` does: the injector
    publishes it and the FrontBoard host updates every app scene's settings (UIKit sends traitCollectionDidChange). lab 2 t135
    (lab 4 review): the host writes FRAMES/scene-appearance (scenes sent / already in it / pending / refused) and this waits for
    it, so "ok" means an app scene took the style; then it waits for the screen to settle (a push animation still running is not
    the change). The device keeps the style across `relaunch` (the runner carries FRAMES/appearance)."""
    style = {'light': 1, 'dark': 2}[a.style.lower()]   # the core's usage check took light or dark (lifecycleverbs.Settings)
    s = live_session()
    fr = frames(s)
    readback = fr / 'scene-appearance'
    import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
    try:
        OA.unlink_beneath(guest_root(fr), readback)
    except OSError:
        pass
    before = content_sha(frame_bytes(s))
    n, r = send_plan(s, [step(STEP_APPEARANCE, arg=style)])
    ts = session_time_scale(s)
    deadline = time.time() + dur(a.wait, '--wait', 's', n=ts) * ts
    got = None
    while r.get('status') == 'done' and time.time() < deadline:
        try:   # empty until the host has written it
            got = dict(kv.split('=', 1) for kv in FRU.read_guest_file(readback, 4096).decode('ascii', 'replace').split()) or None
        except ValueError:
            got = None
        if got:
            break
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
        out['next'] = ERR.Step('device', 'appearance', a.style.lower(), hint='the app did not confirm %d of %d scene update(s) in 2 s; send it again '
                               'once the screen is still' % (counts['sent'] - counts['completed'], counts['sent']))
    elif not out['ok']:
        out['next'] = ERR.start_again(f'with --appearance {a.style.lower()}', why="this device's host did not apply it (%s)"
                                      % ('no answer' if counts is None else 'no app scene took it'))
        out['error'] = 'no-effect'   # canon4.37.10: an ok:false answer names its class (the contract suite found none; the style did not change)
    else:
        out['next'] = ERR.see_screen()
    return out

def _frames(plan):
    return sum(1 for p in plan if struct.unpack('<I', p[:4])[0] == STEP_TOUCH_FRAME)


def _device_clock(s: "LegacySession | None") -> "tuple[str, Any]":
    """live frame step: frostline_frame.device_clock, the launch mapping when there is no session or control folder to read"""
    try:
        return FRAME.device_clock(_frame_cli(), dict(s)) if s else ('launch', None)
    except Exception:   # noqa: BLE001 - no control folder or record: the launch mapping
        return 'launch', None


def _host_offset_ns(s: "LegacySession | None") -> "int | None":
    """live frame step: ns to add to a device CLOCK_MONOTONIC time to put it on the host's: 0 on the launch mapping, the time
    the device was held after a freeze or take; None when there is no cheap comparison (the device clock runs at another
    rate, is held, or its state is unknown), so an age from it is unknown instead of assuming no offset."""
    kind, value = _device_clock(s)
    if kind == 'launch':
        return 0
    if kind == 'segment':
        n, h, a = value
        return h - a if n == 1 else None
    return None


def _record_time_scale(s):
    """lab 4 L4-0155: (N, epoch_monotonic_ns) for a --time-scale session, else None. The epoch is run.py's record
    (app_run/result.json time_scale, written at launch); without it the recorder estimates it from the present record.
    Live frame step: (n, h, a) once the runner moved the device clock off the launch mapping (frostline_record.dev_clock_ns:
    device = a + (host - h) / n), which after a freeze holds for an n = 1 device too. While the clock is held or unknown this
    is the launch mapping: a reader that must know uses _record_clock."""
    kind, value = _device_clock(s)
    if kind == 'segment':
        return value
    return _launch_time_scale(s)


def device_conditions(s: "LegacySession") -> "dict[str, Any] | None":
    """the slower network or CPU this device runs under now (`device conditions`), for a recording's summary"""
    import frostline_conditions
    return frostline_conditions.device_conditions(R, DEVICE, s.get('unit'))


def _record_clock(s: "LegacySession") -> "tuple[str, Any]":
    """("map", _record_time_scale's value), ("held", the device time it stands at) or ("unknown", None): what a recorder
    re-reads while it records, and what status must not guess"""
    kind, value = _device_clock(s)
    if kind in ('held', 'unknown'):
        return kind, value
    return 'map', value if kind == 'segment' else _launch_time_scale(s)


def _launch_time_scale(s: "LegacySession") -> "tuple[int, int | None] | None":
    n = session_time_scale(s)
    if n <= 1:
        return None
    epoch = None
    try:
        app_run = s.get('app_run') or (read_session() or {}).get('app_run')
        import frostline_runs as FRU
        epoch = int((FRU.read_guest_json(Path(app_run) / 'result.json') or {})['time_scale']['epoch_monotonic_ns'])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return (n, epoch)


SESSION_END_WORDS = {'app bound reached': 'its --minutes limit ran out', 'bound': 'its --minutes limit ran out',
                     'down': 'it was taken down (frostline down)', 'app exited': 'the app had ended, and nobody started it again'}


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
    """(config for the native recorder's encode-as-they-arrive stream, a note for the result): None for a take that is not --native
    or has no ffmpeg to encode with. fast needs no PNGs; --strip and --slowmo work from the frames, so they make the take full
    (the note says so)."""
    import frostline_record as REC
    if not getattr(a, 'native', False):
        return None, None
    quality = getattr(a, 'quality', None) or 'fast'
    note = None
    if quality == 'fast' and (a.strip or a.slowmo):
        quality, note = 'full', '--strip and --slowmo read every frame: this take is full (lossless PNG per frame)'
    if not REC.ffmpeg():
        return None, 'ffmpeg is not installed: the frames stay raw until the take ends and are converted then (install ffmpeg for encode-as-they-arrive)'
    return {'mode': quality, 'release': False}, note


def record_interval_ms(a):
    """the --fps cap as app milliseconds between kept frames, or None"""
    fps = getattr(a, 'fps', None)
    if fps is not None:
        if not math.isfinite(fps) or not (0 < fps <= 240):
            raise Fail('usage', '--fps is a number above 0 and at most 240 (frames per app second)')
        return 1000.0 / fps
    return None


def native_pacing_rate(s):
    """Configured app-clock display cadence, matching runner/launch.py's frame-pacing selection."""
    tokens = set(((s or {}).get('variant') or '').split('+'))
    if 'pace30' in tokens:
        return 30  # beats a time scale's 120, as pace60 does
    return 60 if tokens & {'pace60', 'pacediag', 'nopace'} else 120 if 'pace120' in tokens or session_time_scale(s or {}) > 1 else 60


def native_seconds_fit(max_mb, frame_mb, start_on_motion=False, *, rate=60):
    # Reserve the initial render and the 100 ms poll that discovers the first present.
    reserved = 1 + (rate // 10 if start_on_motion else 0)
    frame_bytes = round(frame_mb * 1e6)
    available = max(0, max_mb * 1_000_000 // frame_bytes - reserved)
    return available * 1000 // rate / 1000, reserved


def native_fit(seconds, flag, max_mb, frame_mb, scale, start_on_motion=False, *, rate=60):
    from decimal import Decimal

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
    """Refuse up front, with the arithmetic, a take that cannot fit; return what it costs. The three limits: the host duration cap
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


def session_end_info(session_id, home=None):
    """None while the session SESSION_ID is up; else {state, reason, ended_unix}: it ended (the --minutes limit, down, a crash, the
    supervisor gone) or the record that held it now holds another session or is gone (the device was started again, or removed).
    HOME is the session key that held it (found by id when not given). A session no record ever held cannot be watched: None.
    A take records one session; once that is over nothing more can be captured, and a recorder that kept saying "recording"
    cost the founder's agent a whole take."""
    if not session_id:
        return None
    try:
        if home is None:
            home = next((k for k, c in stored_sessions().items() if c.get('id') == session_id), None)
            if home is None:
                return None
        cur = SS.read(home)
    except OSError:
        return None   # ruling 1: no answer is not "gone". Only the store's answer ends a take; ask again
    if not isinstance(cur, dict) or cur.get('id') != session_id:
        return {'state': 'gone', 'reason': "the device's session record is gone: it was taken down and started again, or removed",
                'ended_unix': None}
    state = cur.get('state')
    if state in ('ended', 'failed') or not supervisor_alive(cur):
        reason = cur.get('reason') or ''
        return {'state': state if state in ('ended', 'failed') else 'orphaned',
                'reason': SESSION_END_WORDS.get(reason, reason or 'its supervisor stopped'), 'ended_unix': cur.get('ended')}
    return __import__('frostline_runs').take_end_for_dead_app(cur) if state == 'ready' else None


def _take_ended(session_end, owner_gone):
    """a recorder's end check: the session's end, else (with --owner) the starting run's end"""
    if owner_gone is None:
        return session_end
    return lambda: session_end() or owner_gone()


def session_watch(session_id):
    """a callable for a recorder: session_end_info for SESSION_ID against the record that holds it now (None when none does)"""
    home = next((k for k, c in stored_sessions().items() if c.get('id') == session_id), None) if session_id else None
    return (lambda: session_end_info(session_id, home)) if home is not None else (lambda: None)


def session_lifetime(minutes, n):
    """what --minutes means for a session at time scale N, in both clocks (MEASURED on a clean lab 11-19: host minutes, always)"""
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


def pixel_lease(s, fresh=True, fresh_timeout=None):
    """active-density r7: DisplayHost draws every frame while this is held (record, UI tests, a tap's settle); a no-op
    without a session. fresh=False: do not wait for the first frame (a lease taken while the device is still launching).
    fresh_timeout: how long that first frame may take (a settle must not wait out the 3 s of a pixel read)"""
    try:
        fr = frames(s) if s else None
    except (KeyError, TypeError, OSError):
        fr = None
    return DEMAND.Lease(fr, fresh=fresh, fresh_timeout=fresh_timeout) if fr is not None else contextlib.nullcontext()


def cmd_record(a, *, session=None, redact=lambda value: value):
    from frostline_commands import capture

    return capture.record(a, CommandHost(globals(), entry_file=CLI_FILE), session=session, redact=redact)   # holds its own pixel lease


# ------------------------------------------------------------------------------------------------------------ take (tooling lane)
# One call from "the screen is as it is" to numbers, anomaly flags and one contact strip:
# start the recorder, run the steps, wait until the screen has been still, stop, and say what happened as text. Video only on request. v1
# applies the session's own time scale throughout (lab 3's live switch is not in the kit yet) and reads change points from the frame rows.
def _frame_cli():
    return SimpleNamespace(
        Fail=Fail, R=R, own_app_run=own_app_run, control_dir=control_dir, frames=frames, read_session=read_session,
        get_tree=get_tree, screen_size=screen_size, session_time_scale=session_time_scale,
        native_fit=native_fit, native_pacing_rate=native_pacing_rate, native_seconds_fit=native_seconds_fit,
        record_frame_mb=record_frame_mb,
    )


def _motion_state(s):
    return STATE / ('motion-live-%s.json' % s['id'])


def _motion_live(s, live):
    """write the session's layer-export claim whole (a reader never sees it half written)"""
    import frostline_record as REC
    tmp = _motion_state(s).with_name('.%s.%d' % (_motion_state(s).name, os.getpid()))
    tmp.write_text(json.dumps(dict(live, pid=os.getpid(), ticks=REC.proc_start(os.getpid())[0])))
    os.replace(tmp, _motion_state(s))


def motion_busy(s):
    """refuse busy while another live take keeps the session's layer export (a dead or reused PID holds nothing); the worker's
    _claim_motion is the guard, and a background take's parent asks first so its caller sees why"""
    import frostline_record as REC
    try:
        live = json.loads(_motion_state(s).read_text())
        pid = int(live['pid'])
    except (OSError, ValueError, TypeError, KeyError):
        return
    if pid != os.getpid() and REC.proc_alive(pid, live.get('ticks')):
        raise Fail('busy', 'another take on this device keeps the layer export (pid %d): stop it first' % pid,
                   next=ERR.Step('status', hint="it names the running take: `record --stop` with that take's folder ends it; then record again"))


def _claim_motion(s):
    """take the session's one layer export for this process, or refuse busy while another live take holds it"""
    with open(_motion_state(s).with_suffix('.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        motion_busy(s)
        _motion_live(s, {})


def motion_start(s, layers=2000, frames_cap=36000, mb=64):
    """switch the app's per-frame layer export on (text_input.m verb motion) and keep a ui-tree for labels. It is the one layer
    export of the session: a take that wants it while another live take holds it is refused (record --layers, --slowmo,
    --element)."""
    _claim_motion(s)
    try:
        r = text_cmd(s, 'motion', 'start layers=%d frames=%d bytes=%d' % (layers, frames_cap, int(mb) << 20), timeout=15)
        if r.get('status') != 'ok':
            if 'unknown' in str(r.get('status')) or r.get('status') is None or r.get('verb') != 'motion' or 'on' not in r:
                raise Fail('unsupported', "this kit's observer has no motion export (status %r)" % r.get('status'),
                           next=ERR.update_step('motion needs canon 4.36 or later'))
            raise Fail('device-failed', 'motion start: the observer answered %s' % r.get('status'), next=ERR.Step('status'))
    except BaseException:
        _motion_state(s).unlink(missing_ok=True)
        raise
    tree = None
    try:
        tree = get_tree(s)
    except Fail:
        pass
    _motion_live(s, {'started': time.time(), 't_start': r.get('t_start'), 'tree': tree})
    return r


def motion_stop(s, out, max_mb=512, *, transient=False):
    import frostline_motion as M
    r = text_cmd(s, 'motion', 'stop', timeout=15)
    out = Path(out).resolve()
    try:
        path, size = M.collect(frames(s), out, max_mb)
    except PermissionError:
        raise Fail('permission', 'cannot write the motion export into %s (permission denied)' % out, path=str(out),
                   next=ERR.Step(hint='record into a folder you can write, for example one under /tmp'))
    except M.MotionError as e:
        raise Fail('usage', str(e), next=ERR.Step('record', '--help', hint='start the take with --layers --background, do the interaction, then end it with --stop and its folder'))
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
            OA.unlink_beneath(guest_root(frames(s)), p)
        except OSError:
            pass
    if transient:
        return None
    try:
        mo = M.Motion(out)
    except M.MotionError as e:   # nothing was drawn (a frame-step take that holds the clock draws nothing): a class, not an internal error
        raise Fail('still', str(e), next=ERR.Step('frame', 'status', hint='a held clock draws nothing; then repeat the take'))
    # L4-0231: a still screen exports one frame (span 0); the span is the capture window (app seconds)
    window_s = None
    if live.get('started'):
        window_s = round((time.time() - float(live['started'])) / max(1, session_time_scale(s)), 4)
        try:
            (out / 'motion-window.json').write_text(json.dumps({'window_s': window_s, 'basis': 'layer export start to stop, app seconds'}))
        except OSError:
            pass
    stats = {k: r.get(k) for k in ('frames', 'bytes', 'segments', 'layers', 'walked_per_frame', 'changes', 'walk_us_mean',
                                   'walk_us_max', 'truncated_layers', 'stop_reason')}
    summ = dict(stats, ok=True, out=str(out), frames_kept=len(mo.frames), span_s=M.span_s(mo, window_s), window_s=window_s,
                time_base='app' if session_time_scale(s) > 1 else 'device', time_scale=session_time_scale(s),
                moved=M.moved(mo, 12))
    if summ['moved']:
        top = summ['moved'][0]
        summ.update(ERR.Step('record', 'analyze', out, '--element', top.get('label') or top['id']).said())
    (out / 'summary.json').write_text(json.dumps(summ, indent=1))
    return summ


def record_extras(a, s, out, summ, motion_on):
    """record --strip / --slowmo / --layers (lab 4 L4-0197): the motion export and the strip next to the frames"""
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
                   time_scale=n, next=ERR.start_again(f'with --time-scale {a.slowmo}, trigger the animation and record again'))


def closest_labels(label: str, labels: Sequence[str], limit: int = 3) -> list[str]:
    """the on-screen labels nearest to one an expectation wanted: ones that contain it or that it contains first, then
    close spellings. labels are the public, redacted screen labels of the failure evidence."""
    from difflib import get_close_matches

    wanted = fold_label(label)
    folded = {}
    for name in labels:
        if name and (key := fold_label(name)) and key != wanted:
            folded.setdefault(key, name)
    overlap = [key for key in folded if wanted and (wanted in key or key in wanted)]
    near = overlap + [key for key in get_close_matches(wanted, list(folded), n=limit, cutoff=0.6) if key not in overlap]
    return [folded[key][:60] for key in near[:limit]]


def expectation_message(step: str | None, wanted: Sequence[str], timeout: float, unmet: Sequence[str],
                        visible: Sequence[str], labels: Sequence[str], unread: str = '', scale: int = 1) -> str:
    """what an unmet expectation wanted and what the screen says instead, each once, then the wait and the screen (Go's observe.Unmet)"""
    alone = len(wanted) == 1
    named = {'the screen changes': 'the screen to change', 'another screen (navigated)': 'another screen'}
    expected = ' and '.join(item[8:] if item.startswith('visible ') else f'{item[5:]} to go' if item.startswith('gone ') else named.get(item, item)
                            for item in wanted)

    def instead(item: str) -> str:
        missing = next((v for v in visible if item == f'visible {v!r}'), None)
        if missing is not None:
            name = 'it' if alone else repr(missing)
            if near := [n for n in closest_labels(missing, labels, len(labels) or 1) if 3 * len(n) >= len(missing)][:3]:
                says = 'the screen says ' + ', '.join(map(repr, near))
                return (says if alone else f'{name} is not there, {says}') + (f'; {unread}' if unread else '')
            return f'{name} was not found, and {unread}' if unread else f'the screen has nothing like {name}'
        if item.startswith('gone '):
            name, unsure, why = item[5:].partition(' (not proven: ')
            return f"nobody can say that {name} is gone: {why.removesuffix(')')}" if unsure else f"{'it' if alone else name} is still there"
        return {'the screen changes': 'it did not', 'another screen (navigated)': 'it is the same screen'}.get(item, item)

    found = ', ' + '; '.join([instead(unmet[0]), *unmet[1:]]) if alone and unmet else ': ' + '; '.join(map(instead, unmet))
    more = f' (+{len(labels) - 8} more)' if len(labels) > 8 else ''
    screen = ' | '.join(label[:60] for label in labels[:8]) + more if labels else 'no readable labels'
    prefix = '' if step in (None, '', 'step', 'expect') else f'step {step!r}: '
    return f"{prefix}expected {expected}{found}. Waited {timeout:g} s{' of app time' if scale > 1 else ''}. Screen shows: {screen}"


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


def _classify_focused_field_secure(s, focus=None, info=None, query_if_missing=True):
    """Classify the currently focused text field for the journal: True (secure), False (proved non-secure), or 'unknown'.
    Fail-closed: recipe save emits literal text ONLY when field_secure is False."""

    import frostline_type_ack as ACK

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
        raw = focus.get('after') or focus.get('field_text') or ''
        if _secure(raw) or ACK.masked(raw) != raw:   # bullets, or the observer's "<secure: N chars>"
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


def cmd_type(a, *, secret_text=None):
    """A flow's inputText (`type` itself is the Go core's; this goes when flows are ported). Secret text comes from stdin or an in-memory flow value, uses HID only,
    deletes sensitive plans on success/failure, and reports its length. Flows skip
    field checks so raw command/query/before-after files are never created.
    """
    TS.FORGET_READS[0] = bool(a.secret)   # cv-ci r2: until the next type (a --submit reads the secret field too)
    TS.LAST_FIELD[0] = None   # hid-typing: set again by a checked secret (ack_type)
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
                           next=ERR.Step('look'))
        elif getattr(a, 'responder_hint', None):
            # flow-speed r2: a secret is typed without any query (review 8), so the flow passes the class of the text input it
            # last tapped (a flow's env-file value typed into a formatted field)
            focus = {'responder': str(a.responder_hint)}
        field_secure = True if a.secret else _classify_focused_field_secure(s, focus=focus)
        keys = hid_keys(text)
        if keys is None:
            raise Fail('usage', 'no US-keyboard key for %s; use --via text' % (
                'a character' if a.secret else repr(''.join(c for c in text if hid_keys(c) is None))))
        # lab 4 L4-0138: every HID type checks the field (L4-0137 did it for --secret only); --no-check skips it
        check = getattr(a, 'check', True)
        cls = (focus or {}).get('responder') or (focus or {}).get('field_class')
        if check and _controlled_field_class(cls) and (not a.secret or getattr(a, 'paced_check', False)):
            # hid-typing: a field whose app sets its value back (a controlled text input of a script framework) gets one acknowledged key
            # at a time (frostline_type_ack); a secret only when the flow checks it (cv-ci r2: forgotten tree reads, no query)
            # fail closed: a field not proved plain (field_secure 'unknown') is handled like a secure one
            out.update(ack_type(s, text, keys, secret=bool(a.secret), sensitive=field_secure is not False, focus=focus))
            hidden = bool(out.pop('_hidden', True))
            out['field_secure'] = True if hidden else field_secure
            if hidden:   # not even the text the caller gave is echoed
                out['text'] = '<secret: %d chars>' % len(text)
            if a.verify and not a.secret:
                out['field'] = out.get('got')
                out['responder'] = cls
            if a.secret:
                out['verify'] = 'skipped: the field query logs the field contents'
            return out
        before = field_values(s) if check else None
        if check and type_echo_enabled(before, a.secret):
            out.update(type_echo(s, text, keys, before))
            out['field_secure'] = True if out.get('compare') in ('hash', 'length') else field_secure
            return out
        gap = 40
        selection = _selection_before(s, before) if check else None
        n, r = send_plan(s, plan_text_keys(keys, gap_ms=gap), timeout=10 + (0.08 + gap / 1000.0) * len(text), sensitive=bool(a.secret))
        if a.secret:
            forget_files(frames(s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        out.update(plan=n, injector=r.get('status'), ok=r.get('status') == 'done')
        if check and out['ok']:
            out.update(secret_check(s, text, keys, before, secret=a.secret, selection=selection))
        elif check:   # it may still land: never sent again (on a timer, late keys were typed twice)
            out['check'] = 'unverified: outcome unknown (the injector did not say the keys finished); nothing was sent again'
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
                       next=ERR.Step('look'))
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
# MEASURED canon 4.37.6 r2, T3 Code's search bars (a UISearchBar whose text the app's script sets back), 10 words,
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
TYPE_SETTLE_S = 1.0
# lab 4 L4-0175: a secure field is judged by its text (the observer's keyed hash), not only by its bullet count. A kit whose
# observer predates L4-0175 sends no hash and the check stays a count ('compare': 'length'). FROSTLINE_TYPE_HASH=0: off.
TYPE_HASH = os.environ.get('FROSTLINE_TYPE_HASH', '1') != '0'
TYPE_FOCUS_WAIT_S = 3.0   # L4-0177: text path, no focused field yet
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
            h = [x for x in hosted_trees(s, False, extra, only_pid=only_pid) if x['nodes']]   # one that gave no answer has none
            if not h:
                return None
            nodes = [dict(n, synthetic='hosted', pid=x['pid'], hi=int(n.get('i', 0))) for x in h for n in x['nodes']]
        else:
            nodes = get_tree(s, False, extra, forget=bool(key) or TS.FORGET_READS[0]).get('nodes', [])
    except Fail:
        return None
    out = {}
    for n in nodes:
        web = bool(n.get('web')) or n.get('cls') == 'WKWebElement'
        # a known empty input reads '' (a native one's value is then its placeholder); an absent key is a field this read did not see
        empty = n.get('empty') is True or bool(web and n.get('field') and n.get('value') in (None, ''))
        if not empty and n.get('value') in (None, ''):
            continue
        v = '' if empty else str(n['value'])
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


# A controlled field: the app's script sets the value back on every change (a script framework's controlled text input), so a key that
# arrives while that write is landing is lost. hid-typing (MEASURED lab 2, 2026-11-23): a fixed key gap cannot fit the script's
# round trip, which grows with CPU contention; such a field is typed one acknowledged key at a time (frostline_type_ack).
KEY_GAP_CAP_MS = 250
CONTROLLED_FIELD_CLASS_PREFIXES = tuple(MK.load()['controlled_field_class_prefixes'])   # from the shipped extensions' markers


def _controlled_field_class(cls):
    return bool(cls) and bool(CONTROLLED_FIELD_CLASS_PREFIXES) and str(cls).startswith(CONTROLLED_FIELD_CLASS_PREFIXES)


def _input_values(s: dict, cls: str | None = None, caps: list | None = None, labels: dict | None = None) -> dict[tuple, str] | None:
    """{node key: value} of the text inputs in the app's tree ('' for an empty one), only those of class CLS when one has it;
    None when the tree cannot be read. Reads follow TS.FORGET_READS (a secret's are removed once read)."""
    try:
        tree = get_tree(s, False, 'noax' if TYPE_SETTLE else '', forget=TS.FORGET_READS[0])
    except Fail:
        return None
    if caps is not None:
        caps.extend(tree.get('caps') or ())   # what the observer can do (hid-typing: "caret")
    nodes = tree.get('nodes', [])
    fields = [n for n in nodes if not n.get('synthetic') and (n.get('field') or n.get('secure') or n.get('isSecure')
                                                             or 'TextField' in str(n.get('cls')) or 'TextView' in str(n.get('cls')))]
    if cls and any(n.get('cls') == cls for n in fields):
        fields = [n for n in fields if n.get('cls') == cls]
    if labels is not None:   # what identifies each input apart from its place in the tree
        labels.update({_value_key(n): (n.get('cls'), n.get('label'), n.get('id')) for n in fields})
    return {_value_key(n): _input_value(n) for n in fields}


def _input_value(n: dict) -> str:
    """a text input's value in the tree: '' when the observer says it is empty ("empty", on every input node). An older
    observer reports an empty field's placeholder as its value (MEASURED: the probe's empty "Phone" read "Phone"), and a field
    holding that very text reads the same: such a value is returned as it is, and erase tells the two apart by a backspace"""
    v = n.get('value')
    if n.get('empty') is True or v is None:
        return ''
    return str(v)


class _AckQuery:
    """the focused responder's text, one observer query per read (never while a secret's reads are forgotten: review 8). A
    secure input's report "<secure: N chars>" reads as N bullets, so it is judged by its length."""

    def __init__(self, s: dict) -> None:
        self.s, self.before, self.saw_secure = s, '', False

    def read(self) -> str | None:
        import frostline_type_ack as ACK

        q = text_cmd(self.s, 'query', forget=True)
        if q.get('status') != 'ok' or not q.get('still_first_responder'):
            return None
        raw = q.get('after', q.get('field_text'))
        v = ACK.masked(None if raw is None else str(raw))
        self.saw_secure = self.saw_secure or (raw is not None and v != str(raw))   # "<secure: N chars>", N = 0 too
        return v

    def start(self) -> str | None:
        v = TS.settled(self.read)   # cv-ci r2: a flow erases a prefilled value right before typing; start from what settled
        self.before = v or ''
        return v

    def measure(self, _before: str, value: str, text: str) -> tuple[int, int] | None:
        import frostline_type_ack as ACK

        return ACK.split(self.before, value, text)


class _AckTree:
    """a field read from the tree, every read forgotten while a secret is in play: the one text input of the tapped class,
    else the one that changes first (typing: the one the first key shows up in)"""

    def __init__(self, s: dict, text: str, cls: str | None) -> None:
        self.s, self.text, self.cls = s, text, cls
        self.base: dict[tuple, str] = {}
        self.field: tuple | None = None
        self.before, self.saw_secure, self.caret_ok, self.empty_known = '', False, False, False
        self.labels: dict = {}   # node key -> (class, label, identifier), of the latest read
        self.mark: tuple | None = None   # the tracked field's (class, label, identifier)

    def bind(self, key: tuple, before: str) -> None:
        self.field, self.before, self.mark = key, before, self.labels.get(key)

    def label(self, key: tuple | None) -> str | None:
        mark = self.labels.get(key) if key is not None else None
        return None if mark is None or mark[1] is None else str(mark[1])

    def _values(self) -> dict[tuple, str] | None:
        import frostline_type_ack as ACK

        caps: list = []
        self.labels = {}
        now = _input_values(self.s, self.cls, caps, self.labels)
        self.caret_ok = self.caret_ok or 'caret' in caps
        self.empty_known = self.empty_known or 'empty' in caps
        if now is None:
            return None
        out = {i: ACK.masked(v) or '' for i, v in now.items()}
        self.saw_secure = self.saw_secure or any(ACK.secure(v) for v in out.values())
        return out

    def start(self) -> str | None:
        base = TS.settled(self._values)
        if base is None:
            return None
        self.base = base
        remembered = TS.LAST_FIELD[0]
        key = remembered if isinstance(remembered, tuple) and remembered in base else next(iter(base)) if len(base) == 1 else None
        if key is not None:   # the input the last secret went into, or the one input of the class
            self.bind(key, base[key])
        return self.before

    def read(self) -> str | None:
        import frostline_type_ack as ACK

        now = self._values()
        if now is None:
            return None
        if self.field is None:
            hits = [i for i, v in now.items() if v != self.base.get(i)
                    and (not self.text or (ACK.progress(self.base.get(i, ''), v, self.text) or 0) >= 1)]
            if len(hits) != 1:
                return self.before
            self.bind(hits[0], self.base.get(hits[0], ''))
        if self.labels.get(self.field) != self.mark:
            # the tree changed shape (a banner mounted, a sheet went): find the field again by what it is, not where it was
            same = [k for k, m in self.labels.items() if m == self.mark]
            if len(same) != 1:
                return None   # gone, or not one field like it: unreadable, never empty
            self.field = same[0]
        return now.get(self.field)

    def measure(self, _before: str, value: str, text: str) -> tuple[int, int] | None:
        import frostline_type_ack as ACK

        return ACK.split(self.before, value, text)

    def placeholder(self, value: str) -> bool:
        """may VALUE be the focused field's placeholder (an older observer, a value equal to the node's label)"""
        label = self.label(self.field)
        return not self.empty_known and label is not None and value == label


# typing-8dev r2 (MEASURED lab 6, 8 devices on 8 vCPUs): while a first key's text was late, the app's main thread waited for a CPU
# 27-55% of the time; an idle device's waits are near 0. Above this share the device counts as starved (frostline_type_ack
# FIRST_ECHO_WAIT).
ACK_STARVED_WAIT_SHARE = 0.2


def _main_thread_wait(pid: int) -> tuple[int, int] | None:
    """(ns on a CPU, ns waiting for one) of the app's main thread (/proc schedstat); None when it cannot be read"""
    try:
        with open('/proc/%d/task/%d/schedstat' % (pid, pid)) as f:
            run_ns, wait_ns = f.read().split()[:2]
        return int(run_ns), int(wait_ns)
    except (OSError, ValueError):
        return None


# reliability 12-16 (MEASURED lab 6, 16 FlowLab flows at once on 8 vCPUs): all 5 failures of 32 were a tapOn no-change retry after a
# first tap that had worked: the starved app drew its push later and the retry hit the next screen's row. While the app's cgroup
# waits for a CPU (ACK_STARVED_WAIT_SHARE of the time) the check waits, at most this long; then it gives the retry up.
FLOW_RETRY_STARVED_S = 3.0


def _app_cpu_wait(s: dict) -> tuple[float, int] | None:
    """(monotonic s, µs some task of the app's cgroup waited for a CPU: its cpu.pressure total); None when it cannot be read"""
    try:
        cg = Path(f'/proc/{app_process(s)}/cgroup').read_text().split('::', 1)[1].strip()
        return time.monotonic(), int((Path('/sys/fs/cgroup' + cg) / 'cpu.pressure').read_text().split('total=', 1)[1].split()[0])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def _wait_while_starved(s: dict, mark: tuple[float, int] | None) -> dict | None:
    """None: the app was not starved since MARK (or unreadable); else it waits in 0.25 s steps for one in which the app was not"""
    start, waited = None, 0.0
    while mark is not None and (now := _app_cpu_wait(s)) is not None:
        start = now[0] if start is None else start
        waited = now[0] - start
        if (now[1] - mark[1]) / 1e6 < ACK_STARVED_WAIT_SHARE * (now[0] - mark[0]):
            break
        if waited >= FLOW_RETRY_STARVED_S:
            return {'waited_s': round(waited, 2), 'gave_up': True}
        mark = now
        time.sleep(0.25)
    return {'waited_s': round(waited, 2), 'gave_up': False} if waited else None


class _AckPorts:
    def __init__(self, s: dict, keys: list, reader: _AckQuery | _AckTree, sensitive: bool) -> None:
        self.s, self.keys, self.reader, self.sensitive = s, keys, reader, sensitive
        self.sent = 0
        self.caret_verb = True
        self.wait_mark: tuple[float, int] | None = None   # (monotonic s, main-thread wait ns) at the last starved() call

    def _send(self, steps: list) -> bool:
        n, r = send_plan(self.s, steps, timeout=10, retry=False, sensitive=self.sensitive)
        if self.sensitive:
            forget_files(frames(self.s), ['frostline-input-plan-%d.bin' % n, 'frostline-input-plan-%d.taken' % n])
        why = None if self.sent else _nothing_took_it(r.get('status'), n)
        if why:
            raise why
        self.sent += 1
        return r.get('status') == 'done'

    def key(self, index: int) -> bool:
        return self._send(plan_text_keys([self.keys[index]]))

    def backspace(self) -> bool:
        return self._send(plan_keys([KEYS['backspace']]))

    def caret_end(self) -> bool:
        """the observer's caret verb (UITextInput selectedTextRange, never a key chord): only a single-line left-to-right
        input is moved, and its reply carries offsets and flags, never text. A kit without the verb: False."""
        if not self.caret_verb or (isinstance(self.reader, _AckTree) and not self.reader.caret_ok):
            # a reader that never queries sends the verb only to an observer that said it has it: an older observer would
            # answer an unknown verb with the field's text
            return False
        try:
            r = text_cmd(self.s, 'caret', 'end', forget=True)
        except (Fail, OSError):
            return False
        if r.get('status') == 'unknown-verb':
            self.caret_verb = False
        return r.get('status') == 'ok' and r.get('moved') is True

    def read(self) -> str | None:
        return self.reader.read()

    def starved(self) -> bool | None:
        """has the app's main thread waited for a CPU ACK_STARVED_WAIT_SHARE of the time since the last call (None: unknown)"""
        pid = app_process(self.s)
        got = _main_thread_wait(pid) if pid else None
        if got is None:
            return None
        now, mark = time.monotonic(), self.wait_mark
        self.wait_mark = (now, got[1])
        if mark is None or now - mark[0] <= 0:
            return None
        return (got[1] - mark[1]) / 1e9 / (now - mark[0]) >= ACK_STARVED_WAIT_SHARE

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def ack_type(s: dict, text: str, keys: list, *, secret: bool, sensitive: bool = False, focus: dict | None = None) -> dict:
    """hid-typing: TEXT into the focused controlled field, one acknowledged key at a time (frostline_type_ack). The result says
    ok only when the field shows the whole text (exactly, or its letters and digits with formatting added); otherwise error
    'verify' with what was typed and what the field shows. SECRET (a flow or --secret value) reads the tree with forgotten
    reads and never queries; a secret or a secure field (SENSITIVE, or seen secure while typing) reports lengths and positions
    only."""

    import frostline_type_ack as ACK

    cls = (focus or {}).get('responder') or (focus or {}).get('field_class')
    reader = _AckTree(s, text, cls) if secret or TS.FORGET_READS[0] else _AckQuery(s)
    before = reader.start()
    if before is None:
        return {'ok': False, 'error': 'verify', 'check': 'unverified: the field could not be read before typing',
                '_hidden': secret or sensitive or reader.saw_secure}
    ports = _AckPorts(s, keys, reader, secret or sensitive or reader.saw_secure)
    t0 = time.monotonic()
    res = ACK.run(ports, before, text, measure=reader.measure)
    st, value = res.state, res.value
    hide = secret or sensitive or reader.saw_secure or ACK.secure(value or '') or ACK.secure(reader.before)
    if isinstance(reader, _AckTree) and reader.field is not None:
        TS.LAST_FIELD[0] = reader.field   # a following eraseText erases this field, not a guess
    out = {'_hidden': hide, 'pacing': 'ack', 'keys_sent': ports.sent, 'repairs': st.total_repairs, 'still_ms': round(st.still_s * 1000),
           'echo_ms': round(st.echo_seen_s * 1000), 'type_s': round(time.monotonic() - t0, 2)}
    if st.first_wait_extended:   # FIRST_ECHO_WAIT: a starved device's first key was waited for past ECHO_FIRST_S (reported)
        out['first_key_wait_ms'] = round(st.first_wait_s * 1000)
    # one key over a selection: the field holds the whole text where the selection was
    replaced = st.reason == 'changed' and bool(reader.before) and not ACK.secure(value or '') and _inserted(reader.before, value or '', text)
    if res.ok or replaced:
        out.update(ok=True, check='ok' if not st.total_repairs else 'ok after %d repair%s' % (st.total_repairs, 's' if st.total_repairs > 1 else ''),
                   compare='insertion' if replaced else 'length' if hide and ACK.secure(value or '') else ACK.compare_kind(reader.before, value or '', text))
        if not hide:
            out['got'] = value
        return out
    out.update(ok=False, error='verify', reason=st.reason,
               check='mismatch: ' + ACK.mismatch(reader.before, value, text, secret=hide, shown=st.k))
    if hide:
        out.update(expected_chars=len(text), matched_chars=st.k)
    else:
        out.update(expected=reader.before + text, got=value, matched_chars=st.k)
    return out


def _ack_erase(s: dict, count: int, cls: str | None, sensitive: bool) -> dict:
    """hid-typing: Maestro eraseText into a controlled field, one acknowledged backspace at a time. While a secret's reads are
    forgotten the field is read from the tree (no query): the field the secret went into, the one input of its class, else the
    one a first backspace shortens. A secret or a secure field reports lengths only. Never ok without the field read."""

    import frostline_type_ack as ACK

    tree = bool(TS.FORGET_READS[0])
    reader = _AckTree(s, '', cls) if tree else _AckQuery(s)
    if reader.start() is None:
        raise StepFailed('eraseText: the field could not be read')
    ports = _AckPorts(s, [], reader, sensitive or reader.saw_secure)
    probed = 0
    if isinstance(reader, _AckTree) and reader.field is None:
        if not reader.base:   # no text input in the tree: nothing seen, so never a success
            raise StepFailed('eraseText: no text input on the screen')
        if reader.empty_known and not any(reader.base.values()):   # the observer says every input is empty
            return {'erased': 0, 'pacing': 'ack', 'backspaces_sent': 0, 'field': '<0 characters>'}
        ports.backspace()   # which of the inputs is focused: the one the backspace shortens
        probed, end = 1, time.monotonic() + ACK.ECHO_FIRST_S
        while reader.field is None and time.monotonic() < end:
            time.sleep(0.05)
            now = reader._values()
            if now is None:
                break
            # shorter, or (an older observer) its last character went and its placeholder shows
            hits = [i for i, v in now.items() if v != reader.base.get(i, '') and (
                len(v) < len(reader.base.get(i, '')) or (not reader.empty_known and v == reader.label(i)))]
            if len(hits) > 1:
                break
            if hits:
                reader.bind(hits[0], now[hits[0]])
        if reader.field is None:
            raise StepFailed('eraseText: could not tell which of %d inputs has focus (one backspace sent)' % len(reader.base))
    er = ACK.erase(ports, count - probed, placeholder=reader.placeholder if isinstance(reader, _AckTree) else None)
    hide = sensitive or reader.saw_secure or ACK.secure(er.value or '')
    if er.reason:   # any reason is a failure: success is only the field seen empty or every deletion seen
        left = 'nothing readable' if er.value is None else ('%d characters' % len(er.value)) if hide else repr(er.value)
        raise StepFailed('eraseText stopped after %d of %d characters (%s): the field shows %s' % (
            er.deleted + probed, count, er.reason, left))
    out = {'erased': er.deleted + probed, 'pacing': 'ack', 'backspaces_sent': er.sent + probed}
    out['field'] = ('<%d characters>' % len(er.value or '')) if hide else er.value
    return out


# Only an observed formatting character enables the relaxed comparison.
# The caller must have typed only letters and digits, so typed punctuation is never ignored.
FORMAT_CHARS = frozenset(' ()-+./')


def _format_verdict(got, text):
    """Compare the alphanumeric content of an observed formatted value."""
    if not text.isalnum() or not any(c in FORMAT_CHARS for c in got):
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
    # changed the text" (answered ok while the field kept 3-5 of 10 digits, MEASURED cv-ci r1, a formatted phone field every run).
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


def _inserted(b, v, text):
    """is V the field's earlier text B with all of TEXT at one place, over nothing (a caret) or over a selection"""
    n = len(text)
    return len(v) <= len(b) + n and any(v[p:p + n] == text and b.startswith(v[:p]) and b.endswith(v[p + n:]) for p in range(len(v) - n + 1))


def _own_chars(b, v):
    """how many of V's last characters are certainly new since the field held B: all a retype may delete. None: not proved (B
    holds text V does not start with: a mid-field caret or a replaced selection; a secure B; a field not seen before)"""
    if b == '':
        return len(v)
    return len(v) - len(b) if b is not None and not _secure(b) and v.startswith(b) else None


def _arrived(before, after, text, key=None):
    """(field index, state) for the field the text went into: state 'ok', or ('short'|'long'|'differs', typed length)"""
    return _arrived_how(before, after, text, key)[:2]


def _arrived_how(before, after, text, key=None):
    """_arrived plus how the field was compared (lab 4 L4-0175): 'content' (a plain field: its text), 'hash' (a secure field
    with the observer's keyed hash: its text, compared in this process) or 'length' (a secure field without one, or one that
    held text before: its bullet count only)"""
    changed = [i for i in after if after[i] != before.get(i, '')]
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
        if b and len(v) == len(b) + len(text) and _inserted(b, v, text):   # the caret was inside the text
            return i, 'ok', 'insertion'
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
    if not text.isalnum() or any(_secure(v) and v != before.get(i) for i, v in after.items()):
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


def _echo_caret(s, field, value, *, settle=False):
    """Read offsets from a native observer that advertises the text-free caret verb."""
    if not s.get('frames') or _hosted_pid(field) is not None or getattr(value, 'web', False):
        return None
    length = len(value.encode('utf-16-le')) // 2

    def read():
        caret = text_cmd(s, 'caret', forget=True)
        if caret.get('status') != 'ok' or caret.get('length') != length:
            return None
        offset = caret.get('caret')
        if not isinstance(offset, int) or not 0 <= offset <= length:
            return None
        return offset, caret.get('selected'), caret.get('multiline'), caret.get('rtl')

    try:
        # An older observer can answer an unsupported verb with the field's text.
        if 'caret' not in (get_tree(s, False, 'noax', forget=True).get('caps') or ()):
            return None
        return TS.settled(read, still=0.2, cap=1.0) if settle else read()
    except (Fail, OSError):
        return None


def _echo_append_caret(s, field, value):
    """Before another append, repair a collapsed caret that drifted into confirmed text."""
    caret = _echo_caret(s, field, value, settle=True)
    if caret is None:
        return True
    offset, selected, multiline, rtl = caret
    if selected != 0 or multiline or rtl or offset == len(value.encode('utf-16-le')) // 2:
        return True
    try:
        reply = text_cmd(s, 'caret', 'end', forget=True)
    except (Fail, OSError):
        return False
    return reply.get('status') == 'ok' and reply.get('moved') is True


def _expanded_echo(s, field, previous, value, base, prefix, expanded):
    """Confirm a new key in a plain field with an app-supplied suffix.

    A completion can leave the insertion point before the suffix or at the end.
    Check the accumulated literal prefix for the former and the previous echo plus
    the new key for the latter. For a mid-field insertion, confirm the new key at
    the observer's insertion point and preserve the preceding text. A run of the
    current key alone is ambiguous with multiple deliveries.
    """
    if value == previous or _secure(value) or _secure(previous):
        return False
    key = prefix[-1]
    for expected in (base + prefix, prefix):
        if value.startswith(expected) and not previous.startswith(expected):
            suffix = value[len(expected):]
            if suffix and any(c != key for c in suffix):
                return True
    expected = previous + key
    if expanded and value.startswith(expected):
        return value == expected or any(c != key for c in value[len(expected):])
    if len(value) <= len(previous) + (0 if expanded else 1):
        return False
    # The key must be the first difference from the last echo. A value that differs
    # only by repeated copies of this key is not evidence of app completion.
    start = next((j for j, (old, new) in enumerate(zip(previous, value, strict=False)) if old != new),
                 min(len(previous), len(value)))
    if start == len(value) or value[start] != key or all(c == key for c in value[start:]):
        return False
    caret = _echo_caret(s, field, value)
    return caret is not None and caret[0] == len(value[:start + 1].encode('utf-16-le')) // 2



def type_echo(s, text, keys, before):
    """L4-0163: one outstanding character under concurrent device load. Never replay uncertain input.
    Secure values are compared only by length in memory; no value, key usage or prefix is returned.
    A completion stays in the field. Each later key goes once to the app's current
    selection or caret. If the entire input is already visible, there are no more
    keys to send. An unchanged value never acknowledges a subsequent key. For a
    literal append, let the native caret settle and restore it if the app moved
    it into the confirmed prefix without selecting anything.
    """
    field = None
    formatted = expanded = False
    previous = None
    started = time.monotonic()
    for offset, key in enumerate(keys, 1):
        if previous and not (formatted or expanded or _secure(previous)) and previous in (text[:offset - 1], before.get(field, '') + text[:offset - 1]):
            if not _echo_append_caret(s, field, previous):
                return {'ok': False, 'error': 'verify', 'check': 'echo: caret could not be restored; input not replayed',
                        'confirmed_chars': offset - 1}
        n, result = send_plan(s, plan_text_keys([key]), retry=False, sensitive=True)
        why = _nothing_took_it(result.get('status'), n) if offset == 1 else None
        if why:
            raise why
        if result.get('status') != 'done':
            return {'ok': False, 'error': 'verify', 'check': 'echo: injector did not finish; input not replayed',
                    'confirmed_chars': offset - 1}
        end = time.monotonic() + 15.0
        while True:
            after = field_values(s, _hosted_pid(field))
            if after is None:
                return {'ok': False, 'error': 'verify', 'check': 'echo: field unavailable; input not replayed',
                        'confirmed_chars': offset - 1}
            # Once a formatter, completion or secure echo identifies the field, keep using it.
            pinned = formatted or expanded or _secure(previous or '')
            candidates = ({field: after[field]} if field in after else {}) if pinned else after
            if expanded and candidates.get(field) == previous:
                candidates = {}
            i, status = _arrived(before, candidates, text[:offset])
            if status != 'ok' and not expanded and not (i is not None and _secure(after.get(i))):
                # flow-speed r1: a formatting field ("(2" for "2") echoes the typed letters and digits
                j = _formatted_echo(before, after, text[:offset], text, field)
                if j is not None:
                    i, status = j, 'ok'
                    formatted = True
            if status != 'ok' and i is not None and not formatted and (field is None or field == i):
                base = before.get(i, '')
                prior = base if previous is None else previous
                if _expanded_echo(s, i, prior, after[i], base, text[:offset], expanded):
                    status = 'ok'
                    expanded = True
            if status == 'ok':
                field, previous = i, after[i]
                break
            if time.monotonic() >= end:
                if offset == 1 and i is None:
                    return type_unobserved(s, text, keys, before)
                return {'ok': False, 'error': 'verify', 'check': 'echo: character not confirmed; input not replayed',
                        'confirmed_chars': offset - 1, 'echo_lengths': sorted(len(v) for v in after.values())}
            time.sleep(0.02)
        if expanded and previous in (text, before.get(field, '') + text):
            break
    return {'ok': True, 'check': 'ok', 'pacing': 'echo', 'confirmed_chars': len(keys),
            'settle_s': [round(time.monotonic() - started, 3)]}


def _selection_before(s, before):
    """(characters selected, UTF-16 length) of the focused native field, from the observer's text-free caret verb, or None"""
    if not before or not any(before.values()):
        return None
    try:
        if 'caret' not in (get_tree(s, False, 'noax', forget=True).get('caps') or ()):
            return None
        r = text_cmd(s, 'caret', forget=True)
    except (Fail, OSError):
        return None
    return (r.get('selected'), r.get('length')) if r.get('status') == 'ok' else None


def secret_check(s, text, keys, before, secret=True, selection=None):
    if before is None:
        return {'check': 'unverified: the tree could not be read before typing'}
    import secrets as _secrets
    key = _secrets.token_hex(16) if TYPE_HASH else None   # L4-0175: this check's own key, never written to a report
    retyped, pid, waited, how = 0, None, [], None
    gap = None
    while True:
        after, i, st = None, None, None
        t0 = time.time()
        deadline, last, since = t0 + 1.5, object(), t0
        while True:   # the field updates on the app's (or the hosted process's) main thread: allow it a moment
            time.sleep(0.5 if pid is not None else 0.25)   # C99: a hosted web field's read runs a script in WebContent
            after = field_values(s, pid, key)
            if after is None:
                return {'check': 'unverified: the tree could not be read after typing'}
            i, st, how = _arrived_how(before, after, text, key)
            if st == 'ok':
                r = {'check': 'ok' if not retyped else 'ok after %d retype%s' % (retyped, 's' if retyped > 1 else ''), 'compare': how}
                if retyped:   # lab 5 r14: the pace that worked, so a caller can see this field needs slow keys
                    r['retype_gap_ms'] = gap
                if TYPE_SETTLE:
                    r['settle_s'] = waited + [round(time.time() - t0, 2)]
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
        own = _own_chars(before.get(i), after[i])   # never delete what this type did not put there
        held = before.get(i)
        if selection is not None and selection[0]:   # a selection takes characters away as the keys add theirs
            own = None
        elif (own is not None and held and not _secure(after[i]) and _inserted(held, after[i], text)
              and selection != (0, len(held.encode('utf-16-le')) // 2)):
            return {'check': 'unverified: the field reads as the text over a selection, or as lost keys, and the selection '
                             'before typing is not known; nothing erased', 'compare': how}
        if not secret and own is not None and st[0] == 'differs' and not _secure(after[i]) and not _key_loss(before.get(i) or '', after[i], text):
            # L4-0138: plain text the app changed (smart dashes "--" -> en dash, autocorrect, formatting): not a lost key
            # (MEASURED turn 39 stress: Swiftfin's username field turned "--" into an en dash)
            r = {'check': 'ok: the app changed the text (%d characters arrived)' % st[1]}
            if retyped:   # r2: a retype that ended in a formatted value still tells the pace that worked
                r['retype_gap_ms'] = gap
            return r
        if secret and isinstance(st, tuple) and not _secure(after[i]) and (  # cv-ci r2: frostline_type_secret.formatted
                r := TS.formatted(before.get(i), after[i], text, retyped, gap, _format_verdict)):
            return r
        if own is None:
            b = before.get(i)
            if b and not _secure(after[i]) and _inserted(b, after[i], text):   # the keys replaced a selection
                return {'check': 'ok', 'compare': 'insertion'}
            return {'check': 'unverified: the typed text is not whole at one place beside the earlier text; nothing erased', 'compare': how}
        if retyped >= SECRET_RETYPES:
            return {'ok': False, 'check': 'mismatch: the field holds %s characters where %d were typed, after %d retypes%s' % (
                st[1], len(text), retyped, ' (other characters)' if st[0] == 'differs' else ''), 'compare': how, 'error': 'verify',
                    **({'settle_s': waited} if TYPE_SETTLE else {})}
        b = before.get(i) or ''
        retyped += 1
        # lab 5 r14: the retype and the backspaces before it are paced slower than the first try (RETYPE_GAPS_MS): at 40 ms the
        # same field that lost keys lost backspaces too ("held 9 of 11 characters and could not be cleared", MEASURED 3 of 20)
        gap = min(KEY_GAP_CAP_MS, RETYPE_GAPS_MS[min(retyped, len(RETYPE_GAPS_MS)) - 1])
        n, _ = send_plan(s, plan_keys([KEYS['backspace']] * own, gap_ms=gap), timeout=10 + gap / 1000.0 * own)
        time.sleep(0.4)
        cleared = field_values(s, pid)
        if TYPE_SETTLE:   # C99: the backspaces are applied as late as the keys were: wait for the field to empty
            end = time.time() + _settle_deadline(i, st[1] + 2, after.get(i))
            while (cleared is not None and cleared.get(i) not in (None, '', before.get(i))) and time.time() < end:
                time.sleep(0.25)
                cleared = field_values(s, pid)
            left = cleared.get(i) if cleared is not None else None
            if left not in (None, '', before.get(i)) and not b:
                # L4-0176: keys still landing after the judgment (MEASURED: canon4.32 Voyager "held 22 of 23 and could not be
                # cleared") leave more than was counted: delete what the field holds now, once, and wait again
                send_plan(s, plan_keys([KEYS['backspace']] * len(left), gap_ms=gap), timeout=10 + gap / 1000.0 * len(left))
                end = time.time() + _settle_deadline(i, len(left) + 2, after.get(i))
                while time.time() < end:
                    time.sleep(0.25)
                    cleared = field_values(s, pid)
                    if cleared is None or cleared.get(i) in (None, '', before.get(i)):
                        break
        if cleared is None or cleared.get(i) not in (None, '', before.get(i)):   # back to what it held (or its placeholder)
            return {'ok': False, 'check': 'mismatch: the field held %s of %d characters and could not be cleared' % (st[1], len(text)),
                    'compare': how, 'error': 'verify', **({'settle_s': waited} if TYPE_SETTLE else {})}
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




def _run_source(run, current=None):
    """Identify the exact run shown, including records predating the session mirror."""
    import frostline_runs as FRU
    cands = stored_sessions()
    actual = Path(run).resolve()
    saved = current if current and Path(current.get('run') or '.').resolve() == actual else FRU.session_of(actual, cands.values())[0]
    if saved and Path(saved.get('run') or '.').resolve() != actual:
        saved = None
    device = (saved or {}).get('device')
    if not device and saved:
        for key, candidate in cands.items():
            if key != SS.SOLO and FRU.session_of(actual, [candidate])[1] == 'session record':
                device = key
                break
    return saved, {**(saved or {}), 'run': str(actual), 'device': device or 'solo'}


def _run_arg(name, *, keyed: bool = False):
    """The run NAME names (the newest for none or `last`), the way it was found, and the session record that made it.
    KEYED: the core did not see this command, so a private device's run is asked for its key here (frostline_runs.hidden_runs)."""
    import frostline_runs as FRU
    current = read_session()
    d, how = FRU.resolve(name, RUNS, current, mine=DEVICE, keyed=keyed)
    if d is None and how.endswith(FRU.SHUT_RUN):
        raise Fail('permission', how, next=ERR.Step(hint="put FROSTLINE_DEVICE_KEY=FILE before the command, FILE being the key's file it was started with"))
    if d is None:
        raise Fail('not-found', how, next=ERR.Step('run', 'list'))
    saved, _ = _run_source(d, current)
    return FRU, d.resolve(), how, saved


def _list_runs(limit, internal=False, *, keyed: bool = False):
    import frostline_runs as FRU
    return FRU.list_runs(RUNS, limit, internal=internal, mine=DEVICE, keyed=keyed)


def cmd_run(a):
    from frostline_commands import flows

    return flows.run(a, CommandHost(globals(), entry_file=CLI_FILE))



def name_tabs(nodes, s=None):
    """canon4.11 H13: synthetic tab-slot labels come from the app fixture (the lab harness), none for generic apps."""
    f = fixture(s)
    return f.name_tabs(nodes) if f else nodes


def system_alert(s):
    """lab 2 C47's state file: the system alert DisplayHost draws above the app (permission prompts: notifications, camera, ...)
    while it waits for a tap; None when no alert is up"""
    try:
        import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
        d = FRU.read_guest_json(frames(s) / 'frostline-system-alert.json', 1 << 20) or {}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return d if d.get('state') == 'visible' else None   # system_alert.m: visible | answered | cancelled


HOSTED_TREE_TIMEOUT_S = 4.0
# hosted processes asked at once: a view service or two shows at a time, so the read costs one reply timeout at most
HOSTED_TREE_MAX = 8


def hosted_cmd(s, pid, verb, argument='', timeout=HOSTED_TREE_TIMEOUT_S, *, deadline: float | None = None):
    """lab 2 C96: one text-channel command to hosted process <pid> (FrostlineHostedTree.dylib in a view-service job), or None"""
    fr = frames(s)
    base = 'frostline-hosted-%d-text' % pid
    with Flock(STATE / 'text.lock', deadline):
        if deadline is not None:
            _remaining_tree_time(deadline)
        n = 1
        while any((fr / ('%s-%s-%d%s' % (base, k, n, x))).exists() for k, x in (('cmd', '.txt'), ('cmd', '.taken'), ('result', '.json'))):
            n += 1
        body = verb + '\n' + say_wait(verb, argument, timeout, deadline)
        OA.write_beneath(guest_root(fr), fr / ('%s-cmd-%d.txt' % (base, n)), body.encode())   # SEC-H2
    result = fr / ('%s-result-%d.json' % (base, n))
    clock = time.monotonic if deadline is not None else time.time
    until = clock() + timeout
    if deadline is not None:
        until = min(until, deadline)
    while clock() < until:
        try:
            return _control_receipt(result, 4 << 20)   # the hosted process's reply: no link, no FIFO, bounded
        except (OSError, ValueError):
            time.sleep(min(0.01, max(0, until - clock())))
    # left in place: the process claims its commands strictly in order, so removing an unclaimed one would stall its channel
    # for good (it answers this one late, to nobody)
    return None


def hosted_trees(s, all_nodes=False, extra='', only_pid=None, *, deadline: float | None = None):
    """lab 2 C96 (W4-16): the trees of the hosted view-service processes that show something now. A sheet a view service draws
    above the app (iOS's "Save Password?" from SafariViewService, share sheets, hosted pickers, view-service alerts, extensions
    DisplayHost launched) is that process's window, not the app's, so it was missing from ui-tree and tap-label could not answer
    it (flows used tap_hosted at fixed points). Each hosted process with FrostlineHostedTree.dylib announces itself with
    /frames/frostline-hosted-<pid>.ready and answers the same `tree` verb; it reports only windows of a foreground scene.
    MEASURED lab 2 t25: a hosted scene's windows are screen-sized (0,0,402,874), so its frames are display points as they are,
    and DisplayHost's hit test routes a tap at them to that process (C69). FROSTLINE_HOSTED_TREE=0 = off."""
    if os.environ.get('FROSTLINE_HOSTED_TREE', '1') == '0':
        return []
    import frostline_runs as FRU
    jobs = []
    for rd in sorted(frames(s).glob('frostline-hosted-*.ready')):
        try:
            pid = int(rd.name[len('frostline-hosted-'):-len('.ready')])
        except ValueError:
            continue
        # the device writes the announcement: only a process the kernel places in this session's launch is asked
        if (only_pid is not None and pid != only_pid) or not FRU.below_session(s, pid):
            continue
        if not (raw := FRU.read_guest_file(rd, 4096)):   # its text is the process's path; refused or empty: skipped
            continue
        proc = Path(raw.decode('utf-8', 'replace').strip()).name or 'pid-%d' % pid
        jobs.append((pid, proc))
    # lab 2 C99: every hosted process is asked at once (the read costs the slowest one, not the sum of all)
    arg = ('all' if all_nodes else '') + extra
    def read(job: tuple[int, str]) -> dict[str, Any] | None:
        kwargs = {'deadline': deadline} if deadline is not None else {}
        return hosted_cmd(s, job[0], 'tree', arg, **kwargs)

    if len(jobs) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=HOSTED_TREE_MAX) as ex:
            answers = list(ex.map(read, jobs))
    else:
        answers = [read(job) for job in jobs]
    out = []
    for (pid, proc), r in zip(jobs, answers):
        good = r is not None and r.get('status') == 'ok'
        # what a process shows that gave no answer may be on the screen; one that ended meanwhile shows nothing any more
        why = H.unread(dict(r, ax_rest=0)) if good else H.unread({'ax_skipped': 1, 'ax_slow': [proc]}) if FRU.below_session(s, pid) else ''
        if why or (good and r.get('nodes')):
            out.append({'pid': pid, 'process': proc, 'nodes': r.get('nodes') or [] if good else [], 'windows': r.get('windows') if good else None,
                        'run_ms': r.get('run_ms') if good else None, **({'unread': why} if why else {}),
                        **({'ax_rest': True} if good and is_rest(r) else {})})
    return out


def hosted_occlusion(s, r, *, deadline: float | None = None):
    """lab 2 t61 C169: a hosted node the app covers is not visible. A view service draws through a remote view in the app's own
    hierarchy, and the app can put its own content above it (MEASURED t61 ShapeScript: the app's menu alert over the hosted document
    browser; the browser's "Search" and "Create Document" were listed visible and topmost, so tap-label would tap the alert's backdrop).
    The app hit-tests each visible hosted node's centre (verb hitremote): where its topmost window answers app content, the node gets
    vis false and occluded 'app'. An app that shows no remote view (a sheet another process presents) leaves the nodes as they are,
    except a keyboard's: a UIInputView's window draws only through it (#3029), and so does an app observer without the verb. FROSTLINE_HOSTED_OCCLUSION=0 = off."""
    if os.environ.get('FROSTLINE_HOSTED_OCCLUSION', '1') == '0':
        return
    hn = [n for n in r.get('nodes', []) if n.get('synthetic') == 'hosted' and n.get('vis') and n.get('c')]
    if not hn:
        return
    pts = sorted({(round(float(n['c'][0]), 1), round(float(n['c'][1]), 1)) for n in hn})[:400]
    o = scene_orientation(s)
    # the app hit-tests in display points; hosted centres are display points too (C96), before nodes_to_interface (C119)
    try:
        kwargs = {'deadline': deadline} if deadline is not None else {}
        a = text_cmd(s, 'hitremote', ';'.join('%g,%g' % p for p in pts), timeout=4.0, **kwargs)
    except Exception as e:   # never fails a tree read
        r['hosted_occlusion'] = {'error': repr(e)[:120]}
        return
    if not isinstance(a, dict) or a.get('status') != 'ok' or len(a.get('answers') or []) != len(pts):
        r['hosted_occlusion'] = {'skipped': 'no answer', 'status': (a or {}).get('status') if isinstance(a, dict) else None}
        return
    if not a.get('remote_views'):
        r['hosted_occlusion'] = {'skipped': 'the app shows no remote view'}
        kb = {(n.get('pid'), n.get('wi')) for n in r.get('nodes', []) if n.get('synthetic') == 'hosted' and n.get('cls') == 'UIInputView'}
        if hidden := [n for n in r.get('nodes', []) if n.get('synthetic') == 'hosted' and n.get('vis') and (n.get('pid'), n.get('wi')) in kb]:
            r['hosted_occlusion']['not_shown'] = len(hidden)
            for n in hidden:
                n['vis'] = False
        return
    ans = dict(zip(pts, a['answers']))
    hidden = 0
    for n in hn:
        if ans.get((round(float(n['c'][0]), 1), round(float(n['c'][1]), 1))) == 0:
            n['vis'] = False
            n['occluded'] = 'app'
            hidden += 1
    r['hosted_occlusion'] = {'checked': len(hn), 'occluded': hidden, 'remote_views': a.get('remote_views'), 'orientation': o}


def place_hosted(s, r, trees, *, deadline: float | None = None):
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
        kwargs = {'deadline': deadline} if deadline is not None else {}
        a = text_cmd(s, 'remotehosts', '', timeout=4.0, **kwargs)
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


def core_only_verb(a):
    """a verb the Go core serves; this CLI only declares its arguments."""
    raise Fail('usage', '%s runs through the Go core' % a.cmd, next=ERR.Step(hint='use the installed command'))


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


def _remaining_tree_time(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('tree capture deadline expired')
    return remaining


@contextlib.contextmanager
def _tree_phase(phase: str, deadline: float | None) -> Generator[None, None, None]:
    try:
        if deadline is not None:
            _remaining_tree_time(deadline)
        yield
        if deadline is not None:
            _remaining_tree_time(deadline)
    except TimeoutError as error:
        raise Fail('timeout', 'tree capture timed out during ' + phase, phase=phase) from error
    except Fail as error:
        if error.kind == 'busy' and deadline is not None and time.monotonic() >= deadline:
            raise Fail('timeout', 'tree capture timed out waiting for the observer lock',
                       phase='observer-lock') from error
        if error.kind == 'timeout':
            picked_up = error.extra.get('taken')
            stalled = ('observer-main-thread' if picked_up else 'observer-pickup') if picked_up is not None else phase
            error.extra.setdefault('phase', stalled)
        raise


def get_tree(s, all_nodes=False, extra='', forget=False, *, deadline: float | None = None):
    kwargs = {'deadline': deadline} if deadline is not None else {}
    with _tree_phase('app-observer', deadline):
        timeout = {'timeout': _remaining_tree_time(deadline)} if deadline is not None else {}
        r = text_cmd(s, 'tree', ('all' if all_nodes else '') + extra, forget=forget, **timeout, **kwargs)
    if r.get('status') != 'ok':
        raise Fail('device-failed', 'observer tree failed: the observer answered %s' % r.get('status'), next=ERR.Step('status', hint='is the app still up? Then repeat the call'), observer=r)
    name_tabs(r.get('nodes', []), s)   # the fixture's synthetic tab-slot names (none for generic apps)
    # lab 2 C96 (W4-16): hosted sheets above the app, as nodes after the app's (topmost), each with its process and pid
    with _tree_phase('hosted-observer', deadline):
        trees = hosted_trees(s, all_nodes, extra, **kwargs)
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
        r.update({'hosted_unread': h['unread']} if h.get('unread') else {}, **({'ax_rest': True} if h.get('ax_rest') else {}))
        if not h['nodes']:
            continue
        r.setdefault('hosted', []).append({'process': h['process'], 'pid': h['pid'], 'nodes': len(h['nodes']), 'run_ms': h.get('run_ms')})
    if r.get('hosted'):
        with _tree_phase('hosted-placement', deadline):
            place_hosted(s, r, trees, **kwargs)
        with _tree_phase('hosted-occlusion', deadline):
            hosted_occlusion(s, r, **kwargs)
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
#   frostline tap "Search" --expect-visible "Factory Town" --expect-timeout 20 --step search
#   frostline tap 64 230 --expect-change                 the screen must change after the tap
#   frostline key back --expect-gone "Buy"                   the label must leave the screen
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
#   FROSTLINE_STAGES=1 (only the value 1) adds stages_ms {arm, verb, settle} (host milliseconds) to the reply; off by default.
# The screen is compared in tiles (TILE_COLS x TILE_ROWS below the status bar), so a spinner, a blinking caret or a
# looping banner does not keep a wait from ending: when the same small set of tiles (<= LOOP_SHARE of the screen) keeps
# changing and everything else has been still for the quiet time, the screen counts as settled and the moving rectangle
# is returned as `animating` (dogfood 1, item 12: wait --still timed out on spinners 4 of 4). All times are app time.
TILE_COLS, TILE_ROWS = 6, 12
SETTLE_QUIET_S = 0.25      # nothing moved this long = still
SETTLE_NO_CHANGE_S = 0.7   # nothing changed this long after the action = it had no visible effect
SETTLE_MAX_S = 5.0         # give up waiting for still (settled: false); --settle-timeout
# density-5 R3: flow steps settle on the Go core's windows (tap_handler.go settleQuiet/settleFirstChange, tap_ready_linux.go tapQuiet), not 500/1000 ms:
# a tap 134 ms quiet after its first change (none in 0.7 s = no visible effect), waitForAnimationToEnd 250 ms; flow_settle_legacy() keeps the old waits
FLOW_TAP_QUIET_MS, FLOW_FIRST_CHANGE_S, FLOW_ANIMATION_QUIET_MS, FLOW_TAP_HOLD_MS = 134, 0.7, 250, 40
SETTLE_PIXEL_HZ = 15       # r7: a pixel settle asks DisplayHost for this many frames a second, up to twice that as a quiet window ends (0.25 s sees >= 3)
SETTLE_FRAME_TIMEOUT_S = 0.5   # r7: one requested frame may take this long; 4 misses in a row and the settle falls back to the activity signal
REGIONAL_SHARE = 0.5      # an unproven loop must stay in one rectangle no larger than half the content
LOOP_HOLD_S = 2.0          # ... and must have been the only thing moving this long: longer than a tab bar's glass or a switch moves once (1.5 s)
SETTLE_ACTIONS = ('tap', 'swipe', 'key', 'type', 'gesture')
ROW_ACTIONS = SETTLE_ACTIONS


def action_rows_requested(a):
    if a.cmd not in ROW_ACTIONS:
        return False
    if (getattr(a, 'only', None) or isinstance(getattr(a, 'x', None), str)
            or getattr(a, 'ref', None) or getattr(a, 'between', None)
            or getattr(a, 'surprise_config', None)):
        return True
    return False


def tile_hashes(raw, *, full_frame=False, clock_rect=None, size=None):
    """a hash per screen tile (None without a frame). Full-frame: every pixel; else no status rows and no 8 pt right edge (scroll bar)"""
    import zlib

    if not raw:
        return None
    sw, sh = size or screen_size(raw=raw)
    row_bytes = sw * 4
    mv = memoryview(raw)
    start_row, edge = (0, sw) if full_frame else (STATUS_ROWS, sw - (0 if os.environ.get('FROSTLINE_SETTLE_SCROLLBAR') == '1' else 8))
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
                x1 = edge if tx == TILE_COLS - 1 else (tx + 1) * tw
                x0 = tx * tw
                if clock_rect and clock_rect[1] <= y < clock_rect[3]:
                    left = min(x1, max(x0, clock_rect[0]))
                    right = min(x1, max(x0, clock_rect[2]))
                    crcs[tx] = zlib.crc32(mv[base + x0 * 4:base + left * 4], crcs[tx])
                    x0 = right
                crcs[tx] = zlib.crc32(mv[base + x0 * 4:base + x1 * 4], crcs[tx])
        out.extend(crcs)
    return out


def _tiles_rect(idx, start_row=STATUS_ROWS, *, size) -> list[int]:
    """the bounding rectangle [x, y, w, h] (points) of a set of tile indexes"""
    sw, sh = size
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

    def __init__(self, base, quiet_s=SETTLE_QUIET_S, loops=True, watch=None, loop_share=LOOP_SHARE, early_regions=False, start_row=STATUS_ROWS, *,
                 size):
        # watch: the tile indexes that count (None: all). lab 5 r9: wait --still --region / --ignore
        self.base, self.quiet, self.loops, self.watch, self.share = base, quiet_s, loops, watch, loop_share
        self.early_regions = early_regions
        self.start_row = start_row
        self.size = size
        self.motion_times = collections.deque()
        self.last, self.changed_at, self.t0 = base, {}, None
        self.changed, self.changes, self.loop_set, self.first_move = False, 0, None, None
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
            if self.first_move is None:
                self.first_move = t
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
        if t - max(outside + [self.t0 if self.first_move is None else self.first_move]) >= hold:   # the time before the first movement is not a loop's
            return {'still': True, 'animating': _tiles_rect(region, self.start_row, size=self.size)}
        return None


CARET_STANDS_S = 1.0   # a blinking caret's tile stands still for half a second at most (app time): one that stood this long is no caret's
# how long the picture is watched before an input when something moved within CARET_STANDS_S (app time): longer than a caret's tile
# (0.55 s) or a system spinner's (0.3 s) stands still, so each of them moves in that time
LOOK_BEFORE_S = 0.75
SPINNER_MOVES_S = 0.4   # longer than a system spinner's tile stands still (app time): looks for that long tell a spinner, not yet a caret
# the longest time between two looks that still is watching (app time). A busy machine can leave a second between them, and a caret or a
# spinner is then the same in both: what was counted until then begins again
STAND_GAP_S = 0.25
# how long the looks before an input are waited for: the display of a busy machine can leave every request for a frame unanswered for seconds
LOOK_PATIENCE_S = 5.0


class PictureChange:
    """whether the picture differs from the one before an input, for good: before(app time, tiles) for each look before the input, then
    feed(app time, tiles). Only what already moved before the input is left out (a caret, a spinner): a tile that moved then counts
    once it has stood for `stands` seconds, as after a caret that went, or once it has shown nothing for that long that it showed before
    and is no spinner's: a letter typed beside a caret, which goes on blinking. Any other tile that differs counts at once,
    one of a spinner that appeared by the input too, though the settle says of both spinners that they keep moving. When
    frames were missing and it was watched for SPINNER_MOVES_S only, a tile that was not seen to move may still be a caret's: it counts
    once it has differed for a while, turning or not, as a caret comes back to the picture before. Watched for less, any tile may be one
    that moves. Go: observe.PictureChange."""

    def __init__(self, base: list[int], stands: float) -> None:
        self.base, self.stands = base, stands
        self.moved: set[int] = set()
        self.watched = False
        self.last: list[int] = []
        self.stood: list[float] = []
        self.away: list[float] = []
        self.fresh: list[float] = []
        self.paused: list[bool] = []
        self.looks: list[list[int]] = []
        self.at = -math.inf
        self.seen = self.longest = 0.0

    def before(self, t: float, tiles: list[int]) -> bool:
        """whether the screen has been watched for LOOK_BEFORE_S now"""
        self.seen, self.at = self.seen + t - self.at if t - self.at <= STAND_GAP_S else 0.0, t
        self.moved.update(i for i, (a, b) in enumerate(zip(self.base, tiles, strict=True)) if a != b)
        self.base = tiles
        self.looks.append(tiles)
        self.longest = max(self.longest, self.seen)
        self.watched = self.seen >= LOOK_BEFORE_S
        return self.watched

    def still(self) -> bool:
        """whether nothing moved in the picture before the input"""
        return self.watched and not self.moved

    def _blinks(self, i: int, tile: int, more: float, *, seen: bool) -> bool:
        """whether tile i has shown nothing for `stands` seconds that it showed before the input, and stood in that time for longer than a
        spinner's does. A caret that nothing happened to is back at what it showed before within half a second, when the looks before the
        input were enough to have seen it stand."""
        if i not in self.moved or self.longest < SPINNER_MOVES_S or not seen or any(look[i] == tile for look in self.looks):
            self.fresh[i], self.paused[i] = 0.0, False
            return False
        self.fresh[i] += more
        self.paused[i] = self.paused[i] or self.stood[i] >= SPINNER_MOVES_S
        return self.paused[i] and self.fresh[i] >= self.stands

    def feed(self, t: float, tiles: list[int]) -> bool:
        if not self.last:
            self.last, self.stood, self.away, self.at = tiles, [0.0] * len(tiles), [0.0] * len(tiles), t
            self.fresh, self.paused = [0.0] * len(tiles), [False] * len(tiles)
        more, self.at = t - self.at, t
        seen, last, self.last = more <= STAND_GAP_S, self.last, tiles
        changed = False
        for i, (base, tile) in enumerate(zip(self.base, tiles, strict=True)):
            if tile == base:
                self.stood[i] = self.away[i] = self.fresh[i] = 0.0
                self.paused[i] = False
                continue
            self.stood[i] = self.stood[i] + more if seen and tile == last[i] else 0.0
            self.away[i] = self.away[i] + more if seen and last[i] != base else 0.0
            known = i not in self.moved and (self.watched or (self.longest >= SPINNER_MOVES_S and self.away[i] >= self.stands))
            blinks = self._blinks(i, tile, more, seen=seen)
            changed = changed or known or blinks or self.stood[i] >= self.stands
        return changed


def tiles_in(rect, start_row=STATUS_ROWS, *, size):
    """the tile indexes a rectangle [x, y, w, h] (points) touches"""
    sw, sh = size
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


LOOP_PENDING_S = 2.0   # r7 --verify: a loop must have repeated this long before it lets animation-pending through


def watch_screen(s, quiet_s, limit_s, base=None, no_change_s=None, loops=True, poll=0.05, watch=None,
                 loop_share=LOOP_SHARE, early_regions=False, full_frame=False, verify=False, clock_rect=None, pixels=False,
                 read_frame: "collections.abc.Callable[[LegacySession], bytes | None] | None" = None,
                 read_time: "collections.abc.Callable[[], float] | None" = None,
                 wait: "collections.abc.Callable[[float], None] | None" = None):
    """block until the screen is still. quiet_s / limit_s / no_change_s are app seconds. With no_change_s: return early when
    nothing at all changed in that time (an action with no visible effect). When it does not settle the result says what
    kept changing (`moving`: tiles and share or the last damaged box).

    active-density r7: with pixels=True (a tap's settle, wait --still) the wait is the pixel-change watch (ScreenWatch over tile
    hashes of display.rgba), as before render on demand: it sees what the eye sees, a spinner included. It asks DisplayHost for
    one frame per poll, at most SETTLE_PIXEL_HZ a second, so nothing is drawn before the wait, between its polls or after it
    ends. When no frame can be had (or FROSTLINE_SETTLE_PIXELS=0, or pixels=False) it is the signal-only wait on the activity
    record (_watch_screen_activity). An injected frame reader measures the pixel watch, so it takes that route. `base` is
    what the caller read before it acted: a list of tile hashes for the pixel watch, an activity count for the signal watch
    (the other kind is ignored)."""
    if (pixels or read_frame is not None) and settle_pixels_on() and (base is None or isinstance(base, list)):
        got = _watch_screen_pixels(s, quiet_s, limit_s, base if isinstance(base, list) else None, no_change_s, loops, poll, watch, loop_share, early_regions,
                                   full_frame, verify, clock_rect, read_frame, read_time, wait)
        if got is not None:
            return got
    return _watch_screen_activity(s, quiet_s, limit_s, base, no_change_s, loops, poll, watch, loop_share, early_regions,
                                  full_frame, verify, clock_rect)


def _watch_screen_pixels(s: dict[str, Any], quiet_s: float, limit_s: float, base: list[int] | None,
                         no_change_s: float | None, loops: bool, poll: float, watch: set[int] | None, loop_share: float,
                         early_regions: bool, full_frame: bool, verify: bool, clock_rect: tuple[int, int, int, int] | None,
                         read_frame: "collections.abc.Callable[[LegacySession], bytes | None] | None" = None,
                         read_time: "collections.abc.Callable[[], float] | None" = None,
                         wait: "collections.abc.Callable[[float], None] | None" = None) -> dict[str, Any] | None:
    """the pixel-change watch (what watch_screen was before render on demand). None when the first frame cannot be read (the
    caller falls back to the activity signal)"""
    n = session_time_scale(s)
    if verify:
        full_frame = True
    sz = screen_size(s)
    if read_frame is None and settle_frame(s) is None:
        return None
    reader = settle_frame if read_frame is None else read_frame
    period = 1.0 / SETTLE_PIXEL_HZ
    frames_read = misses = 0
    answers = _answers_before(s)
    w = ScreenWatch(base, quiet_s, loops, watch, loop_share, early_regions,
                    0 if full_frame else STATUS_ROWS, size=sz)
    clock = read_time if read_time is not None else (time.monotonic if full_frame else time.time)
    wait = time.sleep if wait is None else wait
    t0 = clock()
    pending_at = pending_since = None
    prev_changes = w.changes

    def bounds(indices: collections.abc.Sequence[int]) -> list[int] | None:
        return _tiles_rect(indices, w.start_row, size=sz) if indices else None

    while True:
        began = time.monotonic()
        t = (clock() - t0) / n
        raw = reader(s)
        if raw is None:
            misses += 1
            if misses >= 4:   # DisplayHost does not answer: the signal-only wait takes over
                return None
        else:
            misses = 0
            frames_read += 1
        if full_frame and raw is None:
            # A gap cannot count toward a continuous hold.
            w.t0 = w.first_move = None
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
        repeating = bool(r is not None and r['animating'] and (r.get('loop_ms') or w.loop_ms()))
        anim_ok = (pending_at is None or t - pending_at >= quiet_s or repeating)
        if (r and (not verify or t < limit_s) and anim_ok
                and (w.changed or no_change_s is None or t >= no_change_s)):
            result = {'settled': r['still'], 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                      'wall_ms': round(t * 1000 * n), 'animating': r['animating'], 'signal': 'pixels', 'frames': frames_read,
                      **_answers_since(s, answers)}
            if r['animating']:
                result.update(moving=r.get('moving') or w.moving(), loop_ms=r.get('loop_ms') or w.loop_ms())
                if r.get('regional'):
                    result['regional'] = True
            return result
        if t >= limit_s:
            moving = w.moving()
            rect = _tiles_rect(moving['tiles'], start_row=0, size=sz) if full_frame and moving['tiles'] else None
            return {'settled': False, 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                    'wall_ms': round(t * 1000 * n), 'animating': rect, 'moving': moving, 'loop_ms': w.loop_ms(),
                    'signal': 'pixels', 'frames': frames_read, **_answers_since(s, answers)}
        wait(max(0.0, min(period - (time.monotonic() - began), (limit_s - t) * n)))


def _watch_screen_activity(s: dict[str, Any], quiet_s: float, limit_s: float, base: list[int] | int | None = None,
                           no_change_s: float | None = None, loops: bool = True, poll: float = 0.05,
                           watch: set[int] | None = None, loop_share: float = LOOP_SHARE, early_regions: bool = False,
                           full_frame: bool = False, verify: bool = False,
                           clock_rect: tuple[int, int, int, int] | None = None) -> dict[str, Any]:
    """the signal-only wait on the activity record (frostline_demand.ActivityWatch): prepared CA updates that damaged the
    screen, drawn or not. It never reads pixels. A small box that keeps coming back (caret, spinner) is a loop and does not
    hold the wait (loops=False: it does). base is the activity count read before the action (an advance since then is a
    change). A running animation never settles: while QuartzCore reports one (frames/animation-pending), the wait holds until
    it has been clear for quiet_s, a loop was proven from its updates, or the limit passes (settled False, `moving` and
    `uncertain`): a spinner that makes no updates the host can see must not read as a still screen."""
    n = session_time_scale(s)
    sz = screen_size(s)
    # base: the activity count the caller read before it acted (Settle.arm). An update that landed between that read and this
    # watch's first read (a fast one-frame change while the input was still being delivered) is a change, not the baseline.
    w = DEMAND.ActivityWatch(lambda: screen_activity(s), size=sz, status_rows=0 if full_frame else STATUS_ROWS,
                             seed=base if isinstance(base, int) and not isinstance(base, bool) else None)
    if watch is not None:   # wait --still --region/--ignore: only damage that touches a watched tile counts
        w.ignore = lambda box: not (tiles_in(list(box), size=sz) & set(watch))
    if not loops:
        w.loops_allowed = False
    t0 = time.monotonic()
    pending_at = None
    while True:
        now = time.monotonic()
        t = (now - t0) / n
        w.feed(now)
        if animation_pending(s):
            pending_at = t
        quiet = w.quiet_s(now) / n
        # animation-pending holds the wait until it has been clear for quiet_s. A loop proven from the updates (a caret, a
        # spinner whose box keeps coming back) lets it through; under --verify only one that kept coming back for LOOP_PENDING_S.
        # A one-shot in a small layer that ends sooner still waits for pending to clear, and a looping animation that makes no
        # updates the host can see (REVIEW r8: a spinner settled in 0.7 s) never proves quiet: it holds to the limit.
        anim_ok = (pending_at is None or t - pending_at >= quiet_s
                   or (w.loop is not None and (not verify or w._blink or w.loop_age_s(now) / n >= LOOP_PENDING_S)))
        if quiet >= quiet_s and anim_ok and (w.changed or no_change_s is None or t >= no_change_s):
            result = {'settled': True, 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                      'wall_ms': round(t * 1000 * n), 'animating': list(w.loop) if w.loop is not None else None,
                      'signal': 'activity'}
            if w.loop is not None:
                result.update(moving={'tiles': [], 'pct': 0.0, 'box': list(w.loop)}, loop_ms=None)
            return result
        if t >= limit_s:
            box = list(w.change_box) if w.change_box else (list(w.loop) if w.loop is not None else None)
            pct = round(100.0 * box[2] * box[3] / float(sz[0] * sz[1]), 1) if box else 0.0
            out = {'settled': False, 'changed': w.changed, 'changes': w.changes, 'app_ms': round(t * 1000),
                   'wall_ms': round(t * 1000 * n), 'animating': box,
                   'moving': {'tiles': [], 'pct': pct, 'box': box}, 'loop_ms': None, 'signal': 'activity'}
            if pending_at is not None and t - pending_at < quiet_s:
                out['uncertain'] = 'an animation is still running (animation-pending) and the screen sent no updates to prove it moved'
            return out
        time.sleep(max(0.0, min(poll, (limit_s - t) * n, max(0.005, (quiet_s - quiet) * n))))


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
    """whether QuartzCore reports a running animation (frames/animation-pending, written by DisplayHost). The folder is
    guest-writable, so the file is opened without blocking or following a link, must be a regular file, and is read with a
    bound: a FIFO, a link or anything else in its place is "pending unknown", which is never "no animation" (a settle does not
    end early on it); a missing file is none"""
    try:
        path = frames(s) / 'animation-pending'
    except (KeyError, TypeError):
        return False
    try:
        fd = DEMAND._open_regular(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        return os.pread(fd, 8, 0) == b'1\n'
    except OSError:
        return True
    finally:
        os.close(fd)


def settle_clock(nodes):
    for node in nodes:
        label, rect = node.get('label') or '', node.get('f') or ()
        if (len(rect) == 4 and 0 <= rect[1] < rect[1] + rect[3] <= 54 and rect[2] < 85
                and re.fullmatch(r'\d{1,2}:\d{2}(?:\s*[AP]M)?', label, re.IGNORECASE)):
            x, y, w, h = rect
            return math.floor(x), math.floor(y), math.ceil(x + w), math.ceil(y + h)
    return None


_INPUT_BASELINE: dict[Any, list[dict[str, Any]]] = {}   # session id -> the tree a verb read right before it sent its input
_ARMED_SETTLE: dict[Any, "Settle"] = {}   # session id -> the Settle armed for the verb that is running


def set_input_baseline(s: dict[str, Any], nodes: list[dict[str, Any]]) -> None:
    """W2-tap lab 4 11-25: the screen as it was when the input went out. A verb that waited for a quiet screen, or that was armed
    while the app was still presenting its first screen, must not take the app's own change in between as the effect of its input."""
    _INPUT_BASELINE[s.get('id')] = nodes


def take_input_baseline(s: dict[str, Any]) -> list[dict[str, Any]] | None:
    return _INPUT_BASELINE.pop(s.get('id'), None)


def rebase_armed_settle(s: dict[str, Any], nodes: list[dict[str, Any]]) -> None:
    """After a verb waited for a quiet screen: take the armed Settle's baselines again (tree, signature, pixels or activity count),
    so `screen_changed` and `tree_changed` do not count what the app did by itself during the wait as the input's effect."""
    st = _ARMED_SETTLE.get(s.get('id'))
    if st is None:
        return
    try:
        # everything is computed first and assigned together: a read that fails half way leaves the armed baselines as they
        # were, never a new tree against old pixels
        interface = nodes_to_interface(st.orientation, nodes, size=screen_size(st.s))
        sig = _tree_signature(interface)
        clock_rect = settle_clock(nodes) if st.verify else st.clock_rect   # the clock may have moved while the screen settled
        base = st.tiles(clock_rect)
    except Fail:
        return
    st.nodes, st.sig, st.clock_rect, st.base = interface, sig, clock_rect, base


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
        self.t_arm = self.t_armed = 0.0   # time.monotonic() when arm began and ended (0.0: not armed)
        self.burst: CpuBurst | None = None

    def tiles(self, clock_rect: tuple[int, int, int, int] | None = None):
        """what the settle watch compares with: the screen's tile hashes when DisplayHost answers a frame request (the pixel watch,
        as before render on demand); else the activity count (the signal-only watch, r7). clock_rect: the clock to leave out, when
        it is not the one armed (rebase_armed_settle hashes with the new one before it adopts it)"""
        if settle_pixels_on():
            raw = settle_frame(self.s)
            if raw is not None:
                return tile_hashes(raw, full_frame=self.verify, clock_rect=clock_rect or self.clock_rect, size=screen_size(self.s))
        return present_count(self.s)

    def tree(self):
        orientation = scene_orientation(self.s)
        observed = get_tree(self.s)
        self.after_complete = not observed.get('truncated')
        return orientation, nodes_to_interface(orientation, observed.get('nodes', []), size=screen_size(self.s))

    @staticmethod
    def wanted(a: argparse.Namespace) -> bool:
        """whether this verb waits for the screen to settle after its input (the caller then holds a pixel lease from before
        the input until the settle ends: the settle reads pixels while DisplayHost draws every frame)"""
        return a.cmd in SETTLE_ACTIONS or action_rows_requested(a)

    @classmethod
    def from_args(cls, a):
        if not cls.wanted(a):
            return None
        if a.cmd == 'tap' and getattr(a, 'text', None) is None and not isinstance(a.x, str) and (a.x is None or a.y is None):
            return None   # the verb's own usage error
        try:
            return cls(live_session(), a).arm()
        except Fail:
            return None   # no session etc.: the verb says so itself

    def arm(self):
        self.t_arm = time.monotonic()
        _ARMED_SETTLE[self.s.get('id')] = self
        self.burst = CpuBurst(self.s).start()   # released by finish() (and at exit)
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
        self.t_armed = time.monotonic()
        return self

    def verified_wait(self):
        start = time.monotonic()

        def available() -> float:
            return max(0, self.limit - (time.monotonic() - start) / self.n)

        w = watch_screen(self.s, SETTLE_QUIET_S, available(), base=self.base, no_change_s=SETTLE_NO_CHANGE_S,
                  verify=True, clock_rect=self.clock_rect, pixels=True)
        observed = None
        try:
            observed = self.tree()
            if self.sig is None or not available():
                w['settled'] = False
            if w['settled'] and self.sig != _tree_signature(observed[1]):
                remaining = available()
                if remaining >= SETTLE_QUIET_S:
                    repeat = watch_screen(self.s, SETTLE_QUIET_S, remaining, base=self.tiles(), verify=True, clock_rect=self.clock_rect, pixels=True)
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

    def finish(self, out: dict[str, Any], *,
               watcher: "collections.abc.Callable[..., dict[str, Any]] | None" = None) -> dict[str, Any]:
        """the verb's result plus effect / settled / settle_ms; never raises (the action already happened)"""
        t_finish = time.monotonic()
        try:
            out = self._finish(out, watcher=watcher)
            if os.environ.get('FROSTLINE_STAGES') == '1' and isinstance(out, dict) and self.t_armed > 0.0:
                # W2-tap lab 4 11-25: where a verb's time goes (milliseconds): arm = the baseline reads, verb = the verb itself
                # (find + inject), settle = the watch and the reads after it. The Go tap reports the same split in timing.stages_ns.
                out = dict(out, stages_ms={'arm': round((self.t_armed - self.t_arm) * 1000), 'verb': round((t_finish - self.t_armed) * 1000),
                                           'settle': round((time.monotonic() - t_finish) * 1000)})
            return out
        finally:
            _ARMED_SETTLE.pop(self.s.get('id'), None)
            if self.burst is not None:
                self.burst.release()

    def _finish(self, out: dict[str, Any], *,
                watcher: "collections.abc.Callable[..., dict[str, Any]] | None" = None) -> dict[str, Any]:
        if not isinstance(out, dict) or out.get('ok') is False:
            return out
        sz = screen_size(self.s)
        observed = None
        if self.verify:
            w, observed = self.verified_wait()
        else:
            watch = watch_screen if watcher is None else watcher
            # an injected watcher measures the pixel watch itself
            if watcher is None:
                w = watch(self.s, SETTLE_QUIET_S, self.limit, base=self.base, no_change_s=SETTLE_NO_CHANGE_S, pixels=True)
            else:
                w = watch(self.s, SETTLE_QUIET_S, self.limit, base=self.base, no_change_s=SETTLE_NO_CHANGE_S)
        moving = w['animating']
        screen_changed = w['changed']
        # r7: with pixels (a lease): the tiles outside the moving region are compared, as before; without: changed = activity
        # outside the status rows and any proven loop box (watch_screen)
        if moving and isinstance(self.base, list):
            after_tiles = self.tiles()
            if isinstance(after_tiles, list):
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
            sent = take_input_baseline(self.s)   # popped whether or not it is used
            if self.sig is not None:
                effect['tree_changed'] = _tree_signature(after) != self.sig
                before_nav = self.nodes if sent is None else nodes_to_interface(self.orientation, sent, size=sz)
                navigation = nav_changed(before_nav, after, motion, min_label_changes=2)
                effect['navigated'] = bool(navigation)
                if os.environ.get('FROSTLINE_STAGES') == '1':
                    effect['navigated_by'] = navigation   # 'navigation', 'labels' or None: what decided it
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
        if pt and (out.get('target_animating') or point_in_rect(pt, motion)):
            effect['target_animating'] = True
        if pt and self.nodes:
            nd, covered = _point_target(self.nodes, pt[0], pt[1])
            effect['target_hittable'] = bool(nd is not None and not covered)
            effect['covered'] = covered
            if nd is not None:
                effect['target'] = nd.get('label') or nd.get('text') or nd.get('cls')
        if screen_changed is False and self.base is not None and w['settled'] and effect['tree_changed'] is True:
            run = Path(self.s.get('run') or 'last').name
            effect.update(screen_may_be_stale=True, note='Screen may be stale. The tree changed while the screen showed no change.',
                          check="frostline logs --run %s --native --grep 'frostline-host-request throttled'" % shlex.quote(run))
        none = not screen_changed and not effect['tree_changed']
        if none and effect.get('target_animating') and self.base is not None:
            import frostline_tapjudge as TJ
            ignored = tiles_in(moving, start_row=0 if self.verify else STATUS_ROWS, size=sz) if moving else ()
            none = TJ.rejudge_after_animation(
                self, effect,
                lambda limit: watch_screen(self.s, SETTLE_QUIET_S, limit, base=self.base, loops=False,
                                           full_frame=self.verify, verify=self.verify, clock_rect=self.clock_rect,
                                           pixels=isinstance(self.base, list)),
                _tree_signature, ignored)
        if none:
            if effect['covered']:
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
            out['settle_note'] = 'still changing after %g app s (an animation or a load): wait LABEL, or --settle-timeout' % self.limit
        if none and getattr(self.a, 'strict', False):
            raise Fail('no-effect', effect['note'], effect=effect, settle_ms=w['app_ms'],
                       **{k: out[k] for k in ('x', 'y', 'tap', 'label', 'from', 'to') if k in out})
        return out


    def surprise(self, out, orientation, after, changes):
        import frostline_look as LK
        import frostline_surprise as S

        config = self.surprise_config
        size = screen_size(self.s)
        before = LK.rows_of(self.nodes, *interface_size(self.orientation, size=size))
        full_after = LK.rows_of(self.after_nodes, *interface_size(orientation, size=size))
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


# These are Go and refuse what only the Python verb did (the refusal names the command to run instead): the parser still reads it, so that the refusal is what a caller gets; --help does not list it.
GO_INPUTS = ('swipe', 'key', 'type')
# Flags no one uses (census 11-30, verdict delete), per verb. tap keeps --step and --strict (census: keep-promised).
NO_SETTLE_TIMEOUT = ('tap', 'swipe', 'key', 'type', 'gesture')
NO_STRICT = ('swipe', 'key', 'type', 'gesture')
NO_STEP = ('swipe', 'key', 'type', 'gesture')
NO_ACKNOWLEDGE = ('tap', 'gesture')   # --surprise-key, --keep-target, --verify-settle


def add_settle_args(p, default, go=False, settle=False, verb=None):
    from frostline_look import ONLY_ROLES
    def own(text):
        return argparse.SUPPRESS if go else text
    g = p.add_argument_group('settle', 'An action returns when it took effect; the next look or action waits for the screen to settle; --settle to wait inside the call.')
    if verb != 'gesture':
        g.add_argument('--only', choices=tuple(ONLY_ROLES), help=own('return compact screen rows of the selected roles and what changed'))
    if verb not in NO_SETTLE_TIMEOUT:
        g.add_argument('--settle-timeout', type=dur_syntax, default=None,
                       help='app seconds to wait for the screen to be still (default %g); wall:SECONDS = host seconds' % SETTLE_MAX_S)
    if verb not in NO_ACKNOWLEDGE:
        g.add_argument('--surprise-key', help=own('acknowledge repeated results using this project baseline key'))
        g.add_argument('--keep-target', action='append', help=own('keep a fresh pin for this exact label in acknowledgements'))
    g.add_argument('--surprise-config', type=surprise_config, help=argparse.SUPPRESS)
    if verb not in NO_ACKNOWLEDGE:
        g.add_argument('--verify-settle', action='store_true', help=own('also watch the upper screen and recheck the tree and compositor before returning'))
    if verb not in NO_STRICT:
        g.add_argument('--strict', action='store_true', help='exit 18 (no-effect) when neither the screen nor the tree changed')


PIXEL_TOL, PIXEL_SHARE = 24, 50.0
_PIXEL_RE = re.compile(r'^\s*(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?),(\d+(?:\.\d+)?))?\s*(!?=)\s*#?([0-9a-fA-F]{6})'
                       r'(?:~(\d+))?(?:@(\d+(?:\.\d+)?)%?)?\s*$')


def pixel_spec(text, size):
    """lab 5 r7: a pixel condition, `X,Y=RRGGBB` (the point is that colour) or `X,Y,W,H=RRGGBB@P` (at least P % of the
    region is), in display points; `~T` = per-channel tolerance (default 24), `!=` = is NOT that colour / fewer than P %."""
    sw, sh = size
    m = _PIXEL_RE.match(str(text))
    if not m:
        raise Fail('usage', 'a pixel condition is X,Y=RRGGBB or X,Y,W,H=RRGGBB@SHARE (points; ~T tolerance, != for "not"): got %r' % text,
                   next=ERR.Step('expect', '--help', hint='for example --pixel 200,300=ff3b30 for a point, or --pixel 0,400,402,200=ff3b30~40@2 for a region'))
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


def unread_next(label: str) -> 'ERR.Step':
    """the way on after `expect --gone LABEL` on a screen that was not read whole"""
    gone = [f'--gone={label}'] if label.startswith('-') else ['--gone', label]   # else its own option to the command line
    return ERR.Step('expect', *gone, '--timeout', 40, hint='a slow part is left out for up to 30 s; if this part is never read, --allow-unread accepts it unread',
                    ways=[ERR.Step('expect', *gone, '--allow-unread')])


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
        # what --expect-change compares the picture with (picture None: none was drawn, the activity record alone judges)
        self.picture: PictureChange | None = None
        self.looked = None          # (activity count, tiles) of the last look
        self.armed = None           # the activity count before the input
        self.drawn = False          # the input's settle saw the picture change
        self.ignore_motion = None
        self.busy = False

    @classmethod
    def from_args(cls, a, s=None):
        """the --expect-* options of an action command (None when it has none)"""
        vis, gone = getattr(a, 'expect_visible', None), getattr(a, 'expect_gone', None)
        change = getattr(a, 'expect_change', False)
        if not (vis or gone or change):
            return None
        return cls(s or live_session(), vis, gone, change, False, getattr(a, 'expect_timeout', None), getattr(a, 'step', None),
                   getattr(a, 'expect_contains', False), None)

    def wanted(self):
        return (['visible %r' % v for v in self.visible] + ['gone %r' % g for g in self.gone] +
                ['pixel %s' % p['text'] for p in self.pixels] +
                (['the screen changes'] if self.change else []) + (['another screen (navigated)'] if self.navigated else []))

    def arm(self):
        """before the action: what the screen is now"""
        if self.change:   # the activity record says when to look, the picture says whether it changed (_changed)
            self._look_before()
            self.base_sha = DEMAND.ActivityWatch(lambda: screen_activity(self.s), size=self.size,
                                                 status_rows=STATUS_ROWS).feed(time.monotonic())
            self.armed = self.base_sha.last
            # damage in the 50 ms behind us (no wait ahead): a screen already moving makes "it changed" prove nothing
            age = _last_present_age(self.s)
            self.busy = age is not None and age < 0.05
        if self.navigated:
            self.base_nodes = get_tree(self.s).get('nodes', [])
        return self

    def _look_before(self) -> None:
        """the picture before the input, and which of its tiles move. A screen where nothing was drawn for CARET_STANDS_S needs one look,
        when that still holds after it: a busy machine may have drawn no spinner for so long, and the look draws it. Else, and where it
        cannot be told, the screen is watched for LOOK_BEFORE_S: the record's boxes do not name what moves, beside a tab bar's glass
        each is the whole screen. When too few frames come, what differs later must stand; without any there is no picture."""
        def still() -> bool:
            rest = _last_present_age(self.s)
            return rest is not None and rest >= CARET_STANDS_S

        end = time.monotonic() + LOOK_PATIENCE_S * self.n
        while settle_pixels_on() and time.monotonic() < end:
            rested = still()
            raw = settle_frame(self.s)
            if raw:
                tiles = tile_hashes(raw, size=self.size)
                if self.picture is None:
                    self.picture = PictureChange(tiles, min(CARET_STANDS_S, max(LOOK_BEFORE_S, self.timeout / 2)))
                if self.picture.before(time.monotonic() / self.n, tiles):
                    return
                if rested and still():
                    self.picture.watched = True
                    return
            elif present_count(self.s) is None:
                return   # there is no display to wait for
            time.sleep(0.05)

    def acted(self, out):
        """what the input's own settle saw: the region that keeps moving, and whether the picture changed (it may have changed back)"""
        self.ignore_motion = out.get('animating') or self.ignore_motion
        self.drawn = bool((out.get('effect') or {}).get('screen_changed'))

    def _changed(self) -> bool:
        """whether the screen changed since arm(). The activity record tells what was damaged, not what looks different: a tab bar's
        glass moves under every touch, one on an empty place too, and damages the whole screen without changing a pixel. So the
        record says when to look and the picture whether it changed. Every update is a reason to look, whatever its box: the record
        keeps only the last one's, which may be the clock's after a button changed, or a spinner's that the input made appear.
        Without a picture the record alone judges."""
        w = self.base_sha
        if w is None:
            return False
        now = time.monotonic()
        w.feed(now)
        if self.picture is None:
            return w.changed
        if w.last in (None, self.armed):
            return False
        if self.drawn and self.picture.still():   # by the settle's word, which a caret has too
            return True
        # beside something that moved before, a look is never used twice: that nothing was drawn since may be the machine's doing
        if self.looked is None or self.looked[0] != w.last or not self.picture.still():
            count, raw = w.last, settle_frame(self.s)
            if not raw:
                return False   # not sure: look again
            self.looked = count, tile_hashes(raw, size=self.size)
        return self.picture.feed(now / self.n, self.looked[1])

    def _pause(self, wait: float, *, changed: bool) -> bool:
        """waits for the next read of the labels; whether the screen has changed by then. Beside something that moved before the input the
        picture is looked at all the while: the reads are further apart than STAND_GAP_S, and nothing would ever be seen to stand."""
        if changed or self.picture is None or self.picture.still():
            time.sleep(wait)
            return changed
        end = time.time() + wait
        while not changed and (left := end - time.time()) > 0:
            time.sleep(min(left, 0.05))
            changed = self._changed()
        return changed

    def _unmet(self, nodes, unread: str = ''):
        out = []
        for v in self.visible:
            if not (match(nodes, v, self.contains) or (not self.contains and len(fold_label(v)) >= SUBSTRING_MIN and match(nodes, v, True))):
                out.append('visible %r' % v)
        for g in self.gone:
            if match(nodes, g, self.contains):
                out.append('gone %r' % g)
            elif unread:   # it may be in the part that was not read: a check that is not sure must not pass
                out.append(f'gone {g!r} (not proven: {unread})')
        return out

    def check(self):
        """after the action: wait (app time) until everything expected holds; else Fail('expectation') with the evidence"""
        t0 = time.time()
        deadline = t0 + self.timeout * self.n
        need_tree = bool(self.visible or self.gone or self.navigated)
        changed, nodes, unmet, seen = not self.change, [], [], {}
        baseline, unread, rest = self.base_nodes, '', 0.3
        # one label and nothing beside it (Go's expectation.searches): what is wanted together must be there in one look
        alone = len(self.visible) == 1 and not (self.gone or self.navigated or self.change or self.pixels)
        word: dict[str, Any] = {'extra': search_word()} if alone else {}
        while True:
            changed = changed or self._changed()
            unmet = []
            if need_tree:
                tree = get_tree(self.s, **word)
                rest = max(0.3, float(tree.get('run_ms') or 0) / 1000)
                if is_rest(tree):   # only searched: what is said of the screen is said of its top
                    unmet, unread = self._unmet(tree.get('nodes', [])), H.unread(dict(tree, ax_rest=0))
                else:
                    nodes, unread = tree.get('nodes', []), H.unread(tree)
                    unmet = self._unmet(nodes, unread)
                if baseline is None:
                    baseline = nodes
            if self.pixels:
                raw = frame_bytes(self.s)
                for p in self.pixels:
                    holds, seen[p['text']] = pixel_look(raw, p, size=self.size)
                    if not holds:
                        unmet.append('pixel %s (%s)' % (p['text'], seen[p['text']]))
            if not changed:
                unmet.append('the screen changes')
            if self.navigated and not nav_changed(self.base_nodes, nodes, self.ignore_motion, min_label_changes=2):
                unmet.append('another screen (navigated)')
            if not unmet:
                return dict({'met': self.wanted(), 'step': self.step, 'waited_app_ms': round((time.time() - t0) * 1000 / self.n),
                             'waited_wall_ms': round((time.time() - t0) * 1000)}, **({'pixels': seen} if seen else {}),
                            **({'note': 'the screen was already changing before the action, so "the screen changes" proves '
                                        'little here: wait --still first, or expect a label'} if self.busy else {}))
            if time.time() >= deadline:
                break
            if need_tree:
                changed = self._pause(rest, changed=changed)
            else:
                time.sleep(0.05)
        import frostline_look as LK

        def public_nodes(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
            rows = LK.screen_nodes(tree, limit=40, w=self.size[0], h=self.size[1])['labels']
            return [dict(vis=True, label=row['label'], f=row.get('frame')) for row in rows]

        if not need_tree:
            try:
                nodes = get_tree(self.s).get('nodes', [])
            except (OSError, Fail, KeyError):
                nodes = []
        ev = self._evidence(nodes)
        public = public_nodes(nodes)
        diff = tree_diff(public_nodes(baseline), public) if baseline is not None else None
        screen = {
            'labels': [row['label'] for row in public],
            'diff': {key: [node['label'] for node in diff[key]][:40]
                     for key in ('added', 'removed', 'changed')} if diff is not None else None,
        }
        if indicators := forward_failure_indicators(self.s.get('id')):
            ev['forward_down'] = indicators
            unmet.extend(indicators)
        raise Fail('expectation', expectation_message(self.step, self.wanted(), self.timeout, unmet, self.visible,
                                                      screen['labels'], unread, self.n),
            **({'truncated': True, 'next': unread_next(g)} if (g := next(
                (g for g in self.gone if any(u.startswith(f'gone {g!r} (not proven: ') for u in unmet)), None)) is not None else {}),
            step=self.step, expected=self.wanted(), unmet=unmet, first_unmet=unmet[0][:120], screen=screen,
            waited_app_ms=round(self.timeout * 1000),
            waited_wall_ms=round((time.time() - t0) * 1000), time_scale=self.n, **ev)

    def _evidence(self, nodes):
        out = {}
        if nodes is None:
            try:
                nodes = get_tree(self.s).get('nodes', [])
            except (OSError, Fail, KeyError):
                nodes = []
        import frostline_look as LK

        width, height = screen_size(self.s)
        out['visible'] = [row['label'] for row in LK.screen_nodes(
            nodes, limit=40, w=width, h=height)['labels']]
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
                if RUN_OWNER_ONLY:   # inline for code mode only: a saved screenshot is named, never inlined (agents read this)
                    out['png_b64'] = base64.b64encode(png).decode()
            if not RUN_OWNER_ONLY:
                d = Path(self.s['run']) / 'expect'
                d.mkdir(parents=True, exist_ok=True)
                stem = '%s-%s' % (time.strftime('%H%M%S', time.gmtime()), re.sub(r'[^A-Za-z0-9_.-]+', '_', self.step)[:40])
                if raw:
                    (d / (stem + '.png')).write_bytes(png)
                    out['screenshot'] = str(d / (stem + '.png'))
                (d / (stem + '.tree.json')).write_text(json.dumps(nodes))
                out['tree'] = str(d / (stem + '.tree.json'))
        except (OSError, Fail, KeyError) as e:   # the evidence must never hide the failure itself
            out['evidence_error'] = ('evidence not saved: ' + ERR.oserror_where(e, 'saving the failed step\'s screenshot and tree', locals().get('d'))[0]
                                     if isinstance(e, OSError) else str(e)[:200])[:300]
        return out


EXPECT_ACTIONS = ('tap', 'swipe', 'key', 'type', 'gesture')
# SURFACE-V2 census: --expect-gone/-change/-contains stay on tap (the verb the evidence is about); --expect-navigated and --expect-pixel
# are gone everywhere; swipe, key, type and gesture keep the one check their spec rows name (--expect-visible, bounded by
# --expect-timeout)
EXPECT_FULL = ('tap',)


def add_expect_args(p, verb=None):
    g = p.add_argument_group('expect', 'Fail (exit 16, with a screenshot) unless this holds after the input.')
    g.add_argument('--expect-visible', action='append', metavar='LABEL', help='this label is on screen afterwards (repeatable)')
    if verb in EXPECT_FULL:
        g.add_argument('--expect-gone', action='append', metavar='LABEL', help='this label is no longer on screen afterwards (repeatable)')
        g.add_argument('--expect-change', action='store_true', help='the screen changed (pixels) after the action')
        g.add_argument('--expect-contains', action='store_true', help='labels match as substrings')
    g.add_argument('--expect-timeout', type=dur_syntax, default=None, help='app seconds to wait for it (default %g); wall:SECONDS = host seconds' % EXPECT_TIMEOUT_S)
    if verb not in NO_STEP:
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


# lab 4 L4-0135: typographic quotes and no-break spaces compare as their plain forms. An app's text and the accessibility
# label of the same control differ there: Loop's onboarding button draws "Let’s Go!" and its tree label is "Let's Go!" (MEASURED
# lab 4 turn 36, canon4.19 with the AccessibilityBundles at the first read), so a flow written from either missed the other.
LABEL_FOLD = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'", '\u02bc': "'",
                            '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201f': '"', '\u2033': '"',
                            '\u00a0': ' ', '\u2007': ' ', '\u2009': ' ', '\u202f': ' '})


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


SUBSTRING_MIN = 3   # lab 2 t115: a label shorter than this (a key letter, a digit) never matches inside another name without --contains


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


def occluders(nodes, size):
    """canon4.24: [(rect, window index, why)] that cover content below them: the keyboard (any visible keyboard view, in any
    window), and opaque full-width views of a window above another one (a sheet window, an overlay). Synthetic system-alert
    nodes are already the topmost targets and occlude nothing here (DisplayHost draws the alert; its buttons are matched)."""
    _, sh = size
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


BACK_LABELS = ('Go back', 'Back')


STATUS_BAR_CLASS = re.compile(r'^(_?UIStatusBar|STUIStatusBar)')
STATUS_BAR_NAME = re.compile(r'wi-?fi|battery|cellular|signal|carrier|\bbars?\b|airplane|\bvpn\b|\blte\b|\b[345]g\b', re.I)


def status_bar_node(n):
    """W2-tap lab 4 11-25: an item of the system status bar. Its clock, Wi-Fi, battery and carrier labels come and go on their own
    (MEASURED: a freshly launched app's status bar filled in about 2 s after the first screen), so a change in them is never the
    app navigating. UIKit's own status-bar classes (UIStatusBar..., _UIStatusBar..., STUIStatusBar...) always; by name only an item
    whose centre is above the navigation bar's title zone (NAV_TITLE_ZONE), so a title named "Wi-Fi" is the app's."""
    if STATUS_BAR_CLASS.match(str(n.get('cls') or '')):
        return True
    c, name = n.get('c'), _name(n)
    return bool(c and c[1] < NAV_TITLE_ZONE[1] and name and (STATUS_CLOCK.fullmatch(name) or STATUS_BAR_NAME.search(name)))


def status_bar_ids(nodes):
    """id() of the nodes of a tree that are its status bar. A node counts by class always; by name (a clock, Wi-Fi, battery or
    carrier label above the title zone) only when the tree also shows the status bar some other way: a status-bar class node or
    a Wi-Fi/battery/carrier item in that band. A clock-looking label alone is the app's (a full-screen HUD timer "0:42" with no
    status bar over it is a change when it ticks)."""
    items = [n for n in nodes if status_bar_node(n)]
    anchored = any(STATUS_BAR_CLASS.match(str(n.get('cls') or '')) or not STATUS_CLOCK.fullmatch(_name(n)) for n in items)
    return {id(n) for n in items} if anchored else set()


def screen_sig(nodes):
    f = fixture()
    skip = set(BACK_LABELS) | (set(f.TAB_NAMES.values()) if f else set())
    # The status bar can be relabelled independently of both the app and the frame.
    bar = status_bar_ids(nodes)
    return frozenset(_name(n) for n in nodes if n.get('vis') and _name(n) and _name(n) not in skip and id(n) not in bar)


# lab 4 L4-0108: `back` is one navigation step. The navigation bar's back item is named "Back" (AX runtime), by its SF Symbol
# (L4-0105: chevron.backward), or is an unnamed bar button at the bar's leading edge (kits without L4-0105). React Navigation's
# JS headers and web pages use "Go back"/"Back".
BACK_GLYPHS = ('chevron.backward', 'chevron.left', 'arrow.backward', 'arrow.left', 'chevron.backward.circle',
               'chevron.left.circle', 'arrow.uturn.backward')
BAR_BUTTON_CLS = ('_UIButtonBarButton', 'UINavigationBarBackButton', '_UINavigationBarBackIndicatorView')
NAV_ZONE = (0, 0, 130, 150)    # points: x, y, w, h of the leading end of the status bar + navigation bar
STATUS_CLOCK = re.compile(r'\d{1,2}:\d{2}(?:\s?[AP]M)?', re.I)
NAV_TITLE_ZONE = (0, 40, float('inf'), 80)   # lab 4 t95: the navigation bar's band, across the whole screen (its inline title)
# lab 4 L4-0131: with the AccessibilityBundles loaded (axrt/axlazy) UIKit names an image-only bar button after its image asset
# (MEASURED Kickstarter: the project page's leading _UIButtonBarButton is "icon  cross", from icon--cross), so it is no longer
# "unnamed" and `back` fell through to an edge swipe the page ignores. A leading bar button whose name has one of these words
# is a back/dismiss item too (after the named back item, a Back label and an unnamed bar button).
BACK_WORDS = frozenset(('back', 'backward', 'close', 'cross', 'dismiss', 'xmark', 'cancel'))
BACK_CHANGE_SHARE = 0.15       # a navigation step repaints at least this share of the sampled body pixels
BACK_FIRST_S = 3.0             # time for the step's own change to show, and again after the nudge (Go's backWindowMS)
# flow-speed r2: `back` took 1.2-1.9 s per step (median 1.49 s, 96 steps, Settings suite, MEASURED r1 on a lab, 4.37.12). Its wait
# read the UI tree, then slept 0.2 s, in a loop, and after the navigation showed it waited 0.4 s of identical frames. Now the wait
# samples pixels every BACK_SAMPLE_S and reads the tree as soon as the screen changed since the last read (else every
# BACK_TREE_EVERY_S). After navigation, wait for 400 ms of matching valid frames. A repaint can pause between transition phases.
# Success requires the tree's navigation evidence (nav_changed).
BACK_SAMPLE_S, BACK_TREE_EVERY_S, BACK_QUIET_S = 0.03, 0.5, 0.4


def _name(n):
    return n.get('label') or n.get('text') or ''


def back_groups(nodes):
    """(hits, rest, kind) per back rule in order, empty ones left out: hits are a group's buttons (else every member), rest its
    other members."""
    vis = [n for n in nodes if n.get('vis') and n.get('c')]
    x0, y0, w, h = NAV_ZONE

    def in_nav(n):
        return x0 <= n['c'][0] <= x0 + w and y0 <= n['c'][1] <= y0 + h
    nav_named = [n for n in vis if in_nav(n) and (_name(n) in BACK_LABELS or _name(n) in BACK_GLYPHS)]
    nav_bare = [n for n in vis if in_nav(n) and n.get('cls') in BAR_BUTTON_CLS and not _name(n)]
    nav_worded = [n for n in vis if in_nav(n) and n.get('cls') in BAR_BUTTON_CLS and _name(n) and
                  BACK_WORDS & set(re.split(r'[^a-z]+', _name(n).lower()))]
    labelled = [n for n in vis if _name(n) in BACK_LABELS]
    return [((buttons := [n for n in g if n.get('button')]) or g, [n for n in g if buttons and not n.get('button')], kind)
            for g, kind in ((nav_named, 'nav-back'), (labelled, 'back-label'), (nav_bare, 'nav-bar-button'),
                            (nav_worded, 'nav-bar-button-named')) if g]


def back_nodes(nodes):
    """The navigation bar's back item first (the topmost last), then any visible control labelled Back / Go back."""
    groups = back_groups(nodes)
    return (groups[0][0], groups[0][2]) if groups else ([], None)


def back_targets(nodes):
    """(node, kind) in the order `back` tries them, as the Go core's locator.BackTargets: each group's buttons, then its other
    members, topmost first; a leading bar button is no fallback beside a named back control (team box 12-08)."""
    out = []
    for hits, rest, kind in back_groups(nodes):
        if out and kind.startswith('nav-bar-button'):
            break
        out += [(n, kind) for n in [*reversed(hits), *reversed(rest)] if all(n is not m for m, _ in out)]
    return out


def back_choice(s, nodes):
    """(node, kind) `back` taps: the first of back_targets the app's hit test does not say is covered; (None, None) with none.
    With every one covered it sends nothing and says what covers them (team box 12-08: the tap reached a sheet over "Go back")."""
    targets = back_targets(nodes)
    hit_annotate(s, nodes, [n for n, _ in targets])
    reach = [t for t in targets if t[0].get('hit') is not False]
    if reach or not targets:
        return reach[0] if reach else (None, None)
    node, kind = targets[0]
    cover = next((n for n in nodes if n.get('i') == node.get('hit_by')), {'cls': node.get('hit_by_cls') or 'unknown view'})
    by = (cover.get('cls') or 'unknown view') + (' %r' % _name(cover) if _name(cover) else '')
    raise Fail('occluded', 'the back control %r is covered by %s, so a tap there would not reach it; nothing was sent' % (_name(node), by),
               how=kind, label=_name(node) or None, cls=node.get('cls'), navigation_inputs=0,
               covered_by=[{'cls': cover.get('cls'), 'frame': cover.get('f'), 'label': _name(cover) or None}],
               next=ERR.Step('look', hint="see what covers it, then tap that sheet's own close or back control, or swipe it down"))


def nav_sig(nodes):
    """lab 4 t95: the navigation evidence of a screen in its tree: its back controls (name and frame, 8 pt grid) and the
    titles in the navigation-bar zone. A pop removes or renames the back control or changes the title; a highlight, a
    ripple, a scroll or a spinner changes none of them."""
    hits, _ = back_nodes(nodes)
    bar = status_bar_ids(nodes)
    x0, y0, w, h = NAV_TITLE_ZONE
    titles = [_name(n) for n in nodes if n.get('vis') and n.get('c') and not n.get('button') and _name(n)
              and x0 <= n['c'][0] <= x0 + w and y0 <= n['c'][1] <= y0 + h and _name(n) not in BACK_LABELS
              and id(n) not in bar]
    return (frozenset((_name(n) or '', tuple(int(v // 8) for v in (n.get('f') or [0, 0, 0, 0]))) for n in hits),
            frozenset(titles))


NAV_LIST_CLS, NAV_LIST_SHARE = re.compile(r'(TableView|CollectionView|ScrollView)$'), 0.4


def nav_ids(nodes):
    """4.38.37 push-pop: ids that name a screen wherever its bar sits. A UINavigationBar's id is its top item's title; a list
    of at least NAV_LIST_SHARE of the largest frame is the screen's content."""
    def area(n):
        return f[2] * f[3] if len(f := n.get('f') or []) == 4 else 0
    most, seen = max([area(n) for n in nodes if n.get('vis')], default=0), [n for n in nodes if n.get('vis') and n.get('c') and n.get('id')]
    return (frozenset(n['id'] for n in seen if n.get('cls') == 'UINavigationBar'),
            frozenset(n['id'] for n in seen if NAV_LIST_CLS.search(str(n.get('cls') or '')) and area(n) >= NAV_LIST_SHARE * most))


def point_in_rect(point, rect):
    return bool(point and rect and rect[0] <= point[0] < rect[0] + rect[2] and rect[1] <= point[1] < rect[1] + rect[3])


def nav_changed(before_nodes, after_nodes, ignore_motion=None, min_label_changes=0):
    """A changed nav bar (back controls, title, nav_ids) or a substantial change to the visible labels outside a continuous animation."""
    if ignore_motion:
        before_nodes = [n for n in before_nodes if not point_in_rect(n.get('c'), ignore_motion)]
        after_nodes = [n for n in after_nodes if not point_in_rect(n.get('c'), ignore_motion)]
    if nav_sig(before_nodes) != nav_sig(after_nodes) or any(a - b and b - a for a, b in zip(nav_ids(before_nodes), nav_ids(after_nodes), strict=True)):
        return 'navigation'
    a, b = screen_sig(before_nodes), screen_sig(after_nodes)
    if min(len(a - b), len(b - a)) >= min_label_changes and _jaccard(a, b) < EXPECT_NAV_JACCARD:
        return 'labels'
    return None


def nav_proven(before: dict[str, Any], after: dict[str, Any]) -> str | None:
    """nav_changed of two whole replies, for `back`: what a screen lacks may only be unread, so when a part of one was not read, only what that
    part cannot explain counts (Go's locator.NavProven)"""
    was, now = before.get('nodes', []), after.get('nodes', [])
    lacks_was, lacks_now = H.unread(before), H.unread(after)
    if not lacks_was and not lacks_now:
        return nav_changed(was, now)
    pairs = [*zip(nav_sig(was), nav_sig(now), strict=True), *zip(nav_ids(was), nav_ids(now), strict=True)]
    if lacks_was and lacks_now:   # both lack the same part: of two looks at one screen the shorter has nothing that the longer lacks
        same = H.unread_parts(before)
        proven = same is not None and same == H.unread_parts(after) and any(a - b and b - a for a, b in pairs)
    else:   # a title or a back control that the whole one does not have
        proven = any((b - a) if lacks_now else (a - b) for a, b in pairs[:2])
    return 'navigation' if proven else None


def nav_blank(nodes: list[dict[str, Any]]) -> bool:
    """a screen without any navigation evidence: two such screens can not be told apart (Go's NavSnapshot.Blank)"""
    return not any((*nav_sig(nodes), *nav_ids(nodes), screen_sig(nodes)))




def back_edge(o, size):
    iw, ih = interface_size(o, size=size)
    edge = [2, ih / 2, min(276, iw * .7), ih / 2]
    return edge, (*to_display(o, *edge[:2], size=size), *to_display(o, *edge[2:], size=size))


def cmd_back(a):
    from frostline_commands import input

    return input.back(a, CommandHost(globals(), entry_file=CLI_FILE))


RELAUNCH_MIN_REMAINING_S = 90.0




# canon4.8 H10: application-home paths a plain relaunch resets to the seed (the named relaunch slow-mode cache; see
# verdict canon4.8). Empty = keep everything (canon4.7 behaviour); --keep-all-state forces that.
RELAUNCH_DEFAULT_RESET = []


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
    rec = {'generation': _generation(fr), 't0': t0, 'relaunch_s': round(first_ui - t0, 2), 'phases': phase, 'from_pid': old, 'pid': new,
           'clear_state': out['clear_state'], 'until': until, 'first_ui_s': round(first_ui - t0, 2)}
    cur = read_session() or s
    # the new app's context, or none yet (the next input then looks for it): with the old app's, that input says ok and is lost
    ctx = context_id(fr)
    from frostline_commands.lifecycle import relaunch_names
    names = relaunch_names(cur)
    cur.update(state='ready', generation=_generation(fr), context=ctx, **names)
    cur['relaunches'] = [*cur.get('relaunches', []), rec][-20:]
    if not write_session(cur, fields=('state', 'generation', 'context', 'relaunches', *names), expect={'state': 'relaunching', 'relaunch_t0': t0}):
        raise Fail('session', 'the session changed during the relaunch (a down or a new launch); the relaunch was not recorded',
                   next=ERR.Step('status'))   # REVIEW-1586 r2: a down that started meanwhile is never put back to ready
    counter_set(cur, 'reload', first_ui)
    if ctx:
        counter_set(cur, 'context', ctx)
    with open(Path(s['run']) / 'relaunches.jsonl', 'a') as f:
        f.write(json.dumps(rec) + '\n')
    extra = _relaunch_after(s, staged) if staged else {}
    return dict(rec, ok=True, from_pid=old, **extra, next=ERR.Step('wait', '--still', hint='the app may still be settling'),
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
    import frostline_runs as FRU  # the run folder is the device's to write: bounded, no link, no FIFO that hangs relaunch
    return None if (lo := FRU.own_text(Path(s.get('run') or '/nonexistent') / 'run/launch.stdout')) is None else 'canon4.22 launch: indiummetal on for this' in lo


def _metal_mismatch(device_metal_on, want_metal):
    """canon4.33 L4-0184: a `relaunch --app` switch into an app the Metal auto rule would turn on is refused when the running
    device has Metal off (the app would draw blank / show its own no-Metal alert). The reverse is fine. Not refused when the
    device state cannot be told (None)."""
    return want_metal is True and device_metal_on is False


def metal_refused(app_dir, variant, target, app=None):
    """first-run-metal 12-14: refuse, before anything boots, an app launch.py's Metal rule says draws with Metal on a host that
    cannot give it (metal_refusal: the fix), instead of a ready but blank screen. indiummetal / noindiummetal are the user's choice."""
    if not {'indiummetal', 'noindiummetal'} & set((variant or '').split('+')) and (L := _launch_module()):
        if r := L.metal_refusal(L.flutter_metal_auto(app_dir, L.expand(json.loads(RECIPE.read_text())), app=app)):
            raise Fail('unsupported', r['message'], why='metal', missing=r['missing'], instead='frostline up %s %s' % (ERR.shell_word(target), r['or']),
                       next=ERR.Step(hint='or start it all the same: ' + r['or'], ways=[_packages_next(r['missing']), ERR.Step('up', target, *r['or'].split()[:2])]))


def variant_refused(variant: str | None, saved_for: str | None = None) -> None:
    """refuse, before anything starts, a --variant word that the launcher would only fail on seconds into the start. SAVED_FOR: the app
    whose saved recipe brought the words. The launcher's own check (check_variant) decides; nothing is listed twice."""
    if not variant:
        return
    try:
        rules = _launch_module()
    except OSError:
        return   # no launcher to ask: the start itself says so
    if dropped := rules.check_variant(variant)['dropped']:
        msg, extra = ERR.variant_unknown(dropped, rules.ACCEPTED_TOKENS | rules.SERVICE_TOKENS, saved_for)
        raise Fail('usage', msg, **extra)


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
        return bool(L.flutter_metal_auto(str(probe), expanded).get('need'))   # need: an app the host cannot draw is refused at up
    except Exception:
        return None
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def _relaunch_stage(s, a) -> dict[str, Any] | None:
    with H.app_install_lock(CFG, shared=True) if a.app else contextlib.nullcontext():
        return _relaunch_stage_locked(s, a) if a.app else None


def _relaunch_same_app(s, bundle_id, app) -> None:
    """`relaunch --app` takes a new build of the session's own app: the device keeps the app's saved data, home and caches,
    which belong to that bundle id. A build of another app, one whose id cannot be read, or any build in a session that
    recorded no app id is refused with app-differs; that app starts with its own `frostline up` (its path shell-quoted)."""
    cur = (s.get('app') or {}).get('bundle_id')
    if not cur or bundle_id != cur:
        said = ('this session runs %s and relaunch --app takes a new build of that same app' % cur if cur else
                'this session recorded no app id, so relaunch --app has no app to take a new build of')
        raise Fail('app-differs', '%s; %s (bundle id %s) starts with its own up' % (said, shlex.quote(str(app)), bundle_id or 'unreadable'),
                   bundle_id=bundle_id, session_bundle_id=cur, needs='down + up',
                   next=NEXT_BY_KIND['app-differs'])


def _relaunch_stage_locked(s, a):
    """lab 4 L4-0140 (contract §4c steps 1, 3, 5, 8): `relaunch --app PATH` restages PATH into the device's live slot (hard links
    for unchanged entries) and hands the runner its receipt; refused, never silently ignored, when the session cannot run it."""
    import tempfile

    if not _device_host(s):
        raise Fail('usage', 'relaunch --app needs the device host, and this session runs without it (its darlingserver and device '
                   'jobs restart each generation); a start with --dev has it (or --variant device / services)',
                   variant=s.get('variant'), needs='down + up', next=ERR.start_again('with --dev and the same --app'))
    app = _resolve_caller_app(a, a.app) or a.app
    from frostline_appstage import filed_tree
    tree = filed_tree(app, H.FILED_BUILD, Fail)   # before anything is read of it: another app there is not the caller's (the lock is held)
    if not (tree / 'Info.plist').is_file():
        why = unreadable_why(app)   # lab 3 v50 (hand-ported onto lab 4 L4-0140's _relaunch_stage)
        if why:
            raise Fail('usage', why)
        raise Fail('usage', '--app must be a .app directory (with Info.plist)')
    _relaunch_same_app(s, (H.read_app_plist(tree) or {}).get('CFBundleIdentifier'), app)
    _app_for_device(app, (s.get('device_type') or {}).get('id'), running=True, tree=tree)
    # step 8: what launch.py decided once per `up` from the bundle. A need the running build did not have (a File Provider
    # extension: the services; a WebKit or view-service link: the bridge) means a full `down` + `up`; a need that went away does not.
    cur = s.get('app') or {}
    checks = (('services', lambda L, d: L.app_services_need(d)), ('webkit', lambda L, d: L.app_links_webkit(d)),
              ('view services', lambda L, d: L.app_links_webkit(d, (b'/SafariServices.framework/', b'/AuthenticationServices.framework/'))))
    try:
        L = _launch_module()
        # what the session STARTED with (kept from its first relaunch --app): the bridge and services run for the whole session
        was = s.get('up_decisions') or ({w: fn(L, cur['dir']) for w, fn in checks}
                                         if cur.get('dir') and Path(cur['dir'], 'receipt.json').is_file() else None)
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
            os.symlink(str(tree.resolve()), probe / 'expanded' / tree.resolve().name)
            for w, fn in checks:
                now = fn(L, str(probe))
                if now and not was.get(w):
                    raise Fail('usage', 'the new build needs what this session did not start with (%s: %s)' % (w, now),
                               needs='down + up', next=ERR.start_again('with the new build'))
        finally:
            import shutil
            shutil.rmtree(probe, ignore_errors=True)
    # canon4.33 L4-0184: `relaunch --app` re-checks the Metal auto rule for the new app (decided only at `up`). A Metal app
    # switched into a device that started without Metal would show its own no-Metal alert, so refuse with a `next`, the same
    # shape as the no-device-host answer. The reverse (a Metal device, a non-Metal app) is fine.
    if L is not None and _metal_mismatch(_session_metal_on(s), _new_app_metal_on(L, tree, json.loads((CANON / 'core.json').read_text()))):
        raise Fail('metal-mismatch', 'this app needs the Metal renderer (the auto rule would turn it on), but the running '
                   'device started without it; the switch would leave the app with its own no-Metal alert',
                   variant=s.get('variant'), needs='down + up', next=NEXT_BY_KIND['metal-mismatch'])
    slot, digest, rc, stats = _stage_live(app)
    _relaunch_same_app(s, rc.get('bundle_id'), app)   # the staged build's own id, read once more before the tree is shown it
    show_to_tree(s, [('apps', slot.name)] if slot.parent == APPS else [])
    _remove_replaced(slot)   # not before: until here the running app opens its files there
    stats['decision_check'] = check_note
    return {'app': str(slot / 'expanded' / rc['app_name']), 'dir': str(slot), 'receipt_sha256': digest, 'receipt': rc, 'stats': stats,
            'up_decisions': was}


def claim_shown(app_dir, store) -> list[tuple[str, str]]:
    """what a standby's tree is shown for a claim, as launch.tree_grant shows it for a plain up: the staged app (in APPS) and the
    app's own saved-data store with its lock file (in APP_DATA; never the device folder, which holds other apps' stores)"""
    import appdata
    shown = []
    if app_dir is not None and Path(app_dir).parent == APPS:
        shown.append(('apps', Path(app_dir).name))
    if store is not None and Path(store).parent.parent == APP_DATA:
        shown += [('appdata', name) for name in appdata.store_shown(store)]
    return shown


def show_to_tree(s, shown) -> None:
    """Show each (kind, name) of SHOWN to the session's tree under its own dn-*/v (frostline_mount show, asked of the namespace
    service; a show over an older bind of the same name replaces it); an appdata entry is made on the host first. The tree sees
    only its own state: a claim, and the live slot a relaunch --app swapped by rename, are shown before the runner uses them.
    A failed show detaches what this call showed before it."""
    prefix = s.get('prefix')
    if not prefix or not shown:
        return
    import appdata
    import frostline_launch
    done: list[tuple[str, str]] = []
    try:
        for kind, name in shown:
            try:
                if kind == 'appdata':
                    appdata.prepare_shown(APP_DATA, name)
            except (OSError, ValueError) as e:
                raise Fail('launch-failed', 'cannot show %s %s to the device: %s' % (kind, name, e)) from None
            rc, err = frostline_launch.mount_request(['show', kind, name, Path(prefix).parent.name])
            if rc:
                raise Fail('launch-failed', 'cannot show %s %s to the device: %s' % (kind, name, err.strip()[-300:]))
            done.append((kind, name))
    except BaseException:
        hide_from_tree(s, done)
        raise


def hide_from_tree(s, shown) -> None:
    """Detach from the session's tree what show_to_tree showed it (last first, frostline_mount umount asked of the namespace
    service). Best effort: run.sh's teardown detaches whatever is left under dn-*/v."""
    prefix = s.get('prefix')
    if not prefix:
        return
    import frostline_launch
    view = Path(prefix).parent / 'v'
    for kind, name in reversed(shown):
        with contextlib.suppress(Exception):
            frostline_launch.mount_request(['umount', str(view / kind / name)])


def _relaunch_after(s, staged):
    """lab 4 L4-0140: the session names its new app (status, the next relaunch's step 8), then prune (§4c step 6)"""
    from frostline_commands.lifecycle import build_names
    cur = read_session() or s
    app = {**(cur.get('app') or {}), **build_names(staged)}
    try:
        L = _launch_module()
        cur['relaunch_app_decisions'] = {'services': L.app_services_need(staged['dir']), 'webkit': L.app_links_webkit(staged['dir']),
                                         'view services': L.app_links_webkit(staged['dir'], (b'/SafariServices.framework/', b'/AuthenticationServices.framework/'))}
    except Exception:
        pass
    cur['app'] = app
    cur.setdefault('up_decisions', staged.get('up_decisions'))   # the next relaunch --app checks against the session's start
    write_session(cur, fields=('app', 'relaunch_app_decisions', 'up_decisions'))
    return {'app': {k: app.get(k) for k in ('display', 'source', 'dir', 'bundle_id', 'receipt_sha256', 'signature')},
            'pruned': prune_staged(app['bundle_id'], also_keep=(staged['dir'],))}


def forward_failure_indicators(session: str | None = None) -> list[str]:
    import frostline_forward as FWD

    return FWD.failure_indicators(_forward_dir(), session)


# ------------------------------------------------------------------------------------------------ Maestro-compatible flows
# canon4.5: `frostline test flow FILE.yaml` runs a subset of Maestro's flow format on the CLI's primitives, so the same flow
# files also run under real Maestro on a Mac or in CI. Selectors come from the observer's view tree (P65): text matches
# accessibilityLabel / visible text, id matches accessibilityIdentifier (a test id). The whole file is checked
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
    'extendedWaitUntil': {'visible', 'notVisible', 'timeout', 'appearWithin', 'allowUnread', 'label', 'optional'},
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
    # Maestro's repeat (while = runFlow's when); killApp is stopApp on iOS; clearState / clearKeychain apply at the next launchApp
    'repeat': {'times', 'while', 'commands', 'label', 'optional'}, 'killApp': {'appId', 'label', 'optional'},
    'clearState': {'appId', 'label', 'optional'}, 'clearKeychain': {'label', 'optional'}, 'pasteText': {'label', 'optional'},
}
NO_ARG_OK = {'launchApp', 'back', 'scroll', 'waitForAnimationToEnd', 'stopApp', 'stopRecording', 'killApp', 'clearState', 'clearKeychain', 'pasteText'}
FLOW_UNSUPPORTED = dict.fromkeys(('evalScript', 'runScript'), "it runs JavaScript in Maestro's engine (${...} expressions cover the common cases)") | \
    dict.fromkeys(('setLocation', 'travel'), 'use frostline device location') | {'addMedia': 'use frostline device media add'} | \
    dict.fromkeys(('setAirplaneMode', 'toggleAirplaneMode'), "a device has the host's network") | \
    dict.fromkeys(('assertWithAI', 'assertNoDefectsWithAI', 'extractTextWithAI'), "it calls Maestro's cloud service")
FLOW_CORE_TREE: Path | None = None   # the folder the core extracted a flow's files into (a call through the core)
FLOW_BOUNDED = False   # a dry-run plan: read with the bounded YAML loader and its limits
FLOW_MAX_DEPTH = 32       # runFlow / retry nesting (a cycle is refused before this)
FLOW_MAX_STEPS = 20000    # lab 4 L4-0253: steps one flow run may execute, nested ones included (a runFlow loop ends here)
FLOW_WHEN_S = 1.0         # runFlow when visible / notVisible: looked up for this long, as Maestro's condition check
FLOW_LONG_PRESS_MS = 3000
FLOW_KEYS = {'enter': 'return', 'backspace': 'backspace', 'tab': 'tab', 'escape': 'escape', 'space': 'space'}
FLOW_BUTTONS = ('home', 'lock', 'power')   # Maestro's device buttons: the app goes to the background (not `frostline key home`)
FLOW_REST_S = 10.0       # after that they still read the rest of a screen that one look had no time for, this long
FLOW_LOOKUP_S = 10.0     # tapOn / assertVisible wait for their element this long (Maestro also retries for several s)


FlowSpecError, FlowInvalid, FlowHeaderMissing = ERR.FlowSpecError, ERR.FlowInvalid, ERR.FlowHeaderMissing


class StepFailed(Exception):
    def __init__(self, message='', detail=None):   # p-flow-tap-2: detail = evidence for the failed row (redacted there)
        super().__init__(message)
        self.detail = detail


def _selector(cmd, value, where, depth: int = 0):
    if FLOW_BOUNDED and depth >= FLOW_MAX_DEPTH:
        raise FlowSpecError("resident flow plan exceeds selector nesting limit")
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return {'text': str(value)}
    if not isinstance(value, dict):
        raise FlowSpecError('%s: %s needs a text or a selector map' % (where, cmd))
    bad = set(value) - SELECTOR_KEYS - ({'allowUnread'} if cmd == 'assertNotVisible' and not depth else set())
    if bad:
        raise FlowSpecError('%s: %s selector key(s) %s not supported by frostline test flow (supported: %s)'
                            % (where, cmd, ', '.join(sorted(bad)), ', '.join(sorted(SELECTOR_KEYS))))
    out = dict(value)
    for rel in MAE.RELATIONS:   # lab 4 L4-0220: below / above / leftOf / rightOf / childOf take a selector
        if rel in out:
            out[rel] = _selector(cmd, out[rel], '%s %s' % (where, rel), depth + 1)
    if not ({'text', 'id', 'point'} & set(out)) and not (set(MAE.RELATIONS) & set(out)):
        raise FlowSpecError('%s: %s selector needs text, id, point or a relative selector' % (where, cmd))
    return out


import frostline_maestro as MAE   # noqa: E402  lab 4 L4-0220


def _flow_display_path(path: Path) -> Path:
    """a file of the extracted flow folder is named by the caller's own path, never the service's scratch"""
    if FLOW_CORE_TREE is not None and str(FLOW_CORE_TREE) in PRIVATE_PATHS:
        try:
            return Path(PRIVATE_PATHS[str(FLOW_CORE_TREE)]) / path.relative_to(FLOW_CORE_TREE)
        except ValueError:
            pass
    return path


def _flow_yaml_documents(text: str, path: Path, *, bounded: bool) -> list[object]:
    import yaml

    allowed_tags = {'tag:yaml.org,2002:' + tag for tag in ('str', 'int', 'float', 'bool', 'null', 'seq', 'map')}

    class PlanLoader(yaml.SafeLoader):
        nodes = depth = 0

        def resolve(self, kind: type[yaml.Node], value: str | None, implicit: tuple[bool, bool] | bool) -> str:
            tag = super().resolve(kind, value, implicit)
            prefix = 'tag:yaml.org,2002:'
            if tag in (prefix + 'timestamp', prefix + 'value') or (
                    tag in (prefix + 'int', prefix + 'float') and value is not None and ':' in value):
                return prefix + 'str'
            return tag

        def compose_node(self, parent: yaml.Node | None, index: yaml.Node | int | None) -> yaml.Node:
            event = self.peek_event()
            if isinstance(event, yaml.AliasEvent) or getattr(event, 'anchor', None) is not None:
                raise FlowInvalid('resident flow plans do not support YAML anchors or aliases')
            self.nodes += 1
            if self.nodes > 50_000:
                raise FlowInvalid('resident flow plan exceeds YAML node limit')
            self.depth += 1
            if self.depth > 64:
                raise FlowInvalid('resident flow plan exceeds YAML nesting limit')
            try:
                node = super().compose_node(parent, index)
            finally:
                self.depth -= 1
            if node.tag == 'tag:yaml.org,2002:merge':
                raise FlowInvalid('resident flow plans do not support YAML merges')
            if node.tag not in allowed_tags:
                raise FlowInvalid('resident flow plan uses an unsupported YAML tag')
            if (node.tag in ('tag:yaml.org,2002:int', 'tag:yaml.org,2002:float')
                    and isinstance(node, yaml.ScalarNode) and ':' in node.value):
                raise FlowInvalid('resident flow plan does not accept tagged base-60 numbers')
            return node

    docs = []
    try:
        loader = PlanLoader if bounded else yaml.SafeLoader
        for index, doc in enumerate(yaml.load_all(text, Loader=loader)):
            if bounded and index >= 2:
                raise FlowInvalid('resident flow plan exceeds two YAML documents')
            if doc is not None:
                docs.append(doc)
    except yaml.YAMLError as error:
        raise ERR.flow_yaml_error(str(path), error) from error
    except (ValueError, OverflowError) as error:
        if not bounded:
            raise
        raise FlowInvalid('resident flow plan contains an invalid scalar') from error
    if not bounded:
        return docs
    pending = list(docs)
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            if any(not isinstance(key, str) or key == '<<' for key in value):
                raise FlowInvalid('resident flow plan mapping keys must be strings without YAML merges')
            pending.extend(value.values())
        elif isinstance(value, float) and not math.isfinite(value):
            raise FlowInvalid('resident flow plan requires finite numbers')
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            raise FlowInvalid('resident flow plan uses an unsupported YAML value type')
    return docs


def _flow_docs(path):
    bounded = FLOW_BOUNDED
    try:
        if FLOW_CORE_TREE is not None:
            if not path.is_relative_to(FLOW_CORE_TREE):
                raise FlowSpecError('a flow reads only the files of its own folder')
            data, _ = _flow_read_file(path, (4 << 20) + 1)
            if len(data) > 4 << 20:
                raise FlowSpecError('a flow file exceeds 4 MiB')
            text = data.decode('utf-8', 'replace')
        else:
            text = Path(path).read_text()
    except OSError as e:   # S2: a path the caller cannot see is not a missing permission to them: say where paths are
        raise ERR.flow_read_error(str(_flow_display_path(Path(path))), e)
    display_path = _flow_display_path(Path(path))
    docs = _flow_yaml_documents(text, display_path, bounded=bounded)
    if len(docs) == 2 and isinstance(docs[0], dict) and isinstance(docs[1], list):
        return docs[0], docs[1]
    if len(docs) == 1 and isinstance(docs[0], list):   # a subflow may be a bare command list
        return {}, docs[0]
    raise FlowSpecError('%s: a flow is a config section (appId: ...), a "---" line, then a list of commands'
                        % display_path.name)


def flow_load(path, app_id=None, selected=None):
    """lab 4 L4-0220: the whole flow tree, checked before the first step runs: every runFlow / retry file (relative to
    the flow that calls it, loaded once), with a cycle and depth guard. A file path built from ${...} is checked when it
    runs. app_id: the flow's appId names this session's app (--app-id)."""
    path = Path(path).resolve()
    try:
        return _flow_load(path, app_id, selected)
    except RecursionError:   # lab 4 L4-0253: a YAML alias that contains itself, or inline commands nested without end
        raise FlowSpecError('%s: nesting too deep or cyclic (a YAML alias that contains itself?)' % _flow_display_path(path).name) from None


def _flow_load(path, app_id=None, selected=None):
    header, raw = _flow_docs(path)
    bad = set(header) - FLOW_HEADER_KEYS
    if bad:
        raise FlowSpecError('flow config key(s) %s not supported by frostline test flow (supported: %s)'
                            % (', '.join(sorted(map(str, bad))), ', '.join(sorted(FLOW_HEADER_KEYS))))
    cur = (s.get('app') or {}) if (s := read_session() or {}).get('state') not in ('ended', 'failed') else {}   # an ended session runs no app
    f = fixture(cur)
    session_id = cur.get('bundle_id') or (cur.get('app') or {}).get('bundle_id') or (f.BUNDLE_ID if f else None)
    if selected is not None:
        session_id = selected['bundle_id']
    want = header.get('appId')
    if FLOW_BOUNDED and any(
            header.get(key) is not None and not isinstance(header[key], str) for key in ('name', 'appId')):
        raise FlowSpecError('resident flow plan name and appId must be strings')
    if (not isinstance(want, str) or not want) and (selected is not None or session_id is not None):
        raise FlowHeaderMissing(_flow_display_path(path).name, session_id)   # where a flow runs on an app, it must say which (Maestro's header)
    if selected is not None and app_id and app_id != session_id:
        raise FlowSpecError('YAML --app-id must name the selected bundle')
    alias = None
    if want != session_id and (session_id is not None or app_id):   # no live app, no --app: the cold launch asks for --app (cmd_flow)
        if app_id and (app_id == session_id or session_id is None):
            alias = {'flow': want, 'session': session_id, 'why': '--app-id'}
        elif selected is None and session_id and want and session_id.startswith(want + '.') and '.' not in session_id[len(want) + 1:]:
            alias = {'flow': want, 'session': session_id, 'why': 'a variant of the flow\'s app (bundle id + one suffix)'}
        else:
            raise FlowSpecError('appId %s: this session runs %s (--app-id %s runs the flow on it)'
                                % (repr(want), session_id, session_id))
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
    if FLOW_CORE_TREE is not None and not p.is_relative_to(FLOW_CORE_TREE):
        raise FlowSpecError('%s: runFlow file %s is outside the flow\'s folder' % (where, rel))
    if p in stack:
        raise FlowSpecError('%s: runFlow cycle: %s' % (where, ' -> '.join(x.name for x in stack + [p])))
    if len(stack) >= FLOW_MAX_DEPTH:
        raise FlowSpecError('%s: runFlow nesting deeper than %d' % (where, FLOW_MAX_DEPTH))
    key = (p, inherited_app_id)
    if key not in cache:
        sub_header, raw = _flow_docs(p)
        bad = set(sub_header) - FLOW_HEADER_KEYS
        if bad:
            raise FlowSpecError('%s: config key(s) %s not supported' % (p.name, ', '.join(sorted(map(str, bad)))))
        if 'appId' not in sub_header:
            sub_header = dict(sub_header, appId=inherited_app_id)
        cache[key] = (sub_header, flow_parse(raw, p, stack + [p], cache, stats, sub_header))
        stats['files'] += 1
    return p, cache[key][0], cache[key][1]


def flow_parse(raw, path, stack, cache, stats, header, inline_depth: int = 0):
    if FLOW_BOUNDED and inline_depth >= FLOW_MAX_DEPTH:
        raise FlowSpecError('resident flow plan exceeds inline command nesting limit')
    steps = []
    for n, item in enumerate(raw, 1):
        where = '%s step %d' % (_flow_display_path(path).name, n)
        if isinstance(item, str):
            cmd, arg = item, None
        elif isinstance(item, dict) and len(item) == 1:
            cmd, arg = next(iter(item.items()))
        else:
            raise FlowSpecError('%s: each step is one command (a string or a one-key map), got %r' % (where, item))
        if cmd in FLOW_UNSUPPORTED:
            raise FlowSpecError('%s: Maestro command %s is not supported by frostline test flow: %s' % (where, cmd, FLOW_UNSUPPORTED[cmd]))
        if cmd not in COMMAND_KEYS:
            raise FlowSpecError('%s: Maestro command %r is not supported by frostline test flow (supported: %s)'
                                % (where, cmd, ', '.join(sorted(COMMAND_KEYS))))
        stats['commands'][cmd] += 1
        if FLOW_BOUNDED and stats['commands'].total() > FLOW_MAX_STEPS:
            raise FlowSpecError('resident flow plan exceeds command limit')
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
                raise FlowSpecError('%s: %s key(s) %s not supported by frostline test flow (supported: %s)'
                                    % (where, cmd, ', '.join(sorted(bad)), ', '.join(sorted(COMMAND_KEYS[cmd]))))
        if cmd in ('launchApp', 'stopApp', 'killApp', 'clearState') and isinstance(arg, dict) and arg.get('appId', header.get('appId')) != header.get('appId'):
            raise FlowSpecError('%s: %s appId %r: one app per session (%s)' % (where, cmd, arg['appId'], header.get('appId')))
        if cmd in ('stopApp', 'killApp', 'clearState') and isinstance(arg, str) and arg != header.get('appId'):
            raise FlowSpecError('%s: %s %r: one app per session (%s)' % (where, cmd, arg, header.get('appId')))
        if cmd == 'pressKey' and not dynamic:
            key = arg.get('key') if isinstance(arg, dict) else arg
            if str(key).lower() not in FLOW_KEYS and str(key).lower() not in FLOW_BUTTONS:
                try:   # lab 4 L4-0155: also the `frostline key` names and chords (Left, ctrl+left, w)
                    key_chord(key)
                except Fail:
                    raise FlowSpecError('%s: pressKey %r is not supported (supported: Enter, Backspace, Tab, Escape, Space, '
                                        'the `frostline key` names and chords such as Left or ctrl+left, and the Home, Lock '
                                        'and Power buttons; a simulator has no volume buttons)' % (where, key))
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
        if cmd in ('runFlow', 'retry', 'repeat'):
            a = {'file': arg} if isinstance(arg, str) else dict(arg)
            if cmd == 'repeat' and ('commands' not in a or not ({'times', 'while'} & set(a)) or a.setdefault('when', a.pop('while', None)) == {}
                                    or ('times' in a and '${' not in str(a['times']) and not str(a['times']).isdigit())):
                raise FlowSpecError('%s: repeat needs commands, and times or while (or both)' % where)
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
                if not isinstance(when, dict) or not set(when) - {'allowUnread'} or set(when) - {'visible', 'notVisible', 'platform', 'true', 'allowUnread'}:
                    raise FlowSpecError('%s: runFlow when takes visible, notVisible (with allowUnread), platform and true' % where)
                when = dict(when)
                for k in ('visible', 'notVisible'):
                    if k in when:
                        when[k] = _selector(cmd, when[k], where + ' when')
                a['when'] = when
            if 'commands' in a:
                if not isinstance(a['commands'], list):
                    raise FlowSpecError('%s: %s commands is a list' % (where, cmd))
                st['sub'] = flow_parse(a['commands'], path, stack, cache, stats, header, inline_depth + 1)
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
        if cmd in ('launchApp', 'stopApp', 'killApp'):
            st['flow_app_id'] = header.get('appId')
        steps.append(st)
    return steps


def flow_point(spec, state=None, *, size):
    """Maestro point: "x,y" in points or "x%,y%" of the screen"""
    sw, sh = size
    parts = [p.strip() for p in str(spec).split(',')]
    if len(parts) != 2:
        raise StepFailed('point %s is not "x,y" or "x%%,y%%"' % flow_diagnostic(state or {}, spec))
    out = []
    for v, dim in zip(parts, (sw, sh)):
        out.append(float(v[:-1]) * dim / 100.0 if v.endswith('%') else float(v))
    x, y = min(max(out[0], 0), sw - 1), min(max(out[1], 0), sh - 1)
    return x, y


# An inline image in text (NSTextAttachment) is U+FFFC in the attributed string and our tree label keeps it ("Connect your
# account\u00a0\ufffc"). iOS flows match it as "Connect your account[\u00a0 ]?", so XCUITest's label has no U+FFFC (INFERRED
# from flows passing on the simulator). Names are also tried without it; a pattern that names U+FFFC itself still sees it.
ATTACHMENT_CHAR = '\ufffc'
FLOW_FOLD = {k: v for k, v in LABEL_FOLD.items() if v != ' '}   # an app's Mac run 47902678799: Maestro keeps U+00A0


def _flow_key(x):   # L4-0135 for a flow: quotes and case fold; no-break spaces (outer ones too) stay, as in Maestro
    return str(x).translate(FLOW_FOLD).casefold().strip(' \t\r\n')


def _name_matches(pattern, name):
    if name is None:
        return False
    names = [name]
    if ATTACHMENT_CHAR in name and ATTACHMENT_CHAR not in pattern:
        names.append(name.replace(ATTACHMENT_CHAR, '').rstrip(' \u00a0'))   # the attachment and the space before it
    for n in names:
        if _flow_key(n) == _flow_key(pattern):
            return True
        try:
            if re.fullmatch(pattern, n, re.I | re.S) is not None:
                return True
        except re.error:
            return False
    return False


def flow_matches(nodes, sel):
    """visible nodes matching a selector: text = full match (case-insensitive, string or regex) of accessibilityLabel or
    visible text; id = full match of accessibilityIdentifier (a test id). Ordered by preference: exact text first,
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
            # Directional membership accepts any matching anchor, per relation; childOf keeps its first-parent behavior.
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
        # lab 4 t85: `enabled: true` skips nodes the tree marks "disabled" (the AX walk's UIAccessibilityTraitNotEnabled). View-walk
        # nodes carry no state, so `enabled: false` cannot be proven and stays unchecked (a settings screen asserts a disabled Continue).
        if sel.get('enabled') is True and nd.get('disabled'):
            continue
        if any(not nd.get('f') or not any(a.get('f') and MAE.related(nd, a, rel) for a in candidates)
               for rel, candidates in anchors.items()):
            continue
        hits.append(nd)
    if 'index' in sel:
        return hits
    want = _flow_key(sel.get('text', ''))
    # lab 2 t115: a hittable match before one another view covers (XCUITest's isHittable; the tree's "hit": false)
    return sorted(hits, key=lambda nd: (nd.get('hit') is False, want not in [_flow_key(nd.get(k, '')) for k in ('label', 'text')],
                                        not nd.get('button'), -nd['i']))


def _grouped_by_labelled_button(n, by_index):
    """lab 4 t127: n is grouped into a button that carries its own label. UIKit lists an accessibility element as a leaf, so Apple's
    tree has the button and not the text views inside it (an accessible pressable view: Appium's "all the elements group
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
    return os.environ.get('FROSTLINE_FLOW_AX_TREE', '1') != '0'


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
    undimmed detent leaves the page hittable) is covered. A test app's own flows (a detail page: "the presented sheet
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
    """lab 4 t127, on by default since cv-ci r5 (FROSTLINE_FLOW_AX_TREE=0: off): (hits, nodes) of a selector as Maestro sees Apple's tree for a presented sheet:
    without (1) the nodes a dimmed modal presentation covers and, only on a screen where such a cover is found, (2) the views grouped
    into a labelled button (_grouped_by_labelled_button); on every other screen the matches are returned unchanged. Both are needed for
    That app's detail page (the sheet's title repeats the row's text): INFERRED from the app's own flow comments, not yet measured
    with Maestro on Apple.

    Every candidate is checked, wherever it is in the list, so an `index` picks among what is really visible: when a candidate
    is not hittable, ONE full hit-annotated tree is read and the candidates, the covered nodes and the grouping are all taken from
    that snapshot, by node, never by matching frames or names between two reads. The nodes returned are the ones the hits belong to."""
    hits = flow_matches(nodes, sel)
    if not hits or not flow_ax_tree_on():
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
    """What Maestro compares for retryTapIfNoChange: the visible named elements and where they are. The system status bar (clock,
    Wi-Fi, battery, carrier) is not the app: its labels tick and fill in on their own, so a tap's `tree_changed` and a flow's
    no-change retry ignore it (MEASURED lab 6 soak: about 1 % of taps reported a change that was only the clock)."""
    bar = status_bar_ids(nodes)
    return sorted((str(n.get('label')), str(n.get('id')), str(n.get('text')), str(n.get('value')), tuple(n.get('f') or ()),
                   bool(n.get('disabled')), bool(n.get('selected')))
                  for n in nodes if n.get('vis') and id(n) not in bar)


# lab 4 t87: taps the app received and ignored. A sell button was tapped 48 ms after it appeared, while the
# order book below it was still loading (the app logged touch down/up and opened nothing); Pocket Casts' picker "Browse"
# 0.17 s after its sheet appeared, mid-presentation. Maestro waits for the app to settle before a tap; a blanket wait
# (#572) also delayed taps on the text edit menu and broke a long-press -> Select All -> type sequence. So: the display's
# own present record says whether anything changed in the last QUIET_S (no work in the app); only then wait for pixel
# quiet (a blinking caret ignored), bounded; and never for transient targets (edit menu items, keyboard keys).
TAP_QUIET_S = 0.25
EDIT_MENU_LABELS = {'Select All', 'Select', 'Copy', 'Cut', 'Paste', 'Delete', 'Look Up', 'Translate', 'Share…',
                    'Share...', 'AutoFill', 'Replace…', 'Format', 'Undo', 'Redo', 'Scan Text', 'Insert from iPhone'}
TRANSIENT_CLASSES = ('UIKBKey', 'UIKeyboard', 'EditMenu', 'UICallout', '_UIContextMenu', 'Snackbar', 'Toast')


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
    """active-density r7: the display's ACTIVITY count (display.present + 192: prepared CA updates that damaged the screen,
    drawn or not), or None: no record yet. Render on demand draws no frame for an unobserved screen, so the present count
    would stand still while the tree changes; the activity count does not."""
    try:
        a = screen_activity(s) if pinned_frames is None else DEMAND.activity(pinned_frames)
        return None if a is None else a['count']
    except Exception:   # noqa: BLE001 - no record: every check reads the tree, as before
        return None


def screen_activity(s):
    """the activity record of s's display (frostline_demand.activity), or None"""
    return DEMAND.activity(frames(s))


def search_word() -> str:
    """the word of a reader that looks for something that is there: when there was no time for all of the screen, its next read goes on
    where that one stopped (text_input.m, ax_tour_t) and is only the rest (is_rest). Whoever compares or counts, or wants to know that
    something is not there, reads without it. The number is the time, as Go's readerNumber: the reader that began last may read on."""
    return f' on={max(1, time.time_ns() // 10_000 % (1 << 31))}'


def is_rest(tree: dict[str, Any]) -> bool:
    """whether a read has only what the reader's last one had no time for"""
    return tree.get('ax_rest') in (1, True)


class TreeWait:
    """t = TreeWait(s, period); loop: nodes = t.nodes(); ...; if t.expired(deadline): ...; t.pause()
    SEARCH: for something that is there (search_word); then TOP is the last read that began at the top of the screen"""

    def __init__(self, s, period=0.25, read=None, count=None, clock=None, sleep=None, *, search: bool = False):
        self.s, self.period, self.search = s, period, search
        self.capture_deadline = None
        extra: dict[str, Any] = {'extra': search_word()} if search else {}
        self._read = read or (lambda: get_tree(s, **extra, deadline=self.capture_deadline)
                              if self.capture_deadline is not None else get_tree(s, **extra))
        self._count = count or (lambda: present_count(s))
        # canon4.37.5: looked up at call time, not bound when the class is defined, so a caller (or a test) that replaces
        # time.sleep is obeyed (#684's wait test ran forever on #681's loop: a fake clock, a real sleep)
        self._clock = clock or (lambda: time.monotonic())
        self._sleep = sleep or (lambda d: time.sleep(d))
        self.on = os.environ.get('FROSTLINE_TREE_WAIT', '1') != '0'
        self.tree, self.top, self.seen, self.at, self.run_s = None, {}, None, None, 0.0
        self.reads = self.checks = 0
        self.fresh = False

    def goes_on(self) -> bool:
        """the next read has the rest of a screen that the last one had no time for"""
        return self.search and bool((self.tree or {}).get('ax_budget_hit'))

    def _due(self, now, count):
        if self.tree is None or not self.on or count is None or self.seen is None:
            return True
        if now - self.at >= max(TREE_WAIT_FORCE_S, self.run_s):
            return True
        return (count != self.seen or self.goes_on()) and now - self.at >= self._gap()

    def _gap(self):   # the app has its main thread for itself for at least as long as the last read held it
        return max(self.run_s, min(TREE_WAIT_MAX_S, max(self.period, self.run_s / TREE_WAIT_BUDGET)))

    def read(self, force=False):
        """the tree: a new read when the display presented since the last one (or FORCE), else the last one"""
        self.checks += 1
        count = self._count() if self.on else None   # BEFORE the read: a frame presented during it is not missed
        now = self._clock()
        self.fresh = bool(force or self._due(now, count))
        if self.fresh:
            self.tree = self._read()
            self.top = self.top if is_rest(self.tree) else self.tree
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

    def pause(self, remaining=None):
        check = TREE_WAIT_CHECK_S if remaining is None else min(TREE_WAIT_CHECK_S, max(0, remaining))
        if self.on and self.seen is not None:
            self._sleep(check)
        else:
            period = max(self.period, self.run_s)
            self._sleep(period if remaining is None else min(period, max(0, remaining)))

    def stats(self):
        return {'polls': self.reads, 'checks': self.checks}


def _last_present_age(s):
    """seconds since the screen last changed (activity record, device CLOCK_MONOTONIC), or None if unknown"""
    try:
        if session_time_scale(s) != 1:
            return None   # device time runs at another rate: no cheap comparison
        off = _host_offset_ns(s)   # live frame step: after a freeze the device clock runs behind the host's
        if off is None:
            return None
        return DEMAND.last_change_age_s(frames(s), now_ns=time.clock_gettime_ns(time.CLOCK_MONOTONIC) - off)
    except Exception:   # noqa: BLE001 - no record: the settle below waits
        return None


def _ready_to_tap(s, timeout, same=None, region=None, keep=None):
    """region (lazy tap): quiet in that box alone, no animation running (guard a); keep['raw']: the last frame seen, else None"""
    if keep is not None:
        keep['raw'] = None
    age = _last_present_age(s)
    if age is not None and age >= TAP_QUIET_S and (region is None or not animation_pending(s)):   # guard a: a starved animation
        return {'waited': False}
    try:   # p-flow-tap-2: the last update was broad (a transition): the retry below
        motion = age is not None and _broad_redraw(screen_activity(s), screen_size(s))
    except Exception:   # noqa: BLE001 - no record: no motion
        motion = False
    t0, evidence = time.monotonic(), ({'keep_raw': None} if keep is not None else {})
    quiet = flow_settle(s, int(TAP_QUIET_S * 1000), timeout, evidence=evidence, **({'same': same} if region is None else {'region': region}))
    # p-flow-tap-ready (CI 47911902061, step 195): pixels quiet for 250 ms while QuartzCore still runs an animation is a
    # transition starved of frames (a pop under CPU load), not a settled screen; a tap then is dropped. As `tap --text` (Go
    # quietWait): the activity wait holds on the animation, a caret's blink (its flag stays on) passing once it is seen.
    held = region is None and quiet and 'masked' not in evidence and animation_pending(s)
    if keep is not None and quiet and not held:   # the frame before a hold is no base for the tap's first effect
        keep['raw'] = evidence.pop('keep_raw', None)
    if held:
        evidence = {}
        quiet = _flow_settle_activity(s, int(TAP_QUIET_S * 1000), max(0.0, t0 + timeout - time.monotonic()), evidence=evidence)
    out = {'waited': True, 'wait_s': round(time.monotonic() - t0, 3), 'quiet': bool(quiet),
           'last_present_s': None if age is None else round(age, 3)}
    # the screen still drew when the wait gave up: what the tap's settle then sees is not the tap's (the retry below)
    return dict(out, **({'held_for_animation': True} if held else {}), **({'anim_wait_ms': evidence['anim_wait_ms']} if 'anim_wait_ms' in evidence else {}),
                **({'moving': True} if not quiet and evidence.get('reason') == 'content-changed' else {}),
                **({'motion': True} if motion else {}))


def _broad_redraw(record, size):
    """whether an activity record's last update redrew half the screen or more (a transition or a scroll, not a control's own
    redraw). A display whose damage hook was refused reports the whole screen for every update (logged at boot)."""
    box = (record or {}).get('box')
    return bool(box) and box[2] * box[3] * 2 >= size[0] * size[1]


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
    """True/False when known, None when not. Kits before lab 4 t85 mark only AX-walk nodes; a script-driven view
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
    lab 4 t88: a label that is its own element inside a button (a script-driven button's text, which iOS folds into the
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
    size = screen_size(s)
    why = _covered(nodes, nd, occluders(nodes, size=size))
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
            why = _covered(nodes, cur, occluders(nodes, size=size)) or None
            if not why:
                return cur, nodes, round(time.time() - t0, 2)
        if time.time() >= deadline:
            raise StepFailed('%s: %s is under the %s and stayed there for %.0f s; a press at its place would go to the %s, not to it. '
                             'Dismiss the keyboard first (pressKey: Enter, or drag the content under it), or set allowOccluded: true'
                             % (cmd, flow_diagnostic(state, {x: v for x, v in sel.items() if x in ('text', 'id', 'index')}),
                                why or 'keyboard', FLOW_UNCOVER_S, why or 'keyboard'))
        tw.pause()


def flow_find(s: dict[str, Any], sel: dict[str, Any], timeout: float, top: dict[str, Any] | None = None):
    """the element of SEL and the nodes of the look that has it, or None and the last look from the top. At the end of TIMEOUT it still reads the
    rest of a screen that one look had no time for (Go's search). TOP gets the last look from the top: to compare, and never a rest"""
    deadline = time.time() + timeout * session_time_scale(s)   # lab 5 r5: flow timeouts are app time, like every other wait
    tw, late = TreeWait(s, 0.3, search='index' not in sel), False   # lab 5 r5
    while True:
        try:
            tree = tw.read(True) if late else tw.last() if time.time() >= deadline else tw.read()
        except Fail:
            if not late:
                raise
            return None, tw.top.get('nodes', [])   # the look from the top is the answer
        nodes = tree.get('nodes', [])
        if top is not None:
            top.update(nodes=tw.top.get('nodes', []))
        m = flow_matches(nodes, sel)
        if m and 'index' not in sel:   # lab 2 t115: a hittable match first (stable: the selector's own order otherwise)
            hit_annotate(s, nodes, m[:8])
            m = sorted(m, key=lambda nd: nd.get('hit') is False)
        hits = _enabled_hits(s, m, sel, nodes)
        if hits:
            k = int(sel.get('index', 0))
            if 0 <= k < len(hits) or -len(hits) <= k < 0 and not H.unread(tree):   # the last one may be in a part that was not read
                return hits[k], nodes
        if time.time() >= deadline:
            if not tw.goes_on() or late and not is_rest(tree) or time.time() >= deadline + FLOW_REST_S:
                return None, tw.top.get('nodes', [])
            late = True
            time.sleep(tw.run_s)
            continue
        tw.pause()


def flow_pass(s: dict[str, Any], sel: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """the matches of SEL in one pass over the whole screen, in as many looks as that takes (for up to FLOW_REST_S), and what was not read"""
    tw, end = TreeWait(s, 0.3, search='index' not in sel), time.time() + FLOW_REST_S
    tree, first = tw.read(), True
    while True:
        hits = flow_matches(tree.get('nodes', []), sel)
        if hits or not tw.goes_on() or not first and not is_rest(tree) or time.time() >= end:
            return hits, H.unread(dict(tree, ax_rest=0))
        time.sleep(tw.run_s)
        tree, first = tw.read(True), False


def describe(nd):
    return {'label': nd.get('label') or nd.get('text'), 'id': nd.get('id'), 'cls': nd.get('cls'), 'c': nd.get('c'), 'f': nd.get('f')}


def flow_wait_detail(s, sel, trace):
    """p-flow-tap-2 (a CI flow's step 15.1): a failed visibility wait's evidence from one full hit read: each node the selector names,
    counted or why not, what a touch at its centre reaches, the named views it is in, its layer [class, position, of] in the window."""
    try:   # as the wait (flow_visible_hits): the cover and grouping rules apply only when a match gets no touch
        snap = get_tree(s, True, ' hit', deadline=time.monotonic() + 5).get('nodes', [])
        by_i, strict = {n.get('i'): n for n in snap}, flow_matches(snap, sel)
        covered = _covered_ids(snap) if flow_ax_tree_on() and any(h.get('hit') is False for h in strict) else set()
        hits = _enabled_hits(s, _grouping_dropped([h for h in strict if h.get('i') not in covered], snap) if covered else strict, sel, snap)
        counted = {h.get('i') for h in (hits[int(sel['index']):int(sel['index']) + 1] if 'index' in sel else hits)}
        loose = [by_i[m['i']] for m in flow_matches([dict(n, vis=True, c=n.get('c') or [0, 0]) for n in snap],
                                                    {k: v for k, v in sel.items() if k not in ('index', 'enabled')})]
        rows = []
        for nd in sorted(loose, key=lambda n: n.get('i') not in counted)[:6]:
            i, up, inside = nd.get('i'), by_i.get(nd.get('p')), []
            why = ('counted' if i in counted else 'vis false: hidden, alpha 0 or outside its clip' if not nd.get('vis') or not nd.get('c') else
                   'covered by a dimmed modal presentation' if i in covered else 'grouped into a labelled button, disabled, a relation or index')
            row = dict(describe(nd), i=i, why=why, hit_by=describe(by_i[nd['hit_by']]) if nd.get('hit') is False and nd.get('hit_by') in by_i
                       else nd.get('hit_by_cls'), **{k: nd[k] for k in ('vis', 'hit') if k in nd})
            while up is not None and (top := by_i.get(up.get('p'))) is not None and top.get('i', -1) < up.get('i', -1):   # parents first
                inside += [describe(up)] if (up.get('id') or up.get('label')) and len(inside) < 4 else []
                if top.get('p', -1) == -1 and str(top.get('cls', '')).endswith('Window'):
                    kids = sorted(n.get('i', 0) for n in snap if n.get('p') == top.get('i'))
                    row['layer'] = [up.get('cls'), kids.index(up.get('i')) + 1, len(kids)]
                up = top
            rows.append(dict(row, inside=inside))
        return dict(reads=trace['reads'], timeline=trace['changes'], named=len(loose), counted=len(counted), nodes=rows)
    except Exception as e:   # noqa: BLE001 - evidence only: the step's own error stands
        return {'error': str(getattr(e, 'message', e))[:200], 'reads': trace['reads'], 'timeline': trace['changes']}


def flow_app_end(s: dict, error: str) -> str:
    """density-5 (REPRO cv-openlink-exit): a step that failed after the app ended names how it ended, its abort's reason first (the
    scrubbed, bounded line autopsy reads too), not a bare timeout or "process exited" that sends the caller to autopsy for it."""
    import frostline_runs as FRU
    try:
        gone = FRU.app_gone(s, scrub=app_exit_scrubber(s)) if s else None
    except Exception:   # noqa: BLE001 - evidence only: the step's own error stands
        return error
    if not gone or gone.get('why') != 'app-exited':
        return error
    reason = (gone.get('app_exit') or {}).get('abort_reason')
    if reason:
        return error if reason in error else '%s (the app (pid %s) exited; %s)' % (error, gone.get('pid'), FRU.aborted_text(reason))
    said = gone.get('killed_by') and 'render watchdog' in error or 'is not running' in error or 'exited while the session' in error
    return error if said else '%s (%s)' % (error, gone['what'])


LAUNCH_LOGS = {'native': ('app_run', 'stderr.log'), 'stdout': ('app_run', 'stdout.log'), 'js': ('frames', 'frostline-js-console.log')}
def flow_launch_evidence(s: dict, mark: dict, failed: dict, secrets: list) -> dict[str, Any] | None:
    """p-launch-log (CI 12-08..10: launch.yaml 1.2 failed after a relaunch, no observer answer or a splash, nothing said why): a step started within 180 s of the
    last launchApp, or failing with the app gone or its observer idle, keeps whether the app lives (or how it ended), the observer's state and, scrubbed, the last 200 lines
    (64 KiB) since that launch of the app's stderr (NSLog; no syslog runs), stdout and JS console. With launch secrets (only the runner holds them) the logs are withheld."""
    import frostline_runs as FRU
    try:
        pid, since, fr, n = app_pid(s), round(time.monotonic() - mark['t'], 1), frames(s), counter_get(s, 'text') - 1
        gone = {} if pid else {k: v for k, v in ((FRU.app_gone(s) or {}).get('app_exit') or {}).items() if k in ('pid', 'exit_status', 'exit_signal', 'killed_by') and v is not None}
        sent = [p.lstat().st_mtime for p in (fr / f'frostline-text-cmd-{n}.txt', fr / f'frostline-text-cmd-{n}.taken') if p.exists()]
        st = text_cmd_stall(fr, n, time.time() - sent[0], round(time.time() - sent[0], 1)) if sent and not (fr / f'frostline-text-result-{n}.json').exists() else {'state': 'answered' if n > 0 else 'no command sent'}
        out = {'since_launch_s': since, 'app': dict(gone, alive=bool(pid), **({'pid': pid} if pid else {})), 'observer': {'last_command': n, **{k: st[k] for k in ('state', 'why', 'queued_ms') if k in st}}}
        if failed['cmd'] != 'launchApp' and since - failed.get('ms', 0) / 1000 > 180 and pid and st['state'] != 'no-pickup':
            return None
        if (s.get('secrets') or {}).get('env') or (s.get('secrets') or {}).get('args'):
            return dict(out, logs_withheld='the device was started with --secret-env or --secret-arg, whose values this flow cannot see to scrub')
        out['logs'], scrub = {}, app_exit_scrubber(s)
        for src, (key, name) in LAUNCH_LOGS.items():
            try:   # the folder is the host's (text_cmd writes there by path), the name the guest's: no link; a FIFO reads as empty
                fd = os.open(f'{s[key]}/{name}', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                try:   # another file (a relaunch's new frames/, a rotation) or a shorter one is new: from its start
                    size, was = (i.st_size if stat.S_ISREG((i := os.fstat(fd)).st_mode) else 0), mark['sizes'].get(f'{s[key]}/{name}') or (0, 0, 0)
                    base = was[2] if tuple(was[:2]) == (i.st_dev, i.st_ino) and was[2] <= size else 0
                    raw = os.pread(fd, size - start, start) if (start := max(base, size - (64 << 10))) < size else b''
                finally:
                    os.close(fd)
                lines = re.sub('[\x80-\x9f\u202a-\u202e\u2066-\u2069]', lambda c: f'\\u{ord(c[0]):04x}', MAE.redact_values(scrub(raw).decode('utf-8', 'replace'), secrets)).splitlines()   # C1 and bidi controls escaped (SEC-2514); whole lines; one cut line: its end
                out['logs'][src] = (lines[0 if start == base else 1:] or ['…' + x[-4096:] for x in lines])[-200:]
            except (OSError, KeyError, TypeError) as e:   # a log this app has not written is left out
                out['logs'].update({} if isinstance(e, (FileNotFoundError, KeyError, TypeError)) else {src: [f'(not read: {getattr(e, "strerror", e)})']})
        return out
    except Exception as e:   # noqa: BLE001 - evidence only: the step's own error stands
        return {'error': str(getattr(e, 'message', e))[:200]}


# Same v1 wire contract as frostline_record/view; no recorder lifecycle dependency.
_FLOW_PRESENT = struct.Struct('<IIQQQddIIII')


def _flow_read_file(path, limit, *, guest=False):
    import stat

    import frostline_runs as FRU  # GUEST: a frames file, the app's: no link (nor a swapped frames/), no FIFO
    # Validate the opened object, not a path checked before a possible swap.
    # NONBLOCK prevents FIFO open from waiting before fstat can reject it.
    fd = FRU.open_guest_file(path) if guest else os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    if fd is None:
        raise OSError('%s is missing or refused' % path.name)
    try:
        identity = os.fstat(fd)
        if not stat.S_ISREG(identity.st_mode):
            raise OSError('capture source is not a regular file')
        data = os.read(fd, limit)
        if len(data) < limit:
            buf = bytearray(data)
            while len(buf) < limit:
                block = os.read(fd, limit - len(buf))
                if not block:
                    break
                buf.extend(block)
            data = bytes(buf)
    finally:
        os.close(fd)
    current = path.lstat()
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
    fresh = DEMAND.fresh_frame(fr, _FRAME_WAIT_S)   # r7: a pixel reader; DisplayHost draws the current tree once before it is read
    if not fresh['served']:   # the request went unanswered: whatever is in display.rgba may be an old tree
        return None, dict(meta, quality='render-unanswered', render=fresh)
    for attempt in range(3):
        meta['attempts'] = attempt + 1
        try:
            before, hi = _flow_read_file(fr / 'display.present', _FLOW_PRESENT.size, guest=True)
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
            raw, fi = _flow_read_file(fr / 'display.rgba', fb + 1, guest=True)
            after, hj = _flow_read_file(fr / 'display.present', _FLOW_PRESENT.size, guest=True)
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
# "no pixel changed" wait never settles while a text field has focus (a script-driven app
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


# flow-speed r1 (MEASURED on a lab, 4.37.12, Settings flow under a step profiler: the post-tap settle was 0.72-2.11 s of each
# 0.97-2.24 s tapOn, and waitForAnimationToEnd took 1.0-1.44 s right after a tap that had already settled):
# r2 (review of #1199, then MEASURED on g1: a tree-confirmed 250 ms tap settle cut tapOn 2.09 -> 1.91 s but the next
# waitForAnimationToEnd grew 1.03 -> 1.49 s, the tap ended between animation phases): the tap settle is the old 500 ms again.
#  - quiet_floor: the quiet that already passed counts. The window starts at the display's last present (its present record),
#    never before quiet_floor. r2: the floor is the end of the HID input of the PREVIOUS STEP of this flow, only when that step
#    was a tap whose own settle then watched every frame and settled, in the same app generation (state['_settle_floor']); any other step in between (observer inputText,
#    a relaunch, an assertion) clears it, and without it the wait samples fresh as before.


def _ui_generation(s):
    """the app generation a settle floor belongs to: the frames directory and the app pid it names (no process checks)"""
    try:
        import frostline_runs as FRU
        pid = FRU.read_guest_file(Path(s['frames']) / 'client-pid.txt', 64).decode('utf-8', 'replace').strip()
        return (str(s['frames']), pid) if pid else None   # no receipt (missing, refused): no generation, no floor reused
    except (OSError, KeyError, TypeError):
        return None


# lazy tap (perf-blitz 12-13): a flow tapOn answers at its first visible effect, its settle left pending; the next tapOn waits
# only on its target's box, other steps and the flow end pay the settle first. FROSTLINE_FLOW_LAZY_TAP=0: the old tap. Guards:
# (a) the box wait also waits out a running animation and needs the target's frame in two reads; (b) asserts answer twice; (c) below.
FLOW_LAZY_EXEMPT = frozenset(('tapOn', 'assertVisible', 'assertNotVisible', 'extendedWaitUntil'))
FLOW_TARGET_PAD = 8   # points around the next target's frame that its ready wait watches
FLOW_TAP_SETTLE_S = 3.0   # a tap settle's limit (flow_settle's default), counted from the tap
FLOW_FAILURE_SETTLE_S = 1.0   # guard c: the most a failed flow waits for a still screen before its failure screenshot


def _failure_frame(s: "LegacySession", state: "dict[str, Any]", failure: "dict[str, Any]") -> "bytes | None":
    """the failure screenshot; guard c: with lazy taps on, after FLOW_TAP_QUIET_MS of quiet, at most FLOW_FAILURE_SETTLE_S"""
    settled, t0 = None, time.monotonic()
    if flow_lazy_tap_on(state):
        try:
            settled = {'quiet': bool(flow_settle(s, FLOW_TAP_QUIET_MS, FLOW_FAILURE_SETTLE_S, evidence={}, same=_pixel_seed(s, state)))}
        except Exception:   # noqa: BLE001 - no settle (a session without frames): the picture is still taken
            settled = {'quiet': False}
        settled['ms'] = round((time.monotonic() - t0) * 1000)
    raw = frame_bytes(s)
    if raw and settled:   # no picture, no key (a failure's next reads which keys it has)
        failure['screenshot_settled'] = settled
    return raw


def _pixel_seed(s, state):
    """the content the last settle left (sha, since), in this app generation only"""
    pf = state.get('_pixel_floor') or (None, None, None)
    return pf[1:] if pf[0] is not None and pf[1] and pf[2] is not None and pf[0] == _ui_generation(s) else None


def flow_lazy_tap_on(state):
    return (os.environ.get('FROSTLINE_FLOW_LAZY_TAP', '1') != '0' and not state.get('strict') and not state.get('observe')
            and not flow_settle_legacy(state))


def _target_region(s, nd):
    """the target's frame padded by FLOW_TARGET_PAD, clipped to the content; None when rotated, unknown, thin or half the content"""
    f = nd.get('f') if isinstance(nd, dict) else None
    if not f or len(f) < 4 or scene_orientation(s) != 1:
        return None
    sw, sh = screen_size(s)
    x0, y0 = max(0, int(math.floor(f[0] - FLOW_TARGET_PAD))), max(STATUS_ROWS, int(math.floor(f[1] - FLOW_TARGET_PAD)))
    x1, y1 = min(sw, int(math.ceil(f[0] + f[2] + FLOW_TARGET_PAD))), min(sh, int(math.ceil(f[1] + f[3] + FLOW_TARGET_PAD)))
    if x1 - x0 < 4 or y1 - y0 < 4 or (x1 - x0) * (y1 - y0) * 2 >= sw * (sh - STATUS_ROWS):
        return None
    return (x0, y0, x1, y1)


def _frame_moved(a, b):
    fa, fb = (a or {}).get('f'), (b or {}).get('f')
    return not fa or not fb or len(fa) < 4 or len(fb) < 4 or any(abs(float(p) - float(q)) > 1.0 for p, q in zip(fa[:4], fb[:4]))


def _pay_pending_settle(s, state):
    """finish a pending lazy tap settle within that tap's limit, seeded by its first effect's content; None when none pending"""
    p = state.pop('_pending_settle', None)
    if p is None or s is None:
        return None
    (gen, sent, sha, since), t0, now_gen, evidence = p, time.monotonic(), _ui_generation(s), {}
    if gen is not None and gen != now_gen:
        return {'paid_ms': 0, 'skipped': 'another app generation'}
    left, same = sent + FLOW_TAP_SETTLE_S - t0, ((sha, since) if gen is not None and sha and since is not None else None)
    ok = left > 0 and flow_settle(s, FLOW_TAP_QUIET_MS, left, evidence=evidence, same=same)
    counts = evidence.get('counts')
    if ok and counts and not any(counts.get(kind) for kind in ('missing', 'torn', 'restart')):
        state['_pixel_floor'] = (now_gen, evidence.get('last_sha'), evidence.get('quiet_since'))
    return {'paid_ms': round((time.monotonic() - t0) * 1000), 'quiet': bool(ok)}


def _settle_after_flow_tap(s, state, effect=None):
    """effect (lazy tap): {'base', 'region'}; return at the first effect (effect['s']), the settle pending; none: the full settle"""
    state.pop('_pending_settle', None)
    sent = time.monotonic()
    evidence = {}
    lazy = effect is not None and not flow_settle_legacy(state)
    if flow_settle(s, evidence=evidence) if flow_settle_legacy(state) else flow_settle(
            s, FLOW_TAP_QUIET_MS, evidence=evidence, min_s=FLOW_FIRST_CHANGE_S, **({'first_effect': effect} if lazy else {})):
        if lazy and evidence.get('reason') == 'first-effect' and 's' in effect:
            state.pop('_pixel_floor', None)   # the screen is moving: the content the last settle left proves nothing now
            state['_pending_settle'] = (_ui_generation(s), sent, evidence.get('last_sha'), evidence.get('quiet_since'))
            return True
        counts = evidence.get('counts')
        if counts and not any(counts.get(kind) for kind in ('missing', 'torn', 'restart')):
            state['_settle_floor'] = (_ui_generation(s), sent)
            state['_pixel_floor'] = (_ui_generation(s), evidence.get('last_sha'), evidence.get('quiet_since'))
        return True
    return False


class FlowClock(Protocol):
    """what a flow settle needs of a clock: the time module, or a test's fake"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float, /) -> object: ...

    def time(self) -> float: ...


_FLOW_FRAME_GIVE_UP = 2   # unanswered frame requests in a row (<= 0.5 s each) before a flow settle falls back to the activity record


def _settle_flow_frame(s: "LegacySession") -> "tuple[bytes | None, dict[str, Any]]":
    """flow_frame for a flow settle: one requested frame, waiting at most SETTLE_FRAME_TIMEOUT_S for it"""
    global _FRAME_WAIT_S
    _FRAME_WAIT_S = SETTLE_FRAME_TIMEOUT_S
    try:
        return flow_frame(s)
    finally:
        _FRAME_WAIT_S = None


def flow_settle(s: "LegacySession", ms: int = 500, timeout: float = 3.0, *, evidence: "dict[str, Any] | None" = None,
                trace: bool = False, clock: "FlowClock | None" = None,
                frame: "collections.abc.Callable[[LegacySession], tuple[bytes | None, dict[str, Any]]] | None" = None,
                read: "collections.abc.Callable[[], dict[str, Any] | None] | None" = None,
                quiet_floor: "float | None" = None, min_s: float = 0.0, same: "tuple[str, float] | None" = None,
                region: "tuple[int, int, int, int] | None" = None, first_effect: "dict[str, Any] | None" = None) -> bool:
    """True once the screen was quiet for `ms` (with min_s: after its first change, or min_s with none); a timeout is nonfatal (False).
    same: (content sha, instant) of a screen proven quiet since then; a first frame with that content counts that quiet (pixels only).
    region, first_effect: the lazy flow tap (pixels only; see _flow_settle_pixels).

    active-density r7: the same mechanism as a tap's settle. The wait samples frames (one requested frame per poll, at most
    2 * SETTLE_PIXEL_HZ a second, so nothing is drawn before it, between polls or after it) and applies the caret/loop mask to them
    (_flow_settle_pixels); a frame sampler the caller injects (`frame`) is used as it is. When DisplayHost does not answer
    (_FLOW_FRAME_GIVE_UP in a row), or FROSTLINE_SETTLE_PIXELS=0, or a `read` of the activity record or a `clock` is injected, it is the
    signal-only wait on the activity record (_flow_settle_activity), which also holds while QuartzCore reports an animation."""
    real_clock = clock is None   # a clock the caller injects is a test's: its settle never samples frames of a real device
    clock = time if clock is None else clock
    if frame is not None:
        return bool(_flow_settle_pixels(s, ms, timeout, evidence=evidence, trace=trace, clock=clock, frame=frame, quiet_floor=quiet_floor, min_s=min_s, same=same,
                                        region=region, first_effect=first_effect))
    if read is None and real_clock and settle_pixels_on():
        start = clock.monotonic()
        got = _flow_settle_pixels(s, ms, timeout, evidence=evidence, trace=trace, clock=clock, frame=_settle_flow_frame,
                                  quiet_floor=quiet_floor, poll_s=1.0 / SETTLE_PIXEL_HZ, give_up_after=_FLOW_FRAME_GIVE_UP, min_s=min_s, same=same,
                                  region=region, first_effect=first_effect)
        if got is not None:
            return got
        timeout = max(0.0, timeout - (clock.monotonic() - start))
        quiet_floor = None   # the pixel wait found no frame: the quiet that was seeded for it proves nothing here
    return _flow_settle_activity(s, ms, timeout, evidence=evidence, trace=trace, clock=clock, read=read, quiet_floor=quiet_floor, min_s=min_s)


def _flow_settle_activity(s: "LegacySession", ms: int = 500, timeout: float = 3.0, *, evidence: "dict[str, Any] | None" = None,
                          trace: bool = False, clock: "FlowClock | None" = None,
                          read: "collections.abc.Callable[[], dict[str, Any] | None] | None" = None,
                          quiet_floor: "float | None" = None, min_s: float = 0.0) -> bool:
    """True once the screen did not change for `ms` (activity record: no prepared CA update damaged the content below the
    status rows, a text caret's blink aside); a timeout is nonfatal (False).

    active-density r7: a signal-only wait. It never reads pixels (DisplayHost draws none while nobody consumes them).
    quiet_floor (time.monotonic instant): the quiet that already passed counts, from the later of quiet_floor and the
    screen's last change. Evidence is filled in place (trace adds at most 128 records)."""
    clock = time if clock is None else clock
    read = read or (lambda: screen_activity(s))
    start = clock.monotonic()
    deadline, floor = start + timeout, None
    off = _host_offset_ns(s) if quiet_floor is not None and session_time_scale(s) == 1 else None   # live frame step
    if off is not None and quiet_floor is not None:
        a = read()
        last = ((a['ns'] + off) / 1e9) if a and a.get('ns') else None
        floor = None if a is None else max(quiet_floor, last) if last is not None else quiet_floor
        if floor is not None and floor > start:   # a seed is never in the future
            floor = None
    w = DEMAND.ActivityWatch(read, size=screen_size(s) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H),
                             status_rows=STATUS_ROWS, floor=floor)
    w.spinners = False   # Maestro's waitForAnimationToEnd: only a caret blink is masked; a spinner is still an animation
    records, best, settled, dropped, last_change = [], 0.0, False, 0, None
    pending_at = None   # the last instant QuartzCore reported a running animation (frames/animation-pending)
    while True:
        changes = w.changes
        w.feed(clock.monotonic())
        now = clock.monotonic()   # a check that ends past the deadline proves nothing
        if animation_pending(s):
            pending_at = now
        if w.changes != changes:
            last_change = now - start
        quiet = w.quiet_s(now)
        best = max(best, quiet)
        if trace:
            if len(records) < 128:
                records.append(dict(elapsed=round(now - start, 4), count=w.last, quiet_ms=round(quiet * 1000, 3),
                                    changes=w.changes, loops=w.loops, missing=w.missing, restarts=w.restarts))
            else:
                dropped += 1
        # a running animation that sent the host no updates is not a still screen (r8: a spinner read as settled in 0.7 s); only
        # a loop proven from its updates (a caret's blink) lets the wait end while QuartzCore still reports one
        running = pending_at is not None and w.loop is None and now - pending_at < ms / 1000.0
        settled = quiet >= ms / 1000.0 and now <= deadline and not running and (not min_s or w.changes > 0 or now - start >= min_s)
        if settled or now >= deadline:
            break
        clock.sleep(max(0, min(.05, deadline - now, max(ms / 1000.0 - quiet, min_s - (now - start) if min_s and not w.changes else 0, 0) or .05)))
    # a missing, torn or restarted record is a gap in the signal: never "quiet", and named as such
    reason = ('quiet' if settled else 'capture-unavailable' if w.missing or w.restarts
              else 'content-changed' if w.changes else 'animation-running' if pending_at is not None and w.loop is None else 'deadline')
    if evidence is not None:
        evidence.update(reason=reason, achieved_quiet_ms=round(best * 1000, 3), final_quiet_ms=round(quiet * 1000, 3),
                        last_change_elapsed=last_change, elapsed=clock.monotonic() - start,
                        counts=dict(checks=w.records, changes=w.changes, loops=w.loops, missing=w.missing,
                                    restart=w.restarts), signal='activity',
                        region=[0, STATUS_ROWS] + list(screen_size(s) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H)),
                        quiet_ms=ms, timeout_ms=timeout * 1000)
        if floor is not None:
            evidence['quiet_seeded_s'] = round(start - floor, 3)
        if w.loop is not None:
            evidence['masked'] = dict(bounds=list(w.loop), changes=w.loops,
                                      why='thin blinking region (text caret)' if w._blink else 'small region that keeps repeating (spinner)')
        if trace:
            evidence['trace'] = dict(records=records, truncated=bool(dropped), dropped=dropped, max_records=128)
    return settled


def _region_sha(raw: bytes, sw: int, region: "tuple[int, int, int, int] | None") -> str:
    """the content sha of one box of a raw RGBA frame (display points), else of the content below the status rows"""
    if region is None:
        return hashlib.sha256(raw[STATUS_ROWS * sw * 4:]).hexdigest()
    x0, y0, x1, y1 = region
    row = sw * 4
    return hashlib.sha256(b''.join(raw[y * row + x0 * 4:y * row + x1 * 4] for y in range(y0, y1))).hexdigest()


def _flow_settle_pixels(s: "LegacySession", ms: int = 500, timeout: float = 3.0, *, evidence: "dict[str, Any] | None" = None,
                        trace: bool = False, clock: "FlowClock | None" = None,
                        frame: "collections.abc.Callable[[LegacySession], tuple[bytes | None, dict[str, Any]]] | None" = None,
                        quiet_floor: "float | None" = None, poll_s: float = .05, give_up_after: "int | None" = None, min_s: float = 0.0,
                        same: "tuple[str, float] | None" = None, region: "tuple[int, int, int, int] | None" = None,
                        first_effect: "dict[str, Any] | None" = None) -> "bool | None":
    """Return a bool for sampled raw-RGBA quiet; timeout remains nonfatal.

    Lazy flow tap: region (x0, y0, x1, y1 points) is the quiet of that box alone (no whole-screen seed). first_effect {'base',
    'region'}: True (reason 'first-effect', first_effect['s']) at the first sample that differs from the base, a blink aside.
    An evidence key 'keep_raw' gets the last valid raw frame (the caller pops it).

    Clock and sampler overrides are local to this call. The cache-build
    watchdog also uses the module clock, so replacing it in tests can advance
    the detector's deadline from another thread.
    Optional evidence is filled in-place. Diagnostics retain no raw frames and
    cap at 128 records and 8 MiB serialized, including the final summary.

    active-density r7: the default sampler requests one frame per poll (flow_frame asks DisplayHost), so the frames are the
    current tree and nothing is drawn between polls. poll_s is the pause after a sample; give_up_after: that many unanswered
    frames in a row return None (the caller falls back to the activity record) instead of waiting out the timeout.
    """
    clock = time if clock is None else clock
    sample = flow_frame if frame is None else frame
    start = clock.monotonic()
    deadline = start + timeout
    last = since = previous = prior_source = last_change = pending_at = None
    best = quiet = 0.0
    counts = dict(valid=0, missing=0, torn=0, restart=0, changes=0)
    records, trace_bytes, dropped, settled = [], 0, 0, False
    meta = {'quality': 'unavailable', 'source': None, 'producer_health': 'unknown'}
    use_mask = os.environ.get('FROSTLINE_PIXEL_QUIET_MASK', '1') != '0'
    seed_off = _host_offset_ns(s) if quiet_floor is not None else None   # live frame step: present times onto the host clock
    sw, sh = screen_size(s) if 'screen_size' in globals() else (SCREEN_W, SCREEN_H)
    fb, row_bytes = sw * sh * 4, sw * 4
    mask, masked, prev_raw, seeded, unanswered = None, 0, None, None, 0
    if region is not None:
        quiet_floor = same = None   # whole-screen seeds say nothing of one box
    eff_box, eff_raw = (first_effect.get('region'), first_effect.get('base')) if first_effect is not None else (None, None)
    eff_raw = eff_raw if eff_raw is not None and len(eff_raw) == fb else None
    eff_base, effect_at = (_region_sha(eff_raw, sw, eff_box) if eff_raw is not None else None), None
    # guard a: a box wait honours the animation flag; a caret keeps it on, so a blink proven anywhere (wmask) lets the wait end only
    # once the rest of the screen was quiet `ms` too (other_at: its last other change). held_at: when the box alone was ready.
    wmask = whole_last = other_at = held_at = None
    while clock.monotonic() < deadline:
        begin, wall_begin = clock.monotonic(), (clock.time() if trace else None)
        raw, meta = sample(s)
        now = clock.monotonic()
        pending_at = now if animation_pending(s) else pending_at   # REV-2518: QuartzCore's running animation is motion, as in Go's settle
        torn_attempts = meta.get('torn_attempts', 0)
        if torn_attempts:
            quiet_floor = None
            counts['torn'] += torn_attempts
            last = since = previous = None
        valid = raw is not None and len(raw) == fb and meta['quality'] == 'valid'
        restarted, cur, change = False, None, None
        if valid:
            unanswered = 0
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
            cur = (_region_sha(raw, sw, region) if region is not None else
                   content_sha(raw, w=sw) if 'content_sha' in globals() else hashlib.sha256(raw[STATUS_ROWS * row_bytes:]).hexdigest())
            if region is not None:   # guard a: a change anywhere is a blink or other motion
                whole = _region_sha(raw, sw, None)
                changed = whole_last is not None and whole != whole_last
                wbox = _blink_box(wmask, _flow_change_bounds(prev_raw, raw, size=(sw, sh))) if changed and use_mask and prev_raw is not None else None
                wmask, other_at, whole_last = wbox or wmask, (now if changed and wbox is None else other_at), whole
            if first_effect is not None:   # the tap's first visible effect against the pre-tap frame
                eff = _region_sha(raw, sw, eff_box)
                if eff_base is None:
                    eff_base, eff_raw = eff, raw
                elif eff != eff_base and _blink_box(None, _flow_change_bounds(eff_raw, raw, size=(sw, sh))) is None:
                    effect_at = now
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
                    if last is None and quiet_floor is not None and seed_off is not None and not counts['changes'] and seeded is None:
                        # flow-speed r1: the first frame of this settle has been on screen since its present (device clock =
                        # CLOCK_MONOTONIC at time scale 1), but the window never opens before quiet_floor
                        present_ns = meta.get('present_ns')
                        try:
                            shown = (float(present_ns) + seed_off) / 1e9 if present_ns is not None else None
                        except (TypeError, ValueError):
                            shown = None
                        if shown is not None and shown <= now:
                            since = seeded = min(now, max(quiet_floor, shown))
                    if last is None and same and cur == same[0] and not counts['changes']:   # tapsplit 12-13: the content a settle left
                        since = seeded = min(now, same[1])   # is still on screen (presents with no change do not end its quiet)
            prev_raw = raw
            quiet = now - since
            best = max(best, quiet)
            if trace and len(records) < 128:
                change = _flow_change(previous, raw)
            last = cur
            previous = raw if trace else None
            settled = (quiet >= ms / 1000.0 and now <= deadline and (not min_s or counts['changes'] > 0 or now - start >= min_s)
                       and (pending_at is None or now - pending_at >= ms / 1000.0 or   # a proven blink may end it, as in the activity path
                            (mask is not None if region is None else wmask is not None and (other_at is None or now - other_at >= ms / 1000.0))))
            if region is not None and held_at is None and not settled and quiet >= ms / 1000.0 and now <= deadline:
                held_at = now   # the box was quiet; QuartzCore's running animation holds the tap
            settled = settled or effect_at is not None
        else:
            unanswered = unanswered + 1 if meta.get('quality') in ('render-unanswered', 'metadata-unavailable', 'missing', 'unavailable') else 0
            if give_up_after and unanswered >= give_up_after:
                return None
            quiet_floor = None
            if meta['quality'] != 'torn' or not torn_attempts:
                counts['torn' if meta['quality'] == 'torn' else 'missing'] += 1
            last = since = previous = prev_raw = None
            quiet = 0.0
        if trace:
            if len(records) < 128:
                rgb = None
                if valid:
                    content = raw[STATUS_ROWS * row_bytes:]
                    rgb = hashlib.sha256(content[0::4] + content[1::4] + content[2::4]).hexdigest()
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
        # perf r1: an open quiet window's next frame is asked for to land at its end (less this read's time), never sooner than
        # poll_s / 2 after this one (<= 2 / poll_s frames a second) nor later than poll_s
        left = max(ms / 1000.0 - quiet, min_s - (now - start) if min_s and not counts['changes'] else 0.0, ms / 1000.0 -
                   (now - pending_at) if pending_at is not None and mask is None else 0.0) - (now - begin) if since is not None else poll_s
        clock.sleep(max(0, min(poll_s, max(left, poll_s / 2), deadline - clock.monotonic())))
    reason = ('first-effect' if effect_at is not None else 'quiet' if settled else 'capture-unavailable' if counts['missing'] or counts['torn'] or counts['restart']
              else 'content-changed' if counts['changes'] else 'deadline')
    if first_effect is not None and effect_at is not None:
        first_effect['s'] = effect_at - start
    if evidence is not None:
        evidence.update(reason=reason, achieved_quiet_ms=round(best*1000, 3),
                        final_quiet_ms=round(quiet*1000, 3), last_change_elapsed=last_change, last_sha=last, quiet_since=since,
                        elapsed=clock.monotonic()-start, counts=counts,
                        region=list(region) if region is not None else [0, STATUS_ROWS, sw, sh], source=meta,
                        quiet_ms=ms, timeout_ms=timeout*1000)
        if 'keep_raw' in evidence:
            evidence['keep_raw'] = prev_raw
        if held_at is not None:
            evidence['anim_wait_ms'] = round((clock.monotonic() - held_at) * 1000)
        if wmask is not None:
            evidence['masked_outside'] = list(wmask)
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


# hid-typing: steps that cannot move focus or change the screen; every other step forgets the field a secret went into
FOCUS_KEEPING_STEPS = frozenset(('inputText', 'eraseText', 'assertVisible', 'assertNotVisible', 'assertTrue', 'assertPixel',
                                 'extendedWaitUntil', 'waitForAnimationToEnd', 'takeScreenshot', 'copyTextFrom'))


def flow_step(s, st, out_dir, state):
    """one step; with `flow --strict` (lab 5 r7) an input step after which the screen's pixels are the same fails as
    no-effect instead of passing: the tap that landed on nothing stops the flow at its own row, not three steps later"""
    paid = (_pay_pending_settle(s or state.get('session'), state)   # lazy tap: other steps act on a settled screen
            if state.get('_pending_settle') and st['cmd'] not in FLOW_LAZY_EXEMPT else None)
    out = _flow_step_strict(s, st, out_dir, state)
    if paid and isinstance(out, dict):
        out['paid_settle'] = paid
    return out


def _flow_step_strict(s, st, out_dir, state):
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
    import frostline_type_ack as ACK

    cmd, arg = st['cmd'], st['arg']
    if cmd not in FOCUS_KEEPING_STEPS:
        TS.LAST_FIELD[0] = None   # hid-typing: the field a secret went into is remembered only until focus or screen may move
    if cmd != 'waitForAnimationToEnd':   # flow-speed r2: a settle floor belongs to the step right before the wait only
        state.pop('_settle_floor', None)
    if state.get('launch_failed'):
        raise StepFailed('launchApp failed; no further actions are allowed')
    if cmd in ('launchApp', 'stopApp', 'openLink'):
        state.pop('_field_cls', None)   # flow-speed r2: the pace hint belongs to the screen it was tapped on
    if cmd in ('launchApp', 'stopApp') and 'flow_app_id' in state and st.get('flow_app_id') != state['flow_app_id']:
        raise StepFailed('nested flow appId conflicts with the selected flow')
    a = arg if isinstance(arg, dict) else {}
    if cmd == 'launchApp':
        was_background = state.pop('background', False)   # a cold launch or a relaunch is in the foreground
        cur = read_session()
        if not cur or cur.get('state') in ('ended', 'failed') or _free_standby(cur) or not supervisor_alive(cur):   # a free standby: nobody's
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
            if state.get('launch_status_bar_time') is not None:
                argv += ['--status-bar-time', state['launch_status_bar_time']]
            if a.get('clearState'):
                argv.append('--clear-state')
            state['launch_failed'] = True
            up_args = parser().parse_args(argv)
            up_args._was = cur or None   # the device that ended: whose localhost it had is its word, not its app's last launch's
            res = _launch_up(up_args)
            if not res.get('ok', False):
                raise StepFailed('launchApp: ' + flow_diagnostic(state, res.get('error') or 'launch failed'))
            state['session'] = live_session()
            state['launch_failed'] = False
            _prepared('refill', state, a)
            return {'started': res.get('session'), 'up_s': res.get('up_s')}
        selected = state.get('launch_selection')
        if selected:
            app = cur.get('app') or {}
            default = fixture(cur) if not selected.get('app') else None
            current_id = app.get('bundle_id') or (default.BUNDLE_ID if default else None)
            if current_id != selected['bundle_id'] or (selected.get('app') and
                    Path(app.get('source') or '').resolve() != Path(selected['app']).resolve()):
                raise StepFailed('launchApp: active target changed; cross-app switching is unsupported')
        try:
            flow_launch_options(cur, state.get('launch_variant'), state.get('launch_status_bar_time'))
        except Fail as error:
            raise StepFailed('launchApp: ' + error.message) from error
        state['session'] = live_session()
        if a.get('stopApp', True) and not state.get('fresh'):
            # Maestro launchApp stops and starts the native app; bet2: the core's frozen prepared device takes over when it matches.
            if (took := _prepared('take', state, a)).get('swapped'):
                state['session'] = live_session()
                return {'relaunched': 'prepared', 'prepared': took}
            r = cmd_relaunch(argparse.Namespace(timeout=120, clear_state=bool(a.get('clearState'))))
            state['session'] = live_session()
            _prepared('refill', state, a)
            return {'relaunched': 'native', 'relaunch_s': r.get('relaunch_s'), 'generation': r.get('generation'), **({'prepared': took['why']} if took.get('why') else {})}
        if not app_pid(state['session']):
            raise StepFailed('the app is not running (stopApp: false keeps the current app and screen)')
        if was_background:
            flow_scene('foreground')
        return {'relaunched': False, **({'foreground': True} if was_background else {})}
    if cmd == 'stopApp':   # lab 4 L4-0220: the next launchApp / openLink starts the app again
        state['stopped'] = True
        return {'stopped': True, 'note': 'the app is relaunched by the next launchApp or openLink'}
    if state.get('stopped') and cmd not in ('openLink', 'startRecording', 'stopRecording', 'assertTrue'):
        raise StepFailed('the app was stopped by stopApp (launchApp starts it again)')
    if state.get('background') and cmd not in ('openLink', 'startRecording', 'stopRecording', 'assertTrue', 'pressKey'):
        raise StepFailed('the app is in the background after pressKey %s (launchApp or openLink brings it back)' % state['background'])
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
        lazy = flow_lazy_tap_on(state)
        if 'point' in arg:   # lazy tap: a point tap has no ready wait to guard it: it pays a pending settle and settles in full
            paid = _pay_pending_settle(s, state)
            x, y = flow_point(arg['point'], state, size=screen_size(s))
            focused = False
            if state.get('strict') and not arg.get('optional') and not arg.get('allowOccluded'):
                # tooling r31: a tap by point on the field that already has focus is not a no-effect failure (checked before tap)
                nd = flow_field_at_point(s, x, y)
                focused = nd is not None and flow_field_already_focused(s, nd)
            send_plan(s, plan_tap(x, y, hold_ms=FLOW_TAP_HOLD_MS))
            _settle_after_flow_tap(s, state)
            out = {'tap': [round(x, 1), round(y, 1)], 'lazy': False, **({'paid_settle': paid} if paid else {})}
            if focused:
                out['_already_focused'] = True
            return out
        top: dict[str, Any] = {}
        nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S, top)
        if not nd:
            raise StepFailed('no visible element matches %s within %.0f s; visible: %s'
                             % (flow_diagnostic(state, {k: v for k, v in arg.items() if k in ('text', 'id', 'index')}), FLOW_LOOKUP_S,
                                flow_diagnostic(state, [x['label'] for x in compact(nodes)][:40])))
        ready, scope, paid, target, keep, frame_reads = None, None, None, None, ({} if lazy else None), None
        t_ready, lost = time.monotonic(), False   # LOST: the newest read does not have the target
        if not _transient_target(nd, nodes):
            timeout = float(arg.get('waitToSettleTimeoutMs', 2000)) / 1000.0
            pend = state.get('_pending_settle')
            # lazy tap: a settle pending in this app generation: 250 ms of quiet in this target's own box
            region = _target_region(s, nd) if lazy and pend and pend[0] is not None and pend[0] == _ui_generation(s) else None
            if region is not None:
                ready, scope = _ready_to_tap(s, timeout, region=region, keep=keep), 'target'
                if not ready['waited']:
                    state.pop('_pending_settle', None)   # the whole screen was quiet 250 ms: that settle is over
                    scope = 'screen'
                else:   # guard a: the target's frame must also hold (1 pt) where it was found and in two tree reads after the wait
                    nodes = get_tree(s).get('nodes', [])
                    again = _refind(nodes, arg, None)
                    frame_reads = 1 if ready['quiet'] and not _frame_moved(nd, again) else 0
                    if frame_reads and not _frame_moved(again, again2 := _refind(later := get_tree(s).get('nodes', []), arg, None)):
                        frame_reads, nodes, again = 2, later, again2
                    top.update(nodes=nodes)
                    if frame_reads < 2:   # not still there, or it moved: the whole screen decides
                        target = dict(ready, moved=_frame_moved(nd, again) or frame_reads == 1, frame_stable_reads=frame_reads)
                        ready, scope, region = None, None, None
                    nd, lost = again or nd, again is None
            if ready is None:
                paid = _pay_pending_settle(s, state)
                ready, scope = _ready_to_tap(s, max(0.0, timeout - (time.monotonic() - t_ready)) if target else timeout,
                                             same=_pixel_seed(s, state), keep=keep), 'screen'
                if ready['waited'] or lost:
                    nodes = get_tree(s).get('nodes', [])
                    top.update(nodes=nodes)
                    nd = _refind(nodes, arg, None)
                    if nd is None:   # it may stand in the part that one look had no time for; where it stood before is no place to tap
                        nd, nodes = flow_find(s, arg, FLOW_LOOKUP_S, top)
                    if nd is None:
                        what = flow_diagnostic(state, {k: v for k, v in arg.items() if k in ('text', 'id', 'index')})
                        raise StepFailed(f'{what} was on the screen, and was not found again once that came to rest: nothing was tapped')
        else:
            paid = _pay_pending_settle(s, state)
        ready_ms = round((time.monotonic() - t_ready) * 1000)
        nd, nodes, uncovered_s = flow_uncovered(s, arg, nd, nodes, state)   # lab 5 r8: never the keyboard instead of the element
        if uncovered_s is not None:
            top.update(nodes=nodes)
        x, y = nd['c']
        focused = (state.get('strict') and not arg.get('optional')
                   and not arg.get('allowOccluded') and flow_field_already_focused(s, nd))
        retry = not focused and arg.get('retryTapIfNoChange', True) is not False
        before = None
        if retry:   # r7: the activity signal, not a frame (a caret blink is masked, as the pixel compare did)
            try:
                before = DEMAND.ActivityWatch(lambda: screen_activity(s), size=screen_size(s)).feed(time.monotonic())
            except Exception:   # noqa: BLE001 - no record to compare: no retry, as before
                before = None
        # lazy tap: answer at the first effect unless the screen still drew when the ready wait gave up
        effect = ({'base': (keep or {}).get('raw'), 'region': region if scope == 'target' else None}
                  if lazy and not (ready and (ready.get('moving') or ready.get('quiet') is False)) else None)
        cpu_mark = _app_cpu_wait(s) if before is not None else None
        send_plan(s, plan_tap(x, y, hold_ms=FLOW_TAP_HOLD_MS))
        settled = _settle_after_flow_tap(s, state, effect)
        out = {'tap': [x, y], 'element': describe(nd), 'lazy': bool(effect and 's' in effect), 'ready_scope': scope, 'ready_ms': ready_ms}
        out.update((k, v) for k, v in (('first_effect_ms', round(effect['s'] * 1000) if out['lazy'] else None), ('ready_frame_stable_reads', frame_reads),
                                       ('anim_wait_ms', (ready or {}).get('anim_wait_ms')), ('ready_target', target), ('paid_settle', paid)) if v is not None)
        if focused:
            out['_already_focused'] = True
        if ready and ready['waited']:
            out['ready'] = ready
        if uncovered_s is not None:
            out['waited_for_keyboard_s'] = uncovered_s
        if out['lazy']:   # a visible change after a quiet ready wait: today's retry would not fire (its record changed too)
            return out
        # lab 4 t85: Maestro's tapOn defaults retryTapIfNoChange to true: when the hierarchy is the same after the
        # tap settles, it taps once more. A button that becomes enabled a moment after its input is filled (a script-driven app
        # "Text me a code") ignores the first tap; Maestro's retry is what makes such flows pass on iOS. Our tree has
        # less state than XCUITest's (no checked/enabled on plain views), so the screen must be unchanged too: no CA update
        # damaged the content (r7: the activity record), so a checkbox that only redraws is never tapped twice (a blinking
        # caret does not count as a change; no record counts as a change).
        starved = _wait_while_starved(s, cpu_mark) if before is not None and before.base is not None else None
        if starved:   # {'waited_s', 'gave_up'}: an app that never had its CPU proved nothing by not changing: no retry
            out['starved'] = starved
        if before is not None and before.base is not None and not (starved or {}).get('gave_up'):
            after = get_tree(s).get('nodes', [])
            # p-flow-tap-2 (CI 47911902061 step 195: 20 s later the menu and its row were where the tap went): a tap sent while a
            # broad redraw ran (a transition) can be dropped, and the transition's last frame then draws after it. Once the
            # screen rested, a last update that is broad too is that motion's: the tree decides. A small last update blocks.
            if ready and ready.get('motion') and settled:
                before.ignore = lambda box: _broad_redraw({'box': box}, before.size)
            try:
                before.feed(time.monotonic())
            except Exception:   # noqa: BLE001 - a record that cannot be read is not "unchanged"
                before.base = None
            # p-flow-tap-ready: a tap sent while the screen still drew (a transition) may be dropped, and the transition's last
            # frames are not the tap's: once it came to rest the tree decides alone (Maestro's rule). A screen that never rests
            # (a video) keeps the guard, so a checkbox with no state in the tree is never tapped twice.
            # lazy tap: a target-local ready proved only its box still, as a tap sent while the screen drew: the tree decides
            moving = bool(ready and (ready.get('moving') or scope == 'target')) and settled
            unchanged = before.base is not None and (moving or not before.changed and not before.restarts)
            if unchanged and _tree_signature(after) == _tree_signature(top.get('nodes', nodes)):   # two looks from the top
                again, _ = flow_find(s, arg, 0)
                if again:
                    x, y = again['c']
                    send_plan(s, plan_tap(x, y, hold_ms=FLOW_TAP_HOLD_MS))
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
        trace = {'reads': 0, 'changes': [], 'last': None}
        # lazy tap guard b: with a settle pending, an answer counts only when the next tree read, taken at once, gives it again
        # (the same frame within 1 pt; absent again): one read, not the earlier tap's remaining settle; within this step's timeout
        tw = TreeWait(s, 0.3, search=want and 'index' not in sel and not state.get('_pending_settle'))
        confirm, prev, prev_tree, force, forced_late = bool(state.get('_pending_settle')), None, None, False, False
        # ci-proof-01: a read still queued behind the app's main thread (a cold launch of a large script bundle
        # keeps it busy for 10+ s) is "not visible yet": Maestro keeps polling until the timeout. Before, the observer's
        # first 10 s stall failed a 45 s extendedWaitUntil at 10 s. A stalled read can end up to its 10 s past the step.
        while True:
            try:
                tree = tw.read(True) if force else tw.last() if time.time() >= deadline else tw.read()
                nodes = tree.get('nodes', [])
            except Fail as e:
                if e.kind != 'timeout' or 'text_cmd' not in e.extra:
                    raise
                tw.fresh = False   # nothing new was read: the final check must read again
                if time.time() < deadline:
                    continue
                raise StepFailed('%s %s still %s after %.1f s: %s' % (
                    cmd, flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')}),
                    'not visible' if want else 'visible', timeout, e.message)) from e
            hits, nodes = flow_visible_hits(s, nodes, sel)   # lab 4 t127: opt-in view of a presented sheet, one snapshot
            hits = _enabled_hits(s, hits, sel, nodes)
            if 'index' in sel:
                hits = hits[int(sel['index']):int(sel['index']) + 1]
            key, trace['reads'] = [len(hits)] + [[h.get('i'), h.get('f')] for h in hits[:1]], trace['reads'] + 1
            if key != trace['last']:   # p-flow-tap-2: when the matches changed (app s; the first 7 and the latest), for a failure's detail
                trace['changes'][7:], trace['last'] = [dict(describe(hits[0]) if hits else {}, t=round((time.time() - started) / scale, 2), n=len(hits))], key
            seen = seen or bool(hits)
            unread = '' if want or hits or arg.get('allowUnread') is True else H.unread(tree)   # it may be in the part that was not read
            ok, was_forced, force = bool(hits) == want and not unread and (appear_by is None or seen), force, False
            if confirm:   # a tree TreeWait hands back again (no present, the deadline's last()) is no second read
                stable = ok and prev is not None and tree is not prev_tree and not (want and _frame_moved(prev, hits[0]))
                prev, prev_tree, reread, ok = (hits[0] if want else {}) if ok else None, tree, ok and not stable, ok and stable
                if reread and not was_forced and not forced_late:   # at once (a moving one waits the pause); past the deadline, once
                    force, forced_late = True, time.time() >= deadline
                    continue
            if ok:
                settled = {'settled_by': 'frame-stable' if want else 'absent-twice'} if confirm else {}
                if want:
                    return dict({'matched': [describe(h) for h in hits[:3]]}, **settled)
                return dict({'absent': True, 'seen': True} if appear_by is not None else {'absent': True}, **settled)
            if appear_by is not None and not seen and time.time() >= appear_by:
                target = flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')})
                raise StepFailed('extendedWaitUntil %s did not appear within %.1f app s' % (target, (appear_by - started) / scale))
            if time.time() >= deadline and unread:
                target = flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')})
                raise StepFailed(f'{cmd}: cannot say that {target} is gone after {timeout:.1f} s: {unread} (a slow part '
                                 'is left out for up to 30 s: extendedWaitUntil notVisible with timeout 40000; allowUnread: true accepts it unread)')
            if time.time() >= deadline:
                raise StepFailed('%s %s still %s after %.1f s' % (cmd, flow_diagnostic(state, {k: v for k, v in sel.items() if k in ('text', 'id', 'index')}),
                                                                  'not visible' if want else 'visible', timeout),
                                 detail=None if arg.get('optional') else flow_wait_detail(s, sel, trace))
            tw.pause()
    if cmd == 'inputText':
        text = str(a.get('text') if isinstance(arg, dict) else arg)
        sensitive = bool(MAE.secret_spans(text, state.get('_secrets', [])))
        args = argparse.Namespace(text=None if sensitive else text, via=None,
                                  secret=sensitive, verify=not sensitive, check=not sensitive or TS.flow_secret_check(state, _controlled_field_class),
                                  paced_check=sensitive and TS.flow_secret_check(state, _controlled_field_class),
                                  responder_hint=state.get('_field_cls') if sensitive else None)   # flow-speed r2
        r = cmd_type(args, secret_text=text) if sensitive else cmd_type(args)
        if not r.get('ok'):
            raise StepFailed('typing failed: %s' % flow_diagnostic(state, r))
        return {'via': r.get('via'), 'field': r.get('field'), 'warning': r.get('warning')}
    if cmd == 'eraseText':
        count = int(a.get('charactersToErase', 50) if isinstance(arg, dict) else arg)
        # hid-typing: right after a secret was typed (its reads are forgotten until the next type) the field may hold the secret,
        # formatted or in part, where literal redaction cannot find it: no query, and lengths only
        sensitive = TS.FORGET_READS[0]
        if sensitive:
            cls = state.get('_field_cls')
        else:
            focus = text_cmd(s, 'query', forget=True)
            ok = focus.get('status') == 'ok' and focus.get('still_first_responder')
            cls = focus.get('responder') if ok else None
            raw = focus.get('after', focus.get('field_text'))
            sensitive = ok and raw is not None and ACK.masked(str(raw)) != str(raw)   # a secure input's report
        if _controlled_field_class(cls):   # one acknowledged backspace at a time (frostline_type_ack.erase)
            return _ack_erase(s, count, cls, bool(sensitive))
        send_plan(s, plan_keys([KEYS["backspace"]] * count, gap_ms=25), timeout=10 + 0.05 * count, sensitive=bool(sensitive))
        if sensitive:
            return {'erased': count}
        q = text_cmd(s, 'query')
        return {'erased': count, 'field': q.get('after', q.get('field_text'))}
    if cmd == 'pressKey':
        raw = str(a.get('key') if isinstance(arg, dict) else arg)
        if raw.lower() in FLOW_BUTTONS:   # launchApp or openLink brings the app back
            state['background'] = flow_scene('home') or raw
            return {'key': raw.lower(), 'background': True}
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
        r = cmd_back(argparse.Namespace())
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
        swipes, missed = 0, ''
        while True:
            hits, unread = flow_pass(s, a['element'])   # all of the screen, before a swipe takes it away
            missed = unread or missed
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
                raise StepFailed('scrollUntilVisible: %s not visible after %d swipes%s' % (
                    flow_diagnostic(state, a['element']), swipes, missed and f', but it may have been passed: {missed}'))
            flow_swipe(s, swipe_dir, duration)
            swipes += 1
            flow_settle(s, 400, 2.0)
    if cmd == 'waitForAnimationToEnd':
        timeout, evidence = float(a.get('timeout', 15000)) / 1000.0, {}
        # flow-speed r1/r2: the previous step's settled end, only when it was a settled HID tap in this app generation
        prev = state.pop('_settle_floor', None)
        floor = prev[1] if prev and prev[0] is not None and prev[0] == _ui_generation(s) and session_time_scale(s) == 1 else None
        ok = flow_settle(s, 1000 if flow_settle_legacy(state) else FLOW_ANIMATION_QUIET_MS, timeout, evidence=evidence, trace=state.pop('_pixel_trace', False), quiet_floor=floor)
        if 'trace' in evidence:
            evidence['trace']['step'] = state.pop('_pixel_trace_step', None)
        result = {'settled': ok, 'pixel_quiet': evidence}
        if not ok:
            result['warning'] = 'the screen did not stay quiet for 1 s within %.1f s (%s; continuing)' % (timeout, evidence['reason'])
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
    if cmd == 'takeScreenshot':   # Maestro writes the shot at device pixels (3x: 1206x2622), upright; -e FROSTLINE_FLOW_SHOT_SCALE=1: the presented frame
        name = str(a.get('path') if isinstance(arg, dict) else arg)
        name = re.sub(r'[^0-9A-Za-z._-]', '_', name)
        if (want := state.get('_shot_scale') or 'native') not in ('native', '1'):
            raise StepFailed('FROSTLINE_FLOW_SHOT_SCALE is native (the default: the app\'s own pixels, as Maestro writes them) or 1 (the presented frame), not %r' % want)
        raw, sw, sh = (frame_bytes(s), *screen_size(s)) if want == '1' else native_frame(s, timeout=10.0 + 2.0 * session_time_scale(s))[:3]
        if not raw:
            raise StepFailed('no framebuffer')
        path, o = out_dir / (name if name.endswith('.png') else name + '.png'), scene_orientation(s)
        shot_later(state, path, raw, sw, sh, o)   # made beside the next steps, joined before the report
        sw, sh = (sh, sw) if o in (3, 4) else (sw, sh)   # rotate_upright's size
        return {'path': str(path), 'scale': round(max(sw, sh) / max(screen_size(s))), 'width': sw, 'height': sh}
    raise StepFailed('internal: no handler for %s' % cmd)


def shot_later(state: dict, path: Path, raw: bytes, w: int, h: int, o: int) -> None:
    """flow-slowdown 12-17: a takeScreenshot's upright PNG (60-100 ms of Python at 3x) is made on a thread while the next steps
    run, one shot at a time; the flow joins it before its report (shot_join), so a report never names a shot that is not on disk"""
    import threading
    shot_join(state, None)

    def write() -> None:
        try:
            path.write_bytes(png_bytes(*(u := rotate_upright(raw, w, h, o))[:1], w=u[1], h=u[2]))
        except Exception as e:  # noqa: BLE001 - said by the report: a shot that is not on disk fails the flow
            state['_shot_error'] = f'{path.name} not written: {e}'
    (t := threading.Thread(target=write, name='flow-shot')).start()
    state['_shot'] = t


def shot_join(state: dict, rows: list | None) -> dict | None:
    """wait for the shot shot_later is making; a shot that could not be written is a failed row of ROWS (the flow fails)"""
    if t := state.pop('_shot', None):
        t.join()
    if (err := state.pop('_shot_error', None)) and rows is not None:
        rows.append(row := {'n': 'shot', 'cmd': 'takeScreenshot', 'status': 'failed', 'error': 'the screenshot ' + err})
        return row
    return None


def flow_scene(verb):
    """`device home` or `device foreground` through the Go core that serves them: a flow's device buttons"""
    p = subprocess.run(via_front([sys.executable, '-B', str(Path(CLI_FILE).resolve())], ['device', verb]), capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise StepFailed('device %s failed: %s' % (verb, ' '.join((p.stdout + p.stderr).split())[-300:]))


def flow_open_link(s, a, state):
    """Use typed delivery for registered schemes. Keep the opt-in legacy diagnostic flow path."""
    url = str(a['link'])
    if state.pop('background', False):   # Maestro: a link brings the app back after pressKey Home
        flow_scene('foreground')
    if state.get('stopped'):
        cmd_relaunch(argparse.Namespace(timeout=120, clear_state=False))
        state['stopped'] = False
        s = state['session'] = live_session()
    if _link_scheme(url) in registered_url_schemes(s) and 'diagverbs' not in (s.get('variant') or '').split('+'):
        opened = deliver_url(s, url)
        # ci-proof-01: settle as the system URL path below does. Without it the next step ran on the screen the link
        # was leaving: a profile flow tapped an id both screens show and lost the tap (3 of 3 runs).
        flow_settle(s, 800, 5.0)
        return {'opened': opened + ':', 'via': 'UIKit'}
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
    """runFlow when: every condition must hold (Maestro); visible / notVisible are looked up briefly. When a part of the app was not read, visible
    reads the rest of the screen, and notVisible, which nobody can tell then, fails the step (allowUnread: true takes it for not visible)"""
    for k, v in when.items():
        if k == 'allowUnread':
            continue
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
            want, late = k == 'visible', False
            tw = TreeWait(s, 0.25, search=want and 'index' not in sel)   # lab 5 r5
            while True:
                tree = tw.read(True) if late else tw.last() if time.time() >= deadline else tw.read()
                hits, _ = flow_visible_hits(s, tree.get('nodes', []), sel)   # lab 4 t127
                unread = '' if hits else H.unread(dict(tree, ax_rest=0))
                if hits and want or not hits and not want and (not unread or when.get('allowUnread') is True):
                    break
                if time.time() >= deadline:
                    # it may be in the part that was not read: visible reads on to the end of the screen, notVisible waits for a whole look
                    if unread and time.time() < deadline + FLOW_REST_S and (tw.goes_on() and (not late or is_rest(tree)) if want else True):
                        late = True
                        time.sleep(max(tw.run_s, 0.0 if want else 0.25))
                        continue
                    what = flow_diagnostic(state or {'_redact': lambda value: MAE.redact_values(value, env.secret_values())},
                                           {x: y for x, y in sel.items() if x in ('text', 'id')})
                    if unread and not want:
                        raise StepFailed(f'when: cannot say that {what} is not visible: {unread} (allowUnread: true in the when takes it for not visible)')
                    return False, f'{k} {what}' + (unread and f', but {unread}')
                tw.pause()
    return True, None


class _FlowRun:
    """lab 4 L4-0220: runs a flow tree: runFlow (files, inline commands, env, when), retry, ${...} per step, optional
    steps, nested rows numbered 4.2.1. Values from -e / --env-file are redacted in every row."""

    def __init__(self, out_dir_fn, cli_env):
        self.rows, self.out_dir_fn = [], out_dir_fn
        self.state: dict[str, Any] = {'fresh': False}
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
            if isinstance(e, RecursionError):   # L4-0253: a cyclic YAML alias or runaway nesting fails the step, not the report
                e = FlowSpecError('%s: nesting too deep or cyclic (a YAML alias that contains itself?)' % st['cmd'])
            msg = self.red(e.message if isinstance(e, Fail) else str(e))
            if optional and not self.state.get('launch_failed'):
                row.update(status='warned', detail={'optional_failed': msg})
            else:
                row.update(status='failed', error=msg)
                if getattr(e, 'detail', None):   # p-flow-tap-2: what a failed wait saw (flow_wait_detail)
                    row['detail'] = self.red(e.detail)
                if isinstance(e, Fail) and (e.extra.get('next') or e.extra.get('hint')):   # the step's own next step (no app running: the added apps)
                    row.update(self.red({k: e.extra[k] for k in ('next', 'hint', 'or') if e.extra.get(k)}))
                row['ms'] = round((time.time() - t) * 1000)
                raise _FlowStop(row)
        finally:
            row.setdefault('ms', round((time.time() - t) * 1000))
            if self.state.get('observe') and not prefix and row.get('status') in ('passed', 'warned'):
                self.observe(st, row)
            print(H.flow_step(UIO, sid, st, row) if HUMAN else json.dumps({'step': sid, 'cmd': st['cmd'], 'status': row.get('status', 'failed'),
                  'ms': row['ms']}), file=sys.stderr, flush=True)   # onboarding-3: a person reads a line, not JSON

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
            o, size = scene_orientation(s), screen_size(s)
            w, h = interface_size(o, size=size)
            rows = LK.rows_of(nodes_to_interface(o, r.get('nodes', []), size=size), w, h)
            raw = frame_bytes(s)
            if not raw:
                raise Fail('internal', 'no frame')
            obs = Path(d) / 'observe'
            obs.mkdir(exist_ok=True)
            name = '%03d' % int(st['n'])
            (obs / (name + '.png')).write_bytes(png_bytes(raw))
            (obs / (name + '.json')).write_text(json.dumps({'n': st['n'], 'cmd': st['cmd'], 'w': w, 'h': h, 'scale': 1,
                                                            'rows': [{k: v for k, v in LK.public_row(x).items() if k != 'ref'} for x in rows]}))
            row['observed'] = name
        except Exception as e:   # the picture is evidence, not a step
            row['observe_error'] = str(e)[:200]

    def execute(self, st, env, sid):
        cmd = st['cmd']
        if cmd in ('runFlow', 'retry', 'repeat', 'assertTrue'):
            self.state.pop('_settle_floor', None)  # runner-handled commands bypass _flow_step
        if cmd in ('runFlow', 'retry', 'repeat'):
            a = st['arg']
            sub, base_env = st.get('sub'), env
            if cmd == 'repeat':   # Maestro: the condition is checked before each round, at most `times` rounds
                times, k = int(MAE.substitute(a.get('times', FLOW_MAX_STEPS), env, self.scope())), 0
                while k < times and (not a.get('when') or _flow_when(self.state.get('session'), a['when'], env, self.scope(), self.state)[0]):
                    self.executed += 1   # a round counts against the step budget, so a while that never ends stops there
                    if self.executed > FLOW_MAX_STEPS:
                        raise StepFailed('repeat ran more than %d steps (a while that never ends?)' % FLOW_MAX_STEPS)
                    self.run(sub, env, '%s.%d.' % (sid, k + 1))
                    k += 1
                return {'rounds': k}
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
        if cmd in ('clearState', 'clearKeychain'):   # the keychain lives in the app's data here: either clears both
            self.state.update(stopped=True, clear_next=True)
            return {'stopped': True, 'cleared': 'at the next launchApp', **({'warning': "the app's data is cleared too"} if cmd == 'clearKeychain' else {})}
        if cmd in ('killApp', 'pasteText') or (cmd == 'openLink' and self.state.get('clear_next')):
            if cmd == 'pasteText' and not self.state.get('copied'):
                raise StepFailed('pasteText: nothing was copied (copyTextFrom puts text on the clipboard)')
            if cmd == 'openLink':
                raise StepFailed('openLink after clearState: run launchApp first (it starts the app from fresh data)')
            st, arg = (dict(st, cmd='stopApp'), None) if cmd == 'killApp' else (dict(st, cmd='inputText'), self.state['copied'])
        st2 = dict(st, arg=arg)
        # Explicit flow -e options: FROSTLINE_FLOW_SETTLE for every step; the trace on one matching expanded step, once per runner.
        self.state['_flow_settle'] = self.cli_env.cli.get('FROSTLINE_FLOW_SETTLE')
        self.state['_shot_scale'] = self.cli_env.cli.get('FROSTLINE_FLOW_SHOT_SCALE')
        if cmd == 'waitForAnimationToEnd':
            armed = self.cli_env.cli.get('FROSTLINE_PIXEL_QUIET_TRACE_STEP', '')
            self.state['_pixel_trace'] = armed == sid and not self.state.get('_pixel_trace_used', False)
            if self.state['_pixel_trace']:
                self.state['_pixel_trace_used'] = True
                self.state['_pixel_trace_step'] = sid

        out_dir = self.out_dir_fn(cmd)
        if cmd == 'launchApp':
            before = read_session()
            self.state['_launch'] = {'t': time.monotonic(), 'sizes': {}}   # p-launch-log: a failure soon after keeps this launch's logs
            with contextlib.suppress(OSError):   # each log's file and size now (a session without one folder keeps the other's)
                self.state['_launch']['sizes'] = {p: ((i := os.lstat(p)).st_dev, i.st_ino, i.st_size) for k, n in LAUNCH_LOGS.values() if (before or {}).get(k) and os.path.lexists(p := f'{before[k]}/{n}')}
            was_live = bool(before and before.get('state') == 'ready' and supervisor_alive(before))
            a2 = dict(arg) if isinstance(arg, dict) else {}
            if a2.get('clearKeychain') or self.state.pop('clear_next', False):   # the keychain lives in the app's data here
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
        try:
            st = p.stat()
        except OSError as e:
            raise Fail('usage', 'env file: %s' % e.strerror)
        if st.st_mode & 0o077 or st.st_uid != os.getuid():
            raise Fail('usage', 'env file %s must be yours and mode 600 (chmod 600 %s): it holds secrets' % (p, ERR.shell_word(p)))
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


def cmd_flow(a, *, inline=None):
    from frostline_commands import flows

    return flows.flow(a, CommandHost(globals(), entry_file=CLI_FILE), inline=inline)


_FLOW_AFTER_DOWN = ERR.Step('status', hint='an earlier flow or up left this device running: take it down if you started it, then run this flow again')


def flow_launch_options(session, variant, clock):
    current = session.get('variant')
    if clock is not None and H.status_bar_token(clock) not in (current or '').split('+'):
        raise Fail('unsupported', 'YAML cannot change the status-bar clock of an active session',
                   next=_FLOW_AFTER_DOWN)
    if variant is not None and H.status_bar_variant(variant, clock) != current:
        raise Fail('unsupported', 'YAML cannot change an active session variant; stop it first',
                   next=_FLOW_AFTER_DOWN)


def flow_selection(a):
    """Resolve only explicit inputs; bundle IDs in YAML are assertions, not a registry."""
    cur = read_session() or {}
    live = bool(cur and cur.get('state') not in ('ended', 'failed') and not _free_standby(cur) and supervisor_alive(cur))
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
                       next=_FLOW_AFTER_DOWN)
        if selected and Path((cur.get('app') or {}).get('source') or '').resolve() != Path(selected['app']).resolve():
            raise Fail('unsupported', 'YAML cannot replace an active app build; stop it before selecting another --app',
                       next=_FLOW_AFTER_DOWN)
        flow_launch_options(cur, getattr(a, 'variant', None), getattr(a, 'status_bar_time', None))
    return selected


def inline_flow_parse(raw):
    def check(items, depth=0):
        if depth >= FLOW_MAX_DEPTH or not isinstance(items, list):
            raise FlowSpecError('inline flow needs a bounded list of commands')
        for item in items:
            if not isinstance(item, dict) or len(item) != 1:
                continue
            cmd, value = next(iter(item.items()))
            if cmd in ('runFlow', 'retry', 'repeat'):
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
    except (FlowHeaderMissing, FlowInvalid) as e:   # typed, with the exact fix (inbox/root/DESIGN-agent-checks.md)
        raise Fail(e.kind, str(e), file=a.file, **e.extra)
    except FlowSpecError as e:
        raise Fail('unsupported', str(e), file=a.file, next=ERR.FLOW_UNSUPPORTED_NEXT)   # DOGFOOD-3 F19
    def check_targets(items):
        for st in items:
            if st['cmd'] in ('runFlow', 'retry') and st.get('sub') is None:
                raise Fail('unsupported', 'YAML dynamic flow filenames cannot be checked for app identity before launch; use a literal filename')
            if 'sub_app_id' in st and st['sub_app_id'] != header.get('appId'):
                raise Fail('unsupported', 'nested flow appId conflicts with the selected flow')
            if st['cmd'] == 'launchApp' and selected is None and not a.dry_run:   # a dry run checks the file only (ci-proof-01 F7)
                cur = read_session() or {}
                if not cur or cur.get('state') in ('ended', 'failed') or _free_standby(cur) or not supervisor_alive(cur):
                    raise Fail('usage', 'YAML cold launch requires --app NAME or PATH; appId alone does not select an installed app',
                               next=ERR.Step('app', 'list', hint="run the flow again with --app and one of these names (over MCP: the flow tool's app argument)"))
            if st['cmd'] in ('launchApp', 'stopApp') and st.get('flow_app_id') != header.get('appId'):
                raise Fail('unsupported', 'nested flow appId conflicts with the selected flow')
            check_targets(st.get('sub') or [])
    check_targets(steps)
    for hook in ('onFlowStart', 'onFlowComplete'):
        check_targets(header.get(hook) or [])
    stats = header.pop('_stats')
    alias = header.pop('_alias')
    if a.dry_run:
        try:
            variables = sorted(MAE.names_used([st['arg'] for st in steps]))
        except MAE.ExprError as error:
            raise Fail('usage', str(error), file=a.file) from None
        return {'ok': True, 'file': a.file, 'name': header.get('name'), 'steps': len(steps), 'dry_run': True,
                'files': stats['files'], 'commands': dict(stats['commands']), 'app_id_alias': alias,
                'variables': variables}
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
    runner.state['launch_status_bar_time'] = getattr(a, 'status_bar_time', None)
    failed = None
    t_flow = time.time()
    try:
        if header.get('onFlowStart'):
            runner.run(header['onFlowStart'], env, 'start.')
        runner.run(steps, env)
    except _FlowStop as stop:
        failed = stop.row
    finally:
        if runner.state.get('_pending_settle'):   # lazy tap: the flow ends on a settled screen, as when every tap settled in full
            with contextlib.suppress(Exception):
                runner.state['_end_paid'] = _pay_pending_settle(runner.state.get('session'), runner.state)
        try:
            if header.get('onFlowComplete') and not runner.state.get('launch_failed'):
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
            shot = shot_join(runner.state, runner.rows)   # always joined, also after a failed step
            failed = failed or shot
    rows = runner.rows
    out_dir = box.get('dir')
    if out_dir is None:   # the flow ended before it had a session (launchApp failed)
        out_dir = Path(a.output) if a.output else STATE / 'flows' / ('%s-%s' % (name, time.strftime('%H%M%S', time.gmtime())))
        out_dir.mkdir(parents=True, exist_ok=True)
    failure = {}
    if failed:
        failed['error'] = flow_app_end(read_session() or {}, str(failed.get('error', '')))
        if indicators := forward_failure_indicators((read_session() or {}).get('id')):
            failed['error'] += ' (' + ', '.join(indicators) + ')'
            failure['forward_down'] = indicators
        # DOGFOOD-1 #23: what was on screen when the step failed (the labels `find` would list) and a picture the caller can
        # open: in --output when given, else the file the caller named (--failure-as: the core hands it over)
        s1 = None
        try:
            s1 = live_session(need_ready=False)
            raw = _failure_frame(s1, runner.state, failure)
            if raw:
                png = png_bytes(raw)
                if not save_evidence(out_dir / 'failure.png', png, failure, 'the failure screenshot'):
                    raise Fail('flow-failed', failure['evidence_error'])   # no picture: the labels below are still tried
                failure['screenshot'] = str(out_dir / 'failure.png')
                if a.failure_as:   # the core hands this file to the caller, who has no way into the run record
                    try:
                        Path(a.failure_as).write_bytes(png)
                        failure['screenshot'] = a.failure_as
                    except OSError:
                        pass
                failed['screenshot'] = failure['screenshot']   # lab 5 r7: the failed row names its evidence too
        except Fail:
            pass
        if (mark := runner.state.get('_launch')) and (launch := flow_launch_evidence(read_session() or {}, mark, failed, runner.secrets)):
            failure['launch'] = launch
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
            report.update(ERR.Step('status', hint=left['note']).said(DEVICE))
    report = red(report)
    # in the file the picture is named relative to it: the folder is copied to the caller, an absolute path would not follow
    try:
        (out_dir / 'report.json').write_text(json.dumps(dict(report, screenshot='failure.png') if report.get('screenshot') else report,
                                                        indent=1, ensure_ascii=False) + '\n')
    except OSError as e:   # the report is evidence too: say where and how much, keep the real result
        report['evidence_error'] = '; '.join(x for x in (report.get('evidence_error'), 'report.json not saved: ' + ERR.oserror_where(e, 'writing the flow report', out_dir / 'report.json')[0]) if x)
    if failed and not failure.keys() - {'launch'} and not any(r.get('cmd') == 'launchApp' for r in rows) and str(failed.get('error', '')).startswith('no app is running'):
        # DOGFOOD-3 F10: nothing was up and the flow never launched anything: the hint is about this flow and its own app,
        # not `up` of whatever ran here last
        failed.pop('hint', None)
        failed.pop('or', None)
        failed.update(ERR.flow_no_app_next(a.file, getattr(a, 'app', None), header.get('appId')).said(DEVICE))
    if failed:
        raise Fail('flow-failed', 'step %s (%s) failed: %s%s' % (failed['n'], failed['cmd'], failed['error'], flow_failure_tail(report, failed['error'])),
                   failure={'step': failed['n'], 'cmd': failed['cmd'], 'error': failed['error'], 'screenshot': failed.get('screenshot')},
                   **{k: v for k, v in report.items() if k != 'ok'},
                   # with nothing seen (no app running) the kind's own next stands
                   **({'next': ERR.Step('look', hint=(f"the picture at the failure is {report['screenshot']}; " if report.get('screenshot') else '') +
                                        'is it on the screen under another label?')} if failure.keys() - {'launch'} else
                      {k: failed[k] for k in ('next', 'hint', 'or') if failed.get(k)}))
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
            'note': '%s keeps running%s; another flow on the same build reuses it, another app or build needs this device taken down first'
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




# lab 4 L4-0151: the same shapes as scoreboard/run.py (fixture passwords 'Fl-' + token_urlsafe; fixture user names)
SCRUB_SHAPES = (re.compile(rb'Fl-[A-Za-z0-9_-]{12,}'), re.compile(rb'(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?'))
SCRUB_SKIP = {'.png', '.jpg', '.jpeg', '.mp4', '.mov', '.raw', '.rgba', '.gz', '.zst', '.tar'}


def cmd_scrub(a):
    """lab 4 L4-0151 (hidden): redact the scoreboard's secret values in this state's own run dirs, as the CLI's user. An installed
    kit's runs are its service user's (mode 0700), so the caller's scrub could not read them (the build stream's run.py crashed
    there, canon4.25). stdin: {"paths": [...], "values": [...]}; values never leave this process. Paths outside the state are refused,
    and so are those of a private device whose key this command does not hold."""
    try:
        req = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        raise Fail('usage', 'stdin: {"paths": [...], "values": [...]}')
    vals = sorted({str(v).encode() for v in req.get('values') or [] if str(v)}, key=len, reverse=True)
    root = R.resolve()
    import frostline_runs as FRU
    hidden = FRU.hidden_runs(RUNS, DEVICE, keyed=True)

    @_cache
    def shut(part: str) -> bool:
        return hidden(part) or _shut_name(part)
    done, refused, unreadable, checked, redacted = [], [], 0, 0, 0
    for raw in req.get('paths') or []:
        try:
            p = Path(raw).resolve()
        except (OSError, RuntimeError):
            refused.append(raw)
            continue
        if p != root and root not in p.parents or any(map(shut, p.relative_to(root).parts)):
            refused.append(raw)
            continue
        files = [p] if p.is_file() else [Path(d) / n for d, _, ns in os.walk(p) for n in ns] if p.is_dir() else []
        anchor, ok = root, True   # SEC-H2: read and written by descriptor below the state root (never swappable), no link followed
        for f in files:
            if f.suffix.lower() in SCRUB_SKIP or f.is_symlink() or any(map(shut, f.relative_to(root).parts)):
                continue
            try:
                limit = (1 << 30) if f.suffix == '.log' else (64 << 20)
                st = f.lstat()
                if st.st_size > limit:
                    continue
                b = OA.read_beneath(anchor, f, limit + 1)
                if len(b) > limit:
                    continue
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
                if not st.st_mode & stat.S_IWUSR:   # REV-2525 F4: a read-only file is not rewritten (it was refused before SEC-H2 too)
                    unreadable += 1
                    ok = False
                    continue
                try:
                    OA.write_beneath(anchor, f, new, chmod=stat.S_IMODE(st.st_mode))   # SEC-2525 N1: a 0600 log stays 0600
                    redacted += 1
                except OSError:
                    unreadable += 1
                    ok = False
        if ok:
            done.append(raw)
    return {'ok': True, 'cmd': '_scrub', 'files_checked': checked, 'files_redacted': redacted, 'scrubbed': done,
            'refused': refused, 'unreadable': unreadable}


# ------------------------------------------------------------------------------------------------ main

budget_args = CU.budget_args


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        # tooling lane (audit row 14): a guessed verb or flag is answered with what to run instead (did_you_mean, next)
        extra = ERR.settled(CU.usage_extra(_ROOT_PARSER[0], ARGV, message), DEVICE) if _ROOT_PARSER else {}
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


class _FullGrammarRequired(Exception):
    """Retry a failed parse to produce the full CLI's usage and suggestions."""


class _DispatchParser(JsonParser):
    def error(self, message):
        raise _FullGrammarRequired(message)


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
    from frostline_commands.schema import Converter as CommandConverter

    return command.add_parser(
        sub.add_parser, advanced=ADVANCED, name=name, examples=examples,
        converters={CommandConverter.TARGET: tap_target,
                    CommandConverter.DURATION: dur_syntax,
                    CommandConverter.MILLISECONDS: dur_ms,
                    CommandConverter.MINUTES: CU.minutes},
        actions={CommandConverter.ORDERED_ARG: _OrderedArg},
        help_suffixes={'minutes': _MINUTES_LIMIT_HELP} if command.name == 'up' else {},
    )


def _input_options(choices: dict[str, argparse.ArgumentParser]) -> None:
    for name in EXPECT_ACTIONS:
        if name in choices:
            add_expect_args(choices[name], name)
    for name in ROW_ACTIONS:
        if name in choices:
            add_settle_args(choices[name], default=True, go=name in GO_INPUTS, settle=True, verb=name)


def parser(*, command=None):
    from frostline_parser import build_parser

    root = build_parser(
        JsonParser if command is None else _DispatchParser,
        __doc__.split('\n\n')[0], _add_registered_parser, adv, dur_syntax,
        _input_options, command=command,
    )
    if command is None:
        _ROOT_PARSER[:] = [root]
    return root


@_cache
def read_elsewhere() -> frozenset[str]:
    """the verbs whose words this parser does not read: the Go front's, setup and its like, and the extensions'"""
    operations = json.loads(Path(__file__).with_name('verbs.json').read_text(encoding='utf-8'))['operations']
    shipped = {p.name.split('.')[0] for p in Path(__file__).parent.glob('*.ext.json')}
    return frozenset({n for n, o in operations.items() if not o.get('parser')} | shipped | {*CU.EXTRA_VERBS})


def refused_call(call: 'Sequence[str]') -> str | None:
    """why the parser does not take CALL, the words of a command after `frostline`; None when it does (frostline_errors.REFUSED)"""
    words, _ = H.strip_global_flags(call)
    while words[:1] in (['--device'], ['--context'], ['--session'], ['--solo']):
        words = words[1 if words[0] == '--solo' else 2:]
    if not words or {words[0], ' '.join(words[:2])} & read_elsewhere():
        return None
    said, given = io.StringIO(), dict(DUR_ECHO)   # reading a duration notes it for the answer's own `time`
    try:
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            parser(command=words[0]).parse_args(words)
    except _FullGrammarRequired as e:
        return str(e) or 'the parser refuses it'
    except SystemExit as e:   # its help was asked
        return None if not e.code else said.getvalue()[-300:]
    finally:
        DUR_ECHO.clear()
        DUR_ECHO.update(given)
    return None


ERR.REFUSED = refused_call


def _parse_dispatch(argv):
    if argv and not argv[0].startswith('-') and not CU.help_requested(argv):
        try:
            return parser(command=argv[0]).parse_args(argv)
        except _FullGrammarRequired:
            pass
    return parser().parse_args(argv)


def _launch_caches(app_run):
    """canon4.12 (lab 4 L4-0060): what a launch did with the first-on-state caches, from canon's own run record
    (the session's app_run/result.json): base-layer custody and the generation resource view."""
    try:
        import frostline_runs as FRU
        r = FRU.read_guest_json(Path(app_run) / 'result.json') or {}
    except TypeError:
        return {}
    lc = r.get('runtime_base_layer_cache') or {}
    vc = r.get('view_cache') or {}
    dc = r.get('dyld_cache') or {}
    return {'custody': lc.get('cache'), 'custody_established': lc.get('custody_established'), 'view': vc.get('state'),
            'view_mounted': bool(vc.get('mount')),
            'dyld_cache': {k: dc.get(k) for k in ('state', 'key', 'reason', 'generated', 'images', 'carry')} if dc else None,
            'dyld_cache_build_s': (r.get('dyld_cache_generation') or {}).get('total_s')}


def _prewarm_up(me: list[str], *argv: object, **kw: Any) -> dict[str, Any]:  # noqa: ANN401
    """one launch of `prewarm`: up's own answer, or what stands for one that gave none"""
    try:
        p = _run_up(me, *argv, capture_output=True, **kw)
    except subprocess.TimeoutExpired as e:
        return {'ok': False, 'error': 'timeout', 'message': 'the launch gave no answer within %d s' % e.timeout, 'limit_s': e.timeout}
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}


def _phone_of_this_kit(limit_s: float) -> str | None:
    """The device of a phone that showed its first picture on this kit, or None. An `up` that waited for an update gets in before the update's own
    first start, which then finds the machine taken: the person's phone is the check of the new kit then. Waits for one that is starting, and
    says so once; one whose app ended before it drew anything (ready, ui False) proves nothing any more."""
    cli, end, said = str(Path(CLI_FILE).resolve()), time.monotonic() + limit_s, False
    while True:
        phones = [s for k, s in live_sessions() if _session_device(k) not in (None, BG_DEVICE, LS_DEVICE) and s.get('supervisor_cli') == cli
                  and not _free_standby(s) and s.get('ui') is not False]
        if done := next((s for s in phones if s.get('state') == 'ready'), None):
            return str(_said(done.get('device')))
        if not phones or time.monotonic() >= end:
            return None
        if not said:
            print(ERR.OWN_PHONE_FIRST % _said(phones[0].get('device')) + ', waiting for its first screen: it is the check of the new kit', file=sys.stderr, flush=True)
            said = True
        time.sleep(1)


MAP_FILL_S = 75   # how long a phone without an app may take for the maps, after it is up. MEASURED: 5 s


def _map_fill(app: str, runtime: str | None, timeout: float) -> dict[str, Any]:
    """`_prewarm --maps`: the maps that every phone of this machine starts with (frostline_map_store.py), from a phone on which no app runs:
    a standby on the kit's own device, that nobody claims and that goes at the end. APP gives it its screen only and is not started."""
    import frostline_map_store as MS
    me = [sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', LS_DEVICE]
    env, t = _cache_worker_env(FROSTLINE_MAP_FILL='1'), time.monotonic()
    lock = os.open(LS_LOCK, os.O_RDWR | os.O_CREAT, 0o644)   # the device's other job
    try:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() - t > timeout:
                    return {'ok': False, 'error': 'busy', 'message': 'an app is being registered for its first start; try again when it is done'}
                time.sleep(1)
        return _map_fill_once(MS, me, env, app, runtime, timeout, t)
    finally:
        os.close(lock)


def _map_fill_once(MS: ModuleType, me: list[str], env: dict[str, str], app: str, runtime: str | None, timeout: float, t: float) -> dict[str, Any]:  # noqa: N803, PLR0913
    import frostline_runs as FRU
    # a name that install.sh's KIT_JOBS knows, so an update ends this phone and does not take it for a person's
    name = 'prewarm-%s-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime()), hashlib.sha256(b'maps').hexdigest()[:6])
    up = _prewarm_up(me, '--standby', '--name', name, '--app', app, '--minutes', '10', '--timeout', str(timeout),
                     *(['--runtime', runtime] if runtime else []), env=env, timeout=timeout + 60)
    out: dict[str, Any] = {'ok': False}
    try:
        s = SS.read(LS_DEVICE) or {}
        run = own_app_run(s) if up.get('ok') and s.get('id') == name else None
        if run is None:
            return {**out, 'message': up.get('message') or up.get('error') or 'the phone did not start', 'error': up.get('error')}
        control, end = R / 'control' / run.name, time.monotonic() + MAP_FILL_S
        said: dict[str, Any] = {}
        while not said and time.monotonic() < end:
            said = FRU.read_guest_json(control / 'map-fill.json') or {}
            time.sleep(0.2)
        if not said.get('ok'):
            waited = said.get('seconds')   # the phone ends by itself when nothing at all came (run.py map_fill)
            return {**out, 'message': "Apple's maps did not come within %d s%s" % (
                waited or MAP_FILL_S, ' (is this machine online?)' if waited else ': no answer from the phone')}
        if (came := FRU.open_guest_dir(control / 'geo-cache' / 'GeoServices')) is None:
            return {**out, 'message': "Apple's maps did not come: the phone has no folder of them"}
        try:
            return {'ok': True, **MS.publish(came, CFG.protected, said['runtime']), 'seconds': round(time.monotonic() - t, 1)}
        except (MS.NotWhole, OSError) as e:
            return {**out, 'message': "Apple's maps did not come whole: %s" % e}
        finally:
            os.close(came)
    finally:
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run(down_own(me, name, 'prewarm: its own phone for the maps'), capture_output=True, text=True, env=env, timeout=180, check=False)


def cmd_prewarm(a):
    """canon4.12 (lab 4 L4-0060, B16): do every first-on-state job before a user's first `up`. One ordinary launch per app
    to its first screen, then down: on a new state root that is the base-layer fingerprint and custody record, the runtime
    tree verdict, the generation resource view, the DNS-SD template and the compile cache; per app its content verdicts
    and its readahead record. A launch whose record shows neither custody in use nor a fresh custody record is repeated
    (at most 3 launches per app). Nothing is trusted that a launch would not itself have recorded; every check still runs
    on a miss."""
    if getattr(a, 'maps', False):
        return _map_fill(str(Path(a.app[0]).resolve()), a.runtime, a.timeout)
    cur = read_session()
    if cur and cur.get('state') not in ('ended', 'failed') and supervisor_alive(cur):
        raise Fail('busy', 'A session is live: %s. End it first, then run this again.' % _holder_text(_holder(SS.key(DEVICE), cur)),
                   next=ERR.Step('status', hint='end it first if you started it, then run this again'))   # L4-0247
    me = [sys.executable, '-B', str(Path(CLI_FILE).resolve())]
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    # lab 4 L4-0100: device mode. up/down inherit FROSTLINE_DEVICE; the budget options pass through. The first-touch tracer
    # watches every new process of this user, so with other devices live the order recording is skipped.
    budget = (['--cpus', a.cpus] if getattr(a, 'cpus', None) else []) + (['--slots', str(a.slots)] if getattr(a, 'slots', None) else [])
    runtime = getattr(a, 'runtime', None)   # an iOS beside the default one: its launch only, no record of its app, which is made on the default

    def shared():   # checked right before each traced launch
        return bool(DEVICE) and any(x.get('device') != DEVICE for _, x in live_sessions())
    # #2174: setup's first launches take turns on a team box's build lease (one-time heavy work as a build is: four at once ran
    # past the launch bound and queued no build), given back before the build asks for it; no turn in time: launch anyway
    rows, (lease, turn) = [], _prewarm_turn() if INSTALLED else (None, None)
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
            gen = INSTALLED and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off' and getattr(a, 'cache', 'now') == 'now' and not _cache_impossible()
            wait = a.timeout + (900 if gen else 0)
            up = _prewarm_up(me, '--ephemeral', '--name', name, '--app', str(path), '--minutes', '23' if gen else '10',
                             '--ui-timeout', str(wait), '--timeout', str(wait), *(['--variant', a.variant] if a.variant else []), *(['--runtime', runtime] if runtime else []), *budget,
                             env=dict(env, FROSTLINE_DYLD_CACHE_GENERATE='1' if gen else '0',
                                      **({} if runtime or shared() else {'FROSTLINE_READAHEAD_TRACE': '1'})),   # L4-0081/L4-0100
                             timeout=wait + 120)
            waited, own = round(time.time() - t, 1), None
            if up.get('error') == 'busy' and attempt == 1 and not runtime and (own := _phone_of_this_kit(wait)) is None:
                continue   # the phone that had the machine is gone, or showed no picture in all that time: a start of its own says why
            s = read_session() or {}
            caches = _launch_caches(s.get('app_run'))
            shot = None
            if up.get('ok') and a.shot and i == 0 and attempt == 1:
                subprocess.run([KIT_FRONT, 'look', '--out', os.path.abspath(a.shot)], capture_output=True, env=env, timeout=60)
                shot = a.shot if Path(a.shot).exists() else None
            lsd_wait = _prewarm_lsd_store(s.get('app_run')) if up.get('ok') else None   # canon4.12 r18
            try:
                down = subprocess.run(down_own(me, name, 'prewarm: its own launch'), capture_output=True, text=True, env=env, timeout=180).returncode == 0
            except subprocess.TimeoutExpired:   # on a machine that busy the launch's own answer still counts
                down = False
            caches['lsd_store'] = lsd_wait
            rows.append(dict({'app': str(path), 'attempt': attempt, 'ok': bool(up.get('ok')), 'seconds': round(time.time() - t, 1),
                              'waited_s': waited,   # until the launch had answered; first_frame_s begins later, with the launch step's own program
                              'first_frame_s': (up.get('boot') or {}).get('first_frame'), 'screenshot': shot,
                              'message': None if up.get('ok') else (up.get('message') or up.get('error') or 'up failed'),
                              # its kind: setup tells the machine's reasons, and somebody's `frostline down`, from the kit's
                              'error': None if up.get('ok') else 'stopped' if up.get('stopped_by') else up.get('error'),
                              'down_ok': down},
                             **({'proved_by': own} if own else {}),
                             **({'limit_s': up.get('limit_s') or wait, 'began': up.get('stage') in ERR.IOS_BEGAN} if up.get('error') == 'timeout' else {}),
                             # a launch refused before iOS: what that means, what to run
                             **({'refused': ERR.PREP_STEP_WORDS[up['step']][0], **{k: up[k] for k in ('next', 'hint', 'or') if up.get(k)}} if up.get('step') in ERR.PREP_STEP_WORDS else {}), **caches))
            # base-layer cache 'custody' = custody used, 'hit' = a verify-cache hit, 'miss' = this launch walked the layer and
            # recorded it; a view 'fallback' (no mount right) is reported, not retried. Anything else (no record yet, a
            # revoked custody) gets one more launch so the user's first `up` is not the one that pays.
            # lab 4 L4-0122: a launch that built the shared cache is followed by one plain launch before the order record:
            # the first launch after a build still did one-time work that the order launch recorded (MEASURED lab 4 turn 29,
            # Ice Cubes: 4.09 GB record, 1.9 GB of whole framework images; 1.43 GB after one more launch)
            built = up.get('ok') and attempt == 1 and (caches.get('dyld_cache') or {}).get('generated')
            if not built and (not up.get('ok') or caches.get('custody') in ('custody', 'hit', 'miss') or not caches):
                break
        if runtime:
            continue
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
    if lease is not None:
        lease.release()
    out = {'ok': all(r['ok'] for r in rows), 'apps': rows, **({'box_turn': turn} if turn else {})}
    if getattr(a, 'cache', 'now') == 'later' and out['ok'] and INSTALLED and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off':
        out['shared_cache'] = _cache_ask(a.app[0], a.variant or '', why='setup')   # canon4.15
    return out


def _prewarm_turn(wait_s=900):
    """(the held build lease or None, how long it waited and behind whom, or None when nothing was shared)"""
    lease, waits, t = _bb().Lease(), [], time.monotonic()
    try:
        got = lease.acquire(wait_s, waits.append)
    except _bb().LeaseError as e:
        return None, {'waited_s': round(time.monotonic() - t, 1), 'taken': False, 'why': str(e)[:200]}
    if got is None:
        return lease.release(), None   # no service, or one without the operation: a personal box
    return lease, {'waited_s': round(time.monotonic() - t, 1), 'taken': True, 'behind': waits[-1][:200]} if waits else None


BG_RECORD = AGENT_ROOT / 'bgcache.json'
BG_STARTING = AGENT_ROOT / 'bgcache.starting'


def _bg_starting():
    # setup returns after spawning the worker, which may not hold BG_LOCK yet. The file names the worker it spawned by pid and
    # pidfs inode (no /proc read: #2134 B').
    try:
        pid, ino = (int(x) for x in BG_STARTING.read_text().split())
        rec = _bg_record()
        return (SS.runs(pid, ino) and rec.get('pid') != pid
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
ADOPT_POLL_S = 5   # a worker that adopts its dead predecessor's live warm-up looks at the session this often
BG_WANT = AGENT_ROOT / 'bgcache.want'   # canon4.24 (lab 3 v52 item 5): a shared-cache build waiting for the lock


BG_HOLDER = AGENT_ROOT / 'bgcache.holder'   # canon4.25: who holds BG_LOCK: {"pid", "ino" (pidfs), "kind": build | reorder | ls, "at"}


def _bg_holder_write(kind, waiting=None):
    """waiting: why the build has not started (a team box: its turn on the box's one build at a time, or the memory it needs)"""
    with contextlib.suppress(OSError):
        tmp = BG_HOLDER.with_name('bgcache.holder.%d' % os.getpid())
        tmp.write_text(json.dumps({'pid': os.getpid(), 'ino': SS.pidfs_inode(os.getpid()), 'kind': kind, 'at': time.time(),
                                   **({'waiting': waiting} if waiting else {})}) + '\n')
        os.replace(tmp, BG_HOLDER)


def _bg_holder_note(**fields: object) -> None:
    """bg-idle (12-18): progress beside this holder's kind and start (None drops it); its own record only"""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        holder = json.loads(BG_HOLDER.read_text())
        new = {k: v for k, v in {**holder, **fields}.items() if v is not None}
        if holder.get('pid') == os.getpid() and new != holder:
            tmp = BG_HOLDER.with_name(f'bgcache.holder.{os.getpid()}')
            tmp.write_text(json.dumps(new) + '\n')
            os.replace(tmp, BG_HOLDER)


def _bg_registering() -> bool:
    """True only while the job that holds BG_LOCK is alive and says it registers apps (kind ls). No label, one that cannot be read or
    one a dead job left: no."""
    try:
        h = json.loads(BG_HOLDER.read_text())
        return _bg_busy() and h.get('kind') == 'ls' and SS.runs(h.get('pid'), h.get('ino'))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _bg_building():
    """canon4.25 (lab 3 v54 item 4): True only while the lock holder is a shared-cache BUILD that is alive. bgcache.json's
    state said 'building' after a build was killed (a kit upgrade, a reboot, down of the background device), and an order-record
    pass that later held the lock (started by a `down`'s kick) then made every build request answer "already running" instead of
    queueing, so the next kit's cache was never built (MEASURED lab 3 v54: 3 times in one round, setup said already running)."""
    if not _bg_busy():
        return False
    try:
        h = json.loads(BG_HOLDER.read_text())
        return h.get('kind') == 'build' and SS.runs(h.get('pid'), h.get('ino'))
    except (OSError, ValueError, TypeError):
        return _bg_record().get('state') == 'building'   # a holder from before canon4.25


def _bg_want_read():
    try:
        return json.loads(BG_WANT.read_text())
    except (OSError, ValueError):
        return None


def _bg_want_write(app, variant, why, preempt: dict[str, str] | None = None):
    try:
        AGENT_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = BG_WANT.with_name('bgcache.want.%d' % os.getpid())
        tmp.write_text(json.dumps({'app': str(app), 'variant': variant or '', 'why': why, 'at': time.time(), **({'preempt': preempt} if preempt else {})}) + '\n')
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
    if _bb().preempt_live(_bg_want_read(), _preempt_alive):   # onboarding-3: queued for its holders' down (_after_down)
        return None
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
    """True while a background build holds BG_LOCK. Only the worker creates it."""
    try:
        fd = os.open(BG_LOCK, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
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


def _cache_worker_env(**settings: str) -> dict[str, str]:
    # These jobs use reserved service devices and private runtime/app inputs.
    env = dict(os.environ, FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable', **settings)
    for key in ('FROSTLINE_DEVICE', 'FROSTLINE_CALLER', 'FROSTLINE_READAHEAD_TRACE'):
        env.pop(key, None)
    return env


def _cache_spawn(app, variant, why, reorder_only=False, ls_only=False, _after_release=False):
    """canon4.15: start `frostline _cache-build` detached (own session; output in STATE/frostline-agent/bgcache.log).
    lab 4 L4-0122: reorder_only = only the order-record pass for the admitted generation (no build launch).
    canon4.24 (lab 3 v52): a build asked for while an order-record/LaunchServices pass holds the lock is queued (BG_WANT); the
    pass gives the lock up before its next recording and starts the build (it used to wait up to 30 min, and launches ran
    uncached meanwhile)."""
    if not reorder_only and not ls_only and (no := _cache_impossible()):   # no launch of minutes for a cache no launch can use, or that fills the disk
        return {'state': 'unavailable', 'uncached': True, 'note': no[0], 'next': no[1]}
    if not _after_release and _bg_busy():
        if not reorder_only and not ls_only and not _bg_building():   # canon4.25: by the holder, not bgcache.json's state
            _bg_want_write(app, variant, why)
            return {'state': 'queued', 'note': 'a background order/LaunchServices pass is yielding to the shared-cache build'}
        return {'state': 'building', 'note': 'a background build is already running'}
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    log = open(AGENT_ROOT / 'bgcache.log', 'ab')
    env = G.worker_env('cache-build', _cache_worker_env())   # a worker of its own: dumpable, holding nothing of its step's
    p = subprocess.Popen([sys.executable, '-B', str(Path(CLI_FILE).resolve()), '_cache-build', '--app', str(app), '--variant', variant,
                          '--why', why] + (['--reorder-only'] if reorder_only else []) + (['--ls-only'] if ls_only else []),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True, env=env)
    log.close()
    if not reorder_only and not ls_only:
        with contextlib.suppress(OSError):
            tmp = BG_STARTING.with_name('bgcache.starting.%d' % os.getpid())
            tmp.write_text('%d %d' % (p.pid, SS.pidfs_inode(p.pid) or 0))
            os.replace(tmp, BG_STARTING)
    return {'state': 'building', 'pid': p.pid, 'log': str(AGENT_ROOT / 'bgcache.log'),
            'cpus': _bg_cpus() if reorder_only or ls_only else cpu_text(_bg_build_cpus())}


def _cache_tries(rec: dict[str, Any]) -> dict[str, int]:
    """REC's builds per generation key that gave no launch a cache. They say something only about the kit and the place they were made with:
    another kit, or the runtime and the views on one file system now, begins at zero. MEASURED 12-23: two failures from before a machine's
    change of layout kept every later phone from asking for a cache that could now be built."""
    where = {'kit': Path(os.path.realpath(str(CFG.home))).name, 'apart': bool(_cache_apart())}
    if rec.get('tries_where') != where:
        rec.update(tries={}, tries_where=where)
    return rec.setdefault('tries', {})


def _cache_lazy(s, a):
    """canon4.15: after an installed launch is ready: no generation matched this launch's view and none is being built ->
    start the background build for that view (Settings, this launch's variant), until two of them gave no launch a cache."""
    if not INSTALLED or os.environ.get('FROSTLINE_DYLD_CACHE', 'on') == 'off':
        return None
    dc = (_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}
    if dc.get('state') == 'admitted' and dc.get('key') in (_bg_record().get('tries') or {}):   # it works: what failed before it is over
        rec = _bg_record()
        _cache_tries(rec).pop(dc['key'], None)
        _bg_write(rec)
    if dc.get('state') != 'not-admitted' or not dc.get('key'):
        return None
    if s.get('xct') and _admitted_shared_cache():   # xct-dyld-cache: a plain build would admit at once and hold the cache lock
        return {'state': 'uncached', 'view': 'xct', 'uncached': True, 'note': 'this XCUITest launch ran uncached: %s' % dc.get('reason')}
    rec = _bg_record()
    if _bb().preempt_live(_bg_want_read(), _preempt_alive):   # onboarding-3: a build a device paused too long waits for its down
        return {'state': 'queued', 'uncached': True, 'note': 'this launch ran without the shared cache; its build resumes when the device goes down'}
    if _bg_building():   # canon4.25: a live build holds the lock (an order pass holding it gets the build queued below)
        return {'state': 'building', 'uncached': True, 'note': 'this launch ran without the shared cache (slower) while it builds'}
    # #2174: a member whose setup started no build has no app in its record: the runtime's Settings, as doctor promises
    app = rec.get('app') if rec.get('app') and Path(rec['app']).is_dir() else _runtime_settings_app()
    if not app or not Path(app).is_dir():
        return None
    tries, last = _cache_tries(rec), (rec.get('result') or {}).get('dyld_cache') or {}
    built = rec.get('finished') or 0
    if (last.get('key'), last.get('state')) == (dc['key'], 'admitted') and (s.get('t_up') or 0) > built and rec.get('built_for_nobody') != built and tries.get(dc['key'], 0) < 2:
        rec['built_for_nobody'] = built   # each build once, however many phones started after it
        tries[dc['key']] = tries.get(dc['key'], 0) + 1   # built, and the launch after it could not take it: no better than a failed one
        _bg_write(rec)
    if tries.get(dc['key'], 0) >= 2:
        refused = {'key': dc['key'], 'reason': _cache_refusal(dc), 'given_up': True}
        return {'state': 'uncached', 'uncached': True, 'next': _cache_refused_next(refused),
                'note': 'two builds of the shared cache did not help: phones work, but each one starts slower and takes about four times the memory '
                        f"({refused['reason']})"}
    return dict(_cache_spawn(str(app), s.get('variant') or '', why='no generation for key %s' % dc['key'][:12]), key=dc['key'][:12])


def _runtime_settings_app(machine=None):
    """the derived runtime's Settings (machine.json's runtime base), the app a shared-cache build launches, or None"""
    try:
        machine = machine or json.loads((R / 'machine.json').read_text())
        return Path(machine['runtime_base']['path']) / 'RuntimeRoot/Applications/Preferences.app'
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cmd_warm_wait(a):
    """Wait for the current kit's shared-cache admission. Start a worker when needed."""
    if not math.isfinite(a.timeout) or a.timeout <= 0:
        raise Fail('usage', '_warm-wait --timeout must be a positive finite number of seconds')
    t0 = time.time()
    deadline = time.monotonic() + a.timeout
    if _admitted_shared_cache() and not _refused_shared_cache():
        return {'ok': True, 'state': 'done', 'dyld_cache': 'admitted', 'seconds': 0}
    problem = 'the shared cache is disabled (FROSTLINE_DYLD_CACHE=off)' if _cache_disabled() else _cache_tools_problem()
    if problem:
        return {'ok': False, 'state': 'failed', 'message': problem}
    if no := _cache_impossible():
        return {'ok': False, 'state': 'failed', 'message': no[0], 'next': no[1]}
    if (refused := _refused_shared_cache()) and refused.get('given_up'):
        return {'ok': False, 'state': 'failed', 'message': f"two builds of the shared cache did not help: {refused['reason']}", 'next': _cache_refused_next(refused)}
    if not (app := _runtime_settings_app()):
        return {'ok': False, 'state': 'failed', 'message': 'no derived runtime'}
    since = a.since or t0
    initial = _bg_record()
    stale = (initial.get('pid'), initial.get('started')) if initial.get('state') in ('done', 'failed') else None

    def request_build():
        requested_at = time.time()
        return _cache_kick_app(str(app)).get('shared_cache'), requested_at

    kick, kicked_at = request_build() if not _bg_starting() else (None, t0)
    retry_at = time.monotonic() + 6
    last = 0
    while (remaining := deadline - time.monotonic()) > 0:
        d = _bg_record()
        if _admitted_shared_cache() and not _refused_shared_cache():
            return {'ok': True, 'state': 'done', 'seconds': round(time.time() - t0, 1), 'dyld_cache': 'admitted',
                    'kick': kick}
        pid, started = d.get('pid'), d.get('started') or 0
        # A queued request may see an earlier worker publish its failure after our first read.
        fresh = started > since - 5 and ((kick or {}).get('state') != 'queued' or started >= kicked_at)
        comes_again = 0 < (d.get('cache_busy') or {}).get(str(CFG.home), 0) <= CACHE_BUSY_RETRIES
        if d.get('state') == 'failed' and d.get('kit') == str(CFG.home) and (pid, started) != stale and fresh and not comes_again:
            return {'ok': False, 'state': 'failed', 'seconds': round(time.time() - t0, 1), 'kick': kick,
                    'message': _cache_failure(d)}
        # A different kit's worker may have held the lock, or a spawned worker may have lost the lock race.
        if retry_at is not None and time.monotonic() >= retry_at and not _bg_building() and not _bg_starting():
            if d.get('state') in ('done', 'failed'):
                stale = (pid, started)
            kick, kicked_at = request_build()
            retry_at = None
        if (HUMAN or os.environ.get('FROSTLINE_WARM_PROGRESS') == '1') and time.time() - last >= 15:
            print('  warming up: %d s (%s)' % (time.time() - t0, d.get('state') or 'starting'), file=sys.stderr, flush=True)
            last = time.time()
        time.sleep(min(3, remaining))
    return {'ok': False, 'state': 'still running', 'seconds': round(time.time() - t0, 1), 'kick': kick,
            'message': ('the shared cache was not admitted within %g s; a busy host can delay the background build. '
                        'Check its progress with frostline wait --for cache-ready') % a.timeout}


def cmd_views_gc(a):
    """canon4.34: the cached resource views an installed kit can use stay; the rest go (frostline_views.py)."""
    import frostline_views as FV
    out = FV.gc_for(CFG, dry_run=a.dry_run)
    return dict(out, ok=not out.get('errors'))


def cmd_cache_kick(a):
    """--app: setup on a set-up state started no build (canon4.24, lab 3 v52 item 5): _cache_kick_app. --after-down: _after_down.
    --retention: the records' retention pass (ports.JobRetention). --build: ports.JobCacheBuild.
    --order-due: ports.JobOrderDue."""
    if [bool(a.app), bool(a.after_down), bool(a.retention), bool(a.build), bool(a.order_due)].count(True) != 1:
        raise Fail('usage', '_cache-kick takes one of --app APP, --after-down, --retention, --build or --order-due')
    if a.order_due:
        return _order_due_now()
    if a.after_down or a.retention:
        if a.after_down:
            return _after_down()
        asked = _cache_unasked()
        return {'ok': True, **({'shared_cache': asked} if asked else {}), 'retention': auto_gc()}
    app = a.app or _runtime_settings_app()   # --build: the runtime's own Settings
    return _cache_kick_app(str(app)) if app else {'ok': False, 'message': 'no derived runtime: frostline setup'}


def _cache_kick_app(app):   # start a build (or queue it behind an order pass); a built generation admits at once and records it
    if not INSTALLED or os.environ.get('FROSTLINE_DYLD_CACHE', 'on') == 'off':
        return {'ok': True, 'skipped': 'shared cache off'}
    # the ordinary phone's, never the last build's variant. MEASURED 12-23: a phone once started with `noservices` made every install after it
    # build for a view no ordinary phone has: 2 minutes, "admitted", and every phone ran without it (2.0 GiB each)
    return {'ok': True, 'shared_cache': _cache_ask(app, '', why='setup (already set up)')}


def _cache_ask(app: str, variant: str, why: str) -> dict[str, Any]:
    """setup's request for the shared cache. Where another one has no place, the one that is there and that launches take is the answer: a disk
    that became full after the build takes nothing from the phones. Two disks do: no launch takes the one that is there any more."""
    if not _cache_apart() and (full := _cache_no_room()) and _admitted_shared_cache() and not _refused_shared_cache():
        return {'state': 'admitted', 'note': f'the shared cache is there; another has no place: {full}'}
    return _cache_spawn(app, variant, why=why)


def _cache_unasked() -> dict[str, Any] | None:
    """An `up --no-wait` answers before its phone is ready, so nobody asks for the shared cache that the phone runs without: a machine whose
    phones all start that way never got one. Asked for in the quiet minute after it (ports.JobRetention), by the rule of a plain `up`
    (_cache_lazy), and only while such a phone is up: after a `down` the machine may be done, or about to be updated. The latest one that
    ran without it counts, not a later one that says nothing of a cache (another iOS, a copy of a phone)."""
    try:
        if _admitted_shared_cache():
            return None
        up = [s for k, s in stored_sessions().items()
              if _session_device(k) not in (BG_DEVICE, LS_DEVICE) and s.get('state') == 'ready' and supervisor_alive(s)
              and ((_launch_caches(own_app_run(s)) or {}).get('dyld_cache') or {}).get('state') == 'not-admitted']
        return _cache_lazy(max(up, key=lambda s: s.get('ready_at') or 0), None) if up else None
    except Exception as error:   # noqa: BLE001 - advisory: the clean-up after it still runs
        return {'error': repr(error)[:200]}


def _after_down():
    """go-port-lifecycle L5: what follows a clean foreground stop outside a developer overlay, started by the core after the stop's
    answer as a detached job (`frostline _cache-kick --after-down`, ports.RuntimeJobs; its output goes to bgjobs.log): an
    order-record pass that left apps pending is due again (lab 4 L4-0122), and the list of
    iOS's own apps is made if the phone could not keep it (_own_apps_after_down). Not the records' retention pass: the next phone often starts at this
    moment, so the core starts that one later (Stopper.tidyUp). Advisory: it answers what it did and never fails."""
    try:
        kick = _cache_reorder_kick()
    except Exception as error:   # noqa: BLE001 - advisory
        kick = {'error': repr(error)[:200]}
    out = {'ok': True, 'after_down': True}
    if kick:
        out['order_records'] = kick
    if not _bg_busy() and (nxt := _bg_yield_to_build()):   # onboarding-3: the build a device paused, queued for this down
        out['shared_cache'] = nxt   # its own start of Settings makes the list of iOS's own apps too, and there is one lock for both
    else:
        try:
            if made := _own_apps_after_down():
                out['own_apps'] = made
        except Exception as error:   # noqa: BLE001 - advisory
            out['own_apps'] = {'error': repr(error)[:200]}
    return out


def _bg_launch(argv, env, timeout, stdin=None, cancel=None):
    return _bb().run(argv, env, timeout, stdin, cancel)   # cancel: a threading.Event that ends the command (a killed build)


CORE_LOST_RETRIES = 2   # BUG-cache-build-under-load: automatic retries of a build that failed only because the core was unreachable
CACHE_BUSY_RETRIES = 2   # ... and of one that never had the shared cache to itself (frostline_bgbuild.was_busy)


def _bg_cache_diagnostics(up, dc, exit_status, error, stdout, stderr, app_run):
    def tail(text):
        return [line[-400:] for line in text.strip().splitlines()[-8:] if line.strip()]

    builder = []
    if app_run:   # the warm-up app's run dir is a guest write root: no link, no FIFO (it held the build lease), bounded
        import frostline_runs as FRU
        builder = tail(FRU.read_guest_file(Path(app_run) / 'dyld-cache-builder.log', 8192, tail=True).decode('utf-8', 'replace'))
    output = {'stdout': tail(stdout), 'stderr': tail(stderr), 'builder': builder}
    reason = (dc.get('reason') or error or up.get('message') or up.get('error')
              or (builder[-1] if builder else None)
              or (output['stderr'][-1] if exit_status and output['stderr'] else None)
              or ('build launch exited %s without admitting the shared cache' % exit_status if exit_status else
                  'the launch reached first UI but did not record a shared cache admission' if up.get('ok') else
                  'the build launch returned no shared cache result'))
    return _bb().explain(' '.join(str(reason).split())[:400]), output


def _same_cache_build(session: dict[str, Any], cli: str, app: str, variant: str) -> str | None:
    sid = session.get('id')
    if (not isinstance(sid, str) or not re.fullmatch(r'bgcache-\d{8}T\d{6}', sid)
            or session.get('state') not in (*BOOTING_STATES, 'ready')   # 'launching' too: a stopped worker's warm-up (lab 3 12-08)
            or (session.get('app') or {}).get('source') != app or session.get('variant', '') != variant
            or not supervisor_alive(session)):
        return None
    return sid if session.get('supervisor_cli') == cli else None   # as the supervisor recorded it: hidepid hides its /proc


BG_OOM_POLL_S = 3   # how often a running build's launch unit is looked at for the kernel's memory kill
BG_LAUNCH_RETRIES = 3   # a build launch refused for a moment (the device's launch lock held, the core restarting) goes again
BG_RETRY_PAUSE_S = 30   # ... after this long, in which a same-kit warm-up holding the lock is looked for and watched instead


def _bg_waiting(why):
    print('%s shared-cache build: %s' % (time.strftime('%H:%M:%S'), why), flush=True)
    _bg_holder_write('build', waiting=why)


def cmd_cache_build(a):
    """canon4.15 (hidden): build the shared cache in the background: one launch of APP on the reserved device `bgcache` with
    generation on (run.py builds and publishes the generation atomically before the app starts, then the app checks that it
    admits), then down. One build at a time (BG_LOCK); the record says what happened (frostline device list shows the device)."""
    fd = os.open(BG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {'ok': True, 'skipped': 'another background build is running'}
    _bg_holder_write('ls' if getattr(a, 'ls_only', False) else 'reorder' if getattr(a, 'reorder_only', False) else 'build')   # canon4.25
    rec = _bg_record()
    me = [sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', BG_DEVICE]
    env = _cache_worker_env(FROSTLINE_DYLD_CACHE_GENERATE='1', FROSTLINE_BACKGROUND_BUILD='1')
    if getattr(a, 'ls_only', False):   # canon4.19 goal 4: the queued LaunchServices preps
        done = _bg_ls_drain(env)
        _bg_holder_write('reorder')   # nothing is registered from here on: an `up` does not wait for this pass (_ls_prep_wait)
        key = ((rec.get('result') or {}).get('dyld_cache') or {}).get('key') if rec.get('state') == 'done' else None
        rows = _bg_reorder(me, {k: v for k, v in env.items() if k != 'FROSTLINE_DYLD_CACHE_GENERATE'}, key) if key and done and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off' else None
        if rows is not None:
            rec = _bg_record(); rec.update(reorder=rows, reorder_pending=_reorder_pending(rows)); _bg_write(rec)
        out = {'ok': True, 'own_apps': _own_apps_note(), 'ls_prep': done, 'reorder': rows, 'restale': None if BG_WANT.exists() else _bg_restale_drain(me, env)}
        os.close(fd)   # canon4.24: the lock goes before a queued build starts
        out['yielded_to_build'] = _bg_yield_to_build()
        return out
    if getattr(a, 'reorder_only', False):   # lab 4 L4-0122: a pending order-record pass for the admitted generation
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
        kbd = None if BG_WANT.exists() else _bg_keyboard(me, env)   # lab 6: missing or stale first-keyboard profile
        if kbd is not None:
            rec = _bg_record()
            rec.update(keyboard=kbd)
            _bg_write(rec)
            out['keyboard'] = kbd
        os.close(fd)   # canon4.24: the lock goes before a queued build starts
        out['yielded_to_build'] = _bg_yield_to_build()
        return out
    with contextlib.suppress(OSError):   # canon4.24: this build is the queued one (or supersedes it)
        BG_WANT.unlink()
    rec.update(state='building', pid=os.getpid(), kit=str(CFG.home), app=a.app, variant=a.variant, why=a.why, started=time.time(), finished=None, result=None,
               frozen_s=0, exit_status=None)
    _bg_write(rec)

    silent: list[str] = []   # what the store said when it did not answer within the wait

    def read_background_session() -> dict[str, Any]:
        try:
            return SS.retry(lambda: SS.read(BG_DEVICE)) or {}   # ruling 1: a core that cannot be reached is waited for
        except SS.SessionStoreError as e:   # past the bound the build still runs its `down` and writes its record
            silent.append(str(e))
            print('%s frostline-core did not answer in %d s: %s' % (time.strftime('%H:%M:%S'), SS.RESUME_WAIT_S, e), flush=True)
            return {}

    def adopt(sid: str) -> tuple[str, str, int | None, str | None, dict[str, Any], bool]:
        """The same kit's warm-up is already live on bgcache, but its worker is gone (this worker holds the lock). Nobody else
        reads its outcome, so this worker keeps the lock, watches that session to its end (or the bound `up` has), and then
        runs the normal tail below: caches, admission, tries and a done or failed record. REVIEW-1559 B1."""
        start = read_background_session()
        end = start.get('bound_end') if isinstance(start.get('bound_end'), (int, float)) else None
        deadline = min(time.time() + 1700, end + 120) if end else time.time() + 1700
        live = True
        while time.time() < deadline:
            try:
                s = SS.read(BG_DEVICE) or {}
            except SS.SessionStoreError:   # ... and is never "the warm-up ended"
                time.sleep(ADOPT_POLL_S)
                continue
            if s.get('id') != sid or s.get('state') in ('ended', 'failed') or not supervisor_alive(s):
                live = False
                break
            if s.get('state') == 'ready' and (_launch_caches(own_app_run(s)).get('dyld_cache') or {}).get('state') == 'admitted':
                return '', '', None, None, {'ok': True}, True   # admitted: the tail takes the session down now, as the worker's own `up` would
            time.sleep(ADOPT_POLL_S)
        why = ('the warm-up %s (started by an earlier worker) did not end within its bound' if live else
               'the warm-up %s (started by an earlier worker) ended without admitting the shared cache') % sid
        return '', '', None, None, {'ok': False, 'message': why}, live

    app = str(Path(a.app).resolve())
    adopted = _same_cache_build(read_background_session(), me[2], app, a.variant)

    import threading

    cancel = threading.Event()   # the build's launch is ended (its unit was killed for memory)
    oom: dict[str, Any] = {}
    lease = None
    watchdog_stop = threading.Event()   # set when this build ends: the thread must not outlive the worker's lock (REVIEW-1559 r2)

    def watchdog():   # a foreground launch that died while it held the freeze must not stall the build
        while not watchdog_stop.wait(5):
            try:   # canon4.37.9 (setup 4c): every CPU, the quarter while a foreground launch is before its first screen
                _bg_release_if_due()   # both read sessions: a core restart must not end this thread
                n = _bg_retune()
                if n:
                    print('%s build cpus: %d processes to %s' % (time.strftime('%H:%M:%S'), n, cpu_text(_bg_build_cpus())), flush=True)
            except Exception as e:   # noqa: BLE001 - the CPU list never ends a build
                print('%s build cpus: %r' % (time.strftime('%H:%M:%S'), e), flush=True)
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        t = time.time()
        name = 'bgcache-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime())
        still_live = True
        if adopted:
            name = adopted
            stdout, stderr, up_exit, error, up, still_live = adopt(adopted)
        else:
            lease, why = _bb().take(_bg_waiting)   # this box's one build at a time, with the memory it needs (team box)
            _bg_holder_write('build')   # no longer waiting
            if why:
                stdout, stderr, up_exit, error, up, still_live = '', '', EXIT['error'], why, {'ok': False, 'message': why}, False
            else:
                def oom_watch():   # the kernel killed the unit: the build ends as failed at once, it does not wait out its timeout
                    while not watchdog_stop.wait(BG_OOM_POLL_S):
                        try:
                            s = SS.read(BG_DEVICE) or {}
                            kill = _bb().oom_kill(s, FC._unit_cgroup_dir()) if s.get('id') == name else None
                        except Exception:   # noqa: BLE001 - a read that fails is looked at again
                            continue
                        if kill:
                            oom.update(kill)
                            cancel.set()
                            return
                threading.Thread(target=oom_watch, daemon=True).start()
                # Apple's Settings also has the icons of the system's questions drawn: the first question on this machine finds them (question_icons.m)
                asked = dict(env, FROSTLINE_DRAW_QUESTION_ICONS='1') if Path(a.app).name == 'Preferences.app' else env
                for attempt in range(BG_LAUNCH_RETRIES + 1):   # 12-08 lab 4/lab 3: a launch refused for a moment no longer fails the build
                    stdout, stderr, up_exit, error = _bg_launch([*me, *_UP_STEP], asked, 1700, stdin=_up_request(
                        '--ephemeral', '--name', name, '--app', a.app, '--minutes', '23', '--ui-timeout', '1500',
                        '--timeout', '1500', '--cpus', cpu_text(_bg_build_cpus()), *(['--variant', a.variant] if a.variant else [])), cancel=cancel)
                    try:
                        up = json.loads(stdout.strip().splitlines()[-1])
                        if not isinstance(up, dict):
                            up = {}
                    except (ValueError, IndexError):
                        up = {'ok': False}
                    # busy: a stopped worker's warm-up (an installer's) holds bgcache; the core restarting: nothing was sent
                    err, msg = up.get('error'), str(up.get('message'))
                    if oom or not (err == 'busy' or (err == 'service_restarting' and msg != 'stop requested')
                                   or (err == 'internal' and 'service is restarting' in msg)):
                        break
                    last = attempt == BG_LAUNCH_RETRIES
                    end = time.monotonic() + (0 if up.get('session') or last else BG_RETRY_PAUSE_S)   # a named warm-up: adopted or final
                    while not (sid := _same_cache_build(read_background_session(), me[2], app, a.variant)) and time.monotonic() < end:
                        time.sleep(ADOPT_POLL_S)
                    if sid or up.get('session') or last:
                        if sid:
                            name = adopted = sid
                            stdout, stderr, up_exit, error, up, still_live = adopt(sid)
                        break
                if not oom:   # the unit may have been killed just before the watch looked: the stop hook's record says so
                    with contextlib.suppress(Exception):
                        oom.update(_bb().oom_kill(read_background_session(), FC._unit_cgroup_dir()) or {})
        bs = read_background_session()
        app_run = own_app_run(bs) if bs.get('id') == name else None
        before = _launch_caches(app_run)
        if still_live and up.get('ok'):
            _icons_drawn(app_run)   # Settings is up and nobody waits: its icons are kept for every phone of this runtime (run.py icon_set)
        if still_live:
            down = down_own(me, name, 'cache build: its own launch')
            _, down_stderr, down_exit, down_error = _bg_launch(down, env, 240)
            if down_exit != 0 and silent and read_background_session().get('id') == name:   # the core is back
                _, down_stderr, down_exit, down_error = _bg_launch(down, env, 240)
        else:   # the adopted session already ended by itself
            down_stderr, down_exit, down_error = '', 0, None
        if silent and not app_run and (bs := read_background_session()).get('id') == name:
            app_run = own_app_run(bs)
        # Teardown can flush the final native record. Use this session's saved path even after down.
        caches = _launch_caches(app_run) or before
        dc = caches.get('dyld_cache') or {}
        reason, tail = _bg_cache_diagnostics(up, dc, up_exit, error, stdout, stderr, app_run)
        if oom and dc.get('state') != 'admitted':
            reason = _bb().oom_text(oom)   # an explicit end: the kernel's memory limit, said with the numbers
        missing = _cache_tools_problem() if up.get('ok') and not dc and 'nodyldcache' not in (a.variant or '').split('+') else None
        rec = _bg_record()
        ok = dc.get('state') == 'admitted'
        lost, kit = rec.pop('core_lost', None) or {}, str(CFG.home)
        n = lost.pop(kit, 0) + 1   # builds in a row the core failed, not the build (a build that did not lose it resets the count)
        stopped = (up.get('message') or up.get('error')) == 'stop requested'
        if ok or oom or stopped or not (silent or up.get('error') == 'service_restarting' or (up.get('error') == 'internal' and 'SessionStoreError' in str(up.get('message')))):
            n = 0
        if n or lost:
            rec['core_lost'] = dict(lost, **({kit: n} if n else {}))
        waited = (rec.pop('cache_busy', None) or {}).get(kit, 0)
        busy = waited + 1 if not (ok or oom or stopped or n) and _bb().was_busy(dc) else 0
        if busy:
            rec['cache_busy'] = {kit: busy}
        if dc.get('key') and not ok and not stopped and not 0 < n <= CORE_LOST_RETRIES and not 0 < busy <= CACHE_BUSY_RETRIES:   # lab 4 t95: a stopped build is no try
            tries = _cache_tries(rec)   # one that was admitted counts only when no launch can take it (_cache_lazy)
            tries[dc['key']] = tries.get(dc['key'], 0) + 1
        if silent and not ok:
            reason = 'frostline-core did not answer for %d s during this build; warm-up %s was %s. %s' % (SS.RESUME_WAIT_S, name, 'taken down' if down_exit == 0 else 'not taken down (its `down` failed): it ends by itself within its 23 minutes', reason or '')
        if n:   # BUG-cache-build-under-load: no try and a retry, twice per kit (then it counts); _bg_yield_to_build starts it below
            if n <= CORE_LOST_RETRIES and not BG_WANT.exists() and not _admitted_shared_cache():   # never over a queued build
                _bg_want_write(a.app, a.variant, 'retry: frostline-core was unreachable during the last build')
            reason = '%s; %s' % ((reason or '').rstrip('. '), 'a build is queued' if n <= CORE_LOST_RETRIES else 'no retry left: frostline setup starts one')
        if busy:   # it comes again, also when a cache is there by now: its start takes that one, and then the passes after a build run
            if busy <= CACHE_BUSY_RETRIES and not BG_WANT.exists():
                _bg_want_write(a.app, a.variant, 'retry: the shared cache was in use by another start for the whole of the last build')
            reason = '%s; %s' % (reason, 'a build is queued' if busy <= CACHE_BUSY_RETRIES else 'no retry left: frostline setup starts one')
        rec.update(state='done' if ok else 'failed', finished=time.time(), seconds=round(time.time() - t, 1),
                   exit_status=0 if ok else EXIT['error'],
                   result={'up_ok': bool(up.get('ok')), 'dyld_cache': dc, 'build_s': caches.get('dyld_cache_build_s'),
                           'exit_status': up_exit, 'up_error': up.get('error'), 'output_tail': tail, 'message': None if ok else (missing or reason),
                           **(CACHE_TOOLS_REPAIR.said() if missing else {}),
                           'down_exit_status': down_exit,
                           **({'down_error': down_error or down_stderr.strip()[-400:]} if down_exit != 0 else {})})
        if ok:
            rec.pop('stale_heal', None)   # a later return to a stale generation heals again
        _bg_write(rec)
        if lease is not None:   # the box's build is over: the next member's goes now, not after this account's order passes
            lease.release()
            lease = None
        if not ok:   # after the lease (SEC-3120 F2: the prune can take minutes)
            _bg_heal_after_build(rec, dc, a.app, a.variant)
            _bg_write(rec)
        elif INSTALLED and (gone := _bb().clear_replaced()):   # the retired kit's cache, which this one was made from, and its view
            rec['cleared'] = gone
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
            _bg_holder_write('reorder')   # a failed build goes straight to the order records below: not under the label ls
            rec = _bg_record()
        # lab 6: the first-keyboard profile of the generation just admitted. After the LaunchServices preps (REVIEW-1547 #1): an `up` of
        # an app added during the build waits for its prep, and it must not also wait for this pass
        if ok and not BG_WANT.exists():
            _bg_holder_write('reorder')
            kbd = _bg_keyboard(me, env)
            if kbd is not None:
                rec = _bg_record()
                rec.update(keyboard=kbd)
                _bg_write(rec)
        if not BG_WANT.exists() and _bg_restale_drain(me, env) is not None:
            rec = _bg_record()
        # canon4.24 (lab 3 v52/v53): a build (the next kit's key) queued while this build's order pass ran goes next: the pass asks before
        # each recording (_order_held)
    finally:
        watchdog_stop.set()
        if lease is not None:
            lease.release()
        os.close(fd)
    nxt = _bg_yield_to_build()
    return {'ok': ok, 'shared_cache': rec, 'yielded_to_build': nxt}


def _bg_heal_after_build(rec, dc, app, variant):
    """frostline_bgbuild.heal_stale on the reason the cache recorded (dc), never the combined message, which can end in a line of the
    guest-written builder log; a healed key queues the build again unless one is queued already (F6)."""
    if healed := _bb().heal_stale(rec, str(CFG.home), dc.get('key'), dc.get('reason')):
        rec['healed'] = healed
        if not BG_WANT.exists():
            _bg_want_write(app, variant, 'retry: the store dropped the published generation whose view was built again')
    return healed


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


# No foreground session live, started, changed or ended for this long before a hidden recording. 300 s is a judgement, no measured optimum.
# A recording first throws the app's files and the whole shared cache out of memory, so whoever starts a phone during it reads them from the
# disk again. MEASURED lab 4, 12-23, reads held to what its disk is sold with (100 MB/s, 500 reads a second): `up` 24.1 s instead of 9.4,
# 1.1 GB read. With 20 s (L4-0122) that was likely: on one box in two days, 6 of the 10 pauses longer than 20 s ended within the next 40 s,
# none of the 4 longer than 60 s. Waiting costs little: a record only helps a start whose files are not in memory (replay_order's warm_skip).
REORDER_QUIET_S = 300
REORDER_LOAD_MAX = 0.75   # L4-0143; 0 = off


def _fg_quiet() -> tuple[bool, float, str]:
    """lab 4 L4-0122: (quiet, last foreground session activity): quiet = no foreground session live and none of their session
    files written in the last REORDER_QUIET_S s.
    lab 4 L4-0143: and the host's 1-minute load per usable CPU at most REORDER_LOAD_MAX (the bound that made
    `add` keep a provisional record, ORDER_LOAD_MAX). The pass recorded under any CPU load, so beside a looping
    compile it re-recorded the provisional records `add` had just queued: each recording a slow second launch that slowed the
    next `add`'s warm launch (MEASURED lab 4 turn 44: first frame 15.0 -> 23.0 s at load 8.4) and was then discarded.
    The third value says why not."""
    if REORDER_LOAD_MAX > 0:
        try:
            if (load := os.getloadavg()[0] / max(1, len(os.sched_getaffinity(0)))) > REORDER_LOAD_MAX:
                return False, time.time(), f'load {load:.1f} per CPU, over {REORDER_LOAD_MAX:g}'
        except (OSError, AttributeError):
            pass
    last, live = 0.0, []
    try:
        sessions = stored_sessions()
    except SS.SessionStoreError:   # no answer is never a quiet host
        return False, time.time(), 'the session store did not answer'
    for s in sessions.values():
        if s.get('device') == BG_DEVICE or _free_standby(s):   # #3334: an unclaimed standby idles (its claim is a foreground start)
            continue
        if s.get('state') not in ('ended', 'failed') and supervisor_alive(s):
            live.append(str(s.get('device') or 'solo'))
        last = max(last, _session_touched(s))
    if live:
        return False, time.time(), 'devices are up: ' + ', '.join(sorted(live)[:4])
    ago = time.time() - last
    return ago >= REORDER_QUIET_S, last, f'a device was in use {ago:.0f} s ago, a recording waits for {REORDER_QUIET_S} s without one'


class _ForegroundSince:
    """is_set() once a foreground session has started, changed or ended since T, or a standby was claimed; no answer from the session store is
    never a quiet host. Once set it stays set: what gave way is recorded again. Shaped as the `cancel` of _bg_launch, which asks every 2 s"""
    def __init__(self, t: float) -> None:
        self.t, self.seen = t, False

    def is_set(self) -> bool:
        if not self.seen:
            try:
                self.seen = any(x.get('device') != BG_DEVICE and not _free_standby(x) and self.t - 1 <= max(
                    _session_touched(x), (x.get('standby') or {}).get('claimed_at') or 0) for x in stored_sessions().values())
            except SS.SessionStoreError:
                self.seen = True
        return self.seen


BG_DUE = AGENT_ROOT / 'bgcache.due'   # a recording is due: {"at", "why", "quiet_s"}. The core looks once a minute (Stopper.StartDue)


def _order_due(at: float, why: str) -> dict[str, Any]:
    """note that recordings are due AT. Nobody waits for it: no process, no lock"""
    due = {'at': round(at, 1), 'why': why, 'quiet_s': REORDER_QUIET_S}   # quiet_s: by how much the core moves it while a device is up
    with contextlib.suppress(OSError):
        AGENT_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = BG_DUE.with_name(f'bgcache.due.{os.getpid()}')
        tmp.write_text(json.dumps(due) + '\n')
        os.replace(tmp, BG_DUE)
    return dict(due, state='due')


def _order_held() -> str | None:
    """asked by the pass before each recording: why none may begin now, or None. On a host that is not quiet it notes when to look again,
    and the pass ends. It used to wait here with BG_LOCK held, for up to 1800 s"""
    if BG_WANT.exists():   # canon4.24: a queued shared-cache build goes first
        return 'a shared-cache build is queued'
    quiet, last, why = _fg_quiet()
    if quiet:
        return None
    _order_due(last + REORDER_QUIET_S, why)
    return why


def _order_work() -> tuple[str, str, str, list[str]] | None:
    """(app, variant, why, what for) of the recordings an order pass would take now, or None. Reads only"""
    rec = _bg_record()
    app, variant = rec.get('app') or '', rec.get('variant') or ''
    if rec.get('state') == 'done' and rec.get('reorder_pending'):
        n = [Path(str(x)).name for x in rec['reorder_pending']]
        return app, variant, 'reorder pending (%d apps)' % len(n), n
    # lab 4 L4-0133. w2-prewarm-order: not for items the pass leaves to their app's next launch (key 'none', _bg_restale_items);
    # they started a job that did nothing at every `down` (team box 12-07: two of 12-05, of app copies not launched since)
    stale = [x for x in _order_stale() if x.get('key') != 'none']
    if stale:
        return stale[0]['app'], stale[0].get('variant') or '', 'stale order records (%d)' % len(stale), [Path(str(x['app'])).name for x in stale]
    why = _kbd_needed()   # lab 6: an install whose generation was admitted before this kit recorded keyboards
    return (app, variant, 'first-keyboard profile ' + why, ['the first keyboard']) if why else None


def _order_due_now() -> dict[str, Any]:
    """`_cache-kick --order-due`, started by the core when the noted time has come: the order pass on a quiet host, else a later time"""
    work = _order_work() if INSTALLED and os.environ.get('FROSTLINE_BG_REORDER', 'on') != 'off' else None
    if work is None:
        with contextlib.suppress(OSError):
            BG_DUE.unlink()
        return {'ok': True, 'order_records': None}
    if _bg_busy() or BG_WANT.exists():
        return {'ok': True, 'order_records': _order_due(time.time() + REORDER_QUIET_S, 'another background job goes first')}
    if _order_held():
        return {'ok': True, 'order_records': _bg_due()}
    with contextlib.suppress(OSError):   # before the pass: one that fails is not started again every minute
        BG_DUE.unlink()
    return {'ok': True, 'order_records': _cache_spawn(work[0], work[1], why=work[2], reorder_only=True)}


def _bg_due() -> dict[str, Any] | None:
    """for `status` and `wait`: the recordings that are due, and when {at, in_s, why, apps}; None for none"""
    try:
        due = json.loads(BG_DUE.read_text())
        at = float(due['at'])
        work = _order_work()
    except (OSError, ValueError, LookupError, TypeError):   # what is due is a remark: it never breaks `status`
        return None
    return {'at': at, 'in_s': round(max(0.0, at - time.time())), 'why': str(due.get('why') or ''), 'apps': work[3]} if work else None


def _bg_progress(done: int, total: int, app: object, skipped: int = 0) -> None:
    """bg-idle (12-18): DONE of TOTAL looked at (SKIPPED of them already current), APP now; began (this pass's start): wait's eta"""
    began = None
    with contextlib.suppress(OSError, ValueError, LookupError, TypeError):
        began = done and json.loads(BG_HOLDER.read_text())['progress']['began']
    _bg_holder_note(progress={'done': done, 'total': total, 'skipped': skipped, 'app': Path(str(app)).name, 'began': began or round(time.time(), 1)})


def _cache_reorder_kick():
    """lab 4 L4-0122: after a foreground `down` (and an `add`): when an order-record pass left apps pending, note when their recording is due,
    REORDER_QUIET_S after the last foreground session. The core starts it then. A pass that runs now notes what it leaves itself."""
    if not INSTALLED or DEVICE == BG_DEVICE or os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off' or _bg_busy():
        return None
    work = _order_work()
    if work is None:
        with contextlib.suppress(OSError):
            BG_DUE.unlink()
        return None
    return dict(_order_due(_fg_quiet()[1] + REORDER_QUIET_S, work[2]), apps=work[3])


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
        _bg_holder_note(progress=None)
        with contextlib.suppress(OSError):
            gen_rec.unlink()


def _bg_reorder_apps(me, env, ra, gen_dir, gen_seeds):
    """lab 4 L4-0122: _bg_reorder's per-app pass (gen_seeds: a seed record naming the admitted generation's files)"""
    rows = []
    try:
        apps = H.list_apps(CFG)
    except Exception as error:   # noqa: BLE001 - advisory work, never fails the build record
        return [{'error': repr(error)[:200]}]
    apps = _setup_order_apps() + list(apps)   # canon4.21 goal 3: setup's first app (Settings), whose record setup deferred
    launched, setup = _order_launches(), {str(Path(x['path']).resolve()) for x in _setup_order_apps()}   # w2-prewarm-order: only apps a
    # caller launched recently (None: no launch log yet, all), and setup's deferred app while it has no record (_order_check queues none)
    idle = list(dict.fromkeys(p for p in (str(Path(x['path']).resolve()) for x in apps) if launched is not None and p not in launched and not (
        p in setup and not (ra / (readahead_order_key(p, None) + '.order.marshal')).exists())))
    apps = [x for x in apps if str(Path(x['path']).resolve()) not in idle]
    skipped = 0
    for i, app in enumerate(apps):
        path = Path(app['path']).resolve()
        _bg_progress(i, len(apps), path, skipped)
        rp = ra / (readahead_order_key(str(path), None) + '.order.marshal')
        try:
            old = rp.read_bytes()
            rec = marshal.loads(old)
        except (OSError, EOFError, ValueError, TypeError):
            old, rec = None, {}   # L4-0122: no record (a discarded or failed one before): record it too
        if _maps_gen(rec, gen_dir):
            skipped += 1
            continue

        def recheck(rp=rp):   # L4-0141: recorded meanwhile (prewarm, a foreground re-record)?
            try:
                return 'maps the generation now' if _maps_gen(marshal.loads(rp.read_bytes()), gen_dir) else None
            except (OSError, EOFError, ValueError, TypeError):
                return None
        row = _bg_record_one(me, env, rp, old, path, None, gen_seeds, recheck=recheck)
        rows.append({k: row.get(k) for k in ('app', 'ok', 'seconds', 'order', 'coverage', 'discarded', 'skipped', 'message', 'current')})
        if row.get('skipped'):
            rows += [{'app': str(Path(x['path']).resolve()), 'skipped': row['skipped']} for x in apps[apps.index(app) + 1:]]
            break
    rows += [{'app': p, 'idle': 'not launched in %g days' % (ORDER_RECENT_S / 86400)} for p in idle]   # not pending (_reorder_pending)
    return rows


def _maps_gen(rec, gen_dir):
    """lab 4 L4-0122/L4-0141: an order record (v2) that has an entry inside the generation directory"""
    return any(isinstance(e, (list, tuple)) and len(e) == 7 and str(e[1]).startswith(gen_dir) for e in (rec or {}).get('order') or ())


def _bg_record_one(me, env, rp, old, path, variant, gen_seeds, recheck=None):
    """lab 4 L4-0122 (factored out by L4-0133): one background order recording of PATH (VARIANT), only on a quiet host (_order_held). One a
    foreground session interrupted is discarded and due again; its record is put back as it was (OLD bytes, or none).
    L4-0141: recheck() runs before the recording; a reason (str) means the record no longer needs one (a foreground launch re-recorded it, or
    a prewarm, while this pass ran), so nothing is recorded."""
    if not _runs_elsewhere(variant) and (needs := _too_new_here(path)):   # with no launch log yet the pass takes every filed app
        return {'app': str(path), 'ok': True, 'current': f'needs iOS {needs}: not recorded on the default one'}
    if held := _order_held():
        return {'app': str(path), 'skipped': held}
    # L4-0141: a pass can run for minutes: check again before a recording launch. MEASURED turn 41: Wikipedia was recorded a second time after
    # the foreground launch had
    why = recheck() if recheck else None
    if why:
        return {'app': str(path), 'ok': True, 'current': why}
    t = time.time()
    row = _prewarm_order(me, env, path, argparse.Namespace(variant=variant or None, timeout=400), ['--cpus', _bg_cpus()],
                         extra_seeds=gen_seeds, taken=(taken := _ForegroundSince(t)))
    # any foreground session record written since the recording started (started, ended or live), or the recording gave way
    if not taken.is_set() and not _kbd_foreground_since(t):
        return row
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
    _order_held()   # notes when it is due again, also after a start that no `down` follows
    return dict(row, discarded='a foreground session started while recording')


# ---- first keyboard (lab 6, 11-24) ---------------------------------------------------------------------------------------
# A cold device's first keyboard faulted 0.69 s of the CoreGlyphs catalog and 0.12 s of the shared cache on the app's main thread
# (first post-key reply 1.286 s). Those pages are shared by every app's keyboard, so they are recorded once per runtime and
# shared-cache generation, from the runtime's own Settings (no file of ours, no app of the user's), and the boot replay reads
# them first (readahead.py boot-replay). Recorded on the background device on a quiet host, after a generation is admitted
# and after a foreground `down` that finds the profile missing; at most KBD_TRIES recordings per generation.

KBD_TRIES = 2
# MEASURED lab 3 (11-25), first try: 3 s settle, keyboard daemon prewarm off, 1.5 s tail -> 149.6 MB (114 MB shared cache, 8.4 MB
# CoreGlyphs, ConversationKit): the daemon's whole start, Settings' late launch work and its search results were in the window.
# The daemon is prewarmed at first UI in every default launch, so it starts before the window here too.
KBD_SETTLE_S = 8.0   # after first UI: the launch's late work and the keyboard daemon prewarm finish before the window opens
# Second try on lab 3: `type` waits for the field to stay still, so Settings' search results for the typed letter were recorded too
# (53-115 MB between captures). The window now ends at the first reply that shows the key: what a first key waits for.
KBD_ECHO_S = 10.0    # the most the pass waits for the key to show in the field
KBD_LAST = '.kbd-last.json'


def _kbd_target() -> tuple[Path, str, str, Path] | None:
    """(profile path, runtime receipt, generation key, Settings app) for the generation the active kit admitted, else None"""
    ra = readahead_dir()
    if ra is None or not INSTALLED:
        return None
    key = _admitted_shared_cache()
    if not key:
        return None
    try:
        machine = json.loads((R / 'machine.json').read_text())
        runtime = machine['runtime_base']['receipt_sha256']
        app = Path(machine['runtime_base']['path']) / 'RuntimeRoot/Applications/Preferences.app'
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(runtime, str) or not re.fullmatch(r'[0-9a-f]{64}', runtime) or not (app / 'Info.plist').is_file():
        return None
    return ra / _ra().kbd_name(runtime, key), runtime, key, app


def _kbd_last() -> dict[str, Any]:
    try:
        d = json.loads((readahead_dir() / KBD_LAST).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _kbd_needed() -> str | None:
    """why the first-keyboard profile of the admitted generation needs recording, or None (current, gave up, or no target)"""
    if os.environ.get('FROSTLINE_READAHEAD_KBD', 'on') == 'off':
        return None
    t = _kbd_target()
    if t is None:
        return None
    why = _ra().kbd_current(t[0], t[1], t[2])
    if why is None:
        return None
    last = _kbd_last()
    if last.get('generation') == t[2] and int(last.get('tries') or 0) >= KBD_TRIES:
        return None
    return why


def _kbd_field(nodes: list[dict[str, Any]] | None) -> list[float] | None:
    """the centre of the first visible text input of a ui-tree (Settings: its search field)"""
    for n in nodes or ():
        c = n.get('c')
        cls = str(n.get('cls') or '').lower()
        if n.get('vis') is False or not c or n.get('secure'):
            continue
        if n.get('field') or 'textfield' in cls or 'searchfield' in cls:
            return c
    return None


def _kbd_foreground_since(t: float) -> bool:
    """a foreground session record was written since T (started, ended or live)"""
    return any(_session_touched(x) >= t - 1 and x.get('device') != BG_DEVICE for x in stored_sessions().values())


def _kbd_echo(nodes: list[dict[str, Any]] | None, text: str) -> bool:
    """a visible text input of a ui-tree holds TEXT (the first key reached the field)"""
    for n in nodes or ():
        cls = str(n.get('cls') or '').lower()
        if n.get('vis') is False or not (n.get('field') or 'textfield' in cls or 'searchfield' in cls):
            continue
        if any(str(n.get(k) or '').strip().lower() == text for k in ('value', 'text')):
            return True
    return False


def _bg_keyboard(me: list[str], env: dict[str, str]) -> dict[str, Any] | None:
    """record the first-keyboard profile of the admitted generation when it is missing or stale (see the block comment)"""
    why = _kbd_needed()
    if why is None:
        return None
    target = _kbd_target()
    if target is None:
        return None
    path, runtime, key, app = target
    if _ls_pending():   # REVIEW-1547 #1: queued LaunchServices preps go first (an `up` waits for them); a later kick records
        return {'skipped': 'LaunchServices preps are queued'}
    if held := _order_held():
        return {'skipped': held}
    last = _kbd_last()
    tries = (int(last.get('tries') or 0) if last.get('generation') == key else 0) + 1
    row: dict[str, Any] = {'generation': key, 'tries': tries, 'why': why, 'started': time.time()}
    _ra_json_edit(KBD_LAST[:-5], lambda _: dict(row, state='recording'), dict)
    drop = ('FROSTLINE_DYLD_CACHE_GENERATE', 'FROSTLINE_READAHEAD_TRACE', 'FROSTLINE_CALLER')
    env = {k: v for k, v in env.items() if k not in drop}
    name = 'kbd-' + time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    out, _, rc, err = _bg_launch([*me, *_UP_STEP], env, 520, stdin=_up_request(
        '--ephemeral', '--name', name, '--app', str(app), '--minutes', '10', '--timeout', '400', '--ui-timeout', '400', '--cpus', _bg_cpus()))
    try:
        try:
            up = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            up = {}
        if not up.get('ok'):
            row.update(result={'refused': 'Settings did not reach its first screen', 'exit_status': rc, 'error': err,
                               'up': {k: up.get(k) for k in ('error', 'message') if up.get(k)}})
            return row
        try:
            prefix = (SS.read(BG_DEVICE) or {})['prefix']
        except (OSError, KeyError, TypeError):
            prefix = None
        time.sleep(KBD_SETTLE_S)
        tree_out, _, _, _ = _bg_launch(via_front(me, ['look', '--raw']), env, 90)
        try:
            point = _kbd_field(json.loads(tree_out.strip().splitlines()[-1]).get('nodes'))
        except (ValueError, IndexError, AttributeError):
            point = None
        if not prefix or not point:
            row.update(result={'refused': 'no session prefix' if not prefix else 'no text field on the first screen'})
            return row
        roots = [CFG.protected / 'dyld' / key] + [R / p for p in _ra().BOOT_CACHE_DIRS] + [CFG.home]
        window = _ra().KeyboardWindow(prefix, roots)
        row['window_start'] = window.start()
        _, _, tap_rc, _ = _bg_launch(via_front(me, ['tap', str(round(point[0], 1)), str(round(point[1], 1))]), env, 60)
        _, _, key_rc, _ = _bg_launch(via_front(me, ['key', 'a']), env, 60)
        echo, until = None, time.monotonic() + KBD_ECHO_S
        while not tap_rc and not key_rc and echo is None and time.monotonic() < until:
            out, _, _, _ = _bg_launch(via_front(me, ['look', '--raw']), env, 30)
            try:
                echo = _kbd_echo(json.loads(out.strip().splitlines()[-1]).get('nodes'), 'a') or None
            except (ValueError, IndexError, AttributeError):
                echo = None
        # no keyboard came up, or the key never showed: the window is not a first keyboard, and nothing is written
        failed = (f'tap exit {tap_rc}, key exit {key_rc}' if tap_rc or key_rc else
                  None if echo else f'the key did not show within {KBD_ECHO_S:g} s')
        res = window.finish(None if failed else path, runtime, key)
        if failed:
            res['refused'] = failed
        row.update(result=res)
        return row
    finally:
        _bg_launch(down_own(me, name, 'first-keyboard profile: its own launch'), env, 180)
        row.update(finished=time.time(), seconds=round(time.time() - row['started'], 1),
                   state='done' if dict(row.get('result') or {}).get('written') else 'failed')
        # REVIEW-1547 #2: a foreground session that started, ended or ran meanwhile ended this pass (_bg_stop_recording) or shared
        # the host with it: that run is no try, as a stopped build is none (the order pass checks the same session files)
        if row['state'] != 'done' and _kbd_foreground_since(row['started']):
            row.update(state='interrupted', tries=row['tries'] - 1)
        _ra_json_edit(KBD_LAST[:-5], lambda _: row, dict)


def _bg_restale(me, env):
    """lab 4 L4-0133: record again, on the background device, the order records foreground launches queued as stale
    (_order_check), grouped by the generation they admitted (its cache files are eviction seeds, as in L4-0122); an item of an
    older generation is judged and recorded against the admitted one, which the next launch maps (MEASURED 4.38.38: judged
    against its old key, a record the order pass had just taken looked stale: one more launch, old seeds, still stale). An item is
    dropped once its record is current (here, or by a prewarm meanwhile), its app is gone, or its recording failed on its own;
    one the host kept busy or a foreground session interrupted stays queued and is due again."""
    env = {k: v for k, v in env.items() if k not in ('FROSTLINE_DYLD_CACHE_GENERATE', 'FROSTLINE_READAHEAD_TRACE')}
    rows, tried = [], set()
    while True:   # items queued while this pass recorded are taken too
        items = [x for x in _order_stale_edit(lambda items: items) if (x.get('app'), x.get('variant') or '', x.get('key')) not in tried]
        if not items or any(r.get('skipped') for r in rows):
            break
        tried |= {(x.get('app'), x.get('variant') or '', x.get('key')) for x in items}
        rows += _bg_restale_items(me, env, items)
    if not rows:
        return None
    done = {(r['app'], r.get('variant') or '') for r in rows if r.get('dropped')}
    _order_stale_edit(lambda cur: [x for x in cur if (x.get('app'), x.get('variant') or '') not in done])
    return rows


def _bg_restale_items(me, env, items):
    rows, now, ra = [], _admitted_shared_cache(), readahead_dir()   # the generation the active kit admitted (as _kbd_target); None: items keep theirs
    items = [dict(x, key=now, rekeyed_from=x['key'][:12]) if now and x.get('key') != now and re.fullmatch(r'[0-9a-f]{64}', str(x.get('key'))) else x for x in items]
    for key in dict.fromkeys(x.get('key') for x in items) if ra else ():   # SEC-3454 F2: records off since this pass began
        if key == 'none':   # L4-0140: queued by an uncached launch; the background device maps the cache, so the app's next
            continue        # foreground launch records it (_order_fg_record), in the state it actually runs in
        group = [x for x in items if x.get('key') == key]

        def run(gen_seeds, group=group, key=key):
            out = []
            for i, it in enumerate(group):
                path, variant = Path(it['app']), it.get('variant') or ''
                _bg_progress(i, len(group), path)
                rp = ra / (readahead_order_key(str(path), variant or None) + '.order.marshal')
                if not path.is_dir():
                    out.append({'app': str(path), 'variant': variant, 'dropped': 'app gone'})
                    continue
                f = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                if not f['stale']:
                    out.append({'app': str(path), 'variant': variant, 'dropped': 'current', 'rekeyed_from': it.get('rekeyed_from')})
                    continue
                old = None
                with contextlib.suppress(OSError):
                    old = rp.read_bytes()

                def recheck(rp=rp, key=key):   # L4-0141: current by now (the app's foreground re-record, a prewarm)?
                    f = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                    return None if f['stale'] else 'current by now'
                row = _bg_record_one(me, env, rp, old, path, variant, gen_seeds, recheck=recheck)
                after = _ra().freshness(str(rp), str(CFG.protected / 'dyld'), key) if rp.exists() else {'stale': 'missing'}
                row = dict({k: row.get(k) for k in ('app', 'ok', 'seconds', 'coverage', 'discarded', 'skipped', 'message', 'current')}, rekeyed_from=it.get('rekeyed_from'),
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


def _icons_drawn(app_run: str | None, limit: float = 90.0) -> dict | None:
    """wait until this launch of Settings has kept the runtime's drawn icons (run.py icons_look, about 20 s after its start) and those of the
    system's questions if it was asked for them (questions_look), at most LIMIT s. -> what its record says of the first, or None when it takes no part"""
    import frostline_runs as FRU
    end = time.monotonic() + limit
    while app_run:
        record = FRU.read_guest_json(Path(app_run) / 'result.json') or {}
        icons, questions = record.get('icons'), record.get('question_icons') or {}
        if not icons or icons.get('done') and not (questions.get('drawing') and 'drawn' not in questions) or time.monotonic() > end:
            return icons
        time.sleep(1)
    return None


def _prewarm_lsd_store(app_run, limit=240.0):
    """canon4.12 r18: when this launch seeded the hosted lsd's system store (run.py lsd_system_store source 'seed'), wait until
    run.py's keeper saved it (<cache>/complete.json), at most `limit` s. Returns {'source', 'waited_s', 'saved'} or None."""
    try:
        import frostline_runs as FRU
        st = (FRU.read_guest_json(Path(app_run) / 'result.json') or {}).get('lsd_system_store') or {}
    except TypeError:
        return None
    if st.get('source') != 'seed' or not st.get('cache'):
        return {'source': st.get('source')} if st else None
    t0, done = time.time(), Path(st['cache']) / 'complete.json'
    while not done.is_file() and time.time() - t0 < limit:
        time.sleep(2)
    return {'source': 'seed', 'waited_s': round(time.time() - t0, 1), 'saved': done.is_file()}


def _trace_end(stop: Path, within: float = 20.0) -> None:
    """end the first-touch tracer that polls STOP, without a record, and wait until it is gone. A launch killed before its session record named
    the tracer leaves nobody who aborts it: it polled on to TRACE_DEADLINE (240 s), every later recording waited for it, and then it wrote its
    record over the one the pass had put back. One past first UI writes its record seconds later in the same way"""
    abort = Path(str(stop) + '.abort')
    with contextlib.suppress(OSError):
        abort.touch()
    end = time.monotonic() + within
    while (pids := _readahead_tracers(stop=stop)) and time.monotonic() < end + 5:
        if time.monotonic() >= end:   # it is past its last look at STOP.abort and writes for longer than this
            for pid in pids:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
        time.sleep(0.1)
    for x in (stop, abort):
        with contextlib.suppress(OSError):
            x.unlink()


def _readahead_tracers(records=None, stop: 'Path | None' = None):
    """canon4.12 r7: pids of this user's running first-touch tracers (exact argv match on readahead.py trace).
    lab 4 L4-0143: with RECORDS (order-record paths), only the tracers writing one of them (argv[3], the record a tracer writes).
    Every tracer was waited on, so an `add` under load waited for the background pass's recording of another app (MEASURED lab 4
    turn 44: the order step 10.3 s after its own tracer had exited; the build stream's 29.8 s at load 5.6).
    With STOP, only the tracer that polls that path (argv[4])."""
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
                if (want is None or (len(argv) > i + 1 and argv[i + 1] in want)) and (stop is None or str(stop).encode() in argv[i + 2:i + 3]):
                    out.append(int(d))
    return out


ORDER_UNCOVERED_MAX = 0.25   # lab 4 L4-0117: see _prewarm_order
ORDER_FOREIGN_WAIT_S = 30.0   # lab 4 L4-0143: see _prewarm_order.settle
ORDER_TAKEN = 'somebody started a phone: the recording gave way'


ORDER_BUDGET_S = 20.0     # lab 4 L4-0140
ORDER_LOAD_MAX = 0.75     # loadavg(1 min) per usable CPU


def _order_over_budget(warm_row):
    """lab 4 L4-0140 (root task 3): why the dedicated order-recording launch would blow `add`'s budget, or None. It is a second
    cold launch after the warm one; under host CPU load (a CI job, a compile) both are slow (MEASURED build VM, canon4.20: add
    11.8 s -> 182-255 s beside a niced compile). Over budget when the host's 1-minute load per usable CPU is above
    ORDER_LOAD_MAX, or the warm launch's first frame took longer than ORDER_BUDGET_S."""
    if os.environ.get('FROSTLINE_BG_REORDER', 'on') == 'off':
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


def _prewarm_order(me, env, path, a, budget=(), extra_seeds=(), taken: '_ForegroundSince | None' = None):
    """lab 4 L4-0081: one recording launch for the first-touch order. The files the earlier launches recorded are evicted
    from the page cache first (posix_fadvise DONTNEED: clean, unmapped pages of files this user can read; no root), so
    the tracer sees them become resident in the order this launch first touches them, as after a cache drop.
    TAKEN (the background pass, a _ForegroundSince): somebody started a phone. Asked before each eviction and each launch, and while the
    launch runs. The pass asked for a quiet host only once, before all of this, and settle() alone can wait 30 s for the tracer of a phone
    that just started; the `up` of that phone had found no recording to stop. MEASURED lab 4, 12-23: the second recording began on top of
    a relaunch, which took 4.8 s instead of 1.2."""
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
        words = ['--ephemeral', '--name', oname, '--app', str(path), '--timeout', str(a.timeout), '--ui-timeout', str(a.timeout),
                 '--minutes', '10', *(['--variant', a.variant] if a.variant else []), *budget]
        traced, stop = dict(env, FROSTLINE_READAHEAD_TRACE='1'), ra / f'.trace-{oname}.stop'
        if taken is None:
            p = _run_up(me, *words, capture_output=True, timeout=a.timeout + 120, env=traced)
            said, erred = p.stdout, p.stderr
        else:
            traced['FROSTLINE_READAHEAD_TRACE_STOP'] = str(stop)
            said, erred, _, _ = _bg_launch([*me, *_UP_STEP], traced, a.timeout + 120, stdin=_up_request(*words), cancel=taken)
        try:
            up = json.loads(said.strip().splitlines()[-1])
        except (ValueError, IndexError):
            up = {'ok': False, 'message': (erred or said)[-300:]}
        stats = None
        for _ in range(60):   # the tracer writes TAIL s after first UI
            if taken is not None and taken.is_set():
                up = {'ok': False, 'message': ORDER_TAKEN}
                break
            try:
                with open(ra / (order + '.order.marshal'), 'rb') as f:
                    rec = marshal.load(f)
                if rec.get('recorded', 0) >= t1:
                    stats = rec.get('stats')
                    break
            except (OSError, EOFError, ValueError, TypeError, AttributeError):
                pass
            time.sleep(0.5)
        if taken is not None and stats is None:   # it gave way, or no record came: nothing of this launch writes one after this
            _trace_end(stop)   # before the `down`: it takes most of a CPU, and somebody's phone starts now
        d = subprocess.run(down_own(me, oname, 'prewarm: its own order launch'), capture_output=True, text=True, env=env, timeout=180)
        if taken is not None and stats is None:
            with contextlib.suppress(OSError):
                stop.unlink()   # the supervisor makes it at first UI, after the tracer went too
            with contextlib.suppress(OSError):
                (RUNS / oname).rmdir()   # only an empty one, of an `up` killed before it began (as up_effects.begin)
        return up, stats, d

    seeds = settle()
    if taken is not None and taken.is_set():
        return dict(row, message=ORDER_TAKEN)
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
            if taken is not None and taken.is_set():   # a record made of files found warm is none: the pass records once more when it is quiet
                up, stats = dict[str, Any](ok=False, message=ORDER_TAKEN), None
            else:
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


def cmd_ls_prep(a):
    """lab 2 C58: one services launch of APP that seeds the LaunchServices store (first time per runtime) and keeps APP's
    registration with it (run.py, lsd-store/app-<key>), then down; the first `up APP --variant services` then neither seeds nor
    registers. One prep at a time (LS_LOCK); on the reserved device `bgls`, at the background build's CPUs."""
    app = Path(a.app).expanduser()
    if not app.is_dir():   # an app name from `frostline app list`
        app = Path(next((i['path'] for i in H.list_apps(CFG) if a.app in (i.get('name'), Path(i['path']).stem)), a.app))
    app = app.resolve()
    if not (app / 'Info.plist').is_file():
        raise Fail('usage', 'not an app: %s' % app, next=ERR.Step('app', 'list', hint='it takes an app name, or an .app directory'))
    if _ls_kept(app):
        return {'ok': True, 'app': str(app), 'kept': _ls_kept(app), 'skipped': 'already kept'}
    fd = os.open(LS_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {'ok': True, 'skipped': 'another LaunchServices prep is running'}
    t = time.time()
    me = [sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', LS_DEVICE]
    env = _cache_worker_env(FROSTLINE_BACKGROUND_BUILD='1')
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
    for x in stored_sessions(True).values():
        if x.get('device') in (BG_DEVICE, LS_DEVICE) and str(x.get('id', '')).startswith('lsprep-') and supervisor_alive(x):
            return x
    return None


def _ls_prep_wait(a, deadline=None):
    """canon4.20 goal 4: an `up` of an app that gets the services, while the background LaunchServices prep is launching
    (`add` queued it), waits for that prep instead of racing it. Racing, the foreground launch froze the prep mid-seed and
    seeded the store again itself: MEASURED canon4.19 fresh VMs, `up iSH` right after `add`: 169.8 s, one 300 s timeout; after
    the prep (~185 s after `add`): 22.0-23.5 s. A prep only queued (behind the cache build, not launched) is not waited for: the
    foreground launch pauses the build and seeds once. Returns what it did (session field ls_prep_wait) or None."""
    if not INSTALLED or not getattr(a, 'app', None):
        return None
    tokens = set((a.variant or '').split('+'))
    if {'noservices', 'xct'} & tokens:
        return None
    app = Path(a.app).resolve()
    if _ls_kept(app):
        return None
    if 'services' not in tokens and not _app_needs_services(app):
        return None
    # canon4.20 r4: the drain `add` spawns takes seconds to write its lsprep session (MEASURED fresh VM r2v1: `up iSH` 1 s after
    # `add` saw no live prep and raced it, 172.6 s). A prep counts as running while this app is still queued and the background
    # job says it is the drain. Behind a build or an order-record pass the app is only queued, and the launch registers it itself: an
    # order pass registers nothing (MEASURED 12-22 on a busy box, 4.38.48, when one still waited for a quiet host with the lock held: `up`
    # right after `add` waited 299.9 s for it and then failed; registering the app itself, it takes 17 s).
    def running():
        if _ls_prep_live():
            return True
        return str(app) in _ls_pending() and _bg_registering()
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


def _app_needs_services(app):
    """canon4.19: why an added app needs the hosted services (canon4.18's File Provider rule), else None"""
    import plistlib
    for ex in sorted(Path(app).glob('PlugIns/*.appex')):
        try:
            point = (plistlib.loads((ex / 'Info.plist').read_bytes()).get('NSExtension') or {}).get('NSExtensionPointIdentifier')
        except Exception:   # noqa: BLE001 - unreadable plists count as no need
            continue
        if point == 'com.apple.fileprovider-nonui':
            return 'File Provider extension %s' % ex.name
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
    me = [sys.executable, '-B', str(Path(CLI_FILE).resolve()), '--device', BG_DEVICE]
    env = dict(env); env.pop('FROSTLINE_DYLD_CACHE_GENERATE', None)
    if not _ls_pending():   # else the first of them makes the list by its own start, without saved data
        _bg_holder_write('own-apps')   # it registers no app: an `up` does not wait for it, and ends it (_ls_prep_wait, _bg_stop_recording)
        _own_apps_make(me, env)
        _bg_holder_write('ls')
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


OWN_APPS = AGENT_ROOT / 'own-apps.json'   # the list of iOS's own apps that is wanted: {store, runtime, app, kit, due, tries, said}
OWN_APPS_TRIES = 2       # starts of one iOS that kept none, per kit; then the person's own starts make it as before
OWN_APPS_WAIT_S = 15     # after the `down`: who starts the next phone at once is not disturbed
OWN_APPS_ROOM_GB = 1.1   # as a standby (frostline_warm_pool.STANDBY_COST_GB)


def _own_apps_note() -> dict[str, Any]:
    try:
        d = json.loads(OWN_APPS.read_text())
        return d if {'store', 'runtime', 'app'} <= set(d) and isinstance(d.get('tries'), dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _own_apps_write(row: dict[str, Any]) -> None:
    AGENT_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = OWN_APPS.with_name('own-apps.json.%d' % os.getpid())
    tmp.write_text(json.dumps(row) + '\n')
    os.replace(tmp, OWN_APPS)


def _own_apps_after_down() -> dict[str, Any] | None:
    """A start without a kept list of iOS's own apps makes one, 20 s of its time, and keeps it only when no saved app data came into its home
    (run.py lsd_system_store_start: the next phones of this account trust the list). So where every app has saved data, each start paid for it
    again: other accounts after an update, an update without its first start. This `down` asks the background worker for one start without saved data.
    The same start has the icons of the system's questions drawn, once an app came that may ask one and they were not there (_question_icons_missing)."""
    s = read_session() or {}
    if not INSTALLED or DEVICE in (BG_DEVICE, LS_DEVICE) or s.get('state') not in ('ended', 'failed'):
        return None
    key, icons = _own_apps_missing(s), _question_icons_missing(s)
    if not key and not icons:
        return None
    runtime = next((t[len('runtime.'):] for t in (s.get('variant') or '').split('+') if t.startswith('runtime.')), None)
    app = H.runtime_layer(CFG, runtime)
    app = app and app / 'RuntimeRoot/Applications/Preferences.app'
    if not app or not (app / 'Info.plist').is_file():
        return {'skipped': 'no Settings of this iOS'}
    was, kit = _own_apps_note(), Path(os.path.realpath(CFG.home)).name
    tries = was['tries'] if was.get('kit') == kit else {}
    if tries.get(runtime or '', 0) >= OWN_APPS_TRIES:   # by iOS, not by the key: a guest can write the record that names it
        return {'skipped': 'its last quiet starts kept none'}
    _own_apps_write({'store': key, 'runtime': runtime, 'app': str(app), 'kit': kit, 'due': True, 'tries': tries,
                     'asked': s.get('ended') or time.time(), **({'icons': icons} if icons else {})})   # when the phone was gone: this job begins later than an `up` typed right after the `down`
    return _cache_spawn(app, '', why="the list of iOS's own apps" if key else "the icons of the system's questions", ls_only=True)   # a job that runs already makes the list by its own start


def _phone_started_since(t: float) -> bool:
    return any(x.get('device') not in (BG_DEVICE, LS_DEVICE) and not _free_standby(x)
               and max(x.get('t_up') or 0, (x.get('standby') or {}).get('claimed_at') or 0) >= t for x in stored_sessions().values())


def _own_apps_make(me: list[str], env: dict[str, str]) -> dict[str, Any] | None:
    """the list _own_apps_after_down asked for: one start of iOS's own Settings without saved data, on the worker's device. A person's phone goes
    first: one that starts before it calls it off, one that starts during it ends it (_bg_stop_recording). Neither is a try; the next `down` asks again"""
    want = _own_apps_note()
    if not want.get('due'):
        return None
    t0, said = time.time(), 'kept meanwhile'
    asked = min(want.get('asked') or t0, t0)   # the `down`: this worker needs a moment to begin, and `down` then `up` in one line does not wait
    icons = want.get('icons')

    def all_kept() -> bool:
        return (not want['store'] or _own_apps_kept(want['store'])) and (not icons or _question_icons_kept(icons))
    if not all_kept():
        while not (called := _phone_started_since(asked)) and time.time() - t0 < OWN_APPS_WAIT_S:
            time.sleep(1)
        room, facts = _pool_memory(OWN_APPS_ROOM_GB)
        said = 'a phone started' if called else None if room else facts['why']
    if said is None:
        name = 'prewarm-%s-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime()), (want['store'] or (icons or '')[-6:])[:6])   # install.sh KIT_JOBS: an update ends it
        drawing = dict(env, FROSTLINE_DRAW_QUESTION_ICONS='1') if icons else env   # launch.py: this Settings asks for them all (question_icons.m)
        out, _, _, _ = _bg_launch([*me, *_UP_STEP], drawing, 520, stdin=_up_request(
            '--ephemeral', '--name', name, '--app', want['app'], '--minutes', '10', '--timeout', '400', '--ui-timeout', '400', '--cpus', _bg_cpus(),
            *(['--runtime', want['runtime']] if want['runtime'] else [])))
        try:
            up = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            up = {}

        def ended() -> bool:   # by that `up` (it ends this start before it writes a record of its own), or by an update
            s = SS.read(BG_DEVICE) or {}
            return s.get('id') == name and bool(s.get('stop_by'))
        until = time.time() + (120 if up.get('ok') else 0)   # Settings shows before lsd's list is saved, and before the icons are drawn
        while not (kept := all_kept()) and not ended() and time.time() < until:
            time.sleep(1)
        called = bool(up.get('stopped_by')) or ended()
        _bg_launch(down_own(me, name, "the list of iOS's own apps: its own launch"), env, 180)
        said = 'kept' if kept else 'ended' if called else up.get('message') or 'its start kept none'
        if not kept and not called:
            want['tries'][want['runtime'] or ''] = want['tries'].get(want['runtime'] or '', 0) + 1
    row = dict(want, due=False, said=str(said)[:300], seconds=round(time.time() - t0, 1), at=round(time.time()))
    _own_apps_write(row)
    return row


def _ls_prep_once(app, me, env):
    t = time.time()
    name = 'lsprep-%s' % time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    p = _run_up(me, '--ephemeral', '--name', name, '--app', str(app),
                '--minutes', '10', '--ui-timeout', '400', '--timeout', '600', '--cpus', _bg_cpus(), '--variant', 'services',
                capture_output=True, env=env, timeout=900)
    try:
        up = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        up = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
    # A launch that did not come up is looked at once: it may have registered the app before it failed. More looks find nothing (any
    # foreground `up` stops this device: _bg_stop_recording), and the next try is due (MEASURED 12-22: 90 s lost here, and by the `up`
    # that waited for this prep).
    kept, deadline = _ls_kept(app, t), time.time() + (90 if up.get('ok') else 0)
    while not kept and time.time() < deadline:
        time.sleep(1)
        kept = _ls_kept(app, t)
    subprocess.run(down_own(me, name, 'services prep: its own launch'), capture_output=True, env=env, timeout=300)
    return {'ok': bool(kept), 'app': str(app), 'kept': kept, 'up_ok': bool(up.get('ok')), 'seconds': round(time.time() - t, 1),
            'message': None if kept else (up.get('message') or 'no kept registration')}


def _core_step_only(name, also=False):
    """REVIEW-1787 B1: a step of the core's own verbs (core_role "step" in the catalog) is nobody's to type, whoever they are"""
    assert name in NAMES.CORE_STEPS, name
    if not (CORE_STEP or also):
        raise Fail('usage', 'unknown command %s' % name, next=ERR.Step('help'))


_UP_STEP = ('_runtime', 'up')


def _up_request(*argv: object) -> str:  # the runtime's own launch (cache build, prewarm, LS prep, keyboard job): `boot.run`
    return json.dumps({'v': 1, 'method': 'boot.run', 'spec': {'words': [str(x) for x in argv]}})


def _run_up(me: list[str], *argv: object, **kw: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
    return subprocess.run([*me, *_UP_STEP], input=_up_request(*argv), text=True, **kw)


def _prepared(action: str, state: dict[str, Any], a: dict[str, Any]) -> dict[str, Any]:
    """bet2: the core's prepared devices of this device (Go lifecycle Prepared): `take` one in place of a relaunch, or `refill`"""
    own = a.get('arguments') or state.get('launch_variant') is not None or state.get('launch_status_bar_time') is not None
    try:
        return SS._call('prepared-' + action, SS.key(DEVICE), doc={'clear_state': bool(a.get('clearState')), 'plain': not own})
    except OSError as e:
        return {'swapped': False, 'why': f'not taken ({e})'}


def cmd_relaunch(a):
    """the live session's app restarted for a flow step (launchApp, openLink): in this process, as the caller the flow runs for (REVIEW-1799 B2: through
    the front it would reach the core as the service user, with no account to act for)"""
    from frostline_commands import lifecycle

    return lifecycle.relaunch(a, CommandHost(globals(), entry_file=CLI_FILE))


def cmd_runtime(a):
    from frostline_commands import lifecycle

    return lifecycle.serve(a, CommandHost(globals(), entry_file=CLI_FILE), sys.stdin)


def _record_io(a, words):
    """the take's private folder, from the identity the core wrote in it (FROSTLINE_CORE_IO_DIR: the core's own): its session and
    instance bind the recorder and its worker to this take, a.out is the folder the recorder writes; the worker keeps its parent's gate"""
    core_io = os.environ.pop('FROSTLINE_CORE_IO_DIR', '')
    try:
        work = Path(core_io)
        parent = (R / 'core-io').resolve(strict=True)
        st = work.lstat()
        if ((GATED and os.environ.get('FROSTLINE_RECORD_WORKER') != '1') or os.geteuid() != os.getuid()
                or not work.name.startswith('take-') or work.parent != parent
                or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o700):
            raise ValueError('invalid private caller I/O directory')
        output = work / 'output'
        info = output.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('invalid private recording directory')
        identity_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(work / 'identity.json', identity_flags), 'rb') as handle:
            st = os.fstat(handle.fileno())
            identity_bytes = handle.read(4097) if stat.S_ISREG(st.st_mode) else b''
        identity = json.loads(identity_bytes)
        if (st.st_uid != os.getuid() or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o600
                or len(identity_bytes) > 4096 or not isinstance(identity, dict)
                or identity.get('boot_id') != _boot_id()
                or not isinstance(identity.get('instance'), str) or not identity['instance']
                or not isinstance(identity.get('session_id'), str) or not identity['session_id']):
            raise ValueError('invalid private recording identity')
    except (OSError, ValueError):
        _refuse('record', ('invalid private recording directory', _THROUGH_THE_COMMAND))
    a.core_record_session, a.core_record_instance = identity['session_id'], identity['instance']
    a.core_record_work, a.core_record_words = str(work), words
    a.out = str(output)


def cmd_record_capture(a):
    """`_record-capture start|run` (core-only: the take's capture, which the Go verb asks for after it has judged the words):
    start launches the recorder detached and answers once it writes, run is a take to its end in this process (it is also the
    detached recorder itself). The take's private folder is the core's; the verb, its checks, --stop and --status are Go's."""
    from frostline_commands import capture

    _core_step_only('_record-capture', a.phase == 'run' and os.environ.get('FROSTLINE_RECORD_WORKER') == '1')
    try:
        words = json.loads(a.argv)
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words) or {'--background', '--stop', '--status'} & set(words):
            raise ValueError(a.argv)
        args = _parse_dispatch(['record', *words])
    except (ValueError, SystemExit):
        raise Fail('usage', 'the capture step is asked with the words of one take', next=ERR.Step('record', '--help'))
    args.background, args.stop, args.status = a.phase == 'start', False, False
    _record_io(args, words)
    return capture.record(args, CommandHost(globals(), entry_file=CLI_FILE))


def cmd_pool_refill(a):
    """the warm pool's refill: only the core runs it, after its stop tail asked (Go hostfacts requestRefill)"""
    _core_step_only('_pool-refill')
    log = os.open(STATE / 'pool-refill.log', os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
    os.dup2(log, 1)   # the core keeps none of a refill's output: the device's log does
    os.dup2(log, 2)
    os.close(log)
    return _pool_refill(a)


def cmd_warm_app(a):
    from frostline_commands import lifecycle

    _core_step_only('_warm-app')
    return lifecycle.warm_app(a, CommandHost(globals(), entry_file=CLI_FILE))


def warm_shots_dir():
    return R / 'shots'


def cmd_trust(a):
    """`device trust CERT` and `device untrust CERT|HEX|--all`: manage the selected device's development roots. A running session
    keeps its original trust store. (`frostline status` lists the roots: trusted_roots.)"""
    import trust_roots as trm
    try:
        roots_dir = trm.device_roots(R, _DEV_ARG or DEVICE)
    except (OSError, ValueError) as error:
        raise Fail('usage', str(error), next=ERR.Step('device', 'list')) from None
    s0 = read_session()
    live = s0 if s0 and s0.get('state') not in ('ended', 'failed') and s0.get('prefix') and supervisor_alive(s0) else None
    home = Path(live['prefix']) / 'Users' / 'runner' if live else None
    if live and live.get('device') != DEVICE:
        raise Fail('permission', 'The live session does not belong to the selected device.', next=ERR.Step('device', 'list'))
    if home:
        try:
            trm.device_store(home)
        except (OSError, ValueError) as error:
            raise Fail('permission', str(error), next=ERR.start_again()) from None

    def in_device(path):
        # lab 5 r17: is the root filed in the live device's store under the subject the device looks up? (the file the
        # device reads, not the device's own answer)
        try:
            return trm.filed(home, Path(path).read_bytes()) if home else None
        except OSError:
            return None
    try:
        if a.cmd == 'device trust':
            cert = trm.der_from(Path(a.certificate).expanduser().read_bytes())
            info = trm.add(roots_dir, cert)
            out = {'ok': True, 'added': info, 'next': ERR.Step('app', 'list', hint='the next up of one of these apps trusts it; status then lists it under trusted_roots')}
            odd = trm.unmeasured_types(cert)
            if odd:   # lab 5 r17: never say a plain ok for a subject whose filing was not compared with the device
                out['warning_subject'] = ('this root\'s subject uses %s, a string type whose handling by the device was never measured: '
                                          'it is filed as written and the device may not find it (the app then reports an invalid '
                                          'certificate). Reissue the root with UTF8String or PrintableString names if that happens' % ', '.join(odd))
            if live:
                out['in_device'] = in_device(info['path'])
                out['next'] = ERR.start_again(why='the device that is up keeps the store it started with')
            if not info['self_issued']:
                out['warning'] = 'not self-issued: trusted as an anchor anyway (as simctl does)'
            return out
        if a.all == bool(a.certificate):
            raise Fail('usage', 'device untrust needs a certificate file or 8+ hex digits of its sha256, or --all',
                       next=ERR.Step('status', hint='trusted_roots lists them'))
        if a.all:
            removed = [trm.remove(roots_dir, r['sha256']) for r in trm.listing(roots_dir) if 'error' not in r]
            return {'ok': True, 'removed': removed}
        target = a.certificate
        if Path(target).expanduser().is_file():
            target = trm.describe(trm.der_from(Path(target).expanduser().read_bytes()))['sha256']
        return {'ok': True, 'removed': trm.remove(roots_dir, target)}
    except (OSError, ValueError) as error:
        raise Fail('usage', '%s: %s' % (a.cmd, error))


def kit_version():
    """canon4.34: the kit's version and pins, and where the GPL source of the Darling fork it carries is (stack/SOURCE-OFFER.json).
    lab 4 L4-0189 (dogfood 4.34 #9): `release` (canon 4.34) is what users compare with the download; `version` stays the recipe
    format (4.12.0, now `format`; canon4.35.1: `version` = the release number); an unfilled `where` (a TODO) is replaced."""
    home = Path(os.environ.get('FROSTLINE_HOME') or Path(CLI_FILE).resolve().parents[2])
    release = FC.kit_release(home)
    # canon4.35.1 (root, team box): `version` is the release number (4.35), as users compare it with the download; the recipe
    # format (4.12.0, which never moves) is `format`. Nothing reads `version` from this output (frostline_update reads the kit files).
    out = {'ok': True, 'cmd': 'version', 'release': release, 'version': release.split()[-1] if release else None}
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


PRIVATE_PATHS: dict[str, str] = {}   # a private path the core handed this call (its I/O folder) -> the path the caller named, for the answer


def _core_io(a):
    """`flow` takes its files from the core's private I/O folder (FROSTLINE_CORE_IO_DIR, one per call): the caller's own paths
    survive only in messages (PRIVATE_PATHS maps the private ones back)."""
    global FLOW_CORE_TREE, FLOW_BOUNDED
    a._member_app_snapshot = None   # provenance from this invocation, never parsed from argv
    a._core_registry_app = None
    if a.cmd != 'flow':
        return
    core_io = os.environ.pop('FROSTLINE_CORE_IO_DIR', '')
    if not core_io:   # the flow engine is a step of the core's `flow`: it takes the caller's files from the core's run folder
        _refuse('flow', ('flow runs through the installed frostline command', ERR.Step('test', 'flow', '--help')))
    try:
        work = Path(core_io)
        parent = (R / 'core-io').resolve(strict=True)
        st = work.lstat()
        if (GATED or os.geteuid() != os.getuid()
                or not work.name.startswith('archive-') or work.parent != parent
                or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o700):
            raise ValueError('invalid private caller I/O directory')
    except (OSError, ValueError):
        _refuse(a.cmd, ('invalid private caller I/O directory', _THROUGH_THE_COMMAND))
    try:
        original, root = Path(a.file), Path(a.flow_root or '')
        if ('\x00' in a.file or not original.is_absolute() or '..' in original.parts
                or original.suffix.lower() not in ('.yaml', '.yml')
                or not root.is_absolute() or '..' in root.parts or not original.is_relative_to(root)
                or a.secrets or (a.env_file and a.env_file != ['-'])):
            raise ValueError('invalid flow binding')
        tree = work / 'flow'
        info = tree.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('invalid private flow folder')
        FLOW_CORE_TREE = tree
        FLOW_BOUNDED = True   # a caller's bytes are read with the bounded loader: no anchors or aliases, nodes and nesting limited
        PRIVATE_PATHS[str(tree)] = str(root)
        a.file = str(tree / original.relative_to(root))
        a._core_registry_app = 'flow'   # --app is an added app's name: the registry answers, no path of the caller's is read
        if a.output:
            folder = work / 'output'
            folder.mkdir(mode=0o700)
            PRIVATE_PATHS[str(folder)] = a.output
            a.output = str(folder)
        if a.failure_as:
            PRIVATE_PATHS[str(work / 'failure.png')] = a.failure_as
            a.failure_as = str(work / 'failure.png')
    except (OSError, ValueError):
        _refuse(a.cmd, ('invalid flow input', _THROUGH_THE_COMMAND))


def _stop_flow_recorders():
    """a flow's recorders end with the command, whatever way it ends"""
    for recorder in list(_FLOW_RECORDERS):
        recorder.stop()


_THROUGH_THE_COMMAND = ERR.Step(hint='type it again through the installed command')


def _refuse(cmd, refused, **extra):
    emit(dict(extra, ok=False, cmd=cmd, error='permission', message=refused[0], next=refused[1]))
    sys.exit(EXIT['permission'])


SETTLE_HOLD = 'settling.'   # the name a settle watch's lock file starts with (adapters/hostfacts settle_hold_linux.go)
SETTLE_GRACE_S = 2.0   # how long past its own end a watch's lock is waited for: a core that hangs never holds a verb for good


@_cache
def _screen_verbs():
    """{verb: whether it reads or changes the screen}, from the manifest (guard.screen): the same key the Go core reads"""
    try:
        verbs = json.loads(Path(__file__).with_name('verbs.json').read_text())['operations']
    except (OSError, ValueError, KeyError):
        return {}
    return {name: (row.get('guard') or {}).get('screen') for name, row in verbs.items() if isinstance(row, dict)}


def await_settle(cmd, folder=None):
    """A verb that reads or changes the screen waits for the settle the Go core is still watching after an input that returned
    at delivery (`frostline tap`, `swipe`, ...): nobody reads or taps a moving screen. The watch holds a lock on a file in the
    device's folder while it runs (adapters/hostfacts settle_hold_linux.go), so this is a stat and a flock when nothing runs. The
    manifest says which verbs wait (guard.screen); one it does not name waits. Verbs the core's server admits wait there too, and
    find no lock here."""
    if CORE_STEP or _screen_verbs().get(cmd) is False:
        return
    try:
        held = [p for p in (folder or STATE).iterdir() if p.name.startswith(SETTLE_HOLD)]
    except OSError:
        return
    for path in held:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue   # the watch ended
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except OSError:
                    pass
                try:
                    ends = int(os.pread(fd, 32, 0).split()[0]) / 1000
                except (ValueError, IndexError, OSError):
                    ends = time.time()   # the file is only just made: its end is not written yet
                if time.time() > ends + SETTLE_GRACE_S:
                    break
                time.sleep(0.02)
        finally:
            os.close(fd)


def _enter_cli():   # what this command's children (run.sh, launch.py, the supervisor, CLI children) inherit: set here, never by an import
    FC.resolve()
    os.environ.update({NAMES.GATE_ENV: '-'} | ({'FROSTLINE_DEVICE': _DEV_ARG} if _DEV_ARG else {}) | ({'FROSTLINE_JOURNAL_VIA': 'cli'} if JOURNAL_MINE else {}))
def main(*, headless_tree=None):
    G.enter_process()   # frostline.py ran it before loading the CLI; this covers the in-process entries (frostline_tree headless)
    _enter_cli()
    argv = ['--help' if x == '--help-all' else x for x in ARGV]
    global CORE_STEP, GATED
    CORE_STEP = os.environ.pop('FROSTLINE_CORE_STEP', '') == '1'   # only the core sets it, on the steps it runs itself (adapters/pyruntime Capture)
    G.detach_stdin(argv)   # tooling lane: stdin is /dev/null unless this command reads it (no `< /dev/null` needed)
    # lab 4 L4-0228 (#438 review C3): the device name is checked before anything uses it (exec and test --headless run
    # before the parser, and --device ../x pointed STATE at a folder the caller made)
    if problem := NAMES.device_name_error(_DEV_ARG, allow_auto=argv[:2] != ['app', 'add']):
        emit({'ok': False, 'cmd': argv[0] if argv else '', 'error': 'usage', 'message': problem})
        sys.exit(EXIT['usage'])
    if removed := CU.removed_box_command(argv):
        emit({'ok': False, 'cmd': argv[0], 'error': 'removed', 'message': removed[0], 'next': removed[1]})
        sys.exit(EXIT['usage'])
    _ask_key(argv)
    spawning = argv[:2] == ['device', 'spawn']
    if headless_tree is not None and not (spawning or argv[:1] == ['test'] and '--headless' in argv):
        sys.exit(EXIT['usage'])
    if argv[:1] == ['setup']:   # canon4.8: frostline setup (stack/tools/frostline_setup.py; setup --help)
        setup = Path(CLI_FILE).resolve().with_name('frostline_setup.py')
        os.execv(sys.executable, [sys.executable, '-B', str(setup)] + sys.argv[2:])
    if argv[:1] == ['update']:   # lab 4 t65 (L4-0180): move to a fixed kit in one command (frostline_update.py)
        upd = Path(CLI_FILE).resolve().with_name('frostline_update.py')
        os.execv(sys.executable, [sys.executable, '-B', str(upd)] + sys.argv[2:])
    if headless_tree is not None:   # the launch tree's re-entry of `test --headless` or `device spawn` (the core's _test-step)
        GATED = False
        import frostline_exec
        raw = sys.argv[1:]
        sid, controller, record = headless_tree
        run_it, after = (frostline_exec.spawn_main, 'spawn') if spawning else (frostline_exec.test_main, 'test')
        sys.exit(run_it(raw[raw.index(after) + 1:], sys.modules[__name__], tree=(sid, controller), session=record))
    if argv[:1] == ['artifacts']:
        from frostline_client_main import artifacts_as_caller
        sys.exit(artifacts_as_caller(argv[1:]))
    if argv[:1] == ['mcp']:
        # Ruling 34: the Go front serves MCP as the member; the service account never does.
        emit({'ok': False, 'cmd': 'mcp', 'error': 'usage', 'message': 'run frostline mcp from your own account',
              'next': ERR.Step('mcp')})
        sys.exit(EXIT['usage'])
    if not argv:   # devx: a short overview, not a usage error
        if HUMAN:
            print('\n'.join(H.overview(UIO, CFG, read_session)))
        else:
            emit({'ok': True, 'cmd': 'overview', 'apps': [x['name'] for x in H.list_apps(CFG)],
                  'runtime_ready': (R / 'machine.json').is_file(), 'session': (read_session() or {}).get('state')})
        sys.exit(0)
    if argv[:1] == ['help'] and (bad := [x for i, x in enumerate(argv[1:], 1) if x.startswith('-') and argv[i - 1] not in ('--deadline', '--timeout') and x.split('=')[0] not in ('-h', '--help', '--all', '--help-all', '--json', '--deadline', '--timeout')]):
        try:   # canary r24: an option help does not take is refused as any verb's (ok false, usage, rc 2), never answered with the catalog; the same list: cli/frontdocs HelpRefusal
            _parse_dispatch(['help', *bad])
        except SystemExit as e:
            sys.exit(EXIT['usage'] if e.code else 0)
    if argv[:2] == ['help', 'first-hour']:   # tooling lane: the first-hour path, for a shell and (as JSON) for an agent
        if not (GFLAGS['json'] or os.environ.get('FROSTLINE_OUTPUT', '').lower() == 'json'):
            print('\n'.join(CU.first_hour_lines(CU.session_limit(CANON), mcp_install=H.mcp_install_line())))
        else:
            print(json.dumps(CU.first_hour(kit_version().get('release'), CU.session_limit(CANON), mcp_install=H.mcp_install_line())), flush=True)
        sys.exit(0)
    if argv[:2] == ['help', 'loop']:   # agent-loop lane: the loop and the one-call forms of the sequences agents write by hand
        if not (GFLAGS['json'] or os.environ.get('FROSTLINE_OUTPUT', '').lower() == 'json'):
            print('\n'.join(CU.loop_lines()))
        else:
            print(json.dumps(CU.loop(kit_version().get('release'))), flush=True)
        sys.exit(0)
    if argv[:2] == ['help', 'time']:   # lab 5 r5
        print(TIME_HELP.strip('\n'))
        sys.exit(0)
    if argv[:1] == ['help'] and (GFLAGS['json'] or len(argv) > 1):   # tooling lane (audit row 14)
        topic = next((x for i, x in enumerate(argv[1:], 1) if not x.startswith('-') and argv[i - 1] not in ('--deadline', '--timeout')), None)   # r25 T9: not an option's value
        import frostline_skill as SK   # prefix pass: the reference guides moved out of SKILL.md (frostline_skill.GUIDES_MD)
        text = SK.guide(topic) if SK.GUIDE_ALIASES.get(topic, topic) in SK.TOPICS_NOT_VERBS else None
        if text:   # a topic that is not a verb
            if GFLAGS['json']:
                print(json.dumps({'ok': True, 'cmd': 'help', 'topic': topic, 'guide': text}), flush=True)
            else:
                print(text)
            sys.exit(0)
        known = set(CU.public_verbs(parser())) | set(CU.EXTRA_VERBS)
        if topic and topic not in known:
            from frostline_ext import shipped_extensions
            if row := next((row for row in shipped_extensions() if row['name'] == topic), None):
                print(json.dumps({'ok': True, 'cmd': 'help', 'extensions': [row]}) if (GFLAGS['json'] or os.environ.get('FROSTLINE_OUTPUT', '').lower() == 'json') else row['description'] + '\n' + row['example'])
                sys.exit(0)
            msg, nxt = CU.suggest_verb(parser(), topic)
            emit({'ok': False, 'cmd': 'help', 'error': 'usage', 'message': msg, 'next': nxt})
            sys.exit(EXIT['usage'])
        if GFLAGS['json'] or topic is None:   # the whole surface (or one verb) for an agent; the front renders the human help
            doc = CU.help_json(parser(), EXIT, kit_version().get('release'), topic, limit=CU.session_limit(CANON))
            if topic and SK.guide(topic):
                for verb in doc['verbs']:
                    verb['guide'] = SK.guide(topic)
            print(json.dumps(doc), flush=True)
            sys.exit(0)
        if SK.guide(topic):   # the guide, then where the verb's own page is (the front renders `VERB --help`)
            print(SK.guide(topic) + '\n\nUsage\n  frostline %s --help   (its flags and examples)' % topic)
            sys.exit(0)
        if topic in CU.EXTRA_VERBS and topic not in ('setup', 'update'):
            print('frostline %s: %s' % (topic, CU.EXTRA_VERBS[topic]))
            print('\nexamples:\n' + '\n'.join('  ' + l for l in CU.EXAMPLES.get(topic, [])))
            sys.exit(0)
        argv = [topic, '--help']   # `frostline help up` = `frostline up --help`
        if topic in ('setup', 'update'):
            sys.argv = sys.argv[:1] + argv
    elif argv[:1] == ['help'] or (argv[:1] in (['-h'], ['--help']) and len(argv) == 1):   # the front renders the human help
        print(json.dumps(CU.help_json(parser(), EXIT, kit_version().get('release'), None, limit=CU.session_limit(CANON))), flush=True)
        sys.exit(0)
    try:
        a = _parse_dispatch(argv)
    except SystemExit as e:
        sys.exit(EXIT['usage'] if e.code else 0)
    if a.cmd in PATH_PARENTS:   # the verb of the call is its path: the catalog, the guard tables and the replies name `device rotate`
        a.cmd = '%s %s' % (a.cmd, a.action)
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
    if a.cmd == 'net':
        CALL['argv'] = ['net', 'probe']
    if SOLO and a.cmd == '_runtime' and a.serves != 'down':   # REVIEW-1799 B1, 1799b N1: the core adds --solo to a stop only; here it is the core's fault, refused before anything acts
        emit({'ok': False, 'cmd': a.cmd, 'error': 'internal', 'message': 'a launch step was handed --solo, which the core never asks for'})
        sys.exit(EXIT['internal'])
    gate_cmd = {'_runtime': getattr(a, 'serves', None), '_test-step': 'test', '_record-capture': 'record'}.get(a.cmd, a.cmd)   # a step is gated as the verb it serves
    if a.cmd == '_supervise':
        sys.exit(cmd_supervise(a.sid, step=a.step, resume_fd=a.resume_fd, resume_sha256=a.resume_sha256, overlay_source=a.overlay_source))
    if _DEV_ARG == 'auto' and gate_cmd != 'up':   # lab 4 L4-0097
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': '--device auto is for up; name the device'})
        sys.exit(EXIT['usage'])
    if a.cmd in ('tap', 'look'):
        from frostline_commands.interactive_specs import COMMANDS

        registered = COMMANDS[a.cmd]
    else:
        from frostline_commands import registry

        registered = next((entry for entry in registry.COMMANDS if entry.name == a.cmd), None)
    disarm = lambda: None   # noqa: E731
    try:
        limit = G.limit_s(a, session_time_scale())
        given = getattr(a, 'deadline', None) is not None
        disarm = G.arm(a.cmd, limit, given, G.waits_of(a))
        await_settle(a.cmd)
        _core_io(a)
        if a.cmd in INPUT_COMMANDS - {'relaunch'}:
            _raise_if_app_exited(read_session() or {})
        held = FRAME.frame_step_hold(_frame_cli(), read_session() or {}) if a.cmd in INPUT_COMMANDS else None   # lab 3 v181
        exp = Expect.from_args(a) if a.cmd in EXPECT_ACTIONS else None   # lab 5 r5: --expect-* (armed before the action)
        if exp and held:
            raise Fail('usage', '--expect reads the screen, and a frame-step take holds the device clock (the app cannot answer until '
                       'it steps on): check the frames instead', next=ERR.Step('frame', 'step', 60, '--out', 'frostline-frames'))
        if exp:
            exp.arm()
        settle = None if held else Settle.from_args(a)   # lab 5 r6: input verbs wait for "changed, then still" and report their effect
        if registered is not None:
            bound: Any = registered.bind(a)   # each command binds its own argument type; ty cannot pair them across the registry
            out = registered.handler(bound, CommandHost(globals(), entry_file=CLI_FILE))
        else:
            fn = {'_prewarm': cmd_prewarm, 'device trust': cmd_trust, 'device untrust': cmd_trust, 'device appearance': core_only_verb, 'device accessibility': core_only_verb, 'device open-url': core_only_verb, 'device clipboard': core_only_verb, 'device push': core_only_verb, 'device privacy': core_only_verb, 'device face-id': core_only_verb, 'device location': core_only_verb, 'device posture': core_only_verb, 'device keyboard': core_only_verb, 'device media': core_only_verb, 'device shake': core_only_verb, 'device motion': core_only_verb, 'device camera': core_only_verb, 'device bluetooth': core_only_verb, 'device conditions': core_only_verb, 'device pause': core_only_verb, 'device resume': core_only_verb, 'device home': core_only_verb, 'device foreground': core_only_verb, 'device lock': core_only_verb, 'device unlock': core_only_verb, 'device hold': core_only_verb, 'device release': core_only_verb, 'device ask': core_only_verb, 'device spawn': core_only_verb,
                  'frame': core_only_verb,
                  '_ocr': cmd_ocr,
                  '_forward-agent': cmd_forward_agent, '_forward-ended': cmd_forward_ended, '_scrub': cmd_scrub,
                  'net': core_only_verb,
                  '_cache-build': cmd_cache_build, '_cache-kick': cmd_cache_kick, '_views-gc': cmd_views_gc, '_warm-wait': cmd_warm_wait, '_ls-prep': cmd_ls_prep, '_order-check': cmd_order_check, '_warm-app': cmd_warm_app, '_pool-refill': cmd_pool_refill, '_record-capture': cmd_record_capture, '_runtime': cmd_runtime, '_test-step': cmd_test_step}[a.cmd]
            out = fn(a)
        if settle:
            out = settle.finish(out)
        if held and isinstance(out, dict):
            out['frame_step'] = {k: held.get(k) for k in ('id', 'state', 'step')}
        if exp:
            if isinstance(out, dict) and out.get('ok') is False:
                out['expect'] = {'skipped': 'the action itself failed'}
            else:
                exp.acted(out or {})
                try:
                    out = dict(out or {}, expect=exp.check())
                except Fail as failure:
                    if out and 'effect' in out:
                        failure.extra.setdefault('effect', out['effect'])
                    raise
        disarm()
        if out is not None:
            emit(dict(out := ERR.classed(out), cmd=a.cmd))
            kind = out.get('error') if isinstance(out.get('error'), str) else None   # a result that names its failure kind
            sys.exit(0 if out.get('ok', True) else EXIT.get(kind, EXIT['error']))
        sys.exit(0)
    except G.Expired as e:   # tooling lane: the verb's --timeout (or its default) passed
        emit({'ok': False, 'cmd': a.cmd, 'error': 'timeout', 'message': e.message(), 'timeout_s': round(e.limit, 2),
              'timeout_from': '--deadline' if e.given else 'default', 'next': e.next()})
        sys.exit(EXIT['timeout'])
    except Fail as f:
        disarm()
        extra = dict(f.extra)
        if not extra.get('next') and not extra.get('hint') and (step := default_next(f.kind, gate_cmd or a.cmd)):   # lab 4 L4-0197: every error says
            extra.update(step.said(DEVICE))   # what to do next; an internal step (_runtime) names the verb it serves
        typed = ERR.typed_paths(sys.argv[1:])   # 4.38.8 smoke: the caller's own paths are never swapped out of their answer
        message, hidden = ERR.caller_readable(f.message, typed=typed)   # DJ trace audit: never point at a file the caller cannot open
        hidden += ERR.without_private_files(extra, typed)
        for key in ('reason', 'failure_text'):
            if isinstance(extra.get(key), str):
                extra[key], more = ERR.caller_readable(extra[key], typed=typed)
                hidden += more
        if hidden:
            extra['admin_only'] = sorted(set(hidden))
            extra['admin_only_note'] = 'files this account cannot read (the administrator can); what you can read: frostline logs --service list, frostline autopsy'
        emit(dict(extra, ok=False, cmd=a.cmd, error=f.kind, message=message))
        sys.exit(EXIT.get(f.kind, EXIT['error']))   # L4-0189: mismatch/not-drawn/occluded had no code (KeyError after the JSON line)
    except H.AddError as e:
        emit({'ok': False, 'cmd': a.cmd, 'error': 'usage', 'message': e.what, 'why': e.why, 'next': e.nxt})
        sys.exit(EXIT['usage'])
    except KeyboardInterrupt:
        emit({'ok': False, 'error': 'cancelled', 'cmd': a.cmd, 'message': 'frostline %s was interrupted (Ctrl-C or a signal) before it finished: nothing after the interruption ran' % a.cmd,
              'next': ERR.Step('status', hint='what is up now; then repeat the command')})
        sys.exit(130)
    except PermissionError as e:   # tooling lane: the path, its owner and mode, and the fix (was a raw PermissionError(13, ...))
        msg, extra = ERR.permission(e, a.cmd, os.environ.get('FROSTLINE_SERVICE_USER') or ('frostline' if INSTALLED else None), R)
        emit(dict(extra, ok=False, cmd=a.cmd, error='permission', message=msg))
        sys.exit(EXIT.get('permission', EXIT['error']))
    except subprocess.CalledProcessError as e:   # wishlist: a failed helper as a sentence with its own last line and a next step
        msg, extra = ERR.helper_failed(e, a.cmd)
        emit(dict(extra, ok=False, cmd=a.cmd, error='tool-failed', message=msg))
        sys.exit(EXIT['error'])
    except Exception as e:   # unexpected: still one JSON line, and a sentence an agent can act on
        if isinstance(e, OSError) and getattr(e, 'errno', None) in (28, 122, 30):   # a full disk, a quota, a read-only mount: the file, the operation, the room left
            msg, extra = ERR.oserror_where(e, 'running frostline %s' % a.cmd)   # (lab 4: "[Errno 28] No space left on device" alone)
            emit(dict(extra, ok=False, cmd=a.cmd, error='disk', message=msg, next=ERR.Step('gc', '--dry-run', hint='what can go; doctor lists what Frostline keeps', ways=[ERR.Step('doctor')])))
            sys.exit(EXIT['disk'])
        msg, extra = ERR.unexpected(e, a.cmd)
        emit(dict(extra, ok=False, cmd=a.cmd, error='internal', message=msg))
        sys.exit(EXIT['error'])
    finally:
        disarm()
        _stop_flow_recorders()


if __name__ == '__main__':
    main()
