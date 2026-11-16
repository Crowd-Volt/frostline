import importlib.util
import plistlib
import tempfile
import unittest
from unittest.mock import patch, Mock
import os
import json
import subprocess
from pathlib import Path

spec = importlib.util.spec_from_file_location('e2e_board', Path(__file__).parents[1] / 'e2e_board.py')
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)


class ScoreboardTests(unittest.TestCase):
    def test_junit_errors_failures_and_skips_are_distinct_from_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'junit.xml'
            p.write_text('<testsuites><testsuite><testcase name="ok"/>'
                         '<testcase name="assert"><failure message="bad"/></testcase>'
                         '<testcase name="crash"><error>signal</error></testcase>'
                         '<testcase name="off"><skipped/></testcase></testsuite></testsuites>')
            result = board.junit(p)
            self.assertEqual((result['tests'], result['passed'], result['failed'], result['skipped']), (4, 1, 2, 1))
            self.assertEqual(result['cases'][2]['message'], 'signal')

    def test_inventory_formats_and_platform_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'BUILD.md').write_text('Xcode 27.2. ` /unused `')
            (root / 'legacy.xctestrun').write_bytes(plistlib.dumps({'Logic': {'TestBundlePath': '__TESTROOT__/Logic.xctest'}}))
            (root / 'plan.xctestrun').write_bytes(plistlib.dumps({'TestConfigurations': [
                {'TestTargets': [{'BlueprintName': 'UI', 'IsUITestBundle': True}]}]}))
            suites = board.discover(root)
            self.assertEqual([(s['target'], s['mode'], s['platform']) for s in suites],
                             [('Logic', 'logic', '27.2'), ('UI', 'ui', '27.2')])

    def test_duplicate_plan_targets_are_blocked_instead_of_silently_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'plan.xctestrun').write_bytes(plistlib.dumps({'TestConfigurations': [
                {'Name': language, 'TestTargets': [{'BlueprintName': 'UI', 'IsUITestBundle': True}]}
                for language in ['English', 'French']]}))
            suites = board.discover(root)
            self.assertEqual(len(suites), 1)
            self.assertIn('ambiguous', suites[0]['blocked_reason'])

    def test_distinct_xctestrun_files_do_not_share_a_result_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for language in ['English', 'French']:
                (root / (language + '.xctestrun')).write_bytes(plistlib.dumps(
                    {'UI': {'TestBundlePath': '__TESTROOT__/UI.xctest', 'IsUITestBundle': True}}))
            suites = board.discover(root)
            self.assertEqual(len({s['id'] for s in suites}), 2)

    def test_finished_report_with_unrun_classes_is_still_partial(self):
        self.assertFalse(board.runtime_complete(dict(finished=True, skipped_classes=['Blocked'])))
        self.assertTrue(board.runtime_complete(dict(finished=True, skipped_classes=[])))

    def test_partial_cli_report_cannot_become_full_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            suite = dict(id='fixture/Tests', products='/products', xctestrun='/products/tests.xctestrun',
                         target='Tests', mode='hosted', same_path=[], platform='27.2', xctestrun_sha256='digest')
            def execute(args, **kwargs):
                if 'test' in args:
                    self.assertNotIn('FROSTLINE_UITEST_TARGET_JOB', kwargs['env'])
                    self.assertNotIn('FROSTLINE_UITEST_APP_SCENE', kwargs['env'])
                    Path(args[args.index('--junit') + 1]).write_text(
                        '<testsuites><testsuite><testcase name="passed"/></testsuite></testsuites>')
                    kwargs['stdout'].write('{"finished":false,"skipped_classes":["Blocked"]}\n')
                return subprocess.CompletedProcess(args, 0)
            with patch.dict(os.environ, {'FROSTLINE_STATE': tmp}, clear=True), patch.object(board.subprocess, 'run', side_effect=execute), patch.object(board.shutil, 'disk_usage', return_value=Mock(free=60_000_000_000)):
                board.run('frostline', [suite], out, '27.2', 7)
            result = json.loads((out / 'summary.json').read_text())[suite['id']]
            self.assertEqual(result['state'], 'partial')
            self.assertEqual(result['counts']['passed'], 1)
            self.assertFalse(result['finished'])

    def test_split_only_on_runner_that_supports_it(self):
        suite = dict(products='/products', xctestrun='/products/tests.xctestrun', target='Tests', same_path=[])
        args = board.command('frostline', dict(suite, mode='logic'), Path('/evidence'), 7)
        self.assertIn('--headless', args)
        self.assertEqual(args[args.index('--test-hang') + 1], '150')
        self.assertNotIn('--max-tests-per-session', args)
        args = board.command('frostline', dict(suite, mode='ui'), Path('/evidence'), 7)
        self.assertEqual(args[args.index('--max-tests-per-session') + 1], '7')
        self.assertEqual(args[args.index('--test-hang') + 1], '420')
        args = board.command('frostline', dict(suite, mode='hosted'), Path('/evidence'), 7)
        self.assertNotIn('--max-tests-per-session', args)
        args = board.command('frostline', dict(suite, mode='hosted', split=250), Path('/evidence'), 7)
        self.assertEqual(args[args.index('--max-tests-per-session') + 1], '250')

    def test_retry_budget_can_match_reference_without_changing_defaults(self):
        suite = dict(products='/products', xctestrun='/products/tests.xctestrun',
                     target='Tests', same_path=[], mode='hosted')
        for extra, expected in [({}, '6'), ({'max_iterations': 20}, '20')]:
            args = board.command('frostline', dict(suite, **extra), Path('/evidence'), 7)
            self.assertEqual(args[args.index('--max-iterations') + 1], expected)
        for invalid in [0, -1, True, '20']:
            with self.assertRaisesRegex(ValueError, 'positive integer'):
                board.command('frostline', dict(suite, max_iterations=invalid), Path('/evidence'), 7)

    def test_colliding_evidence_paths_are_rejected_before_native_commands(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(board.subprocess, 'run') as native:
            with self.assertRaisesRegex(ValueError, 'collide'):
                board.run('frostline', [{'id': 'app/Tests'}, {'id': 'app_Tests'}], Path(tmp), '27.2', 7)
            native.assert_not_called()

    def test_interrupted_retry_cannot_promote_stale_junit_to_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            evidence = out / 'fixture_Tests'
            evidence.mkdir(parents=True)
            (evidence / 'junit.xml').write_text('<testsuite><testcase name="old-pass"/></testsuite>')
            (out / 'summary.json').write_text(json.dumps({
                'fixture/Tests': {'state': 'running', 'xctestrun_sha256': 'digest'}}))
            suite = dict(id='fixture/Tests', products='/products', xctestrun='/products/tests.xctestrun',
                         target='Tests', mode='hosted', same_path=[], platform='27.2', xctestrun_sha256='digest')
            def execute(args, **kwargs):
                if 'test' in args:
                    kwargs['stdout'].write('{"finished":true,"run":0,"skipped_classes":[]}\n')
                return subprocess.CompletedProcess(args, 0)
            with patch.dict(os.environ, {'FROSTLINE_STATE': tmp}, clear=True), patch.object(board.subprocess, 'run', side_effect=execute), patch.object(board.shutil, 'disk_usage', return_value=Mock(free=60_000_000_000)):
                board.run('frostline', [suite], out, '27.2', 7)
            result = json.loads((out / 'summary.json').read_text())[suite['id']]
            self.assertEqual(result['state'], 'blocked: no JUnit (inspect logs)')
            self.assertNotIn('counts', result)
            archived = list(evidence.glob('interrupted-*/junit.xml'))
            self.assertEqual(len(archived), 1)
            self.assertIn('old-pass', archived[0].read_text())

    def test_native_finished_cannot_hide_missing_selected_ui_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            suite = dict(id='fixture/UI', products='/products', xctestrun='/products/tests.xctestrun',
                         target='UI', mode='ui', same_path=[], platform='27.2', xctestrun_sha256='digest',
                         listing={'selected': ['Tests/testA']})
            def execute(args, **kwargs):
                if '--list' in args:
                    return subprocess.CompletedProcess(args, 0, stdout=json.dumps(
                        {'selected': ['Tests/testA', 'Tests/testB']}), stderr='')
                if 'test' in args:
                    Path(args[args.index('--junit') + 1]).write_text(
                        '<testsuite><testcase classname="Module.Tests" name="testA"/></testsuite>')
                    kwargs['stdout'].write('{"finished":true,"skipped_classes":[]}\n')
                return subprocess.CompletedProcess(args, 0)
            with patch.dict(os.environ, {'FROSTLINE_STATE': tmp}, clear=True), patch.object(board.subprocess, 'run', side_effect=execute), patch.object(board.shutil, 'disk_usage', return_value=Mock(free=60_000_000_000)):
                board.run('frostline', [suite], out, '27.2', 7)
            result = json.loads((out / 'summary.json').read_text())[suite['id']]
            self.assertEqual(result['state'], 'partial')
            self.assertEqual(result['not_run_known'], ['Tests/testB'])
            self.assertEqual(result['counts']['passed'], 1)
            self.assertTrue(result['runtime_report']['finished'])


if __name__ == '__main__':
    unittest.main()
