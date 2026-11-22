/* Lab 4 L4-0071: exact span memo for QuartzCore's software SDF samplers (DisplayHost only).
 *
 * MEASURED (lab 4, 23F77 QuartzCore 674b61f7, Wikipedia Explore scroll): CA::OGL::SW::supercircle_sdf_sampler
 * (+0x10d2a8, continuous-corner rounded rects) is the largest single software-render cost (12-15% of DisplayHost
 * samples), rect_sdf_sampler (+0x10d0c0) another 3-4%. Both are pure span functions (static disassembly):
 *   inputs  = SamplerData +0x8 (row index i), the per-row start and step float2 at (+0x10)[i] / (+0x18)[i] + 0x20,
 *             the clamp box float2s at +0x54 / +0x5c, the mode byte at +0x30, and the 48-byte shape record
 *             (+0x68)[i] (bytes 0..0x2c read), plus QuartzCore constants;
 *   outputs = exactly n 32-bit words at the out pointer (int16 distance + two gradient bytes per pixel); nothing else
 *             is read or written.
 * Scrolled content keeps its shape-local coordinates, so the same rows recur frame after frame. This memo keys a
 * span on ALL of those input bytes plus n and the sampler kind, and on a hit copies the stored words; a miss runs
 * the genuine sampler body and stores its result. A key is compared byte for byte, never by hash alone, so a hit
 * returns exactly what QuartzCore computed for identical inputs.
 * Slots are seqlocked (any number of raster threads; a torn read is detected and recomputed). Spans over
 * CVSDF_MAX_PX pixels are not stored. Each sampler's first word (cbz w1, ret) is replaced by a branch to an RX
 * island; the wrapper keeps that n == 0 early return and enters the genuine body at +4.
 * FROSTLINE_SW_SDF_MEMO=1 enables it; FROSTLINE_SW_SDF_MEMO_SLOTS (power of two, default 4096). Pin mismatch -> no hook. */
#include <stdatomic.h>
#include <sys/mman.h>
#define CVSDF_RECT 0x10d0c0
#define CVSDF_SUPER 0x10d2a8
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sdf-memo.rect", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSDF_RECT, 0x10d0c0, 8);
DH_CACHE_TEXT("sdf-memo.supercircle", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSDF_SUPER, 0x10d2a8, 8);
DH_CACHE_ISLAND("sdf-memo", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSDF_RECT, 32, 0x10d0c0, 0x10d2a8);

#define CVSDF_MAX_PX 448u
#define CVSDF_KEY_WORDS 12
typedef void (*cvsdf_fn)(const void *,unsigned,uint32_t *,unsigned);
typedef struct { _Atomic uint32_t seq; uint32_t n; uint64_t key[CVSDF_KEY_WORDS]; uint32_t px[CVSDF_MAX_PX]; } cvsdf_slot;
static struct { cvsdf_slot *slots; uint32_t mask; cvsdf_fn body[2]; _Atomic uint64_t hits, misses, stores, wide; } cvsdf;
static inline void cvsdf_key(int kind,const unsigned char *sd,unsigned n,uint64_t k[CVSDF_KEY_WORDS]){
    uint32_t i=*(const uint32_t *)(sd+0x8);
    const unsigned char *starts=*(const unsigned char *const *)(sd+0x10),*steps=*(const unsigned char *const *)(sd+0x18);
    const unsigned char *rec=*(const unsigned char *const *)(sd+0x68)+(uint64_t)i*48u;
    memset(k,0,CVSDF_KEY_WORDS*8);
    memcpy(&k[0],starts+(uint64_t)i*8u+0x20,8);memcpy(&k[1],steps+(uint64_t)i*8u+0x20,8);
    memcpy(&k[2],sd+0x54,8);memcpy(&k[3],sd+0x5c,8);
    k[4]=(uint64_t)sd[0x30]|((uint64_t)kind<<8)|((uint64_t)n<<32);
    memcpy(&k[5],rec,0x2c);
}
static inline uint32_t cvsdf_hash(const uint64_t k[CVSDF_KEY_WORDS]){
    uint64_t h=0x9e3779b97f4a7c15ull;
    for(int j=0;j<CVSDF_KEY_WORDS;j++){h^=k[j];h*=0xff51afd7ed558ccdull;h^=h>>32;}
    return (uint32_t)(h^(h>>29));
}
static void cvsdf_run(int kind,const void *sd,unsigned n,uint32_t *out,unsigned extra){
    if(!n)return;
    if(n>CVSDF_MAX_PX){atomic_fetch_add_explicit(&cvsdf.wide,1,memory_order_relaxed);cvsdf.body[kind](sd,n,out,extra);return;}
    uint64_t k[CVSDF_KEY_WORDS];cvsdf_key(kind,sd,n,k);
    cvsdf_slot *s=&cvsdf.slots[cvsdf_hash(k)&cvsdf.mask];
    uint32_t q1=atomic_load_explicit(&s->seq,memory_order_acquire);
    if(!(q1&1) && s->n==n && !memcmp(s->key,k,sizeof(k))){
        memcpy(out,s->px,(size_t)n*4u);
        atomic_thread_fence(memory_order_acquire);
        if(atomic_load_explicit(&s->seq,memory_order_relaxed)==q1){atomic_fetch_add_explicit(&cvsdf.hits,1,memory_order_relaxed);return;}
    }
    atomic_fetch_add_explicit(&cvsdf.misses,1,memory_order_relaxed);
    cvsdf.body[kind](sd,n,out,extra);
    uint32_t q=atomic_load_explicit(&s->seq,memory_order_relaxed);
    if(!(q&1) && atomic_compare_exchange_strong_explicit(&s->seq,&q,q+1,memory_order_acquire,memory_order_relaxed)){
        atomic_thread_fence(memory_order_release);
        s->n=n;memcpy(s->key,k,sizeof(k));memcpy(s->px,out,(size_t)n*4u);
        atomic_store_explicit(&s->seq,q+2,memory_order_release);
        atomic_fetch_add_explicit(&cvsdf.stores,1,memory_order_relaxed);
    }
}
static void cvsdf_rect(const void *sd,unsigned n,uint32_t *out,unsigned extra){cvsdf_run(0,sd,n,out,extra);}
static void cvsdf_super(const void *sd,unsigned n,uint32_t *out,unsigned extra){cvsdf_run(1,sd,n,out,extra);}
static int cvsdf_install(const void *qcBase){
    const char *on=getenv("FROSTLINE_SW_SDF_MEMO");if(!on || strcmp(on,"1"))return 0;
    const struct {uintptr_t off;uint32_t w0,w1;void *fn;} hooks[2]={
        {CVSDF_RECT,0x34000f21u,0xd10083ffu,(void *)cvsdf_rect},{CVSDF_SUPER,0x340020c1u,0xd102c3ffu,(void *)cvsdf_super}};
    for(int i=0;i<2;i++){const uint32_t *w=(const uint32_t *)((uintptr_t)qcBase+hooks[i].off);
        if(w[0]!=hooks[i].w0 || w[1]!=hooks[i].w1){fprintf(stderr,"frostline-sw-sdf-memo refused: sampler %d words %08x %08x\n",i,w[0],w[1]);return EPROTO;}}
    long slots=4096;const char *sl=getenv("FROSTLINE_SW_SDF_MEMO_SLOTS");if(sl)slots=strtol(sl,NULL,10);
    if(slots<256 || slots>65536 || (slots&(slots-1))){fprintf(stderr,"frostline-sw-sdf-memo refused: slots\n");return EINVAL;}
    void *mem=mmap(NULL,(size_t)slots*sizeof(cvsdf_slot),PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    if(mem==MAP_FAILED)return ENOMEM;
    cvsdf.slots=mem;cvsdf.mask=(uint32_t)slots-1;
    for(int i=0;i<2;i++)cvsdf.body[i]=(cvsdf_fn)((uintptr_t)qcBase+hooks[i].off+4);
    size_t page=getpagesize();char why[120];uint32_t code[2][4];
    for(int j=0;j<2;j++){code[j][0]=0x58000050u;code[j][1]=0xd61f0200u;void *fn=hooks[j].fn;memcpy(&code[j][2],&fn,8);}
    uintptr_t s0=(uintptr_t)qcBase+hooks[0].off,s1=(uintptr_t)qcBase+hooks[1].off;
    void *island=dh_island(qcBase,s0<s1?s0:s1,s0<s1?s1:s0,0x3fe0000u,16,code,32,why,sizeof(why));   /* lab 2 t176 */
    if(!island){fprintf(stderr,"frostline-sw-sdf-memo refused: %s\n",why);return ENOMEM;}
    for(int j=0;j<2;j++){uint32_t *w=(uint32_t *)((uintptr_t)qcBase+hooks[j].off);
        intptr_t d=(intptr_t)island+j*16-(intptr_t)w;uintptr_t pg=(uintptr_t)w&~((uintptr_t)page-1);
        if(mprotect((void *)pg,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
        __atomic_store_n(w,0x14000000u|((uint32_t)(d>>2)&0x03ffffffu),__ATOMIC_RELEASE);sys_icache_invalidate(w,4);
        if(mprotect((void *)pg,page,PROT_READ|PROT_EXEC))return errno;}
    fprintf(stderr,"MEASURED frostline-sw-sdf-memo installed slots=%ld bytes=%zu provider=%d\n",slots,(size_t)slots*sizeof(cvsdf_slot),getpid());
    return 0;
}
static void cvsdf_stats_line(void){
    if(!cvsdf.slots)return;
    fprintf(stderr,"frostline-sw-sdf-memo hits=%llu misses=%llu stores=%llu wide=%llu\n",(unsigned long long)atomic_exchange(&cvsdf.hits,0),
        (unsigned long long)atomic_exchange(&cvsdf.misses,0),(unsigned long long)atomic_exchange(&cvsdf.stores,0),(unsigned long long)atomic_exchange(&cvsdf.wide,0));
}
