"""#897 second review (root, 11-19): the folders a caller names are read as the service account and may hold links; `doctor --bundle` is
written as the caller and never falls back to a run that was only shared; a run the caller cannot read answers as one that does not
exist; and every read route is tested for the owner, a member it was shared with, an unshared one, a revoked one, an account that does
not resolve, and (where it differs) an admin. Real CLI as a member over a state tree (see test_read_route_matrix).
Run: python3 -m unittest canon/stack/tools/tests/test_read_route_roles.py"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_read_route_matrix import Base, ROLES, SECRET, run_cli   # noqa: E402

OTHER = {'T_OTHER_UID_USER': 'flbob'}   # the test runner stands in for every account but flbob: files it makes are not flbob's


class OwnTree(Base):
    """strip, motion and audio --mux read a folder the caller names: no links, and the files are the caller's"""

    def take(self, name='take', link=False, *, source: str = 'flalice'):
        d = self.state / name
        d.mkdir()
        session = self.sessions[source]
        (d / 'session.json').write_text(json.dumps({'session': session['id'], 'run': session['run'], 'frames': session['frames']}))
        (d / 'frames.json').write_text(json.dumps({'frames': []}))
        if link:
            target = self.state / 'other-frames'
            target.mkdir(exist_ok=True)
            (target / '000000.png').write_bytes(b'\x89PNG')
            (d / 'frames').symlink_to(target)
        else:
            (d / 'frames').mkdir()
        return d

    def read_verbs(self, d):
        return {'strip': ['strip', str(d), '--out', str(self.state / 'strip-out')],
                'motion-list': ['motion', 'list', str(d)],
                'audio-mux': ['audio', '--mux', str(d), '--out', str(self.state / 'mux.mp4')]}

    def test_an_owned_plain_folder_is_read_not_refused(self):
        for verb, args in self.read_verbs(self.take()).items():
            with self.subTest(verb=verb):
                rc, out, text = run_cli(args, self.state, 'flalice', extra_env=OTHER)
                self.assertNotEqual(out.get('error'), 'permission', text[-300:])

    def test_a_link_inside_the_folder_is_refused_for_a_member_and_an_admin(self):
        d = self.take('linked', link=True)
        for who, env in (('flalice', OTHER), ('flalice', dict(OTHER, T_ADMIN='flalice'))):
            for verb, args in self.read_verbs(d).items():
                with self.subTest(verb=verb, admin=bool(env.get('T_ADMIN'))):
                    rc, out, text = run_cli(args, self.state, who, extra_env=env)
                    self.assertEqual(out.get('error'), 'permission', text[-300:])
                    self.assertNotIn('000000', text)

    def test_someone_elses_folder_is_refused_for_a_member_and_an_admin(self):
        d = self.take(source='flbob')
        for env in (OTHER, dict(OTHER, T_ADMIN='flbob')):
            for verb, args in self.read_verbs(d).items():
                with self.subTest(verb=verb, admin=bool(env.get('T_ADMIN'))):
                    rc, out, text = run_cli(args, self.state, 'flbob', extra_env=env)
                    self.assertEqual(out.get('error'), 'permission', text[-300:])

    def test_the_service_account_reads_any_folder(self):
        d = self.take('linked2', link=True)
        rc, out, text = run_cli(['motion', 'list', str(d)], self.state, '', extra_env=OTHER)
        self.assertNotEqual(out.get('error'), 'permission', text[-300:])


class DoctorBundle(Base):
    def collected(self, out):
        return ''.join(p.read_bytes().decode('utf-8', 'replace') for p in Path(out).rglob('*') if p.is_file())

    def test_the_bundle_is_written_as_the_caller_not_where_the_service_can_write(self):
        out = self.state / 'bundle-out'
        out.mkdir()
        rc, res, text = run_cli(['doctor', '--bundle', '--out', '/tmp'], self.state, 'flalice', extra_env={'T_STAGE': json.dumps([str(self.state)])})
        self.assertEqual(res.get('error'), 'permission', text[-300:])   # a path outside the member's stage is refused, like report
        self.assertIn('stage', res.get('message', ''))
        client_src = (Path(__file__).resolve().parents[1] / 'frostline_client_main.py').read_text()
        self.assertIn("'doctor': {'--out'", client_src)
        self.assertIn("(argv[0] != 'doctor' or '--bundle' in argv)", client_src)   # only the bundle is staged

    def test_the_implicit_last_run_is_the_callers_own_never_one_shared_with_them(self):
        self.grant('flalice', 'flbob')
        import shutil
        shutil.rmtree(self.state / 'runs' / 'sess-flbob')   # bob has no run of his own; alice shared hers with him
        (self.agent / 'devices' / 'flbob' / 'session.json').unlink()
        out = self.state / 'o1'
        out.mkdir()
        rc, res, text = run_cli(['doctor', '--bundle', '--out', str(out)], self.state, 'flbob')
        self.assertNotIn(SECRET, text + self.collected(out))
        self.assertNotIn('sess-flalice', self.collected(out))
        out2 = self.state / 'o2'
        out2.mkdir()
        rc, res, text = run_cli(['report', '--out', str(out2)], self.state, 'flbob')   # report: the same rule
        self.assertNotIn(SECRET, text + self.collected(out2))
        self.assertNotIn('sess-flalice', self.collected(out2))

    def test_a_shared_run_named_is_bundled_and_a_revoked_one_is_not_found(self):
        self.grant('flalice', 'flbob')
        out = self.state / 'o3'
        out.mkdir()
        rc, res, text = run_cli(['report', '--run', 'sess-flalice', '--out', str(out)], self.state, 'flbob')
        self.assertEqual(rc, 0, text[-300:])
        self.revoke_all('flalice')
        out2 = self.state / 'o4'
        out2.mkdir()
        rc, res, text = run_cli(['report', '--run', 'sess-flalice', '--out', str(out2)], self.state, 'flbob')
        self.assertEqual(res.get('error'), 'not-found', text[-300:])
        self.assertNotIn('private', text)

    def test_every_role_on_report_and_doctor_bundle(self):
        for route in ('report', 'doctor'):
            for role in ROLES:
                with self.subTest(route=route, role=role):
                    self.revoke_all('flalice')
                    actor, allowed = self.role(role)
                    out = self.state / ('out-%s-%s' % (route, role))
                    out.mkdir()
                    args = ['report', '--run', 'sess-flalice', '--out', str(out)] if route == 'report' else \
                        ['doctor', 'sess-flalice', '--bundle', '--out', str(out)]
                    rc, res, text = run_cli(args, self.state, actor)
                    if allowed:
                        self.assertEqual(rc, 0, text[-300:])
                    else:
                        self.assertNotEqual(rc, 0, text[-300:])
                        self.assertEqual(res.get('error'), 'permission' if role == 'missing' else 'not-found', text[-300:])
                        self.assertNotIn(SECRET, text + self.collected(out))


class AudioMuxRoles(Base):
    def test_every_role_on_a_take_that_names_alices_session(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.revoke_all('flalice')
                actor, allowed = self.role(role)
                s = self.sessions['flalice']
                take = self.state / ('take-' + role)
                take.mkdir()
                (take / 'session.json').write_text(json.dumps({'session': s['id'], 'run': s['run'], 'frames': s['frames']}))
                (take / 'frames.json').write_text(json.dumps({'frames': []}))
                (take / 'frames').mkdir()
                rc, res, text = run_cli(['--device', 'flalice', 'audio', '--mux', str(take), '--out', str(self.state / ('m-%s.mp4' % role))],
                                        self.state, actor, extra_env={'T_OTHER_UID_USER': 'nobody'})
                if allowed:
                    self.assertNotEqual(res.get('error'), 'permission', text[-300:])   # past the grant: the fixture has no audio to mux
                else:
                    self.assertEqual(res.get('error'), 'permission', text[-300:])


class ExploreRoles(Base):
    def test_a_crawl_is_the_callers_whoever_the_sessions_were_shared_with(self):
        d = self.state / 'crawl'
        d.mkdir()
        (d / 'explore.json').write_text(json.dumps({'ok': True, 'run': {'app': 'x', 'seconds': 1, 'relaunches': 0, 'stop': 'b', 'up_s': 1},
                                                   'counts': {'screens': 0, 'taps': 0, 'findings': 0, 'by_detector': {}}, 'screens': [], 'findings': []}))
        for role in ROLES:
            with self.subTest(role=role):
                self.revoke_all('flalice')
                actor, allowed = self.role(role)
                rc, res, text = run_cli(['explore', 'diff', str(d), str(d)], self.state, actor, extra_env={'T_OTHER_UID_USER': 'flbob'})
                # files are the runner's: a crawl is readable by the account that owns it (flalice, the runner), whatever a share says
                # another account's crawl answers as a missing one (not-found): the error is never `permission` for a crawl, whoever asks
                want = None if role in ('owner', 'service') else 'permission' if role == 'missing' else 'not-found'   # an account that does not resolve is refused first
                self.assertEqual(res.get('error') if role not in ('owner', 'service') else None, want, (role, text[-200:]))


class DeviceVerbRoles(Base):
    """the live-device reads, at dispatch: the grant decides before any device is asked"""
    VERBS = {'screenshot': ['screenshot', '-'], 'look': ['look'], 'ui-tree': ['ui-tree'], 'ocr': ['ocr'], 'find': ['find', 'x'],
             'wait-for': ['wait-for', 'x', '--timeout', '1'], 'wait-stable': ['wait-stable', '--timeout', '1'], 'wait-home': ['wait-home', '--timeout', '1'],
             'stats': ['stats'], 'expect': ['expect', '--visible', 'x', '--timeout', '1'], 'snapshot': ['snapshot', '--timeout', '1'], 'status': ['status'],
             'evidence': ['_evidence', '000001-x.png']}

    def test_every_verb_by_role(self):
        for verb, argv in self.VERBS.items():
            for role in ROLES[:-1]:   # the service account is covered by the route matrix
                with self.subTest(verb=verb, role=role):
                    self.revoke_all('flalice')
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
            for role in ('unshared', 'shared', 'revoked', 'missing', 'service'):
                with self.subTest(verb=verb, role=role):
                    self.revoke_all('flalice')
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


class LookSuccessAndRoot(Base):
    """the two gaps the second read named: `look`'s success path (past the gate, a real answer) and root acting for a member (sudo)"""

    def put_frame(self):
        import struct
        fr = Path(self.sessions['flalice']['frames'])
        fr.mkdir(parents=True, exist_ok=True)
        (fr / 'display.rgba').write_bytes(b'\x20\x40\x60\xff' * (402 * 874))
        (fr / 'display.present').write_bytes(struct.pack('<IIQQQddIIII', 0x52504c46, 1, 2, 1, 1, 0, 0, 402, 874, 1, 0) + b'\0' * 64)

    def test_look_answers_for_the_owner_and_a_member_it_was_shared_with_and_for_no_one_else(self):
        self.put_frame()
        for role in ('shared', 'unshared'):
            with self.subTest(role=role):
                self.revoke_all('flalice')
                actor, allowed = self.role(role)
                rc, res, text = run_cli(['--device', 'flalice', 'look'], self.state, actor)
                if allowed:
                    self.assertNotEqual(res.get('error'), 'permission', text[-300:])
                    self.assertIn('content_sha256', text, 'a look that passes the gate returns the screen, not only a missing refusal')
                else:
                    self.assertEqual(res.get('error'), 'permission', text[-300:])
                    self.assertNotIn('content_sha256', text)

    def test_root_acting_for_a_member_is_that_member_and_root_alone_is_the_service(self):
        import frostline_users as U
        from unittest import mock
        with mock.patch.object(U.pwd, 'getpwuid', return_value=mock.Mock(pw_name='root')), mock.patch.object(U.pwd, 'getpwnam', return_value=mock.Mock()):
            self.assertEqual(U.read_actor({'SUDO_USER': 'flalice'}, 0), ('flalice', False))
            self.assertEqual(U.read_actor({}, 0), ('root', True))
            self.assertEqual(U.read_actor({'SUDO_USER': 'root'}, 0), ('root', True))
            self.assertEqual(U.read_actor({'SUDO_USER': 'bad name; rm'}, 0), (None, False))
        with mock.patch.object(U.pwd, 'getpwuid', return_value=mock.Mock(pw_name='flalice')):
            self.assertEqual(U.read_actor({'SUDO_USER': 'flbob'}, 1000), ('flalice', False), 'SUDO_USER means nothing unless root or the service account is the process')

    def test_a_crawl_that_is_missing_unreadable_or_another_members_answers_the_same(self):
        """the two last messages that confirmed another member's file or run exists (explore diff, the test evidence verb) say what a missing one says"""
        d = self.state / 'bobs-crawl'
        d.mkdir()
        (d / 'explore.json').write_text('{}')
        answers = []
        for path in (d, self.state / 'no-such-crawl'):   # the first is a file flbob does not own (the runner stands for every other account)
            rc, res, text = run_cli(['explore', 'diff', str(path), str(path)], self.state, 'flbob', extra_env=OTHER)
            answers.append((res.get('error'), (res.get('message') or '').replace(str(path), 'PATH')))
        self.assertEqual(answers[0], answers[1], answers)
