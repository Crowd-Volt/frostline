"""tooling lane (TOOLING-GAP-AUDIT row 1): `frostline run show|list` and `frostline logs --run/--service`, readable by the
caller without sudo, with secrets scrubbed; DOGFOOD-1 #15: logs --native hides the runtime's own lines.
Run: python3 -m unittest canon/stack/tools/tests/test_runs.py"""
import inspect
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import session_store_fake as SSF
from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-runs-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_runs as FRU  # noqa: E402
import frostline_scrub as FR  # noqa: E402
from _names import STATE_RUN_DIR

SECRET = 'Fl-' + 'abcdefABCDEF' + '0123456789'   # joined at run time


SSF.install()


def mirror(session: dict[str, Any]) -> None:
    """the run's own copy of the session record, as frostline-core keeps it in its store on every session write"""
    SSF.put_run(session['run'], session)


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

    def test_live_session_record_beats_the_run_record(self):
        mirror(dict(self.session, state='booting'))
        self.assertEqual(FRU.session_of(self.new, [self.session])[0]['state'], 'ended')
        self.assertEqual(FRU.session_of(self.new, [])[0]['state'], 'booting')
        self.assertEqual(FRU.session_of(self.new, [self.session])[1], 'session record')


class Scrub(unittest.TestCase):
    """canon's audit of #695: the two places run show printed text as written"""

    def setUp(self):
        import frostline_scrub as FR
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
        from frostline_commands.flows import run

        body = inspect.getsource(run)
        self.assertIn('scrub=lambda b: FR.scrub_bytes(b, secrets, redact_ip_email=False)', body)


class ScrubOnABox(Box):
    def test_end_cause_is_scrubbed(self):   # a failed launch's reason quotes the launcher's last lines
        s = dict(self.session, state='failed', reason='run.sh exited before the launch prefix: run-sh.log: export API_KEY=%s | exit 3' % SECRET)
        o = FRU.show(self.new, s, 'named', {}, 'installed', '/x/frostline', scrub=lambda b: FR.scrub_bytes(b, (), redact_ip_email=False))
        self.assertIn('run.sh exited before the launch prefix', o['end']['cause'])
        self.assertNotIn(SECRET, json.dumps(o))


class AuditOf695(Box):
    """canon's secret-scrub audit of #695: `run show` prints an argv with no URL password in it (the log reads moved to Go)"""

    def scrub(self, b):
        return FR.scrub_bytes(b, ('known-value-0123456789abcdefghijklmnopqrstu',), redact_ip_email=False)

    def test_a_url_password_in_the_argv_is_hidden(self):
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


class Cli(Box):
    def test_cmd_run_through_the_cli(self):
        p = F.parser()
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'read_session_raw', lambda: self.session), \
                mock.patch.object(F, 'AGENT_ROOT', Path(self.tmp.name) / 'agent'), mock.patch.object(F, 'live_sessions', lambda: []), \
                mock.patch.object(F, 'supervisor_alive', lambda s: False), mock.patch.object(F, 'MULTI', False):
            mirror(self.session)
            o = F.cmd_run(p.parse_args(['run', 'show']))
            self.assertEqual((o['run'], o['end']['cause']), ('agent-new', 'app bound reached'))
            self.assertEqual(F.cmd_run(p.parse_args(['run', 'list']))['count'], 2)
            with self.assertRaises(F.Fail) as c:
                F.cmd_run(p.parse_args(['run', 'show', 'nope']))
            self.assertEqual(c.exception.kind, 'not-found')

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


if __name__ == '__main__':
    unittest.main()
