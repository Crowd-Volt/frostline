"""tooling lane (TOOLING-GAP-AUDIT row 1): `frostline run show|list` and `frostline logs --run/--service`, readable by the
caller without sudo, with secrets scrubbed; DOGFOOD-1 #15: logs --native hides the runtime's own lines.
Run: python3 -m unittest canon/stack/tools/tests/test_runs.py"""
from _scratch import scratch_dir
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-runs-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_mcp as M   # noqa: E402
import frostline_report as FR   # noqa: E402
import frostline_runs as FRU   # noqa: E402
from _names import STATE_RUN_DIR

SECRET = 'Fl-' + 'abcdefABCDEF' + '0123456789'   # joined at run time


class Box(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.runs = root / 'runs'
        self.app_run = root / STATE_RUN_DIR / 'r' / '20261117T224125Z-825a'
        self.app_run.mkdir(parents=True)
        self.frames = root / 'dn-1' / 'p' / 'frames'
        self.frames.mkdir(parents=True)
        t0 = time.time() - 100
        for i, name in enumerate(('agent-old', 'prewarm-20261117-x', 'agent-new')):
            d = self.runs / name
            (d / 'run').mkdir(parents=True)
            (d / 'agent-calls.jsonl').write_text(
                json.dumps({'t': t0, 'argv': ['up', 'Hello', '--minutes', '10'], 'result': {'ok': True, 'up_s': 7.0}}) + '\n' +
                json.dumps({'t': t0 + 9, 'argv': ['type', 'my password text'], 'result': {'ok': True}}) + '\n' +
                json.dumps({'t': t0 + 10, 'argv': ['tap-label', 'Nope'], 'result': {'ok': False, 'error': 'not-found'}}) + '\n')
            (d / 'run-sh.log').write_text('prefix=/x\nwrapper-exit=0\n')
            os.utime(d, (t0 + i, t0 + i))
        self.new = self.runs / 'agent-new'
        self.session = {'id': 'agent-new', 'state': 'ended', 'reason': 'app bound reached', 'run': str(self.new), 'app_seconds': 600,
                        't_up': t0, 'ready_at': t0 + 7.0, 'ended': t0 + 60, 'runsh_exit': 0, 'leftover': [], 'reaped': [],
                        'app_run': str(self.app_run), 'frames': str(self.frames), 'ready_by': 'ui-ready',
                        'boot': {'first_ui': 5.5, 'home_ready': 6.7}, 'time_scale': {'n': 8},
                        'app': {'display': 'helloswiftui', 'source': '/var/lib/frostline/apps/Hello.app', 'bundle_id': 'dev.flb.hello'},
                        'secrets': {'names': ['PW'], 'file': '/secret/path.json'}}
        (self.app_run / 'result.json').write_text(json.dumps({
            'dyld_cache': {'state': 'not-admitted', 'reason': 'ValueError("protected directory unavailable")'},
            'view_cache': {'state': 'reused'}, 'screen_scale': {'app': 3, 'display_px': [1206, 2622]},
            'cpu_list': {'cpus': '1,2,3'}, 'child_env_passthrough': ['FROSTLINE_CHILD_ENV_X']}))
        (self.app_run / 'stderr.log').write_text(
            'darling: boot\nlinux-display bootstrap-x\nfrostline-tick n=1\nIndium: Vulkan device llvmpipe (LLVM 17, 128 bits)\n'
            'Hello[1]: app line one\nfrostline-text-cmd n=3 verb=type status=ok responder=UITextField after=hunter2secret queued_ms=4\n'
            'Hello[1]: token=%s done\nHello[1]: app line two\n' % SECRET)
        fl = self.new / 'frames-logs'
        fl.mkdir()
        (fl / 'notifyd.stderr').write_text('notifyd: start\nnotifyd: knote_copyout failed filter=-8\n')
        (fl / 'tccd.stderr').write_text('tccd: password=%s\n' % 'supersecretvalue')

    def tearDown(self):
        self.tmp.cleanup()


class Resolve(Box):
    def test_list_newest_first_without_internal(self):
        rows = FRU.list_runs(self.runs)
        self.assertEqual([r['run'] for r in rows], ['agent-new', 'agent-old'])
        self.assertEqual(len(FRU.list_runs(self.runs, internal=True)), 3)
        self.assertEqual([r['run'] for r in FRU.list_runs(self.runs, owner='bob', read_owner=lambda d: 'bob' if d.name == 'agent-old' else 'al')],
                         ['agent-old'])

    def test_last_and_named(self):
        self.assertEqual(FRU.resolve('last', self.runs, self.session)[0], self.new)
        self.assertEqual(FRU.resolve(None, self.runs, None)[0], self.new)   # newest non-internal record
        self.assertEqual(FRU.resolve('agent-old', self.runs)[0], self.runs / 'agent-old')
        self.assertIsNone(FRU.resolve('nope', self.runs)[0])
        self.assertIsNone(FRU.resolve('../' + STATE_RUN_DIR, self.runs)[0])
        self.assertIsNone(FRU.resolve(str(self.app_run), self.runs)[0])   # a path outside RUNS is never read

    def test_session_mirror_keeps_no_secret_path(self):
        FRU.mirror_session(self.session)
        s, src = FRU.session_of(self.new)
        self.assertEqual((src, s['id']), ('run record', 'agent-new'))
        self.assertEqual(s['secrets'], {'names': ['PW']})
        self.assertNotIn('/secret/path.json', (self.new / 'session.json').read_text())
        FRU.mirror_session({'run': '/nonexistent/x'})   # never raises

    def test_live_session_file_beats_the_mirror(self):
        FRU.mirror_session(dict(self.session, state='booting'))
        live = Path(self.tmp.name) / 'session.json'
        live.write_text(json.dumps(self.session))
        self.assertEqual(FRU.session_of(self.new, [live])[0]['state'], 'ended')
        self.assertEqual(FRU.session_of(self.new, [])[0]['state'], 'booting')

    def test_every_session_write_is_mirrored(self):   # MEASURED on lab-clean1: the supervisor writes through _write_session
        src = (HERE / 'frostline.py').read_text()
        body = src[src.index('def _write_session(s):'):src.index('def write_session(s, fields=None):')]
        self.assertIn('_mirror_session(s)', body)


class Scrub(unittest.TestCase):
    """canon's audit of #695: the two places run show printed text as written"""

    def setUp(self):
        import frostline_report as FR
        self.scrub = lambda b: FR.scrub_bytes(b, ('hunter2-value',), redact_ip_email=False)

    def test_app_arg_values_are_never_shown(self):
        argv = ['up', 'Hello', '--app-arg', '-password', '--app-arg', 'pw-typed-by-caller', '--app-arg=--token=abc', '--minutes', '10',
                '--secret-arg', 'LOGIN.PASSWORD', '--secret-env', 'API_KEY=LOGIN.KEY', '--secrets', '/home/u/secrets.json']
        got = FRU.safe_argv(argv, self.scrub)
        self.assertEqual(got, ['up', 'Hello', '--app-arg', '<hidden>', '--app-arg', '<hidden>', '--app-arg=<hidden>', '--minutes', '10',
                               '--secret-arg', 'LOGIN.PASSWORD', '--secret-env', 'API_KEY=<redacted>', '--secrets', '/home/u/secrets.json'])   # the scrubber also hides what follows a key-like name
        self.assertEqual(FRU.safe_argv(argv)[3], '<hidden>')   # also with no scrubber at hand
        self.assertNotIn('pw-typed', json.dumps(got))

    def test_app_arg_tokens_of_the_variant_are_hidden(self):   # canon's audit: `arg.<hex>` is the typed value in hex
        hexed = 'pw-typed-by-caller-123'.encode().hex()
        self.assertEqual(FRU.safe_variant('screenscale.1+arg.%s+uisdark' % hexed), 'screenscale.1+arg.<hidden>+uisdark')
        self.assertIsNone(FRU.safe_variant(''))

    def test_other_words_go_through_the_scrubber(self):
        got = FRU.safe_argv(['up', 'Hello', '--initial-url', 'app://open?x=hunter2-value', '--variant', 'zc'], self.scrub)
        self.assertEqual(got[:2] + got[4:], ['up', 'Hello', '--variant', 'zc'])
        self.assertNotIn('hunter2-value', got[3])
        self.assertIsNone(FRU.safe_argv(None))
        boom = lambda b: (_ for _ in ()).throw(RuntimeError('x'))
        self.assertEqual(FRU.safe_argv(['up', 'Hello'], boom), ['<hidden>', '<hidden>'])   # unreadable is hidden, not printed

    def test_renderer_line_and_cache_reason_are_scrubbed(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'stderr.log').write_bytes(b'boot\nindium: Vulkan device llvmpipe (LLVM 19) for hunter2-value\nmore\n')
            line = FRU._renderer(d, self.scrub)
            self.assertIn('llvmpipe', line)
            self.assertNotIn('hunter2-value', line)
            self.assertIn('hunter2-value', FRU._renderer(d))   # the stand-in shows the scrubber did it
        self.assertNotIn('hunter2-value', FRU._text('cache refused: hunter2-value', self.scrub))

    def test_run_show_passes_the_scrubber(self):
        src = (HERE / 'frostline.py').read_text()
        body = src[src.index('def cmd_run(a):'):src.index('def _logs_of_run(a):')]
        self.assertIn('scrub=lambda b: FR.scrub_bytes(b, secrets, redact_ip_email=False)', body)


class ScrubOnABox(Box):
    def test_end_cause_is_scrubbed(self):   # a failed launch's reason quotes the launcher's last lines
        s = dict(self.session, state='failed', reason='run.sh exited before the launch prefix: run-sh.log: export API_KEY=%s | exit 3' % SECRET)
        o = FRU.show(self.new, s, 'named', {}, 'installed', '/x/frostline', scrub=lambda b: FR.scrub_bytes(b, (), redact_ip_email=False))
        self.assertIn('run.sh exited before the launch prefix', o['end']['cause'])
        self.assertNotIn(SECRET, json.dumps(o))

    def test_live_native_log_is_scrubbed_and_grep_sees_scrubbed_text(self):
        p = F.parser()
        s = dict(self.session, state='ready')
        with mock.patch.object(F, 'live_session', lambda need_ready=False: s):
            o = F.cmd_logs(p.parse_args(['logs', '--native', '--all', '--tail', '50']))
            text = json.dumps(o)
            self.assertEqual(o['count'], 8)
            self.assertNotIn(SECRET, text)
            self.assertNotIn('hunter2secret', text)
            self.assertIn('Hello[1]: token=<redacted> done', o['lines'])
            self.assertEqual(F.cmd_logs(p.parse_args(['logs', '--native', '--tail', '50', '--grep', 'abcdefABCDEF']))['count'], 0)
            self.assertEqual(F.cmd_logs(p.parse_args(['logs', '--native', '--tail', '50', '--grep', 'hunter2']))['count'], 0)
            o = F.cmd_logs(p.parse_args(['logs', '--native', '--cursor', '0', '--all']))   # the cursor read too
            self.assertNotIn(SECRET, json.dumps(o))
            self.assertEqual(o['count'], 8)


class AuditOf695(Box):
    """canon's secret-scrub audit of #695 (inbox/tooling/FROM-main-695-audit.md): F1 the cut, F2 PEM blocks, F3 two shapes"""

    def scrub(self, b):
        return FR.scrub_bytes(b, ('known-value-0123456789abcdefghijklmnopqrstu',), redact_ip_email=False)

    def log(self, text, **kw):
        p = self.app_run / 'audit.log'
        p.write_text(text)
        return FRU.read_log(p, scrub=self.scrub, **kw)

    def test_f1_a_secret_across_the_line_cut_does_not_print_its_first_part(self):
        for secret in ('known-value-0123456789abcdefghijklmnopqrstu', 'ghp_' + 'A1b2C3d4E5' * 4, 'sk-' + 'q9w8e7r6t5' * 4,
                       'Bearer ' + 'Zx9Yw8Vu7T' * 4):
            o = self.log('x' * (FRU.LINE_MAX - 20) + ' ' + secret + ' tail\n')
            self.assertEqual(o['count'], 1)
            self.assertLessEqual(len(o['lines'][0]), FRU.LINE_MAX)
            for n in (8, 12, 16):
                self.assertNotIn(secret.split(' ')[-1][:n], o['lines'][0], secret[:6])
        long = 'cache refused ' + 'y' * (FRU.LINE_MAX - 30) + ' ghp_' + 'A1b2C3d4E5' * 4
        self.assertNotIn('ghp_A1b2', FRU._text(long, self.scrub))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'stderr.log').write_text('Vulkan device llvmpipe ' + 'z' * (FRU.LINE_MAX - 40) + ' ghp_' + 'A1b2C3d4E5' * 4 + '\n')
            # the renderer line is shown short; scrubbed before any cut
            self.assertNotIn('ghp_', FRU._renderer(d, lambda b: self.scrub(b).replace(b'z' * 1900, b'')))

    PEM = ['-----BEGIN RSA PRIV' + 'ATE KEY-----', 'MIIEowIBAAKCAQEAv1dFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFake',
           'Qm9keUxpbmVUd29PZlRoZUtleUJvZHlMaW5lVHdvT2ZUaGVLZXlCb2R5TGluZVR3bw==', '-----END RSA PRIV' + 'ATE KEY-----']

    def test_f2_a_pem_private_key_block_is_one_redacted_line(self):
        o = self.log('\n'.join(['App: before'] + self.PEM + ['App: after']) + '\n')
        self.assertEqual(o['lines'], ['App: before', '<redacted>', 'App: after'])
        self.assertEqual(o['count'], 3)

    def test_f2_the_body_lines_do_not_count_for_tail_and_cannot_be_grepped(self):
        text = '\n'.join(['App: one', 'App: two'] + self.PEM + ['App: three']) + '\n'
        self.assertEqual(self.log(text, tail=3)['lines'], ['App: two', '<redacted>', 'App: three'])
        for rx in ('MIIE', 'Qm9keU', 'PRIVATE KEY'):
            self.assertEqual(self.log(text, grep=rx)['count'], 0, rx)

    def test_f2_an_end_without_its_begin_hides_the_body_before_it(self):
        o = self.log('\n'.join(self.PEM[1:] + ['App: after']) + '\n')
        self.assertEqual(o['lines'], ['<redacted>', 'App: after'])

    def test_f2_a_begin_without_its_end_hides_the_body_after_it(self):   # the key is still being written
        o = self.log('\n'.join(['App: before'] + self.PEM[:3]) + '\n')
        self.assertEqual(o['lines'], ['App: before', '<redacted>'])
        self.assertEqual(self.log('\n'.join(['App: before'] + self.PEM[:3]) + '\n', grep='MIIE|Qm9k')['count'], 0)

    def test_f2_the_live_log_collapses_the_block_too(self):
        (self.app_run / 'stderr.log').write_text('\n'.join(['App: before'] + self.PEM + ['App: after']) + '\n')
        with mock.patch.object(F, 'live_session', lambda need_ready=False: dict(self.session, state='ready')):
            o = F.cmd_logs(F.parser().parse_args(['logs', '--native', '--all', '--tail', '50']))
        self.assertEqual(o['lines'], ['App: before', '<redacted>', 'App: after'])

    def test_f3_cookie_values_and_url_passwords(self):
        o = self.log('GET / Cookie: session=abcdef0123456789; theme=dark\nSet-Cookie: sid=ZZtopSecretSid99; Path=/\n'
                     'fetch https://user:pa55w0r' + 'dvalue@host.example/x ok\nopen http://host.example:8080/a@b ok\n')
        text = '\n'.join(o['lines'])
        for gone in ('abcdef0123456789', 'ZZtopSecretSid99', 'pa55w0r' + 'dvalue'):
            self.assertNotIn(gone, text)
        self.assertIn('@host.example/x ok', text)
        self.assertIn('http://host.example:8080/a@b ok', text)   # a port is not a password
        got = FRU.safe_argv(['up', 'Hello', '--js-location', 'http://u:pw12345@h:1'], self.scrub)
        self.assertNotIn('pw12345', ' '.join(got))


class Show(Box):
    def test_show(self):
        o = FRU.show(self.new, self.session, 'named', {'release': 'canon 4.37.3', 'kit_content': 'ec9b'}, 'installed', '/x/frostline.py')
        self.assertEqual((o['run'], o['state'], o['route'], o['kit']['release']), ('agent-new', 'ended', 'installed', 'canon 4.37.3'))
        self.assertEqual(o['app'], {'name': 'Hello', 'display': 'helloswiftui', 'bundle_id': 'dev.flb.hello', 'version': None})
        self.assertEqual(o['launch']['argv'], ['up', 'Hello', '--minutes', '10'])
        self.assertEqual((o['launch']['minutes'], o['launch']['time_scale']), (10.0, 8))
        self.assertEqual(o['times']['up_s'], 7.0)
        self.assertEqual(o['end']['cause'], 'app bound reached')
        self.assertEqual(o['runtime']['shared_cache']['state'], 'not-admitted')
        self.assertEqual(o['runtime']['screen_scale'], {'app': 3, 'display_px': [1206, 2622]})
        self.assertIn('llvmpipe', o['runtime']['renderer'])
        self.assertEqual((o['calls']['count'], o['calls']['failed']), (3, 1))
        self.assertEqual(o['calls']['last'][-1], {'t': o['calls']['last'][-1]['t'], 'verb': 'tap-label', 'ok': False, 'error': 'not-found'})
        self.assertNotIn('my password text', json.dumps(o))   # call arguments' text is never echoed
        self.assertEqual(o['logs']['services'], ['notifyd', 'tccd'])
        self.assertIn('native', o['logs'])
        json.dumps(o)

    def test_show_without_a_session_says_so(self):
        o = FRU.show(self.runs / 'agent-old', None, 'named', {}, 'installed', '/x')
        self.assertEqual(o['state'], 'unknown')
        self.assertIn('no session record', o['note'])
        self.assertEqual(o['launch']['argv'][0], 'up')

    def test_orphaned(self):
        s = dict(self.session, state='ready', reason=None)
        o = FRU.show(self.new, s, 'named', {}, 'lab', '/x', alive=False)
        self.assertEqual(o['state'], 'orphaned')
        self.assertIn('supervisor is gone', o['end']['cause'])


class Logs(Box):
    def logs(self, source='native', **k):
        return FRU.logs(self.new, self.session, source, k.get('service'), k.get('tail'), k.get('grep'), k.get('secrets', ()), FR.scrub_bytes)

    def test_native_is_scrubbed(self):
        o = self.logs()
        text = '\n'.join(o['lines'])
        self.assertEqual(o['count'], 8)
        self.assertNotIn(SECRET, text)
        self.assertNotIn('hunter2secret', text)   # the text typed into a field never leaves
        self.assertIn('after=<redacted>', text)
        self.assertIn('app line two', text)

    def test_grep_runs_on_scrubbed_text(self):
        self.assertEqual(self.logs(grep='hunter2')['count'], 0)
        self.assertEqual(self.logs(grep='app line')['count'], 2)
        self.assertEqual(self.logs(tail=1)['lines'], ['Hello[1]: app line two'])
        self.assertEqual(self.logs(secrets=('app line one',))['lines'][4], 'Hello[1]: <redacted>')

    def test_service(self):
        self.assertEqual(self.logs(service='list')['services'], ['notifyd', 'tccd'])
        o = self.logs(service='notifyd', grep='knote_copyout')
        self.assertEqual((o['count'], o['service']), (1, 'notifyd'))
        self.assertNotIn('supersecretvalue', '\n'.join(self.logs(service='tccd')['lines']))
        with self.assertRaises(LookupError) as c:
            self.logs(service='nosuchd')
        self.assertEqual(c.exception.args[2]['services'], ['notifyd', 'tccd'])
        with self.assertRaises(LookupError):
            self.logs(service='../../etc/passwd')

    def test_live_device_service_file_wins(self):
        (self.frames / 'notifyd.stderr').write_text('live line\n')
        s = dict(self.session, state='ready')
        o = FRU.logs(self.new, s, 'native', 'notifyd', None, None, (), FR.scrub_bytes)
        self.assertEqual(o['lines'], ['live line'])

    def test_missing_source_names_what_exists(self):
        with self.assertRaises(LookupError) as c:
            FRU.logs(self.runs / 'agent-old', None, 'native', None, None, None, (), FR.scrub_bytes)
        self.assertIn('no session record', c.exception.args[0])
        self.assertIn('--launcher', c.exception.args[1])
        self.assertEqual(FRU.logs(self.runs / 'agent-old', None, 'launcher', None, None, None, (), FR.scrub_bytes)['count'], 2)


class Cli(Box):
    def test_cmd_run_and_logs_through_the_cli(self):
        p = F.parser()
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'read_session_raw', lambda: self.session), \
                mock.patch.object(F, 'AGENT_ROOT', Path(self.tmp.name) / 'agent'), mock.patch.object(F, 'live_sessions', lambda: []), \
                mock.patch.object(F, 'supervisor_alive', lambda s: False), mock.patch.object(F, 'MULTI', False):
            FRU.mirror_session(self.session)
            o = F.cmd_run(p.parse_args(['run', 'show']))
            self.assertEqual((o['run'], o['end']['cause']), ('agent-new', 'app bound reached'))
            self.assertEqual(F.cmd_run(p.parse_args(['run', 'list']))['count'], 2)
            with self.assertRaises(F.Fail) as c:
                F.cmd_run(p.parse_args(['run', 'show', 'nope']))
            self.assertEqual(c.exception.kind, 'not-found')
            o = F.cmd_logs(p.parse_args(['logs', '--run', 'last', '--native']))
            self.assertEqual(o['runtime_lines_hidden'], 4)   # DOGFOOD-1 #15
            self.assertEqual(o['lines'][0], 'Indium: Vulkan device llvmpipe (LLVM 17, 128 bits)')
            self.assertEqual(F.cmd_logs(p.parse_args(['logs', '--run', 'last', '--native', '--all']))['count'], 8)
            o = F.cmd_logs(p.parse_args(['logs', '--run', 'last', '--native', '--tail', '2']))   # the filter runs before --tail
            self.assertEqual(o['lines'], ['Hello[1]: token=<redacted> done', 'Hello[1]: app line two'])
            self.assertEqual(F.cmd_logs(p.parse_args(['logs', '--run', 'last', '--native', '--grep', 'frostline-tick']))['count'], 1)
            self.assertEqual(F.cmd_logs(p.parse_args(['logs', '--service', 'list']))['services'], ['notifyd', 'tccd'])
            with self.assertRaises(F.Fail):
                F.cmd_logs(p.parse_args(['logs', '--run', 'last', '--js']))

    def test_member_sees_only_own_runs(self):
        p = F.parser()
        owner = lambda d: 'bob' if Path(d).name == 'agent-old' else 'al'   # noqa: E731
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'read_session_raw', lambda: self.session), \
                mock.patch.object(F, 'AGENT_ROOT', Path(self.tmp.name) / 'agent'), mock.patch.object(F, 'MULTI', True), \
                mock.patch.object(F, 'GATED', False), mock.patch.object(F, 'CALLER', 'bob'), \
                mock.patch.object(F.USERS, 'is_admin', lambda u: False), mock.patch.object(F.USERS, 'read_owner', owner), \
                mock.patch.object(F.USERS, 'multi_user', lambda: True), mock.patch.object(F.USERS, 'read_actor', lambda: ('bob', False)):
            self.assertEqual([r['run'] for r in F.cmd_run(p.parse_args(['run', 'list']))['runs']], ['agent-old'])
            with self.assertRaises(F.Fail) as c:
                F.cmd_run(p.parse_args(['run', 'show', 'agent-new']))
            self.assertEqual(c.exception.kind, 'not-found')   # not "permission": a guessed name confirms nothing
            with self.assertRaises(F.Fail):
                F.cmd_logs(p.parse_args(['logs', '--run', 'agent-new', '--native']))

    def test_mcp_tools(self):
        names = {n for n, _, _ in M.TOOLS}
        self.assertTrue({'run_show', 'run_list', 'logs'} <= names)
        self.assertEqual(M.argv_for('run_show', {}), ['run', 'show'])
        self.assertEqual(M.argv_for('run_show', {'run': 'agent-x'}), ['run', 'show', 'agent-x'])
        self.assertEqual(M.argv_for('run_list', {'limit': 5}), ['run', 'list', '--limit=5'])
        self.assertEqual(M.argv_for('logs', {'source': 'native', 'run': 'last', 'tail': 40}), ['logs', '--native', '--tail=40', '--run=last'])
        self.assertEqual(M.argv_for('logs', {'source': 'service', 'service': 'notifyd'}), ['logs', '--service=notifyd'])
        self.assertEqual(M.argv_for('logs', {}), ['logs', '--js'])

class GrepWholeFile(unittest.TestCase):
    """wishlist (lab 5 r15): `logs --run last --grep tsprobe --tail 40000` on a 9.5 MB log answered truncated with 51 matches"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name, 'stderr.log')
        with open(self.path, 'w') as f:
            for i in range(120000):   # about 10 MB: more than the 8 MiB a plain --tail reads back
                f.write('tsprobe hit %06d\n' % i if i % 1000 == 0 else 'filler line %06d %s\n' % (i, 'x' * 60))

    def tearDown(self):
        self.tmp.cleanup()

    def test_grep_reads_the_whole_file_and_counts(self):
        o = FRU.read_log(self.path, tail=40000, grep='tsprobe')
        self.assertEqual((o['count'], o['matches'], o['not_shown'], o['truncated'], o['order']), (120, 120, 0, False, 'last'))
        self.assertEqual(o['lines'][0], 'tsprobe hit 000000')

    def test_tail_says_how_many_matches_it_does_not_show(self):
        o = FRU.read_log(self.path, tail=5, grep='tsprobe')
        self.assertEqual((o['count'], o['matches'], o['not_shown']), (5, 120, 115))
        self.assertEqual(o['lines'][-1], 'tsprobe hit 119000')
        self.assertIn('--tail 120 shows them all', o['next'])

    def test_head_gives_the_first_ones(self):
        o = FRU.read_log(self.path, head=3, grep='tsprobe')
        self.assertEqual((o['lines'], o['matches'], o['not_shown'], o['order']),
                         (['tsprobe hit 000000', 'tsprobe hit 001000', 'tsprobe hit 002000'], 120, 117, 'first'))
        plain = FRU.read_log(self.path, head=2)
        self.assertEqual(plain['lines'][0], 'tsprobe hit 000000')
        self.assertNotIn('matches', plain)

    def test_a_basic_regex_bar_is_named(self):
        o = FRU.read_log(self.path, grep='tsprobe\\|nothing')
        self.assertEqual(o['count'], 0)
        self.assertIn('write a|b', o['note'])
        self.assertEqual(FRU.read_log(self.path, grep='tsprobe|nothing', tail=1)['matches'], 120)

    def test_head_hides_a_key_block_like_tail(self):
        p = Path(self.tmp.name, 'k.log')
        p.write_text('a\n-----BEGIN PRIV' + 'ATE KEY-----\nQUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=\n-----END PRIV' + 'ATE KEY-----\nb KEYWORD\n')
        self.assertEqual(FRU.read_log(p, head=10, grep='KEY|QUJD')['lines'], ['b KEYWORD'])
        self.assertNotIn('QUJD', ' '.join(FRU.read_log(p, head=10)['lines']))


if __name__ == '__main__':
    unittest.main()
