"""lab 4 L4-0250: `up` must not call a live launch failed on one liveness miss right after it starts the supervisor.

The build stream (sealed 4.34, 1 in 3,541 ups): `up --clear-state --dev` returned launch-failed with no reason and a null boot
record in 120 ms while its supervisor lived on and ran the launch (wrapper-exit=0). read_session() had rewritten the session
to failed because /proc/<pid>/cmdline did not show the supervise command at that instant.

Run: python3 -m unittest canon/stack/tools/tests/test_up_supervisor_race.py
"""
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ['FROSTLINE_HOME'] = str(HERE.parent)
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-0250-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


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
        self._session = F.SESSION
        F.SESSION = Path(self.d) / 'session.json'

    def tearDown(self):
        F.SESSION = self._session

    def write(self, row):
        F.SESSION.write_text(json.dumps(row))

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

    def test_real_supervise_cmdline_still_matches(self):
        sid = 'sid-3'
        pid = os.fork()
        if pid == 0:
            try:
                os.execvp(sys.executable, [sys.executable, '-c', 'import time; time.sleep(30)', str(HERE / 'frostline.py'),
                                           '_supervise', sid])
            finally:
                os._exit(1)
        try:
            deadline = time.time() + 5
            s = {'id': sid, 'supervisor_pid': pid}                        # no supervisor_t: the command-line rule only
            while not F.supervisor_alive(s) and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(F.supervisor_alive(s))
            self.assertFalse(F.supervisor_alive(dict(s, id='another-sid')))
        finally:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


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
        self._session, self._state = F.SESSION, F.STATE
        F.STATE = Path(self.d)
        F.SESSION = F.STATE / 'session.json'

    def tearDown(self):
        F.SESSION, F.STATE = self._session, self._state

    def test_exiting_supervisor_cannot_overwrite_the_next_session(self):
        F.write_session({'id': 'next', 'state': 'booting', 'supervisor_pid': 1, 'supervisor_t': time.time()})
        old = {'id': 'previous', 'state': 'stopping'}
        self.assertFalse(F.supervisor_merge('previous', old, {'state': 'ended'}))
        self.assertEqual(json.loads(F.SESSION.read_text())['id'], 'next')
        self.assertEqual(old['state'], 'ended')                           # kept in the supervisor's own copy

    def test_merge_never_persists_the_orphan_view(self):
        F.write_session({'id': 'me', 'state': 'booting', 'supervisor_pid': 999999999, 'supervisor_t': 0})
        self.assertEqual(READ_SESSION()['state'], 'failed')             # the read-side view
        s = {'id': 'me'}
        self.assertTrue(F.supervisor_merge('me', s, {'boot': {'x': 1}}))
        row = json.loads(F.SESSION.read_text())
        self.assertEqual(row['state'], 'booting')
        self.assertNotIn('orphaned', row)
        self.assertEqual(row['boot'], {'x': 1})

    def test_replacement_writer_blocks_during_supervisor_merge(self):
        import fcntl
        from unittest import mock
        F.write_session({'id':'me', 'state':'booting'})
        real = F.read_session_raw
        checked = []
        def read():
            fd = os.open(str(F.SESSION) + '.lock', os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                checked.append(True)
                return real()
            finally:
                os.close(fd)
        with mock.patch.object(F, 'read_session_raw', side_effect=read):
            self.assertTrue(F.supervisor_merge('me', {}, {'state':'ready'}))
        self.assertEqual(checked, [True])
        F.write_session({'id':'replacement'})
        self.assertFalse(F.supervisor_merge('me', {}, {'state':'ended'}))
        self.assertEqual(F.read_session_raw()['id'], 'replacement')

    def test_launch_failure_json_extra_has_reason(self):
        self.assertEqual(F.Fail('launch-failed', 'exit status 1').extra['reason'], 'exit status 1')


if __name__ == '__main__':
    unittest.main()
