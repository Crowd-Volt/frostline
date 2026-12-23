"""review/pack.py: the names of a flow's states. No device."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_a_state_that_lost_its_picture_keeps_its_id(self) -> None:
        png = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + (1206).to_bytes(4, 'big') + (2622).to_bytes(4, 'big')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pack, 'ffmpeg', return_value=bytes(72)):
            cap, work = Path(tmp) / 'cap', Path(tmp) / 'work'
            (cap / 'flow').mkdir(parents=True)
            work.mkdir()
            (cap / 'flow.yaml').write_text('appId: a.b\n---\n- takeScreenshot: Home\n- tapOn: Go\n- takeScreenshot: home\n')
            steps = [{'n': n, 'cmd': cmd, 'arg': arg, 'status': 'passed'} for n, cmd, arg in ((1, 'takeScreenshot', 'Home'), (2, 'tapOn', 'Go'), (3, 'takeScreenshot', 'home'))]
            (cap / 'flow/report.json').write_text(json.dumps({'ok': True, 'steps': steps}))
            (cap / 'flow/home.png').write_bytes(png)                 # Home.png, the first state's, is not there
            run = pack.build(cap, work, {'app_name': 'A'})
        self.assertEqual([c['id'] for c in run['checkpoints']], ['home-3'])   # not `home`: that is the lost one's
        self.assertEqual([d['id'] for d in run['flow']['declared']], ['home', 'home-3'])
        self.assertEqual([m['checkpoint'] for m in run['missing'] if m['what'] == 'image'], ['home'])


if __name__ == '__main__':
    unittest.main()
