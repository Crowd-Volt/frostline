"""core-438: one regression per finding of D253's review, against the series' own mldr code
(compiled on the host with test-only seams, see test_mldr_ptracer.grant_source), the runner's lines and exec/test's
environment builders. Each failed on 2cec71fb3c (the reviewed head) and passes after the fixes.
Run: python3 -m unittest canon/stack/runner/tests/test_d253_review.py"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_mldr_ptracer as M   # noqa: E402

TOOLS = M.REPO / 'canon/stack/tools'
YAMA = Path('/proc/sys/kernel/yama/ptrace_scope')


def runner_fn(name, extra=()):
    m = re.search(r'^def %s\(.*\n(?:(?:    .*)?\n)+' % name, M.RUN, re.M)
    assert m, 'run.py has no %s()' % name
    ns = {'os': os}
    for e in extra:
        exec(re.search(r'^%s = .*\n' % e, M.RUN, re.M).group(0), ns)
    exec(m.group(0), ns)
    return ns[name]


HOST = M.D253 and sys.platform.startswith('linux') and shutil.which('cc') and YAMA.is_file() and YAMA.read_text().strip() == '1'


@unittest.skipUnless(HOST, 'needs the series, Linux, cc and Yama ptrace_scope 1')
class LoaderFindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / 'g.c').write_text(M.grant_source(M.D253[0].read_text()))
        subprocess.run(['cc', '-O0', '-o', str(cls.tmp / 'grant'), str(cls.tmp / 'g.c')], check=True, capture_output=True)
        cls.server = cls.tmp / 'darlingserver'
        shutil.copy2(os.path.realpath(shutil.which('sleep')), cls.server)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def spawn(self):
        p = subprocess.Popen([str(self.server), '30'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        M.wait_for_server_exec(p, self.server)
        return p

    def ident(self, p):
        return M.ptracer_for()(p.pid, str(self.server))

    def grant(self, *args, value=None, **env):
        e = {k: v for k, v in os.environ.items() if k != '__mldr_ptracer'}
        if value is not None:
            e['__mldr_ptracer'] = value
        e.update(env)
        return subprocess.run([str(self.tmp / 'grant'), *args], env=e, capture_output=True, text=True)

    # P1 (fork): a fork child never grants the cached number to whatever owns it now, and a refusal fails the child
    def test_p1_fork_child_refuses_a_replaced_server(self):
        old = self.spawn()
        pid, start = self.ident(old).split(':')
        old.kill()
        old.wait()
        r = self.grant('regrant', pid, start)
        self.assertEqual((r.returncode, r.stdout.strip()), (1, 'regrant -1'), r.stderr)
        self.assertRegex(r.stderr, r'reason=(pidfd|target-stat) .* after-fork=1')
        self.assertNotIn('prctl 1499557217 %s' % pid, r.stderr)   # PR_SET_PTRACER never issued for it
        new = self.spawn()   # a live darlingserver-named task that is not the one checked at start (another start time)
        npid, nstart = self.ident(new).split(':')
        r = self.grant('regrant', npid, str(int(nstart) - 1))
        self.assertEqual(r.returncode, 1)
        self.assertIn('reason=start-time', r.stderr)
        self.assertNotIn('prctl 1499557217 %d' % new.pid, r.stderr)

    def test_p1_fork_child_fails_when_the_grant_syscall_fails(self):
        p = self.spawn()
        pid, start = self.ident(p).split(':')
        r = self.grant('regrant', pid, start, FL_TEST_PRCTL='fail')
        self.assertEqual((r.returncode, r.stdout.strip()), (1, 'regrant -1'))
        self.assertIn('reason=prctl', r.stderr)
        ok = self.grant('regrant', pid, start)   # positive control
        self.assertEqual((ok.returncode, ok.stdout.strip()), (0, 'regrant 0'), ok.stderr)

    # P2 (validation vs grant): the task must still be the checked one after the grant, else the grant is revoked
    def test_p2_task_gone_during_the_grant_is_revoked(self):
        p = self.spawn()
        r = self.grant(value=self.ident(p), FL_TEST_PRCTL='kill')
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn('reason=changed-during-grant', r.stderr)
        self.assertRegex(r.stderr, r'prctl 1499557217 %d\n(.*\n)*prctl 1499557217 0\n' % p.pid)

    def test_p2_a_foreign_pid_namespace_view_is_refused(self):
        p = self.spawn()
        r = self.grant(value=self.ident(p), FL_TEST_GETPID_OFFSET='100000')
        self.assertEqual(r.returncode, 1)
        self.assertIn('reason=pid-namespace', r.stderr)
        self.assertNotIn('prctl 1499557217', r.stderr)

    # P2 (policy): the grant is required only where Yama gives it meaning, and a scope where it cannot work refuses
    def test_p2_yama_policy(self):
        for scope, rc, out in (('0', 0, 'granted 0 '), ('2', 1, None), ('3', 1, None)):
            f = self.tmp / ('yama' + scope)
            f.write_text(scope + '\n')
            r = self.grant(FL_TEST_YAMA=str(f))
            self.assertEqual(r.returncode, rc, (scope, r.stderr))
            if out:
                self.assertEqual(r.stdout.strip(), out.strip())
            else:
                self.assertIn('reason=yama-scope-' + scope, r.stderr)
        r = self.grant(FL_TEST_YAMA=str(self.tmp / 'absent'))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'granted 0'))
        r = self.grant(FL_TEST_YAMA=str(self.tmp / 'absent'))
        self.assertNotIn('prctl', r.stderr)


class RunnerFindings(unittest.TestCase):
    # P2 (policy), runner side: 2/3 refuse the launch, absent/0 are recorded as no protection
    def test_p2_runner_policy(self):
        policy = runner_fn('ptrace_policy', extra=('YAMA_SCOPE',))
        with tempfile.TemporaryDirectory() as d:
            for scope, want in (('1', 1), ('0', 0)):
                (Path(d) / scope).write_text(scope + '\n')
                self.assertEqual(policy(str(Path(d) / scope)), want)
            self.assertIsNone(policy(str(Path(d) / 'absent')))
            for scope in ('2', '3'):
                (Path(d) / scope).write_text(scope)
                with self.assertRaisesRegex(RuntimeError, 'ptrace_scope is %s' % scope):
                    policy(str(Path(d) / scope))
        self.assertRegex(M.RUN, r"policy = ptrace_policy\(\).*\n(.*\n){0,5}.*env\['__mldr_ptracer'\] = ptracer_for\(server")

    # P2 (runner boundary): the inode and the start time are read for one live task
    @unittest.skipUnless(sys.platform.startswith('linux'), 'reads /proc')
    def test_p2_runner_refuses_an_exited_server(self):
        p = subprocess.Popen([shutil.which('sleep'), '30'])
        p.kill()
        os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)   # exited, not reaped: /proc/PID still there
        try:
            with self.assertRaisesRegex(RuntimeError, 'is not alive'):
                M.ptracer_for()(p.pid, os.path.realpath(shutil.which('sleep')))
        finally:
            p.wait()


class LaunchInputFindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
        if 'FROSTLINE_STATE' not in os.environ:   # a temporary state, removed with the class (pr_check counts leftovers)
            state = tempfile.mkdtemp(prefix='fl-d253rev-')
            os.environ['FROSTLINE_STATE'] = state
            cls.addClassCleanup(shutil.rmtree, state, True)
            cls.addClassCleanup(os.environ.pop, 'FROSTLINE_STATE', None)
        sys.path.insert(0, str(TOOLS))
        import frostline_exec
        import frostline_test
        cls.X, cls.T = frostline_exec, frostline_test

    # P1 (launch inputs): exec --env cannot replace the runner's loader keys, on any caller
    def test_p1_exec_env_reserves_loader_keys(self):
        env = {'__mldr_ptracer': '10:20', 'A': '1'}
        for k in ('__mldr_ptracer', '__mldr_sockpath', '__mldr_vchroot'):
            with self.assertRaisesRegex(self.X.ExecError, 'reserved'):
                self.X.apply_env(dict(env), ['%s=99:1' % k])
        self.assertEqual(self.X.apply_env(dict(env), ['B=2'])['__mldr_ptracer'], '10:20')

    # P1 (launch inputs): headless and hosted XCTest environments keep the runner's identity
    def test_p1_test_plan_env_drops_loader_keys(self):
        t = {'EnvironmentVariables': {'__mldr_ptracer': '1:2', 'X': '1', 'OS_ACTIVITY_DT_MODE': 'YES'},
             'TestingEnvironmentVariables': {'__mldr_sockpath': '/x', 'DYLD_INSERT_LIBRARIES': 'a'}}
        self.assertEqual(self.T.test_plan_env(t), {'X': '1', 'DYLD_INSERT_LIBRARIES': 'a'})
        src = (TOOLS / 'frostline_exec.py').read_text()
        self.assertIn('env.update(FT.test_plan_env(t))', src)
        self.assertNotIn("t.get('TestingEnvironmentVariables'", src)
        self.assertEqual((TOOLS / 'frostline_test.py').read_text().count("t.get('TestingEnvironmentVariables')"), 1)

    # P2 (stale record): after the slot wait the record must still name the same live server
    @unittest.skipUnless(sys.platform.startswith('linux'), 'reads /proc')
    def test_p2_exec_refuses_a_moved_or_dead_server(self):
        p = subprocess.Popen([shutil.which('sleep'), '30'])
        try:
            with open('/proc/%d/stat' % p.pid) as f:
                start = f.read().rsplit(')', 1)[1].split()[19]
            env = {'__mldr_ptracer': '%d:%s' % (p.pid, start)}
            self.X.tracer_still_current(env, dict(env))
            with self.assertRaisesRegex(self.X.ExecError, 'new generation'):
                self.X.tracer_still_current(env, {'__mldr_ptracer': '%d:%d' % (p.pid, int(start) + 1)})
        finally:
            p.kill()
            p.wait()
        with self.assertRaisesRegex(self.X.ExecError, 'darlingserver is gone'):
            self.X.tracer_still_current(env, dict(env))
        src = (TOOLS / 'frostline_exec.py').read_text()
        self.assertLess(src.index('tracer_still_current(env, launch_record(s, fl)[0])'), src.index('proc = subprocess.Popen([mldr, host_prog]'))


@unittest.skipUnless(sys.platform.startswith('linux') and os.uname().machine == 'aarch64' and shutil.which('cc') and YAMA.is_file()
                     and YAMA.read_text().strip() == '1', 'needs arm64 Linux (tsamp reads arm64 registers), cc and Yama ptrace_scope 1')
class SamplerFinding(unittest.TestCase):
    # P3: an unprivileged sampler that is not the target's ancestor gets no samples and must not exit 0
    def test_p3_tsamp_refused_everywhere_is_not_success(self):
        if os.geteuid() == 0:
            self.skipTest('root passes Yama')
        src = M.REPO / 'canon/valtools/lab2-t69/tools/tsamp2.c'
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / 'tsamp2'
            subprocess.run(['cc', '-O0', '-w', '-o', str(exe), str(src)], check=True, capture_output=True)
            # an orphan: its parent exits, so this test (and tsamp) are not its ancestors
            out = subprocess.run(['sh', '-c', 'setsid sleep 30 > /dev/null 2>&1 < /dev/null & echo $!'], capture_output=True, text=True)
            pid = int(out.stdout.strip())
            try:
                r = subprocess.run([str(exe), '-p', str(pid), '-n', '2', '-i', '10'], capture_output=True, text=True, timeout=30)
            finally:
                os.kill(pid, 9)
            self.assertIn('seize-failed', r.stdout)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn('no samples', r.stderr)


if __name__ == '__main__':
    unittest.main()
