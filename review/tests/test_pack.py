"""review/pack.py: the names of a flow's states. No device."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pack   # noqa: E402


class StateNames(unittest.TestCase):
    def ids(self, *steps: tuple[str, object]) -> list[str]:
        taken: list[str] = []
        for name, n in steps:
            taken.append(pack.checkpoint_id(name, n, taken))
        return taken

    def test_a_name_used_twice_gets_its_step_number(self) -> None:
        self.assertEqual(self.ids(('Home', 2), ('shots/Log in.png', 4), ('Home', 9)), ['home', 'log-in-png', 'home-9'])

    def test_no_two_states_have_one_id(self) -> None:
        self.assertEqual(self.ids(('b', 1), ('b-3', 2), ('b', 3)), ['b', 'b-3', 'b-3-2'])   # the step number is another state's name
        self.assertEqual(self.ids(('b', 1), ('b-3', 2), ('b-3-2', 3), ('b', 3)), ['b', 'b-3', 'b-3-2', 'b-3-3'])
        long = 'x' * 60
        self.assertEqual(len(set(self.ids((long, 1), (long, 2), (long + 'y', 2)))), 3)


if __name__ == '__main__':
    unittest.main()
