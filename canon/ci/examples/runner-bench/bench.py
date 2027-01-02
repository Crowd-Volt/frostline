#!/usr/bin/env python3
"""How many busy iPhones fit on one free GitHub runner, and how fast is a verified tap? One harness, two simulators.

  bench.py mark NAME                       note the time of a step (OUT/marks.jsonl)
  bench.py facts                           the runner as it is before anything is installed (OUT/facts.json)
  bench.py first SIDE                      job start to the first verified tap (OUT/first.json)
  bench.py ladder SIDE [--rungs 1,2,3]     busy devices, more at each rung, until taps fail or the tool refuses (OUT/ladder.json)
  bench.py result SIDE --to FILE           one result file from the above, whatever of it exists
  bench.py report RESULT... --json FILE    the runs of each side together, as a Markdown table on stdout

SIDE is `frostline` or `x86sim`. OUT is $BENCH_OUT. Standard library only. README.md says what each number means.

The rule, the same on both sides: a tap counts only when the text it must produce is then on screen. The app's screen shows
`hits=L<n>|T0|B0` and the tap on "Leading Edge" adds one to n, so a lost tap, a doubled tap and a stale read all fail.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

BUNDLE, APP = 'dev.frostline.parity.lab', 'ParityLab'
SCREEN, BUTTON, RESET = 'Landscape Hit', 'Leading Edge', 'Reset'
COUNTER_ID = 'parity.landscape.receipt'
TAP_LIMIT_S = float(os.environ.get('BENCH_TAP_LIMIT_S', '10'))   # the text must be on screen within this, on this clock
STEP_S = float(os.environ.get('BENCH_STEP_S', '10'))             # the reading `steady` compares
STEADY_S = float(os.environ.get('BENCH_STEADY_S', '300'))        # the longest `steady` waits (tests shorten all three)
RUNGS = '1,2,3,4,6,8,10,12,14,16,20,24'
FAIL_STOP = 0.05        # a rung with more failed taps than this is the last one
P95_BOUND_MS = 2000.0   # the second answer: the most devices with no failed tap and a p95 under this
PACE_S = float(os.environ.get('BENCH_PACE_S', '1'))              # one tap this often, for a tap that waits for none before it
HZ = os.sysconf('SC_CLK_TCK')
SIDES = ('frostline', 'x86sim')


def counter(n: int) -> str:
    return f'hits=L{n}|T0|B0'


def out_dir() -> Path:
    d = Path(os.environ.get('BENCH_OUT', 'bench-out'))
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(text: str) -> None:
    print(time.strftime('[%H:%M:%SZ] ', time.gmtime()) + text, file=sys.stderr, flush=True)


def sh(*args: str, timeout: float = 600, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """a command's exit code, stdout and stderr; one that runs too long is stopped and answers 124"""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env={**os.environ, **(env or {})})
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        return 124, str(e.stdout or ''), f'{args[0]}: no answer in {timeout:.0f} s'
    except FileNotFoundError as e:
        return 127, '', str(e)


def last_json(text: str) -> dict:
    """the reply in a command's output: all of it, or its last line that is an object"""
    for part in (text, *reversed(text.splitlines())):
        with contextlib.suppress(json.JSONDecodeError):
            v = json.loads(part)
            if isinstance(v, dict):
                return v
    return {}


# ------------------------------------------------------------------------------------------------------- the whole runner
def meminfo() -> dict[str, int]:
    return {k: int(v.split()[0]) for k, v in (line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())}


def reading() -> dict[str, float]:
    """now: CPU jiffies of the whole runner (busy, stolen, all) and memory nobody can have back (total less available)"""
    f = [int(x) for x in Path('/proc/stat').read_text().split('\n', 1)[0].split()[1:9]]
    m = meminfo()
    return {'t': time.monotonic(), 'busy': sum(f) - f[3] - f[4], 'steal': f[7], 'all': sum(f),
            'used_mib': (m['MemTotal'] - m['MemAvailable']) / 1024, 'swap_mib': (m['SwapTotal'] - m['SwapFree']) / 1024}


def cores(a: dict[str, float], b: dict[str, float], what: str = 'busy') -> float:
    return (b[what] - a[what]) / max(1.0, b['all'] - a['all']) * (os.cpu_count() or 1)


class Window:
    """the whole runner read once a second while the block runs"""

    def __enter__(self) -> Window:
        self.r = [reading()]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _read(self) -> None:
        while not self.stop.wait(1.0):
            self.r.append(reading())

    def __exit__(self, *_: object) -> None:
        self.stop.set()
        self.thread.join()
        self.r.append(reading())

    def stats(self) -> dict[str, float]:
        a, b = self.r[0], self.r[-1]
        return {'seconds': round(b['t'] - a['t'], 2), 'cores': round(cores(a, b), 3), 'steal_cores': round(cores(a, b, 'steal'), 3),
                'used_mib': round(statistics.median(r['used_mib'] for r in self.r)), 'used_mib_max': round(max(r['used_mib'] for r in self.r)),
                'swap_mib': round(self.r[-1]['swap_mib'])}


def steady(limit_s: float, step_s: float = STEP_S) -> dict[str, float | bool]:
    """wait until the runner's CPU use stops changing: two windows in a row within a quarter of a core of the one before"""
    t0, calm, before = time.monotonic(), 0, None
    limit_s = min(limit_s, STEADY_S)
    while time.monotonic() - t0 < limit_s:
        a = reading()
        time.sleep(step_s)
        now = cores(a, reading())
        calm = calm + 1 if before is not None and abs(now - before) < 0.25 else 0
        before = now
        if calm == 2:
            break
    return {'reached': calm == 2, 'waited_s': round(time.monotonic() - t0, 1), 'cores': round(before or 0.0, 3)}


def calm(limit_s: float = 90) -> None:
    """wait until the tapping before this no longer shows: tasks waited for a CPU less than 10% of the last 10 s. Both tools
    look at how busy the machine is before they start a device"""
    end = time.monotonic() + min(limit_s, STEADY_S)
    while time.monotonic() < end and float(re.search(r'some avg10=([\d.]+)', Path('/proc/pressure/cpu').read_text()).group(1)) >= 10:
        time.sleep(1)


def job_start() -> float | None:
    """when this job began: the start of the runner's own worker process, which lives as long as the job"""
    boot = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime'))
    for p in Path('/proc').glob('[0-9]*'):
        with contextlib.suppress(OSError):
            if (p / 'comm').read_text().strip() == 'Runner.Worker':
                return boot + int((p / 'stat').read_text().rsplit(')', 1)[1].split()[19]) / HZ
    return None


def facts() -> dict:
    lscpu, e = sh('lscpu')[1], os.environ
    model = re.search(r'^Model name:\s*(.+)$', lscpu, re.M)
    return {'nproc': os.cpu_count(), 'mem_total_mib': meminfo()['MemTotal'] // 1024, 'swap_total_mib': meminfo()['SwapTotal'] // 1024,
            'arch': platform.machine(), 'cpu': model.group(1) if model else '', 'kernel': platform.release(),
            'image': f"{e.get('ImageOS', '')} {e.get('ImageVersion', '')}".strip(), 'environment': e.get('RUNNER_ENVIRONMENT', ''),
            'free': sh('free', '-m')[1], 'df': sh('df', '-hT', '/', '/mnt')[1], 'lscpu': lscpu,
            'used_mib_before_install': round(reading()['used_mib']), 'job_start': job_start()}


# ---------------------------------------------------------------------------------------------------------- the two sides
class Mcp:
    """an MCP server on stdio, as an agent holds one; calls from many threads at once"""

    def __init__(self, *cmd: str, env: dict[str, str] | None = None) -> None:
        self.err = (out_dir() / 'mcp.err').open('a')
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True, bufsize=1,
                                  env={**os.environ, **(env or {})})
        self.lock, self.n = threading.Lock(), 0
        self.waiting: dict[int, tuple[threading.Event, list[dict]]] = {}
        threading.Thread(target=self._read, daemon=True).start()
        self._ask('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'runner-bench', 'version': '1'}}, 60)
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def _send(self, msg: dict) -> None:
        assert self.p.stdin
        with self.lock:
            self.p.stdin.write(json.dumps(msg) + '\n')
            self.p.stdin.flush()

    def _read(self) -> None:
        assert self.p.stdout
        for line in self.p.stdout:
            with contextlib.suppress(json.JSONDecodeError):
                msg = json.loads(line)
                if msg.get('id') in self.waiting:
                    done, box = self.waiting.pop(msg['id'])
                    box.append(msg)
                    done.set()

    def _ask(self, method: str, params: dict, timeout: float) -> dict:
        done, box = threading.Event(), []
        with self.lock:
            self.n += 1
            n = self.n
            self.waiting[n] = (done, box)
        self._send({'jsonrpc': '2.0', 'id': n, 'method': method, 'params': params})
        if not done.wait(timeout):
            return {'error': {'message': f'no answer in {timeout:.0f} s'}}
        return box[0]

    def call(self, tool: str, args: dict, timeout: float = 60) -> tuple[bool, str]:
        """whether the tool answered without an error, and its text"""
        m = self._ask('tools/call', {'name': tool, 'arguments': args}, timeout)
        if 'error' in m:
            return False, str(m['error'].get('message'))
        r = m['result']
        return not r.get('isError'), '\n'.join(c.get('text', '') for c in r.get('content', []) if c.get('type') == 'text')


Tapped = tuple[bool, str]


class Frostline:
    """verified taps: `frostline tap LABEL --expect-visible TEXT` (a shell command per tap), and the same over MCP"""

    methods = ('cli', 'mcp')

    def __init__(self) -> None:
        self.mcps: dict[str, Mcp] = {}
        self.notes: list[dict] = []

    def fl(self, *args: str, timeout: float = 900) -> dict:
        code, out, err = sh('frostline', *args, '--json', timeout=timeout)
        r = last_json(out)
        return {**r, 'ok': code == 0 and r.get('ok', True) is not False, 'why': str(r.get('message') or r.get('error') or err)[:600]}

    def versions(self) -> dict:
        v = self.fl('version')
        return {'tool': os.environ.get('FROSTLINE_VERSION', ''), **{k: v.get(k) for k in ('release', 'version', 'kit_content')}}

    def quiet(self) -> dict:
        """the kit's own background work (the shared cache after an install) is over"""
        t = time.monotonic()
        r = self.fl('wait', '--for', 'background-idle', '--timeout', '1200', timeout=1260)
        return {'ok': r['ok'], 'why': '' if r['ok'] else r['why'], 'waited_s': round(time.monotonic() - t, 1)}

    def add(self, app: str) -> dict:
        return self.fl('app', 'add', app, '--no-warm')   # as the action's run.sh adds it

    def up(self, dev: str) -> dict:
        """a device by the app's NAME: it was added once. `no room` is Frostline's limit on files being unpacked, not on
        devices: it is written down word for word, and the start is tried again"""
        for wait_s in (15, 30, 60, 0):
            r = self.fl('up', APP, '--device', dev, '--minutes', '340', '--queue', '300')
            if r['ok'] or 'no room' not in r['why'].lower():
                break
            self.notes.append({'device': dev, 'what': 'was refused for unpacking room, not for devices, and started again', 'said': r['why']})
            time.sleep(min(wait_s, STEADY_S))
        return r

    def grow(self, have: list[str], n: int) -> dict:
        took: list[float] = []
        for i in range(len(have) + 1, n + 1):
            t = time.monotonic()
            r = self.up(f'bench-{i}')
            if not r['ok']:
                staging = 'no room' in r['why'].lower()
                return {'ok': False, 'why': r['why'], 'start_s': took, 'reason': 'staging limit, not a device limit' if staging else 'refused'}
            if not (seen := opened(self, f'bench-{i}'))[0]:
                return {'ok': False, 'why': f'bench-{i} never showed the screen: {seen[1]}', 'reason': 'the app did not start on a new device',
                        'start_s': took}
            took.append(round(time.monotonic() - t, 2))
            have.append(f'bench-{i}')
        return {'ok': True, 'start_s': took}

    def cli(self, dev: str, label: str, text: str, limit: float) -> Tapped:
        r = self.fl('--device', dev, 'tap', label, '--expect-visible', text, '--expect-timeout', f'wall:{limit:g}', timeout=limit + 60)
        return r['ok'], '' if r['ok'] else r['why']

    def open(self, dev: str) -> Tapped:
        return self.cli(dev, SCREEN, counter(0), 30)

    def reset(self, dev: str) -> Tapped:
        return self.cli(dev, RESET, counter(0), 30)

    def shows(self, dev: str, label: str) -> bool:
        return f'"{label}"' in json.dumps(self.fl('--device', dev, 'look', timeout=60))

    def seen(self, dev: str) -> dict:
        look, state = self.fl('--device', dev, 'look', timeout=60), self.fl('--device', dev, 'status', timeout=60)
        return {'look': json.dumps({k: v for k, v in look.items() if k != 'image_b64'})[:3000], 'status': json.dumps(state)[:3000]}

    def tap(self, dev: str, n: int, how: str) -> Tapped:
        if how == 'cli':
            return self.cli(dev, BUTTON, counter(n), TAP_LIMIT_S)
        if dev not in self.mcps:   # a device started from a shell is reached by a server opened for it
            self.mcps[dev] = Mcp('frostline', 'mcp', '--device', dev)
        script = f'd.tap({json.dumps(BUTTON)}, {{expect: {{visible: {json.dumps(counter(n))}, timeout: {TAP_LIMIT_S:g}}}}})'
        ok, text = self.mcps[dev].call('execute', {'script': script})
        ok = ok and last_json(text).get('ok', True) is not False
        return ok, '' if ok else text[:600]


class X86Sim:
    """verified taps over x86Sim's MCP server, which its docs give agents: its plain tap, sent without its wait for a still
    screen (`after: none`), then the text. `expect` asks its own check, which wakes on new frames; `poll` reads the screen
    (`snapshot`) again and again from here. The report takes the faster of the two at each rung."""

    methods = ('expect', 'poll')
    pool, base = 'bench', 'bench-base'

    def __init__(self) -> None:
        self.mcp: Mcp | None = None
        self.notes: list[dict] = []

    def x(self, *args: str, timeout: float = 900, env: dict[str, str] | None = None) -> tuple[bool, str, str]:
        code, out, err = sh('x86sim', *args, timeout=timeout, env=env)
        if code:
            log(f"x86sim {' '.join(args)}: exit {code}: {(err or out).strip()[-600:]}")
        return code == 0, out, err

    def versions(self) -> dict:
        return {'tool': os.environ.get('X86SIM_VERSION', ''), 'version': self.x('version')[1].strip(),
                'runtime': os.environ.get('X86SIM_CI_RUNTIME', ''), 'fidelity': os.environ.get('X86SIM_CI_FIDELITY', '')}

    def quiet(self) -> dict:
        return {'ok': True, 'why': '', 'waited_s': 0.0}

    def grow(self, have: list[str], n: int) -> dict:
        t = time.monotonic()
        # `pool up` also waits for the devices that run to be at their home screen: with the app in front it waits 900 s and
        # gives up. So they go home first, and their app comes to the front again below
        for d in have:
            self.server().call('press', {'phone': d, 'button': 'home', 'after': 'none'})
        # as its ci/x86sim-ci.sh boots a pool (--force passes the pool's own reserve; the host limits still hold)
        for again in (False, True):
            _, out, err = self.x('pool', 'up', str(n), '--pool', self.pool, '--from', self.base, '--freeze', 'off', '--wait', '300',
                                 '--force', '--json', timeout=3600)
            up, failed = last_json(out).get('running', []), last_json(out).get('failed', [])
            if again or not failed:
                break
            self.notes.append({'device': ', '.join(failed), 'what': 'did not boot, and was started again', 'said': err.strip()[-600:]})
        took = [round(time.monotonic() - t, 2)]
        why, reason = err.strip()[-600:], 'a device did not boot, twice' if failed else 'refused'
        for d in have:
            if not (seen := self.front(d))[0]:
                return {'ok': False, 'reason': 'harness: a running device was not put back', 'start_s': took,
                        'why': f'{d} did not show the app again after `pool up`: {seen[1]}'}
        while len(have) < min(n, len(up)):
            ok, dev, err = self.x('pool', 'take', '--pool', self.pool, '--ttl', '20000', '--booted-only', '--wait', '60')
            dev = dev.split('\n', 1)[0].strip()
            if not ok:
                return {'ok': False, 'why': err.strip()[-600:], 'start_s': took}
            seen = self.install(dev, os.environ['BENCH_APP'])
            if seen[0]:
                seen = opened(self, dev)
            if not seen[0]:
                return {'ok': False, 'why': f'{dev} never showed the app: {seen[1]}', 'reason': 'the app did not start on a new device', 'start_s': took}
            have.append(dev)
        took[0] = round(time.monotonic() - t, 2)
        return {'ok': len(have) == n, 'why': '' if len(have) == n else why, 'reason': reason, 'start_s': took}

    def front(self, dev: str) -> Tapped:
        """the app of a device that went home, in front again with its counter at zero, whether it went on or started anew"""
        why = []
        for again in (False, True):
            if again:
                log(f'{dev}: {why[-1]}: the app is ended and started')
                self.x('terminate', dev, BUNDLE)
            ok, said = self.start(dev)
            end = time.monotonic() + 60
            while ok and time.monotonic() < end:
                if self.shows(dev, RESET) or self.shows(dev, SCREEN):
                    ok, said = opened(self, dev)
                    if ok:
                        return True, ''
                    break
                time.sleep(0.5)
            why.append(said.strip()[:900] or 'neither of its screens in 60 s')
        return False, ' // '.join(why)

    def start(self, dev: str) -> Tapped:
        """the app in front. Right after an install iOS can answer Busy (`is installing or uninstalling`), and on a full runner
        x86Sim can give up on it after 30 s (`did not answer`): asked again, for 2 minutes"""
        end = time.monotonic() + 120
        while True:
            ok, _, err = self.x('launch', dev, BUNDLE)
            if ok or not re.search('Busy|did not answer', err) or time.monotonic() > end:
                return ok, err.strip()[-900:]
            time.sleep(min(2, STEADY_S))

    def install(self, dev: str, app: str) -> Tapped:
        ok, _, err = self.x('install', dev, app, env={'X86SIM_APP_AOT': '0'})
        return self.start(dev) if ok else (ok, err.strip()[-900:])

    def server(self) -> Mcp:
        self.mcp = self.mcp or Mcp('x86sim', 'mcp', env={'X86SIM_OCR': '0'})
        return self.mcp

    def press(self, dev: str, label: str, text: str, how: str, limit: float) -> Tapped:
        m = self.server()
        if how == 'expect':
            check = {'tool': 'expect', 'target': f'id:{COUNTER_ID}', 'label': text, 'timeout': limit}
            ok, said = m.call('batch', {'phone': dev, 'after': 'none', 'steps': [{'tool': 'tap', 'target': label}, check]}, limit + 60)
            return ok and 'PASS' in said, '' if ok and 'PASS' in said else said[:600]
        ok, said = m.call('tap', {'phone': dev, 'target': label, 'after': 'none'})
        end = time.monotonic() + limit
        while ok:
            read, screen = m.call('snapshot', {'phone': dev})
            if read and f'"{text}"' in screen:
                return True, ''
            if time.monotonic() > end:
                return False, f'{text} was not on screen {limit:g} s after the tap: {screen[-500:]}'
        return False, said[:600]

    def open(self, dev: str) -> Tapped:
        ok, said = self.server().call('wait_for', {'phone': dev, 'target': SCREEN, 'timeout': 120}, 180)
        return self.press(dev, SCREEN, counter(0), 'expect', 30) if ok else (ok, said[:600])

    def reset(self, dev: str) -> Tapped:
        return self.press(dev, RESET, counter(0), 'expect', 30)

    def shows(self, dev: str, label: str) -> bool:
        return f'"{label}"' in self.server().call('snapshot', {'phone': dev})[1]

    def seen(self, dev: str) -> dict:
        return {'look': self.server().call('snapshot', {'phone': dev})[1][:3000], 'status': self.x('--phone', dev, 'app-state', BUNDLE, timeout=60)[1][:3000]}

    def tap(self, dev: str, n: int, how: str) -> Tapped:
        return self.press(dev, BUTTON, counter(n), how, TAP_LIMIT_S)


Side = Frostline | X86Sim


def opened(side: Side, dev: str) -> Tapped:
    """the counter's screen, at zero, from the app's first screen or from the counter's own. That tap can be lost like any
    other: it is tried three times, and a lost one is written down"""
    for _ in range(3):
        there = side.shows(dev, RESET)
        ok, why = side.reset(dev) if there else side.open(dev)
        if ok:
            return True, ''
        side.notes.append({'device': dev, 'what': f"needed another tap to {'reset' if there else 'open'} the counter's screen", 'said': why})
    return False, why


def side_of(name: str) -> Side:
    return Frostline() if name == 'frostline' else X86Sim()


# ------------------------------------------------------------------------------------------------------------- measuring
def busy(side: Side, devices: list[str], how: str, seconds: float, every_s: float = 0) -> dict:
    """every device taps for `seconds`, all at once: without a pause, or once every `every_s`. A failed tap is counted, and the screen is put back
    to zero before that device goes on. While that does not work the device is out: how long, and what it showed, is kept."""
    rows: list[list] = []
    errors: list[dict] = []
    outs: list[dict] = []
    lock, gate = threading.Lock(), threading.Barrier(len(devices) + 1)
    start = [0.0]

    def drive(i: int, dev: str) -> None:
        n = 0 if side.reset(dev)[0] else -1
        gate.wait()
        turn = 0
        while (now := time.monotonic() - start[0]) < seconds:
            if every_s and turn * every_s >= seconds:
                break
            if every_s and now < turn * every_s:
                time.sleep(turn * every_s - now)
            turn = max(turn + 1, int(now / every_s) + 1) if every_s else 0
            if n >= 0:
                t = time.monotonic()
                ok, why = side.tap(dev, n + 1, how)
                took = time.monotonic() - t
                if ok and took > TAP_LIMIT_S:   # a tool may count its time on the device's clock: this one is the runner's
                    ok, why = False, f'verified, but after {took:.1f} s'
                row = [i, round((t - start[0]) * 1000), round(took * 1000, 1), int(ok)]
                with lock:
                    rows.append(row)
                    if not ok:
                        errors.append({'device': i, 'tap': n + 1, 'why': why})
                if ok:
                    n += 1
                    continue
            ok, why = side.reset(dev)
            if not ok:
                out = {'device': i, 'from_ms': round((time.monotonic() - start[0]) * 1000), 'back_ms': None, 'why': why, **side.seen(dev)}
                with lock:
                    outs.append(out)
                while not ok and time.monotonic() - start[0] < seconds:
                    time.sleep(0.5)
                    ok = side.reset(dev)[0]
                if not ok:
                    return
                out['back_ms'] = round((time.monotonic() - start[0]) * 1000)
            n = 0

    threads = [threading.Thread(target=drive, args=(i, d), daemon=True) for i, d in enumerate(devices)]
    for t in threads:
        t.start()
    while gate.n_waiting < len(devices):   # everyone's screen is at zero before the clock starts
        time.sleep(0.05)
    start[0] = time.monotonic()
    gate.wait()
    with Window() as w:
        time.sleep(max(0.0, start[0] + seconds - time.monotonic()))
    for t in threads:
        t.join(300)
    return {'how': how, 'every_s': every_s, 'seconds': seconds, 'runner': w.stats(), 'taps': sorted(rows, key=lambda r: r[1]), 'errors': errors[:50],
            'out': outs, **summary(rows, seconds)}


def quantile(xs: list[float], q: float) -> float | None:
    """the nearest-rank quantile: a value that was measured, never one between two"""
    s = sorted(xs)
    return s[min(len(s), max(1, -int(-q * len(s) // 1))) - 1] if s else None


def summary(rows: list[list], seconds: float) -> dict:
    ok = [r[2] for r in rows if r[3]]
    inside = sum(1 for r in rows if r[3] and r[1] + r[2] <= seconds * 1000)
    return {'n': len(rows), 'failed': len(rows) - len(ok), 'p50_ms': quantile(ok, 0.5), 'p95_ms': quantile(ok, 0.95),
            'max_ms': max(ok, default=None), 'verified_per_s': round(inside / seconds, 3)}


def ladder(side: Side, rungs: list[int], idle_s: float, busy_s: float, paced_s: float, minutes: float, save: Callable[[dict], None]) -> dict:
    end = time.monotonic() + minutes * 60
    devices: list[str] = []
    got: dict = {'quiet': side.quiet(), 'settled': steady(300), 'rungs': [], 'dropped': [], 'stop': None}
    with Window() as w:
        time.sleep(idle_s)
    got['no_devices'] = w.stats()
    ways, last = list(side.methods), 0
    for n in rungs:
        if time.monotonic() > end:
            got['stop'] = {'at': n, 'up': last, 'reason': 'time, before a limit', 'why': f'the ladder may take {minutes:g} min; no limit was reached'}
            break
        log(f'{n} devices')
        calm()
        grown = side.grow(devices, n)
        if not grown['ok']:
            got['stop'] = {'at': n, 'up': len(devices), 'reason': grown.get('reason', 'refused'), 'why': grown['why']}
            if len(devices) == last:
                break
        # as many as came up: fewer than n is the last count, and is measured too
        rung: dict = {'devices': len(devices), 'start_s': grown['start_s'], 'quiet': side.quiet(), 'settled': steady(120)}
        with Window() as w:
            time.sleep(idle_s)
        rung['idle'] = w.stats()
        if not last:
            rung['paced'] = [busy(side, devices[:1], how, paced_s, every_s=PACE_S) for how in ways]
        rung['busy'] = [busy(side, devices, how, busy_s) for how in ways]
        got['rungs'].append(rung)
        last = len(devices)
        for b in rung.get('paced', []) + rung['busy']:
            log(f"  {b['how']}{' paced' if b['every_s'] else ''}: {b['failed']} of {b['n']} failed, {outs(b)} out, p50 {b['p50_ms']} ms, p95 {b['p95_ms']} ms, "
                f"{b['verified_per_s']}/s, {b['runner']['cores']} cores, {b['runner']['used_mib']} MiB")
        b = best(rung)
        if not b['n'] or b['failed'] / b['n'] > FAIL_STOP:
            got['stop'] = {'at': last, 'up': last, 'reason': 'taps failed', 'why': f"{b['failed']} of {b['n']}"}
        # a way of tapping that fails while the other works is not tried at higher counts; the report says so
        for o in (o for x in rung['busy'] for o in x['out']):
            log(f'  device {o["device"]} out from {o["from_ms"]} ms to {o["back_ms"]}: {o["why"][:200]}\n    {o["look"][:700]}\n    {o["status"][:700]}')
        for x in rung['busy']:
            if x is not b and x['failed'] / max(1, x['n']) > FAIL_STOP:
                ways.remove(x['how'])
                got['dropped'].append({'how': x['how'], 'at': last, 'failed': x['failed'], 'n': x['n'], 'why': x['errors'][0]['why']})
        save(got)
        if got['stop']:
            break
    got['workarounds'] = side.notes
    return got


def best(rung: dict) -> dict:
    """the side's better way of tapping at this rung: fewer failures, then the lower median"""
    return min(rung['busy'], key=lambda b: (len(b['out']), b['failed'] / max(1, b['n']), b['p50_ms'] or 1e9))


# ---------------------------------------------------------------------------------------------------------------- results
def read(name: str) -> dict | None:
    p = out_dir() / name
    return json.loads(p.read_text()) if p.exists() else None


def write(name: str, value: dict) -> None:
    (out_dir() / name).write_text(json.dumps(value, indent=1) + '\n')


def result(side: Side, name: str) -> dict:
    e = os.environ
    marks = out_dir() / 'marks.jsonl'
    return {'schema': 1, 'side': name, 'label': e.get('BENCH_LABEL', name), 'versions': side.versions(),
            'run': {k.lower(): e.get(f'GITHUB_{k}', '') for k in ('REPOSITORY', 'SHA', 'REF', 'WORKFLOW_REF', 'RUN_ID', 'RUN_ATTEMPT', 'JOB')},
            'repeat': e.get('BENCH_REPEAT', ''), 'app': {'bundle': BUNDLE, 'sha256': e.get('APP_SHA256', '')},
            'method': {'button': BUTTON, 'counts_when_visible': counter(0).replace('L0', 'L<n>'), 'tap_limit_s': TAP_LIMIT_S,
                       'tap_row': ['device', 'start_ms', 'took_ms', 'verified']},
            'runner': read('facts.json'), 'first': read('first.json'),
            'marks': [json.loads(x) for x in marks.read_text().splitlines()] if marks.exists() else [], 'ladder': read('ladder.json')}


def figures(r: dict) -> dict:
    """the numbers of one run that the table shows"""
    rungs = (r.get('ladder') or {}).get('rungs', [])
    clean, quick = None, None
    for g in rungs:
        if best(g)['failed'] or best(g)['out']:
            break
        clean = g
        if (best(g)['p95_ms'] or 1e9) <= P95_BOUND_MS:
            quick = g
    stop = (r.get('ladder') or {}).get('stop') or {}
    done = [m['name'] for m in r.get('marks', [])]
    out: dict = {'stopped_by': stop.get('reason', 'nothing' if rungs else f"set-up failed after `{done[-1] if done else 'nothing'}`"), 'devices_no_failed_tap': clean['devices'] if clean else 0 if stop else None,
                 'devices_p95_under_bound': quick['devices'] if quick else 0 if stop else None,
                 'first_tap_s': (r.get('first') or {}).get('job_start_to_first_verified_tap_s')}
    if rungs:
        top = max(rungs, key=lambda g: best(g)['verified_per_s'])
        out |= {'peak_per_s': best(top)['verified_per_s'], 'peak_at': top['devices'],
                'cpu_s_per_tap': best(top)['runner']['cores'] / max(1e-9, best(top)['verified_per_s']),
                'one_idle_mib': rungs[0]['idle']['used_mib'] - r['runner']['used_mib_before_install'],
                'one_p50_ms': best(rungs[0])['p50_ms'], 'one_p95_ms': best(rungs[0])['p95_ms'],
                'one_busy_cores': (best(rungs[0])['runner']['cores'] - r['ladder']['no_devices']['cores']) / rungs[0]['devices']}
        if rungs[0].get('paced'):
            one = best({'busy': rungs[0]['paced']})
            out |= {'paced_p50_ms': one['p50_ms'], 'paced_p95_ms': one['p95_ms'], 'paced_failed': one['failed']}
    if clean:
        n, fresh, b = clean['devices'], r['runner']['used_mib_before_install'], best(clean)['runner']
        none = r['ladder']['no_devices']['cores']   # when a runner is full its CPU a device says little: see CPU a verified tap
        out |= {'idle_mib_each': (clean['idle']['used_mib'] - fresh) / n, 'busy_mib_each': (b['used_mib'] - fresh) / n,
                'idle_cores_each': (clean['idle']['cores'] - none) / n}
    return out


ROWS = (('devices_no_failed_tap', 'Busy devices with no failed tap', '{:.0f}'),
        ('devices_p95_under_bound', f'Busy devices with no failed tap and p95 under {P95_BOUND_MS / 1000:g} s', '{:.0f}'),
        ('paced_p50_ms', 'Verified tap, one device, one a second, p50 (ms)', '{:.0f}'), ('paced_p95_ms', 'The same, p95 (ms)', '{:.0f}'),
        ('one_p50_ms', 'Verified tap, one device, nonstop, p50 (ms)', '{:.0f}'), ('one_p95_ms', 'The same, p95 (ms)', '{:.0f}'),
        ('peak_per_s', 'Verified taps a second, whole runner, at its best count', '{:.1f}'), ('peak_at', 'That count of devices', '{:.0f}'),
        ('one_idle_mib', 'Memory of the tool and one idle device (MiB)', '{:.0f}'),
        ('idle_mib_each', "Memory a device, idle, at the first row's count (MiB)", '{:.0f}'), ('busy_mib_each', 'The same, busy (MiB)', '{:.0f}'),
        ('idle_cores_each', 'CPU a device, idle, at that count (cores)', '{:.2f}'), ('one_busy_cores', 'CPU of one busy device (cores)', '{:.2f}'),
        ('cpu_s_per_tap', 'CPU a verified tap, at the best count (core-seconds)', '{:.2f}'),
        ('first_tap_s', 'Job start to first verified tap (s)', '{:.0f}'))


def spread(xs: list[float | None], form: str) -> str:
    v = [x for x in xs if x is not None]
    if not v:
        return 'none'
    mid = form.format(statistics.median(v))
    return mid if len(v) == 1 else f'{mid} ({form.format(min(v))} to {form.format(max(v))})'


def by_count(bs: list[dict]) -> str:
    if not bs:
        return ''
    failed, out = sum(b['failed'] for b in bs), sum(len(b['out']) for b in bs)
    rate, p50 = (statistics.median(b[k] or 0 for b in bs) for k in ('verified_per_s', 'p50_ms'))
    return f"{failed} of {sum(b['n'] for b in bs)} failed, {out} out; {rate:.1f}/s, p50 {p50:.0f} ms ({len(bs)} run{'s' * (len(bs) > 1)})"


def outs(b: dict) -> str:
    """the devices that stopped answering, and how many of them came back while the others tapped"""
    back = sum(1 for o in b['out'] if o['back_ms'] is not None)
    return f"{len(b['out'])} ({back} came back)" if b['out'] else '0'


def plain(text: str) -> str:
    """a tool's own words, safe in a table"""
    return re.sub(r'[|\s`<>]+', ' ', text)[:300]


def report(results: list[dict]) -> tuple[dict, str]:
    groups: dict[str, list[dict]] = {}
    for r in sorted(results, key=lambda r: (r['side'], r['label'], str(r['repeat']))):
        groups.setdefault(r['label'], []).append(r)
    figs = {k: [figures(r) for r in v] for k, v in groups.items()}
    md = ['## Busy iPhones on one free GitHub runner', '',
          'MEASURED in this workflow run. Each cell is the median of the runs, then the lowest and the highest. Every run had its own runner.', '',
          '| | ' + ' | '.join(groups) + ' |', '|---|' + '---|' * len(groups), '| Runs | ' + ' | '.join(str(len(v)) for v in groups.values()) + ' |']
    md += [f'| {title} | ' + ' | '.join(spread([f.get(key) for f in figs[k]], form) for k in groups) + ' |' for key, title, form in ROWS]
    md.append('| What stopped it | ' + ' | '.join(', '.join(str(f['stopped_by']) for f in figs[k]) for k in groups) + ' |')
    md += ['', '### By busy devices', '', 'Taps failed and devices out over all runs, then medians of the runs that reached the count.', '',
           '| Busy devices | ' + ' | '.join(groups) + ' |', '|---|' + '---|' * len(groups)]
    at = {k: {n: [best(g) for r in v for g in (r.get('ladder') or {}).get('rungs', []) if g['devices'] == n] for n in range(1, 65)} for k, v in groups.items()}
    md += [f'| {n} | ' + ' | '.join(by_count(at[k][n]) for k in groups) + ' |' for n in range(1, 65) if any(at[k][n] for k in groups)]
    for k, v in groups.items():
        f = v[0].get('runner') or {}
        md += ['', f'### {k}', '', f"{f.get('nproc')} vCPU, {f.get('mem_total_mib')} MiB, {f.get('arch')}, {f.get('cpu')}, kernel {f.get('kernel')}", '',
               '| Run | Busy devices | Taps failed | Devices out | p50 ms | p95 ms | Verified taps a second | Cores busy | Memory used MiB (idle) | How |',
               '|---|---|---|---|---|---|---|---|---|---|']
        for r in v:
            lad = r.get('ladder') or {}
            for g in lad.get('rungs', []):
                b = best(g)
                md.append(f"| {r['repeat']} | {g['devices']} | {b['failed']} of {b['n']} | {outs(b)} | {b['p50_ms'] or 0:.0f} | {b['p95_ms'] or 0:.0f} | "
                          f"{b['verified_per_s']:.1f} | {b['runner']['cores']:.2f} | {b['runner']['used_mib']} ({g['idle']['used_mib']}) | {b['how']} |")
            stop = lad.get('stop')
            why = f"{stop.get('up', '?')} up. {plain(stop['why'])}" if stop else ''
            md.append(f"| {r['repeat']} | " + (f"{stop['at']}: {stop['reason']} | {why}" if stop else figures(r)['stopped_by'] if not lad else 'the last rung | ') + ' |' * 8)
        md += [f"\nIn run {r['repeat']} the preparation failed once and was run again." for r in v
               if any(m['name'] == 'prepare failed once' for m in r.get('marks', []))]
        md += [f"\nIn run {r['repeat']}, tapping by {d['how']} failed {d['failed']} of {d['n']} taps at {d['at']} devices and was not tried at "
               f"more: {plain(d['why'])}" for r in v for d in (r.get('ladder') or {}).get('dropped', [])]
        for r in v:
            notes = ((r.get('first') or {}).get('workarounds') or []) + ((r.get('ladder') or {}).get('workarounds') or [])
            same: dict[str, list[dict]] = {}
            for n in notes:
                same.setdefault(n['what'], []).append(n)
            md += [f"\nIn run {r['repeat']}, {', '.join(n['device'] for n in ns)} {what}. The first said: {plain(ns[0]['said'])}"
                   for what, ns in same.items()]
    return {'schema': 1, 'figures': figs, 'runs': [r['run'] | {'label': r['label'], 'repeat': r['repeat']} for r in results]}, '\n'.join(md) + '\n'


# ------------------------------------------------------------------------------------------------------------------- main
def first(side: Side, app: str) -> dict:
    """the app onto one device, its screen open, one verified tap; each step's time"""
    t0, steps = time.time(), []

    def step(name: str, answer: tuple[bool, str]) -> None:
        steps.append({'step': name, 'at': time.time(), 'ok': answer[0], 'why': answer[1]})
        log(f"{name}: {'ok' if answer[0] else answer[1]}")
        if not answer[0]:
            raise SystemExit(f'bench: {name} failed: {answer[1]}')

    if isinstance(side, Frostline):
        a = side.add(app)
        step('app added', (a['ok'], a['why']))
        u = side.up('bench-1')
        step('app up', (u['ok'], u['why']))
        dev = 'bench-1'
    else:
        ok, dev, err = side.x('pool', 'take', '--pool', 'ci', '--ttl', '20000')
        dev = dev.split('\n', 1)[0].strip()
        step('device taken', (ok, err[-600:]))
        ok, _, err = side.x('install', dev, app)
        step('app installed', (ok, err[-600:]))
        step('app launched', side.start(dev))
    step('screen open', opened(side, dev))
    step('first verified tap', side.tap(dev, 1, side.methods[0]))
    start = job_start()
    return {'began': t0, 'steps': steps, 'job_start': start, 'workarounds': side.notes,
            'job_start_to_first_verified_tap_s': round(steps[-1]['at'] - start, 1) if start else None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('mark').add_argument('name')
    sub.add_parser('facts')
    p = sub.add_parser('first')
    p.add_argument('side', choices=SIDES)
    p.add_argument('--app', required=True)
    p = sub.add_parser('ladder')
    p.add_argument('side', choices=SIDES)
    p.add_argument('--rungs', default=RUNGS)
    p.add_argument('--idle-seconds', type=float, default=20)
    p.add_argument('--busy-seconds', type=float, default=45)
    p.add_argument('--paced-seconds', type=float, default=40)
    p.add_argument('--minutes', type=float, default=150)
    p = sub.add_parser('result')
    p.add_argument('side', choices=SIDES)
    p.add_argument('--to', required=True)
    p = sub.add_parser('report')
    p.add_argument('results', nargs='+')
    p.add_argument('--json', required=True)
    a = ap.parse_args()
    if a.cmd == 'mark':
        with (out_dir() / 'marks.jsonl').open('a') as f:
            f.write(json.dumps({'name': a.name, 'at': time.time()}) + '\n')
    elif a.cmd == 'facts':
        write('facts.json', facts())
        print((out_dir() / 'facts.json').read_text())
    elif a.cmd == 'first':
        write('first.json', first(side_of(a.side), a.app))
    elif a.cmd == 'ladder':
        got = ladder(side_of(a.side), [int(x) for x in a.rungs.split(',')], a.idle_seconds, a.busy_seconds, a.paced_seconds, a.minutes,
                     lambda g: write('ladder.json', g))
        write('ladder.json', got)
        log(f"stopped: {got['stop']}")
    elif a.cmd == 'result':
        Path(a.to).write_text(json.dumps(result(side_of(a.side), a.side), separators=(',', ':')) + '\n')
    else:
        data, text = report([json.loads(Path(p).read_text()) for p in a.results])
        Path(a.json).write_text(json.dumps(data, indent=1) + '\n')
        print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
