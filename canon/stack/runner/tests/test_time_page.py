"""lab 3 v152/v153 (live time scale, D251): run.py's TimePage writer, layout 2. The page bytes the device reads, the order of a
switch (pending mark before the switch time, the new slot before seq, pending cleared even when a step fails), the wall-clock
step on a switch to 1, every segment kept, and the request/reply files. The device-side reader is tested in
test_time_page_race.py (it compiles the core's fl_time_page.h). Host-only. Run: python3 -m unittest canon/stack/runner/tests/test_time_page.py"""
import io
import ctypes
import json
import platform
import threading
import fcntl
import os
import stat
import re
import struct
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / 'runtime/app-runner/run.py').read_text()
m = re.search(r'^class TimePage:.*\n(?:(?:    .*|)\n)+', RUN, re.M)
assert m, 'run.py has no TimePage'
NS = {'fcntl': fcntl, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path, 'descendants': lambda pid: [],
      'threading': threading, 'ctypes': ctypes, 'platform': platform}
exec(m.group(0), NS)
from _time_page_host import LAUNCH, host_made  # noqa: E402  (launch.py makes the page before the runner opens it)
TimePage = host_made(NS['TimePage'])


def read(path):
    b = Path(path).read_bytes()
    seq, magic, pm, pr, sl = struct.unpack_from('<Q4q', b, 0)
    slots = [struct.unpack_from('<5q', b, 40 + 40 * i) for i in (0, 1)]
    n, hm, am, hr, ar = slots[seq & 1]
    return dict(seq=seq, magic=magic, pm=pm, pr=pr, slice=sl, n=n, hm=hm, am=am, hr=hr, ar=ar, slots=slots)


class TimePageTests(unittest.TestCase):
    @staticmethod
    def now():
        return time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path = Path(self.d.name) / 'prefix/frostline-time-page'
        self.page = TimePage(self.path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME),
                             slice_ns=1000000)
        self.addCleanup(self.page.close)

    def test_layout_2_and_start_segment(self):
        p = read(self.path)
        self.assertEqual(self.path.stat().st_size, 4096)
        self.assertEqual(p['magic'], 0x3247415053544632)
        self.assertEqual((p['seq'], p['pm'], p['pr'], p['n'], p['slice']), (0, 0, 0, 1, TimePage.REST_NS))
        self.assertEqual(p['hm'], p['am'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o444)
        self.assertEqual(struct.unpack_from('<5q', self.path.read_bytes(), 120), p['slots'][0])
        with self.assertRaisesRegex(RuntimeError, 'in use'):   # its runner holds it
            TimePage(self.path, 1, p['hm'], p['hr'])

    def test_another_date_moves_the_wall_clock_alone_and_holds_over_every_switch(self):
        """frostline up --date: the calendar starts elsewhere, in the boot slot too (the device reads its boot time there), and the running
        clock is the host's. A held and a slowed clock go on from that date."""
        mono, real = self.now()
        away = real + 363 * 86400 * 10**9
        page = TimePage(self.path.parent / 'dated', 1, mono, real, slice_ns=1000000, a_real=away)
        self.addCleanup(page.close)
        p = read(page.path)
        self.assertEqual((p['hm'], p['am'], p['hr'], p['ar']), (mono, mono, real, away))
        self.assertEqual(struct.unpack_from('<5q', page.path.read_bytes(), 120), p['slots'][0])
        for step in (lambda: page.switch(2), lambda: page.switch(1)):
            step()
            p = read(page.path)
            self.assertLess(abs((p['ar'] - p['hr']) - (away - real)), 5 * 10**9)
            self.assertLess(abs(p['am'] - p['hm']), 5 * 10**9)

    def slice_now(self):
        return read(self.path)['slice']

    def test_an_untouched_real_time_page_asks_for_rest_slices(self):
        page = TimePage(self.path.parent / 'rest', 1, *self.now())
        self.addCleanup(page.close)
        self.assertEqual(read(page.path)['slice'], TimePage.REST_NS)
        scaled = TimePage(self.path.parent / 'scaled', 4, *self.now())
        self.addCleanup(scaled.close)
        self.assertEqual(read(scaled.path)['slice'], 100_000_000)

    def test_a_hold_arms_without_waiting_and_a_jump_or_switch_waits_out_the_rest_slice(self):
        for jump in (lambda p, b: p.hold(b + 16_000_000), lambda p, b: p.switch(1)):
            page = TimePage(self.path.parent / ('p%d' % id(jump)), 1, *self.now())
            self.addCleanup(page.close)
            t0 = time.monotonic()
            b = page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertEqual(read(page.path)['slice'], 100_000_000)
            armed = page.armed_at
            jump(page, b)
            self.assertGreaterEqual(time.monotonic() - armed, TimePage.REST_NS / 1e9 + TimePage.ARM_MARGIN_S)
            t0 = time.monotonic()
            page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)) + 16_000_000)
            self.assertLess(time.monotonic() - t0, 0.2, 'armed once: the next step does not wait')

    def test_rest_returns_only_to_an_untouched_live_real_time_clock(self):
        page = TimePage(self.path.parent / 'back', 1, *self.now())
        self.addCleanup(page.close)

        def rested():
            page.touched_at -= TimePage.REST_AFTER_S + 1
            page.rest()
            return read(page.path)['slice'] == TimePage.REST_NS
        page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
        self.assertFalse(rested(), 'held')
        page.switch(4)
        self.assertFalse(rested(), 'scaled')
        page.switch(1)
        page.rest()
        self.assertEqual(read(page.path)['slice'], 100_000_000, 'touched a moment ago')
        page.take = object()
        self.assertFalse(rested(), 'a take is running')
        page.take = None
        self.assertTrue(rested())

    def test_requires_the_guarded_guest_launch_route(self):
        guard = REPO / 'runtime/arm-cpu-query/source_guard.py'
        with self.assertRaisesRegex(SystemExit, 'requires the Landlock guest launcher'):
            TimePage.require_guard(False, guard)
        with self.assertRaisesRegex(SystemExit, 'requires the Landlock guest launcher'):
            TimePage.require_guard(True, self.path.parent / 'missing-guard.py')
        TimePage.require_guard(True, guard)

    def test_directory_mode_does_not_use_umask(self):
        state = Path(self.d.name) / 'state'
        state.mkdir(mode=0o700)
        before = os.umask(0o002)
        try:
            name = LAUNCH.prepare_run(state)   # launch.py makes the directory and the page, with the caller's umask
        finally:
            os.umask(before)
        path = state / 'protected/time-pages' / (name + '.page')
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((path.stat().st_size, path.with_name(name + '.page.step').stat().st_size), (0, 0))
        page = NS['TimePage'](path, 1, 1, 1)   # the runner's own class: it opens, never makes
        self.addCleanup(page.close)
        self.assertEqual((path.stat().st_size, path.stat().st_mode & 0o777), (4096, 0o444))

    def test_the_runner_never_makes_a_page(self):
        path = Path(self.d.name) / 'prefix/never-made.page'
        with self.assertRaisesRegex(RuntimeError, 'launch.py makes it'):
            NS['TimePage'](path, 1, 1, 1)
        self.assertFalse(path.exists())
        os.chmod(path.parent, 0o755)   # a page directory others may read is not the one launch.py made
        (path.parent / 'other.page').write_bytes(b'')
        with self.assertRaisesRegex(RuntimeError, 'mode 0700'):
            NS['TimePage'](path.parent / 'other.page', 1, 1, 1)

    def test_refuses_a_symlink_as_the_page_directory(self):
        directory = Path(self.d.name) / 'time-pages'
        directory.symlink_to(self.path.parent, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'must be a real directory'):
            TimePage(directory / 'test.page', 1, 1, 1)
        self.assertFalse((self.path.parent / 'test.page').exists())

    def test_switch_order_pending_first_and_cleared(self):
        writes = []
        real = os.pwrite

        def spy(fd, data, off):
            writes.append((off, len(data), time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            return real(fd, data, off)
        self.page._arm(wait=True)
        NS['os'] = type('o', (), dict(os.__dict__, pwrite=staticmethod(spy)))
        try:
            self.page.switch(6)
        finally:
            NS['os'] = os
        offs = [w[0] for w in writes]
        self.assertEqual(offs, [16, 16, 40 + 40 * 1, 0, 16], 'pending mark, the cap, the inactive slot, seq, pending cleared')
        p = read(self.path)
        self.assertEqual((p['seq'], p['n'], p['pm'], p['pr']), (1, 6, 0, 0))
        self.assertGreaterEqual(p['hm'], writes[1][2] - 10**9, 'H is read after the cap')

    def test_pending_cleared_when_a_step_fails(self):
        real = os.pwrite
        calls = {'n': 0}

        def failing(fd, data, off):
            calls['n'] += 1
            if calls['n'] == 2:   # the slot write
                raise OSError(28, 'No space left on device')
            return real(fd, data, off)
        NS['os'] = type('o', (), dict(os.__dict__, pwrite=staticmethod(failing)))
        try:
            with self.assertRaises(OSError):
                self.page.switch(6)
        finally:
            NS['os'] = os
        p = read(self.path)
        # review of #1284 (finding 3): readers released, live again at the old scale from the last value, and the page read back
        # before Python says so (they agree)
        self.assertEqual((p['pm'], p['pr'], p['n']), (0, 0, 1), 'readers released, live at the old scale')
        self.assertEqual((p['seq'], self.page.seq, self.page.state, self.page.held), (self.page.seq, 1, 'live', False))

    def test_clocks_continuous_by_default_wall_step_only_on_request(self):
        self.page.switch(6)
        time.sleep(0.05)
        p6 = read(self.path)
        seg = self.page.switch(1)
        p1 = read(self.path)
        # both clocks: the new segment starts at the old mapping's value at H (floor); no step by default
        self.assertEqual(p1['am'], p6['am'] + (p1['hm'] - p6['hm']) // 6)
        self.assertEqual(p1['ar'], p6['ar'] + (p1['hr'] - p6['hr']) // 6)
        self.assertNotIn('wall_stepped_ms', seg)
        self.page.switch(6)
        time.sleep(0.05)
        seg = self.page.switch(1, wall_step=True)   # the experiment's opt-in
        p1 = read(self.path)
        self.assertEqual(p1['ar'], p1['hr'])
        self.assertGreater(seg['wall_stepped_ms'], 0)
        self.page.switch(8, wall_step=True)
        self.assertNotIn('wall_stepped_ms', self.page.segments[-1], 'only a switch to 1 can step the wall clock')

    def test_every_segment_kept(self):
        for i in range(150):
            self.page.switch(1 + (i % 7))
        self.assertEqual(len(self.page.segments), 151)

    def test_requests_and_replies(self):
        run = Path(self.d.name) / 'run'
        run.mkdir()
        reqs = {'1-ok': {'n': 6, 'id': 'take1'}, '2-bool': {'n': True, 'id': 'b'}, '3-range': {'n': 0, 'id': 'r'}}
        for name, body in reqs.items():
            (run / ('frostline-time-scale-%s.req' % name)).write_text(json.dumps(body))
        (run / 'frostline-time-scale-4-junk.req').write_text('{not json')
        record, err, saves = {}, io.BytesIO(), []
        self.page.unmapped = lambda: []   # review of #1284 (finding 7): no device here; an empty process list is refused (fail closed)
        self.page.poll(run, record, err, lambda: saves.append(1))
        ok = json.loads((run / 'frostline-time-scale-take1.json').read_text())
        self.assertTrue(ok['ok'])
        self.assertEqual((ok['n'], ok['previous']), (6, 1))
        self.assertFalse(json.loads((run / 'frostline-time-scale-b.json').read_text())['ok'], 'true is not a scale')
        self.assertFalse(json.loads((run / 'frostline-time-scale-r.json').read_text())['ok'])
        junk = json.loads((run / 'frostline-time-scale-4-junk.json').read_text())
        self.assertFalse(junk['ok'])
        self.assertIn('unreadable', junk['error'])
        self.assertEqual(record['time_scale']['n'], 6)
        self.assertEqual(len(saves), 4)
        self.assertFalse(list(run.glob('*.req')) + list(run.glob('*.taken')) + list(run.glob('*.tmp')))

    def test_core_without_the_capability_cannot_hold_or_switch_a_clock(self):
        run = Path(self.d.name) / 'run'
        run.mkdir()
        self.page.core_supports_live_time = False
        original = read(self.path)
        for rid, body in (('step', {'frame_step': {'interactive': True}}), ('scale', {'n': 6})):
            (run / f'frostline-time-scale-{rid}.req').write_text(json.dumps(dict(body, id=rid)))
            self.page.poll(run, {}, io.BytesIO(), lambda: None)
            reply = json.loads((run / f'frostline-time-scale-{rid}.json').read_text())
            self.assertEqual((reply['ok'], reply['code']), (False, 'core-lacks-d251'))
        self.assertEqual(read(self.path), original)

    def test_refused_while_a_device_process_has_no_page(self):
        run = Path(self.d.name) / 'run'
        run.mkdir()
        self.page.unmapped = lambda: ['4242 Toga']
        (run / 'frostline-time-scale-1.req').write_text(json.dumps({'n': 6, 'id': 'x'}))
        record = {}
        self.page.poll(run, record, io.BytesIO(), lambda: None)
        reply = json.loads((run / 'frostline-time-scale-x.json').read_text())
        self.assertFalse(reply['ok'])
        self.assertIn('4242 Toga', reply['error'])
        self.assertEqual(read(self.path)['n'], 1)
        self.assertEqual(record['time_scale']['unmapped'], ['4242 Toga'])


class DeviceProcessesTests(unittest.TestCase):
    """lab 3 v161: unmapped() finds device processes by the executable the kernel reports, and never skips one it cannot
    read. A fake /proc stands in for the kernel: exe links, maps and stat for each PID."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.proc = Path(self.d.name) / 'proc'
        self.path = Path(self.d.name) / 'prefix/frostline-time-page'
        self.page = TimePage(self.path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(self.page.close)

    def process(self, pid, exe, maps=None, state='S'):
        d = self.proc / str(pid)
        d.mkdir(parents=True)
        (d / 'stat').write_text('%d (x) %s 1 1 1\n' % (pid, state))
        if exe is not None:
            (d / 'exe').symlink_to(exe)
        if maps is not None:
            (d / 'maps').write_text(maps)
        return pid

    def test_every_device_process_is_checked(self):
        page = '7f00-7f01 r--s 00000000 08:01 %d %s\n' % (os.stat(self.path).st_ino, self.path)
        cached = '1000-2000 r-xp 00000000 08:01 7 /var/lib/frostline/protected/dyld/x/dyld_sim_shared_cache_arm64e\n'
        pids = [self.process(10, '/opt/frostline/core/artifacts/mldr', cached + page),     # shared-cache guest, mapped
                self.process(11, '/opt/frostline/core/artifacts/mldr', cached),            # shared-cache guest, no page
                self.process(12, '/opt/frostline/core/artifacts/darlingserver', page),
                self.process(13, '/opt/frostline/core/artifacts/darlingserver', ''),
                self.process(14, '/usr/bin/python3.12', ''),                               # the runner's own helpers
                self.process(15, '/opt/frostline/core/artifacts/mldr'),                    # maps unreadable
                self.process(16, None),                                                    # executable unreadable
                self.process(17, '/opt/frostline/core/artifacts/mldr', '', state='Z'),     # exited
                18]                                                                        # gone
        got = self.page.unmapped(proc=self.proc, pids=pids)
        self.assertEqual(got[:3], ['11 mldr', '13 darlingserver', '15 mldr (maps unreadable: No such file or directory)'])
        self.assertEqual(len(got), 4)
        self.assertTrue(got[3].startswith('16 (executable unreadable:'), got)

    def test_a_deleted_executable_still_counts(self):
        pid = self.process(20, '/opt/frostline/core/artifacts/mldr (deleted)', '')
        self.assertEqual(self.page.unmapped(proc=self.proc, pids=[pid]), ['20 mldr'])

    def test_all_mapped_is_empty(self):
        page = '7f00-7f01 r--s 00000000 08:01 %d %s\n' % (os.stat(self.path).st_ino, self.path)
        pids = [self.process(30 + i, '/x/mldr', page) for i in range(16)] + [self.process(50, '/x/darlingserver', page)]
        self.assertEqual(self.page.unmapped(proc=self.proc, pids=pids), [])


if __name__ == '__main__':
    unittest.main()
