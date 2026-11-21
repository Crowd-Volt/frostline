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

    def test_fresh_custody_defers_walk_and_catches_deep_change_past_cooldown(self):
        root = Path(self.tmp.name)
        deep = self.layer / 'RuntimeRoot' / 'a' / 'b' / 'c' / 'd'
        deep.mkdir(parents=True)
        deep_file = deep / 'payload.bin'
        deep_file.write_bytes(b'original')
        (self.layer / 'receipt.json').write_text('{"ok":true}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        cache_dir, verdict_dir = root / 'cache', root / 'verdicts'
        cache_dir.mkdir(mode=0o700); verdict_dir.mkdir(mode=0o700)
        mod_path = root / 'base_layer.py'
        mod_path.write_text('# synthetic\n')
        digest = 'r' * 64
        key = 'k' * 64
        orig_fp, orig_n = blc.fingerprint(self.layer, processes=1)
        blc._store(cache_dir / (key + '.verify'), {'receipt_sha256': digest, 'cache_version': blc.VERSION, 'entries_split': True})
        blc._store(cache_dir / (key + '.entries'), [])
        cpath = blc._custody_path(verdict_dir, digest)
        rec = {'receipt': digest, 'modules': (blc._sha(mod_path), blc._sha(blc.__file__)),
               'fingerprint': orig_fp, 'entries': orig_n, 'key': key,
               'established': time.time(), 'identities': blc._custody_identities(self.layer)}
        blc._store(cpath, rec)
        fake_verdicts = mock.MagicMock(MAX_AGE_S=7 * 86400, protected=lambda p, g: None)

        # (1) Within long cooldown: schedules deferred check with delay >= recheck_s - age_s (never runs immediately)
        with mock.patch.object(blc, '_verdicts_module', return_value=fake_verdicts), \
                mock.patch.object(blc, '_background_check', return_value={'state': 'deferred', 'delay_s': 3595.0}) as bg_mock:
            _, info = blc.custody_verify(None, mod_path, self.layer, digest, cache_dir, verdict_dir, [], revoke=self.revoked.append)
            self.assertEqual(info['cache'], 'custody')
            self.assertEqual(info['background']['state'], 'deferred')
            self.assertEqual(bg_mock.call_count, 1)
            self.assertGreater(bg_mock.call_args.kwargs['delay_override'], 3000.0)

        # (2) Tamper a file BELOW CUSTODY_DEPTH (directory identities stay equal!) and let a launch stay up past a short cooldown
        deep_file.write_bytes(b'TAMPERED-BYTES')
        self.assertEqual(rec['identities'], blc._custody_identities(self.layer))
        blc._store(cpath, dict(rec, established=time.time()))
        with mock.patch.object(blc, '_verdicts_module', return_value=fake_verdicts), \
                mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_RECHECK_S': '0.25', 'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0'}):
            _, info2 = blc.custody_verify(None, mod_path, self.layer, digest, cache_dir, verdict_dir, [], revoke=self.revoked.append)
            bg = info2['background']
            self.assertEqual(bg['state'], 'deferred')
            deadline = time.monotonic() + 15
            while not bg.get('done') and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertTrue(bg.get('done'), bg)
        self.assertEqual(bg['state'], 'revoked')
        self.assertEqual(self.revoked, ['base layer fingerprint differs from its custody record'])
        self.assertFalse(cpath.exists())
        self.assertTrue(cpath.with_suffix('.revoked').exists())

    def test_force_full_after_mismatch_bypasses_fast_seal_and_propagates_verify_failure(self):
        root = Path(self.tmp.name)
        deep = self.layer / 'RuntimeRoot' / 'a' / 'b' / 'c' / 'd'
        deep.mkdir(parents=True)
        for idx in range(40):
            (deep / ('f%02d.bin' % idx)).write_bytes(b'ok')
        (self.layer / 'receipt.json').write_text('{"ok":true}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        cache_dir, verdict_dir = root / 'cache', root / 'verdicts'
        cache_dir.mkdir(mode=0o700); verdict_dir.mkdir(mode=0o700)
        mod_path = root / 'base_layer.py'
        mod_path.write_text('# synthetic\n')
        digest = 'd' * 64

        fake_verdicts = mock.MagicMock(MAX_AGE_S=7 * 86400, protected=lambda p, g: None)
        calls = []

        class FakeModule:
            def __init__(self, fail=False):
                self.fail = fail

            def verify(self, d, r):
                calls.append(self.fail)
                if self.fail:
                    raise RuntimeError('tampered layer rejected')
                (_, n), _ = blc.fingerprint_lines(d)
                return {'receipt_sha256': r, 'stat_digest': 's', 'entries': ['e'] * (n - 1)}

        with mock.patch.object(blc, '_verdicts_module', return_value=fake_verdicts):
            # Initial clean verify + fast seal + custody
            _, info1 = blc.custody_verify(FakeModule(False), mod_path, self.layer, digest, cache_dir, verdict_dir, [])
            self.assertEqual(info1['custody'], 'recorded')
            old_key = info1['key']
            # Mutate a deep file in-place (size changes, directory mtime/identities unchanged)
            (deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')
            cpath = blc._custody_path(verdict_dir, digest)
            cpath.unlink()
            # force_full=True MUST bypass fast seal/slice, call FakeModule.verify, propagate error, and NOT write custody
            with self.assertRaisesRegex(RuntimeError, 'tampered layer rejected'):
                blc.custody_verify(FakeModule(True), mod_path, self.layer, digest, cache_dir, verdict_dir, [], force_full=True)
            self.assertEqual(calls, [False, True])
            self.assertFalse(cpath.exists())
            self.assertTrue(any(p.name.endswith('.bad') for p in cache_dir.iterdir()))
            self.assertNotEqual(old_key, '')

    def test_custody_sync_max_age_refuses_fast_path_independent_of_launch_length(self):
        root = Path(self.tmp.name)
        deep = self.layer / 'RuntimeRoot' / 'a' / 'b' / 'c' / 'd'
        deep.mkdir(parents=True)
        deep_file = deep / 'payload.bin'
        deep_file.write_bytes(b'original')
        (self.layer / 'receipt.json').write_text('{"ok":true}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        cache_dir, verdict_dir = root / 'cache', root / 'verdicts'
        cache_dir.mkdir(mode=0o700); verdict_dir.mkdir(mode=0o700)
        mod_path = root / 'base_layer.py'
        mod_path.write_text('# synthetic\n')
        digest = 'e' * 64
        self.assertEqual(blc.CUSTODY_SYNC_MAX_AGE_S, 6 * 3600.0)
        fake_verdicts = mock.MagicMock(MAX_AGE_S=7 * 86400, protected=lambda p, g: None)
        calls = []

        class FakeModule:
            def __init__(self, fail=False):
                self.fail = fail

            def verify(self, d, r):
                calls.append(self.fail)
                if self.fail:
                    raise RuntimeError('deep tamper rejected synchronously')
                (_, n), _ = blc.fingerprint_lines(d)
                return {'receipt_sha256': r, 'stat_digest': 's', 'entries': ['e'] * (n - 1)}

        with mock.patch.object(blc, '_verdicts_module', return_value=fake_verdicts):
            _, info1 = blc.custody_verify(FakeModule(False), mod_path, self.layer, digest, cache_dir, verdict_dir, [])
            self.assertEqual(info1['custody'], 'recorded')
            # Tamper deep file and age established past sync_max_age: fast path MUST be refused at launch start
            deep_file.write_bytes(b'TAMPERED-DEEP')
            cpath = blc._custody_path(verdict_dir, digest)
            rec = blc._load(cpath)
            blc._store(cpath, dict(rec, established=time.time() - 60))
            with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_SYNC_MAX_AGE_S': '10'}):
                with self.assertRaisesRegex(RuntimeError, 'deep tamper rejected synchronously'):
                    blc.custody_verify(FakeModule(True), mod_path, self.layer, digest, cache_dir, verdict_dir, [])
        self.assertEqual(calls, [False, True])

    def test_background_check_defaults_are_deferred_single_worker_niced_ioniced(self):
        self.assertGreaterEqual(blc.CUSTODY_CHECK_DELAY_S, 120.0)
        self.assertGreaterEqual(blc.CUSTODY_RECHECK_S, 3600.0)
        called = {}

        def fake_run(argv, **kwargs):
            called['argv'] = argv
            return subprocess.CompletedProcess(argv, 0, 'f' * 64 + ' 10\n', '')

        with mock.patch.object(blc.subprocess, 'run', fake_run):
            fp, n = blc.fingerprint(self.layer, processes=1, nice=19, ionice_idle=True)
        self.assertEqual((fp, n), ('f' * 64, 10))
        self.assertIn('nice', called['argv'])
        self.assertIn('19', called['argv'])
        self.assertIn('--processes', called['argv'])
        self.assertIn('1', called['argv'])
        if os.access('/usr/bin/ionice', os.X_OK):
            self.assertEqual(called['argv'][:3], ['/usr/bin/ionice', '-c', '3'])


if __name__ == '__main__':
    unittest.main()
