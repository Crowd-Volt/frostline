"""#897 second review (root, 11-19): the folders a caller names are read as the service account and may hold links; a read
never falls back to another member's run; a run the caller cannot read answers as one that does not
exist; and every read route is tested for the owner, another member, an account that does not resolve, and (where it differs) an admin. Real CLI as a member over a state tree (see test_read_route_matrix).
Run: python3 -m unittest canon/stack/tools/tests/test_read_route_roles.py"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_read_route_matrix import ROLES, SECRET, Base, run_cli  # noqa: E402

OTHER = {'T_OTHER_UID_USER': 'flbob'}   # the test runner stands in for every account but flbob: files it makes are not flbob's




class DeviceVerbRoles(Base):
    """the live-device reads, at dispatch: the grant decides before any device is asked"""
    VERBS = {'screenshot': ['screenshot', '-'], 'look': ['look'], 'ui-tree': ['ui-tree'], 'ocr': ['ocr'], 'find': ['find', 'x'],
             'wait-for': ['wait-for', 'x', '--timeout', '1'], 'wait-stable': ['wait-stable', '--timeout', '1'],
             'stats': ['stats'], 'expect': ['expect', '--visible', 'x', '--timeout', '1'], 'snapshot': ['snapshot', '--timeout', '1'], 'status': ['status'],
             'evidence': ['_evidence', '000001-x.png']}

    def test_every_verb_by_role(self):
        for verb, argv in self.VERBS.items():
            for role in ROLES[:-1]:   # the service account is covered by the route matrix
                with self.subTest(verb=verb, role=role):
                    actor, allowed = self.role(role)
                    rc, res, text = run_cli(['--device', 'flalice'] + argv, self.state, actor)
                    if allowed:
                        self.assertNotEqual(res.get('error'), 'permission', text[-300:])
                    else:
                        self.assertEqual(res.get('error'), 'permission', text[-300:])
                        self.assertNotIn('com.example.private', text)
                        self.assertNotIn(SECRET, text)


class RecordTakeRoles(Base):
    def test_status_and_stop_on_a_take_that_names_alices_session(self):
        """a member's take is theirs: `record --status/--stop DIR` needs a take of the caller's own (the client's stage marker), so every
        member role, the owner of the session too, is refused a folder it did not record into; only the service account reads any"""
        s = self.sessions['flalice']
        for verb in ('--status', '--stop'):
            for role in ('unshared', 'missing', 'service'):
                with self.subTest(verb=verb, role=role):
                    actor, _ = self.role(role)
                    allowed = role == 'service'
                    take = self.state / ('t-%s-%s' % (verb.strip('-'), role))
                    take.mkdir()
                    (take / 'session.json').write_text(json.dumps({'session': s['id'], 'run': s['run'], 'frames': s['frames']}))
                    (take / 'live.json').write_text(json.dumps({'state': 'recording', 'frames_written': 3}))
                    rc, res, text = run_cli(['--device', 'flalice', 'record', str(take), verb], self.state, actor)
                    if allowed:
                        self.assertNotEqual(res.get('error'), 'permission', text[-300:])
                    else:
                        self.assertEqual(res.get('error'), 'permission', text[-300:])
                        self.assertNotIn('frames_written', text)


if __name__ == '__main__':
    unittest.main()


class RootActingForAMember(Base):
    """a gap the second read named: root acting for a member (sudo). look's gate is the Go core's (observe_gate_test.go)."""

    def test_root_acting_for_a_member_is_that_member_and_root_alone_is_the_service(self):
        from unittest import mock

        import frostline_users as U
        with mock.patch.object(U.pwd, 'getpwuid', return_value=mock.Mock(pw_name='root')), mock.patch.object(U.pwd, 'getpwnam', return_value=mock.Mock()):
            self.assertEqual(U.read_actor({'SUDO_USER': 'flalice'}, 0), ('flalice', False))
            self.assertEqual(U.read_actor({}, 0), ('root', True))
            self.assertEqual(U.read_actor({'SUDO_USER': 'root'}, 0), ('root', True))
            self.assertEqual(U.read_actor({'SUDO_USER': 'bad name; rm'}, 0), (None, False))
        with mock.patch.object(U.pwd, 'getpwuid', return_value=mock.Mock(pw_name='flalice')):
            self.assertEqual(U.read_actor({'SUDO_USER': 'flbob'}, 1000), ('flalice', False), 'SUDO_USER means nothing unless root or the service account is the process')
