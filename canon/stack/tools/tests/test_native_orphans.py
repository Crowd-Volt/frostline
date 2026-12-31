"""a killed native recorder (inbox/tooling/FROM-root-killed-recorder-raw-leak.md): the switch does not outlive its recorder, gc reclaims the
scratch folder it left, status and doctor count it, and `record --stop` returns the video already encoded.
Run: python3 -m unittest canon/stack/tools/tests/test_native_orphans.py"""
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from _run_gc import run_gc
from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-orphans-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_errors as ERR  # noqa: E402
import frostline_human  # noqa: E402
import frostline_record as REC  # noqa: E402


def dead_pid():
    p = subprocess.Popen([sys.executable, '-c', 'pass'])
    p.wait()
    return p.pid


class Orphans(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-orph-'))
        self.frames, self.tmp = self.t / 'frames', self.t / 'tmp'
        self.frames.mkdir()
        self.tmp.mkdir()

    def host(self, pid, ts=1, size=0):
        d = self.tmp / ('native-rec-%d-%d' % (pid, ts))
        d.mkdir()
        if size:
            (d / 'native-rec.raw').write_bytes(os.urandom(size))
        return d

    def switch(self, host):
        (self.frames / REC.NATIVE_SWITCH).write_text('3 /Volumes/SystemRoot%s\n' % host)

    def test_a_switch_of_a_dead_recorder_is_removed_a_live_one_is_kept(self):
        dead = self.host(dead_pid())
        self.switch(dead)
        self.assertEqual(REC.reap_switch(self.frames), dead)
        self.assertFalse((self.frames / REC.NATIVE_SWITCH).exists())
        live = self.host(os.getpid(), 2)
        self.switch(live)
        self.assertIsNone(REC.reap_switch(self.frames))
        self.assertTrue((self.frames / REC.NATIVE_SWITCH).exists())
        self.assertIsNone(REC.reap_switch(self.frames, own_pid=os.getpid()))
        (self.frames / REC.NATIVE_SWITCH).write_text('garbage')
        self.assertIsNone(REC.reap_switch(self.frames))

    def test_the_watchdog_removes_the_switch_after_a_kill_9_in_its_own_session(self):
        recorder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(recorder.kill)
        host = self.host(recorder.pid)
        self.switch(host)
        self.assertTrue(REC.spawn_watchdog(recorder.pid, self.frames, host))
        time.sleep(0.6)
        self.assertTrue((self.frames / REC.NATIVE_SWITCH).exists(), 'the recorder is alive: the switch stays')
        t0 = time.monotonic()
        recorder.send_signal(signal.SIGKILL)
        recorder.wait()
        end = time.monotonic() + 5
        while (self.frames / REC.NATIVE_SWITCH).exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse((self.frames / REC.NATIVE_SWITCH).exists())
        self.assertLess(time.monotonic() - t0, 3.0, 'the device stops writing within a few seconds of the kill')

    def test_a_recorder_that_proc_hides_is_alive_until_it_is_gone(self) -> None:
        """on a team box /proc shows nobody a recorder of the core's: each native take was cut short after a fifth of a second"""
        recorder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(recorder.kill)
        started = REC.proc_start(recorder.pid)
        assert started is not None
        host = self.host(recorder.pid, size=4096)
        self.switch(host)
        with mock.patch.object(REC, 'proc_start', lambda _pid: None):
            self.assertFalse(REC.watch_switch(recorder.pid, started[0], self.frames, host, poll=0.01, limit=0.2))
            self.assertIsNone(REC.reap_switch(self.frames))
            self.assertEqual(REC.native_orphans(self.tmp, remove=True), [])
            self.assertTrue(host.exists() and (self.frames / REC.NATIVE_SWITCH).exists(), 'the take goes on')
            recorder.kill()
            recorder.wait()
            self.assertTrue(REC.watch_switch(recorder.pid, started[0], self.frames, host, poll=0.01, limit=2))
            self.assertEqual([f['path'] for f in REC.native_orphans(self.tmp, remove=True)], [str(host)])
        self.assertFalse(host.exists())

    def test_the_watchdog_leaves_a_switch_that_points_elsewhere(self):
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        child.wait()
        mine, other = self.host(child.pid), self.host(os.getpid(), 9)
        self.switch(other)
        self.assertFalse(REC.watch_switch(child.pid, None, self.frames, mine, poll=0.01, limit=2))
        self.assertTrue((self.frames / REC.NATIVE_SWITCH).exists())
        self.switch(mine)
        self.assertTrue(REC.watch_switch(child.pid, None, self.frames, mine, poll=0.01, limit=2))

    def test_orphaned_scratch_is_listed_and_removed_a_live_recorders_never(self):
        gone = self.host(dead_pid(), 1, size=1 << 20)
        live = self.host(os.getpid(), 2, size=4096)
        (self.tmp / 'something-else').mkdir()
        found = REC.native_orphans(self.tmp)
        self.assertEqual([f['path'] for f in found], [str(gone)])
        self.assertGreaterEqual(found[0]['bytes'], 1 << 20)
        self.assertTrue(gone.exists())
        done = REC.native_orphans(self.tmp, remove=True)
        self.assertTrue(done[0]['removed'])
        self.assertFalse(gone.exists())
        self.assertTrue(live.exists() and (self.tmp / 'something-else').exists())

    def test_a_look_for_them_lists_no_past_launch(self) -> None:
        """every `status` looks: with many past launches of some eighty links each that was a good part of its time"""
        import frostline_core as F
        run = self.t / 'launch/r/20261228T000000Z-0001'
        gone = run / 'native' / f'native-rec-{dead_pid()}-1'
        beside = self.t / 'dn-1/native' / gone.name
        for folder in (gone, beside):
            folder.mkdir(parents=True)
        (run / 'part.o').symlink_to(self.t / 'elsewhere')
        listed, scandir = [], os.scandir

        def seen(path: str = '.') -> object:
            listed.append(str(path))
            return scandir(path)
        with mock.patch.object(F, 'R', self.t), mock.patch.object(os, 'scandir', seen):
            found = F.native_raw_orphans()
        self.assertEqual([f['path'] for f in found['folders']], [str(gone), str(beside)])
        self.assertNotIn(str(run), listed)
        with mock.patch.object(F, 'R', self.t / 'nothing yet'):
            self.assertEqual(F.native_raw_orphans()['count'], 0)

    def test_gc_lists_then_reclaims_what_a_killed_take_left(self):
        import frostline_core as F
        gone = self.host(dead_pid(), 1, size=2 << 20)
        runs = self.t / 'runs'
        runs.mkdir()
        p = F.parser()
        with mock.patch.object(F, 'RUNS', runs), mock.patch.object(F, 'R', self.t), \
                mock.patch.object(F, 'stored_sessions', lambda *_: {}):
            o = run_gc(p.parse_args(['gc']))
            self.assertEqual((o['native_raw']['count'], o['dry_run']), (1, True))
            said = frostline_human.r_gc(F.UIO, ERR.settled(dict(o)), None)
            self.assertIn('raw frames whose recorder was killed: 1 can go, 2.1 MB', said)
            self.assertEqual(o['next'].said()['next'], 'frostline gc --yes')
            self.assertTrue(gone.exists())
            o = run_gc(p.parse_args(['gc', '--yes']))
            self.assertEqual(o['native_raw_removed'], 1)
            self.assertFalse(gone.exists())
            self.assertNotIn('native_raw', run_gc(p.parse_args(['gc'])))

    def test_the_list_names_all_that_yes_takes(self) -> None:
        """`gc --yes` also removed copies and half-made snapshots that `gc` had shown only to a program (`--json`), without the command"""
        import frostline_core as F
        copy, stage = self.tmp / 'fl-read-1', self.t / 'appdata-snapshots' / 'm' / '.x.fork-new'
        for folder in (copy, stage):
            folder.mkdir(parents=True)
            (folder / 'data').write_bytes(b'x' * (12 << 20))
            os.utime(folder, (1, 1))
        runs = self.t / 'runs'
        runs.mkdir()
        p = F.parser()
        with mock.patch.object(F, 'RUNS', runs), mock.patch.object(F, 'R', self.t), \
                mock.patch.object(F, 'stored_sessions', lambda *_: {}):
            o = ERR.settled(run_gc(p.parse_args(['gc'])))
            self.assertTrue(copy.exists() and stage.exists())
            said = '\n'.join(frostline_human.r_gc(F.UIO, o, None))
            self.assertIn('private copies of folders whose call is gone: 1 can go', said)
            self.assertIn('half-made snapshots of saved data: 1 can go', said)
            self.assertIn('Next:  frostline gc --yes\nHint:  it removes exactly this list', said)
            run_gc(p.parse_args(['gc', '--yes']))
            self.assertFalse(copy.exists() or stage.exists())

    def test_status_says_how_much_a_killed_take_left(self):
        import frostline_core as F
        self.host(dead_pid(), 1, size=2 << 20)
        with mock.patch.object(F, 'R', self.t):
            o = F.native_raw_orphans()
        self.assertEqual(o['count'], 1)
        self.assertGreater(o['bytes'], 0)


if __name__ == '__main__':
    unittest.main()
