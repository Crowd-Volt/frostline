"""Host tests for the Swift pauses (runtime/linux-ui-observer/swift_deadline.m): the conversion of a deadline, cut from the source as it is,
and stub_slot.h, which aims a cached library's import stub at a slot of ours. The stubs are made here and read back by a decoder
written on its own, not by the header's. On a phone only: how long a pause takes (runtime/linux-ui-observer/pauses)."""
import ast
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

OBS = Path(__file__).resolve().parents[4] / 'runtime' / 'linux-ui-observer'
SOURCE = (OBS / 'swift_deadline.m').read_text()

CONVERT = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint64_t dispatch_time_t;
#define DISPATCH_TIME_NOW (0ull)
#define DISPATCH_TIME_FOREVER (~0ull)
static uint32_t fl_numer, fl_denom;
@CONVERT@
int main(int c, char **v) {
    fl_numer = (uint32_t)atoi(v[1]); fl_denom = (uint32_t)atoi(v[2]);
    for (int i = 3; i < c; i++) printf("%llu\n", (unsigned long long)fl_convert(strtoull(v[i], 0, 0)));
}
'''
STUBS = r'''
#include <stdio.h>
#include <stdlib.h>
#include "stub_slot.h"
int main(int c, char **v) {
    if (v[1][0] == 'a') {
        uint32_t w[3] = {0, 0, FL_STUB_BR_X16}; uint64_t pc = strtoull(v[2], 0, 0);
        int ok = fl_stub_aim(w, pc, strtoull(v[3], 0, 0));
        printf("%d %u %u %llu\n", ok, w[0], w[1], (unsigned long long)fl_stub_slot(w, pc));
    } else {
        uint32_t w[3] = {(uint32_t)strtoul(v[3], 0, 0), (uint32_t)strtoul(v[4], 0, 0), (uint32_t)strtoul(v[5], 0, 0)};
        printf("%llu\n", (unsigned long long)fl_stub_slot(w, strtoull(v[2], 0, 0)));
    }
    return c < 4;
}
'''
TRY = r'''
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
struct mach_header { int x; }; struct mach_header_64 { int x; };
static uint32_t fl_numer = 1, fl_denom = 1; static atomic_int fl_done;
static void fl_real_set_timer(void) {} static void fl_real_after_f(void) {} static void fl_set_timer(void) {} static void fl_after_f(void) {}
static const char *table, *stubs; static int asked;   /* asked: bit 0 the timer's stubs, bit 1 the other's */
static int which(const void *from, const void *to) {
    int i = from == (void *)fl_real_after_f;
    return to == (i ? (void *)fl_after_f : (void *)fl_set_timer) ? i : 9;   /* 9: the wrong function */
}
static int fl_rebind(const struct mach_header_64 *m, intptr_t s, void *from, void *to) { (void)m; (void)s; return table[which(from, to)] - '0'; }
static int fl_stubs_rebind(const struct mach_header *m, intptr_t s, const void *from, const void *to) {
    (void)m; (void)s; int i = which(from, to); asked |= 1 << i; return stubs[i] - '0';
}
'''
TRY_MAIN = r'''
int main(int c, char **v) { (void)c; struct mach_header m = {0}; table = v[1]; stubs = v[2]; fl_try(&m, 0, "x"); printf("%d\n", asked); return 0; }
'''
MONOTONIC, WALL = 1 << 63, 3 << 62
STUB = 0x201592118


def reads(adrp: int, ldr: int, pc: int) -> int:
    """the address that `adrp x16; ldr x16, [x16, #n]` at pc loads from (Arm ARM C6.2.12, C6.2.199)"""
    assert (adrp >> 31, adrp >> 24 & 31, adrp & 31) == (1, 16, 16) and (ldr >> 22, ldr >> 5 & 31, ldr & 31) == (0b1111100101, 16, 16)
    pages = (adrp >> 5 & (1 << 19) - 1) * 4 + (adrp >> 29 & 3)
    return (pc >> 12) + pages - (1 << 21 if pages >> 20 else 0) << 12 | (ldr >> 10 & 4095) * 8


class SwiftDeadline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which('cc') or shutil.which('clang')
        if not cc:
            raise unittest.SkipTest('no C compiler')
        scratch = tempfile.TemporaryDirectory(prefix='swift-deadline-')
        cls.addClassCleanup(scratch.cleanup)
        cls.dir = Path(scratch.name)
        function = re.search(r'^static dispatch_time_t fl_convert\(.*?^}', SOURCE, re.S | re.M)
        for name, text in ('convert', CONVERT.replace('@CONVERT@', function[0])), ('stubs', STUBS):
            (cls.dir / f'{name}.c').write_text(text)
            subprocess.run([cc, '-Wall', '-Wextra', '-Werror', '-fsanitize=undefined', '-fno-sanitize-recover', '-I', OBS, cls.dir / f'{name}.c', '-o', cls.dir / name],
                           check=True)

    def run_tool(self, name: str, *args: int | str) -> list[int]:
        done = subprocess.run([self.dir / name, *map(str, args)], capture_output=True, text=True, check=True)
        return [int(x) for x in done.stdout.split()]

    def test_apple_ticks_become_this_machines_ticks(self):
        second, now = 24_000_000, 3 * 10**15 // 125   # Swift's ticks: 24 in a microsecond
        times = [second, now, now | MONOTONIC]
        self.assertEqual(self.run_tool('convert', 1, 1, *times), [10**9, now * 125 // 3, now * 125 // 3 | MONOTONIC])
        self.assertEqual(self.run_tool('convert', 125, 3, *times), times)

    def test_other_times_pass_unchanged(self):
        times = [0, (1 << 64) - 1, WALL | 1234567]
        self.assertEqual(self.run_tool('convert', 1, 1, *times), times)

    def test_a_stub_is_aimed_at_a_slot_and_read_back(self):
        for slot in (STUB & ~4095, 0x221eee758, 0x10a004008, 0x201591ff8, STUB + (1 << 32) - 0x3118, (STUB & ~4095) - (1 << 32)):
            with self.subTest(hex(slot)):
                ok, adrp, ldr, back = self.run_tool('stubs', 'aim', STUB, slot)
                self.assertEqual((ok, reads(adrp, ldr, STUB), back), (1, slot, slot))

    def test_a_slot_out_of_reach_is_refused(self):
        for slot in ((STUB & ~4095) + (1 << 32), (STUB & ~4095) - (1 << 32) - 4096, 0x101004008, 0x7f0000000000, 0x221eee75c):
            with self.subTest(hex(slot)):
                self.assertEqual(self.run_tool('stubs', 'aim', STUB, slot), [0, 0, 0, 0])

    def test_other_code_is_no_stub(self):
        _, adrp, ldr, _ = self.run_tool('stubs', 'aim', STUB, 0x221eee758)
        br = 0xd61f0200
        self.assertEqual(self.run_tool('stubs', 'read', STUB, adrp, ldr, br), [0x221eee758])
        for words in ((adrp | 1, ldr, br), (adrp, ldr | 1, br), (adrp, ldr ^ 1 << 22, br), (adrp, ldr, br | 0x20), (ldr, adrp, br), (0, 0, 0)):
            with self.subTest(words):
                self.assertEqual(self.run_tool('stubs', 'read', STUB, *words), [0])

    def test_a_library_that_is_not_rebound_says_so(self):
        self.assertIn('NOT REBOUND', SOURCE)

    def test_each_of_the_two_calls_is_led_here_by_the_librarys_table_or_else_by_its_stubs(self):
        """iOS 26.5's library has a table of its own, iOS 27's only stubs, and an app's own copy may have one of the two calls in either"""
        function = re.search(r'^static void fl_try\(.*?^}', SOURCE, re.S | re.M)[0]
        (self.dir / 'try.c').write_text(TRY + function + TRY_MAIN)
        subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', self.dir / 'try.c', '-o', self.dir / 'try'], check=True)
        for table, stubs, said in (('11', '00', (0, False)), ('00', '11', (3, False)), ('10', '01', (2, False)), ('01', '10', (1, False)),
                                   ('00', '10', (3, True)), ('00', '00', (3, True))):
            with self.subTest(table=table, stubs=stubs):
                done = subprocess.run([self.dir / 'try', table, stubs], capture_output=True, text=True, check=True)
                self.assertEqual((int(done.stdout), 'NOT REBOUND' in done.stderr), said)


class Services(unittest.TestCase):
    """A service of iOS has the same pauses as an app: it loads no library of an app's, so its own carries the mend and calls it."""

    RUNTIME = OBS.parent

    def test_the_library_of_every_service_calls_it_and_the_launcher_says_for_whom(self):
        mark, part = (self.RUNTIME / 'linux-uikit-mark' / name for name in ('uikit_mark.c', 'service_pauses.h'))
        self.assertIn('frostline_service_pauses_init();', mark.read_text().split('__attribute__((constructor))', 1)[1])
        self.assertRegex(part.read_text(), r'#define FL_SWIFT_DEADLINE_CALLED\n#include "../linux-ui-observer/swift_deadline.m"\n')
        launcher = (self.RUNTIME / 'arm-display/launcher.c').read_text()
        self.assertEqual(launcher.count('FROSTLINE_SERVICE_PAUSES'), 1)
        self.assertGreater(launcher.index('denv_set(&e,"FROSTLINE_SERVICE_PAUSES","1")'), launcher.index('static long daemon_spawn(int idx) {'))
        self.assertRegex(part.read_text(), r'static void frostline_service_pauses_init\(void\) \{\n    if \(!getenv\("FROSTLINE_SERVICE_PAUSES"\)\) return;\n')

    def test_which_service_gets_them(self):
        """One that an app's question brought, on every iOS; the phone's own (securityd) on iOS 27 only, where securityd asked for iCloud without a rest
        and used a processor (MEASURED); an app under test never, it has a library of its own. The launcher's own lines, with a job and an environment."""
        launcher = (self.RUNTIME / 'arm-display/launcher.c').read_text()
        start = launcher.index('      { const char *every=denv_get(&e,"LINUX_DISPLAY_JOB_PAUSES");')
        lines = launcher[start:launcher.index('goto env_fail;} }\n', start) + len('goto env_fail;} }\n')]
        cc = shutil.which('cc') or shutil.which('clang')
        if not cc:
            self.skipTest('needs a C compiler')
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder, 't.c')
            source.write_text(r"""
#include <stdio.h>
#include <string.h>
struct denv { const char *every, *given; }; struct job { int service; };
static const char *denv_get(struct denv *e, const char *k) { return strcmp(k, "LINUX_DISPLAY_JOB_PAUSES") ? 0 : e->every; }
static void denv_unset(struct denv *e, const char *k) { if (!strcmp(k, "LINUX_DISPLAY_JOB_PAUSES")) e->every = 0; }
static int denv_set(struct denv *e, const char *k, const char *v) { (void)k; e->given = v; return 0; }
static int daemon_tag_is_top_app(const char *tag) { return !strncmp(tag, "app_", 4); }
static void one(const char *every, int service, const char *tag) { struct denv e = {every, 0}; struct job j = {service}, *sp = &j;
%s
 printf("%%s%%s ", e.given ? e.given : "none", e.every ? "+left" : ""); return; env_fail: return; }
int main(void) { one(0, 0, "securityd"); one(0, 1, "homed"); one("1", 0, "securityd"); one("1", 1, "homed"); one("1", 0, "app_t"); one("0", 0, "securityd"); return 0; }
""" % lines)
            subprocess.run([cc, '-w', '-o', source.with_suffix(''), source], check=True)
            self.assertEqual(subprocess.run([source.with_suffix('')], capture_output=True, text=True, check=True).stdout.split(), ['none', '1', '1', '1', 'none', 'none'])
        text = (self.RUNTIME / 'app-runner/run.py').read_text()
        scope = {}
        body = [n for n in ast.parse(text).body if getattr(n, 'name', None) == 'job_pauses']
        exec(compile(ast.Module(body, []), 'run.py', 'exec'), scope)
        self.assertEqual([scope['job_pauses'](own_cache) for own_cache in (True, False)], ['1', ''])
        self.assertIn("            pauses = job_pauses(own_row is not None)\n            if pauses:\n                env['LINUX_DISPLAY_JOB_PAUSES'] = pauses\n", text)

    def test_that_copy_neither_starts_by_itself_nor_silences_an_extensions(self):
        """the library is in extensions too: with a mark of its own there the extension's copy would leave the work to one that nobody calls"""
        cc = shutil.which('cc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        lines = re.search(r'^#ifdef FL_SWIFT_DEADLINE_CALLED\n.*?^#endif\n', SOURCE, re.S | re.M)[0]
        start = re.search(r'^.*static void frostline_swift_deadline_install\(void\) \{$', SOURCE, re.M)[0]
        for called, flag in (True, ['-DFL_SWIFT_DEADLINE_CALLED']), (False, []):
            seen = subprocess.run([cc, '-E', '-P', *flag, '-'], input='#define FL_FIRST_COPY(m) MARK(m)\n' + lines + start, capture_output=True, text=True, check=True).stdout
            self.assertEqual(('MARK(' in seen, 'constructor' in seen), (not called, not called), seen)
            self.assertEqual('return !dlsym(RTLD_DEFAULT, "frostline_swift_deadline_mark")' in seen, called, 'a service inside a framework has the extension\'s copy')


if __name__ == '__main__':
    unittest.main()
