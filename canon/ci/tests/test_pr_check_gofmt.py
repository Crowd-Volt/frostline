"""pr_check's fast pre-check runs gofmt over the changed Go files (a formatting slip reached main through #2028): an unformatted
file fails it before any queue, vendored and deleted files are not read, and a missing toolchain is CANNOT RUN, never a pass. Then
golangci-lint over the packages those files belong to (a refused test global reached main through #2687): a refusal fails the fast
check, a linter that cannot run is CANNOT RUN, and a change with no Go file runs no linter."""
import importlib.util
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pr_check_gofmt_under_test', CI / 'pr_check.py')
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

# A stand-in for the pinned toolchain's gofmt: `-l -- FILES` names each file that holds BADFMT, and a file that holds BADSYNTAX is
# a parse error (stderr, exit 2), as gofmt answers.
FAKE_GOFMT = """#!/bin/sh
shift 2
rc=0
for f in "$@"; do
  echo "$f" >> "$GOFMT_ASKED"
  if grep -q BADSYNTAX "$f"; then echo "$f:1:1: expected 'package'" >&2; rc=2
  elif grep -q BADFMT "$f"; then echo "$f"; fi
done
exit $rc
"""


class GofmtCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'bin').mkdir()
        gofmt = self.root / 'bin/gofmt'
        gofmt.write_text(FAKE_GOFMT)
        gofmt.chmod(gofmt.stat().st_mode | stat.S_IXUSR)
        self.asked = self.root / 'asked'
        self.asked.touch()
        tools = SimpleNamespace(cache_dir=lambda env: self.root, toolchain=lambda cache: cache / 'bin')
        for patcher in (patch.object(PC, 'REPO', self.root), patch.object(PC, 'go_tools', return_value=tools),
                        patch.dict(os.environ, {'GOFMT_ASKED': str(self.asked)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.said = []
        say = patch.object(PC, 'say', side_effect=self.said.append)
        say.start()
        self.addCleanup(say.stop)

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def fast(self, changed, lint_rc=0):
        self.linted = []

        def lint(files):
            self.linted.append(files)
            return lint_rc
        with patch.object(PC, 'changed_paths', return_value=changed), patch.object(PC, 'fast_selection', return_value=([], {})), \
                patch.object(PC, 'fast_go_lint', side_effect=lint):
            return PC.fast_check([])

    def test_the_changed_go_files_are_linted_and_a_refusal_fails_the_fast_check(self):
        self.write('canon/go/a/ok.go', 'package a\n')
        self.write('canon/go/a/ok_test.go', 'package a\n')
        self.assertEqual(self.fast(['canon/go/a/ok.go', 'canon/go/a/ok_test.go', 'notes.md'], lint_rc=1), 1)
        self.assertEqual(self.linted, [['canon/go/a/ok.go', 'canon/go/a/ok_test.go']])
        self.assertTrue(self.said[-1].startswith('PR-CHECK FAIL fast'), self.said)
        self.assertEqual(self.fast(['canon/go/a/ok_test.go'], lint_rc=2), 2)
        self.assertEqual(self.fast(['notes.md'], lint_rc=1), 0)
        self.assertEqual(self.linted, [])

    def test_the_lint_step_says_what_the_linter_said_and_cannot_run_is_never_a_pass(self):
        refused = SimpleNamespace(returncode=1, stdout='a/x_test.go:3:5: g is a global variable (gochecknoglobals)\n', stderr='')
        with patch.object(PC.subprocess, 'run', return_value=refused) as run, patch('builtins.print') as printed:
            self.assertEqual(PC.fast_go_lint(['canon/go/a/x_test.go']), 1)
        self.assertEqual(run.call_args.args[0][1:], [str(self.root / 'canon/go/tools/check.py'), 'packages', 'canon/go/a/x_test.go'])
        self.assertIn('PR-CHECK FAIL fast golangci-lint', self.said)
        self.assertIn('gochecknoglobals', printed.call_args.args[0])
        for error in (PC.subprocess.TimeoutExpired('check.py', 1), OSError('no python')):
            with patch.object(PC.subprocess, 'run', side_effect=error):
                self.assertEqual(PC.fast_go_lint(['canon/go/a/x_test.go']), 2)
            self.assertIn('CANNOT RUN', self.said[-1])

    def test_an_unformatted_changed_go_file_fails_the_fast_check_and_names_it(self):
        self.write('canon/go/a/ok.go', 'package a\n')
        self.write('canon/go/a/bad.go', 'package a // BADFMT\n')
        self.assertEqual(self.fast(['canon/go/a/ok.go', 'canon/go/a/bad.go']), 1)
        self.assertIn('PR-CHECK FAIL fast gofmt: canon/go/a/bad.go', self.said)
        self.assertIn('  fix: gofmt -w canon/go/a/bad.go', self.said)

    def test_only_changed_go_files_outside_vendor_that_still_exist_are_read(self):
        self.write('canon/go/a/ok.go', 'package a\n')
        self.write('canon/go/vendor/x/y.go', 'package y // BADFMT\n')
        self.write('canon/stack/tools/goru-worker/vendor/z.go', 'package z // BADFMT\n')
        self.write('notes.md', 'BADFMT\n')
        changed = ['canon/go/a/ok.go', 'canon/go/vendor/x/y.go', 'canon/stack/tools/goru-worker/vendor/z.go', 'notes.md',
                   'canon/go/a/deleted.go']
        self.assertEqual(self.fast(changed), 0)
        self.assertEqual(self.asked.read_text().split(), ['canon/go/a/ok.go'])
        self.assertEqual(self.fast(['notes.md']), 0)  # no Go file: gofmt is not run at all
        self.assertEqual(self.asked.read_text().split(), ['canon/go/a/ok.go'])

    def test_a_file_gofmt_cannot_parse_fails_with_its_words(self):
        self.write('canon/go/a/broken.go', 'BADSYNTAX\n')
        self.assertEqual(PC.gofmt_check(['canon/go/a/broken.go'], time.monotonic() + 15), 1)
        self.assertTrue(self.said[0].startswith('PR-CHECK FAIL fast gofmt: canon/go/a/broken.go:1:1'), self.said)

    def test_no_toolchain_is_cannot_run_never_a_pass(self):
        self.write('canon/go/a/ok.go', 'package a\n')
        broken = SimpleNamespace(cache_dir=lambda env: self.root, toolchain=lambda cache: (_ for _ in ()).throw(OSError('offline')))
        with patch.object(PC, 'go_tools', return_value=broken):
            self.assertEqual(PC.gofmt_check(['canon/go/a/ok.go'], time.monotonic() + 15), 2)
        self.assertIn('CANNOT RUN', self.said[0])
        (self.root / 'bin/gofmt').unlink()
        self.assertEqual(PC.gofmt_check(['canon/go/a/ok.go'], time.monotonic() + 15), 2)


if __name__ == '__main__':
    unittest.main()
