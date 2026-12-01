"""lab 4 L4-0246 (review #5 of #454): one test per LOW/INFO item on the root helpers.
N2: stallsnap drops what it read of a process whose credentials changed (an exec of a setuid program by the same pid) during
the read, re-checked through the same /proc directory fd after every read done as root. N4: killrun reads the real uid again
right before each signal and confirms the pidfd is alive after that read. N5: image-install removes stale root-owned partial
files with no live writer; stallsnap pins run.sh with a pidfd; the FUSE user_allow_other caveat is in the docs and the
installer. N6: install.sh refuses a --state whose parents are not all root-owned without group/other write.
These run without root (the helpers' "root" checks compare with the test's own uid where needed).
Run: python3 -m unittest canon/stack/tools/tests/test_root_helpers_review5.py"""
import contextlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
KIT = TOOLS.parent / 'kit'
DOCS = TOOLS.parents[1] / 'docs'
sys.dont_write_bytecode = True
KEY = 'ios-26.5-23F77-arm64'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Stallsnap(unittest.TestCase):
    def setUp(self):
        self.ss = load('stallsnap_r5', TOOLS / 'stallsnap.py')
        self.ss.UID, self.ss.GID = os.getuid(), os.getgid()
        # "root" reads: geteuid() == 0 makes rd_at treat its fallback opens as root's; as_user is a no-op here
        self.p = [mock.patch.object(self.ss.os, 'geteuid', lambda: 0),
                  mock.patch.object(self.ss, 'as_user', contextlib.nullcontext)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()


class N2StallsnapCredsRecheck(_Stallsnap):
    def test_own_process_still_captured(self):
        t = self.ss.snap_threads(os.getpid())
        self.assertNotIn('dropped', t)
        self.assertGreaterEqual(t['threads'], 1)
        self.assertTrue(t['maps'])
        self.assertTrue(t['rows'][0]['comm'])

    def test_creds_change_after_the_check_drops_everything(self):
        """proc_fd accepts the process; then (an exec of a setuid program) its ids are no longer the caller's: the first read
        done as root is followed by a failed re-check and nothing read from that process is kept"""
        real = self.ss.ids_ok
        calls = []

        def flips(fd):
            calls.append(fd)
            return real(fd) if len(calls) == 1 else False   # 1st = proc_fd's check, then the exec happened
        with mock.patch.object(self.ss, 'ids_ok', flips):
            t = self.ss.snap_threads(os.getpid())
        self.assertIn('dropped', t)
        self.assertNotIn('maps', t)
        self.assertNotIn('rows', t)
        self.assertGreaterEqual(len(calls), 2)

    def test_change_after_the_last_read_is_caught_by_the_final_check(self):
        real = self.ss.ids_ok
        with mock.patch.object(self.ss, 'rd_at', lambda dfd, rel, limit=None, user=False: 'x'):
            pfd_checks = []

            def last_fails(fd):
                pfd_checks.append(fd)
                return real(fd) if len(pfd_checks) == 1 else False
            with mock.patch.object(self.ss, 'ids_ok', last_fails):
                t = self.ss.snap_threads(os.getpid())
        self.assertIn('dropped', t)
        self.assertNotIn('maps', t)

    def test_recheck_goes_through_the_same_fd(self):
        seen = []
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'stack').write_text('safe test stack')
            with mock.patch.object(self.ss, 'ids_ok', lambda fd: seen.append(fd) or True):
                fd = os.open(d, self.ss.DIRF)
                try:
                    self.assertTrue(self.ss.rd_at(fd, 'stack'))
                finally:
                    os.close(fd)
        self.assertEqual(seen, [fd])

    def test_caller_reads_need_no_recheck(self):
        """a read the caller's own credentials could open is not root's: no re-check needed (the kernel checked it)"""
        with mock.patch.object(self.ss.os, 'geteuid', lambda: os.getuid() or 1000), \
                mock.patch.object(self.ss, 'ids_ok', lambda fd: self.fail('re-check on a caller read')):
            fd = os.open('/proc/%d' % os.getpid(), self.ss.DIRF)
            try:
                self.assertTrue(self.ss.rd_at(fd, 'maps', user=True))
            finally:
                os.close(fd)

    def test_run_processes_skips_a_changed_process(self):
        src = (TOOLS / 'stallsnap.py').read_text()
        body = src[src.index('def run_processes('):src.index('def snap_threads(')]
        self.assertIn('except CredsChanged:', body)


class N5StallsnapRunshPidfd(_Stallsnap):
    def test_alive_follows_the_pinned_process_not_the_pid(self):
        p = subprocess.Popen(['sleep', '60'])
        fd = os.pidfd_open(p.pid)
        try:
            self.assertTrue(self.ss.alive(fd))
            p.kill()
            p.wait()
            self.assertFalse(self.ss.alive(fd))
        finally:
            os.close(fd)

    def test_zombie_is_not_alive(self):
        p = subprocess.Popen(['true'])
        fd = os.pidfd_open(p.pid)
        try:
            deadline = time.time() + 5
            while self.ss.alive(fd) and time.time() < deadline:
                time.sleep(0.02)
            self.assertFalse(self.ss.alive(fd))   # exited, not yet reaped
            self.assertIsNone(p.returncode)
        finally:
            p.wait()
            os.close(fd)

    def test_args_pin_before_the_owner_check(self):
        src = (TOOLS / 'stallsnap.py').read_text()
        body = src[src.index('def _args('):src.index("if __name__ == '__main__':")]
        self.assertLess(body.index('os.pidfd_open(runsh)'), body.index('own_pid(runsh)'))
        self.assertNotIn('os.kill(', src)


class N4KillrunRecheck(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        os.chmod(self.d.name, 0o700)
        self.state = os.path.realpath(self.d.name)

    def tearDown(self):
        self.d.cleanup()

    def run_killrun(self, root, env_uid, extra=''):
        """killrun as if root under sudo (geteuid patched to 0, SUDO_UID set), with real_uid answering per pid"""
        code = ('import os, sys, runpy; os.geteuid = lambda: 0; os.setgroups = lambda x: None; os.setresgid = lambda *x: None; os.setresuid = lambda *x: None; sys.argv = %r\n' % (
            ['killrun.py', '--state', self.state, 'TERM', root]) + extra +
            'runpy.run_path(%r, run_name="__main__")\n' % str(TOOLS / 'killrun.py'))
        env = dict(os.environ, SUDO_UID=str(env_uid), SUDO_GID=str(os.getgid()))
        return subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=60, env=env)

    def test_process_that_became_root_after_the_pin_is_not_signalled(self):
        """the uid read at signal time says root (an exec of a setuid program after the scan): no signal, reported, exit 1"""
        root = self.state + '/dn-00000000/p'
        victim = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', root])
        time.sleep(0.3)
        uid = os.getuid() or 1000
        # scan and pin see the caller's uid; the re-read before the signal sees 0
        extra = ('import builtins\n_real_open = builtins.open\nN = {"n": 0}\n'
                 'def _open(p, *a, **k):\n'
                 '    if p == "/proc/%d/status":\n'
                 '        N["n"] += 1\n'
                 '        if N["n"] > 2:\n'
                 '            import io; return io.StringIO("Uid:\\t0\\t0\\t0\\t0\\n")\n'
                 '    return _real_open(p, *a, **k)\n'
                 'builtins.open = _open\n') % victim.pid
        try:
            r = self.run_killrun(root, uid, extra)
            self.assertIn('not signalling %d' % victim.pid, r.stdout, r.stdout + r.stderr)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIsNone(victim.poll())   # still running: it was never signalled
        finally:
            victim.kill()
            victim.wait()

    def test_still_owned_process_is_signalled(self):
        root = self.state + '/dn-00000000/p'
        victim = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', root])
        time.sleep(0.3)
        try:
            r = self.run_killrun(root, os.getuid() or 1000)
            if os.getuid() == 0:
                self.skipTest('needs a non-root uid')
            self.assertIn('killrun survivors: none', r.stdout, r.stdout + r.stderr)
            self.assertEqual(r.returncode, 0)
            self.assertIsNotNone(victim.wait(timeout=10))
        finally:
            if victim.poll() is None:
                victim.kill()
                victim.wait()

    def test_uid_read_before_the_liveness_check(self):
        src = (TOOLS / 'killrun.py').read_text()
        body = src[src.index('def still_owned('):src.index('REFUSED = set()')]
        self.assertLess(body.index('real_uid(pid)'), body.index('pidfd_send_signal(fd, 0)'))
        sw = src[src.index('def signal_and_wait('):]
        self.assertLess(sw.index('still_owned(pid, fd)'), sw.index('send_as_owner(fd, sig)'))


class N5StalePartials(unittest.TestCase):
    def setUp(self):
        self.fm = load('frostline_mount_r5', TOOLS / 'frostline_mount.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.open(self.tmp.name, os.O_RDONLY | os.O_DIRECTORY)
        self.p = mock.patch.object(self.fm, 'ROOT', os.getuid())
        self.p.start()

    def tearDown(self):
        self.p.stop()
        os.close(self.d)
        self.tmp.cleanup()

    def part(self, name, age):
        f = Path(self.tmp.name) / name
        f.write_bytes(b'hsqs' + b'\0' * 100)
        t = time.time() - age
        os.utime(f, (t, t))
        return f

    def test_stale_dead_writer_removed(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        f = self.part('.%s.%d.partial' % (KEY, dead.pid), 3600)
        with mock.patch('sys.stdout'):
            self.assertEqual(self.fm.clean_partials(self.d), [f.name])
        self.assertFalse(f.exists())

    def test_fresh_partial_kept(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        f = self.part('.%s.%d.partial' % (KEY, dead.pid), 30)
        self.assertEqual(self.fm.clean_partials(self.d), [])
        self.assertTrue(f.exists())

    def test_live_writer_kept(self):
        """an old partial whose image-install is still running (stalled on its input) is left to that writer"""
        w = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '/x/frostline_mount.py', 'image-install', KEY])
        try:
            time.sleep(0.2)
            f = self.part('.%s.%d.partial' % (KEY, w.pid), 3600)
            self.assertEqual(self.fm.clean_partials(self.d), [])
            self.assertTrue(f.exists())
        finally:
            w.kill()
            w.wait()

    def test_other_names_links_and_foreign_owner_untouched(self):
        keep = [self.part('%s.sqsh' % KEY, 3600), self.part('.%s.12x.partial' % KEY, 3600), self.part('.evil.1.partial', 3600)]
        decoy = Path(self.tmp.name) / 'decoy'
        decoy.write_text('x')
        link = Path(self.tmp.name) / ('.%s.999999999.partial' % KEY)
        link.symlink_to(decoy)
        with mock.patch.object(self.fm, 'ROOT', os.getuid() + 1):   # a partial not owned by root: not ours, kept
            other = self.part('.%s.999999998.partial' % KEY, 3600)
            self.assertEqual(self.fm.clean_partials(self.d), [])
        with mock.patch('sys.stdout'):
            self.assertEqual(self.fm.clean_partials(self.d), ['.%s.999999998.partial' % KEY])
        for f in keep + [decoy]:
            self.assertTrue(f.exists(), f)
        self.assertTrue(link.is_symlink())
        self.assertFalse(other.exists())

    def test_image_install_cleans_first(self):
        src = (TOOLS / 'frostline_mount.py').read_text()
        body = src[src.index('def image_install('):src.index('def image_open(')]
        self.assertLess(body.index('clean_partials(d)'), body.index('os.open(tmp,'))


class N5FuseCaveat(unittest.TestCase):
    def test_docs_and_installer(self):
        for p in (DOCS / 'ALPHA-KNOWN-ISSUES.md', KIT / 'docs' / 'ALPHA-KNOWN-ISSUES.md'):
            self.assertIn('user_allow_other', p.read_text(), p)
        self.assertIn("user_allow_other' /etc/fuse.conf", (KIT / 'install.sh').read_text())


class N6StateParents(unittest.TestCase):
    """the installer's state_parents_ok, extracted and run with ROOT_UID = this test's uid (so its own temp folders count as
    root-owned)"""
    def check(self, state, root_uid=None):
        src = (KIT / 'install.sh').read_text()
        fn = src[src.index('state_parents_ok() {'):]
        fn = fn[:fn.index('\n}\n') + 3]
        script = 'ROOT_UID=%d\n%s\nstate_parents_ok "$1"\n' % (os.getuid() if root_uid is None else root_uid, fn)
        return subprocess.run(['bash', '-c', script, 'x', state], capture_output=True, text=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(os.path.realpath(self.tmp.name))
        os.chmod(self.base, 0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_path_accepted(self):
        r = self.check('/var/lib/frostline', root_uid=0)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_service_user_writable_parent_refused(self):
        (self.base / 'svc').mkdir(mode=0o755)
        r = self.check(str(self.base / 'svc' / 'state'), root_uid=os.getuid() + 1)   # a parent owned by someone else
        self.assertEqual(r.returncode, 1)
        self.assertIn(str(self.base / 'svc'), r.stdout)
        self.assertIn('must be root-owned', r.stdout)

    def test_group_or_other_writable_parent_refused(self):
        w = self.base / 'shared'
        w.mkdir()
        os.chmod(w, 0o775)
        r = self.check(str(w / 'state'))
        self.assertEqual(r.returncode, 1)
        self.assertIn('%s (owner uid %d, mode 775' % (w, os.getuid()), r.stdout)

    def test_sticky_world_writable_refused(self):
        w = self.base / 'tmpish'
        w.mkdir()
        os.chmod(w, 0o1777)
        r = self.check(str(w / 'a' / 'state'))   # missing parents are skipped; the existing one is checked
        self.assertEqual(r.returncode, 1)
        self.assertIn('mode 1777', r.stdout)

    def test_link_in_the_path_refused(self):
        real = self.base / 'real'
        real.mkdir()
        (self.base / 'ln').symlink_to(real)
        r = self.check(str(self.base / 'ln' / 'state'))
        self.assertEqual(r.returncode, 1)
        self.assertIn('resolves to %s' % (real / 'state'), r.stdout)

    def test_relative_refused(self):
        self.assertEqual(self.check('var/lib/frostline').returncode, 1)

    def test_checked_before_any_change(self):
        # the state is the account's own now; the parent rule guards the kit prefix (root's, run by the account), through
        # prefix_parents_ok, which is state_parents_ok on the prefix's parent
        src = (KIT / 'install.sh').read_text()
        self.assertIn('state_parents_ok "$parent/x"', src)
        check = src.index('if ! bad_prefix=$(prefix_parents_ok "$PREFIX")')
        self.assertLess(check, src.index('# ---- 2. packages'))
        self.assertLess(check, src.index('doit "State folders in $STATE"'))
        self.assertLess(check, src.index('doit "Kit folder $KITS"'))


if __name__ == '__main__':
    unittest.main()
