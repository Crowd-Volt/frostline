"""lab 4 L4-0170: `frostline logs --js` names levels, shows exception stacks and redacts tokens on read."""
from _scratch import scratch_dir
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-jslogs-'))
sys.argv = ['frostline']
import frostline as F   # noqa: E402


class JsLogs(unittest.TestCase):
    def test_exception_row_is_error_with_stack(self):
        row = {'t': 1.0, 'kind': 'js-exception', 'level': 3, 'name': 'Error', 'message': 'boundary probe',
               'stack': [{'methodName': 'Boom', 'file': 'http://127.0.0.1:8081/index.bundle?platform=ios', 'lineNumber': 12, 'column': 3}],
               'component_stack': '\n    in Boom\n    in Boundary'}
        out = F.js_log_line(row)
        self.assertEqual(out['level'], 'error')
        self.assertEqual(out['name'], 'Error')
        self.assertEqual(out['stack'], ['Boom (http://127.0.0.1:8081/index.bundle:12:3)'])
        self.assertIn('in Boundary', out['component_stack'])

    def test_levels_for_old_rows(self):
        self.assertEqual(F.js_log_line({'kind': 'rctlog', 'level': 2, 'message': 'w'})['level'], 'warn')
        self.assertEqual(F.js_log_line({'kind': 'soft-exception', 'message': 's'})['level'], 'error')
        self.assertEqual(F.js_log_line({'kind': 'js-error', 'fatal': True, 'message': 'f'})['level'], 'fatal')
        self.assertEqual(F.js_log_line({'kind': 'http-failure', 'message': 'h'})['level'], 'warn')

    def test_tokens_redacted(self):
        jwt = '.'.join(['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'abcdefghijkl'])   # joined: no token-shaped text in the tree
        msg = 'GET failed Authorization: Bearer abcdef1234567890 token=hunter2hunter2 %s %s' % (jwt, 'A' * 48)
        out = F.js_redact(msg)
        for secret in ('abcdef1234567890', 'hunter2hunter2', jwt, 'A' * 48):
            self.assertNotIn(secret, out)
        self.assertIn('GET failed', out)
        self.assertEqual(F.js_redact('/Users/runner/Library/Application Support/x/manifest.json'),
                         '/Users/runner/Library/Application Support/x/manifest.json')


if __name__ == '__main__':
    unittest.main()
