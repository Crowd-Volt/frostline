"""direction rules 2, 5 and 8 + the eval lane's asks: one list of error classes with a build test, the
call journal (FROSTLINE_JOURNAL, FROSTLINE_EVAL_RUN), `report --usage`, and `status` limits. Run: python3 -m unittest canon/stack/tools/tests/test_error_classes.py"""
import glob
import importlib
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-errclass-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_errors as ERR  # noqa: E402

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


class AbandonedRelaunch(unittest.TestCase):
    """4.38 chain check 5c: look answered `relaunch-abandoned` (the Go observation), a class nothing documented"""

    def test_look_and_screenshot_document_relaunch_abandoned(self) -> None:
        verbs = json.loads((HERE / 'verbs.json').read_text())['verbs']
        for verb in ('look', 'screenshot'):
            with self.subTest(verb=verb):
                self.assertIn('frostline relaunch', verbs[verb].get('errors', {}).get('relaunch-abandoned', ''))
                source = json.loads((HERE / 'verbs' / f'{verb}.json').read_text())
                self.assertEqual(source['manifest'].get('errors'), verbs[verb].get('errors'))

    def test_every_class_a_verb_documents_is_on_the_list(self) -> None:
        verbs = json.loads((HERE / 'verbs.json').read_text())['verbs']
        listed = {kind for entry in verbs.values() for kind in entry.get('errors', {})}
        self.assertEqual(listed - ERR.ERROR_CLASSES, set())

    def test_the_contract_suite_accepts_the_reply(self) -> None:
        sys.path.insert(0, str(HERE.parent.parent / 'valtools' / 'common'))
        self.addCleanup(sys.path.pop, 0)
        CS = importlib.import_module('contract_suite')
        documented, source = CS.error_classes(str(HERE))
        self.assertEqual(source, str(HERE / 'frostline_errors.py'))
        reply = {'ok': False, 'cmd': 'look', 'error': 'relaunch-abandoned',
                 'message': 'the device relaunch was abandoned; nothing is finishing it'}
        self.assertIsNone(CS.judge_answer(reply, 3, documented, {0, 3}))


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



class MemberProxy(unittest.TestCase):
    """on the installed route the server runs as the service user (no FROSTLINE_JOURNAL in its environment): the member's own process writes the line"""

    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-journal-member-'))
        self.path = self.t / 'journal.jsonl'
        self.env = dict(os.environ, **{ERR.JOURNAL_ENV: str(self.path), ERR.EVAL_RUN_ENV: 'run-9'})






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

        import frostline_core as F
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

    def test_box_status_skips_project_discovery_and_writes_one_caller_journal_row(self):
        import io
        import runpy
        import subprocess
        mine = self.t / 'project-status.jsonl'
        answer = subprocess.CompletedProcess([], 0, stdout=b'{"ok":true}\n')
        with mock.patch.dict(os.environ, dict(self.env, FROSTLINE_JOURNAL=str(mine)), clear=True), \
                mock.patch.object(sys, 'argv', ['frostline', '--json', 'status']), \
                mock.patch('frostline_guard.detach_stdin'), mock.patch('frostline_project.summary') as discovery, \
                mock.patch('subprocess.run', return_value=answer) as service, mock.patch('sys.stdout', new_callable=io.StringIO) as view:
            with self.assertRaises(SystemExit) as completed:
                runpy.run_path(str(HERE / 'frostline_client_main.py'), run_name='__main__')
            self.assertEqual(completed.exception.code, 0)
            self.assertNotIn('recipes', json.loads(view.getvalue()))
            discovery.assert_not_called()
            env = service.call_args.kwargs['env']
            self.assertNotIn('FROSTLINE_JOURNAL', env)
            self.assertEqual(env['FROSTLINE_JOURNAL_VIA'], 'client')
        self.assertEqual([json.loads(line)['verb'] for line in mine.read_text().splitlines()], ['status'])

    def test_the_exit_code_is_the_class_of_a_cli_line(self):
        self.assertEqual((ERR.CLASS_BY_EXIT[7], ERR.CLASS_BY_EXIT[9], ERR.CLASS_BY_EXIT[125]), ('not-found', 'disk', 'publication'))
        for cls in ERR.CLASS_BY_EXIT.values():
            self.assertIn(cls, ERR.ERROR_CLASSES)


class NestedCliCalls(unittest.TestCase):
    def test_a_cli_that_starts_a_cli_writes_one_line_for_the_call_the_caller_made(self):
        import subprocess
        t = Path(scratch_dir(self.addCleanup, prefix='fl-nested-'))
        env = dict(os.environ, FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=str(t), FROSTLINE_OUTPUT='json', FROSTLINE_JOURNAL=str(t / 'j.jsonl'))
        env.pop('FROSTLINE_JOURNAL_VIA', None)
        code = ("import os, sys, subprocess; sys.argv = ['frostline', 'version']; sys.path.insert(0, %r)\n"
                "import frostline_core as F\n"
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
        import frostline_core as F
        with self.assertRaises(ERR.BadErrorResult):
            F.emit({'ok': False, 'cmd': 'x', 'error': 'error', 'message': 'bad'})

    def test_the_service_failed_text_carries_the_services_own_error(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('frostline_client_gate', HERE / 'frostline_client_main.py')
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        self.assertEqual(client.service_reason(b'{"ok":false,"error":"disk","message":"less than 6 GB free"}\n', 9), 'disk less than 6 GB free')
        self.assertEqual(client.service_reason(b'garbage', 4), 'exit status 4 with no message')


class Limits(unittest.TestCase):
    def test_status_says_what_a_take_may_cost_before_it_starts(self):
        import frostline_core as F
        lim = F.status_limits({'bound_end': time.time() + 600, 'state': 'ready', 'time_scale': {'n': 6}})
        self.assertEqual((lim['take']['max_host_s'], lim['take']['max_app_s'], lim['time_scale']), (1200, 200.0, 6))
        self.assertEqual(lim['take']['frame_mb'], {'presented': 1.41, 'native_2x': 5.6, 'native_3x': 12.6})
        self.assertAlmostEqual(lim['time_left']['host_s'], 600, delta=2)
        self.assertAlmostEqual(lim['time_left']['app_s'], 100, delta=0.5)
        self.assertNotIn('time_left', F.status_limits({'state': 'ended'}))


class FormerlyGeneric(unittest.TestCase):
    """the sites that said only `error` now say what failed, with the number or name that matters, and what to run"""

    def test_a_device_that_does_not_answer_is_device_failed_with_its_status(self):
        import frostline_core as F
        with mock.patch.object(F, 'text_cmd', return_value={'status': 'timeout'}):
            with self.assertRaises(F.Fail) as e:
                F.get_tree({'id': 's'})
        self.assertEqual(e.exception.kind, 'device-failed')
        self.assertIn('timeout', e.exception.message)
        self.assertTrue(e.exception.extra.get('next'))

    def test_every_class_a_fail_can_name_has_an_exit_code_and_a_next(self):
        import frostline_core as F
        for kind in ('session', 'device-failed', 'tool-failed', 'internal', 'disk', 'not-found', 'unsupported', 'verify', 'permission', 'usage'):
            self.assertIn(kind, F.EXIT, kind)
            self.assertTrue(F.default_next(kind, 'x'), kind)
        self.assertEqual(len({F.EXIT[k] for k in ('device-failed', 'tool-failed', 'internal')}), 3)


if __name__ == '__main__':
    unittest.main()
