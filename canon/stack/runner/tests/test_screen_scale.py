"""lab 3 v126: launch.py screen_scale_auto (the scale apps are told by default) on fake bundles. Host-only; nothing is launched."""
import importlib.util
import plistlib
import struct
import tempfile
import unittest
import unittest.mock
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


def with_strings(load_paths, off, size):
    """macho() with a segment __TEXT whose only section is its string literals, SIZE bytes at OFF, in a file of 32 KB"""
    seg = struct.pack('<II16sQQQQiiII', 0x19, 152, b'__TEXT', 0, 32768, 0, 32768, 5, 5, 1, 0)
    seg += struct.pack('<16s16sQQIIIIIIII', b'__cstring', b'__TEXT', off, size, off, 0, 0, 0, 2, 0, 0, 0)
    thin = macho(load_paths)
    n, cmds = struct.unpack('<II', thin[16:24])
    return bytearray((thin[:16] + struct.pack('<II', n + 1, cmds + len(seg)) + thin[24:32] + seg + thin[32:32 + cmds]).ljust(32768, b'\0'))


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
        """the GL link decides, not the category"""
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


FW = '/System/Library/Frameworks/%s.framework/%s'
ALL_THREE = [FW % (f, f) for f in ('UIKit', 'SpriteKit', 'GLKit', 'OpenGLES')]
SDL2 = b'\x00SDL_VIDEO_HIGHDPI_DISABLED\x00'


class ALinkIsNoCanvas(unittest.TestCase):
    """Two .NET MAUI apps and Moonlight, pages of UIKit, were drawn at one pixel a point because of a link alone (board 2026-12-25)."""

    def app(self, *exe):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return bundle(d.name, macho(*exe))

    def test_dotnet_links_all_three_and_uses_none(self):
        self.assertEqual(launch.screen_scale_auto(self.app(ALL_THREE))[0], 3)

    def test_a_canvas_class_among_all_three_is_a_canvas(self):
        for name in (b'SKView', b'GLKViewController', b'EAGLContext'):
            with self.subTest(name):
                self.assertEqual(launch.screen_scale_auto(self.app(ALL_THREE, b'\x00_OBJC_CLASS_$_' + name + b'\x00'))[0], 1)

    def test_a_monogame_app_is_a_canvas_though_its_image_names_none(self):
        for where in ('', '.xamarin/iossimulator-arm64'):   # an app for one kind of processor, and one for two
            with self.subTest(where):
                app = self.app(ALL_THREE)
                (app / where).mkdir(parents=True, exist_ok=True)
                (app / where / 'MonoGame.Framework.dll').write_bytes(b'MZ')
                self.assertEqual(launch.screen_scale_auto(app)[0], 1)

    def test_only_an_image_that_links_opengl_es_is_searched_for_sdl(self):
        app, searched = self.app([FW % ('UIKit', 'UIKit')], SDL2), []
        with unittest.mock.patch.object(launch, 'sdl2_canvas', side_effect=lambda im: searched.append(im.name)):
            self.assertEqual(launch.screen_scale_auto(app)[0], 3)
        self.assertEqual(searched, [])

    def test_two_of_the_three_are_still_a_canvas(self):
        for gone in ALL_THREE[1:]:
            with self.subTest(gone):
                self.assertEqual(launch.screen_scale_auto(self.app([x for x in ALL_THREE if x != gone]))[0], 1)

    def test_sdl2_scales_its_own_canvas(self):
        app = self.app([FW % ('OpenGLES', 'OpenGLES')], SDL2 + b'_OBJC_CLASS_$_EAGLContext\x00')
        self.assertEqual(launch.screen_scale_auto(app)[0], 3)
        self.assertEqual(launch.sdl2_canvas_env(app), 'FROSTLINE_CHILD_ENV_SDL_VIDEO_HIGHDPI_DISABLED')

    def test_sdl2_says_nothing_about_a_spritekit_view(self):
        self.assertEqual(launch.screen_scale_auto(self.app([FW % (f, f) for f in ('OpenGLES', 'SpriteKit')], SDL2))[0], 1)

    def test_the_word_is_looked_for_among_the_strings_only(self):
        """An app that holds a whole script stack is 377 MB; its string literals, where SDL's word is, are a small part of that."""
        for where, said in ((9000, 'FROSTLINE_CHILD_ENV_SDL_VIDEO_HIGHDPI_DISABLED'), (20000, None)):
            for base in (0, 16384):   # a thin file, and the arm64 slice of a fat one
                with self.subTest(where=where, base=base), tempfile.TemporaryDirectory() as d:
                    exe = with_strings([FW % ('OpenGLES', 'OpenGLES')], 8192, 4096)
                    exe[where:where + len(SDL2)] = SDL2
                    fat = b'\xca\xfe\xba\xbe' + struct.pack('>I5I', 1, 0x0100000c, 0, base, len(exe), 14)
                    self.assertEqual(launch.sdl2_canvas_env(bundle(d, bytes(fat.ljust(base, b'\0') + exe if base else exe))), said)

    def test_the_word_is_for_sdl2_over_opengl_es_only(self):
        for name, app in (('no SDL', self.app([FW % ('OpenGLES', 'OpenGLES')])), ('Metal', self.app([FW % ('Metal', 'Metal')], SDL2))):
            with self.subTest(name):
                self.assertIsNone(launch.sdl2_canvas_env(app))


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
