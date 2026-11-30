"""tooling lane round 25 (eval contract suite T5 to T9):
  T5 `dev --minutes 2440` is refused as usage before any stage runs; the class `dev-partial` is on the list with its own exit status (23).
  T6 a gesture of the wrong shape is a usage error that shows the shape, never `internal`.

  T8 `stage` has an exit status in `help --json` (125); a staging input that is not there is usage, two staged calls at once are busy.
  T9 `help --help` exits 0.
Run: python3 -m unittest canon/stack/tools/tests/test_r25_contract_rest.py"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
import frostline_client as FCL  # noqa: E402

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
_argv, sys.argv = sys.argv, ['frostline.py']
_spec = importlib.util.spec_from_file_location('frostline_r25rest', TOOLS / 'frostline_core.py')
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)
sys.argv = _argv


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

    def test_help_help_exits_zero(self):
        for args in (('help', '--help'), ('help', '--deadline', '8')):
            p = self.run_cli(*args)
            self.assertEqual(p.returncode, 0, (args, p.stdout[-200:], p.stderr[-200:]))
            self.assertTrue(p.stdout.strip(), args)

    def test_an_unknown_topic_is_still_refused(self):
        p = self.run_cli('help', 'no-such-verb-fl')
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()
