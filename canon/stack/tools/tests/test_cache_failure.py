"""Cache failure evidence and advice on CLI and MCP."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_wait import F, M


class CacheFailure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        patches = mock.patch.multiple(
            F, R=root, AGENT_ROOT=root, BG_RECORD=root / 'bgcache.json', BG_WANT=root / 'bgcache.want',
            BG_STARTING=root / 'bgcache.starting', BG_HOLDER=root / 'bgcache.holder', BG_LOCK=root / 'bgcache.lock',
            INSTALLED=True, DEVICE=None, read_session=lambda: None, session_files=lambda: [],
        )
        patches.start()
        self.addCleanup(patches.stop)

    def build(self, up, final_cache=None):
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        (runtime_run / 'dyld-cache-builder.log').write_text('builder started\n' + 'could not open kit inputs\n')

        def launch(argv, *args):
            if 'down' in argv:
                if final_cache is not None:
                    (runtime_run / 'result.json').write_text(json.dumps({'dyld_cache': final_cache}))
                return '', '', 0, None
            build_session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
            build_session.parent.mkdir(parents=True)
            build_session.write_text(json.dumps({'id': argv[argv.index('--name') + 1]}))
            return up

        with mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run), \
                mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None), \
                mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'}):
            return F.cmd_cache_build(argparse.Namespace(app='Settings.app', variant='', why='test'))

    def test_build_records_exit_output_and_native_reason_flushed_at_down(self):
        out = self.build(('{"ok":true}\n', 'up note\n', 0, None),
                         {'state': 'generation-failed', 'reason': 'kit inputs unreadable\npermission denied'})
        record = F._bg_record()
        self.assertFalse(out['ok'])
        self.assertEqual(record['state'], 'failed')
        self.assertEqual(record['exit_status'], F.EXIT['error'])
        self.assertEqual(record['result']['exit_status'], 0)
        self.assertEqual(record['result']['message'], 'kit inputs unreadable permission denied')
        self.assertEqual(record['result']['output_tail'],
                         {'stdout': ['{"ok":true}'], 'stderr': ['up note'],
                          'builder': ['builder started', 'could not open kit inputs']})

    def test_successful_uncached_launch_names_missing_runtime_tools(self):
        base = self.root / 'runtime'
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(base)}}))
        result = self.build(('{"ok":true}\n', '', 0, None))['shared_cache']['result']
        self.assertEqual(result['exit_status'], 0)
        self.assertIn(str(base) + '.tools', result['message'])
        self.assertEqual(result['next'], F.CACHE_TOOLS_REPAIR)
        self.assertEqual(F.cmd_status(argparse.Namespace())['shared_cache']['next'], F.CACHE_TOOLS_REPAIR)

    def test_exit_timeout_and_no_result_have_reasons(self):
        for exit_status, error, stderr, expected in (
            (124, 'launch command timed out after 1700 s', 'warming\n', 'timed out'),
            (7, None, 'cannot open runner\n', 'cannot open runner'),
            (0, None, '', 'did not record a shared cache admission'),
        ):
            with self.subTest(exit_status=exit_status):
                reason, tail = F._bg_cache_diagnostics({'ok': exit_status == 0}, {}, exit_status, error, '', stderr, None)
                self.assertIn(expected, reason)
                self.assertEqual(tail['stderr'], stderr.splitlines())

    def write_failure(self):
        F._bg_write({'state': 'failed', 'pid': 42, 'result': {'up_ok': True, 'dyld_cache': {}, 'message': 'builder inputs missing'}})

    def test_status_doctor_and_mcp_keep_failed_cache_reason(self):
        self.write_failure()
        status = F.cmd_status(argparse.Namespace())
        note = 'cache: failed (builder inputs missing), launches are uncached'
        self.assertEqual(status['shared_cache']['note'], note)
        self.assertFalse(status['shared_cache']['ready'])
        self.assertIn(note, '\n'.join(F.H.r_status(None, status, None)))
        with mock.patch('frostline_hostcheck.run', return_value={'ok': True, 'status': 'ok', 'checks': []}), \
                mock.patch.object(F, 'HUMAN', False):
            doctor = F.cmd_doctor(argparse.Namespace(run=None, host=True))
        self.assertEqual(doctor['checks'][0]['saw'], note)
        self.assertIn('frostline setup', doctor['checks'][0]['fix'])
        with mock.patch.object(M, 'cli', return_value=(0, json.dumps(status), '')):
            result = M.call_tool('status', {})
        self.assertEqual(json.loads(result['content'][0]['text'])['shared_cache']['note'], note)

    def wait(self, seconds):
        a = F.parser().parse_args(['wait', '--for', 'cache-ready', '--timeout', str(seconds)])
        return F.cmd_wait(a)

    def test_wait_fails_without_build_and_reports_failure_even_during_order_work(self):
        with self.assertRaises(F.Fail) as err:
            self.wait(60)
        self.assertEqual(err.exception.extra['why'], 'no-build')
        for holder in ({'kind': 'reorder', 'pid': 43}, {'kind': 'build', 'pid': 42}):
            self.write_failure()
            F.BG_HOLDER.write_text(json.dumps(holder))
            with mock.patch.object(F, '_bg_busy', return_value=True), self.assertRaises(F.Fail) as err:
                self.wait(60)
            self.assertEqual(err.exception.extra['why'], 'cache-failed')
            self.assertIn('builder inputs missing', err.exception.message)
            self.assertLess(err.exception.extra['waited_s'], 1)

    def test_queued_build_has_a_bounded_wait(self):
        self.write_failure()
        F.BG_WANT.write_text('{}')
        with self.assertRaises(F.Fail) as err:
            self.wait(0.01)
        self.assertEqual(err.exception.kind, 'timeout')
        self.assertIn('within 0.01 s', err.exception.message)

    def test_mcp_wait_preserves_cli_failure_and_user_budget(self):
        self.write_failure()

        def cli(argv, *, timeout):
            self.assertEqual(timeout, 2405)
            with self.assertRaises(F.Fail) as err:
                F.cmd_wait(F.parser().parse_args(argv))
            return 1, json.dumps(dict(err.exception.extra, ok=False, message=err.exception.message)), ''

        with mock.patch.object(M, 'cli', side_effect=cli):
            result = M.call_tool('wait', {'condition': 'cache-ready', 'timeout': 2400})
        self.assertTrue(result['isError'])
        self.assertIn('builder inputs missing', json.loads(result['content'][0]['text'])['message'])

    def test_launch_and_ui_test_advice_goes_to_stderr(self):
        self.write_failure()
        for xct, ui_test in [(False, False), (True, False), (True, True)]:
            with self.subTest(xct=xct, ui_test=ui_test), contextlib.redirect_stderr(io.StringIO()) as stderr:
                warning = F._cache_launch_warning('', xct=xct, ui_test=ui_test)
            self.assertEqual(stderr.getvalue().splitlines(), [warning])
            self.assertIn('launching uncached (builder inputs missing)', warning)
            self.assertIn('frostline wait --for cache-ready', warning)
            self.assertEqual('has not loaded accessibility' in warning, ui_test)
        F._bg_write({'state': 'done'})
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertIsNone(F._cache_launch_warning(''))
        self.assertEqual(stderr.getvalue(), '')
