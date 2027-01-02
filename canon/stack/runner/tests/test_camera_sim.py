"""Wiring tests for the camera stand-in (steal-shims, a port of x86Sim's simcam.m): runtime/linux-camera/camera_sim.m, built
into FrostlineCamera.dylib by run.py and dlopened by the observer (text_input.m) at the first sensor-camera command.

1. Gate: the camera answers only in apps whose bundle id is not Apple's, and patches CMCapture only after checking the
   FigCaptureSession class version (base 2 or later, class 1), as x86Sim's does.
2. Reach: the library opens no socket and reads no file but the core's picture or video: a name of the inbox's form, under
   /frames/camera-in, opened without following a link, a regular file of bounded size; the code's text comes as hex.
3. Wiring: run.py builds and installs /bin/FrostlineCamera.dylib and records it; text_input.m dlopens exactly that path
   and calls fl_camera_command, and answers off no-library without it.
4. Credit: NOTICE names the file it is ported from; strings an app shows carry no other project's name.
On a lab only: an app's scanner reads the code `frostline device camera set --code` sent."""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SHIM = REPO / 'runtime' / 'linux-camera' / 'camera_sim.m'
TEXT_INPUT = REPO / 'runtime' / 'app-runner' / 'text_input.m'
RUN = REPO / 'runtime' / 'app-runner' / 'run.py'


def body(source, name):
    """The body of the C function name (from its definition's opening brace to the matching close)."""
    start = re.search(r'\n[^\n;]*\b' + re.escape(name) + r'\([^;{]*\)\s*\{', source)
    assert start, name
    depth, i = 0, start.end() - 1
    while True:
        depth += {'{': 1, '}': -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start.end():i]


class Gate(unittest.TestCase):
    src = SHIM.read_text()

    def test_third_party_apps_only(self):
        command = body(self.src, 'fl_camera_command')
        self.assertIn('if (!fl_app_is_theirs())', command)   # fl_app_name.h: test_motion_sim.py
        self.assertLess(command.index('g_off = "apple-app"'), command.index('camera_ready(&why)'))
        ready = body(self.src, 'camera_ready')
        self.assertLess(ready.index('if (g_off)'), ready.index('patch_session_class()'))
        # the environment is read for the bundle id only, and that is fl_app_name.h's: no switch turns the camera on or off
        self.assertNotIn('getenv(', self.src)

    def test_session_class_version_checked_before_patching(self):
        patch = body(self.src, 'patch_session_class')
        check = patch.index('base->version < 2 || cls->version != 1')
        self.assertLess(check, patch.index('patch(&'))
        self.assertIn('return 0;', patch[check:patch.index('patch(&')])


class Reach(unittest.TestCase):
    src = SHIM.read_text()

    def test_no_socket_and_one_file(self):
        for call in ('socket(', 'connect(', 'bind(', 'listen(', 'fopen(', 'dataWithContentsOf', 'contentsOfFile'):
            self.assertNotIn(call, self.src, call)
        opens = re.findall(r'\bopen\(([^;]*)\);', self.src)
        self.assertEqual(len(opens), 1, opens)
        self.assertIn('O_NOFOLLOW', opens[0])
        picture = body(self.src, 'file_from_inbox')
        self.assertIn('@"^[0-9]{2}\\\\.(png|jpg|heic|gif|mp4|mov)$"', picture)
        self.assertIn('[@"/frames/camera-in/" stringByAppendingString:name]', picture)
        self.assertLess(picture.index('firstMatchInString'), picture.index('open('))
        self.assertIn('!S_ISREG(st.st_mode)', picture)
        self.assertIn('st.st_size > kPictureBytesMax', picture)
        self.assertIn('kCGImageSourceThumbnailMaxPixelSize : @(kPictureMax)', body(self.src, 'picture_from_data'))

    def test_a_video_is_bounded_kept_in_tmp_and_taken_away(self):
        video = self.src[self.src.index('@implementation FLCamVideo'):]
        video = video[:video.index('@end')]
        self.assertIn('size.width <= kPictureMax && size.height <= kPictureMax', video)
        self.assertIn('NSTemporaryDirectory()', video)
        dealloc = video[video.index('- (void)dealloc'):video.index('- (BOOL)rewind')]
        self.assertIn('removeItemAtURL:_file', dealloc)
        # looked up by name: a link would load AVFoundation into an app that has no camera, and no-capture would never be said
        for name in ('AVURLAsset', 'AVAssetReader', 'AVAssetReaderTrackOutput'):
            self.assertNotIn('[' + name + ' ', video)
            self.assertIn('NSClassFromString(@"' + name + '")', video)

    def test_a_video_that_a_killed_app_left_goes(self):
        """Only dealloc took it away, and a killed app has none: up to 32 MiB stayed in its tmp each time."""
        command, text = body(self.src, 'fl_camera_command'), TEXT_INPUT.read_text()
        self.assertLess(command.index('g_video = video'), command.index('old_videos_go(video.file);'))
        self.assertLess(command.index('g_video = nil'), command.index('old_videos_go(nil);'))
        for sweep in (body(self.src, 'old_videos_go'), body(text, 'old_camera_videos_go')):
            self.assertIn('hasPrefix:@"frostline-camera-"]', sweep)
            self.assertIn('unlink(', sweep)
        channel = body(text, 'text_channel')
        self.assertLess(channel.index('old_camera_videos_go();'), channel.index('claim_take_text('))

    def test_an_older_frame_never_follows_a_newer(self):
        """Two streams may ask at once: the frame becomes the scene before the video gives the next one."""
        scene = body(self.src, 'scene_generation')
        self.assertLess(scene.index('@synchronized(video)'), scene.index('[video frameAt:'))
        self.assertLess(scene.index('[video frameAt:'), scene.index('g_picture = img'))
        self.assertNotIn('\n\t}', scene[scene.index('@synchronized(video)') : scene.index('g_picture = img')])

    def test_code_comes_as_bounded_hex(self):
        hexed = body(self.src, 'code_from_hex')
        self.assertIn('hex.length > 2 * kCodeBytesMax', hexed)
        self.assertIn('hex.length % 2', hexed)
        self.assertIn('initWithData:d encoding:NSUTF8StringEncoding', hexed)


class Wiring(unittest.TestCase):
    def test_built_and_recorded(self):
        run = RUN.read_text()
        self.assertIn("provider_dylib('camera_sim', SRC / 'linux-camera/camera_sim.m', 'FrostlineCamera.dylib'", run)
        self.assertIn("record['camera_sim'] = {", run)

    def test_observer_loads_it_at_the_command(self):
        text = TEXT_INPUT.read_text()
        route = text[text.index('[verb isEqualToString:@"sensor-camera"]'):]
        route = route[:route.index('return;')]
        self.assertIn('dlopen("/bin/FrostlineCamera.dylib", RTLD_NOW | RTLD_LOCAL)', route)
        self.assertIn('dlsym(lib, "fl_camera_command")', route)
        self.assertIn('result[@"off"] = @"no-library"', route)
        # Apple's apps never load it: the bundle is checked before the dlopen
        self.assertLess(route.index('if (!fl_app_is_theirs())'), route.index('dlopen('))

    def test_credit_and_no_other_name_shown(self):
        notice = (REPO / 'NOTICE').read_text()
        self.assertIn('host/simcam/simcam.m', notice)
        strings = re.findall(r'@?"((?:[^"\\\n]|\\.)*)"', '\n'.join(
            line for line in SHIM.read_text().splitlines() if not line.lstrip().startswith('//')))
        self.assertFalse([s for s in strings if re.search(r'x86', s, re.I)], strings)


if __name__ == '__main__':
    unittest.main()
