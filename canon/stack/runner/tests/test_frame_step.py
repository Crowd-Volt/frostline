"""lab 3 v180: run.py's frame-step take. TimePage.hold (the device reads
exactly B, both clocks move together, a later switch continues from B), and FrameStep against a fake DisplayHost that
implements FRAMES/display.step the way genuine_ca_output.m does (park after the warm-up link, render on req at the held
time, ack; take 0 + one more request releases): one composed frame per step at B_k, the same frames in two takes, a pause
that waits for an input plan, the ack timeout and a dead launch end the take with the clock given back, and the request
refusals. The DisplayHost/host_scene halves are checked in source (they build only for the device). Host-only.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step"""
import ctypes
import hashlib
import importlib.util
import io
import json
import mmap
import fcntl
import os
import platform
import re
import resource
import shutil
import stat
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / 'runtime/app-runner/run.py').read_text()
NS = {'fcntl': fcntl, 'shutil': shutil, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path, 'descendants': lambda pid: [],
      'threading': threading, 'ctypes': ctypes, 'platform': platform, 'resource': resource, 'stat': stat, 'hashlib': hashlib, 'io': io}
import ast  # noqa: E402

from _names import GUEST_HELPERS, guest_helper_ns  # noqa: E402

NS.update({k: v for k, v in guest_helper_ns().items() if k not in NS})
for node in ast.parse(RUN).body:   # the guest-file helpers the take lists and reads the frames folder with (guest_names, ...)
    if (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in GUEST_HELPERS) or (
            isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in GUEST_HELPERS for t in node.targets)):
        exec(compile(ast.Module([node], []), 'run.py', 'exec'), NS)
for name in ('TimePage', 'FrameStep'):
    m = re.search(r'^class %s\b.*\n(?:(?:    .*|)\n)+' % name, RUN, re.M)
    assert m, 'run.py has no %s' % name
    exec(m.group(0), NS)
from _time_page_host import host_made  # noqa: E402  (launch.py makes the page before the runner opens it)
TimePage, FrameStep = host_made(NS['TimePage']), NS['FrameStep']
W, H = 8, 4
# A hang guard for one take (Base.take joins it): the cases assert outcomes, not time. MEASURED 12-10 on a loaded check runner, the
# take thread's wall time: 1.3-2.0 s idle (the four check-pool cases); whole TakeTests under GIL starvation (2 busy threads in the
# process, 50 ms switch interval) at most 19.9 s; the four cases at a 100 ms switch interval at most 35.5 s. The check-pool run
# that failed (12-10, 6 checks on one runner) took 9.2 s for a 1.9 s take. The old 30 s was outlasted at 100 ms.
TAKE_HANG_GUARD = 90


def settled_page(path):
    """(pend mono, pend real, slot) as fl_time_page.h's reader takes them: never mid-write. The writer marks pend -1 ("readers
    wait") before it writes a slot and the seq, and sets the cap last, so a read that sees -1 or a seq that moved is taken again.
    The fake once read straight through that window (12-07 flake, 1 warm-up step not 30): the old slot without its cap reads
    held time plus every host second since that hold (the 1 s arm wait before the first advance), and the link fired at once.
    The 5 s counts from the writer's last finished write (the seq moved), not from the first try: a reader that loses every race
    is not a writer stuck mid-write. MEASURED 12-10 (GIL starvation, 2 busy threads at a 100 ms switch interval, the check-pool
    signature): the take's holds, each now seconds long, kept the page mid-write at almost every read for 5 s, and the fake died"""
    seen, end = None, 0.0
    while True:
        b = Path(path).read_bytes()
        seq, _magic, pm, pr = struct.unpack_from('<Q3q', b, 0)
        if pm != -1 and struct.unpack_from('<Q', Path(path).read_bytes(), 0)[0] == seq:
            return pm, pr, struct.unpack_from('<5q', b, 40 + 40 * (seq & 1))
        if seq != seen:
            seen, end = seq, time.monotonic() + 5
        elif time.monotonic() > end:
            raise RuntimeError(f'the time page stayed mid-write for 5 s with no write finishing (seq {seq})')
        time.sleep(0.0001)


def page_now(path, real=False):
    """the device value now, as fl_time_page.h maps it: a + (min(t, pend) - h) / n, never before a"""
    pm, pr, (n, hm, am, hr, ar) = settled_page(path)
    t = time.clock_gettime_ns(time.CLOCK_REALTIME if real else time.CLOCK_MONOTONIC)
    h, a, p = (hr, ar, pr) if real else (hm, am, pm)
    if p > 0 and t > p:
        t = p
    return a + max(0, t - h) // n


def page_held(path):
    """the runner has held the page's device clock (a hold caps it at the slot's own start): before that it runs live, up to a cap
    still ahead of the slot, with nothing to step"""
    pm, _pr, slot = settled_page(path)
    return 0 < pm <= slot[1]


class FakeDisplayHost(threading.Thread):
    """genuine_ca_output.m's half, as it serves a take: the runner's control page mapped read-only, the ack file written with
    pwrite under its seqlock (never mapped); renders a frame that encodes (held device time - first one)"""
    ACK_KEYS = FrameStep.ACK_KEYS

    def __init__(self, frames, page_path, ack=True, park_after=1, stall_renders=(), sync_bounded=(), sync_unavailable=False,
                 torn_renders=(), release_ack=True, link_due_ns=0, park_delay_s=0.002, link_at_hold: int | None = None,
                 mid_write_s=0.0, stuck_at=None, toggle_at=None):
        super().__init__(daemon=True)
        # 12-18 the seqlock's bounds: every ack held mid-write this long (a writer descheduled between its pwrites); at take
        # request stuck_at the seq goes odd and stays; at toggle_at it moves forever without ever leaving a whole record
        self.mid_write_s, self.stuck_at, self.toggle_at, self.paused = mid_write_s, stuck_at, toggle_at, 0
        self.unwhole = threading.Event()   # set once stuck_at or toggle_at has begun: the take is reading an odd seq
        # the warm-up link: due this much device time after the take opens (a resting chain), its sample back after park_delay_s
        self.link_due_ns, self.park_delay_s = link_due_ns, park_delay_s
        # or due at the take's Nth clock hold, counted from the page's seq (one per hold): exact however late this thread looks,
        # where a device-time due counts from the first held step this thread happened to see
        self.link_at_hold = link_at_hold
        self.seq0 = struct.unpack_from('<Q', Path(page_path).read_bytes(), 0)[0]
        self.torn_renders, self.release_ack = set(torn_renders), release_ack   # review of #1136: a torn present; no release ack
        self.sync_bounded = set(sync_bounded)   # lab 3 v186: take requests whose render bounded CA synchronize
        self.frames, self.page_path, self.ack, self.park_after = frames, page_path, ack, park_after
        self.stall_renders, self.bounds, self.n_take_req = set(stall_renders), [], 0   # lab 3 v185: outcome 6 on these take requests
        self.stop, self.base, self.renders, self.released = False, None, [], 0
        for name, size in (('display.step', 4096), ('display.present', 4096), ('display.rgba', W * H * 4)):
            (frames / name).write_bytes(b'\0' * size)
        fd = os.open(str(page_path) + '.step', os.O_RDONLY)
        self.ctl = mmap.mmap(fd, 4096, prot=mmap.PROT_READ)
        os.close(fd)
        self.ack_fd = os.open(frames / 'display.step', os.O_RDWR)
        self.lock = threading.Lock()
        self.a = dict.fromkeys(self.ACK_KEYS, 0)
        self.a.update(magic=FrameStep.ACK_MAGIC, version=FrameStep.ACK_VERSION, media=0.0, ack=self.ctl_get(8),
                      sync_unavailable=int(sync_unavailable))
        self.publish()
        self.present = 0
        self._write_present()

    def ctl_get(self, off, fmt='<I'):
        return struct.unpack_from(fmt, self.ctl, off)[0]

    def publish(self, **kw):
        with self.lock:
            self.a.update(kw)
            self.a['seq'] |= 1
            os.pwrite(self.ack_fd, struct.pack('<I', self.a['seq']), 8)
            os.pwrite(self.ack_fd, struct.pack(FrameStep.ACK_FMT, *(self.a[k] for k in self.ACK_KEYS)), 0)
            if self.mid_write_s and 'ack' in kw:
                self.paused += 1
                time.sleep(self.mid_write_s)
            self.a['seq'] += 1
            os.pwrite(self.ack_fd, struct.pack('<I', self.a['seq']), 8)

    def _write_present(self, media=0.0):
        with open(self.frames / 'display.present', 'r+b') as f:
            f.write(struct.pack('<IIQQQddIIII', 0x52504c46, 1, 2 * (self.present + 1), self.present, 0, media, media, W, H, 1, 0))

    def run(self):
        opened, fired = None, False
        while not self.stop:
            take = self.ctl_get(12)
            # the link's due time counts from the first held step, not from the take flag: a runner starved between the two
            # (a loaded pool) lets the live clock pass the whole due time before its first hold, and the link fired at step 1
            if take and opened is None and page_held(self.page_path):
                opened = page_now(self.page_path)
            if self.link_at_hold is not None:
                due = take and struct.unpack_from('<Q', Path(self.page_path).read_bytes(), 0)[0] - self.seq0 >= self.link_at_hold
            else:
                due = take and opened is not None and page_now(self.page_path) - opened >= self.link_due_ns
            if due and not fired:
                fired = True   # the live link fires at a held step, renders, parks the next one
                time.sleep(self.park_delay_s)
                self.publish(parks=self.a['parks'] + self.park_after)
            req, ack = self.ctl_get(8), self.a['ack']
            if req != ack and self.ack:
                # the take flag read after the request, as cvstep_thread does: the runner clears it before its release request,
                # and the one read at the top of this pass (before a page wait a starved box made seconds long) answered the
                # release as a render, outcome 1 not 4 (12-10)
                take = self.ctl_get(12)
                if not take:
                    if self.release_ack:
                        self.released += 1
                        self.publish(outcome=4, ack=req)
                elif self.n_take_req == self.stuck_at:   # odd, and no write ever finishes
                    self.a['seq'] |= 1
                    os.pwrite(self.ack_fd, struct.pack('<I', self.a['seq']), 8)
                    self.unwhole.set()
                    return
                elif self.n_take_req == self.toggle_at:   # a new odd seq every 0.5 ms, never a whole record
                    self.unwhole.set()
                    while not self.stop:
                        self.a['seq'] = (self.a['seq'] | 1) + 2
                        os.pwrite(self.ack_fd, struct.pack('<I', self.a['seq']), 8)
                        time.sleep(0.0005)
                    return
                elif self.n_take_req in self.stall_renders:   # v185: the sample did not return within the bound
                    self.n_take_req += 1
                    self.bounds.append(self.ctl_get(16))
                    self.publish(outcome=6, ack=req)
                else:
                    if self.n_take_req in self.sync_bounded:
                        self.publish(sync_bounded=self.a['sync_bounded'] + 1)
                    self.n_take_req += 1
                    self.bounds.append(self.ctl_get(16))
                    now = page_now(self.page_path)
                    self.base = now if self.base is None else self.base
                    rel = now - self.base
                    self.renders.append(now)
                    with open(self.frames / 'display.rgba', 'r+b') as f:
                        f.write(struct.pack('<Q', rel) * (W * H * 4 // 8))
                    self.present += 1
                    self._write_present(now / 1e9)
                    if self.n_take_req - 1 in self.torn_renders:   # a frame caught mid-write (odd seq)
                        with open(self.frames / 'display.present', 'r+b') as f:
                            f.seek(8)
                            f.write(struct.pack('<Q', 2 * self.present + 1))
                    self.publish(outcome=1, count=self.present, composed=self.present, media=now / 1e9, host_ns=1000, ack=req)
            time.sleep(0.0002)


class QuietFrameStep(FrameStep):
    """the cgroup counter replaced by a still one (the host test box is never quiet); a busy window can be scripted, and so can
    a device thread in uninterruptible sleep (stall_step: the step whose quiet check finds thread 4242 in D for stall_s)"""
    busy_until = 0.0
    stall_step, stall_s, stall_end = None, 0.0, None
    late = ()   # review of #1284 (finding 7): device processes not on the held clock, by step (the host test has no device)

    def _late(self):
        return list(self.late)

    def _device_cpu_us(self):
        return int(time.monotonic() * 1e6) if time.monotonic() < self.busy_until else 1000

    def _tstate(self, tid):
        return 'D' if self.stall_end is not None and time.monotonic() < self.stall_end else 'S'

    def _dthreads(self):
        if self.k == self.stall_step and self.stall_end is None:
            self.stall_end = time.monotonic() + self.stall_s
        return [4242] if self._tstate(4242) == 'D' else []


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = Path(self.d.name)
        # root ruling 2026-11-22: requests, commands, status, replies and frames live in the host-owned control folder (CONTROL =
        # R/control/<run>/); the run folder is the device's to write and is never read for frame control
        self.ctl_dir = self.root / 'control'
        self.run_dir = self.root / 'run'
        self.frames = self.root / 'frames'
        self.ctl_dir.mkdir(mode=0o700)
        self.run_dir.mkdir()
        self.frames.mkdir()
        self.path = self.root / 'prefix/frostline-time-page'
        self.page = TimePage(self.path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(self.page.close)
        self.page.open_step_control()
        self.over = threading.Event()   # the take has ended
        self.addCleanup(self.over.set)

    def until(self, condition):
        """for a thread that drives a running take: True once CONDITION() holds, False once the take is over. Never a count
        of polls: a loaded box reached `paused` after the 2,000 polls of a driver that then gave up, and the take waited on"""
        while not self.over.is_set():
            if condition():
                return True
            time.sleep(0.001)
        return False

    def take(self, opts, dh=None, alive=None, cls=QuietFrameStep, rid='t1'):
        dh = dh or FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        fs = cls(self.page, self.frames, self.ctl_dir, rid, dict({'quiet_ms': 2}, **opts), alive)
        fs.start()
        fs.join(TAKE_HANG_GUARD)   # bounds a hang only
        self.over.set()
        alive = fs.is_alive()
        if alive:   # end it, so a take that outlived the guard does not run on into the next test's (and its fake read a removed page)
            fs.cancel('the test gave up on the take')
            fs.join(5)
        self.assertFalse(alive)
        dh.stop = True   # one fake DisplayHost per take (a second take maps the same files)
        dh.join(5)
        return fs.reply, dh


class HoldTests(Base):
    def test_hold_reads_exactly_b_and_moves_both_clocks(self):
        now = page_now(self.path)
        real0 = page_now(self.path, real=True)
        am0, hm0, n0 = self.page.am, self.page.hm, self.page.n
        b = self.page.hold(now + 5000000)
        # Exactly the target, unless the live clock passed it before the hold took its slot (this process stalled more than 5 ms
        # between page_now and hold: 3 pr_checks 12-08/09); then b is the clock at that slot's start, never earlier.
        self.assertEqual(b, max(now + 5000000, am0 + max(0, self.page.hm - hm0) // n0))
        time.sleep(0.01)
        self.assertEqual(page_now(self.path), b)   # held: host time passes, device time does not
        raw = Path(self.path).read_bytes()
        self.assertEqual(struct.unpack_from('<2q', raw, 16), (self.page.hm, self.page.hr))   # the cap is the slot start
        b2 = self.page.hold(b + 16666667)
        self.assertEqual(b2, b + 16666667)   # a held clock stands still: an advance lands exactly, however late it comes
        self.assertEqual(page_now(self.path), b2)
        real = page_now(self.path, real=True)
        self.assertEqual(real - page_now(self.path), self.page.ar - self.page.am)
        self.assertGreaterEqual(real, real0)

    def test_holding_a_live_clock_behind_it_returns_the_clock(self):
        # what a stall before a hold makes of any target: a live clock already past it. The hold takes the clock at its slot.
        am0, hm0, n0 = self.page.am, self.page.hm, self.page.n
        target = page_now(self.path) - 10**6
        b = self.page.hold(target)
        self.assertEqual(b, am0 + max(0, self.page.hm - hm0) // n0)
        self.assertGreater(b, target)
        self.assertEqual(page_now(self.path), b)

    def test_hold_never_goes_back(self):
        b = self.page.hold(page_now(self.path) + 10 ** 9)
        self.assertEqual(self.page.hold(b - 10 ** 6), b)

    def test_switch_after_hold_continues_from_b(self):
        b = self.page.hold(page_now(self.path) + 3 * 10 ** 9)
        seg = self.page.switch(1)
        self.assertFalse(self.page.held)
        self.assertEqual(seg['app_mono_ns'], b)
        self.assertEqual(struct.unpack_from('<2q', Path(self.path).read_bytes(), 16), (0, 0))   # pend cleared: time flows
        t = page_now(self.path)
        self.assertGreaterEqual(t, b)
        self.assertLess(t - b, 10 ** 9)


class TakeTests(Base):
    def test_an_animation_that_began_on_a_hold_ends_before_a_later_hold(self):
        """a run loop's timer that rings at a hold a rounding error before its animation's end sets its next date on a clock that stands
        still: that date is the moment it rang at, the run loop takes only a later one, and the timer then rings in 16 years
        (CFRunLoopTimerSetNextFireDate and __CFRunLoopDoTimer, CA::timer_callback and CA::update_timer, in doubles as they count: the wall
        clock in seconds since 2001, steps of 119 ns; the uptime, steps of 7.5 ns after 400 days). No end of an animation reached the app
        from then on: a sheet stayed half open. From every hold of a take (the steps', and the vsyncs' between them), at uptimes of minutes to
        400 days: every length of whole frames, and some with a second animation that begins in the end of the first"""
        held = self._holds()
        reply, dh = self.take({'hz': 60, 'frames': 75})
        self.assertTrue(reply['ok'], reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-t1.jsonl').read_text().splitlines()]
        steps = [r['b_ns'] - reply['b0_ns'] for r in rows]
        held = [x - reply['b0_ns'] for x in held if x >= reply['b0_ns']]   # the real ones, without the warm-up's

        def rings(holds, begin, length, then):
            """'end' when the timer finds the end due at a hold, 'lost' when its next date is not later than the one it rang at"""
            end = begin / 1e9 + length + then

            def wall(t):   # CFAbsoluteTimeGetCurrent, on 2027-01-02
                return (820566463 * 10 ** 9 + t - holds[0]) / 1e9

            def moment(t):   # CA's date for the end, and the run loop's moment for that date
                now = wall(t)
                date = now + (end - t / 1e9)
                return t if date < now else t + int((date - now) * 1e9)
            due = moment(begin)
            for b in holds:
                while b > begin and due <= b:
                    if end <= b / 1e9:
                        return 'end'
                    due, rang = moment(b), due
                    if due <= rang:
                        return 'lost'
            return 'later'
        lost, n = [], 0
        for up_s in (300, 14636, 1036800, 8640000, *range(34560000, 34560070, 7)):   # five minutes to 400 days
            b0 = up_s * 10 ** 9 // 500000010 * 500000010 + 3125000
            holds = [b0 + x for x in held]
            for j in range(0, 24):
                for length, then in [(k / 60, 0) for k in range(3, 61)] + [(x, y) for x in (.1, .2, .25, .35, .5) for y in (.1, .25, .5)]:
                    n += 1
                    if rings(holds, holds[j], length, then) == 'lost':
                        lost.append((up_s, 'step' if held[j] in steps else 'vsync', j, round(length * 60), round(then * 60)))
        self.assertEqual((n, lost[:5], len(lost)), (n, [], 0))
        self.assertLess(max(x - k * 16666667 for k, x in enumerate(steps)), 1000)   # and a frame stays the display's: below 1 us in 75

    def test_one_composed_frame_per_step_at_b_k(self):
        reply, dh = self.take({'hz': 60, 'frames': 6, 'save': 'all'})
        self.assertTrue(reply['ok'], reply)
        self.assertEqual((reply['steps'], reply['composed_steps'], reply['unchanged_steps'], reply['missed'], reply['busy_steps']),
                         (6, 6, 0, 0, 0))
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-t1.jsonl').read_text().splitlines()]
        b0 = reply['b0_ns']
        self.assertEqual([r['b_ns'] - b0 for r in rows], [k * 16666670 for k in range(6)])
        self.assertEqual(dh.renders, [r['b_ns'] for r in rows])   # every render saw the held B_k, nothing else
        self.assertEqual([r['present'] for r in rows], list(range(1, 7)))
        self.assertEqual(len({r['sha'] for r in rows}), 6)
        pngs = sorted((self.ctl_dir / 'frame-step-t1').iterdir())
        self.assertEqual(len(pngs), 6)
        self.assertTrue(all(p.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n' for p in pngs))
        # the end: the parked link handed back (take 0, outcome 4), the clocks flowing again from the last B
        self.assertEqual(dh.ctl_get(12), 0)
        self.assertEqual((reply['released'], dh.released), (4, 1))
        self.assertFalse(self.page.held)
        self.assertEqual(reply['n_after'], 1)
        self.assertGreaterEqual(page_now(self.path), rows[-1]['b_ns'])
        status = json.loads((self.ctl_dir / 'frostline-frame-step-t1.status').read_text())
        self.assertEqual((status['state'], status['ok']), ('done', True))

    def test_two_takes_give_the_same_frames(self):
        a, _ = self.take({'frames': 5}, rid='a')
        b, _ = self.take({'frames': 5}, dh=FakeDisplayHost(self.frames, self.path), rid='b')
        self.assertTrue(a['ok'] and b['ok'])
        self.assertEqual(a['sha_all'], b['sha_all'])
        self.assertGreater(b['b0_ns'], a['b0_ns'])

    def test_pause_waits_for_an_input_plan(self):
        def tap():
            st = self.ctl_dir / 'frostline-frame-step-p.status'
            if self.until(lambda: st.exists() and json.loads(st.read_text()).get('state') == 'paused'):
                (self.frames / 'frostline-input-plan-1.req').write_bytes(b'x')
        threading.Thread(target=tap, daemon=True).start()
        reply, _ = self.take({'frames': 4, 'pause_at': 1}, rid='p')
        self.assertTrue(reply['ok'], reply)
        self.assertNotIn('pause_timed_out', reply)
        self.assertEqual(reply['steps'], 4)

    def test_a_busy_step_proceeds_after_its_budget(self):
        class Busy(QuietFrameStep):
            pass
        Busy.busy_until = time.monotonic() + 3600
        reply, _ = self.take({'frames': 2, 'quiet_budget_ms': 10, 'warmup_max': 5, 'start_quiet_s': 0.05}, cls=Busy)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['busy_steps'], 2)

    def test_a_busy_step_spends_one_quiet_budget_not_one_per_wait(self):
        """density-07/density-3 (MEASURED 4.38.33, a one-core spinner in the launch cgroup): a step on a device that never goes quiet
        took 8.1 s, its glass-tick, vsync, hold and post-render waits each spending the whole 2 s budget. Once a wait of a step is busy,
        its later waits get one quiet window: a busy step costs about one budget (waits that go quiet are not capped).
        Judged wait by wait: in each step one wait spends the budget and every other stays under half of it (an uncapped later wait
        spends the whole budget again). A one-window wait has no host-time bound on a loaded box (each CPU sample is read again
        while its read takes over 1 ms), so the budget is long beside that. MEASURED 12-10, the take thread starved (2 busy threads
        in the process): one-window waits took up to 670 ms at a 50 ms switch interval and 1317 ms at 100 ms (7 ms idle). The old
        bound (one 300 ms budget plus 4 x 60 ms) failed capped steps at 573-630 ms; a 1000 ms budget judged at half failed them too."""
        budget_ms = 4000
        Busy = self.busy()
        reply, _ = self.take({'frames': 2, 'quiet_budget_ms': budget_ms, 'warmup_max': 5, 'start_quiet_s': 0.05, 'hz': 60}, cls=Busy, rid='bb')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['busy_steps'], 2, reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-bb.jsonl').read_text().splitlines()]
        for row in rows:
            waits = {f: row[f] for f in ('hint_ms', 'vsync_ms', 'quiet_ms', 'gate_ms', 'post_ms') if f in row}
            spent = [f for f, ms in waits.items() if ms >= 0.9 * budget_ms]
            self.assertEqual(len(spent), 1, row)   # one wait spent the budget
            self.assertTrue(all(ms < budget_ms / 2 for f, ms in waits.items() if f not in spent), row)   # the others: one quiet window each

    # -- density-07: a device that never goes quiet, and a late warm-up link --
    def busy(self, **attrs):
        return type('Busy', (QuietFrameStep,), dict(attrs, busy_until=time.monotonic() + 3600))

    def test_a_device_that_never_goes_quiet_does_not_spend_the_quiet_budget_on_every_warm_up_step(self):
        """a resting chain's link is up to 5 s of device time ahead: 300 warm-up steps at the quiet budget each (61 at 2 s filled
        the freeze's 120 s)"""
        dh = FakeDisplayHost(self.frames, self.path, link_due_ns=5 * 10**9)
        reply, _ = self.take({'frames': 1, 'quiet_budget_ms': 200, 'start_quiet_s': 0.1}, dh=dh,
                             cls=self.busy(WARM_STEP_S=0.05, WARM_BUSY_S=0.2))
        self.assertTrue(reply['ok'], reply)
        self.assertTrue(reply['start_busy'], reply)
        self.assertLess(reply['warmup_steps'], 120, reply)   # a few waited out, then WARM_STRIDE frames a step: not 300
        self.assertTrue(4 <= reply['warmup_busy_steps'] <= reply['warmup_steps'], reply)

    def test_a_quiet_device_still_warms_up_one_frame_a_step(self):
        dh = FakeDisplayHost(self.frames, self.path, link_due_ns=5 * 10**8)
        reply, _ = self.take({'frames': 1, 'start_quiet_s': 0.1}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['warmup_busy_steps'], 0, reply)
        self.assertGreaterEqual(reply['warmup_steps'], 30, reply)

    def test_a_quiet_device_warms_up_one_frame_a_step_when_each_hold_stalls_mid_write(self):
        """the 12-07 flake made certain: every hold stalls 20 ms after it marks the page "readers wait" (a loaded box between
        two pwrites), and the fake DisplayHost reads the page as the device does, so the link still fires 30 steps in"""
        page, pw = self.page, self.page._pw

        def stalling(data, off):
            pw(data, off)
            if off == page.OFF_PEND and data == struct.pack('<2q', -1, -1):
                time.sleep(0.02)
        page._pw = stalling
        dh = FakeDisplayHost(self.frames, self.path, link_due_ns=5 * 10**8)
        reply, _ = self.take({'frames': 1, 'start_quiet_s': 0.1}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertGreaterEqual(reply['warmup_steps'], 30, reply)

    def test_a_link_whose_sample_returns_after_the_last_warm_up_frame_is_waited_for(self):
        """the link fires at the last warm-up step (the take's first hold, then 12 warm-up holds) and its sample comes back 0.6 s
        later. A link due at 100 ms of device time raced 0.6 s of host time against 6 more steps: a starved take made 8 (12-10)"""
        dh = FakeDisplayHost(self.frames, self.path, link_at_hold=1 + 12, park_delay_s=0.6)
        reply, _ = self.take({'frames': 1, 'warmup_max': 12, 'start_quiet_s': 0}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['warmup_steps'], 12, reply)

    def test_a_chain_that_never_parks_is_refused_after_the_wait(self):
        quick = type('Quick', (QuietFrameStep,), {'WARM_PARK_S': 0.3})
        reply, _ = self.take({'frames': 1, 'warmup_max': 12}, dh=FakeDisplayHost(self.frames, self.path, park_after=0), cls=quick)
        self.assertFalse(reply['ok'], reply)
        self.assertIn('no paced link parked within 12 warm-up steps', reply['error'])
        self.assertGreaterEqual(reply['wall_s'], 0.3, reply)

    def test_a_freeze_gives_a_busy_device_3_s_before_it_starts_a_fixed_take_30(self):
        for rid, opts, want in (('i', {'interactive': True}, 3), ('f', {}, 30), ('g', {'interactive': True, 'start_quiet_s': 7}, 7)):
            self.assertEqual(QuietFrameStep(self.page, self.frames, self.ctl_dir, rid, opts, None).start_quiet_s, want)

    def test_a_thread_in_uninterruptible_sleep_keeps_the_step_from_being_quiet(self):
        """lab 3 v181 (MEASURED): the CPU-only rule passed while the app's main thread waited in the kernel (D state, compaction
        stalls), so half the push work landed one step later; such a thread now holds the step, then a whole new window runs"""
        class Stalled(QuietFrameStep):
            stall_step, stall_s = 1, 0.12
        reply, _ = self.take({'frames': 3, 'post_quiet': False}, cls=Stalled, rid='d')
        self.assertTrue(reply['ok'], reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-d.jsonl').read_text().splitlines()]
        self.assertEqual(reply['d_steps'], 1)
        self.assertEqual(rows[1]['d_threads'], [4242])
        self.assertGreaterEqual(rows[1]['d_ms'], 100)
        # a full window after the thread woke (in the step's tick or vsync hold or at B_k, whichever window it fell in; lab 3 v183,
        # v184)
        self.assertGreaterEqual(max(rows[1]['quiet_ms'], rows[1].get('vsync_ms', 0), rows[1].get('hint_ms', 0)), rows[1]['d_ms'] + 2)
        self.assertFalse(rows[1]['busy'])
        self.assertNotIn('d_ms', rows[0])
        self.assertNotIn('d_threads', rows[2])

    def test_dstate_off_is_the_cpu_rule_alone(self):
        class Stalled(QuietFrameStep):
            stall_step, stall_s = 1, 0.5
        reply, _ = self.take({'frames': 3, 'dstate': False, 'post_quiet': False}, cls=Stalled, rid='e')
        self.assertTrue(reply['ok'], reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-e.jsonl').read_text().splitlines()]
        self.assertEqual(reply['d_steps'], 0)
        self.assertLess(rows[1]['quiet_ms'], 400)

    def test_the_clock_moves_only_after_a_quiet_window_after_the_render(self):
        reply, dh = self.take({'frames': 3}, rid='q')
        self.assertTrue(reply['ok'], reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-q.jsonl').read_text().splitlines()]
        self.assertTrue(all(r['post_ms'] >= 2 for r in rows), rows)
        reply, _ = self.take({'frames': 2, 'post_quiet': False}, dh=FakeDisplayHost(self.frames, self.path), rid='r')
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-r.jsonl').read_text().splitlines()]
        self.assertTrue(all('post_ms' not in r for r in rows), rows)

    def test_resume_go_ignores_plans_and_waits_for_the_go_file(self):
        """lab 3 v181: frostline take writes every input plan while paused, then one go file"""
        go = self.ctl_dir / 'frostline-frame-step-g.go'
        st = self.ctl_dir / 'frostline-frame-step-g.status'
        resumed_early = []

        def state():
            try:
                return json.loads(st.read_text()).get('state')
            except (OSError, ValueError):   # not there yet, or caught between the writer's truncate and write
                return None

        def driver():
            for _ in range(15000):
                if state() == 'paused':
                    (self.frames / 'frostline-input-plan-1.bin').write_bytes(b'plan')
                    # A plan alone does not resume the take: it stays paused for 0.2 s after the plan, by its own status. (The old
                    # test asserted pause_wait_s >= 0.19 against this sleep; the take starts that clock a few ms after it writes
                    # `paused`, so a busy box read 0.189.)
                    end = time.monotonic() + 0.2
                    while time.monotonic() < end:
                        if state() not in ('paused', None):
                            resumed_early.append(state())
                        time.sleep(0.002)
                    go.write_text('')
                    return
                time.sleep(0.002)
        class SlowAfterPaused(QuietFrameStep):
            # check pool 12-14 ("0.0 not greater than 0.0"): a busy box stalled the take between writing `paused` and starting
            # its wait clock, so the go file written 0.2 s after `paused` was already there and the wait read 0.0. Scripted here.
            def _status(self, **kw):
                super()._status(**kw)
                if kw.get('state') == 'paused':
                    time.sleep(0.3)
        threading.Thread(target=driver, daemon=True).start()
        reply, _ = self.take({'frames': 4, 'pause_at': 1, 'resume': 'go'}, cls=SlowAfterPaused, rid='g')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(resumed_early, [], 'the plan resumed the take')
        # the wait is timed from before `paused` is written: it covers the whole time a client saw the take paused
        self.assertGreaterEqual(reply['pause_wait_s'], 0.2)
        self.assertNotIn('pause_timed_out', reply)

    def test_b0_sits_at_the_asked_phase_of_the_apps_vsync_grid(self):
        """lab 3 v181 (MEASURED): the app's display link keeps its live grid in a take, so B_0 fixes every frame's phase"""
        v = time.clock_gettime_ns(time.CLOCK_MONOTONIC) - 123_456_789
        reply, _ = self.take({'frames': 3, 'vsync_ns': v, 'vsync_phase_ns': 1_000_000}, rid='v')
        self.assertTrue(reply['ok'], reply)
        off = (reply['b0_ns'] - v - 1_000_000) % 16666667   # the display's grid: whole device ns (lab 3 v183)
        self.assertEqual(off, 0)
        self.assertEqual(reply['vsync_phase_ns'], 1_000_000)

    def _holds(self):
        held = []
        real = self.page.hold
        def hold(b, owner=None):
            r = real(b, owner=owner)
            held.append(r)
            return r
        self.page.hold = hold
        self.addCleanup(setattr, self.page, 'hold', real)
        return held

    def test_each_step_holds_first_at_the_vsync_inside_it(self):
        """lab 3 v183 (MEASURED): UIKit defers each display-link frame to its update cycle, whose timers are due 0.4-2.1 ms
        after the vsync; a held step that makes both due at once lost the frame whenever the update cycle ran first. Each step
        now holds at its vsync (grid n * 16666667 device ns), waits for quiet, then holds at B_k, which sits 3/16 of a period
        after the vsync by default (lab 3 v184; half a period with hint_hold off)."""
        held = self._holds()
        reply, dh = self.take({'hz': 60, 'frames': 5}, rid='vs')
        self.assertTrue(reply['ok'], reply)
        self.assertTrue(reply['vsync_split'])
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-vs.jsonl').read_text().splitlines()]
        P = 16666667
        self.assertEqual(rows[0]['b_ns'] % P, P * 3 // 16)
        self.assertEqual(dh.renders, [r['b_ns'] for r in rows])   # renders only at B_k
        for prev, row in zip(rows, rows[1:]):
            v = row['b_ns'] // P * P
            self.assertTrue(prev['b_ns'] < v < row['b_ns'])
            i = held.index(row['b_ns'])
            self.assertEqual(held[i - 1], v + 3 * row['k'])   # the vsync, then B_k
            self.assertIn('vsync_ms', row)
            self.assertLess(row['h_vsync'], row['h_hold'])
        self.assertNotIn('vsync_ms', rows[0])

    def test_b0_sits_on_the_glass_hint_grid(self):
        """lab 3 v184 (DESIGN-lab3-glass-hint-grid.md): glass_hint.m ticks at n * 6 vsyncs + a quarter frame of device time, so
        B_0 sits on a vsync whose index is a multiple of 6 (vsync_align) and the tick lands on steps k = 0 mod 6 in every take"""
        P = 16666667
        held = self._holds()
        reply, _ = self.take({'hz': 60, 'frames': 8}, rid='al')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['vsync_align'], 30)   # lab 3 v185: both grids (hint 6, luma 15)
        self.assertTrue(reply['hint_hold'])
        self.assertEqual(reply['b0_ns'] % (6 * P), P * 3 // 16)   # B_k after the update cycle's timers, before the tick
        self.assertEqual(reply['b0_ns'] % (30 * P), P * 3 // 16)   # and on the luma grid: its bucket edges at the same k in every take
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-al.jsonl').read_text().splitlines()]
        # the tick (6nP + P/4) falls between B_0 and V_1, and between B_6 and V_7: its own hold, then the vsync, then B_k
        self.assertEqual([r['k'] for r in rows if 'hint_ms' in r], [1, 7])
        for k in (1, 7):
            v = rows[k]['b_ns'] // P * P
            i = held.index(rows[k]['b_ns'])
            self.assertEqual(held[i - 3:i + 1], [rows[k - 1]['b_ns'], v - P + P // 4 + 3 * k, v + 3 * k, rows[k]['b_ns']])
            self.assertEqual((v - P) % (6 * P), 0)
            self.assertLess(rows[k]['h_hint'], rows[k]['h_vsync'])
            self.assertLess(rows[k]['h_vsync'], rows[k]['h_hold'])
        held.clear()
        reply, _ = self.take({'hz': 60, 'frames': 8, 'hint_hold': False}, rid='nh')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['b0_ns'] % (6 * P), P // 2)   # the v183 phase
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-nh.jsonl').read_text().splitlines()]
        self.assertFalse(any('hint_ms' in r for r in rows))
        i = held.index(rows[6]['b_ns'])
        self.assertEqual(held[i - 1], rows[6]['b_ns'] // P * P + 3 * 6)
        reply, _ = self.take({'hz': 60, 'frames': 2, 'vsync_align': 1}, rid='a1')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['vsync_align'], 1)
        self.assertEqual(reply['b0_ns'] % P, P * 3 // 16)

    def test_the_runner_grid_matches_the_glass_hinter(self):
        src = (REPO / 'runtime/linux-ui-observer/glass/glass_hint.m').read_text()
        self.assertIn('#define GH_VSYNC_NS 16666667ULL', src)
        self.assertIn('#define GH_GRID_VSYNCS 6ULL', src)
        dh = (REPO / 'runtime/arm-display/glass/glass_ca.c').read_text()   # DisplayHost reads the hint file on the same grid
        self.assertIn('#define FG_HINT_VSYNC_NS 16666667ull', dh)
        self.assertIn('#define FG_HINT_GRID_NS (6ull * FG_HINT_VSYNC_NS)', dh)
        self.assertIn("self.vsync_align = int(o.get('vsync_align') or 30)", RUN)
        self.assertEqual(FrameStep.HINT_GRID_VSYNCS, 6)
        # lab 3 v185: DisplayHost's luma measurement bucket, 15 vsyncs of the same clock, edge half a frame after the vsync
        self.assertIn('#define FG_LUMA_GRID_VSYNCS 15ull', dh)
        self.assertIn('#define FG_LUMA_GRID_NS (FG_LUMA_GRID_VSYNCS * FG_HINT_VSYNC_NS)', dh)
        self.assertIn('(dev + FG_LUMA_GRID_NS - FG_HINT_VSYNC_NS / 2) / FG_LUMA_GRID_NS', dh)
        self.assertEqual(30 % 15, 0)
        self.assertEqual(30 % 6, 0)
        cpu = (REPO / 'runtime/arm-display/glass/glass_cpu.c').read_text()
        self.assertEqual(cpu.count('fg_luma_due(st, now_ns)'), 2, 'both luma sites use the one predicate')
        self.assertIn('if (fg_cpu_luma_bucket < 0) return now_ns - st->last_luma_ns >= 250000000ull;', cpu)   # the kill switch
        self.assertIn("int(o.get('vsync_period_ns') or 16666667)", RUN)

    def test_vsync_split_off_holds_once_per_step(self):
        held = self._holds()
        reply, _ = self.take({'frames': 4, 'vsync_split': False}, rid='nv')
        self.assertTrue(reply['ok'], reply)
        self.assertFalse(reply['vsync_split'])
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-nv.jsonl').read_text().splitlines()]
        self.assertFalse(any('vsync_ms' in r for r in rows))
        start = held.index(rows[1]['b_ns'])
        self.assertEqual(held[start:start + 3], [r['b_ns'] for r in rows[1:]])

    def test_the_take_starts_once_the_device_is_idle(self):
        class Late(QuietFrameStep):
            pass
        Late.busy_until = time.monotonic() + 0.4
        reply, _ = self.take({'frames': 2, 'quiet_budget_ms': 50}, cls=Late, rid='s')
        self.assertTrue(reply['ok'], reply)
        self.assertNotIn('start_busy', reply, reply)
        self.assertEqual(reply['busy_steps'], 0, reply)
        Late.busy_until = time.monotonic() + 3600
        # warmup_max 3 ended the take with "no paced link parked within 3 warm-up steps" when the box was slow (ok false, no start_busy)
        reply, _ = self.take({'frames': 1, 'quiet_budget_ms': 20, 'start_quiet_s': 0.1, 'warmup_max': 100}, cls=Late, rid='s2',
                             dh=FakeDisplayHost(self.frames, self.path))
        self.assertTrue(reply.get('start_busy'), reply)

    def test_a_stall_between_the_time_stamp_and_the_counter_read_does_not_make_a_busy_device_quiet(self):
        """the CPU counter of a device that uses a whole core, read with a 50 ms stall after the time stamp at the first sample of
        every quiet check (a loaded box): the span then held less CPU than it should and the check reported quiet, so a take
        that must wait out a busy device started on it ('start_busy' missing, seen at host load 70). Each sample is now timed
        around its read and a slow read is taken again."""
        class Stalled(QuietFrameStep):
            first = False

            def _quiet(self, budget_s=None):
                self.first = True   # the first counter read of this check stalls
                return super()._quiet(budget_s)

            def _device_cpu_us(self):
                if self.first:
                    self.first = False
                    t = time.monotonic()
                    time.sleep(0.05)
                    return int(t * 1e6) + 50_000 if time.monotonic() < self.busy_until else 1000   # the value is 50 ms later than t
                return super()._device_cpu_us()
        Stalled.busy_until = time.monotonic() + 3600
        reply, _ = self.take({'frames': 1, 'quiet_budget_ms': 20, 'start_quiet_s': 0.1, 'warmup_max': 100}, cls=Stalled, rid='st',
                             dh=FakeDisplayHost(self.frames, self.path))
        self.assertTrue(reply['ok'], reply)
        self.assertTrue(reply.get('start_busy'), reply)

    def test_a_counter_that_goes_away_during_a_quiet_check_is_unmeasured_not_a_crash(self):
        """the device's CPU counter read as None after the first sample of a check (its cgroup ended), and again for the sample
        that restarts a window after a D-state wait: the check treats it as it treats a first sample with no counter (quiet, no CPU
        figure), where it used to subtract None ("TypeError ... NoneType")"""
        class Vanishing(QuietFrameStep):
            began = 0.0
            saw_d = False
            mode = 'mid'

            def _quiet(self, budget_s=None):
                self.began = time.monotonic()
                return super()._quiet(budget_s)

            def _device_cpu_us(self):
                # 'mid': the counter is gone from the sample at which the span first reaches a whole window (the old check
                # compared only then, so an earlier None went unnoticed)
                if self.mode == 'mid' and time.monotonic() - self.began >= self.quiet_s:
                    return None
                if self.mode == 'restart' and self.saw_d:
                    self.saw_d = False
                    return None
                return super()._device_cpu_us()

            def _dthreads(self):
                found = super()._dthreads()
                self.saw_d = self.saw_d or bool(found)
                return found
        Vanishing.busy_until = 0.0
        reply, _ = self.take({'frames': 2, 'post_quiet': False}, cls=Vanishing, rid='v1')
        self.assertTrue(reply['ok'], reply)

        class Restart(Vanishing):
            mode = 'restart'
            stall_step, stall_s = 1, 0.12
        reply, _ = self.take({'frames': 3, 'post_quiet': False}, cls=Restart, rid='v2')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['d_steps'], 1, reply)   # the D-state wait ran: the restart sample was the one that came back None

    def test_input_waiting_at_the_gate_goes_out_after_the_quiet_step_then_the_step_settles_again(self):
        """lab 3 v181 input gate: an injector waiting at B_k is let through only after the step is quiet, and up to B_k"""
        dh = FakeDisplayHost(self.frames, self.path)
        seen = {}

        def injector():
            st = self.ctl_dir / 'frostline-frame-step-i.status'
            if not self.until(lambda: st.exists() and json.loads(st.read_text()).get('step', -1) >= 1):
                return
            dh.publish(gate_wait=1)   # an event is due: the injector waits at the gate
            if self.until(lambda: dh.ctl_get(24, '<Q')):
                seen['gate_ns'], seen['seq'] = dh.ctl_get(24, '<Q'), dh.ctl_get(32)
                dh.publish(gate_wait=0)
        threading.Thread(target=injector, daemon=True).start()
        reply, _ = self.take({'frames': 5}, dh=dh, rid='i')
        self.assertTrue(reply['ok'], reply)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-i.jsonl').read_text().splitlines()]
        gated = [r for r in rows if 'gate_ms' in r]
        self.assertEqual(reply['input_steps'], 1)
        self.assertEqual(len(gated), 1)
        self.assertEqual(seen['gate_ns'], gated[0]['b_ns'])   # opened up to the held time of that step, not beyond
        self.assertGreaterEqual(gated[0]['gate_ms'], 2)   # and the step waited for quiet after the input
        self.assertEqual(seen['seq'], 1)

    def test_no_ack_ends_the_take_and_gives_the_clock_back(self):
        dh = FakeDisplayHost(self.frames, self.path, ack=False)
        reply, _ = self.take({'frames': 3, 'ack_timeout_s': 1}, dh=dh)
        self.assertFalse(reply['ok'])
        self.assertIn('no frame-step ack', reply['error'])
        self.assertFalse(self.page.held)
        self.assertEqual(struct.unpack_from('<2q', Path(self.path).read_bytes(), 16), (0, 0))

    def test_a_dead_launch_ends_the_warm_up(self):
        reply, _ = self.take({'frames': 3}, dh=FakeDisplayHost(self.frames, self.path, park_after=0), alive=lambda: False)
        self.assertFalse(reply['ok'])
        self.assertIn('launch ended', reply['error'])
        self.assertFalse(self.page.held)

    def test_refusals(self):
        self.assertIn('started with frame stepping', FrameStep.refusal({}, self.frames))
        (self.frames / 'display.step').write_bytes(b'\0' * 4096)
        self.assertIsNone(FrameStep.refusal({'hz': 60, 'frames': 90, 'pause_at': 10, 'save': [1, 2]}, self.frames))
        for bad, word in (({'hz': 0}, 'hz'), ({'frames': True}, 'frames'), ({'pause_at': 90, 'frames': 90}, 'pause_at'),
                          ({'save': 'some'}, 'save'), ({'quiet_core': 0}, 'quiet_core'), ([], 'object'),
                          ({'dstate': 1}, 'dstate'), ({'post_quiet': 'no'}, 'post_quiet'), ({'resume': 'now'}, 'resume'),
                          ({'vsync_ns': -1}, 'vsync_ns'), ({'start_quiet_s': 900}, 'start_quiet_s'),
                          ({'vsync_split': 'yes'}, 'vsync_split'), ({'vsync_period_ns': 10}, 'vsync_period_ns'),
                          ({'vsync_align': 0}, 'vsync_align'), ({'hint_hold': 1}, 'hint_hold'),
                          ({'hint_offset_ns': -1}, 'hint_offset_ns')):
            self.assertIn(word, FrameStep.refusal(bad, self.frames))


class StallTests(Base):
    """lab 3 v185 (DESIGN-lab3-v185-step-keyboard.md, root-approved): DisplayHost's sample bound. The runner hands the bound to
    DisplayHost in the page, a stalled step (outcome 6) moves the clock and the take goes on, and the reply names every stalled step
    and says the take is not frame-exact."""

    def test_the_bound_is_in_the_page_for_the_take_only(self):
        reply, dh = self.take({'frames': 4})
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['sample_timeout_ms'], 2000)
        self.assertTrue(dh.bounds and set(dh.bounds) == {2000}, dh.bounds)
        self.assertEqual(self.page.ctl_get(self.page.CTL_SAMPLE_BOUND), 0, 'cleared at the end')
        self.assertTrue(reply['frame_exact'])
        reply, dh = self.take({'frames': 3, 'sample_timeout_ms': 0}, rid='t0')
        self.assertEqual(set(dh.bounds), {0}, 'sample_timeout_ms 0 = no bound (v184)')

    def test_stalled_steps_move_the_clock_and_are_named(self):
        dh = FakeDisplayHost(self.frames, self.path, stall_renders={1, 2})
        reply, _ = self.take({'frames': 6}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['steps'], 6)
        self.assertEqual(reply['stalled_steps'], 2)
        self.assertEqual(len(reply['stalled_k']), 2)
        self.assertFalse(reply['frame_exact'], 'a stalled step is never claimed frame-exact')
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-t1.jsonl').read_text().splitlines()]
        self.assertEqual([r['k'] for r in rows if r['outcome'] == 6], reply['stalled_k'])
        self.assertEqual(len(dh.renders), 4)
        self.assertFalse(self.page.held)

    def test_refusal_and_summary(self):
        FakeDisplayHost(self.frames, self.path)   # writes FRAMES/display.step
        self.assertIn('sample_timeout_ms', FrameStep.refusal({'sample_timeout_ms': -1}, self.frames) or '')
        self.assertIsNone(FrameStep.refusal({'sample_timeout_ms': 0}, self.frames))
        for key in ('stalled_steps', 'stalled_k', 'frame_exact'):
            self.assertIn(key, FrameStep.SUMMARY_KEYS)

    def test_displayhost_bound_in_source(self):
        src = (REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
        self.assertIn('getenv("FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT")', src)   # the kill switch
        self.assertIn('if(atomic_compare_exchange_strong(&cvStepActive,&want,0))cvstep_ack(r,6);', src)   # the bound acks once
        self.assertIn('n!=atomic_load_explicit(&cvStepActiveIssue', src)   # a late sample never acks a later step
        self.assertIn('if(back){atomic_fetch_add_explicit(&cvStepIssued,1', src)   # the release block is counted too
        self.assertIn('if(__builtin_expect(!cvStepCtl,1))return;', src)   # live mode: one load, as before
        self.assertIn("CTL_REQ, CTL_TAKE, CTL_SAMPLE_BOUND, CTL_FLAGS, CTL_GATE_NS, CTL_GATE_SEQ = 8, 12, 16, 20, 24, 32", RUN)
        self.assertIn("if fl_switch('FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT', '') == '0':", RUN)   # the kill switch reaches DisplayHost


class AckSeqlockTests(Base):
    """12-18 (FLAKES.md, test_frame_step x2 at ce19b3001 and 30fa44b22): the runner's ack reader gave up after 64 reads, 11-18 ms,
    and a writer descheduled between its pwrites longer than that failed the take and its release (MEASURED: 3 of 4,000 fake writes
    on a loaded box held seq odd 11-29 ms). A slow writer is waited for; a stuck one fails at ACK_SETTLE_S; a guest that keeps
    moving the seq fails at ACK_READ_MAX_S"""

    def test_a_writer_paused_mid_write_is_waited_for(self):
        dh = FakeDisplayHost(self.frames, self.path, mid_write_s=0.05)
        reply, _ = self.take({'frames': 6}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual((reply['steps'], reply['released']), (6, 4))
        self.assertNotIn('release_error', reply)
        self.assertGreaterEqual(dh.paused, 7, 'every step ack and the release were held 50 ms mid-write')

    def test_a_writer_stuck_mid_write_fails_the_take_at_the_settle_bound(self):
        reply, _ = self.take({'frames': 6}, dh=FakeDisplayHost(self.frames, self.path, stuck_at=2))
        self.assertFalse(reply['ok'])
        self.assertIn('FRAMES/display.step stayed mid-write (seqlock) for 1 s', reply['error'])
        self.assertIn('stayed mid-write (seqlock) for 1 s', reply['release_error'])
        self.assertGreaterEqual(reply['wall_s'], 2 * FrameStep.ACK_SETTLE_S, 'the step and the release each waited it out')
        self.assertFalse(self.page.held, 'the clock is given back')

    def test_a_seq_that_moves_forever_fails_the_take_at_the_read_deadline(self):
        reply, _ = self.take({'frames': 6}, dh=FakeDisplayHost(self.frames, self.path, toggle_at=2))
        self.assertFalse(reply['ok'])
        self.assertIn('FRAMES/display.step gave no whole record (seqlock) in 5 s', reply['error'])
        self.assertIn('gave no whole record (seqlock) in 5 s', reply['release_error'])
        self.assertGreaterEqual(reply['wall_s'], 2 * FrameStep.ACK_READ_MAX_S)
        self.assertFalse(self.page.held, 'the clock is given back')

    def test_the_ack_bounds_read_the_monotonic_clock(self):
        # SEC-3459 finding 1: a wall clock that steps would stretch or cut the bounds, and no timing test sees the swap
        src = re.search(r'^    def _ack\(self.*?(?=^    def )', RUN, re.M | re.S).group(0)
        self.assertIn('time.monotonic()', src)
        self.assertNotRegex(src, r'time\.(time|perf_counter|clock_gettime)\b')

    def cancel_mid_read(self, **fake):
        """(reply, seconds from the cancel to the take's end) for a take cancelled while it reads an ack that is never whole"""
        dh = FakeDisplayHost(self.frames, self.path, **fake)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        fs = QuietFrameStep(self.page, self.frames, self.ctl_dir, 't1', {'quiet_ms': 2, 'frames': 6}, None)
        fs.start()
        self.assertTrue(dh.unwhole.wait(TAKE_HANG_GUARD), 'the fake never reached its unwhole ack')
        t0 = time.monotonic()
        fs.cancel('the test cancelled the take')
        fs.join(TAKE_HANG_GUARD)
        self.took = time.monotonic() - t0
        self.over.set()
        self.assertFalse(fs.is_alive())
        return fs.reply, self.took

    def test_a_cancel_ends_a_read_of_a_stuck_writer_and_the_release_waits_its_bound(self):
        # SEC-3459 finding 2: finish() cancels, then joins 15 s; a read that saw no cancel held it ACK_READ_MAX_S more
        reply, took = self.cancel_mid_read(stuck_at=2)
        self.assertTrue(reply.get('cancelled'), reply)
        self.assertIn('stayed mid-write (seqlock) for 1 s', reply['release_error'])
        self.assertLess(took, 15.0, "finish()'s join")
        self.assertFalse(self.page.held, 'the clock is given back')

    def test_a_cancel_ends_a_read_of_a_moving_seq(self):
        reply, took = self.cancel_mid_read(toggle_at=2)
        self.assertTrue(reply.get('cancelled'), reply)
        self.assertIn('gave no whole record (seqlock) in 5 s', reply['release_error'])
        self.assertLess(took, 15.0, "finish()'s join")
        self.assertFalse(self.page.held, 'the clock is given back')


class SyncBoundTests(Base):
    """lab 3 v186 (addendum to DESIGN-lab3-v185-step-keyboard.md): DisplayHost bounds its CA synchronize during a take and counts
    those renders at page +80; the runner names those steps in the step log and the reply (not as stalled: the clock did not move)."""

    def test_sync_bounded_steps_are_named(self):
        dh = FakeDisplayHost(self.frames, self.path, sync_bounded={2, 3})
        reply, _ = self.take({'frames': 6}, dh=dh)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['sync_bounded_steps'], 2)
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-t1.jsonl').read_text().splitlines()]
        self.assertEqual([r['k'] for r in rows if r.get('sync_bounded')], reply['sync_bounded_k'])
        self.assertEqual(len(reply['sync_bounded_k']), 2)
        self.assertFalse(reply.get('stalled_steps'))
        for key in ('sync_bounded_steps', 'sync_bounded_k'):
            self.assertIn(key, FrameStep.SUMMARY_KEYS)

    def test_displayhost_sync_bound_in_source(self):
        src = (REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
        self.assertIn('if(cvstep_rendering())cvstep_synchronize(', src)   # only while a take renders
        self.assertIn('else ((void (*)(id,SEL))method_getImplementation(sync))(CATransaction.class,sel_registerName("synchronize"));', src)
        self.assertIn('getenv("FROSTLINE_FRAME_STEP_SYNC_BOUND")', src)   # the kill switch (0 = as before)
        helper = src[src.index('static void cvstep_synchronize'):]
        helper = helper[:helper.index('\n}\n')]
        self.assertNotRegex(helper, r'usleep|nanosleep\(|pthread_cond_timedwait|dispatch_after')   # host-time waits only
        self.assertIn('cvstep_wait(&cvSyncDone', helper)
        self.assertIn("fl_switch('FROSTLINE_FRAME_STEP_SYNC_BOUND', '')", RUN)   # forwarded to DisplayHost
        self.assertIn("ACK_FMT = '<8IQQdQII'", RUN)
        self.assertIn('uint32_t c=++cvAck.syncBounded;cvack_publish_locked();', helper)


class PngTests(unittest.TestCase):
    """lab 3 v186: display.rgba is RGBA (frostline look reads it so); a take frame keeps the channel order"""

    def test_take_png_is_rgb_in_display_order(self):
        import zlib
        px = bytes([200, 10, 30, 255, 5, 6, 7, 0]) * 2   # 2x2, a reddish pixel and one with alpha 0
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'f.png'
            FrameStep.png(p, 2, 2, px)
            b = p.read_bytes()
        w, h, depth, ctype = struct.unpack_from('>IIBB', b, 16)
        self.assertEqual((w, h, depth, ctype), (2, 2, 8, 2))
        i = b.index(b'IDAT')
        raw = zlib.decompress(b[i + 4:i + 4 + struct.unpack_from('>I', b, i - 4)[0]])
        self.assertEqual(raw, (b'\x00' + bytes([200, 10, 30, 5, 6, 7])) * 2)


class EndPathTests(Base):
    """lab 3 v185: every way a take can end writes a reply file. v184 MEASURED: the device chain was killed mid-take, the take
    thread ended with ok:false, but the generation loop had stopped calling poll(), so `frostline take` waited 300 s."""

    def reply(self, rid):
        p = self.ctl_dir / ('frostline-time-scale-%s.json' % rid)
        return json.loads(p.read_text()) if p.exists() else None

    def test_a_launch_that_dies_mid_take_still_replies(self):
        self.page.unmapped = lambda: []
        dh = FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        live = [True]
        (self.ctl_dir / 'frostline-time-scale-k.req').write_text(json.dumps({'id': 'k', 'frame_step': {'frames': 5000, 'quiet_ms': 2}}))
        record, err, saves = {}, io.BytesIO(), []
        saved = NS['FrameStep']
        NS['FrameStep'] = QuietFrameStep   # poll builds the take from run.py's own name
        try:
            self.page.poll(self.ctl_dir, record, err, lambda: saves.append(1), frames=self.frames, alive=lambda: live[0])
        finally:
            NS['FrameStep'] = saved
        status = self.ctl_dir / 'frostline-frame-step-k.status'
        end = time.monotonic() + 20
        while time.monotonic() < end and json.loads((status.read_text() if status.exists() else '') or '{}').get('step', 0) < 3:
            time.sleep(0.01)
        live[0] = False   # the device chain is killed; the generation loop leaves without another poll
        self.assertIsNone(self.reply('k'))
        self.page.finish(self.ctl_dir, record, err, lambda: saves.append(1), why='the launch generation ended (exit -9)')
        r = self.reply('k')
        self.assertIsNotNone(r, 'no reply: the CLI would wait out its timeout')
        self.assertFalse(r['ok'])
        self.assertTrue(r['launch_ended'])
        self.assertIn('launch ended', r['error'])
        self.assertIsNone(self.page.take)
        self.assertFalse(self.page.held, 'the clock is given back')
        self.assertEqual(record['time_scale']['frame_steps'][0]['id'], 'k')
        self.assertIn(b'frostline-frame-step ', err.getvalue())
        dh.stop = True
        dh.join(5)

    def test_a_take_that_does_not_end_is_answered_for(self):
        class Stuck(threading.Thread):
            rid, reply, n_prev, abandoned = 's', None, 1, False

            def cancel(self, why=None):
                pass

            def run(self):
                time.sleep(1.0)
        self.page.take = Stuck(daemon=True)
        self.page.take.start()
        self.page.finish(self.ctl_dir, {}, io.BytesIO(), lambda: None, why='the launch generation ended (exit 137)', join_s=0.05)
        r = self.reply('s')
        self.assertFalse(r['ok'])
        self.assertIn('did not end within', r['error'])
        self.assertIn('exit 137', r['error'])

    def test_requests_nobody_took_are_answered(self):
        (self.ctl_dir / 'frostline-time-scale-q.req').write_text(json.dumps({'id': 'late', 'frame_step': {}}))
        (self.ctl_dir / 'frostline-time-scale-junk.req').write_text('{not json')
        self.page.finish(self.ctl_dir, {}, io.BytesIO(), lambda: None)
        self.assertIn('refused: the launch ended', self.reply('late')['error'])
        self.assertFalse(self.reply('junk')['ok'])
        self.assertEqual(list(self.ctl_dir.glob('*.req')), [])

    def test_finish_without_a_take_is_a_no_op(self):
        self.page.finish(self.ctl_dir, {}, io.BytesIO(), lambda: None)
        self.assertEqual(list(self.ctl_dir.iterdir()), [])

    def test_the_runner_calls_finish_when_a_generation_ends_and_on_the_way_out(self):
        gen = RUN.index("TIME_PAGE['page'].finish(control, record, err, save")
        self.assertLess(RUN.rindex('proc.wait()', 0, gen), gen)
        self.assertLess(gen, RUN.index("record['launch'].update(exit=proc.returncode", gen))
        out = RUN.index("if page := TIME_PAGE.pop('page', None):")
        self.assertLess(RUN.index('page.finish(', out), RUN.index('page.close()', out))


class DeviceSourceTests(unittest.TestCase):
    """the device halves (built only for the device): the step page, its guards, and the park in the paced chain"""
    GCA = (REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
    HS = (REPO / 'runtime/arm-frontboard-provider/host_scene.m').read_text()

    def test_park_only_during_a_take(self):
        park = self.GCA[self.GCA.index('int cv_gca_frame_step_park(void (^link)(void)) {'):]
        park = park[:park.index('\n}\n')]
        self.assertIn('if(!cvstep_on() || !link)return 0;', park)
        self.assertIn('if(!cvstep_park_put(&cvStepCtl->take,link,&parks))return 0;', park)   # take is read under the lock; copied only if parked

    def test_requested_step_renders_after_every_hold_rule(self):
        want = self.GCA.index('if(cvstep_rendering())want=YES;')
        self.assertLess(self.GCA.index('cvPace.holdUntilNS=_pcLastRenderNS+hold;'), want)
        self.assertLess(want, self.GCA.index('    _pcPendingHash=h;'))

    def test_step_waits_use_host_time(self):
        thread = self.GCA[self.GCA.index('static void *cvstep_thread'):self.GCA.index('static int cvstep_on')]
        self.assertNotRegex(thread, r'usleep|nanosleep\(|pthread_cond_timedwait|dispatch_after')
        self.assertIn('svc #0', self.GCA)

    def test_a_step_is_never_held_by_the_no_op_memo(self):
        memo = self.GCA[self.GCA.index('int memoHit=-1;'):self.GCA.index('Damage is the no-op box; held.')]
        self.assertIn('!cvstep_rendering()', memo)
        empty = self.GCA[self.GCA.index('nothing changed since the presented frame: no render'):self.GCA.index('Damage empty;')]
        self.assertIn('cvStepEmpty=1', empty)
        self.assertIn('cvstep_composed()!=cvStepComposed0?1:cvStepEmpty?2:5', self.GCA)

    def test_input_waits_at_the_gate_only_in_a_take_and_in_host_time(self):
        gate = self.GCA[self.GCA.index('void cv_gca_frame_step_gate(void) {'):]
        gate = gate[:gate.index('\n}\n')]
        self.assertIn('if(__builtin_expect(!s,1)||!atomic_load_explicit(&s->take,memory_order_acquire))return;', gate)
        self.assertIn('cvstep_wait(&s->gateSeq,seen,50,1)', gate)
        self.assertNotRegex(gate, r'usleep|nanosleep\(|mach_wait_until')
        inj = (REPO / 'runtime/arm-iohid-transport/iohid_touch_injector.m').read_text()
        self.assertIn('dlsym(RTLD_MAIN_ONLY, "cv_gca_frame_step_gate")', inj)
        self.assertLess(inj.index('        input_gate();   /* lab 3 v181 */'), inj.index('        uint64_t ticks = mach_absolute_time();\n        int phase = -1;'))

    def test_live_mode_entry_points_return_after_one_load(self):
        done = self.GCA[self.GCA.index('void cv_gca_frame_step_done(void) {'):]
        self.assertIn('if(__builtin_expect(!cvStepCtl,1))return;', done[:300])   # v185: live mode has no page: one load, return

    def test_host_scene_parks_then_acks_after_the_link(self):
        self.assertIn('stepPark(^{ [queue performAfter:0 withBlock:^{ link(); stepDone(); }]; })) return;', self.HS)
        self.assertIn('[queue performAfter:(due>0 ? due : 0) withBlock:link];', self.HS)


class ReviewFixTests(Base):
    """review of #1136: the host never maps a guest-writable file and never
    blocks on one (P1 1), a client that stops waiting stops the take and a worker that outlives its generation can no longer move
    any clock (P1 3), and frame_exact is claimed only for a whole, cleanly ended take (P2 4)."""

    def start(self, opts, dh=None, alive=None, rid='r1', cls=QuietFrameStep):
        dh = dh or FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        fs = cls(self.page, self.frames, self.ctl_dir, rid, dict({'quiet_ms': 2}, **opts), alive)
        fs.start()
        self.addCleanup(fs.cancel)
        return fs, dh

    def wait_state(self, rid, state, limit=20):
        st = self.ctl_dir / ('frostline-frame-step-%s.status' % rid)
        end = time.monotonic() + limit
        while time.monotonic() < end:
            try:
                if json.loads(st.read_text()).get('state') == state:
                    return True
            except (OSError, ValueError):
                pass
            time.sleep(0.005)
        return False

    # -- P1 1 --
    def test_the_control_page_is_the_runners_and_nothing_in_frames_is_mapped(self):
        ctl = Path(str(self.path) + '.step')
        self.assertEqual(self.page.ctl_path, ctl)
        self.assertNotEqual(ctl.parent, self.frames)
        self.assertEqual(stat.S_IMODE(ctl.stat().st_mode), 0o444)   # created 0444 in the runner's 0700 directory
        self.assertEqual(struct.unpack_from('<II', ctl.read_bytes(), 0), (TimePage.CTL_MAGIC, 1))
        body = RUN[RUN.index('class FrameStep('):RUN.index("TIME_PAGE = {}   # 'page'")]
        self.assertNotIn('mmap', body)   # the take maps nothing; FRAMES files are read with pread only

    def test_a_truncated_ack_file_ends_the_take_with_an_error_not_a_sigbus(self):
        fs, dh = self.start({'frames': 4000})
        self.assertTrue(self.wait_state('r1', 'stepping'))
        os.truncate(self.frames / 'display.step', 0)   # a guest truncates FRAMES/display.step mid-take
        fs.join(20)
        self.assertFalse(fs.is_alive())
        self.assertFalse(fs.reply['ok'])
        self.assertIn('truncated', fs.reply['error'])
        self.assertFalse(fs.reply['frame_exact'])
        self.assertFalse(self.page.held, 'the clock is given back')
        self.assertEqual(self.page.ctl_get(self.page.CTL_TAKE), 0)

    def test_a_fifo_in_frames_is_refused_never_opened_blocking(self):
        FakeDisplayHost(self.frames, self.path)
        (self.frames / 'display.present').unlink()
        os.mkfifo(self.frames / 'display.present')   # a guest swaps in a FIFO: a blocking open would wait for a writer forever
        fs = QuietFrameStep(self.page, self.frames, self.ctl_dir, 'ff', {'frames': 3, 'quiet_ms': 2}, None)
        fs.start()
        fs.join(10)
        self.assertFalse(fs.is_alive(), 'the take blocked opening a FIFO')
        self.assertIn('not a regular file', fs.reply['error'])

    def test_a_linked_frames_directory_is_refused(self):
        FakeDisplayHost(self.frames, self.path)
        link = self.root / 'frames-link'
        link.symlink_to(self.frames)
        fs = QuietFrameStep(self.page, link, self.ctl_dir, 'fl', {'frames': 3, 'quiet_ms': 2}, None)
        fs.start()
        fs.join(10)
        self.assertFalse(fs.reply['ok'])
        self.assertIn('Not a directory', fs.reply['error'])   # O_NOFOLLOW | O_DIRECTORY on FRAMES itself

    # -- P1 3 --
    def test_the_cancel_file_ends_a_paused_take_and_gives_everything_back(self):
        fs, dh = self.start({'frames': 30, 'pause_at': 2, 'resume': 'go', 'pause_timeout_s': 600})
        self.assertTrue(self.wait_state('r1', 'paused'))
        t0 = time.monotonic()
        fs.cancel_file.write_text('the client stopped waiting')
        fs.join(10)
        self.assertFalse(fs.is_alive())
        self.assertLess(time.monotonic() - t0, 5, 'the pause waited out its own timeout')
        r = fs.reply
        self.assertTrue(r['cancelled'])
        self.assertFalse(r['ok'])
        self.assertFalse(r['frame_exact'])
        self.assertEqual(r['released'], 4)   # the parked link was handed back
        self.assertFalse(self.page.held)
        self.assertEqual((self.page.ctl_get(self.page.CTL_TAKE), self.page.ctl_get(self.page.CTL_SAMPLE_BOUND)), (0, 0))
        self.assertFalse(fs.cancel_file.exists(), 'the runner removes the cancel file')

    def test_a_quiet_wait_ends_when_the_launch_ends(self):
        class Busy(QuietFrameStep):
            def _device_cpu_us(self):   # never quiet: each wait would run its whole 60 s budget
                return int(time.monotonic() * 1e7)
        live = [True]
        fs, dh = self.start({'frames': 10, 'quiet_budget_ms': 60000, 'start_quiet_s': 0, 'warmup_max': 2}, alive=lambda: live[0],
                            cls=Busy)
        time.sleep(0.3)
        t0 = time.monotonic()
        live[0] = False
        fs.join(10)
        self.assertFalse(fs.is_alive())
        self.assertLess(time.monotonic() - t0, 20, 'the quiet wait ignored the dead launch')   # far under its 60 s budget; 3 s failed once at load 160
        self.assertIn('launch ended', fs.reply['error'])
        self.assertFalse(self.page.held)

    def test_an_abandoned_worker_can_never_move_the_clock_again(self):
        gate = threading.Event()

        class Deaf(QuietFrameStep):
            def _check(self):   # a worker stuck where no check reaches it (a kernel wait)
                if self.k >= 1:
                    gate.wait(30)
        fs, dh = self.start({'frames': 50}, cls=Deaf)
        self.page.take = fs
        end = time.monotonic() + 20
        while fs.k < 1 and time.monotonic() < end:
            time.sleep(0.005)
        self.page.finish(self.ctl_dir, {}, io.BytesIO(), lambda: None, why='the launch generation ended (exit 9)', join_s=0.2)
        r = json.loads((self.ctl_dir / 'frostline-time-scale-r1.json').read_text())
        self.assertTrue(r['abandoned'])
        self.assertFalse(r['frame_exact'])
        self.assertFalse(self.page.held, 'finish gave the clock back for it')
        self.assertEqual(self.page.ctl_get(self.page.CTL_TAKE), 0)
        n_after, seq = self.page.n, self.page.seq
        gate.set()   # the worker wakes up in what is now the next generation
        fs.join(10)
        self.assertFalse(fs.is_alive())
        self.assertEqual((self.page.n, self.page.seq, self.page.held), (n_after, seq, False), 'the abandoned worker moved the clock')
        with self.assertRaises(FrameStep.Cancelled):
            self.page.hold(page_now(self.path) + 10 ** 9, owner=fs)

    # -- P2 4 --
    def test_a_torn_frame_is_not_frame_exact(self):
        reply, _ = self.take({'frames': 5}, dh=FakeDisplayHost(self.frames, self.path, torn_renders={2}))
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['missed'], 1)
        self.assertEqual(len(reply['torn_k']), 1)
        self.assertFalse(reply['frame_exact'])
        self.assertTrue(any('missed or torn' in x for x in reply['inexact']), reply['inexact'])

    def test_a_release_without_an_ack_is_an_error_not_a_null(self):
        reply, _ = self.take({'frames': 2}, dh=FakeDisplayHost(self.frames, self.path, release_ack=False))
        self.assertFalse(reply['ok'])
        self.assertIsNone(reply['released'])
        self.assertIn('no release ack', reply['release_error'])
        self.assertFalse(reply['frame_exact'])
        self.assertIn('not given back cleanly', reply['error'])
        self.assertFalse(self.page.held, 'the clock still flows again')

    def test_an_unavailable_synchronize_bound_is_reported(self):
        reply, _ = self.take({'frames': 2}, dh=FakeDisplayHost(self.frames, self.path, sync_unavailable=True))
        self.assertTrue(reply['ok'], reply)
        self.assertTrue(reply['sync_bound_unavailable'])
        self.assertIn('sync_bound_unavailable', FrameStep.SUMMARY_KEYS)

    def test_a_clean_take_is_frame_exact(self):
        reply, _ = self.take({'frames': 4})
        self.assertTrue(reply['ok'] and reply['frame_exact'], reply)
        self.assertNotIn('inexact', reply)
        self.assertEqual(reply['released'], 4)

    # -- P2 5 --
    def test_b0_follows_a_preroll_after_the_warm_up(self):
        held = []
        real = self.page.hold

        def hold(b, owner=None):
            r = real(b, owner=owner)
            held.append(r)
            return r
        self.page.hold = hold
        self.addCleanup(setattr, self.page, 'hold', real)
        reply, _ = self.take({'frames': 2, 'start_quiet_s': 0})
        self.assertTrue(reply['ok'], reply)
        warm = held[reply['warmup_steps']]   # the hold before the pre-roll (the first hold plus one per warm-up step)
        self.assertEqual(reply['preroll_ns'], FrameStep.PREROLL_VSYNCS * 16666667)
        self.assertGreaterEqual(reply['b0_ns'] - warm, FrameStep.PREROLL_VSYNCS * 16666667)
        self.assertGreater(FrameStep.PREROLL_VSYNCS * 16666667, 250000000 + 16666667, 'B_0 always in a fresh luma bucket')


class InteractiveTests(Base):
    """frame-step lane (DESIGN-frame-step-surface.md): freeze, then step N, then resume, against the fake DisplayHost. Each step
    answers the index of its last frame, whether the presented frame changed, and presented vs expected; the end gives the
    device back exactly as a fixed take does."""

    def freeze(self, opts=None, dh=None, alive=None):
        dh = dh or FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        fs = QuietFrameStep(self.page, self.frames, self.ctl_dir, 'f1', dict({'quiet_ms': 2, 'interactive': True}, **(opts or {})), alive)
        fs.start()
        self.addCleanup(fs.cancel, 'test end')
        end = time.monotonic() + 20
        while time.monotonic() < end and self.status().get('state') != 'frozen' and fs.reply is None:
            time.sleep(0.01)
        self.assertEqual(self.status().get('state'), 'frozen', fs.reply)
        return fs, dh

    def status(self):
        try:
            return json.loads((self.ctl_dir / 'frostline-frame-step-f1.status').read_text())
        except (OSError, ValueError):
            return {}

    def cmd(self, body, seq):
        tmp = self.ctl_dir / '.cmd.tmp'
        tmp.write_text(json.dumps(dict(body, seq=seq)))
        os.replace(tmp, self.ctl_dir / 'frostline-frame-step-f1.cmd')
        reply = self.ctl_dir / ('frostline-frame-step-f1.step-%s.json' % seq)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if reply.exists():
                return json.loads(reply.read_text())
            time.sleep(0.005)
        self.fail('no reply to %s' % body)

    def test_a_command_the_device_writes_in_the_run_folder_is_ignored(self):
        """root ruling 2026-11-22: a device must not drive or forge frame control, even its own. A step command, a cancel and a
        go planted in the run folder (where they lived before) do nothing; the client's command in CONTROL is answered."""
        fs, dh = self.freeze()
        for name, body in (('frostline-frame-step-f1.cmd', {'op': 'step', 'n': 5, 'seq': 'g'}), ('frostline-frame-step-f1.cancel', 'x'),
                           ('frostline-frame-step-f1.go', '')):
            (self.run_dir / name).write_text(body if isinstance(body, str) else json.dumps(body))
        time.sleep(0.3)
        self.assertEqual((self.status()['state'], self.status()['step'], len(dh.renders)), ('frozen', -1, 0))
        self.assertTrue((self.run_dir / 'frostline-frame-step-f1.cmd').exists(), 'the runner never takes a run-folder command')
        self.assertFalse(list(self.run_dir.glob('*.step-*.json')))
        self.assertIsNone(fs.reply)
        r1 = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((r1['index'], r1['presented']), (0, 1))
        self.assertEqual(self.cmd({'op': 'resume'}, 'b')['ok'], True)
        fs.join(10)
        self.assertFalse(fs.reply.get('cancelled'))
        self.assertEqual(sorted(p.name for p in self.run_dir.iterdir()),
                         ['frostline-frame-step-f1.cancel', 'frostline-frame-step-f1.cmd', 'frostline-frame-step-f1.go'])

    def test_freeze_step_one_step_n_resume(self):
        fs, dh = self.freeze()
        self.assertEqual(self.status()['step'], -1)
        b_frozen = page_now(self.path)
        time.sleep(0.05)
        self.assertEqual(page_now(self.path), b_frozen)   # frozen: device time stands still between commands
        r1 = self.cmd({'op': 'step'}, 'a')
        self.assertTrue(r1['ok'], r1)
        self.assertEqual((r1['index'], r1['expected'], r1['presented'], r1['dropped'], r1['frame_exact']), (0, 1, 1, [], True))
        self.assertFalse(r1['changed'])   # the fake's first render is the frame already on screen
        r3 = self.cmd({'op': 'step', 'n': 3}, 'b')
        self.assertEqual((r3['index'], r3['presented'], r3['expected']), (3, 3, 3))
        self.assertTrue(r3['changed'])
        self.assertEqual([f['index'] for f in r3['frames']], [1, 2, 3])
        self.assertTrue(all(f['changed'] and f['presented'] and f['wall_ms'] >= 0 for f in r3['frames']))
        gaps = {b - a for a, b in zip([f['b_ns'] for f in r3['frames']], [f['b_ns'] for f in r3['frames']][1:])}
        self.assertEqual(gaps, {16666670})   # one frame of the display apart, and the 3 ns of step_of
        self.assertTrue(all(f['saved'] and (self.ctl_dir / 'frame-step-f1' / ('f%05d.png' % f['index'])).is_file() for f in r3['frames']))
        self.assertEqual(len(dh.renders), 4)   # one render per step, none between commands
        rr = self.cmd({'op': 'resume'}, 'c')
        self.assertEqual((rr['ok'], rr['index']), (True, 3))
        fs.join(10)
        self.assertTrue(fs.reply['ok'], fs.reply)
        self.assertTrue(fs.reply['interactive'] and fs.reply['resumed'] and fs.reply['frame_exact'])
        self.assertEqual((fs.reply['steps'], fs.reply['released'], fs.reply['n_after']), (4, 4, 1))
        self.assertEqual(self.page.ctl_get(TimePage.CTL_TAKE), 0)
        time.sleep(0.03)
        self.assertGreater(page_now(self.path), self.page.am)   # the clock flows again

    def test_dropped_frames_are_named_never_counted(self):
        fs, dh = self.freeze(dh=FakeDisplayHost(self.frames, self.path, stall_renders={1}))
        r = self.cmd({'op': 'step', 'n': 3}, 'a')
        self.assertEqual((r['expected'], r['presented'], r['dropped'], r['frame_exact']), (3, 2, [1], False))
        self.assertTrue(r['frames'][1]['stalled'])
        self.cmd({'op': 'resume'}, 'b')
        fs.join(10)
        self.assertFalse(fs.reply['frame_exact'])

    def test_bad_and_oversized_commands_are_answered_and_the_freeze_holds(self):
        fs, _ = self.freeze({'frames': 2})
        self.assertFalse(self.cmd({'op': 'step', 'n': 0}, 'a')['ok'])
        self.assertFalse(self.cmd({'op': 'jump'}, 'b')['ok'])
        self.assertIn('frames left', self.cmd({'op': 'step', 'n': 3}, 'c')['error'])
        self.assertEqual(self.cmd({'op': 'step', 'n': 2}, 'd')['index'], 1)
        self.assertEqual(self.status()['state'], 'frozen')
        self.cmd({'op': 'resume'}, 'e')
        fs.join(10)
        self.assertTrue(fs.reply['ok'])

    def test_an_abandoned_freeze_resumes_by_itself(self):
        """an agent that died never leaves the device frozen: idle_timeout_s without a command ends the freeze"""
        fs, _ = self.freeze({'idle_timeout_s': 1})
        fs.join(15)
        self.assertTrue(fs.reply['idle_timeout'])
        self.assertEqual((fs.reply['released'], fs.reply['n_after']), (4, 1))

    def test_a_cancel_ends_a_freeze_and_gives_everything_back(self):
        fs, _ = self.freeze()
        (self.ctl_dir / 'frostline-frame-step-f1.cancel').write_text('client gone')
        fs.join(10)
        self.assertTrue(fs.reply['cancelled'])
        self.assertEqual(fs.reply['released'], 4)
        self.assertEqual(self.page.ctl_get(TimePage.CTL_TAKE), 0)

    def test_a_core_without_d251_is_a_typed_refusal(self):
        self.page.unmapped = lambda: ['11 darlingserver', '12 mldr']
        for mapped, code in ((0, 'core-lacks-d251'), (3, 'not-mapped')):
            self.page.mapped = mapped
            (self.ctl_dir / 'frostline-time-scale-q.req').write_text(json.dumps({'id': 'q%d' % mapped, 'frame_step': {'interactive': True}}))
            self.page.poll(self.ctl_dir, {}, io.BytesIO(), lambda: None, frames=self.frames)
            reply = json.loads((self.ctl_dir / ('frostline-time-scale-q%d.json' % mapped)).read_text())
            self.assertEqual((reply['ok'], reply['code']), (False, code))
        self.assertIn('4.38 core', TimePage.CORE_LACKS)

    def test_pause_at_is_refused_for_a_freeze(self):
        (self.frames / 'display.step').write_bytes(b'\0' * 72)
        self.assertIn('interactive freeze', FrameStep.refusal({'interactive': True, 'pause_at': 1}, self.frames, self.page))
        self.assertIn('true or false', FrameStep.refusal({'interactive': 1}, self.frames, self.page))


class TakeReplyWakeTests(Base):
    """12-01: poll() writes a take's reply, and the runner's loop sleeps up to 5 s on the control folder between polls. The take's
    last status woke that loop before the take had set its reply, so the loop went back to sleep with the answer waiting: 7 of 40
    `frame resume` took 1.4-5 s (MEASURED lab 5). The take now signals the page, and the loop waits on that beside the folder."""

    def test_the_reply_is_written_as_soon_as_the_take_ends(self):
        spec = importlib.util.spec_from_file_location('frostline_watch_test', REPO / 'canon/stack/tools/frostline_watch.py')
        watching = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watching)

        class LosesTheCpu(QuietFrameStep):
            def _answer_pending(self, why):
                time.sleep(0.3)   # between the last status (which wakes the loop) and the reply: where the loop got in first
                super()._answer_pending(why)

        self.page.unmapped = lambda: []
        dh = FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        saved = NS['FrameStep']
        NS['FrameStep'] = LosesTheCpu   # poll builds the take from run.py's own name
        self.addCleanup(NS.__setitem__, 'FrameStep', saved)
        watch = watching.PathWatch([(self.ctl_dir, watching.IN_CREATE | watching.IN_MOVED_TO)])
        self.addCleanup(watch.close)
        (self.ctl_dir / 'frostline-time-scale-w.req').write_text(json.dumps({'id': 'w', 'frame_step': {'interactive': True, 'quiet_ms': 2}}))
        reply, status = self.ctl_dir / 'frostline-time-scale-w.json', self.ctl_dir / 'frostline-frame-step-w.status'
        asked, end = None, time.monotonic() + 60
        while not reply.exists() and time.monotonic() < end:   # the runner's loop: drain, poll, sleep (its idle sleep, made long)
            watch.drain()
            self.page.poll(self.ctl_dir, {}, io.BytesIO(), lambda: None, frames=self.frames)
            if asked is None and status.exists() and json.loads(status.read_text()).get('state') == 'frozen':
                tmp = self.ctl_dir / '.cmd.tmp'
                tmp.write_text(json.dumps({'op': 'resume', 'seq': 'r'}))
                os.replace(tmp, self.ctl_dir / 'frostline-frame-step-w.cmd')
                asked = time.monotonic()
            if not reply.exists():
                watch.wait(extra_fds=self.page.wake_fds(), armed_timeout=30.0 if asked else 0.05, unarmed_timeout=30.0 if asked else 0.05)
        self.assertIsNotNone(asked, 'the device never froze')
        self.assertTrue(reply.exists())
        self.assertLess(time.monotonic() - asked, 20, 'the reply waited for the loop\'s idle timeout')
        self.assertTrue(json.loads(reply.read_text())['ok'], reply.read_text())

    def test_the_runner_loop_waits_on_the_page(self):
        loop = RUN[RUN.index('while proc.poll() is None and time.monotonic() - start < args.seconds:'):]
        loop = loop[:loop.index('finally:')]
        self.assertIn("TIME_PAGE['page'].wake_fds()", loop)
        self.assertIn('_ctl_watch.wait(extra_fds=_wake_fds,', loop)


class GlassLiveTests(unittest.TestCase):
    """review of #1136 (P2 5): the glass grid applies only in takes; live mode is main's code, and the switch reaches every process"""
    HINT = (REPO / 'runtime/linux-ui-observer/glass/glass_hint.m').read_text()
    GLASS = (REPO / 'runtime/arm-display/glass/glass_ca.c').read_text()
    GCA = (REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()

    def test_the_hinter_arms_mains_live_timer(self):
        ctor = self.HINT[self.HINT.index('static void frostline_glass_hint_install(void) {'):]
        ctor = ctor[:ctor.index('\n}\n')]
        self.assertIn('dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), NSEC_PER_SEC / 10, NSEC_PER_SEC / 50);', ctor)
        self.assertNotIn('gh_arm_grid', ctor)
        self.assertIn('dispatch_source_set_event_handler(timer, ^{ gh_timer_fired(); });', ctor)
        fired = self.HINT[self.HINT.index('static void gh_timer_fired(void) {'):]
        fired = fired[:fired.index('\n}\n')]
        self.assertIn('if (__builtin_expect(gh_step_ctl != NULL, 0))', fired)   # no control page (live launches): straight to gh_tick
        self.assertTrue(fired.rstrip().endswith('gh_tick();'))

    def test_the_hinter_grid_follows_the_control_page(self):
        self.assertIn('snprintf(path, sizeof path, "%s.step", tp);', self.HINT)   # $FROSTLINE_TIME_PAGE.step, in hosted services too
        self.assertIn('__atomic_load_n(&c[3], __ATOMIC_ACQUIRE) && !(__atomic_load_n(&c[5], __ATOMIC_ACQUIRE) & 1u)', self.HINT)
        self.assertEqual((TimePage.CTL_TAKE // 4, TimePage.CTL_FLAGS // 4, TimePage.CTL_FLAG_GRID_OFF), (3, 5, 1))
        self.assertIn('0x43534c46u', self.HINT)
        self.assertEqual(TimePage.CTL_MAGIC, 0x43534c46)
        self.assertNotIn('#ifndef FROSTLINE_GLASS_HINT_HOSTED\n    gh_step_ctl_map', self.HINT)   # not gated off in hosted builds

    def test_displayhost_glass_is_on_the_grid_only_in_a_take(self):
        due = self.GLASS[self.GLASS.index('static int fg_hint_due(uint64_t now) {'):]
        due = due[:due.index('\n}\n')]
        self.assertIn('if (!fg_take_grid()) {   /* live mode: the 100 ms throttle */', due)
        self.assertIn('if (now - fg_hint_checked < 100000000ull) return 0;', due)
        luma = self.GLASS[self.GLASS.index('static void fg_luma_bucket_set(void) {'):]
        self.assertIn('if (!fg_take_grid()) { fg_cpu_luma_bucket = -1;', luma[:300])
        self.assertIn('dlsym(RTLD_DEFAULT, "cv_gca_frame_step_grid")', self.GLASS)
        grid = self.GCA[self.GCA.index('int cv_gca_frame_step_grid(void) {'):]
        self.assertIn('&s->take,memory_order_acquire) && !(atomic_load_explicit(&s->flags,memory_order_acquire)&1u)', grid[:400])

    def test_the_runner_switch_is_the_control_pages_flag(self):
        self.assertIn("grid_off = fl_switch('FROSTLINE_GLASS_HINT_GRID', '') == '0'", RUN)
        self.assertIn("page.open_step_control(grid_off=grid_off)", RUN)   # frame_step_open
        self.assertIn("make_page, fl_switch('FROSTLINE_GLASS_HINT_GRID', '') == '0',", RUN)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        page = TimePage(Path(d.name) / 'p/page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(page.close)
        page.open_step_control(grid_off=True)
        self.assertEqual(page.ctl_get(page.CTL_FLAGS) & page.CTL_FLAG_GRID_OFF, 1)


if __name__ == '__main__':
    unittest.main()
