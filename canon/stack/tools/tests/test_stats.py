"""tooling lane (TOOLING-GAP-AUDIT row 8): `frostline stats`. The app's frame rate comes only from the Metal layer's frame
statistics; the screen's and the compositor's rates are named as such; memory and CPU come from /proc.
Run: python3 -m unittest canon/stack/tools/tests/test_stats.py"""
from _scratch import scratch_dir
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-stats-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_mcp as M   # noqa: E402
import frostline_stats as ST   # noqa: E402

# the line FLIndiumMetal.mm writes (runtime/indium-metal, fl_stats_main), with the log prefix of an app's stderr
LINE = ('2026-11-17 23:10:01.123 Game[77:1a] FLIndiumMetal: framestats mode=linear frames=%d interval_ms p50=%.1f p90=%.1f mean=%.1f '
        'fps=%.1f wait_ms p50=0.1 p90=0.3 prep_ms p50=0.02 p90=0.05 mainq_ms p50=1.0 p90=2.0 ca_ms p50=0.10 p90=0.20 mean=0.12 '
        'textures created=3 reused=120 fallback=0 cool_forced=0\n')
HZ = os.sysconf('SC_CLK_TCK')
PAGE_KB = os.sysconf('SC_PAGE_SIZE') // 1024


class Box(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.proc, self.frames = self.t / 'proc', self.t / 'frames'
        self.frames.mkdir()
        self.log = self.t / 'stderr.log'
        self.log.write_bytes(b'boot line\n')
        self.now = [1000.0]
        self.put(101, 'mldr', ['/kit/mldr', '/apps/Game.app/Game'], ticks=100, rss_pages=25600, threads={101: (60, 'Game'), 105: (40, 'render')})
        self.put(102, 'mldr', ['/kit/mldr', '/usr/libexec/backboardd'], ticks=10, rss_pages=2560, threads={102: (10, 'backboardd')})
        self.present(50, 80)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, pid, comm, argv, ticks, rss_pages, threads):
        d = self.proc / str(pid)
        (d / 'task').mkdir(parents=True, exist_ok=True)
        stat = lambda i, c, n: '%d (%s) S 1 1 1 0 -1 0 0 0 0 0 %d 0 0 0 20 0 1 0 0 0 0\n' % (i, c, n)
        (d / 'stat').write_text(stat(pid, comm, ticks))
        (d / 'statm').write_text('99999 %d 0 0 0 0 0\n' % rss_pages)
        (d / 'cmdline').write_bytes(b'\0'.join(x.encode() for x in argv) + b'\0')
        for tid, (tk, name) in threads.items():
            (d / 'task' / str(tid)).mkdir(exist_ok=True)
            (d / 'task' / str(tid) / 'stat').write_text(stat(tid, name, tk))

    def present(self, count, composed):
        b = bytearray(128)
        struct.pack_into('<IIQQ', b, 0, 0x52504c46, 1, 2, count)
        struct.pack_into('<IIQQQ', b, 64, 0x4f434c46, 1, 2, composed, 0)
        (self.frames / 'display.present').write_bytes(bytes(b))

    def sleep(self, s):
        """the window: 2 wall seconds pass; the app burns 1.5 CPU s (1.2 on its main thread), grows 20 MB with a 60 MB spike"""
        if s < 0.01:
            return
        self.now[0] += s
        if self.now[0] < 1001.5:   # mid-window sample sees the spike
            self.put(101, 'mldr', ['/kit/mldr', '/apps/Game.app/Game'], ticks=100, rss_pages=25600 + 15360,
                     threads={101: (60, 'Game'), 105: (40, 'render')})
            return
        self.put(101, 'mldr', ['/kit/mldr', '/apps/Game.app/Game'], ticks=100 + int(1.5 * HZ), rss_pages=25600 + 5120,
                 threads={101: (60 + int(1.2 * HZ), 'Game'), 105: (40 + int(0.3 * HZ), 'render')})
        self.present(50 + 90, 80 + 120)
        with open(self.log, 'ab') as f:
            f.write(self.extra)

    def measure(self, extra=b'', enabled=False, session=None):
        self.extra = extra
        return ST.measure(session or {'app': {'source': '/apps/Game.app'}}, [101, 102], 101, 2.0, self.frames, str(self.log), enabled=enabled,
                          proc=str(self.proc), clock=lambda: self.now[0], sleep=self.sleep, step=1.0)


class Measure(Box):
    def test_metal_app_with_frame_statistics(self):
        o = self.measure((LINE % (30, 16.6, 18.0, 16.7, 59.9) + LINE % (30, 33.0, 40.0, 33.3, 30.0)).encode(), enabled=True)
        self.assertEqual(o['app_fps']['fps'], 40.0)             # 60 frames in 30*16.7 + 30*33.3 ms, weighted by frames
        self.assertEqual((o['app_fps']['frames'], o['app_fps']['statistics_lines']), (60, 2))
        self.assertEqual(o['app_fps']['interval_ms_p90_worst'], 40.0)
        self.assertIn('Metal layer', o['app_fps']['source'])

    def test_the_screen_rate_is_never_called_app_fps(self):
        o = self.measure()
        self.assertIsNone(o['app_fps']['fps'])                  # 45 changed frames a second on screen, and still no app fps
        self.assertEqual((o['display']['screen_changes_per_s'], o['display']['compositor_frames_per_s']), (45.0, 60.0))
        self.assertIn('NOT the app', o['display']['note'])
        self.assertNotIn('fps', ' '.join(o['display']))
        self.assertIn('no Metal layer', o['app_fps']['why'])
        self.assertIn('motion stutter', o['app_fps']['how'])

    def test_why_there_is_no_app_fps(self):
        self.log.write_bytes(b'FLIndiumMetal: device llvmpipe\n')
        o = self.measure()
        self.assertIn('started without frame statistics', o['app_fps']['why'])
        self.assertEqual(o['app_fps']['how'], 'frostline down; frostline up Game --framestats; frostline stats --seconds 2')
        o = self.measure(enabled=True)
        self.assertIn('fewer than 30 Metal frames', o['app_fps']['why'])
        self.log.write_bytes(b'boot line\n')   # statistics on, a SwiftUI app: not "a slow scene"
        o = self.measure(enabled=True)
        self.assertIn('has not drawn with Metal', o['app_fps']['why'])
        self.assertIn('motion stutter', o['app_fps']['how'])

    def test_memory_cpu_and_main_thread(self):
        o = self.measure()
        app = o['app']
        self.assertEqual((app['name'], app['pid']), ('Game', 101))
        self.assertEqual((app['cpu_pct'], app['main_thread_cpu_pct']), (75.0, 60.0))
        self.assertEqual([(t['name'], t['cpu_pct']) for t in app['busiest_threads']], [('main', 60.0), ('render', 15.0)])
        row = o['processes'][0]
        kb = lambda pages: round(pages * PAGE_KB / 1024.0, 1)
        self.assertEqual((row['rss_mb'], row['rss_peak_mb'], row['rss_change_mb']), (kb(30720), kb(40960), kb(5120)))
        self.assertEqual(o['processes'][1]['name'], 'backboardd')
        self.assertEqual(o['seconds'], 2.0)

    def test_time_scale_is_said_and_a_gone_process_is_listed(self):
        o = ST.measure({'time_scale': {'n': 8}}, [101, 999], 101, 2.0, self.frames, str(self.log), proc=str(self.proc),
                       clock=lambda: self.now[0], sleep=lambda s: self.now.__setitem__(0, self.now[0] + s))
        self.assertEqual(o['time_scale'], 8)
        self.assertIn('8 times slower', o['time_note'])
        self.assertEqual(o['ended_in_window'], [999])

    def test_torn_or_missing_present_record(self):
        (self.frames / 'display.present').write_bytes(b'\0' * 16)
        o = self.measure()
        self.assertIsNone(o['display']['screen_changes_per_s'])
        self.assertIsNone(o['display']['compositor_frames_per_s'])

    def test_render(self):
        text = '\n'.join(ST.render(self.measure()))
        self.assertIn('app frames     not measured', text)
        self.assertIn("(not the app's frame rate)", text)
        self.assertIn('main thread 60.0 %', text)


class Wiring(unittest.TestCase):
    def test_parser_and_mcp(self):
        p = F.parser()
        self.assertEqual(p.parse_args(['stats']).seconds, 5.0)
        self.assertEqual(p.parse_args(['stats', '--seconds', '10']).seconds, 10.0)
        self.assertTrue(p.parse_args(['up', 'Game', '--framestats']).framestats)
        self.assertEqual(M.argv_for('stats', {'seconds': 3}), ['stats', '--seconds', '3'])
        self.assertEqual(M.argv_for('stats', {}), ['stats', '--seconds', '5'])
        with self.assertRaises(ValueError):
            M.argv_for('stats', {'seconds': 100000})
        with self.assertRaises(ValueError):
            M.argv_for('stats', {'seconds': '--yes'})
        self.assertIn('--framestats', M.argv_for('up', {'app': 'Game', 'framestats': True}))
        import frostline_users as USERS
        self.assertIn('stats', USERS.DEVICE_READS)

    def test_the_line_format_is_the_runtimes(self):
        src = HERE.parent.parent.parent / 'runtime' / 'indium-metal' / 'FLIndiumMetal.mm'
        if not src.is_file():
            self.skipTest('runtime source not in this tree')
        self.assertIn('framestats mode=%s frames=%zu interval_ms p50=%.1f p90=%.1f mean=%.1f fps=%.1f', src.read_text())


if __name__ == '__main__':
    unittest.main()
