"""lab 3 v126: launch.py screen_scale_auto (the scale apps are told by default) on fake bundles. Host-only; nothing is launched."""
import importlib.util
import plistlib
import struct
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


def macho(load_paths=(), extra=b''):
    """a minimal arm64 Mach-O with one LC_LOAD_DYLIB per path, padded past _image_links' 4096-byte floor"""
    cmds = b''
    for p in load_paths:
        name = p.encode() + b'\x00'
        size = (24 + len(name) + 7) & ~7
        cmds += struct.pack('<IIIIII', 0xc, size, 24, 0, 0, 0) + name.ljust(size - 24, b'\x00')
    head = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 2, len(load_paths), len(cmds), 0, 0)
    return (head + cmds + extra).ljust(8192, b'\x00')


def bundle(root, exe_bytes=None, flutter=False):
    app = Path(root) / 'X.app'
    app.mkdir()
    (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'X'}))
    (app / 'X').write_bytes(exe_bytes if exe_bytes is not None else macho(['/usr/lib/libSystem.B.dylib']))
    if flutter:
        f = app / 'Frameworks/Flutter.framework'
        f.mkdir(parents=True)
        (f / 'Flutter').write_bytes(macho())
    return app


class ScreenScaleAuto(unittest.TestCase):
    def test_uikit_app_is_3x(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(launch.screen_scale_auto(bundle(d))[0], 3)

    def test_flutter_is_1x(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(launch.screen_scale_auto(bundle(d, flutter=True))[0], 1)

    def test_metal_device_import_stays_3x(self):
        with tempfile.TemporaryDirectory() as d:
            s, why = launch.screen_scale_auto(bundle(d, macho(extra=b'\x00_MTLCreateSystemDefaultDevice\x00')))
            self.assertEqual(s, 3, why)

    def test_scenekit_link_stays_3x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/SceneKit.framework/SceneKit'])
            self.assertEqual(launch.screen_scale_auto(bundle(d, exe))[0], 3)

    def test_spritekit_link_is_1x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/SpriteKit.framework/SpriteKit'])
            s, why = launch.screen_scale_auto(bundle(d, exe))
            self.assertEqual(s, 1, why)
            self.assertIn('SpriteKit', why)

    def test_games_category_is_1x(self):
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d)
            (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'X', 'LSApplicationCategoryType': 'public.app-category.puzzle-games'}))
            self.assertEqual(launch.screen_scale_auto(app)[0], 1)

    def test_mapkit_link_stays_3x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/MapKit.framework/MapKit'])
            self.assertEqual(launch.screen_scale_auto(bundle(d, exe))[0], 3)

    def test_embedded_framework_metal_stays_3x(self):
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d)
            fw = app / 'Frameworks/WebRTC.framework'
            fw.mkdir(parents=True)
            (fw / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'WebRTC'}))
            (fw / 'WebRTC').write_bytes(macho(extra=b'\x00_MTLCreateSystemDefaultDevice\x00'))
            self.assertEqual(launch.screen_scale_auto(app)[0], 3)


if __name__ == '__main__':
    unittest.main()
