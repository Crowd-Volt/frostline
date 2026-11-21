"""direction rules 2, 5 and 8 + the eval lane's asks: one list of error classes with a build test, the
call journal (FROSTLINE_JOURNAL, FROSTLINE_EVAL_RUN), `report --usage`, and `status` limits. Run: python3 -m unittest canon/stack/tools/tests/test_error_classes.py"""
from _scratch import scratch_dir
import glob
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-errclass-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_errors as ERR   # noqa: E402

# spellings that match the scan but are not result error classes
NOT_ERRORS = {'string', 'cli', 'base', 'sync'}


def source_classes():
    found, generic = {}, 0
    for f in sorted(glob.glob(str(HERE / '*.py'))):
        text = Path(f).read_text()
        for pattern in (r"Fail\(\s*'([a-z][a-z-]*)'", r"error='([a-z][a-z-]*)'", r"""['"]error['"]:\s*'([a-z][a-z-]*)'"""):
            for m in re.finditer(pattern, text):
                found.setdefault(m.group(1), set()).add(os.path.basename(f))
                if m.group(1) == 'error':
                    generic += 1
    return found, generic


class Classes(unittest.TestCase):
    def test_every_class_a_result_can_carry_is_on_the_list(self):
        found, _ = source_classes()
        unknown = {k: sorted(v) for k, v in found.items() if k not in ERR.ERROR_CLASSES and k not in NOT_ERRORS}
        self.assertEqual(unknown, {}, 'add the class to frostline_errors.ERROR_CLASSES (or give the result an existing one)')

    def test_there_is_no_generic_error(self):
        """direction rule 2: no result says only `error`. Give it a class from ERROR_CLASSES, the number or name that matters, and a next call"""
        found, generic = source_classes()
        self.assertEqual(ERR.GENERIC_ERROR_SITES, 0)
        self.assertNotIn('error', ERR.ERROR_CLASSES)
        self.assertEqual(generic, 0, 'a result with the generic class `error`: %s' % sorted(found.get('error', ())))

    def test_error_class_of_a_record(self):
        self.assertIsNone(ERR.error_class({'ok': True}))
        self.assertEqual(ERR.error_class({'ok': False, 'error': 'not-found'}), 'not-found')
        self.assertEqual(ERR.error_class({'ok': False, 'error': 'unknown tool x'}), 'unknown-tool')
        self.assertEqual(ERR.error_class({'ok': False, 'error': 'KeyError'}), 'other')


class Journal(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-journal-'))
        self.path = self.t / 'journal.jsonl'
        self.env = {ERR.JOURNAL_ENV: str(self.path), ERR.EVAL_RUN_ENV: 'run-7'}

    def test_a_line_has_the_fields_the_eval_lane_asked_for(self):
        e = ERR.journal_entry('tap_label', 'mcp', 100.0, 1795000000.25, 412.5, {'ok': False, 'error': 'not-found', 'next': {'tool': 'look'}, 'session': 's1', 'app_ms': 12.0},
                              result_bytes=321, images=1, device='d2', env=self.env)
        self.assertEqual({k: e[k] for k in ('verb', 'wall_ms', 'device_ms', 'result_bytes', 'images', 'error_class', 'next', 'caller', 'session', 'device', 'run')},
                         {'verb': 'tap_label', 'wall_ms': 412.5, 'device_ms': 12.0, 'result_bytes': 321, 'images': 1, 'error_class': 'not-found', 'next': True,
                          'caller': 'mcp', 'session': 's1', 'device': 'd2', 'run': 'run-7'})
        self.assertTrue(e['start_utc'].endswith('Z') and 'T' in e['start_utc'])
        self.assertAlmostEqual(e['end_mono'], 100.4125, delta=0.001)

    def test_off_without_a_path_and_never_fails_a_call(self):
        self.assertFalse(ERR.journal_write({'verb': 'x'}, env={}))
        self.assertFalse(ERR.journal_write({'verb': 'x'}, env={ERR.JOURNAL_ENV: 'relative.jsonl'}))
        self.assertFalse(ERR.journal_write({'verb': 'x'}, env={ERR.JOURNAL_ENV: '/nonexistent-dir/j.jsonl'}))
        self.assertTrue(ERR.journal_write({'verb': 'x'}, env=self.env))
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), '0o600')

    def test_usage_report_sums_per_verb_and_per_run(self):
        for verb, ok, run in (('look', True, 'a'), ('look', True, 'a'), ('tap', False, 'a'), ('look', True, 'b')):
            rec = {'ok': ok} if ok else {'ok': False, 'error': 'timeout'}
            ERR.journal_write(ERR.journal_entry(verb, 'mcp', 1.0, time.time(), 10.0, rec, result_bytes=100, env={ERR.EVAL_RUN_ENV: run}), env=self.env)
        r = ERR.usage_report(str(self.path), 'a')
        self.assertEqual((r['calls'], r['result_bytes'], r['errors'], r['no_next_on_error']), (3, 300, {'timeout': 1}, 1))
        self.assertEqual(r['verbs']['look']['calls'], 2)
        self.assertEqual(ERR.usage_report(str(self.path))['calls'], 4)
        self.assertEqual(ERR.usage_report(str(self.t / 'missing'))['error'], 'not-found')

    def test_the_mcp_server_writes_one_line_per_call(self):
        import frostline_mcp as M
        ok = {'content': [{'type': 'text', 'text': json.dumps({'ok': True, 'session': 's9', 'ms': 5.0})}, {'type': 'image', 'data': 'AAAA', 'mimeType': 'image/png'}]}
        bad = {'isError': True, 'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': 'timeout', 'next': {'tool': 'look'}})}]}
        with mock.patch.dict(os.environ, self.env), mock.patch.object(M, '_call_tool', side_effect=[ok, bad]), \
                mock.patch.object(M, 'finish_tool_result', side_effect=lambda n, a, r: r):
            M.call_tool('look', {'device': 'd2'})
            M.call_tool('wait_for', {})
        rows = [json.loads(l) for l in self.path.read_text().splitlines()]
        self.assertEqual([(r['verb'], r['caller'], r['error_class'], r['images'], r['run']) for r in rows],
                         [('look', 'mcp', None, 1, 'run-7'), ('wait_for', 'mcp', 'timeout', 0, 'run-7')])
        self.assertEqual((rows[0]['session'], rows[0]['device'], rows[1]['next']), ('s9', 'd2', True))


class MemberProxy(unittest.TestCase):
    """on the installed route the server runs as the service user (no FROSTLINE_JOURNAL in its environment): the member's own process writes the line"""

    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-journal-member-'))
        self.path = self.t / 'journal.jsonl'
        self.env = dict(os.environ, **{ERR.JOURNAL_ENV: str(self.path), ERR.EVAL_RUN_ENV: 'run-9'})

    def test_one_shot_writes_the_line(self):
        import frostline_mcp_member as MM
        server = [sys.executable, '-c', 'import sys,json\n'
                  'req = json.loads(sys.stdin.readline())\n'
                  'print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"isError":True,"content":[{"type":"text","text":json.dumps({"ok":False,"error":"not-found","next":{"tool":"look"}})}]}}))\n']
        out = __import__('io').BytesIO()
        rc = MM.one_shot(server, self.env, ['tap_label', '{"label":"x","device":"d2"}'], out)
        self.assertEqual(rc, 1)
        rows = [json.loads(l) for l in self.path.read_text().splitlines()]
        self.assertEqual([(r['verb'], r['caller'], r['error_class'], r['next'], r['device'], r['run']) for r in rows],
                         [('tap_label', 'mcp', 'not-found', True, 'd2', 'run-9')])

    def test_the_relay_writes_a_line_per_answered_call_and_none_for_other_messages(self):
        import frostline_mcp_member as MM
        log = MM.CallLog(self.env)
        log.start({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'look', 'arguments': {}}})
        log.start({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        log.finish({'jsonrpc': '2.0', 'id': 1, 'result': {'content': [{'type': 'text', 'text': json.dumps({'ok': True, 'session': 'S'})}]}})
        log.finish({'jsonrpc': '2.0', 'id': 2, 'result': {'tools': []}})
        log.finish({'jsonrpc': '2.0', 'id': 99, 'result': {}})
        rows = [json.loads(l) for l in self.path.read_text().splitlines()]
        self.assertEqual([(r['verb'], r['error_class'], r['session']) for r in rows], [('look', None, 'S')])

    def test_a_proxy_inside_a_proxy_writes_one_line(self):
        import frostline_mcp_member as MM
        self.assertFalse(MM.CallLog(dict(self.env, FROSTLINE_JOURNAL_VIA='member')).on)
        self.assertTrue(MM.CallLog(self.env).on)

    def test_off_without_a_journal(self):
        import frostline_mcp_member as MM
        log = MM.CallLog({})
        log.start({'id': 1, 'method': 'tools/call', 'params': {'name': 'look'}})
        log.finish({'id': 1, 'result': {}})
        self.assertFalse(self.path.exists())


class ReportUsageRuns(unittest.TestCase):
    """root's review of #957: `report --usage` sat in the wrong function and never ran (it built a bug bundle); and CLI calls outside MCP were not journaled on
    the installed route. The verb is run here, through the client as a member's command is."""

    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-usage-'))
        self.journal = self.t / 'mine.jsonl'
        for verb, run in (('look', 'a'), ('look', 'a'), ('tap', 'b')):
            ERR.journal_write(ERR.journal_entry(verb, 'mcp', 1.0, time.time(), 12.0, {'ok': verb == 'look'} if verb == 'look' else {'ok': False, 'error': 'timeout'},
                                                result_bytes=50, env={ERR.EVAL_RUN_ENV: run}), env={ERR.JOURNAL_ENV: str(self.journal)})
        self.env = dict(os.environ, FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=str(self.t), FROSTLINE_OUTPUT='json', FROSTLINE_NO_PYCACHE='1')
        for k in ('FROSTLINE_JOURNAL', 'FROSTLINE_JOURNAL_VIA', 'FROSTLINE_EVAL_RUN'):
            self.env.pop(k, None)

    def client(self, *argv, env=None):
        import subprocess
        p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline_client.py')] + list(argv), capture_output=True, text=True, env=env or self.env,
                           stdin=subprocess.DEVNULL, timeout=60)
        last = {}
        for line in reversed(p.stdout.strip().splitlines()):
            try:
                last = json.loads(line)
                break
            except ValueError:
                continue
        return p.returncode, last, p.stdout + p.stderr

    def test_the_verb_runs_through_the_client_and_sums_the_journal(self):
        rc, res, text = self.client('report', '--usage', '--journal', str(self.journal), '--run', 'a', '--json')
        self.assertEqual(rc, 0, text)
        self.assertEqual((res['calls'], res['verbs']['look']['calls'], res['run']), (2, 2, 'a'))
        self.assertNotIn('bundle', text)   # it did not build a bug bundle
        rc, res, text = self.client('report', '--usa', '--journal', str(self.journal), '--json')   # an abbreviation the parser would take
        self.assertEqual((rc, res.get('calls')), (0, 3), text)

    def test_no_journal_is_a_plain_usage_error_and_a_missing_one_is_not_found(self):
        rc, res, text = self.client('report', '--usage', '--json')
        self.assertEqual((rc, res.get('error')), (2, 'usage'), text)
        rc, res, text = self.client('report', '--usage', '--journal', str(self.t / 'nothing.jsonl'), '--json')
        self.assertEqual((rc, res.get('error')), (7, 'not-found'), text)

    def test_the_service_side_never_reads_a_path_a_member_names(self):
        import argparse
        import frostline as F
        with mock.patch.object(F.USERS, 'multi_user', return_value=True):
            with self.assertRaises(F.Fail) as e:
                F.cmd_report(argparse.Namespace(usage=True, journal=str(self.journal), tag=None, run=None, out=None))
        self.assertEqual(e.exception.kind, 'usage')
        self.assertIn('your own account', e.exception.message)
        self.assertNotIn(str(self.journal), json.dumps(e.exception.extra))

    def test_a_cli_call_outside_mcp_is_journaled_by_the_client_on_the_members_side(self):
        mine = self.t / 'cli.jsonl'
        env = dict(self.env, FROSTLINE_JOURNAL=str(mine), FROSTLINE_EVAL_RUN='run-cli')
        rc, _res, text = self.client('report', '--usage', '--journal', str(self.journal), '--json', env=env)
        self.assertEqual(rc, 0, text)
        rows = [json.loads(l) for l in mine.read_text().splitlines()]
        self.assertEqual([(r['verb'], r['caller'], r['exit'], r['error_class'], r['run']) for r in rows], [('report', 'cli', 0, None, 'run-cli')])
        # an MCP server's own CLI children do not write a second line
        mine2 = self.t / 'cli2.jsonl'
        rc, _res, _t = self.client('report', '--usage', '--journal', str(self.journal), '--json', env=dict(self.env, FROSTLINE_JOURNAL=str(mine2), FROSTLINE_JOURNAL_VIA='mcp'))
        self.assertFalse(mine2.exists())

    def test_delegated_status_and_apps_are_journaled_once_by_the_client(self):
        import runpy
        mine = self.t / 'delegated.jsonl'
        for verb, code in (('status', 0), ('apps', 0), ('list', 7)):
            with self.subTest(verb=verb), mock.patch.dict(os.environ, dict(self.env,
                    FROSTLINE_JOURNAL=str(mine), FROSTLINE_EVAL_RUN='delegated-check'), clear=True), \
                    mock.patch.object(sys, 'argv', ['frostline', '--json', verb]), \
                    mock.patch('frostline_guard.detach_stdin'), \
                    mock.patch('frostline_project.summary', return_value=None), \
                    mock.patch('subprocess.call', return_value=code) as service, \
                    mock.patch('subprocess.run', return_value=mock.Mock(returncode=code, stdout=b'{"ok": true}\n')) as service_run, \
                    mock.patch('os.execve', side_effect=AssertionError('client must stay to journal')):
                with self.assertRaises(SystemExit) as completed:
                    runpy.run_path(str(HERE / 'frostline_client_main.py'), run_name='__main__')
                self.assertEqual(completed.exception.code, code)
                # canon4.37.9.1 join: every `status` goes through run_with_project (#966: the default device line), which runs the service with subprocess.run
                called = service_run if verb == 'status' else service
                self.assertNotIn('FROSTLINE_JOURNAL', called.call_args.kwargs['env'])
        rows = [json.loads(line) for line in mine.read_text().splitlines()]
        self.assertEqual([(row['verb'], row['exit'], row['error_class']) for row in rows],
                         [('status', 0, None), ('apps', 0, None), ('apps', 7, 'not-found')])

    def test_project_status_keeps_its_recipes_and_one_caller_journal_row(self):
        import io
        import runpy
        import subprocess
        mine = self.t / 'project-status.jsonl'
        project = {'project': str(self.t), 'recipes': [], 'cut': False}
        answer = subprocess.CompletedProcess([], 0, stdout=b'{"ok":true}\n')
        with mock.patch.dict(os.environ, dict(self.env, FROSTLINE_JOURNAL=str(mine)), clear=True), \
                mock.patch.object(sys, 'argv', ['frostline', '--json', 'status']), \
                mock.patch('frostline_guard.detach_stdin'), mock.patch('frostline_project.summary', return_value=project), \
                mock.patch('subprocess.run', return_value=answer) as service, mock.patch('sys.stdout', new_callable=io.StringIO) as view:
            with self.assertRaises(SystemExit) as completed:
                runpy.run_path(str(HERE / 'frostline_client_main.py'), run_name='__main__')
            self.assertEqual(completed.exception.code, 0)
            self.assertEqual(json.loads(view.getvalue())['recipes'], [])
            env = service.call_args.kwargs['env']
            self.assertNotIn('FROSTLINE_JOURNAL', env)
            self.assertEqual(env['FROSTLINE_JOURNAL_VIA'], 'client')
        self.assertEqual([json.loads(line)['verb'] for line in mine.read_text().splitlines()], ['status'])

    def test_the_exit_code_is_the_class_of_a_cli_line(self):
        self.assertEqual((ERR.CLASS_BY_EXIT[7], ERR.CLASS_BY_EXIT[9], ERR.CLASS_BY_EXIT[125]), ('not-found', 'disk', 'publication'))
        for cls in ERR.CLASS_BY_EXIT.values():
            self.assertIn(cls, ERR.ERROR_CLASSES)


class JournalLinesAreBounded(unittest.TestCase):
    def test_a_huge_or_odd_name_and_device_cannot_make_a_huge_line(self):
        import frostline_mcp_member as MM
        t = Path(scratch_dir(self.addCleanup, prefix='fl-bounded-'))
        env = {ERR.JOURNAL_ENV: str(t / 'j.jsonl')}
        log = MM.CallLog(env)
        for name in ('x' * (10 << 20), {'a': 1}, 7, None, 'tap'):
            log.start({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': {'device': 'd' * (1 << 20)}}})
            log.finish({'jsonrpc': '2.0', 'id': 1, 'result': {'content': [{'type': 'text', 'text': '{"ok": true}'}]}})
        rows = [l for l in (t / 'j.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 5)
        self.assertLess(max(len(l) for l in rows), 600)
        self.assertEqual([json.loads(l)['verb'] for l in rows], ['unknown', 'unknown', 'unknown', 'unknown', 'tap'])
        self.assertTrue(all(len(json.loads(l)['device'] or '') <= 64 for l in rows))


class NestedCliCalls(unittest.TestCase):
    def test_a_cli_that_starts_a_cli_writes_one_line_for_the_call_the_caller_made(self):
        import subprocess
        t = Path(scratch_dir(self.addCleanup, prefix='fl-nested-'))
        env = dict(os.environ, FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=str(t), FROSTLINE_OUTPUT='json', FROSTLINE_JOURNAL=str(t / 'j.jsonl'))
        env.pop('FROSTLINE_JOURNAL_VIA', None)
        code = ("import os, sys, subprocess; sys.argv = ['frostline', 'version']; sys.path.insert(0, %r)\n"
                "import frostline as F\n"
                "assert F.JOURNAL_MINE and os.environ['FROSTLINE_JOURNAL_VIA'] == 'cli'\n"
                "child = subprocess.run([sys.executable, '-B', %r, 'version', '--json'], capture_output=True, env=dict(os.environ))\n"
                "F.emit({'ok': True, 'cmd': 'version'})\n") % (str(HERE), str(HERE / 'frostline.py'))
        p = subprocess.run([sys.executable, '-B', '-c', code], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        rows = (t / 'j.jsonl').read_text().splitlines()
        self.assertEqual(len(rows), 1, rows)


class TheGate(unittest.TestCase):
    """rule 2 as code: every error result passes frostline_errors.check_result; strict (the test suite) raises, production corrects"""

    def test_strict_raises_for_an_unlisted_class_and_for_text_that_says_nothing(self):
        self.assertTrue(ERR.strict(), 'the suite runs strict (tests/_scratch.py)')
        for record in ({'ok': False, 'error': 'error', 'message': 'something went wrong'}, {'ok': False, 'error': 'usage', 'message': ''},
                       {'ok': False, 'error': 'usage', 'message': "KeyError('still_region')"}, {'ok': False, 'error': 'not-a-class', 'message': 'a real sentence'},
                       {'ok': False, 'error': 'timeout', 'message': 'timeout'}, {'ok': False, 'error': ['timeout'], 'message': 'x y'}, {'ok': False, 'error': 'usage'}):
            with self.assertRaises(ERR.BadErrorResult, msg=record):
                ERR.check_result(record)

    def test_a_good_result_and_a_success_pass_untouched(self):
        good = {'ok': False, 'error': 'not-found', 'message': 'no test run nightly.test', 'next': 'frostline run list'}
        self.assertIs(ERR.check_result(good), good)
        ok = {'ok': True}
        self.assertIs(ERR.check_result(ok), ok)

    def test_production_corrects_instead_of_failing_the_call(self):
        with mock.patch.dict(os.environ, {ERR.STRICT_ENV: ''}):
            fixed = ERR.check_result({'ok': False, 'cmd': 'tap', 'error': 'weird-class', 'message': ''})
        self.assertEqual((fixed['error'], fixed['original_error']), ('internal', 'weird-class'))
        self.assertIn('without saying why', fixed['message'])
        self.assertTrue(fixed['next'])

    def test_emit_and_the_mcp_builder_pass_through_the_gate(self):
        import frostline as F
        import frostline_mcp as M
        with self.assertRaises(ERR.BadErrorResult):
            F.emit({'ok': False, 'cmd': 'x', 'error': 'error', 'message': 'bad'})
        with self.assertRaises(ERR.BadErrorResult):
            M.error_result('not-a-class', message='real text')
        self.assertIn('skipped', M.error_result('skipped')['content'][0]['text'])   # a listed class without a message gets its sentence

    def test_the_service_failed_text_carries_the_services_own_error(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('frostline_client_gate', HERE / 'frostline_client_main.py')
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        self.assertEqual(client.service_reason(b'{"ok":false,"error":"disk","message":"less than 6 GB free"}\n', 9), 'disk less than 6 GB free')
        self.assertEqual(client.service_reason(b'garbage', 4), 'exit status 4 with no message')


class Limits(unittest.TestCase):
    def test_status_says_what_a_take_may_cost_before_it_starts(self):
        import frostline as F
        lim = F.status_limits({'bound_end': time.time() + 600, 'state': 'ready', 'time_scale': {'n': 6}})
        self.assertEqual((lim['take']['max_host_s'], lim['take']['max_app_s'], lim['time_scale']), (600, 100.0, 6))
        self.assertEqual(lim['take']['frame_mb'], {'presented': 1.41, 'native_2x': 5.6, 'native_3x': 12.6})
        self.assertAlmostEqual(lim['time_left']['host_s'], 600, delta=2)
        self.assertAlmostEqual(lim['time_left']['app_s'], 100, delta=0.5)
        self.assertNotIn('time_left', F.status_limits({'state': 'ended'}))
        self.assertIn('limits', __import__('frostline_mcp').SHORT_KEYS)


class ListTools(unittest.TestCase):
    def test_count_bytes_and_a_stable_hash(self):
        import frostline_mcp as M
        r = M.list_tools_report()
        self.assertEqual((r['ok'], r['mode'], r['count']), (True, 'core', len(M.CORE_TOOLS)))
        self.assertEqual(r['bytes'], sum(r['tools'].values()))
        self.assertEqual(len(r['schema_sha256']), 64)
        self.assertEqual(M.list_tools_report()['schema_sha256'], r['schema_sha256'])
        out = __import__('subprocess').run([sys.executable, '-B', str(HERE / 'frostline_mcp.py'), '--list-tools'], capture_output=True, text=True,
                                          env=dict(os.environ), stdin=__import__('subprocess').DEVNULL)
        self.assertEqual(json.loads(out.stdout)['schema_sha256'], r['schema_sha256'])


class FormerlyGeneric(unittest.TestCase):
    """the sites that said only `error` now say what failed, with the number or name that matters, and what to run"""

    def test_a_device_that_does_not_answer_is_device_failed_with_its_status(self):
        import frostline as F
        with mock.patch.object(F, 'text_cmd', return_value={'status': 'timeout'}):
            with self.assertRaises(F.Fail) as e:
                F.get_tree({'id': 's'})
        self.assertEqual(e.exception.kind, 'device-failed')
        self.assertIn('timeout', e.exception.message)
        self.assertTrue(e.exception.extra.get('next'))

    def test_every_class_a_fail_can_name_has_an_exit_code_and_a_next(self):
        import frostline as F
        for kind in ('session', 'device-failed', 'tool-failed', 'internal', 'disk', 'not-found', 'unsupported', 'verify', 'permission', 'usage'):
            self.assertIn(kind, F.EXIT, kind)
            self.assertTrue(F.default_next(kind, 'x'), kind)
        self.assertEqual(len({F.EXIT[k] for k in ('device-failed', 'tool-failed', 'internal')}), 3)


if __name__ == '__main__':
    unittest.main()
