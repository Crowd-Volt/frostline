"""lab 4 L4-0189 (dogfood 4.34 #10/#5): users see STATE/launch/r/... (a relative symlink to the runner's internal
STATE/<the run-record directory>, which stays where it is: lab records live there), every printed path is rewritten to it, and both
spellings resolve to the same files. Also: `record --video` without ffmpeg says so and names the install command.
Run: python3 -m unittest canon/stack/tools/tests/test_launch_alias.py"""
from _scratch import scratch_dir
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from _names import STATE_RUN_DIR

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
spec = importlib.util.spec_from_file_location('frostline_cli_alias', Path(__file__).resolve().parents[1] / 'frostline.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)


class LaunchAlias(unittest.TestCase):
    def setUp(self):
        self.r = Path(scratch_dir(self.addCleanup))
        self.run = self.r / STATE_RUN_DIR / 'r/20261031T113315Z-9c74'
        self.run.mkdir(parents=True)
        (self.run / 'stderr.log').write_text('x')

    def test_alias_is_made_once_and_resolves_to_the_same_files(self):
        a = fl.launch_alias(self.r)
        self.assertEqual(a, (str(self.r / STATE_RUN_DIR), str(self.r / 'launch')))
        self.assertEqual(os.readlink(self.r / 'launch'), STATE_RUN_DIR)   # relative: survives a moved state dir
        self.assertEqual((self.r / 'launch/r/20261031T113315Z-9c74/stderr.log').read_text(), 'x')
        self.assertTrue(self.run.is_dir())   # the internal directory and its records are untouched
        self.assertEqual(fl.launch_alias(self.r), a)

    def test_paths_are_rewritten_everywhere_in_the_object(self):
        a = fl.launch_alias(self.r)
        src = str(self.run / 'stderr.log')
        o = fl.public_paths({'log': src, 'runs': [src, 7], 'nested': {'d': str(self.r / STATE_RUN_DIR)},
                             'message': 'see %s' % src, 'other': STATE_RUN_DIR + 'er'}, a)
        want = str(self.r / 'launch/r/20261031T113315Z-9c74/stderr.log')
        self.assertEqual(o['log'], want)
        self.assertEqual(o['runs'], [want, 7])
        self.assertEqual(o['nested']['d'], str(self.r / 'launch'))
        self.assertEqual(o['message'], 'see ' + want)
        self.assertEqual(o['other'], STATE_RUN_DIR + 'er')

    def test_off_switch_and_a_foreign_launch_entry(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_NEUTRAL_PATHS': '0'}):
            self.assertIsNone(fl.launch_alias(self.r))
        (self.r / 'launch').mkdir()   # something else already named launch: left alone, nothing rewritten
        self.assertIsNone(fl.launch_alias(self.r))
        self.assertTrue((self.r / 'launch').is_dir() and not (self.r / 'launch').is_symlink())

    def test_no_internal_dir_no_alias(self):
        self.assertIsNone(fl.launch_alias(Path(scratch_dir(self.addCleanup))))


class RecordVideoMessage(unittest.TestCase):
    def test_human_lines_name_the_fix(self):
        import frostline_human as H
        import frostline_ui as U
        ui = U.UI(json_out=False)
        lines = H.render(ui, 'record', {'ok': True, 'kept': 365, 'fps': 41.0, 'out': '/home/u/take', 'video': None,
                                        'video_wanted': True, 'why': 'ffmpeg is not installed, so there is no video.mkv',
                                        'next': fl.FFMPEG_INSTALL})
        text = '\n'.join(lines)
        self.assertIn('365 frames', text)
        self.assertIn('ffmpeg is not installed', text)
        self.assertIn('sudo apt install ffmpeg', text)
        ok = '\n'.join(H.render(ui, 'record', {'ok': True, 'kept': 3, 'out': '/t', 'video': '/t/video.mkv', 'video_wanted': True}))
        self.assertIn('/t/video.mkv', ok)
        self.assertNotIn('ffmpeg', ok)


if __name__ == '__main__':
    unittest.main()
