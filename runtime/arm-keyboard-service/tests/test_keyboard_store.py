"""keyboard_store_test.c, the host C test of keyboard_store.c (the keyboard service's source registry and its reader that
stops at close), compiled with the host cc and run. Plain C and pthreads; it exits 0 only when every assert held (no -DNDEBUG)."""
import subprocess
import tempfile
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1]


class KeyboardStoreTests(unittest.TestCase):
    def test_keyboard_store_host_test_passes(self):
        with tempfile.TemporaryDirectory(prefix='keyboard-store-') as tmp:
            exe = Path(tmp) / 'keyboard_store_test'
            subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-pthread', '-o', str(exe),
                            str(SERVICE / 'keyboard_store_test.c'), str(SERVICE / 'keyboard_store.c')],
                           check=True, capture_output=True, text=True)
            p = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])


if __name__ == '__main__':
    unittest.main()
