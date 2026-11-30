"""goru re-review finding 5: a take a code-mode run starts must be reachable by cleanup on
every exit path, also when the start is interrupted and when the broker itself dies.

- team installs: the client publishes DIR/.frostline-stage BEFORE the service can spawn the detached recorder, and keeps stage
  and marker when the start does not answer cleanly, so `record --stop DIR` reaches it (was: marker only after a clean reply;
  an interrupted start left a recorder no stop could address: `not-found`, zero service calls)
- the recorder holds a lease on the broker (`--owner PID:START`) and ends itself when the broker is gone (SIGKILL included)
- `record --stop` on a recorder that was spawned but has not yet published its identity waits for it instead of answering
  "recorder gone"
Real processes stand in for the service CLI and the recorder; no sudo, no device.
Run: python3 -m unittest canon/stack/tools/tests/test_take_interrupted.py"""
import importlib.util
import os
import subprocess
import sys
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-takeint-'))
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('frostline_client_ti', HERE / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FCL)
import frostline_record as REC  # noqa: E402
import frostline_run as RUN  # noqa: E402

# the service CLI stand-in. Start: check the marker is already published, spawn a detached "recorder" that writes into the
# stage until DIR/stop appears, then die by SIGKILL before answering (the interrupted reply). Stop: what REC.stop does.
FAKE = textwrap.dedent('''
    import json, os, subprocess, sys, time, signal
    from pathlib import Path
    a = sys.argv[1:]
    calls = Path(os.environ['FAKE_CALLS'])
    with calls.open('a') as f:
        f.write(json.dumps(a) + '\\n')
    d = Path([x for x in a[1:] if not x.startswith('-')][0])
    if '--stop' in a:
        (d / 'stop').write_text('')
        pid = int((d / 'recorder.pid').read_text())
        for _ in range(100):
            if not Path('/proc/%d' % pid).exists() or Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                break
            time.sleep(0.05)
        print(json.dumps({'ok': (d / 'summary.json').exists(), 'cmd': 'record', 'out': str(d), 'kept': 1}))
        sys.exit(0)
    dest = Path(os.environ['FAKE_DEST'])
    marker = dest / '.frostline-stage'
    Path(os.environ['FAKE_MARK_AT_SPAWN']).write_text('yes' if marker.exists() and marker.read_text().strip() == str(d) else 'no')
    rec = subprocess.Popen([sys.executable, '-c', """
    import sys, time
    from pathlib import Path
    d = Path(sys.argv[1])
    (d / 'recorder.pid').write_text(str(__import__('os').getpid()))
    end = time.time() + 30
    while time.time() < end and not (d / 'stop').exists():
        time.sleep(0.05)
    (d / 'summary.json').write_text('{}')
    """, str(d)], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    Path(os.environ['FAKE_RECORDER']).write_text(str(rec.pid))
    for _ in range(100):
        if (d / 'recorder.pid').exists():
            break
        time.sleep(0.02)
    os.kill(os.getpid(), signal.SIGKILL)   # the start's reply never comes back
''')


def _alive(pid):
    try:
        return Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0] not in ('Z', 'X')
    except OSError:
        return False


class OwnerLease(unittest.TestCase):
    def test_the_broker_passes_its_own_lease_on_every_take_start(self):
        seen = []
        b = RUN.Broker(lambda argv, rid: seen.append(argv) or {'ok': True}, run_id='r-t', device=None, journal=False,
                       cleanup_cli=lambda argv, rid: {'ok': True})
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': scratch_dir(self.addCleanup)}):
            b.handle({'op': 'take', 'args': {'action': 'start'}})
            b.teardown()
        start = [a for a in seen if '--background' in a][0]
        self.assertEqual(start[start.index('--owner') + 1], REC.owner_spec())

    def test_a_stopped_still_take_is_cleaned_not_left_over(self):
        """live on lab-p4: the teardown's stop of a take on a still screen answers `still` (exit 17); the take is over"""
        answers = {'still': 'cleaned', 'recorder-gone': 'cleaned', 'not-found': 'leftover', 'ownership': 'leftover'}
        for error, where in answers.items():
            stop = lambda argv, rid, error=error: ({'ok': False, 'error': error, 'kept': 1} if '--stop' in argv else {'ok': True})
            b = RUN.Broker(lambda argv, rid: {'ok': True}, run_id='r-t', device=None, journal=False, cleanup_cli=stop)
            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': scratch_dir(self.addCleanup)}):
                b.handle({'op': 'take', 'args': {'action': 'start'}})
                b.teardown()
            self.assertEqual((len(b.cleaned), len(b.leftover)), (1, 0) if where == 'cleaned' else (0, 1), error)

    def test_a_take_ends_when_its_broker_is_killed(self):
        """the broker dies by SIGKILL (no teardown runs): a recorder holding its lease ends by itself"""
        broker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: broker.poll() is None and broker.kill())
        lease = REC.owner_spec(broker.pid)
        rec = subprocess.Popen([sys.executable, '-B', '-c', textwrap.dedent('''
            import sys, time
            sys.path.insert(0, sys.argv[1])
            import frostline_record as REC
            gone = REC.owner_lease(sys.argv[2])
            print('armed', flush=True)
            end = time.time() + 30
            while time.time() < end:
                info = gone()
                if info:
                    print(info['state'], flush=True)
                    sys.exit(0)
                time.sleep(0.05)
            sys.exit(1)
        '''), str(HERE), lease], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: rec.poll() is None and rec.kill())
        self.assertEqual(rec.stdout.readline().strip(), 'armed')
        time.sleep(0.3)
        self.assertIsNone(rec.poll())   # the broker lives: the take goes on
        broker.kill()
        broker.wait()
        self.assertEqual(rec.wait(10), 0)
        self.assertEqual(rec.stdout.read().strip(), 'owner-gone')

    def test_an_owner_that_exits_during_the_stat_read_is_gone_not_a_crash(self) -> None:
        """reading /proc/PID/stat of a process that exits at that moment raises ProcessLookupError (ESRCH), not
        FileNotFoundError: the recorder's poll must read it as 'gone' and end the take (flaked as a crash in the gate)"""
        gone = REC.owner_lease(REC.owner_spec())
        real = Path.read_text

        def dying(self: Path) -> str:
            if self.name == 'stat':
                raise ProcessLookupError(3, 'No such process')
            return real(self)
        with mock.patch.object(Path, 'read_text', dying):
            info = gone()
        self.assertEqual(info['state'], 'owner-gone')

    def test_a_dead_reused_or_malformed_owner_is_refused(self):
        p = subprocess.Popen([sys.executable, '-c', 'pass'])
        p.wait()
        for spec_ in ('%d:1' % p.pid, '%d:%s' % (os.getpid(), '1'), 'x', '1:2:3', '%d:abc' % os.getpid()):
            with self.assertRaises(ValueError, msg=spec_):
                REC.owner_lease(spec_)
        self.assertIsNone(REC.owner_lease(REC.owner_spec())())

    def test_the_end_check_combines_session_and_owner(self):
        import frostline_core as FL
        self.assertIsNone(FL._take_ended(lambda: None, lambda: None)())
        self.assertEqual(FL._take_ended(lambda: None, lambda: {'state': 'owner-gone'})()['state'], 'owner-gone')
        sess = lambda: {'state': 'ended'}
        self.assertIs(FL._take_ended(sess, None), sess)


if __name__ == '__main__':
    unittest.main()
