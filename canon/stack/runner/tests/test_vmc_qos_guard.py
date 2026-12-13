"""Host tests (ASan/UBSan, with mutation checks) for the video quality-of-service guard (metal-batch-13):
runtime/linux-ui-observer/fl_vmc_qos_guard.h (the decision), the hook in vmc_qos_guard.m run against a fake MediaToolbox,
entry_patch.h (the 16-byte entry branch), and source checks of how vmc_qos_guard.m installs itself.

1. Decision: a step up at the floor (1) or above is refused; below the floor, steps down and the guard off go through.
2. Switch: on by default (root 12-11, with #2242); only FROSTLINE_VIDEO_QOS_GUARD=0 turns it off.
3. The hook as written in vmc_qos_guard.m: reads the level at vmc+608, returns without calling MediaToolbox when refused,
   calls it with the same arguments otherwise, logs the first refusal and then at powers of two.
4. Mutation: removing each guard in a copy of the header or the hook makes the test program fail.
5. entry_patch.h: every atomic store is aligned to its size (an unaligned 64-bit store-release is SIGBUS on arm64), the
   stores come in order (literal before the branch words; `b .` first at 4 mod 8), and the 16 bytes end as ldr/br/literal.
On a lab only: the anchor matches the runtime's MediaToolbox and Swifty360's video no longer freezes (DESIGN-vmc-qos-guard.md)."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBS = REPO / 'runtime' / 'linux-ui-observer'
HEADER = OBS / 'fl_vmc_qos_guard.h'
APP = OBS / 'vmc_qos_guard.m'
PATCH = OBS / 'entry_patch.h'

DECISION = r'''
#include <stdio.h>
#include "fl_vmc_qos_guard.h"
static int failed;
#define EXPECT(got, want) do { long g_ = (long)(got); if (g_ != (long)(want)) { printf("line %d: %ld, want %ld\n", __LINE__, g_, (long)(want)); failed = 1; } } while (0)
int main(void) {
    EXPECT(fl_vmc_qos_floor("1"), 1);
    EXPECT(fl_vmc_qos_floor(0), 1);                                   /* unset: on */
    EXPECT(fl_vmc_qos_floor("0"), -1);                                /* the off switch */
    EXPECT(fl_vmc_qos_floor(""), 1);
    EXPECT(fl_vmc_qos_floor("00"), 1);
    EXPECT(fl_vmc_qos_floor("yes"), 1);
    int f = fl_vmc_qos_floor("1");
    EXPECT(fl_vmc_qos_refuse(f, 0, 1), 0);    /* all frames -> non-droppable: allowed */
    EXPECT(fl_vmc_qos_refuse(f, 1, 1), 1);    /* non-droppable -> I-frames only: refused */
    EXPECT(fl_vmc_qos_refuse(f, 2, 1), 1);    /* already above (climbed before the guard): no further */
    EXPECT(fl_vmc_qos_refuse(f, 4, 3), 1);
    EXPECT(fl_vmc_qos_refuse(f, 1, -1), 0);   /* steps down always go through */
    EXPECT(fl_vmc_qos_refuse(f, 3, -1), 0);
    EXPECT(fl_vmc_qos_refuse(f, 1, 0), 1);    /* dir 0: MediaToolbox normalizes it to +1 */
    EXPECT(fl_vmc_qos_refuse(f, 0, 0), 0);
    EXPECT(fl_vmc_qos_refuse(-1, 1, 1), 0);   /* guard off */
    EXPECT(fl_vmc_qos_refuse(-1, 3, 1), 0);
    EXPECT(fl_vmc_qos_log_at(0), 0);
    EXPECT(fl_vmc_qos_log_at(1), 1);
    EXPECT(fl_vmc_qos_log_at(2), 1);
    EXPECT(fl_vmc_qos_log_at(3), 0);
    EXPECT(fl_vmc_qos_log_at(64), 1);
    EXPECT(fl_vmc_qos_log_at(65), 0);
    EXPECT(FL_VMC_QOS_LEVEL_OFFSET, 608);
    EXPECT(fl_vmc_qos_role_ok(0, 0), 1);                     /* LinuxUIObserver's copy: the app */
    EXPECT(fl_vmc_qos_role_ok(0, "com.apple.WebKit.WebContent"), 1);
    EXPECT(fl_vmc_qos_role_ok(1, "com.apple.WebKit.WebContent"), 1);   /* the bridge's copy in a WebKit helper */
    EXPECT(fl_vmc_qos_role_ok(1, 0), 0);                     /* the bridge's copy in the app: the observer's copy owns it */
    EXPECT(fl_vmc_qos_role_ok(1, ""), 0);
    if (!failed) printf("decision ok\n");
    return failed;
}
'''

# The hook exactly as vmc_qos_guard.m has it (cut from the source), against a fake vmc struct and a fake original.
HOOK = r'''
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "fl_vmc_qos_guard.h"
typedef void (*AdjustFn)(void *vmc, int dir);
static AdjustFn g_real;
static int g_floor = -1;
static atomic_ulong g_refused;
static char logbuf[4096]; static int loglines;
static void say(const char *s) { strncat(logbuf, s, sizeof logbuf - strlen(logbuf) - 1); loglines++; }
static int calls, last_dir; static void *last_vmc;
static void fake(void *vmc, int dir) { calls++; last_vmc = vmc; last_dir = dir; if (vmc) *(int *)((char *)vmc + 608) += dir; }
@HOOK@
static int failed;
#define EXPECT(got, want) do { long g_ = (long)(got); if (g_ != (long)(want)) { printf("line %d: %ld, want %ld\n", __LINE__, g_, (long)(want)); failed = 1; } } while (0)
int main(void) {
    static long vmcbuf[128];
    char *vmc = (char *)vmcbuf;
    int *level = (int *)(vmc + 608);
    g_real = fake;
    g_floor = -1;                     /* off: everything goes through */
    adjust(vmc, 1); adjust(vmc, 1);
    EXPECT(calls, 2); EXPECT(*level, 2); EXPECT(last_vmc == vmc, 1);
    *level = 0; calls = 0; g_floor = fl_vmc_qos_floor("1");
    adjust(vmc, 1);                   /* 0 -> 1 allowed */
    EXPECT(calls, 1); EXPECT(last_dir, 1); EXPECT(*level, 1);
    for (int i = 0; i < 5; i++) adjust(vmc, 1);   /* refused at 1: MediaToolbox not called */
    EXPECT(calls, 1); EXPECT(*level, 1);
    EXPECT(atomic_load(&g_refused), 5);
    EXPECT(loglines, 3);              /* refusals 1, 2 and 4 */
    EXPECT(strstr(logbuf, "frostline-video-qos refused=4 level=1\n") != 0, 1);
    adjust(vmc, -1);                  /* step down goes through */
    EXPECT(calls, 2); EXPECT(last_dir, -1); EXPECT(*level, 0);
    *level = 3; adjust(vmc, 1); EXPECT(calls, 2); adjust(vmc, -1); EXPECT(calls, 3); EXPECT(*level, 2);
    adjust(0, -1);                    /* NULL: the original decides, as without the guard */
    EXPECT(calls, 4);
    if (!failed) printf("hook ok\n");
    return failed;
}
'''

PATCH_PROGRAM = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
static int failed, stores;
static struct { void *p; uint64_t v; int bits; uint64_t lit; } seq[8]; static uint64_t *litp;
static void rec(void *p, uint64_t v, int bits) { if (stores < 8) { seq[stores].p = p; seq[stores].v = v; seq[stores].bits = bits; __builtin_memcpy(&seq[stores].lit, litp, 8); } stores++; }
static void st64(void *p, uint64_t v) { if ((uintptr_t)p & 7) { printf("unaligned 64-bit store at %% 8 = %d\n", (int)((uintptr_t)p & 7)); failed = 1; } __builtin_memcpy(p, &v, 8); rec(p, v, 64); }
static void st32(void *p, uint32_t v) { if ((uintptr_t)p & 3) { printf("unaligned 32-bit store\n"); failed = 1; } __builtin_memcpy(p, &v, 4); rec(p, v, 32); }
#define FL_ENTRY_STORE64(p, v) st64((p), (v))
#define FL_ENTRY_STORE32(p, v) st32((p), (v))
#define FL_ENTRY_FLUSH(p, n) ((void)(p), (void)(n))
#include "entry_patch.h"
int main(void) {
    for (int off = 0; off <= 12; off += 4) {
        static uint64_t buf[6];
        uint32_t *site = (uint32_t *)((char *)buf + off);
        for (int i = 0; i < 4; i++) site[i] = 0xd10583ffu + (uint32_t)i;   /* some entry */
        litp = (uint64_t *)(void *)(site + 2); stores = 0;
        fl_entry_write(site, 0x1122334455667788ull);
        /* order: the branch words become visible only after the literal they jump through is in place */
        if (off % 8 == 0) {
            if (stores != 1 || seq[0].bits != 64 || seq[0].p != site || seq[0].lit != 0x1122334455667788ull) { printf("off %d: aligned order\n", off); failed = 1; }
        } else {
            if (stores != 3 || seq[0].p != site || seq[0].v != 0x14000000u || seq[1].p != site + 1 || seq[1].lit != 0x1122334455667788ull
                || seq[2].p != site || seq[2].v != 0x58000050u) { printf("off %d: unaligned order\n", off); failed = 1; }
        }
        uint64_t lit; __builtin_memcpy(&lit, site + 2, 8);
        if (site[0] != 0x58000050u || site[1] != 0xd61f0200u || lit != 0x1122334455667788ull) { printf("off %d: wrong words\n", off); failed = 1; }
    }
    if (!failed) printf("patch ok\n");
    return failed;
}
'''

HEADER_MUTATIONS = [
    ('return floor >= 0 && dir >= 0 && level >= floor;', 'return floor >= 0 && dir >= 0;'),         # level check dropped
    ('return floor >= 0 && dir >= 0 && level >= floor;', 'return floor >= 0 && level >= floor;'),   # direction dropped
    ('return floor >= 0 && dir >= 0 && level >= floor;', 'return dir >= 0 && level >= floor;'),     # off switch dropped
    ('return floor >= 0 && dir >= 0 && level >= floor;', 'return floor >= 0 && dir >= 0 && level > floor;'),
    ('return floor >= 0 && dir >= 0 && level >= floor;', 'return floor >= 0 && dir > 0 && level >= floor;'),  # dir 0 let through
    ("return sw && sw[0] == '0' && !sw[1] ? -1 : FL_VMC_QOS_FLOOR;", "return sw && sw[0] == '0' ? -1 : FL_VMC_QOS_FLOOR;"),
    ("return sw && sw[0] == '0' && !sw[1] ? -1 : FL_VMC_QOS_FLOOR;", "return sw ? -1 : FL_VMC_QOS_FLOOR;"),            # any value turns it off
    ("return sw && sw[0] == '0' && !sw[1] ? -1 : FL_VMC_QOS_FLOOR;", "return sw && sw[0] == '0' && !sw[1] ? -1 : -1;"),  # never on
    ('FL_VMC_QOS_FLOOR = 1 }', 'FL_VMC_QOS_FLOOR = 2 }'),
    ('return n && !(n & (n - 1));', 'return n != 0;'),
    ('return !helper_only || (wk_service && wk_service[0]);', 'return 1;'),                     # bridge copy in the app too
    ('return !helper_only || (wk_service && wk_service[0]);', 'return !helper_only || wk_service;'),   # empty service counted
    ('return !helper_only || (wk_service && wk_service[0]);', 'return wk_service && wk_service[0];'),  # observer copy needs a service
]

HOOK_MUTATIONS = [
    ('        return;\n    }\n    g_real(vmc, dir);', '    }\n    g_real(vmc, dir);'),               # refused still calls
    ('if (vmc && fl_vmc_qos_refuse(g_floor, level, dir))', 'if (vmc && fl_vmc_qos_refuse(g_floor, 0, dir))'),
    ('(const char *)vmc + FL_VMC_QOS_LEVEL_OFFSET', '(const char *)vmc + 600'),   # the tiers array, not the level
    ('g_real(vmc, dir);', 'g_real(vmc, 1);'),
]


def cc():
    return shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')


def build_and_run(test, header_dir, program):
    c = cc()
    if not c:
        test.skipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        src, exe = Path(d) / 't.c', Path(d) / 't'
        src.write_text(program)
        b = subprocess.run([c, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-g', '-fsanitize=address,undefined',
                            '-fno-sanitize-recover=all', '-I', str(header_dir), str(src), '-o', str(exe)],
                           capture_output=True, text=True)
        test.assertEqual(b.returncode, 0, b.stderr)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})


def hook_source(app_text):
    start = app_text.index('static void adjust(void *vmc, int dir) {')
    return app_text[start:app_text.index('\n}\n', start) + 3]


class Decision(unittest.TestCase):
    def test_header(self):
        r = build_and_run(self, OBS, DECISION)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('decision ok', r.stdout)

    def test_header_mutations_fail(self):
        src = HEADER.read_text()
        for old, new in HEADER_MUTATIONS:
            with self.subTest(mutation=new):
                self.assertEqual(src.count(old), 1, old)
                with tempfile.TemporaryDirectory() as d:
                    (Path(d) / HEADER.name).write_text(src.replace(old, new))
                    r = build_and_run(self, d, DECISION)
                    self.assertNotEqual(r.returncode, 0, 'mutation survived: ' + new)


class Hook(unittest.TestCase):
    def test_hook_as_written(self):
        r = build_and_run(self, OBS, HOOK.replace('@HOOK@', hook_source(APP.read_text())))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('hook ok', r.stdout)

    def test_hook_mutations_fail(self):
        hook = hook_source(APP.read_text())
        for old, new in HOOK_MUTATIONS:
            with self.subTest(mutation=new):
                self.assertEqual(hook.count(old), 1, old)
                r = build_and_run(self, OBS, HOOK.replace('@HOOK@', hook.replace(old, new)))
                self.assertNotEqual(r.returncode, 0, 'mutation survived: ' + new)


class EntryPatch(unittest.TestCase):
    def test_aligned_stores_every_offset(self):
        r = build_and_run(self, OBS, PATCH_PROGRAM)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('patch ok', r.stdout)

    def test_store_order_mutations_fail(self):
        # the literal must be in place before the branch words that jump through it; at 4 mod 8 the entry waits on `b .`
        src = PATCH.read_text()
        lit = '        memcpy(site + 2, &to, 8);\n'
        pair = '        FL_ENTRY_STORE64(site, ((uint64_t)FL_ENTRY_BR_X16 << 32) | FL_ENTRY_LDR_X16_8);\n'
        wait = '    FL_ENTRY_STORE32(site, FL_ENTRY_B_SELF);\n    FL_ENTRY_FLUSH(site, 4);\n'
        for old, new in ((lit + pair, pair + lit), (wait, '')):
            with self.subTest(mutation=new or 'no b .'):
                self.assertEqual(src.count(old), 1, old)
                with tempfile.TemporaryDirectory() as d:
                    (Path(d) / PATCH.name).write_text(src.replace(old, new))
                    r = build_and_run(self, d, PATCH_PROGRAM)
                    self.assertNotEqual(r.returncode, 0, 'order mutation survived')
                    self.assertIn('order', r.stdout)

    def test_unconditional_64bit_store_fails(self):
        # a single 64-bit store wherever the site is: SIGBUS at 4 mod 8 on arm64 (MEASURED, metal-batch-11)
        src = PATCH.read_text()
        old = 'if (((uintptr_t)site & 7) == 0) {'
        self.assertEqual(src.count(old), 1)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / PATCH.name).write_text(src.replace(old, 'if (1) {'))
            r = build_and_run(self, d, PATCH_PROGRAM)
            self.assertNotEqual(r.returncode, 0, 'unaligned store not caught')
            self.assertIn('unaligned 64-bit store', r.stdout)


class Wiring(unittest.TestCase):
    def test_install(self):
        src = APP.read_text()
        self.assertIn('#include "fl_vmc_qos_guard.h"', src)
        self.assertIn('#include "entry_patch.h"', src)
        init = src[src.index('static void frostline_vmc_qos_guard_init(void) {'):]
        self.assertIn('g_floor = fl_vmc_qos_floor(getenv("FROSTLINE_VIDEO_QOS_GUARD"));', init)   # on unless =0, read once
        self.assertLess(init.index('if (g_floor < 0 || !fl_vmc_qos_role_ok(FL_VMC_QOS_HELPER_ONLY, getenv("FROSTLINE_WK_SERVICE"))) return;'),
                        init.index('_dyld_register_func_for_add_image(added);'))
        # the observer's copy (no define) installs in the app; only the bridge's compile sets the define
        self.assertIn('#ifndef FL_VMC_QOS_HELPER_ONLY', src)
        self.assertIn('#define FL_VMC_QOS_HELPER_ONLY 0', src)
        install = src[src.index('static void install('):src.index('static void added(')]
        self.assertIn('FL_ANCHOR(vmc_qos_entry, header)', install)
        # the whole 0x60 bytes the anchor pins are hashed before anything is written
        self.assertIn('CC_SHA256(site, 0x60, d)', install)
        self.assertIn('entry->sha_bytes != 0x60', install)
        self.assertLess(install.index('memcmp(d, entry->sha256, sizeof d)'), install.index('mmap('))
        self.assertLess(install.index('memcmp(d, entry->sha256, sizeof d)'), install.index('mprotect((void *)lo'))
        self.assertIn('frostline-video-qos: anchor mismatch, guard off', install)
        self.assertIn('fl_entry_write(site, (uint64_t)adjust)', install)
        self.assertLess(install.index('g_real = (AdjustFn)tramp;'), install.index('fl_entry_write('))
        self.assertLess(install.index('PROT_READ | PROT_WRITE | PROT_EXEC)'), install.index('g_real = (AdjustFn)tramp;'))
        # the trampoline is never writable and executable at once
        self.assertNotIn('PROT_READ | PROT_WRITE | PROT_EXEC, MAP_ANON', install)
        # the dyld add-image callback only checks the anchor and patches
        for call in ('dlopen(', 'dlsym(', 'malloc(', 'xpc_', 'dispatch_', 'getenv(', 'pthread_'):
            self.assertNotIn(call, install, call)
        added = src[src.index('static void added('):src.index('__attribute__((constructor))')]
        self.assertIn('"/System/Library/Frameworks/MediaToolbox.framework/MediaToolbox"', added)

    def test_webkit_bridge_links_the_helper_copy(self):
        # metal-batch-14: WebContent plays <video> and loads FrostlineWebKitBridge, not LinuxUIObserver
        run = (REPO / 'runtime/demoapp-launch/run.py').read_text()
        block = run[run.index("if args.webkit_bridge:   # lab 4 L4-0003"):run.index("record['webkit_bridge'] = {")]
        self.assertIn("('webkit-vmc-qos-guard-compile', SRC / 'linux-ui-observer/vmc_qos_guard.m', run / 'webkit_vmc_qos_guard.o', ['-O2', '-DFL_VMC_QOS_HELPER_ONLY=1'])", block)
        # the bridge's own compile keeps its recorded argv (-O0, no define)
        self.assertIn("('webkit-bridge-compile', wk_source, wk_obj, ['-O0'])", block)
        self.assertIn("'-fobjc-arc', '-fblocks', *opt, '-g', '-Wall', '-Wextra', '-c', src, '-o', obj]", block)
        link = block[block.index("command('webkit-bridge-link'"):]
        self.assertIn("wk_obj, run / 'webkit_vmc_qos_guard.o', run / 'webkit_iosurface_oneway.o', '-o', wk_dylib", link)
        self.assertLess(block.index("'webkit-vmc-qos-guard-compile'"), block.index("command('webkit-bridge-link'"))
        # the observer's copy is built without the define
        obs = run[run.index("vq_source = observer_o2("):].split('\n', 1)[0]
        self.assertNotIn('FL_VMC_QOS_HELPER_ONLY', obs)

    def test_anchor_row_pins_96_bytes(self):
        src = APP.read_text()
        block = src[src.index('/* BEGIN GENERATED'):src.index('/* END GENERATED')]
        row = re.search(r'fl_anchor_vmc_qos_entry\[\][^{]*\{\s*\{"ios-26\.5-23F77", \{[^}]*\}, (0x[0-9a-f]+), 0, \{0\}, (\d+),', block)
        self.assertIsNotNone(row, 'no 23F77 row for vmc_qos_entry')
        self.assertEqual(int(row.group(2)), 96)
        self.assertEqual(row.group(1), '0x9fb28')


if __name__ == '__main__':
    unittest.main()
