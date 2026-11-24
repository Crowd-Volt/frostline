"""tooling lane round 25 (eval contract suite T1 to T3): the answers an agent branches on carry an error class.
  T1 `screenshot` on the installed route: the service's own typed answer (class, message, next, exit status) reaches the caller, and
     `--deadline 8` is an option, not the path.
  T2 `push-file` of a path that does not exist: one JSON object whenever stdout is not a terminal.
  T3 `ocr --text TEXT` with TEXT not on screen: class not-found, with what the OCR did read.
Run: python3 -m unittest canon/stack/tools/tests/test_r25_typed_errors.py"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_client as FCL  # noqa: E402

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
sys.dont_write_bytecode = True
_argv, sys.argv = sys.argv, ['frostline.py']
_spec = importlib.util.spec_from_file_location('frostline_r25', TOOLS / 'frostline_core.py')
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)
sys.argv = _argv


def run_client(args):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, 'argv', ['frostline'] + args), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        os.environ.pop('FROSTLINE_DEVICE', None)
        try:
            FCL.main()
            code = 0
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


class Screenshot(unittest.TestCase):
    def test_a_deadline_is_an_option_not_the_path(self):
        self.assertEqual(FCL.screenshot_args(['--deadline', '8']), (None, ['--deadline', '8']))
        self.assertEqual(FCL.screenshot_args(['x.png', '--timeout', '8']), ('x.png', ['--timeout', '8']))
        self.assertEqual(FCL.screenshot_args(['--deadline=8']), (None, ['--deadline=8']))

    def completed(self, rc, out=b'', err=b''):
        return mock.Mock(returncode=rc, stdout=out, stderr=err)

    def test_the_services_typed_answer_is_kept(self):
        answer = {'ok': False, 'cmd': 'screenshot', 'error': 'no-session', 'message': 'no app is running', 'next': 'frostline up APP'}
        with mock.patch.object(FCL.subprocess, 'run', return_value=self.completed(3, json.dumps(answer).encode())):
            path, err = FCL.fetch_png(False, '/nonexistent/x.png')
        self.assertIsNone(path)
        self.assertEqual((err['error'], err['next'], err['exit']), ('no-session', 'frostline up APP', 3))

    def test_a_service_that_printed_no_json_is_tool_failed(self):
        with mock.patch.object(FCL.subprocess, 'run', return_value=self.completed(1, b'', b'boom\n')):
            path, err = FCL.fetch_png(False, '/nonexistent/x.png')
        self.assertEqual((err['error'], err['message'], err['exit']), ('tool-failed', 'boom', 1))

    def test_the_cli_prints_the_class_and_exits_with_the_services_status(self):
        for rc, cls in ((3, 'no-session'), (2, 'usage')):
            err = {'ok': False, 'error': cls, 'message': 'm', 'next': 'frostline help screenshot', 'exit': rc}
            with mock.patch.object(FCL, 'fetch_png', return_value=(None, err)):
                code, out, _ = run_client(['screenshot', '--json'])
            row = json.loads(out.strip().splitlines()[-1])
            self.assertEqual((code, row['ok'], row['error'], row['next'], row['cmd']), (rc, False, cls, 'frostline help screenshot', 'screenshot'))
            self.assertIsNone(row['path'])

    def test_directory_destination_fails_before_the_client_requests_a_frame(self) -> None:
        with tempfile.TemporaryDirectory() as dest, mock.patch.object(FCL, 'fetch_png') as capture:
            code, out, _ = run_client(['screenshot', dest, '--json'])
        capture.assert_not_called()
        result = json.loads(out)
        self.assertEqual((code, result['error']), (2, 'usage'))
        self.assertIn('directory', result['message'])
        self.assertIn('screenshot PATH', result['next'])

    def test_directory_destination_fails_before_the_direct_cli_opens_a_session(self) -> None:
        with tempfile.TemporaryDirectory() as dest, mock.patch.object(F, 'live_session') as session:
            with self.assertRaises(F.Fail) as rejected:
                F.cmd_screenshot(argparse.Namespace(path=dest))
        self.assertEqual(rejected.exception.kind, 'usage')
        session.assert_not_called()

    def test_success_is_unchanged(self):
        with mock.patch.object(FCL, 'fetch_png', return_value=('/tmp/x.png', None)):
            code, out, _ = run_client(['screenshot', '/tmp/x.png', '--json'])
        self.assertEqual((code, json.loads(out)['path'], json.loads(out)['ok']), (0, '/tmp/x.png', True))


class PushFile(unittest.TestCase):
    def test_a_missing_source_is_json_when_stdout_is_not_a_terminal(self):
        flags = {'json': False, 'quiet': False, 'verbose': False}
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {'FROSTLINE_OUTPUT': ''}):
            rc = FCL.stream_sources(['push-file', 'MyApp', '-'], ['/no/such/seed.json'], flags, False)
        row = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual(rc, 2)
        self.assertEqual((row['ok'], row['cmd'], row['error']), (False, 'push-file', 'usage'))
        self.assertIn('/no/such/seed.json', row['message'])
        self.assertIn('machine frostline runs on', row['next'])


class OcrText(unittest.TestCase):
    def test_text_not_on_screen_is_not_found(self):
        lines = [{'text': 'Settings', 'conf': 0.9, 'box': [0, 0, 1, 1], 'words': []}]
        args = mock.Mock(text='General', contains=False)
        with mock.patch.object(F, 'live_session', return_value={'state': 'ready'}), \
                mock.patch.object(F, 'ocr_frame', return_value={'ms': 12, 'engine': 'fetched', 'lines': lines}), \
                mock.patch('frostline_ocr.find', return_value=[]):
            with self.assertRaises(F.Fail) as caught:
                F.cmd_ocr(args)
        f = caught.exception
        self.assertEqual(f.kind, 'not-found')
        self.assertIn("'General'", f.message)
        self.assertEqual(f.extra['visible'], ['Settings'])
        self.assertEqual(f.extra['matches'], [])
        self.assertIn('ui-tree', f.extra['next'])

    def test_a_match_is_still_ok(self):
        found = [{'text': 'General', 'c': [1, 2]}]
        args = mock.Mock(text='General', contains=False)
        with mock.patch.object(F, 'live_session', return_value={'state': 'ready'}), \
                mock.patch.object(F, 'ocr_frame', return_value={'ms': 12, 'engine': 'fetched', 'lines': []}), \
                mock.patch('frostline_ocr.find', return_value=found):
            out = F.cmd_ocr(args)
        self.assertTrue(out['ok'])
        self.assertEqual(out['matches'], found)


if __name__ == '__main__':
    unittest.main()
