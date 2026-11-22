"""frostline_rate.py (lane active-density r3): adaptive frame rate under CPU oversubscription.

Design: a private note (root-approved). One controller per device runs as a thread of the device's own
supervisor (`frostline supervise`). The supervisor lives exactly as long as the device and runs as its account. Every WINDOW_S it reads:
- the pressure of the device's systemd app unit: cpu.pressure "some total" delta / window, the share of time at least one of
  the device's threads was runnable but waiting for a CPU. Device units have no cpu.max, so this is CPU oversubscription;
- whether the device presented in the window: the display.present count, which only decides "rendering".

It writes one 4 KiB page, FRAMES/display.rate, that DisplayHost maps read-only: the heartbeat page of frostline_rate_page.py (a
checked record, so DisplayHost never half-believes a write, and a 30 Hz cap that expires with its publisher). Rates are only 60 and 30:
never below 30.

Rule: two windows in a row that render with pressure >= ENTER switch to 30 Hz. 30 Hz holds until HOLD_S have passed since the last
rendering window with pressure >= EXIT; then 60 Hz is restored. Never under --time-scale, a frame-step take, `up --frame-rate fixed`,
FROSTLINE_ADAPTIVE_RATE unset (off by default, see enabled()), or while a `frostline record` take holds the device (hold markers, see hold_path()).
"""
import mmap
import os
import struct
import threading
import time
from pathlib import Path

from frostline_rate_page import FAST, FMT, MAGIC, PAGE_NAME, SIZE, SLOW, Page   # noqa: F401  (the page contract; re-exported)

PRESENT_MAGIC = int.from_bytes(b'FLPR', 'little')   # display.present
EFFECTIVE_MAGIC = int.from_bytes(b'FLRE', 'little')   # display.present + 128
WINDOW_S = float(os.environ.get('FROSTLINE_ADAPTIVE_RATE_WINDOW_S') or 0.1)
ENTER = float(os.environ.get('FROSTLINE_ADAPTIVE_RATE_ENTER') or 0.25)
EXIT = float(os.environ.get('FROSTLINE_ADAPTIVE_RATE_EXIT') or 0.10)
HOLD_S = float(os.environ.get('FROSTLINE_ADAPTIVE_RATE_HOLD_S') or 20.0)
REASONS = {0: 'start', 1: 'cpu-pressure', 2: 'pressure-gone', 3: 'held', 4: 'stopped'}


def enabled(env=None):
    """the box-wide switch (sudo env_keep'd). OFF by default: MEASURED r3 on 8 vCPU, a 30 Hz cap did not shorten the gaps of 8 active
    devices (p50 40-42 ms either way: at 30 Hz a device still needs ~0.8 core) and cost 4 devices frames they were drawing at ~40/s.
    FROSTLINE_ADAPTIVE_RATE=1 (or `up --frame-rate adaptive`) turns it on."""
    return (env if env is not None else os.environ).get('FROSTLINE_ADAPTIVE_RATE', '0') == '1'


def why_off(s, env=None):
    """None when the controller may run for session s, else the reason it does not"""
    env = env if env is not None else os.environ
    mode = s.get('frame_rate_mode')
    if mode == 'fixed' or (mode != 'adaptive' and not enabled(env)):
        return 'up --frame-rate fixed' if mode == 'fixed' else 'off by default (FROSTLINE_ADAPTIVE_RATE=1 or up --frame-rate adaptive)'
    if int((s.get('time_scale') or {}).get('n') or 1) != 1:
        return 'time scale'
    if env.get('FROSTLINE_FRAME_STEP') or env.get('FROSTLINE_CHILD_ENV_FROSTLINE_FRAME_STEP') or s.get('frame_step'):
        return 'frame-step take'
    return None


class Decider:
    """the pure rule, one call per window: step(now, pressure, rendering) -> (hz, reason or None when unchanged)"""

    def __init__(self, enter=ENTER, exit_=EXIT, hold_s=HOLD_S, need=2):
        self.enter, self.exit, self.hold_s, self.need = enter, exit_, hold_s, need
        self.hz, self.streak, self.last_pressed = FAST, 0, None

    def reset(self):
        """a new generation starts from 60 Hz with no streak: nothing sampled before the relaunch counts"""
        self.hz, self.streak, self.last_pressed = FAST, 0, None

    def step(self, now, pressure, rendering, held=False):
        if held:
            self.streak, self.last_pressed = 0, None
            if self.hz != FAST:
                self.hz = FAST
                return self.hz, 3
            return self.hz, None
        if self.hz == FAST:
            self.streak = self.streak + 1 if rendering and pressure >= self.enter else 0
            if self.streak >= self.need:
                self.hz, self.streak, self.last_pressed = SLOW, 0, now
                return self.hz, 1
            return self.hz, None
        if rendering and pressure >= self.exit:
            self.last_pressed = now
        if now - self.last_pressed >= self.hold_s:
            self.hz = FAST
            return self.hz, 2
        return self.hz, None


def parse_some_total(text):
    """cpu.pressure text -> the "some" total in microseconds, or None"""
    for line in text.splitlines():
        if line.startswith('some '):
            for kv in line.split()[1:]:
                k, _, v = kv.partition('=')
                if k == 'total' and v.isdigit():
                    return int(v)
    return None


def hold_dir(state):
    return Path(state) / 'rate-hold'


def hold_path(state, sid, pid=None):
    """a `frostline record` take holds 60 Hz for session sid while process pid lives: STATE/rate-hold/<sid>.<pid>"""
    return hold_dir(state) / ('%s.%d' % (sid, pid if pid is not None else os.getpid()))


def held(state, sid):
    """True while a live process holds this session at 60 Hz. Stale markers (dead pid) are removed."""
    try:
        names = os.listdir(hold_dir(state))
    except OSError:
        return False
    out = False
    for n in names:
        a, _, b = n.rpartition('.')
        if a != sid or not b.isdigit():
            continue
        try:
            os.kill(int(b), 0)
            out = True
        except ProcessLookupError:
            try:
                os.unlink(hold_dir(state) / n)
            except OSError:
                pass
        except PermissionError:
            out = True
    return out


def present_count(m):
    """display.present count (u64 at 16), or None (guest-written: only used as "did it present")"""
    try:
        magic, = struct.unpack_from('<I', m, 0)
        return struct.unpack_from('<Q', m, 16)[0] if magic == PRESENT_MAGIC else None
    except (ValueError, struct.error):
        return None


class Controller(threading.Thread):
    """the per-device thread. frames: the device's host frames dir (or a callable giving it, None until known); cgroup_dir() -> Path
    of the device's app unit cgroup or None (not up yet); report(dict) gets each
    change (the supervisor merges it into the session for `status`).

    A full relaunch (`frostline relaunch`) archives frames/ as frames.g<N> and starts a new DisplayHost on a fresh frames/ with a new
    app unit. The handles of the first generation (the pressure file, the display.present mapping, the display.rate page) then belong
    to the archive: the thread notices that display.present is no longer the file it mapped, closes them, waits for the new
    generation's files, reopens all three, and starts again from 60 Hz with fresh sampling state."""

    def __init__(self, sid, state, frames, cgroup_dir, report, decider=None, window_s=WINDOW_S):
        super().__init__(name='frostline-rate', daemon=True)
        self.sid, self.state, self.cgroup_dir, self.report = sid, state, cgroup_dir, report
        self.frames_fn = frames if callable(frames) else (lambda: frames)
        self.frames = None
        self.decider = decider or Decider()
        self.window_s = window_s
        self.stop_evt = threading.Event()
        self.changes = 0
        self.generations = 0

    def stop(self):
        self.stop_evt.set()

    def _setup(self):
        while not self.stop_evt.is_set():
            fr = self.frames_fn()
            self.frames = Path(fr) if fr else None
            cg = self.cgroup_dir() if self.frames is not None else None
            if cg is not None and self.frames.is_dir() and (self.frames / 'display.present').is_file():
                pfd = pres = page = None
                try:
                    pfd = os.open(Path(cg) / 'cpu.pressure', os.O_RDONLY | os.O_CLOEXEC)
                    with open(self.frames / 'display.present', 'rb') as f:
                        ident = os.fstat(f.fileno())
                        pres = mmap.mmap(f.fileno(), 4096, mmap.MAP_SHARED, mmap.PROT_READ)
                    page = Page(self.frames)
                    return pfd, pres, page, (ident.st_dev, ident.st_ino)
                except (OSError, ValueError) as e:
                    for closer in (pres, page):
                        if closer is not None:
                            closer.close()
                    if pfd is not None:
                        os.close(pfd)
                    if self.generations == 0:
                        self.report({'hz': FAST, 'mode': 'adaptive', 'state': 'off', 'why': 'setup: %s' % repr(e)[:120]})
                        return None
                    # a later generation's files can still be half made (the new unit not up yet): wait for them
            self.stop_evt.wait(1.0)
        return None

    def _rotated(self, ident):
        """True once display.present of this frames dir is no longer the file this generation mapped (a relaunch archived frames/)"""
        try:
            st = os.stat(self.frames / 'display.present')
        except OSError:
            return True
        return (st.st_dev, st.st_ino) != ident

    def run(self):
        got = self._setup()
        while got is not None:
            why = self._serve(*got)
            if why == 'stopped':
                return
            self.generations += 1
            self.decider.reset()
            self.report({'hz': FAST, 'mode': 'adaptive', 'state': 'on', 'changes': self.changes, 'since': time.time(),
                         'reason': 'relaunch' if why == 'rotated' else 'unit-restart'})
            got = self._setup()

    def _serve(self, pfd, pres, page, ident):
        """one generation: sample and publish until it is replaced ('rotated'), its unit goes away ('down') or stop() ('stopped')"""
        if self.generations == 0:
            self.report({'hz': FAST, 'mode': 'adaptive', 'state': 'on', 'changes': 0, 'since': time.time(), 'reason': 'start'})
        last_t, last_total, last_count = time.monotonic(), None, present_count(pres)
        prev_render = False
        try:
            while not self.stop_evt.wait(self.window_s):
                if self._rotated(ident):
                    return 'rotated'
                t = time.monotonic()
                try:
                    total = parse_some_total(os.pread(pfd, 512, 0).decode('ascii', 'replace'))
                except OSError:
                    return 'down'   # the unit went away: the device is down, or a relaunch is replacing it
                count = present_count(pres)
                dt = t - last_t
                pressure = (total - last_total) / 1e6 / dt if total is not None and last_total is not None and dt > 0 else 0.0
                now_render = count is not None and last_count is not None and count > last_count
                rendering = now_render or prev_render
                hz, reason = self.decider.step(t, pressure, rendering, held=held(self.state, self.sid))
                if reason is not None:
                    page.write(hz, reason)
                    self.changes += 1
                    self.report({'hz': hz, 'mode': 'adaptive', 'state': 'on', 'changes': self.changes, 'since': time.time(),
                                 'reason': REASONS.get(reason, str(reason)), 'pressure': round(pressure, 3)})
                else:
                    page.write(hz, 0, beat_only=True)
                last_t, last_total, last_count, prev_render = t, total, count, now_render
            return 'stopped'
        finally:
            page.close()
            os.close(pfd)
            pres.close()


def read_effective(frames):
    """DisplayHost's effective rate block at display.present + 128: {'hz', 'changes', 'since_ns'} or None"""
    try:
        with open(Path(frames) / 'display.present', 'rb') as f:
            f.seek(128)
            b = f.read(24)
        magic, ver, hz, changes, since = struct.unpack('<IIIIQ', b)
    except (OSError, struct.error):
        return None
    if magic != EFFECTIVE_MAGIC or hz not in (FAST, SLOW):
        return None
    return {'hz': hz, 'changes': changes, 'since_ns': since}
