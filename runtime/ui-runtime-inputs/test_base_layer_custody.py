"""lab 3 v151: the base-layer custody background check (base_layer_cache._background_check). Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_base_layer_custody.py'.

A check that could not complete (here: the real fingerprint() whose walker process is SIGKILLed mid-scan, as when its launch
is stopped) must leave custody in place and never revoke; only a completed scan with a different fingerprint revokes.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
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


class _Revokes:
    """a picklable revoke (run.py hands an IntegrityRevoke object over)"""
    calls = []

    def __call__(self, reason):
        _Revokes.calls.append(reason)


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
                mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_RECHECK_S': '3', 'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0'}):
            _, info2 = blc.custody_verify(None, mod_path, self.layer, digest, cache_dir, verdict_dir, [], revoke=self.revoked.append)
            bg = info2['background']
            # deferred to the end of the cooldown: the fresh record's branch says so in what only it writes. Its state is the
            # thread's from now on, which wakes at the end of the cooldown and may be running before this line is read
            self.assertIn('fresh_age_s', bg)
            self.assertGreater(bg['delay_s'], 0)
            deadline = time.monotonic() + 30
            while not bg.get('done') and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertTrue(bg.get('done'), bg)
        self.assertEqual(bg['state'], 'revoked')
        self.assertEqual(self.revoked, ['base layer fingerprint differs from its custody record'])
        self.assertFalse(cpath.exists())
        self.assertTrue(cpath.with_suffix('.revoked').exists())

    # ---- a walk's result is written only over the record it was about
    def test_a_confirmed_walk_does_not_write_back_a_record_another_process_dropped_or_replaced(self):
        for replacement in (None, dict(self.record, fingerprint='9' * 64, established=time.time())):
            blc._store(self.path, self.record)
            gate = threading.Event()

            def walk():
                assert gate.wait(30)
                return self.record['fingerprint'], self.record['entries']
            status = blc._background_check(self.layer, self.record, self.path, None, fingerprint_fn=walk, delay_override=0.0)
            if replacement is None:
                os.unlink(self.path)   # revoked or dropped by another process
            else:
                blc._store(self.path, replacement)   # renewed after a change, by another process
            gate.set()
            self.assertTrue(self.wait_for(lambda: status.get('done')))
            self.assertEqual(status['state'], 'confirmed')
            if replacement is None:
                self.assertFalse(self.path.exists())
            else:
                self.assertEqual(blc._load(self.path), replacement)

    def test_a_revoking_walk_unlinks_only_the_record_it_was_about(self):
        newer = dict(self.record, fingerprint='9' * 64, established=time.time())
        blc._store(self.path, newer)   # another process's newer record
        status = blc._background_check(self.layer, self.record, self.path, self.revoked.append, fingerprint_fn=lambda: ('0' * 64, 3), delay_override=0.0)
        self.assertTrue(self.wait_for(lambda: status.get('done')))
        self.assertEqual(status['state'], 'revoked')
        self.assertEqual(blc._load(self.path), newer)   # kept
        gone = blc._load(self.path.with_suffix('.revoked'))
        self.assertEqual((gone['expected'], gone['found']), (self.record['fingerprint'], '0' * 64))
        self.assertEqual(self.revoked, ['base layer fingerprint differs from its custody record'])   # the launch is still stopped

    def test_done_is_set_after_the_revoke_callbacks_have_run(self):
        seen, held = [], threading.Event()

        def walk():
            assert held.wait(30)   # the callback reads `status`: no verdict until the call below has returned it
            return '0' * 64, 3
        status = blc._background_check(self.layer, self.record, self.path, lambda reason: seen.append(dict(status)),
                                       fingerprint_fn=walk, delay_override=0.0)
        held.set()
        self.assertTrue(self.wait_for(lambda: status.get('done')))
        self.assertEqual([s.get('done') for s in seen], [None], status)   # while the callback ran, the walk was not yet `done`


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
            # FROSTLINE_CUSTODY_STALE=sync: the synchronous walk for every stale record (coldstart made the seal-based renewal the default)
            with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_SYNC_MAX_AGE_S': '10', 'FROSTLINE_CUSTODY_STALE': 'sync'}):
                with self.assertRaisesRegex(RuntimeError, 'deep tamper rejected synchronously'):
                    blc.custody_verify(FakeModule(True), mod_path, self.layer, digest, cache_dir, verdict_dir, [])
        self.assertEqual(calls, [False, True])

    # go-device-worker r3 (DESIGN 9.1a): a sleeping check is handed to a parking runner and re-armed when it comes back
    def wait_for(self, cond, timeout=10):
        deadline = time.monotonic() + timeout
        while not cond() and time.monotonic() < deadline:
            time.sleep(0.01)
        return cond()

    def park_mine(self):
        """hold every sleeping check of this process and return this test's own entries (release_sleepers is the caller's).
        A check an earlier test left may still walk, which refuses the park, or sleep, and is then handed over beside ours:
        both were read on loaded runners (12-03: '2 != 1', and a pickle of another test's revoke)"""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:   # not wait_for: it asks once more at the end, and a second park never returns
            entries = blc.park_sleepers({'base-layer-custody-check'})
            if entries is not None:
                mine = [e for e in entries if Path(e['custody_path']) == self.path]
                if mine:
                    return mine
                blc.release_sleepers()
            time.sleep(0.01)
        self.fail('this test\'s check was never parked')

    def test_a_held_sleeper_does_not_start_walking_and_its_entry_names_the_wake(self):
        walked = []
        t0 = time.monotonic()
        status = blc._background_check(self.layer, self.record, self.path, self.revoked.append,
                                       fingerprint_fn=lambda: walked.append(1) or (self.record['fingerprint'], 10), delay_override=0.4)
        entries = self.park_mine()
        try:
            self.assertEqual(len(entries), 1)
            self.assertAlmostEqual(entries[0]['wake_monotonic'], t0 + 0.4, delta=0.2)
            self.assertIs(entries[0]['status'], status)
            time.sleep(0.8)   # past its wake: held, it cannot start the walk (the runner execs away from here)
            self.assertEqual(walked, [])
        finally:
            blc.release_sleepers()
        self.assertTrue(self.wait_for(lambda: status.get('done')))   # a failed park: the check goes on as before
        self.assertEqual((walked, status['state']), ([1], 'confirmed'))

    def test_a_walking_check_keeps_the_runner(self):
        go = threading.Event()
        status = blc._background_check(self.layer, self.record, self.path, self.revoked.append,
                                       fingerprint_fn=lambda: go.wait(60) and (self.record['fingerprint'], 10), delay_override=0.01)
        self.addCleanup(go.set)
        self.assertTrue(self.wait_for(lambda: status.get('state') == 'running'))
        parked = blc.park_sleepers({'base-layer-custody-check'})
        if parked is not None:   # a park that should have been refused holds the lock: every later check would block on it for good
            blc.release_sleepers()
        self.assertIsNone(parked)
        self.assertTrue(blc._SLEEP_LOCK.acquire(timeout=1))   # refused without holding anything
        blc._SLEEP_LOCK.release()
        go.set()
        self.assertTrue(self.wait_for(lambda: status.get('done')))

    def test_rearmed_check_walks_with_the_same_status_and_revokes(self):
        import pickle
        status = blc._background_check(self.layer, self.record, self.path, _Revokes(), delay_override=30)
        entries = self.park_mine()
        try:
            handed = pickle.loads(pickle.dumps({'status': status, 'entries': entries}))   # the runner state file
        finally:
            blc.release_sleepers()
        self.assertIs(handed['entries'][0]['status'], handed['status'])
        handed['entries'][0]['wake_monotonic'] = time.monotonic() - 1   # due: the worker woke the runner
        _Revokes.calls.clear()
        with mock.patch.object(blc, 'fingerprint', lambda *a, **k: ('0' * 64, 3)):
            blc.rearm(handed['entries'])
            self.assertTrue(self.wait_for(lambda: handed['status'].get('done')))
        self.assertEqual(handed['status']['state'], 'revoked')
        self.assertEqual(handed['status']['rearmed'], 1)
        self.assertEqual(_Revokes.calls, ['base layer fingerprint differs from its custody record'])

    def test_rearmed_check_keeps_the_cooldown_test_after_its_sleep(self):
        walked = []
        rec = dict(self.record, established=time.time() - 0.5)   # refreshed by another launch: 1 s of cooldown left
        blc._store(self.path, rec)
        entry = {'directory': self.layer, 'record': rec, 'custody_path': str(self.path), 'revoke': self.revoked.append,
                 'recheck_s': 1.5, 'status': {'state': 'deferred'}, 'wake_monotonic': time.monotonic() - 5}
        real = blc.fingerprint

        def walk(*a, **k):   # only this test's layer counts: a check an earlier test left in this process walks its own
            if str(a[0] if a else k.get('directory')) != str(self.layer):
                return real(*a, **k)
            walked.append(1)
            return rec['fingerprint'], 10
        with mock.patch.object(blc, 'fingerprint', walk):
            blc.rearm([entry])
            later = lambda: any(e['status'] is entry['status'] and e['wake_monotonic'] > time.monotonic() + 0.3   # this check's
                                for e in list(blc.SLEEPING.values()))
            self.assertTrue(self.wait_for(later))   # slept 1 ms, read the record, sleeps out the cooldown
            self.assertEqual(walked, [])
            self.assertTrue(self.wait_for(lambda: entry['status'].get('done')))
        self.assertEqual((walked, entry['status']['state']), ([1], 'confirmed'))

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


class FullWalkAndCustodyAcrossBootsTests(unittest.TestCase):
    """coldstart: the first start after a boot paid a 135 s serial `find` (MEASURED lab-board1, 500 IOPS) because (1) the custody
    record named st_dev, which a reboot renumbers on a VM whose disks enumerate in another order, (2) the full path's lines came
    from a serial `find` although the same layer walks in 12.5 s with the fork pool, and (3) a custody miss forced base_layer.verify
    again although the fresh full fingerprint already named a stored verify record."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.layer = root / 'layer'
        self.deep = self.layer / 'RuntimeRoot' / 'a' / 'b' / 'c' / 'd'
        self.deep.mkdir(parents=True)
        for idx in range(40):
            (self.deep / ('f%02d.bin' % idx)).write_bytes(b'ok')
        (self.deep / 'link').symlink_to('f00.bin')
        (self.layer / 'receipt.json').write_text('{"ok":true}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        self.cache_dir, self.verdict_dir = root / 'cache', root / 'verdicts'
        self.cache_dir.mkdir(mode=0o700)
        self.verdict_dir.mkdir(mode=0o700)
        self.mod_path = root / 'base_layer.py'
        self.mod_path.write_text('# synthetic\n')
        self.digest = 'c' * 64
        self.calls = []
        unpaced = mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_STALE_PACE': 'off'})   # the tiny layer would be paced over minutes
        unpaced.start()
        self.addCleanup(unpaced.stop)
        verdicts = mock.MagicMock(MAX_AGE_S=7 * 86400, protected=lambda p, g: None)
        patch = mock.patch.object(blc, '_verdicts_module', return_value=verdicts)
        patch.start()
        self.addCleanup(patch.stop)
        spawn = mock.patch.object(blc, '_background', return_value=True)   # the real one is a detached process that sleeps 90 s
        self.background = spawn.start()
        self.addCleanup(spawn.stop)

    def module(self, fail=False):
        calls = self.calls

        class FakeModule:
            def verify(self, d, r):
                calls.append(fail)
                if fail:
                    raise RuntimeError('layer rejected')
                (_, n), _ = blc.fingerprint_lines(d)
                return {'receipt_sha256': r, 'stat_digest': 's', 'entries': ['e'] * (n - 1)}
        return FakeModule()

    def custody(self, **kwargs):
        return blc.custody_verify(self.module(kwargs.pop('fail', False)), self.mod_path, self.layer, self.digest, self.cache_dir,
                                  self.verdict_dir, [], **kwargs)


    # ---- one parallel walk: the fingerprint and the seal's lines
    def test_fingerprint_lines_is_the_walk_the_custody_and_background_checks_compute(self):
        (fp, n), lines = blc.fingerprint_lines(self.layer)
        self.assertEqual((fp, n), blc.fingerprint(self.layer))
        self.assertEqual(len(lines), n)
        self.assertEqual(len(set(lines)), n)
        self.assertEqual(sorted(lines)[0].split('\0')[0], '')   # RuntimeRoot itself
        self.assertTrue(all(isinstance(line, str) and not line.endswith('\n') for line in lines))

    def test_every_sealed_line_is_what_the_slice_check_reads_now(self):
        _, lines = blc.fingerprint_lines(self.layer)
        root = str(self.layer / 'RuntimeRoot')
        for line in lines:
            self.assertEqual(blc._line_now(root, line.split('\0', 1)[0]), line)

    def test_a_full_verify_seals_and_every_slice_then_passes(self):
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir)
        self.assertEqual((info['mode'], info['sealed']), ('full', True))
        for _ in range(blc.SLICES):
            k, checked, diff = blc._check_slice(self.layer, self.cache_dir, info['fast_key'])
            self.assertIsNone(diff)
        # and a second launch takes the fast path on the same seal
        _, again = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir)
        self.assertEqual((again['mode'], again['cache']), ('fast', 'hit'))
        self.assertEqual(again['fingerprint'], info['fingerprint'])
        self.background.assert_called_once_with(self.layer, self.cache_dir, info['fast_key'])   # the full walk is still owed

    def test_the_background_walk_agrees_with_the_seal_and_catches_a_change(self):
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir)
        fk = info['fast_key']
        blc._bgcheck(self.layer, self.cache_dir, fk, 0)
        import json
        done = json.loads((self.cache_dir / (fk + '.bg.json')).read_text())
        self.assertTrue(done['ok'], done)   # before: the seal held find's fingerprint and the walk another, so this never agreed
        self.assertEqual(done['fingerprint'], info['fingerprint'])
        self.assertTrue((self.cache_dir / (fk + '.seal')).is_file())
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')
        blc._bgcheck(self.layer, self.cache_dir, fk, 0)
        self.assertFalse(json.loads((self.cache_dir / (fk + '.bg.json')).read_text())['ok'])
        self.assertTrue((self.cache_dir / (fk + '.bad')).is_file())

    def test_a_reseal_of_the_same_layer_leaves_the_slices_alone(self):
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, skip_seal=True)
        slice0 = self.cache_dir / ('%s.slice-00' % info['fast_key'])
        before = slice0.stat()
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, skip_seal=True)
        self.assertTrue(info['sealed'])
        self.assertEqual((slice0.stat().st_ino, slice0.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    # ---- custody across a reboot that renumbers the device
    def renumber(self, offset):
        real_lstat, layer = os.lstat, str(self.layer)

        def lstat(p, *a, **k):
            st = real_lstat(p, *a, **k)
            if not str(p).startswith(layer):
                return st
            fields = list(st[:10])
            fields[2] += offset
            return os.stat_result(fields + [st.st_atime, st.st_mtime, st.st_ctime, st.st_atime_ns, st.st_mtime_ns, st.st_ctime_ns])
        return mock.patch.object(blc.os, 'lstat', lstat)

    def test_custody_survives_a_renumbered_device_when_the_file_system_is_the_same(self):
        stable = mock.patch.object(blc, '_device_token', lambda dev: 'fs-uuid-1')
        with stable:
            _, first = self.custody()
            self.assertEqual(first['custody'], 'recorded')
            with self.renumber(16):
                _, second = self.custody()
        self.assertEqual(second['cache'], 'custody', second)
        self.assertEqual(second['fingerprint'], first['fingerprint'])
        self.assertEqual(self.calls, [False])   # base_layer.verify ran once, at the first start

    def test_custody_is_refused_on_another_file_system_and_by_the_raw_device_number(self):
        with mock.patch.object(blc, '_device_token', lambda dev: 'fs-uuid-1'):
            self.custody()
        with mock.patch.object(blc, '_device_token', lambda dev: 'fs-uuid-2'):
            _, other = self.custody()
        self.assertEqual((other.get('cache'), other['mode']), ('hit', 'full'))   # a full walk, not custody
        # the behaviour before: the raw device number in the identity, and a renumbered device is a miss
        self.tearDown_state()
        raw = mock.patch.object(blc, '_device_token', lambda dev: dev)
        with raw:
            self.custody()
            with self.renumber(16):
                _, second = self.custody()
        self.assertNotEqual(second.get('cache'), 'custody')

    def tearDown_state(self):
        for d in (self.cache_dir, self.verdict_dir):
            for p in list(d.iterdir()):
                p.unlink()
        self.calls.clear()

    def test_the_record_holds_no_device_number(self):
        with mock.patch.object(blc, '_device_token', lambda dev: 'fs-uuid-1'):
            self.custody()
        record = blc._load(blc._custody_path(self.verdict_dir, self.digest))
        self.assertEqual({identity[2] for identity in record['identities']}, {'fs-uuid-1'})

    # ---- a miss does not run base_layer.verify again when the fresh fingerprint names a stored record
    def test_a_custody_miss_on_an_unchanged_layer_walks_in_full_and_does_not_verify_again(self):
        _, first = self.custody()
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        cpath.unlink()   # e.g. the record aged past the sync bound, or the kit was reinstalled with the same modules
        _, second = self.custody()
        self.assertEqual((second['mode'], second['cache'], second['custody']), ('full', 'hit', 'recorded'))
        self.assertEqual(second['fingerprint'], first['fingerprint'])
        self.assertEqual(self.calls, [False])
        self.assertEqual(blc._load(cpath)['fingerprint'], first['fingerprint'])
        self.assertEqual(second['custody_fingerprint_s'], 0.0)   # one walk, not two

    def test_a_forced_full_verify_runs_base_layer_verify_again(self):
        self.custody()
        blc._custody_path(self.verdict_dir, self.digest).unlink()
        self.custody(force_full=True)
        self.assertEqual(self.calls, [False, False])

    def test_the_reverify_switch_restores_base_layer_verify_on_every_miss(self):
        self.custody()
        blc._custody_path(self.verdict_dir, self.digest).unlink()
        with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_REVERIFY': '1'}):
            self.custody()
        self.assertEqual(self.calls, [False, False])

    def test_a_killed_runners_scratch_is_swept_and_a_fresh_one_is_not(self):
        old, fresh = self.cache_dir / '.blc-lines-old', self.cache_dir / '.blc-lines-fresh'
        for d in (old, fresh):
            d.mkdir()
            (d / 'lines').write_bytes(b'x')
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        blc.fingerprint_lines(self.layer, scratch=self.cache_dir)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual([p.name for p in self.cache_dir.iterdir() if p.name.startswith('.blc-lines-') and p != fresh], [])

    def test_a_changed_layer_is_a_miss_that_verifies_and_rejects(self):
        self.custody()
        blc._custody_path(self.verdict_dir, self.digest).unlink()
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')   # nothing a directory or the fast key shows
        with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
            self.custody(fail=True)
        self.assertEqual(self.calls, [False, True])
        self.assertFalse(blc._custody_path(self.verdict_dir, self.digest).exists())

    def test_a_stale_custody_record_walks_the_layer_in_full_before_admitting_it(self):
        self.custody()
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        blc._store(cpath, dict(blc._load(cpath), established=time.time() - 7 * 3600))
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')
        with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_STALE': 'sync'}):   # the default renews from the seal (tests below)
            with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
                self.custody(fail=True)

    # ---- a stale record (older than the 6 h synchronous bound) is renewed from the seal, with the walk after admission
    def age(self, seconds=7 * 3600):
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        blc._store(cpath, dict(blc._load(cpath), established=time.time() - seconds))
        return cpath

    def slice0(self):
        fk = blc.fast_key(self.layer)[0]
        return blc._load(self.cache_dir / ('%s.slice-00' % fk))

    def stale_launch(self, revoked=None, fail=False, stride=1, delay=0.0):
        env = {'FROSTLINE_CUSTODY_CHECK_DELAY_S': str(delay), 'FROSTLINE_CUSTODY_RETRY_S': '0'}
        with mock.patch.dict(os.environ, env), mock.patch.object(blc, 'STALE_CHECK_DELAY_S', delay), \
                mock.patch.object(blc, 'WALK_POLL_S', 0.05), \
                mock.patch.object(blc, 'STALE_WALK_PROCESSES', 2), mock.patch.object(blc, 'STALE_SLICE_STRIDE', stride):
            return self.custody(fail=fail, revoke=(revoked.append if hasattr(revoked, 'append') else revoked))

    def wait_done(self, info, seconds=30):
        deadline = time.monotonic() + seconds
        while not info['background'].get('done') and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(info['background'].get('done'), info['background'])

    def test_a_stale_record_is_renewed_from_the_seal_without_walking_before_the_launch(self):
        self.custody()
        cpath = self.age()
        walks = []
        real = blc.fingerprint
        main = threading.current_thread()

        def counting(*a, **k):
            # only this test's layer: a check an earlier test left in this process walks its own (12-07 flake: [False, False])
            if str(a[0] if a else k.get('directory')) == str(self.layer):
                walks.append(threading.current_thread() is main)
            return real(*a, **k)
        with mock.patch.object(blc, 'fingerprint', counting):
            rec, info = self.stale_launch()
            self.assertNotIn(True, walks)   # nothing walked on the launch's own thread before it was admitted
            self.assertEqual((info['cache'], info['custody_renewal'], info['mode']), ('custody', True, 'fast'))
            self.assertEqual(self.calls, [False])   # base_layer.verify did not run again
            self.assertGreater(info['custody_age_s'], 6 * 3600)
            self.wait_done(info)
        self.assertEqual(walks, [False])   # the one full walk ran in the background thread
        self.assertEqual(info['background']['state'], 'confirmed')
        record = blc._load(cpath)
        self.assertLess(time.time() - record['established'], 60)   # renewed by the completed walk
        self.assertNotIn('renewing', record)

    def test_a_stale_record_over_a_changed_deep_entry_is_admitted_and_then_revoked_by_the_walk(self):
        """what the renewal admits that the synchronous walk did not: a change the one slice does not see, caught by the walk"""
        self.custody()
        cpath = self.age()
        in_slice = {line.split('\0', 1)[0] for line in self.slice0()}
        victim = next(name for name in sorted(p.name for p in self.deep.iterdir() if p.name.startswith('f'))
                      if 'a/b/c/d/' + name not in in_slice)
        (self.deep / victim).write_bytes(b'TAMPERED-CONTENT')   # size and mtime change; no directory identity does
        revoked = []
        rec, info = self.stale_launch(revoked)
        self.assertEqual((info['cache'], info['custody_renewal']), ('custody', True))   # admitted
        self.wait_done(info)
        self.assertEqual(info['background']['state'], 'revoked')
        self.assertEqual(revoked, ['base layer fingerprint differs from its custody record'])
        self.assertFalse(cpath.exists())
        self.assertTrue(cpath.with_suffix('.revoked').exists())

    def test_a_stale_record_over_a_change_in_the_checked_slice_walks_before_the_launch(self):
        self.custody()
        self.age()
        files = [line.split('\0', 1)[0] for line in self.slice0() if line.split('\0')[1] == 'f']
        self.assertTrue(files, 'the layer of this test must put a file in slice 0')
        (self.layer / 'RuntimeRoot' / files[0]).write_bytes(b'TAMPERED-CONTENT')
        with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
            self.stale_launch(fail=True)
        self.assertEqual(self.calls, [False, True])

    def test_the_renewal_checks_an_eighth_of_the_slice_and_rotates_through_all_of_it(self):
        self.custody()
        self.age()
        fk = blc.fast_key(self.layer)[0]
        whole = len(self.slice0())
        _, info = self.stale_launch(stride=8)
        self.assertEqual(info['slice_entries'], len(range(0, whole, 8)))
        self.wait_done(info)
        # the stride offset follows the slice index, so successive launches sample different lines of different slices
        seen = set()
        for k in range(blc.SLICES):
            lines = blc._load(self.cache_dir / ('%s.slice-%02d' % (fk, k)))
            seen.update(lines[k % 8::8])
        self.assertGreater(len(seen), 0)
        self.assertEqual(blc._check_slice(self.layer, self.cache_dir, fk, 8)[2], None)

    def test_a_stale_record_over_a_new_directory_at_depth_three_walks_before_the_launch(self):
        self.custody()
        self.age()
        (self.layer / 'RuntimeRoot' / 'a' / 'b' / 'c' / 'new').mkdir()   # the fast key sees it, the custody identities do not
        with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
            self.stale_launch(fail=True)

    def test_the_stale_switch_restores_the_synchronous_walk(self):
        self.custody()
        self.age()
        in_slice = {line.split('\0', 1)[0] for line in self.slice0()}
        victim = next(p.name for p in sorted(self.deep.iterdir()) if p.name.startswith('f') and 'a/b/c/d/' + p.name not in in_slice)
        (self.deep / victim).write_bytes(b'TAMPERED-CONTENT')
        with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_STALE': 'sync'}):
            with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
                self.custody(fail=True)

    def test_a_stale_record_without_a_seal_or_past_seven_days_walks_before_the_launch(self):
        self.custody()
        self.age()
        for seal in self.cache_dir.glob('*.seal'):
            seal.unlink()
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')
        with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
            self.stale_launch(fail=True)
        self.tearDown_state()
        self.custody()
        self.age(8 * 86400)
        (self.deep / 'f18.bin').write_bytes(b'TAMPERED-CONTENT')
        with self.assertRaisesRegex(RuntimeError, 'layer rejected'):
            self.stale_launch(fail=True)

    def gated_walk(self):
        """patches blc.fingerprint so every walk of this test's layer waits on the returned event, and counts the walks that were
        started"""
        gate, started, real = threading.Event(), [], blc.fingerprint
        self.real_fingerprint = real

        def walk(*a, **k):
            if str(a[0]) != str(self.layer):
                return real(*a, **k)   # a background check an earlier test left retrying on its own layer: not this test's walk
            started.append(1)
            assert gate.wait(30)
            return real(*a, **k)
        patch = mock.patch.object(blc, 'fingerprint', walk)
        patch.start()
        self.addCleanup(patch.stop)
        return gate, started

    def held_delays(self) -> threading.Event:
        """gives blc a time module whose long sleeps (a check's delay, 10 s and over) end when the returned event is set, so a check
        is in its delay for exactly as long as the test needs. The real verify run between two launches walks the layer with a
        process pool, and a loaded check runner took longer than the 12 s delay (12-10: 'running' != 'scheduled')"""
        delays, real_sleep = threading.Event(), time.sleep

        def sleep(seconds: float) -> None:
            if seconds < 10:
                real_sleep(seconds)
                return
            assert delays.wait(60)   # bounds a hang only
        clock = types.SimpleNamespace(**{name: getattr(time, name) for name in dir(time) if not name.startswith('__')})
        clock.sleep = sleep
        patch = mock.patch.object(blc, 'time', clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(delays.set)
        return delays

    def tamper_outside_the_sample(self):
        in_slice = {line.split('\0', 1)[0] for line in self.slice0()}
        victim = next(p.name for p in sorted(self.deep.iterdir()) if p.name.startswith('f') and 'a/b/c/d/' + p.name not in in_slice)
        (self.deep / victim).write_bytes(b'TAMPERED-CONTENT')

    def test_launches_of_one_process_that_arrive_in_the_delay_share_the_check_and_are_all_stopped(self):
        self.custody()
        self.age()
        self.tamper_outside_the_sample()
        gate, started = self.gated_walk()
        first, second = [], []
        _, a = self.stale_launch(first, delay=1.0)
        _, b = self.stale_launch(second, delay=1.0)
        self.assertIs(a['background'], b['background'])   # the second launch joined the first one's check while it waited out its delay
        gate.set()
        self.wait_done(a)
        self.assertEqual(a['background']['state'], 'revoked')
        self.assertEqual(started, [1])
        self.assertEqual((first, second), (['base layer fingerprint differs from its custody record'],) * 2)   # each stopped, once

    def test_a_launch_that_arrives_while_the_walk_runs_waits_for_it_and_is_stopped_by_its_outcome(self):
        self.custody()
        self.age()
        self.tamper_outside_the_sample()
        gate, started = self.gated_walk()
        first, second = [], []
        _, a = self.stale_launch(first)
        self.assertTrue(self.until(lambda: started))   # the first walk is running (holding the lock)
        _, b = self.stale_launch(second)
        self.assertIsNot(a['background'], b['background'])   # not joined: a running walk may have a result in hand
        time.sleep(0.3)
        self.assertEqual(second, [])   # waiting, not walking
        gate.set()
        self.wait_done(a)
        self.wait_done(b)
        self.assertEqual(started, [1])   # one walk on the box
        self.assertEqual((first, second), (['base layer fingerprint differs from its custody record'],) * 2)

    def test_the_other_launch_confirms_when_the_walk_confirms_and_does_not_walk(self):
        self.custody()
        self.age()
        gate, started = self.gated_walk()
        _, a = self.stale_launch()
        self.assertTrue(self.until(lambda: started))
        _, b = self.stale_launch()
        gate.set()
        self.wait_done(a)
        self.wait_done(b)
        self.assertEqual((a['background']['state'], b['background']['state']), ('confirmed', 'confirmed'))
        self.assertEqual(started, [1])

    # ---- the due re-check of a fresh record: one walk per box, every launch keeps its own verdict (density-2x round 8)
    def due_launch(self, revoked=None):
        env = {'FROSTLINE_CUSTODY_RECHECK_S': '1', 'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0', 'FROSTLINE_CUSTODY_RETRY_S': '0'}
        with mock.patch.dict(os.environ, env), mock.patch.object(blc, 'WALK_POLL_S', 0.05):
            return self.custody(revoke=(revoked.append if hasattr(revoked, 'append') else revoked))

    def test_due_rechecks_of_two_launches_walk_once_and_both_confirm(self):
        self.custody()
        self.age(5)   # past twice the 1 s re-check interval: the re-check is overdue, far inside the stale bound
        gate, started = self.gated_walk()
        _, a = self.due_launch()
        self.assertTrue(self.until(lambda: started))   # the first launch's walk holds the lock
        _, b = self.due_launch()
        self.assertIsNot(a['background'], b['background'])
        time.sleep(0.3)
        self.assertEqual(started, [1])   # the second waits, it does not walk
        gate.set()
        self.wait_done(a)
        self.wait_done(b)
        self.assertEqual((a['background']['state'], b['background']['state']), ('confirmed', 'confirmed'))
        self.assertEqual(started, [1])

    def test_due_rechecks_of_two_launches_over_a_changed_layer_walk_once_and_both_are_stopped(self):
        self.custody()
        self.age(5)
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')   # below the depth the admission looks at
        gate, started = self.gated_walk()
        first, second = [], []
        _, a = self.due_launch(first)
        self.assertTrue(self.until(lambda: started))
        _, b = self.due_launch(second)
        gate.set()
        self.wait_done(a)
        self.wait_done(b)
        self.assertEqual(started, [1])
        self.assertEqual((first, second), (['base layer fingerprint differs from its custody record'],) * 2)   # each stopped, once

    def test_the_recheck_walk_keeps_its_retries_and_a_window_from_each_attempt(self):
        self.custody()
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        walk = blc._RecheckWalk(self.layer, cpath, blc._load(cpath))
        self.assertEqual(walk.attempts, blc.CUSTODY_RETRIES)
        walk.admitted = time.time() - 3 * blc.STALE_WINDOW_S   # the launch was admitted long ago
        with mock.patch.object(blc, 'fingerprint', return_value=('f' * 64, 1)):
            self.assertEqual(walk(), ('f' * 64, 1))   # not refused as past a window that ran from the admission
        walk.settled()

    def test_a_due_recheck_never_takes_a_stamp_from_before_its_attempt_as_its_confirmation(self):
        # REV-custody-one-walk 1 (MEASURED by the reviewer): a launch's copy of the record is older than a stamp another process
        # wrote before this check began; that stamp is the check this one repeats, so the layer is walked again and the change found
        self.custody()
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        record = dict(blc._load(cpath), established=time.time() - 3600)   # this launch's copy, read an hour ago
        blc._store(cpath, dict(record, established=time.time() - 60))     # an earlier confirmation, after that copy
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')
        walk = blc._RecheckWalk(self.layer, cpath, record)
        fp, _ = walk()
        walk.settled()
        self.assertFalse(walk.joined)
        self.assertNotEqual(fp, record['fingerprint'])   # walked, and found the change

    def test_a_check_that_joined_another_walk_writes_no_confirmation(self):
        # REV-custody-one-walk 2: only a walk stamps `established`; a waiter's stamp read as confirmation by the next launch
        self.custody()
        cpath = blc._custody_path(self.verdict_dir, self.digest)
        record = blc._load(cpath)

        class Joined:
            joined, attempts = True, 1

            def __call__(self):
                return record['fingerprint'], record['entries']
        with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_RETRY_S': '0'}):
            status = blc._background_check(self.layer, record, cpath, None, fingerprint_fn=Joined(), delay_override=0)
            self.assertTrue(self.until(lambda: status.get('done')))
        self.assertEqual(status['state'], 'confirmed')
        self.assertEqual(blc._load(cpath)['established'], record['established'])

    def test_a_read_only_due_recheck_walks_alone_without_the_lock(self):
        # REV-custody-one-walk 3: an overlay launch may not create the lock in the verdict directory; it walks as before
        self.custody()
        self.age(5)
        with mock.patch.object(blc, '_RecheckWalk', side_effect=AssertionError('a read-only launch took the walk lock')):
            env = {'FROSTLINE_CUSTODY_RECHECK_S': '1', 'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0', 'FROSTLINE_CUSTODY_RETRY_S': '0'}
            with mock.patch.dict(os.environ, env):
                _, info = self.custody(read_only=True)
        self.wait_done(info)
        self.assertEqual(info['background']['state'], 'confirmed')

    def test_a_launch_admitted_in_the_gap_after_the_walk_revoked_is_stopped_without_its_own_walk(self):
        """the walk has decided and unlinked the record, its callbacks are still running; a launch that read the record before that
        is admitted now. It must not walk (about 2 minutes on a changed layer) but be stopped by what the walk settled."""
        self.custody()
        cpath = self.age()
        self.tamper_outside_the_sample()
        early = blc._load(cpath)   # what the late launch read before the revoke unlinked the record
        gate, started = self.gated_walk()
        inside, release, late = threading.Event(), threading.Event(), []

        def slow_revoke(reason):
            inside.set()
            assert release.wait(30)
        _, a = self.stale_launch(slow_revoke)
        gate.set()
        self.assertTrue(inside.wait(30))   # the walk revoked: record unlinked, callbacks running, `done` not yet set
        self.assertFalse(cpath.exists())
        self.assertFalse(a['background'].get('done'))
        with mock.patch.object(blc, 'STALE_CHECK_DELAY_S', 0.0), mock.patch.object(blc, 'WALK_POLL_S', 0.05), \
                mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_CHECK_DELAY_S': '0'}):
            joined = blc._renew_stale(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, early, cpath, late.append, 7 * 3600, time.monotonic())
        self.assertIsNotNone(joined)
        self.assertTrue(self.until(lambda: late))
        self.assertEqual(late, ['base layer fingerprint differs from its custody record'])
        self.assertEqual(started, [1])   # it did not start a walk of its own
        release.set()
        self.wait_done(a)

    def test_a_launch_that_read_a_different_record_does_not_join_the_walk_of_another(self):
        self.custody()
        cpath = self.age()
        gate, started = self.gated_walk()
        delays = self.held_delays()   # the first check stays in its delay until the second launch is in: no race with the verify
        first = []
        _, a = self.stale_launch(first, delay=12.0)
        # the layer changed in a way the fast key does not show and was verified again: a new fingerprint, its own seal and record
        (self.deep / 'f17.bin').write_bytes(b'LEGITIMATELY-REPLACED')
        with mock.patch.object(blc, 'fingerprint', self.real_fingerprint):
            _, fresh = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, skip_seal=True)
        blc._store(cpath, dict(blc._load(cpath), fingerprint=fresh['fingerprint'], key=fresh['key'], established=time.time() - 7 * 3600))
        second = []
        _, b = self.stale_launch(second, delay=12.0)
        self.assertEqual(a['background']['state'], 'scheduled')   # the first is still in its delay: joining was possible
        self.assertIsNot(a['background'], b['background'])   # another record: its own check
        delays.set()
        gate.set()
        self.wait_done(a)
        self.wait_done(b)
        # the first walk found the layer changed and revoked ITS record; the other process's newer record stayed and was confirmed
        self.assertEqual((a['background']['state'], b['background']['state']), ('revoked', 'confirmed'))
        self.assertEqual(blc._load(cpath)['fingerprint'], fresh['fingerprint'])

    def test_the_walk_lock_is_close_on_exec(self):
        self.custody()
        self.age()
        seen = []
        real = blc.fingerprint

        def look(*a, **k):
            for fd in os.listdir('/proc/self/fd'):
                try:
                    target = os.readlink('/proc/self/fd/' + fd)
                except OSError:
                    continue
                if target.endswith('.walk.lock'):
                    with open('/proc/self/fdinfo/' + fd) as f:
                        flags = int([line for line in f if line.startswith('flags:')][0].split()[1], 8)
                    seen.append(flags & os.O_CLOEXEC)
            return real(*a, **k)
        with mock.patch.object(blc, 'fingerprint', look):
            _, info = self.stale_launch()
            self.wait_done(info)
        # every walk lock open while the walk ran, a walk of an earlier test that has not ended among them: how many is not
        # what this is about (2 and 3 were read on loaded runners, 12-03)
        self.assertEqual(set(seen), {os.O_CLOEXEC})

    def test_the_renewal_walk_is_handed_over_with_a_parked_runner_and_still_walks_under_the_lock(self):
        import pickle
        self.custody()
        cpath = self.age()
        with mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_CHECK_DELAY_S': '30'}), mock.patch.object(blc, 'STALE_CHECK_DELAY_S', 30.0):
            _, info = self.custody()
        self.assertTrue(self.until(lambda: blc.sleeping_idents()))
        self.assertTrue(self.until(lambda: any(Path(e['custody_path']) == cpath for e in list(blc.SLEEPING.values()))))
        parked = []

        def park():   # refused (None, nothing held) while any check in this process walks: an earlier test's may not have ended yet
            got = blc.park_sleepers({'base-layer-custody-check'})
            if got is not None:
                parked.extend(got)
            return got is not None
        self.assertTrue(self.until(park))
        try:
            # this launch's check only: checks other tests left sleeping in this process are not part of it
            entries = [e for e in parked if Path(e['custody_path']) == cpath]
            with mock.patch.dict(sys.modules, {blc.__name__: blc}):
                handed = pickle.loads(pickle.dumps({'status': info['background'], 'entries': entries}))
        finally:
            blc.release_sleepers()
        self.assertIsInstance(handed['entries'][0]['walk'], blc._RenewalWalk)
        handed['entries'][0]['wake_monotonic'] = time.monotonic() - 1
        with mock.patch.object(blc, 'WALK_POLL_S', 0.05):
            blc.rearm(handed['entries'])
            self.assertTrue(self.until(lambda: handed['status'].get('done')))
        self.assertEqual(handed['status']['state'], 'confirmed')
        self.assertLess(time.time() - blc._load(cpath)['established'], 60)
        self.assertTrue(cpath.with_suffix('.walk.lock').exists())   # the resumed check walked under the lock, not as a plain walk

    def test_a_launch_settles_on_nothing_but_this_records_confirmation_or_revocation(self):
        self.custody()
        cpath = self.age()
        record = blc._load(cpath)
        walk = blc._RenewalWalk(self.layer, cpath, record)
        revoked = cpath.with_suffix('.revoked')
        self.assertIsNone(walk.outcome())   # nothing settled
        blc._store(cpath, dict(record, established=record['established']))
        self.assertIsNone(walk.outcome())   # the same record, not renewed
        blc._store(cpath, dict(record, established=time.time(), fingerprint='9' * 64))
        self.assertIsNone(walk.outcome())   # another record is not this one's confirmation
        blc._store(cpath, dict(record, established=time.time()))
        self.assertEqual(walk.outcome(), (record['fingerprint'], record['entries']))   # renewed: confirmed
        cpath.unlink()
        blc._store(revoked, {'at': time.time(), 'expected': '9' * 64, 'found': '1' * 64})
        self.assertIsNone(walk.outcome())   # another fingerprint's revocation
        blc._store(revoked, {'at': record['established'] - 60, 'expected': record['fingerprint'], 'found': '1' * 64})
        self.assertIsNone(walk.outcome())   # a revocation from before this record was established
        blc._store(revoked, {'at': time.time(), 'expected': record['fingerprint'], 'found': '1' * 64})
        self.assertEqual(walk.outcome(), ('1' * 64, record['entries']))   # revoked since: it returns what was found

    def test_a_launch_that_joins_after_the_walk_revoked_is_stopped_at_once(self):
        fanout, first, late = blc._RevokeFanout(first=None), [], []
        fanout.add(first.append)
        fanout('differs')
        fanout.add(late.append)
        self.assertEqual((first, late), (['differs'], ['differs']))
        self.assertEqual(fanout.fired, 'differs')

    def test_a_failing_revoke_callback_does_not_keep_the_others_from_stopping(self):
        calls = []

        def boom(reason):
            raise RuntimeError('app already gone')
        fanout = blc._RevokeFanout(boom)
        fanout.add(calls.append)
        with self.assertRaisesRegex(RuntimeError, 'app already gone'):
            fanout('differs')
        self.assertEqual(calls, ['differs'])

    def test_the_fanout_survives_a_park(self):
        import pickle
        got = []
        fanout = blc._RevokeFanout(_Revokes())
        with mock.patch.dict(sys.modules, {blc.__name__: blc}):   # how the runner's loader names the module its objects are pickled by
            again = pickle.loads(pickle.dumps(fanout))
        _Revokes.calls.clear()
        again('differs')
        self.assertEqual(_Revokes.calls, ['differs'])
        again.add(got.append)
        self.assertEqual(got, ['differs'])

    def test_no_renewal_marker_is_written_and_a_legacy_one_is_dropped(self):
        self.custody()
        cpath = self.age()
        _, info = self.stale_launch()
        self.assertNotIn('renewing', blc._load(cpath))   # nothing for another process to trust
        self.wait_done(info)
        self.assertNotIn('renewing', blc._load(cpath))
        # a record written with the marker of an earlier build: dropped by a confirmed walk and by an inconclusive one
        legacy = dict(blc._load(cpath), renewing={'pid': 1, 'at': time.time()})
        blc._store(cpath, legacy)
        blc._note_inconclusive(cpath, legacy, {})
        self.assertNotIn('renewing', blc._load(cpath))
        blc._store(cpath, legacy)
        status = blc._background_check(self.layer, legacy, cpath, None, fingerprint_fn=lambda: (legacy['fingerprint'], legacy['entries']),
                                       delay_override=0.0)
        deadline = time.monotonic() + 30
        while not status.get('done') and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(status['state'], 'confirmed')
        self.assertNotIn('renewing', blc._load(cpath))

    # ---- the renewal's own guards: the seal must vouch for exactly this record
    def test_a_seal_that_names_another_verify_key_does_not_renew_the_record(self):
        self.custody()
        cpath = self.age()
        blc._store(cpath, dict(blc._load(cpath), key='0' * 64))
        _, info = self.stale_launch()
        self.assertNotIn('custody_renewal', info)
        self.assertEqual(info['mode'], 'full')   # the synchronous walk, which writes the record again
        self.assertEqual(blc._load(cpath)['key'], info['key'])

    def test_a_seal_that_names_another_fingerprint_does_not_renew_the_record(self):
        self.custody()
        cpath = self.age()
        blc._store(cpath, dict(blc._load(cpath), fingerprint='f' * 64))
        _, info = self.stale_launch()
        self.assertNotIn('custody_renewal', info)
        self.assertEqual(info['mode'], 'full')
        self.assertNotEqual(blc._load(cpath)['fingerprint'], 'f' * 64)

    def test_a_seal_is_left_alone_only_when_every_field_still_names_this_layer(self):
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir)
        fk, fp, key = info['fast_key'], info['fingerprint'], info['key']
        seal_path = self.cache_dir / (fk + '.seal')
        good = blc._load(seal_path)
        self.assertTrue(blc._sealed_already(self.cache_dir, fk, fp, key))
        self.assertFalse(blc._sealed_already(self.cache_dir, fk, 'e' * 64, key))   # another fingerprint, the same key
        self.assertFalse(blc._sealed_already(self.cache_dir, fk, fp, 'e' * 64))
        for field, value in (('fast_version', blc.FAST_VERSION - 1), ('slices', blc.SLICES // 2), ('fingerprint', 'e' * 64), ('verify_key', 'e' * 64)):
            blc._store(seal_path, dict(good, **{field: value}))
            self.assertFalse(blc._sealed_already(self.cache_dir, fk, fp, key), field)
        blc._store(seal_path, good)
        (self.cache_dir / ('%s.slice-07' % fk)).unlink()
        self.assertFalse(blc._sealed_already(self.cache_dir, fk, fp, key))
        seal_path.unlink()
        self.assertFalse(blc._sealed_already(self.cache_dir, fk, fp, key))

    def test_a_changed_layer_replaces_the_seal_and_its_slices(self):
        _, info = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, skip_seal=True)
        fk = info['fast_key']
        (self.deep / 'f17.bin').write_bytes(b'TAMPERED-CONTENT')   # the fast key does not see it
        _, again = blc.verify(self.module(), self.mod_path, self.layer, self.digest, self.cache_dir, skip_seal=True)
        self.assertEqual(again['fast_key'], fk)
        self.assertNotEqual(again['fingerprint'], info['fingerprint'])
        self.assertEqual(blc._load(self.cache_dir / (fk + '.seal'))['fingerprint'], again['fingerprint'])
        sealed = [line for k in range(blc.SLICES) for line in blc._load(self.cache_dir / ('%s.slice-%02d' % (fk, k)))]
        self.assertIn(blc._line_now(str(self.layer / 'RuntimeRoot'), 'a/b/c/d/f17.bin'), sealed)

    def test_custody_is_not_recorded_when_the_layer_directories_change_while_it_is_verified(self):
        layer = self.layer

        class Racing:
            def verify(self, d, r):
                (_, n), _ = blc.fingerprint_lines(d)
                (layer / 'RuntimeRoot' / 'a').rename(layer / 'RuntimeRoot' / 'a2')   # a directory identity moves mid-verify
                return {'receipt_sha256': r, 'stat_digest': 's', 'entries': ['e'] * (n - 1)}
        _, info = blc.custody_verify(Racing(), self.mod_path, self.layer, self.digest, self.cache_dir, self.verdict_dir, [])
        self.assertTrue(info['custody'].startswith('not recorded'), info['custody'])
        self.assertFalse(blc._custody_path(self.verdict_dir, self.digest).exists())


    # ---- one walker on the box: real processes
    DRIVER = '''
import sys, os, json, time, importlib.util
from pathlib import Path
from unittest import mock
a = json.loads(sys.argv[1])
spec = importlib.util.spec_from_file_location('blc_child', a['blc']); blc = importlib.util.module_from_spec(spec); spec.loader.exec_module(blc)
blc.WALK_POLL_S, blc.STALE_CHECK_DELAY_S, blc.STALE_WALK_PROCESSES = 0.1, 0.0, 2
os.environ['FROSTLINE_CUSTODY_CHECK_DELAY_S'], os.environ['FROSTLINE_CUSTODY_STALE_PACE'] = '0', 'off'
d, real = Path(a['dir']), blc.fingerprint
def walk(*x, **k):
    with open(d / 'walks.txt', 'a') as f:
        f.write('%d\\n' % os.getpid())
    if a['hold']:
        time.sleep(600)
    while not (d / 'go').exists():
        time.sleep(0.05)
    return real(*x, **k)
blc.fingerprint = walk
fake = mock.MagicMock(MAX_AGE_S=7 * 86400, protected=lambda p, g: None)
blc._verdicts_module = lambda: fake
class M:
    def verify(self, directory, receipt):
        raise RuntimeError('must not verify')
reasons = []
rec, info = blc.custody_verify(M(), Path(a['mod']), Path(a['layer']), a['digest'], Path(a['cache']), Path(a['verdicts']), [], revoke=reasons.append)
(d / ('admitted-' + a['name'])).write_text(str(info.get('custody_renewal')))
st = info['background']
end = time.time() + 90
while not st.get('done') and time.time() < end:
    time.sleep(0.05)
# whole or absent: the test reads it once it exists, and write_text creates it empty first (a loaded check pool read that empty file)
(d / ('result-' + a['name'] + '.tmp')).write_text(json.dumps({'state': st.get('state'), 'revoked': reasons}))
os.replace(d / ('result-' + a['name'] + '.tmp'), d / ('result-' + a['name'] + '.json'))
'''

    def child(self, name, hold=False):
        args = {'blc': str(Path(blc.__file__)), 'dir': str(self.work), 'name': name, 'hold': hold, 'mod': str(self.mod_path),
                'layer': str(self.layer), 'digest': self.digest, 'cache': str(self.cache_dir), 'verdicts': str(self.verdict_dir)}
        proc = subprocess.Popen([sys.executable, '-B', '-c', self.DRIVER, json.dumps(args)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        def reap():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if proc.stderr:
                proc.stderr.close()
        self.addCleanup(reap)
        return proc

    def until(self, cond, seconds=60):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def two_process_setup(self):
        self.work = Path(self.tmp.name) / 'work'
        self.work.mkdir()
        self.custody()
        self.age()
        self.tamper_outside_the_sample()
        self.reason = 'base layer fingerprint differs from its custody record'

    def result(self, name):
        return json.loads((self.work / ('result-%s.json' % name)).read_text())

    def test_two_processes_one_walk_and_both_launches_are_stopped(self):
        self.two_process_setup()
        c1 = self.child('one')
        self.assertTrue(self.until(lambda: (self.work / 'walks.txt').exists()), c1.poll())   # c1 holds the lock, walk gated
        c2 = self.child('two')
        self.assertTrue(self.until(lambda: (self.work / 'admitted-two').exists()), c2.poll())   # admitted, waiting
        (self.work / 'go').write_text('')
        self.assertTrue(self.until(lambda: (self.work / 'result-one.json').exists() and (self.work / 'result-two.json').exists()))
        self.assertEqual(len((self.work / 'walks.txt').read_text().split()), 1)   # one walk on the box
        for name in ('one', 'two'):
            self.assertEqual(self.result(name), {'state': 'revoked', 'revoked': [self.reason]}, name)
        c1.wait(30)
        c2.wait(30)

    def test_a_waiter_takes_over_when_the_walker_is_killed_mid_walk(self):
        self.two_process_setup()
        (self.work / 'go').write_text('')
        c1 = self.child('one', hold=True)   # takes the lock and never finishes
        self.assertTrue(self.until(lambda: (self.work / 'walks.txt').exists()), c1.poll())
        c2 = self.child('two')
        self.assertTrue(self.until(lambda: (self.work / 'admitted-two').exists()), c2.poll())
        self.assertFalse((self.work / 'result-two.json').exists())   # waiting on the lock
        os.kill(c1.pid, signal.SIGKILL)   # exactly this process
        c1.wait(30)
        self.assertTrue(self.until(lambda: (self.work / 'result-two.json').exists()))
        self.assertEqual(self.result('two'), {'state': 'revoked', 'revoked': [self.reason]})
        pids = (self.work / 'walks.txt').read_text().split()
        self.assertEqual(len(pids), 2)   # the dead walker's and the waiter's own
        self.assertEqual(pids[0], str(c1.pid))
        self.assertEqual(pids[1], str(c2.pid))
        c2.wait(30)


class _Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, 0.0

    def sleep(self, seconds):
        self.now += seconds
        self.slept += seconds


class StaleWalkPacingTests(unittest.TestCase):
    """coldstart: the renewal walk yields to launches (a token bucket over the time left) and is bounded by the 10 minute window"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.layer = root / 'layer'
        for a in range(6):
            deep = self.layer / 'RuntimeRoot' / ('a%d' % a) / 'b' / 'c' / 'd'
            deep.mkdir(parents=True)
            for f in range(50):
                (deep / ('f%02d' % f)).write_bytes(b'x')
        self.path = root / 'base-custody-test-v2.marshal'
        self.record = {'receipt': 'r', 'modules': ('a', 'b'), 'fingerprint': 'f' * 64, 'entries': 325, 'key': 'k',
                       'established': time.time() - 7 * 3600, 'identities': []}
        (self.layer / 'receipt.json').write_text('{}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        blc._store(self.path, self.record)
        named = mock.patch.dict(sys.modules, {blc.__name__: blc})   # an in-process walk's fork pool finds its function by module name
        named.start()
        self.addCleanup(named.stop)
        env = mock.patch.dict(os.environ, {'FROSTLINE_CUSTODY_RETRY_S': '0'})
        env.start()
        self.addCleanup(env.stop)

    # ---- the bucket
    def pacer(self, entries, seconds, clock):
        return blc._Pacer(entries, seconds, clock=lambda: clock.now, sleep=clock.sleep)

    def test_a_walk_ahead_of_schedule_is_spread_over_the_time_left(self):
        clock = _Clock()
        pacer = self.pacer(1000, 100.0, clock)
        for _ in range(100):
            pacer.take(10)
        self.assertAlmostEqual(clock.now - 1000.0, 99.0, delta=1.5)

    def test_a_walk_the_disk_holds_back_is_not_slowed_and_catches_up(self):
        clock = _Clock()
        pacer = self.pacer(1000, 100.0, clock)
        clock.now += 90.0   # the disk took 90 s to give the first entries
        self.assertEqual(pacer.take(10), 0.0)
        for _ in range(98):
            clock.now += 0.2   # each batch takes longer than its share
            self.assertLess(pacer.take(10), 0.2)
        self.assertLess(clock.slept, 1.0)

    def test_past_the_target_nothing_is_slowed(self):
        clock = _Clock()
        pacer = self.pacer(1000, 10.0, clock)
        clock.now += 11.0
        self.assertEqual([pacer.take(500) for _ in range(4)], [0.0] * 4)

    def test_a_paced_walk_gives_the_same_digest_and_takes_its_time_across_its_workers(self):
        root = self.layer / 'RuntimeRoot'
        plain = blc.walk_digest(root, processes=4)
        t0 = time.monotonic()
        paced = blc.walk_digest(root, processes=4, pace=(plain[1], 2.5))
        elapsed = time.monotonic() - t0
        self.assertEqual(paced, plain)
        self.assertGreater(elapsed, 1.2)   # paced: the walk took its time (a loaded box only adds to it)
        # one bucket for all four workers: every entry they walked is counted in the bucket the parent made before the fork (four
        # buckets of their own would each allow the whole rate, and leave this one empty)
        bucket = blc._PACER
        self.assertEqual(bucket.done.value, sum(1 for _ in root.rglob('*')) + 1 - self.top_entries(root))
        # a walk with no pace afterwards is not paced by the last one's bucket: none of its workers takes from it. Not timed: an
        # unpaced 4-worker walk took 1.45-1.96 s on a loaded check runner, against half the paced 2.2-2.4 s (12-10)
        blc.walk_digest(root, processes=4)
        self.assertIsNone(blc._PACER)
        self.assertEqual(bucket.done.value, sum(1 for _ in root.rglob('*')) + 1 - self.top_entries(root))

    @staticmethod
    def top_entries(root: Path, split_depth: int = 3) -> int:
        """the entries walk_digest reads itself, before its workers: root and every entry down to split_depth"""
        return 1 + sum(1 for p in root.rglob('*') if len(p.relative_to(root).parts) <= split_depth)

    def test_the_fingerprint_worker_is_given_the_pace(self):
        seen = {}

        def run(argv, **kw):
            seen.update(argv=argv, timeout=kw['timeout'])
            return subprocess.CompletedProcess(argv, 0, 'f' * 64 + ' 325\n', '')
        with mock.patch.object(blc.subprocess, 'run', run):
            blc.fingerprint(self.layer, processes=4, pace=(727771, 419.96), timeout=600)
        argv = seen['argv']
        self.assertEqual(argv[argv.index('--pace-entries') + 1], '727771')
        self.assertEqual((argv[argv.index('--pace-seconds') + 1], seen['timeout']), ('420.0', 600))
        self.assertEqual(blc.fingerprint(self.layer, processes=2, pace=(325, 0.5))[1], 325)   # the real worker accepts them

    # ---- the renewal walk: paced to 70% of the window, stopped at its end
    def renewal(self):
        return blc._RenewalWalk(self.layer, self.path, self.record)

    def walked_with(self, walk, env=None):
        seen = {}

        def fake(directory, **kw):
            seen.update(kw)
            return self.record['fingerprint'], self.record['entries']
        with mock.patch.object(blc, 'fingerprint', fake), mock.patch.dict(os.environ, env or {}):
            walk()
        return seen

    def test_the_renewal_walk_is_paced_to_finish_well_inside_the_ten_minutes(self):
        self.assertEqual(blc.STALE_WINDOW_S, 600.0)
        seen = self.walked_with(self.renewal())
        self.assertEqual((seen['pace'][0], seen['ionice_idle'], seen['nice'], seen['processes']), (325, True, 19, 4))
        self.assertAlmostEqual(seen['pace'][1], 420.0, delta=5.0)
        self.assertAlmostEqual(seen['timeout'], 600.0, delta=5.0)

    def test_the_window_runs_from_the_admission_not_from_the_walk(self):
        walk = self.renewal()
        walk.admitted -= 300.0   # a delay, or a wait for another launch's walk, has used half of it
        seen = self.walked_with(walk)
        self.assertAlmostEqual(seen['pace'][1], 120.0, delta=5.0)
        self.assertAlmostEqual(seen['timeout'], 300.0, delta=5.0)
        walk.admitted -= 200.0   # past the pacing target: unpaced for what is left of the window
        self.assertIsNone(self.walked_with(walk)['pace'])

    def test_the_pace_switch_leaves_the_window(self):
        seen = self.walked_with(self.renewal(), {'FROSTLINE_CUSTODY_STALE_PACE': 'off'})
        self.assertIsNone(seen['pace'])
        self.assertAlmostEqual(seen['timeout'], 600.0, delta=5.0)

    def run_check(self, walk, revoked):
        status = blc._background_check(self.layer, self.record, self.path, revoked.append, fingerprint_fn=walk, delay_override=0.0)
        deadline = time.monotonic() + 30
        while not status.get('done') and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(status.get('done'), status)
        return status

    def test_the_walk_lock_is_held_until_the_outcome_is_on_disk(self):
        import fcntl
        lock = self.path.with_suffix('.walk.lock')

        def held():
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            finally:
                os.close(fd)
            return False
        store = blc._store
        for found, state in ((self.record['fingerprint'], 'confirmed'), ('1' * 64, 'revoked')):
            with self.subTest(state):
                store(self.path, self.record)
                writes, at_revoke = [], []

                def look(path, obj):
                    writes.append(held())   # a launch waiting on this walk finds nothing yet: the lock must keep it waiting
                    store(path, obj)
                with mock.patch.object(blc, 'fingerprint', lambda *a, **k: (found, self.record['entries'])), \
                        mock.patch.object(blc, '_store', look):
                    status = blc._background_check(self.layer, self.record, self.path, lambda _: at_revoke.append(held()),
                                                   fingerprint_fn=self.renewal(), delay_override=0.0)
                    deadline = time.monotonic() + 30
                    while not status.get('done') and time.monotonic() < deadline:
                        time.sleep(0.02)
                self.assertEqual((status['state'], writes, held()), (state, [True], False))
                self.assertEqual(at_revoke, [False] if state == 'revoked' else [])   # stopping an app does not keep others waiting

    def test_a_walk_that_reaches_the_end_of_the_window_drops_the_record_without_revoking_and_is_not_retried(self):
        calls, revoked = [], []

        def too_slow(directory, **kw):
            calls.append(kw['timeout'])
            raise subprocess.TimeoutExpired('walk', kw['timeout'])
        with mock.patch.object(blc, 'fingerprint', too_slow):
            status = self.run_check(self.renewal(), revoked)
        self.assertEqual(len(calls), 1)   # a retry would run past the window
        self.assertEqual((status['state'], revoked), ('inconclusive', []))
        self.assertFalse(self.path.exists())   # so the next launch walks before it starts
        self.assertFalse(self.path.with_suffix('.revoked').exists())

    def test_an_expired_walk_does_not_drop_a_newer_record(self):
        newer = dict(self.record, fingerprint='9' * 64, established=time.time())

        def too_slow(directory, **kw):
            blc._store(self.path, newer)
            raise subprocess.TimeoutExpired('walk', 1)
        with mock.patch.object(blc, 'fingerprint', too_slow):
            self.run_check(self.renewal(), [])
        self.assertEqual(blc._load(self.path), newer)

    def test_nothing_walks_after_the_window_has_passed(self):
        walk = self.renewal()
        walk.admitted -= 601.0
        with mock.patch.object(blc, 'fingerprint', lambda *a, **k: self.fail('walked')):
            with self.assertRaisesRegex(TimeoutError, 'window'):
                walk()

    def test_a_launch_waiting_on_another_walk_gives_up_at_the_end_of_its_own_window(self):
        import fcntl
        walk = self.renewal()
        walk.admitted -= 599.7
        fd = os.open(self.path.with_suffix('.walk.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t0 = time.monotonic()
        with mock.patch.object(blc, 'WALK_POLL_S', 0.05), self.assertRaisesRegex(TimeoutError, 'window'):
            walk()
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_other_checks_keep_their_retries(self):
        calls = []

        def broken():
            calls.append(1)
            raise OSError('x')
        self.run_check(broken, [])
        self.assertEqual(len(calls), blc.CUSTODY_RETRIES)


class DueCheckMakesWayTests(unittest.TestCase):
    """the hourly check of the layer never has a read under way for more than its share of the time. MEASURED 12-23, a start with
    the layer not in memory, reads held to what the disk is sold with (500 a second): unslowed it took three of every four reads while the
    phone was starting, and the phone gave no answer in 150 s. Nice 19 and the idle I/O class do not help there: a limit counts every read alike"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layer = Path(self.tmp.name) / 'layer'
        for a in range(4):
            deep = self.layer / 'RuntimeRoot' / ('a%d' % a) / 'b' / 'c' / 'd'
            deep.mkdir(parents=True)
            for f in range(5):
                (deep / ('f%02d' % f)).write_bytes(b'x')
        (self.layer / 'receipt.json').write_text('{}\n')
        (self.layer / 'inventory.jsonl.xz').write_bytes(b'inv')
        self.path = Path(self.tmp.name) / 'base-custody-test-v2.marshal'
        self.record = {'receipt': 'r', 'modules': ('a', 'b'), 'fingerprint': 'f' * 64, 'entries': 37, 'key': 'k',
                       'established': time.time() - 7200, 'identities': []}
        blc._store(self.path, self.record)
        named = mock.patch.dict(sys.modules, {blc.__name__: blc})   # an in-process walk's fork pool finds its function by module name
        named.start()
        self.addCleanup(named.stop)

    def asked(self, walk):
        """what WALK asks of fingerprint()"""
        seen = {}

        def fake(directory, **kw):
            seen.update(kw)
            return self.record['fingerprint'], self.record['entries']
        with mock.patch.object(blc, 'fingerprint', fake):
            walk()
        return seen

    def test_the_due_check_is_given_a_share_with_and_without_the_lock(self):
        locked = blc._RecheckWalk(self.layer, self.path, self.record)
        self.addCleanup(locked.settled)

        def alone():   # a read-only launch
            status = blc._background_check(self.layer, self.record, self.path, None, delay_override=0.0, read_only=True)
            end = time.monotonic() + 20
            while not status.get('done') and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(status.get('done'), status)
        for walk in (locked, alone):
            seen = self.asked(walk)
            self.assertEqual((seen.get('share'), seen['processes'], seen['nice'], seen['ionice_idle']), (blc.RECHECK_SHARE, 1, 19, True))
        share, seconds = blc.RECHECK_SHARE
        self.assertLessEqual(share, 1 / 6)
        self.assertLessEqual(seconds, 1800.0 * 2 / 3)   # what is left of fingerprint()'s time is walked unslowed

    def slowed(self, clock, share=1 / 6, seconds=1000.0):
        return blc._Share(share, seconds, clock=lambda: clock.now, ran=lambda: clock.ran, sleep=clock.sleep)

    def test_a_walk_that_waits_for_the_disk_keeps_to_its_share_however_late_it_is(self):
        clock = _Clock()
        clock.ran = 0.0
        share, waited = self.slowed(clock), 0.0
        for wait in [0.004] * 200 + [0.5] * 20 + [0.004] * 200:   # a start beside it makes every read slower: it is late, and stays slow
            clock.now += wait
            waited += wait
            share.take()
            self.assertAlmostEqual(clock.slept, 5 * waited, delta=0.05)   # its own rests are no waits
        self.assertLess(waited / (clock.now - 1000.0), 1 / 6 + 0.001)

    def test_what_is_in_memory_is_not_slowed(self):
        clock = _Clock()
        clock.ran = 0.0
        share = self.slowed(clock)
        for _ in range(1000):   # running, or waiting for a processor: no read is under way
            clock.now += 0.01
            clock.ran += 0.01
            share.take()
        self.assertEqual(clock.slept, 0.0)

    def test_a_worker_of_the_pool_counts_from_its_own_start(self):
        clock = _Clock()
        clock.ran = 30.0   # what the process that made the pool ran
        share = self.slowed(clock)
        share.pid = -1     # as in a worker: another process made it
        clock.now, clock.ran = clock.now + 40.0, 0.0
        share.take()
        self.assertEqual(clock.slept, 0.0)
        clock.now += 1.0
        share.take()
        self.assertAlmostEqual(clock.slept, 5.0, delta=0.05)

    def test_after_its_time_the_walk_goes_on_unslowed(self):
        clock = _Clock()
        clock.ran = 0.0
        share = self.slowed(clock, seconds=60.0)
        clock.now += 61.0
        share.take()
        self.assertEqual(clock.slept, 0.0)

    def test_one_long_wait_does_not_make_it_rest_past_its_time(self):
        clock = _Clock()
        clock.ran = 0.0
        share = self.slowed(clock, seconds=1200.0)
        clock.now += 300.0   # a machine that was stopped, a disk that hung: five times that is 1500 s
        share.take()
        self.assertAlmostEqual(clock.slept, 900.0, delta=0.05)   # up to the end of its 1200 s, no further
        clock.now += 100.0
        share.take()
        self.assertAlmostEqual(clock.slept, 900.0, delta=0.05)

    def test_a_slowed_walk_gives_the_same_digest_and_slows_every_part_of_the_walk(self):
        root, real, waits = self.layer / 'RuntimeRoot', blc._entry_line, 0.003
        plain = blc.walk_digest(root, processes=1)

        def slow(rel, st, full):   # every entry comes from the disk
            time.sleep(waits)
            return real(rel, st, full)
        with mock.patch.object(blc, '_entry_line', slow):
            t0 = time.monotonic()
            got = blc.walk_digest(root, processes=1, share=(1 / 6, 60.0))
            took = time.monotonic() - t0
        self.assertEqual(got, plain)
        self.assertGreater(took, 5 * waits * plain[1])   # the part before the pool too: the first levels are a third of these entries
        blc.walk_digest(root, processes=1)
        self.assertIsNone(blc._SHARE)   # the next walk is not slowed by the last one's share

    def test_the_walking_process_is_given_the_share(self):
        seen = {}

        def run(argv, **kw):
            seen['argv'] = argv
            return subprocess.CompletedProcess(argv, 0, 'f' * 64 + ' 37\n', '')
        with mock.patch.object(blc.subprocess, 'run', run):
            blc.fingerprint(self.layer, processes=1, share=(0.125, 1200.0))
        argv = seen['argv']
        self.assertEqual((argv[argv.index('--share') + 1], argv[argv.index('--share-seconds') + 1]), ('0.1250', '1200.0'))
        self.assertEqual(blc.fingerprint(self.layer, processes=1, share=(0.5, 5.0)), blc.fingerprint(self.layer, processes=1))   # the real one


if __name__ == '__main__':
    unittest.main()
