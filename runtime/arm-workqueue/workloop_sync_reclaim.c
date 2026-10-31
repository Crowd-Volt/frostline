/* Genuine direct-kevent regression for the final-sync-reference leak.
 * All requests stay disabled. No dispatcher callback is expected.
 * A: 1100 distinct request -> sync wake -> delete request -> delete sync cycles.
 * B: delete a request while its separate real synchronous waiter is blocked,
 *    then delete the sync note and join the waiter.
 * C: retain 1024 disabled requests at once, then delete them. This detects even
 *    one leaked record from B. No native/backend/parity success is presumed. */
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

struct event {
    uint64_t ident; int16_t filter; uint16_t flags; int32_t qos;
    uint64_t udata; uint32_t fflags,xflags; int64_t data; uint64_t ext[4];
};
_Static_assert(sizeof(struct event)==72,"kevent_qos ABI");
extern int kevent_id(uint64_t,const struct event *,int,struct event *,int,void *,size_t *,unsigned);
struct config {
    uint32_t flags,version;
    void (*kevent_cb)(void **,int *);
    void (*workloop_cb)(uint64_t *,void **,int *);
    void (*workq_cb)(unsigned long);
    uint64_t serialno,label;
};
extern int pthread_workqueue_setup(struct config *,size_t);
enum { REQUEST=1, WAIT=4, WAKE=8, FILTER=-17, CYCLES=1100, CAPACITY=1024 };
static const char *nonce;
static uint64_t base;
static void wrong_k(void **p,int *n){(void)p;(void)n;_exit(80);}
static void wrong_w(uint64_t *id,void **p,int *n){(void)id;(void)p;(void)n;_exit(81);}
static void wrong_q(unsigned long q){(void)q;_exit(82);}
static struct event note(uint64_t ident,unsigned command,unsigned flags) {
    return (struct event){.ident=ident,.filter=FILTER,.flags=flags,
        .qos=0x8ff,.udata=ident^base,.fflags=command};
}
static int apply(uint64_t loop,struct event change,int expected,const char *phase,unsigned index,const char *op) {
    struct event saved=change,out={0};errno=0;
    int n=kevent_id(loop,&change,1,&out,1,NULL,NULL,0x403),error=errno;
    int unchanged=!memcmp(&saved,&change,sizeof(change));
    int attributed=n==1&&out.ident==saved.ident&&out.filter==saved.filter&&
        out.flags==(saved.flags|EV_ERROR)&&out.qos==saved.qos&&out.udata==saved.udata&&
        out.fflags==saved.fflags&&out.xflags==saved.xflags&&out.data==expected&&
        !memcmp(out.ext,saved.ext,sizeof(out.ext));
    int ok=unchanged&&!error&&(expected?attributed:n==0);
    if(!ok)printf("sync-reclaim-refusal nonce=%s phase=%s index=%u op=%s id=%llx n=%d errno=%d expected=%d event_error=%lld input_unchanged=%d\n",
        nonce,phase,index,op,(unsigned long long)loop,n,error,expected,(long long)out.data,unchanged);
    return ok;
}
struct wait_state { uint64_t loop,ident; _Atomic int entered,done; int result; };
static void *waiter(void *arg) {
    struct wait_state *w=arg;atomic_store(&w->entered,1);
    w->result=apply(w->loop,note(w->ident,WAIT,EV_ADD|EV_DISABLE),0,"blocked",0,"wait");
    atomic_store(&w->done,1);return NULL;
}
int main(int argc,char **argv) {
    if(argc!=3)return 2;
    nonce=argv[2];if(strlen(nonce)!=16||strspn(nonce,"0123456789abcdef")!=16)return 3;
    setbuf(stdout,NULL);alarm(28);
    base=(strtoull(nonce,NULL,16)&0x0000ffffff000000ULL)|0x100000000ULL;
    struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=wrong_w,.workq_cb=wrong_q};
    if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 4;
    for(unsigned i=0;i<CYCLES;i++) {
        uint64_t id=base+i+1,sync=id^0x8000000000000000ULL;
        if(!apply(id,note(id,REQUEST,EV_ADD|EV_DISABLE),0,"prewoken",i,"add-request"))return 10;
        if(!apply(id,note(sync,WAKE,EV_ADD|EV_DISABLE),0,"prewoken",i,"add-sync"))return 11;
        if(!apply(id,note(id,REQUEST,EV_DELETE),0,"prewoken",i,"delete-request"))return 12;
        if(!apply(id,note(sync,WAKE,EV_DELETE),0,"prewoken",i,"delete-sync"))return 13;
        if(!apply(id,note(sync,WAKE,EV_DELETE),ENOENT,"prewoken",i,"missing-sync"))return 14;
    }
    printf("sync-reclaim-phase nonce=%s phase=prewoken distinct=%d completed=1\n",nonce,CYCLES);

    struct wait_state w={.loop=base+0x10000,.ident=base+0x20000};pthread_t thread;
    if(!apply(w.loop,note(w.loop,REQUEST,EV_ADD|EV_DISABLE),0,"blocked",0,"add-request"))return 20;
    if(pthread_create(&thread,NULL,waiter,&w))return 21;
    for(unsigned n=0;n<1000&&!atomic_load(&w.entered);n++)usleep(1000);
    if(!atomic_load(&w.entered))return 22;
    usleep(50000);
    if(atomic_load(&w.done))return 23;
    if(!apply(w.loop,note(w.loop,REQUEST,EV_DELETE),0,"blocked",0,"delete-request"))return 24;
    /* Success requires the wait registration really existed: a scheduling race
     * before its insertion gives ENOENT and fails, never a false green. */
    if(!apply(w.loop,note(w.ident,WAKE,EV_DELETE),0,"blocked",0,"delete-sync"))return 25;
    if(pthread_join(thread,NULL)||!atomic_load(&w.done)||!w.result)return 26;
    if(!apply(w.loop,note(w.ident,WAKE,EV_DELETE),ENOENT,"blocked",0,"missing-sync"))return 27;
    printf("sync-reclaim-phase nonce=%s phase=blocked deleted-waiter-returned=1 completed=1\n",nonce);

    for(unsigned i=0;i<CAPACITY;i++) {
        uint64_t id=base+0x40000+i;
        if(!apply(id,note(id,REQUEST,EV_ADD|EV_DISABLE),0,"capacity",i,"add-retained"))return 30;
    }
    for(unsigned i=0;i<CAPACITY;i++) {
        uint64_t id=base+0x40000+i;
        if(!apply(id,note(id,REQUEST,EV_DELETE),0,"capacity",i,"delete-retained"))return 31;
    }
    printf("sync-reclaim-phase nonce=%s phase=capacity simultaneously-retained=%d deleted=%d completed=1\n",nonce,CAPACITY,CAPACITY);
    printf("sync-reclaim-complete nonce=%s prewoken=1100 blocked=1 capacity=1024 callbacks=0\n",nonce);
    return 0;
}
