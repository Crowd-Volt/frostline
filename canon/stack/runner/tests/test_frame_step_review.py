"""frame-step lane (re-cut of #1224 on core/4.38): one regression test per open finding of REVIEW-1216-1223-1225-1224.md (#1224)
and REVIEW-916-963-994-clock-page.md / REVIEW-916-963-994-reread.md (#916, #994) that this branch carries. Host-only.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step_review"""
import ctypes
import fcntl
import hashlib
import io
import json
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
from unittest import mock

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / 'runtime/app-runner/run.py').read_text()
GLASS_CA = (REPO / 'runtime/arm-display/glass/glass_ca.c').read_text()


def child_env_switch(name, default=None):
    """fl_switch as run.py has it: the runner env or FROSTLINE_CHILD_ENV_<NAME> (the caller-controlled route on an install)"""
    return os.environ.get(name, os.environ.get('FROSTLINE_CHILD_ENV_' + name, default))


NS = {'fcntl': fcntl, 'shutil': shutil, 'shutil': shutil, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path, 'descendants': lambda pid: [],
      'threading': threading, 'ctypes': ctypes, 'platform': platform, 'resource': resource, 'stat': stat, 'hashlib': hashlib, 'io': io,
      'fl_switch': child_env_switch}
for name in ('TimePage', 'FrameStep'):
    m = re.search(r'^class %s\b.*\n(?:(?:    .*|)\n)+' % name, RUN, re.M)
    assert m, 'run.py has no %s' % name
    exec(m.group(0), NS)
from _time_page_host import LAUNCH, host_made  # noqa: E402  (launch.py makes the page before the runner opens it)
TimePage, FrameStep = host_made(NS['TimePage']), NS['FrameStep']


def now_ns():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.dir = Path(self.d.name) / 'protected/time-pages'

    def page(self, name='r1.page'):
        p = TimePage(self.dir / name, 1, *now_ns())
        self.addCleanup(p.close)
        return p


class ClockPageReview(Base):
    def test_stall_hooks_never_come_from_the_child_env(self):
        """re-read of #916 (hardening 3): FROSTLINE_CHILD_ENV_* reaches an installed runner through sudo; it must not freeze
        the device's clocks at each switch. Only the runner's own environment (lab routes) sets the test stall."""
        with mock.patch.dict(os.environ, {'FROSTLINE_CHILD_ENV_FROSTLINE_TIME_PAGE_TEST_STALL_S': '5',
                                          'FROSTLINE_CHILD_ENV_FROSTLINE_TIME_PAGE_TEST_STALL_AT': '1'}):
            self.assertEqual(self.page().stall_s, 0.0)
        with mock.patch.dict(os.environ, {'FROSTLINE_TIME_PAGE_TEST_STALL_S': '0.5'}):
            self.assertEqual(self.page('r2.page').stall_s, 0.5)
        self.assertNotIn("fl_switch('FROSTLINE_TIME_PAGE_TEST_STALL", RUN)

    def test_a_dead_runners_page_is_swept_a_live_ones_is_kept(self):
        """clock-page review follow-up D, on the host (launch.py sweep_time_pages): a SIGKILLed runner never removes its page; the
        next launch removes pages whose run ended, never a page whose runner lives or has not started yet"""
        runs = Path(self.d.name) / 'launch/r'
        live, dead, gone, waiting = ('20261201T00000%dZ-abcd' % i for i in range(4))
        page = self.page(live + '.page')
        page.open_step_control()
        (runs / live).mkdir(parents=True)
        lock = os.open(runs / live / 'runner.lock', os.O_RDONLY | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)   # this process stands in for the live runner
        self.addCleanup(os.close, lock)
        (runs / dead).mkdir()
        (runs / dead / 'runner.lock').write_text('')   # its runner ended: the lock is free
        (runs / waiting).mkdir()   # launch.py made it; its runner has not taken its lock yet
        for leaf in (dead + '.page', dead + '.page.step', gone + '.page', waiting + '.page', waiting + '.page.step', 'notes.page'):
            (self.dir / leaf).write_bytes(b'')
        fd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            removed = LAUNCH.sweep_time_pages(fd, runs)
        finally:
            os.close(fd)
        self.assertEqual(sorted(removed), [dead + '.page', gone + '.page'])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         sorted([live + '.page', live + '.page.step', waiting + '.page', waiting + '.page.step', 'notes.page']))
        os.close(page.lock_fd)   # the runner's own lock goes with it: its page goes at the next sweep once its run ended
        page.lock_fd = None
        fcntl.flock(lock, fcntl.LOCK_UN)
        fd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            self.assertEqual(LAUNCH.sweep_time_pages(fd, runs), [live + '.page'])
        finally:
            os.close(fd)

    def test_the_runner_takes_the_host_made_page_and_holds_its_own_lock(self):
        p = self.page('mine.page')
        self.assertFalse(hasattr(p, 'swept'))   # the runner sweeps nothing: launch.py does, before the tree starts
        fd = os.open(p.path, os.O_RDONLY)
        try:
            with self.assertRaises(OSError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        self.assertNotIn('def sweep(', RUN[RUN.index('class TimePage'):RUN.index("TIME_PAGE = {}   # 'page'")])

    def test_a_reparented_device_process_is_still_checked(self):
        """re-read of #916 (hardening 1): unmapped() saw only descendants; a device process reparented to init escaped. The launch
        unit's cgroup.procs is read too (installed launches run one device per ios-linux-app-* unit)."""
        root = Path(self.d.name)
        cg = '/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-h85-I-x.service'
        (root / 'cgroup').write_text('0::%s\n' % cg)
        unit = root / 'sys' / cg.lstrip('/')
        unit.mkdir(parents=True)
        (unit / 'cgroup.procs').write_text('11\n12\n')
        self.assertEqual(TimePage.unit_pids(root / 'cgroup', str(root / 'sys')), [11, 12])
        (root / 'cgroup').write_text('0::/user.slice/session-3.scope\n')   # not a launch unit: other devices may share it
        self.assertEqual(TimePage.unit_pids(root / 'cgroup', str(root / 'sys')), [])
        p = self.page()
        proc = root / 'proc'
        (proc / '12').mkdir(parents=True)
        (proc / '12/stat').write_text('12 (mldr) S 1 12 12')   # parent 1: reparented
        os.symlink('/opt/darling/bin/mldr', proc / '12/exe')
        (proc / '12/maps').write_text('')
        with mock.patch.object(TimePage, 'unit_pids', classmethod(lambda cls: [12])):
            self.assertEqual(p.unmapped(proc=str(proc)), ['12 mldr'])

    def test_a_failed_control_page_can_be_set_up_again(self):
        """review of #1224 (non-blocking): a pwrite that fails leaves the .step page (launch.py made it) as it was, unmapped"""
        p = self.page()
        real = os.pwrite
        with mock.patch.object(os, 'pwrite', lambda fd, data, off: 0 if len(data) == TimePage.CTL_SIZE else real(fd, data, off)):
            with self.assertRaises(OSError):
                p.open_step_control()
        self.assertEqual(((self.dir / 'r1.page.step').stat().st_size, p.ctl_path, p.ctl_mm), (0, None, None))
        p.open_step_control()   # and the next attempt sets it up
        self.assertEqual((p.ctl_path.stat().st_size, p.ctl_path.stat().st_mode & 0o777), (TimePage.CTL_SIZE, 0o444))


class FrameReadReview(Base):
    def test_a_forged_present_header_cannot_ask_for_more_than_4096_a_side(self):
        """review of #1224 (residual): w and h come from the guest-writable display.present; 8192 x 8192 was 256 MB a read"""
        fs = FrameStep.__new__(FrameStep)
        fs.page, fs.size = type('P', (), {'screens': None})(), None   # no device size known: the 4096 bound alone
        self.dir.mkdir(parents=True)
        pres, rgba = self.dir / 'display.present', self.dir / 'display.rgba'
        rgba.write_bytes(b'\0' * 64)
        reads = []
        fs.pres_fd = os.open(pres, os.O_RDWR | os.O_CREAT)
        fs.fb_fd = os.open(rgba, os.O_RDONLY)
        self.addCleanup(os.close, fs.pres_fd)
        self.addCleanup(os.close, fs.fb_fd)
        real = os.pread

        def pread(fd, n, off):
            if fd == fs.fb_fd:
                reads.append(n)
            return real(fd, n, off)
        for w, h in ((8192, 8192), (4097, 2), (2, 4097)):
            os.pwrite(fs.pres_fd, struct.pack('<IIQQQddII', 0x52504c46, 1, 2, 1, 0, 0.0, 0.0, w, h) + b'\0' * 8, 0)
            with mock.patch.object(os, 'pread', pread):
                self.assertIsNone(fs._frame()[0])
        self.assertEqual(reads, [])   # refused before any pixel read
        os.pwrite(fs.pres_fd, struct.pack('<IIQQQddII', 0x52504c46, 1, 2, 1, 0, 0.0, 0.0, 4, 4) + b'\0' * 8, 0)
        self.assertEqual(fs._frame()[0][2:4], (4, 4))
        self.assertEqual(FrameStep.FRAME_MAX, 4096)

    def test_a_missing_grid_symbol_is_said_once_in_the_log(self):
        """review of #1224 (#5): glass_ca.c's dlsym of cv_gca_frame_step_grid could miss and leave takes without the grid,
        silently. A frame-step DisplayHost now logs grid=takes / off / unavailable once."""
        init = GLASS_CA[GLASS_CA.index('static void fg_hint_grid_init(void) {'):]
        init = init[:init.index('\n}\n')]
        self.assertIn('getenv("FROSTLINE_FRAME_STEP")', init)
        self.assertIn('frostline-glass-ca frame-step grid=%s', init)
        self.assertIn('unavailable (cv_gca_frame_step_grid not found)', init)
        self.assertLess(init.index('dlsym(RTLD_DEFAULT, "cv_gca_frame_step_grid")'), init.index('frostline-glass-ca frame-step'))


class ParkReview(unittest.TestCase):
    def test_a_runner_whose_live_time_page_is_in_use_never_parks(self):
        """re-cut on B8: the Go worker execs over the runner, so a running take would go unanswered and a held clock would stay held.
        A page at rest goes along (test_runner_park_state ParkedTimePage)"""
        fn = RUN[RUN.index('def runner_park_ready(S, L, grace=False):'):]
        fn = fn[:fn.index('\ndef ')]
        self.assertIn("if page is not None and (grace or page.park_busy()):", fn)
        self.assertLess(fn.index("page.park_busy()"), fn.index('if grace:'))   # before the grace path returns

    def test_the_page_lives_in_the_generation_loop_and_the_runner_end(self):
        gens = RUN[RUN.index('def _generations(S):'):]
        gens = gens[:gens.index('\ndef ')]
        self.assertIn("TIME_PAGE['page'].poll(control, record, err, save", gens)
        self.assertIn("TIME_PAGE['page'].finish(control, record, err, save, why='the launch generation ended", gens)
        end = RUN[RUN.index('def _runner_end(S):'):]
        end = end[:end.index('\ndef ')]
        self.assertIn("if page := TIME_PAGE.pop('page', None):", end)
        self.assertIn('page.close()', end)


class ControlFolderReview(unittest.TestCase):
    """root ruling 2026-11-22 (DESIGN-agent-experience.md amendment, frame step): requests and replies for frame control live in
    the host-owned control folder R/control/<run>/, never in the guest-writable run folder: a device must not be able to forge
    results, even about itself. A request planted in the run folder (the old place) is ignored."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.run, self.ctl = self.root / 'launch/r/20261122T220000Z-f5e1', self.root / 'control/20261122T220000Z-f5e1'
        self.run.mkdir(parents=True)
        self.ctl.mkdir(parents=True, mode=0o700)
        self.path = self.root / 'protected/time-pages/x.page'
        self.page = TimePage(self.path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(self.page.close)
        self.page.unmapped = lambda: []

    def test_a_request_the_device_writes_in_the_run_folder_is_ignored(self):
        (self.run / 'frostline-time-scale-g.req').write_text(json.dumps({'n': 8, 'id': 'g'}))
        (self.run / 'frostline-time-scale-h.req').write_text(json.dumps({'id': 'h', 'frame_step': {'interactive': True}}))
        record = {}
        self.page.poll(self.ctl, record, io.BytesIO(), lambda: None, frames=self.root / 'frames')
        self.assertEqual(self.page.n, 1)
        self.assertIsNone(self.page.take)
        self.assertEqual(sorted(p.name for p in self.run.iterdir()), ['frostline-time-scale-g.req', 'frostline-time-scale-h.req'])
        self.assertEqual(list(self.ctl.iterdir()), [])
        self.page.finish(self.ctl, record, io.BytesIO(), lambda: None)   # the end answers only CONTROL requests, too
        self.assertEqual(list(self.ctl.iterdir()), [])
        os.replace(self.run / 'frostline-time-scale-g.req', self.ctl / 'frostline-time-scale-g.req')
        self.page.poll(self.ctl, record, io.BytesIO(), lambda: None, frames=self.root / 'frames')
        self.assertEqual(self.page.n, 8)
        self.assertTrue(json.loads((self.ctl / 'frostline-time-scale-g.json').read_text())['ok'])
        self.assertFalse((self.run / 'frostline-time-scale-g.json').exists())

    def test_the_runner_passes_only_the_control_folder(self):
        """every call site hands the page the control folder; no TimePage or FrameStep line builds a path from the run folder"""
        gens = RUN[RUN.index('def _generations(S):'):]
        gens = gens[:gens.index('\ndef ')]
        self.assertNotRegex(gens, r"TIME_PAGE\['page'\]\.(poll|finish)\(run\b")
        end = RUN[RUN.index('def _runner_end(S):'):]
        end = end[:end.index('\ndef ')]
        self.assertIn("page.finish(S['control'], record", end)
        body = RUN[RUN.index('class TimePage'):RUN.index("TIME_PAGE = {}   # 'page'")]
        self.assertNotRegex(body, r"\brun / \(|\brun\.glob\(|run_dir")
        self.assertIn("run, control = run_folders_check(workspace.output_root(), args.run_name)", RUN)


if __name__ == '__main__':
    unittest.main()
