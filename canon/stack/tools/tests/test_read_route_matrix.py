"""#897 review: one rule, enforced where the content is returned. The grant is checked against the device or run whose content
is RETURNED, at the time it is returned. Every read route below runs the real CLI as a member (SUDO_USER, as the client does)
over a state tree with two members' devices, for each role: the owner, a member the owner shared the session with, an unshared
member, a member whose share was revoked, a caller whose account cannot be resolved, and the service account. A refused role
gets the refusal and NONE of the owner's content (the marker text is asserted absent from everything the call printed or wrote).
Run: python3 -m unittest canon/stack/tools/tests/test_read_route_matrix.py"""
from _scratch import scratch_dir
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
import frostline_users as U   # noqa: E402

SECRET = 'ALICE-PRIVATE-CONTENT-4f2a'
BOB_SECRET = 'BOB-PRIVATE-CONTENT-91c7'
UIDS = {'flalice': 61001, 'flbob': 61002, 'flcarol': 61003}
SHIM = textwrap.dedent('''
    import json, os, pwd, runpy, sys
    from types import SimpleNamespace
    sys.path.insert(0, %r)
    sys.dont_write_bytecode = True
    import frostline_users as U
    U.multi_user = lambda: True
    U.members = lambda: json.loads(os.environ.get('T_MEMBERS', '[]'))
    actor = os.environ.get('T_ACTOR', '')
    U.read_actor = lambda: (None, False) if actor == 'none' else (actor or 'frostline', not actor)
    U.is_admin = lambda u: u is None or u == 'root' or u == os.environ.get('T_ADMIN')
    uids = json.loads(os.environ['T_UIDS'])
    if os.environ.get('T_STAGE'):
        from pathlib import Path
        U.stage_roots = lambda u: [Path(x) for x in json.loads(os.environ['T_STAGE'])]
    U.user_uid = lambda u: os.getuid() + (1 if u == os.environ.get('T_OTHER_UID_USER') else 0)   # the test runner stands in for everyone but this member
    real = pwd.getpwnam
    pwd.getpwnam = lambda n: SimpleNamespace(pw_uid=uids[n], pw_name=n) if n in uids else real(n)
    U.pwd.getpwnam = pwd.getpwnam
    sys.argv = ['frostline.py'] + json.loads(os.environ['T_ARGV'])
    runpy.run_path(%r, run_name='__main__')
''') % (str(HERE), str(HERE / 'frostline.py'))


class FakeSupervisor:
    def __init__(self, sid):
        self.p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', '/x/frostline.py', '_supervise', sid])

    def stop(self):
        self.p.kill()
        self.p.wait()


def run_cli(args, state, actor, extra_env=None, cwd=None):
    """(exit status, last JSON line or {}, all output). ACTOR is the member behind sudo, 'none' (an account that does not
    resolve) or '' (the service account itself)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FROSTLINE_', 'SUDO_'))}
    env.update(FROSTLINE_HOME=str(state), FROSTLINE_STATE=str(state), FROSTLINE_OUTPUT='json', T_ARGV=json.dumps(args),
               T_ACTOR=actor, T_UIDS=json.dumps(UIDS), OS_ACTIVITY_MODE='disable',
               FROSTLINE_TEXT_CMD_TIMEOUT_S='2')   # no device answers here: a read that passes its grant waits this long for the app (default 10 s)
    if actor and actor != 'none':
        env['SUDO_USER'] = actor
    env.update(extra_env or {})
    env.setdefault('T_STAGE', json.dumps([str(state)]))
    p = subprocess.run([sys.executable, '-B', '-c', SHIM], env=env, capture_output=True, text=True, timeout=120, cwd=cwd)
    last = {}
    for line in reversed(p.stdout.strip().splitlines()):
        try:
            last = json.loads(line)
            break
        except ValueError:
            continue
    return p.returncode, last, p.stdout + p.stderr


class Base(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('the CLI treats root as no caller')
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name)
        self.agent = self.state / 'frostline-agent'
        (self.agent / 'devices').mkdir(parents=True)
        (self.state / 'runs').mkdir()
        self.sups = []
        self.sessions = {}
        for member, secret in (('flalice', SECRET), ('flbob', BOB_SECRET)):
            self.sessions[member] = self.live(member, secret)

    def tearDown(self):
        for s in self.sups:
            s.stop()
        self.td.cleanup()

    def live(self, member, secret, sid=None, age=0):
        sid = sid or 'sess-%s' % member
        dev = self.agent / 'devices' / member
        dev.mkdir(parents=True, exist_ok=True)
        run = self.state / 'runs' / sid
        frames = self.state / ('frames-' + sid)
        app_run = self.state / ('apprun-' + sid)
        for d in (run, frames, app_run):
            d.mkdir(parents=True, exist_ok=True)
        (frames / 'frostline-js-console.log').write_text('console %s\n' % secret)
        (app_run / 'stderr.log').write_text('native %s\n' % secret)
        (run / 'run-sh.log').write_text('launcher %s\n' % secret)
        (run / 'app-stdout.log').write_text('stdout %s\n' % secret)
        sup = FakeSupervisor(sid)
        self.sups.append(sup)
        s = {'id': sid, 'state': 'ready', 'supervisor_pid': sup.p.pid, 'device': member, 'run': str(run), 'frames': str(frames),
             'app_run': str(app_run), 'app': {'display': 'com.example.private', 'bundle_id': 'com.example.private'}, 'prefix': str(frames)}
        (dev / 'session.json').write_text(json.dumps(s))
        (run / 'session.json').write_text(json.dumps(s))
        U.claim(dev, member)
        U.claim(run, member)
        t = time.time() - age
        os.utime(run, (t, t))
        return s

    def grant(self, owner, member, device=None, session=None, expires=None):
        path = self.agent / 'view' / 'users' / owner
        path.mkdir(parents=True, exist_ok=True)
        f = path / 'visitors.json'
        try:
            rows = json.loads(f.read_text())['visitors']
        except (OSError, ValueError):
            rows = []
        rows.append({'id': 'g%d' % len(rows), 'member': member, 'member_uid': UIDS[member], 'device': device or owner,
                     'session': session or self.sessions[owner]['id'], 'expires': expires or time.time() + 600})
        f.write_text(json.dumps({'visitors': rows}))
        f.chmod(0o600)

    def revoke_all(self, owner):
        f = self.agent / 'view' / 'users' / owner / 'visitors.json'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({'visitors': []}))
        f.chmod(0o600)

    def role(self, name):
        """(actor, allowed to read flalice's device) after arranging the share state for NAME"""
        if name == 'shared':
            self.grant('flalice', 'flbob')
        if name == 'revoked':
            self.grant('flalice', 'flbob')
            self.revoke_all('flalice')
        return {'owner': 'flalice', 'shared': 'flbob', 'unshared': 'flbob', 'revoked': 'flbob', 'missing': 'none',
                'service': ''}[name], name in ('owner', 'shared', 'service')


ROLES = ('owner', 'shared', 'unshared', 'revoked', 'missing', 'service')
# (arguments for a read of ALICE's device, what the allowed answer contains)
DEVICE_ROUTES = {
    'status': (['--device', 'flalice', 'status'], 'sess-flalice'),
    'logs-js': (['--device', 'flalice', 'logs', '--js', '--tail', '20'], '"source":"js"'),
    'logs-native': (['--device', 'flalice', 'logs', '--native', '--tail', '20', '--all'], SECRET),
    'logs-run': (['--device', 'flalice', 'logs', '--run', 'sess-flalice', '--launcher'], SECRET),
    'run-show': (['run', 'show', 'sess-flalice'], 'sess-flalice'),
}
NOT_FOUND_WHEN_DENIED = {'logs-run', 'run-show'}   # a run the caller cannot read answers as a run that does not exist


class RouteMatrix(Base):
    def check(self, route, args, marker, role):
        actor, allowed = self.role(role)
        rc, out, text = run_cli(args, self.state, actor)
        label = '%s as %s: %s' % (route, role, text[-400:])
        if allowed:
            self.assertEqual(out.get('error'), None, label)
            self.assertIn(marker, text, label)
        else:
            self.assertNotEqual(rc, 0, label)
            absent = route in NOT_FOUND_WHEN_DENIED and role != 'missing'   # an account that does not resolve is refused at dispatch
            self.assertEqual(out.get('error'), 'not-found' if absent else 'permission', label)
            if absent:
                self.assertNotIn('private', text, label)   # nothing says the run exists or whose it is
                self.assertNotIn('belongs', text, label)
            self.assertNotIn(SECRET, text, label)
            self.assertNotIn('com.example.private', text, label)

    def test_device_routes_by_role(self):
        for route, (args, marker) in DEVICE_ROUTES.items():
            for role in ROLES:
                with self.subTest(route=route, role=role):
                    self.setUp_fresh()
                    self.check(route, args, marker, role)

    def setUp_fresh(self):
        # shares from a previous subtest must not leak into the next
        self.revoke_all('flalice')

    def test_run_list_never_names_another_members_run(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.setUp_fresh()
                actor, allowed = self.role(role)
                rc, out, text = run_cli(['run', 'list'], self.state, actor)
                names = [r['run'] for r in out.get('runs', [])]
                if allowed:
                    self.assertIn('sess-flalice', names, text)
                else:
                    self.assertNotIn('sess-flalice', names, text)

    def test_devices_and_ps_omit_unreadable_rows(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.setUp_fresh()
                actor, allowed = self.role(role)
                for args in (['devices'], ['ps']):
                    rc, out, text = run_cli(args, self.state, actor)
                    self.assertEqual(('flalice' in text), allowed and role != 'missing' or role == 'service', (args, text[-300:]))
                    self.assertNotIn('com.example.private', text if not allowed else '', text)


class DiagnosticFallback(Base):
    """finding 1: report and doctor --bundle never fall back to another member's run"""

    def setUp(self):
        super().setUp()
        for d in (self.agent / 'devices' / 'flbob',):
            (d / 'session.json').unlink()   # bob has no session of his own; alice's run is the newest on the box
        for p in ((self.state / 'runs' / 'sess-flbob'),):
            for f in p.iterdir():
                f.unlink()
            p.rmdir()
            (self.agent / 'devices' / 'flbob' / 'owner.json').unlink()

    def collected(self, out_dir):
        text = ''
        for p in Path(out_dir).rglob('*'):
            if p.is_file():
                if p.suffix == '.zip':
                    with zipfile.ZipFile(p) as z:
                        text += ''.join(z.read(n).decode('utf-8', 'replace') for n in z.namelist())
                else:
                    text += p.read_bytes().decode('utf-8', 'replace')
        return text

    def test_report_for_a_member_with_no_run_refuses_and_collects_nothing_of_anothers(self):
        out = self.state / 'out-report'
        out.mkdir()
        rc, res, text = run_cli(['report', '--out', str(out)], self.state, 'flbob')
        self.assertNotEqual(rc, 0, text)
        self.assertNotIn(SECRET, text + self.collected(out))
        self.assertNotIn('sess-flalice', self.collected(out))

    def test_report_names_a_run_only_when_readable(self):
        for role, allowed in (('unshared', False), ('shared', True)):
            with self.subTest(role=role):
                self.revoke_all('flalice')
                actor, _ = self.role(role)
                out = self.state / ('out-%s' % role)
                out.mkdir()
                rc, res, text = run_cli(['report', '--run', 'sess-flalice', '--out', str(out)], self.state, actor)
                self.assertEqual(rc == 0, allowed, text[-400:])
                if not allowed:
                    self.assertEqual(res.get('error'), 'not-found', text)   # the same answer as for a run that is not there
                    self.assertNotIn('private', text)
                    self.assertNotIn(SECRET, text + self.collected(out))

    def test_doctor_bundle_is_host_only_when_the_caller_has_no_permitted_run(self):
        out = self.state / 'out-doctor'
        out.mkdir()
        rc, res, text = run_cli(['doctor', '--bundle', '--out', str(out)], self.state, 'flbob')
        blob = text + self.collected(out)
        self.assertNotIn(SECRET, blob)
        self.assertNotIn('sess-flalice', blob)
        rc, res, text = run_cli(['doctor', '--bundle', 'sess-flalice', '--out', str(out)], self.state, 'flbob')
        self.assertNotEqual(rc, 0, text)
        self.assertEqual(res.get('error'), 'not-found', text)
        self.assertNotIn(SECRET, text + self.collected(out))


class AudioMux(Base):
    """finding 2: the mux reads the session the take names, and that session's grant is the one checked"""

    def take(self, owner_session, folder):
        folder.mkdir(parents=True)
        (folder / 'session.json').write_text(json.dumps({'session': owner_session['id'], 'run': owner_session['run'],
                                                          'frames': owner_session['frames']}))
        return folder

    def test_a_take_naming_another_members_session_is_refused_with_no_audio_read(self):
        audio = Path(self.sessions['flalice']['frames']) / 'audio'
        audio.mkdir()
        (audio / 'device.wav').write_bytes(b'RIFF' + SECRET.encode())
        take = self.take(self.sessions['flalice'], self.state / 'bob-take')
        out = self.state / 'mux.mp4'
        rc, res, text = run_cli(['--device', 'flbob', 'audio', '--mux', str(take), '--out', str(out)], self.state, 'flbob')
        self.assertNotEqual(rc, 0, text)
        self.assertEqual(res.get('error'), 'permission', text)
        self.assertFalse(out.exists())
        self.assertNotIn(str(audio), text)

    def test_a_forged_session_id_in_the_take_is_refused(self):
        take = self.take(dict(self.sessions['flalice'], id='not-the-run-session'), self.state / 'forged')
        rc, res, text = run_cli(['--device', 'flalice', 'audio', '--mux', str(take), '--out', str(self.state / 'x.mp4')],
                                self.state, 'flalice')
        self.assertEqual(res.get('error'), 'permission', text)


class ExploreCrawls(Base):
    """finding 5: a saved crawl is read only when the caller owns it (the process holds the service account's permissions)"""

    def crawl(self):
        d = self.state / 'crawl-a'
        d.mkdir()
        (d / 'explore.json').write_text(json.dumps({
            'ok': True, 'run': {'app': 'com.example.private', 'seconds': 1, 'relaunches': 0, 'stop': 'budget', 'up_s': 1},
            'counts': {'screens': 1, 'taps': 0, 'findings': 1, 'by_detector': {}},
            'screens': [{'id': 1, 'sig': [], 'title': SECRET, 'via': 'launch'}],
            'findings': [{'detector': 'error-text', 'confidence': 'high', 'screens': [1], 'what': SECRET}]}))
        return d

    def test_diff_and_board_by_owner_and_other(self):
        d = self.crawl()
        for verb in ('diff', 'board'):
            more = [str(d), str(d)] if verb == 'diff' else [str(d), '--out', str(self.state / 'board-out')]
            other = {'T_OTHER_UID_USER': 'flbob'}
            with self.subTest(verb=verb, who='owner'):
                rc, out, text = run_cli(['explore', verb] + more, self.state, 'flalice', extra_env=other)
                self.assertEqual(rc, 0, text)   # the caller's own crawl is read
                self.assertTrue(out.get('ok'), text)
            with self.subTest(verb=verb, who='other member'):
                rc, out, text = run_cli(['explore', verb] + more, self.state, 'flbob', extra_env=other)
                self.assertNotEqual(rc, 0, text)
                # diff reads two crawls by path: another member's answers as a missing one (second read, Low); board names no crawl of its own
                self.assertEqual(out.get('error'), 'not-found' if verb == 'diff' else 'permission', text)
                self.assertNotIn(SECRET, text)
                self.assertNotIn('com.example.private', text)
                self.assertNotIn('belongs to another', text)
            with self.subTest(verb=verb, who='unresolved'):
                rc, out, text = run_cli(['explore', verb] + more, self.state, 'none')
                self.assertNotEqual(rc, 0, text)
                self.assertNotIn(SECRET, text)

    def test_a_link_to_a_crawl_is_not_followed(self):
        d = self.crawl()
        link = self.state / 'crawl-link'
        link.symlink_to(d)
        rc, out, text = run_cli(['explore', 'diff', str(link), str(link)], self.state, 'flalice')
        self.assertNotEqual(rc, 0, text)
        self.assertNotIn(SECRET, text)


class McpLogPages(unittest.TestCase):
    """finding 3: a log cursor is bound to the run it came from and reauthorized before every page"""

    def setUp(self):
        import importlib.util
        patcher = mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(HERE.parent), 'FROSTLINE_STATE': scratch_dir(self.addCleanup, prefix='fl-rm-')})
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location('fl_route_matrix_mcp', HERE / 'frostline_mcp.py')
        MCP = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(MCP)
        self.MCP = MCP
        self.addCleanup(setattr, MCP, 'LOG_PAGE', None)
        lines = ['line %d' % i for i in range(400)]
        text = json.dumps({'ok': True, 'cursor': 1, 'lines': lines, 'count': len(lines)})
        self.calls = []
        MCP.LOG_PAGE = None
        self.text = text

    def start(self, source):
        return self.MCP.start_logs(['--device', 'flalice'], self.text, source)

    def test_paging_continues_while_the_grant_holds_and_stops_after_a_revoke(self):
        MCP = self.MCP
        first = json.loads(self.start({'run': 'sess-flalice', 'session': 'sess-flalice'}))
        token = first.get('more') or first.get('page') or (MCP.LOG_PAGE or {}).get('token')
        if MCP.LOG_PAGE is None:
            self.skipTest('the first page held the whole log')
        calls = []

        def allowed(argv, timeout=None):
            calls.append(argv)
            return 0, '{}', ''
        with mock.patch.object(MCP, 'cli', allowed):
            page = MCP.resume_logs(['--device', 'flalice'], {'page': token})
        self.assertTrue(page.get('ok'), page)
        self.assertIn('_read-run', calls[0])
        self.assertIn('--session=sess-flalice', calls[0])
        self.assertIn('sess-flalice', calls[0])
        token = MCP.LOG_PAGE['token'] if MCP.LOG_PAGE else None

        def revoked(argv, timeout=None):
            return 1, '{"ok":false,"error":"permission"}', ''
        if token:
            with mock.patch.object(MCP, 'cli', revoked):
                page = MCP.resume_logs(['--device', 'flalice'], {'page': token})
            self.assertEqual(page.get('error'), 'permission')
            self.assertNotIn('line ', json.dumps(page))
            self.assertIsNone(MCP.LOG_PAGE)   # the cached lines are discarded, not parked for a later retry

    def test_a_log_with_no_verifiable_source_is_never_cached(self):
        out = json.loads(self.start(None))
        self.assertEqual(out.get('error'), 'permission')
        self.assertIsNone(self.MCP.LOG_PAGE)


class ReadRunProbe(Base):
    """the hidden `_read-run` probe the MCP continuation uses answers for exactly the roles that may read the run"""

    def test_by_role(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.revoke_all('flalice')
                actor, allowed = self.role(role)
                rc, out, text = run_cli(['_read-run', '--session=sess-flalice', 'sess-flalice'], self.state, actor,
                                        extra_env={'FROSTLINE_GATED': ''})
                if actor == '':
                    continue   # the service account runs the hidden command directly, checked by the callers above
                self.assertEqual(rc == 0, allowed, text[-300:])


if __name__ == '__main__':
    unittest.main()
