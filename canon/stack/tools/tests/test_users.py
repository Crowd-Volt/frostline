"""lab 4 L4-0224/L4-0225: several people on one box (frostline_users.py) and the client's --device hand-over.
Identity comes from SUDO_USER only; a caller's default device is their own; another caller's device and apps are refused
for changes unless an admin passes --force; read-only commands work everywhere; the service user and root keep the
single-user behaviour. Run: python3 -m unittest canon/stack/tools/tests/test_users.py"""
import contextlib
import importlib.util
import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_users as U  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402

spec = importlib.util.spec_from_file_location('frostline_client_u', HERE / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FCL)

ME = pwd.getpwuid(os.geteuid()).pw_name


class Identity(unittest.TestCase):
    def test_sudo_user_names_the_caller(self):
        self.assertEqual(U.caller({'SUDO_USER': 'alice'}, euid=os.geteuid() if os.geteuid() else 12345), 'alice')

    def test_frostline_caller_is_never_identity(self):
        euid = os.geteuid() or 12345
        self.assertIsNone(U.caller({'FROSTLINE_CALLER': 'alice'}, euid=euid))
        self.assertEqual(U.caller({'FROSTLINE_CALLER': 'bob', 'SUDO_USER': 'alice'}, euid=euid), 'alice')

    def test_service_user_and_root_are_single_user(self):
        self.assertIsNone(U.caller({}, euid=os.geteuid() or 12345))
        self.assertIsNone(U.caller({'SUDO_USER': 'root'}, euid=os.geteuid() or 12345))
        self.assertIsNone(U.caller({'SUDO_USER': 'alice'}, euid=0))   # root itself
        if os.geteuid():
            self.assertIsNone(U.caller({'SUDO_USER': ME}, euid=os.geteuid()))   # the service user through sudo to itself

    def test_odd_sudo_user_is_ignored(self):
        self.assertIsNone(U.caller({'SUDO_USER': '../x'}, euid=os.geteuid() or 12345))

    def test_default_device_fits_device_names(self):
        self.assertEqual(U.default_device('alice'), 'alice')
        self.assertEqual(U.default_device('john.smith_2'), 'john-smith-2')
        self.assertEqual(U.default_device('averyveryverylongusername'), 'averyveryverylon')
        self.assertEqual(U.default_device('d1'), 'u-d1')        # never a numbered slot
        self.assertEqual(U.default_device('bgcache'), 'u-bgcache')
        self.assertEqual(U.default_device('default'), 'u-default')
        self.assertEqual(U.default_device('_svc'), 'svc')


class Devices(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup)) / 'devices'
        self.t.mkdir()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.owners = stack.enter_context(owner_store())
        self.p = mock.patch.object(U, 'is_admin', lambda u: u in (None, 'root', 'carol'))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def dev(self, name, owner=None):
        d = self.t / name
        d.mkdir(exist_ok=True)
        if owner:
            self.owners.claim(d, owner)
        return d

    def test_owner_and_read_only(self):
        d = self.dev('alice', 'alice')
        self.assertIsNone(U.device_check('down', 'alice', d, 'alice', True, False))
        self.assertIsNone(U.device_check('devices', 'alice', d, 'bob', True, False))
        for cmd in ('down', 'tap', 'type', 'relaunch', 'up', 'screenshot', 'logs', 'report', 'push-file'):
            r = U.device_check(cmd, 'alice', d, 'bob', True, False)
            self.assertIsNotNone(r, cmd)
            self.assertIn('belongs to alice', r[0])
        self.assertIsNotNone(U.device_check('data', 'alice', d, 'bob', False, False, sub='clear'))
        self.assertIsNone(U.device_check('data', 'alice', d, 'bob', False, False, sub='list'))

    def test_admin_needs_force(self):
        d = self.dev('alice', 'alice')
        r = U.device_check('relaunch', 'alice', d, 'carol', True, False)
        self.assertIn('--force', r[1])
        self.assertIn('down --all', U.device_check('down', 'alice', d, 'carol', True, False)[1])   # down takes no --force
        self.assertIsNone(U.device_check('down', 'alice', d, 'carol', True, True))
        self.assertIsNotNone(U.device_check('down', 'alice', d, 'bob', True, True))   # --force is for admins only

    def test_single_user_unchanged(self):
        d = self.dev('alice', 'alice')
        self.assertIsNone(U.device_check('down', 'alice', d, None, True, False))
        self.assertIsNone(U.device_check('down', None, None, None, True, False))

    def test_solo_and_runtime_devices_belong_to_admins(self):
        self.assertIsNotNone(U.device_check('up', None, None, 'bob', False, False))
        self.assertIsNotNone(U.device_check('down', 'bgcache', self.dev('bgcache'), 'bob', True, False))
        self.assertIsNotNone(U.device_check('status', None, None, 'bob', True, False))

    def test_unowned_free_device_is_claimable_but_legacy_live_is_not(self):
        d = self.dev('d5')
        self.assertIsNotNone(U.device_check('up', 'd5', d, 'bob', False, False))   # DOGFOOD-1 #3: members start their own names
        self.assertIsNone(U.device_check('up', 'd5', d, 'carol', False, False))   # an admin claims a free device
        self.assertIsNone(U.device_check('up', 'bob-2', self.dev('bob-2'), 'bob', False, False))
        self.assertIsNotNone(U.device_check('down', 'd5', d, 'bob', True, False))

    def test_slots_change_hands_when_free_named_devices_do_not(self):
        s = self.dev('d3', 'alice')
        self.assertIsNotNone(U.device_check('up', 'd3', s, 'bob', False, False))   # DOGFOOD-1 #3: not for members any more
        self.assertIsNone(U.device_check('up', 'd3', s, 'carol', False, False))     # an admin still takes a free slot
        self.assertIsNotNone(U.device_check('up', 'd3', s, 'carol', True, False))
        n = self.dev('alice', 'alice')
        self.assertIsNotNone(U.device_check('up', 'alice', n, 'bob', False, False))   # her named device keeps her data

    def test_internal_commands_are_not_exempt(self):   # L4-0228 (#438 review H1)
        self.assertIsNotNone(U.device_check('_cache-build', 'bgcache', self.dev('bgcache'), 'bob', True, False))

    def test_claim_is_recorded_in_the_core_store_not_a_file(self) -> None:
        d = self.dev('x')
        U.claim(d, 'alice')
        self.assertEqual(self.owners.rows, {('device', 'x'): 'alice'})
        self.assertEqual(U.read_owner(d), 'alice')
        self.assertFalse((d / 'owner.json').exists())
        (d / 'owner.json').write_text('{"owner": "bob"}')   # a planted file changes nothing
        self.assertEqual(U.read_owner(d), 'alice')
        self.owners.rows[('device', 'x')] = '../evil'
        self.assertIsNone(U.read_owner(d))

    def test_store_failure_is_an_error_never_no_owner(self) -> None:
        d = self.dev('y', 'alice')
        self.owners.fail = True
        with self.assertRaises(U.OwnerStoreError):
            U.read_owner(d)


class Apps(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup))
        (self.t / 'alice' / 'Foo.app').mkdir(parents=True)
        (self.t / 'Shared.app').mkdir()
        (self.t / 'Shared.added.json').write_text('{"by": "alice"}')
        (self.t / 'Old.app').mkdir()
        self.p = mock.patch.object(U, 'is_admin', lambda u: u in (None, 'root', 'carol'))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_owner(self):
        self.assertEqual(U.app_owner(self.t, self.t / 'alice' / 'Foo.app'), 'alice')
        self.assertEqual(U.app_owner(self.t, self.t / 'Shared.app'), 'alice')
        self.assertIsNone(U.app_owner(self.t, self.t / 'Old.app'))

    def test_check(self):
        self.assertIsNone(U.app_check(self.t, self.t / 'alice' / 'Foo.app', 'alice', False, 'remove'))
        r = U.app_check(self.t, self.t / 'alice' / 'Foo.app', 'bob', False, 'remove')
        self.assertIn('alice/Foo', r[0])
        self.assertIsNotNone(U.app_check(self.t, self.t / 'Old.app', 'bob', False, 'remove'))
        self.assertIsNone(U.app_check(self.t, self.t / 'Old.app', 'carol', True, 'remove'))
        self.assertIsNone(U.app_check(self.t, self.t / 'Old.app', None, False, 'remove'))

    def test_names(self):
        self.assertEqual(U.namespaced('Foo', 'alice', False), 'alice/Foo')
        self.assertEqual(U.namespaced('Foo', 'alice', True), 'Foo')
        self.assertEqual(U.namespaced('Foo', None, False), 'Foo')
        self.assertEqual(U.namespaced('bob/Foo', 'alice', False), 'bob/Foo')
        self.assertIsNone(U.app_name_error('Ice Cubes'))
        self.assertIsNone(U.app_name_error('alice/Ice Cubes'))
        for bad in ('../x', 'a/b/c', '.hidden', 'a/..', ''):
            self.assertIsNotNone(U.app_name_error(bad), bad)


class ClientDevice(unittest.TestCase):
    def test_take_device(self):
        self.assertEqual(FCL.take_device(['screenshot', '/tmp/x.png', '--device', 'd2']), (['screenshot', '/tmp/x.png'], 'd2'))
        self.assertEqual(FCL.take_device(['--device=d2', 'screenshot', '/tmp/x.png']), (['screenshot', '/tmp/x.png'], 'd2'))
        self.assertEqual(FCL.take_device(['exec', 'tool', '--device', 'x']), (['exec', 'tool', '--device', 'x'], None))
        self.assertEqual(FCL.take_device(['tap', '1', '2']), (['tap', '1', '2'], None))

    def test_dispatch_argv_carries_the_device(self):
        with mock.patch.object(FCL, 'DEVICE_ARG', 'd2'):
            a = FCL.dispatch_argv(['screenshot', '-'], False)
        self.assertEqual(a[-4:], ['--device', 'd2', 'screenshot', '-'])
        self.assertEqual(FCL.dispatch_argv(['screenshot', '-'], False, 'alice')[-4:], ['--device', 'alice', 'screenshot', '-'])
        with mock.patch.object(FCL, 'DEVICE_ARG', None):
            self.assertNotIn('--device', FCL.dispatch_argv(['status'], False))
    def test_unadmitted_command_keeps_legacy_sudo(self) -> None:
        with mock.patch.object(FCL, 'DEVICE_ARG', None), mock.patch.dict(os.environ, {}, clear=True):
            for args in (['status'], ['doctor'], ['stats'], ['setup', '--status']):
                self.assertEqual(FCL.dispatch_argv(args, False), [FCL.SUDO, '-n', '-u', FCL.SVC, '-H', FCL.BIN, *args])
            self.assertEqual(FCL.dispatch_argv(['status'], True), [FCL.SUDO, '-u', FCL.SVC, '-H', FCL.BIN, 'status'])



class ToolReservation(unittest.TestCase):
    def test_passwd_uid_reserves_tool_device(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td, mock.patch.object(U, 'members', return_value=['alice', 'bob']), mock.patch.object(U.pwd, 'getpwnam', side_effect=lambda n: SimpleNamespace(pw_uid={'alice':1101,'bob':1102}[n])), mock.patch.object(U, 'is_admin', side_effect=lambda n: n == 'admin'):
            d = Path(td) / 'flb-u1101'
            self.assertEqual(U.reserved_by('flb-u1101'), ['alice'])
            self.assertIsNone(U.device_check('up', 'flb-u1101', d, 'alice', False, False))
            for cmd in ('up', 'down', 'tap', 'exec', 'relaunch'):
                self.assertIsNotNone(U.device_check(cmd, 'flb-u1101', d, 'bob', False, False))
                self.assertIsNotNone(U.device_check(cmd, 'flb-u1101', d, 'admin', False, False))
                self.assertIsNone(U.device_check(cmd, 'flb-u1101', d, 'admin', False, True))
            U.claim(d, 'bob')
            self.assertIsNotNone(U.device_check('up', 'flb-u1101', d, 'bob', False, False))


if __name__ == '__main__':
    unittest.main()
