"""lab 3 L3-0431: default app CPU reservation (offline; fakes the allowed CPUs)."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_config as FC  # noqa: E402

GATE = ('workloop-gate-handoff',)


def cpus(n, env=None, tokens=()):
    keep = {k: v for k, v in os.environ.items()
            if k not in ('FROSTLINE_CPUS', 'FROSTLINE_RESERVED_CPUS', 'FROSTLINE_RESERVE_ON_8')}
    keep.update(env or {})
    with patch.dict(os.environ, keep, clear=True), patch.object(FC, 'allowed_cpus', lambda: list(range(n))):
        return FC.app_cpus(tokens, GATE)


class ReserveTest(unittest.TestCase):
    def test_eight_cpus_reserve_two(self):
        self.assertEqual(cpus(8), '2,3,4,5,6,7')

    def test_kill_switch_restores_four(self):
        self.assertEqual(cpus(8, {'FROSTLINE_RESERVE_ON_8': '4'}), '4,5,6,7')

    def test_bad_or_out_of_range_value(self):
        self.assertEqual(cpus(8, {'FROSTLINE_RESERVE_ON_8': 'x'}), '2,3,4,5,6,7')
        self.assertEqual(cpus(8, {'FROSTLINE_RESERVE_ON_8': '9'}), '4,5,6,7')

    def test_sixteen_unchanged(self):
        self.assertEqual(cpus(16), ','.join(map(str, range(4, 16))))

    def test_small_boxes_unchanged(self):
        self.assertEqual(cpus(4), '1,2,3')
        self.assertEqual(cpus(1), '0')

    def test_overrides_win(self):
        self.assertEqual(cpus(8, {'FROSTLINE_RESERVED_CPUS': '0-3'}), '4,5,6,7')
        self.assertEqual(cpus(8, {'FROSTLINE_CPUS': '5-6'}), '5,6')
        self.assertEqual(cpus(8, tokens=('cpuall',)), '0,1,2,3,4,5,6,7')

    def test_cap_without_gate_core(self):
        with patch.dict(os.environ, {}, clear=False), patch.object(FC, 'allowed_cpus', lambda: list(range(8))):
            os.environ.pop('FROSTLINE_CPUS', None); os.environ.pop('FROSTLINE_RESERVED_CPUS', None)
            self.assertEqual(FC.app_cpus((), ()), '2,3,4,5')


if __name__ == '__main__':
    unittest.main()
