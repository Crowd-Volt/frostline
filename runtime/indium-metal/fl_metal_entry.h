/* Who gets this layer's device where Metal has no file (iOS 27). Pure C, no Objective-C: FLIndiumMetal.mm includes it,
 * canon/stack/runtimes/tests/test_metal_entry.py compiles and runs it on the host.
 *
 * The layer gives its device to an image by changing that image's import slot for MTLCreateSystemDefaultDevice. MEASURED (iOS
 * 27.2, 24B8117): in Apple's prebuilt cache the system's frameworks have no such slot. CoreUI, QuartzCore, VectorKit, CoreRE,
 * RenderBox and CoreImage all call through one slot that belongs to the cache, so nothing was changed, and a tab bar had no icons.
 * There Metal's own function is replaced, and the address it returns to says who asks. The rule stays the layer's
 * (FLIndiumMetalProvidesDevice, fl_qc_scope.h); everyone else gets nil, which is Metal's answer without a GPU of the host.
 *
 * Only where Metal is in the shared cache and has no file. A runtime with Metal as a file (iOS 26.5) never gets here. */
#ifndef FL_METAL_ENTRY_H
#define FL_METAL_ENTRY_H
#include <stdint.h>
#include <string.h>
#include "fl_qc_scope.h"

enum { FL_ME_IN_CACHE = 0x80000000u /* MH_DYLIB_IN_CACHE */, FL_ME_LDR_X16_8 = 0x58000050u /* ldr x16, #8 */, FL_ME_BR_X16 = 0xd61f0200u };
typedef struct fl_me_jump { uint32_t code[2]; uint64_t to; } fl_me_jump;   /* 16 bytes: the function's first four instructions */

static inline __attribute__((unused)) fl_me_jump fl_me_jump_to(uintptr_t to) {
    fl_me_jump j = {{FL_ME_LDR_X16_8, FL_ME_BR_X16}, to};
    return j;
}
/* Whether Metal's own function has to be replaced: its image is in the shared cache (FLAGS of its header) and has no file. */
static inline __attribute__((unused)) int fl_me_needed(uint32_t flags, int has_file) { return (flags & FL_ME_IN_CACHE) != 0 && !has_file; }
/* Whether PATH is a library that Frostline puts into the process: by its name, and never something inside an app. */
static inline __attribute__((unused)) int fl_me_ours(const char *path) {
    if (!path || strstr(path, ".app/")) return 0;
    const char *n = strrchr(path, '/'); n = n ? n + 1 : path;
    return !strncmp(n, "Linux", 5) || !strncmp(n, "Frostline", 9) || !strncmp(n, "libFrostline", 12);
}
/* Whether the caller at PATH, to which the call returns at LR, gets the device. PROVIDES: the layer's rule for that path.
 * OURS: the library is one that Frostline puts into the process; it asks Metal itself, as it does where nothing is replaced.
 * ALL: the scope is every image. QC_RETURN: the one place in QuartzCore that may have it (fl_qc_site), 0 for none. */
static inline __attribute__((unused)) int fl_me_gives_device(const char *path, uintptr_t lr, int provides, int ours, int all, uintptr_t qc_return) {
    if (!path || ours || !provides) return 0;
    if (!all && strstr(path, "/QuartzCore.framework/QuartzCore")) return fl_qc_gives_device(lr, qc_return);
    return 1;
}
#endif
