"""The scene feed's CLOCK says how fast the device's media time runs against the host's clock (scene_tap.h st_clock_rate, st_clock_due):
1 live, 1/N under --time-scale N, 0 while a frame step holds the clocks. It said the screen's scale, so a viewer ran a 3x phone's
animations three times too fast. The header is compiled as it is and reads a page that run.py's own TimePage writes.
Not here: DisplayHost itself (a device check). Run: python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_scene_clock"""
import ctypes
import fcntl
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from _time_page_host import host_made

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
CA = RUNTIME / 'arm-genuine-ca'
found = re.search(r'^class TimePage:.*\n(?:(?:    .*|)\n)+', (RUNTIME / 'app-runner/run.py').read_text(), re.M)
assert found, 'run.py has no TimePage'
NS = {'fcntl': fcntl, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path,
      'descendants': lambda pid: [], 'threading': threading, 'ctypes': ctypes, 'platform': platform}
exec(found.group(0), NS)
TimePage = host_made(NS['TimePage'])

DRIVER = r'''
#include <stdio.h>
#include "scene_tap.h"
__attribute__((visibility("default"))) double rate(const void *page, double launch_n, int held) { return st_clock_rate(page, launch_n, held); }
__attribute__((visibility("default"))) int due(double rate, double sent, double media, double sent_media, uint64_t now, uint64_t sent_ns) {
    return st_clock_due(rate, sent, media, sent_media, now, sent_ns); }
__attribute__((visibility("default"))) int clock_message(double media, double rate, unsigned char *out, int room) {
    st_buf m = {0}; st_msg_clock(&m, media, 7, rate, 0); int n = (int)m.n; if (n <= room) memcpy(out, m.p, m.n); free(m.p); return n; }
'''


@unittest.skipUnless((CA / 'scene_tap.h').is_file() and shutil.which('cc'), 'needs the runtime sources and cc')
class SceneClock(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        d = Path(cls.folder.name)
        (d / 'driver.c').write_text(DRIVER)
        subprocess.run(['cc', '-shared', '-fPIC', '-O1', '-Wall', '-Wextra', '-Wno-unused-function', '-I', str(CA), '-o', str(d / 'driver.so'),
                        str(d / 'driver.c'), '-lm'], check=True, capture_output=True, text=True)
        cls.c = ctypes.CDLL(str(d / 'driver.so'))
        cls.c.rate.restype = ctypes.c_double
        cls.c.rate.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_int]
        cls.c.due.argtypes = [ctypes.c_double] * 4 + [ctypes.c_uint64] * 2
        cls.c.clock_message.argtypes = [ctypes.c_double, ctypes.c_double, ctypes.c_char_p, ctypes.c_int]

    def page(self, n: int):
        path = Path(tempfile.mkdtemp(dir=self.folder.name)) / 'prefix/page'
        page = TimePage(path, n, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME), slice_ns=1000000)
        self.addCleanup(page.close)
        return page

    def rate(self, page, launch_n: float = 1, held: int = 0) -> float:
        return self.c.rate(page.path.read_bytes() if page else None, launch_n, held)

    def test_the_rate_is_the_page_s_and_never_the_screen_s(self) -> None:
        page = self.page(1)
        self.assertEqual(self.rate(page), 1)
        for n in (8, 2, 1):   # both slots, either order
            page.switch(n)
            self.assertEqual(self.rate(page), 1 / n)
        self.assertEqual(self.rate(self.page(4)), 0.25)

    def test_a_take_holds_the_clock_at_0_and_gives_the_rate_back(self) -> None:
        page = self.page(2)
        page.hold(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
        self.assertEqual(self.rate(page, held=1), 0)
        page.switch(2)
        self.assertEqual(self.rate(page), 0.5)

    def test_a_launch_without_a_page_says_its_own_scale(self) -> None:
        self.assertEqual([self.rate(None, n) for n in (1, 2, 16, 0, -3, 5000)], [1, 0.5, 1 / 16, 1, 1, 1])

    def test_a_clock_goes_out_when_the_rate_changes_and_with_each_held_step(self) -> None:
        second = 1_000_000_000
        for why, want, args in (
                ('the first', 1, (1, 0, 5, 0, second, 0)), ('nothing new', 0, (1, 1, 6, 5, second + 5, second)),
                ('a second later', 1, (1, 1, 6, 5, 2 * second, second)), ('held', 1, (0, 1, 5, 5, second + 1, second)),
                ('held, same moment', 0, (0, 0, 5, 5, second + 1, second)), ('held, one step on', 1, (0, 0, 5.016, 5, second + 1, second)),
                ('let go', 1, (1, 0, 5, 5, second + 1, second))):
            with self.subTest(why=why):
                self.assertEqual(self.c.due(*args), want)

    def test_the_message_carries_the_rate(self) -> None:
        out = ctypes.create_string_buffer(64)
        n = self.c.clock_message(2.5, 0.5, out, 64)
        self.assertEqual(struct.unpack('<dQf', out.raw[n - 20:n]), (2.5, 7, 0.5))

    def test_displayhost_sends_the_rate_and_keeps_the_screen_s_scale_in_hello(self) -> None:
        source = (CA / 'genuine_ca_output.m').read_text()
        self.assertEqual(source.count('st_msg_clock(&m, now_media, now, rate, 0);'), 1)
        self.assertEqual(source.count('st_msg_hello(&m, w, h, scale, now_media, now, 0, NULL);'), 1)
        self.assertIn('double rate = cvst_rate();', source)


if __name__ == '__main__':
    unittest.main()
