"""Runs lab 3's per-runtime pin tests that live beside the modules (runtime/ui-runtime-inputs/test_additions_pins.py from
#1220, test_base_layer_builds.py from #1232) in this suite, since pr_check collects only tests/ folders. Both now read
the pins from the runtime descriptors."""
import importlib.util
import unittest
from pathlib import Path

INPUTS = Path(__file__).resolve().parents[4] / 'runtime/ui-runtime-inputs'
FILES = ('test_additions_pins.py', 'test_base_layer_builds.py')


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    for name in FILES:
        spec = importlib.util.spec_from_file_location('inputs_' + name[:-3], INPUTS / name)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        suite.addTests(loader.loadTestsFromModule(m))
    return suite


if __name__ == '__main__':
    unittest.main()
