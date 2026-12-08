"""Tests of canon/ci/port_loc.py --ledgers (R2..R6 in report mode) on a throwaway repository."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import port_loc  # noqa: E402

GO_OK = port_loc.go_binary() is not None and (port_loc.GOCX / 'gocx/main.go').is_file()
BRANCHY = 'def branchy(x):\n' + ''.join(f'    if x == {i}:\n        return {i}\n' for i in range(16)) + '    return -1\n'
PRODUCT_PY = BRANCHY + '''
import os


def reads(doc, items):
    os.environ.get('FROSTLINE_FOO')
    doc['state'] = 'x'
    for item in items:
        try:
            item()
        except OSError:
            continue
    try:
        pass
    except ValueError:
        pass
    except KeyError:
        print('logged')
    return doc['state'], doc.get('state')
'''
GO = '''package svc

type Run struct {
	State   string
	Name    string
	Mode    Kind
	Verdict string
}

type Kind int

//nolint:errcheck,nilerr // a test
func (r *Run) Big(x int) map[string]any {
''' + ''.join(f'\tif x == {i} {{\n\t\treturn nil\n\t}}\n' for i in range(16)) + '''	return map[string]interface{}{"a": map[string]any{}}
}
'''
CATALOG = {'Verbs': {'up': {'grammar': {'arguments': [{'flags': ['--app', '-a']}, {'flags': ['-h', '--help']}]}},
                     'tap': {'grammar': {'arguments': [{'flags': ['--app']}, {'flags': ['--label']}]}},
                     '_hidden': {'grammar': {'arguments': [{'flags': ['--secret']}]}}}}


class Ledgers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git('init', '-q', '-b', 'main')
        self.write('canon/stack/tools/prod.py', PRODUCT_PY)
        self.write('canon/stack/tools/tests/test_prod_r12.py', BRANCHY)        # a test: no size, but a round-named file
        self.write('canon/stack/runner/launch.py', "ACCEPTED_TOKENS = frozenset({'nokbd', 'pace60'})\n"
                                                    "SERVICE_TOKENS = frozenset({'nolsd'})\nOTHER = {'notatoken'}\n")
        self.write('canon/valtools/c412/run.sh', 'FL_BAR=1 ./x\n')
        self.write('canon/valtools/tool.py', 'x = 1\n')
        self.write('tools/blob', b'\x7fELF\x02\x01\x01' + b'\0' * 64)
        self.write(port_loc.LEDGER, json.dumps({'port': {}, 'retired': [], 'ops': {'canon/stack/tools/prod.py': 'test'},
                                                'raises': []}))
        self.commit('tree')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                               '-c', 'commit.gpgsign=false', *args], check=True, capture_output=True, text=True).stdout

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_bytes(text if isinstance(text, bytes) else text.encode())

    def ledger(self, name):
        return json.loads((self.root / port_loc.LEDGERS[name]).read_text())

    def run_tool(self, *args, go=True):
        out = io.StringIO()
        with mock.patch.dict(os.environ, FROSTLINE_CLI_QUALITY_BASE=self.base), contextlib.redirect_stdout(out), \
                mock.patch.object(port_loc, 'go_binary', port_loc.go_binary if go else lambda: None):
            os.environ.pop('FROSTLINE_PORT_RANGE', None)
            code = port_loc.main(list(args), root=self.root)
        return code, out.getvalue()

    def write_go(self):
        self.write('canon/go/svc/run.go', GO)
        self.write('canon/go/api/wire/wire.go', 'package wire\n\nvar M = map[string]any{}\n')
        self.write('canon/go/schema/catalog_gen.go', 'package schema\n\nconst catalogJSON = ' +
                   json.dumps(json.dumps(CATALOG)) + '\n')

    def baseline(self):
        code, out = self.run_tool('--ledgers', '--fix')
        self.assertEqual(code, 0, out)
        self.commit('baseline')
        self.base = self.git('rev-parse', 'HEAD').strip()
        return out

    def test_python_and_repo_counts(self):
        out = self.baseline()
        self.assertIn('R2 SIZE (report mode): files', out)
        size = self.ledger('R2 SIZE')
        self.assertEqual(size['files']['canon/stack/tools/prod.py'], [PRODUCT_PY.count('\n'), 16 + 1 + 3])
        self.assertNotIn('canon/stack/tools/tests/test_prod_r12.py', size['files'])
        self.assertEqual(size['functions']['canon/stack/tools/prod.py:branchy'], 17)
        switches = self.ledger('R3 SWITCH')
        self.assertEqual(sorted(switches['env']), ['FROSTLINE_FOO'])     # FL_BAR is set in a lab tool, not read by product code
        self.assertEqual(switches['env']['FROSTLINE_FOO'], {'owner': 'unowned', 'default': None, 'set_by': [], 'expires': None})
        self.assertEqual(sorted(switches['tokens']), ['nokbd', 'nolsd', 'pace60'])
        self.assertEqual(self.ledger('R4 STATE-STRING')['state_reads'], {'canon/stack/tools/prod.py': 2})
        self.assertEqual(self.ledger('R5 WAIVER')['swallowed'], {'canon/stack/tools/prod.py': 2})
        repo = self.ledger('R6 REPO')
        self.assertEqual(repo['binaries'], ['tools/blob'])
        self.assertEqual(repo['round_tests'], ['canon/stack/tools/tests/test_prod_r12.py'])
        self.assertEqual(repo['valtools'], ['c412', 'tool.py'])

    @unittest.skipUnless(GO_OK, 'needs go (on PATH or the Go gate\'s cached toolchain) and canon/go/tools/gocx (absent from the public tree)')
    def test_go_counts(self):
        self.write_go()
        self.baseline()
        self.assertEqual(sorted(self.ledger('R3 SWITCH')['flags']), ['--app', '--label'])   # public verbs; not --help
        self.assertEqual(self.ledger('R2 SIZE')['files']['canon/go/svc/run.go'], [GO.count('\n'), 16])
        self.assertEqual(self.ledger('R2 SIZE')['functions']['canon/go/svc/run.go:Run.Big'], 17)
        state = self.ledger('R4 STATE-STRING')
        self.assertEqual(state['fields'], {'canon/go/svc/run.go': 2})
        self.assertEqual(state['maps'], {'canon/go/svc/run.go': 3})             # api/wire is the codec's place
        self.assertEqual(self.ledger('R5 WAIVER')['nolint'], {'canon/go/svc/run.go': 2})
        code, out = self.run_tool('--ledgers', go=False)       # Go unmeasured: its recorded entries are left out, not "shrunk"
        self.assertEqual(code, 0, out)
        self.assertIn('R2 Go: cannot measure (no go)', out)
        self.assertIn('fields 0 (baseline 0, +0); maps 0 (baseline 0, +0)', out)

    def test_without_go_it_says_so_and_fix_refuses(self):
        self.write_go()
        code, out = self.run_tool('--ledgers', '--fix', go=False)
        self.assertEqual(code, 2, out)
        self.assertIn('R2 Go: cannot measure (no go)', out)
        self.assertFalse((self.root / port_loc.LEDGERS['R2 SIZE']).exists())

    def test_report_mode_never_changes_an_exit_code(self):
        self.assertEqual(self.run_tool('--ledgers'), (0, 'ledgers (report mode): not applicable, this tree has none of ' +
                                                      ' '.join(port_loc.LEDGERS.values()) + '\n'))
        self.baseline()
        check_before = self.run_tool('--check')
        self.write('canon/stack/tools/prod.py', PRODUCT_PY + BRANCHY.replace('branchy', 'more') +
                   "os.environ['FROSTLINE_NEW'] = '1'\n")
        self.write('canon/go/svc/bin2', b'\xcf\xfa\xed\xfe' + b'\0' * 16)
        self.write('canon/stack/tools/tests/test_thing_review9.py', 'x = 1\n')
        self.write('canon/valtools/lab9-new/x.sh', 'true\n')
        code, out = self.run_tool('--ledgers')
        self.assertEqual(code, 0, out)
        for text in ('R2 SIZE (report mode)', 'canon/stack/tools/prod.py:more +17', 'env 2 (baseline 1, +1)',
                     'binaries 2 (baseline 1, +1)', 'round_tests 2 (baseline 1, +1)', 'valtools 3 (baseline 2, +1)'):
            self.assertIn(text, out)
        self.assertEqual(self.run_tool('--check'), check_before)     # R1 PORT: same exit code, same words
        self.assertEqual(check_before[0], 0, check_before[1])

    def test_fix_lowers_and_never_raises(self):
        self.baseline()
        self.write('canon/stack/tools/prod.py', PRODUCT_PY.replace(BRANCHY, BRANCHY.replace('return -1', 'return -1\n\n\n')))
        self.write('canon/stack/tools/new.py', BRANCHY)
        (self.root / 'tools/blob').unlink()
        self.assertEqual(self.run_tool('--ledgers', '--fix')[0], 0)
        size = self.ledger('R2 SIZE')
        self.assertEqual(size['files']['canon/stack/tools/prod.py'], [PRODUCT_PY.count('\n'), 20])   # not raised
        self.assertNotIn('canon/stack/tools/new.py', size['files'])                                   # not added
        self.assertNotIn('canon/stack/tools/new.py:branchy', size['functions'])
        self.assertEqual(self.ledger('R6 REPO')['binaries'], [])                                       # lowered
        self.write('canon/stack/tools/prod.py', 'x = 1\n')
        self.assertEqual(self.run_tool('--ledgers', '--fix')[0], 0)
        size = self.ledger('R2 SIZE')
        self.assertEqual(size['files']['canon/stack/tools/prod.py'], [1, 0])
        self.assertNotIn('canon/stack/tools/prod.py:branchy', size['functions'])
        self.assertEqual(self.ledger('R3 SWITCH')['env'], {})

    def test_raises_are_append_only_and_a_raise_needs_one(self):
        self.baseline()
        size = self.ledger('R2 SIZE')
        size['raises'] = [{'key': 'canon/stack/tools/prod.py', 'reason': 'waits on the deletion of frostline_doctor.py'}]
        size['files']['canon/stack/tools/prod.py'][0] += 5
        size['functions']['canon/stack/tools/prod.py:branchy'] += 1
        self.write(port_loc.LEDGERS['R2 SIZE'], json.dumps(size))
        switches = self.ledger('R3 SWITCH')
        switches['env']['FROSTLINE_NEW'] = {'owner': 'unowned', 'default': None, 'set_by': [], 'expires': None}
        self.write(port_loc.LEDGERS['R3 SWITCH'], json.dumps(switches))
        code, out = self.run_tool('--ledgers')
        self.assertEqual(code, 0, out)
        self.assertNotIn('would fail: files canon/stack/tools/prod.py', out)
        self.assertIn('would fail: functions canon/stack/tools/prod.py:branchy: raised without a "raises" entry', out)
        self.assertIn('would fail: env FROSTLINE_NEW: raised without a "raises" entry', out)
        self.assertIn('would fail: env FROSTLINE_NEW: a new switch needs an owner and an expiry date', out)
        self.commit('a raise')
        self.base = self.git('rev-parse', 'HEAD').strip()
        size['raises'] = []
        self.write(port_loc.LEDGERS['R2 SIZE'], json.dumps(size))
        code, out = self.run_tool('--ledgers')
        self.assertEqual(code, 0, out)
        self.assertIn('would fail: "raises" is append only', out)

    def test_a_malformed_ledger_is_said_and_never_fails_report_mode(self):
        self.baseline()
        size = self.ledger('R2 SIZE')
        size['files'] = None                                                      # a null section
        self.write(port_loc.LEDGERS['R2 SIZE'], json.dumps(size))
        switches = self.ledger('R3 SWITCH')
        switches['env']['FROSTLINE_NEW'] = 'me'                                   # a switch entry that is not an object
        self.write(port_loc.LEDGERS['R3 SWITCH'], json.dumps(switches))
        self.write(port_loc.LEDGERS['R5 WAIVER'], '[]')                           # not an object at all
        self.write(port_loc.LEDGERS['R6 REPO'], '{"binaries": [')                 # not JSON
        code, out = self.run_tool('--ledgers')
        self.assertEqual(code, 0, out)
        self.assertNotIn('Traceback', out)
        for name in ('R2 SIZE', 'R3 SWITCH', 'R5 WAIVER', 'R6 REPO'):
            self.assertIn(f'{name} (report mode): ledger unreadable, {port_loc.LEDGERS[name]}', out)
        self.assertIn('R4 STATE-STRING (report mode): fields', out)               # the readable one is still reported
        code, out = self.run_tool('--ledgers', '--fix')
        self.assertEqual(code, 2, out)                                            # --fix cannot lower what it cannot read
        self.assertEqual(json.loads((self.root / port_loc.LEDGERS['R5 WAIVER']).read_text()), [])

    def test_the_pinned_go_comes_before_an_older_go_on_path(self):
        if not (port_loc.GOCX / 'go.mod').is_file():
            self.skipTest('needs canon/go/tools/go.mod (absent from the public tree)')
        pin = re.search(r'^go (\S+)', (port_loc.GOCX / 'go.mod').read_text(), re.M).group(1)
        for path in (f'cache/frostline-go-gate/go{pin}-linux-amd64/bin/go', 'path/go'):
            self.write(path, '#!/bin/sh\n')
            (self.root / path).chmod(0o755)
        with mock.patch.dict(os.environ, XDG_CACHE_HOME=str(self.root / 'cache'), PATH=str(self.root / 'path')):
            self.assertEqual(port_loc.go_binary(), str(self.root / f'cache/frostline-go-gate/go{pin}-linux-amd64/bin/go'))
            (self.root / f'cache/frostline-go-gate/go{pin}-linux-amd64/bin/go').unlink()
            self.assertEqual(port_loc.go_binary(), str(self.root / 'path/go'))      # no pinned one cached: PATH's


if __name__ == '__main__':
    unittest.main()
