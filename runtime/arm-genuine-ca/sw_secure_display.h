/* lab 2 C94: DisplayHost's frame is the device's screen, so a secure context (the keyboard of a secure text field) is drawn on it,
 * as the Mac simulator's display does.
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, lab 2 t39, Amperfy's login, the EMPTY password field focused, nothing typed):
 *   - the keyboard's keys are in the tree and take taps, but the frame shows the login form. DisplayHost renders the display with
 *     CARenderServerRenderDisplayLayerWithTransformTimeOffsetAndFlags (+0x142590) into its buffer.
 *   - CA::Render::Update::allowed_in_update (+0xdd450) compares a layer's update-mask bits (Layer +0x28 bits 20..30) with the
 *     update's flags (Update +0x420). Its first rule refuses a layer with mask bit 0x2 when the update is capture-class
 *     ((flags & 0x28000000) == 0x8000000): the secure keyboard took exactly that refusal. Letting every layer through drew the
 *     keyboard; replacing only that rule's mask read (+0xdd484 "and w10, w9, #0x2" -> "mov w10, #0") drew it too.
 *   - iOS itself keeps typed characters out of secure entry (bullets, no key preview balloons; INFERRED, not screenshotted).
 * Every other update-mask rule (clones, mirroring, excluded processes) is unchanged. The pinned word is checked before it is
 * written; any mismatch leaves QuartzCore unchanged (one log line). FROSTLINE_SECURE_DISPLAY=0 keeps secure contexts off the frame. */
#define CVSEC_RULE 0xdd484   /* CA::Render::Update::allowed_in_update: "and w10, w9, #0x2" (capture-class rule's mask bit) */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("secure-display.allowed-in-update", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSEC_RULE - 4, 0xdd480, 20);   /* the rule word, its neighbour before, three after */

static int cvsec_install(const void *qcBase){
    const char *e=getenv("FROSTLINE_SECURE_DISPLAY");if(e && !strcmp(e,"0")){fprintf(stderr,"frostline-secure-display off (FROSTLINE_SECURE_DISPLAY=0)\n");return 0;}
    uint32_t *w=(uint32_t *)((uintptr_t)qcBase+CVSEC_RULE);
    /* the rule's neighbours too: the cbz before it and the rule's two flag constants after it */
    if(w[-1]!=0x34000289u || w[0]!=0x121f012au || w[1]!=0x52a5000bu || w[3]!=0x52a1000cu){
        fprintf(stderr,"frostline-secure-display refused: words %08x %08x %08x\n",w[-1],w[0],w[1]);return EPROTO;}
    size_t page=getpagesize();uintptr_t pg=(uintptr_t)w&~((uintptr_t)page-1);
    if(mprotect((void *)pg,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
    __atomic_store_n(w,0x5280000au,__ATOMIC_RELEASE);sys_icache_invalidate(w,4);   /* mov w10, #0 */
    if(mprotect((void *)pg,page,PROT_READ|PROT_EXEC))return errno;
    fprintf(stderr,"MEASURED frostline-secure-display installed (secure contexts drawn on the display, like the Mac simulator) provider=%d\n",getpid());
    return 0;
}
