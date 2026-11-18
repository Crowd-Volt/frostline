"""lab 2 t140: launch.py forwards a caller's plain run-time switch to run.py for every switch the runner reads (derived from the
runner's source), not a hand list. Host-only; nothing is launched."""
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
RUNNER = HERE.parents[3] / 'runtime/demoapp-launch/run.py'   # the kit's stack/runner/run.py is a copy of it


class RunnerSwitches(unittest.TestCase):
    def test_glass_switches_are_forwarded(self):
        if not RUNNER.is_file():
            self.skipTest('runtime/demoapp-launch/run.py is outside this buildkit-only copy')
        names = launch.runner_switches(RUNNER)
        for k in ('FROSTLINE_GLASS_NATIVE', 'FROSTLINE_GLASS_DIAG_DIR', 'FROSTLINE_GLASS_LENS', 'FROSTLINE_GLASS_DIAG',
                  'FROSTLINE_HOST_HOME', 'FROSTLINE_UITEST_TARGET_JOB', 'DARLINGSERVER_NOFILE', 'FROSTLINE_PACING_GRID'):
            self.assertIn(k, names)

    def test_every_fl_switch_name_is_visible(self):
        if not RUNNER.is_file():
            self.skipTest('runtime/demoapp-launch/run.py is outside this buildkit-only copy')
        # a switch read through a name launch.py cannot see would be dropped on the installed route (the t139 glass case)
        unresolved = []
        names = launch.runner_switches(RUNNER, unresolved)
        self.assertEqual(unresolved, [], 'fl_switch calls with a name launch.py cannot read (run.py lines)')
        for k in ('DARLINGSERVER_STRICT', 'DARLING_EXPORT_STALE_RETIRE', 'FROSTLINE_DYLD_HEAL', 'FROSTLINE_UITEST_TERMINATE'):
            self.assertIn(k, names)

    def test_loader_variables_stay_out(self):
        with tempfile.TemporaryDirectory() as d:
            r = Path(d) / 'run.py'
            r.write_text("x = fl_switch('FROSTLINE_A', '1')\ny = env.get('FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES')\n"
                         "z = env.get('FROSTLINE_CHILD_ENV_FROSTLINE_B')\nfor k in ('DARLING_C', 'DARLING_D'):\n    v = fl_switch(k)\n"
                         "for k, w in (('FROSTLINE_E', 1),):\n    v = fl_switch(k)\nv = fl_switch(other)\n")
            unresolved = []
            self.assertEqual(launch.runner_switches(r, unresolved), {'FROSTLINE_A', 'FROSTLINE_B', 'DARLING_C', 'DARLING_D', 'FROSTLINE_E'})
            self.assertEqual(unresolved, [8])
            self.assertEqual(launch.runner_switches(Path(d) / 'missing.py'), set())

    def test_switch_values(self):
        ok = ('0', '1x', '/Volumes/SystemRoot/run/x/gd', '10,20,30,40,5', 'com.apple.A.Service')
        bad = ("a'b", 'a b', 'x\ny', 'x' * 201)
        self.assertTrue(all(re.fullmatch(launch.SWITCH_VALUE, v) for v in ok))
        self.assertFalse(any(re.fullmatch(launch.SWITCH_VALUE, v) for v in bad))


if __name__ == '__main__':
    unittest.main()
