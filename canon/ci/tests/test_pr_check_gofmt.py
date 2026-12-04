"""pr_check's fast pre-check runs gofmt over the changed Go files (a formatting slip reached main through #2028): an unformatted
file fails it before any queue, vendored and deleted files are not read, and a missing toolchain is CANNOT RUN, never a pass."""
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

    def fast(self, changed):
        with patch.object(PC, 'changed_paths', return_value=changed), patch.object(PC, 'fast_tests', return_value=iter(())):
            return PC.fast_check([])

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
