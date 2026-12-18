"""lab 4 L4-0250: `up` must not call a live launch failed on one liveness miss right after it starts the supervisor.

The build stream (sealed 4.34, 1 in 3,541 ups): `up --clear-state --dev` returned launch-failed with no reason and a null boot
record in 120 ms while its supervisor lived on and ran the launch (wrapper-exit=0). read_session() had rewritten the session
to failed because /proc/<pid>/cmdline did not show the supervise command at that instant. Since #2134 the record names the
supervisor by its pidfs inode, which a fork, an execve and a hidepid /proc leave as they are.

Run: python3 -m unittest canon/stack/tools/tests/test_up_supervisor_race.py
"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ['FROSTLINE_HOME'] = str(HERE.parent)
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-0250-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402


def fork_without_exec():
    """a child in the fork-before-exec state: alive, but its command line is this test's, not `frostline.py _supervise SID`"""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:   # child: wait until told to go
        os.close(w)
        os.read(r, 1)
        os._exit(0)
    os.close(r)
    return pid, w


READ_SESSION = F.read_session


class SupervisorGrace(unittest.TestCase):
    def setUp(self):
        self.d = scratch_dir(self.addCleanup, prefix='lab-l4-0250-s-')

    def write(self, row):
        SSF.STORE.put('@solo', row)

    def test_the_fork_exec_window_is_alive(self):
        """#2134: the supervisor is known by its pidfs inode, recorded with its pid by `up` right after the fork: alive before its
        own code runs (the L4-0250 window), whatever its command line says."""
        pid, w = fork_without_exec()
        try:
            s = {'id': 'sid-1', 'state': 'booting', 'supervisor_pid': pid, 'supervisor_ino': F.SS.pidfs_inode(pid), 't_up': time.time()}
            self.assertTrue(F.supervisor_alive(s))
            self.write(s)
            out = READ_SESSION()
            self.assertEqual(out['state'], 'booting')                     # not rewritten to failed
            self.assertNotIn('orphaned', out)
        finally:
            os.write(w, b'x')
            os.close(w)
            os.waitpid(pid, 0)

    def test_a_zombie_or_reaped_supervisor_is_gone(self):
        pid, w = fork_without_exec()
        ino = F.SS.pidfs_inode(pid)
        os.write(w, b'x')
        os.close(w)
        s = {'id': 'sid-2', 'state': 'booting', 'supervisor_pid': pid, 'supervisor_ino': ino, 'supervisor_t': time.time()}
        deadline = time.time() + 5
        while F.supervisor_alive(s) and time.time() < deadline:      # exited, not reaped yet: a zombie
            time.sleep(0.01)
        self.assertFalse(F.supervisor_alive(s))
        self.assertEqual(F.SS.pidfs_inode(pid), ino)                     # still the same task: a zombie, not a reused pid
        self.write(s)
        self.assertEqual(READ_SESSION()['state'], 'failed')
        os.waitpid(pid, 0)
        self.assertFalse(F.supervisor_alive(s))                           # reaped: gone

    def test_an_execve_keeps_the_supervisor(self):
        """the supervisor parks as the Go worker (os.execv, same pid) and comes back: the same task, the same inode, alive for
        the whole exec (P-false-launch-failed: 'supervisor exited before cleanup (session was ready)')."""
        child = subprocess.Popen([sys.executable, '-c', 'import os, sys; print(flush=True); sys.stdin.readline(); '
                                  'os.execv(sys.executable, [sys.executable, "-c", "print(flush=True); import time; time.sleep(30)"])'],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert child.stdin is not None and child.stdout is not None
        try:
            self.assertEqual(child.stdout.readline(), b'\n')
            s = {'id': 'sid-4', 'state': 'ready', 'supervisor_pid': child.pid, 'supervisor_ino': F.SS.pidfs_inode(child.pid)}
            self.assertTrue(F.supervisor_alive(s))
            child.stdin.write(b'go\n')
            child.stdin.flush()
            self.assertEqual(child.stdout.readline(), b'\n')                # the program after the exec runs
            self.assertTrue(F.supervisor_alive(s))
            self.write(s)
            self.assertEqual(READ_SESSION()['state'], 'ready')
        finally:
            child.kill()
            child.wait()
            child.stdin.close()
            child.stdout.close()

    def test_another_task_at_the_pid_or_no_inode_is_gone(self):
        """a reused pid (another inode) and a record written before supervisor_ino existed are no supervisor"""
        me = os.getpid()
        ino = F.SS.pidfs_inode(me)
        assert ino is not None
        self.assertTrue(F.supervisor_alive({'id': 's', 'supervisor_pid': me, 'supervisor_ino': ino}))
        for s in ({'id': 's', 'supervisor_pid': me, 'supervisor_ino': ino + 1}, {'id': 's', 'supervisor_pid': me},
                  {'id': 's', 'supervisor_pid': me, 'supervisor_ino': ino, 'boot_id': 'another boot'}):
            self.assertFalse(F.supervisor_alive(s), s)


class UpPoll(unittest.TestCase):
    def test_transient_reads_are_ignored_while_the_supervisor_runs(self):
        orphan = {'id': 'me', 'state': 'failed', 'orphaned': True, 'previous_state': 'booting',
                  'why': 'supervisor exited before cleanup'}
        self.assertEqual(F.up_poll_verdict(orphan, 'me', True), 'orphan_reads')
        self.assertEqual(F.up_poll_verdict(orphan, 'me', False), 'stop')
        self.assertEqual(F.up_poll_verdict({'id': 'previous', 'state': 'ended'}, 'me', True), 'foreign_reads')
        self.assertEqual(F.up_poll_verdict({'id': 'me', 'state': 'failed', 'reason': 'run.sh exited'}, 'me', True), 'stop')
        self.assertEqual(F.up_poll_verdict({'id': 'me', 'state': 'ready'}, 'me', True), 'stop')
        self.assertEqual(F.up_poll_verdict({'id': 'me', 'state': 'booting'}, 'me', True), 'wait')
        self.assertEqual(F.up_poll_verdict({'id': 'me', 'state': 'booting'}, 'me', False), 'stop')
        self.assertEqual(F.up_poll_verdict({}, 'me', True), 'wait')       # unreadable mid-rename

    def test_every_launch_failed_has_a_reason(self):
        class P:
            def __init__(self, rc):
                self.rc = rc

            def poll(self):
                return self.rc
        rows = [({'state': 'failed', 'reason': 'run.sh exited before the launch prefix: x'}, None, 'run.sh exited'),
                ({'state': 'failed', 'orphaned': True, 'why': 'supervisor exited before cleanup', 'previous_state': 'booting'},
                 P(1), 'supervisor exit status 1'),
                ({'state': 'failed'}, P(None), 'no reason recorded'),
                ({'state': 'booting'}, P(-9), 'supervisor exit status -9'),
                ({}, None, 'session unknown')]
        for s, proc, want in rows:
            msg = F.launch_failed_reason(s, proc, '/tmp/run')
            self.assertTrue(msg and msg != 'launch failed', msg)
            self.assertIn(want, msg)

    def test_an_orphaned_launch_says_its_units_refusal(self) -> None:
        # MEASURED 12-18 on a Landlock ABI 4 kernel: `up` said only "supervisor exited before cleanup"; the unit's worker had said why
        said = {'reason': 'the launch unit ended before its worker finished: frostline-launch: refused: Refused: Landlock ABI 4 '
                          'cannot scope signals and abstract sockets: a device needs Linux 6.12 or newer'}
        s = {'state': 'failed', 'orphaned': True, 'why': 'supervisor exited before cleanup', 'previous_state': 'booting', 'unit': 'u'}
        with mock.patch('frostline_launch.launch_refused', return_value=said) as asked:
            self.assertEqual(F.launch_failed_reason(s, None, '/tmp/run'), said['reason'])
        self.assertEqual(asked.call_args.args[1], 'u')
        with mock.patch('frostline_launch.launch_refused', return_value=None):
            self.assertIn('supervisor exited before cleanup', F.launch_failed_reason(s, None, '/tmp/run'))


class SupervisorWritesScoped(unittest.TestCase):
    def setUp(self):
        self.d = scratch_dir(self.addCleanup, prefix='lab-l4-0250-w-')

    def test_exiting_supervisor_cannot_overwrite_the_next_session(self):
        F.write_session({'id': 'next', 'state': 'booting', 'supervisor_pid': 1, 'supervisor_t': time.time()})
        old = {'id': 'previous', 'state': 'stopping'}
        self.assertFalse(F.supervisor_merge('previous', old, {'state': 'ended'}))
        self.assertEqual(SSF.STORE.docs['@solo']['id'], 'next')
        self.assertEqual(old['state'], 'ended')                           # kept in the supervisor's own copy

    def test_merge_never_persists_the_orphan_view(self):
        F.write_session({'id': 'me', 'state': 'booting', 'supervisor_pid': 999999999, 'supervisor_t': 0})
        self.assertEqual(READ_SESSION()['state'], 'failed')             # the read-side view
        s = {'id': 'me'}
        self.assertTrue(F.supervisor_merge('me', s, {'boot': {'x': 1}}))
        row = SSF.STORE.docs['@solo']
        self.assertEqual(row['state'], 'booting')
        self.assertNotIn('orphaned', row)
        self.assertEqual(row['boot'], {'x': 1})

    def test_a_replacement_session_is_never_merged_into(self):
        F.write_session({'id': 'me', 'state': 'booting'})
        self.assertTrue(F.supervisor_merge('me', {}, {'state': 'ready'}))
        F.write_session({'id': 'replacement'})
        self.assertFalse(F.supervisor_merge('me', {}, {'state': 'ended'}))
        self.assertEqual(F.read_session_raw()['id'], 'replacement')

    def test_launch_failure_json_extra_has_reason(self):
        self.assertEqual(F.Fail('launch-failed', 'exit status 1').extra['reason'], 'exit status 1')


if __name__ == '__main__':
    unittest.main()
