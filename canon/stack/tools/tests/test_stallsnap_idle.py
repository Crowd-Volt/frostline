"""lab 5 r34: stallsnap's 1 s poll follows run/timeline.jsonl instead of re-reading it whole (7 MB after 10 min on 4.37.11,
twice a second per device), stops the first-UI check once the first UI frame is seen, and finds the app by its pid file
instead of scanning /proc. Each test checks the new answers equal what the old full reads answered. No root needed."""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location('stallsnap_r34', TOOLS / 'stallsnap.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def old_first_ui(text):   # the pre-r34 test
    return 'first-ui-frame' in text


def old_app_run_dir(text):   # the pre-r34 app_run_dir over the same text
    for line in text.splitlines():
        if '"stderr-open"' in line:
            return Path(json.loads(line)['path']).parent
    return None


class Base(unittest.TestCase):
    def setUp(self):
        self.ss = load()
        self.ss.UID, self.ss.GID = os.getuid(), os.getgid()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(os.path.realpath(self.tmp.name))
        self.run = root / 'runs' / 'agent-1'
        (self.run / 'run').mkdir(parents=True)
        self.prefix = root / 'dn-0123abcd' / 'p'
        (self.prefix / 'frames').mkdir(parents=True)
        self.tl = self.run / 'run' / 'timeline.jsonl'
        self.ss.RFD = os.open(self.run, self.ss.DIRF)
        self.ss.PREFIX = str(self.prefix)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        self.ss.TL = self.ss.TimelineTail()
        self.ss.FULL_READ = False

    def tearDown(self):
        os.close(self.ss.RFD)
        os.close(self.ss.PFD)
        self.tmp.cleanup()

    def add(self, *rows, raw=None):
        with self.tl.open('a') as f:
            for r in rows:
                f.write(json.dumps(r) + '\n')
            if raw:
                f.write(raw)


class Tail(Base):
    def test_follows_and_matches_the_full_read(self):
        tail = self.ss.TL
        self.add({'event': 'monitor-start', 'wall': 1})
        tail.poll()
        self.assertFalse(tail.first_ui)
        self.assertIsNone(tail.stderr_open)
        self.add({'event': 'stderr-open', 'path': '/s/r/A/stderr.log', 'wall': 2}, {'event': 'bootstrap-count', 'replies': 3})
        self.add(raw='{"event": "first-ui-fr')   # a half-written line waits for its newline
        tail.poll()
        self.assertEqual(tail.stderr_open, Path('/s/r/A'))
        self.assertFalse(tail.first_ui)
        self.add(raw='ame", "wall": 3}\n')
        self.add({'event': 'stderr-open', 'path': '/s/r/B/stderr.log', 'switched': True})
        tail.poll()
        text = self.tl.read_text()
        self.assertEqual(tail.first_ui, old_first_ui(text))
        self.assertEqual(tail.stderr_open, old_app_run_dir(text))   # the first one, as before

    def test_reads_only_new_bytes(self):
        tail = self.ss.TL
        self.add(*({'event': 'bootstrap-count', 'n': i} for i in range(2000)))
        tail.poll()
        size = self.tl.stat().st_size
        self.assertEqual(tail.off, size)
        self.add({'event': 'cpu', 'n': 1})
        tail.poll()
        self.assertEqual(tail.off, self.tl.stat().st_size)

    def test_a_replaced_or_shorter_file_starts_over(self):
        tail = self.ss.TL
        self.add({'event': 'first-ui-frame'}, {'event': 'stderr-open', 'path': '/a/b/stderr.log'})
        tail.poll()
        self.assertTrue(tail.first_ui)
        self.tl.unlink()
        self.add({'event': 'monitor-start'})
        tail.poll()
        self.assertFalse(tail.first_ui)
        self.assertIsNone(tail.stderr_open)

    def test_copytruncate_and_regrowth_finds_event_before_old_offset(self):
        tail = self.ss.TL
        self.add(raw='old timeline record\n' * 100)
        tail.poll()
        inode, offset = self.tl.stat().st_ino, tail.off
        self.tl.write_text('{"event":"first-ui-frame"}\n' + 'new timeline record\n' * 200)
        self.assertEqual(self.tl.stat().st_ino, inode)
        self.assertGreater(self.tl.stat().st_size, offset)
        tail.poll()
        self.assertTrue(tail.first_ui)

    def test_oversized_partial_line_is_dropped_through_its_newline(self):
        tail = self.ss.TL
        tail.MAX_LINE = 64
        self.add(raw='x' * 48)
        tail.poll()
        self.add(raw='y' * 48)
        tail.poll()
        self.assertLessEqual(len(tail.pending), 64)
        self.assertEqual(tail.dropped_lines, 1)
        self.add(raw='first-ui-frame\n')
        tail.poll()
        self.assertFalse(tail.first_ui)
        self.add({'event': 'first-ui-frame'})
        tail.poll()
        self.assertTrue(tail.first_ui)
        self.assertEqual(tail.dropped_lines, 1)

    def test_link_not_followed(self):
        other = self.run / 'elsewhere.jsonl'
        other.write_text(json.dumps({'event': 'first-ui-frame'}) + '\n')
        self.tl.symlink_to(other)
        self.ss.TL.poll()
        self.assertFalse(self.ss.TL.first_ui)
        self.assertIsNone(self.ss.app_run_dir())

    def test_full_read_switch_gives_the_same_answers(self):
        self.add({'event': 'stderr-open', 'path': '/x/y/stderr.log'}, {'event': 'first-ui-frame'})
        self.ss.TL.poll()
        a = (self.ss.TL.first_ui, self.ss.TL.stderr_open)
        self.ss.FULL_READ = True
        self.ss.TL = self.ss.TimelineTail()
        self.ss.TL.poll()
        self.assertEqual((self.ss.TL.first_ui, self.ss.TL.stderr_open), a)


class FirstUi(Base):
    def test_missing_after_90s_then_seen(self):
        (self.run / 'run' / 'phases.jsonl').write_text(json.dumps({'phase': 'launch-start', 't': time.time() - 100}) + '\n')
        self.add({'event': 'monitor-start'})
        self.assertTrue(self.ss.first_ui_missing())
        self.add({'event': 'first-ui-frame'})
        self.assertFalse(self.ss.first_ui_missing())

    def test_not_before_90s(self):
        (self.run / 'run' / 'phases.jsonl').write_text(json.dumps({'phase': 'launch-start', 't': time.time()}) + '\n')
        self.assertFalse(self.ss.first_ui_missing())


class AppAlive(Base):
    def setUp(self):
        super().setUp()
        (self.run / 'run' / 'launch.stdout').write_text('{"unit": "ios-linux-app-h85-I-test"}\n')
        self.pidfile = self.prefix / 'frames' / 'client-pid.txt'

    def fake_live_app(self, status='State:\tS (sleeping)\n', cgroup='0::/slice/ios-linux-app-h85-I-test.service\n'):
        data = {'cmdline': '/kit/mldr\0/Applications/DemoAppDev.app/DemoAppDev\0',
                'comm': 'mldr\n', 'cgroup': cgroup, 'status': status}
        read = self.ss.rd_at

        def fake_proc_read(fd, name, *args, **kwargs):
            return data[name] if name in data else read(fd, name, *args, **kwargs)

        return patch.object(self.ss, 'rd_at', side_effect=fake_proc_read)

    def test_own_live_app(self):
        self.pidfile.write_text(f'{os.getpid()}\n')
        with self.fake_live_app():
            self.assertTrue(self.ss.app_alive())

    def test_stale_pidfile_for_same_uid_non_app(self):
        self.pidfile.write_text(f'{os.getpid()}\n')
        self.assertFalse(self.ss.app_alive())

    def test_app_in_another_unit_is_rejected(self):
        self.pidfile.write_text(f'{os.getpid()}\n')
        with self.fake_live_app(cgroup='0::/slice/ios-linux-app-h85-I-other.service\n'):
            self.assertFalse(self.ss.app_alive())

    def test_app_must_still_have_live_status(self):
        self.pidfile.write_text(f'{os.getpid()}\n')
        with self.fake_live_app(status=None):
            self.assertFalse(self.ss.app_alive())

    def test_relaunched_executable_is_checked_against_displayhost(self):
        pid, parent = os.getpid(), os.getppid()
        self.pidfile.write_text(f'{pid}\n')
        app = '/apps/Replacement.app/NewExecutable'
        parent_inode = os.stat(f'/proc/{parent}').st_ino

        def fake_proc_read(fd, name, *args, **kwargs):
            if os.fstat(fd).st_ino == parent_inode:
                data = {'comm': 'mldr\n', 'cmdline': '\0'.join(
                    ['/kit/mldr', '/kit/DisplayHost', '/kit/mldr', app, '/tmp/socket', str(self.prefix)])}
                return data.get(name)
            data = {'comm': 'mldr\n', 'cmdline': f'/kit/mldr\0{app}\0',
                    'status': f'State:\tS (sleeping)\nPPid:\t{parent}\n',
                    'cgroup': '0::/slice/ios-linux-app-h85-I-test.service\n'}
            return data.get(name)

        with patch.object(self.ss, 'rd_at', side_effect=fake_proc_read):
            self.assertTrue(self.ss.app_alive())

    def test_missing_or_foreign_pid(self):
        self.assertFalse(self.ss.app_alive())
        (self.prefix / 'frames' / 'client-pid.txt').write_text('garbage\n')
        self.assertFalse(self.ss.app_alive())
        if os.getuid() != 0:
            (self.prefix / 'frames' / 'client-pid.txt').write_text('1\n')   # root's init: never the caller's app
            self.assertFalse(self.ss.app_alive())

    def test_pid_file_link_not_followed(self):
        real = self.prefix / 'real-pid.txt'
        real.write_text('%d\n' % os.getpid())
        (self.prefix / 'frames' / 'client-pid.txt').symlink_to(real)
        self.assertFalse(self.ss.app_alive())


if __name__ == '__main__':
    unittest.main()
