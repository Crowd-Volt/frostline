// fl_webgl.h: the Indium layer in WebKit's GPU helper, for WebGL in WKWebView (webgl lane). The parts that need no Apple
// frameworks, so runtime/indium-metal/tests and canon/stack/runner/tests/test_webgl.py build and run them with the host cc:
// the Mach-O walk that finds an image's own GOT slot for a symbol, the slot swap (the installer), the protection lookup in
// /proc/self/maps, the GPU helper's executable check and the pinned Vulkan directory. FLIndiumMetal.mm includes it. C and C++.
//
// Mechanism (MEASURED webgl lane round 4, lab 5, the kit runtime's dyld cache, mtlscan): no image in WebKit's helpers branches to
// Metal's MTLCreateSystemDefaultDevice directly. WebCore, libANGLE-shared, WebKit, QuartzCore, CoreImage and
// MetalPerformanceShaders each call it through a stub that loads that image's own slot in its __DATA_CONST,__got section
// (one slot per image, distinct addresses), and the cache's data pages are private mappings (r--p). So WebGL rebinds exactly
// two pointers: WebCore's slot (its Metal support check) and libANGLE-shared's slot (ANGLE's Metal display). Every other image
// keeps calling Metal itself (QuartzCore given a device draws CG with Metal and aborts, MEASURED webgl-probe step 3). No code
// is rewritten, so no instruction can be torn, and a tail call through another image (CoreImage has one) still loads that
// image's own, untouched slot.
#ifndef FL_WEBGL_H
#define FL_WEBGL_H
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

// Mach-O, with the field layout of <mach-o/loader.h> (own names: the host has no such header and the layer includes the real one)
#define FLW_MH_MAGIC_64 0xfeedfacfu
#define FLW_MH_DYLIB_IN_CACHE 0x80000000u
#define FLW_LC_ID_DYLIB 0xdu
#define FLW_LC_SEGMENT_64 0x19u
#define FLW_SECTION_TYPE 0xffu
#define FLW_S_NON_LAZY_SYMBOL_POINTERS 0x6u
struct flw_mh { uint32_t magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, reserved; };
struct flw_lc { uint32_t cmd, cmdsize; };
struct flw_dylib { uint32_t cmd, cmdsize, name, timestamp, current, compat; };
struct flw_seg { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize; uint32_t maxprot, initprot, nsects, flags; };
struct flw_sect { char sectname[16], segname[16]; uint64_t addr, size; uint32_t offset, align, reloff, nreloc, flags, r1, r2, r3; };

// The images whose slot is rebound, by install name (LC_ID_DYLIB), and Metal's own install name.
#define FLW_METAL "/System/Library/Frameworks/Metal.framework/Metal"
static const char *const flw_images[] = {"/System/Library/PrivateFrameworks/WebCore.framework/WebCore",
                                         "/System/Library/PrivateFrameworks/WebCore.framework/Frameworks/libANGLE-shared.dylib"};
#define FLW_NIMAGES 2

// The image's install name, or NULL (not a 64-bit Mach-O, no LC_ID_DYLIB, or a name outside its load command).
static inline const char *flw_install_name(const struct flw_mh *mh) {
    if (!mh || mh->magic != FLW_MH_MAGIC_64) return NULL;
    const uint8_t *p = (const uint8_t *)(mh + 1), *end = p + mh->sizeofcmds;
    for (uint32_t i = 0; i < mh->ncmds; i++) {
        const struct flw_lc *lc = (const struct flw_lc *)p;
        if (p + sizeof *lc > end || lc->cmdsize < sizeof *lc || p + lc->cmdsize > end) return NULL;
        if (lc->cmd == FLW_LC_ID_DYLIB) {
            const struct flw_dylib *d = (const struct flw_dylib *)p;
            if (lc->cmdsize < sizeof *d || d->name >= lc->cmdsize || !memchr(p + d->name, 0, lc->cmdsize - d->name)) return NULL;
            return (const char *)p + d->name;
        }
        p += lc->cmdsize;
    }
    return NULL;
}

// Which listed image MH is (index into flw_images), or -1. It must be a dyld shared cache image (its header flag, and IN_CACHE:
// the caller checked the header lies inside the process's mapped shared cache) with exactly that install name. Cache images are
// never unloaded, so the slot found in one stays its own for the life of the process.
static inline int flw_webgl_image(const struct flw_mh *mh, int in_cache) {
    if (!in_cache || !mh || mh->magic != FLW_MH_MAGIC_64 || !(mh->flags & FLW_MH_DYLIB_IN_CACHE)) return -1;
    const char *name = flw_install_name(mh);
    for (int i = 0; name && i < FLW_NIMAGES; i++) if (!strcmp(name, flw_images[i])) return i;
    return -1;
}

// The image's own GOT slots (S_NON_LAZY_SYMBOL_POINTERS sections) that hold VALUE: up to MAX into OUT. Returns how many, or -1
// when there are more than MAX or the load commands are malformed. SLIDE is the image's slide (header address - __TEXT vmaddr).
static inline int flw_find_slots(const struct flw_mh *mh, intptr_t slide, uintptr_t value, uintptr_t **out, int max) {
    if (!mh || mh->magic != FLW_MH_MAGIC_64 || !value) return -1;
    const uint8_t *p = (const uint8_t *)(mh + 1), *end = p + mh->sizeofcmds;
    int n = 0;
    for (uint32_t i = 0; i < mh->ncmds; i++) {
        const struct flw_lc *lc = (const struct flw_lc *)p;
        if (p + sizeof *lc > end || lc->cmdsize < sizeof *lc || p + lc->cmdsize > end) return -1;
        if (lc->cmd == FLW_LC_SEGMENT_64) {
            const struct flw_seg *seg = (const struct flw_seg *)p;
            if (lc->cmdsize < sizeof *seg || (lc->cmdsize - sizeof *seg) / sizeof(struct flw_sect) < seg->nsects) return -1;
            const struct flw_sect *s = (const struct flw_sect *)(seg + 1);
            for (uint32_t j = 0; j < seg->nsects; j++) {
                if ((s[j].flags & FLW_SECTION_TYPE) != FLW_S_NON_LAZY_SYMBOL_POINTERS || s[j].size % sizeof(uintptr_t)) continue;
                if (s[j].addr < seg->vmaddr || s[j].addr + s[j].size > seg->vmaddr + seg->vmsize) return -1;   // outside its segment
                uintptr_t *slot = (uintptr_t *)(uintptr_t)(slide + (intptr_t)s[j].addr);
                for (uint64_t k = 0; k < s[j].size / sizeof(uintptr_t); k++)
                    if (__atomic_load_n(&slot[k], __ATOMIC_RELAXED) == value) {
                        if (n == max) return -1;
                        out[n++] = &slot[k];
                    }
            }
        }
        p += lc->cmdsize;
    }
    return n;
}

// The protection (PROT_READ|PROT_WRITE|PROT_EXEC) of the mapping holding ADDR in a /proc/self/maps text, or -1.
static inline int flw_maps_prot(const char *maps, size_t n, uintptr_t addr) {
    const char *p = maps, *end = maps + n;
    while (p < end) {
        const char *eol = (const char *)memchr(p, '\n', (size_t)(end - p));
        if (!eol) eol = end;
        uintptr_t lo = 0, hi = 0; const char *q = p;
        while (q < eol && *q != '-') { char c = *q++; int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1; if (d < 0) return -1; lo = lo * 16 + (uintptr_t)d; }
        if (q < eol) q++;
        while (q < eol && *q != ' ') { char c = *q++; int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1; if (d < 0) return -1; hi = hi * 16 + (uintptr_t)d; }
        if (addr >= lo && addr < hi && eol - q >= 4) {
            q++;
            return (q[0] == 'r' ? PROT_READ : 0) | (q[1] == 'w' ? PROT_WRITE : 0) | (q[2] == 'x' ? PROT_EXEC : 0);
        }
        p = eol + 1;
    }
    return -1;
}

// The installer: SLOT (one aligned pointer, so one page) changes from EXPECT to REPL; the page gets its protection PROT back.
// FLW_RESTORE: the protection could not be put back, so the slot was put back to EXPECT while the page was still writable
// (the helper keeps Metal's own entry; the page stays writable, and the caller says so). The tests define FLW_BEFORE_CAS (a
// slot change racing the swap) and FLW_MPROTECT (a refused mprotect).
#ifndef FLW_BEFORE_CAS
#define FLW_BEFORE_CAS(slot) ((void)0)
#endif
#ifndef FLW_MPROTECT
#define FLW_MPROTECT mprotect
#endif
enum { FLW_OK = 0, FLW_NOT_STOCK = 1, FLW_PROTECT = 2, FLW_RESTORE = 3, FLW_BAD = 4 };
static inline int flw_swap_slot(uintptr_t *slot, uintptr_t expect, uintptr_t repl, int prot, long pagesize) {
    if (!slot || ((uintptr_t)slot & (sizeof *slot - 1)) || prot < 0 || !(prot & PROT_READ) || pagesize <= 0 || (pagesize & (pagesize - 1)))
        return FLW_BAD;
    if (__atomic_load_n(slot, __ATOMIC_ACQUIRE) != expect) return FLW_NOT_STOCK;   // another hook, or already rebound
    void *page = (void *)((uintptr_t)slot & ~(uintptr_t)(pagesize - 1));
    int writable = prot & PROT_WRITE;
    if (!writable && FLW_MPROTECT(page, (size_t)pagesize, prot | PROT_WRITE)) return FLW_PROTECT;
    // One aligned 8-byte compare-and-swap: a concurrent caller loads either the old or the new pointer, never a mix.
    FLW_BEFORE_CAS(slot);
    uintptr_t want = expect;
    int swapped = __atomic_compare_exchange_n(slot, &want, repl, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    if (!writable && FLW_MPROTECT(page, (size_t)pagesize, prot)) {   // the page stays writable: never leave the slot rebound on it
        if (swapped) { uintptr_t back = repl; __atomic_compare_exchange_n(slot, &back, expect, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST); }
        return swapped ? FLW_RESTORE : FLW_PROTECT;
    }
    return swapped ? FLW_OK : FLW_NOT_STOCK;
}

// Whether PATH is exactly WebKit's GPU helper executable under ROOT (the first DYLD_ROOT_PATH entry: the runtime the WebKit
// bridge launches helpers from, wkb_appex_for), never a look-alike elsewhere. Under Darling the helper sees its own path inside
// the prefix: ROOT is /Volumes/SystemRoot<prefix>/runtime-resources (the read-only runtime view mounted in the prefix) and the
// executable is /runtime-resources/System/... (MEASURED webgl lane round 7, lab 5), so that form is accepted too.
#define FLW_GPU_HELPER "/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU"
#define FLW_VIEW "/runtime-resources"
static inline int flw_gpu_helper_exe(const char *path, const char *root) {
    if (!path || !root || root[0] != '/') return 0;
    size_t rn = strcspn(root, ":"), vn = strlen(FLW_VIEW);
    if (rn < 2 || root[rn - 1] == '/') return 0;
    if (!strncmp(path, root, rn) && !strcmp(path + rn, FLW_GPU_HELPER)) return 1;
    return rn > vn && !strncmp(root + rn - vn, FLW_VIEW, vn) && root[rn - vn - 1] != '/' &&
           !strncmp(path, FLW_VIEW, vn) && !strcmp(path + vn, FLW_GPU_HELPER);
}

// The Vulkan directory, pinned (webgl mode): DIR (a host path from the WebKit bridge, which checked the same) opened through
// a chain of O_PATH|O_NOFOLLOW descriptors from "/", every directory owned by root (or OWNER, the tests' uid) and writable by
// nobody else, and each Vulkan file in it a regular file of the same owner nobody else may write. Indium loads the files
// through /proc/self/fd/<the descriptor>/..., so they are the files checked here. Linux calls through OPS (raw in the layer,
// libc in the tests), each returning >= 0 or -errno. Returns the directory descriptor (kept for the process), or -1.
struct flw_statx { unsigned int mask, blksize; unsigned long long attributes; unsigned int nlink, uid, gid; unsigned short mode, pad0;
                   unsigned long long ino, size, blocks, attributes_mask; unsigned char rest[192]; };
struct flw_sys {
    long (*open_at)(long dirfd, const char *name, int dir);   // dir: O_PATH|O_DIRECTORY, else O_RDONLY|O_NONBLOCK; both O_NOFOLLOW|O_CLOEXEC
    long (*stat_fd)(long fd, struct flw_statx *st);
    void (*close_fd)(long fd);
};
static const char *const flw_vulkan_files[] = {"libvulkan.so.1", "libvulkan_lvp.so", "lvp_icd.json"};
static inline int flw_owned(const struct flw_statx *st, unsigned int owner, int dir) {
    if ((st->mode & 0170000) != (dir ? 0040000u : 0100000u) || (st->uid != 0 && st->uid != owner)) return 0;
    return !(st->mode & 022) || (dir && st->uid == 0 && (st->mode & 01000));   // a root-owned sticky directory (/tmp)
}
static inline long flw_vulkan_dir(const struct flw_sys *s, const char *dir, unsigned int owner) {
    if (!dir || dir[0] != '/') return -1;
    long fd = s->open_at(-100, "/", 1);
    const char *p = dir + 1;
    for (;;) {
        struct flw_statx st;
        if (fd < 0) return -1;
        if (s->stat_fd(fd, &st) || !flw_owned(&st, owner, 1)) { s->close_fd(fd); return -1; }
        if (!*p) break;
        size_t n = strcspn(p, "/"); char name[256];
        if (!n || n >= sizeof name || (n == 1 && p[0] == '.') || (n == 2 && p[0] == '.' && p[1] == '.')) { s->close_fd(fd); return -1; }
        memcpy(name, p, n); name[n] = 0;
        long next = s->open_at(fd, name, 1);
        s->close_fd(fd);
        fd = next; p += n + (p[n] == '/');
        if (p[-1] == '/' && !*p) { if (fd >= 0) s->close_fd(fd); return -1; }   // a trailing slash
    }
    for (int i = 0; i < 3; i++) {
        long f = s->open_at(fd, flw_vulkan_files[i], 0);
        struct flw_statx st; int ok = f >= 0 && !s->stat_fd(f, &st) && flw_owned(&st, owner, 0);
        if (f >= 0) s->close_fd(f);
        if (!ok) { s->close_fd(fd); return -1; }
    }
    return fd;
}
#endif
