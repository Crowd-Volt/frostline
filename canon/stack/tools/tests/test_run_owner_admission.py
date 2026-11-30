"""Goru stack security review, finding 4: one policy decision per run admission, the device verified as the caller's own under
it, and an owner-only check at dispatch for every inner call of a run.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_run_owner_admission"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-runowner-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_client_main as client  # noqa: E402
import frostline_core as F  # noqa: E402
import frostline_record as REC  # noqa: E402
import frostline_run as RUN  # noqa: E402
import frostline_run_policy as AUTH  # noqa: E402
import frostline_users as member  # noqa: E402
import frostline_users as users  # noqa: E402
from frostline_commands.specs import STATUS as STATUS_SPEC  # noqa: E402


class OnePolicyDecision(unittest.TestCase):
    def test_policy_turned_on_between_checks_never_dispatches_to_an_unverified_device(self):
        """Before: a first read 'off' skipped the ownership check, a second read 'on' ran the script on the device named."""
        reads = iter([(False, 'off', 'policy-off'), (True, 'on', 'explicit-on')])
        inventory = {'ok': True, 'devices': [{'device': 'alice-phone', 'owner': 'alice'}]}
        dispatched = []
        output = io.StringIO()
        with mock.patch.object(member, 'member_process_problem', return_value=None), mock.patch.object(users, 'multi_user', return_value=True), \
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

    def test_a_pinned_token_cannot_admit_another_members_device(self):
        from frostline_run_policy import MCP_AUTH_ENV

        inventory = {'ok': True, 'devices': [{'device': 'other-phone', 'owner': 'different-member'}]}
        authority = {'uid': os.getuid(), 'scopes': ['drive'], 'devices': ['other-phone'], 'name': 'ci', 'hash': 'c' * 64}
        output = io.StringIO()
        with (mock.patch.dict(os.environ, {MCP_AUTH_ENV: json.dumps(authority)}),
              mock.patch.object(member, 'member_process_problem', return_value=None), mock.patch.object(users, 'multi_user', return_value=True),
              mock.patch.object(client, 'DEVICE_ARG', 'other-phone'),
              mock.patch.object(client.subprocess, 'run',
                                return_value=mock.Mock(returncode=0, stdout=json.dumps(inventory).encode())),
              mock.patch.object(RUN, 'run_script') as run, contextlib.redirect_stdout(output),
              contextlib.redirect_stderr(io.StringIO())):
            self.assertNotEqual(client.run_as_caller(['run', '-c', 'd.look()'], True, False), 0)
        self.assertEqual(json.loads(output.getvalue())['error'], 'permission')
        run.assert_not_called()

    def test_a_scope_refusal_is_a_failed_call_never_a_note_on_an_ok_run(self) -> None:
        """A run's result never carries a `preflight` permission note: the refusal comes at the call, as ok:false with the exact
        reason and the one command that would let it through."""
        token = {'scopes': ['drive'], 'devices': ['phone'], 'name': 'ci', 'hash': 'c' * 64}
        for call in ('state.save', 'device.trustAddRoot', 'test.xctest'):
            with self.subTest(call=call), mock.patch.object(RUN.os, 'access', return_value=True), \
                    mock.patch.object(RUN, 'acquire_run_locks', return_value=(None, ('device', None))):
                result = RUN.run_script('d.' + call + '({});', mock.Mock(), device='phone', journal=False,
                                        policy=(True, 'enabled', 'explicit-on'), token_policy=token)
            self.assertNotIn('preflight', result)
        for verb in ('flow', 'net', 'autopsy'):
            AUTH.authorize_code_call(token, 'phone', [verb])   # the member's own device: the CLI's flow, net probe, autopsy
        with self.assertRaises(AUTH.Refused) as refused:
            AUTH.authorize_code_call(token, 'phone', ['trust'])
        self.assertIn('requires admin permission. This token holds drive.', refused.exception.message)
        self.assertIn('frostline serve token create --name NAME --scope drive,admin', refused.exception.next or '')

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
            self.assertEqual(client.dispatch_argv(['look'], False)[:3], [client.FRONT, '_dispatch', '--'])
            self.assertIn('--run-owner-only', client.dispatch_argv(['status', 'up'], False))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_RUN_ID', None)
            self.assertNotIn('--run-owner-only', client.dispatch_argv(['status', 'up'], False))

    def test_a_shared_or_reassigned_device_is_refused_at_dispatch(self) -> None:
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

    def test_code_mode_cannot_read_shared_or_unselected_run_content(self) -> None:
        current = {'id': 'run1', 'run': '/fixture/run1'}
        with (mock.patch.multiple(F, RUN_OWNER_ONLY=True, DEVICE='bob-phone', READ_SOURCES={}),
              mock.patch.object(users, 'multi_user', return_value=True),
              mock.patch.object(users, 'read_actor', return_value=('bob', False)),
              mock.patch.object(users, 'read_denial', return_value=None),
              mock.patch.object(users, 'device_owner', return_value='bob') as owner):
            self.assertEqual(F.require_read(current, 'bob-phone'), current)
            with self.assertRaises(F.Fail) as other_device:
                F.require_read(current, 'bob-tablet')
            self.assertEqual(other_device.exception.kind, 'permission')
            owner.return_value = 'alice'
            with self.assertRaises(F.Fail) as changed:
                F.check_read_sources()
            self.assertEqual(changed.exception.kind, 'permission')


class IdleInspect(unittest.TestCase):
    def test_single_user_idle_keeps_host_status(self) -> None:
        with (mock.patch.multiple(F, MULTI=False, RUN_OWNER_ONLY=False),
              mock.patch.object(F, 'read_session', return_value=None),
              mock.patch.object(F.USERS, 'multi_user', return_value=False)):
            result = STATUS_SPEC.handler(STATUS_SPEC.bind(Namespace()), F.CommandHost(vars(F)))
        self.assertIn('config', result)

    def test_member_cli_distinguishes_unclaimed_own_and_foreign_devices(self) -> None:
        from test_users_security import cli, cli_owner_store

        self.enterContext(cli_owner_store())
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-idle-inspect-')))
        devices = root / 'frostline-agent' / 'devices'
        devices.mkdir(parents=True)
        device = 'a-fc1234567801'
        target = devices / device
        detailed = {'config', 'shared_cache', 'background', 'shutdown_resources'}

        def status(device: str, prefix: tuple[str, ...] = ()) -> tuple[int, dict, str]:
            return cli([*prefix, '--device', device, 'status'], caller='flbob', state=root,
                       members=('flalice', 'flbob'))

        rc, reply, output = status('flbob')
        self.assertEqual(rc, 0, output)
        self.assertTrue(detailed <= reply.keys())
        self.assertEqual(reply['limits']['take']['max_host_s'], REC.MAX_SECONDS)
        rc, reply, output = status('flalice')
        self.assertNotEqual(rc, 0, output)
        self.assertEqual(reply.get('error'), 'permission')

        rc, reply, output = status('unnamed', ('--run-owner-only',))
        self.assertNotEqual(rc, 0, output)
        self.assertEqual(reply.get('error'), 'permission')

        for prefix in ((), ('--run-owner-only',)):
            with self.subTest(prefix=prefix, owner=None):
                rc, reply, output = status(device, prefix)
                self.assertEqual(rc, 0, output)
                self.assertEqual(reply['state'], 'none')
                self.assertEqual(reply['limits']['take']['max_host_s'], REC.MAX_SECONDS)
                self.assertGreater(reply['limits']['take']['frame_mb']['presented'], 0)
                self.assertTrue((detailed | {'device', 'session'}).isdisjoint(reply))
                self.assertFalse(target.exists())

        F.USERS.claim(target, 'flbob')
        for prefix in ((), ('--run-owner-only',)):
            with self.subTest(prefix=prefix, owner='caller'):
                rc, reply, output = status(device, prefix)
                self.assertEqual(rc, 0, output)
                self.assertEqual(reply['state'], 'none')
                self.assertTrue(detailed <= reply.keys())
                self.assertEqual(reply['limits']['take']['max_host_s'], REC.MAX_SECONDS)

        F.USERS.claim(target, 'flalice')
        for has_session in (False, True):
            if has_session:
                target.mkdir(exist_ok=True)
                run = root / 'runs' / 'alice-run'
                (root / 'runs').mkdir(exist_ok=True)
                F.USERS.claim(run, 'flalice')
                (target / 'session.json').write_text(
                    json.dumps({'id': 'private', 'state': 'ended', 'run': str(run)})
                )
            for prefix in ((), ('--run-owner-only',)):
                with self.subTest(prefix=prefix, owner='foreign', has_session=has_session):
                    rc, reply, output = status(device, prefix)
                    self.assertNotEqual(rc, 0, output)
                    self.assertEqual(reply.get('error'), 'permission', output)
                    self.assertTrue({'device', 'session', 'limits'}.isdisjoint(reply))


if __name__ == '__main__':
    unittest.main()


class FrontCommandSelection(unittest.TestCase):
    def test_unwrapped_code_mode_uses_whole_verb_routes(self) -> None:
        import frostline_client_main as client

        look = ['--json', 'look', '--broker-frame']
        self.assertEqual(client.code_mode_command(look), [client.FRONT, '_dispatch', '--', *look])
        tap = ['--json', 'tap', '1', '2']  # a whole-verb route since the Go tap serves it for every caller
        self.assertEqual(client.code_mode_command(tap), [client.FRONT, '_dispatch', '--', *tap])
        typing = ['--json', 'type', '--into=Name', '--', 'a']   # no Python verb: it always goes through the core
        self.assertEqual(client.code_mode_command(typing), [client.FRONT, '_dispatch', '--', *typing])
        typed = ['--json', 'status', 'hello']  # a verb the core does not serve still runs in the service's CLI
        with mock.patch.dict(os.environ, {'FROSTLINE_RUN_ID': 'r-0123456789ab'}):
            command = client.dispatch_argv(typed, False)
        self.assertEqual(command[0], client.SUDO)
        self.assertIn('--run-owner-only', command)
        self.assertEqual(command[-len(typed):], typed)

    def test_checked_tap_keeps_caller_evidence_workflow(self) -> None:
        import frostline_client_main as client

        argv = ['--json', 'tap', '1', '2', '--expect-visible', 'Settings']
        self.assertEqual(client.code_mode_command(argv)[-len(argv) - 1:], [client.ENTRY, *argv])
