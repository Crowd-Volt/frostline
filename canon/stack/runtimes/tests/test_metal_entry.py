"""runtime/indium-metal/fl_metal_entry.h: where Metal has no file (iOS 27), Metal's own function is replaced and the caller's address says who gets this
layer's device. Compiled and run on the host: who gets it, on which runtime anything is replaced at all, and that the new instructions jump where they should."""
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADERS = ROOT / 'runtime/indium-metal'

PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>
#include "fl_metal_entry.h"
#define ROOT "/runtime-resources/System/Library/"
static int bad;
static void want(const char *what, int got, int expected) { if (got != expected) { printf("%s: %d, expected %d\n", what, got, expected); bad++; } }
static long asked(void) { return 1; }
static long replaced(void) { return 2; }
int main(void) {
    /* a runtime whose Metal is a file keeps Metal's own function, in our own shared cache too (iOS 26.5) */
    want("in the cache, no file", fl_me_needed(0x80000085u, 0), 1);
    want("in the cache, with its file", fl_me_needed(0x80000085u, 1), 0);
    want("a file only", fl_me_needed(0x85u, 1), 0);
    want("neither in the cache nor a file", fl_me_needed(0x85u, 0), 0);
    /* who gets the device: the layer's rule for the path, and in QuartzCore the one call */
    want("a renderer", fl_me_gives_device(ROOT "PrivateFrameworks/VectorKit.framework/VectorKit", 100, 1, 0, 0, 0), 1);
    want("a framework that is no renderer", fl_me_gives_device(ROOT "Frameworks/CoreImage.framework/CoreImage", 100, 0, 0, 0, 0), 0);
    want("QuartzCore, the layer's call", fl_me_gives_device(ROOT "Frameworks/QuartzCore.framework/QuartzCore", 500, 1, 0, 0, 500), 1);
    want("QuartzCore, its own context", fl_me_gives_device(ROOT "Frameworks/QuartzCore.framework/QuartzCore", 504, 1, 0, 0, 500), 0);
    want("QuartzCore of another build", fl_me_gives_device(ROOT "Frameworks/QuartzCore.framework/QuartzCore", 500, 1, 0, 0, 0), 0);
    want("QuartzCore, every image asked for", fl_me_gives_device(ROOT "Frameworks/QuartzCore.framework/QuartzCore", 504, 1, 0, 1, 500), 1);
    want("our own library", fl_me_gives_device("/bin/LinuxUIObserver.dylib", 100, 1, 1, 0, 0), 0);
    want("nobody knows who", fl_me_gives_device(0, 100, 1, 0, 1, 0), 0);
    /* our own libraries go by name, and an app's never does */
    want("ours", fl_me_ours("/usr/lib/libFrostlineIndiumMetal.dylib") && fl_me_ours("/bin/LinuxUIKitMark.dylib") && fl_me_ours("FrostlineHostedTree.dylib"), 1);
    want("an app called Linux", fl_me_ours("/var/containers/Bundle/Application/1/LinuxNews.app/LinuxNews"), 0);
    want("Apple's", fl_me_ours(ROOT "Frameworks/Metal.framework/Metal"), 0);
#if defined(__aarch64__)
    /* the four instructions, in a function of their own: before, it answers 1; after, the call arrives in the other one */
    size_t page = (size_t)sysconf(_SC_PAGESIZE); uint32_t *f = mmap(0, page, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (f == MAP_FAILED) { printf("no page\n"); return 9; }
    fl_me_jump first = fl_me_jump_to((uintptr_t)asked), then = fl_me_jump_to((uintptr_t)replaced);
    want("bytes", (int)sizeof first, 16);
    memcpy(f, &first, 16); __builtin___clear_cache((char *)f, (char *)f + 16); want("a jump", (int)((long (*)(void))f)(), 1);
    memcpy(f, &then, 16); __builtin___clear_cache((char *)f, (char *)f + 16); want("another jump", (int)((long (*)(void))f)(), 2);
#endif
    return bad;
}
'''


class MetalEntry(unittest.TestCase):
    def test_who_gets_the_device_and_where_the_new_instructions_go(self):
        cc = shutil.which('clang') or shutil.which('cc') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 't.c').write_text(PROGRAM)
            subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-O1', '-I', str(HEADERS), '-o', d + '/t', d + '/t.c'], check=True, timeout=120)
            r = subprocess.run([d + '/t'], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, ''), platform.machine())


if __name__ == '__main__':
    unittest.main()
