"""canon 4.37.1 (lab 3 v122): dyld_cache.prune keeps this launch's generation and the rollback kit's, then newest-first.
Offline: fake generation directories, fake kits, no cache bytes."""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

STACK = Path(__file__).resolve().parents[2]
# canon: the provider sits next to stack/ in the lab tree and in a kit (frostline/runtime/...), two levels up in the repo
SRC = next((p for p in (STACK.parent / 'frostline/runtime/ui-runtime-inputs/dyld_cache.py',
                        STACK.parents[1] / 'runtime/ui-runtime-inputs/dyld_cache.py') if p.is_file()), None)
if SRC is None:
    raise unittest.SkipTest('dyld_cache.py not found next to this stack')
spec = importlib.util.spec_from_file_location('dyld_cache_prune', SRC)
DC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(DC)


def gen_key(i):
    return ('%x' % i) * 64


class PruneRollback(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.root = self.base / 'state/protected/dyld'
        self.root.mkdir(parents=True)
        now = time.time()
        for i in range(1, 5):   # four differently keyed generations: 1 oldest ... 4 newest
            d = self.root / gen_key(i)
            d.mkdir()
            (d / 'receipt.json').write_text('{}')
            os.utime(d, (now - 1000 * (5 - i), now - 1000 * (5 - i)))
        self.kits = {}
        for name, i in (('kit1', 1), ('kit2', 2), ('kit3', 3), ('kit4', 4)):
            home = self.base / name
            home.mkdir()
            (home / 'KIT-MANIFEST.sha256').write_text('manifest of %s\n' % name)
            self.kits[name] = home
            DC.note_kit(self.root, gen_key(i), home)

    def tearDown(self):
        self.td.cleanup()

    def left(self):
        return sorted(p.name for p in self.root.iterdir() if p.is_dir())

    def test_rollback_kit_generation_survives_four_keys(self):
        # kit4 is current (newest generation); the rollback target is kit1, whose generation is the oldest
        with patch.dict(os.environ, {DC.ROLLBACK_ENV: str(self.kits['kit1'])}):
            removed = DC.prune(self.root, gen_key(4))
        self.assertEqual(self.left(), sorted([gen_key(1), gen_key(3), gen_key(4)]))
        self.assertEqual(removed, [gen_key(2)])

    def test_rollback_found_after_a_rename(self):
        # the installer renames /opt/frostline to /opt/frostline.prev: the id is the manifest's, not the path
        renamed = self.base / 'frostline.prev'
        self.kits['kit2'].rename(renamed)
        with patch.dict(os.environ, {DC.ROLLBACK_ENV: str(renamed)}):
            DC.prune(self.root, gen_key(4))
        self.assertIn(gen_key(2), self.left())
        self.assertEqual(len(self.left()), 3)

    def test_without_rollback_kit_newest_three(self):
        with patch.dict(os.environ, {DC.ROLLBACK_ENV: ''}):
            DC.prune(self.root, gen_key(4))
        self.assertEqual(self.left(), sorted([gen_key(2), gen_key(3), gen_key(4)]))

    def test_kill_switch_restores_newest_only(self):
        with patch.dict(os.environ, {DC.ROLLBACK_ENV: str(self.kits['kit1']), 'FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK': '0'}):
            DC.prune(self.root, gen_key(4))
        self.assertEqual(self.left(), sorted([gen_key(2), gen_key(3), gen_key(4)]))

    def test_current_key_kept_even_when_oldest(self):
        with patch.dict(os.environ, {DC.ROLLBACK_ENV: str(self.kits['kit2'])}):
            DC.prune(self.root, gen_key(1))
        self.assertEqual(self.left(), sorted([gen_key(1), gen_key(2), gen_key(4)]))

    def test_rollback_paths_found_from_the_state_root(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(DC.ROLLBACK_ENV, None)
            os.environ.pop('FROSTLINE_STATE', None)
            paths = DC.rollback_kit_paths(self.root / gen_key(4))
        self.assertIn(Path('/opt/frostline.prev'), paths)
        self.assertIn((self.base / 'state').resolve() / 'kits' / 'prev', paths)

    def test_a_versioned_install_keeps_the_cache_of_the_kit_before(self) -> None:
        # install.sh keeps each kit in PREFIX-kits/<release>-<content sha> and links `prev` there to the one before
        (self.base / 'prev').symlink_to(self.kits['kit1'])
        with patch.dict(os.environ, {}, clear=False), patch.object(DC, '_this_kit', return_value=self.kits['kit4']):
            os.environ.pop(DC.ROLLBACK_ENV, None)
            os.environ.pop('FROSTLINE_STATE', None)
            removed = DC.prune(self.root, gen_key(4))
        self.assertEqual(self.left(), sorted([gen_key(1), gen_key(3), gen_key(4)]))
        self.assertEqual(removed, [gen_key(2)])

    def test_a_folder_called_prev_that_is_no_kit_protects_nothing(self) -> None:
        # nothing was replaced yet: no link, or one whose kit is gone
        for target in (None, self.base / 'gone'):
            with self.subTest(target=target), patch.object(DC, '_this_kit', return_value=self.kits['kit4']):
                if target:
                    (self.base / 'prev').symlink_to(target)
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(DC.ROLLBACK_ENV, None)
                    os.environ.pop('FROSTLINE_STATE', None)
                    self.assertEqual(DC.protected_keys(self.root), set())

    def test_a_kit_keeps_the_record_of_the_keys_it_admitted(self) -> None:
        # `frostline_store.py prune` keeps every published cache an installed kit admitted, not only its last
        home = self.kits['kit1']
        for i in (2, 3, 2, 4):
            DC.note_kit(self.root, gen_key(i), home)
        entry = json.loads((self.root / DC.KITS_FILE).read_text())[DC.kit_id(home)]
        self.assertEqual(entry['keys'], [gen_key(4), gen_key(2), gen_key(3)])

    def test_note_kit_never_raises(self):
        self.assertIsNone(DC.note_kit(self.base / 'missing-root', gen_key(4), self.base / 'not-a-kit'))
        self.assertIsNone(DC.note_kit(self.root, gen_key(4), self.base / 'not-a-kit'))
        record = json.loads((self.root / DC.KITS_FILE).read_text())
        self.assertEqual(len(record), 4)


if __name__ == '__main__':
    unittest.main()
