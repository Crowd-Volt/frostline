"""Every route's launch runs in the unit the session recorded: `down`, run.sh's stop and "is this pid the app's" go by it."""
import ast
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import unittest
from unittest.mock import patch

STACK = Path(__file__).resolve().parents[2]
LAB_LAUNCHER = STACK.parent / 'infra/fastloop-fix1-stage/launch-observed-app5-3.py'
UNIT = 'ios-linux-app-h85-I-20261203T061636Z-f1b97d'


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launch = load(STACK / 'runner/launch.py')


class LaunchUnit(unittest.TestCase):
    @unittest.skipUnless(LAB_LAUNCHER.is_file(), 'the frozen lab launcher is not in this tree')
    def test_the_lab_launcher_starts_the_recorded_unit(self):
        source = next(ast.literal_eval(n.value) for n in ast.parse(LAB_LAUNCHER.read_text()).body
                      if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'LAUNCHER')
        with patch.dict(os.environ, {'FROSTLINE_LAUNCH_UNIT': UNIT}):
            named = launch.lab_launcher_named(source)
        label = re.search(r'^ *label=(.+)$', named, re.M).group(1)
        self.assertEqual(named.count("unit='ios-linux-'+label"), 1)
        self.assertEqual('ios-linux-' + ast.literal_eval(label), UNIT)

    def test_the_lab_branch_applies_the_name(self):
        main = next(n for n in ast.parse((STACK / 'runner/launch.py').read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == 'main')
        called = {n.func.id for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertIn('lab_launcher_named', called)

    def test_a_bare_run_sh_names_the_unit_it_will_stop(self):
        text = (STACK / 'runner/run.sh').read_text()
        block = re.search(r'^if \[ -z "\$\{FROSTLINE_LAUNCH_UNIT:-\}" \]; then\n.*?^fi$', text, re.M | re.S)
        self.assertIsNotNone(block)
        self.assertLess(block.start(), text.index('"$STACK/runner/launch.py"'))
        script = block.group(0) + '\npython3 -c \'import os; print(os.environ["FROSTLINE_LAUNCH_UNIT"])\''
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_LAUNCH_UNIT'}
        for given in (None, UNIT):
            out = subprocess.run(['bash', '-c', script], capture_output=True, text=True, check=True,
                                 env={**env, 'STACK': str(STACK), **({'FROSTLINE_LAUNCH_UNIT': given} if given else {})})
            name = out.stdout.strip()
            self.assertRegex(name, r'\Aios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}\Z')
            if given:
                self.assertEqual(name, given)


if __name__ == '__main__':
    unittest.main()
