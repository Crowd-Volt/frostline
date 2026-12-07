"""The transport's host C tests: ring_test.c (iohid_ring.h's writer against the reader transcribed from the genuine consumer)
and codec_payload_test.c (iohid_codec_payload.h's copy bounds and nonce parsing), compiled with the host cc and run.

Both are plain C with no Apple header; each exits 0 only when every check held (asserts stay on: no -DNDEBUG)."""
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFLAGS = ['-O1', '-Wall', '-Wextra', '-Werror']


def build_and_run(source, *extra):
    with tempfile.TemporaryDirectory(prefix='iohid-host-c-') as tmp:
        exe = Path(tmp) / source.stem
        subprocess.run(['cc', *CFLAGS, '-o', str(exe), str(source), *extra], check=True, capture_output=True, text=True)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)


class HostCTests(unittest.TestCase):
    def test_ring_writer_against_the_genuine_reader(self):
        p = build_and_run(HERE / 'ring_test.c')
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        self.assertIn('"failures":0', p.stdout)

    def test_codec_payload_bounds_and_nonce_parsing(self):
        p = build_and_run(HERE / 'codec_payload_test.c')
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        self.assertIn('PASS', p.stdout)


if __name__ == '__main__':
    unittest.main()
