"""lab 4 t96 (dogfood rule 4): the steps that replace bare {"wait": N} in the flows. `changed` with "wait" keeps comparing until
the screen changed (it used to compare once, so flows slept first); `alive` with "for" holds for S s and fails at once when the
app dies (it used to answer at once, so flows slept first). Fails before t96 (changed compared once; alive ignored "for")."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))
sys.argv = ['run.py']
import run as R   # noqa: E402


class ConditionWaits(unittest.TestCase):
    def test_changed_polls_until_the_screen_changed(self):
        pcts = iter([0.0, 0.5, 12.0])
        with tempfile.TemporaryDirectory() as td, patch.object(R, 'fl', lambda *a, **k: {'ok': True}), \
                patch.object(R, 'diff_pct', lambda *a, **k: next(pcts)), patch.object(R.time, 'sleep', lambda s: None):
            r = R._run_step('d1', {'changed': 'grid', 'min_pct': 5, 'wait': 10}, Path(td), 60)
        self.assertTrue(r['ok'], r)
        self.assertEqual(r['diff_pct'], 12.0)

    def test_changed_without_wait_compares_once(self):
        calls = []
        with tempfile.TemporaryDirectory() as td, patch.object(R, 'fl', lambda *a, **k: {'ok': True}), \
                patch.object(R, 'diff_pct', lambda *a, **k: calls.append(1) or 0.0):
            r = R._run_step('d1', {'changed': 'grid', 'min_pct': 5}, Path(td), 60)
        self.assertFalse(r['ok'])
        self.assertEqual(len(calls), 1)

    def test_alive_for_holds_and_fails_at_once_on_death(self):
        clock = [1000.0]
        with patch.object(R.time, 'time', lambda: clock[0]), patch.object(R.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            with patch.object(R, 'tree', lambda *a, **k: {'ok': True, 'nodes': []}):
                r = R._run_step('d1', {'alive': True, 'for': 3}, Path('.'), 60)
            self.assertTrue(r['ok'], r)
            self.assertGreaterEqual(clock[0], 1003.0)   # it held the whole window
            seen = iter([{'ok': True}, {'ok': False, 'error': 'gone'}])
            t0 = clock[0]
            with patch.object(R, 'tree', lambda *a, **k: next(seen)):
                r = R._run_step('d1', {'alive': True, 'for': 30}, Path('.'), 60)
            self.assertFalse(r['ok'])
            self.assertEqual(r['error'], 'app is not running')
            self.assertLess(clock[0] - t0, 3)   # not the whole 30 s


if __name__ == '__main__':
    unittest.main()
