"""lab 4 L4-0250: `up` must not call a live launch failed on one liveness miss right after it starts the supervisor.

The build stream (sealed 4.34, 1 in 3,541 ups): `up --clear-state --dev` returned launch-failed with no reason and a null boot
record in 120 ms while its supervisor lived on and ran the launch (wrapper-exit=0). read_session() had rewritten the session
to failed because /proc/<pid>/cmdline did not show the supervise command at that instant.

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

    def test_fork_exec_window_is_alive_within_grace_only(self):
        pid, w = fork_without_exec()
        try:
            s = {'id': 'sid-1', 'state': 'booting', 'supervisor_pid': pid, 't_up': time.time()}
            self.assertFalse(F.supervisor_alive(s))                       # the old rule alone: a false "dead"
            self.assertTrue(F.supervisor_alive(dict(s, supervisor_t=time.time())))
            self.assertFalse(F.supervisor_alive(dict(s, supervisor_t=time.time() - F.SUPERVISOR_GRACE_S - 1)))
            self.write(dict(s, supervisor_t=time.time()))
            out = READ_SESSION()
            self.assertEqual(out['state'], 'booting')                     # not rewritten to failed
            self.assertNotIn('orphaned', out)
        finally:
            os.write(w, b'x')
            os.close(w)
            os.waitpid(pid, 0)

    def test_dead_or_zombie_supervisor_is_not_saved_by_grace(self):
        pid, w = fork_without_exec()
        os.write(w, b'x')
        os.close(w)
        deadline = time.time() + 5
        while F._pid_running(pid) and time.time() < deadline:   # exited, not reaped yet: a zombie
            time.sleep(0.01)
        s = {'id': 'sid-2', 'state': 'booting', 'supervisor_pid': pid, 'supervisor_t': time.time()}
        self.assertFalse(F.supervisor_alive(s))
        self.write(s)
        self.assertEqual(READ_SESSION()['state'], 'failed')
        os.waitpid(pid, 0)
        self.assertFalse(F.supervisor_alive(s))                           # reaped: gone

    def test_a_supervisor_in_execve_is_alive_past_the_grace(self):
        """`up` reads the record right after ready, as the supervisor parks as the Go worker (os.execv, same pid): the command
        line reads empty for the window. P-false-launch-failed: 'supervisor exited before cleanup (session was ready)'."""
        pid, w = fork_without_exec()
        try:
            s = {'id': 'sid-4', 'state': 'ready', 'supervisor_pid': pid, 'supervisor_t': time.time() - 60, 't_up': time.time() - 60}
            self.write(s)
            self.assertEqual(READ_SESSION()['state'], 'failed')           # another command line: a reused pid
            with mock.patch.object(F, 'pid_argv', return_value=[]):
                self.assertTrue(F.supervisor_alive(s))
                out = READ_SESSION()
            self.assertEqual(out['state'], 'ready')
            self.assertNotIn('orphaned', out)
        finally:
            os.write(w, b'x')
            os.close(w)
            os.waitpid(pid, 0)

    def test_an_empty_command_line_is_no_supervisor_when_the_process_is_a_zombie_or_a_kernel_thread(self):
        pid, w = fork_without_exec()
        os.write(w, b'x')
        os.close(w)
        deadline = time.time() + 5
        while F._pid_running(pid) and time.time() < deadline:
            time.sleep(0.01)
        try:
            self.assertFalse(F._pid_in_exec(pid))                         # zombie
            with mock.patch('builtins.open', mock.mock_open(read_data=b'2 (kthreadd) S 0 0 0 0 -1 2129984 0')):
                self.assertFalse(F._pid_in_exec(2))                       # PF_KTHREAD
            with mock.patch('builtins.open', mock.mock_open(read_data=b'4242 (python3) S 1 1 1 0 -1 4194560 0')):
                self.assertTrue(F._pid_in_exec(4242))
        finally:
            os.waitpid(pid, 0)

    def test_real_supervise_cmdline_still_matches(self):
        sid = 'sid-3'
        child = subprocess.Popen([sys.executable, '-c', 'import time; print(flush=True); time.sleep(30)', str(HERE / 'frostline.py'),
                                  '_supervise', sid], stdout=subprocess.PIPE)
        assert child.stdout is not None
        try:
            # Wait for the child's own code, not for supervisor_alive(): while an execve is in flight the command line reads
            # empty, which counts as alive for ANY session id (_pid_in_exec), so the second assertion below saw True.
            self.assertEqual(child.stdout.readline(), b'\n')
            s = {'id': sid, 'supervisor_pid': child.pid}                  # no supervisor_t: the command-line rule only
            self.assertTrue(F.supervisor_alive(s))
            self.assertFalse(F.supervisor_alive(dict(s, id='another-sid')))
        finally:
            child.kill()
            child.wait()
            child.stdout.close()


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
