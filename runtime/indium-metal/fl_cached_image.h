/* The path of an image that lies in the shared cache, for the layer's add-image hook: its install name, which is what dladdr answers for
 * such an image too. dyld answers dladdr by walking every loaded image until one holds the address, and the hook asks for each of them:
 * MEASURED (iOS 26.5, 8 CPUs, a small SwiftUI app) 84 ms on the main thread before the app's first line; reading the names is under 1 ms.
 * NULL: not in the cache, or without a name of its own (the main executable, a bundle): the caller asks dladdr, as for an app's own libraries,
 * whose install name is no path. Pure C: test_fl_image_name.py runs it on the host. */
#ifndef FL_CACHED_IMAGE_H
#define FL_CACHED_IMAGE_H
#include <mach-o/loader.h>
#include <stdint.h>
#include <string.h>

static inline const char *fl_cached_image_path(const struct mach_header_64 *mh) {
    if (!mh || mh->magic != MH_MAGIC_64 || !(mh->flags & 0x80000000u /* MH_DYLIB_IN_CACHE */)) return NULL;
    const char *c = (const char *)(mh + 1), *end = c + mh->sizeofcmds;
    for (uint32_t i = 0; i < mh->ncmds && c + sizeof(struct load_command) <= end; i++) {
        const struct load_command *lc = (const struct load_command *)c;
        if (lc->cmdsize < sizeof(struct load_command) || lc->cmdsize > (size_t)(end - c)) return NULL;
        if (lc->cmd == LC_ID_DYLIB) {
            const uint32_t off = lc->cmdsize > sizeof(struct dylib_command) ? ((const struct dylib_command *)lc)->dylib.name.offset : 0;
            return off >= sizeof(struct dylib_command) && off < lc->cmdsize && memchr(c + off, 0, lc->cmdsize - off) ? c + off : NULL;
        }
        c += lc->cmdsize;
    }
    return NULL;
}
#endif
