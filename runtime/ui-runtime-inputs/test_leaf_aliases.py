"""lab 2 C156: owned synthetic filesystem tests for leaf_aliases.py (no Apple bytes).
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_leaf_aliases.py'.
"""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('leaf_aliases', Path(__file__).with_name('leaf_aliases.py'))
leaf_aliases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leaf_aliases)


class LeafAliasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.view = root / 'view'
        lib = self.view / 'usr/lib'
        lib.mkdir(parents=True)
        (lib / 'libobjc.A.dylib').write_bytes(b'objc')
        os.symlink('libobjc.A.dylib', lib / 'libobjc.dylib')            # the runtime's genuine alias
        (lib / 'libz.1.dylib').write_bytes(b'z')
        os.symlink('libz.1.dylib', lib / 'libz.dylib')
        os.symlink('missing.dylib', lib / 'libdangling.dylib')          # dangling: never linked
        (lib / 'notes.txt').write_bytes(b'')                            # not a dylib: never linked
        (lib / 'system').mkdir()
        self.prefix = root / 'prefix'
        (self.prefix / 'usr/lib').mkdir(parents=True)
        (self.prefix / 'usr/lib/libobjc-trampolines.dylib').write_bytes(b'prefix copy')
        (lib / 'libobjc-trampolines.dylib').write_bytes(b'view copy')
        self.root = leaf_aliases.SYSTEM_ROOT + str(self.view)

    def tearDown(self):
        self.tmp.cleanup()

    def test_links_view_dylibs_as_host_paths_and_keeps_prefix_names(self):
        out = leaf_aliases.link(self.prefix, self.root)
        self.assertEqual(out['state'], 'linked')
        self.assertEqual(out['linked'], 4)   # libobjc.A, libobjc, libz.1, libz
        self.assertEqual(out['kept_prefix_names'], ['libobjc-trampolines.dylib'])
        link = self.prefix / 'usr/lib/libobjc.dylib'
        self.assertEqual(os.readlink(link), leaf_aliases.SYSTEM_ROOT + str(self.view / 'usr/lib/libobjc.dylib'))
        self.assertEqual((self.prefix / 'usr/lib/libobjc-trampolines.dylib').read_bytes(), b'prefix copy')
        self.assertFalse(os.path.lexists(self.prefix / 'usr/lib/libdangling.dylib'))
        self.assertFalse(os.path.lexists(self.prefix / 'usr/lib/notes.txt'))
        self.assertEqual(out['pinned_aliases']['libobjc.dylib'],
                         {'view_link': 'libobjc.A.dylib', 'expected': 'libobjc.A.dylib', 'genuine': True, 'linked': True})

    def test_switch_cache_and_missing_root_link_nothing(self):
        self.assertEqual(leaf_aliases.link(self.prefix, self.root, enabled=False)['state'], 'disabled')
        self.assertEqual(leaf_aliases.link(self.prefix, self.root, cached=True)['state'], 'skipped')
        self.assertEqual(leaf_aliases.link(self.prefix, '')['state'], 'skipped')
        self.assertEqual(sorted(p.name for p in (self.prefix / 'usr/lib').iterdir()), ['libobjc-trampolines.dylib'])


if __name__ == '__main__':
    unittest.main()
