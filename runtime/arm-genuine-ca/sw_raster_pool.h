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
 * Active density r2 (FROSTLINE_SW_RASTER_WAIT=block, the default; =spin keeps the previous spin and wait behavior):
 *   - MEASURED (r1, 4.37.11 + #1169/#1170, Bark sheet tap): the pool's helpers were 0.59 core of a device's 1.57 in a tap and
 *     serial raster drew 20 presents on 1.7 cores against 29 on 2.85. ~1,700 applies per render arrive every few microseconds,
 *     so each helper's after-job spin never ran out and every helper stayed on a CPU for the whole render;
 *   - helpers sleep after FROSTLINE_SW_RASTER_SPIN_US (block default 0) and are woken per job, at most n-1 of them;
 *   - applies with fewer than FROSTLINE_SW_RASTER_MIN_N iterations run inline on the caller (block default 16): a woken
 *     helper would arrive after the caller already drew those few bands;
 *   - parked helpers (P203, id >= active) sleep on their own word and are woken only by a resize, never by a job;
 *   - the once-a-second resize never grows past the launch's budget (FROSTLINE_SW_RASTER_THREADS - 1): in --cpus share mode
 *     avail_cpus is the whole shared list, and growing to it gave every device the host's helpers (MEASURED r1: installed
 *     helpers=3 -> resized active=5 at 2 devices);
 *   - the caller spins at most FROSTLINE_SW_RASTER_CALLER_SPIN_US (default 50) for stragglers, then sleeps until the last
 *     iteration is counted (a helper preempted on a busy host no longer keeps the render thread spinning).
 * Modes: FROSTLINE_SW_RASTER unset/"off" -> no hook; "serial" -> inline loop (diagnostic);
 *        "pool" -> the pool above. Any pin mismatch -> no hook, one log line ("frostline-sw-raster ..."). */
#include <pthread.h>
#include <stdatomic.h>
#ifndef CVSW_HOST_TEST   /* canon/stack/runner/tests/test_sw_raster_pool.py compiles the pool core on the Linux host */
#include <dispatch/dispatch.h>
#include <libkern/OSCacheControl.h>
#include <mach/mach.h>   /* canon4.15 P203: host_info */
#endif
/* The host tests exercise this plain C core with Linux futexes and pthread condition variables. */
/* cvsw-pool-core-begin */
/* L4-0080: native Linux futex operations. The word is the job generation, not a
 * separate boolean: publishing between the check and wait returns EAGAIN.
 * Sequentially consistent sleeper registration and publication prevent lost wakes.
 * The caller still waits for every claimed iteration before replacing fn/ctx. */
#define CVSW_FUTEX_WAIT_PRIVATE 128
#define CVSW_FUTEX_WAKE_PRIVATE 129
#define CVSW_DRAW_POLYGON_APPLY 0x1057fc     /* bl _dispatch_apply in CA::OGL::SW::draw_polygon */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sw-raster.dispatch-apply-call", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSW_DRAW_POLYGON_APPLY, 0x1057fc, 4);
DH_CACHE_ISLAND("sw-raster", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", CVSW_DRAW_POLYGON_APPLY, 16, 0x1057fc);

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
    _Atomic uint64_t applies, pooled, fallback, iterations, wakes;   /* helper wakeups requested per job */
    int wakeAll;   /* FROSTLINE_SW_RASTER_WAKE=all wakes every helper on the job queue */
    /* active density r2 (block mode) */
    int block, budget, minN; uint64_t callerSpinIters;
    _Atomic int park, fin, callerWaiting;
    _Atomic uint64_t inlined, helped, callerSleeps;
} cvsw={.m=PTHREAD_MUTEX_INITIALIZER,.c=PTHREAD_COND_INITIALIZER};
/* r2: the helper count a resize may set: this device's CPUs minus the caller, never above the launch's budget in block mode */
static inline int cvsw_resize_want(int availCpus,int budget,int block){
    int want=availCpus-1;if(want>63)want=63;if(want<0)want=0;
    if(block && want>budget)want=budget;
    return want;
}
/* Darling's clock_gettime(CLOCK_MONOTONIC) issues a kern.boottime sysctl per call (MEASURED: _handle_name_to_oid/
 * strtok_r/_sys_sysctl in the helpers' profile), and cntvct_el0 did not advance as read inside the Darling process
 * (MEASURED: helpers never reached their sleep). So spin budgets are iteration counts, calibrated once at install with
 * clock_gettime; cvsw_now() is used only for the once-a-second stats line. */
static inline uint64_t cvsw_now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;}
#if defined(CVSW_HOST_TEST) && !defined(__aarch64__)
static inline void cvsw_relax(void){__builtin_ia32_pause();}   /* the host test on an x86 CI box */
#else
static inline void cvsw_relax(void){__asm__ volatile("yield");}
#endif
#define CVSW_GEN(w) ((w)>>40)
#define CVSW_N(w) (((w)>>20)&0xfffffu)
#define CVSW_IDX(w) ((w)&0xfffffu)
#define CVSW_MAXN 0xfffffu
/* Claim and run indices of the job whose generation is g; returns the number executed. */
static size_t cvsw_drain(uint64_t g,size_t *jobN){
    size_t mine=0;
    for(;;){
        uint64_t cur=atomic_load_explicit(&cvsw.ctr,memory_order_acquire);
        if(CVSW_GEN(cur)!=g || CVSW_IDX(cur)>=CVSW_N(cur))break;
        if(jobN)*jobN=CVSW_N(cur);
        if(!atomic_compare_exchange_weak_explicit(&cvsw.ctr,&cur,cur+1,memory_order_acq_rel,memory_order_relaxed))continue;
        /* (g, idx < n) claimed: job g cannot complete before this iteration is counted, so fn/ctx are g's */
        cvsw.fn(cvsw.ctx,(size_t)CVSW_IDX(cur));mine++;
    }
    return mine;
}
/* r2: count r helper-run iterations of a job of n; the helper that completes the job wakes a sleeping caller */
static void cvsw_helper_done(size_t r,size_t n,uint64_t g){
    size_t d=atomic_fetch_add_explicit(&cvsw.done,r,memory_order_seq_cst)+r;
    if(!cvsw.block || d!=n)return;
    atomic_store_explicit(&cvsw.fin,(int)g,memory_order_seq_cst);   /* the job's generation: a late store of an older job's is not taken for this one */
    if(atomic_load_explicit(&cvsw.callerWaiting,memory_order_seq_cst))cvsw.futex((int *)&cvsw.fin,CVSW_FUTEX_WAKE_PRIVATE,1,NULL,NULL,0);
}
static void *cvsw_helper(void *unused){
    (void)unused;
#ifndef CVSW_HOST_TEST
    pthread_setname_np("frostline.sw-raster");
#endif
    uint64_t seen=CVSW_GEN(atomic_load(&cvsw.ctr)),k=0;
    int id=atomic_fetch_add(&cvsw.nextId,1);   /* P203 */
    for(;;){
        if(cvsw.block && id>=atomic_load_explicit(&cvsw.active,memory_order_acquire)){   /* r2: parked until a resize */
            int pv=atomic_load_explicit(&cvsw.park,memory_order_seq_cst);
            if(id>=atomic_load_explicit(&cvsw.active,memory_order_seq_cst))cvsw.futex((int *)&cvsw.park,CVSW_FUTEX_WAIT_PRIVATE,pv,NULL,NULL,0);
            seen=CVSW_GEN(atomic_load_explicit(&cvsw.ctr,memory_order_acquire));k=0;continue;
        }
        uint64_t g=CVSW_GEN(atomic_load_explicit(&cvsw.ctr,memory_order_acquire));
        if(g!=seen && id>=atomic_load_explicit(&cvsw.active,memory_order_acquire)){seen=g;k=cvsw.spinIters;}   /* P203: parked */
        if(g!=seen){seen=g;size_t n=0,r=cvsw_drain(g,&n);if(r)cvsw_helper_done(r,n,g);k=0;continue;}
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
    if(cvsw.block)atomic_store_explicit(&cvsw.callerWaiting,0,memory_order_relaxed);
    cvsw.fn=fn;cvsw.ctx=ctx;
    atomic_store_explicit(&cvsw.ctr,(g<<40)|((uint64_t)n<<20),memory_order_seq_cst);
    atomic_store_explicit(&cvsw.wake,(int)g,memory_order_seq_cst);
    if(atomic_load_explicit(&cvsw.sleepers,memory_order_seq_cst)){
        /* The caller claims indices too. In block mode, parked helpers wait on a separate word. */
        int available=cvsw.block?atomic_load_explicit(&cvsw.active,memory_order_relaxed):cvsw.helpers;
        int want=cvsw.wakeAll?cvsw.helpers:(n-1<(size_t)available?(int)(n-1):available);
        if(want){
            atomic_fetch_add_explicit(&cvsw.wakes,(uint64_t)want,memory_order_relaxed);
            if(cvsw.futex)cvsw.futex((int *)&cvsw.wake,CVSW_FUTEX_WAKE_PRIVATE,want,NULL,NULL,0);
            else{
                pthread_mutex_lock(&cvsw.m);
                if(cvsw.wakeAll)pthread_cond_broadcast(&cvsw.c);
                else for(int i=0;i<want;i++)pthread_cond_signal(&cvsw.c);
                pthread_mutex_unlock(&cvsw.m);
            }
        }
    }
    size_t mine=cvsw_drain(g,NULL);
    if(mine)atomic_fetch_add_explicit(&cvsw.done,mine,memory_order_seq_cst);
    if(cvsw.block){
        atomic_fetch_add_explicit(&cvsw.helped,n-mine,memory_order_relaxed);
        for(uint64_t k=0;atomic_load_explicit(&cvsw.done,memory_order_acquire)<n;){
            if(++k<=cvsw.callerSpinIters){cvsw_relax();continue;}
            /* r2: sleep until the helper that counts the last iteration stores fin (Dekker pair with cvsw_helper_done) */
            atomic_store_explicit(&cvsw.callerWaiting,1,memory_order_seq_cst);
            int f=atomic_load_explicit(&cvsw.fin,memory_order_seq_cst);
            if(f==(int)g || atomic_load_explicit(&cvsw.done,memory_order_seq_cst)>=n)break;
            struct timespec ts={0,2000000};   /* belt and braces: re-check every 2 ms */
            cvsw.futex((int *)&cvsw.fin,CVSW_FUTEX_WAIT_PRIVATE,f,&ts,NULL,0);
            atomic_fetch_add_explicit(&cvsw.callerSleeps,1,memory_order_relaxed);
        }
    }
    while(atomic_load_explicit(&cvsw.done,memory_order_acquire)<n)cvsw_relax();
    atomic_fetch_add_explicit(&cvsw.pooled,1,memory_order_relaxed);
    atomic_fetch_add_explicit(&cvsw.iterations,n,memory_order_relaxed);
    atomic_store_explicit(&cvsw.busy,0,memory_order_release);
    return YES;
}
/* r2: in block mode an apply below minN iterations runs inline on the caller (a woken helper arrives too late to help) */
static inline BOOL cvsw_inline(size_t n){
    if(!cvsw.block || cvsw.mode!=2 || n>=(size_t)cvsw.minN)return NO;
    atomic_fetch_add_explicit(&cvsw.inlined,1,memory_order_relaxed);return YES;
}
/* cvsw-pool-core-end */
#ifndef CVSW_HOST_TEST
typedef void (^cvsw_block_t)(size_t);
static void cvsw_block_tramp(void *ctx,size_t i){((__bridge cvsw_block_t)ctx)(i);}
static void cvsw_apply(size_t n,dispatch_queue_t q,cvsw_block_t blk){
    atomic_fetch_add_explicit(&cvsw.applies,1,memory_order_relaxed);
    if(cvsw.mode==1 || n==1 || cvsw_inline(n)){for(size_t i=0;i<n;i++)blk(i);return;}   /* dispatch_apply(1) runs inline too */
    if(cvsw_run(n,cvsw_block_tramp,(__bridge void *)blk))return;
    atomic_fetch_add_explicit(&cvsw.fallback,1,memory_order_relaxed);dispatch_apply(n,q,blk);
}
/* Exported for other DisplayHost modules (glass_cpu.c looks it up with dlsym(RTLD_MAIN_ONLY)): a parallel-for whose
 * iterations must be independent; runs inline on the caller when the pool is off or busy. Same results either way. */
__attribute__((visibility("default"))) void cv_sw_parallel(size_t n,void (*fn)(void *,size_t),void *ctx);
#endif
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
/* Pool configuration from the environment (cvsw_install; the host test calls it directly). Returns nonzero when a helper
 * could not be started. r2: FROSTLINE_SW_RASTER_WAIT=block (default when Linux futexes are present) or spin (the 4.37.11 pool). */
static long cvsw_env_long(const char *name,long dflt,long lo,long hi){
    const char *s=getenv(name);long v=s && *s?strtol(s,NULL,10):dflt;return v<lo?lo:v>hi?hi:v;
}
static uint64_t cvsw_spin_iters(uint64_t ns){   /* iterations of (load + yield) per ns, calibrated once */
    static uint64_t per;   /* iterations per ms */
    if(!per){uint64_t t0=cvsw_now();for(volatile unsigned i=0;i<200000;i++){(void)atomic_load_explicit(&cvsw.ctr,memory_order_acquire);cvsw_relax();}
        uint64_t dt=cvsw_now()-t0;if(!dt)dt=1;per=200000ull*1000000ull/dt;if(!per)per=1;}
    return per*ns/1000000ull;
}
static int cvsw_config(long cpus,int haveFutex){
    const char *w=getenv("FROSTLINE_SW_RASTER_WAIT"),*wk=getenv("FROSTLINE_SW_RASTER_WAKE");
    cvsw.wakeAll=wk && !strcmp(wk,"all");
    cvsw.block=haveFutex && !(w && !strcmp(w,"spin"));
    long spin=cvsw_env_long("FROSTLINE_SW_RASTER_SPIN_US",cvsw.block?0:(haveFutex?(cpus>1?300/(cpus-1):0):300),0,20000);
    cvsw.mode=2;cvsw.spinNS=(uint64_t)spin*1000ull;cvsw.helpers=(int)cpus-1;cvsw.budget=cvsw.helpers;
    cvsw.minN=cvsw.block?(int)cvsw_env_long("FROSTLINE_SW_RASTER_MIN_N",16,2,CVSW_MAXN):2;
    cvsw.callerSpinIters=cvsw_spin_iters((uint64_t)cvsw_env_long("FROSTLINE_SW_RASTER_CALLER_SPIN_US",50,0,20000)*1000ull);
    atomic_store(&cvsw.active,cvsw.helpers);{const char *rz=getenv("FROSTLINE_SW_RASTER_RESIZE");cvsw.resize=!rz || strcmp(rz,"0");}   /* P203 */
    cvsw.spinIters=cvsw_spin_iters(cvsw.spinNS);
    for(int i=0;i<cvsw.helpers;i++){pthread_t th;if(pthread_create(&th,NULL,cvsw_helper,NULL))return EAGAIN;pthread_detach(th);}
    return 0;
}
/* r2: set the active helper count (block mode wakes parked helpers it re-activates) */
static void cvsw_set_active(int want){
    while(cvsw.helpers<want){pthread_t th;if(pthread_create(&th,NULL,cvsw_helper,NULL))break;pthread_detach(th);cvsw.helpers++;}
    if(want>cvsw.helpers)want=cvsw.helpers;
    atomic_store_explicit(&cvsw.active,want,memory_order_seq_cst);
    if(cvsw.block){atomic_fetch_add_explicit(&cvsw.park,1,memory_order_seq_cst);cvsw.futex((int *)&cvsw.park,CVSW_FUTEX_WAKE_PRIVATE,64,NULL,NULL,0);}
}
#ifndef CVSW_HOST_TEST
/* canon4.15 P203: once a second, the active helper count follows host_info's avail_cpus (D110: this device's CPUs);
 * r2 block mode: never above the launch's budget */
static void cvsw_resize(void){
    if(cvsw.mode!=2 || !cvsw.resize)return;
    static uint64_t lastNS;uint64_t now=cvsw_now();if(lastNS && now-lastNS<1000000000ull)return;lastNS=now;
    host_basic_info_data_t hi;mach_msg_type_number_t n=HOST_BASIC_INFO_COUNT;mach_port_t h=mach_host_self();
    kern_return_t kr=host_info(h,HOST_BASIC_INFO,(host_info_t)&hi,&n);mach_port_deallocate(mach_task_self(),h);
    if(kr!=KERN_SUCCESS || hi.avail_cpus<1)return;
    int want=cvsw_resize_want((int)hi.avail_cpus,cvsw.budget,cvsw.block);
    int cur=atomic_load(&cvsw.active);if(want==cur)return;
    cvsw_set_active(want);want=atomic_load(&cvsw.active);
    fprintf(stderr,"MEASURED frostline-sw-raster resized active=%d (was %d) created=%d avail_cpus=%d provider=%d\n",want,cur,cvsw.helpers,hi.avail_cpus,getpid());
}
static void cvsw_stats(void){
    cvsw_resize();   /* P203 */
    if(!cvsw.mode && !cvsdf.slots)return;static uint64_t lastNS;static unsigned lines;uint64_t now=cvsw_now();
    if(!lastNS){lastNS=now;return;}if(now-lastNS<1000000000ull || lines>=4096)return;lastNS=now;lines++;
    cvsdf_stats_line();   /* L4-0071 */
    if(cvsw.mode)fprintf(stderr,"frostline-sw-raster mode=%s helpers=%d applies=%llu pooled=%llu fallback=%llu iterations=%llu wakes=%llu"
        " inlined=%llu helped=%llu caller_sleeps=%llu active=%d\n",
        cvsw.mode==1?"serial":"pool",cvsw.helpers,(unsigned long long)atomic_exchange(&cvsw.applies,0),
        (unsigned long long)atomic_exchange(&cvsw.pooled,0),(unsigned long long)atomic_exchange(&cvsw.fallback,0),
        (unsigned long long)atomic_exchange(&cvsw.iterations,0),(unsigned long long)atomic_exchange(&cvsw.wakes,0),
        (unsigned long long)atomic_exchange(&cvsw.inlined,0),
        (unsigned long long)atomic_exchange(&cvsw.helped,0),(unsigned long long)atomic_exchange(&cvsw.callerSleeps,0),
        atomic_load(&cvsw.active));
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
    if(m==2 && cvsw_config(cpus,cvsw.futex!=NULL)){cvsw.mode=0;return EAGAIN;}
    if(m==1){cvsw.mode=1;cvsw.helpers=0;}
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
    fprintf(stderr,"MEASURED frostline-sw-raster installed mode=%s helpers=%d wait=%s wake=%s spin_us=%llu spin_iters=%llu block=%d min_n=%d"
        " caller_spin_iters=%llu provider=%d\n",m==1?"serial":"pool",cvsw.helpers,cvsw.futex?"futex":"condvar",cvsw.wakeAll?"all":"needed",
        (unsigned long long)(cvsw.spinNS/1000),(unsigned long long)cvsw.spinIters,cvsw.block,cvsw.minN,
        (unsigned long long)cvsw.callerSpinIters,getpid());
    return 0;
}
#endif
