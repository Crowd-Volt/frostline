"""4.37.10 B2: #800 files a trust root under one device. The scoreboard's fixture CA must go to every device the run drives
(icecubes and mastodon core failed when `trust add-root` ran with no --device: the workers' apps did not trust GoToSocial)."""
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('sb_run_trust', STACK / 'scoreboard' / 'run.py')
SB = importlib.util.module_from_spec(spec)
sys.modules['sb_run_trust'] = SB
spec.loader.exec_module(SB)


class Proc:
    stdout = json.dumps({'ok': True, 'added': {'sha256': 'ab' * 32}})


class TrustDevices(unittest.TestCase):
    def run_cli(self, devices, single, args):
        calls = []
        with mock.patch.object(SB, 'TRUST_DEVICES', devices), mock.patch.dict(SB.CLI, {'path': 'fl', 'single': single}), \
                mock.patch.object(SB.subprocess, 'run', side_effect=lambda cmd, **k: calls.append(cmd) or Proc()):
            res = SB.trust_cli(args)
        return res, calls

    def test_add_root_goes_to_every_device(self):
        res, calls = self.run_cli(['d1', 'd2'], False, ['add-root', 'ca.pem'])
        self.assertTrue(res['ok'])
        self.assertEqual([c[:3] for c in calls], [['fl', '--device', 'd1'], ['fl', '--device', 'd2']])
        self.assertTrue(all(c[3:] == ['trust', 'add-root', 'ca.pem', '--json'] for c in calls))

    def test_single_cli_has_no_device_flag(self):
        _, calls = self.run_cli([None], True, ['remove-root', 'abcd'])
        self.assertEqual(calls, [['fl', 'trust', 'remove-root', 'abcd', '--json']])

    def test_list_is_one_call(self):
        _, calls = self.run_cli(['d1', 'd2'], False, ['list'])
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
