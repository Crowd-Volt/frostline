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


class SigtraceInjection(unittest.TestCase):
    """R1a: `end=$((SECONDS + BOUND))` ran `a[$(CMD)]` as root; the arguments are now plain integers before any arithmetic"""

    def run_sig(self, *args, env=None):
        e = dict(os.environ)
        e.pop('SUDO_UID', None)
        e.pop('SUDO_GID', None)
        e.update(env or {})
        return subprocess.run(['bash', str(TOOLS / 'sigtrace.sh')] + list(args), capture_output=True, text=True, env=e, timeout=30)

    def test_the_class_of_bug_is_real(self):
        """guard: bash arithmetic on a caller string runs a command substitution in an array subscript"""
        with tempfile.TemporaryDirectory() as d:
            mark = Path(d) / 'ran'
            subprocess.run(['bash', '-c', 'B=$1; e=$((SECONDS + B))', '_', 'a[$(touch %s)]' % mark], capture_output=True, timeout=30)
            self.assertTrue(mark.exists())

    def test_subscript_injection_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in (('1', 'a[$(touch %s/b)]' % d, '/dev/null'), ('a[$(touch %s/p)]' % d, '5', '/dev/null'),
                        ('1', '5+1', '/dev/null'), ('1', '0x10', '/dev/null'), ('1', '', '/dev/null'), ('-1', '5', '/dev/null')):
                for env in ({}, {'SUDO_UID': str(os.getuid() or 1000), 'SUDO_GID': '1000'}):
                    r = self.run_sig(*bad, env=env)
                    self.assertEqual(r.returncode, 2, (bad, r.stderr))
                    self.assertIn('refused', r.stderr)
            self.assertEqual(os.listdir(d), [], 'a command ran')

    def test_needs_sudo_uid_and_an_own_pid(self):
        r = self.run_sig(str(os.getpid()), '5', '/dev/null')
        self.assertEqual(r.returncode, 2)
        self.assertIn('SUDO_UID', r.stderr)
        r = self.run_sig('1', '5', '/dev/null', env={'SUDO_UID': '4242', 'SUDO_GID': '4242'})   # pid 1 is not uid 4242's
        self.assertEqual(r.returncode, 2)
        self.assertIn('not a process of uid', r.stderr)

    def test_out_is_never_opened_by_the_root_shell(self):
        src = (TOOLS / 'sigtrace.sh').read_text()
        code = [l for l in src.splitlines() if not l.lstrip().startswith('#')]
        self.assertFalse(any('"$OUT"' in l and '>' in l and 'setpriv' not in l and 'sigtrace-writer' not in l for l in code),
                         'the root shell redirects into OUT')
        self.assertNotIn('truncate', '\n'.join(code))
        self.assertIn('setpriv --reuid="$SUDO_UID"', src)


class StallsnapLinks(unittest.TestCase):
    """R1b: PREFIX/RUN must be STATE/dn-*/p and STATE/runs/<run>, reached without links and owned by the caller; every write
    is by dir fd with O_NOFOLLOW (as the caller under sudo)"""

    def setUp(self):
        self.ss = load('stallsnap_t81', TOOLS / 'stallsnap.py')
        self.ss.UID, self.ss.GID = os.getuid(), os.getgid()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.realpath(self.tmp.name)
        self.prefix = Path(self.state, 'dn-0123abcd', 'p')
        (self.prefix / 'private/var/run').mkdir(parents=True)
        (self.prefix / 'frames').mkdir()
        self.run = Path(self.state, 'runs', 'agent-1')
        (self.run / 'run').mkdir(parents=True)
        self.victim = Path(self.state, 'victim')
        self.victim.write_text('keep\n')

    def tearDown(self):
        self.tmp.cleanup()

    def refused(self, fn):
        with mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit) as c:
                fn()
        self.assertEqual(c.exception.code, 2)

    def test_prefix_and_run_shapes(self):
        o = self.ss.open_under
        os.close(o(self.state, str(self.prefix), [r'dn-[0-9a-f]{8}', r'p']))
        os.close(o(self.state, str(self.run), [r'runs', r'[A-Za-z0-9][A-Za-z0-9._-]{0,200}']))
        for bad in ('/etc', '/tmp/dn-0123abcd/p', self.state + '/dn-0123abcd', self.state + '/dn-0123abcd/p/..',
                    self.state + '/dn-zz/p', self.state + '/runs/../dn-0123abcd'):
            self.refused(lambda: o(self.state, bad, [r'dn-[0-9a-f]{8}', r'p']))

    def test_link_component_refused(self):
        real = Path(self.state, 'dn-feedf00d')
        real.mkdir()
        (real / 'p').mkdir()
        Path(self.state, 'dn-0badc0de').symlink_to(real)
        self.refused(lambda: self.ss.open_under(self.state, self.state + '/dn-0badc0de/p', [r'dn-[0-9a-f]{8}', r'p']))
        (self.run.parent / 'agent-2').symlink_to('/etc')
        self.refused(lambda: self.ss.open_under(self.state, str(self.run.parent / 'agent-2'), [r'runs', r'.+']))

    def test_other_owner_refused(self):
        self.ss.UID = os.getuid() + 1
        self.refused(lambda: self.ss.open_under(self.state, str(self.prefix), [r'dn-[0-9a-f]{8}', r'p']))

    def test_dserver_request_link_not_followed(self):
        """the review's exploit: PREFIX/private/var/run/frostline-dserver-snapshot.req -> a file root would write and chown"""
        req = self.prefix / 'private/var/run/frostline-dserver-snapshot.req'
        req.symlink_to(self.victim)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        try:
            out = self.ss.dserver_request()
        finally:
            os.close(self.ss.PFD)
        self.assertTrue(out.startswith('request failed'), out)
        self.assertEqual(self.victim.read_text(), 'keep\n')
        self.assertTrue(req.is_symlink())

    def test_dserver_request_dir_link_not_followed(self):
        os.rmdir(self.prefix / 'private/var/run')
        (self.prefix / 'private/var/run').symlink_to(self.state)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        try:
            self.assertEqual(self.ss.dserver_request(), 'server request directory not ready')
        finally:
            os.close(self.ss.PFD)
        self.assertFalse(Path(self.state, 'frostline-dserver-snapshot.req').exists())

    def test_capture_links_not_followed(self):
        """RUN/stallsnap planted as a link (root used to mkdir/write through it)"""
        elsewhere = Path(self.state, 'elsewhere')
        elsewhere.mkdir()
        (self.run / 'stallsnap').symlink_to(elsewhere)
        self.ss.RFD = os.open(self.run, self.ss.DIRF)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        self.ss.OUT = self.run / 'stallsnap'
        try:
            with self.assertRaises(OSError):
                self.ss.capture(1, 'manual', {})
        finally:
            os.close(self.ss.RFD)
            os.close(self.ss.PFD)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_capture_writes_in_place_and_file_links_replaced_not_followed(self):
        self.ss.RFD = os.open(self.run, self.ss.DIRF)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        self.ss.OUT = self.run / 'stallsnap'
        (self.run / 'stallsnap' / '1-manual').mkdir(parents=True)
        (self.run / 'stallsnap' / '1-manual' / 'summary.json').symlink_to(self.victim)
        try:
            with mock.patch.object(self.ss, 'run_processes', lambda: []), mock.patch('sys.stdout'):
                self.ss.capture(1, 'manual', {})   # O_NOFOLLOW on the planted link: refused and skipped (L4-0243), not followed
                self.ss.capture(2, 'manual', {})
            self.assertTrue((self.run / 'stallsnap' / '1-manual' / 'summary.json').is_symlink())
        finally:
            os.close(self.ss.RFD)
            os.close(self.ss.PFD)
        self.assertEqual(self.victim.read_text(), 'keep\n')
        self.assertTrue((self.run / 'stallsnap' / '2-manual' / 'done').is_file())

    def test_pid_files_only_name_own_processes(self):
        (self.prefix / 'frames' / 'client-pid.txt').write_text('1\n')   # pid 1 is root's (or not ours)
        self.ss.PFD = os.open(self.prefix, self.ss.DIRF)
        self.ss.RFD = os.open(self.run, self.ss.DIRF)
        self.ss.PREFIX = str(self.prefix)
        try:
            roles = self.ss.run_processes()
        finally:
            os.close(self.ss.PFD)
            os.close(self.ss.RFD)
        if os.getuid() != 0:
            self.assertNotIn((1, 'app'), roles)

    def test_args_refused(self):
        for argv in (['a', 'b'], [str(self.prefix), str(self.run), '1e9', '1'], [str(self.prefix), str(self.run), '5', 'x']):
            self.refused(lambda: self.ss._args(argv))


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


class KillrunArgs(unittest.TestCase):
    """R1 audit: a fixed signal set, plain roots under the state root, only the caller's processes under sudo"""

    def kr(self, *args):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o700)
            d = os.path.realpath(d)
            return subprocess.run([sys.executable, '-B', str(TOOLS / 'killrun.py'), '--state', d] +
                                  [a.replace('STATE', d) for a in args], capture_output=True, text=True, timeout=60)

    def test_signal_set(self):
        for s in ('IGN', 'DFL', 'BLOCK', 'SETMASK', 'garbage'):
            r = self.kr(s, 'STATE/dn-00000000/p')
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('SIGNAL must be one of', r.stderr)

    def test_roots_without_dot_parts(self):
        for root in ('STATE/../etc', 'STATE/./x/../..', 'STATE//etc', 'STATE/..'):
            r = self.kr('--list', 'LIST', root)
            self.assertNotEqual(r.returncode, 0, root)
            self.assertIn('no launch roots', r.stderr)
        self.assertEqual(self.kr('--list', 'LIST', 'STATE/dn-00000000/p').returncode, 0)

    def test_owner_filter_in_scan(self):
        src = (TOOLS / 'killrun.py').read_text()
        self.assertIn("if OWNER is not None and real_uid(p) != OWNER:", src)


class InstallerSudoersDraft(unittest.TestCase):
    """R6: the sudoers draft is a mktemp file, never /tmp/frostline-sudoers.$$. review 20: the apply-phase candidate is a
    hidden sibling of the destination, validated there and renamed into place, so no cross-filesystem move can expose a
    window with no file or a half-written one."""

    def test_mktemp(self):
        src = (TOOLS.parent / 'kit' / 'install.sh').read_text()
        self.assertNotIn('frostline-sudoers.$$', src)
        self.assertIn('SUDOERS_TMP=$(mktemp /tmp/frostline-sudoers.XXXXXXXX)', src)   # the plan/check draft
        self.assertIn('SUDOERS_TMP=$(mktemp "$(dirname "$SUDOERS")/.frostline-sudoers.XXXXXXXX")', src)
        self.assertIn('visudo -c -f "$1"', src)
        self.assertIn('os.replace(tmp, dst)', src)
        self.assertNotIn('&& mv $SUDOERS_TMP $SUDOERS', src)
        r = subprocess.run(['bash', '-n', str(TOOLS.parent / 'kit' / 'install.sh')], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main()
