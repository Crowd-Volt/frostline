"""tooling lane: a launch that fails because the launcher itself gave up says the launcher's last line (it was only in
RUN/run/launch.stderr, which the caller cannot read). Run: python3 -m unittest canon/stack/tools/tests/test_launch_failed_why.py"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-lfw-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class Why(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name)
        (self.run / 'run').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_last_line_of_the_launcher(self):   # MEASURED lab-clean1, sealed 4.37.4, up --minutes 30
        (self.run / 'run' / 'launch.stderr').write_text(
            'usage: launch.py [-h] ...\n                 [--xct XCT] [--log LOG] [--cache]\n'
            'launch.py: error: argument --app-seconds: invalid choice: 1800 (choose from 600, 1380, 3600, 86400)\n\n')
        self.assertEqual(F.launcher_last_line(self.run),
                         'launch.py: error: argument --app-seconds: invalid choice: 1800 (choose from 600, 1380, 3600, 86400)')

    def test_nothing_written_or_no_file(self):
        self.assertIsNone(F.launcher_last_line(self.run))
        (self.run / 'run' / 'launch.stderr').write_text('\n\n')
        self.assertIsNone(F.launcher_last_line(self.run))

    def test_cut_and_scrubbed(self):
        (self.run / 'run' / 'launch.stderr').write_text('x' * 5000 + '\nerror: password=hunter2-secret-value rejected ' + 'y' * 900 + '\n')
        line = F.launcher_last_line(self.run)
        self.assertLessEqual(len(line), 300)
        self.assertNotIn('hunter2', line)

    def test_the_supervisor_adds_it_to_the_reason(self):
        src = (HERE / 'frostline_core.py').read_text()
        self.assertIn("reason += ': the launcher said: ' + why", src)


if __name__ == '__main__':
    unittest.main()
