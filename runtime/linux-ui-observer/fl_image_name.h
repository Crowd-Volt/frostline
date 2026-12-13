/* The install name a loaded image records for itself (its LC_ID_DYLIB), for add-image hooks that pick their images by name.
 *
 * Why not dladdr(mh): dyld answers it by walking every loaded image until one contains mh, so a hook that calls it for each
 * added image costs O(images) per image and O(images^2) per launch. MEASURED 12-12 (lab 4, sealed 4.38.36, S12-ntfy, AX on):
 * four such hooks were 25 % of the 527 ms main-thread AX init (the UIKit.axbundle load adds images to a ~930-image process).
 * This reads only the image's own load commands.
 *
 * NULL when the image records no install name: the main executable and MH_BUNDLEs. Every caller here wants a dylib or a
 * framework, so NULL means "not mine". The name is the image's identity, not its file path: the shared-cache images name
 * /System/Library/..., an app's own framework names @rpath/... */
#ifndef FL_IMAGE_NAME_H
#define FL_IMAGE_NAME_H
#include <mach-o/loader.h>
#include <stddef.h>
#include <string.h>

static inline const char *fl_image_install_name(const struct mach_header *mh) {
    if (!mh || mh->magic != MH_MAGIC_64) return NULL;
    const struct mach_header_64 *h = (const struct mach_header_64 *)mh;
    const char *c = (const char *)(h + 1), *end = c + h->sizeofcmds;
    for (uint32_t i = 0; i < h->ncmds && c + sizeof(struct load_command) <= end; i++) {
        const struct load_command *lc = (const struct load_command *)c;
        if (lc->cmdsize < sizeof(struct load_command) || lc->cmdsize > (size_t)(end - c)) return NULL;
        if (lc->cmd == LC_ID_DYLIB && lc->cmdsize > sizeof(struct dylib_command)) {
            uint32_t off = ((const struct dylib_command *)lc)->dylib.name.offset;
            if (off < sizeof(struct dylib_command) || off >= lc->cmdsize) return NULL;
            const char *name = c + off;
            return memchr(name, 0, lc->cmdsize - off) ? name : NULL;
        }
        c += lc->cmdsize;
    }
    return NULL;
}

/* the last path component of an install name ("/System/Library/Frameworks/Foundation.framework/Foundation" -> "Foundation") */
static inline const char *fl_image_leaf(const char *name) {
    const char *b = name ? strrchr(name, '/') : NULL;
    return b ? b + 1 : name;
}
#endif
