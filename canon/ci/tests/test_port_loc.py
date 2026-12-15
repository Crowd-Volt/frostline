"""Tests of canon/ci/port_loc.py, the PORT ratchet, on a throwaway repository."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import port_loc  # noqa: E402

BIG = 'canon/stack/tools/big.py'
SMALL = 'runtime/probe/small.py'
OPS = 'canon/stack/tools/bench.py'


class Ratchet(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git('init', '-q', '-b', 'main')
        self.range = False
        self.write(BIG, 100)
        self.write(SMALL, 10)
        self.write(OPS, 5)
        self.save({'port': {BIG: 100, SMALL: 10}, 'retired': [], 'ops': {OPS: 'lab tool'}, 'raises': []})
        self.commit('base')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                               '-c', 'commit.gpgsign=false', *args], check=True, capture_output=True, text=True).stdout

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)

    def write(self, path, lines, head=''):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(head + 'pass\n' * lines)

    def ledger(self):
        return json.loads((self.root / port_loc.LEDGER).read_text())

    def save(self, ledger):
        (self.root / port_loc.LEDGER).parent.mkdir(parents=True, exist_ok=True)
        (self.root / port_loc.LEDGER).write_text(json.dumps(ledger))

    def run_tool(self, *args):
        out = io.StringIO()
        # the canary's check runs these tests with FROSTLINE_PORT_RANGE set: only the test that asks for a range may have it
        with mock.patch.dict(os.environ, FROSTLINE_CLI_QUALITY_BASE=self.base), contextlib.redirect_stdout(out):
            os.environ.pop('FROSTLINE_PORT_RANGE', None) if not self.range else os.environ.__setitem__('FROSTLINE_PORT_RANGE', '1')
            code = port_loc.main(list(args), root=self.root)
        return code, out.getvalue()

    def check(self, expected, *texts):
        code, out = self.run_tool('--check')
        self.assertEqual(code, expected, out)
        for text in texts:
            self.assertIn(text, out)

    def test_the_base_is_a_release_lines_then_the_main_pr_check_was_sent_against_then_origin_main(self):
        # 12-14 #2944: a runner's origin/main moved back under a waiting check, and main's raises counted as the change's
        cases = (({}, 'origin/main'), ({'FROSTLINE_PR_CHECK_MAIN': 'a' * 40}, 'a' * 40),
                 ({'FROSTLINE_PR_CHECK_MAIN': 'a' * 40, 'FROSTLINE_CLI_QUALITY_BASE': 'rel'}, 'rel'))
        for env, want in cases:
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(port_loc.base_ref(), want, env)

    def test_a_fail_names_its_base(self):
        # 12-15 a88ff369e failed on a base nobody could name afterwards: a PASS named it, a FAIL did not
        self.write(BIG, 103)
        self.check(1, f'PORT ratchet FAIL: base {self.base[:10]} (the merge base with {self.base})')

    def test_unchanged_passes(self):
        self.check(0, 'PORT LOC 110, 2 files')

    def test_growth_fails_and_names_each_file(self):
        self.write(BIG, 103)
        self.check(1, 'PORT LOC is 113, above the baseline 110 (+3)', f'+3 {BIG} (100 -> 103)')
        self.assertEqual(self.run_tool('--fix')[0], 1)
        self.assertEqual(self.ledger()['port'][BIG], 100)

    def test_writing_a_higher_number_fails(self):
        self.write(BIG, 103)
        ledger = self.ledger()
        ledger['port'][BIG] = 103
        self.save(ledger)
        self.commit('self-raised')
        self.check(1, 'the baseline rose from 110 to 113 (+3) with 0 lines', f'+3 {BIG}')

    def test_shrink_must_lower_the_baseline_and_then_passes(self):
        self.write(BIG, 90)
        self.check(1, 'lower the baseline from 110', f'{BIG}: 90 (recorded 100)')
        self.assertEqual(self.run_tool('--fix')[0], 0)
        self.check(0, 'PORT LOC 100')

    def test_growth_paid_for_by_a_shrink_passes(self):
        self.write(BIG, 90)
        self.write(SMALL, 15)
        self.assertEqual(self.run_tool('--fix')[0], 0)
        self.check(0, 'PORT LOC 105')

    def test_deleted_file_passes_and_is_retired(self):
        (self.root / SMALL).unlink()
        self.check(1, f'{SMALL}: delete it from "port" and add it to "retired"')
        self.assertEqual(self.run_tool('--fix')[0], 0)
        self.assertEqual(self.ledger()['retired'], [SMALL])
        self.check(0, 'PORT LOC 100, 1 files')
        self.write(SMALL, 1)
        self.check(1, f'{SMALL}: new Python file')

    def test_new_python_file_fails(self):
        self.write('canon/stack/tools/feature.py', 1)
        self.write('runtime/probe/helper', 1, head='#!/usr/bin/env python3\n')
        self.write('canon/extensions/rn/adapter.py', 1)
        self.check(1, 'canon/stack/tools/feature.py: new Python file', 'runtime/probe/helper: new Python file',
                   'canon/extensions/rn/adapter.py: new Python file')

    def test_tests_and_ops_with_a_reason_pass(self):
        self.write('canon/stack/tools/tests/helper.py', 1)
        self.write('runtime/probe/test_small.py', 1)
        self.write('canon/stack/tools/lab.py', 1)
        ledger = self.ledger()
        ledger['ops']['canon/stack/tools/lab.py'] = ' '
        self.save(ledger)
        self.check(1, 'canon/stack/tools/lab.py: "ops" needs a reason')
        ledger['ops']['canon/stack/tools/lab.py'] = 'measures the lab'
        self.save(ledger)
        self.check(0)

    def test_moving_a_port_file_to_ops_fails(self):
        ledger = self.ledger()
        del ledger['port'][SMALL]
        ledger['ops'][SMALL] = 'not really'
        self.save(ledger)
        self.check(1, f'{SMALL}: left "port" but the file still exists')

    def reclassify(self, lines=10, reason='root ruling: never ported'):
        ledger = self.ledger()
        ledger['port'].pop(SMALL, None)
        ledger['ops'][SMALL] = 'a runtime engine behind a seam'
        ledger['reclassified'] = [{'path': SMALL, 'lines': lines, 'reason': reason}]
        self.save(ledger)
        return ledger

    def test_a_recorded_reclassification_moves_a_port_file_to_ops_and_drops_the_baseline(self):
        self.reclassify()
        self.check(0, 'PORT LOC 100, 1 files')

    def test_a_reclassification_needs_the_recorded_count_and_a_reason(self):
        self.reclassify(lines=9)
        self.check(1, 'bad "reclassified" entry', f'{SMALL}: left "port"')
        self.reclassify(reason=' ')
        self.check(1, 'bad "reclassified" entry')

    def test_a_reclassification_must_land_in_ops(self):
        ledger = self.reclassify()
        del ledger['ops'][SMALL]
        self.save(ledger)
        self.check(1, 'bad "reclassified" entry', f'{SMALL}: new Python file')

    def test_an_old_reclassification_buys_nothing_and_is_append_only(self):
        self.reclassify()
        self.commit('reclassify')
        self.base = self.git('rev-parse', 'HEAD').strip()
        ledger = self.ledger()
        del ledger['port'][BIG]
        ledger['ops'][BIG] = 'also not really'
        ledger['reclassified'].append(ledger['reclassified'][0])
        self.save(ledger)
        self.check(1, f'{BIG}: left "port"')
        ledger['reclassified'] = []
        self.save(ledger)
        self.check(1, '"reclassified" is append only')

    def raised(self, lines, kind):
        self.write(BIG, 100 + lines)
        ledger = self.ledger()
        ledger['port'][BIG] = 100 + lines
        ledger['raises'].append({'lines': lines, 'kind': kind, 'reason': 'measured: look fails'})
        self.save(ledger)

    def test_a_fix_may_add_40_lines(self):
        self.raised(40, 'fix')
        self.check(0)

    def test_a_fix_may_not_add_41_lines(self):
        self.raised(41, 'fix')
        self.check(1, 'cap is 40')

    def test_a_range_of_merges_is_not_one_change_the_cap_does_not_sum_them(self):
        # the canary's check runs on a base that is a release's seal (FROSTLINE_PORT_RANGE): each merge in between met the cap in its own
        # pr_check, and a raise still has to be written and bought line for line
        self.raised(200, 'fix')
        self.range = True
        self.check(0)
        ledger = self.ledger()
        ledger['port'][BIG] += 5   # a higher number the raises do not buy: still refused in a range
        self.save(ledger)
        self.write(BIG, 305)
        self.check(1, 'raises')

    def test_a_security_fix_has_no_cap_and_an_old_raise_buys_nothing(self):
        self.raised(60, 'security')
        self.check(0)
        self.commit('security fix')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.write(BIG, 161)
        ledger = self.ledger()
        ledger['port'][BIG] = 161
        self.save(ledger)
        self.check(1, 'with 0 lines of new "raises"')

    def test_removing_the_ledger_fails(self):
        (self.root / port_loc.LEDGER).unlink()
        self.check(1, 'was removed')

    def test_unknown_base_cannot_run(self):
        self.base = 'no-such-ref'
        self.check(2, 'no merge base')

    def test_report_counts_the_change_since_a_commit(self):
        (self.root / SMALL).unlink()
        self.write(BIG, 95)
        self.run_tool('--fix')
        code, out = self.run_tool('--since', self.base)
        self.assertEqual(code, 0, out)
        self.assertIn('PORT LOC 95, 1 files left', out)
        self.assertIn('110 -> 95 (-15), files 2 -> 1; PORT Python lines deleted 15, added 0', out)


if __name__ == '__main__':
    unittest.main()
