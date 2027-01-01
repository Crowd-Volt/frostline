"""the action over a CI matrix: one job's shard (canon/ci/action/run.sh) and the report over all of them (report.py, report.sh)"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_action as base  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
REPORT = ROOT / 'canon/ci/action/report.py'


class Shard(base.Action):
    """what the action asks of `frostline test xctest`; the tests of the class above are not run again"""

    def log(self):
        return (self.root / 'log').read_text().splitlines()

    def test_one_device_is_the_call_it_always_was(self):
        self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_DEVICES='1')
        self.assertEqual(self.log()[0], f'test xctest {self.root} --evidence-dir {self.root}/results/xctest/run --junit {self.root}/results/xctest/junit.xml')
        self.assertFalse((self.root / 'results/shard.json').exists())

    def test_the_devices_of_the_flows_are_not_those_of_xctest(self):
        """a workflow with `devices: 2` for its flows ran its XCTest target on one device before there was xctest-devices, and still does"""
        flows, app = self.root / 'flows', self.app()
        flows.mkdir()
        (flows / 'a.yaml').write_text('appId: a\n---\n- launchApp\n')
        for own, words in (({}, f'--evidence-dir {self.root}/results/xctest/run '), ({'FL_XCT_DEVICES': '1'}, f'--evidence-dir {self.root}/results/xctest/run '), ({'FL_XCT_DEVICES': '3'}, f'--devices 3 --output {self.root}/results/xctest ')):
            (self.root / 'log').unlink(missing_ok=True)
            self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_APP=app, FL_FLOWS=str(flows), FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_DEVICES='2', **own)
            calls = [line for line in self.log() if line.startswith('test ')]
            self.assertEqual(calls[0], f'test xctest {self.root} {words}--junit {self.root}/results/xctest/junit.xml')
            self.assertIn('--devices 2 ', calls[1])

    def test_devices_and_a_shard(self):
        (self.root / 't.json').write_text('{}')
        r = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_XCT_TARGETS='A\nB', FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_XCT_DEVICES='2', FL_XCT_SHARD='2/3',
                           FL_XCT_TIMINGS=str(self.root / 't.json'), FL_JOB_INDEX='1', GITHUB_RUN_ATTEMPT='4')
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.root / 'results/xctest'
        self.assertEqual(self.log()[:2], [f'test xctest {self.root} --target {t} --devices 2 --shard 2/3 --timings {self.root}/t.json --output {out}/{t} '
                                          f'--junit {out}/{t}/junit.xml' for t in 'AB'])
        self.assertEqual(json.loads((self.root / 'results/shard.json').read_text()),
                         {'shard': '2/3', 'result': 'passed', 'job': 'ios/1', 'attempt': 4, 'targets': ['A', 'B']})

    def test_timings_that_are_not_there_yet_are_said(self):
        r = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_XCT_DEVICES='2', FL_XCT_TIMINGS='/nowhere.json')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('--timings', self.log()[0])
        self.assertIn('no timings of an earlier run', (self.root / 'results/summary.md').read_text())

    def test_failed_tests_run_again_only_when_asked(self):
        flaky = '<testsuite tests="1"><testcase classname="A" name="testB"><flakyFailure message="once">once</flakyFailure></testcase></testsuite>'
        r = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=flaky, FL_RECORD_SECONDS='0', FL_XCT_ITERATIONS='3')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(' --retry-tests-on-failure --test-iterations 3 --junit ', self.log()[0])
        self.assertIn('testB is flaky, it passed when it ran again: once', (self.root / 'results/summary.md').read_text())   # a green run, and not a quiet one
        (self.root / 'log').unlink()
        self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_XCT_ITERATIONS='1')
        self.assertNotIn('retry', self.log()[0])
        for case in (dict(FL_XCT_ITERATIONS='0'), dict(FL_XCT_ITERATIONS='21'), dict(FL_XCT_ITERATIONS='2; id')):
            with self.subTest(case=case):
                self.assertNotEqual(self.run_tests(FL_XCT_PRODUCTS='p', **case).returncode, 0)
        self.assertNotEqual(self.run_tests(FL_XCT_ITERATIONS='2').returncode, 0)
        self.assertIn('FL_XCT_ITERATIONS: ${{ inputs.xctest-iterations }}', (ROOT / 'action.yml').read_text())

    def test_code_coverage_is_asked_for_and_told(self):
        out = self.root / 'results/xctest'
        r = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=base.PASS2, FL_RECORD_SECONDS='0', FL_XCT_COVERAGE='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log()[0], f'test xctest {self.root} --enable-code-coverage --output {out} --junit {out}/junit.xml')
        self.assertIn('no code coverage', (self.root / 'results/summary.md').read_text())   # the run that stands in here leaves no summary
        for left, said in (({'coverage': {'percent': 66.6, 'lines': 3}}, '66.6 % of 3 lines'), ({'notes': ['x', 'no code coverage: no tools']}, 'no tools')):
            self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=base.PASS2, FAKE_SUMMARY=json.dumps(left), FL_RECORD_SECONDS='0', FL_XCT_COVERAGE='true')
            self.assertIn(said, (self.root / 'results/summary.md').read_text().replace('\\', ''))
        for case in (dict(FL_XCT_PRODUCTS='p', FL_XCT_COVERAGE='yes'), dict(FL_XCT_COVERAGE='true')):
            with self.subTest(case=case):
                self.assertNotEqual(self.run_tests(**case).returncode, 0)
        self.assertIn('FL_XCT_COVERAGE: ${{ inputs.xctest-coverage }}', (ROOT / 'action.yml').read_text())

    def test_what_a_shard_cannot_be(self):
        for case in (dict(FL_XCT_SHARD='3'), dict(FL_XCT_SHARD='0/3'), dict(FL_XCT_SHARD='1/2; id'), dict(FL_XCT_SHARD='1/2', FL_FLOWS='flows', FL_APP='A.app')):
            with self.subTest(case=case):
                self.assertNotEqual(self.run_tests(FL_XCT_PRODUCTS='p', **case).returncode, 0)
        self.assertNotEqual(self.run_tests(FL_XCT_SHARD='1/2').returncode, 0)
        self.assertNotEqual(self.run_tests(FL_XCT_DEVICES='2').returncode, 0)
        self.assertNotEqual(self.run_tests(FL_XCT_PRODUCTS='p', FL_XCT_DEVICES='9').returncode, 0)
        self.assertIn("FL_XCT_DEVICES: ${{ inputs.xctest-devices }}", (ROOT / 'action.yml').read_text())

    def test_the_jobs_of_a_matrix_do_not_take_each_others_names(self):
        text = (ROOT / 'action.yml').read_text()
        self.assertIn("inputs.xctest-shard != '' && format('shard-{0}-', strategy.job-index)", text)
        self.assertIn("inputs.comment == 'true' && inputs.xctest-shard == ''", text)


for inherited in [n for n in dir(base.Action) if n.startswith('test_')]:
    setattr(Shard, inherited, None)


class Report(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def shard(self, index, count=3, *, plan='p', target='UITests', results=None, job=None, attempt=1, began='2026-01-01T00:00:00Z', targets=()):
        """the results folder of one shard's job, as the action uploads it"""
        results = results or {'C%d/testA' % index: 'passed', 'C%d/testB' % index: 'passed'}
        top = self.root / 'in' / ('%s-%s-%s-%s' % (target, index, job, attempt))
        out = top / 'xctest' / target
        out.mkdir(parents=True)
        if job is not None:
            (top / 'shard.json').write_text(json.dumps({'shard': '%d/%d' % (index, count), 'job': job, 'attempt': attempt, 'targets': list(targets)}))
        bad = [t for t, r in results.items() if r != 'passed']
        tests = [{'class': 'App.' + t.split('/')[0], 'name': t.split('/')[1], 'result': r, 'seconds': 2.0, 'failures': ['no <b>'] if r == 'failed' else []}
                 for t, r in results.items()]
        (out / 'summary.json').write_text(json.dumps({
            'cmd': 'test xctest', 'target': target, 'shard': {'plan': plan, 'index': index, 'count': count}, 'ok': not bad, 'began': began, 'tests': tests,
            'message': bad and bad[0] + ': no' or '', 'seconds': 10 * index, 'run': len(tests), 'passed': len(tests) - len(bad), 'failed': len(bad)}))
        suite = ElementTree.Element('testsuite', name='s', tests=str(len(tests)), failures=str(len(bad)), errors='0', skipped='0')
        for t in tests:
            case = ElementTree.SubElement(suite, 'testcase', classname=t['class'], name=t['name'])
            if t['result'] == 'failed':
                ElementTree.SubElement(case, 'failure', message='no')
        root = ElementTree.Element('testsuites')
        root.append(suite)
        (out / 'junit.xml').write_bytes(ElementTree.tostring(root))
        return out

    def report(self):
        r = subprocess.run([sys.executable, '-I', str(REPORT), str(self.root / 'in'), '--out', str(self.root / 'out')], text=True, capture_output=True)
        return r, (self.root / 'out/summary.md').read_text() if (self.root / 'out/summary.md').exists() else ''

    def cases(self):
        root = ElementTree.parse(self.root / 'out/junit.xml').getroot()
        cases = list(root.iter('testcase'))
        self.assertEqual(int(root.get('tests') or 0), len(cases))
        return cases

    def test_all_shards_there_and_good(self):
        for i in (1, 2, 3):
            self.shard(i)
        r, text = self.report()
        self.assertEqual(r.returncode, 0, r.stderr + text)
        self.assertIn('| UITests | passed | 6 / 6 | 3 of 3 | 30 s |', text)
        self.assertEqual(len(self.cases()), 6)
        joined = json.loads((self.root / 'out/summary.json').read_text())
        self.assertEqual((joined['run'], len(joined['tests']), joined['seconds'], joined['machine_seconds']), (6, 6, 30, 60))
        self.assertEqual(joined['tests'][0]['seconds'], 2.0)   # --timings reads the report as it reads one run

    def test_a_failure_is_named_with_the_repositorys_path(self):
        out = self.shard(1, 1, results={'CartTests/testTotal': 'failed'})
        file = out / 'summary.json'
        file.write_text(file.read_text().replace('no <b>', '/Users/runner/work/Shop/Shop/My Tests/CartTests.swift:12: 3 is not 2'))
        for env, said in (({'GITHUB_REPOSITORY': 'team/Shop'}, r'failed (shard 1): 3 is not 2 (My Tests\/CartTests\.swift\:12)'),   # the last job of a matrix has no checkout
                          ({}, r'failed (shard 1): CartTests\.swift\:12\: 3 is not 2')):
            r = subprocess.run([sys.executable, '-I', str(REPORT), str(self.root / 'in'), '--out', str(self.root / 'out')], text=True, capture_output=True, env=env)
            self.assertEqual((r.returncode, r.stderr), (1, ''))
            self.assertIn(said + '\n', (self.root / 'out/summary.md').read_text())

    def test_a_flaky_test_is_green_and_named(self):
        out = self.shard(1, 1, results={'CartTests/testTotal': 'flaky', 'CartTests/testTaps': 'passed'})
        one = json.loads((out / 'summary.json').read_text())
        one.update(ok=True, message='', flaky=1)
        (out / 'summary.json').write_text(json.dumps(one))
        r, text = self.report()
        self.assertEqual(r.returncode, 0, r.stderr + text)
        self.assertIn('| UITests | passed | 2 / 2 |', text)
        self.assertIn(r'testTotal is flaky, it passed when it ran again (shard 1)', text)

    def test_a_missing_shard_is_red_and_named(self):
        self.shard(1)
        self.shard(3)
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('no results of shard 2 of 3', text.replace('\\', ''))
        self.assertEqual(sum(c.find('error') is not None for c in self.cases()), 1)

    def test_shards_of_two_plans_are_red(self):
        for i in (1, 2, 3):
            self.shard(i, plan='p' if i < 3 else 'q')
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('not parts of one plan', text)

    def test_a_failed_test_is_named_once(self):
        self.shard(1)
        self.shard(2, results={'C2/testA': 'failed', 'C2/testB': 'passed'})
        self.shard(3)
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('App\\.C2\\/testA failed (shard 2): no \\<b\\>', text)
        self.assertIn('alone, on one phone:\n\n```sh\nfrostline test xctest PRODUCTS --target UITests --only=C2/testA\n```\n', text)
        self.assertEqual([s.get('hostname') for s in ElementTree.parse(self.root / 'out/junit.xml').getroot()], ['shard 1', 'shard 2', 'shard 3'])
        self.assertEqual((text.count('testA failed'), sum(c.find('failure') is not None for c in self.cases())), (1, 1))

    def test_failed_tests_that_no_name_reaches_are_said(self):
        self.shard(1, 1, results={'C1/testA': 'passed'})
        file = next(self.root.glob('in/**/summary.json'))
        said = json.loads(file.read_text())
        said.update(ok=False, failed=2, tests=[{'class': c, 'name': n, 'result': r, **more} for c, n, r, more in (
            ('M.A', 'testB', 'passed', {}), ('N.A', 'testB', 'failed', {}), ('SwiftTesting', 'adds()', 'failed', {'framework': 'swift-testing'}))])
        file.write_text(json.dumps(said))
        _, text = self.report()
        self.assertNotIn('--only', text)
        self.assertIn('2 failed that no name can run alone: N\\.A\\/testB\\, SwiftTesting\\/adds', text)
        said['tests'] += [{'class': c, 'name': n, 'result': 'failed', 'framework': 'swift-testing'} for c, n in (
            ('Shop.Cart', 'adds(n:)'), ('Shop', 'alone()'), ('Shop', '(outside every test)'))]
        file.write_text(json.dumps(said))
        _, text = self.report()
        self.assertIn("--target UITests '--only=Cart/adds(n:)' '--only=alone()'\n", text)
        self.assertIn('3 failed that no name can run alone', text)

    def test_a_job_that_was_started_again_counts_by_its_last_attempt(self):
        self.shard(1, 2, job='ios/0')
        self.shard(2, 2, job='ios/1', results={'C2/testA': 'failed'})
        self.shard(2, 2, job='ios/1', attempt=2, results={'C2/testA': 'passed'}, began='2025-01-01T00:00:00Z')
        r, text = self.report()
        self.assertEqual(r.returncode, 0, text)
        self.assertIn('its last attempt counts', text)

    def test_two_jobs_with_one_shard_hide_nothing(self):
        """a matrix over two iOS versions and two shards: the later green run must not cover the earlier red one"""
        for ios in (0, 1):
            for i in (1, 2):
                self.shard(i, 2, job='ios/%d' % (2 * ios + i), results={'C%d/testA' % i: 'passed' if ios else 'failed'})
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('one would hide the other', text)

    def test_a_test_in_two_shards_is_told(self):
        self.shard(1, 2, results={'C1/testA': 'passed', 'C9/testZ': 'failed'})
        self.shard(2, 2, results={'C2/testA': 'passed', 'C9/testZ': 'failed'})
        text = self.report()[1]
        self.assertIn('1 tests ran in more than one shard', text)
        self.assertEqual(text.count('--only='), 1)

    def test_a_target_that_no_shard_has_results_of_is_red(self):
        for i in (1, 2):
            self.shard(i, 2, job='ios/%d' % i, targets=('UITests', 'UnitTests'))
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('| UnitTests | failed |', text)

    def test_a_name_out_of_an_artifact_stays_in_the_report(self):
        names = ['..', '.', '', '/etc', '../x', 'A/B', 'A_B', 'a_b', 'summary.md', 'x' * 400, 'Tests\0', 'Ünit Tests']
        for n, target in enumerate(names):
            top = self.root / 'in' / str(n)
            top.mkdir(parents=True)
            (top / 'summary.json').write_text(json.dumps({'cmd': 'test xctest', 'target': target, 'ok': True, 'run': 1, 'passed': 1, 'seconds': 1,
                                                          'shard': {'plan': 'p', 'index': 1, 'count': 1}, 'tests': []}))
            (top / 'junit.xml').write_text('<testsuites/>')
        out = self.root / 'deep' / 'out'
        r = subprocess.run([sys.executable, str(REPORT), str(self.root / 'in'), '--out', str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([p.name for p in (self.root / 'deep').iterdir()], ['out'])
        self.assertTrue((out / 'summary.md').is_file())
        self.assertEqual(sorted(json.loads(f.read_text())['target'] for f in out.glob('*/summary.json')), sorted(names))
        self.assertEqual(len(list(out.rglob('summary.json'))), len(names))

    def test_a_document_type_does_not_pass_in_another_encoding(self):
        text = '<?xml version="1.0" encoding="%s"?><!DOCTYPE a [<!ENTITY e "expanded">]><testsuites><testsuite name="&e;"/></testsuites>'
        for coding in ('utf-8', 'utf-8-sig', 'utf-16', 'utf-16-le'):
            with self.subTest(coding=coding), tempfile.TemporaryDirectory() as tmp:
                top = Path(tmp) / 'in'
                top.mkdir()
                (top / 'summary.json').write_text(json.dumps({'cmd': 'test xctest', 'target': 'T', 'ok': True, 'run': 1, 'passed': 1, 'seconds': 1,
                                                              'shard': {'plan': 'p', 'index': 1, 'count': 1}, 'tests': []}))
                (top / 'junit.xml').write_bytes((text % ('utf-16' if '16' in coding else 'utf-8')).encode(coding))
                r = subprocess.run([sys.executable, str(REPORT), str(top), '--out', tmp + '/out'], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertNotIn('expanded', Path(tmp, 'out/junit.xml').read_text())
                self.assertIn('cannot be read', r.stdout.replace('\\', ''))

    def test_no_results_at_all_and_a_file_that_is_no_junit(self):
        (self.root / 'in').mkdir()
        self.assertEqual(self.report()[0].returncode, 2)
        out = self.shard(1, 1)
        (out / 'junit.xml').write_text('<!DOCTYPE x [<!ENTITY a "b">]><testsuites/>')
        r, text = self.report()
        self.assertEqual(r.returncode, 1)
        self.assertIn('cannot be read', text)

    def test_the_step_writes_the_summary_and_leaves_red_to_the_last_step(self):
        self.shard(1, 2)
        env = {'PATH': '/usr/bin:/bin', 'FL_RESULTS': str(self.root / 'in'), 'FL_REPORT': str(self.root / 'report'), 'GITHUB_OUTPUT': str(self.root / 'output'),
               'GITHUB_STEP_SUMMARY': str(self.root / 'step')}
        r = subprocess.run(['bash', str(REPORT.with_suffix('.sh'))], env=env, text=True, capture_output=True)
        self.assertEqual((r.returncode, (self.root / 'output').read_text()), (0, 'result=failed\n'), r.stderr)
        self.assertIn('no results of shard 2', (self.root / 'step').read_text())
        env['FL_RESULTS'] = str(self.root / 'nothing')
        self.assertEqual(subprocess.run(['bash', str(REPORT.with_suffix('.sh'))], env=env, capture_output=True).returncode, 1)


if __name__ == '__main__':
    unittest.main()
