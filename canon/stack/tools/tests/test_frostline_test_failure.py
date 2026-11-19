"""The CLI and MCP expose the first assertion and its evidence from a completed XCTest run."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
_STATE = tempfile.TemporaryDirectory(prefix='fl-test-failure-')
os.environ.setdefault('FROSTLINE_STATE', _STATE.name)
sys.argv = ['frostline']
import frostline as F
import frostline_test as ft
from frostline_mcp import shape_result


class TestFailureResult(unittest.TestCase):
    def run_case(self, console, stop='suite', blocked=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xr = root / 'fixture.xctestrun'
            xr.touch()
            products = root / 'products'
            products.mkdir()
            (products / 'receipt.json').write_text(json.dumps(dict(bundle_id='sample', executable='Sample', app_name='Sample')))
            recipe = root / 'core.json'
            recipe.write_text('{}')
            runner = root / 'runner'
            runner.mkdir()
            (runner / 'stdout.log').write_text(console)
            args = F.parser().parse_args(['test', str(root), '--name', 'fixture', '--no-same-path', '--max-iterations', '1'])
            session = {'id': 'fixture', 'state': 'ready'}
            cfg = {'blueprint': 'ParityProbe', 'mode': 'ui', 'app_receipt_sha256': 'fixture'}
            with (
                    mock.patch.multiple(F, CANON=root, RECIPE=recipe, RUNS=root / 'runs', INSTALLED=False),
                    mock.patch.object(ft, 'prepare', return_value=(products, cfg)),
                    mock.patch.object(ft, 'configure', return_value={}),
                    mock.patch.object(ft, 'watch', return_value=stop),
                    mock.patch.object(F, '_test_device', return_value=None),
                    mock.patch.object(F, 'read_session', return_value=session),
                    mock.patch.object(F, 'supervisor_alive', return_value=True),
                    mock.patch.object(F, 'own_app_run', return_value=runner),
                    mock.patch.object(F.time, 'sleep'),
                    mock.patch.object(F, 'cmd_up'),
                    mock.patch.object(F, 'cmd_down'),
                    mock.patch.object(F, '_test_launch_blocked', return_value=blocked),
            ):
                if blocked:
                    with self.assertRaises(F.Fail) as exc:
                        F.cmd_test(args)
                    output = io.StringIO()
                    F.emit(dict(exc.exception.extra, cmd='test', ok=False, error=exc.exception.kind,
                                message=exc.exception.message), stream=output)
                    result = json.loads(output.getvalue())
                    self.assertIn(blocked, result['message'])
                    self.assertTrue(Path(result['evidence']).is_file())
                    return result
                result = F.cmd_test(args)
            self.assertTrue(Path(result['summary']).is_file())
            if result.get('evidence'):
                self.assertTrue(Path(result['evidence']).is_file())
            return result

    def test_cancel_failure_reaches_cli_and_mcp(self):
        failure = 'Failed to determine hittability of "Cancel" Button: Activation point invalid and no suggested hit points based on element frame'
        result = self.run_case(
            "Test Case '-[ParityProbe testSteps]' started.\n"
            '    t =     4.00s Tap "Cancel" Button\n'
            '    t =     4.01s     Find the "Cancel" Button\n'
            f'<unknown>:0: error: -[ParityProbe testSteps] : {failure}\n'
            '    t =     5.00s Tear Down\n'
            "Test Case '-[ParityProbe testSteps]' failed (5.000 seconds).\n"
            "Test Suite 'Selected tests' failed at 2026-11-19 08:00:00.\n")
        shaped = json.loads(shape_result('test', {}, json.dumps(result), 1))
        for record in (result, shaped):
            self.assertFalse(record['ok'])
            self.assertEqual(record['failed_test'], 'ParityProbe/testSteps')
            self.assertEqual(record['failed_step'], 'Tap "Cancel" Button')
            self.assertEqual(record['failure_text'], '<unknown>:0: ' + failure)
            self.assertIn(failure, record['message'])
            self.assertEqual(record['evidence'], record['summary'])
        stderr = io.StringIO()
        with mock.patch.multiple(F, HUMAN=True, OUTS=None), contextlib.redirect_stderr(stderr):
            F.emit(dict(result, cmd='test'))
        self.assertIn(failure, stderr.getvalue())
        self.assertIn(result['evidence'], stderr.getvalue())

    def test_no_case_reports_runner_stage_and_log(self):
        result = self.run_case('', stop='stall')
        self.assertFalse(result['ok'])
        self.assertEqual(result['failed_step'], 'test runner')
        self.assertIn('stall', result['failure_text'])
        self.assertIn('stall', result['message'])
        self.assertTrue(result['evidence'].endswith('/test.log'))


    def test_pass_does_not_emit_failure_fields(self):
        result = self.run_case(
            "Test Case '-[ParityProbe testSteps]' started.\n"
            "Test Case '-[ParityProbe testSteps]' passed (0.100 seconds).\n")
        self.assertTrue(result['ok'])
        self.assertNotIn('failed_step', result)

    def test_blocked_launch_points_to_its_log(self):
        result = self.run_case('', blocked='controller exited with status 2')
        self.assertEqual(result['failed_step'], 'test launch')
        self.assertEqual(result['failure_text'], 'controller exited with status 2')
        self.assertTrue(result['evidence'].endswith('/test.log'))


if __name__ == '__main__':
    unittest.main()
