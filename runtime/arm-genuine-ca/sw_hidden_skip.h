/* lab 2 C93: the render server leaves layers it does not draw out of their parent's blend group.
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, static RE plus live patches in DisplayHost, NetNewsWire Today back button):
 *   - UIKit's hidden BackButtonMaskView carries compositingFilter destIn. CA::Render::Updater::prepare_layer0 keeps a hidden layer
 *     whose compositing filter is not bounded by its source (layer_may_be_hidden_culled +0xdcaec returns 0) as a node with the
 *     hidden/inactive flags (0x8 | 0x2), and CA::OGL::prepare_layer +0x6d8c0 then skips that node ((flags & 0x18) and not 0x1000).
 *   - CA::Render::Updater::add_background_filters_ +0xe7ed8 (called twice from Updater::prepare_layer for every layer with a
 *     filter extension) still runs for that node and, for a non-normal compositing filter, sets flag 0x4000 on the PARENT node
 *     (+0xe8318). CA::OGL::prepare_layer_image +0x6c7ac turns a node with 0x4000 into an offscreen blend group when the layer
 *     allows group blending (Render::Layer +0x30 bit 3; reason bit 0x100000). The bar button's backdrop-aware vibrant chevron
 *     renders empty inside that group in the software renderer, so the capsule shows no glyph.
 *   - Live A/B on one session: forcing layer_may_be_hidden_culled to 1, removing prepare_layer's 0x1000 exception, or making
 *     OGL::prepare_compositing_filter a no-op left the capsule empty; guarding add_background_filters_ as below drew the chevron.
 *
 * Rule (Core Animation's own skip rule, applied one step earlier): a node the OGL renderer skips contributes nothing through
 * add_background_filters_ (no parent blend group, no background filters, no backdrop group). The function entry branches to an
 * island that returns when node && (node->flags & 0x18) && !(node->flags & 0x1000), else runs the original first instruction and
 * continues at +0xe7edc. The 16 pinned bytes at the entry are checked before anything is written; any mismatch leaves QuartzCore
 * unchanged (one log line). FROSTLINE_HIDDEN_SKIP=0 turns it off. */
/* CA::Render::Updater::add_background_filters_(GlobalState&, LocalState&, Layer const*, LayerNode*, ...) and its 4 entry words
 * (sub sp,#0xa0; stp x28,x27; stp x26,x25; stp x24,x23 on 23F77) per QuartzCore LC_UUID: canon/stack/runtimes/<runtime>.json
 * patch anchor quartzcore.updater.add-background-filters. */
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
/* quartzcore.updater.add-background-filters: CA::Render::Updater::add_background_filters_ in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvhid_abf_23F77 = 0xe7ed8 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvhid_abf[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0xe7ed8, 4, {0xd10283ff,0xa9046ffc,0xa90567fa,0xa9065ff8}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("hidden-skip.add-background-filters", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvhid_abf_23F77, 0xe7ed8, 16);
DH_CACHE_ISLAND("hidden-skip", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvhid_abf_23F77, 48, 0xe7ed8);

static int cvhid_install(const void *qcBase){
    const char *e=getenv("FROSTLINE_HIDDEN_SKIP");if(e && !strcmp(e,"0")){fprintf(stderr,"frostline-hidden-skip off (FROSTLINE_HIDDEN_SKIP=0)\n");return 0;}
    const fl_anchor_row *at=FL_ANCHOR(cvhid_abf,qcBase);
    if(!at||at->nwords!=4){fprintf(stderr,"frostline-hidden-skip refused: no add_background_filters_ anchor for this QuartzCore LC_UUID\n");return EPROTO;}
    uint32_t *w=(uint32_t *)((uintptr_t)qcBase+at->offset);
    if(memcmp(w,at->words,4*at->nwords)){fprintf(stderr,"frostline-hidden-skip refused: entry words %08x %08x\n",w[0],w[1]);return EPROTO;}
    size_t page=getpagesize();
    uint32_t code[12]={
        0xb40000e3u,   /* cbz  x3, 1f            (no node: original) */
        0xf9400c70u,   /* ldr  x16, [x3, #0x18]  (LayerNode flags) */
        0xf27d061fu,   /* tst  x16, #0x18        (hidden / inactive / culled) */
        0x54000080u,   /* b.eq 1f */
        0xf274021fu,   /* tst  x16, #0x1000      (kept although hidden: the renderer draws it) */
        0x54000041u,   /* b.ne 1f */
        0xd65f03c0u,   /* ret                    (the renderer skips this node: no contribution) */
        at->words[0],  /* 1: the original first instruction (sub sp, sp, #0xa0 on 23F77; pinned, not PC-relative) */
        0x58000050u,   /* ldr  x16, 2f */
        0xd61f0200u,   /* br   x16 */
        0,0};          /* 2: .quad entry + 4 */
    uintptr_t back=(uintptr_t)w+4;memcpy(code+10,&back,8);
    char why[120];void *island=dh_island(qcBase,(uintptr_t)w,(uintptr_t)w,0x3fd0000u,16,code,sizeof(code),why,sizeof(why));   /* lab 2 t176 */
    if(!island){fprintf(stderr,"frostline-hidden-skip refused: %s\n",why);return ENOMEM;}
    intptr_t d=(intptr_t)island-(intptr_t)w;uintptr_t pg=(uintptr_t)w&~((uintptr_t)page-1);
    if(mprotect((void *)pg,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
    __atomic_store_n(w,0x14000000u|((uint32_t)(d>>2)&0x03ffffffu),__ATOMIC_RELEASE);sys_icache_invalidate(w,4);
    if(mprotect((void *)pg,page,PROT_READ|PROT_EXEC))return errno;
    fprintf(stderr,"MEASURED frostline-hidden-skip installed (Updater::add_background_filters_ skips nodes the renderer skips) provider=%d\n",getpid());
    return 0;
}
