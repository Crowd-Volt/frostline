"""frame-step r4: why the B9 candidate kit (9b0a9b240307, #1284 on the 4.38 identity core) refused every freeze on a device
one regression test per cause. Each fails on the runner the B9 candidate carried
(#1284 head b97294b0c). Host-only; a fake /proc stands in for the kernel.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step_b9

MEASURED on lab 5 with the B9 candidate kit installed (11-23, /var/tmp/fsm/b9-1):
  1. every installed launch unit is systemd --user -> sudo (uids 999 0 0 0, setuid root) -> frostline_nsguard.py tree, which
     drops to frostline-resident launch-worker -> run.py. sudo stays as the runner's grandparent; the runner cannot read its
     executable (EACCES) and listed it as an unverifiable device process, so `frame freeze` was refused (not-mapped) at 0 s and
     at 15 s after `up`.
  2. a freeze sent just after `up` also listed sharingd (mldr, started a moment before): its environment names the page and it
     had not mapped it yet; 15 s later it had."""
import importlib.util
import io
import json
import os
import time
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location('frame_step_base', Path(__file__).with_name('test_frame_step.py'))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
TimePage = B.TimePage


class LaunchUnit(B.Base):
    def proc(self, pid, exe, maps='', uids=None, env=None, ppid=1):
        d = self.root / 'proc' / str(pid)
        d.mkdir(parents=True)
        (d / 'stat').write_text('%d (x) S %d 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 %d 0\n' % (pid, ppid, 1000 + pid))
        if exe is not None:
            (d / 'exe').symlink_to(exe)
        if maps is not None:
            (d / 'maps').write_text(maps)
        if uids is not None:
            (d / 'status').write_text('Name:\tx\nUid:\t%s\nGid:\t%s\n' % ('\t'.join(map(str, uids)), '\t'.join(map(str, uids))))
        if env is not None:
            (d / 'environ').write_bytes(b'\0'.join(x.encode() for x in env) + b'\0')
        return pid

    def mapped_line(self):
        return '7f00-7f01 r--s 00000000 08:01 %d %s\n' % (os.stat(self.path).st_ino, self.path)

    def b9_unit(self, sharingd_maps=''):
        """the measured unit: sudo (setuid root) > launch-worker > runner > darlingserver, DisplayHost, a daemon just starting"""
        me, page = os.geteuid(), self.mapped_line()
        env = ['PATH=/usr/bin', 'FROSTLINE_TIME_PAGE=%s' % self.path, '__mldr_vchroot=/var/lib/frostline/dn-433a1312/p']
        return [self.proc(3496, None, None, uids=(me, 0, 0, 0), ppid=2876),                        # sudo: exe unreadable
                self.proc(3497, '/opt/frostline/stack/tools/frostline-resident', '', uids=(me,) * 4, ppid=3496),
                self.proc(3509, '/usr/bin/python3.12', page, uids=(me,) * 4, ppid=3497),           # run.py
                self.proc(3575, '/opt/frostline/core/artifacts/darlingserver', page, uids=(me,) * 4, env=env, ppid=3509),
                self.proc(3578, '/opt/frostline/core/artifacts/mldr', page, uids=(me,) * 4, env=env, ppid=3509),
                self.proc(4612, '/opt/frostline/core/artifacts/mldr', sharingd_maps, uids=(me,) * 4, env=env, ppid=3578)]

    def test_the_launch_units_sudo_is_not_a_device_process(self):
        pids = self.b9_unit(sharingd_maps=self.mapped_line())
        self.assertEqual(self.page.unmapped(proc=self.root / 'proc', pids=pids), [])   # B9: ['3496 (executable unreadable: ...)']
        self.assertEqual(self.page.other_users, [3496])
        self.assertEqual(self.page.mapped, 3)

    def test_a_same_user_process_whose_executable_cannot_be_read_still_refuses(self):
        me = os.geteuid()
        pids = [self.proc(10, '/x/mldr', self.mapped_line(), uids=(me,) * 4),
                self.proc(11, None, None, uids=(me,) * 4),   # non-dumpable or another Landlock domain: cannot be verified
                self.proc(12, None, None)]                    # no status either
        got = self.page.unmapped(proc=self.root / 'proc', pids=pids)
        self.assertEqual([g.split()[0] for g in got], ['11', '12'])
        self.assertTrue(all('executable unreadable' in g for g in got), got)

    def test_non_dumpable_launch_helpers_are_not_device_processes(self):
        """lab 6 (4.38.8, 11-30): since #1449 tree.py host, the resident launch-worker and dnssd-hold are not dumpable, so their
        executable is unreadable to the runner (same user, no EACCES cure): every freeze was refused (not-mapped, 3 processes).
        An ANCESTOR of the runner and a process the runner recorded itself (launch_helper) are admitted; both by /proc/PID/stat."""
        me, page = os.geteuid(), self.mapped_line()
        runner = os.getpid()
        pids = [self.proc(7001, None, None, uids=(me,) * 4, ppid=1),                 # tree.py host: an ancestor, non-dumpable
                self.proc(7002, None, None, uids=(me,) * 4, ppid=7001),              # resident launch-worker: an ancestor
                self.proc(runner, '/usr/bin/python3.12', page, uids=(me,) * 4, ppid=7002),
                self.proc(7100, None, None, uids=(me,) * 4, ppid=runner),            # dnssd-hold: started and recorded by the runner
                self.proc(7101, '/opt/frostline/core/artifacts/mldr', page, uids=(me,) * 4, ppid=runner)]
        self.addCleanup(TimePage.LAUNCH_HELPERS.clear)
        TimePage.launch_helper(7100, proc=self.root / 'proc')
        self.assertEqual(self.page.unmapped(proc=self.root / 'proc', pids=pids), [])   # before: three 'executable unreadable'
        self.assertEqual(self.page.mapped, 1)

    def test_a_recorded_helpers_pid_reused_by_another_process_is_refused_and_named(self):
        me = os.geteuid()
        self.addCleanup(TimePage.LAUNCH_HELPERS.clear)
        pids = [self.proc(7100, None, None, uids=(me,) * 4, ppid=1)]
        TimePage.launch_helper(7100, proc=self.root / 'proc')
        stat = self.root / 'proc/7100/stat'
        stat.write_text(stat.read_text().replace('(x)', '(mystery)').rstrip().removesuffix(' 0') + ' 99999\n')   # another start time (field 22)
        got = self.page.unmapped(proc=self.root / 'proc', pids=pids)
        self.assertEqual(len(got), 1, got)
        self.assertIn('7100 (executable unreadable', got[0])
        self.assertIn('helper: mystery', got[0])   # the refusal names the process
        self.assertIn('not this launch', got[0])
        self.page.mapped, self.page.core_supports_live_time = 1, True
        why, code = self.page.unmapped_refusal(got)
        self.assertEqual(code, 'not-mapped')
        self.assertIn('frostline doctor --last', why)   # the refusal names the process and what to do next

    def test_a_process_still_starting_is_waited_for_and_admitted(self):
        pids = self.b9_unit()
        maps = self.root / 'proc/4612/maps'
        sleeps = []

        def sleep(s):   # libsystem_kernel maps the page while the daemon starts
            sleeps.append(s)
            if len(sleeps) == 3:
                maps.write_text(self.mapped_line())
        got = self.page.unmapped_settled(proc=self.root / 'proc', pids=pids, sleep=sleep, clock=lambda: len(sleeps) * 0.05)
        self.assertEqual(got, [])   # B9: refused at once ('4612 mldr')
        self.assertEqual(len(sleeps), 3)
        self.assertIn(4612, self.page.verified)

    def test_a_process_that_never_maps_is_refused_after_the_wait(self):
        pids = self.b9_unit()
        sleeps = []
        got = self.page.unmapped_settled(wait_s=1.0, proc=self.root / 'proc', pids=pids, sleep=sleeps.append,
                                         clock=lambda: len(sleeps) * 0.05)
        self.assertEqual(got, ['4612 mldr (starting: its environment names this page)'])
        self.assertEqual(len(sleeps), 20)
        why, code = self.page.unmapped_refusal(got)
        self.assertEqual(code, 'not-mapped')

    def test_an_unmapped_process_without_the_page_is_refused_at_once(self):
        me = os.geteuid()
        pids = [self.proc(10, '/x/mldr', self.mapped_line(), uids=(me,) * 4),
                self.proc(11, '/x/mldr', '', uids=(me,) * 4, env=['PATH=/usr/bin']),
                self.proc(12, '/x/mldr', '', uids=(me,) * 4, env=['FROSTLINE_TIME_PAGE=%s.old' % self.path])]
        sleeps = []
        got = self.page.unmapped_settled(proc=self.root / 'proc', pids=pids, sleep=sleeps.append, clock=lambda: 0.0)
        self.assertEqual((got, sleeps), (['11 mldr', '12 mldr'], []))

    def test_a_freeze_request_waits_for_a_starting_process_then_holds(self):
        """the request path (poll), as the device answered right after `up`: one process still starting for two reads"""
        reads = []

        def unmapped():
            reads.append(1)
            starting = len(reads) <= 2
            self.page.pending = {4612: '5612'} if starting else {}
            self.page.verified = {3578: '4578'} if starting else {3578: '4578', 4612: '5612'}
            return ['4612 mldr (starting: its environment names this page)'] if starting else []
        self.page.unmapped = unmapped
        dh = B.FakeDisplayHost(self.frames, self.path)
        dh.start()
        self.addCleanup(dh.join, 5)
        self.addCleanup(setattr, dh, 'stop', True)
        (self.ctl_dir / 'frostline-time-scale-k.req').write_text(json.dumps({'id': 'k', 'frame_step': {'interactive': True, 'quiet_ms': 2}}))
        saved = B.NS['FrameStep']
        B.NS['FrameStep'] = B.QuietFrameStep
        try:
            self.page.poll(self.ctl_dir, {}, io.BytesIO(), lambda: None, frames=self.frames, alive=lambda: True)
        finally:
            B.NS['FrameStep'] = saved
        refused = self.ctl_dir / 'frostline-time-scale-k.json'
        self.assertFalse(refused.exists(), refused.read_text() if refused.exists() else '')   # B9: refused, not-mapped
        self.assertIsNotNone(self.page.take)
        take = self.page.take
        self.addCleanup(take.join, 5)
        self.addCleanup(take.cancel, 'test end')
        status = self.ctl_dir / 'frostline-frame-step-k.status'
        end = time.monotonic() + 20
        while time.monotonic() < end and json.loads((status.read_text() if status.exists() else '') or '{}').get('state') != 'frozen':
            time.sleep(0.01)
        self.assertEqual(json.loads(status.read_text()).get('state'), 'frozen')
        self.assertEqual(self.page.take.members, {3578: '4578', 4612: '5612'})
        self.assertEqual(len(reads), 3)


class WarmUpCoversTheRestBeat(unittest.TestCase):
    """lab 5 (11-23, fix kit b016ab5b4eb7): an idle device's paced chain sleeps up to DisplayHost's rest beat (5000 ms of device
    time by default), so 240 warm-up frames did not reach its next link: "no paced link parked within 240 warm-up steps"."""

    def test_the_default_bound_reaches_past_the_default_rest_beat(self):
        steps = B.FrameStep.rest_beat_steps(60, env={})
        self.assertGreaterEqual(steps * 1000 / 60, 5000 + 1000)   # B9 candidate: 240 frames = 4000 ms
        self.assertEqual(B.FrameStep.rest_beat_steps(60, env={'FROSTLINE_PACING_REST_BEAT_MS': '1000'}), 120)
        self.assertEqual(B.FrameStep.rest_beat_steps(60, env={'FROSTLINE_PACING_REST_BEAT_MS': '999999'}), 3660)
        self.assertEqual(B.FrameStep.rest_beat_steps(60, env={'FROSTLINE_PACING_REST_BEAT_MS': 'x'}), 360)


if __name__ == '__main__':
    unittest.main()
