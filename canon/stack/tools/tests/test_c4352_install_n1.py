"""canon4.35.2 (review N1 and the holder kill): install.sh's state_dirs never follows or changes an existing entry, and the
background-job stop (install.sh STOP_BG_PY and frostline_update.STOP_BG_PY) signals only the service user's cache job, through
a pidfd, and never follows a linked holder file. Runs unprivileged: the "service user" is the current user."""
import argparse
import contextlib
import fcntl
import getpass
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
INSTALL = TOOLS.parent / 'kit/install.sh'
sys.path.insert(0, str(TOOLS))
ME = getpass.getuser()


def install_text():
    return INSTALL.read_text()


def state_dirs_fn():
    t = install_text()
    m = re.search(r'^state_dirs\(\) \{[^\n]*\n.*?^\}\n', t, re.S | re.M)
    assert m, 'state_dirs not found in install.sh'
    return m.group(0)


def run_state_dirs(*paths):
    # the installer makes the folders as the account through sudo; here the account is the caller, so as_account just runs the command
    script = 'ACCOUNT=%s ACCOUNT_UID=%d\nas_account(){ "$@"; }\n%s\nstate_dirs "$@"' % (ME, os.getuid(), state_dirs_fn())
    return subprocess.run(['bash', '-c', script, '_', *map(str, paths)], capture_output=True, text=True)


def stop_py_install():
    t = install_text()
    m = re.search(r"^STOP_BG_PY='\n(.*?)^'\n", t, re.S | re.M)
    assert m, 'STOP_BG_PY not found in install.sh'
    return m.group(1).replace("'\"'\"'", "'")


def snippet(name: str) -> str:
    m = re.search(rf"^{name}='\n(.*?)^'\n", install_text(), re.S | re.M)
    assert m, f'{name} not found in install.sh'
    return m.group(1).replace("'\"'\"'", "'")


def kit_jobs() -> str:
    """install.sh's one list of the kit's own launches, as the snippets read it from their environment"""
    m = re.search(r"^KIT_JOBS='(.*)'$", install_text(), re.M)
    assert m, 'KIT_JOBS not found in install.sh'
    return m.group(1)


def old_kit_fn() -> str:
    m = re.search(r'^stop_old_cache_session\(\) \{[^\n]*\n.*?^\}\n', install_text(), re.S | re.M)
    assert m, 'stop_old_cache_session not found in install.sh'
    user = re.search(r'^user_cmd\(\) \{[^\n]*\n.*?^as_user\(\) \{.*?^\}\n', install_text(), re.S | re.M)
    assert user, 'user_cmd not found in install.sh'
    return user.group(0) + m.group(0)


class StateDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_planted_link_refused_decoy_untouched(self):
        decoy = self.t / 'decoy'; decoy.mkdir(mode=0o755); (decoy / 'f').write_text('keep')
        before = (stat.S_IMODE(decoy.stat().st_mode), decoy.stat().st_uid, (decoy / 'f').read_text())
        st = self.t / 'state'; st.mkdir(mode=0o700)
        os.symlink(decoy, st / 'cache')
        r = run_state_dirs(st, st / 'home', st / 'cache', st / 'apps')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('symbolic link', r.stderr)
        self.assertEqual(before, (stat.S_IMODE(decoy.stat().st_mode), decoy.stat().st_uid, (decoy / 'f').read_text()))
        self.assertFalse((st / 'apps').exists())   # stops at the first refusal

    def test_missing_created_existing_left_alone(self):
        st = self.t / 'state'; st.mkdir(mode=0o750)
        r = run_state_dirs(st, st / 'home', st / 'cache')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stat.S_IMODE(st.stat().st_mode), 0o750)   # existing: no chmod
        self.assertEqual(stat.S_IMODE((st / 'home').stat().st_mode), 0o700)

    def test_file_and_foreign_owner_refused(self):
        f = self.t / 'file'; f.write_text('x')
        self.assertIn('not a folder', run_state_dirs(f).stderr)
        if os.getuid() != 0:   # a root-owned folder as a sub-entry (only STATE itself may be handed over, and only when root's)
            st = self.t / 'state'; st.mkdir(mode=0o700)
            r = run_state_dirs(st, Path('/usr'))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('not owned by', r.stderr)

    def test_fallback_log_folder_is_private(self):
        t = install_text()
        self.assertIn('LOGDIR=$(mktemp -d /tmp/frostline-install.XXXXXXXX) && LOG=$LOGDIR/install.log', t)
        self.assertNotIn('LOG=/tmp/frostline-install.log', t)

    def test_installer_no_longer_install_d_owner_on_state(self):
        t = install_text()
        self.assertNotRegex(t, r"install -d -o '\$(SVC_USER|ACCOUNT|RUN_ACCOUNT)'")
        self.assertIn('doit "State folders in $STATE" state_dirs', t)


class StopBackgroundJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        fake = self.t / 'frostline.py'
        fake.write_text('import time\ntime.sleep(60)\n')
        self.fake = fake

    def tearDown(self):
        self.tmp.cleanup()

    def holder(self, pid, link=False):
        h = self.t / 'bgcache.holder'
        if link:
            real = self.t / 'real.json'; real.write_text(json.dumps({'pid': pid})); os.symlink(real, h)
        else:
            h.write_text(json.dumps({'pid': pid}))
        return h

    def run_stop(self, code, h):
        return subprocess.run([sys.executable, '-I', '-c', code, str(h), ME], capture_output=True, text=True, timeout=20)

    def codes(self):
        """The stop script, run once: frostline_update's rollback copy is the same text (test_the_rollback_copy_is_the_installers_script),
        and running both doubled every test here (the SIGTERM grace alone is 10 s a run)."""
        return {'install.sh': stop_py_install()}

    def test_the_rollback_copy_is_the_installers_script(self) -> None:
        import frostline_update as U
        self.assertEqual(U.STOP_BG_PY.strip(), stop_py_install().strip())

    def test_a_worker_that_ignores_sigterm_is_killed_after_ten_seconds(self) -> None:
        self.fake.write_text('import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n')
        for name, code in self.codes().items():
            with self.subTest(name):
                p = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
                time.sleep(0.5)
                r = self.run_stop(code, self.holder(p.pid))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(p.wait(timeout=5), -signal.SIGKILL)

    def test_a_worker_the_old_kit_starts_during_reconciliation_is_stopped_too(self) -> None:
        holder = self.t / 'bgcache.holder'
        lock = self.t / 'bgcache.lock'
        second = self.t / 'second' / 'frostline.py'
        second.parent.mkdir()
        second.write_text('import fcntl, sys, time\nf = open(sys.argv[2], "w")\nfcntl.flock(f, fcntl.LOCK_EX)\nprint("locked", flush=True)\ntime.sleep(60)\n')
        for name, code in self.codes().items():
            with self.subTest(name):
                with subprocess.Popen([sys.executable, str(second), '_cache-build', str(lock)], stdout=subprocess.PIPE, text=True) as b:
                    assert b.stdout is not None
                    self.assertEqual(b.stdout.readline().strip(), 'locked')
                    # the first worker hands the holder file to the second one as it dies
                    self.fake.write_text(
                        'import json, signal, sys\n'
                        'def stop(*_):\n'
                        f'    open({str(holder)!r}, "w").write(json.dumps({{"pid": {b.pid}}}))\n'
                        '    sys.exit(0)\n'
                        'signal.signal(signal.SIGTERM, stop)\n'
                        'signal.pause()\n')
                    a = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
                    time.sleep(0.5)
                    r = self.run_stop(code, self.holder(a.pid))
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(a.wait(timeout=5), 0)
                    self.assertEqual(b.wait(timeout=5), -signal.SIGTERM)
                    self.assertFalse(holder.exists())

    def test_job_stopped_through_pidfd(self):
        for name, code in self.codes().items():
            p = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
            time.sleep(0.3)
            r = self.run_stop(code, self.holder(p.pid))
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertEqual(p.wait(timeout=10), -15, name)

    def test_the_launch_a_cache_job_is_running_comes_up_before_the_stop_returns(self) -> None:
        """Lab 7, 12-03: the job died, the take-down ran before its `up` had recorded a session, and the session that came
        up sat on bgcache for 23 minutes. The launch is waited for, never signalled: one killed between its supervisor and
        its record leaves a session the installer cannot take down."""
        job = self.t / 'frostline.py'
        job.write_text(
            'import subprocess, sys, time\n'
            'up = "import sys, time; time.sleep(2); open(sys.argv[1], \'w\').write(\'recorded\')"\n'
            'kids = [subprocess.Popen([sys.executable, "-c", up, sys.argv[2], "--device", "bgcache", "_runtime", "up"]),\n'
            '        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--device", "bgcache", "down"])]\n'
            'print(kids[1].pid, flush=True)\n'
            'time.sleep(60)\n')
        for name, code in self.codes().items():
            record = self.t / ('record-' + name)
            with self.subTest(name), subprocess.Popen([sys.executable, str(job), '_cache-build', str(record)],
                                                      stdout=subprocess.PIPE, text=True) as p:
                assert p.stdout is not None
                other = os.pidfd_open(int(p.stdout.readline()))
                try:
                    time.sleep(0.3)   # the children have their own command lines
                    began = time.monotonic()
                    r = self.run_stop(code, self.holder(p.pid))
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(p.wait(timeout=5), -signal.SIGTERM)
                    self.assertEqual(record.read_text() if record.exists() else None, 'recorded', 'the launch ran to its end')
                    self.assertLess(time.monotonic() - began, 15, 'only the launch is waited for, nothing else of the job')
                    self.assertEqual(select.select([other], [], [], 0)[0], [], 'and nothing of the job but the job is signalled')
                finally:
                    with contextlib.suppress(ProcessLookupError):
                        signal.pidfd_send_signal(other, signal.SIGKILL)
                    os.close(other)

    def test_upgrade_releases_a_frozen_old_cache_job_before_the_next_waiter(self) -> None:
        self.reconcile_old_worker(keep_receipt=False)

    def test_rollback_releases_a_frozen_old_cache_job_before_the_next_waiter(self) -> None:
        import frostline_update as U
        self.reconcile_old_worker(keep_receipt=False, code=U.STOP_BG_PY)

    def test_upgrade_keeps_the_candidates_completed_receipt(self) -> None:
        self.reconcile_old_worker(keep_receipt=True)

    def test_upgrade_does_not_clear_cache_state_while_the_lock_is_held(self) -> None:
        record = self.t / 'bgcache.json'
        record.write_text('{}')
        for name, code in self.codes().items():
            with (self.t / 'bgcache.lock').open('w') as lock, self.subTest(name):
                fcntl.flock(lock, fcntl.LOCK_EX)
                with subprocess.Popen([sys.executable, str(self.fake), '_cache-build']) as worker:
                    try:
                        holder = self.holder(worker.pid)
                        result = self.run_stop(code, holder)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('another shared-cache worker acquired the lock', result.stderr)
                        self.assertTrue(holder.exists())
                        self.assertTrue(record.exists())
                    finally:
                        if worker.poll() is None:
                            worker.kill()

    def test_upgrade_refuses_a_symlink_or_special_file_as_cache_lock(self) -> None:
        lock = self.t / 'bgcache.lock'
        record = self.t / 'bgcache.json'
        record.write_text('{}')
        for make_lock in (lambda: lock.symlink_to(record), lambda: os.mkfifo(lock)):
            make_lock()
            with subprocess.Popen([sys.executable, str(self.fake), '_cache-build']) as worker:
                try:
                    holder = self.holder(worker.pid)
                    result = self.run_stop(stop_py_install(), holder)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(holder.exists())
                    self.assertTrue(record.exists())
                finally:
                    if worker.poll() is None:
                        worker.kill()
            lock.unlink()

    def reconcile_old_worker(self, *, keep_receipt: bool, code: str | None = None) -> None:
        agent = self.t / 'agent'
        agent.mkdir()
        lock = agent / 'bgcache.lock'
        holder = agent / 'bgcache.holder'
        record = agent / 'bgcache.json'
        worker_code = self.t / 'old/stack/tools/frostline.py'
        worker_code.parent.mkdir(parents=True)
        worker_code.write_text(
            'import fcntl, os, signal, sys, time\n'
            'def stop(*_):\n'
            '    time.sleep(0.5)\n'
            '    signal.signal(signal.SIGTERM, signal.SIG_DFL)\n'
            '    signal.raise_signal(signal.SIGTERM)\n'
            'signal.signal(signal.SIGTERM, stop)\n'
            'with open(sys.argv[2], "w") as lock:\n'
            '    fcntl.flock(lock, fcntl.LOCK_EX)\n'
            '    print("locked", flush=True)\n'
            '    os.kill(os.getpid(), signal.SIGSTOP)\n'
            '    signal.pause()\n'
        )
        with subprocess.Popen(
            [sys.executable, str(worker_code), '_cache-build', str(lock)],
            stdout=subprocess.PIPE, text=True,
        ) as worker:
            try:
                assert worker.stdout is not None
                # the old worker is this test's own Python process: 30 s only bounds a hang (2 s did not cover its start on a loaded
                # check runner, 12-10), and nothing of the stop is timed by it
                self.assertTrue(select.select([worker.stdout], [], [], 30)[0], 'old worker never took the lock')
                self.assertEqual(worker.stdout.readline().strip(), 'locked')
                _, status = os.waitpid(worker.pid, os.WUNTRACED)
                self.assertTrue(os.WIFSTOPPED(status))
                holder.write_text(json.dumps({'pid': worker.pid, 'kind': 'reorder' if keep_receipt else 'build'}))
                receipt = {'kit': str(self.t / 'new'), 'state': 'done'} if keep_receipt else {
                    'pid': worker.pid, 'kit': str(self.t / 'old'), 'state': 'building',
                }
                record.write_text(json.dumps(receipt))
                (agent / 'bgcache.want').write_text('{}')
                (agent / 'bgcache.starting').write_text(str(worker.pid))
                inode = lock.stat().st_ino
                def reconcile() -> None:
                    result = subprocess.run(
                        [sys.executable, '-I', '-c', code or stop_py_install(), str(holder), ME, str(self.t / 'new')],
                        capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

                if keep_receipt:
                    reconcile()
                else:
                    self.wait_for_candidate(agent, reconcile)
                with lock.open() as fd:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertEqual(os.fstat(fd.fileno()).st_ino, inode)
                    self.assertEqual(worker.wait(timeout=2), -signal.SIGTERM)
                    self.assertFalse(holder.exists())
                    if keep_receipt:
                        self.assertEqual(json.loads(record.read_text()), receipt)
                    else:
                        self.assertFalse(record.exists())
                    self.assertFalse((agent / 'bgcache.want').exists())
                    self.assertFalse((agent / 'bgcache.starting').exists())
            finally:
                if worker.poll() is None:
                    worker.kill()

    def wait_for_candidate(self, agent: Path, reconcile: Callable[[], None]) -> None:
        from test_wait import Clock, F

        clock = Clock()
        start = clock.now()
        (self.t / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.t)}}))
        lock = agent / 'bgcache.lock'
        attempts = []

        def kick(_: str) -> dict:
            attempts.append(F._bg_busy())
            # Model native admission once the incoming worker can take the real lock.
            return {'shared_cache': {'state': 'building' if attempts[-1] else 'done'}}

        def sleep(seconds: float) -> None:
            if clock.now() == start:
                reconcile()
            clock.sleep(seconds)

        with (mock.patch.multiple(F, R=self.t, BG_LOCK=lock, BG_RECORD=agent / 'bgcache.json',
                                 BG_STARTING=agent / 'bgcache.starting', BG_HOLDER=agent / 'bgcache.holder'),
              mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=sleep),
              mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_cache_disabled', return_value=False),
              # not this machine's room: it asks systemd, and while Python waits for that answer it calls the `sleep` above, so the old
              # worker was gone before the first look (45 of 80 runs where Frostline is installed, 12-23)
              mock.patch.object(F, '_cache_impossible', return_value=None),
              mock.patch.object(F, '_cache_kick_app', side_effect=kick),
              mock.patch.object(F, '_admitted_shared_cache', side_effect=lambda: 'candidate' if attempts and not attempts[-1] else None)):
            result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=12))
        self.assertEqual(attempts, [True, False])
        self.assertEqual(result.get('dyld_cache'), 'admitted', result)

    def test_malformed_holders_exit_quietly(self):
        for name, code in self.codes().items():
            for body in ('{"pid": Infinity}', '{"pid": 99999999999999999999}', '[' * 60000, '{"pid": "x"}', '', '{}', '[1]'):
                h = self.t / 'bgcache.holder'
                h.write_text(body)
                r = self.run_stop(code, h)
                self.assertEqual(r.returncode, 0, (name, body[:20], r.stderr[-200:]))
                self.assertNotIn('Traceback', r.stderr, (name, body[:20]))
                h.unlink()

    def test_linked_agent_folder_not_followed(self):
        for name, code in self.codes().items():
            job = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
            try:
                time.sleep(0.3)
                real = self.t / 'agent-real'; real.mkdir(exist_ok=True)
                (real / 'bgcache.holder').write_text(json.dumps({'pid': job.pid}))
                link = self.t / 'frostline-agent'
                if link.is_symlink():
                    link.unlink()
                os.symlink(real, link)
                self.run_stop(code, link / 'bgcache.holder')
                self.assertIsNone(job.poll(), '%s: a linked agent folder must not be followed' % name)
            finally:
                job.kill(); job.wait()

    def test_other_process_and_linked_holder_left_alone(self):
        for name, code in self.codes().items():
            other = subprocess.Popen(['sleep', '30'])
            job = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
            try:
                time.sleep(0.3)
                self.run_stop(code, self.holder(other.pid))
                self.assertIsNone(other.poll(), name)
                (self.t / 'bgcache.holder').unlink()
                self.run_stop(code, self.holder(job.pid, link=True))
                self.assertIsNone(job.poll(), '%s: a linked holder must not be followed' % name)
            finally:
                for x in (other, job):
                    x.kill(); x.wait()
                for f in ('bgcache.holder', 'real.json'):
                    try:
                        (self.t / f).unlink()
                    except FileNotFoundError:
                        pass


if __name__ == '__main__':
    unittest.main()


class StopOldCacheSession(unittest.TestCase):
    """REVIEW-1559: reconciliation also takes down the warm-up session the old kit left on bgcache"""
    SID = 'bgcache-20261125T102600'

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        self.agent = self.t / 'agent'
        self.state = self.t / 'state'   # the core's session store lives in STATE/control-socket
        (self.state / 'control-socket').mkdir(parents=True)
        self.kit = self.t / 'kits' / 'old'
        (self.kit / 'stack/tools').mkdir(parents=True)
        (self.kit / 'bin').mkdir()
        self.calls = self.t / 'calls'
        (self.kit / 'bin/frostline').write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\n')
        for d in (self.kit, self.kit / 'bin', self.kit / 'stack', self.kit / 'stack/tools'):
            d.chmod(0o755)   # a root kit is closed to group and others whatever the umask
        (self.kit / 'bin/frostline').chmod(0o755)
        (self.kit / 'stack/tools/frostline.py').write_text('import time\ntime.sleep(60)\n')
        (self.kit / 'stack/tools/verbs.json').write_text('{"_session": {}}')   # a kit with the session store

    def supervisor(self, kit: Path | None = None, sid: str | None = None) -> subprocess.Popen:
        kit = kit or self.kit
        p = subprocess.Popen([sys.executable, str(kit / 'stack/tools/frostline.py'), '_supervise', sid or self.SID])
        self.addCleanup(p.wait)   # cleanups run last in first out: kill, then wait
        self.addCleanup(p.kill)
        time.sleep(0.3)
        return p

    def session(self, pid: int, **extra: object) -> None:
        import sqlite3
        with sqlite3.connect(self.state / 'control-socket/tap-state.sqlite') as db:
            db.execute('CREATE TABLE IF NOT EXISTS session_docs (device TEXT PRIMARY KEY, doc TEXT)')
            db.execute('INSERT OR REPLACE INTO session_docs VALUES (?, ?)',
                       ('bgcache', json.dumps(dict({'id': self.SID, 'state': 'ready', 'supervisor_pid': pid}, **extra))))

    def doc(self) -> str:
        got = subprocess.run([sys.executable, '-I', '-c', snippet('BG_SESSION_DOC_PY'), str(self.state)], capture_output=True, text=True, timeout=20)
        self.assertEqual(got.returncode, 0, got.stderr)
        return got.stdout

    def read(self, keep: str = '', roots: list[str] | None = None, owner: int | None = None) -> str:
        roots = [str(self.kit.resolve())] if roots is None else roots
        r = subprocess.run([sys.executable, '-I', '-c', snippet('STOP_BG_SESSION_PY'), str(self.agent), ME, keep,
                            str(os.getuid() if owner is None else owner), *roots], input=self.doc(), capture_output=True, text=True, timeout=20,
                           env=dict(os.environ, KIT_JOBS=kit_jobs()))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_names_the_old_kits_command_and_the_session(self) -> None:
        self.session(self.supervisor().pid)
        kit = self.kit.resolve()
        self.assertEqual(self.read(), f'STOP\t{kit / "bin/frostline"}\t{self.SID}\t{kit}')

    def serve_down_from_the_core(self) -> Path:
        """the kit's core serves `down` (core-dispatch.json), so its CLI refuses it: the client front is the one to run"""
        arch = {'aarch64': 'arm64', 'arm64': 'arm64', 'x86_64': 'amd64'}[os.uname().machine]
        front = self.kit / f'libexec/frostline-client/frostline-linux-{arch}'
        front.parent.mkdir(parents=True)
        front.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\n')
        for d in (self.kit / 'libexec', front.parent):
            d.chmod(0o755)
        front.chmod(0o755)
        dispatch = self.kit / 'stack/tools/core-dispatch.json'
        dispatch.write_text('{"verbs": {"down": "public"}, "go": ["apps", "down", "ps"]}')
        dispatch.chmod(0o644)
        return front

    def test_names_the_client_front_when_the_kits_core_serves_down(self) -> None:
        # lab 5 r17: a Go-served `down` is refused by the kit's CLI ("served by the box service"), so the warm-up was never stopped
        self.session(self.supervisor().pid)
        front = self.serve_down_from_the_core()
        kit = self.kit.resolve()
        self.assertEqual(self.read(), f'STOP\t{kit / front.relative_to(self.kit)}\t{self.SID}\t{kit}')
        (self.kit / 'stack/tools/core-dispatch.json').write_text('{"go": ["apps", "ps"]}')
        self.assertEqual(self.read(), f'STOP\t{kit / "bin/frostline"}\t{self.SID}\t{kit}')
        (self.kit / 'stack/tools/core-dispatch.json').write_text('not json')
        self.assertEqual(self.read(), f'STOP\t{kit / "bin/frostline"}\t{self.SID}\t{kit}')

    def test_reads_core_dispatch_only_as_a_root_file_never_through_a_link_or_a_pipe(self) -> None:
        # REVIEW-1787 N1: root opens the file the service user could have swapped, so a link, a FIFO and a file or folder others
        # write all leave the answer at the kit's own CLI (and never hang the updater)
        self.session(self.supervisor().pid)
        self.serve_down_from_the_core()
        kit = self.kit.resolve()
        fallback = f'STOP\t{kit / "bin/frostline"}\t{self.SID}\t{kit}'
        dispatch = self.kit / 'stack/tools/core-dispatch.json'
        goes = dispatch.read_text()
        for case in ('a link', 'a fifo', 'a file group writable', 'tools writable by others', 'stack writable by others'):
            with self.subTest(case):
                folder = None
                if case == 'a link':
                    elsewhere = self.kit / 'elsewhere.json'
                    elsewhere.write_text(goes)
                    dispatch.unlink()
                    dispatch.symlink_to(elsewhere)
                elif case == 'a fifo':
                    dispatch.unlink()
                    os.mkfifo(dispatch)
                elif case == 'a file group writable':
                    dispatch.chmod(0o664)
                else:
                    folder = self.kit / ('stack/tools' if 'tools' in case else 'stack')
                    folder.chmod(0o777)
                t0 = time.monotonic()
                self.assertEqual(self.read(), fallback)
                self.assertLess(time.monotonic() - t0, 10)
                if folder is not None:
                    folder.chmod(0o755)
                if dispatch.is_symlink() or not dispatch.is_file():
                    dispatch.unlink()
                    dispatch.write_text(goes)
                dispatch.chmod(0o644)
        self.assertIn('libexec/frostline-client', self.read())   # and the closed, plain file still names the front

    def test_never_runs_a_front_that_is_not_closed(self) -> None:
        self.session(self.supervisor().pid)
        front = self.serve_down_from_the_core()
        for case, path, mode in (('front writable by group', front, 0o775), ('its folder writable by others', front.parent, 0o777),
                                 ('libexec writable by others', self.kit / 'libexec', 0o777)):
            with self.subTest(case):
                original = path.stat().st_mode & 0o777
                path.chmod(mode)
                self.addCleanup(path.chmod, original)
                out = self.read()
                self.assertNotIn('STOP', out)
                self.assertIn('not a root-owned kit', out)
                path.chmod(original)

    def test_installer_runs_the_client_front_for_a_kit_whose_core_serves_down(self) -> None:
        self.session(self.supervisor().pid)
        self.serve_down_from_the_core()
        r = self.run_glue()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().strip(), f'--device bgcache down --session {self.SID} --why kit update: the old kit warm-up')
        self.assertIn('stopped the old kit warm-up', r.stdout)

    def test_names_every_kit_job_on_the_cache_device(self) -> None:
        # canary 11-29: the old kit's order recording (prewarm-order-...) was skipped, then refused the update as a live session
        kit = self.kit.resolve()
        for sid in ('prewarm-order-47ad5db3-1795929549', 'prewarm-order-again-47ad5db3-1795929549', 'lsprep-20261129T051909',
                    'prewarm-20261129T051909-a1b2c3'):
            with self.subTest(sid):
                self.session(self.supervisor(sid=sid).pid, id=sid)
                self.assertEqual(self.read(), f'STOP\t{kit / "bin/frostline"}\t{sid}\t{kit}')
        for sid in ('prewarm-order-47ad5db3-1795929549 --all', '--all', 'prewarm-order-XYZ-1', 'lsprep-x'):
            with self.subTest(sid):
                self.session(self.supervisor(sid=sid).pid, id=sid)
                self.assertEqual(self.read(), '')

    def test_leaves_alone_what_is_not_a_live_old_kit_warm_up(self) -> None:
        live = self.supervisor()
        for case, setup in (
            ('ended', lambda: self.session(live.pid, state='ended')),
            ('another session id', lambda: self.session(self.supervisor(sid='bgcache-20261125T000000').pid)),
            ('not a bgcache id', lambda: self.session(live.pid, id='member-1')),
            ('pid of a plain process', lambda: self.session(os.getpid())),
            ('dead supervisor', lambda: self.session(999999)),
        ):
            with self.subTest(case):
                setup()
                self.assertEqual(self.read(), '')
        (self.state / 'control-socket/tap-state.sqlite').unlink()   # no store, no warm-up row
        self.assertEqual(self.read(), '')

    def test_keeps_the_staged_kits_own_warm_up(self) -> None:
        self.session(self.supervisor().pid)
        self.assertIn('kept the warm-up', self.read(keep=str(self.kit)))
        self.assertNotIn('STOP', self.read(keep=str(self.kit)))

    def test_never_runs_a_path_the_service_user_chose(self) -> None:
        # REVIEW-1559 B2: the supervisor argv and session.json are the service user's; only a listed, root-owned, closed kit runs
        self.session(self.supervisor().pid)
        other = self.t / 'listed'
        other.mkdir()
        for case, roots, owner in (
            ('a kit that is not one of the root kits', [str(other)], None),
            ('no root kits at all', [], None),
            ('owned by someone else', None, os.getuid() + 1),
        ):
            with self.subTest(case):
                out = self.read(roots=roots, owner=owner)
                self.assertNotIn('STOP', out)
                self.assertIn('not a root-owned kit', out)
        wrapper = self.kit / 'bin/frostline'
        wrapper.chmod(0o775)
        with self.subTest('wrapper writable by group'):
            self.assertNotIn('STOP', self.read())
        wrapper.chmod(0o755)
        (self.kit / 'bin').chmod(0o777)
        with self.subTest('bin folder writable by others'):
            self.assertNotIn('STOP', self.read())
        (self.kit / 'bin').chmod(0o755)
        real = self.t / 'elsewhere'
        real.write_text('#!/bin/sh\n')
        real.chmod(0o755)
        wrapper.unlink()
        wrapper.symlink_to(real)
        with self.subTest('wrapper is a link'):
            self.assertNotIn('STOP', self.read())

    def run_glue(self, keep: str = '', roots: list[Path] | None = None) -> subprocess.CompletedProcess[str]:
        shims = self.t / 'shims'   # `timeout` and `setsid` run sudo as a program, so a shell function would not do
        shims.mkdir(exist_ok=True)
        (shims / 'runuser').write_text('#!/bin/sh\nshift 3\nexec "$@"\n')   # runuser -u USER -- COMMAND...
        (shims / 'runuser').chmod(0o755)
        roots = [self.kit.resolve()] if roots is None else roots
        # KIT_JOBS as install.sh has it: a shell variable, not exported, so only a call that passes it gives it
        script = (f'KIT_SWITCH_PY=\'import os; print(os.environ["TEST_ROOTS"], end="")\'\nSTOP_BG_SESSION_PY=$1\nBG_SESSION_DOC_PY=$5\n'
                  f"KIT_JOBS='{kit_jobs()}'\n{old_kit_fn()}\n"
                  'stop_old_cache_session "$2" "$3" "$4"')
        env = dict(os.environ, PATH=f"{shims}:{os.environ['PATH']}", PREFIX='/unused', KITS='/unused', ROOT_UID=str(os.getuid()),
                   STATE=str(self.state), TEST_ROOTS='\n'.join(map(str, roots)),
                   FROSTLINE_HOME='/inherited/kit', SUDO_USER='admin', SUDO_UID='1000', FROSTLINE_CALLER='admin', FROSTLINE_DEVICE='dev1')
        return subprocess.run(['bash', '-c', script, '_', snippet('STOP_BG_SESSION_PY'), str(self.agent), ME, keep, snippet('BG_SESSION_DOC_PY')],
                              capture_output=True, text=True, timeout=30, env=env)

    def fake_cli(self) -> Path:
        envlog = self.t / 'env'
        (self.kit / 'bin/frostline').unlink()
        (self.kit / 'bin/frostline').write_text(
            f'#!/bin/sh\necho "$@" >> {self.calls}\n'
            f'echo "home=$FROSTLINE_HOME state=$FROSTLINE_STATE out=$FROSTLINE_OUTPUT sudo=${{SUDO_USER-unset}} uid=${{SUDO_UID-unset}} '
            f'caller=${{FROSTLINE_CALLER-unset}} device=${{FROSTLINE_DEVICE-unset}}" >> {envlog}\n')
        (self.kit / 'bin/frostline').chmod(0o755)
        return envlog

    def test_installer_runs_the_old_kits_own_down_for_that_session(self) -> None:
        self.session(self.supervisor().pid)
        envlog = self.fake_cli()
        r = self.run_glue()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().strip(),
                         f'--device bgcache down --session {self.SID} --why kit update: the old kit warm-up')
        self.assertIn('stopped the old kit warm-up', r.stdout)
        # the old kit and the state are named, the installer's identity and kit are not passed on
        self.assertEqual(envlog.read_text().strip(),
                         f'home={self.kit.resolve()} state={self.state} out=json sudo=unset uid=unset caller=unset device=unset')

    def test_a_session_file_beside_the_store_does_not_hide_the_live_warm_up(self) -> None:
        # a session.json an older kit left (here `ended`) is never read: the store's row is, and the warm-up is taken down
        self.session(self.supervisor().pid)
        stale = self.state / 'frostline-agent/devices/bgcache/session.json'
        stale.parent.mkdir(parents=True)
        stale.write_text(json.dumps({'id': 'bgcache-20261101T000000', 'state': 'ended', 'supervisor_pid': 999999}))
        self.fake_cli()
        r = self.run_glue()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'down --session {self.SID} ', self.calls.read_text())

    def test_installer_does_not_run_a_kit_it_does_not_list(self) -> None:
        self.session(self.supervisor().pid)
        self.fake_cli()
        other = self.t / 'listed'
        other.mkdir()
        r = self.run_glue(roots=[other])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.calls.exists())
        self.assertIn('not a root-owned kit', r.stdout)

    def test_installer_only_warns_when_the_old_kit_cannot_take_it_down(self) -> None:
        self.session(self.supervisor().pid)
        (self.kit / 'bin/frostline').write_text('#!/bin/sh\nexit 3\n')
        r = self.run_glue()
        self.assertEqual(r.returncode, 0)
        self.assertIn('warning: could not stop the old kit warm-up', r.stdout)

    def test_installer_starts_it_without_the_admins_terminal(self) -> None:
        fn = old_kit_fn()
        self.assertIn('AS=(setsid -w runuser -u "$1" -- env -i ', fn)
        self.assertIn('timeout 240 "${AS[@]}"', fn)
        self.assertIn('< /dev/null', fn)
        self.assertNotIn('sudo', fn)

    def test_installer_calls_it_outside_the_holder_check(self) -> None:
        text = install_text()
        self.assertIn('doit "Stop the old kit shared-cache warm-up" stop_old_cache_session', text)
        before = text[:text.index('doit "Stop the old kit shared-cache warm-up"')]
        self.assertGreater(text.index('doit "Stop the old kit shared-cache warm-up"'), before.rindex('"$STOP_BG_PY" "$BGH"'))
        self.assertTrue(before.rstrip().endswith("fi") or "keep_cache_kit" in before.splitlines()[-1])
