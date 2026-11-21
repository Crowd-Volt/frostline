import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_devsource as DS


class DevSource(unittest.TestCase):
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

    def repository(self):
        repo = self.root / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        (repo / 'source').write_bytes(b'x' * 1_500_000)
        subprocess.run(['git', '-C', str(repo), 'add', 'source'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'test: fixture'], check=True)
        return repo

    def test_fetch_is_pinned_visible_reused_and_bounded(self):
        repo = self.repository()
        with DS.lock(), self.assertRaises(DS.SourceError) as error:
            DS.checkout('d1', str(repo), 'main', 1 << 20, lambda line: None)
        self.assertGreater(error.exception.details['size_bytes'], 1 << 20)
        self.assertFalse(DS.checkout_at('d1').exists())
        shown = []
        with DS.lock():
            path, receipt, reused = DS.checkout('d1', str(repo), 'main', 4 << 20, shown.append)
            again, other, reused_next = DS.checkout('d1', str(repo), 'main', 4 << 20, shown.append)
        self.assertEqual((again, other, reused, reused_next), (path, dict(receipt, session=None, generation=2), False, True))
        self.assertEqual(DS.visible('d1')['commit'], receipt['commit'])
        self.assertEqual(receipt['commit'], subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip())
        self.assertTrue(any('fetch --depth=1' in command for command in shown))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o700)
        with patch('frostline_svc.names', return_value=[]):
            self.assertTrue(DS.remove('d1')[0]['kept'])   # a plain down keeps the checkout for the next dev
        self.assertTrue(path.exists())
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1', purge=True)   # down --purge removes it
        self.assertFalse(path.exists())

    def test_changed_output_invalidates_prepare_receipt(self):
        src = self.root / 'source'
        binary = self.root / 'output'
        src.write_text('input')
        binary.write_text('first')
        entry = {'run': ['/bin/true'], 'inputs': ['source'], 'outputs': ['output']}
        key, digest, skip = DS.preparation(self.root, entry, [], None)
        self.assertFalse(skip)
        prior = {'key': key, 'outputs': digest}
        self.assertTrue(DS.preparation(self.root, entry, [], prior)[2])
        binary.write_text('changed')
        self.assertFalse(DS.preparation(self.root, entry, [], prior)[2])

    def test_credentials_are_refused_before_any_fetch(self):
        for url in ('https://token@example.com/private', 'ssh://user:token@example.com/x',
                    'https://example.com/x?token=value', 'ext::something'):
            with self.assertRaises(DS.SourceError):
                DS.safe_repo(url)
