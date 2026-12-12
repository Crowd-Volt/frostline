"""device location: DisplayHost's request parser (CVReadLocation in runtime/arm-frontboard-provider/host_scene.m), compiled on the
host with cc, ASan and UBSan straight from the source between its "location-request parser" markers, so no copy can drift. The
grammar "<digits>\\n<set|clear|route MS>\\n" then one "<lat> <lon>\\n" line per point (set 1, route 2 to 2401, clear none) is
taken; everything else is refused (a third coordinate, a comma, a tab, a run of spaces, '+', an exponent, nine decimals, out of
range, an interval outside 100..60000 ms or with a leading zero, a NUL byte, no final newline, one point past the cap; a request over 64 KiB cannot hold a valid route, so its own check is not observable here), and a
seeded mutation run stays inside the sanitizers. No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[3] / 'runtime/arm-frontboard-provider/host_scene.m'   # in the repository; a buildkit-only copy has none
BEGIN = '/* location-request parser (begin)'
END = '/* location-request parser (end) */'

HARNESS = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
@PARSER@
static cv_location_point pts[CV_LOCATION_POINTS];
static int run(const char *in, size_t len, unsigned long long *seq, int *kind, unsigned *ms, size_t *count) {
    int fd = memfd_create("l", 0);
    if (fd < 0 || (len && write(fd, in, len) != (ssize_t)len)) abort();
    lseek(fd, 0, SEEK_SET);
    int got = CVReadLocation(fd, seq, kind, ms, pts, count);
    close(fd);
    return got;
}
static uint64_t rs = 88172645463325252ull;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
int main(int argc, char **argv) {
    unsigned long long seq = 0; int kind = -1; unsigned ms = 0; size_t count = 0;
    if (argc < 3) return 64;
    if (!strcmp(argv[1], "one")) {   /* ~ is a newline, ^ a tab */
        size_t n = strlen(argv[2]); char *in = malloc(n + 1); memcpy(in, argv[2], n);
        for (size_t k = 0; k < n; k++) if (in[k] == '~') in[k] = '\n'; else if (in[k] == '^') in[k] = '\t';
        int g = run(in, n, &seq, &kind, &ms, &count);
        printf("%d", g);
        if (g) { printf(" %llu %d %u %zu", seq, kind, ms, count); for (size_t i = 0; i < count && i < 3; i++) printf(" %.8f,%.8f", pts[i].lat, pts[i].lon); }
        printf("\n");
        free(in);
        return 0;
    }
    if (!strcmp(argv[1], "route")) {   /* a route of argv[2] points */
        long want = atol(argv[2]); size_t cap = 40 + (size_t)want * 32; char *in = malloc(cap); size_t n = 0;
        n += (size_t)snprintf(in + n, cap - n, "7\nroute 1000\n");
        for (long i = 0; i < want; i++) n += (size_t)snprintf(in + n, cap - n, "%.6f %.6f\n", 37.0 + i * 1e-5, -122.0 - i * 1e-5);
        int g = run(in, n, &seq, &kind, &ms, &count);
        printf("%d %zu\n", g, count);
        free(in);
        return 0;
    }
    long iters = atol(argv[2]), accepted = 0;
    const char *seeds[] = {"1\nset\n37.334606 -122.009102\n", "2\nclear\n", "3\nroute 1000\n37.1 -122.1\n37.2 -122.2\n37.3 -122.3\n",
                           "4\nroute 250\n-89.99999999 179.99999999\n90 -180\n"};
    size_t ns = sizeof seeds / sizeof seeds[0];
    char buf[1100];
    for (long it = 0; it < iters; it++) {
        const char *sd = seeds[rnd() % ns]; size_t n = strlen(sd); memcpy(buf, sd, n);
        for (int m = 0, muts = 1 + (int)(rnd() % 6); m < muts; m++) {
            int op = (int)(rnd() % 5); size_t p = rnd() % (n + 1);
            static const char alpha[] = "\n \t\0.-+e0123456789,setroutclar\xff";
            char c = alpha[rnd() % (sizeof alpha - 1)];
            if (op == 0 && n) buf[rnd() % n] = c;
            else if (op == 1 && n < 1000) { memmove(buf + p + 1, buf + p, n - p); buf[p] = c; n++; }
            else if (op == 2 && n) { p = rnd() % n; memmove(buf + p, buf + p + 1, n - p - 1); n--; }
            else if (op == 3) n = rnd() % (n + 1);
            else if (op == 4 && n) buf[rnd() % n] = (char)rnd();
        }
        int g = run(buf, n, &seq, &kind, &ms, &count);
        if (g && (kind < 0 || kind > 2 || (kind == 0 && count != 1) || (kind == 1 && (count < 2 || ms < 100 || ms > 60000)) || (kind == 2 && count))) {
            printf("accepted a bad shape: kind=%d count=%zu ms=%u\n", kind, count, ms); return 1;
        }
        for (size_t i = 0; g && i < count; i++) if (pts[i].lat < -90 || pts[i].lat > 90 || pts[i].lon < -180 || pts[i].lon > 180) { printf("out of range\n"); return 1; }
        accepted += g;
    }
    printf("iterations=%ld accepted=%ld\n", iters, accepted);
    return 0;
}
'''


def parser_source():
    text = SOURCE.read_text()
    start = text.index(BEGIN)
    return text[text.index('\n', start) + 1:text.index(END)]


@unittest.skipUnless(SOURCE.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class LocationRequestParserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        src = Path(cls.dir.name) / 'harness.c'
        cls.exe = Path(cls.dir.name) / 'h'
        src.write_text(HARNESS.replace('@PARSER@', parser_source()))
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', str(src), '-o', str(cls.exe)], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def run_harness(self, *args):
        p = subprocess.run([str(self.exe), *args], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.split()

    def test_the_grammar_is_taken(self):
        self.assertEqual(self.run_harness('one', '1~set~37.334606 -122.009102~'),
                         ['1', '1', '0', '0', '1', '37.33460600,-122.00910200'])
        self.assertEqual(self.run_harness('one', '2~clear~'), ['1', '2', '2', '0', '0'])
        self.assertEqual(self.run_harness('one', '3~route 250~-89.99999999 179.99999999~90 -180~'),
                         ['1', '3', '1', '250', '2', '-89.99999999,179.99999999', '90.00000000,-180.00000000'])
        self.assertEqual(self.run_harness('one', '4~route 60000~0 0~1.5 -2~'), ['1', '4', '1', '60000', '2', '0.00000000,0.00000000',
                                                                             '1.50000000,-2.00000000'])

    def test_everything_else_is_refused(self):
        for request in ('1~set~37 -122 5~', '1~set~37,-122~', '1~set~37^-122~', '1~set~37  -122~', '1~set~+37 -122~',
                        '1~set~3e1 -122~', '1~set~37.123456789 -122~', '1~set~90.1 0~', '1~set~0 180.5~', '1~set~100 0~',
                        '1~set~0 1000~', '1~set~37. -122~', '1~set~.5 -122~', '1~set~- -122~', '1~set~37 -122', '1~set~',
                        '1~set~1 1~2 2~', '1~clear~1 1~', '1~route 1000~1 1~', '1~route 99~1 1~2 2~', '1~route 60001~1 1~2 2~',
                        '1~route 0100~1 1~2 2~', '1~route~1 1~2 2~', '1~route 1000 ~1 1~2 2~', '1~route  1000~1 1~2 2~',
                        '1~SET~1 1~', '1~move~1 1~', 'x~set~1 1~', '~set~1 1~', '18446744073709551616~set~1 1~',
                        '1~set~1 1~~', '1~~set~1 1~', '1~', ''):
            with self.subTest(request=request):
                self.assertEqual(self.run_harness('one', request), ['0'])

    def test_a_route_holds_at_most_2401_points(self):
        self.assertEqual(self.run_harness('route', '2401'), ['1', '2401'])
        self.assertEqual(self.run_harness('route', '2402'), ['0', '0'])

    def test_mutations_stay_inside_the_sanitizers(self):
        self.assertTrue(self.run_harness('fuzz', '200000')[0].startswith('iterations=200000'))


if __name__ == '__main__':
    unittest.main()
