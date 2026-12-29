"""The guard of the keychain's service (guards/securityd_init_guard.m) belongs to the services that were read, and never ends another."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent / 'guards/securityd_init_guard.m'


class SecuritydInitGuardTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_it_knows_the_services_of_both_versions(self):
        rule = SOURCE.read_text().split('/* known places (begin)', 1)[1].split('*/', 1)[1].split('/* known places (end) */', 1)[0]
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text('#include <stdio.h>\n' + rule + 'int main(void) { unsigned long at[] = {0x4d8b8, 0x40fb0, 0x4d8b0, 0x40fa8, 0};'
                           ' for (int i = 0; i < 5; i++) putchar(48 + known_place(at[i])); return 0; }\n')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            self.assertEqual(subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout, '11000')

    def test_an_unknown_service_goes_on_without_it(self):
        source = SOURCE.read_text()
        self.assertNotIn('exit(', source)
        install = source.split('static void install(void) {', 1)[1]
        self.assertLess(install.index('not installed'), install.index('method_setImplementation'))
        self.assertRegex(install, r'not one of those read\\n"\);return;')


if __name__ == '__main__':
    unittest.main()
