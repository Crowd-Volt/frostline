"""canon4.33 L4-0184: `frostline data clear` (and up/relaunch/test --clear-state) resets an app's first-run state like
`simctl uninstall` + install on a Mac — everything except the keychain; --keychain also deletes the keychain; a group
container another installed app on the device also uses is kept (warned) unless --force. Frostline keeps each app's saved
data in <state>/appdata/<device>/<bundle id>/home (its /Users/runner home), so this tests app_data_clear on that layout."""
import ast
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


def _load(names):
    tree = ast.parse((HERE.parent / 'frostline_core.py').read_text())
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    consts = [n for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id in ('KEYCHAIN_REL', 'SYSTEM_GROUP_CONTAINER') for t in n.targets)]
    ns = {'os': os, 'json': __import__('json'), 'time': __import__('time'), 'shutil': shutil, 'Path': Path}
    exec(compile(ast.Module(body=fns + consts, type_ignores=[]), 'frostline.py', 'exec'), ns)
    return ns


def _seed_home(store, groups=(), keychain=True):
    """A typical saved application home: Documents, Library/{Preferences,Caches,Group Containers}, tmp, and (opt.) the keychain."""
    home = store / 'home'
    (home / 'Documents').mkdir(parents=True)
    (home / 'Documents/note.txt').write_text('data')
    (home / 'Library/Preferences').mkdir(parents=True)
    (home / 'Library/Preferences/com.example.app.plist').write_text('defaults')
    (home / 'Library/Preferences/group.com.example.shared.plist').write_text('group-defaults')
    (home / 'Library/Caches').mkdir(parents=True)
    (home / 'Library/Caches/com.example.app').mkdir(parents=True)
    (home / 'tmp').mkdir(parents=True)
    (home / 'tmp/scratch').write_text('tmp')
    for g in groups:
        gc = home / 'Library/Group Containers' / g
        (gc / 'Library/Preferences').mkdir(parents=True)
        (gc / 'Main.sqlite').write_text('group-data')
    if keychain:
        (home / 'Library/Keychains').mkdir(parents=True)
        (home / 'Library/Keychains/keychain-2-debug.db').write_text('kdb')
        (home / 'Library/Keychains/keychain-2-debug.db-wal').write_text('kwal')
    return home


class DataClearTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'app_data_clear', '_home_group_ids', '_shared_group_ids'})

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_clear_keeps_keychain_and_resets_the_rest(self):
        # canon4.35: keychain=False is --keep-keychain (the default clear removes the keychain, as 4.34's did)
        store = self.d / 'appdata/default/com.example.app'
        home = _seed_home(store, groups=['group.com.example.shared'])
        out = self.ns['app_data_clear'](store, keychain=False)
        self.assertTrue(out['cleared'], out)
        self.assertEqual(out['keychain'], 'kept')
        self.assertIn('Library/Keychains', out.get('kept', []))
        # keychain survives
        self.assertEqual((home / 'Library/Keychains/keychain-2-debug.db').read_text(), 'kdb')
        self.assertEqual((home / 'Library/Keychains/keychain-2-debug.db-wal').read_text(), 'kwal')
        # everything else is a fresh install
        self.assertFalse((home / 'Documents').exists())
        self.assertFalse((home / 'Library/Preferences/com.example.app.plist').exists())
        self.assertFalse((home / 'Library/Preferences/group.com.example.shared.plist').exists())
        self.assertFalse((home / 'Library/Caches').exists())
        self.assertFalse((home / 'Library/Group Containers/group.com.example.shared').exists())
        self.assertFalse((home / 'tmp').exists())

    def test_default_clear_removes_the_keychain(self):
        store = self.d / 'appdata/default/com.example.app'
        home = _seed_home(store)
        out = self.ns['app_data_clear'](store)
        self.assertEqual(out['keychain'], 'removed')
        self.assertFalse((home / 'Library/Keychains').exists())

    def test_clear_with_keychain_removes_everything(self):
        store = self.d / 'appdata/default/com.example.app'
        _seed_home(store, groups=['group.com.example.shared'])
        out = self.ns['app_data_clear'](store, keychain=True)
        self.assertTrue(out['cleared'], out)
        self.assertEqual(out['keychain'], 'removed')
        self.assertFalse(store.exists())

    def test_no_saved_data(self):
        out = self.ns['app_data_clear'](self.d / 'appdata/default/com.missing')
        self.assertFalse(out['cleared'])
        self.assertEqual(out['why'], 'no saved data')

    def test_shared_group_is_kept_unless_force(self):
        a = self.d / 'appdata/default/com.example.a'
        b = self.d / 'appdata/default/com.example.b'
        _seed_home(a, groups=['group.com.example.shared'])
        _seed_home(b, groups=['group.com.example.shared'])
        out = self.ns['app_data_clear'](a)
        self.assertTrue(out['cleared'], out)
        self.assertEqual(out['shared']['groups'], ['group.com.example.shared'])
        # the shared group container survives for the other app, with a warning
        self.assertTrue((a / 'home/Library/Group Containers/group.com.example.shared/Main.sqlite').exists())
        # the other app is untouched
        self.assertTrue((b / 'home/Library/Group Containers/group.com.example.shared/Main.sqlite').exists())
        # --force deletes it (and only this app's copy)
        out2 = self.ns['app_data_clear'](a, force=True)
        self.assertTrue(out2['cleared'], out2)
        self.assertEqual(out2['shared']['deleted'], ['group.com.example.shared'])
        self.assertFalse((a / 'home/Library/Group Containers').exists())
        self.assertTrue((b / 'home/Library/Group Containers/group.com.example.shared/Main.sqlite').exists())

    def test_not_shared_group_is_deleted(self):
        a = self.d / 'appdata/default/com.example.a'
        _seed_home(a, groups=['group.com.example.own'])
        out = self.ns['app_data_clear'](a)
        self.assertTrue(out['cleared'], out)
        self.assertNotIn('shared', out)
        self.assertFalse((a / 'home/Library/Group Containers/group.com.example.own').exists())


if __name__ == '__main__':
    unittest.main()
