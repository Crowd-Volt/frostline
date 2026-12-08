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

    def test_games_category_alone_is_3x(self):
        """parity-ui: a games category without a GPU-canvas link is a UIKit screen (Gearboy): told 3x as on the Mac"""
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d)
            (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'X', 'LSApplicationCategoryType': 'public.app-category.puzzle-games'}))
            self.assertEqual(launch.screen_scale_auto(app)[0], 3)

    def test_games_category_with_gl_link_is_1x(self):
        """the GL link decides, not the category (Moonlight: OpenGLES, no SwiftUI)"""
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d, macho(['/System/Library/Frameworks/OpenGLES.framework/OpenGLES']))
            (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'X', 'LSApplicationCategoryType': 'public.app-category.games'}))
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

    def test_react_native_opengles_stays_3x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/OpenGLES.framework/OpenGLES'], extra=b'\x00RCTBridge\x00')
            s, why = launch.screen_scale_auto(bundle(d, exe))
            self.assertEqual(s, 3, why)

    def test_plain_opengles_is_1x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/OpenGLES.framework/OpenGLES'])
            self.assertEqual(launch.screen_scale_auto(bundle(d, exe))[0], 1)

    def test_compose_skiko_is_3x(self):
        """lab 3 r10: Compose Multiplatform (Skiko) draws at 3x: K1/K2/K3/K7/Twine/K4/BikeShare measured"""
        with tempfile.TemporaryDirectory() as d:
            s, why = launch.screen_scale_auto(bundle(d, macho(extra=b'org.jetbrains.skiko:skiko-cache\x00')))
            self.assertEqual(s, 3, why)

    def test_swiftui_image_with_opengles_is_3x(self):
        """lab 3 r10: Yattee links OpenGLES for its player view inside a SwiftUI app"""
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/OpenGLES.framework/OpenGLES', '/System/Library/Frameworks/SwiftUI.framework/SwiftUI'])
            s, why = launch.screen_scale_auto(bundle(d, exe))
            self.assertEqual(s, 3, why)

    def test_swiftui_image_with_spritekit_and_glkit_is_3x(self):
        with tempfile.TemporaryDirectory() as d:
            exe = macho(['/System/Library/Frameworks/SpriteKit.framework/SpriteKit', '/System/Library/Frameworks/GLKit.framework/GLKit',
                         '/System/Library/Frameworks/SwiftUI.framework/SwiftUI'])
            self.assertEqual(launch.screen_scale_auto(bundle(d, exe))[0], 3)

    def test_games_category_with_swiftui_and_gl_is_3x(self):
        """parity-ui: RetroArch (games category; GLKit/OpenGLES beside SwiftUI) sizes its UI from physical pixels: 3x as on the Mac"""
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d, macho(['/System/Library/Frameworks/OpenGLES.framework/OpenGLES', '/System/Library/Frameworks/SwiftUI.framework/SwiftUI']))
            (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'X', 'LSApplicationCategoryType': 'public.app-category.games'}))
            self.assertEqual(launch.screen_scale_auto(app)[0], 3)

    def test_swiftui_in_another_image_does_not_lift_the_rule(self):
        """the SwiftUI link must be in the image that links the GL framework (a top-level dylib beside a GL-only executable)"""
        with tempfile.TemporaryDirectory() as d:
            app = bundle(d, macho(['/System/Library/Frameworks/GLKit.framework/GLKit']))
            (app / 'Other.dylib').write_bytes(macho(['/System/Library/Frameworks/SwiftUI.framework/SwiftUI']))
            self.assertEqual(launch.screen_scale_auto(app)[0], 1)


class ScreenScaleSubject(unittest.TestCase):
    """lab 3 v128 (lab 4's question): under frostline test a UI test's app under test decides the scale, not the XCTRunner."""

    def test_ui_target_decides(self):
        with tempfile.TemporaryDirectory() as d:
            inp = Path(d) / 'input'
            (inp / 'expanded').mkdir(parents=True)
            runner = bundle(inp / 'expanded')                    # the XCTRunner host: plain UIKit, 3x by itself
            runner.rename(inp / 'expanded/RunnerUITests-Runner.app')
            (inp / 'target').mkdir()
            target = bundle(inp / 'target', flutter=True)        # the Flutter app under test
            subject, whose = launch.screen_scale_subject(str(inp), {'mode': 'hosted', 'ui_target': {'path': str(target)}})
            self.assertEqual(subject, target)
            self.assertIn('under test', whose)
            self.assertEqual(launch.screen_scale_auto(subject)[0], 1)

    def test_plain_launch_reads_the_input_app(self):
        with tempfile.TemporaryDirectory() as d:
            inp = Path(d) / 'input'
            (inp / 'expanded').mkdir(parents=True)
            app = bundle(inp / 'expanded')
            self.assertEqual(launch.screen_scale_subject(str(inp), None), (app, 'the app'))
            self.assertEqual(launch.screen_scale_subject(str(inp), {'mode': 'hosted'})[0], app)

    def test_no_app(self):
        self.assertEqual(launch.screen_scale_subject(None, None), (None, None))

    def test_default_is_auto(self):
        self.assertTrue(launch.SCREEN_SCALE_DEFAULT_AUTO)


if __name__ == '__main__':
    unittest.main()
