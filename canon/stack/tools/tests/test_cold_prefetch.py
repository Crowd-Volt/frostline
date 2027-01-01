"""canon4.33 goal 3: the runner's parallel cold-cache prefetch walks its roots without following links, honours its budget and
its kill switch, and never raises."""
import ast
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest

from _names import RUNNER_PY

HERE = Path(__file__).resolve()
RUNNER = next((p for p in (HERE.parents[4] / RUNNER_PY, HERE.parents[3] / 'frostline' / RUNNER_PY) if p.is_file()), None)


def load(env, walk: object = os):
    src = RUNNER.read_text()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == 'cold_prefetch')
    ns = {'os': walk, 'stat': stat, 'threading': threading, 'time': time, 'fl_switch': lambda n, d='1': env.get(n, d)}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(RUNNER), 'exec'), ns)
    return ns['cold_prefetch']


def finish(s):
    for _ in range(200):
        if s['seconds'] is not None:
            return s
        time.sleep(0.02)
    raise AssertionError('prefetch did not finish')


@unittest.skipIf(RUNNER is None, 'runner source not present')
class ColdPrefetchTest(unittest.TestCase):
    def tree(self, d):
        for i in range(5):
            (Path(d) / ('a%d' % i) / 'b').mkdir(parents=True)
            (Path(d) / ('a%d' % i) / 'b' / 'f').write_bytes(b'x' * 100)
        os.symlink('/', Path(d) / 'loop')   # never followed

    def test_walks_and_advises(self):
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            s = finish(load({})([(d, True), (d + '/missing', False)]))
            self.assertEqual(s['entries'], 16)
            self.assertEqual(s['dirs'], 11)
            self.assertEqual(s['advised_bytes'], 500)
            self.assertEqual(s['errors'], 1)
            self.assertFalse(s['truncated'])

    def test_budget_and_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            s = finish(load({})([(d, True)], max_entries=3, max_advise=150))
            self.assertTrue(s['truncated'])
            self.assertLessEqual(s['advised_bytes'], 150)
            self.assertTrue(load({'FROSTLINE_COLD_PREFETCH': '0'})([(d, False)])['off'])

    def test_one_thread_does_it_when_the_disk_is_quick(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            s = finish(load({})([(d, True)], look_s=30))
            self.assertEqual((s['workers'], s['entries'], s['dirs']), (1, 16, 11))
            self.assertLess(s['seconds'], 10)   # the end of the walk is noticed when it comes, not at the next look

    def test_the_others_help_when_the_disk_is_slow(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            for quick, workers in ((1, 1), (1000, 4)):
                with self.subTest(quick=quick):
                    disk = SlowDisk(together=workers)
                    s = finish(load({}, disk)([(d, True)], workers=4, look_s=0.1, quick=quick))
                    self.assertEqual((s['workers'], s['entries'], s['dirs']), (workers, 16, 11))
                    self.assertEqual(disk.most, workers)

    def test_a_tree_that_is_walked_already_is_left_alone_unless_the_disk_is_slow(self) -> None:
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as other:
            self.tree(d)
            self.tree(other)
            for ended, workers, entries, roots in ((True, 1, 16, [d]), (False, 4, 32, [d, other])):
                with self.subTest(ended=ended):
                    asked: list[float] = []

                    def done(seconds: float, ended: bool = ended, asked: list[float] = asked) -> bool:
                        asked.append(seconds)
                        return ended
                    s = finish(load({})([(d, True)], workers=4, look_s=30, walked=(Path(other), done), walked_s=5))
                    self.assertEqual((s['workers'], s['entries'], s['roots']), (workers, entries, roots))
                    self.assertEqual(len(asked), 1)
                    self.assertTrue(4 < asked[0] <= 5)

    def test_the_others_help_when_it_gets_slow_on_the_way(self) -> None:
        with tempfile.TemporaryDirectory() as d:   # a part of the folders is in memory, the rest is not
            self.tree(d)
            s = finish(load({}, SlowDisk(together=4, first=6))([(d, True)], workers=4, look_s=0.1, quick=5))
            self.assertEqual((s['workers'], s['entries'], s['dirs']), (4, 16, 11))

    def test_no_thread_is_left(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            for disk in (os, SlowDisk(together=4)):
                finish(load({}, disk)([(d, True)], workers=4, look_s=0.1))
                end = time.monotonic() + 10
                while (left := [t for t in threading.enumerate() if t.name.startswith('cold-prefetch')]) and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertEqual(left, [])


class SlowDisk:
    """os, but a folder's list comes after 0.15 s (0.01 s when TOGETHER is 1), the FIRST ones at once. `most` is how many threads waited for
    one at a time."""

    def __init__(self, together: int, first: int = 0) -> None:
        self.wait, self.first, self.most, self.now, self.lock = (0.01 if together == 1 else 0.15), first, 0, 0, threading.Lock()

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)

    def scandir(self, path: str) -> 'os._ScandirIterator[str]':
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.first -= 1
            slow = self.first < 0
        time.sleep(self.wait if slow else 0)
        with self.lock:
            self.now -= 1
        return os.scandir(path)


if __name__ == '__main__':
    unittest.main()
