"""lab 3 v143 (REVIEW-7 N1/N2): exec's side of the namespace helper. No sudo, no device."""
from _scratch import scratch_dir
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='nsguard-exec-'))
import frostline_exec as X


class Sweep(unittest.TestCase):
    def test_dead_pid_and_old_files_go(self):
        with tempfile.TemporaryDirectory() as d:
            dead = subprocess_pid_gone()
            names = {'dead': 'nsguard-env-%d-0000aaaa.json' % dead, 'live': 'nsguard-env-%d-0000bbbb.json' % os.getpid(),
                     'old': 'nsguard-env-%d-0000cccc.json' % os.getpid(), 'other': 'keep.json'}
            for n in names.values():
                Path(d, n).write_text('{}')
            past = time.time() - X.NSGUARD_ENV_STALE_S - 5
            os.utime(Path(d, names['old']), (past, past))
            gone = X.nsguard_sweep(d)
            self.assertEqual(sorted(gone), sorted([names['dead'], names['old']]))
            self.assertEqual(sorted(os.listdir(d)), sorted([names['live'], names['other']]))


def subprocess_pid_gone():
    import subprocess
    p = subprocess.Popen(['/bin/true'])
    p.wait()
    return p.pid


class FailClosed(unittest.TestCase):
    """REVIEW-7 N2: no silent unguarded exec."""
    def test_missing_helper_stops_exec(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'FROSTLINE_HOME': home}):
            os.environ.pop('FROSTLINE_NSGUARD', None)
            with mock.patch.object(X.os, 'execv') as ex, self.assertRaises(SystemExit) as c:
                X.nsguard_reexec()
            ex.assert_not_called()
            self.assertIn('is missing', str(c.exception))

    def test_sudo_refusal_stops_before_any_file(self):
        fake = mock.Mock(returncode=1, stderr='sudo: a password is required', stdout='')
        kit = str(Path(X.__file__).resolve().parents[2])   # the tree that carries stack/tools/frostline_nsguard.py
        with mock.patch.dict(os.environ, {'FROSTLINE_HOME': kit}), \
                mock.patch.object(X.subprocess, 'run', return_value=fake), mock.patch.object(X, 'nsguard_env_dir') as envdir, \
                mock.patch.object(X.os, 'execv') as ex, self.assertRaises(SystemExit) as c:
            os.environ.pop('FROSTLINE_NSGUARD', None)
            X.nsguard_reexec()
        envdir.assert_not_called()
        ex.assert_not_called()
        self.assertIn('sudo does not allow', str(c.exception))

    def test_inside_returns(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_NSGUARD': '1'}), mock.patch.object(X.os, 'execv') as ex:
            self.assertIsNone(X.nsguard_reexec())
        ex.assert_not_called()


class ReRunNeverStartsADevice(unittest.TestCase):
    """lab 3 v148: a device gone by the guarded re-run is reported, and no `up` (sudo, refused under no_new_privs) is tried"""

    def test_inside_no_up_is_attempted(self):
        import types
        fl = types.SimpleNamespace(DEVICE='t1', read_session=lambda: None, supervisor_alive=lambda s: False)
        with mock.patch.dict(os.environ, {'FROSTLINE_NSGUARD': '1'}), \
                mock.patch.object(X.subprocess, 'run', side_effect=AssertionError('up attempted inside the helper')):
            with self.assertRaises(X.ExecError) as c:
                X.device_session(fl, 'settings')
        self.assertIn('run the same command again', str(c.exception))


class UpBeforeTheReRun(unittest.TestCase):
    """canon4.37.7.1: inside the helper sudo is refused (no_new_privs) and a device's launch tree starts through sudo, so
    `exec --up` / `test --headless --up` must start the device before the re-run, and not again inside it"""

    def call(self, up, inside):
        import types
        order, a, fl = [], types.SimpleNamespace(up=up, cleanup=None, check=False), object()
        env = dict(os.environ)
        env.pop('FROSTLINE_NSGUARD', None)
        if inside:
            env['FROSTLINE_NSGUARD'] = '1'
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(X, 'device_session', lambda f, app: order.append(('up', app))), \
                mock.patch.object(X, 'nsguard_reexec', lambda: order.append(('rerun',))):
            X.nsguard(a, fl)
        return order

    def test_up_starts_the_device_first_outside(self):
        self.assertEqual(self.call('settings', False), [('up', 'settings'), ('rerun',)])

    def test_no_up_no_device_start(self):
        self.assertEqual(self.call(None, False), [('rerun',)])

    def test_inside_the_helper_nothing_is_started_here(self):
        self.assertEqual(self.call('settings', True), [('rerun',)])   # nsguard_reexec itself returns at once when inside

    def test_a_device_that_does_not_start_ends_the_call_before_the_re_run(self):
        import types
        ran, a = [], types.SimpleNamespace(up='settings', cleanup=None, check=False)
        env = dict(os.environ)
        env.pop('FROSTLINE_NSGUARD', None)

        def boom(f, app):
            raise X.ExecError(X.EXIT_EXEC, 'could not start a device')
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(X, 'device_session', boom), \
                mock.patch.object(X, 'nsguard_reexec', lambda: ran.append(1)), mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit) as c:
                X.nsguard(a, object())
        self.assertEqual((c.exception.code, ran), (X.EXIT_EXEC, []))


class EnvDir(unittest.TestCase):
    def test_refuses_wrong_mode(self):
        with tempfile.TemporaryDirectory() as rt:
            base = os.path.join(rt, str(os.getuid()))
            os.mkdir(base, 0o700)
            os.mkdir(os.path.join(base, X.NSGUARD_ENV_DIR), 0o755)
            real = os.lstat
            with mock.patch.object(X.os, 'lstat', side_effect=lambda p: real(p.replace('/run/user', rt, 1))), \
                    mock.patch.object(X.os, 'mkdir', side_effect=FileExistsError), self.assertRaises(SystemExit) as c:
                X.nsguard_env_dir()
            self.assertIn('must be a 0700 directory', str(c.exception))


if __name__ == '__main__':
    unittest.main()
