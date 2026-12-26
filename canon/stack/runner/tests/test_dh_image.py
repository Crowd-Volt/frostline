"""lab 2 t176 + fix-1215: runtime/arm-genuine-ca/dh_image.h compiled into a host program (stub Mach-O headers, no Apple SDK).

A fake image in this process's memory plays a cached image (MH_DYLIB_IN_CACHE, __DATA_CONST moved, __TEXT trimmed so zero
slack follows it) and a file plays its on-disk copy. Checked: the translation (identity for __TEXT, moved for __DATA_CONST,
0 outside a segment), refusals (a moved section, another UUID, no on-disk file), the uncached identity without a file read;
the island writer (fix-1215: only inside the runner's reservation, LINUX_DISPLAYHOST_ISLANDS; two islands never overlap; a
reservation that is dirty, off the host's last __TEXT page, under another loaded image's segment, out of reach, or absent
places nothing); dh_islands_ready (DisplayHost start); and dh_code_same's rewrite rule (fix-1215: ADRP + LDR/ADD pairs proven
by their target; the same opcode and registers with another immediate, an immediate without its ADRP, SUB, another register
and any uncached difference refuse)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/dh_image.h'
CC = shutil.which('cc')

LOADER = r'''
#include <stdint.h>
#define MH_MAGIC_64 0xfeedfacfu
#define CPU_TYPE_ARM64 0x0100000c
#define LC_SEGMENT_64 0x19
#define LC_UUID 0x1b
struct mach_header { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags; };
struct mach_header_64 { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
struct segment_command_64 { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize;
                            int32_t maxprot, initprot; uint32_t nsects, flags; };
struct section_64 { char sectname[16], segname[16]; uint64_t addr, size; uint32_t offset, align, reloff, nreloc, flags,
                    reserved1, reserved2, reserved3; };
'''
DYLD = r'''
#include <stdint.h>
struct mach_header;
uint32_t _dyld_image_count(void);
const struct mach_header *_dyld_get_image_header(uint32_t);
const char *_dyld_get_image_name(uint32_t);
'''
CACHECTL = 'static inline void sys_icache_invalidate(void *p, unsigned long n) { (void)p; (void)n; }\n'

PROGRAM = r'''
#define _GNU_SOURCE   /* glibc's Dl_info */
#include "dh_image.h"
#include <stdlib.h>

static unsigned char *region; static size_t PG; static const char *PATH; static int nimages = 1;
uint32_t _dyld_image_count(void) { return (uint32_t)nimages; }
const struct mach_header *_dyld_get_image_header(uint32_t i) {
    return i == 0 ? (const struct mach_header *)region : i == 1 ? (const struct mach_header *)(region + 6 * PG) : NULL;
}
const char *_dyld_get_image_name(uint32_t i) { return i == 0 ? PATH : i == 1 ? "/neighbour" : NULL; }
/* dladdr for the fake image (this program's definition preempts libc's): its header is the image base, its file PATH */
int dladdr(const void *a, Dl_info *info) {
    if ((const unsigned char *)a < region || (const unsigned char *)a >= region + 16 * PG) return 0;
    memset(info, 0, sizeof(*info)); info->dli_fbase = region; info->dli_fname = PATH; return 1;
}

/* an image: header + __TEXT (sections __text at +0x400), __DATA_CONST (__const at its start), __LINKEDIT, LC_UUID */
static size_t image(unsigned char *p, uint64_t text, uint64_t text_size, uint64_t dc, uint64_t le, uint32_t flags, unsigned char u, uint64_t shift) {
    struct mach_header_64 *mh = (struct mach_header_64 *)p; memset(mh, 0, sizeof(*mh));
    mh->magic = MH_MAGIC_64; mh->cputype = CPU_TYPE_ARM64; mh->filetype = 6; mh->flags = flags;
    unsigned char *c = p + sizeof(*mh);
    struct { const char *n; uint64_t a, s; const char *sn; uint64_t sa, ss; } segs[3] = {
        {"__TEXT", text, text_size, "__text", text + 0x400 + shift, 0x800},
        {"__DATA_CONST", dc, 0x1000, "__const", dc, 0x100}, {"__LINKEDIT", le, 0x1000, NULL, 0, 0}};
    for (int i = 0; i < 3; i++) {
        struct segment_command_64 *sg = (struct segment_command_64 *)c; memset(sg, 0, sizeof(*sg));
        sg->cmd = LC_SEGMENT_64; strncpy(sg->segname, segs[i].n, 16); sg->vmaddr = segs[i].a; sg->vmsize = segs[i].s;
        sg->nsects = segs[i].sn ? 1 : 0; sg->cmdsize = sizeof(*sg) + sg->nsects * sizeof(struct section_64);
        if (segs[i].sn) { struct section_64 *s = (struct section_64 *)(sg + 1); memset(s, 0, sizeof(*s));
            strncpy(s->sectname, segs[i].sn, 16); strncpy(s->segname, segs[i].n, 16); s->addr = segs[i].sa; s->size = segs[i].ss; }
        c += sg->cmdsize; mh->ncmds++;
    }
    struct load_command *uu = (struct load_command *)c; uu->cmd = LC_UUID; uu->cmdsize = 24; memset(c + 8, u, 16); c += 24; mh->ncmds++;
    mh->sizeofcmds = (uint32_t)(c - p - sizeof(*mh));
    return (size_t)(c - p);
}
static uint32_t adrp(unsigned rd, int64_t pages) {
    uint32_t v = (uint32_t)pages & 0x1fffffu;
    return 0x90000000u | ((v & 3u) << 29) | ((v >> 2) << 5) | rd;
}
static int same(uint32_t *live, const uint32_t *pinned, size_t n) { return dh_code_same(live, pinned, n); }

int main(int argc, char **argv) {
    if (argc != 3) return 89;
    const char *mode = argv[1]; PATH = argv[2];
    PG = (size_t)getpagesize();
    region = mmap(NULL, 16 * PG, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (region == MAP_FAILED) return 90;
    uintptr_t R = (uintptr_t)region;
    /* the loaded (cached) image: __TEXT 2 pages minus 0x100, __DATA_CONST 8 pages further on */
    uint64_t tsize = 2 * PG - 0x100;
    int moved = !strcmp(mode, "moved"), uuid = !strcmp(mode, "uuid"), uncached = !strcmp(mode, "uncached");
    image(region, R, tsize, R + 10 * PG, R + 12 * PG, uncached ? 0 : 0x80000000u, 0x11, moved ? 0x10 : 0);
    /* its on-disk copy: __TEXT at 0 (0x3000 long), __DATA_CONST right after */
    unsigned char disk[4096]; memset(disk, 0, sizeof(disk));
    size_t n = image(disk, 0, 0x3000, 0x3000, 0x4000, 0, uuid ? 0x22 : 0x11, 0);
    if (strcmp(mode, "nofile")) { FILE *f = fopen(PATH, "wb"); if (!f || fwrite(disk, 1, n, f) != n) return 91; fclose(f); }
    if (!strcmp(mode, "overlap")) {   /* the review's case: another image's segment begins at the reservation's first byte */
        nimages = 2;   /* its __TEXT at R+6*PG; its __DATA at R+tsize (vmaddr relative to its own __TEXT) */
        image(region + 6 * PG, 0x100000, 0x1000, 0x100000 - (6 * PG - tsize), 0x100000 + 0x2000, 0x80000000u, 0x33, 0);
    }
    /* the runner's reservation: the slack after __TEXT, below the next page boundary */
    char env[512];
    uint64_t rel = (tsize + 15) & ~(uint64_t)15, lim = (tsize + PG - 1) & ~(uint64_t)(PG - 1);
    if (!strcmp(mode, "elsewhere")) rel = 2 * PG + 0x100;   /* past the host's last __TEXT page */
    snprintf(env, sizeof(env), "%s>%s@0x%llx+0x%llx", !strcmp(mode, "otherimage") ? "/other" : PATH, PATH,
             (unsigned long long)rel, (unsigned long long)(lim > rel ? lim - rel : 0x40));
    if (strcmp(mode, "nores")) setenv(DH_ISLAND_ENV, env, 1);
    struct dh_img im;
    int rc = dh_img_open(&im, region, PATH);
    printf("open rc=%d cached=%d why=%s\n", rc, im.cached, im.why);
    /* the same image asked for by a patch's row: of an iOS 27, which has no file, and of 26.5 */
    struct dh_img r27, r26; int c27 = dh_img_row(&r27, region, "ios-27.2-24B8117"), c26 = dh_img_row(&r26, region, "ios-26.5-23F77");
    printf("row27 rc=%d at=%+ld why=%s\n", c27, c27 ? 0L : (long)(dh_img_addr(&r27, 10 * PG + 0x10, 8) - R), r27.why);
    printf("row26 rc=%d at=%+ld why=%s\n", c26, c26 ? 0L : (long)(dh_img_addr(&r26, uncached ? 10 * PG + 0x10 : 0x3010, 8) - R), r26.why);
    if (rc) return 0;
    printf("text 0x500 -> %+ld\n", (long)(dh_img_addr(&im, 0x500, 8) - R));
    printf("data 0x3010 -> %+ld\n", (long)(dh_img_addr(&im, 0x3010, 8) - R));
    printf("data2 %+ld\n", (long)(dh_img_addr(&im, 10 * PG + 0x10, 8) - R));
    printf("past-text %lu\n", (unsigned long)dh_img_addr(&im, tsize - 4, 8));
    printf("nowhere %lu\n", (unsigned long)dh_img_addr(&im, 0x9000, 4));
    printf("seg-end 0x3010 -> 0x%lx\n", (unsigned long)dh_img_seg_end(&im, 0x3010));
    if (uncached) {
        uint32_t pinned[2] = {0xd503201fu, 0xd65f03c0u}, *live = (uint32_t *)(region + 0x600);
        live[0] = 0xd503201fu; live[1] = 0xd65f03c1u;
        printf("code-uncached %d\n", same(live, pinned, 8));
        return 0;
    }
    char why[160] = "";
    if (!strcmp(mode, "dirty")) region[tsize + 40] = 1;
    printf("ready %d %s\n", dh_islands_ready(why, sizeof(why)), why);
    why[0] = 0;
    uint32_t code[12]; for (int i = 0; i < 12; i++) code[i] = 0x11110000u + i;
    void *a = dh_island_put(region, R + 0x500, R + 0x600, code, 16, why, sizeof(why));
    printf("island1 %+ld %s\n", a ? (long)((uintptr_t)a - R) : -1L, why);
    void *b = dh_island_put(region, R + 0x500, R + 0x500, code, 48, why, sizeof(why));
    printf("island2 %+ld %s\n", b ? (long)((uintptr_t)b - R) : -1L, why);
    if (a && memcmp(a, code, 16)) return 92;
    if (b && memcmp(b, code, 48)) return 93;
    void *c = dh_island_put(region, R + (200u << 20), R + (200u << 20), code, 16, why, sizeof(why));
    printf("far %s %s\n", c ? "placed" : "refused", why);
    void *d = dh_island_put(region, R + 0x500, R + 0x500, code, 256, why, sizeof(why));
    printf("big %s %s\n", d ? "placed" : "refused", why);
    if (!strcmp(mode, "names")) {   /* dyld's names for a cached image: the install path, or it under the runtime root */
        const char *q = "/System/Library/Q.framework/Q";
        setenv("DYLD_ROOT_PATH", "/Volumes/SystemRoot/var/v/p/runtime-resources/", 1);
        printf("name-install %d\n", dh_same_install(q, q));
        printf("name-systemroot %d\n", dh_same_install("/Volumes/SystemRoot/System/Library/Q.framework/Q", q));
        printf("name-root %d\n", dh_same_install("/Volumes/SystemRoot/var/v/p/runtime-resources/System/Library/Q.framework/Q", q));
        printf("name-view %d\n", dh_same_install("/var/v/p/runtime-resources/System/Library/Q.framework/Q", q));
        printf("name-other-root %d\n", dh_same_install("/tmp/x/System/Library/Q.framework/Q", q));
        printf("name-other-image %d\n", dh_same_install("/System/Library/Q.framework/QQ", q));
        printf("name-suffix-only %d\n", dh_same_install("/xSystem/Library/Q.framework/Q", q));
        return 0;
    }
    if (strcmp(mode, "ok")) return 0;
    /* dh_code_same on a window at text +0x600 (live R+0x600):
     *   adrp x8, slot page; ldr x1, [x8, #0x10]   -> the slot __DATA_CONST+0x10 (disk 0x3010; live R+10*PG+0x10)
     *   adrp x9, slot page; ldr x2, [x9, #0x18]   -> the slot __DATA_CONST+0x18 holding R+0x700 (live: adrp x9 + add x2,x9,#0x700)
     *   adrp x10, page; add x10, x10, #0x40       -> __DATA_CONST+0x40
     *   ret, nop */
    int64_t dpage = (int64_t)(0x3000 >> 12), lpage = (int64_t)((((R + 10 * PG) & ~(uintptr_t)0xfff) - ((R + 0x600) & ~(uintptr_t)0xfff)) >> 12);
    uint32_t pinned[8] = {adrp(8, dpage), 0xf9400901u, adrp(9, dpage), 0xf9400d22u, adrp(10, dpage), 0x9101014au, 0xd65f03c0u, 0xd503201fu};
    *(uint64_t *)(R + 10 * PG + 0x18) = R + 0x700;
    uint32_t *live = (uint32_t *)(region + 0x600); memcpy(live, pinned, 32);
    printf("code-equal %d\n", same(live, pinned, 32));
    live[0] = adrp(8, lpage); live[2] = adrp(9, (int64_t)(((R + 0x700) >> 12) - ((R + 0x608) >> 12))); live[3] = 0x911c0122u;
    live[4] = adrp(10, lpage); live[5] = 0x9101014au + ((uint32_t)(((R + 10 * PG + 0x40) & 0xfff) - 0x40) << 10);
    printf("code-rewritten %d\n", same(live, pinned, 32));
    uint32_t keep[8]; memcpy(keep, live, 32);
    live[1] = 0xf9400d01u;   /* ldr x1, [x8, #0x18]: the same opcode and registers, another immediate */
    printf("code-wrong-imm %d\n", same(live, pinned, 32)); memcpy(live, keep, 32);
    live[3] = 0x911c4122u;   /* add x2, x9, #0x710: a GOT load made the address of another target */
    printf("code-wrong-got %d\n", same(live, pinned, 32)); memcpy(live, keep, 32);
    live[0] = adrp(9, lpage);   /* adrp into another register */
    printf("code-other-reg %d\n", same(live, pinned, 32)); memcpy(live, keep, 32);
    live[6] = 0xd65f03c1u;   /* a word the builder never writes */
    printf("code-other %d\n", same(live, pinned, 32)); memcpy(live, keep, 32);
    { uint32_t p2[2] = {0x91004000u, 0xd65f03c0u}; uint32_t *l2 = (uint32_t *)(region + 0x680);
      l2[0] = 0x913ffc00u; l2[1] = 0xd65f03c0u;   /* add x0, x0, #0x10 -> #0xfff with no ADRP (the review's probe) */
      printf("code-lone-imm %d\n", same(l2, p2, 8));
      l2[0] = 0xd1004000u;   /* -> sub x0, x0, #0x10 */
      printf("code-sub %d\n", same(l2, p2, 8)); }
    return 0;
}
'''


@unittest.skipUnless(CC, 'requires a C compiler')
class DhImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        for rel, text in (('mach-o/loader.h', LOADER), ('mach-o/dyld.h', DYLD), ('libkern/OSCacheControl.h', CACHECTL)):
            (t / 'inc' / rel).parent.mkdir(parents=True, exist_ok=True)
            (t / 'inc' / rel).write_text(text)
        shutil.copy(HEADER, t / 'dh_image.h')
        (t / 'prog.c').write_text(PROGRAM)
        cls.exe = t / 'prog'
        r = subprocess.run([CC, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(t / 'inc'), '-I', str(t),
                            str(t / 'prog.c'), '-o', str(cls.exe)], capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(r.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_mode(self, mode):
        path = os.path.join(self.tmp.name, 'disk-' + mode)
        r = subprocess.run([str(self.exe), mode, path], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return dict(line.split(' ', 1) for line in r.stdout.strip().splitlines())

    def test_cached_translation(self):
        out = self.run_mode('ok')
        page = os.sysconf('SC_PAGE_SIZE')
        self.assertEqual(out['open'], 'rc=0 cached=1 why=')
        self.assertEqual(out['text'], '0x500 -> +1280')                       # __TEXT: identity
        self.assertEqual(out['data'], '0x3010 -> %+d' % (10 * page + 0x10))  # __DATA_CONST: the loaded segment
        self.assertEqual(out['past-text'], '0')                              # beyond the trimmed cache __TEXT
        self.assertEqual(out['nowhere'], '0')
        self.assertEqual(out['seg-end'], '0x3010 -> 0x%x' % (0x3000 + 0x1000))

    def test_islands_fill_the_reservation_without_overlap_and_refuse_out_of_reach(self):
        out = self.run_mode('ok')
        page = os.sysconf('SC_PAGE_SIZE')
        tend = 2 * page - 0x100
        self.assertEqual(out['ready'].split()[0], '0')
        self.assertEqual(out['island1'].split()[0], '%+d' % tend)
        self.assertEqual(out['island2'].split()[0], '%+d' % (tend + 16))
        self.assertIn('refused', out['far']); self.assertIn('out of reach', out['far'])
        self.assertIn('refused', out['big']); self.assertIn('full', out['big'])   # 0x100 - 64 left

    def test_code_window_accepts_only_proven_pair_rewrites(self):
        out = self.run_mode('ok')
        self.assertEqual((out['code-equal'], out['code-rewritten']), ('1', '1'))
        for k in ('code-wrong-imm', 'code-wrong-got', 'code-other-reg', 'code-other', 'code-lone-imm', 'code-sub'):
            self.assertEqual(out[k], '0', k)

    def test_uncached_code_must_be_equal(self):
        self.assertEqual(self.run_mode('uncached')['code-uncached'], '0')

    def test_dirty_reservation_places_nothing(self):
        out = self.run_mode('dirty')   # a non-zero byte 40 bytes into the reservation, past the 16 bytes asked for: still refused
        self.assertEqual(out['ready'].split()[0], '-1')
        self.assertEqual(out['island1'].split()[0], '-1')
        self.assertIn('not zero', out['island1'])

    def test_a_segment_at_the_reservation_places_nothing(self):
        out = self.run_mode('overlap')   # review P1: the old allocator wrote its island into another image's segment
        self.assertEqual(out['ready'].split()[0], '-1')
        self.assertIn('overlaps a loaded segment', out['ready'])
        self.assertEqual(out['island1'].split()[0], '-1')

    def test_a_reservation_off_the_last_text_page_places_nothing(self):
        out = self.run_mode('elsewhere')
        self.assertEqual(out['ready'].split()[0], '-1')
        self.assertIn("last __TEXT page", out['island1'])

    def test_no_reservation_or_another_images_places_nothing(self):
        for mode in ('nores', 'otherimage'):
            out = self.run_mode(mode)
            self.assertEqual(out['island1'].split()[0], '-1', mode)
            self.assertEqual(out['ready'].split()[0], '-1' if mode == 'nores' else '0', mode)
        self.assertIn('no island reservation', self.run_mode('otherimage')['island1'])

    def test_an_island_host_is_found_by_its_install_path_under_the_runtime_root_only(self):
        out = self.run_mode('names')
        for k in ('name-install', 'name-systemroot', 'name-root', 'name-view'):
            self.assertEqual(out[k], '1', k)
        for k in ('name-other-root', 'name-other-image', 'name-suffix-only'):
            self.assertEqual(out[k], '0', k)

    def test_a_moved_section_refuses(self):
        self.assertEqual(self.run_mode('moved')['open'], 'rc=-1 cached=1 why=section __TEXT,__text moved or resized in the cache')

    def test_another_uuid_refuses(self):
        self.assertEqual(self.run_mode('uuid')['open'], 'rc=-1 cached=1 why=LC_UUID differs from the on-disk image')

    def test_no_on_disk_file_refuses(self):
        self.assertTrue(self.run_mode('nofile')['open'].startswith('rc=-1 cached=1 why=cached image, on-disk file not readable'))

    def test_uncached_is_identity_without_a_file(self):
        out = self.run_mode('uncached')   # writes the file, but an uncached image never reads it
        self.assertEqual(out['open'], 'rc=0 cached=0 why=')
        page = os.sysconf('SC_PAGE_SIZE')
        self.assertEqual(out['data2'], '%+d' % (10 * page + 0x10))   # the loaded layout is the layout

    def test_a_row_of_ios_27_is_an_offset_in_the_cache_and_asks_for_no_file(self):
        there = 'rc=0 at=%+d why=' % (10 * os.sysconf('SC_PAGE_SIZE') + 0x10)
        for mode in ('ok', 'nofile', 'moved', 'uuid'):   # whatever lies at the library's path: iOS 27 has nothing there
            self.assertEqual(self.run_mode(mode)['row27'], there, mode)
        self.assertEqual(self.run_mode('uncached')['row27'], 'rc=-1 at=+0 why=not from the shared cache')

    def test_a_row_of_26_5_is_still_checked_against_the_file(self):
        there = 'rc=0 at=%+d why=' % (10 * os.sysconf('SC_PAGE_SIZE') + 0x10)
        self.assertEqual(self.run_mode('ok')['row26'], there)
        self.assertEqual(self.run_mode('uncached')['row26'], there)
        for mode in ('moved', 'uuid', 'nofile'):
            self.assertTrue(self.run_mode(mode)['row26'].startswith('rc=-1 '), mode)


if __name__ == '__main__':
    unittest.main()
