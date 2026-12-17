/* Fuzz oracle: a reference model of the framework's surface-create / plane parse, kept beside the checker.
 * result 0 = created, 1 = the framework aborts (assert, or a selector sent to a non-number), 2 = writes past the client struct.
 * Read-only: it fills a local state, it never builds a surface. */
typedef unsigned __int128 u128;
struct fwp { uint32_t w,h,off,bpr,size,base; uint16_t bpe; uint8_t ew,eh; uint32_t eR,eB,eL,eT; };
struct fw { uint32_t W,H,BPR,off,alloc,BPE,EW; long n; struct fwp p[32]; int bad; };
static int fnum(struct fw *f, const struct fdict *d, const char *k, long long *v) {
    const void *x = CFDictionaryGetValue(d, CFSTR(k)); if (!x) return 0;
    int t = ((struct fo *)x)->type;
    if (t == T_BOOL) { *v = x == kCFBooleanTrue; return 1; }
    if (t != T_NUM) { f->bad = 1; *v = 0; return 1; }
    *v = ((struct fnum *)x)->v; return 1;
}
static uint32_t U32(struct fw *f, const struct fdict *d, const char *k, uint32_t def) { long long v; return fnum(f, d, k, &v) ? (uint32_t)v : def; }
static uint32_t udiv(uint32_t a, uint32_t b) { return b ? a / b : 0; }
static int fw_plane(struct fw *f, const struct fdict *d, long i) {
    struct fwp *p = &f->p[i]; long long v;
    p->w = U32(f,d,"IOSurfacePlaneWidth",0); p->h = U32(f,d,"IOSurfacePlaneHeight",0);
    p->eR = U32(f,d,"IOSurfacePlaneExtendedPixelsOnRight",0); p->eB = U32(f,d,"IOSurfacePlaneExtendedPixelsOnBottom",0);
    p->eL = U32(f,d,"IOSurfacePlaneExtendedPixelsOnLeft",0); p->eT = U32(f,d,"IOSurfacePlaneExtendedPixelsOnTop",0);
    if (fnum(f,d,"IOSurfacePlaneBytesPerElement",&v)) p->bpe = (uint16_t)v;                 /* unsignedShortValue, strh */
    else if (fnum(f,d,"IOSurfacePlaneBitsPerElement",&v)) p->bpe = (uint16_t)v >> 3; else p->bpe = 1;
    p->ew = fnum(f,d,"IOSurfacePlaneElementWidth",&v) ? (uint8_t)v : 1;                       /* unsignedCharValue, strb */
    p->eh = fnum(f,d,"IOSurfacePlaneElementHeight",&v) ? (uint8_t)v : 1;
    uint32_t e = p->ew;
    if (fnum(f,d,"IOSurfacePlaneBytesPerRow",&v)) p->bpr = (uint32_t)v;
    else p->bpr = ((udiv(e - 1 + p->w + p->eR, e) + udiv(e - 1 + p->eL, e)) * p->bpe + 63) & ~63u;
    if (fnum(f,d,"IOSurfacePlaneSize",&v)) p->size = (uint32_t)v; else p->size = p->bpr * (p->h + p->eB);
    if (fnum(f,d,"IOSurfacePlaneOffset",&v)) p->off = (uint32_t)v; else p->off = i < 1 ? 0 : (f->p[i-1].base + f->p[i-1].size + 63) & ~63u;
    p->base = fnum(f,d,"IOSurfacePlaneBase",&v) ? (uint32_t)v : p->off;
    static const char *c[] = {"IOSurfacePlaneComponentBitDepths","IOSurfacePlaneComponentBitOffsets","IOSurfacePlaneComponentNames","IOSurfacePlaneComponentTypes","IOSurfacePlaneComponentRanges"};
    long cnt = 0;
    for (int j = 0; j < 5; j++) { const struct farr *a = CFDictionaryGetValue(d, CFSTR(c[j])); if (!a) continue;
        if (a->h.type != T_ARR) { f->bad = 1; return 1; }
        if (cnt && a->n != cnt) return 1; cnt = a->n; if (cnt > 4) return 2;
        for (int q = 0; q < a->n; q++) { int t = ((struct fo *)a->v[q])->type; if (t != T_NUM && t != T_BOOL) return 1; } }
    return f->bad ? 1 : 0;
}
static int fw_create(struct fw *f, const struct fdict *d) {
    memset(f, 0, sizeof *f); long long v; int r;
    f->W = U32(f,d,"IOSurfaceWidth",0); f->H = U32(f,d,"IOSurfaceHeight",0); f->BPE = U32(f,d,"IOSurfaceBytesPerElement",1);
    f->EW = U32(f,d,"IOSurfaceElementWidth",1); U32(f,d,"IOSurfaceElementHeight",1); U32(f,d,"IOSurfacePixelFormat",0); U32(f,d,"IOSurfaceCacheMode",0);
    U32(f,d,"IOSurfaceSubsampling",0); U32(f,d,"IOSurfacePixelSizeCastingAllowed",0); U32(f,d,"IsDisplayable",0); U32(f,d,"IOSurfaceYCbCrMatrix",0);
    if (f->bad) return 1;
    const struct farr *pi = CFDictionaryGetValue(d, CFSTR("IOSurfacePlaneInfo"));
    if (pi) { if (pi->h.type != T_ARR || pi->n >= 32) return 1; f->n = pi->n; if (f->n > 20) return 2;
        for (long i = 0; i < f->n; i++) { if (((struct fo *)pi->v[i])->type != T_DICT) return 1; if ((r = fw_plane(f, pi->v[i], i))) return r; } }
    else if ((r = fw_plane(f, d, 0))) return r;
    f->off = U32(f,d,"IOSurfaceOffset",0);
    uint32_t el = udiv(f->W + f->EW - 1, f->EW);
    f->BPR = fnum(f,d,"IOSurfaceBytesPerRow",&v) ? (uint32_t)v : (f->BPE * el + 63) & ~63u;
    if (fnum(f,d,"IOSurfaceAllocSize",&v)) f->alloc = (uint32_t)v;
    else f->alloc = f->n >= 1 ? (f->p[f->n-1].base + f->p[f->n-1].size + 63) & ~63u : (f->H * f->BPR + f->off + 63) & ~63u;
    if (f->bad) return 1;
    if (!f->alloc) return 1;
    uint32_t req = f->n >= 1 ? f->p[f->n-1].base + f->p[f->n-1].size : (f->H - 1) * f->BPR + f->off + f->BPE * el;
    return f->alloc < req ? 1 : 0;
}
/* true (64-bit+) extent of the rows a reader of the surface's own accessors may touch; a row is the declared width's bytes */
static const char *oob(const struct fw *f) {
    u128 a = f->alloc;
    if (f->n < 1) { u128 row = (u128)f->BPE * ((u128)f->W / (f->EW ? f->EW : 1) + (f->EW > 1 && f->W % f->EW != 0));
        if (f->H && f->W && (u128)f->off + (u128)(f->H - 1) * f->BPR + row > a) return "nonplanar rows"; return NULL; }
    for (long i = 0; i < f->n; i++) { const struct fwp *p = &f->p[i]; if (!p->w || !p->h) continue;
        u128 row = (u128)p->bpe * (((u128)p->w + (p->ew ? p->ew : 1) - 1) / (p->ew ? p->ew : 1));
        if ((u128)p->off + (u128)(p->h - 1) * p->bpr + row > a) return i == f->n - 1 ? "last plane rows" : "earlier plane rows"; }
    u128 m = 0; for (long i = 0; i < f->n; i++) ;
    if (f->H && f->W && (u128)f->off + (u128)(f->H - 1) * f->BPR > a) return "planar, top-level rows";
    return NULL;
}
static uint64_t rs = 88172645463325252ull; static uint32_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs >> 16; }
static const char *topk[] = {"IOSurfaceWidth","IOSurfaceHeight","IOSurfaceBytesPerElement","IOSurfaceElementWidth","IOSurfaceElementHeight","IOSurfaceOffset","IOSurfacePixelFormat","IOSurfaceCacheMode","IOSurfaceSubsampling","IOSurfaceYCbCrMatrix","IOSurfaceBytesPerRow","IOSurfaceAllocSize","IsDisplayable","IOSurfacePixelSizeCastingAllowed"};
static const char *plk[] = {"IOSurfacePlaneWidth","IOSurfacePlaneHeight","IOSurfacePlaneExtendedPixelsOnRight","IOSurfacePlaneExtendedPixelsOnBottom","IOSurfacePlaneExtendedPixelsOnLeft","IOSurfacePlaneExtendedPixelsOnTop","IOSurfacePlaneElementWidth","IOSurfacePlaneElementHeight","IOSurfacePlaneBytesPerRow","IOSurfacePlaneSize","IOSurfacePlaneOffset","IOSurfacePlaneBase","IOSurfacePlaneBytesPerElement","IOSurfacePlaneBitsPerElement"};
static const char *cmk[] = {"IOSurfacePlaneComponentBitDepths","IOSurfacePlaneComponentBitOffsets","IOSurfacePlaneComponentNames","IOSurfacePlaneComponentTypes","IOSurfacePlaneComponentRanges"};
static long long val(void) { static const long long e[] = {0,1,2,3,4,8,16,63,64,65,255,256,257,4096,16384,65535,65536,65537,0x10001,0x0fffffff,0x10000000,0x10000001,0x3fffffff,0x40000000,0x40000001,0x7fffffff,0x80000000ll,0xffffffffll,0x100000000ll,0x100000001ll,-1,-64,1ll<<62};   /* values straddling 2^28, 2^30, 2^31 and 2^32 to exercise the dimension/size caps */
    switch (rnd() % 4) { case 0: return e[rnd() % (sizeof e / sizeof *e)]; case 1: return 1 + rnd() % 256; case 2: return 1 + rnd() % 8192; default: return rnd() % 3 ? (long long)(rnd() & 0x7fffffff) : 1ll << (rnd() % 31); } }
static CFTypeRef any(void) { uint32_t r = rnd() % 400; return r == 0 ? (CFTypeRef)CFSTR("x") : r == 1 ? kCFBooleanTrue : mknum(val()); }
static CFTypeRef small(void) { return mknum(rnd() % 5 ? 1 + rnd() % 128 : val()); }
static void comps(struct fdict *d) { if (rnd() % 6) return; int n = rnd() % 6; for (int i = 0; i < 5; i++) if (rnd() % 2) { const void *v[8]; for (int j = 0; j < 6; j++) v[j] = any(); setv(d, cmk[i], mkarr(v, rnd() % 8 ? n : rnd() % 7)); } }
int main(int argc, char **argv) {
    setup(); long N = argc > 1 ? atol(argv[1]) : 20000;   /* fixed seed: a short reproducible run; kept well under the 60 s per-test cap on a loaded ASan runner */ enum { CL = 12 }; static unsigned long c[CL]; static int shown[CL];
    const char *name[CL] = {"agree: refused/abort","agree: created, in bounds","ACCEPTED but framework aborts","ACCEPTED but struct overrun","ACCEPTED, created, OOB nonplanar rows","ACCEPTED, created, OOB last plane rows","ACCEPTED, created, OOB earlier plane rows","ACCEPTED, created, OOB top-level rows of a planar surface","refused, framework would create (in bounds)","refused, framework would create (OOB)"};
    static struct fw f;
    for (long it = 0; it < N; it++) {
        nnum = 0; narr = 0; struct fdict *d = CFDictionaryCreateMutable(NULL,0,NULL,NULL), *pd[21]; int np = 0;
        setv(d, "IOSurfaceWidth", rnd() % 12 ? small() : mknum(0)); setv(d, "IOSurfaceHeight", rnd() % 12 ? small() : mknum(0));
        for (int i = 2; i < 14; i++) if (rnd() % 100 < 22) setv(d, topk[i], any());
        comps(d);
        if (rnd() % 12 == 0) setv(d, plk[rnd() % 14], any());
        if (rnd() % 2) { np = rnd() % 20 ? 1 + rnd() % 3 : 1 + rnd() % 16; const void *v[16];   /* fake arrays hold 16 */
            for (int i = 0; i < np; i++) { pd[i] = CFDictionaryCreateMutable(NULL,0,NULL,NULL); setv(pd[i], plk[0], small()); setv(pd[i], plk[1], small());
                for (int k = 2; k < 14; k++) if (rnd() % 100 < 15) setv(pd[i], plk[k], any()); comps(pd[i]); v[i] = pd[i]; }
            setv(d, "IOSurfacePlaneInfo", mkarr(v, np)); }
        uint64_t e = guest_create_check(d, 0); int r = fw_create(&f, d); const char *o = r ? NULL : oob(&f); int k;
        if (!e) k = r == 1 ? 2 : r == 2 ? 3 : !o ? 1 : o[0] == 'n' ? 4 : o[0] == 'l' ? 5 : o[0] == 'e' ? 6 : 7; else k = r ? 0 : o ? 9 : 8;
        c[k]++;
        if (k >= 2 && k <= 8 && shown[k]++ < 3) { printf("[%s]", name[k]); for (int i = 0; i < d->n; i++) { const struct fo *x = d->v[i]; if (x->type == T_NUM) printf(" %s=%lld", ((struct fstr *)d->k[i])->s, ((struct fnum *)x)->v); else printf(" %s=<t%d>", ((struct fstr *)d->k[i])->s, x->type); }
            for (int p = 0; p < np; p++) { printf(" {"); for (int i = 0; i < pd[p]->n; i++) { const struct fo *x = pd[p]->v[i]; if (x->type == T_NUM) printf(" %s=%lld", ((struct fstr *)pd[p]->k[i])->s + 14, ((struct fnum *)x)->v); else printf(" %s=<t%d>", ((struct fstr *)pd[p]->k[i])->s + 14, x->type); } printf(" }"); } printf("\n"); }
        for (int i = 0; i < np; i++) CFRelease(pd[i]); CFRelease(d);
    }
    for (int i = 0; i < 10; i++) printf("%10lu  %s\n", c[i], name[i]);
    return (c[2] + c[3] + c[4] + c[5] + c[6] + c[7]) ? 1 : 0;   /* any dict accepted that aborts or reads OOB fails the test */
}
