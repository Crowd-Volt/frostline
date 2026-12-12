"""lab 4 L4-0209: a staged copy of a read-only system app (Settings: 0555 directories) is removed whole, and dead stagers'
.stage-PID leftovers go too; nothing outside the staged tree changes mode.
Run: python3 -m unittest canon/stack/tools/tests/test_stage_rmtree.py"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

_kit = tempfile.TemporaryDirectory()
os.environ['FROSTLINE_HOME'] = _kit.name
os.environ['FROSTLINE_STATE'] = _kit.name
sys.dont_write_bytecode = True
_argv, sys.argv = sys.argv, ['frostline.py']
spec = importlib.util.spec_from_file_location('frostline_t209', Path(__file__).resolve().parents[1] / 'frostline_core.py')
F = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F)
sys.argv = _argv


def readonly_app(root):
    app = Path(root) / 'expanded' / 'Preferences.app'
    (app / 'en.lproj').mkdir(parents=True)
    (app / 'en.lproj' / 'Localizable-AgeBasedAccountSupport.strings').write_text('x')
    (app / 'Info.plist').write_text('x')
    os.symlink('Info.plist', app / 'link')
    for d in (app / 'en.lproj', app):
        os.chmod(d, 0o555)
    return app


class StageRmtree(unittest.TestCase):
    def test_readonly_tree_and_dead_leftovers(self):
        with tempfile.TemporaryDirectory() as t:
            apps = Path(t) / 'frostline-apps'
            apps.mkdir()
            outside = Path(t) / 'outside'
            outside.mkdir(mode=0o755)
            F.APPS = apps
            d = apps / 'com.apple.Preferences-ffea0fc3946d'
            readonly_app(d)
            dead = apps / '.stage-999999999-7'
            readonly_app(dead)
            ino = F.SS.pidfs_inode(os.getppid())
            assert ino is not None
            live = apps / f'.stage-{os.getppid()}-{ino}'   # a live stager's copy stays (judged by pidfd: #2134 B')
            live.mkdir()
            reused = apps / f'.stage-{os.getppid()}-{ino + 1}'   # its pid names another task now
            reused.mkdir()
            older = apps / f'.stage-{os.getppid()}'   # a name from before the inode: no live stager of this kit
            older.mkdir()
            apps_mode = apps.stat().st_mode
            F.rmtree_staged(d)
            self.assertFalse(d.exists())
            self.assertFalse(dead.exists())
            self.assertTrue(live.exists())
            self.assertFalse(reused.exists())
            self.assertFalse(older.exists())
            self.assertEqual(outside.stat().st_mode & 0o777, 0o755)
            self.assertEqual(apps.stat().st_mode, apps_mode)

    def test_refusal_outside_is_raised(self):
        with tempfile.TemporaryDirectory() as t:
            F.APPS = Path(t)
            with self.assertRaises(FileNotFoundError):
                F.rmtree_staged(Path(t) / 'missing')


if __name__ == '__main__':
    unittest.main()
