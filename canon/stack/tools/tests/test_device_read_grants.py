import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from _scratch import scratch_dir
import frostline_users as USERS
import frostline_view as VIEW


class DeviceReadGrants(unittest.TestCase):
    def setUp(self):
        self.state = Path(scratch_dir(self.addCleanup))
        self.session = {'id': 'session-a', 'run': str(self.state / 'run-a'), 'state': 'ready'}
        USERS.claim(self.session['run'], 'alice')
        self.device = self.state / 'devices' / 'alice'
        USERS.claim(self.device, 'alice')
        (self.device / 'session.json').write_text(json.dumps(self.session))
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

    def can_read(self, actor, *, service=False, session=None, visitor=None):
        with mock.patch.object(USERS, 'read_actor', return_value=(actor, service)):
            return USERS.read_denial(self.state, 'alice', session or self.session, visitor=visitor) is None

    def named_share(self):
        with mock.patch.object(USERS, 'caller', return_value='alice'), mock.patch.object(
                USERS, 'read_actor', return_value=('alice', False)):
            session = VIEW.share_session(self.state, 'alice')
            key, grant = VIEW.visitor_add(self.state, 'alice', 60, session=session, member='bob')
        self.assertIsNone(key)
        return grant

    def test_owner_service_and_missing_identity(self):
        self.assertTrue(self.can_read('alice'))
        self.assertTrue(self.can_read('frostline', service=True))
        self.assertFalse(self.can_read(None))

    def test_named_share_and_revocation(self):
        self.assertFalse(self.can_read('bob'))
        grant = self.named_share()
        self.assertTrue(self.can_read('bob'))
        self.assertFalse(self.can_read('carol'))
        self.assertFalse(self.can_read('bob', session=dict(self.session, id='new-session')))
        self.pw.return_value = SimpleNamespace(pw_uid=124)
        self.assertFalse(self.can_read('bob'))
        self.pw.return_value = SimpleNamespace(pw_uid=123)
        with mock.patch.object(USERS, 'caller', return_value='alice'):
            VIEW.visitor_revoke(self.state, grant['id'])
        self.assertFalse(self.can_read('bob'))

    def test_only_session_owner_can_share(self):
        with mock.patch.object(USERS, 'read_actor', return_value=('bob', False)):
            with self.assertRaisesRegex(ValueError, 'only the device owner'):
                VIEW.share_session(self.state, 'alice')

    def test_visitor_is_bound_to_the_owner_and_session(self):
        visitor = {'device': 'alice', 'session': self.session['id']}
        self.assertTrue(self.can_read('alice', visitor=visitor))
        self.assertFalse(self.can_read('bob', visitor=visitor))
        self.assertFalse(self.can_read(None, visitor=visitor))
        self.assertFalse(self.can_read('alice', visitor=visitor, session=dict(self.session, id='new-session')))

    def test_sudo_identity_must_resolve(self):
        with mock.patch.object(USERS.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='frostline')):
            self.assertEqual(USERS.read_actor({}, euid=100), ('frostline', True))
            self.assertEqual(USERS.read_actor({'SUDO_USER': 'bob'}, euid=100), ('bob', False))
            self.pw.side_effect = KeyError
            self.assertEqual(USERS.read_actor({'SUDO_USER': 'bogus'}, euid=100), (None, False))
