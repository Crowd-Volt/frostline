"""runtime/arm-workqueue/incremental_admission.py never landed on main (root ruling 12-07): no launcher may load it.

The launchers that used to load it at run time failed with FileNotFoundError from a checkout of main. The frozen
copies under canon/infra/ keep their own lab-only copy and are not checked here."""

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LAUNCHERS = ('runtime/demoapp-launch/run.py', 'runtime/arm-display/run.py', 'runtime/arm-ca-fixture/adapter.py',
             'runtime/arm-cpu-query/probe.py', 'runtime/arm-genuine-ca/run.py')


class NoIncrementalAdmission(unittest.TestCase):
    def test_no_launcher_loads_the_admission_module(self):
        present = [name for name in LAUNCHERS if (REPO / name).is_file()]
        if not present:
            self.skipTest('the public export omits the lab launchers')
        for name in present:
            with self.subTest(launcher=name):
                self.assertNotIn('incremental_admission', (REPO / name).read_text())

    def test_the_module_is_not_on_main(self):
        self.assertFalse((REPO / 'runtime/arm-workqueue/incremental_admission.py').exists())


if __name__ == '__main__':
    unittest.main()
