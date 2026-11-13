"""canon4.34: cached view GC keeps the active kit and the last N kits, pins, mounted and recent views; never chmods a file."""
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_views as FV  # noqa: E402

DAY = 86400


def mkview(root, key, receipt, built, used=None, shared=None):
    v = root / key
    (v / 'runtime-resources' / 'sub').mkdir(parents=True)
    (v / 'record.json').write_text(json.dumps({'built': built, 'key': {'runtime_tree': 'receipt:' + receipt}}))
    f = v / 'runtime-resources' / 'sub' / 'file'
    if shared is not None:
        os.link(shared, f)   # a sealed file's hard link
    else:
        f.write_text('x')
    os.chmod(v / 'runtime-resources' / 'sub', 0o555)   # sealed directories are read-only
    if used is not None:
        (v / '.used').touch()
        os.utime(v / '.used', (used, used))
    os.utime(v, (built, built))
    return v


class ViewsGC(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'views'
        self.root.mkdir()
        self.sealed = Path(self.tmp.name) / 'sealed'
        self.sealed.write_text('apple bytes stand-in')
        os.chmod(self.sealed, 0o444)
        now = time.time()
        self.now = now
        k = lambda c: c * 64   # noqa: E731
        self.keys = {g: k(c) for g, c in zip('abcdef', '123456')}
        mkview(self.root, self.keys['a'], 'aa' * 32, now - 9 * DAY, shared=self.sealed)    # oldest kit
        mkview(self.root, self.keys['b'], 'bb' * 32, now - 7 * DAY)
        mkview(self.root, self.keys['c'], 'cc' * 32, now - 6 * DAY, used=now - 2 * DAY)   # an older kit used recently
        mkview(self.root, self.keys['d'], 'dd' * 32, now - 5 * DAY)
        mkview(self.root, self.keys['e'], 'ee' * 32, now - 4 * DAY)                        # previous kit
        mkview(self.root, self.keys['f'], 'ff' * 32, now - 1 * DAY)                        # active kit
        self.machine = {'derived': {'runtime': {'receipt_sha256': 'ff' * 32}}}

    def tearDown(self):
        for root, dirs, _ in os.walk(self.tmp.name):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o755)
        self.tmp.cleanup()

    def verdicts(self, **kw):
        return {name[:1]: (verdict, why) for name, _, _, verdict, why in FV.plan(self.root, self.machine, mounted=[], **kw)}

    def test_keeps_active_and_last_n(self):
        v = self.verdicts(keep=2)
        self.assertEqual(v['6'][0], 'keep')                     # active
        self.assertEqual(v['5'][0], 'keep')                     # last 2 others by use: e (4 d) and c (used 2 d ago)
        self.assertEqual(v['3'][0], 'keep')
        self.assertEqual([v[x][0] for x in '124'], ['remove'] * 3)

    def test_pins_mounted_recent(self):
        (self.root / 'PINS').write_text('# kept for a recipe\nreceipt:%s\n%s\n' % ('aa' * 8, self.keys['b'][:12]))
        v = self.verdicts(keep=0)
        self.assertEqual(v['1'], ('keep', 'pinned'))
        self.assertEqual(v['2'], ('keep', 'pinned'))
        v = {n[:1]: (vd, w) for n, _, _, vd, w in FV.plan(self.root, self.machine, keep=0,
                                                       mounted=['/var/lib/frostline/protected/views/%s/runtime-resources' % self.keys['d']])}
        self.assertEqual(v['4'], ('keep', 'mounted'))
        os.utime(self.root / self.keys['e'], (self.now - 60, self.now - 60))   # just used
        self.assertEqual(self.verdicts(keep=0)['5'][0], 'keep')

    def test_gc_removes_without_chmod_on_files(self):
        before = os.stat(self.sealed)
        out = FV.gc(self.root, self.machine, keep=1)
        self.assertEqual(out['errors'], [])
        left = sorted(p.name[:1] for p in self.root.iterdir())
        self.assertEqual(left, ['3', '6'])                     # c (most recent other kit) and the active one
        after = os.stat(self.sealed)
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o444)  # the sealed file's mode is untouched
        self.assertEqual(after.st_nlink, before.st_nlink - 1)  # its link in the removed view is gone

    def test_dry_run_changes_nothing(self):
        out = FV.gc(self.root, self.machine, keep=0, dry_run=True)
        self.assertEqual(len(out['removed']), 5)
        self.assertEqual(len([p for p in self.root.iterdir()]), 6)

    def test_mount_state_live_vs_stale(self):
        ns_live, ns_old = Path(self.tmp.name) / 'dn-aaaaaaaa', Path(self.tmp.name) / 'sr-bbbbbbbb'
        for ns in (ns_live, ns_old):
            (ns / 'p').mkdir(parents=True)
            os.utime(ns, (self.now - 3 * DAY, self.now - 3 * DAY))
        mounts = [(self.keys['d'], str(ns_live / 'p/runtime-resources')), (self.keys['e'], str(ns_old / 'p/runtime-resources'))]
        orig = FV._view_mounts, FV._live_text
        FV._view_mounts = lambda: mounts
        FV._live_text = lambda: 'python3 monitor.py %s/p run 600' % ns_live
        try:
            st = FV.mount_state(self.now)
        finally:
            FV._view_mounts, FV._live_text = orig
        self.assertEqual(st[self.keys['d']]['live'], [str(ns_live / 'p/runtime-resources')])
        self.assertEqual(st[self.keys['e']]['stale'], [str(ns_old / 'p/runtime-resources')])

    def test_keeps_the_reuse_donor(self):
        (self.root / self.keys['a'] / 'donor.json').write_text(json.dumps({'built': self.now - 9 * DAY}))
        os.utime(self.root / self.keys['a'], (self.now - 9 * DAY, self.now - 9 * DAY))
        v = self.verdicts(keep=0)
        self.assertEqual(v['1'], ('keep', 'reuse donor (the previous view)'))
        self.assertEqual(v['2'][0], 'remove')

    def test_no_machine(self):
        class C:
            state = self.tmp.name
            protected = self.tmp.name
        self.assertIn('skipped', FV.gc_for(C()))


if __name__ == '__main__':
    unittest.main()
