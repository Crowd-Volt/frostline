"""device face-id: DisplayHost's request parser (CVReadFace in runtime/arm-frontboard-provider/host_scene.m), compiled on the host with cc,
ASan and UBSan straight from the source between its "face-request parser" markers, so no copy can drift: "<digits>\\n<word>\\n" is taken,
everything else is refused. And what the host may do with a request: a face is shown only to Face ID's own sheet."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'   # in the repository; a buildkit-only copy has none
SOURCE = RUNTIME / 'arm-frontboard-provider/host_scene.m'

HARNESS = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
@PARSER@
/* the request on standard input: "<word's place, or -1> <seq>" */
int main(void) {
    unsigned long long seq = 0; int word = CVReadFace(0, &seq);
    printf("%d %llu\n", word, seq);
    return 0;
}
'''


@unittest.skipUnless(SOURCE.is_file() and shutil.which('cc'), 'needs the runtime sources and a C compiler')
class FaceRequest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = SOURCE.read_text()
        parser = text[text.index('/* face-request parser (begin)'):text.index('/* face-request parser (end) */')]
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        source, cls.program = Path(cls.folder.name) / 'face.c', Path(cls.folder.name) / 'face'
        source.write_text(HARNESS.replace('@PARSER@', parser))
        subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-o', cls.program, source], check=True)

    def read(self, request):
        done = subprocess.run([self.program], input=request, capture_output=True, check=True)
        self.assertEqual(done.stderr, b'')
        return done.stdout.decode().split()

    def test_each_word_with_its_number(self):
        for place, word in enumerate(('unenroll', 'enroll', 'status', 'match', 'no-match')):
            self.assertEqual(self.read(b'1796907538817000000\n%s\n' % word.encode()), [str(place), '1796907538817000000'])

    def test_what_is_not_a_request(self):
        for request in (b'', b'\n', b'1', b'1\n', b'1\nmatch', b'1\nmatch \n', b'1\n match\n', b'1\nmatch\n\n', b'1\nmatch\nmatch\n', b'\nmatch\n', b'1 \nmatch\n',
                        b'-1\nmatch\n', b'x\nmatch\n', b'1\nMATCH\n', b'1\nmatc\n', b'1\nmatching\n', b'1\nmat\0ch\n', b'1\r\nmatch\n', b'18446744073709551616\nmatch\n',
                        b'1' * 57 + b'\nmatch\n', b'1' * 70 + b'\nmatch\n'):
            with self.subTest(request):
                self.assertEqual(self.read(request)[0], '-1')

    def test_a_face_is_shown_only_to_the_sheet_that_asks(self):
        text = SOURCE.read_text()
        names = text[text.index('static const char *CVFaceName(int match) {'):]
        names = names[:names.index('\n}')]
        self.assertEqual(re.findall(r'BiometricKit_Sim\.([a-zA-Z.]+)"', text), re.findall(r'BiometricKit_Sim\.([a-zA-Z.]+)"', names))   # nowhere else
        pad, phone = names.split('fl_screen_is_pad()')[1].split(';')[:2]
        self.assertRegex(pad, r'match \? "[^"]*\.fingerTouch\.match" : "[^"]*\.fingerTouch\.nomatch"')
        self.assertRegex(phone, r'match \? "[^"]*\.pearl\.match" : "[^"]*\.pearl\.nomatch"')
        self.assertEqual(text.count('CVFaceName('), 2)
        self.assertRegex(text, r'int shown=CVFaceShow\(CVFaceName\(word==CV_FACE_MATCH\),word==CV_FACE_NO_MATCH && fl_screen_is_pad\(\) \? 2100 : 600\);\s*if \(shown<=0\) outcome=shown \? "failed" : "not-asked";')


@unittest.skipUnless(SOURCE.is_file() and shutil.which('cc'), 'needs the runtime sources and a C compiler')
class HowLongAFaceIsShown(unittest.TestCase):
    """CVFaceShow against a clock of the test's own: when it posts, for a sheet that came up `up` milliseconds ago and goes or changes later."""
    PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
typedef unsigned useconds_t;
enum { NOTIFY_STATUS_OK };
static long now, gone, next;   /* the first sheet came at 0 and goes at `gone`; another comes at `next` */
static long CVFaceAsked(void) { return now<gone ? now : next && now>=next ? now-next : -1; }
static int CVFaceHeld(void) { return 1; }
static void usleep(useconds_t us) { now+=us/1000; }
static int notify_post(const char *name) { (void)name; printf("%ld ", now); return NOTIFY_STATUS_OK; }
@SHOW@
int main(int argc, char **argv) {
    now=atol(argv[1]); gone=atol(argv[2]); next=atol(argv[3]);
    printf("shown=%d\n", CVFaceShow("face", argc>4 ? atol(argv[4]) : 600));
    return 0;
}
'''

    def show(self, *when):
        text = SOURCE.read_text()
        code = text[text.index('static int CVFaceShow('):text.index('- (void)followFace {')]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / 'show.c', Path(folder) / 'show'
            source.write_text(self.PROGRAM.replace('@SHOW@', code))
            subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', '-o', program, source], check=True)
            return subprocess.run([program, *map(str, when)], capture_output=True, text=True, check=True).stdout.split()

    def test_a_new_sheet_is_shown_it_until_ios_looks(self):
        self.assertEqual(self.show(0, 99999, 0), ['600', '900', '1200', '1500', '1800', '2100', 'shown=1'])

    def test_a_wrong_finger_once(self):
        """each is a try of its own to iOS"""
        self.assertEqual(self.show(0, 99999, 0, 2100), ['2100', 'shown=1'])
        self.assertEqual(self.show(5000, 99999, 0, 2100), ['5000', 'shown=1'])

    def test_an_older_sheet_once(self):
        self.assertEqual(self.show(5000, 99999, 0), ['5000', 'shown=1'])

    def test_not_after_the_sheet_went_and_never_to_the_next_question(self):
        self.assertEqual(self.show(0, 1000, 0), ['600', '900', 'shown=1'])
        self.assertEqual(self.show(1800, 1900, 1950), ['1800', 'shown=1'])

    def test_no_sheet_no_face(self):
        self.assertEqual(self.show(200, 100, 0), ['shown=0'])

    def test_the_core_waits_longer_than_the_longest_showing(self):
        """An answer that comes later is told as a kit without the verb."""
        last = max(int(self.show(0, 99999, 0)[-2]), int(self.show(0, 99999, 0, 2100)[-2])) + 300   # and the step after the last face
        verb = (HERE.parents[2] / 'go/service/verbs/observe/deviceface.go').read_text()
        self.assertGreaterEqual(int(re.search(r'faceWait +=\s*(\d+) \* time\.Second', verb)[1]) * 1000, 3 * last)


if __name__ == '__main__':
    unittest.main()
