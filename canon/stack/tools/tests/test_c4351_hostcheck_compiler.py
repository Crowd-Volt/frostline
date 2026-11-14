"""canon4.35.1: doctor's compiler check does not fail when the kit carries the prebuilt DNS-SD daemon (root: team box, no gcc)."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_hostcheck as HC   # noqa: E402


def compiler(home, which):
    cfg = types.SimpleNamespace(state=str(home / 'state'), cache=str(home / 'cache'), stack=str(home / 'stack'), installed=False)
    with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(home)}), mock.patch.object(HC.shutil, 'which', which), \
            mock.patch.object(HC.subprocess, 'run', side_effect=OSError('no subprocess in this test')):
        try:
            checks = HC.run(cfg)['checks']
        except OSError:
            raise unittest.SkipTest('hostcheck needs a subprocess before the compiler check on this host')
    return next(c for c in checks if c['name'] == 'compiler')


class CompilerCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / 'state').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_gcc_present(self):
        self.assertEqual(compiler(self.home, lambda n: '/usr/bin/gcc')['status'], 'ok')

    def test_no_gcc_with_kit_template_is_ok(self):
        t = self.home / 'prebuilt-dnssd' / ('a' * 64)
        t.mkdir(parents=True)
        (t / 'template.json').write_text('{}')
        c = compiler(self.home, lambda n: None)
        self.assertEqual(c['status'], 'ok')
        self.assertIn('prebuilt', str(c))

    def test_no_gcc_no_template_fails_with_the_package(self):
        c = compiler(self.home, lambda n: None)
        self.assertEqual(c['status'], 'fail')
        self.assertIn('build-essential', str(c))


if __name__ == '__main__':
    unittest.main()
