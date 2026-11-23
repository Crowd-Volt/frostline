"""Goru stack security review, finding 4: one policy decision per run admission, the device verified as the caller's own under
it, and an owner-only check at dispatch for every inner call of a run.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_run_owner_admission"""
from _scratch import scratch_dir
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-runowner-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_client as client   # noqa: E402
import frostline_run as RUN   # noqa: E402
import frostline_svc as svc   # noqa: E402
import frostline_users as users   # noqa: E402


class OnePolicyDecision(unittest.TestCase):
    def test_policy_turned_on_between_checks_never_dispatches_to_an_unverified_device(self):
        """Before: a first read 'off' skipped the ownership check, a second read 'on' ran the script on the device named."""
        reads = iter([(False, 'off', 'policy-off'), (True, 'on', 'explicit-on')])
        inventory = {'ok': True, 'devices': [{'device': 'alice-phone', 'owner': 'alice'}]}
        dispatched = []
        output = io.StringIO()
        with mock.patch.object(svc, 'refuse_service_account'), mock.patch.object(users, 'multi_user', return_value=True), \
                mock.patch.object(RUN, 'policy_status', side_effect=lambda *a, **k: next(reads)), \
                mock.patch.object(client, 'DEVICE_ARG', 'alice-phone'), \
                mock.patch.object(client.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=json.dumps(inventory).encode())), \
                mock.patch.object(RUN, 'run_script', side_effect=lambda *a, **k: dispatched.append(k.get('device')) or
                                  {'ok': True, 'cmd': 'run', 'stdout': '', 'calls': 1, 'trace': [], 'truncated': False, 'wall_ms': 1}), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            rc = client.run_as_caller(['run', '-c', 'look()'], True, False)
        self.assertNotEqual(rc, 0)
        self.assertEqual(dispatched, [])
        self.assertEqual(json.loads(output.getvalue().strip().splitlines()[-1])['error'], 'permission')

    def test_run_script_uses_the_callers_decision(self):
        cli = mock.Mock()
        with mock.patch.object(RUN, 'policy_status', return_value=(True, 'on', 'explicit-on')):
            out = RUN.run_script('look()', cli, multi_user=True, device='bob', journal=False,
                                 policy=(False, 'disabled when admitted', 'policy-off'))
        self.assertEqual((out['error'], out['message']), ('disabled', 'disabled when admitted'))
        cli.assert_not_called()


class OwnerOnlyDispatch(unittest.TestCase):
    def test_inner_calls_of_a_run_carry_the_owner_only_mark(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_RUN_ID': 'r-0123456789ab'}):
            self.assertIn('--run-owner-only', client.sudo_argv(['tap', 'OK'], False))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_RUN_ID', None)
            self.assertNotIn('--run-owner-only', client.sudo_argv(['tap', 'OK'], False))

    def test_a_shared_or_reassigned_device_is_refused_at_dispatch(self):
        for owner, refused in (('bob', False), ('alice', True), (None, True)):
            with self.subTest(owner=owner), mock.patch.object(F, 'MULTI', True), \
                    mock.patch.object(F.USERS, 'read_actor', return_value=('bob', False)), \
                    mock.patch.object(F, 'read_session', return_value={'id': 's1'}), \
                    mock.patch.object(F.USERS, 'device_owner', return_value=owner):
                self.assertEqual(bool(F.run_owner_refusal('bob-phone')), refused)
        with mock.patch.object(F, 'MULTI', True), mock.patch.object(F.USERS, 'read_actor', return_value=('bob', False)):
            self.assertTrue(F.run_owner_refusal(None))
            self.assertTrue(F.run_owner_refusal('auto'))
        with mock.patch.object(F, 'MULTI', False):
            self.assertIsNone(F.run_owner_refusal('anything'))


if __name__ == '__main__':
    unittest.main()
