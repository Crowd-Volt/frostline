/* np1 r4 (parity board S4 00/02): the software renderer hands out recycled surfaces with their old pixels, and a backdrop
 * capture drawn into one keeps them.
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, lab 4, SwiftRadio's station list: six .ultraThinMaterial cards, a gdb trace of
 * DisplayHost through one 3x render):
 *   - CA::OGL::SWContext::create_surface_with_properties (vtable slot 91) takes the first surface on its free list (ctx +0x50)
 *     that is large enough, writes the new size, origin and row bytes, and returns it with the previous user's pixels. Only a
 *     newly allocated surface starts out clear.
 *   - Context::push_surface(surface, clear, ...) schedules a clear (surface +0x90 bit 0x20000000) only when clear is true.
 *     capture_backdrop pushes its capture surfaces with clear = false and then composites CA's push stack into them.
 *   - Row 1's card got a recycled surface that had held a 212x212 offscreen 20 calls earlier: at the push it was 148,112,119
 *     alpha 242 with 937 of 20,720 pixels clear, laid out at the old 848-byte stride (the card's bright staggered bars). Rows
 *     2-6 got surfaces that were still clear and captured 28,28,28 alpha 119, as the Mac simulator draws them.
 *   - Zeroing every recycled surface at that branch from gdb drew row 1 like rows 2-6 and like the Mac golden (row-1 crop
 *     mean 98,93,110 -> 51,48,51).
 * Rule: a surface from create_surface_with_properties starts clear, recycled or new; its rows (row bytes x height, within the
 * surface's capacity) are zeroed before CA sees it. The vtable slot is replaced only when it holds the pinned function; any
 * mismatch leaves QuartzCore unchanged (one log line). FROSTLINE_SW_SURFACE_CLEAR=0 turns it off. */
/* The SWContext vtable and the function its slot must hold, per QuartzCore LC_UUID: canon/stack/runtimes/<runtime>.json patch
 * anchors quartzcore.swcontext.vtable and quartzcore.swcontext.create-surface. */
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
/* quartzcore.swcontext.create-surface: CA::OGL::SWContext::create_surface_with_properties in QuartzCore.framework/QuartzCore */
static const fl_anchor_row fl_anchor_cvsc_create_surface[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x103d3c, 0, {0}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x14905c, 0, {0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x14905c, 0, {0}, 0, {0}},
};
/* quartzcore.swcontext.vtable: vtable for CA::OGL::SWContext in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvsc_vtable_23F77 = 0x343ba0 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvsc_vtable_24B8117 = 0x5ed0e678 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvsc_vtable_24B91016s = 0x5e62c5b8 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvsc_vtable[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x343ba0, 0, {0}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x5ed0e678, 0, {0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x5e62c5b8, 0, {0}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_SCAN("sw-surface-clear.create-surface-slot", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvsc_vtable_23F77, 0x343ba0, 0x343f00, 0x103d3c, 1);

/* Surface fields (create_surface_with_properties): height +0x2c, row bytes +0x98, pixels +0xa0, capacity in bytes +0xb0 */
typedef void *(*cvsc_fn)(void *ctx, int type, const void *bounds, unsigned flags, const void *props, const void *name);
static cvsc_fn cvsc_orig;
/* iOS 27's Surface holds one pointer more in front of its size: every field from +0x28 on is 8 bytes further (READ in
 * create_surface_with_properties of 27.2 and 27.3: size +0x30, bounds +0x38, row bytes +0xa0, pixels +0xa8, capacity +0xb8). */
static unsigned cvsc_field_shift(const char *runtime){return dh_row_27(runtime)?8:0;}
static unsigned cvsc_shift;
static _Atomic unsigned long cvsc_surfaces, cvsc_bytes;
static void *cvsc_create(void *ctx, int type, const void *bounds, unsigned flags, const void *props, const void *name){
    unsigned char *s=cvsc_orig(ctx,type,bounds,flags,props,name);
    if(!s)return s;
    int h;size_t st,cap;void *px;
    const unsigned char *f=s+cvsc_shift;
    memcpy(&h,f+0x2c,sizeof h);memcpy(&st,f+0x98,sizeof st);memcpy(&px,f+0xa0,sizeof px);memcpy(&cap,f+0xb0,sizeof cap);
    if(!px||h<=0||!st||st>cap/(size_t)h)return s;
    memset(px,0,st*(size_t)h);
    unsigned long n=++cvsc_surfaces,t=n;cvsc_bytes+=st*(size_t)h;
    while(t>=10 && t%10==0)t/=10;
    if(t==1)fprintf(stderr,"frostline-sw-surface-clear surfaces=%lu bytes=%lu\n",n,(unsigned long)cvsc_bytes);   /* at 1, 10, 100, ... */
    return s;
}
static int cvsc_install(const void *qcBase){
    const char *e=getenv("FROSTLINE_SW_SURFACE_CLEAR");if(e && !strcmp(e,"0")){fprintf(stderr,"frostline-sw-surface-clear off (FROSTLINE_SW_SURFACE_CLEAR=0)\n");return 0;}
    const fl_anchor_row *at_vt=FL_ANCHOR(cvsc_vtable,qcBase),*at_fn=FL_ANCHOR(cvsc_create_surface,qcBase);
    if(!at_vt||!at_fn){fprintf(stderr,"frostline-sw-surface-clear refused: no SWContext anchors for this QuartzCore LC_UUID\n");return EPROTO;}
    struct dh_img qc;if(dh_img_row(&qc,qcBase,at_vt->runtime)){fprintf(stderr,"frostline-sw-surface-clear refused: %s\n",qc.why);return EPROTO;}
    cvsc_shift=cvsc_field_shift(at_vt->runtime);
    enum{CVSC_SLOTS=128};   /* the vtable's slots scanned for the function (slot 91 on 23F77) */
    uintptr_t b=(uintptr_t)qcBase,*vt=(uintptr_t *)dh_img_addr(&qc,at_vt->offset,CVSC_SLOTS*sizeof(uintptr_t));
    if(!vt){fprintf(stderr,"frostline-sw-surface-clear refused: vtable +0x%x not in a loaded segment\n",at_vt->offset);return EPROTO;}
    int slot=-1;
    for(int i=0;i<CVSC_SLOTS;i++)if(vt[i]==b+at_fn->offset){if(slot>=0){slot=-2;break;}slot=i;}
    if(slot<0){fprintf(stderr,"frostline-sw-surface-clear refused: %s\n",slot==-2?"two slots hold create_surface_with_properties":"no slot holds create_surface_with_properties");return EPROTO;}
    size_t page=getpagesize();uintptr_t pg=(uintptr_t)&vt[slot]&~(uintptr_t)(page-1);
    if(mprotect((void *)pg,page,PROT_READ|PROT_WRITE))return errno;
    cvsc_orig=(cvsc_fn)vt[slot];vt[slot]=(uintptr_t)cvsc_create;
    if(mprotect((void *)pg,page,PROT_READ))return errno;
    fprintf(stderr,"MEASURED frostline-sw-surface-clear installed (SW surfaces start clear) slot=%d provider=%d\n",slot,getpid());
    return 0;
}
