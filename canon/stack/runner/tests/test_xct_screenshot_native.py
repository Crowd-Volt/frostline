"""XCTest screenshots ask DisplayHost's native lane: testmanagerd's side (ax_lookup_cache.m) and DisplayHost's side
(genuine_ca_output.m) must name the same request and answer files, and testmanagerd must never replace a pending request."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
XCT = (ROOT / 'runtime/demoapp-launch/ax_lookup_cache.m').read_text()
GCA = (ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
FILL = XCT[XCT.index('#define FL_XS_REQ'):XCT.index('static void fl_xs_image_added')]


class XCTScreenshotNative(unittest.TestCase):
    def test_same_request_and_answer_names(self):
        req = re.search(r'#define FL_XS_REQ "([^"]+)"', XCT).group(1)
        self.assertIn('#define CV_NATIVE_REQ "%s"' % req, GCA)
        for name in ('"/frames/frostline-native-shot-%llu.json"', '"/frames/frostline-native-shot-%llu.bgra"'):
            self.assertIn(name, FILL)
            self.assertIn(name, GCA)

    def test_answer_keys_are_written_by_displayhost(self):
        for key in ('ok', 'scale'):
            self.assertIn('d[@"%s"]' % key, FILL)
            self.assertIn('\\"%s\\":' % key, GCA)

    def test_asks_for_the_app_scale_without_replacing_a_pending_request(self):
        self.assertIn('"%llu 0\\n"', FILL)
        self.assertIn('link(tmp, FL_XS_REQ)', FILL)
        self.assertNotRegex(FILL, r'rename\([^)]*FL_XS_REQ')

    def test_one_pixel_per_point_requests_keep_the_presented_frame(self):
        self.assertIn('fl_screen_app_scale() > 1 && (W > src.size.width * 1.01', FILL)
        self.assertIn('/frames/display.rgba', FILL)


if __name__ == '__main__':
    unittest.main()
