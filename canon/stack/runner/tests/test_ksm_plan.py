"""lab 5 r33 + the #1183 review fixes: launch.py ksm_plan (whether a device tree is marked for kernel same-page merging, and the
team-box policy) and the INSTALLED worker itself: the whole worker script runs in a real child process that forks and execs a
stand-in runner, and the stand-in reports the mark it inherited. Host-only; no device is launched, no host KSM setting is
touched (the prctl marks only the disposable worker). Tests that need the kernel API (Linux 6.4+) skip without it."""
import errno
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test_ksm', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
import frostline_ksm as K   # noqa: E402  launch.py put the kit's tools directory on sys.path

ME = os.getuid()


def fake_ksm(d, run):
    root = Path(d) / 'ksm'
    root.mkdir()
    if run is not None:
        (root / 'run').write_text('%s\n' % run)
    return root


def kernel_has_merge_any():
    return Path('/proc/self/ksm_stat').exists()


class Team(unittest.TestCase):
    """the team-box policy, with the opt-in file and the 'trusted owner' moved to a temporary tree this user owns"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        os.chmod(self.d, 0o755)
        (self.d / 'etc').mkdir()
        os.chmod(self.d / 'etc', 0o755)
        self.optin = self.d / 'etc' / 'ksm-team'
        for k, v in (('TRUST_UID', ME), ('TRUST_STOP', self.d.parent)):
            p = mock.patch.object(K, k, v)
            p.start()
            self.addCleanup(p.stop)

    def allow(self, mode=0o644):
        self.optin.write_text('{"allowed": true}\n')
        os.chmod(self.optin, mode)

    def owner_file(self, text):
        f = self.d / 'owner'
        if text is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(text + '\n')
        return f

    def plan(self, host, tokens=(), env=None, team=True, owner='single-owner'):
        """ksm_plan on a fake box: a fake ksmd sysfs, a fake /etc/frostline/ksm, the opt-in path and an explicit team flag"""
        return launch.ksm_plan(set(tokens), env or {}, fake_ksm(tempfile.mkdtemp(dir=self.d), host),
                               owner_path=self.owner_file(owner), team=team, optin=self.optin)


class KsmPlan(Team):
    def test_auto_only_on_a_single_owner_box(self):
        """root's ruling (lab 5 r34): auto merges only where the installer recorded --single-owner and no team exists"""
        p = self.plan(1, team=False, owner=None)
        self.assertIsNone(p['merge'])
        self.assertIn('not installed --single-owner', p['why'])
        self.assertIsNone(self.plan(1, team=False, owner='shared')['merge'])
        self.assertEqual(self.plan(1, team=False)['owner'], 'single-owner')

    def test_single_owner_auto_follows_the_host(self):
        self.assertIs(self.plan(1, team=False)['merge'], True)
        p = self.plan(0, team=False)
        self.assertIsNone(p['merge'])   # no host ksmd: the worker changes nothing
        self.assertEqual(p['host_run'], '0')
        self.assertIsNone(self.plan(None, team=False)['merge'])   # no KSM in this kernel

    def test_kill_switch_wins_over_a_running_host(self):
        self.assertIs(self.plan(1, {'noksm'}, team=False)['merge'], False)
        self.assertIs(self.plan(1, (), {'FROSTLINE_KSM': 'off'}, team=False)['merge'], False)
        self.assertIs(self.plan(1, (), {'FROSTLINE_CHILD_ENV_FROSTLINE_KSM': 'off'}, team=False)['merge'], False)

    def test_off_wins_when_ksm_and_noksm_are_both_given(self):
        # both tokens are accepted variants: this raised AssertionError before the kill switch was reached
        for team in (False, True):
            if team:
                self.allow()
            self.assertIs(self.plan(1, {'ksm', 'noksm'}, team=team)['merge'], False)
        self.assertIs(self.plan(1, {'ksm'}, {'FROSTLINE_KSM': 'off'}, team=False)['merge'], False)
        self.assertIs(self.plan(1, {'noksm'}, {'FROSTLINE_KSM': 'on'}, team=False)['merge'], False)

    def test_forced_on_says_when_it_does_nothing(self):
        p = self.plan(0, {'ksm'}, team=False)
        self.assertIs(p['merge'], True)
        self.assertIn('ksmd is not running', p['why'])

    def test_tokens_are_accepted_variants(self):
        self.assertEqual(launch.check_variant('ksm')['accepted'], 'ksm')
        self.assertEqual(launch.check_variant('noksm')['accepted'], 'noksm')

    # ---- the team matrix (review finding 1) ------------------------------------------------------------------------------
    def test_team_with_a_running_scanner_and_no_opt_in_is_explicitly_unmarked(self):
        p = self.plan(1)
        self.assertIs(p['merge'], False)    # False, not None: the worker clears a mark it inherited from the unit
        self.assertTrue(p['team'])
        self.assertIn('no trusted opt-in', p['why'])
        self.assertIs(self.plan(0)['merge'], False)    # even with the scanner off: a later `enable` marks nothing already running

    def test_a_team_box_recorded_single_owner_earlier_is_still_unmarked(self):
        p = self.plan(1, owner='single-owner')   # the install file says single-owner, the group says team: the group wins
        self.assertIs(p['merge'], False)
        self.assertIn('team box', p['why'])

    def test_a_members_ksm_switches_do_not_mark_a_team_device(self):
        for tokens, env in (({'ksm'}, {}), ((), {'FROSTLINE_KSM': 'on'}), ((), {'FROSTLINE_CHILD_ENV_FROSTLINE_KSM': 'on'}),
                            ({'ksm'}, {'FROSTLINE_KSM': 'on'})):
            for host in (0, 1, None):
                self.assertIs(self.plan(host, tokens, env)['merge'], False, (tokens, env, host))

    def test_team_with_the_admins_opt_in_behaves_like_a_single_owner_box(self):
        self.allow()
        self.assertIs(self.plan(1, owner=None)['merge'], True)    # no single-owner record needed: the opt-in is the admin's call
        self.assertIsNone(self.plan(0)['merge'])
        self.assertIs(self.plan(0, {'ksm'})['merge'], True)
        self.assertIs(self.plan(1, {'noksm'})['merge'], False)    # a member can always opt out for their own devices
        self.assertIn('team opt-in', self.plan(1)['why'])

    def test_an_opt_in_a_member_could_have_written_does_not_count(self):
        self.allow(0o666)
        self.assertIs(self.plan(1)['merge'], False)
        self.allow(0o644)
        os.chmod(self.optin.parent, 0o775)
        self.assertIs(self.plan(1)['merge'], False)
        os.chmod(self.optin.parent, 0o755)
        self.assertIs(self.plan(1)['merge'], True)
        self.optin.unlink()
        self.optin.symlink_to(self.d / 'elsewhere')
        (self.d / 'elsewhere').write_text('x')
        self.assertIs(self.plan(1)['merge'], False)

    def test_single_owner_to_team_upgrade_turns_marking_off_for_the_next_launch(self):
        root, env, of = fake_ksm(self.d, 1), {}, self.owner_file('single-owner')
        before = launch.ksm_plan(set(), env, root, of, team=False, optin=self.optin)
        after = launch.ksm_plan(set(), env, root, of, team=True, optin=self.optin)   # same host, same member, the group now exists
        self.assertIs(before['merge'], True)
        self.assertIs(after['merge'], False)

    def test_team_is_read_from_the_boxes_group_when_not_passed(self):
        import frostline_users
        root = fake_ksm(self.d, 1)
        with mock.patch.object(frostline_users, 'multi_user', return_value=True):
            self.assertIs(launch.ksm_plan(set(), {}, root, self.owner_file('single-owner'), optin=self.optin)['merge'], False)
        with mock.patch.object(frostline_users, 'multi_user', return_value=False):
            self.assertIs(launch.ksm_plan(set(), {}, root, self.owner_file('single-owner'), optin=self.optin)['merge'], True)

    def test_a_team_check_that_cannot_run_fails_closed(self):
        import frostline_users
        with mock.patch.object(frostline_users, 'multi_user', side_effect=RuntimeError('boom')):
            p = launch.ksm_plan({'ksm'}, {}, fake_ksm(self.d, 1), self.owner_file('single-owner'), optin=self.optin)
        self.assertIs(p['merge'], False)
        self.assertIn('unavailable', p['why'])


class WorkerRun(unittest.TestCase):
    """the INSTALLED worker, whole, in a child process: it marks itself, forks and execs the stand-in runner (`cat
    /proc/self/ksm_stat`), and what that process prints is the mark it inherited"""

    def setUp(self):
        if not kernel_has_merge_any():
            self.skipTest('kernel without PR_SET_MEMORY_MERGE accounting (/proc/self/ksm_stat)')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    DRIVER = '''
import ctypes, errno, os, runpy, sys
if {premark!r}:
    assert ctypes.CDLL(None).prctl(67, 1, 0, 0, 0) == 0     # the unit or an earlier launch left this process marked
if {deny!r}:
    real = ctypes.CDLL
    class Libc:
        def __init__(self, l): self._l = l
        def prctl(self, op, *a):
            if op == 67:
                ctypes.set_errno(errno.EPERM)
                return -1
            return self._l.prctl(op, *a)
    ctypes.CDLL = lambda *a, **k: Libc(real(*a, **k))
runpy.run_path('worker.py', run_name='__main__')
'''

    def run_worker(self, ks, premark=False, deny=False, argv=None):
        (self.d / 'launch.json').write_text(json.dumps({
            'kind': 'ksm-test', 'argv': argv or ['/bin/cat', '/proc/self/ksm_stat'], 'env': {}, 'timeout': 60,
            'output_root': str(self.d), 'ksm': ks}))
        (self.d / 'worker.py').write_text(launch.INSTALLED_WORKER)
        p = subprocess.run([sys.executable, '-I', '-B', '-c', self.DRIVER.format(premark=premark, deny=deny)], cwd=self.d,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        rec = self.d / 'ksm.json'
        return (json.loads(rec.read_text()) if rec.exists() else None), (self.d / 'app.stdout').read_text()

    def test_the_worker_marks_before_it_spawns_the_runner_and_the_parent_stays_unmarked(self):
        rec, seen = self.run_worker({'merge': True, 'why': 'on (ksm)'})
        self.assertIn('ksm_merge_any: yes', seen)    # the exec'd runner inherited it: the worker called the setter BEFORE Popen
        self.assertEqual(rec['prctl'], 0)
        self.assertIs(rec['applied'], True)
        self.assertEqual(rec['why'], 'on (ksm)')
        self.assertIn('ksm_merge_any: no', Path('/proc/self/ksm_stat').read_text())   # this test process was never marked
        self.assertEqual(json.loads((self.d / 'completion.json').read_text())['actual_native_exit'], 0)

    def test_off_clears_a_mark_the_worker_already_had(self):
        rec, seen = self.run_worker({'merge': False, 'why': 'off (noksm)'}, premark=True)
        self.assertIn('ksm_merge_any: no', seen)     # a no-op off setter leaves 'yes' here
        self.assertEqual(rec['prctl'], 0)
        self.assertEqual(rec['merge_any'], 0)

    def test_none_leaves_an_inherited_mark_alone(self):
        rec, seen = self.run_worker({'merge': None, 'why': 'auto: host ksmd not running (no change)'}, premark=True)
        self.assertIn('ksm_merge_any: yes', seen)
        self.assertIsNone(rec)

    def test_team_denial_from_the_planner_clears_a_unit_level_mark_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            plan = launch.ksm_plan(set(), {}, fake_ksm(td, 1), Path(td) / 'owner', team=True, optin=Path(td) / 'no-such-optin')
        _, seen = self.run_worker(plan, premark=True)   # MemoryKSM=yes on the unit would have marked the worker
        self.assertIn('ksm_merge_any: no', seen)

    def test_a_denied_prctl_is_recorded_and_the_runner_still_starts(self):
        rec, seen = self.run_worker({'merge': True, 'why': 'on (ksm)'}, deny=True)
        self.assertEqual(rec['prctl'], -errno.EPERM)          # the failing setter, not the kernel's success
        self.assertIs(rec['applied'], False)
        self.assertIn('ksm_merge_any: no', seen)              # reached the runner spawn, unmarked
        done = json.loads((self.d / 'completion.json').read_text())
        self.assertEqual(done['actual_native_exit'], 0)

    def test_the_record_distinguishes_the_prctl_from_inheritance_by_kernel(self):
        rec, _ = self.run_worker({'merge': True, 'why': 'on (ksm)'})
        self.assertEqual(rec['kernel'], os.uname().release)
        major, minor = (int(x) for x in os.uname().release.split('.')[:2])
        self.assertIs(rec['exec_inherit'], (major, minor) >= (6, 10))


if __name__ == '__main__':
    unittest.main()
