/* lab 2 t146: the software renderer's missing "IgnoreAlpha" blend modes (context-menu subtitles drawn as holes).
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, static RE plus a live repro: a UIMenu whose actions have subtitles, NetNewsWire host):
 *   - UIKit gives a context-menu cell's subtitle UILabel the compositingFilter plusDIgnoreAlpha (layer dump: title cf=-,
 *     subtitle cf=plusDIgnoreAlpha). CA::OGL::prepare_compositing_filter (+0xd3dd8) maps atom 0x233 plusDIgnoreAlpha to OGL
 *     blend mode 27, 0x235 plusLIgnoreAlpha to 22 and 0x2ba subtractSIgnoreAlpha to 23 (plusD 0x232 -> 26, plusL -> 12,
 *     subtractS 0x2b9 -> 13).
 *   - CA::OGL::SWContext::draw_elements (+0x103514) takes the span blend function from a 60-entry table at +0x337058, indexed
 *     by that mode. Entries 22, 23 and 27 are NULL, and a NULL entry makes the span a plain copy: the label's whole box replaced
 *     the menu platter in the frame (box pixels 0,0,0,0, glyph pixels grey; 65,980 px alpha < 255 at 3x on the repro).
 *   - Entry 26 (PlusD, +0x10ab8c) computes premultiplied plus-darker, R = min(1,Sa+Da) - ((Sa-S)+(Da-D)); entry 12 (Add) and
 *     13 (SubS, R = max(0, D-S) on all four channels) are the plusL / subtractS kernels. Signature (out, dest, src, n, extra).
 *
 * Rule: an IgnoreAlpha mode is its base mode with the destination's alpha kept (the name; on an opaque destination, the
 * screen, it equals the base mode exactly). Each wrapper runs the genuine base kernel in chunks, then writes back the
 * destination alpha and clamps colour to it (premultiplied). The three NULL entries are filled only when every pinned entry
 * (12, 13, 26 at their offsets; 22, 23, 27 NULL) matches; any mismatch leaves QuartzCore unchanged (one log line).
 * FROSTLINE_SW_IGNORE_ALPHA=0 turns it off. */
#define CVIA_TABLE 0x337058   /* CA::OGL::SWContext blend kernels by CA::OGL blend mode (draw_elements +0x103514) */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_POINTERS("sw-ignore-alpha.blend-kernels", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVIA_TABLE, 0x337058, "12=0x10a48c,13=0x10a520,26=0x10ab8c,22=0,23=0,27=0");

typedef void (*cvia_fn)(uint32_t *, const uint32_t *, const uint32_t *, unsigned long, const uint32_t *);
static cvia_fn cvia_base[3];   /* plusL (Add), subtractS (SubS), plusD */
static _Atomic unsigned long cvia_spans[3], cvia_px_translucent_dest;
static inline void cvia_run(int k, uint32_t *out, const uint32_t *dst, const uint32_t *src, unsigned long n, const uint32_t *x){
    uint8_t da[256];
    while(n){
        unsigned long c=n>256?256:n;
        for(unsigned long i=0;i<c;i++)da[i]=(uint8_t)(dst[i]>>24);
        cvia_base[k](out,dst,src,c,x);
        unsigned long tr=0;
        for(unsigned long i=0;i<c;i++){
            uint32_t a=da[i],p=out[i],b=p&0xff,g=(p>>8)&0xff,r=(p>>16)&0xff;
            if(a<255)tr++;
            if(b>a)b=a; if(g>a)g=a; if(r>a)r=a;
            out[i]=(a<<24)|(r<<16)|(g<<8)|b;
        }
        if(tr)cvia_px_translucent_dest+=tr;
        out+=c;dst+=c;src+=c;n-=c;
    }
    unsigned long t=++cvia_spans[k];while(t>=10 && t%10==0)t/=10;
    if(t==1)fprintf(stderr,"frostline-sw-ignore-alpha spans plusL=%lu subtractS=%lu plusD=%lu translucent_dest_px=%lu\n",(unsigned long)cvia_spans[0],
                    (unsigned long)cvia_spans[1],(unsigned long)cvia_spans[2],(unsigned long)cvia_px_translucent_dest);   /* at 1, 10, 100, ... spans of a mode */
}
static void cvia_plusl(uint32_t *o,const uint32_t *d,const uint32_t *s,unsigned long n,const uint32_t *x){cvia_run(0,o,d,s,n,x);}
static void cvia_subs(uint32_t *o,const uint32_t *d,const uint32_t *s,unsigned long n,const uint32_t *x){cvia_run(1,o,d,s,n,x);}
static void cvia_plusd(uint32_t *o,const uint32_t *d,const uint32_t *s,unsigned long n,const uint32_t *x){cvia_run(2,o,d,s,n,x);}
static int cvia_install(const void *qcBase){
    const char *e=getenv("FROSTLINE_SW_IGNORE_ALPHA");if(e && !strcmp(e,"0")){fprintf(stderr,"frostline-sw-ignore-alpha off (FROSTLINE_SW_IGNORE_ALPHA=0)\n");return 0;}
    /* lab 2 t176: the table is in __DATA_CONST, which the cache moves: its loaded address via dh_img_addr (identity uncached) */
    struct dh_img qc;if(dh_img_for(&qc,qcBase)){fprintf(stderr,"frostline-sw-ignore-alpha refused: %s\n",qc.why);return EPROTO;}
    uintptr_t b=(uintptr_t)qcBase;uintptr_t *t=(uintptr_t *)dh_img_addr(&qc,CVIA_TABLE,28*sizeof(uintptr_t));
    if(!t){fprintf(stderr,"frostline-sw-ignore-alpha refused: table +0x%x not in a loaded segment\n",CVIA_TABLE);return EPROTO;}
    if(t[12]!=b+0x10a48c || t[13]!=b+0x10a520 || t[26]!=b+0x10ab8c || t[22] || t[23] || t[27]){
        fprintf(stderr,"frostline-sw-ignore-alpha refused: entries %lx %lx %lx %lx %lx %lx\n",(unsigned long)(t[12]-b),(unsigned long)(t[13]-b),
                (unsigned long)(t[26]-b),(unsigned long)t[22],(unsigned long)t[23],(unsigned long)t[27]);return EPROTO;}
    cvia_base[0]=(cvia_fn)t[12];cvia_base[1]=(cvia_fn)t[13];cvia_base[2]=(cvia_fn)t[26];
    size_t page=getpagesize();uintptr_t lo=(uintptr_t)&t[22]&~(uintptr_t)(page-1),hi=((uintptr_t)&t[28]+page-1)&~(uintptr_t)(page-1);
    if(mprotect((void *)lo,hi-lo,PROT_READ|PROT_WRITE))return errno;
    t[22]=(uintptr_t)cvia_plusl;t[23]=(uintptr_t)cvia_subs;t[27]=(uintptr_t)cvia_plusd;
    if(mprotect((void *)lo,hi-lo,PROT_READ))return errno;
    fprintf(stderr,"MEASURED frostline-sw-ignore-alpha installed (SW blend modes 22/23/27 = plusL/subtractS/plusD keeping dest alpha) provider=%d\n",getpid());
    return 0;
}
