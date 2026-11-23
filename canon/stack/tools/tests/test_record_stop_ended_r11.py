"""lab 5 r11: `record --stop` on a take that has already ended answers with that take's result (already_ended), also when
the directory has been handed to the caller and the stop marker can no longer be written (was: ownership, Permission
denied on DIR/stop; lab 4 on sealed 4.37.5, lab 5 on the 4.37.6 trial).
Run: python3 -m unittest canon/stack/tools/tests/test_record_stop_ended_r11.py"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_record as R   # noqa: E402
import importlib.util   # noqa: E402
import io   # noqa: E402
from contextlib import redirect_stderr, redirect_stdout   # noqa: E402
_spec = importlib.util.spec_from_file_location('frostline_client_r11', HERE / 'frostline_client_main.py')
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)


def ended_take(d, summary):
    d = Path(d)
    (d / 'summary.json').write_text(json.dumps(summary))
    (d / 'recorder-identity.json').write_text(json.dumps({'version': 1, 'pid': 2 ** 22 + 7}))
    (d / 'recorder.pid').write_text('%d\n' % (2 ** 22 + 7))   # above pid_max: never a live process
    R.complete_identity(d)
    return d


class StopEnded(unittest.TestCase):
    SUMMARY = {'frames': 1, 'kept': 1, 'still': True, 'failure': {'kind': 'still', 'message': 'the screen never changed'}}

    def test_ended(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(R.ended(t))
            (Path(t) / 'summary.json').write_text('{}')
            self.assertIsNone(R.ended(t))   # a legacy or partial take: no receipt, no completion marker
            d = ended_take(t, self.SUMMARY)
            self.assertEqual(R.ended(d), self.SUMMARY)
            (d / 'summary.json').write_text(json.dumps(dict(self.SUMMARY, kept=2)))   # not what the marker committed
            self.assertIsNone(R.ended(d))

    def test_stop_again_while_writable(self):
        with tempfile.TemporaryDirectory() as t:
            d = ended_take(t, self.SUMMARY)
            self.assertEqual(R.stop(d, wait=1), dict(self.SUMMARY, already_ended=True))

    def test_stop_after_the_directory_went_to_the_caller(self):
        with tempfile.TemporaryDirectory() as t:
            d = ended_take(t, self.SUMMARY)
            real = Path.write_text

            def refuse(self, *a, **k):
                if self.name == 'stop':
                    raise PermissionError(13, 'Permission denied', str(self))
                return real(self, *a, **k)
            with mock.patch.object(Path, 'write_text', refuse):
                self.assertEqual(R.stop(d, wait=1), dict(self.SUMMARY, already_ended=True))
            self.assertFalse((d / 'stop').exists())

    def test_unwritable_and_not_ended_still_refuses(self):
        with tempfile.TemporaryDirectory() as t:
            d = ended_take(t, self.SUMMARY)
            (d / 'recording-complete.json').unlink()
            with mock.patch.object(Path, 'write_text', side_effect=PermissionError(13, 'Permission denied')):
                with self.assertRaises(OSError):
                    R.stop(t, wait=1)


class ClientAnswersForAPublishedTake(unittest.TestCase):
    """the client, as the caller: DIR has no stage marker any more (the take was stopped and copied), or never was a take"""
    SUMMARY = StopEnded.SUMMARY

    def run_client(self, d, status=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = C._record_already_ended(Path(d), status, True)
        return rc, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_stop_says_the_verdict_and_path(self):
        with tempfile.TemporaryDirectory() as t:
            ended_take(t, self.SUMMARY)
            rc, r = self.run_client(t)
            self.assertEqual(rc, C.STILL_EXIT)
            self.assertEqual((r['ok'], r['error'], r['already_ended'], r['out'], r['kept']), (False, 'still', True, t, 1))
            self.assertIn('already ended', r['note'])

    def test_a_good_take_is_ok(self):
        with tempfile.TemporaryDirectory() as t:
            ended_take(t, {'frames': 30, 'kept': 30, 'still': False})
            rc, r = self.run_client(t)
            self.assertEqual((rc, r['ok'], r['already_ended']), (0, True, True))

    def test_status(self):
        with tempfile.TemporaryDirectory() as t:
            ended_take(t, self.SUMMARY)
            (Path(t) / 'live.json').write_text(json.dumps({'state': 'done', 'frames': 1}))
            rc, r = self.run_client(t, status=True)
            self.assertEqual((rc, r['ok'], r['state'], r['frames']), (0, True, 'done', 1))

    def test_not_a_recording(self):
        with tempfile.TemporaryDirectory() as t:
            rc, r = self.run_client(t)
            self.assertEqual((rc, r['ok'], r['error']), (2, False, 'not-found'))
            self.assertIn('no recording at', r['message'])
            (Path(t) / 'summary.json').write_text(json.dumps(self.SUMMARY))   # a partial take: no completion marker
            self.assertEqual(self.run_client(t)[1]['error'], 'not-found')

    def test_summary_changed_after_completion_is_not_trusted(self):
        with tempfile.TemporaryDirectory() as t:
            d = ended_take(t, self.SUMMARY)
            (d / 'summary.json').write_text(json.dumps({'kept': 99}))
            self.assertEqual(self.run_client(t)[1]['error'], 'not-found')


if __name__ == '__main__':
    unittest.main()
