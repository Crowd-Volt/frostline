import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import frostline_users as USERS
import session_store_fake as SSF  # noqa: E402
from _scratch import scratch_dir
from owner_store_fake import owner_store


class DeviceReadGrants(unittest.TestCase):
    def setUp(self):
        self.state = Path(scratch_dir(self.addCleanup))
        self.owners = self.enterContext(owner_store())
        self.session = {'id': 'session-a', 'run': str(self.state / 'runs' / 'run-a'), 'state': 'ready'}
        self.owners.claim(self.session['run'], 'alice')
        self.device = self.state / 'devices' / 'alice'
        self.owners.claim(self.device, 'alice')
        self.device.mkdir(parents=True)
        SSF.put(self.device, self.session)
        for name, value in {
            'multi_user': lambda: True,
            'in_group': lambda user, group: user in ('alice', 'bob'),
        }.items():
            patcher = mock.patch.object(USERS, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pw = mock.patch.object(USERS.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=123))
        self.pw = pw.start()
        self.addCleanup(pw.stop)

    def can_read(self, actor, *, service=False, session=None):
        with mock.patch.object(USERS, 'read_actor', return_value=(actor, service)):
            return USERS.read_denial(self.state, 'alice', session or self.session) is None

    def test_owner_service_and_missing_identity(self):
        self.assertTrue(self.can_read('alice'))
        self.assertTrue(self.can_read('frostline', service=True))
        self.assertFalse(self.can_read(None))

    def test_a_failing_owner_store_is_an_error_never_an_unowned_device(self) -> None:
        self.owners.fail = True
        with self.assertRaises(USERS.OwnerStoreError):
            self.can_read('bob', session=None)

    def test_another_member_cannot_read_a_private_device(self):
        self.assertFalse(self.can_read('bob'))
        self.assertFalse(self.can_read('carol'))

    def test_sudo_identity_must_resolve(self):
        with mock.patch.object(USERS.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='frostline')):
            self.assertEqual(USERS.read_actor({}, euid=100), ('frostline', True))
            self.assertEqual(USERS.read_actor({'SUDO_USER': 'bob'}, euid=100), ('bob', False))
            self.pw.side_effect = KeyError
            self.assertEqual(USERS.read_actor({'SUDO_USER': 'bogus'}, euid=100), (None, False))
