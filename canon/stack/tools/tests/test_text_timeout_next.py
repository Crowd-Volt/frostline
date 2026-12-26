"""lab 2 t135 (DOGFOOD-2 N2): a text command the observer never answers says which side stopped and names `relaunch`."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ttn-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class TextTimeoutNext(unittest.TestCase):
    def run_cmd(self, taken):
        fr = Path(scratch_dir(prefix='fl-ttn-fr-'))
        counter = {'text': 5}
        real_write = F.OA.write_beneath

        def fake_write(anchor: Path, path: Path, data: bytes, mode: int = 0o666) -> None:
            real_write(anchor, path, data, mode)
            if taken:   # the observer picks it up and never answers
                os.rename(path, str(path)[:-len('.txt')] + '.taken')
        with mock.patch.object(F, 'frames', return_value=fr), \
                mock.patch.object(F, 'STATE', fr), \
                mock.patch.object(F, 'counter_get', side_effect=lambda s, k: counter[k]), \
                mock.patch.object(F, 'counter_set', side_effect=lambda s, k, v: counter.__setitem__(k, v)), \
                mock.patch.object(F, 'app_pid', return_value=1234), \
                mock.patch.object(F.OA, 'write_beneath', side_effect=fake_write):
            with self.assertRaises(F.Fail) as cm:
                F.text_cmd({}, 'tree', timeout=0.05)
        return cm.exception

    def test_taken_says_stuck_and_relaunch(self):
        e = self.run_cmd(True)
        self.assertEqual(e.kind, 'timeout')
        self.assertIn('text command 5 (tree)', e.message)
        # soak 11-25: a claimed command that the app never started says its main thread has not started the read
        self.assertIn("main thread has not started the read", e.message)
        self.assertEqual(e.extra['read_state'], 'queued')
        self.assertTrue(e.extra['taken'])
        self.assertIn('frostline relaunch', e.extra['or'])

    def test_not_taken_says_observer_and_relaunch(self):
        e = self.run_cmd(False)
        self.assertIn('not running', e.message)
        self.assertFalse(e.extra['taken'])
        self.assertEqual(e.extra['next'], 'frostline relaunch')


    def test_an_app_that_dies_ends_the_wait(self) -> None:
        # density-5: an app that aborted while its command waited cost the flow step the whole 12 s; now the wait ends within half a
        # second of its process going away, and the step says the app is gone
        import subprocess
        import time
        dead = subprocess.Popen(['true'])
        dead.wait()
        fr = Path(scratch_dir(prefix='fl-ttn-dead-'))
        counter = {'text': 5}
        with mock.patch.object(F, 'frames', return_value=fr), mock.patch.object(F, 'STATE', fr), \
                mock.patch.object(F, 'counter_get', side_effect=lambda s, k: counter[k]), \
                mock.patch.object(F, 'counter_set', side_effect=lambda s, k, v: counter.__setitem__(k, v)), \
                mock.patch.object(F, 'app_pid', side_effect=[dead.pid, None]), \
                mock.patch.object(F, 'app_exit_scrubber', return_value=None), \
                mock.patch.object(F, '_raise_if_app_exited', return_value=None):
            t0 = time.monotonic()
            with self.assertRaises(F.Fail) as cm:
                F.text_cmd({'app': {'display': 'Hello'}, 'run': '/r/s1'}, 'open-url', 'x:', timeout=8)
        self.assertEqual(cm.exception.kind, 'gone')
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_a_result_written_as_the_app_exits_still_counts(self) -> None:
        # SEC-2571 L5: the result is read once more after the app's process is seen gone
        import subprocess
        dead = subprocess.Popen(['true'])
        dead.wait()
        fr = Path(scratch_dir(prefix='fl-ttn-late-'))
        counter = {'text': 5}
        seen_gone = []
        exists = os.path.exists

        def checked(path: str) -> bool:
            if path == f'/proc/{dead.pid}':
                seen_gone.append(path)
            return exists(path)

        def receipt(result: Path, limit: int) -> dict:
            if not seen_gone:
                raise OSError('not yet')
            return {'ok': True, 'late': True}
        with mock.patch.object(F, 'frames', return_value=fr), mock.patch.object(F, 'STATE', fr), \
                mock.patch.object(F, 'counter_get', side_effect=lambda s, k: counter[k]), \
                mock.patch.object(F, 'counter_set', side_effect=lambda s, k, v: counter.__setitem__(k, v)), \
                mock.patch.object(F, 'app_pid', return_value=dead.pid), \
                mock.patch.object(F, '_control_receipt', side_effect=receipt), \
                mock.patch.object(F.os.path, 'exists', side_effect=checked), \
                mock.patch.object(F, '_raise_if_app_exited', return_value=None):
            out = F.text_cmd({'app': {'display': 'Hello'}, 'run': '/r/s1'}, 'open-url', 'x:', timeout=8)
        self.assertEqual(out, {'ok': True, 'late': True})

    def test_a_log_that_breaks_the_reader_never_stops_the_recorder(self) -> None:
        # SEC-2578 S3: the supervisor's loop records an app's end through app_exit; a line the app shaped to make the reader raise
        # is logged once and recorded as unread, never an exception out of the loop
        import frostline_runs as FRU
        s = {'id': 's1', 'state': 'ready', 'app_run': '/r/a'}
        updates = []
        with mock.patch.object(F, 'read_session_raw', return_value=s), mock.patch.object(FRU, 'dead_app_pid', return_value=4242), \
                mock.patch.object(FRU, 'app_exit', side_effect=OverflowError('C int')), \
                mock.patch.object(F, 'app_exit_scrubber', return_value=None):
            self.assertEqual(F._record_dead_app(s, lambda expect=None, **kw: updates.append(kw)), 4242)
        self.assertEqual(updates, [{'app_exit': {'pid': 4242, 'read_error': 'OverflowError', 'verified': True}}])

    def test_a_clean_line_the_app_wrote_before_it_died_never_hides_the_real_end(self) -> None:
        # SEC-2578 I-b: the recorder sees the app's pid die (a zombie) before the launcher's waitpid writes the real receipt; a
        # status=0 the app wrote for itself is recorded open, and the real SIGSEGV after the reap still decides its end
        import frostline_runs as FRU
        run = Path(scratch_dir(prefix='fl-ttn-reap-'))
        log = run / 'stderr.log'
        receipt = 'linux-display real-child pid=4242 waited=4242 status=%s\n'
        sess: dict = {'id': 's1', 'state': 'ready', 'app_run': str(run)}
        reaped = [False]
        sleeps = []

        def record() -> dict:
            def update(**kw: object) -> None:
                sess.update(kw)
            with mock.patch.object(F, 'read_session_raw', side_effect=lambda: dict(sess)), \
                    mock.patch.object(FRU, 'dead_app_pid', return_value=4242), \
                    mock.patch.object(FRU, 'pid_reaped', side_effect=lambda pid, s: reaped[0]), \
                    mock.patch.object(F, 'app_exit_scrubber', return_value=None), \
                    mock.patch.object(F.time, 'sleep', side_effect=lambda t: sleeps.append(t) or (on_sleep[0] and on_sleep[0]())):
                F._record_dead_app(dict(sess), update)
            got = sess.get('app_exit')
            return got if isinstance(got, dict) else {}

        on_sleep = [None]
        log.write_text(receipt % '0')   # the app's own line, the pid not reaped yet
        got = record()
        self.assertEqual((got.get('exit_status'), got.get('settled'), sleeps), (0, None, []))
        log.write_text(receipt % '0' + receipt % 'b')   # reaped, and the launcher's receipt is there
        reaped[0] = True
        got = record()
        self.assertEqual((got.get('exit_signal'), 'exit_status' in got, got.get('settled')), ('SIGSEGV', False, True))

        sess.pop('app_exit')   # reaped, the launcher's receipt a moment behind the first read: the second read finds it
        log.write_text(receipt % '0')
        on_sleep[0] = lambda: log.write_text(receipt % '0' + receipt % 'b')
        got = record()
        self.assertEqual((got.get('exit_signal'), got.get('settled'), sleeps), ('SIGSEGV', True, [0.1]))

        sess.pop('app_exit')   # a real clean exit settles on the read after the reap
        log.write_text(receipt % '0')
        on_sleep[0] = None
        got = record()
        self.assertEqual((got.get('exit_status'), got.get('settled')), (0, True))


if __name__ == '__main__':
    unittest.main()
