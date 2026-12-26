"""device privacy: DisplayHost's request parser (CVReadPrivacy in runtime/arm-frontboard-provider/host_scene.m), compiled on the
host with cc, ASan and UBSan straight from the source between its "privacy-request parser" markers, so no copy can drift. The
security read's cases: the documented grammar "<digits>\\n<grant|revoke|reset> <bundle> <service>\\n" is taken and
everything else is refused (double space, tab, CR, a leading space, a cut word, a leading period or hyphen, a seq past 64 bits,
a NUL byte, a third line), the bundle and total length edges, and a seeded mutation run checked against a separate reference
model of the grammar. No Apple frameworks or Darling."""
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[3] / 'runtime/arm-frontboard-provider/host_scene.m'   # in the repository; a buildkit-only copy has none
BEGIN = '/* privacy-request parser (begin)'
END = '/* privacy-request parser (end) */'

HARNESS = r'''
#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
@PARSER@
static int run(const char *in, size_t len, unsigned long long *seq, int *val, char *bundle, char *svc) {
    int fd = memfd_create("p", 0);
    if (fd < 0 || (len && write(fd, in, len) != (ssize_t)len)) abort();
    lseek(fd, 0, SEEK_SET);
    int got = CVReadPrivacy(fd, seq, val, bundle, 256, svc, 32);
    close(fd);
    return got;
}
static int known(const char *s) {
    if (!strcmp(s, "all")) return 1;
    for (size_t i = 0; i < sizeof cvPrivacyServices / sizeof cvPrivacyServices[0]; i++) if (!strcmp(s, cvPrivacyServices[i].name)) return 1;
    return 0;
}
/* the reference: the documented grammar, written apart from the parser */
static int ref(const char *in, size_t len, char *rb, char *rs) {
    if (len > CV_PRIVACY_MAX || len < 2 || in[len - 1] != '\n' || memchr(in, 0, len)) return 0;
    const char *nl = memchr(in, '\n', len - 1);
    if (!nl || nl == in) return 0;
    for (const char *c = in; c < nl; c++) if (!isdigit((unsigned char)*c)) return 0;
    char seqs[600]; memcpy(seqs, in, (size_t)(nl - in)); seqs[nl - in] = 0;
    errno = 0; (void)strtoull(seqs, NULL, 10); if (errno) return 0;
    const char *l2 = nl + 1; size_t l2n = (size_t)((in + len - 1) - l2);
    if (memchr(l2, '\n', l2n)) return 0;
    char line[600]; memcpy(line, l2, l2n); line[l2n] = 0;
    char *sp1 = strchr(line, ' '); if (!sp1) return 0; *sp1 = 0;
    char *sp2 = strchr(sp1 + 1, ' '); if (!sp2) return 0; *sp2 = 0;
    const char *ch = line, *b = sp1 + 1, *s = sp2 + 1;
    if (strcmp(ch, "grant") && strcmp(ch, "revoke") && strcmp(ch, "reset")) return 0;
    size_t bl = strlen(b); if (!bl || bl > 255 || b[0] == '.' || b[0] == '-') return 0;
    for (const char *c = b; *c; c++) if (!(isalnum((unsigned char)*c) || *c == '.' || *c == '-')) return 0;
    if (!known(s)) return 0;
    strcpy(rb, b); strcpy(rs, s);
    return 1;
}
static uint64_t rs = 88172645463325252ull;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
int main(int argc, char **argv) {
    unsigned long long seq; int val; char b[256], s[32], rb[600], r2[600];
    if (argc > 2) {   /* one case: prints "<got> <seq> <value> <bundle> <service>" */
        size_t n = strlen(argv[2]); char in[2000]; memcpy(in, argv[2], n);
        for (size_t k = 0; k < n; k++) if (in[k] == '~') in[k] = '\n'; else if (in[k] == '^') in[k] = '\t'; else if (in[k] == '`') in[k] = '\r';
        int g = run(in, n, &seq, &val, b, s);
        printf("%d", g); if (g) printf(" %llu %d %s %s", seq, val, b, s); printf("\n");
        return 0;
    }
    long iters = atol(argv[1]), mism = 0, accepted = 0;
    char big[2000];
    for (int bl = 250; bl <= 260; bl++) {   /* bundle length around 255 */
        int n = snprintf(big, sizeof big, "1\ngrant ");
        for (int k = 0; k < bl; k++) big[n++] = 'a';
        n += snprintf(big + n, sizeof big - (size_t)n, " camera\n");
        int g = run(big, (size_t)n, &seq, &val, b, s), r = ref(big, (size_t)n, rb, r2);
        if (g != r || (g && strcmp(b, rb)) || g != (bl <= 255)) { printf("bundle length %d got=%d ref=%d\n", bl, g, r); mism++; }
    }
    const char *tail = "\ngrant a camera\n";
    for (int tot = 505; tot <= 520; tot++) {   /* total length around 512: a long seq of digits */
        int n = 0, dl = tot - (int)strlen(tail);
        for (int k = 0; k < dl; k++) big[n++] = k == 0 ? '1' : '0';
        memcpy(big + n, tail, strlen(tail)); n += (int)strlen(tail);
        int g = run(big, (size_t)n, &seq, &val, b, s), r = ref(big, (size_t)n, rb, r2);
        if (g != r) { printf("total length %d got=%d ref=%d\n", tot, g, r); mism++; }
    }
    const char *seeds[] = {"1796907538817000000\ngrant org.example.toy camera\n", "7\nreset org.example.toy all\n",
        "0\nrevoke a notifications\n", "18446744073709551615\ngrant A-b.c photos-add\n", "1\ngrant  a camera\n", "1\ngrant\ta camera\n",
        "1\n grant a camera\n", "1\ngrant a cameracameracamera\n", "1\ngrant a camera\n\n", "1\r\ngrant a camera\n", "1\nGRANT a camera\n"};
    size_t ns = sizeof seeds / sizeof seeds[0];
    char buf[1100];
    for (long it = 0; it < iters; it++) {
        const char *sd = seeds[rnd() % ns]; size_t n = strlen(sd); memcpy(buf, sd, n);
        for (int m = 0, muts = 1 + (int)(rnd() % 6); m < muts; m++) {
            int op = (int)(rnd() % 6); size_t p = rnd() % (n + 1);
            static const char alpha[] = "\n \t\r\0.-0123456789aAzZ/%\xff\x80\x0b\x0cgrantvokesca";
            char c = alpha[rnd() % (sizeof alpha - 1)];
            if (op == 0 && n) buf[rnd() % n] = c;
            else if (op == 1 && n < 1000) { memmove(buf + p + 1, buf + p, n - p); buf[p] = c; n++; }
            else if (op == 2 && n) { p = rnd() % n; memmove(buf + p, buf + p + 1, n - p - 1); n--; }
            else if (op == 3 && n < 700) { size_t k = rnd() % 300; if (n + k > 1000) k = 1000 - n; memmove(buf + p + k, buf + p, n - p); memset(buf + p, c, k); n += k; }
            else if (op == 4) n = rnd() % (n + 1);
            else if (op == 5 && n) buf[rnd() % n] = (char)rnd();
        }
        memset(b, 0x41, sizeof b); memset(s, 0x41, sizeof s);
        int g = run(buf, n, &seq, &val, b, s), r = ref(buf, n, rb, r2);
        accepted += g;
        if ((g != r || (g && (strcmp(b, rb) || strcmp(s, r2)))) && mism++ < 5) printf("mutation got=%d ref=%d length=%zu\n", g, r, n);
    }
    printf("iterations=%ld accepted=%ld mismatches=%ld\n", iters, accepted, mism);
    return mism != 0;
}
'''


def parser_source():
    text = SOURCE.read_text()
    start = text.index(BEGIN)
    return text[text.index('\n', start) + 1:text.index(END)]


@unittest.skipUnless(SOURCE.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class PrivacyRequestParserTest(unittest.TestCase):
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

    def parse(self, request):   # ~ is a newline, ^ a tab, ` a carriage return
        p = subprocess.run([str(self.exe), 'one', request], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.split()

    def test_the_grammar_is_taken(self):
        self.assertEqual(self.parse('1796907538817000000~grant org.example.toy camera~'),
                         ['1', '1796907538817000000', '2', 'org.example.toy', 'camera'])
        self.assertEqual(self.parse('7~reset org.example.toy all~'), ['1', '7', '-1', 'org.example.toy', 'all'])
        self.assertEqual(self.parse('0~revoke a notifications~'), ['1', '0', '0', 'a', 'notifications'])
        self.assertEqual(self.parse('18446744073709551615~grant A-b.c photos-add~'),
                         ['1', '18446744073709551615', '2', 'A-b.c', 'photos-add'])
        self.assertEqual(self.parse('1~grant a location~'), ['1', '1', '2', 'a', 'location'])
        self.assertEqual(self.parse('2~revoke a location-always~'), ['1', '2', '0', 'a', 'location-always'])

    def test_everything_else_is_refused(self):
        for request in ('18446744073709551616~grant a camera~', '1~grant  a camera~', '1~grant a camera', '1~grant^a camera~',
                        '1~grant a camera ~', '1~ grant a camera~', '1~grant .a camera~', '1~grant -a camera~',
                        '1~grantgrantgrantgrant a camera~', '1~grant a cameracameracameracameracameracamera~', '1~~grant a camera~',
                        '~grant a camera~', '1~grant a camera~~', '1~grant a/b camera~', '1~grant a%n camera~', '1`~grant a camera~',
                        '1~grant a camera`~', '-1~grant a camera~', '+1~grant a camera~', '1~GRANT a camera~', '1~grant a locations~',
                        '1~grant a camera~2~grant a camera~', ''):
            with self.subTest(request=request):
                self.assertEqual(self.parse(request), ['0'])

    def test_edges_and_mutations_match_the_reference(self):
        p = subprocess.run([str(self.exe), '200000'], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('mismatches=0', p.stdout)


if __name__ == '__main__':
    unittest.main()


ENTITLEMENTS = r'''
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
@PARSER@
@DEFINE@
int main(void) {
    fwrite(CV_DH_ENTITLEMENTS, 1, sizeof(CV_DH_ENTITLEMENTS) - 1, stdout);
    fputc(0, stdout);
    for (size_t i = 0; i < sizeof cvPrivacyServices / sizeof cvPrivacyServices[0]; i++)
        if (cvPrivacyServices[i].tcc) printf("%s\n", cvPrivacyServices[i].tcc);
    return 0;
}
'''


@unittest.skipUnless(SOURCE.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class DisplayHostEntitlementsTest(unittest.TestCase):
    def test_the_entitlement_names_exactly_the_tcc_services_the_parser_takes(self):
        text = SOURCE.read_text()
        define = text[text.index('#define CV_DH_ENTITLEMENTS'):text.index('__attribute__((used,aligned(1),section("__TEXT,__entitlements")))')]
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 'e.c', Path(d) / 'e'
            src.write_text(ENTITLEMENTS.replace('@PARSER@', parser_source()).replace('@DEFINE@', define))
            build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', str(src), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            out = subprocess.run([str(exe)], capture_output=True, timeout=30, check=True).stdout
        xml, names = out.split(b'\0', 1)
        ents = plistlib.loads(xml)
        # the app's right to the place: locationd takes it from a caller with this one (Settings has it)
        self.assertIs(ents.pop('com.apple.locationd.authorizeapplications'), True)
        self.assertEqual(sorted(ents), ['com.apple.private.tcc.manager.access.delete', 'com.apple.private.tcc.manager.access.modify'])
        table = names.decode().split()
        self.assertEqual(len(table), 12)
        for name in table:   # SEC-2654-delta L2: never the every-service name
            self.assertRegex(name, r'^kTCCService[A-Z][A-Za-z]+$')
            self.assertNotEqual(name, 'kTCCServiceAll')
        for key, services in ents.items():
            self.assertEqual(sorted(services), sorted(table), key)

    def test_the_entitlements_section_is_declared_once_in_display_host_sources(self):
        # SEC-2654-delta L1: ld joins every __TEXT,__entitlements section it links, so a second one would change what csops serves
        runtime = SOURCE.parents[1]
        folders = ('arm-frontboard-provider', 'arm-display', 'arm-uis-initialization', 'arm-genuine-ca', 'arm-hid-delivery',
                   'arm-keyboard-service', 'arm-iohid-transport')
        found = [str(p.relative_to(runtime)) for folder in folders for p in sorted((runtime / folder).rglob('*'))
                 if p.suffix in ('.c', '.m', '.h', '.mm', '.s', '.S') and '__entitlements' in p.read_text(errors='replace')]
        self.assertEqual(found, ['arm-frontboard-provider/host_scene.m'])
        self.assertEqual(SOURCE.read_text().count('__entitlements"'), 1)
