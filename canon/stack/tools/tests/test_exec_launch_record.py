"""lab 3 v163: `frostline exec` takes the launch's mldr and environment only from the runner's copy in the app run's
host-owned control folder (R/control/<run name>/launch.json), never from RUN/result.json, which the device can write; the
bootstrap donor is chosen from kernel facts below the session's runner (#2169), never from a device PID receipt."""

import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-execrec-'))
import frostline_core as F  # noqa: E402
import frostline_exec as E  # noqa: E402
import frostline_runs as FRU  # noqa: E402

NAME = '20261120T150000Z-abcd'


class ExecLaunchRecord(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.app_run = self.r / 'launch/r' / NAME
        self.app_run.mkdir(parents=True)
        self.ctl = self.r / 'control' / NAME
        self.ctl.mkdir(parents=True, mode=0o700)
        self.mldr = self.r / 'kit/bin/mldr'
        self.mldr.parent.mkdir(parents=True)
        self.mldr.write_text('#!/bin/sh\n')
        self.mldr.chmod(0o755)
        p = mock.patch.object(F, 'R', self.r)
        p.start()
        self.addCleanup(p.stop)
        self.s = {'app_run': str(self.app_run), 'prefix': str(self.r / 'p')}

    def test_the_device_written_result_does_not_choose(self) -> None:
        evil = self.app_run / 'bin/mldr'
        evil.parent.mkdir()
        evil.write_text('#!/bin/sh\n')
        evil.chmod(0o755)
        (self.app_run / 'result.json').write_text(json.dumps({'launch': {'argv': [str(evil)], 'env': {'LD_PRELOAD': '/x.so'}}}))
        with self.assertRaises(E.ExecError):   # no host-owned record yet: refused, the result is not a fallback
            E.launch_record(self.s, F)
        (self.ctl / 'launch.json').write_text(json.dumps({'argv': [str(self.mldr), 'app'], 'env': {'HOME': '/h'}}))
        env, mldr, device_host = E.launch_record(self.s, F)
        self.assertEqual((env, mldr, device_host), ({'HOME': '/h'}, str(self.mldr), False))

    def test_a_linked_record_is_refused(self) -> None:
        (self.app_run / 'launch.json').write_text(json.dumps({'argv': [str(self.mldr)], 'env': {}}))
        (self.ctl / 'launch.json').symlink_to(self.app_run / 'launch.json')
        with self.assertRaises(E.ExecError):
            E.launch_record(self.s, F)

    # #2169: the donor is chosen from kernel facts. A tree of real processes stands in for a device: every node runs this
    # Python (the "mldr" image, /proc/PID/exe) under the argv[0] its spec names, starts its children oldest first, reports
    # "NAME PID" on the runner's stdout and waits. The runner is a bash (the session's runner): a stand-in darlingserver
    # (sleep), then the device's root.
    TREE = ("import json, os, sys, time\n"
            "spec = json.loads(sys.argv[1])\n"
            "for child in spec[1]:\n"
            "    if os.fork() == 0:\n"
            "        try:\n"
            "            os.execv(os.environ['PY'], [child[0], '-c', os.environ['FL_TREE'], json.dumps(child)])\n"
            "        finally:\n"
            "            os._exit(127)\n"
            "    time.sleep(0.05)\n"
            "print(spec[2], os.getpid(), flush=True)\n"
            "time.sleep(60)\n")
    DH = '/state/.display-bootstrap-x/DisplayHost'

    def device(self, spec: list, older: list | None = None, younger: list | None = None,
               between: list | None = None) -> tuple[dict, dict, dict[str, int], str]:
        """returns (session, launch env, {name: pid}, the image all nodes run)"""
        def count(sp: list) -> int:
            return 1 + sum(count(c) for c in sp[1])
        # (exec -a: python derives sys.executable from argv[0], so the image is passed as PY)
        start_tree = 'FL_TREE="$T" bash -c \'exec -a "$0" "$1" -c "$FL_TREE" "$2"\' {} "$PY" \'{}\' &'
        script = ''
        if older:   # a device process that started before the server (a previous generation's orphan)
            script += start_tree.format(older[0], json.dumps(older)) + ' sleep 0.3; '
        script += 'sleep 60 & echo server $!; sleep 0.1; '
        if between:   # started after the server, by another parent (an orphan's subreaper, a subshell): never the root
            script += '( ' + start_tree.format(between[0], json.dumps(between)) + ' wait ) & sleep 0.3; '
        script += start_tree.format(spec[0], json.dumps(spec))
        if younger:   # a process with no mldr parent started after the root (an app's orphan)
            script += ' sleep 0.3; ' + start_tree.format(younger[0], json.dumps(younger))
        script += ' wait'
        runner = subprocess.Popen(['bash', '-c', script], stdout=subprocess.PIPE, start_new_session=True,
                                  env=dict(os.environ, T=self.TREE, PY=sys.executable))
        self.addCleanup(lambda: (os.killpg(runner.pid, signal.SIGKILL), runner.wait()))
        assert runner.stdout is not None
        fd = runner.stdout.fileno()   # read raw: a buffered readline after select() kept a second line that had come in the same
        # read in its buffer, where select() cannot see it, and waited 30 s for it (12-07 flake: two nodes reported together)
        names, want, deadline = {}, count(spec) + sum(count(x) for x in (older, younger, between) if x) + 1, time.monotonic() + 30
        pending = b''
        while len(names) < want:
            while b'\n' not in pending:
                ready, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
                chunk = os.read(fd, 4096) if ready else b''
                self.assertTrue(chunk, f'the stand-in tree did not report: {names}')
                pending += chunk
            line, pending = pending.split(b'\n', 1)
            name, pid = line.decode().split()
            names[name] = int(pid)
        server = names.pop('server')
        pidfd = os.pidfd_open(server)   # D314: the runner names its server by the pidfs inode
        inode = os.fstat(pidfd).st_ino
        os.close(pidfd)
        s = dict(self.s, runsh_pid=runner.pid)
        return s, {'__mldr_ptracer': f'{server}:{inode}'}, names, os.path.realpath(sys.executable)

    def test_plain_launch_donor_is_the_second_stage(self) -> None:
        app = ['/apps/Settings.app/Settings', [['/apps/Settings.app/Settings', [], 'appchild']], 'app']
        spec = [self.DH, [[self.DH, [['/runtime/usr/libexec/trustd', [], 'trustd'], app], 'stage2']], 'root']
        s, env, n, image = self.device(spec)
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        # the PID receipts the device writes are not read: one naming the app changes nothing
        (self.r / 'p/frames').mkdir(parents=True)
        (self.r / 'p/frames/provider-stage-pid.txt').write_text(f"{n['app']}\n")
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        # with the device host variant the second stage has no generation child: the device host itself (a standby)
        self.assertEqual(E.donor_pid(s, image, env, True), n['stage2'])
        # no session runner, no server identity, a server that is gone or another image: no donor
        self.assertIsNone(E.donor_pid(dict(s, runsh_pid=None), image, env, False))
        self.assertIsNone(E.donor_pid(s, image, {}, False))
        self.assertIsNone(E.donor_pid(s, image, {'__mldr_ptracer': env['__mldr_ptracer'] + '1'}, False))
        self.assertIsNone(E.donor_pid(s, '/bin/true', env, False))

    def test_device_host_donor_is_the_newest_generations_second_stage(self) -> None:
        def gen(i: int) -> list:
            return [self.DH, [[self.DH, [['/apps/A.app/A', [], f'app{i}']], f'g{i}.2']], f'g{i}.1']
        host = [self.DH, [['/runtime/usr/libexec/trustd', [], 'trustd'], gen(1), ['/runtime/usr/libexec/lsd', [], 'lsd'], gen(2)],
                'devicehost']
        s, env, n, image = self.device([self.DH, [host], 'root'])
        self.assertEqual(E.donor_pid(s, image, env, True), n['g2.2'])
        # the same tree read as a plain launch: the second stage (the device host)
        self.assertEqual(E.donor_pid(s, image, env, False), n['devicehost'])

    def test_a_forged_argv0_is_never_chosen(self) -> None:
        # plain launch: an app that runs under DisplayHost's argv[0] (and its child) is a child of the second stage, never the
        # oldest one, and a plain launch never looks for generations
        forged = [self.DH, [[self.DH, [], 'forgedchild']], 'forged']
        spec = [self.DH, [[self.DH, [['/runtime/usr/libexec/trustd', [], 'trustd'], forged], 'stage2']], 'root']
        s, env, n, image = self.device(spec)
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        # an oldest child of another image is no stage: no donor rather than a guess
        spec = [self.DH, [['/apps/A.app/A', [[self.DH, [], 'x']], 'notstage']], 'root2']
        s, env, n, image = self.device(spec)
        self.assertIsNone(E.donor_pid(s, image, env, False))

    def test_an_orphan_younger_than_the_root_is_no_root(self) -> None:
        younger = [self.DH, [[self.DH, [], 'orphanchild']], 'orphan']
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec, younger=younger)
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])

    def test_no_donor_once_the_server_is_gone(self) -> None:
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec)
        server = int(env['__mldr_ptracer'].split(':')[0])
        os.kill(server, signal.SIGKILL)
        for _ in range(200):
            if E._proc_facts(server) is None:
                break
            time.sleep(0.01)
        self.assertIsNone(E.donor_pid(s, image, env, False))

    def test_a_process_of_another_parent_is_no_root(self) -> None:
        # security read of #2169 (finding 1): a guest's orphan, reparented and started between the server and the real root,
        # with DisplayHost's argv[0] and a child: the root is the process the runner started beside the server
        between = [self.DH, [[self.DH, [], 'evilchild']], 'evilroot']
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec, between=between)
        self.assertLess(E._proc_facts(n['evilroot'])[1], E._proc_facts(n['root'])[1])
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        self.assertEqual(E.donor_pid(s, image, env, True), n['stage2'])

    def test_a_process_older_than_the_server_is_no_root(self) -> None:
        older = [self.DH, [[self.DH, [], 'oldstage2']], 'oldroot']
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec, older=older)
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])

    def test_a_runner_that_hides_itself_keeps_the_donor(self) -> None:
        # about 25 s after the start the runner becomes `frostline-resident runner`, which no other process may inspect, and the
        # device's /proc (hidepid=invisible) then has no entry for it. Every tool started later got no donor, so it found none of
        # the device's services: `defaults` could write nothing, and `device accessibility --text-size` failed.
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec)
        runner, inside = s['runsh_pid'], FRU.below_session
        s = dict(s, runsh_pid=os.getpid())   # as in a launch: run.sh is above the runner, and not the server's parent
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        with mock.patch.object(FRU, 'below_session', lambda s, pid: pid != runner and inside(s, pid)):
            self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])

    def test_a_tree_outside_the_session_is_not_read(self) -> None:
        spec = [self.DH, [[self.DH, [], 'stage2']], 'root']
        s, env, n, image = self.device(spec)
        other, other_env, other_n, _ = self.device([self.DH, [[self.DH, [], 'stage2b']], 'rootb'])   # a newer device
        self.assertEqual(E.donor_pid(s, image, env, False), n['stage2'])
        self.assertEqual(E.donor_pid(other, image, other_env, False), other_n['stage2b'])


if __name__ == '__main__':
    unittest.main()
