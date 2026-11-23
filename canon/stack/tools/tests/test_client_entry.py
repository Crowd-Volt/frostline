"""r28: frostline_client.py is a small entry point that imports its code from a bytecode cache the caller owns, so a command no
longer compiles the whole client on every call. `import frostline_client` still gives the client's own module."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


class ClientEntry(unittest.TestCase):
    def test_the_entry_is_small_and_the_module_name_returns_the_client(self):
        self.assertLess(len((HERE / 'frostline_client.py').read_text().splitlines()), 140)
        sys.path.insert(0, str(HERE))
        try:
            import frostline_client as C
            import frostline_client_main as M
        finally:
            sys.path.remove(str(HERE))
        self.assertIs(C, M)
        self.assertTrue(callable(C.main))

    def test_the_cache_folder_is_private_and_holds_the_clients_bytecode(self):
        with tempfile.TemporaryDirectory() as t:
            # the entry's folder is /var/tmp/frostline-pyc-UID: test the same logic on a path of our own
            src = (HERE / 'frostline_pyc.py').read_text().replace('f"/var/tmp/frostline-pyc-{uid}"', repr(t + '/pyc-') + ' + str(uid)')
            entry = Path(t) / 'entry'
            entry.mkdir()
            (entry / 'frostline_client.py').write_text((HERE / 'frostline_client.py').read_text())
            (entry / 'frostline_pyc.py').write_text(src)
            (entry / 'frostline_client_main.py').write_text('import sys\ndef entry():\n    print(sys.pycache_prefix)\n')
            r = subprocess.run([sys.executable, '-B', str(entry / 'frostline_client.py')], capture_output=True, text=True,
                               env={k: v for k, v in os.environ.items() if k != 'FROSTLINE_NO_PYCACHE'}, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            prefix = Path(r.stdout.strip())
            base = Path(t) / ('pyc-%d' % os.getuid())
            self.assertEqual(prefix.parent, base)
            self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o700)
            self.assertEqual(base.stat().st_uid, os.getuid())
            # the next run writes the module's bytecode there
            subprocess.run([sys.executable, '-B', str(entry / 'frostline_client.py')], capture_output=True, text=True, timeout=60,
                           env={k: v for k, v in os.environ.items() if k != 'FROSTLINE_NO_PYCACHE'})
            self.assertTrue(list(prefix.rglob('frostline_client_main*.pyc')))
            # a kit that is no longer installed: its folder is removed when a new one is made
            stale = base / 'old-key'
            stale.mkdir()
            (entry / 'frostline_client_main.py').write_text('def entry():\n    pass\n')
            os.utime(entry, None)
            (entry / 'x').write_text('')   # changes the folder's ctime: a new key
            subprocess.run([sys.executable, '-B', str(entry / 'frostline_client.py')], capture_output=True, text=True, timeout=60,
                           env={k: v for k, v in os.environ.items() if k != 'FROSTLINE_NO_PYCACHE'})
            self.assertFalse(stale.exists())

    # ---- r29: the folder must be exactly 0700 and the caller's own at both levels; checked-hash pycs; one warning, once ----
    def _entry(self, t, main_src, fake_uid=False):
        """An entry in t/entry using t/pyc-UID as its cache folder and t/xdg as the caller's cache folder."""
        src = (HERE / 'frostline_pyc.py').read_text().replace('f"/var/tmp/frostline-pyc-{uid}"', repr(t + '/pyc-') + ' + str(uid)')
        if fake_uid:
            src = src.replace('uid = os.getuid()', 'uid = os.getuid() + 4242')   # every folder made by the real user looks foreign
        entry = Path(t) / 'entry'
        entry.mkdir(exist_ok=True)
        (entry / 'frostline_client.py').write_text((HERE / 'frostline_client.py').read_text())
        (entry / 'frostline_pyc.py').write_text(src)
        (entry / 'frostline_client_main.py').write_text(main_src)
        env = {k: v for k, v in os.environ.items() if k not in ('FROSTLINE_NO_PYCACHE', 'XDG_CACHE_HOME')}
        env['XDG_CACHE_HOME'] = t + '/xdg'
        return entry, env

    def _run(self, entry, env, **kw):
        return subprocess.run([sys.executable, '-B', str(entry / 'frostline_client.py')], capture_output=True, text=True, env=env, timeout=60, **kw)

    PRINT = 'import sys\ndef entry():\n    print(repr(sys.pycache_prefix))\n'

    def test_no_cache_when_the_folder_is_not_ours_or_a_link_or_open_to_others(self):
        with tempfile.TemporaryDirectory() as t:
            entry, env = self._entry(t, self.PRINT)
            base = Path(t) / ('pyc-%d' % os.getuid())
            for mode in (0o755, 0o770, 0o500, 0o750):   # open to others, or not exactly 0700: not used
                base.mkdir(mode=mode)
                base.chmod(mode)
                r = self._run(entry, env)
                self.assertEqual(r.stdout.strip(), 'None', (oct(mode), r.stderr))
                base.chmod(0o700)
                base.rmdir()
            os.symlink(t, base)   # a link: not used
            r = self._run(entry, env)
            self.assertEqual(r.stdout.strip(), 'None', r.stderr)
            os.unlink(base)
            r = self._run(entry, dict(env, FROSTLINE_NO_PYCACHE='1'))
            self.assertEqual(r.stdout.strip(), 'None', r.stderr)
            self.assertFalse(base.exists())   # opted out: nothing is made

    def test_a_planted_folder_of_another_user_is_not_used_and_is_said_once(self):
        with tempfile.TemporaryDirectory() as t:
            # every folder this user makes looks like another user's to the entry: the planted-folder case, as a plain user
            entry, env = self._entry(t, self.PRINT, fake_uid=True)
            r = self._run(entry, env)
            self.assertEqual(r.stdout.strip(), 'None', r.stderr)
            self.assertIn('not using the bytecode cache', r.stderr)
            self.assertIn('mode 0700, owned by you', r.stderr)
            again = self._run(entry, env)
            self.assertEqual(again.stdout.strip(), 'None')
            self.assertEqual(again.stderr, '', 'said once, not on every command')
            # nothing was written inside the foreign folder, and no stale key folders were removed from it
            planted = Path(t) / ('pyc-%d' % (os.getuid() + 4242))
            self.assertTrue(planted.is_dir())
            self.assertEqual(list(planted.iterdir()), [])

    def test_a_planted_key_folder_is_not_used(self):
        with tempfile.TemporaryDirectory() as t:
            entry, env = self._entry(t, self.PRINT)
            self._run(entry, env)   # makes the base and the key folder
            base = Path(t) / ('pyc-%d' % os.getuid())
            (key,) = list(base.iterdir())
            key.chmod(0o755)
            r = self._run(entry, env)
            self.assertEqual(r.stdout.strip(), 'None', r.stderr)
            key.chmod(0o700)
            shutil.rmtree(key)
            os.symlink(t, key)   # the key folder is a link to somewhere else
            r = self._run(entry, env)
            self.assertEqual(r.stdout.strip(), 'None', r.stderr)
            os.unlink(key)
            r = self._run(entry, env)   # fixed: used again, and the warning marker is gone so a later problem is said again
            self.assertNotEqual(r.stdout.strip(), 'None', r.stderr)
            self.assertFalse((Path(t) / 'xdg' / 'frostline' / 'pyc-warned').exists())

    def test_the_cached_files_are_checked_hash_pycs(self):
        with tempfile.TemporaryDirectory() as t:
            entry, env = self._entry(t, 'import helper_mod\ndef entry():\n    print(helper_mod.VALUE)\n')
            (entry / 'helper_mod.py').write_text('VALUE = "one1"\n')
            self.assertEqual(self._run(entry, env).stdout.strip(), 'one1')
            base = Path(t) / ('pyc-%d' % os.getuid())
            pycs = list(base.rglob('helper_mod*.pyc')) + list(base.rglob('frostline_client_main*.pyc'))
            self.assertEqual(len(pycs), 2, pycs)
            for pyc in pycs:
                flags = int.from_bytes(pyc.read_bytes()[4:8], 'little')
                self.assertEqual(flags, 0b11, pyc)   # hash based, checked against the source
            # the same size and the same modification time, different text: a timestamp pyc would run the old code
            src = entry / 'helper_mod.py'
            before = src.stat()
            src.write_text('VALUE = "two2"\n')
            os.utime(src, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(src.stat().st_size, before.st_size)
            self.assertEqual(self._run(entry, env).stdout.strip(), 'two2')

    def test_the_helpers_judge_a_folder_by_owner_and_mode(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('frostline_client_entry_under_test', HERE / 'frostline_pyc.py')
        mod = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(HERE))
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(HERE))
            sys.modules.pop('frostline_client_entry_under_test', None)
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / 'd'
            d.mkdir(mode=0o700)
            self.assertTrue(mod._own_private_dir(str(d), os.getuid()))
            self.assertFalse(mod._own_private_dir(str(d), os.getuid() + 1), 'another owner')
            d.chmod(0o500)
            self.assertFalse(mod._own_private_dir(str(d), os.getuid()), 'not exactly 0700')
            d.chmod(0o700)
            link = Path(t) / 'l'
            os.symlink(d, link)
            self.assertFalse(mod._own_private_dir(str(link), os.getuid()), 'a link')


if __name__ == '__main__':
    unittest.main()
