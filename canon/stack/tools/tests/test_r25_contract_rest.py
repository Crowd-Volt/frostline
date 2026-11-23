"""tooling lane round 25 (eval contract suite T5 to T9):
  T5 `dev --minutes 2440` is refused as usage before any stage runs; the class `dev-partial` is on the list with its own exit status (23).
  T6 a gesture of the wrong shape is a usage error that shows the shape, never `internal`.
  T7 `bench`: usage errors are the typed JSON answer; --deadline is accepted and bounds the run.
  T8 `stage` has an exit status in `help --json` (125); a staging input that is not there is usage, two staged calls at once are busy.
  T9 `help --help` and `client --help` exit 0.
Run: python3 -m unittest canon/stack/tools/tests/test_r25_contract_rest.py"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
import frostline_bench as B  # noqa: E402
import frostline_client as FCL  # noqa: E402
import frostline_dev as DV  # noqa: E402
import frostline_errors as ERR  # noqa: E402

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
_argv, sys.argv = sys.argv, ['frostline.py']
_spec = importlib.util.spec_from_file_location('frostline_r25rest', TOOLS / 'frostline_core.py')
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)
sys.argv = _argv


class DevMinutes(unittest.TestCase):
    def run_dev(self, rest):
        out = io.StringIO()
        with mock.patch.object(FCL.P if hasattr(FCL, 'P') else __import__('frostline_project'), 'summary', return_value={'project': '/x'}), \
                mock.patch('frostline_svc.refuse_service_account'), mock.patch.object(DV, 'dev', side_effect=AssertionError('no stage may run')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = FCL.dev_as_caller(['dev'] + rest, True, False)
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_minutes_over_the_limit_is_refused_before_any_stage(self):
        for value in ('2440', '0'):
            code, row = self.run_dev(['--minutes', value])
            self.assertEqual((code, row['error']), (2, 'usage'), value)
            self.assertIn('1..1440', row['message'])

    def test_partial_has_a_class_and_one_exit_status(self):
        self.assertIn('dev-partial', ERR.ERROR_CLASSES)
        self.assertEqual(F.EXIT['dev-partial'], DV.DEV_PARTIAL_EXIT)
        self.assertEqual(len({v for k, v in F.EXIT.items() if k == 'dev-partial'}), 1)


class Gesture(unittest.TestCase):
    def refused(self, fingers):
        with self.assertRaises(F.Fail) as caught:
            F._check_fingers(fingers)
        self.assertEqual(caught.exception.kind, 'usage')
        self.assertIn('[t_ms, x, y]', caught.exception.message)

    def test_wrong_shapes_are_usage_errors_that_show_the_shape(self):
        for bad in ([[[1.0]]], [[{'x': 100, 'y': 300, 't': 0}, {'x': 100, 'y': 200, 't': 300}]], [], None, [[]], [3], [[[0, 1, 'a']]]):
            self.refused(bad)

    def test_the_documented_shape_passes(self):
        F._check_fingers([[[0, 100, 300], [300, 100, 200]], [[0, 50, 300], [300, 60, 200]]])


class Bench(unittest.TestCase):
    def call(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = B.main(argv, ['frostline'], json_out=True)
        return rc, out.getvalue(), err.getvalue()

    def test_usage_errors_are_typed_json(self):
        for argv in (['--no-such-option-fl'], ['--as', 'no-such-choice-fl'], ['--reps', '99']):
            rc, out, _ = self.call(argv)
            row = json.loads(out)
            self.assertEqual((rc, row['ok'], row['error'], row['cmd']), (2, False, 'usage', 'bench'), argv)
            self.assertIn('frostline help bench', row['next'])

    def test_deadline_is_accepted(self):
        with mock.patch.object(B.Bench, 'run', return_value={'ok': True}):
            rc, out, _ = self.call(['--quick', '--deadline', '8'])
        self.assertEqual((rc, json.loads(out)), (0, {'ok': True}))

    def test_deadline_bounds_the_run(self):
        import time
        with mock.patch.object(B.Bench, 'run', side_effect=lambda *a, **k: time.sleep(5)):
            rc, out, _ = self.call(['--quick', '--deadline', '0.2'])
        row = json.loads(out)
        self.assertEqual((rc, row['error']), (5, 'timeout'))
        self.assertIn('0.2', row['message'])


class Stage(unittest.TestCase):
    def test_exit_status_125_is_documented(self):
        self.assertEqual(F.EXIT['stage'], 125)

    def test_staging_failures_have_the_right_class(self):
        self.assertEqual(FCL.stage_failure(FileNotFoundError(2, 'No such file or directory')), ('usage', 2))
        self.assertEqual(FCL.stage_failure(FCL.StageBusy('another app input is being staged')), ('busy', 4))
        self.assertEqual(FCL.stage_failure(OSError('boom')), ('stage', 125))

    def test_a_second_staged_call_at_once_is_busy(self):
        import fcntl
        root = Path(tempfile.mkdtemp(dir=_kit.name))
        holder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(holder, fcntl.LOCK_EX)
        try:
            with self.assertRaises(FCL.StageBusy):
                FCL.claim_app_input_slot(root)
        finally:
            os.close(holder)


class HelpOfHelp(unittest.TestCase):
    def run_cli(self, *args):
        env = dict(os.environ, FROSTLINE_HOME=_kit.name, FROSTLINE_STATE=_kit.name)
        return subprocess.run([sys.executable, '-B', str(TOOLS / 'frostline.py'), *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)

    def test_help_help_and_client_help_exit_zero(self):
        for args in (('help', '--help'), ('client', '--help'), ('help', '--deadline', '8')):
            p = self.run_cli(*args)
            self.assertEqual(p.returncode, 0, (args, p.stdout[-200:], p.stderr[-200:]))
            self.assertTrue(p.stdout.strip(), args)

    def test_an_unknown_topic_is_still_refused(self):
        p = self.run_cli('help', 'no-such-verb-fl')
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()
