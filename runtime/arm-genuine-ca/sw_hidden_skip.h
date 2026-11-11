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
#define CVHID_ABF 0xe7ed8   /* CA::Render::Updater::add_background_filters_(GlobalState&, LocalState&, Layer const*, LayerNode*, ...) */
static int cvhid_install(const void *qcBase){
    const char *e=getenv("FROSTLINE_HIDDEN_SKIP");if(e && !strcmp(e,"0")){fprintf(stderr,"frostline-hidden-skip off (FROSTLINE_HIDDEN_SKIP=0)\n");return 0;}
    static const uint32_t pin[4]={0xd10283ffu,0xa9046ffcu,0xa90567fau,0xa9065ff8u};   /* sub sp,#0xa0; stp x28,x27; stp x26,x25; stp x24,x23 */
    uint32_t *w=(uint32_t *)((uintptr_t)qcBase+CVHID_ABF);
    if(memcmp(w,pin,sizeof(pin))){fprintf(stderr,"frostline-hidden-skip refused: entry words %08x %08x\n",w[0],w[1]);return EPROTO;}
    size_t page=getpagesize();void *island=MAP_FAILED;
    for(unsigned i=1;i<=16 && island==MAP_FAILED;i++){
        uintptr_t hint=((uintptr_t)qcBase+0x400000u*i+0x3fd0000u)&~(uintptr_t)(page-1);
        void *c=mmap((void *)hint,page,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);if(c==MAP_FAILED)continue;
        intptr_t d=(intptr_t)c-(intptr_t)w;if(d>-(1ll<<27) && d<(1ll<<27))island=c;else munmap(c,page);
    }
    if(island==MAP_FAILED){fprintf(stderr,"frostline-hidden-skip refused: no island in range\n");return ENOMEM;}
    uint32_t code[12]={
        0xb40000e3u,   /* cbz  x3, 1f            (no node: original) */
        0xf9400c70u,   /* ldr  x16, [x3, #0x18]  (LayerNode flags) */
        0xf27d061fu,   /* tst  x16, #0x18        (hidden / inactive / culled) */
        0x54000080u,   /* b.eq 1f */
        0xf274021fu,   /* tst  x16, #0x1000      (kept although hidden: the renderer draws it) */
        0x54000041u,   /* b.ne 1f */
        0xd65f03c0u,   /* ret                    (the renderer skips this node: no contribution) */
        0xd10283ffu,   /* 1: sub sp, sp, #0xa0   (the original first instruction) */
        0x58000050u,   /* ldr  x16, 2f */
        0xd61f0200u,   /* br   x16 */
        0,0};          /* 2: .quad entry + 4 */
    uintptr_t back=(uintptr_t)w+4;memcpy(code+10,&back,8);memcpy(island,code,sizeof(code));
    sys_icache_invalidate(island,sizeof(code));
    if(mprotect(island,page,PROT_READ|PROT_EXEC))return errno;
    intptr_t d=(intptr_t)island-(intptr_t)w;uintptr_t pg=(uintptr_t)w&~((uintptr_t)page-1);
    if(mprotect((void *)pg,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
    __atomic_store_n(w,0x14000000u|((uint32_t)(d>>2)&0x03ffffffu),__ATOMIC_RELEASE);sys_icache_invalidate(w,4);
    if(mprotect((void *)pg,page,PROT_READ|PROT_EXEC))return errno;
    fprintf(stderr,"MEASURED frostline-hidden-skip installed (Updater::add_background_filters_ skips nodes the renderer skips) provider=%d\n",getpid());
    return 0;
}
