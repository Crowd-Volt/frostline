"""Which extensions of ExtensionKit DisplayHost starts by itself (runningboard_stub.m, rb_ext_launch): those that never draw, and the
photo picker."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'runningboard_stub.m'
DRAW_NOTHING = ('com.apple.fileprovider-nonui', 'com.apple.AudioUnit-Speech', 'com.apple.quicklook.thumbnail', 'com.apple.quicklook.thumbnail.secure')
PICKER = 'com.apple.mobileslideshow.photo-picker'
STAY_AS_THEY_ARE = ('com.apple.quicklook.preview', 'com.apple.AudioUnit-UI', 'com.apple.AudioUnit',
                    'com.apple.quicklook.thumbnail.secure.more', 'com.apple.share-services', '-nonui', '')


class ExtensionPointsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_engines_start_and_the_rest_keeps_its_answer(self):
        rule = SOURCE.read_text().split('/* point rule (begin)', 1)[1].split('*/', 1)[1].split('/* point rule (end) */', 1)[0]
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text('#include <stdio.h>\n#include <string.h>\n' + rule
                           + 'int main(int n, char **a) { for (int i = 1; i < n; i++) putchar(\'0\' + rb_ext_point_draws_nothing(a[i]) + rb_ext_point_starts(a[i])); return 0; }\n')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            out = subprocess.run([str(exe), *DRAW_NOTHING, PICKER, *STAY_AS_THEY_ARE], capture_output=True, text=True, timeout=30, check=True).stdout
        self.assertEqual(out, '2' * len(DRAW_NOTHING) + '1' + '0' * len(STAY_AS_THEY_ARE))


if __name__ == '__main__':
    unittest.main()
