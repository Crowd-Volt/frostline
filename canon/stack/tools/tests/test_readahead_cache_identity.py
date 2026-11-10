"""lab 4 L4-0140: order-record freshness follows the shared cache the launch mapped (readahead.freshness / cache_identity).
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_cache_identity.py"""
import importlib.util
import marshal
import os
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('readahead', Path(__file__).resolve().parents[1] / 'readahead.py')
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
K1, K0 = '1' * 64, '0' * 64


def entry(path, n=1 << 20):
    st = os.stat(path)
    return (0, str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, [(0, n)])


class CacheIdentity(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        t = Path(self.t.name)
        self.root = t / 'dyld'
        for k in (K1, K0):
            (self.root / k).mkdir(parents=True)
            (self.root / k / ra.CACHE_BASE).write_bytes(b'c' * 4096)
            (self.root / k / (ra.CACHE_BASE + '.01')).write_bytes(b'd' * 4096)
        self.app = t / 'App'
        self.app.write_bytes(b'a' * 4096)

    def tearDown(self):
        self.t.cleanup()

    def rec(self, *paths, app_n=1 << 20):
        p = Path(self.t.name) / 'r.order.marshal'
        p.write_bytes(marshal.dumps({'version': 2, 'order': [entry(x) for x in paths] + [entry(self.app, app_n)]}))
        return str(p)

    def test_same_cache_is_current(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        self.assertIsNone(ra.freshness(r, str(self.root), K1)['stale'])

    def test_other_generation_is_stale(self):
        r = self.rec(self.root / K0 / ra.CACHE_BASE)
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'generation')

    def test_uncached_launch_with_old_cache_record_is_stale(self):
        # lab 3 v48: the launch ran without a cache, the old generation's files intact: "current" before L4-0140
        r = self.rec(self.root / K0 / ra.CACHE_BASE, self.root / K0 / (ra.CACHE_BASE + '.01'))
        self.assertIsNone(ra.freshness(r, str(self.root), None)['stale'])   # unknown cache state: as before
        f = ra.freshness(r, str(self.root), 'none')
        self.assertEqual(f['stale'], 'cache')
        self.assertIn('without a shared cache', f['cache'])

    def test_uncached_launch_small_cache_share_is_current(self):
        r = self.rec(self.root / K0 / ra.CACHE_BASE, app_n=20 << 20)   # 1 MB of cache next to 20 MB of app: under 10 %
        self.assertIsNone(ra.freshness(r, str(self.root), 'none')['stale'])

    def test_rebuilt_cache_under_the_same_key_is_stale(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        main = self.root / K1 / ra.CACHE_BASE
        tmp = main.with_name('x')
        tmp.write_bytes(b'e' * 4096)
        os.replace(tmp, main)   # a new file at the same path: another inode
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'cache')

    def test_record_without_cache_on_cached_launch_is_stale(self):
        r = self.rec()
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'cache')

    def test_provisional_record_is_stale(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        d = marshal.loads(Path(r).read_bytes())
        d['provisional'] = {'why': 'host load', 'at': 0}
        Path(r).write_bytes(marshal.dumps(d))
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'provisional')

    def test_identity_helper(self):
        self.assertEqual(ra.cache_identity(str(self.root), 'none'), 'none')
        self.assertIsNone(ra.cache_identity(str(self.root), None))
        self.assertIsNone(ra.cache_identity(str(self.root), 'f' * 64))
        self.assertEqual(ra.cache_identity(str(self.root), K1)[0], str(self.root / K1 / ra.CACHE_BASE))


if __name__ == '__main__':
    unittest.main()
