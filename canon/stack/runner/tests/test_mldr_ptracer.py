"""lab 3 v166 D253 (#1023 follow-up D): the runner names this generation's darlingserver to mldr as "PID:INODE" (D314: the
pidfs inode of a pidfd for it) only after checking that /proc/PID/exe is the kit server (same device and inode); mldr then
grants ptrace to that task alone, found by a pidfd, without reading /proc (a device's /proc may hide it, #2134).
Run: python3 -m unittest canon/stack/runner/tests/test_mldr_ptracer.py"""
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from _names import RUNNER_PY

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / RUNNER_PY).read_text()
EXEC = (REPO / 'canon/stack/tools/frostline_exec.py').read_text()


def ptracer_for():
    m = re.search(r'^def ptracer_for\(server_pid, server_path\):\n(?:    .*\n)+', RUN, re.M)
    assert m, 'run.py has no ptracer_for()'
    ns = {'os': os}
    exec(m.group(0), ns)
    return ns['ptracer_for']


def pidfs_inode(pid):
    fd = os.pidfd_open(pid)
    try:
        return os.fstat(fd).st_ino
    finally:
        os.close(fd)


def wait_for_server_exec(proc, server):
    deadline = time.monotonic() + 5
    exe = Path(f'/proc/{proc.pid}/exe')
    while True:
        try:
            if exe.samefile(server):
                return
        except (FileNotFoundError, PermissionError):
            pass
        if proc.poll() is not None or time.monotonic() >= deadline:
            raise AssertionError(f'process {proc.pid} never exposed executable {server}')
        time.sleep(0.005)


@unittest.skipUnless(sys.platform.startswith('linux'), 'reads /proc')
class MldrPtracer(unittest.TestCase):
    def setUp(self):
        server = shutil.which('sleep')
        self.proc = subprocess.Popen([server, '30'])
        self.addCleanup(self.proc.wait)
        self.addCleanup(self.proc.kill)
        wait_for_server_exec(self.proc, server)

    def test_the_server_binary_gives_pid_and_its_pidfs_inode(self):
        value = ptracer_for()(self.proc.pid, os.path.realpath(shutil.which('sleep')))
        pid, inode = value.split(':')
        self.assertEqual(int(pid), self.proc.pid)
        self.assertEqual(int(inode), pidfs_inode(self.proc.pid))

    def test_another_binary_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'does not run the kit server'):
            ptracer_for()(self.proc.pid, sys.executable)

    def test_every_generation_and_the_kept_server_name_it_and_exec_passes_it(self):
        self.assertEqual(len(re.findall(r"env\['__mldr_ptracer'\] = ptracer_for\(", RUN)), 2)
        self.assertIn("'__mldr_ptracer'", EXEC)


SERIES = REPO / 'canon/darling/series'
D253 = sorted(SERIES.glob('*-D253-*.patch'))
D314 = sorted(SERIES.glob('*-D314-*.patch'))   # mldr's check as the series leaves it: src/startup/mldr/ptracer.c


def added_lines(patch, path_suffix):
    """the '+' lines of one file's hunks in a git patch"""
    out, on = [], False
    for line in patch.splitlines():
        if line.startswith('diff --git '):
            on = line.endswith(path_suffix)
        elif on and line.startswith('+') and not line.startswith('+++'):
            out.append(line[1:])
    return out


@unittest.skipUnless(D253, 'the Darling series is not in this tree')
class D253Series(unittest.TestCase):
    """core-438: the findings D253 answers (REVIEW-1023 follow-up D, REVIEW-1002 A, REVIEW-1042 residual) and the re-cut's
    own finding on main (exec reads control/launch.json), each as a check"""
    def setUp(self):
        self.assertEqual(len(D253), 1, D253)
        self.patch = D253[0].read_text()

    def test_no_process_keeps_ptracer_any(self):
        # REVIEW-1023 D / REVIEW-1002 A: every mldr process called PR_SET_PTRACER_ANY, and D151's fork child re-granted ANY
        removed = [l for l in self.patch.splitlines() if l.startswith('-') and 'PR_SET_PTRACER_ANY' in l]
        self.assertTrue(any('mldr' in l or 'prctl(PR_SET_PTRACER, PR_SET_PTRACER_ANY' in l for l in removed), removed)
        self.assertTrue(any('__NR_prctl' in l for l in removed), 'the fork child grant (D151) must change too')
        for f in ('mldr/mldr.c', 'process/fork.c', 'process/execve.c'):
            code = [l for l in added_lines(self.patch, f) if not l.lstrip().startswith('//')]
            self.assertFalse([l for l in code if 'PTRACER_ANY' in l or '-1L' in l], f)

    def test_fork_child_regrants_only_a_checked_pid(self):
        # review of D253 P1 (fork): the child re-runs mldr's whole check, and a refusal ends it before check-in
        fork = '\n'.join(added_lines(self.patch, 'process/fork.c'))
        self.assertIn('__dserver_ptracer_regrant() != 0', fork)
        self.assertNotIn('__NR_prctl', fork)
        self.assertRegex(fork, r'__dserver_ptracer_regrant\(\) != 0\) \{\n.*\n\s*__simple_abort\(\);')
        f = FORK_C_AFTER()
        if f is not None:
            self.assertLess(f.index('__dserver_ptracer_regrant() != 0'), f.index('dserver_rpc_checkin('))

    def test_exec_route_gets_each_generations_server(self):
        # core-438 finding: main's `frostline exec` reads only control/launch.json (lab 3 v163), first written before any
        # server exists; without a rewrite after the generation's grant, exec's mldr would find __mldr_ptracer unset
        m = re.search(r"env\['__mldr_ptracer'\] = ptracer_for\(server\.proc\.pid.*\n((?:.*\n){0,8})", RUN)
        self.assertIsNotNone(m)
        self.assertIn("control_launch_write(control, record['launch']['argv'], env, args.device_host)", m.group(1))


def FORK_C_AFTER():
    """fork.c as the series leaves it, when a Darling tree is beside the repo (core-438's host tree); else None"""
    t = Path(os.environ.get('FL_DARLING_TREE', str(REPO.parent.parent / 'src/darling')))
    f = t / 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/process/fork.c'
    return f.read_text() if f.is_file() and '__dserver_ptracer_regrant' in f.read_text() else None


def grant_source(patch):
    """mldr's ptracer check as D314 leaves it (the whole of src/startup/mldr/ptracer.c), with test-only seams: the Yama file
    (FL_TEST_YAMA) and prctl (FL_TEST_PRCTL=fail, or kill: SIGKILL the target right after the grant); every prctl call is
    logged to stderr. main: `start` runs grant_ptracer, `regrant PID INODE` the fork child's check."""
    code = '\n'.join(added_lines(patch, 'mldr/ptracer.c')).replace('"/proc/sys/kernel/yama/ptrace_scope"', 'fl_test_yama()')
    return ('#define _GNU_SOURCE\n#include <errno.h>\n#include <fcntl.h>\n#include <limits.h>\n#include <poll.h>\n#include <signal.h>\n'
            '#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n#include <unistd.h>\n#include <sys/prctl.h>\n'
            '#include <sys/stat.h>\n#include <sys/syscall.h>\n#include <sys/wait.h>\n'
            'static const char* fl_test_yama(void) { const char* y = getenv("FL_TEST_YAMA"); return y ? y : "/proc/sys/kernel/yama/ptrace_scope"; }\n'
            'static int fl_prctl(int op, unsigned long a, unsigned long b, unsigned long c, unsigned long d) {\n'
            '  const char* m = getenv("FL_TEST_PRCTL"); fprintf(stderr, "prctl %d %lu\\n", op, a);\n'
            '  if (m && !strcmp(m, "fail") && a) { errno = EINVAL; return -1; }\n'
            '  int r = prctl(op, a, b, c, d);\n'
            '  if (m && !strcmp(m, "kill") && a) { int fd = (int) syscall(__NR_pidfd_open, (pid_t) a, 0); kill((pid_t) a, SIGKILL);\n'
            '      struct pollfd x = { .fd = fd, .events = POLLIN }; poll(&x, 1, 2000); close(fd); }\n'
            '  return r; }\n'
            '#define prctl fl_prctl\n' + code + '\n#undef prctl\n'
            'int main(int argc, char** argv) {\n'
            '  if (argc > 1 && !strcmp(argv[1], "regrant")) { __mldr_ptracer_pid = atoi(argv[2]); __mldr_ptracer_ino = strtoull(argv[3], 0, 10);\n'
            '    int r = __mldr_ptracer_regrant(); printf("regrant %d\\n", r); return r ? 1 : 0; }\n'
            '  grant_ptracer(); printf("granted %d %s\\n", __mldr_ptracer_pid, __mldr_ptracer_text); return 0; }\n')


@unittest.skipUnless(D314 and sys.platform.startswith('linux') and shutil.which('cc'), 'needs the series, Linux and cc')
class GrantPtracerOnHost(unittest.TestCase):
    """mldr's check, compiled from the series patch and run against real processes: only the live task whose pidfs inode
    the runner read gets the grant; anything else refuses to start"""
    @classmethod
    def setUpClass(cls):
        import tempfile
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / 'g.c').write_text(grant_source(D314[0].read_text()))
        subprocess.run(['cc', '-O0', '-o', str(cls.tmp / 'grant'), str(cls.tmp / 'g.c')], check=True, capture_output=True)
        cls.server = cls.tmp / 'darlingserver'   # a process whose comm is darlingserver
        shutil.copy2(os.path.realpath(shutil.which('sleep')), cls.server)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def spawn(self, exe):
        p = subprocess.Popen([str(exe), '30'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        # Popen can return before the child has finished its exec: /proc/PID/exe is still the parent's python for a moment
        # (MEASURED on the check-pool runners, aarch64 kernel 7.0: 1 spawn in 2000), and ptracer_for() then refuses with
        # "does not run the kit server". Every test below names the process to ptracer_for or mldr, so wait for the exec first.
        wait_for_server_exec(p, exe)
        return p

    def grant(self, value):
        env = {k: v for k, v in os.environ.items() if k != '__mldr_ptracer'}
        if value is not None:
            env['__mldr_ptracer'] = value
        return subprocess.run([str(self.tmp / 'grant')], env=env, capture_output=True, text=True)

    def test_the_checked_server_is_granted(self):
        p = self.spawn(self.server)
        value = ptracer_for()(p.pid, str(self.server))
        r = self.grant(value)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'granted %d %s' % (p.pid, value)), r.stderr)

    def assertRefused(self, value, reason):
        r = self.grant(value)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stderr, r'frostline-ptracer-refused pid=\d+ reason=%s ' % reason)
        self.assertNotIn('granted', r.stdout)

    def test_unset_or_malformed_never_falls_back_to_any(self):
        self.assertRefused(None, 'unset')
        self.assertRefused('', 'unset')
        self.assertRefused('abc', 'not-a-pid')
        self.assertRefused('1:5', 'not-a-pid')
        self.assertRefused('%d' % os.getpid(), 'not-a-pid')
        self.assertRefused('%d:' % os.getpid(), 'no-inode')

    def test_another_process_is_refused(self):
        server = self.spawn(self.server)
        other = self.spawn(shutil.which('sleep'))
        self.assertRefused('%d:%d' % (other.pid, pidfs_inode(server.pid)), 'not-the-checked-server')

    def test_a_recycled_pid_is_refused(self):
        p = self.spawn(self.server)
        pid, inode = ptracer_for()(p.pid, str(self.server)).split(':')
        self.assertRefused('%s:%d' % (pid, int(inode) + 1), 'not-the-checked-server')

    def test_the_check_reads_no_proc(self):
        """#2134: a device's /proc may be hidepid=invisible, which hides darlingserver (outside the guard's Landlock domain)
        from mldr. The check finds the server by its pidfd alone: granted with /proc covered by an empty tmpfs (a user and
        mount namespace of the test's own), and its code names no /proc path but the Yama setting."""
        code = [l.split('//')[0] for l in added_lines(D314[0].read_text(), 'mldr/ptracer.c') if not l.lstrip().startswith(('*', '/*'))]
        self.assertEqual([l for l in code if '/proc' in l], ['\tint fd = open("/proc/sys/kernel/yama/ptrace_scope", O_RDONLY | O_CLOEXEC);'])
        unshare = shutil.which('unshare')
        probe = subprocess.run([unshare or 'unshare', '-Urm', 'true'], capture_output=True) if unshare else None
        if not probe or probe.returncode != 0:
            self.skipTest('no unprivileged user namespaces here')
        p = self.spawn(self.server)
        value = ptracer_for()(p.pid, str(self.server))
        yama = self.tmp / 'yama1'
        yama.write_text('1\n')
        r = subprocess.run([unshare, '-Urm', 'sh', '-c', 'mount -t tmpfs none /proc && ls /proc | wc -l && exec "$0"', str(self.tmp / 'grant')],
                           env=dict(os.environ, __mldr_ptracer=value, FL_TEST_YAMA=str(yama)), capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.split()), (0, ['0', 'granted', str(p.pid), value]), r.stderr)

    def test_a_dead_server_is_refused(self):
        p = self.spawn(self.server)
        value = ptracer_for()(p.pid, str(self.server))
        p.kill()
        p.wait()
        r = self.grant(value)
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stderr, r'reason=(pidfd|gone) ')


if __name__ == '__main__':
    unittest.main()
