"""canon4.33 L4-0184: `frostline data clear` (and up/relaunch/test --clear-state) resets an app's first-run state like
`simctl uninstall` + install on a Mac — everything except the keychain; --keychain also deletes the keychain; a group
container another installed app on the device also uses is kept (warned) unless --force. Frostline keeps each app's saved
data in <state>/appdata/<device>/<bundle id>/home (its /Users/runner home), so this tests app_data_clear on that layout."""
import ast
import contextlib
import os
import shutil
import stat
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


def _load(names):
    tree = ast.parse((HERE.parent / 'frostline_core.py').read_text())
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    consts = [n for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id in ('KEYCHAIN_REL', 'SYSTEM_GROUP_CONTAINER') for t in n.targets)]
    ns = {'os': os, 'contextlib': contextlib, 'json': __import__('json'), 'time': __import__('time'), 'shutil': shutil, 'Path': Path, 'stat': stat,
          'OA': __import__('frostline_openat')}   # on the path _scratch puts the tools on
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
        self.ns = _load({'app_data_clear', '_home_group_ids', '_shared_group_ids', '_store_dir'})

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

    def test_a_phone_in_use_keeps_the_caches_it_uses_where_they_lie(self) -> None:
        """relaunch --clear-state on a running phone: its trustd has the list open in the store, so that very folder stays, at its place"""
        for keychain in (True, False):
            store = self.d / f'appdata/default/com.example.{keychain}'
            home = _seed_home(store)
            (store / 'geo-cache/trustd').mkdir(parents=True)
            with open(store / 'geo-cache/trustd/valid.sqlite3', 'w+') as trustd:
                trustd.write('list')
                trustd.flush()
                out = self.ns['app_data_clear'](store, keychain=keychain, in_use=True)
                self.assertTrue(out['cleared'])
                now = os.stat(store / 'geo-cache/trustd/valid.sqlite3')
                self.assertEqual((now.st_ino, now.st_nlink), (os.fstat(trustd.fileno()).st_ino, 1))
            self.assertEqual((home / 'Library/Keychains').exists(), not keychain)
            self.assertFalse((home / 'Documents').exists())
            self.assertEqual(sorted(p.name for p in store.iterdir()), ['geo-cache'] if keychain else ['geo-cache', 'home'])
            self.assertTrue(self.ns['app_data_clear'](store)['cleared'])   # and without a phone it goes with the rest
            self.assertFalse(store.exists())

    def test_clear_with_keychain_removes_everything(self):
        store = self.d / 'appdata/default/com.example.app'
        _seed_home(store, groups=['group.com.example.shared'])
        out = self.ns['app_data_clear'](store, keychain=True)
        self.assertTrue(out['cleared'], out)
        self.assertEqual(out['keychain'], 'removed')
        self.assertFalse(store.exists())

    def test_clear_takes_the_app_s_own_caches_and_leaves_the_others(self) -> None:
        # the app's map and trust caches are in its store (appdata.geo_cache): a clear erases them with the rest, as erasing an
        # app's data on a simulator removes its caches; another app's on the same device stay
        store, other = self.d / 'appdata/default/com.example.app', self.d / 'appdata/default/com.example.other'
        for s in (store, other):
            _seed_home(s)
            (s / 'geo-cache/trustd').mkdir(parents=True)
            (s / 'geo-cache/trustd/valid.sqlite3').write_text('valid')
        for keychain in (False, True):
            with self.subTest(keychain=keychain):
                (store / 'geo-cache/trustd').mkdir(parents=True, exist_ok=True)
                self.assertTrue(self.ns['app_data_clear'](store, keychain=keychain)['cleared'])
                self.assertFalse((store / 'geo-cache').exists())
                self.assertEqual((other / 'geo-cache/trustd/valid.sqlite3').read_text(), 'valid')

    def test_a_clear_takes_what_the_app_closed_or_nested_very_deep(self) -> None:
        """a phone writes its caches in the store itself: a folder of mode 000 there, or folders nested deeper than Python goes, leave
        nothing behind, and nothing a link names is touched"""
        store, outside = self.d / 'appdata/default/com.example.app', self.d / 'outside'
        outside.mkdir()
        (outside / 'file').write_text('mine')
        _seed_home(store)
        kept = store / 'geo-cache/trustd'
        (kept / 'closed/more').mkdir(parents=True)
        (kept / 'closed/more/list').write_text('list')
        (kept / 'link').symlink_to(outside)
        (kept / 'closed/link').symlink_to(outside / 'file')
        at = os.open(kept, os.O_RDONLY)
        for _ in range(1200):
            os.mkdir('d', dir_fd=at)
            at, above = os.open('d', os.O_RDONLY, dir_fd=at), at
            os.close(above)
        os.fchmod(at, 0)
        os.close(at)
        for part in ('closed/more', 'closed', '.'):
            (kept / part).chmod(0)
        self.assertTrue(self.ns['app_data_clear'](store)['cleared'])
        self.assertEqual([p.name for p in store.parent.iterdir() if p.name.startswith('.') and not p.name.endswith('.lock')], [])
        self.assertFalse(store.exists())
        self.assertEqual((outside / 'file').read_text(), 'mine')

    def test_an_emptied_folder_keeps_what_cannot_go_and_ends_in_time(self) -> None:
        import frostline_openat as openat
        top = self.d / 'top'
        for k in range(3):
            (top / f'a/{k}/b').mkdir(parents=True)
            (top / f'a/{k}/b/file').write_text('12345')
        fd = os.open(top, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertEqual((openat.empty_folder(fd, seconds=-1), os.listdir(top)), (0, ['a']))
        rmdir = os.rmdir
        with mock.patch.object(openat.os, 'rmdir', side_effect=lambda name, **at: rmdir(name, **at) if name != 'a' else os.stat('gone')):
            self.assertEqual((openat.empty_folder(fd), os.listdir(top)), (15, ['a']))
        self.assertEqual((openat.empty_folder(fd), os.listdir(top)), (0, []))

    def test_a_gentle_removal_waits_and_goes_in_the_order_of_the_disk(self) -> None:
        import frostline_openat as openat
        top = self.d / 'top'
        top.mkdir()
        for k in range(200):
            (top / f'{k * 7919 % 1000:03}').write_text('')
        lie = sorted((p.stat().st_ino, p.name) for p in top.iterdir())
        now, gone, waited, unlink = [0.0], [], [], os.unlink

        def slow(name: str, **at: int) -> None:   # a file takes 10 ms
            now[0] += 0.01
            gone.append(name)
            unlink(name, **at)

        def sleep(seconds: float) -> None:
            waited.append(round(seconds, 3))
            now[0] += seconds
        fd = os.open(top, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with mock.patch.object(openat.os, 'unlink', slow), mock.patch.object(openat.time, 'sleep', sleep), \
                mock.patch.object(openat.time, 'monotonic', lambda: now[0]):
            openat.empty_folder(fd, rest=9)
        self.assertEqual((gone, os.listdir(top)), ([name for _, name in lie], []))
        self.assertAlmostEqual(sum(waited), 2.0 * 9, delta=0.5)   # 200 files of 10 ms
        self.assertLessEqual(max(waited), 0.31)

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

    def test_a_saved_link_to_another_folder_is_not_moved_through(self) -> None:
        """the saved home keeps the app's links as links: one at Library, Keychains or a group container is not followed, so
        the folder it names (another app's store, a host folder) keeps its files"""
        for what in ('Library, absolute', 'Library, up and out', 'Keychains', 'group'):
            with self.subTest(what=what):
                self.d = Path(scratch_dir(self.addCleanup))
                a = self.d / 'appdata/default/com.example.a'
                b = self.d / 'appdata/default/com.example.b'
                home = _seed_home(a, groups=['group.com.example.shared'], keychain=False)
                _seed_home(b, groups=['group.com.example.shared'])
                other = b / 'home/Library'
                if what.startswith('Library'):
                    shutil.rmtree(home / 'Library')
                    os.symlink(other if what.endswith('absolute') else os.path.relpath(other, home), home / 'Library')
                elif what == 'Keychains':
                    os.symlink(other / 'Keychains', home / 'Library/Keychains')
                else:
                    shutil.rmtree(home / 'Library/Group Containers/group.com.example.shared')
                    os.symlink(other / 'Group Containers/group.com.example.shared', home / 'Library/Group Containers/group.com.example.shared')
                before = sorted(str(p.relative_to(b)) for p in b.rglob('*'))
                out = self.ns['app_data_clear'](a, keychain=False)
                self.assertTrue(out['cleared'], out)
                self.assertEqual(sorted(str(p.relative_to(b)) for p in b.rglob('*')), before)
                self.assertEqual((other / 'Keychains/keychain-2-debug.db').read_text(), 'kdb')
                self.assertNotIn('Library/Keychains', out.get('kept', []))
                self.assertFalse(os.path.lexists(home / 'Library/Keychains'))

    def test_a_kept_entry_is_moved_back_by_folder_fd(self) -> None:
        """the kept keychain is moved back below the aside store's own folders: a Library that is a link when the move runs
        (here every saved-folder check passes) is not followed, so the folder it names keeps its files"""
        self.ns['_store_dir'] = lambda store, rel: True
        a = self.d / 'appdata/default/com.example.a'
        b = self.d / 'appdata/default/com.example.b'
        home = _seed_home(a, keychain=False)
        _seed_home(b)
        shutil.rmtree(home / 'Library')
        os.symlink(b / 'home/Library', home / 'Library')
        before = sorted(str(p.relative_to(b)) for p in b.rglob('*'))
        self.ns['app_data_clear'](a, keychain=False)
        self.assertEqual(sorted(str(p.relative_to(b)) for p in b.rglob('*')), before)
        self.assertEqual((b / 'home/Library/Keychains/keychain-2-debug.db').read_text(), 'kdb')


if __name__ == '__main__':
    unittest.main()


class RelaunchClearShowsTheNewStore(unittest.TestCase):
    """a relaunch --clear-state renames the store aside on the host: the device's tree is shown the store now at its name
    before the relaunch is asked for, so the new generation's saves land in it"""

    def test_the_cleared_store_is_shown_again_before_the_request(self) -> None:
        import time as time_mod
        from types import SimpleNamespace
        from typing import cast

        from frostline_commands import lifecycle

        class Asked(Exception):
            pass

        events: list[tuple] = []
        asked: dict = {}
        store = '/st/appdata/d1/com.example.app'
        s = {'id': 's1', 'prefix': '/st/dn-0123abcd/p', 'app_data': {'store': store}}

        def control_write(fd: int, name: str, body: dict) -> None:
            events.append(('request', name))
            asked.update(body)
            raise Asked

        with tempfile.TemporaryDirectory() as tmp:
            host = SimpleNamespace(
                _generation=lambda fr: 1,
                app_pid=lambda s: 42,
                time=time_mod,
                G=None,
                control_dir=lambda run: (os.open(tmp, os.O_RDONLY), Path(tmp)),
                read_session=lambda: dict(s),
                write_session=lambda cur, fields=None, expect=None: True,
                RELAUNCH_DEFAULT_RESET=set(),
                _clear_keychain=lambda a: True,
                app_data_clear=lambda p, **k: events.append(('clear', str(p), k['in_use'])) or {'cleared': True},
                claim_shown=lambda d, p: [('appdata', 'd1/com.example.app'), ('appdata', 'd1/.com.example.app.lock')]
                if d is None and str(p) == store else [('wrong', str(d))],
                show_to_tree=lambda sess, shown: events.append(('show', sess['prefix'], *shown)),
                control_write=control_write,
            )
            run = lifecycle._RelaunchRun(s, Path(tmp))
            relaunch = cast(Callable[..., object], lifecycle._relaunch)
            with self.assertRaises(Asked):
                relaunch(host, s, SimpleNamespace(clear_state=True, app=None), Path(tmp), Path(tmp), run)
            self.assertNotIn('forget_scene', asked)   # a person's own relaunch
            del events[1:-1]
            with self.assertRaises(Asked):
                relaunch(host, s, SimpleNamespace(clear_state=True, app=None, forget_scene=True), Path(tmp), Path(tmp), run)
            self.assertIs(asked['forget_scene'], True)   # the first one of a test run
            del events[:2]
        self.assertEqual(events, [
            ('clear', store, True),
            ('show', '/st/dn-0123abcd/p', ('appdata', 'd1/com.example.app'), ('appdata', 'd1/.com.example.app.lock')),
            ('request', 'frostline-relaunch-2.req'),
        ])
