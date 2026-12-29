"""Host tests for the Swift pauses (runtime/linux-ui-observer/swift_deadline.m): the conversion of a deadline, cut from the source as it is,
and stub_slot.h, which aims a cached library's import stub at a slot of ours. The stubs are made here and read back by a decoder
written on its own, not by the header's. On a phone only: how long a pause takes (runtime/linux-ui-observer/pauses)."""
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


class Services(unittest.TestCase):
    """A service of iOS has the same pauses as an app: it loads no library of an app's, so its own carries the mend and calls it."""

    RUNTIME = OBS.parent

    def test_the_library_of_every_service_calls_it_and_the_launcher_says_for_whom(self):
        mark, part = (self.RUNTIME / 'linux-uikit-mark' / name for name in ('uikit_mark.c', 'service_pauses.h'))
        self.assertIn('frostline_service_pauses_init();', mark.read_text().split('__attribute__((constructor))', 1)[1])
        self.assertRegex(part.read_text(), r'#define FL_SWIFT_DEADLINE_CALLED\n#include "../linux-ui-observer/swift_deadline.m"\n')
        launcher = (self.RUNTIME / 'arm-display/launcher.c').read_text()
        said = launcher.index('denv_set(&e,"FROSTLINE_SERVICE_PAUSES","1")')
        self.assertGreater(launcher.rindex('if(sp->service){', 0, said), launcher.rindex('denv_unset(&e,"XPC_SERVICE_NAME")', 0, said))
        self.assertEqual(launcher.count('FROSTLINE_SERVICE_PAUSES'), 1)
        # nowhere else: the phone's own background jobs carry the library too, and nobody has looked at what a longer pause does to them
        self.assertRegex(part.read_text(), r'static void frostline_service_pauses_init\(void\) \{\n    if \(!getenv\("FROSTLINE_SERVICE_PAUSES"\)\) return;\n')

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
