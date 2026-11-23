"""text_cmd waits FROSTLINE_TEXT_CMD_TIMEOUT_S seconds for the app's answer (default 10): the tests that run with no device set it low.
A value that is not a finite number above 0 and at most an hour is the default with one line on stderr; it never stops the CLI from starting
(2026-11-22: a malformed value made `frostline --help` fail at import)."""
import inspect
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent

PROBE = ('import importlib.util, inspect, sys\n'
         "spec = importlib.util.spec_from_file_location('fl', %r); m = importlib.util.module_from_spec(spec)\n"
         "sys.argv = ['frostline']; spec.loader.exec_module(m)\n"
         "print('IMPORTED', file=sys.stderr, flush=True)\n"
         "print(repr(m.text_cmd_timeout()), repr(m.text_cmd_timeout()))\n"
         "print(inspect.signature(m.text_cmd).parameters['timeout'].default)\n" % str(HERE / 'frostline_core.py'))


def probe(env_value, code=PROBE, args=()):
    """-> (exit code, stdout lines, stderr text) of a fresh interpreter that imports frostline_core.py with the variable set (or not)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_')}
    if env_value is not None:
        env['FROSTLINE_TEXT_CMD_TIMEOUT_S'] = env_value
    with tempfile.TemporaryDirectory(prefix='fl-tct-') as state:
        env.update(FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=state)
        r = subprocess.run([sys.executable, '-c', code, *args], env=env, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout.split('\n'), r.stderr


class TextCmdTimeout(unittest.TestCase):
    def values(self, env_value):
        rc, out, err = probe(env_value)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out[1], 'None', 'text_cmd resolves its default when it is called, not when it is defined')
        a, b = out[0].split()
        self.assertEqual(a, b)
        return float(a), err

    def test_the_default_is_ten_seconds(self):
        self.assertEqual(self.values(None), (10.0, 'IMPORTED\n'))

    def test_the_variable_sets_it(self):
        self.assertEqual(self.values('2'), (2.0, 'IMPORTED\n'))
        self.assertEqual(self.values('0.5'), (0.5, 'IMPORTED\n'))
        self.assertEqual(self.values('3600'), (3600.0, 'IMPORTED\n'))

    def test_an_empty_value_is_the_default_without_a_word(self):
        self.assertEqual(self.values(''), (10.0, 'IMPORTED\n'))
        self.assertEqual(self.values('   '), (10.0, 'IMPORTED\n'))

    def test_a_bad_value_is_the_default_with_one_line_and_never_stops_the_import(self):
        for bad in ('-1', '-0.5', '0', 'abc', '2s', '1,5', 'nan', 'inf', '-inf', '1e999', '3601', '99999999999'):
            with self.subTest(value=bad):
                value, err = self.values(bad)
                self.assertEqual(value, 10.0)
                lines = err.strip().split('\n')
                self.assertEqual(lines[0], 'IMPORTED', 'nothing is said at import')
                warn = [l for l in lines if 'FROSTLINE_TEXT_CMD_TIMEOUT_S' in l]
                self.assertEqual(len(warn), 1, 'one line, though it is asked twice: %r' % err)
                self.assertIn(repr(bad), warn[0])
                self.assertIn('using 10', warn[0])

    def test_frostline_help_works_with_a_bad_value(self):
        for bad in ('abc', '-1', '1e999'):
            with self.subTest(value=bad):
                code = ("import sys, runpy; sys.argv = ['frostline', '--help']\n"
                        "runpy.run_path(%r, run_name='__main__')\n" % str(HERE / 'frostline_core.py'))
                rc, out, err = probe(bad, code)
                self.assertEqual(rc, 0, err[-400:])
                self.assertNotIn('Traceback', err)


if __name__ == '__main__':
    unittest.main()
