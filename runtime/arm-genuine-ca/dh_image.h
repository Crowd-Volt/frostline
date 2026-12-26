/* lab 2 t176: DisplayHost's pinned offsets when its images come from the dyld shared cache (FROSTLINE_DISPLAYHOST_CACHE).
 *
 * Every DisplayHost pin is an offset from the image's mach header, measured on the ON-DISK image (__TEXT at 0). The cache
 * builder keeps __TEXT where it was relative to the header, and keeps every section at the same offset inside its segment,
 * but moves the other segments (MEASURED lab 2 t176, 23F77: QuartzCore __DATA_CONST at text+0x32c000 on disk, text+0x5b077a00
 * in the cache; 34/34 QuartzCore, 31/31 FrontBoardServices, 25/25 libxpc, 11/11 libsystem_platform sections at the same
 * in-segment offset and size). So:
 *   - dh_img_open() reads the image's on-disk load commands (same install path), and for a cached image requires the same
 *     LC_UUID and every on-disk section at the same offset and size inside the same-named loaded segment. Not cached: identity
 *     (no file read; today's behaviour).
 *   - dh_img_addr(img, off, len): the loaded address of an on-disk offset range, 0 when it is not inside one segment.
 *   - dh_island_put(): the branch islands DisplayHost's hooks used to mmap within +-128 MiB of the patched code cannot be placed
 *     that way inside the cache mapping (the range is the cache). For a cached site, the island goes only in a reservation the
 *     runner proved on the cache (LINUX_DISPLAYHOST_ISLANDS, fix-1215): zero bytes on the host image's last __TEXT page after
 *     its __TEXT, owned by no segment of any cache image (MEASURED 23F77: QuartzCore has 0xf40 such bytes). The caller's own
 *     mmap loop still runs for an uncached image.
 *   - dh_code_same(): a cached method window may differ from the on-disk bytes only by the cache builder's ADRP/LDR/ADD pair
 *     rewrites, each proven by its target (fix-1215).
 * The runner checks the same rules on the cache file before it lets DisplayHost map the cache (dh_cache_pins.py), and loads
 * DisplayHost uncached on any mismatch. Every hook still checks its own pinned words before it writes. */
#ifndef FL_DH_IMAGE_H
#define FL_DH_IMAGE_H
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <libkern/OSCacheControl.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#ifndef DH_MH_DYLIB_IN_CACHE
#define DH_MH_DYLIB_IN_CACHE 0x80000000u
#endif
/* fix-1215 (review P1 "incomplete table"): what this DisplayHost build needs from a cached image, declared in the source next
 * to the code that pins it. dh_cache_pins.py reads these lines from the kit's sealed sources (the ones this build compiled)
 * and refuses the cache unless the runtime's pin table lists exactly this set; each is a compile-time check that the literal
 * equals the constant the code uses (EXPR). One declaration per line, every argument a literal except EXPR:
 *   DH_CACHE_TEXT(ID, INSTALL, EXPR, OFF, LEN)                patched/compared __TEXT bytes [OFF, OFF+LEN)
 *   DH_CACHE_POINTERS(ID, INSTALL, EXPR, OFF, "SLOT=TARGET,...")  pointer slots at OFF+8*SLOT (TARGET 0 = NULL)
 *   DH_CACHE_SCAN(ID, INSTALL, EXPR, OFF, END, TARGET, MIN)    at least MIN slots in [OFF, END) hold TARGET
 *   DH_CACHE_ISLAND(ID, INSTALL, EXPR, SIZE, SITE...)          one island of SIZE bytes branched to from every SITE
 *   DH_CACHE_CODE(ID, INSTALL, EXPR, OFF, LEN)                 a method window dh_code_same compares with the on-disk file
 * OFF/SITE are on-disk __TEXT-relative offsets of the image INSTALL. */
#define DH_CACHE_TEXT(id, install, expr, off, len) _Static_assert((expr) == (off), "dh cache pin " id)
#define DH_CACHE_POINTERS(id, install, expr, off, slots) _Static_assert((expr) == (off), "dh cache pin " id)
#define DH_CACHE_SCAN(id, install, expr, off, end, target, min) _Static_assert((expr) == (off), "dh cache pin " id)
#define DH_CACHE_ISLAND(id, install, expr, size, site, ...) _Static_assert((expr) == (site), "dh cache island " id)
#define DH_CACHE_CODE(id, install, expr, off, len) _Static_assert((expr) == (off), "dh cache code " id)
#define DH_FN static __attribute__((unused))
#define DH_MAX_SEG 12
#define DH_MAX_SECT 96

struct dh_img {
    uintptr_t base;   /* the loaded mach header = the start of __TEXT */
    int cached, ok;
    unsigned nseg;
    struct { char name[17]; uint64_t disk_rel, disk_size, live_rel, live_size; } seg[DH_MAX_SEG];
    char why[120];
};

struct dh_sect { char seg[17], sect[17]; uint64_t rel, size; };   /* rel: offset inside its segment */

/* segments (relative to __TEXT's vmaddr) and sections (relative to their segment) of a 64-bit arm64 image; -1 malformed */
DH_FN int dh_parse(const unsigned char *p, size_t n, struct dh_img *im, struct dh_sect *sects, unsigned *nsect, unsigned char uuid[16], int disk) {
    if (n < sizeof(struct mach_header_64)) return -1;
    const struct mach_header_64 *mh = (const struct mach_header_64 *)p;
    if (mh->magic != MH_MAGIC_64 || mh->cputype != CPU_TYPE_ARM64 || mh->sizeofcmds > n - sizeof(*mh)) return -1;
    const unsigned char *lc = p + sizeof(*mh), *end = lc + mh->sizeofcmds;
    uint64_t text = UINT64_MAX; unsigned ns = 0, nx = 0; int have_uuid = 0;
    for (int pass = 0; pass < 2; pass++) {
        const unsigned char *c = lc;
        for (uint32_t i = 0; i < mh->ncmds; i++) {
            if (c + 8 > end) return -1;
            const struct load_command *l = (const struct load_command *)c;
            if (l->cmdsize < 8 || c + l->cmdsize > end) return -1;
            if (l->cmd == LC_SEGMENT_64) {
                if (l->cmdsize < sizeof(struct segment_command_64)) return -1;
                const struct segment_command_64 *sg = (const struct segment_command_64 *)c;
                if (pass == 0) { if (!strncmp(sg->segname, "__TEXT", 16)) text = sg->vmaddr; }
                else if (strncmp(sg->segname, "__PAGEZERO", 16)) {
                    if (ns >= DH_MAX_SEG || sizeof(*sg) + (uint64_t)sg->nsects * sizeof(struct section_64) > l->cmdsize) return -1;
                    memcpy(im->seg[ns].name, sg->segname, 16); im->seg[ns].name[16] = 0;
                    uint64_t rel = sg->vmaddr - text;
                    if (disk) { im->seg[ns].disk_rel = rel; im->seg[ns].disk_size = sg->vmsize; }
                    else { im->seg[ns].live_rel = rel; im->seg[ns].live_size = sg->vmsize; }
                    const struct section_64 *s = (const struct section_64 *)(sg + 1);
                    for (uint32_t k = 0; k < sg->nsects && sects; k++) {
                        if (nx >= DH_MAX_SECT) return -1;
                        memcpy(sects[nx].seg, s[k].segname, 16); sects[nx].seg[16] = 0;
                        memcpy(sects[nx].sect, s[k].sectname, 16); sects[nx].sect[16] = 0;
                        sects[nx].rel = s[k].addr - sg->vmaddr; sects[nx].size = s[k].size; nx++;
                    }
                    ns++;
                }
            } else if (l->cmd == LC_UUID && pass == 1 && l->cmdsize >= 24) { memcpy(uuid, c + 8, 16); have_uuid = 1; }
            c += l->cmdsize;
        }
        if (pass == 0 && text == UINT64_MAX) return -1;
    }
    im->nseg = ns; if (nsect) *nsect = nx;
    return have_uuid ? 0 : -1;
}

/* the image's on-disk path as this process can open it (as pinnedImage / readableImage do) */
DH_FN int dh_open_disk(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd < 0 && path[0] == '/') {
        char mapped[1200];
        if (snprintf(mapped, sizeof(mapped), "/Volumes/SystemRoot%s", path) < (int)sizeof(mapped)) fd = open(mapped, O_RDONLY);
    }
    return fd;
}

/* base: the loaded mach header; path: its install path (dladdr's dli_fname). 0 ok; -1 refused (im->why says why). */
DH_FN int dh_img_open(struct dh_img *im, const void *base, const char *path) {
    memset(im, 0, sizeof(*im)); im->base = (uintptr_t)base;
    const struct mach_header_64 *mh = (const struct mach_header_64 *)base;
    if (!base || !path) { snprintf(im->why, sizeof(im->why), "no image"); return -1; }
    im->cached = (mh->flags & DH_MH_DYLIB_IN_CACHE) != 0;
    static struct dh_sect live[DH_MAX_SECT], disk[DH_MAX_SECT];   /* callers run at DisplayHost startup, one at a time */
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&lock);
    unsigned nl = 0, nd = 0; unsigned char lu[16], du[16]; int rc = -1;
    struct dh_img d; memset(&d, 0, sizeof(d));
    if (dh_parse((const unsigned char *)base, sizeof(*mh) + mh->sizeofcmds, im, live, &nl, lu, 0)) {
        snprintf(im->why, sizeof(im->why), "loaded header malformed"); goto out;
    }
    if (!im->cached) {   /* identity: the on-disk layout is the loaded layout */
        for (unsigned i = 0; i < im->nseg; i++) { im->seg[i].disk_rel = im->seg[i].live_rel; im->seg[i].disk_size = im->seg[i].live_size; }
        im->ok = 1; rc = 0; goto out;
    }
    {
        int fd = dh_open_disk(path);
        if (fd < 0) { snprintf(im->why, sizeof(im->why), "cached image, on-disk file not readable errno=%d", errno); goto out; }
        static unsigned char hdr[65536]; ssize_t n = pread(fd, hdr, sizeof(hdr), 0); close(fd);
        if (n <= 0 || dh_parse(hdr, (size_t)n, &d, disk, &nd, du, 1)) { snprintf(im->why, sizeof(im->why), "on-disk header unreadable or not thin arm64"); goto out; }
    }
    if (memcmp(lu, du, 16)) { snprintf(im->why, sizeof(im->why), "LC_UUID differs from the on-disk image"); goto out; }
    for (unsigned k = 0; k < nd; k++) {   /* every on-disk section: same segment, same offset inside it, same size */
        unsigned j = 0;
        while (j < nl && (strcmp(live[j].seg, disk[k].seg) || strcmp(live[j].sect, disk[k].sect))) j++;
        if (j == nl || live[j].rel != disk[k].rel || live[j].size != disk[k].size) {
            snprintf(im->why, sizeof(im->why), "section %s,%s moved or resized in the cache", disk[k].seg, disk[k].sect); goto out;
        }
    }
    for (unsigned i = 0; i < im->nseg; i++) {
        unsigned j = 0; while (j < d.nseg && strcmp(d.seg[j].name, im->seg[i].name)) j++;
        if (j == d.nseg) { im->seg[i].disk_rel = UINT64_MAX; im->seg[i].disk_size = 0; continue; }   /* not on disk: never translated */
        im->seg[i].disk_rel = d.seg[j].disk_rel; im->seg[i].disk_size = d.seg[j].disk_size;
    }
    for (unsigned i = 0; i < im->nseg; i++)
        if (!strcmp(im->seg[i].name, "__TEXT") && (im->seg[i].disk_rel || im->seg[i].live_rel)) { snprintf(im->why, sizeof(im->why), "__TEXT not at the header"); goto out; }
    im->ok = 1; rc = 0;
out:
    pthread_mutex_unlock(&lock);
    return rc;
}

/* the loaded address of the on-disk range [off, off+len), or 0 */
DH_FN uintptr_t dh_img_addr(const struct dh_img *im, uint64_t off, uint64_t len) {
    if (!im || !im->ok) return 0;
    for (unsigned i = 0; i < im->nseg; i++) {
        uint64_t r = im->seg[i].disk_rel;
        if (r == UINT64_MAX || off < r || off - r >= im->seg[i].disk_size) continue;
        uint64_t d = off - r;
        if (len > im->seg[i].disk_size - d || d + len > im->seg[i].live_size) return 0;
        return im->base + (uintptr_t)(im->seg[i].live_rel + d);
    }
    return 0;
}

/* the end of the on-disk segment holding off (exclusive, as an on-disk offset), or 0 */
DH_FN uint64_t dh_img_seg_end(const struct dh_img *im, uint64_t off) {
    if (!im || !im->ok) return 0;
    for (unsigned i = 0; i < im->nseg; i++) {
        uint64_t r = im->seg[i].disk_rel;
        if (r != UINT64_MAX && off >= r && off - r < im->seg[i].disk_size) {
            uint64_t live_end = r + im->seg[i].live_size, disk_end = r + im->seg[i].disk_size;
            return live_end < disk_end ? live_end : disk_end;
        }
    }
    return 0;
}

/* dh_img_open for the image whose header is base, its path from dladdr */
DH_FN int dh_img_for(struct dh_img *im, const void *base) {
    Dl_info di; memset(&di, 0, sizeof(di));
    if (!base || !dladdr(base, &di) || !di.dli_fname || di.dli_fbase != base) { memset(im, 0, sizeof(*im)); snprintf(im->why, sizeof(im->why), "dladdr failed"); return -1; }
    return dh_img_open(im, base, di.dli_fname);
}

/* A library that a runtime has only in Apple's shared cache: there is no file to compare with, and its rows are offsets in that
 * cache, so the loaded layout is the layout. Only for a caller whose row (by LC_UUID) says so: a runtime that has files goes the
 * way of dh_img_for. 0 ok. */
DH_FN int dh_img_cache_only(struct dh_img *im, const void *base) {
    memset(im, 0, sizeof(*im)); im->base = (uintptr_t)base; unsigned n = 0; unsigned char u[16];
    static struct dh_sect live[DH_MAX_SECT]; static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    const struct mach_header_64 *mh = (const struct mach_header_64 *)base;
    if (!mh || !(mh->flags & DH_MH_DYLIB_IN_CACHE)) { snprintf(im->why, sizeof(im->why), "not from the shared cache"); return -1; }
    pthread_mutex_lock(&lock); int bad = dh_parse((const unsigned char *)base, sizeof(*mh) + mh->sizeofcmds, im, live, &n, u, 0); pthread_mutex_unlock(&lock);
    if (bad) { snprintf(im->why, sizeof(im->why), "loaded header malformed"); return -1; }
    for (unsigned i = 0; i < im->nseg; i++) { im->seg[i].disk_rel = im->seg[i].live_rel; im->seg[i].disk_size = im->seg[i].live_size; }
    im->cached = 1; im->ok = 1; return 0;
}

/* does a row belong to an iOS 27? runtime: the row's own name, found by the LC_UUID of the image that is mapped */
DH_FN int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }

/* the image a patch's row was measured in: the loaded one on iOS 27, which has no file of a library, else the file (dh_img_for). 0 ok. */
DH_FN int dh_img_row(struct dh_img *im, const void *base, const char *runtime) {
    return dh_row_27(runtime) ? dh_img_cache_only(im, base) : dh_img_for(im, base);
}

DH_FN int dh_is_cached(const void *base) {
    return base && (((const struct mach_header_64 *)base)->flags & DH_MH_DYLIB_IN_CACHE) != 0;
}

/* fix-1215 (review P1 "rewrite masks"): the cache builder's three rewrites of a guarded code window, by exact encoding and
 * proven by their target, never by a bit mask alone. MEASURED fix-1215 on a lab, 23F77 cache 480d4fe9: in the 13 guarded
 * windows the only changed words are ADRP Xd and LDR Xt,[Xn,#imm] pairs; over the whole __text of the seven images, verified
 * pairs explain every changed word that has its ADRP in reach, and 1 of ~30k pairs (FrontBoardServices +0x5ff74, outside
 * any window) loads another slot (a coalesced GOT entry): that one is refused, as everything else is.
 *   1. ADRP Xd -> ADRP Xd (same Rd, another page);
 *   2. LDR Xt,[Xn,#imm] (64-bit, unsigned offset) -> the same opcode and registers, another imm12;
 *   3. LDR Xt,[Xn,#imm] -> ADD Xt,Xn,#imm (64-bit, no shift; a GOT load made an address computation);
 *   (and ADD Xd,Xn,#imm -> the same, another imm12: an ADRP+ADD address, same rule as 2)
 * A changed LDR/ADD must be the user of an ADRP of its base register in the window (an ADRP at the window's end is paired with
 * the next words, up to DH_PAIR_TAIL, on disk and live), and the pair's target must be what the on-disk pair addressed:
 *   rewrite 2: the live slot = the on-disk slot's loaded address (dh_img_addr);
 *   rewrite 3: the live address = the pointer the on-disk slot holds in this process (the value the old LDR loaded);
 *   ADD: the live address = the on-disk address's loaded address.
 * Any other changed word (another opcode, SUB, a 32-bit or shifted ADD, another register, an immediate without its ADRP, a
 * target that differs) refuses. dh_cache_pins.py checks the same rule on the cache files before DisplayHost may map it. */
#define DH_PAIR_TAIL 16u
DH_FN int dh_is_adrp(uint32_t w) { return (w & 0x9f000000u) == 0x90000000u; }
DH_FN int dh_is_ldrx(uint32_t w) { return (w & 0xffc00000u) == 0xf9400000u; }
DH_FN int dh_is_addx(uint32_t w) { return (w & 0xffc00000u) == 0x91000000u; }
DH_FN int dh_is_branch(uint32_t w) {   /* b/bl, br/blr/ret, cbz/cbnz, b.cond, tbz/tbnz: the pair's register is not followed past one */
    return (w & 0x7c000000u) == 0x14000000u || (w & 0xfe000000u) == 0xd6000000u || (w & 0x7e000000u) == 0x34000000u ||
           (w & 0xff000010u) == 0x54000000u || (w & 0x7e000000u) == 0x36000000u;
}
DH_FN int64_t dh_adrp_page(uint32_t w) {
    int64_t v = (int64_t)((((w >> 5) & 0x7ffffu) << 2) | ((w >> 29) & 3u));
    if (v >> 20) v -= (int64_t)1 << 21;
    return v * 4096;
}
typedef uintptr_t (*dh_tr_fn)(void *ctx, uint64_t disk_off, uint64_t len);   /* on-disk offset -> loaded address, 0 none */
typedef int (*dh_ld_fn)(void *ctx, uintptr_t at, uint64_t *value);           /* the pointer stored at a loaded address */

/* d/l: the on-disk and live words, n in the window and total with the tail; off: the window's on-disk __TEXT offset; pc0: its
 * live address. 1 = every changed word is one of the rewrites above with its target proven; 0 = refused (why says which). */
DH_FN int dh_rewrite_window(const uint32_t *d, const uint32_t *l, unsigned n, unsigned total, uint64_t off, uint64_t pc0,
                            dh_tr_fn tr, dh_ld_fn ld, void *ctx, char *why, size_t whylen) {
    unsigned char claimed[64]; memset(claimed, 0, sizeof(claimed));
    if (total > sizeof(claimed) || n > total) { snprintf(why, whylen, "window too long"); return 0; }
    for (unsigned i = 0; i < n; i++) {
        uint32_t a = d[i], b = l[i];
        if (!dh_is_adrp(a)) {
            if (a != b && !claimed[i]) { snprintf(why, whylen, "word %u %08x -> %08x is not a proven rewrite", i, a, b); return 0; }
            continue;
        }
        if (a != b && (!dh_is_adrp(b) || (a & 31u) != (b & 31u))) { snprintf(why, whylen, "word %u adrp -> %08x", i, b); return 0; }
        unsigned r = a & 31u, users[DH_PAIR_TAIL], nu = 0;
        for (unsigned k = i + 1; k < total && k <= i + DH_PAIR_TAIL; k++) {
            uint32_t w = d[k];
            if ((dh_is_ldrx(w) || dh_is_addx(w)) && ((w >> 5) & 31u) == r) { users[nu++] = k; if ((w & 31u) == r) break; continue; }
            if (dh_is_branch(w) || (w & 31u) == r) break;
        }
        int same = a == b;
        for (unsigned u = 0; u < nu; u++) same = same && d[users[u]] == l[users[u]];
        if (same) continue;
        if (!nu) { snprintf(why, whylen, "word %u changed adrp without its pair", i); return 0; }
        int64_t pd = (int64_t)((off + 4u * i) & ~(uint64_t)0xfff) + dh_adrp_page(a);
        int64_t pl = (int64_t)((pc0 + 4u * i) & ~(uint64_t)0xfff) + dh_adrp_page(b);
        for (unsigned u = 0; u < nu; u++) {
            unsigned k = users[u]; uint32_t x = d[k], y = l[k];
            uint64_t ix = (x >> 10) & 0xfffu, iy = (y >> 10) & 0xfffu, want = 0, got;
            if (((x >> 5) & 31u) != ((y >> 5) & 31u) || (x & 31u) != (y & 31u)) { snprintf(why, whylen, "word %u pair registers changed", k); return 0; }
            if (dh_is_ldrx(x) && dh_is_ldrx(y)) { want = tr(ctx, (uint64_t)(pd + (int64_t)(ix * 8)), 8); got = (uint64_t)(pl + (int64_t)(iy * 8)); }
            else if (dh_is_ldrx(x) && dh_is_addx(y)) {
                uintptr_t slot = tr(ctx, (uint64_t)(pd + (int64_t)(ix * 8)), 8);
                if (!slot || !ld(ctx, slot, &want)) want = 0;
                got = (uint64_t)(pl + (int64_t)iy);
            } else if (dh_is_addx(x) && dh_is_addx(y)) { want = tr(ctx, (uint64_t)(pd + (int64_t)ix), 1); got = (uint64_t)(pl + (int64_t)iy); }
            else { snprintf(why, whylen, "word %u %08x -> %08x is not a pair rewrite", k, x, y); return 0; }
            if (!want || want != got) { snprintf(why, whylen, "word %u target 0x%llx, expected 0x%llx", k, (unsigned long long)got, (unsigned long long)want); return 0; }
            claimed[k] = 1;
        }
    }
    return 1;
}
DH_FN uintptr_t dh_tr_live(void *ctx, uint64_t off, uint64_t len) { return dh_img_addr((const struct dh_img *)ctx, off, len); }
DH_FN int dh_ld_live(void *ctx, uintptr_t at, uint64_t *value) {
    (void)ctx; if (at & 7) return 0;
    *value = *(const uint64_t *)at; return 1;
}

/* the pinned code bytes (on-disk image, n bytes at the live address) are what is mapped: equal, or (only for an image the cache
 * holds) equal except words dh_rewrite_window proves. Every byte of an uncached image must be equal. 1 = same. */
DH_FN int dh_code_same(const void *live, const void *pinned, size_t n) {
    if (!memcmp(live, pinned, n)) return 1;
    Dl_info di; memset(&di, 0, sizeof(di));
    if ((n & 3) || n > 4 * 32 || ((uintptr_t)live & 3) || !dladdr(live, &di) || !di.dli_fname || !dh_is_cached(di.dli_fbase)) return 0;
    struct dh_img im;
    if (dh_img_for(&im, di.dli_fbase)) { fprintf(stderr, "frostline-dh-code refused: %s\n", im.why); return 0; }
    uint64_t off = (uintptr_t)live - (uintptr_t)di.dli_fbase, end = dh_img_seg_end(&im, off);
    unsigned w = (unsigned)(n / 4), total = w;
    uint32_t d[32 + DH_PAIR_TAIL], l[32 + DH_PAIR_TAIL];
    memcpy(d, pinned, n); memcpy(l, live, n);
    if (end > off + n) {   /* the tail, on disk (same file the pinned words came from) and live, inside the segment */
        uint64_t room = (end - off - n) / 4; unsigned t = room < DH_PAIR_TAIL ? (unsigned)room : DH_PAIR_TAIL;
        int fd = dh_open_disk(di.dli_fname);
        if (fd >= 0) {
            if (pread(fd, d + w, 4u * t, (off_t)(off + n)) == (ssize_t)(4u * t)) { memcpy(l + w, (const unsigned char *)live + n, 4u * t); total = w + t; }
            close(fd);
        }
    }
    char why[120] = "";
    if (dh_rewrite_window(d, l, w, total, off, (uintptr_t)live, dh_tr_live, dh_ld_live, &im, why, sizeof(why))) return 1;
    fprintf(stderr, "frostline-dh-code refused at +0x%llx: %s\n", (unsigned long long)off, why);
    return 0;
}

/* write len bytes (multiple of 4) to a code range in the cache: page(s) RWX, copy, icache, back to RX. 0 ok, else errno. */
DH_FN int dh_code_write(uintptr_t at, const void *code, size_t len) {
    size_t page = (size_t)getpagesize();
    uintptr_t lo = at & ~(uintptr_t)(page - 1), hi = (at + len + page - 1) & ~(uintptr_t)(page - 1);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC)) return errno ? errno : EPERM;
    memcpy((void *)at, code, len);
    sys_icache_invalidate((void *)at, len);
    return mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC) ? (errno ? errno : EPERM) : 0;
}

/* fix-1215 (review P1 "island writes"): a cached image's branch islands go ONLY in the reservations the runner proved on the
 * cache files (dh_cache_pins.py) and handed to DisplayHost in LINUX_DISPLAYHOST_ISLANDS:
 *     SITE_INSTALL>HOST_INSTALL@0xREL+0xLEN[;...]
 * SITE_INSTALL: the image whose code branches to the island; HOST_INSTALL: the cached image whose last __TEXT page holds the
 * reservation; REL/LEN: the reservation, from HOST's header. The runner proved, on the cache: the range lies after HOST's
 * __TEXT and below the next 4 KiB boundary (that page belongs to HOST's __TEXT), no segment of ANY cache image and no cache
 * header table overlaps it, the cache mapping holding it is R-X (text), and every byte is zero. Here, before a write (and at
 * DisplayHost start, dh_islands_ready, with an RWX/RX probe of the page): HOST is loaded and cached, the range is past HOST's
 * loaded __TEXT and on its last page, no loaded image's segment overlaps it, and the bytes are still zero. No reservation for
 * a site's image, or a failed check: no island (the hook stays off). */
#define DH_ISLAND_REACH (120ull << 20)
#define DH_ISLAND_ENV "LINUX_DISPLAYHOST_ISLANDS"
#define DH_MAX_RESV 8
struct dh_resv { char site[200], host[200]; uint64_t rel, len; uintptr_t at, used; };

/* dyld's name for an image is its install path, or that path under the runtime root it was loaded from: /Volumes/SystemRoot,
 * DYLD_ROOT_PATH, or DYLD_ROOT_PATH without its /Volumes/SystemRoot prefix (the view the process sees) */
DH_FN int dh_same_install(const char *loaded, const char *install) {
    if (!loaded || !install || install[0] != '/') return 0;
    size_t ll = strlen(loaded), li = strlen(install);
    if (ll < li || strcmp(loaded + ll - li, install)) return 0;
    size_t lp = ll - li;
    if (!lp || (lp == 19 && !strncmp(loaded, "/Volumes/SystemRoot", 19))) return 1;
    const char *root = getenv("DYLD_ROOT_PATH");
    if (!root) return 0;
    size_t lr = strlen(root);
    while (lr > 1 && root[lr - 1] == '/') lr--;
    if (lp == lr && !strncmp(loaded, root, lr)) return 1;
    return lr > 19 && !strncmp(root, "/Volumes/SystemRoot", 19) && lp == lr - 19 && !strncmp(loaded, root + 19, lp);
}
/* 0 parsed (n reservations), -1 malformed */
DH_FN int dh_resv_parse(const char *s, struct dh_resv *r, unsigned max, unsigned *n) {
    *n = 0;
    while (s && *s) {
        const char *gt = strchr(s, '>'), *at = gt ? strchr(gt, '@') : NULL, *semi = strchr(s, ';');
        if (!gt || !at || (semi && semi < at) || *n >= max) return -1;
        size_t ls = (size_t)(gt - s), lh = (size_t)(at - gt - 1);
        if (!ls || !lh || ls >= sizeof(r->site) || lh >= sizeof(r->host)) return -1;
        struct dh_resv *x = &r[*n]; memset(x, 0, sizeof(*x));
        memcpy(x->site, s, ls); memcpy(x->host, gt + 1, lh);
        char *e = NULL; x->rel = strtoull(at + 1, &e, 16);
        if (!e || *e != '+') return -1;
        x->len = strtoull(e + 1, &e, 16);
        if (!e || (*e && *e != ';') || !x->len) return -1;
        (*n)++; s = *e ? e + 1 : e;
    }
    return 0;
}
DH_FN uint64_t dh_text_size(const struct mach_header_64 *mh) {
    const unsigned char *c = (const unsigned char *)(mh + 1);
    for (uint32_t k = 0; k < mh->ncmds; k++) {
        const struct load_command *lc = (const struct load_command *)c;
        if (lc->cmd == LC_SEGMENT_64 && !strncmp(((const struct segment_command_64 *)c)->segname, "__TEXT", 16))
            return ((const struct segment_command_64 *)c)->vmsize;
        c += lc->cmdsize;
    }
    return 0;
}
/* [a, b) overlaps a segment of a loaded image (other than the reservation's own __TEXT, which ends before a) */
DH_FN int dh_loaded_overlap(uintptr_t a, uintptr_t b) {
    uint32_t count = _dyld_image_count();
    for (uint32_t i = 0; i < count; i++) {
        const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header(i);
        if (!mh || mh->magic != MH_MAGIC_64) continue;
        const unsigned char *c = (const unsigned char *)(mh + 1); uint64_t text = UINT64_MAX;
        for (int pass = 0; pass < 2; pass++) {
            c = (const unsigned char *)(mh + 1);
            for (uint32_t k = 0; k < mh->ncmds; k++) {
                const struct load_command *lc = (const struct load_command *)c;
                if (lc->cmd == LC_SEGMENT_64) {
                    const struct segment_command_64 *sg = (const struct segment_command_64 *)c;
                    if (pass == 0 && !strncmp(sg->segname, "__TEXT", 16)) text = sg->vmaddr;
                    if (pass == 1 && text != UINT64_MAX && strncmp(sg->segname, "__PAGEZERO", 16)) {
                        uintptr_t s = (uintptr_t)mh + (uintptr_t)(sg->vmaddr - text), e = s + (uintptr_t)sg->vmsize;
                        if (s < b && a < e) return 1;
                    }
                }
                c += lc->cmdsize;
            }
        }
    }
    return 0;
}
/* the reservation's loaded address after the checks above; probe: also make its page RWX and back to RX. 0 ok, -1 (why) */
DH_FN int dh_resv_check(struct dh_resv *r, int probe, char *why, size_t whylen) {
    const struct mach_header_64 *host = NULL;
    uint32_t count = _dyld_image_count();
    for (uint32_t i = 0; i < count && !host; i++)
        if (dh_same_install(_dyld_get_image_name(i), r->host)) host = (const struct mach_header_64 *)_dyld_get_image_header(i);
    if (!host || host->magic != MH_MAGIC_64) {   /* name the loaded image whose name ends like the host's, if any */
        const char *base = strrchr(r->host, '/'), *seen = NULL;
        for (uint32_t i = 0; i < count && !seen; i++) {
            const char *n = _dyld_get_image_name(i), *nb = n ? strrchr(n, '/') : NULL;
            if (nb && base && !strcmp(nb, base)) seen = n;
        }
        snprintf(why, whylen, "island host %s not loaded (%u images; same name: %.200s)", r->host, count, seen ? seen : "none");
        return -1;
    }
    if (!(host->flags & DH_MH_DYLIB_IN_CACHE)) { snprintf(why, whylen, "island host %s not cached", r->host); return -1; }
    uint64_t tsize = dh_text_size(host), lim = (tsize + 0xfff) & ~(uint64_t)0xfff;
    if (!tsize || (r->rel & 15) || r->rel < tsize || r->rel + r->len > lim || r->rel + r->len < r->rel) {
        snprintf(why, whylen, "island +0x%llx+0x%llx is not on %s's last __TEXT page after its __TEXT", (unsigned long long)r->rel,
                 (unsigned long long)r->len, r->host); return -1;
    }
    uintptr_t at = (uintptr_t)host + (uintptr_t)r->rel;
    if (dh_loaded_overlap(at, at + (uintptr_t)r->len)) { snprintf(why, whylen, "island in %s overlaps a loaded segment", r->host); return -1; }
    uintptr_t from = r->used ? r->used : at;
    for (uintptr_t p = from; p < at + r->len; p++) if (*(const unsigned char *)p) { snprintf(why, whylen, "island in %s not zero", r->host); return -1; }
    if (probe) {
        size_t page = (size_t)getpagesize(); uintptr_t lo = at & ~(uintptr_t)(page - 1), hi = (at + r->len + page - 1) & ~(uintptr_t)(page - 1);
        if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC) || mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC)) {
            snprintf(why, whylen, "island page in %s mprotect errno=%d", r->host, errno); return -1;
        }
    }
    r->at = at;
    return 0;
}
/* DisplayHost start (launcher.c), before any hook: every reservation is usable. 0 ok (or none given), -1 not (why). */
DH_FN int dh_islands_ready(char *why, size_t whylen) {
    const char *s = getenv(DH_ISLAND_ENV); struct dh_resv r[DH_MAX_RESV]; unsigned n = 0;
    if (!s) { snprintf(why, whylen, "no %s", DH_ISLAND_ENV); return -1; }
    if (dh_resv_parse(s, r, DH_MAX_RESV, &n)) { snprintf(why, whylen, "malformed %s", DH_ISLAND_ENV); return -1; }
    for (unsigned i = 0; i < n; i++) if (dh_resv_check(&r[i], 1, why, whylen)) return -1;
    return 0;
}

/* Place an island of len bytes (16-byte aligned) for code of the cached image at base, at the sites [lo, hi] (every site must
 * reach it with a 26-bit branch: +-128 MiB; 120 MiB used), in that image's reservations only. NULL if none (why says why). */
DH_FN void *dh_island_put(const void *base, uintptr_t lo, uintptr_t hi, const void *code, size_t len, char *why, size_t whylen) {
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    static struct dh_resv resv[DH_MAX_RESV]; static unsigned nresv; static int parsed;
    if (!len || (len & 3)) { snprintf(why, whylen, "bad island length"); return NULL; }
    Dl_info di; memset(&di, 0, sizeof(di));
    if (!base || !dladdr(base, &di) || di.dli_fbase != base || !di.dli_fname) { snprintf(why, whylen, "island site image unknown"); return NULL; }
    pthread_mutex_lock(&lock);
    if (!parsed) parsed = dh_resv_parse(getenv(DH_ISLAND_ENV), resv, DH_MAX_RESV, &nresv) ? -1 : 1;
    void *out = NULL; struct dh_resv *best = NULL; uintptr_t bstart = 0, bd = UINTPTR_MAX; int seen = 0;
    if (parsed < 0) snprintf(why, whylen, "malformed %s", DH_ISLAND_ENV);
    else for (unsigned i = 0; i < nresv; i++) {
        struct dh_resv *r = &resv[i];
        if (!dh_same_install(di.dli_fname, r->site)) continue;
        seen = 1;
        if (dh_resv_check(r, 0, why, whylen)) continue;
        uintptr_t start = ((r->used ? r->used : r->at) + 15) & ~(uintptr_t)15;
        if (start + len > r->at + r->len) { snprintf(why, whylen, "island reservation in %s full", r->host); continue; }
        if (start + len > lo + DH_ISLAND_REACH || start + DH_ISLAND_REACH < hi) { snprintf(why, whylen, "island reservation in %s out of reach", r->host); continue; }
        uintptr_t dd = start > lo ? start - lo : lo - start;
        if (dd < bd) { bd = dd; best = r; bstart = start; }
    }
    if (parsed > 0 && !seen) snprintf(why, whylen, "no island reservation for %s", di.dli_fname);
    if (best) {
        int e = dh_code_write(bstart, code, len);
        if (e) snprintf(why, whylen, "island write errno=%d", e);
        else { best->used = bstart + len; out = (void *)bstart; }
    }
    pthread_mutex_unlock(&lock);
    return out;
}
/* The island holding code (len bytes) for branch sites [lo, hi] of the image at base.
 * Uncached image: exactly the hooks' former placement, a fresh page at (base + 0x400000*i + add) & ~(page-1) for i = 1..tries,
 * kept only when every site reaches it; the code is copied in and the page made RX. Cached image: dh_island_put().
 * Returns the island or NULL (*why says why). */
DH_FN void *dh_island(const void *base, uintptr_t lo, uintptr_t hi, uintptr_t add, unsigned tries, const void *code, size_t len,
                       char *why, size_t whylen) {
    if (dh_is_cached(base)) return dh_island_put(base, lo, hi, code, len, why, whylen);
    size_t page = (size_t)getpagesize(); void *island = MAP_FAILED;
    if (len > page) { snprintf(why, whylen, "island larger than a page"); return NULL; }
    for (unsigned i = 1; i <= tries && island == MAP_FAILED; i++) {
        uintptr_t hint = ((uintptr_t)base + 0x400000u * i + add) & ~(uintptr_t)(page - 1);
        void *c = mmap((void *)hint, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (c == MAP_FAILED) continue;
        uintptr_t a = (uintptr_t)c;
        if (a + len <= lo + (1ull << 27) && a + (1ull << 27) > hi) island = c; else munmap(c, page);
    }
    if (island == MAP_FAILED) { snprintf(why, whylen, "no island in range"); return NULL; }
    memcpy(island, code, len); sys_icache_invalidate(island, len);
    if (mprotect(island, page, PROT_READ | PROT_EXEC)) { snprintf(why, whylen, "island mprotect errno=%d", errno); munmap(island, page); return NULL; }
    return island;
}
#endif
