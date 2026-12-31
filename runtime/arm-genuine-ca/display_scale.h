/* The scale apps are told, on an iOS build that no longer asks the device for it (iOS 27.2 on).
 *
 * -[CADisplayMode preferredScale] gives an app the scale of the screen it runs on. On iOS 26.5, when the display server named no scale,
 * it asked MobileGestalt for main-screen-scale, which the runner answers (screen_geometry.h). On 27.2 that way is gone (READ from
 * QuartzCore 67ded336, +0x20794): the server's own answer is used, and without one a display of our size gets 1. The server asks the
 * display object: CA::WindowServer::Display::preferred_ui_scale(), a virtual function that returns 0 and that Apple's simulator
 * display (SimDisplay) overrides with the scale it was started with. Ours is a VirtualDisplay, which does not override it.
 *
 * So for a build that has rows here, the slot of VirtualDisplay's function table that holds Display::preferred_ui_scale gets one that
 * answers with the scale apps are to be told. Every process learns it from the server, as on a Mac. Installed before the display is
 * made. A build without rows (26.5) is not touched. A build with rows whose table does not hold the function exactly once is refused:
 * a phone whose apps believe in 1x starts, and is wrong. */
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* quartzcore.display.preferred-ui-scale: CA::WindowServer::Display::preferred_ui_scale in QuartzCore.framework/QuartzCore */
static const fl_anchor_row fl_anchor_cvds_function[] __attribute__((unused)) = {
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x27254, 2, {0x52800000,0xd65f03c0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x27254, 2, {0x52800000,0xd65f03c0}, 0, {0}},
};
/* quartzcore.virtual-display.table: vtable for CA::WindowServer::VirtualDisplay in QuartzCore.framework/QuartzCore */
static const fl_anchor_row fl_anchor_cvds_table[] __attribute__((unused)) = {
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x5ed077a8, 0, {0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x5e6256e8, 0, {0}, 0, {0}},
};
/* END GENERATED runtime anchors */
#include "../arm-display/screen_geometry.h"
#include <errno.h>
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>

static uint32_t cvds_scale(void *display) { (void)display; return fl_screen_app_scale(); }

/* 0: installed, or this build asks the device itself; else errno */
static int cvds_install(const void *base) {
    const fl_anchor_row *table = FL_ANCHOR(cvds_table, base), *function = FL_ANCHOR(cvds_function, base);
    if (!table && !function) return 0;
    if (!table || !function || memcmp((const char *)base + function->offset, function->words, 4 * function->nwords)) return EPROTO;
    enum { CVDS_SLOTS = 160 };   /* the whole table and a little more: the function is in it once (slot 121 on 24B8117) */
    uintptr_t *slots = (uintptr_t *)((uintptr_t)base + table->offset);
    int slot = -1;
    for (int i = 0; i < CVDS_SLOTS; i++)
        if (slots[i] == (uintptr_t)base + function->offset) { if (slot >= 0) return EPROTO; slot = i; }
    if (slot < 0) return EPROTO;
    size_t page = (size_t)getpagesize();
    void *at = (void *)((uintptr_t)&slots[slot] & ~(uintptr_t)(page - 1));
    if (mprotect(at, page, PROT_READ | PROT_WRITE)) return errno;
    slots[slot] = (uintptr_t)cvds_scale;
    if (mprotect(at, page, PROT_READ)) return errno;
    fprintf(stderr, "frostline-display-scale app=%u slot=%d\n", fl_screen_app_scale(), slot);
    return 0;
}
