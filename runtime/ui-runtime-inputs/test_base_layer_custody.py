"""lab 3 v151: the base-layer custody background check (base_layer_cache._background_check). Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_base_layer_custody.py'.

A check that could not complete (here: the real fingerprint() whose walker process is SIGKILLed mid-scan, as when its launch
is stopped) must leave custody in place and never revoke; only a completed scan with a different fingerprint revokes.
"""
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('base_layer_cache', Path(__file__).with_name('base_layer_cache.py'))
blc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(blc)


def killed_run(argv, **kwargs):
    """stands in for subprocess.run inside fingerprint(): a real child process that is SIGKILLed mid-way through its 'scan'"""
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    threading.Timer(0.2, lambda: os.kill(child.pid, signal.SIGKILL)).start()
    out, err = child.communicate(timeout=20)
    return subprocess.CompletedProcess(argv, child.returncode, out, err)


class CustodyCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.layer = root / 'layer'
        (self.layer / 'RuntimeRoot').mkdir(parents=True)
        self.path = root / 'base-custody-test-v2.marshal'
        self.record = {'receipt': 'r', 'modules': ('a', 'b'), 'fingerprint': 'f' * 64, 'entries': 10, 'key': 'k',
                       'established': time.time() - 100, 'identities': [('x', 1, 2, 3, 4, 5, 6)]}
        blc._store(self.path, self.record)
        self.revoked = []
        env = mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0', 'FROSTLINE_CUSTODY_RETRY_S': '0'})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, fingerprint_fn, record=None):
        status = blc._background_check(self.layer, record or self.record, self.path, self.revoked.append, fingerprint_fn=fingerprint_fn)
        deadline = time.monotonic() + 30
        while not status.get('done') and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(status.get('done'), status)
        return status

    def real_walk_killed(self):
        with mock.patch.object(blc.subprocess, 'run', killed_run):
            return blc.fingerprint(self.layer, processes=2, nice=19)

    def test_scan_killed_midway_keeps_custody(self):
        with self.assertRaises(AssertionError):   # the real fingerprint() fails exactly as on the lab 3 record
            self.real_walk_killed()
        status = self.check(self.real_walk_killed)
        self.assertEqual(status['state'], 'inconclusive')
        self.assertEqual(status['attempt'], blc.CUSTODY_RETRIES)
        self.assertEqual(self.revoked, [])
        self.assertFalse(self.path.with_suffix('.revoked').exists())
        kept = blc._load(self.path)
        for field in ('fingerprint', 'established', 'identities', 'receipt', 'modules', 'key'):
            self.assertEqual(kept[field], self.record[field], field)
        self.assertEqual(kept.get('inconclusive'), 1)

    def test_inconclusive_launches_in_a_row_drop_custody_without_revoke(self):
        for n in range(1, blc.CUSTODY_INCONCLUSIVE_MAX):
            self.check(self.real_walk_killed)
            self.assertEqual(blc._load(self.path).get('inconclusive'), n)
        status = self.check(self.real_walk_killed)
        self.assertEqual(status['record'], 'dropped')
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.with_suffix('.revoked').exists())
        self.assertEqual(self.revoked, [])

    def test_retry_that_completes_confirms(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                return self.real_walk_killed()
            return self.record['fingerprint'], 10
        status = self.check(flaky)
        self.assertEqual(status['state'], 'confirmed')
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.revoked, [])
        self.assertTrue(self.path.exists())

    def test_completed_scan_with_difference_revokes(self):
        status = self.check(lambda: ('0' * 64, 10))
        self.assertEqual(status['state'], 'revoked')
        self.assertFalse(self.path.exists())
        self.assertTrue(self.path.with_suffix('.revoked').exists())
        self.assertEqual(self.revoked, ['base layer fingerprint differs from its custody record'])

    def test_completed_match_confirms_and_clears_count(self):
        blc._store(self.path, dict(self.record, inconclusive=2))
        status = self.check(lambda: (self.record['fingerprint'], 10), record=dict(self.record, inconclusive=2))
        self.assertEqual(status['state'], 'confirmed')
        kept = blc._load(self.path)
        self.assertNotIn('inconclusive', kept)
        self.assertGreater(kept['established'], self.record['established'])


if __name__ == '__main__':
    unittest.main()
