"""cv-flake-01: a clear-state relaunch keeps the device's own data (trustd's databases, geod's caches) where its daemons have it open.

MEASURED on 4.38.28 (DemoApp, device suite-4): trustd outlives a relaunch with valid.sqlite3 open under /Users/runner/private/var/
protected/trustd. A clear-state renamed the home aside with it, the prune deleted that archive two relaunches later, trustd made its
databases again empty, and the session's TLS failed with -9807. run.py's carry_device_data moves them into the new home instead."""
import ast
import contextlib
import os
import shutil
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from _names import GUEST_HELPERS, guest_helper_ns

RUN_PY = Path(__file__).resolve().parents[4] / 'runtime/app-runner/run.py'
SRC = RUN_PY.read_text()
TRUSTD = 'private/var/protected/trustd'


def load():
    tree = ast.parse(SRC)
    want = {'KEEP_GENERATIONS', 'prune_old_generations', '_ARCHIVE_IDS', '_ARCHIVE_LOCK', '_PRUNE_LOCK', '_note_archive', 'archive_dir',
            '_open_archive', '_rm_contents', 'DEVICE_CACHES', 'PERMISSION_ANSWERS', 'carry_device_data'} | GUEST_HELPERS
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in want)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in want for t in n.targets))]
    ns = {**guest_helper_ns(), 'Path': Path, 'contextlib': contextlib, 'os': os, 'shutil': shutil, 'stat': stat, 'threading': threading}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'run.py', 'exec'), ns)
    return ns


class CarryDeviceData(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)
        self.ns = load()
        self.home = self.p / 'Users/runner'
        (self.home / TRUSTD / 'private').mkdir(parents=True)
        (self.home / TRUSTD / 'valid.sqlite3').write_bytes(b'v' * 4000)
        (self.home / TRUSTD / 'private/TrustStore.sqlite3').write_bytes(b't')
        (self.home / 'Library/Caches/com.apple.geod').mkdir(parents=True)
        (self.home / 'Library/Caches/com.apple.geod/db').write_bytes(b'g')
        (self.home / 'Documents').mkdir()
        (self.home / 'Documents/app-file').write_bytes(b'a')

    def clear(self, k):
        """what the runner's clear-state branch does: archive the home, a new one, carry the device's data, then prune"""
        self.ns['archive_dir'](self.p, self.home, 'Users/runner.g%d' % k)
        self.home.mkdir()
        return self.ns['carry_device_data'](self.p, 'Users/runner.g%d' % k)

    def test_open_database_survives_clear_state_and_the_prune(self):
        held = os.open(self.home / TRUSTD / 'valid.sqlite3', os.O_RDONLY)   # the daemon's open database
        self.addCleanup(os.close, held)
        for k in range(1, 6):
            got = self.clear(k)
            self.assertEqual(got, {'GeoServices': 'none', 'geod': 'carried', 'trustd': 'carried'})
            self.ns['prune_old_generations'](self.p, k)
        live = os.stat(self.home / TRUSTD / 'valid.sqlite3')
        held_st = os.fstat(held)
        self.assertEqual((live.st_dev, live.st_ino), (held_st.st_dev, held_st.st_ino))   # the same file, at the same path
        self.assertEqual(held_st.st_nlink, 1)   # not deleted under it
        self.assertEqual((self.home / TRUSTD / 'private/TrustStore.sqlite3').read_bytes(), b't')
        self.assertEqual((self.home / 'Library/Caches/com.apple.geod/db').read_bytes(), b'g')
        self.assertFalse((self.home / 'Documents').exists())   # the app's own data is still cleared
        self.assertFalse((self.p / 'Users/runner.g1').exists())   # and the old archives still pruned

    def test_the_permissions_set_for_this_start_go_along_when_asked(self):
        answers = self.home / 'Library/TCC/FrostlinePrivacy'
        answers.parent.mkdir()
        answers.write_text('a.b kTCCServiceCamera 0\n')
        self.ns['archive_dir'](self.p, self.home, 'Users/runner.g1')
        self.home.mkdir()
        got = self.ns['carry_device_data'](self.p, 'Users/runner.g1', kept={**self.ns['DEVICE_CACHES'], **self.ns['PERMISSION_ANSWERS']})
        self.assertEqual((got['privacy'], got['notifications'], got['trustd']), ('carried', 'none', 'carried'))
        self.assertEqual(answers.read_text(), 'a.b kTCCServiceCamera 0\n')
        self.clear(2)
        self.assertFalse(answers.exists())   # a plain clear-state asks again

    def test_a_linked_component_in_the_archive_is_not_followed(self):
        outside = self.p / 'outside'
        (outside / 'var/protected/trustd').mkdir(parents=True)
        (outside / 'var/protected/trustd/host-file').write_bytes(b'h')
        self.ns['archive_dir'](self.p, self.home, 'Users/runner.g1')
        archived = self.p / 'Users/runner.g1'
        shutil.rmtree(archived / 'private')
        os.symlink(outside, archived / 'private')   # the guest swaps a component for a link after the archive was made
        shutil.rmtree(archived / 'Library/Caches/com.apple.geod')
        os.symlink(outside / 'var', archived / 'Library/Caches/com.apple.geod')   # a link as the last component
        self.home.mkdir()
        got = self.ns['carry_device_data'](self.p, 'Users/runner.g1')
        self.assertNotIn("carried", got.values())
        self.assertEqual((outside / 'var/protected/trustd/host-file').read_bytes(), b'h')
        self.assertFalse((self.home / 'private').exists())
        self.assertFalse(os.path.lexists(self.home / 'Library/Caches/com.apple.geod'))

    def test_only_the_archive_the_runner_noted(self):
        os.rename(self.home, self.p / 'Users/runner.g1')   # not made by archive_dir: nothing noted, nothing moved
        self.home.mkdir()
        got = self.ns['carry_device_data'](self.p, 'Users/runner.g1')
        self.assertEqual(set(got.values()), {'none'})
        self.assertTrue((self.p / 'Users/runner.g1' / TRUSTD / 'valid.sqlite3').is_file())

    def test_the_clear_state_branch_carries_and_does_not_reseed(self):
        branch = SRC[SRC.index("      if cleared:\n          archive_dir(prefix, users,"):]
        branch = branch[:branch.index("      record['launch']['generations'][-1].update(")]
        self.assertIn("carry_device_data(prefix, 'Users/runner.g%d' % generation, kept=kept)", branch)
        self.assertIn("Path(rel).is_relative_to(kept[k]) for k, how in carried.items() if how == 'carried'", branch)   # the seed leaves a carried path alone
        # the device's copy is seeded only for what was not carried: never copied back under the live daemons
        self.assertIn('geo_caches(users, geo_dir, keys=missing, base=args.map_store)', branch)
        self.assertNotIn('geo_caches(users, geo_dir)', branch)


if __name__ == '__main__':
    unittest.main()
