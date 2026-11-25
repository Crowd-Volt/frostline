"""canon4.35.2 (review N1 and the holder kill): install.sh's state_dirs never follows or changes an existing entry, and the
background-job stop (install.sh STOP_BG_PY and frostline_update.STOP_BG_PY) signals only the service user's cache job, through
a pidfd, and never follows a linked holder file. Runs unprivileged: the "service user" is the current user."""
import getpass
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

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
    # runuser needs root: unprivileged, the "service user" is the caller, so the shim just drops `-u USER --`
    script = 'SVC_USER=%s\nrunuser(){ shift 3; "$@"; }\n%s\nstate_dirs "$@"' % (ME, state_dirs_fn())
    return subprocess.run(['bash', '-c', script, '_', *map(str, paths)], capture_output=True, text=True)


def stop_py_install():
    t = install_text()
    m = re.search(r"^STOP_BG_PY='\n(.*?)^'\n", t, re.S | re.M)
    assert m, 'STOP_BG_PY not found in install.sh'
    return m.group(1).replace("'\"'\"'", "'")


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
        self.assertNotRegex(t, r"install -d -o '\$SVC_USER'")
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
        import frostline_update as U
        return {'install.sh': stop_py_install(), 'frostline_update': U.STOP_BG_PY}

    def test_job_stopped_through_pidfd(self):
        for name, code in self.codes().items():
            p = subprocess.Popen([sys.executable, str(self.fake), '_cache-build'])
            time.sleep(0.3)
            r = self.run_stop(code, self.holder(p.pid))
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertEqual(p.wait(timeout=10), -15, name)

    def test_rollback_and_retry_keep_the_candidate_build(self) -> None:
        kits = self.t / 'frostline-kits'
        active, candidate = kits / 'old', kits / 'candidate'
        active.mkdir(parents=True)
        fake = candidate / 'stack/tools/frostline.py'
        fake.parent.mkdir(parents=True)
        fake.write_text(
            'from pathlib import Path\nimport time\n'
            'root = Path(__file__).parents[2]\n'
            '(root / "started").write_text("one build")\n'
            'while not (root / "admit").exists():\n    time.sleep(0.02)\n'
            '(root / "receipt").write_text("admitted")\n'
        )
        prefix = self.t / 'frostline'
        prefix.symlink_to(candidate)
        script = install_text()
        start = script.index("    keep_cache_kit=''")
        end = script.index('    doit "Reconcile the background shared-cache job"', start)
        reconcile = 'KITS=$1 recover_prev=$2 team_update=$3 FROSTLINE_RECOVERY_CANDIDATE=$4 KIT_ID=candidate\n'
        reconcile += script[start:end] + 'printf "%s" "$keep_cache_kit"'
        with subprocess.Popen([sys.executable, str(fake), '_cache-build']) as worker:
            try:
                holder = self.holder(worker.pid)
                for prior, team_update in (('retained', '0'), ('', '1')):
                    kept = subprocess.check_output(
                        ['bash', '-uc', reconcile, 'test', str(kits), prior, team_update, str(candidate)],
                        text=True, timeout=5,
                    )
                    self.assertEqual(kept, str(candidate))
                    result = subprocess.run(
                        [sys.executable, '-I', '-c', stop_py_install(), str(holder), ME, kept],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('for cache admission on retry', result.stdout)
                    self.assertIsNone(worker.poll())
                    prefix.unlink()
                    prefix.symlink_to(active)
                (candidate / 'admit').touch()
                self.assertEqual(worker.wait(timeout=5), 0)
                self.assertEqual((candidate / 'receipt').read_text(), 'admitted')
                self.assertEqual((candidate / 'started').read_text(), 'one build')
            finally:
                if worker.poll() is None:
                    worker.kill()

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
