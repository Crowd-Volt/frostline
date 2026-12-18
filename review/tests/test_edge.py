"""edge (review/edge) is a Go module of its own: its vet and unit tests run with the review suite."""
from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'edge'


@unittest.skipUnless(shutil.which('go'), 'edge is built with Go')
class EdgeTests(unittest.TestCase):
    def go(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, 'GOFLAGS': '-mod=mod', 'GOTOOLCHAIN': 'local', 'GOWORK': 'off'}
        return subprocess.run(['go', *args], cwd=SRC, env=env, capture_output=True, text=True, timeout=600)

    def test_gofmt_vet_and_unit_tests_pass(self):
        unformatted = subprocess.run(['gofmt', '-l', '.'], cwd=SRC, capture_output=True, text=True, timeout=60)
        self.assertEqual(unformatted.stdout.strip(), '', 'run gofmt -w in review/edge')
        vet = self.go('vet', './...')
        self.assertEqual(vet.returncode, 0, vet.stderr[-2000:])
        test = self.go('test', '-race', '-count=1', './...')
        self.assertEqual(test.returncode, 0, (test.stdout + test.stderr)[-4000:])


if __name__ == '__main__':
    unittest.main()
