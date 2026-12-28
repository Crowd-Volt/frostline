"""Host tests (ASan/UBSan) for runtime/linux-ui-observer/fl_image_name.h, the install-name lookup the app-side add-image hooks
use to pick their images, and source checks that every such hook uses it instead of dladdr.

The regression: each hook called dladdr(mh) for every added image. dyld answers dladdr by walking all loaded images, so each
hook cost O(images^2) per launch; MEASURED 12-12 on a lab, four of them were 25 % of the app's main-thread AX init.

1. Lookup: a dylib answers its LC_ID_DYLIB name; an executable and a bundle (no LC_ID_DYLIB) answer NULL; a 32-bit header,
   a zero or oversized cmdsize, a name offset outside its command and an unterminated name answer NULL, never a read past
   the load commands (ASan).
2. Leaf: the last path component; a bare name is its own leaf.
3. Wiring: each add-image hook includes the header and reads the install name, and none calls dladdr.
No Apple headers: the Mach-O structs are stubbed."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUNTIME = REPO / 'runtime'
HEADER = RUNTIME / 'linux-ui-observer' / 'fl_image_name.h'

LOADER = r'''
#pragma once
#include <stdint.h>
#define MH_MAGIC 0xfeedfaceu
#define MH_MAGIC_64 0xfeedfacfu
#define MH_EXECUTE 0x2
#define MH_DYLIB 0x6
#define MH_BUNDLE 0x8
#define LC_SEGMENT_64 0x19
#define LC_ID_DYLIB 0xd
#define LC_LOAD_DYLIB 0xc
struct mach_header { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags; };
struct mach_header_64 { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
union lc_str { uint32_t offset; };
struct dylib { union lc_str name; uint32_t timestamp, current_version, compatibility_version; };
struct dylib_command { uint32_t cmd, cmdsize; struct dylib dylib; };
struct segment_command_64 { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize;
                            int32_t maxprot, initprot; uint32_t nsects, flags; };
'''

PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "fl_image_name.h"
#include "fl_cached_image.h"
static int failed;
#define EXPECT_STR(got, want) do { const char *g_ = (got), *w_ = (want); \
    if ((g_ == NULL) != (w_ == NULL) || (g_ && strcmp(g_, w_))) { printf("line %d: %s, want %s\n", __LINE__, g_ ? g_ : "NULL", w_ ? w_ : "NULL"); failed = 1; } } while (0)

/* An image as dyld maps it: header, a __TEXT segment, a load-dylib command, then (when id) LC_ID_DYLIB naming NAME.
   Exactly as big as its load commands, so any read past them trips ASan. */
static unsigned char *image(uint32_t filetype, const char *id, size_t *size_out) {
    size_t nl = id ? strlen(id) + 1 : 0, idsize = (sizeof(struct dylib_command) + nl + 7) & ~(size_t)7;
    size_t lsize = sizeof(struct dylib_command) + 16;
    size_t size = sizeof(struct mach_header_64) + sizeof(struct segment_command_64) + lsize + (id ? idsize : 0);
    unsigned char *p = calloc(1, size), *c = p + sizeof(struct mach_header_64);
    struct mach_header_64 *mh = (struct mach_header_64 *)p;
    mh->magic = MH_MAGIC_64; mh->filetype = filetype;
    struct segment_command_64 *sg = (struct segment_command_64 *)c;
    sg->cmd = LC_SEGMENT_64; sg->cmdsize = sizeof(*sg); memcpy(sg->segname, "__TEXT", 7); c += sg->cmdsize; mh->ncmds++;
    struct dylib_command *ld = (struct dylib_command *)c;   /* a dependency's name must not be taken for the image's own */
    ld->cmd = LC_LOAD_DYLIB; ld->cmdsize = (uint32_t)lsize; ld->dylib.name.offset = sizeof(*ld); memcpy(c + sizeof(*ld), "/usr/lib/libA", 14);
    c += lsize; mh->ncmds++;
    if (id) {
        struct dylib_command *d = (struct dylib_command *)c;
        d->cmd = LC_ID_DYLIB; d->cmdsize = (uint32_t)idsize; d->dylib.name.offset = sizeof(*d); memcpy(c + sizeof(*d), id, nl);
        c += idsize; mh->ncmds++;
    }
    mh->sizeofcmds = (uint32_t)(c - p - sizeof(*mh));
    *size_out = size;
    return p;
}
static struct dylib_command *id_cmd(unsigned char *p) {
    return (struct dylib_command *)(p + sizeof(struct mach_header_64) + sizeof(struct segment_command_64) + sizeof(struct dylib_command) + 16);
}

int main(void) {
    size_t n;
    const char *ui = "/System/Library/Frameworks/SwiftUICore.framework/SwiftUICore";
    unsigned char *p = image(MH_DYLIB, ui, &n);
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), ui);
    EXPECT_STR(fl_image_leaf(fl_image_install_name((const struct mach_header *)p)), "SwiftUICore");
    free(p);

    p = image(MH_DYLIB, "@rpath/libApp.dylib", &n);
    EXPECT_STR(fl_image_leaf(fl_image_install_name((const struct mach_header *)p)), "libApp.dylib");
    free(p);

    p = image(MH_EXECUTE, NULL, &n); EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);
    p = image(MH_BUNDLE, NULL, &n); EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);
    EXPECT_STR(fl_image_install_name(NULL), NULL);
    EXPECT_STR(fl_image_leaf(NULL), NULL);
    EXPECT_STR(fl_image_leaf("Foundation"), "Foundation");

    p = image(MH_DYLIB, ui, &n); ((struct mach_header_64 *)p)->magic = MH_MAGIC;
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);

    p = image(MH_DYLIB, ui, &n); id_cmd(p)->dylib.name.offset = id_cmd(p)->cmdsize;          /* name outside its command */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);
    p = image(MH_DYLIB, ui, &n); id_cmd(p)->dylib.name.offset = 4;                            /* name inside the header fields */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);

    p = image(MH_DYLIB, "/a/b", &n);                                                           /* no NUL inside the command */
    { struct dylib_command *d = id_cmd(p); memset((unsigned char *)d + sizeof(*d), 'x', d->cmdsize - sizeof(*d)); }
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);

    p = image(MH_DYLIB, ui, &n); id_cmd(p)->cmdsize = 0;                                       /* would loop forever */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);
    p = image(MH_DYLIB, ui, &n); id_cmd(p)->cmdsize = 4096;                                    /* runs past the commands */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);
    p = image(MH_DYLIB, ui, &n); ((struct mach_header_64 *)p)->ncmds = 1000;                   /* more commands than bytes */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), ui); free(p);
    p = image(MH_DYLIB, ui, &n); ((struct mach_header_64 *)p)->sizeofcmds -= 8;                /* last command cut short */
    EXPECT_STR(fl_image_install_name((const struct mach_header *)p), NULL); free(p);

    /* the Metal layer's own reader: a name only for an image of the shared cache, where it is the path that dladdr gives */
#define PATH_OF(p) fl_cached_image_path((const struct mach_header_64 *)(p))
#define IN_CACHE(p) ((struct mach_header_64 *)(p))->flags = 0x80000000u
    p = image(MH_DYLIB, ui, &n); EXPECT_STR(PATH_OF(p), NULL); IN_CACHE(p); EXPECT_STR(PATH_OF(p), ui);
    id_cmd(p)->dylib.name.offset = id_cmd(p)->cmdsize; EXPECT_STR(PATH_OF(p), NULL); id_cmd(p)->cmdsize = 0; EXPECT_STR(PATH_OF(p), NULL); free(p);
    p = image(MH_EXECUTE, NULL, &n); IN_CACHE(p); EXPECT_STR(PATH_OF(p), NULL); free(p);
    EXPECT_STR(PATH_OF(NULL), NULL);

    if (!failed) puts("image name ok");
    return failed;
}
'''

# (file under runtime/, the add-image hook's first line, the helper that decides) — the helper is the hook itself unless named
HOOKS = [
    ('app-runner/ax_lookup_cache.m', 'static void fl_ax_image_added(const struct mach_header *mh, intptr_t slide) {', '"../linux-ui-observer/fl_image_name.h"'),
    ('app-runner/diag_hooks.m', 'static int fl_image_enables(const struct mach_header *mh) {', '"../linux-ui-observer/fl_image_name.h"'),
    ('app-runner/ui_observer.m', 'static void fl_cvms_added(const struct mach_header *mh, intptr_t slide) {', '"../linux-ui-observer/fl_image_name.h"'),
    ('linux-ui-observer/gl_clip_edge.m', 'static void added(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/iosurface_oneway.m', 'static void added(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/vmc_qos_guard.m', 'static void added(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/rb_shadow_guard.m', 'static void rbg_add_image(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/share_sheet.m', 'static void frostline_ss_image(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/swift_deadline.m', 'static void fl_image_added(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-ui-observer/extension_registry.m', 'static void frostline_ext_image(const struct mach_header *mh, intptr_t slide) {', '"fl_image_name.h"'),
    ('linux-uikit-mark/uikit_mark.c', 'static void frostline_uikit_image(const struct mach_header *mh, intptr_t slide) {', '"../linux-ui-observer/fl_image_name.h"'),
]


def cc() -> str | None:
    return shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')


class Lookup(unittest.TestCase):
    def test_header(self) -> None:
        c = cc()
        if not c:
            self.skipTest('no host C compiler')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'mach-o').mkdir()
            (Path(d) / 'mach-o' / 'loader.h').write_text(LOADER)
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(PROGRAM)
            b = subprocess.run([c, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', d, '-I', str(HEADER.parent), '-I', str(RUNTIME / 'indium-metal'), str(src), '-o', str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(b.returncode, 0, b.stderr)
            r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('image name ok', r.stdout)


class Wiring(unittest.TestCase):
    def test_hooks_read_the_install_name(self) -> None:
        for rel, first, include in HOOKS:
            with self.subTest(rel):
                src = (RUNTIME / rel).read_text()
                self.assertIn('#include ' + include, src)
                start = src.index(first)
                body = src[start:src.index('\n}\n', start)]
                self.assertIn('fl_image_install_name(mh)', body)
                self.assertNotIn('dladdr(', body)
                self.assertNotIn('_dyld_image_count(', body)   # a walk of our own is no better
                hook = first[first.index(' ', 7) + 1:first.index('(')]
                if hook in ('fl_ax_image_added', 'fl_cvms_added', 'rbg_add_image', 'frostline_ss_image', 'frostline_uikit_image', 'added'):
                    self.assertIn('_dyld_register_func_for_add_image(%s)' % hook, src)

    def test_the_names_are_the_ones_that_the_libraries_carry(self) -> None:
        """The five that wait for one library look for its own name now. With another one the hook waits for ever and says nothing.
        READ in the libraries of iOS 26.5: each carries its path in the runtime, GLEngine too, which is a library in a .bundle folder.
        ExtensionFoundation lies in two folders and carries the public one in both. An app's own copy of libswift_Concurrency carries @rpath."""
        for rel, hook, name in (
            ('gl_clip_edge.m', 'added', '!strstr(name, "/OpenGLES.framework/GLEngine.bundle/GLEngine")'),
            ('iosurface_oneway.m', 'added', 'strcmp(name, "/System/Library/Frameworks/IOSurface.framework/IOSurface")'),
            ('vmc_qos_guard.m', 'added', 'strcmp(name, "/System/Library/Frameworks/MediaToolbox.framework/MediaToolbox")'),
            ('extension_registry.m', 'frostline_ext_image', 'strcmp(name, "/System/Library/Frameworks/ExtensionFoundation.framework/ExtensionFoundation")'),
            ('swift_deadline.m', 'fl_image_added', 'strcmp(fl_image_leaf(name), "libswift_Concurrency.dylib") || atomic_load(&fl_done)'),
        ):
            with self.subTest(rel):
                src = (RUNTIME / 'linux-ui-observer' / rel).read_text()
                body = src[src.index(f'static void {hook}('):]
                self.assertIn(f'if (!name || {name}) return;', body[:body.index('\n}\n')])

    def test_the_log_hook_compares_a_pointer_with_the_range_of_all_eight_first(self) -> None:
        """A loop over eight names for each pointer of 1,100 libraries was part of 35 ms of a start. The range has to come from every one of the eight,
        or one outside it would never be hooked."""
        src = (RUNTIME / 'app-runner/diag_hooks.m').read_text()
        added = src[src.index('static void fl_rebind_image('):]
        first = added.index('if ((uintptr_t)ptrs[k] < fl_real_first || (uintptr_t)ptrs[k] > fl_real_last) continue;')
        self.assertLess(first, added.index('for (size_t r = 0; r < FL_NREBIND; r++) {'))
        start = src[src.index('__attribute__((constructor)) static void fl_diag_init('):]
        every = start[start.index('uintptr_t real = (uintptr_t)*fl_rebinds[r].real;') - 60:]
        self.assertIn('for (size_t r = 0; r < FL_NREBIND; r++) {', every[:60])
        self.assertIn('if (real < fl_real_first) fl_real_first = real;\n        if (real > fl_real_last) fl_real_last = real;', every)
        self.assertLess(start.index('fl_real_last = real;'), start.index('_dyld_register_func_for_add_image(fl_rebind_image)'))

    def test_the_metal_layer_asks_dyld_only_for_an_image_outside_the_cache(self) -> None:
        src = (RUNTIME / 'indium-metal/FLIndiumMetal.mm').read_text()
        start = src.index('static void fl_image_added(const struct mach_header *mh0, intptr_t slide) {')
        body = src[start:src.index('\n}\n', start)]
        self.assertIn('const char *path = fl_cached_image_path(mh);\n    if (!path) {', body)
        self.assertEqual(body.count('dladdr('), 1)


if __name__ == '__main__':
    unittest.main()
