"""R15: `frostline down` keeps a fetched dev checkout as a cached checkout when it fits the keep cap (4 GiB,
FROSTLINE_DEV_KEEP_MIB), so the next dev can reuse what prepare installed; `down --purge`
removes it; kept checkouts older than 7 days, or past the cap together, are evicted oldest first; a lockfile that changed
while it was kept marks the prepare receipts stale. A stage that is not a plain folder of ours is never kept.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_devsource_keep"""
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import frostline_devsource as DS


class Keep(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        override = patch.object(DS, 'source_root', return_value=self.root / 'sources')
        override.start()
        self.addCleanup(override.stop)
        floor = patch.object(DS, 'KEEP_MIN_FREE_BYTES', 0)
        floor.start()
        self.addCleanup(floor.stop)

    def repository(self, lockfile=None):
        repo = self.root / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        (repo / 'source').write_text('code\n')
        if lockfile:
            (repo / 'package-lock.json').write_text(lockfile)
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'test: fixture'], check=True)
        return repo

    def commit(self, repo, message):
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', message], check=True)

    def checkout(self, device, repo, ref='main', limit=8 << 20):
        with DS.lock():
            return DS.checkout(device, str(repo), ref, limit, lambda line: None)

    def remove(self, device, **kw):
        with patch('frostline_svc.names', return_value=[]):
            return DS.remove(device, **kw)

    def test_a_plain_down_keeps_a_small_checkout_and_purge_removes_it(self):
        repo = self.repository(lockfile='{"lock": 1}')
        _, receipt, _ = self.checkout('d1', repo)
        rows = self.remove('d1')
        stage = DS.checkout_at('d1')
        self.assertEqual([r['kept'] for r in rows], [True])
        self.assertTrue((stage / 'worktree' / 'source').is_file())
        kept = DS.read(stage / 'receipt.json')['kept']
        self.assertAlmostEqual(kept['at'], time.time(), delta=60)
        self.assertEqual(kept['lockfiles'], {'package-lock.json': hashlib.sha256(b'{"lock": 1}').hexdigest()})
        self.assertIsNone(DS.read(stage / 'receipt.json').get('session'))
        shown = DS.visible('d1')
        self.assertTrue(shown['kept'])
        self.assertEqual(shown['commit'], receipt['commit'])
        self.remove('d1', purge=True)
        self.assertFalse(stage.exists())
        self.assertIsNone(DS.visible('d1'))

    def test_an_oversized_checkout_is_not_kept_and_the_env_sets_the_cap(self):
        repo = self.repository()
        self.checkout('d1', repo)
        with patch.object(DS, 'keep_cap_bytes', return_value=8):
            self.assertEqual([r['kept'] for r in self.remove('d1')], [False])
        self.assertFalse(DS.checkout_at('d1').exists())
        with patch.dict(os.environ, {'FROSTLINE_DEV_KEEP_MIB': '0'}):
            self.assertEqual(DS.keep_cap_bytes(), 0)
        with patch.dict(os.environ, {'FROSTLINE_DEV_KEEP_MIB': 'nonsense'}):
            with self.assertRaises(DS.SourceError):
                DS.keep_cap_bytes()
        with patch.dict(os.environ, {'FROSTLINE_DEV_KEEP_MIB': '40000'}):
            with self.assertRaises(DS.SourceError):
                DS.keep_cap_bytes()
        self.assertEqual(DS.keep_cap_bytes(), DS.DEFAULT_KEEP_MIB << 20)

    def test_the_oldest_kept_checkout_is_evicted_when_the_total_passes_the_cap(self):
        repo = self.repository()
        self.checkout('d1', repo)
        self.remove('d1')
        first = 1000   # the sizes are fixed: the eviction reads allocated blocks, which ZFS reports late and unevenly (12 288 or 28 672 for one tree)
        self.checkout('d2', repo)
        self.remove('d2')
        with patch.object(DS, 'keep_cap_bytes', return_value=2 * first - 1), patch.object(DS, 'kept_bytes', return_value=first):
            rows = self.remove('d3')   # no stage of its own: only the sweep runs
        self.assertIn(DS.checkout_at('d1').name, [r['stage'] for r in rows if r.get('evicted')])
        self.assertFalse(DS.checkout_at('d1').exists(), 'the oldest kept checkout goes first')
        self.assertTrue((DS.checkout_at('d2') / 'worktree').is_dir())

    def test_a_kept_checkout_older_than_seven_days_goes_even_under_the_cap(self):
        repo = self.repository()
        self.checkout('d1', repo)
        self.remove('d1')
        stage = DS.checkout_at('d1')
        receipt = DS.read(stage / 'receipt.json')
        receipt['kept']['at'] = time.time() - DS.KEEP_MAX_AGE_S - 60
        DS.write(stage / 'receipt.json', receipt)
        rows = self.remove(None)
        self.assertIn(stage.name, [r['stage'] for r in rows if r.get('evicted')])
        self.assertFalse(stage.exists())

    def test_a_running_service_saves_a_kept_checkout_from_eviction(self):
        repo = self.repository()
        self.checkout('d1', repo)
        self.remove('d1')
        self.checkout('d2', repo)
        self.remove('d2')
        stage1 = DS.checkout_at('d1')
        with patch.object(DS, 'keep_cap_bytes', return_value=8), \
                patch('frostline_svc.names', return_value=['svc']), \
                patch('frostline_svc.current', return_value={'state': 'running', 'cwd': str(stage1 / 'worktree' / 'sub'), 'name': 'svc'}), \
                patch('frostline_svc.stop') as stop:
            rows = DS.remove('d3')   # the cap would evict both; the stage a service reads from is left alone
        self.assertEqual(stop.call_count, 0, 'a running service of another stage is not stopped by the sweep')
        self.assertIn(DS.checkout_at('d2').name, [r['stage'] for r in rows if r.get('evicted')])
        self.assertTrue((stage1 / 'worktree').is_dir())
        self.assertFalse(DS.checkout_at('d2').exists())

    def test_a_claim_clears_kept_and_a_changed_lockfile_marks_prepare_stale(self):
        repo = self.repository(lockfile='{"lock": 1}')
        self.checkout('d1', repo)
        self.remove('d1')
        stage = DS.checkout_at('d1')
        (stage / 'worktree' / 'package-lock.json').write_text('{"lock": 2}')
        receipt = DS.claim(stage)
        self.assertNotIn('kept', receipt)
        self.assertTrue(receipt['prepare_stale'])
        self.checkout('d2', repo)
        self.remove('d2')
        self.assertFalse(DS.claim(DS.checkout_at('d2')).get('prepare_stale'), 'an unchanged lockfile is not stale')

    def test_a_switch_whose_commit_changes_a_lockfile_is_prepare_stale(self):
        repo = self.repository(lockfile='{"lock": 1}')
        self.checkout('d1', repo)
        self.remove('d1')
        (repo / 'package-lock.json').write_text('{"lock": 2}')
        self.commit(repo, 'test: lockfile bump')
        subprocess.run(['git', '-C', str(repo), 'branch', 'bump'], check=True)
        _, receipt, _ = self.checkout('d1', repo, ref='bump')   # a switch to the new commit
        self.assertNotIn('kept', receipt)
        self.assertTrue(receipt['prepare_stale'])
        self.assertIn('prepare_stale', DS.read(DS.checkout_at('d1') / 'receipt.json'))

    def test_a_js_only_switch_is_not_prepare_stale(self):
        repo = self.repository(lockfile='{"lock": 1}')
        _, before, _ = self.checkout('d1', repo)
        self.remove('d1')
        (repo / 'source').write_text('new code\n')
        self.commit(repo, 'test: js change')
        root, receipt, reused = self.checkout('d1', repo)
        self.assertFalse(reused)
        self.assertNotEqual(before['commit'], receipt['commit'])
        self.assertEqual((root / 'source').read_text(), 'new code\n')
        self.assertNotIn('kept', receipt)
        self.assertNotIn('prepare_stale', receipt)

    def test_an_unsafe_stage_is_never_kept(self):
        repo = self.repository()
        self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        os.chmod(stage / 'worktree', 0o772)   # group/others can change what the checkout runs
        self.assertEqual([r['kept'] for r in self.remove('d1')], [False])
        self.assertFalse(stage.exists())
        self.checkout('d2', repo)
        shutil.rmtree(DS.checkout_at('d2') / 'worktree')
        os.symlink(str(self.root / 'elsewhere'), DS.checkout_at('d2') / 'worktree')
        self.assertEqual([r['kept'] for r in self.remove('d2')], [False])
        self.assertFalse(DS.checkout_at('d2').exists(), 'a link in place of the worktree is not kept, it is removed')
        self.assertFalse((self.root / 'elsewhere').exists(), 'removing the stage never follows the link out')

    def test_keeping_stops_the_services_that_run_from_the_stage(self):
        repo = self.repository()
        self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        stopped = []
        with patch('frostline_svc.names', return_value=['svc']), \
                patch('frostline_svc.current', return_value={'state': 'running', 'cwd': str(stage / 'worktree'), 'name': 'svc'}), \
                patch('frostline_svc.stop', side_effect=lambda name, why: stopped.append((name, why))):
            self.assertEqual([r['kept'] for r in DS.remove('d1')], [True])
        self.assertEqual(stopped, [('svc', 'dev-source-ended')])
        self.assertTrue((stage / 'worktree').is_dir())

    def test_a_missing_size_is_remeasured_against_the_cap(self):
        repo = self.repository()
        self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        receipt = DS.read(stage / 'receipt.json')
        receipt.pop('size_bytes')
        DS.write(stage / 'receipt.json', receipt)
        self.assertEqual([r['kept'] for r in self.remove('d1')], [True])
        self.checkout('d2', repo)
        with patch.object(DS, 'keep_cap_bytes', return_value=8):
            rows = self.remove('d2')
        self.assertEqual([r['kept'] for r in rows if not r.get('evicted')], [False],
                         'the cap uses the live size when size_bytes is missing')


    def test_growth_after_measure_counts_sparse_files(self):
        root, _, _ = self.checkout('d1', self.repository())
        DS.measure('d1')
        with (root / 'sparse').open('wb') as stream:
            stream.truncate(10 << 30)
        self.assertEqual([r['kept'] for r in self.remove('d1')], [False])

    def test_disk_floor_refuses_to_keep(self):
        self.checkout('d1', self.repository())
        with patch.object(DS, 'KEEP_MIN_FREE_BYTES', 50 << 30), \
                patch.object(DS.shutil, 'disk_usage', return_value=SimpleNamespace(free=40 << 30)):
            self.assertEqual([r['kept'] for r in self.remove('d1')], [False])

    def test_remove_unlinks_a_stage_symlink_without_touching_target(self):
        repo = self.repository()
        stage = DS.checkout_at('d1')
        stage.parent.mkdir(mode=0o700)
        stage.symlink_to(repo, target_is_directory=True)
        self.assertEqual([r['kept'] for r in self.remove(None)], [False])
        self.assertFalse(stage.is_symlink())
        self.assertTrue((repo / 'source').is_file())

    def test_cached_git_config_is_replaced_before_refresh(self):
        root, receipt, _ = self.checkout('d1', self.repository())
        self.remove('d1')
        config = root / '.git/config'
        config.write_text('[core]\nworktree = /nonexistent\n')
        _, after, reused = self.checkout('d1', self.root / 'repo')
        self.assertTrue(reused)
        self.assertEqual(after['commit'], receipt['commit'])
        self.assertNotIn('worktree', config.read_text())

    def test_moved_pr_head_refreshes_and_checks_trust(self):
        repo = self.repository()
        first = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
        subprocess.run(['git', '-C', str(repo), 'update-ref', 'refs/pull/42/head', first], check=True)
        root, receipt, reused = self.checkout('d1', repo, ref='42')
        self.assertFalse(reused)
        self.assertEqual(receipt['commit'], first)
        self.remove('d1')
        (repo / 'source').write_text('pr update\n')
        self.commit(repo, 'test: force-push pr 42')
        second = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
        subprocess.run(['git', '-C', str(repo), 'update-ref', 'refs/pull/42/head', second], check=True)
        with DS.lock(), self.assertRaises(DS.Untrusted) as refused:
            DS.checkout('d1', str(repo), '42', 8 << 20, lambda line: None,
                        gate=lambda c: DS.trust_refusal({'commit': c}, first))
        self.assertEqual(refused.exception.commit, second)
        self.assertEqual((root / 'source').read_text(), 'code\n', 'untrusted PR move leaves worktree untouched')
        with DS.lock():
            root2, after, reused2 = DS.checkout('d1', str(repo), '42', 8 << 20, lambda line: None,
                                                gate=lambda c: DS.trust_refusal({'commit': c}, second))
        self.assertFalse(reused2)
        self.assertEqual(after['commit'], second)
        self.assertEqual(after['switched_from'], first)
        self.assertEqual((root2 / 'source').read_text(), 'pr update\n')

    def test_repo_change_replaces_inactive_kept_cache_and_active_refuses_naming_purge(self):
        repo_a = self.repository()
        repo_b = self.root / 'repo-b'
        repo_b.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo_b)], check=True)
        (repo_b / 'source').write_text('repo b\n')
        self.commit(repo_b, 'test: repo b')
        _, rec_a, _ = self.checkout('d1', repo_a)
        self.remove('d1')
        with patch('frostline_svc.names', return_value=[]):
            root_b, rec_b, reused = self.checkout('d1', repo_b)
        self.assertFalse(reused)
        self.assertEqual(rec_b['repository'], str(repo_b.resolve()))
        self.assertNotEqual(rec_b['stage_id'], rec_a['stage_id'])
        self.assertNotEqual(DS.stage_identity(rec_b), DS.stage_identity(rec_a))
        self.assertEqual((root_b / 'source').read_text(), 'repo b\n')
        # Active (non-kept) checkout refuses repo change and names down --purge.
        with DS.lock(), self.assertRaises(DS.SourceError) as err:
            DS.checkout('d1', str(repo_a), 'main', 8 << 20, lambda line: None)
        self.assertIn('down --purge', str(err.exception))

    def test_failed_eviction_does_not_count_as_freed_and_claim_sweeps_expired(self):
        repo = self.repository()
        for dev in ('d1', 'd2', 'd3'):
            self.checkout(dev, repo)
            self.remove(dev)
        s1, s2, s3 = (DS.checkout_at(d) for d in ('d1', 'd2', 'd3'))
        # the eviction reads allocated blocks, which a copy-on-write file system (ZFS) reports late and unevenly (12 288, 20 480 or 28 672
        # for the same tree, run to run): the sizes are fixed here, the cap fits two of the three, and what is tested is the order and
        # the count of a failed removal, not the file system's accounting
        size = 1000
        real_rmtree = shutil.rmtree

        def flaky_rmtree(path, *args, **kwargs):
            if Path(path) == s1:
                return   # simulate failed removal leaving s1 on disk
            return real_rmtree(path, *args, **kwargs)

        with patch.object(DS, 'keep_cap_bytes', return_value=2 * size), patch.object(DS, 'kept_bytes', return_value=size), \
                patch.object(DS.shutil, 'rmtree', side_effect=flaky_rmtree), \
                patch('frostline_svc.names', return_value=[]):
            with DS.lock():
                dropped = DS.evict_kept()
        self.assertNotIn(s1.name, dropped, 'a failed eviction is never reported as dropped')
        self.assertIn(s2.name, dropped, 'failed eviction of s1 does not count as freed, so s2 is evicted too')
        self.assertTrue(s1.exists())
        self.assertFalse(s2.exists())
        self.assertTrue(s3.exists())
        # Age sweep also runs on claim and checkout so a >7-day cache is never claimed.
        rec = DS.read(s3 / 'receipt.json')
        rec['kept']['at'] = time.time() - DS.KEEP_MAX_AGE_S - 60
        DS.write(s3 / 'receipt.json', rec)
        with patch('frostline_svc.names', return_value=[]), DS.lock():
            claimed = DS.claim(s3)
        self.assertEqual(claimed, {})
        self.assertFalse(s3.exists())
        rec1 = DS.read(s1 / 'receipt.json')
        rec1['kept']['at'] = time.time() - DS.KEEP_MAX_AGE_S - 60
        DS.write(s1 / 'receipt.json', rec1)
        with patch('frostline_svc.names', return_value=[]):
            _, fresh, reused = self.checkout('d1', repo)
        self.assertFalse(reused, 'expired kept checkout is evicted on checkout instead of reused')
        self.assertEqual(fresh['commit'], rec1['commit'])

    def test_keep_scrubs_prepare_credentials_while_keeping_build_state(self):
        repo = self.repository()
        (repo / '.env.example').write_text('EXAMPLE=1\n')
        self.commit(repo, 'test: add safe template')
        root, _, _ = self.checkout('d1', repo)
        (root / 'node_modules' / 'pkg').mkdir(parents=True)
        (root / 'node_modules' / 'pkg' / 'index.js').write_text('module.exports = 1;\n')
        (root / '.npmrc').write_text('//registry.npmjs.org/:_authToken=synthetic-token\n')
        (root / '.env').write_text('API_SECRET=synthetic-secret\n')
        (root / '.env.local').write_text('LOCAL_TOKEN=synthetic-local\n')
        (root / 'sub').mkdir()
        (root / 'sub' / 'private.key').write_text('SYNTHETIC KEY\n')
        (root / '.aws').mkdir()
        (root / '.aws' / 'credentials').write_text('[default]\naws_secret_access_key=synthetic\n')
        rows = self.remove('d1')
        self.assertEqual([r['kept'] for r in rows], [True])
        self.assertTrue((root / 'node_modules' / 'pkg' / 'index.js').is_file())
        self.assertTrue((root / '.env.example').is_file())
        for gone in ('.npmrc', '.env', '.env.local', 'sub/private.key', '.aws'):
            self.assertFalse((root / gone).exists(), f'{gone} must not persist in kept checkout')

    def test_concurrent_down_snapshot_and_lease_do_not_clobber_newer_dev(self):
        import threading
        repo = self.repository()
        self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        snap_before_dev = DS.snapshot('d1')
        dev_claimed = threading.Event()
        down_done = threading.Event()
        stopped = []

        def newer_dev():
            with DS.lock():
                DS.claim(stage)
                lease = DS.stage_lease(stage)
                lease.__enter__()
            try:
                dev_claimed.set()
                down_done.wait(timeout=5)
            finally:
                lease.__exit__(None, None, None)

        worker = threading.Thread(target=newer_dev)
        worker.start()
        self.assertTrue(dev_claimed.wait(timeout=5))
        with patch('frostline_svc.names', return_value=['metro']), \
                patch('frostline_svc.current', return_value={'state': 'running', 'cwd': str(stage / 'worktree'), 'name': 'metro'}), \
                patch('frostline_svc.stop', side_effect=lambda name, why: stopped.append((name, why))):
            rows_stale_snap = DS.remove('d1', purge=True, generations=snap_before_dev)
            snap_during_lease = DS.snapshot('d1')
            rows_active_lease = DS.remove('d1', purge=True, generations=snap_during_lease)
        down_done.set()
        worker.join(timeout=5)
        self.assertEqual(rows_stale_snap, [])
        self.assertEqual(rows_active_lease, [{'stage': stage.name, 'kept': False, 'skipped_leased': True}])
        self.assertEqual(stopped, [], 'older or concurrent down must not stop a newer dev service')
        self.assertTrue((stage / 'worktree').is_dir(), 'active dev worktree must stay intact')
        self.assertNotIn('kept', DS.read(stage / 'receipt.json'))

    def test_recreated_stage_after_purge_has_new_identity_and_survives_older_purge(self):
        repo = self.repository()
        _, first, _ = self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        stale_snap = DS.snapshot('d1')
        # Another purge removes the stage, then a fresh dev recreates it (also at generation 1) and finishes.
        self.remove('d1', purge=True)
        self.assertFalse(stage.exists())
        _, recreated, _ = self.checkout('d1', repo)
        self.assertEqual(recreated['generation'], 1)
        self.assertNotEqual(recreated['stage_id'], first['stage_id'])
        # Even with no active lease, the older purge's snapshot must never delete the recreated stage.
        self.assertEqual(self.remove('d1', purge=True, generations=stale_snap), [])
        self.assertTrue((stage / 'worktree' / 'source').is_file())

    def test_second_dev_ref_switch_is_refused_while_worktree_lease_is_held(self):
        repo = self.repository()
        root, _, _ = self.checkout('d1', repo)
        stage = DS.checkout_at('d1')
        (repo / 'source').write_text('branch-two\n')
        self.commit(repo, 'test: second commit')
        subprocess.run(['git', '-C', str(repo), 'branch', 'other'], check=True)
        with DS.stage_lease(stage):
            with DS.lock(), self.assertRaises(DS.SourceError):
                DS.checkout('d1', str(repo), 'other', 8 << 20, lambda _: None)
            with DS.lock(), self.assertRaises(DS.SourceError):
                DS.claim(stage)
            with self.assertRaises(DS.SourceError):
                with DS.stage_lease(stage):
                    pass
            self.assertEqual((root / 'source').read_text(), 'code\n', 'leased worktree must not be rewritten')

    def test_keep_scrubs_extended_credential_paths_including_tracked_aws_dir(self):
        repo = self.repository()
        (repo / '.aws').mkdir()
        (repo / '.aws' / 'config').write_text('[default]\nregion = us-east-1\n')
        (repo / '.docker').mkdir()
        (repo / '.docker' / 'README').write_text('tracked docker notes\n')
        self.commit(repo, 'test: tracked aws config and docker readme')
        root, _, _ = self.checkout('d1', repo)
        seeded = (
            'pip.conf',
            '.envrc',
            '.aws/credentials',
            '.pypirc',
            '.docker/config.json',
            '.gem/credentials',
            '.config/gh/hosts.yml',
        )
        for rel in seeded:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('synthetic-secret\n')
        rows = self.remove('d1')
        self.assertEqual([r['kept'] for r in rows], [True])
        for rel in seeded:
            self.assertFalse((root / rel).exists(), f'{rel} must be scrubbed before keeping')
        self.assertTrue((root / '.aws' / 'config').is_file(), 'tracked .aws/config must remain')
        self.assertTrue((root / '.docker' / 'README').is_file(), 'tracked .docker/README must remain')

    def test_partial_eviction_without_receipt_is_counted_and_swept(self):
        repo = self.repository()
        self.checkout('d1', repo)
        self.remove('d1')
        stage = DS.checkout_at('d1')
        # Simulate a partial removal that deleted receipt.json while leaving worktree/ behind.
        (stage / 'receipt.json').unlink()
        self.assertTrue((stage / 'worktree').is_dir())
        with patch.object(DS, 'keep_cap_bytes', return_value=0), \
                patch('frostline_svc.names', return_value=[]):
            with DS.lock():
                dropped = DS.evict_kept()
        self.assertIn(stage.name, dropped)
        self.assertFalse(stage.exists())


class BytesUsed(unittest.TestCase):
    def test_a_file_removed_during_the_walk_holds_nothing_and_is_not_an_error(self):
        """git removes its index.lock while a checkout's size is read: the walk listed it, the lstat found it gone"""
        d = Path(tempfile.mkdtemp(prefix='fl-bu-'))
        self.addCleanup(shutil.rmtree, d, True)
        (d / 'a').write_bytes(b'x' * 100)
        (d / 'gone').write_bytes(b'y' * 50)
        (d / 'sub').mkdir()
        (d / 'sub' / 'b').write_bytes(b'z' * 7)
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if Path(path).name == 'gone':
                raise FileNotFoundError(path)
            return real(path, *args, **kwargs)

        with patch.object(os, 'lstat', lstat):
            self.assertEqual(DS.bytes_used(d), 107)


if __name__ == '__main__':
    unittest.main()
