// lab 2 t136 (DOGFOOD 5b): Accessibility settings survive a relaunch.
//
// Darling runs every Darwin process as uid 0. libAccessibility (_copyValuePreferenceApp, _setPreferenceAppWithNotification and
// the cached AX preference readers) treats euid 0 as "not the mobile user" and reads and writes the com.apple.Accessibility
// domain through -[AXBackBoardServer accessibilityPreferenceAsMobile:domain:] / setAccessibilityPreferenceAsMobile:value:
// notification:, whose bootstrap lookup of com.apple.accessibility.AXBackBoardServer fails here (no backboardd AX server). Every
// read answered nil, so a toggle written in Settings showed its default (off) after the next launch, and apps never saw it.
// On the Mac simulator every process runs as the Mac user (non-root), and libAccessibility uses CFPreferences directly.
// MEASURED t136 (Settings > Accessibility > Display & Text Size > Show Borders, tap, relaunch, through `frostline mcp`):
// uid 0: AsMobile reads, the switch reverts; getuid/geteuid answering 501 inside libAccessibility.dylib: ButtonShapesEnabled is
// read back as 1 from com.apple.Accessibility, the switch stays on.
//
// So getuid/geteuid answer 501 (the simulator user's uid) for calls made from libAccessibility.dylib only: its GOT slots for the
// two functions are rebound when the image is loaded. No other image and no other process behaviour changes.
// FROSTLINE_AX_PREFS_UID=0 in the app child = off. Logged once: `frostline-ax-prefs-uid rebound=N`.
// Compiled by #include from runloop_fairness.m (always linked into both app inserts); not a translation unit of its own.
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define FL_AXUID_SIM_USER 501

static uid_t fl_axuid_getuid(void) { return FL_AXUID_SIM_USER; }
static uid_t fl_axuid_geteuid(void) { return FL_AXUID_SIM_USER; }
static void *fl_axuid_real_getuid, *fl_axuid_real_geteuid;
static _Atomic int fl_axuid_done;

static void fl_axuid_image(const struct mach_header *mh, intptr_t slide) {
    if (atomic_load(&fl_axuid_done)) return;
    Dl_info info;
    if (!dladdr(mh, &info) || !info.dli_fname) return;
    const char *base = strrchr(info.dli_fname, '/');
    if (!base || strcmp(base, "/libAccessibility.dylib")) return;
    const struct mach_header_64 *h = (const struct mach_header_64 *)mh;
    if (h->magic != MH_MAGIC_64) return;
    long page = sysconf(_SC_PAGESIZE);
    int n = 0;
    const struct load_command *lc = (const struct load_command *)(h + 1);
    for (uint32_t i = 0; i < h->ncmds; i++, lc = (const struct load_command *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const struct segment_command_64 *)lc;
        if (strncmp(seg->segname, "__DATA", 6) && strcmp(seg->segname, "__AUTH_CONST") && strcmp(seg->segname, "__AUTH")) continue;
        const struct section_64 *sec = (const struct section_64 *)(seg + 1);
        for (uint32_t j = 0; j < seg->nsects; j++, sec++) {
            if (strcmp(sec->sectname, "__got") && strcmp(sec->sectname, "__auth_got") && strcmp(sec->sectname, "__la_symbol_ptr")) continue;
            void **slots = (void **)(uintptr_t)(sec->addr + (uint64_t)slide);
            for (size_t k = 0; k < sec->size / sizeof(void *); k++) {
                void *hook = slots[k] == fl_axuid_real_getuid ? (void *)fl_axuid_getuid
                           : slots[k] == fl_axuid_real_geteuid ? (void *)fl_axuid_geteuid : NULL;
                if (!hook) continue;
                uintptr_t start = (uintptr_t)&slots[k] & ~(uintptr_t)(page - 1);
                if (mprotect((void *)start, (size_t)page, PROT_READ | PROT_WRITE)) continue;
                __atomic_store_n(&slots[k], hook, __ATOMIC_RELEASE);
                n++;
            }
        }
    }
    atomic_store(&fl_axuid_done, 1);
    fprintf(stderr, "frostline-ax-prefs-uid rebound=%d pid=%d\n", n, getpid());
}

__attribute__((constructor)) static void fl_axuid_init(void) {
    const char *v = getenv("FROSTLINE_AX_PREFS_UID");
    if (v && !strcmp(v, "0")) return;
    if (getuid() != 0 && geteuid() != 0) return;   // already a non-root user: libAccessibility uses CFPreferences directly
    fl_axuid_real_getuid = dlsym(RTLD_DEFAULT, "getuid");
    fl_axuid_real_geteuid = dlsym(RTLD_DEFAULT, "geteuid");
    if (!fl_axuid_real_getuid || !fl_axuid_real_geteuid) return;
    _dyld_register_func_for_add_image(fl_axuid_image);
}
