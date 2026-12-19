"""edge (review/edge) is a Go module of its own: its vet and unit tests run with the review suite."""
from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'edge'
# pr_check gives each job its own HOME, inside the check's 1 GB scratch: without this the standard library (race-built and plain)
# is built again into it in every check. The account's own Go build cache is the one the Go gate fills (and pool_janitor.py trims).
GOCACHE = os.environ.get('GOCACHE') or str(Path(pwd.getpwuid(os.getuid()).pw_dir) / '.cache/go-build')
GO_ENV = {'GOFLAGS': '-mod=mod', 'GOTOOLCHAIN': 'local', 'GOWORK': 'off', 'GOCACHE': GOCACHE}


@unittest.skipUnless(shutil.which('go'), 'edge is built with Go')
class EdgeTests(unittest.TestCase):
    def go(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, **GO_ENV}
        return subprocess.run(['go', *args], cwd=SRC, env=env, capture_output=True, text=True, timeout=600)

    def test_gofmt_vet_and_unit_tests_pass(self):
        unformatted = subprocess.run(['gofmt', '-l', '.'], cwd=SRC, capture_output=True, text=True, timeout=60)
        self.assertEqual(unformatted.stdout.strip(), '', 'run gofmt -w in review/edge')
        vet = self.go('vet', './...')
        self.assertEqual(vet.returncode, 0, vet.stderr[-2000:])
        test = self.go('test', '-race', '-count=1', './...')
        self.assertEqual(test.returncode, 0, (test.stdout + test.stderr)[-4000:])

    def test_the_canvas_servers_plain_frame_is_a_jpeg_the_edge_decodes(self):
        """a held screen's picture (live.py plain_jpeg) goes through the edge's tiles, which decode it with image/jpeg: every
        size and grey must decode to exactly that size and grey"""
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location('live_plain', SRC.parent / 'live' / 'live.py')
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        cases = [(1179, 2556, 28), (13, 9, 200), (8, 8, 128), (1, 1, 0), (402, 874, 255), (17, 33, 127)]
        with tempfile.TemporaryDirectory() as d:
            for i, (w, h, level) in enumerate(cases):
                Path(d, '%d.jpg' % i).write_bytes(live.plain_jpeg(w, h, level))
            Path(d, 'go.mod').write_text('module plain\n\ngo 1.25\n')
            Path(d, 'main.go').write_text(PLAIN_CHECK)
            env = {**os.environ, **GO_ENV}
            run = subprocess.run(['go', 'run', '.', *('%d.jpg' % i for i in range(len(cases)))], cwd=d, env=env,
                                 capture_output=True, text=True, timeout=600)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        self.assertEqual(run.stdout.split('\n')[:len(cases)], ['%d %d %d %d' % (w, h, v, v) for w, h, v in cases])
        for bad in ((0, 5), (5, 0), (live.PLAIN_MOST + 1, 5)):
            with self.assertRaises(ValueError):
                live.plain_jpeg(*bad)


# decodes each JPEG named and prints its width, height and lowest and highest grey
PLAIN_CHECK = """package main

import (
	"fmt"
	"image/jpeg"
	"os"
)

func main() {
	for _, p := range os.Args[1:] {
		f, err := os.Open(p)
		if err != nil {
			panic(err)
		}
		m, err := jpeg.Decode(f)
		if err != nil {
			panic(p + ": " + err.Error())
		}
		b := m.Bounds()
		lo, hi := 256, -1
		for y := b.Min.Y; y < b.Max.Y; y++ {
			for x := b.Min.X; x < b.Max.X; x++ {
				r, _, _, _ := m.At(x, y).RGBA()
				lo, hi = min(lo, int(r>>8)), max(hi, int(r>>8))
			}
		}
		fmt.Println(b.Dx(), b.Dy(), lo, hi)
	}
}
"""


if __name__ == '__main__':
    unittest.main()
