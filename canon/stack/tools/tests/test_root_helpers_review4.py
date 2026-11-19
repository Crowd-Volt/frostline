"""lab 4 L4-0243 (review #4 of #454): one test per finding. F1-F3: the image subcommands of frostline_mount.py work on
descriptors, so swapping STATE/images (the service user owns STATE) for a link mid-call reaches nothing outside the store.
F4: killrun signals through pidfds taken at scan time. F5: stallsnap reads only processes whose every uid and gid are the
caller's (and dumpable), through a /proc/<pid> fd. F6: the read-only view is read-only before it is attached. F7: bounded
deadlines and no hang on a FIFO at an output name.
These run without root: root-only steps are stubbed, and the helpers' "root-owned" checks compare with fm.ROOT, which the tests
set to their own uid. Run: python3 -m unittest canon/stack/tools/tests/test_root_helpers_review4.py"""
import hashlib
import importlib.util
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
KEY = 'ios-26.5-23F77-arm64'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Image(unittest.TestCase):
    def setUp(self):
        self.fm = load('frostline_mount_r4', TOOLS / 'frostline_mount.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(os.path.realpath(self.tmp.name))
        self.data = b'hsqs' + os.urandom(3 << 20)
        self.pin = {'sha256': hashlib.sha256(self.data).hexdigest(), 'bytes': len(self.data)}
        self.decoy = self.state / 'decoy-root-file'   # stands for /etc/shadow
        self.decoy.write_text('secret\n')
        os.chmod(self.decoy, 0o600)
        self.layer = self.state / 'cache' / 'runtimes' / KEY / 'RuntimeRoot'
        self.layer.mkdir(parents=True)
        self.p = [mock.patch.object(self.fm, 'ROOT', os.getuid()), mock.patch.object(self.fm, 'image_pin', lambda k: self.pin),
                  mock.patch.dict(os.environ, {'SUDO_UID': str(os.getuid() or 1000), 'SUDO_GID': str(os.getgid())}),
                  mock.patch.object(self.fm.os, 'geteuid', lambda: 0), mock.patch.object(self.fm, 'state_root', lambda: self.state),
                  mock.patch.object(self.fm, 'host_namespace', lambda: None)]   # canon4.37.7.1 (#792): not root here, PID 1's namespace is unreadable
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def install(self, stdin):
        with mock.patch.object(self.fm.sys, 'stdin', stdin), mock.patch('sys.stdout', io.StringIO()):
            return self.fm.image_install(self.state, KEY)

    def installed(self):
        self.assertEqual(self.install(mock.Mock(buffer=io.BytesIO(self.data))), 0)
        os.chmod(self.state / 'images', 0o755)


class SwapStream(io.RawIOBase):
    """stdin that, once half the image is read, swaps STATE/images for a link to an attacker folder holding a link named like the
    partial file (pid known) that points at the decoy: the review's F1 sequence"""
    def __init__(self, data, state, decoy):
        self.b, self.state, self.decoy, self.swapped = io.BytesIO(data), state, decoy, False
        self.half = len(data) // 2

    def read(self, n=-1):
        if not self.swapped and self.b.tell() >= self.half:
            self.swapped = True
            os.rename(self.state / 'images', self.state / 'images.real')
            evil = self.state / 'evil'
            evil.mkdir()
            os.symlink(self.decoy, evil / ('.%s.%d.partial' % (KEY, os.getpid())))
            os.symlink(self.decoy, evil / (KEY + '.sqsh'))
            os.symlink(evil, self.state / 'images')
        return self.b.read(n)


class F1ImageInstallSwap(_Image):
    def test_swap_mid_stream_never_chmods_the_decoy(self):
        s = SwapStream(self.data, self.state, self.decoy)
        self.assertEqual(self.install(mock.Mock(buffer=s)), 0)
        self.assertTrue(s.swapped)
        self.assertEqual(stat.S_IMODE(os.stat(self.decoy).st_mode), 0o600)   # old code: chmod 0444 through the link
        self.assertEqual(self.decoy.read_text(), 'secret\n')
        real = self.state / 'images.real' / (KEY + '.sqsh')
        self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o444)          # the image landed in the folder that was opened
        self.assertEqual(real.read_bytes(), self.data)

    def test_mode_set_on_the_descriptor(self):
        src = (TOOLS / 'frostline_mount.py').read_text()
        body = src[src.index('def image_install('):src.index('def image_open(')]
        self.assertIn('os.fchmod(fd, 0o444)', body)
        self.assertNotIn('os.chmod(', body)
        self.assertIn('src_dir_fd=d, dst_dir_fd=d', body)

    def test_link_store_refused(self):
        (self.state / 'elsewhere').mkdir()
        os.symlink(self.state / 'elsewhere', self.state / 'images')
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.install(mock.Mock(buffer=io.BytesIO(self.data)))
        self.assertEqual(os.listdir(self.state / 'elsewhere'), [])

    def test_wrong_image_leaves_nothing(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            # the last byte flipped, never set to a fixed letter: the data is random, and 1 run in 256 its last byte WAS
            # that letter, so the "wrong" image was the right one (failed once in about 40 runs on the test VM)
            self.install(mock.Mock(buffer=io.BytesIO(self.data[:-1] + bytes([self.data[-1] ^ 0xFF]))))
        self.assertEqual(os.listdir(self.state / 'images'), [])


class F2ImagesDirCreation(_Image):
    def test_created_without_chown(self):
        with mock.patch.object(self.fm.os, 'chown', lambda *a, **k: self.fail('chown by path')):
            fd = self.fm.images_fd(self.state, create=True)
        os.close(fd)
        self.assertTrue((self.state / 'images').is_dir())
        self.assertNotIn('os.chown(', (TOOLS / 'frostline_mount.py').read_text())

    def test_link_planted_before_creation_refused(self):
        os.symlink(self.decoy, self.state / 'images')
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.images_fd(self.state, create=True)
        self.assertEqual(stat.S_IMODE(os.stat(self.decoy).st_mode), 0o600)

    def test_group_writable_store_refused(self):
        (self.state / 'images').mkdir()
        os.chmod(self.state / 'images', 0o775)
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.images_fd(self.state)

    def test_installer_makes_the_store(self):
        src = (TOOLS.parent / 'kit' / 'install.sh').read_text()
        self.assertIn("mkdir -m 0755 '$STATE/images'", src)


class F3ImageMountUmountRemove(_Image):
    def test_mount_uses_the_checked_inode_after_a_swap(self):
        self.installed()
        seen = []
        real_listdir = os.listdir

        def swap_then_list(x):   # after the image fd and the target fd are open, swap the store for an attacker image
            if isinstance(x, int) and not (self.state / 'images').is_symlink():
                os.rename(self.state / 'images', self.state / 'images.real')
                evil = self.state / 'evil'
                evil.mkdir()
                (evil / (KEY + '.sqsh')).write_bytes(b'hsqs-crafted')
                os.symlink(evil, self.state / 'images')
            return real_listdir(x)

        def fake_loop(ifd, tfd):
            seen.append((os.readlink('/proc/self/fd/%d' % ifd), os.readlink('/proc/self/fd/%d' % tfd)))
            return 0
        with mock.patch.object(self.fm.os, 'listdir', swap_then_list), mock.patch.object(self.fm, 'loop_mount_fd', fake_loop):
            self.assertEqual(self.fm.image_mount(self.state, KEY, os.getuid()), 0)
        self.assertEqual(seen, [(str(self.state / 'images.real' / (KEY + '.sqsh')), str(self.layer))])

    def test_mount_never_by_path(self):
        body = (TOOLS / 'frostline_mount.py').read_text()
        body = body[body.index('def image_mount('):body.index('class _LoopInfo64')]
        self.assertNotIn("'mount'", body)   # mount(8) -o loop reopens the backing file by its canonical path

    def test_mount_refuses_a_writable_or_linked_image(self):
        self.installed()
        os.chmod(self.state / 'images' / (KEY + '.sqsh'), 0o644)
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.image_open(self.state, KEY)
        os.chmod(self.state / 'images' / (KEY + '.sqsh'), 0o444)
        os.link(self.state / 'images' / (KEY + '.sqsh'), self.state / 'hardlink')   # nlink 2
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.image_open(self.state, KEY)

    def test_umount_link_target_refused_and_plain_dir_untouched(self):
        with mock.patch.object(self.fm, 'umount_fd', lambda fd: self.fail('umount2 on a plain directory')):
            self.assertEqual(self.fm.image_umount(self.state, KEY, os.getuid()), 0)
        layer = self.layer.parent
        os.rename(layer, self.state / 'layer.real')
        (self.state / 'mnt').mkdir()
        (self.state / 'mnt' / 'RuntimeRoot').mkdir()
        os.symlink(self.state / 'mnt', layer)   # the review's swap: KEY -> a folder whose RuntimeRoot is another mount
        with mock.patch.object(self.fm, 'umount_fd', lambda fd: self.fail('umount through a link')), \
                mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.image_umount(self.state, KEY, os.getuid())

    def test_remove_only_inside_the_store(self):
        self.installed()
        (self.state / 'images').rename(self.state / 'images.real')
        other = self.state / 'other'
        other.mkdir()
        victim = other / (KEY + '.sqsh')
        victim.write_bytes(b'x')
        os.symlink(other, self.state / 'images')
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.image_remove(self.state, KEY, os.getuid())
        self.assertTrue(victim.exists())
        os.unlink(self.state / 'images')
        (self.state / 'images.real').rename(self.state / 'images')
        self.assertEqual(self.fm.image_remove(self.state, KEY, os.getuid()), 0)
        self.assertFalse((self.state / 'images' / (KEY + '.sqsh')).exists())


class F4KillrunPidfd(unittest.TestCase):
    def test_signals_only_through_pidfds(self):
        src = (TOOLS / 'killrun.py').read_text()
        self.assertNotIn('os.kill(', src)
        self.assertIn('signal.pidfd_send_signal(fd, sig)', src)
        self.assertIn('os.pidfd_open(p)', src)
        body = src[src.index('def pin('):src.index('def scan(')]
        self.assertLess(body.index('pidfd_open'), body.index('real_uid(p)'))   # uid read after the process is pinned

    def test_kills_the_launch_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o700)
            d = os.path.realpath(d)
            root = d + '/dn-00000000/p'
            nap = [sys.executable, '-c', 'import time; time.sleep(60)']
            mine = subprocess.Popen(nap + [root])
            other = subprocess.Popen(nap + [d + '/dn-11111111/p'])
            time.sleep(0.3)
            try:
                r = subprocess.run([sys.executable, '-B', str(TOOLS / 'killrun.py'), '--state', d, 'TERM', root],
                                   capture_output=True, text=True, timeout=60)
                self.assertIn('TERM %d ' % mine.pid, r.stdout, r.stdout + r.stderr)
                self.assertIn('killrun survivors: none', r.stdout, r.stdout + r.stderr)
                self.assertIsNotNone(mine.wait(timeout=10))
                self.assertIsNone(other.poll())
            finally:
                for p in (mine, other):
                    if p.poll() is None:
                        p.kill()
                        p.wait()

    def test_a_pid_that_exits_after_the_scan_is_never_signalled(self):
        """the pidfd outlives the pid: once the found process is gone, sends fail with ESRCH instead of reaching a reuser"""
        p = subprocess.Popen(['sleep', '60'])
        fd = os.pidfd_open(p.pid)
        p.kill()
        p.wait()
        with self.assertRaises(ProcessLookupError):
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        os.close(fd)


class F5StallsnapFullIds(unittest.TestCase):
    def setUp(self):
        self.ss = load('stallsnap_r4', TOOLS / 'stallsnap.py')
        self.ss.UID, self.ss.GID = os.getuid(), os.getgid()

    def test_own_process_accepted_and_read_through_the_fd(self):
        fd = self.ss.proc_fd(os.getpid())
        self.assertIsNotNone(fd)
        os.close(fd)
        t = self.ss.snap_threads(os.getpid())
        self.assertGreaterEqual(t['threads'], 1)
        self.assertTrue(t['maps'])

    def test_any_differing_id_refused(self):
        """a setuid-root program the caller started has ruid = caller but euid/suid = 0: modelled by a gid that differs"""
        self.ss.GID = os.getgid() + 1
        self.assertIsNone(self.ss.proc_fd(os.getpid()))
        self.assertEqual(self.ss.snap_threads(os.getpid()), {'gone': True})
        self.ss.GID = os.getgid()
        if os.getuid() != 0:
            self.assertIsNone(self.ss.proc_fd(1))   # root's

    def test_all_four_ids_and_dumpable(self):
        src = (TOOLS / 'stallsnap.py').read_text()
        self.assertIn("ids.get('Uid') == [UID] * 4 and ids.get('Gid') == [GID] * 4 and os.fstat(fd).st_uid == UID", src)
        self.assertIn("rd_at(b, 'syscall', user=True)", src)
        self.assertIn("rd_at(pfd, 'maps', 4 << 20, user=True)", src)
        self.assertNotIn("rd('/proc/", src)

    def test_gone_process(self):
        p = subprocess.Popen(['sleep', '60'])
        p.kill()
        p.wait()
        self.assertIsNone(self.ss.proc_fd(p.pid))


class F6BindReadOnlyBeforeAttach(unittest.TestCase):
    def setUp(self):
        self.fm = load('frostline_mount_r4b', TOOLS / 'frostline_mount.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(os.path.realpath(self.tmp.name))
        self.view = self.state / 'protected' / 'views' / ('a' * 64) / 'runtime-resources'
        self.view.mkdir(parents=True)
        self.target = self.state / 'dn-0123abcd' / 'p' / 'runtime-resources'
        self.target.mkdir(parents=True)
        self.p = [mock.patch.dict(os.environ, {'SUDO_UID': str(os.getuid() or 1000), 'SUDO_GID': str(os.getgid())}),
                  mock.patch.object(self.fm.os, 'geteuid', lambda: 0), mock.patch.object(self.fm, 'state_root', lambda: self.state),
                  mock.patch.object(self.fm, 'host_namespace', lambda: None)]   # canon4.37.7.1 (#792): not root here, PID 1's namespace is unreadable
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def test_bind_through_the_new_mount_api_on_the_checked_fds(self):
        seen = []
        with mock.patch.object(self.fm, 'bind_ro_fd', lambda v, t: seen.append(
                (os.readlink('/proc/self/fd/%d' % v), os.readlink('/proc/self/fd/%d' % t))) or 0), \
                mock.patch.object(self.fm.subprocess, 'run', lambda *a, **k: self.fail('mount(8) bind')):
            self.assertEqual(self.fm.main(['mount', '--bind', '-o', 'ro', str(self.view), str(self.target)]), 0)
        self.assertEqual(seen, [(str(self.view), str(self.target))])

    def test_no_new_mount_api_refused(self):
        with mock.patch.object(self.fm, 'bind_ro_fd', lambda v, t: None), mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.fm.main(['mount', '--bind', '-o', 'ro', str(self.view), str(self.target)])

    def test_flags_set_before_move(self):
        src = (TOOLS / 'frostline_mount.py').read_text()
        body = src[src.index('def bind_ro_fd('):src.index('def image_pin(')]
        self.assertLess(body.index('SYS_MOUNT_SETATTR'), body.index('SYS_MOVE_MOUNT'))
        self.assertIn('MOUNT_ATTR_RDONLY | MOUNT_ATTR_NOSUID | MOUNT_ATTR_NODEV', body)
        self.assertNotIn('AT_RECURSIVE', body)
        self.assertNotIn('MS_REMOUNT', src)


class F7Bounds(unittest.TestCase):
    def test_fifo_output_refused_without_hanging(self):
        ss = load('stallsnap_r4c', TOOLS / 'stallsnap.py')
        with tempfile.TemporaryDirectory() as d:
            os.mkfifo(d + '/summary.json')
            dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            t0 = time.monotonic()
            try:
                with self.assertRaises(OSError):
                    ss.write_at(dfd, 'summary.json', '{}')
            finally:
                os.close(dfd)
            self.assertLess(time.monotonic() - t0, 2)

    def test_capture_skips_a_fifo_and_goes_on(self):
        src = (TOOLS / 'stallsnap.py').read_text()
        body = src[src.index('def capture('):src.index('def run_file(')]
        self.assertNotIn('write_at(', body)
        self.assertIn("write_soft(dfd, 'summary.json'", body)

    def test_deadline_caps(self):
        self.assertIn('min(float(argv[2]), 90000)', (TOOLS / 'stallsnap.py').read_text())
        env = dict(os.environ, SUDO_UID=str(os.getuid() or 1000), SUDO_GID=str(os.getgid()))
        r = subprocess.run(['bash', str(TOOLS / 'sigtrace.sh'), str(os.getpid()), '90001', '/tmp/x'], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('at most 90000', r.stderr)


if __name__ == '__main__':
    unittest.main()
