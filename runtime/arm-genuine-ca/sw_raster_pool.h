/* Lab 4 L4-0071: QuartzCore software rasterizer band pool (DisplayHost only).
 *
 * MEASURED (lab 4, 23F77 QuartzCore 674b61f7, Wikipedia Explore scroll, 499 Hz fp perf of DisplayHost):
 * CA::OGL::SW::draw_polygon (+0x105388) rasterizes every primitive through ONE call site, +0x1057fc
 * `bl _dispatch_apply(max(rows,7)/4, DISPATCH_APPLY_AUTO, ^(i){ scan_convert 4 rows from row0+4*i })`.
 * Under Darling every apply wakes libdispatch workqueue threads through emulated workq/ulock syscalls:
 * 24% of DisplayHost samples were kernel entry/wakeup paths and 23% sat in _dispatch_apply_invoke_and_wait;
 * the CA server thread was on CPU only ~45% of a 17.6 ms render. The work per primitive is small (glyph
 * quads, card corners), so wake latency dominates.
 *
 * This module rewrites that single `bl` (the word is checked first) to an RX island that calls cvsw_apply():
 * the SAME block runs for the SAME iteration indices; iterations write disjoint 4-row bands of the
 * destination, exactly as under dispatch_apply, so every pixel is produced by the same QuartzCore code.
 * Only the scheduling changes:
 *   - helpers are persistent pthreads (count from FROSTLINE_SW_RASTER_THREADS: the launch's CPU list size,
 *     derived by run.py from the host; never a fixed core number), claiming indices with one atomic counter;
 *   - the caller claims indices too and spins for stragglers (no syscalls on the hot path);
 *   - an idle helper spins for FROSTLINE_SW_RASTER_SPIN_US (default 300 us total across helpers) after its last job, then sleeps
 *     on a condition variable, using Darling native futex waits when available (pthread condition fallback);
 *   - small applies (< 2 iterations) and a concurrent second caller run the original dispatch_apply.
 * Modes: FROSTLINE_SW_RASTER unset/"off" -> no hook; "serial" -> inline loop (diagnostic);
 *        "pool" -> the pool above. Any pin mismatch -> no hook, one log line ("frostline-sw-raster ..."). */
#include <pthread.h>
#include <stdatomic.h>
#include <dispatch/dispatch.h>
#include <libkern/OSCacheControl.h>
#include <mach/mach.h>   /* canon4.15 P203: host_info */
static inline void cvsw_relax(void){__asm__ volatile("yield");}
/* lab 3 v174: the pool's core, from here to cvsw-pool-core-end, is compiled on the host by
 * canon/stack/runner/tests/test_sw_raster_pool.py (Linux futex and pthread condvar, every wake mode); keep it plain C. */
/* cvsw-pool-core-begin */
/* L4-0080: native Linux futex operations. The word is the job generation, not a
 * separate boolean: publishing between the check and wait returns EAGAIN.
 * Sequentially consistent sleeper registration and publication prevent lost wakes.
 * The caller still waits for every claimed iteration before replacing fn/ctx. */
#define CVSW_FUTEX_WAIT_PRIVATE 128
#define CVSW_FUTEX_WAKE_PRIVATE 129
#define CVSW_DRAW_POLYGON_APPLY 0x1057fc     /* bl _dispatch_apply in CA::OGL::SW::draw_polygon */
#define CVSW_DISPATCH_APPLY_STUB 0x2b3394    /* __stubs entry bound to _dispatch_apply */
typedef void (*cvsw_fn_t)(void *,size_t);
static struct {
    int mode, helpers; uint64_t spinNS, spinIters;
    _Atomic int active; int resize; _Atomic int nextId;   /* canon4.15 P203: helpers with id >= active do not claim */
    /* ONE word per job: generation (24 bits) | n (20 bits) | next index (20 bits). A claim is a CAS on this word, so it
     * can only take an index below its own job's n; fn/ctx of that job cannot be replaced before the claimed iteration
     * is counted in done (the caller waits for done == n). Keeping n in a separate word let a helper pair a stale
     * counter with the next job's n (MEASURED: one SIGSEGV in SW::scanline on a pool helper, lab 4 DemoApp run). */
    _Atomic uint64_t ctr;
    uint64_t jobGen; cvsw_fn_t fn; void *ctx;
    _Atomic size_t done; _Atomic int busy, sleepers;
    pthread_mutex_t m; pthread_cond_t c;
    _Atomic int wake;
    int (*futex)(int *,int,int,const struct timespec *,int *,int);
    _Atomic uint64_t applies, pooled, fallback, iterations, wakes;   /* wakes: helper wakeups REQUESTED (FUTEX_WAKE count) */
    int wakeAll;   /* lab 3 v173: FROSTLINE_SW_RASTER_WAKE=all, every helper on every job (the old behaviour) */
} cvsw={.m=PTHREAD_MUTEX_INITIALIZER,.c=PTHREAD_COND_INITIALIZER};
/* Darling's clock_gettime(CLOCK_MONOTONIC) issues a kern.boottime sysctl per call (MEASURED: _handle_name_to_oid/
 * strtok_r/_sys_sysctl in the helpers' profile), and cntvct_el0 did not advance as read inside the Darling process
 * (MEASURED: helpers never reached their sleep). So spin budgets are iteration counts, calibrated once at install with
 * clock_gettime; cvsw_now() is used only for the once-a-second stats line. */
static inline uint64_t cvsw_now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;}
#define CVSW_GEN(w) ((w)>>40)
#define CVSW_N(w) (((w)>>20)&0xfffffu)
#define CVSW_IDX(w) ((w)&0xfffffu)
#define CVSW_MAXN 0xfffffu
/* Claim and run indices of the job whose generation is g; returns the number executed. */
static size_t cvsw_drain(uint64_t g){
    size_t mine=0;
    for(;;){
        uint64_t cur=atomic_load_explicit(&cvsw.ctr,memory_order_acquire);
        if(CVSW_GEN(cur)!=g || CVSW_IDX(cur)>=CVSW_N(cur))break;
        if(!atomic_compare_exchange_weak_explicit(&cvsw.ctr,&cur,cur+1,memory_order_acq_rel,memory_order_relaxed))continue;
        /* (g, idx < n) claimed: job g cannot complete before this iteration is counted, so fn/ctx are g's */
        cvsw.fn(cvsw.ctx,(size_t)CVSW_IDX(cur));mine++;
    }
    return mine;
}
static void *cvsw_helper(void *unused){
    (void)unused;pthread_setname_np("frostline.sw-raster");
    uint64_t seen=CVSW_GEN(atomic_load(&cvsw.ctr)),k=0;
    int id=atomic_fetch_add(&cvsw.nextId,1);   /* P203 */
    for(;;){
        uint64_t g=CVSW_GEN(atomic_load_explicit(&cvsw.ctr,memory_order_acquire));
        if(g!=seen && id>=atomic_load_explicit(&cvsw.active,memory_order_acquire)){seen=g;k=cvsw.spinIters;}   /* P203: parked */
        if(g!=seen){seen=g;size_t r=cvsw_drain(g);if(r)atomic_fetch_add_explicit(&cvsw.done,r,memory_order_acq_rel);k=0;continue;}
        if(++k>cvsw.spinIters){k=0;
            if(cvsw.futex){
                atomic_fetch_add_explicit(&cvsw.sleepers,1,memory_order_seq_cst);
                if(CVSW_GEN(atomic_load_explicit(&cvsw.ctr,memory_order_seq_cst))==seen)
                    cvsw.futex((int *)&cvsw.wake,CVSW_FUTEX_WAIT_PRIVATE,(int)seen,NULL,NULL,0);
                atomic_fetch_sub_explicit(&cvsw.sleepers,1,memory_order_seq_cst);
            }else{
                pthread_mutex_lock(&cvsw.m);atomic_fetch_add(&cvsw.sleepers,1);
                while(CVSW_GEN(atomic_load(&cvsw.ctr))==seen)pthread_cond_wait(&cvsw.c,&cvsw.m);
                atomic_fetch_sub(&cvsw.sleepers,1);pthread_mutex_unlock(&cvsw.m);
            }
            continue;
        }
        cvsw_relax();
    }
    return NULL;
}
/* Runs fn(ctx, 0..n-1) on the caller plus the helpers; returns NO (nothing run) when the pool is off or busy. */
static BOOL cvsw_run(size_t n,cvsw_fn_t fn,void *ctx){
    int expected=0;
    if(cvsw.mode!=2 || n<2 || n>CVSW_MAXN || !atomic_compare_exchange_strong(&cvsw.busy,&expected,1))return NO;
    uint64_t g=(cvsw.jobGen+1)&0xffffffu;if(!g)g=1;cvsw.jobGen=g;
    atomic_store_explicit(&cvsw.done,0,memory_order_relaxed);
    cvsw.fn=fn;cvsw.ctx=ctx;
    atomic_store_explicit(&cvsw.ctr,(g<<40)|((uint64_t)n<<20),memory_order_seq_cst);
    atomic_store_explicit(&cvsw.wake,(int)g,memory_order_seq_cst);
    if(atomic_load_explicit(&cvsw.sleepers,memory_order_seq_cst)){
        /* lab 3 v173: wake only the helpers this job can use. The caller claims indices too, so n iterations keep at most
         * n-1 helpers busy; the rest stay asleep (they see the new generation at their next wake and find nothing to claim, as
         * before). MEASURED (v172, still screen): every render woke all 7 helpers, ~22 wakes/s each. Results are unchanged:
         * the caller drains every index no helper claims and waits for done == n. FROSTLINE_SW_RASTER_WAKE=all wakes all. */
        int want=cvsw.wakeAll?cvsw.helpers:(int)(n-1<(size_t)cvsw.helpers?n-1:(size_t)cvsw.helpers);
        atomic_fetch_add_explicit(&cvsw.wakes,(uint64_t)want,memory_order_relaxed);
        if(cvsw.futex)cvsw.futex((int *)&cvsw.wake,CVSW_FUTEX_WAKE_PRIVATE,want,NULL,NULL,0);
        else{pthread_mutex_lock(&cvsw.m);if(cvsw.wakeAll)pthread_cond_broadcast(&cvsw.c);else for(int i=0;i<want;i++)pthread_cond_signal(&cvsw.c);pthread_mutex_unlock(&cvsw.m);}}
    size_t mine=cvsw_drain(g);
    if(mine)atomic_fetch_add_explicit(&cvsw.done,mine,memory_order_acq_rel);
    while(atomic_load_explicit(&cvsw.done,memory_order_acquire)<n)cvsw_relax();
    atomic_fetch_add_explicit(&cvsw.pooled,1,memory_order_relaxed);
    atomic_fetch_add_explicit(&cvsw.iterations,n,memory_order_relaxed);
    atomic_store_explicit(&cvsw.busy,0,memory_order_release);
    return YES;
}
/* cvsw-pool-core-end */
typedef void (^cvsw_block_t)(size_t);
static void cvsw_block_tramp(void *ctx,size_t i){((__bridge cvsw_block_t)ctx)(i);}
static void cvsw_apply(size_t n,dispatch_queue_t q,cvsw_block_t blk){
    atomic_fetch_add_explicit(&cvsw.applies,1,memory_order_relaxed);
    if(cvsw.mode==1 || n==1){for(size_t i=0;i<n;i++)blk(i);return;}   /* dispatch_apply(1) runs inline too */
    if(cvsw_run(n,cvsw_block_tramp,(__bridge void *)blk))return;
    atomic_fetch_add_explicit(&cvsw.fallback,1,memory_order_relaxed);dispatch_apply(n,q,blk);
}
/* Exported for other DisplayHost modules (glass_cpu.c looks it up with dlsym(RTLD_MAIN_ONLY)): a parallel-for whose
 * iterations must be independent; runs inline on the caller when the pool is off or busy. Same results either way. */
__attribute__((visibility("default"))) void cv_sw_parallel(size_t n,void (*fn)(void *,size_t),void *ctx);
void cv_sw_parallel(size_t n,void (*fn)(void *,size_t),void *ctx){
    if(!n)return;if(n>1 && cvsw_run(n,fn,ctx))return;
    for(size_t i=0;i<n;i++)fn(ctx,i);
}
/* Byte-range helpers for the per-frame memory passes (each chunk independent, results identical to the serial pass). */
typedef struct { unsigned char *dst; const unsigned char *src; size_t len, chunk; } cvsw_copy_job;
static void cvsw_copy_chunk(void *c,size_t i){cvsw_copy_job *j=c;size_t o=i*j->chunk,l=o+j->chunk>j->len?j->len-o:j->chunk;memcpy(j->dst+o,j->src+o,l);}
static void cvsw_memcpy(void *dst,const void *src,size_t len){
    cvsw_copy_job j={dst,src,len,256*1024};size_t n=(len+j.chunk-1)/j.chunk;
    if(len<512*1024 || !cvsw_run(n,cvsw_copy_chunk,&j))memcpy(dst,src,len);
}
typedef struct { const unsigned char *a,*b; size_t len, chunk; _Atomic int diff; } cvsw_cmp_job;
static void cvsw_cmp_chunk(void *c,size_t i){cvsw_cmp_job *j=c;if(atomic_load_explicit(&j->diff,memory_order_relaxed))return;
    size_t o=i*j->chunk,l=o+j->chunk>j->len?j->len-o:j->chunk;if(memcmp(j->a+o,j->b+o,l))atomic_store_explicit(&j->diff,1,memory_order_relaxed);}
/* equal (YES) iff every byte is equal, exactly as memcmp()==0 */
static BOOL cvsw_equal(const void *a,const void *b,size_t len){
    cvsw_cmp_job j={a,b,len,256*1024,0};size_t n=(len+j.chunk-1)/j.chunk;
    if(len<512*1024 || !cvsw_run(n,cvsw_cmp_chunk,&j))return !memcmp(a,b,len);
    return !atomic_load(&j.diff);
}
/* canon4.15 P203: once a second, the active helper count follows host_info's avail_cpus (D110: this device's CPUs) */
static void cvsw_resize(void){
    if(cvsw.mode!=2 || !cvsw.resize)return;
    static uint64_t lastNS;uint64_t now=cvsw_now();if(lastNS && now-lastNS<1000000000ull)return;lastNS=now;
    host_basic_info_data_t hi;mach_msg_type_number_t n=HOST_BASIC_INFO_COUNT;mach_port_t h=mach_host_self();
    kern_return_t kr=host_info(h,HOST_BASIC_INFO,(host_info_t)&hi,&n);mach_port_deallocate(mach_task_self(),h);
    if(kr!=KERN_SUCCESS || hi.avail_cpus<1)return;
    int want=hi.avail_cpus-1;if(want>63)want=63;
    int cur=atomic_load(&cvsw.active);if(want==cur)return;
    while(cvsw.helpers<want){pthread_t th;if(pthread_create(&th,NULL,cvsw_helper,NULL))break;pthread_detach(th);cvsw.helpers++;}
    if(want>cvsw.helpers)want=cvsw.helpers;
    atomic_store_explicit(&cvsw.active,want,memory_order_release);
    fprintf(stderr,"MEASURED frostline-sw-raster resized active=%d (was %d) created=%d avail_cpus=%d provider=%d\n",want,cur,cvsw.helpers,hi.avail_cpus,getpid());
}
static void cvsw_stats(void){
    cvsw_resize();   /* P203 */
    if(!cvsw.mode && !cvsdf.slots)return;static uint64_t lastNS;static unsigned lines;uint64_t now=cvsw_now();
    if(!lastNS){lastNS=now;return;}if(now-lastNS<1000000000ull || lines>=4096)return;lastNS=now;lines++;
    cvsdf_stats_line();   /* L4-0071 */
    if(cvsw.mode)fprintf(stderr,"frostline-sw-raster mode=%s helpers=%d applies=%llu pooled=%llu fallback=%llu iterations=%llu wakes=%llu\n",
        cvsw.mode==1?"serial":"pool",cvsw.helpers,(unsigned long long)atomic_exchange(&cvsw.applies,0),
        (unsigned long long)atomic_exchange(&cvsw.pooled,0),(unsigned long long)atomic_exchange(&cvsw.fallback,0),
        (unsigned long long)atomic_exchange(&cvsw.iterations,0),(unsigned long long)atomic_exchange(&cvsw.wakes,0));
}
static int cvsw_install(const void *qcBase){
    const char *mode=getenv("FROSTLINE_SW_RASTER");
    if(!mode || !strcmp(mode,"off"))return 0;
    int m=!strcmp(mode,"serial")?1:!strcmp(mode,"pool")?2:0;
    if(!m){fprintf(stderr,"frostline-sw-raster refused: unknown mode\n");return EINVAL;}
    uint32_t *site=(uint32_t *)((uintptr_t)qcBase+CVSW_DRAW_POLYGON_APPLY);
    intptr_t stubDelta=(intptr_t)CVSW_DISPATCH_APPLY_STUB-(intptr_t)CVSW_DRAW_POLYGON_APPLY;
    uint32_t expectedWord=0x94000000u|((uint32_t)(stubDelta>>2)&0x03ffffffu);
    if(*site!=expectedWord){fprintf(stderr,"frostline-sw-raster refused: call site word %08x != %08x\n",*site,expectedWord);return EPROTO;}
    long cpus=0;const char *t=getenv("FROSTLINE_SW_RASTER_THREADS");if(t)cpus=strtol(t,NULL,10);
    if(m==2 && (cpus<2 || cpus>64)){fprintf(stderr,"frostline-sw-raster refused: need FROSTLINE_SW_RASTER_THREADS 2..64\n");return EINVAL;}
    cvsw.futex=dlsym(RTLD_DEFAULT,"__linux_futex_reterr");
    const char *s=getenv("FROSTLINE_SW_RASTER_SPIN_US");long spin=s?strtol(s,NULL,10):(cvsw.futex?(cpus>1?300/(cpus-1):0):300);if(spin<0)spin=0;if(spin>20000)spin=20000;
    cvsw.mode=m;cvsw.spinNS=(uint64_t)spin*1000ull;cvsw.helpers=m==2?(int)cpus-1:0;
    {const char *wk=getenv("FROSTLINE_SW_RASTER_WAKE");cvsw.wakeAll=wk && !strcmp(wk,"all");}   /* lab 3 v173 */
    atomic_store(&cvsw.active,cvsw.helpers);{const char *rz=getenv("FROSTLINE_SW_RASTER_RESIZE");cvsw.resize=!rz || strcmp(rz,"0");}   /* P203 */
    /* calibrate the spin loop once: iterations of (load + yield) per spin budget */
    {uint64_t t0=cvsw_now();for(volatile unsigned i=0;i<200000;i++){(void)atomic_load_explicit(&cvsw.ctr,memory_order_acquire);cvsw_relax();}
     uint64_t dt=cvsw_now()-t0;if(!dt)dt=1;cvsw.spinIters=200000ull*cvsw.spinNS/dt;}
    for(int i=0;i<cvsw.helpers;i++){pthread_t th;if(pthread_create(&th,NULL,cvsw_helper,NULL)){cvsw.mode=0;return EAGAIN;}pthread_detach(th);}
    /* RX island within branch range of QuartzCore: ldr x16,#8; br x16; .quad cvsw_apply */
    void *island=MAP_FAILED;size_t page=getpagesize();
    for(unsigned i=1;i<=16 && island==MAP_FAILED;i++){
        uintptr_t hint=((uintptr_t)qcBase+0x400000u*i+0x3ff0000u)&~(uintptr_t)(page-1);
        void *c=mmap((void *)hint,page,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
        if(c==MAP_FAILED)continue;
        intptr_t d=(intptr_t)c-(intptr_t)site;
        if(d>-(1ll<<27) && d<(1ll<<27))island=c;else munmap(c,page);
    }
    if(island==MAP_FAILED){cvsw.mode=0;fprintf(stderr,"frostline-sw-raster refused: no island in range\n");return ENOMEM;}
    uint32_t code[4]={0x58000050u,0xd61f0200u,0,0};void *fn=(void *)cvsw_apply;memcpy(code+2,&fn,8);
    memcpy(island,code,16);sys_icache_invalidate(island,16);
    if(mprotect(island,page,PROT_READ|PROT_EXEC)){cvsw.mode=0;return errno;}
    intptr_t delta=(intptr_t)island-(intptr_t)site;
    uintptr_t sp=(uintptr_t)site&~((uintptr_t)page-1);
    if(mprotect((void *)sp,page,PROT_READ|PROT_WRITE|PROT_EXEC)){cvsw.mode=0;return errno;}
    __atomic_store_n(site,0x94000000u|((uint32_t)(delta>>2)&0x03ffffffu),__ATOMIC_RELEASE);
    sys_icache_invalidate(site,4);
    if(mprotect((void *)sp,page,PROT_READ|PROT_EXEC))return errno;
    fprintf(stderr,"MEASURED frostline-sw-raster installed mode=%s helpers=%d wait=%s wake=%s spin_us=%ld spin_iters=%llu provider=%d\n",m==1?"serial":"pool",cvsw.helpers,cvsw.futex?"futex":"condvar",cvsw.wakeAll?"all":"needed",spin,(unsigned long long)cvsw.spinIters,getpid());
    return 0;
}
