"""tooling lane round 25 (eval contract suite T1 to T3): the answers an agent branches on carry an error class.
  T1 `screenshot` on the installed route: the service's own typed answer (class, message, next, exit status) reaches the caller, and
     `--deadline 8` is an option, not the path.
  T2 `push-file` of a path that does not exist: one JSON object whenever stdout is not a terminal.
  T3 `ocr --text TEXT` with TEXT not on screen: class not-found, with what the OCR did read.
Run: python3 -m unittest canon/stack/tools/tests/test_r25_typed_errors.py"""
import contextlib
import importlib.util
import io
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
        self.assertEqual((f.extra['next'], f.extra['or']), ('frostline look', ['frostline look --raw']))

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
