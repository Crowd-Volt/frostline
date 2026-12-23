"""REVIEW-1284.md (tier 2 of PR #1284, verdict FIX FIRST): one regression test per finding, runner half (run.py TimePage and
FrameStep against the fake DisplayHost of test_frame_step.py; the client half is canon/stack/tools/tests/test_frame_verb.py
Review1284). Each failed before its fix. Host-only.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step_r3"""
import contextlib
import importlib.util
import json
import os
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location('frame_step_base', Path(__file__).with_name('test_frame_step.py'))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
TimePage, FrameStep, page_now, W, H = B.TimePage, B.FrameStep, B.page_now, B.W, B.H
STEP = 16666667


class DH(B.FakeDisplayHost):
    """the fake DisplayHost, plus what a device can do to its own receipts (finding 1) and what coalesces (finding 6), by take
    request number: forge = a receipt (outcome 1, ack) with no render; extra = two compositions for one request; stale = the present
    header left at the previous count; gate_late = an input becomes due at the held time after the step's gate; version/size = a
    present header that is not the device's"""

    def __init__(self, frames, page_path, forge=(), extra=(), stale=(), gate_late=(), version=1, size=(W, H), **kw):
        self.version, self.size = version, size
        super().__init__(frames, page_path, **kw)
        self.forge, self.extra, self.stale, self.gate_late = set(forge), set(extra), set(stale), set(gate_late)
        self.composed, self.gate_seen = 0, self.ctl_get(32)

    def _write_present(self, media=0.0, count=None):
        with open(self.frames / 'display.present', 'r+b') as f:
            f.write(struct.pack('<IIQQQddIIII', 0x52504c46, self.version, 2 * (self.present + 1),
                                self.present if count is None else count, 0, media, media, self.size[0], self.size[1], 1, 0))

    def run(self):
        seen_take = 0
        while not self.stop:
            take = self.ctl_get(12)
            if take and not seen_take:
                seen_take = 1
                time.sleep(0.002)
                self.publish(parks=self.a['parks'] + self.park_after)
            g = self.ctl_get(32)
            if g != self.gate_seen:   # the injector sends once the gate opens
                self.gate_seen = g
                if self.a['gate_wait']:
                    self.publish(gate_wait=0)
            req, ack = self.ctl_get(8), self.a['ack']
            if req != ack:
                if not take:
                    self.released += 1
                    self.publish(outcome=4, ack=req)
                    continue
                i = self.n_take_req
                self.n_take_req += 1
                if i in self.stall_renders:
                    self.publish(outcome=6, ack=req)
                    continue
                if i in self.sync_bounded:
                    self.publish(sync_bounded=self.a['sync_bounded'] + 1)
                if i in self.forge:   # a receipt the device wrote with no render behind it
                    self.publish(outcome=1, count=self.present, composed=self.composed, ack=req)
                    continue
                now = page_now(self.page_path)
                self.base = now if self.base is None else self.base
                self.renders.append(now)
                with open(self.frames / 'display.rgba', 'r+b') as f:
                    f.write(struct.pack('<Q', now - self.base) * (W * H * 4 // 8))
                self.present += 1
                self.composed += 2 if i in self.extra else 1
                self._write_present(now / 1e9, count=self.present - 1 if i in self.stale else None)
                self.publish(outcome=1, count=self.present, composed=self.composed, media=now / 1e9, host_ns=1000, ack=req,
                             **({'gate_wait': 1} if i in self.gate_late else {}))
            time.sleep(0.0002)


class Freeze(B.Base):
    def freeze(self, opts=None, dh=None, cls=B.QuietFrameStep, rid='f1'):
        # one fake device per take: another one still serving the control page answers this take's requests too
        serving = [t for t in threading.enumerate() if isinstance(t, B.FakeDisplayHost) and t.is_alive() and not t.stop]
        self.assertEqual(serving, [], 'a take starts while another fake DisplayHost still answers the control page')
        dh = dh or DH(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        fs = cls(self.page, self.frames, self.ctl_dir, rid, dict({'quiet_ms': 2, 'interactive': True}, **(opts or {})), None)
        fs.start()
        self.addCleanup(fs.cancel, 'test end')
        end = time.monotonic() + 20
        while time.monotonic() < end and self.status(rid).get('state') != 'frozen' and fs.reply is None:
            time.sleep(0.01)
        self.assertEqual(self.status(rid).get('state'), 'frozen', fs.reply)
        return fs, dh

    def status(self, rid='f1'):
        try:
            return json.loads((self.ctl_dir / ('frostline-frame-step-%s.status' % rid)).read_text())
        except (OSError, ValueError):
            return {}

    def cmd(self, body, seq, rid='f1', timeout=30):
        tmp = self.ctl_dir / '.cmd.tmp'
        tmp.write_text(json.dumps(dict(body, seq=seq)))
        os.replace(tmp, self.ctl_dir / ('frostline-frame-step-%s.cmd' % rid))
        reply = self.ctl_dir / ('frostline-frame-step-%s.step-%s.json' % (rid, seq))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if reply.exists():
                return json.loads(reply.read_text())
            time.sleep(0.005)
        self.fail('no reply to %s' % body)

    def end(self, fs, seq='zz'):
        self.cmd({'op': 'resume'}, seq)
        fs.join(10)
        return fs.reply


class Finding1Provenance(Freeze):
    """the device writes its receipts and frames; the runner credits and saves only what it verified"""

    def test_a_receipt_with_no_render_behind_it_is_not_credited_or_saved(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, forge={1}))
        r = self.cmd({'op': 'step', 'n': 3}, 'a')
        self.assertEqual((r['presented'], r['dropped'], r['frame_exact']), (2, [1], False))
        self.assertIn('0 compositions', ' '.join(r['frames'][1]['inexact']))
        self.assertNotIn('saved', r['frames'][1])
        self.assertFalse((self.ctl_dir / 'frame-step-f1' / 'f00001.png').exists())
        self.assertTrue(r['frames'][0]['saved'] and r['frames'][2]['saved'])
        self.assertFalse(self.end(fs)['frame_exact'])

    def test_a_stale_snapshot_is_not_the_receipts_frame(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, stale={0}))
        r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((r['presented'], r['frame_exact']), (0, False))
        self.assertIn('stale or newer', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_a_present_header_that_is_not_version_1_is_refused(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, version=2))
        r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((r['presented'], r['frame_exact']), (0, False))
        self.assertIn('not version 1', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_a_frame_not_the_devices_size_is_never_read(self):
        self.page.screens = [(W, H)]
        fs, _ = self.freeze(dh=DH(self.frames, self.path, size=(W * 2, H)))
        reads = []
        real = os.pread

        def pread(fd, n, off):
            if fd == fs.fb_fd:
                reads.append(n)
            return real(fd, n, off)
        with mock.patch.object(os, 'pread', pread):
            r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((reads, r['presented']), ([], 0))
        self.assertIn("not the device's size", ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_saved_frames_stay_within_the_byte_budget(self):
        fs, _ = self.freeze()
        fs.SAVE_TAKE_MAX = 1   # the first PNG uses it up
        r = self.cmd({'op': 'step', 'n': 3}, 'a')
        self.assertEqual([f.get('saved', False) for f in r['frames']], [True, False, False])
        self.assertEqual(sorted(p.name for p in (self.ctl_dir / 'frame-step-f1').iterdir()), ['f00000.png'])
        self.assertTrue(self.end(fs)['save_budget_exceeded'])
        self.assertGreater(self.page.saved_bytes, 0)


class Finding2RunnerDeath(unittest.TestCase):
    """a runner killed while the clock is held and DisplayHost parked: the warden (on the page's owner lock) gives both back"""
    RUNNER = r'''
import ctypes, fcntl, hashlib, io, json, os, platform, re, resource, shutil, stat, struct, sys, threading, time
from pathlib import Path
RUN = open(sys.argv[1]).read()
NS = {'fcntl': fcntl, 'shutil': shutil, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path,
      'descendants': lambda pid: [], 'threading': threading, 'ctypes': ctypes, 'platform': platform, 'resource': resource,
      'hashlib': hashlib, 'io': io}
for name in ('TimePage', 'FrameStep'):
    exec(re.search(r'^class %s\b.*\n(?:(?:    .*|)\n)+' % name, RUN, re.M).group(0), NS)
TP = NS['TimePage']
page = TP(Path(sys.argv[2]), int(sys.argv[4]), time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
page.open_step_control()
page.start_warden(Path(sys.argv[3]))
page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
page.ctl_put(None, TP.CTL_TAKE, 1)
page.ctl_put(None, TP.CTL_REQ, 7)
print(page.warden.pid, flush=True)
time.sleep(120)
'''

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = Path(self.d.name)
        self.path, self.note = self.root / 'protected/time-pages/r.page', self.root / 'control'
        self.note.mkdir(mode=0o700)

    def runner(self, n=1):
        script = self.root / 'runner.py'
        script.write_text(self.RUNNER)
        from _time_page_host import make   # launch.py makes the page before the runner opens it
        make(self.path)
        p = subprocess.Popen([sys.executable, str(script), str(B.REPO / 'runtime/app-runner/run.py'), str(self.path),
                              str(self.note), str(n)], stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait(5)))
        warden = int(p.stdout.readline())
        self.addCleanup(lambda: os.kill(warden, signal.SIGKILL) if os.path.exists('/proc/%d' % warden) else None)
        return p, warden

    def ctl(self, off):
        return struct.unpack('<I', (Path(str(self.path) + '.step')).read_bytes()[off:off + 4])[0]

    def test_a_killed_runner_leaves_nothing_frozen_or_parked(self):
        p, warden = self.runner(n=4)
        held = page_now(self.path)
        time.sleep(0.05)
        self.assertEqual(page_now(self.path), held, 'held while the runner lives')
        self.assertEqual(self.ctl(TimePage.CTL_TAKE), 1)
        os.killpg(p.pid, signal.SIGKILL)   # the runner's whole process group: the warden has its own session
        p.wait(5)
        end = time.monotonic() + 3
        while time.monotonic() < end and self.ctl(TimePage.CTL_TAKE):
            time.sleep(0.01)
        a = page_now(self.path)
        time.sleep(0.08)
        b = page_now(self.path)
        self.assertGreater(a, held - 1)
        self.assertGreater(b - a, 0.08e9 / 4 / 2, 'device time flows again, at the live scale (n=4)')
        self.assertLess(b - a, 0.08e9 / 4 * 3)
        self.assertEqual((self.ctl(TimePage.CTL_TAKE), self.ctl(TimePage.CTL_REQ)), (0, 8), 'take 0 and one more request')
        note = json.loads((self.note / 'frostline-time-page.warden.json').read_text())
        self.assertEqual((note['clock'], note['display'], note['runner']), ('live', 'released', 'gone'))
        end = time.monotonic() + 3
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):   # reaped before the open, or between it and the read (ESRCH)
            while time.monotonic() < end and \
                    Path('/proc/%d/stat' % warden).read_text().rsplit(')', 1)[1].split()[0] not in ('Z', 'X'):
                time.sleep(0.01)
        fd = os.open(self.path, os.O_RDONLY)
        try:   # the warden has gone too: the lock is free, so clients see the runner gone
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_without_flock_the_python_part_waits_itself(self) -> None:
        with mock.patch('shutil.which', return_value=None):
            page = TimePage(self.path.with_name('n.page'), 2, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
            page.open_step_control()
            w = page.start_warden(self.note)
        self.assertIn(b'fcntl.flock', Path(f'/proc/{w.pid}/cmdline').read_bytes())
        time.sleep(0.2)
        self.assertIsNone(w.poll())
        page.close()
        self.assertEqual(w.wait(5), 0)

    def test_the_wait_costs_a_tenth_of_a_python(self) -> None:
        _, warden = self.runner()
        time.sleep(0.3)   # its exec
        self.assertEqual(Path(f'/proc/{warden}/comm').read_text().strip(), 'flock')
        text = Path(f'/proc/{warden}/smaps_rollup').read_text()
        self.assertLess(sum(int(line.split()[1]) for line in text.splitlines() if line.startswith('Private_')), 1024)

    def test_the_lock_is_held_while_the_runner_lives_and_the_warden_never_holds_it(self):
        import fcntl
        p, warden = self.runner()
        fd = os.open(self.path, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        self.assertTrue(os.path.exists('/proc/%d' % warden))

    def test_a_normal_close_changes_nothing_and_the_warden_exits(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / 'p/r.page'
        page = TimePage(path, 2, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        page.open_step_control()
        w = page.start_warden(self.note)
        page.close()
        self.assertEqual(w.wait(5), 0)
        self.assertFalse((self.note / 'frostline-time-page.warden.json').exists(), 'nothing was held: nothing to give back')


class Finding3ClockWrites(B.Base):
    """a clock write that fails (an error or a short write) at any point: the page and Python agree, and the clock is live
    (verified) or 'unknown', never frozen while Python says live"""

    def agree(self):
        b = self.path.read_bytes()
        seq, _m, pm, pr = struct.unpack_from('<Q3q', b, 0)
        slot = struct.unpack_from('<5q', b, 40 + 40 * (seq & 1))
        P = self.page
        self.assertEqual(seq, P.seq)
        self.assertEqual(slot, (P.n, P.hm, P.am, P.hr, P.ar))
        self.assertEqual(P.held, pm > 0)
        if not P.held:
            self.assertEqual((pm, pr), (0, 0))

    def fail_at(self, k, how):
        real, calls = os.pwrite, {'n': 0}

        def pw(fd, data, off):
            calls['n'] += 1
            if calls['n'] == k:
                if how == 'short':
                    return real(fd, data[:-1], off)
                raise OSError(28, 'No space left on device')
            return real(fd, data, off)
        return mock.patch.object(os, 'pwrite', pw)

    def test_every_write_of_a_first_hold_an_extending_hold_and_a_switch(self):
        cases = [('first hold', 4, lambda: None, lambda: self.page.hold(self.page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))),
                 ('extending hold', 4, lambda: self.page.hold(self.page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC))),
                  lambda: self.page.hold(self.page.am + STEP)),
                 ('switch', 5, lambda: None, lambda: self.page.switch(3))]
        for name, writes, before, act in cases:
            for k in range(1, writes + 1):
                for how in ('raise', 'short'):
                    with self.subTest(name, write=k, how=how):
                        self.page.switch(1)
                        before()
                        with self.fail_at(k, how):
                            with self.assertRaises(OSError):
                                act()
                        self.agree()
                        self.assertEqual(self.page.state, 'live')
                        a = page_now(self.path)
                        time.sleep(0.01)
                        self.assertGreater(page_now(self.path), a, 'the clock flows (it was frozen while Python said live)')

    def test_a_failure_that_cannot_be_undone_is_unknown_and_refused_until_resumed(self):
        real = os.pwrite
        self.page.note_dir = self.ctl_dir
        self.page._arm()   # the slice write is done: what fails below is a clock write
        with mock.patch.object(os, 'pwrite', lambda fd, data, off: real(fd, data, off) if off == 16 and data == b'\xff' * 16 else 0):
            with self.assertRaises(OSError):
                self.page.hold(self.page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
        self.assertEqual(self.page.state, 'unknown')
        self.assertEqual(json.loads((self.ctl_dir / 'frostline-time-page.state.json').read_text())['clock'], 'unknown')
        (self.frames / 'display.step').write_bytes(b'\0' * 72)
        (self.ctl_dir / 'frostline-time-scale-q.req').write_text(json.dumps({'id': 'q', 'frame_step': {'interactive': True}}))
        with mock.patch.object(os, 'pwrite', lambda fd, data, off: 0):   # still failing: no resume
            self.page.poll(self.ctl_dir, {}, B.io.BytesIO(), lambda: None, frames=self.frames)
        reply = json.loads((self.ctl_dir / 'frostline-time-scale-q.json').read_text())
        self.assertEqual((reply['ok'], reply['code']), (False, 'clock-unknown'))
        self.page.poll(self.ctl_dir, {}, B.io.BytesIO(), lambda: None, frames=self.frames)   # writes work again: resumed, verified
        self.assertEqual(self.page.state, 'live')
        self.agree()
        self.assertEqual(json.loads((self.ctl_dir / 'frostline-time-page.state.json').read_text())['clock'], 'live')


class Finding4OneCommandSlot(Freeze):
    def stop_take(self):
        if self.page.take is not None:
            self.page.take.cancel('test end')
            self.page.take.join(10)

    def test_two_requests_in_one_poll_the_second_is_typed_busy(self):
        (self.frames / 'display.step').write_bytes(b'\0' * 72)
        self.page.unmapped = lambda: []
        self.page.verified = {}
        for rid in ('a1', 'b2'):   # a freeze and a fixed take reach the runner together
            body = {'interactive': True} if rid == 'a1' else {'frames': 3}
            (self.ctl_dir / ('frostline-time-scale-%s.req' % rid)).write_text(json.dumps({'id': rid, 'frame_step': body}))
        dh = DH(self.frames, self.path)
        dh.start()
        self.addCleanup(setattr, dh, 'stop', True)
        self.addCleanup(self.stop_take)
        self.page.poll(self.ctl_dir, {}, B.io.BytesIO(), lambda: None, frames=self.frames)
        reply = json.loads((self.ctl_dir / 'frostline-time-scale-b2.json').read_text())
        self.assertEqual((reply['ok'], reply['code'], reply['holder'], reply['interactive']), (False, 'busy', 'a1', True))

    def test_a_command_published_as_the_freeze_ends_is_answered(self):
        fs, _ = self.freeze({'idle_timeout_s': 1})
        real = fs._take_cmd
        state = {'n': 0}

        def late():   # the client publishes between the last empty look and the idle decision
            got = real()
            if got is None and time.monotonic() - fs.t0 > 0.5 and not state['n']:
                state['n'] = 1
                (self.ctl_dir / 'frostline-frame-step-f1.cmd').write_text(json.dumps({'op': 'step', 'n': 1, 'seq': 'late'}))
                time.sleep(1.2)   # the idle timeout passes before the next look
            return got
        fs._take_cmd = late
        fs.join(15)
        self.assertTrue(fs.reply['idle_timeout'])
        ans = json.loads((self.ctl_dir / 'frostline-frame-step-f1.step-late.json').read_text())
        self.assertEqual((ans['ok'], ans['code']), (False, 'ended'))
        self.assertIn('idle timeout', ans['error'])

    def test_the_status_names_the_command_in_flight(self):
        fs, dh = self.freeze()
        seen = []
        real = fs._step

        def step(*a):
            seen.append(self.status())
            return real(*a)
        fs._step = step
        self.cmd({'op': 'step', 'n': 2}, 'c1')
        self.assertEqual({(s['state'], s.get('seq')) for s in seen}, {('stepping', 'c1')})
        self.end(fs)


class Finding5StepIsOneInterval(Freeze):
    def test_the_first_step_moves_device_time_by_one_frame(self):
        fs, _ = self.freeze()
        b0 = self.status()['b0_ns']
        r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual(r['frames'][0]['b_ns'] - b0, STEP)   # was 0 (frame_exact true for a step that moved no time)
        self.assertEqual(page_now(self.path), b0 + STEP)
        self.assertTrue(r['frame_exact'])
        self.end(fs)

    def test_split_and_combined_commands_from_the_same_origin_are_the_same_frames(self):
        offsets = []
        for rid, cmds in (('f1', [1, 2]), ('f2', [3])):
            fs, dh = self.freeze(rid=rid)
            b0 = self.status(rid)['b0_ns']
            got = []
            for i, n in enumerate(cmds):
                got += [f['b_ns'] - b0 for f in self.cmd({'op': 'step', 'n': n}, 's%d' % i, rid=rid)['frames']]
            offsets.append(got)
            self.cmd({'op': 'resume'}, 'r', rid=rid)
            fs.join(10)
            # one device per take: f1's fake DisplayHost would answer f2's requests next to f2's own (each with its own
            # counts), and whichever wrote last was the frame f2 read (check pool flake, 12-13)
            dh.stop = True
            dh.join(10)
            self.assertFalse(dh.is_alive(), 'the take\'s fake DisplayHost did not stop')
        self.assertEqual(offsets, [[round(k * 1e9 / 60) for k in (1, 2, 3)]] * 2)

    def test_a_fixed_takes_frame_0_stays_at_b0(self):
        reply, dh = self.take({'frames': 3})
        rows = [json.loads(x) for x in (self.ctl_dir / 'frostline-frame-step-t1.jsonl').read_text().splitlines()]
        self.assertEqual([r['b_ns'] - reply['b0_ns'] for r in rows], [round(k * 1e9 / 60) for k in range(3)])
        self.assertTrue(reply['frame_exact'], reply)


class Finding6ExactMeansOneTick(Freeze):
    def test_a_bounded_synchronize_is_not_exact(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, sync_bounded={1}))
        r = self.cmd({'op': 'step', 'n': 3}, 'a')
        self.assertEqual((r['presented'], r['inexact'], r['frame_exact']), (3, [1], False))   # was frame_exact true
        self.assertIn('synchronize bound', ' '.join(r['frames'][1]['inexact']))
        self.end(fs)

    def test_two_compositions_for_one_request_are_coalesced(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, extra={0}))
        r = self.cmd({'op': 'step'}, 'a')
        self.assertFalse(r['frame_exact'])
        self.assertIn('2 compositions', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_a_rate_below_the_display_coalesces_vsyncs(self):
        fs, _ = self.freeze({'hz': 1})
        r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((r['presented'], r['frame_exact']), (1, False))
        self.assertIn('spans 60 display vsyncs', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_a_step_that_hit_the_quiet_budget_is_not_exact(self):
        class NeverQuiet(B.QuietFrameStep):
            """busy from the moment it is told, for as long as the take lasts: every reading adds 1000 CPU s, so no window can
            read quiet however late the step starts or however far apart a loaded host takes two readings"""
            spinning, spun_us = False, 1000

            def _device_cpu_us(self):
                self.spun_us += 10 ** 9 if self.spinning else 0
                return self.spun_us

        fs, _ = self.freeze({'quiet_budget_ms': 10}, cls=NeverQuiet)
        fs.spinning = True
        r = self.cmd({'op': 'step'}, 'a')
        self.assertFalse(r['frame_exact'])
        self.assertIn('not quiet within the budget', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)

    def test_input_due_after_the_gate_observation_is_not_exact(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, gate_late={0}))
        r = self.cmd({'op': 'step', 'n': 2}, 'a')
        self.assertEqual([f['exact'] for f in r['frames']], [False, True])
        self.assertIn('after this step\'s gate', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)


class Finding7Membership(Freeze):
    def proc(self, pid, exe, maps):
        d = self.root / 'proc' / str(pid)
        d.mkdir(parents=True)
        (d / 'stat').write_text('%d (x) S 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 %d 0\n' % (pid, 1000 + pid))
        (d / 'exe').symlink_to(exe)
        (d / 'maps').write_text(maps)
        return pid

    def test_a_process_started_after_admission_must_map_the_page(self):
        ino = os.stat(self.path).st_ino
        line = '7f00-7f01 r--s 00000000 08:01 %d %s\n'
        old = [self.proc(10, '/x/mldr', line % (ino, self.path)), self.proc(11, '/x/darlingserver', line % (ino, self.path))]
        self.assertEqual(self.page.unmapped(proc=self.root / 'proc', pids=old), [])
        admitted = dict(self.page.verified)
        new = [self.proc(12, '/x/mldr', ''),                                                  # a helper that missed the page
               self.proc(13, '/x/mldr', line % (ino + 1, self.path)),                         # an old page's inode (a restart)
               self.proc(14, '/x/mldr', line % (ino, str(self.path) + ' (deleted)')),
               self.proc(15, '/x/mldr', line % (ino, str(self.path) + '.old'))]               # a path that only contains it
        got = self.page.unmapped(proc=self.root / 'proc', pids=old + new, skip=admitted)
        self.assertEqual(got, ['12 mldr', '13 mldr', '14 mldr', '15 mldr'])

    def test_unknown_membership_fails_closed(self):
        self.assertEqual(self.page.unmapped(proc=self.root / 'proc', pids=[]), ['membership unknown (no device process found)'])
        with mock.patch.object(TimePage, 'unit_pids', classmethod(lambda cls: None)):
            got = self.page.unmapped()
        self.assertTrue(got[0].startswith('membership unknown'), got)
        why, code = self.page.unmapped_refusal(got)
        self.assertEqual(code, 'membership-unknown')
        cg = self.root / 'cg'
        cg.write_text('0::/system.slice/ios-linux-app-x.service\n')
        self.assertIsNone(TimePage.unit_pids(cgroup_file=cg, root=str(self.root / 'nosuch')))
        cg.write_text('0::/user.slice/x.scope\n')
        self.assertEqual(TimePage.unit_pids(cgroup_file=cg, root=str(self.root / 'nosuch')), [])

    def test_a_late_process_off_the_held_clock_makes_its_step_inexact(self):
        fs, _ = self.freeze()
        fs.late = ['99 mldr']
        r = self.cmd({'op': 'step'}, 'a')
        self.assertFalse(r['frame_exact'])
        self.assertIn('99 mldr', ' '.join(r['frames'][0]['inexact']))
        self.end(fs)


class Finding8StepLog(Freeze):
    def test_every_row_is_readable_when_a_long_step_is_answered(self):
        fs, _ = self.freeze()
        r = self.cmd({'op': 'step', 'n': 70}, 'a', timeout=60)
        rows = (self.ctl_dir / 'frostline-frame-step-f1.jsonl').read_text().splitlines()   # before resume or close
        self.assertEqual((len(r['frames']), len(rows)), (70, 70))
        self.assertEqual([json.loads(x)['k'] for x in rows], list(range(70)))
        self.end(fs)

    def test_a_dropped_frame_is_never_saved(self):
        fs, _ = self.freeze(dh=DH(self.frames, self.path, stall_renders={1}))
        r = self.cmd({'op': 'step', 'n': 2}, 'a')
        self.assertEqual([f.get('saved', False) for f in r['frames']], [True, False])
        self.assertFalse((self.ctl_dir / 'frame-step-f1' / 'f00001.png').exists())
        self.end(fs)


if __name__ == '__main__':
    unittest.main()
