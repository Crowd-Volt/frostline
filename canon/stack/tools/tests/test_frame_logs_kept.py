"""The device's service logs (PREFIX/frames/*.stderr) must be in the run record after teardown.

2026-11-17: notifyd's "knote_copyout failed filter=-8" line exists only in frames/notifyd.stderr, which is gone at `down`;
"0 such lines in every run record" was read as "no notifyd drop" and the 4.37.2 seal stopped for five hours.
"""
import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parents[1]
SOURCE = TOOLS / 'frostline_core.py'
sys.path.insert(0, str(TOOLS))
import frostline_framelogs as FL  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

DROP = 'notifyd: knote_copyout failed filter=-8 errno=0\n'


def stop_follower(fl: "FL.FrameLogs | None") -> None:
    """End a started follower before the test's folder is removed. A thread only told to stop may still be inside a copy:
    it then makes the removed folder again (out.mkdir + index.json), and pr_check names the leftover after the NEXT test
    (test_total_cap, 12-09). Registered with addCleanup after the folder's own clean-up, so it runs first."""
    if fl is None:
        return
    fl.stop.set()
    if fl.thread is not None:
        fl.thread.join(timeout=10)
        assert not fl.thread.is_alive(), 'frame-log follower did not stop'


class Follow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.frames = Path(self.tmp.name) / 'dn-1/p/frames'
        self.frames.mkdir(parents=True)
        self.out = Path(self.tmp.name) / 'runs/r1/frames-logs'

    def logs(self, **kw):
        return FL.FrameLogs(self.frames, self.out, **kw)

    def index(self):
        return json.loads((self.out / 'index.json').read_text())

    def test_logs_survive_the_removal_of_the_prefix(self):
        (self.frames / 'notifyd.stderr').write_text('start\n' + DROP)
        (self.frames / 'tccd.stderr').write_text('tccd up\n')
        (self.frames / 'pkd-status.txt').write_text('ok\n')
        fl = self.logs()
        fl.tick()
        with open(self.frames / 'notifyd.stderr', 'a') as f:
            f.write('later line\n')
        fl.finish()                       # what stop_run does before the teardown
        shutil.rmtree(self.frames.parent.parent)   # the teardown: the device prefix is gone
        summ = fl.finish()                # the supervisor's last call, after the teardown: must keep what it has
        self.assertEqual((self.out / 'notifyd.stderr').read_text(), 'start\n' + DROP + 'later line\n')
        self.assertEqual((self.out / 'tccd.stderr').read_text(), 'tccd up\n')
        self.assertEqual((self.out / 'pkd-status.txt').read_text(), 'ok\n')
        self.assertEqual(summ['files'], 3)
        n = len('start\n' + DROP + 'later line\n')
        self.assertEqual(self.index()['files']['notifyd.stderr'], {'seen': n, 'kept': n, 'truncated': False, 'restarts': 0})

    def test_only_service_logs_and_only_regular_files(self):
        (self.frames / 'client-pid.txt').write_text('123\n')
        (self.frames / 'frame-01.rgba').write_bytes(b'\0' * 100)
        secret = Path(self.tmp.name) / 'secret'
        secret.write_text('do not copy\n')
        os.symlink(secret, self.frames / 'evil.stderr')
        os.mkfifo(self.frames / 'fifo.stderr')
        (self.frames / 'app.stderr').write_text('x\n')
        fl = self.logs()
        fl.finish()
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ['app.stderr', 'index.json'])
        self.assertTrue(any('evil.stderr' in e for e in self.index()['errors']))

    def test_output_is_never_written_through_a_link(self):
        (self.frames / 'app.stderr').write_text('x\n')
        self.out.mkdir(parents=True)
        victim = Path(self.tmp.name) / 'victim'
        victim.write_text('keep\n')
        os.symlink(victim, self.out / 'app.stderr')
        self.logs().finish()
        self.assertEqual(victim.read_text(), 'keep\n')

    def test_per_file_cap_keeps_head_and_tail(self):
        body = ''.join('line %05d\n' % i for i in range(1000))   # 11000 bytes
        (self.frames / 'app.stderr').write_text(body)
        fl = self.logs(file_cap=2000, total_cap=1 << 20)
        fl.tick()
        with open(self.frames / 'app.stderr', 'a') as f:
            f.write(DROP)
        fl.finish()
        head = (self.out / 'app.stderr').read_text()
        tail = (self.out / 'app.stderr.tail').read_text()
        self.assertEqual(head, body[:1000])
        self.assertEqual(len(tail), 1000)
        self.assertTrue(tail.endswith(DROP), 'the newest lines are kept')
        rec = self.index()['files']['app.stderr']
        self.assertEqual((rec['seen'], rec['kept'], rec['truncated']), (len(body) + len(DROP), 2000, True))

    def test_total_cap(self):
        for n in ('a.stderr', 'b.stderr', 'c.stderr'):
            (self.frames / n).write_bytes(b'x' * 5000)
        fl = self.logs(file_cap=4000, total_cap=5000)
        summ = fl.finish()
        kept = sum(p.stat().st_size for p in self.out.iterdir() if p.name != 'index.json')
        self.assertLessEqual(kept, 5000)
        self.assertEqual(summ['bytes'], kept)
        self.assertEqual(self.index()['files']['c.stderr']['seen'], 5000)   # counted even when nothing more is kept

    def test_relaunch_starts_the_file_again_and_both_parts_are_kept(self):
        (self.frames / 'notifyd.stderr').write_text('generation 1\n')
        fl = self.logs()
        fl.tick()
        os.rename(self.frames, self.frames.parent / 'frames.g1')   # the runner archives the generation's frames/
        self.frames.mkdir()
        (self.frames / 'notifyd.stderr').write_text('generation 2\n' + DROP)
        fl.finish()
        text = (self.out / 'notifyd.stderr').read_text()
        self.assertIn('generation 1\n', text)
        self.assertIn('the source file started again', text)
        self.assertTrue(text.endswith('generation 2\n' + DROP))
        self.assertEqual(self.index()['files']['notifyd.stderr']['restarts'], 1)

    def test_thread_follows_without_calls_from_the_supervisor_loop(self):
        fl = self.logs(period=0.05).start()
        self.addCleanup(stop_follower, fl)
        (self.frames / 'notifyd.stderr').write_text(DROP)
        deadline = time.time() + 5
        while time.time() < deadline and not (self.out / 'notifyd.stderr').exists():
            time.sleep(0.02)
        shutil.rmtree(self.frames)   # killed supervisor / app bound: no finish() before the teardown
        self.assertEqual((self.out / 'notifyd.stderr').read_text(), DROP)

    def test_switch_off_and_missing_frames_never_raise(self):
        os.environ['FROSTLINE_FRAMELOGS'] = 'off'
        self.addCleanup(os.environ.pop, 'FROSTLINE_FRAMELOGS', None)
        (self.frames / 'app.stderr').write_text('x\n')
        self.assertEqual(self.logs().finish()['files'], 0)
        self.assertFalse(self.out.exists())
        os.environ.pop('FROSTLINE_FRAMELOGS')
        self.assertEqual(FL.FrameLogs(Path(self.tmp.name) / 'nope/frames', self.out).finish()['files'], 0)
        self.assertEqual(FL.keep(None, self.out).get('files'), 0)


class LauncherHook(unittest.TestCase):
    """the supervisor's own functions, taken from frostline.py: stop_run copies before it lets the teardown run"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prefix = Path(self.tmp.name) / 'dn-1/p'
        (self.prefix / 'frames').mkdir(parents=True)
        self.run = Path(self.tmp.name) / 'runs/r1'
        self.run.mkdir(parents=True)
        tree = ast.parse(SOURCE.read_text())
        names = {'stop_run', '_frame_logs_start', '_frame_logs_finish'}
        nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names)
                 or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_FRAME_LOGS' for t in n.targets))]
        self.assertEqual(len(nodes), 4)
        # stop_run signals the monitor through SS by pidfd (row 6)
        self.ns: dict[str, Any] = dict(Path=Path, os=os, signal=signal, subprocess=subprocess, CANON=Path('/kit'),
                                       killrun=lambda s, sig: None, SS=types.SimpleNamespace(signal_identity=lambda folder, sig: False))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), self.ns)

    def test_stop_run_keeps_the_logs_before_the_teardown(self):
        ns = self.ns
        ns['_frame_logs_start'](str(self.prefix), self.run)
        self.addCleanup(lambda: stop_follower(ns['_FRAME_LOGS']))
        (self.prefix / 'frames/notifyd.stderr').write_text(DROP)   # written just before down: no periodic copy has seen it

        def teardown(timeout=None):   # run.sh's cleanup: the prefix is gone when stop_run returns
            shutil.rmtree(self.prefix)
            return 0
        proc = types.SimpleNamespace(wait=teardown)
        ns['stop_run']({'prefix': str(self.prefix), 'run': str(self.run)}, proc)
        self.assertFalse(self.prefix.exists())
        self.assertEqual((self.run / 'frames-logs/notifyd.stderr').read_text(), DROP)
        summ = ns['_frame_logs_finish']()   # recorded in the session at state=ended
        self.assertEqual((summ['files'], summ['bytes'], summ['errors']), (1, len(DROP), []))

    def test_no_follower_is_harmless(self):
        self.assertIsNone(self.ns['_frame_logs_finish']())
        self.ns['stop_run']({'prefix': str(self.prefix), 'run': str(self.run)}, types.SimpleNamespace(wait=lambda timeout=None: 0))

    def test_supervisor_starts_the_follower_when_the_prefix_is_known_and_records_it_at_the_end(self):
        src = SOURCE.read_text()
        sup = src[src.index('def cmd_supervise('):src.index('def supervise_tail(')]
        self.assertLess(sup.index("update(prefix=prefix, frames=prefix + '/frames', state='launching')"),
                        sup.index('_frame_logs_start(prefix, run)'))
        self.assertLess(sup.index('_frame_logs_start(prefix, run)'), sup.index("first_ui = None"),
                        'the follower must run during the boot wait, where the stalls happen')
        tail = src[src.index('def supervise_tail('):src.index('def exec_busy(')]
        self.assertIn('frame_logs=_frame_logs_finish()', tail)

    def test_module_is_in_the_kit(self):
        self.assertIn("'frostline_framelogs.py'", (TOOLS.parent / 'kit/make_kit412.py').read_text())


if __name__ == '__main__':
    unittest.main()
