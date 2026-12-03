"""lab 4 L4-0240 (review #3 R1, R6): the service user's four sudo root helpers (install.sh: `killrun.py *`,
`frostline_mount.py *`, `stallsnap.py *`, `sigtrace.sh *`) must not hand root to whoever runs as the service user.
Each review exploit is inverted here: sigtrace's arithmetic injection, stallsnap's link-following write + chown, the mount
helper's check-then-mount path swap, killrun's signal/root arguments, and the installer's predictable sudoers draft.
These run without root: the helpers' checks are exercised directly (root-only steps are stubbed and inspected).
Run: python3 -m unittest canon/stack/tools/tests/test_root_helpers.py"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class MountSwap(unittest.TestCase):
    """R1c: bind/tmpfs/umount targets are opened by fd (no link components) and mounted through /proc/self/fd/N, so a swap
    between the check and the mount cannot move the mount"""

    def setUp(self):
        self.fm = load('frostline_mount_t81', TOOLS / 'frostline_mount.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(os.path.realpath(self.tmp.name))
        self.prefix = self.state / 'dn-0123abcd' / 'p'
        self.prefix.mkdir(parents=True)
        self.victim = self.state / 'victim'
        self.victim.mkdir()
        self.env = mock.patch.dict(os.environ, {'SUDO_UID': str(os.getuid() or 1000), 'SUDO_GID': str(os.getgid())})
        self.env.start()
        self.p = [mock.patch.object(self.fm.os, 'geteuid', lambda: 0), mock.patch.object(self.fm, 'state_root', lambda: self.state),
                  mock.patch.object(self.fm, 'host_namespace', lambda: None)]   # canon4.37.7.1 (#792): not root here, PID 1's namespace is unreadable
        for x in self.p:
            x.start()
        self.calls = []

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.env.stop()
        self.tmp.cleanup()

    def fake_run(self, cmd, **kw):
        fdpaths = {a: os.readlink(a) for a in cmd if a.startswith('/proc/self/fd/')}
        self.calls.append((cmd, fdpaths, kw.get('pass_fds')))
        return subprocess.CompletedProcess(cmd, 0)

    def test_tmpfs_mounts_the_checked_directory_even_after_a_swap(self):
        real_listdir = os.listdir

        def swap_then_list(x):   # the attacker swaps p for a link to the victim right after the open
            if isinstance(x, int) and not self.prefix.is_symlink():
                os.rename(self.prefix, self.state / 'dn-0123abcd' / 'p.real')
                os.symlink(self.victim, self.prefix)
            return real_listdir(x)
        with mock.patch.object(self.fm.os, 'listdir', swap_then_list), mock.patch.object(self.fm.subprocess, 'run', self.fake_run):
            rc = self.fm.main(['tmpfs', str(self.prefix), str(256 << 20)])
        self.assertEqual(rc, 0)
        cmd, fdpaths, pass_fds = self.calls[-1]
        self.assertIn('--no-canonicalize', cmd)
        self.assertEqual(list(fdpaths.values()), [str(self.state / 'dn-0123abcd' / 'p.real')])   # not the victim
        self.assertTrue(pass_fds)

    def test_tmpfs_link_prefix_refused(self):
        os.rmdir(self.prefix)
        os.symlink(self.victim, self.prefix)
        with mock.patch.object(self.fm.subprocess, 'run', self.fake_run), mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                self.fm.main(['tmpfs', str(self.prefix), str(256 << 20)])
        self.assertEqual(self.calls, [])

    def test_parent_link_refused(self):
        """a link higher up (dn-* itself) is refused by the component walk, not only by realpath"""
        fd = None
        os.rename(self.state / 'dn-0123abcd', self.state / 'real-dn')
        os.symlink(self.state / 'real-dn', self.state / 'dn-0123abcd')
        with mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                fd = self.fm.open_walk(self.state, self.prefix, os.getuid())
        self.assertIsNone(fd)

    def test_bind_by_fd(self):
        """L4-0243: the bind goes through the new mount API on the two checked fds (test_root_helpers_review4.F6)"""
        view = self.state / 'protected' / 'views' / ('a' * 64) / 'runtime-resources'
        view.mkdir(parents=True)
        target = self.prefix / 'runtime-resources'
        target.mkdir()
        seen = []
        with mock.patch.object(self.fm, 'bind_ro_fd', lambda v, t: seen.append(
                sorted([os.readlink('/proc/self/fd/%d' % v), os.readlink('/proc/self/fd/%d' % t)])) or 0):
            self.assertEqual(self.fm.main(['mount', '--bind', '-o', 'ro', str(view), str(target)]), 0)
        self.assertEqual(seen, [sorted([str(view), str(target)])])

    def test_size_and_args(self):
        for argv in (['tmpfs', str(self.prefix), '1e9'], ['tmpfs', str(self.prefix), '-5'], ['umount', '-x', str(self.prefix)],
                     ['tmpfs', str(self.state / 'dn-0123abcd' / 'p' / '..' / 'p'), str(256 << 20)]):
            with mock.patch.object(self.fm.subprocess, 'run', self.fake_run), mock.patch('sys.stderr'):
                with self.assertRaises(SystemExit):
                    self.fm.main(argv)
        self.assertEqual(self.calls, [])

    def test_umount_only_a_mount_root(self):
        """not a mount point: nothing is unmounted (umount2 is never called)"""
        with mock.patch.object(self.fm, 'umount_fd', lambda fd: self.fail('umount2 on a plain directory')):
            self.assertEqual(self.fm.main(['umount', '-l', str(self.prefix)]), 0)


if __name__ == '__main__':
    unittest.main()
