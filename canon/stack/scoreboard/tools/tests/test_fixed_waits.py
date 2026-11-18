"""tooling lane r3 (dogfood rule 4: no fixed sleeps in what we ship): a flow step that is only {"wait": N} is a fixed sleep.
The flows had 110 of them when this was written; each needs a run of its app to replace, so they are counted per flow in
scoreboard/fixed-waits.json and the count may only go down. A new flow, or a new step, waits on a condition instead:
a label ({"expect": "Done", "wait": 20}), until / until_gone, or {"wait_stable": 600}."""
import json
import unittest
from pathlib import Path

SB = Path(__file__).resolve().parents[2]
FLOWS = SB / 'flows'
BASE = json.loads((SB / 'fixed-waits.json').read_text())['flows']
META = {'wait', 'note', 'optional', 'why'}


def bare_waits(x):
    n = 0
    if isinstance(x, dict):
        if 'wait' in x and not set(x) - META:
            n += 1
        n += sum(bare_waits(v) for v in x.values())
    elif isinstance(x, list):
        n += sum(bare_waits(v) for v in x)
    return n


class FixedWaits(unittest.TestCase):
    def test_no_flow_gains_a_fixed_wait(self):
        over = {}
        for f in sorted(FLOWS.glob('*.json')):
            n = bare_waits(json.loads(f.read_text()))
            if n > BASE.get(f.name, 0):
                over[f.name] = '%d fixed waits, %d allowed' % (n, BASE.get(f.name, 0))
        self.assertEqual(over, {}, 'a step that is only {"wait": N} is a fixed sleep: wait on a condition '
                                   '({"expect": LABEL, "wait": N}, until, until_gone, wait_stable)')

    def test_the_list_only_names_flows_that_exist(self):
        self.assertEqual([n for n in BASE if not (FLOWS / n).is_file()], [])

    def test_counting(self):
        self.assertEqual(bare_waits([{'wait': 2}, {'wait': 2, 'note': 'x'}, {'tap_label': 'A', 'wait': 5}, {'wait_stable': 600}]), 2)


if __name__ == '__main__':
    unittest.main()
