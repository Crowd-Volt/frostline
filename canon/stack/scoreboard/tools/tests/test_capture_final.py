"""L4-0162: failed secret input must never invoke the screenshot command."""
import ast
from pathlib import Path
import unittest


def capture(calls):
    source = Path(__file__).resolve().parents[2] / 'run.py'
    fn = next(n for n in ast.parse(source.read_text()).body
              if isinstance(n, ast.FunctionDef) and n.name == 'capture_final_frame')
    ns = {'redact_png': lambda p: calls.append('placeholder'),
          'fl': lambda *a: calls.append('screenshot') or {'ok': True}}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
    return ns['capture_final_frame']


class CaptureFinalTest(unittest.TestCase):
    def test_no_capture_after_failed_secret_type_or_hosted_input(self):
        for step in ({'step': 'type', 'ok': True, 'arg': '<secret>'}, {'typed': True}):
            with self.subTest(step=step):
                calls = []
                row = {'core': 'fail', 'steps': [step]}
                capture(calls)(None, Path('/unused'), row)
                self.assertEqual(calls, ['placeholder'])
                self.assertTrue(row['last_png_redacted'])

    def test_success_and_failure_before_secret_keep_capture(self):
        for row in ({'core': 'pass', 'steps': [{'typed': True}]}, {'core': 'fail', 'steps': []}):
            with self.subTest(row=row):
                calls = []
                capture(calls)(None, Path('/unused'), row)
                self.assertEqual(calls, ['screenshot'])


if __name__ == '__main__':
    unittest.main()
