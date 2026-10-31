/* Actual separate workloop sync notes: native blocking, isolation and refusals. */
#include <errno.h>
#include <pthread.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <unistd.h>
struct event {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct event)==72,"actual kevent_qos ABI");
extern int kevent_id(uint64_t,const struct event*,int,struct event*,int,void*,size_t*,unsigned);
enum {WAIT=4,WAKE=8,END=0x20,DISCOVER=0x80,IGNORE_STALE=0x100,FILTER=-17};
static unsigned checks,failures;
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t serialno,label;};
extern int pthread_workqueue_setup(struct config*,size_t);
static _Atomic unsigned callbacks;
static uint64_t delivered_id;
static void wrong_k(void **p,int *n){(void)p;(void)n;_exit(80);}
static void wrong_q(unsigned long p){(void)p;_exit(81);}
static void delivered(uint64_t *id,void **p,int *n){
 delivered_id=*id;struct event *e=*p;e->flags=EV_DELETE;e->fflags=1;*n=1;atomic_fetch_add(&callbacks,1);
}
#define CHECK(name,ok) do {int actual=(ok);checks++;if(!actual)failures++;printf("workloop-sync-check %s %s\n",name,actual?"ok":"FAIL");}while(0)
static struct event note(uint64_t ident,unsigned command){return(struct event){.ident=ident,.filter=FILTER,.flags=EV_ADD|EV_DISABLE,.qos=0x8ff,.fflags=command};}
static int apply(uint64_t loop,struct event *e,int expected){struct event out={0};errno=0;int n=kevent_id(loop,e,1,&out,1,NULL,NULL,0x403);return expected?(n==1&&(out.flags&EV_ERROR)&&out.data==expected):(n==0);}
struct waiting {uint64_t loop,ident;_Atomic int entered,done;int result;};
static void *waiter(void *arg){struct waiting *w=arg;struct event e=note(w->ident,WAIT);atomic_store(&w->entered,1);w->result=apply(w->loop,&e,0);atomic_store(&w->done,1);return NULL;}
static int start(struct waiting *w,pthread_t *thread){if(pthread_create(thread,NULL,waiter,w))return 0;for(unsigned i=0;!atomic_load(&w->entered)&&i<1000;i++)usleep(1000);usleep(50000);return atomic_load(&w->entered);}
int main(int argc,char **argv){if(argc!=3)return 2;setbuf(stdout,NULL);struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;uint64_t seed=strtoull(argv[2],NULL,16)|0x100000000ULL;
 struct waiting a={.loop=seed,.ident=91};pthread_t ta;CHECK("start-native-waiter",start(&a,&ta));CHECK("really-blocked",!atomic_load(&a.done));struct event e=note(91,WAKE|END);CHECK("wake-existing",apply(seed,&e,0));CHECK("join-native-waiter",pthread_join(ta,NULL)==0);CHECK("native-wait-returned",a.result&&atomic_load(&a.done));
 e=note(91,WAIT);CHECK("foreign-waiter-refused",apply(seed,&e,EXDEV));e=note(91,WAKE);e.flags=EV_DELETE;CHECK("delete-woken",apply(seed,&e,0));CHECK("missing-delete-refused",apply(seed,&e,ENOENT));e.flags=EV_ADD|EV_DELETE;CHECK("soft-delete-missing",apply(seed,&e,0));
 e=note(92,WAKE);CHECK("wake-before-wait",apply(seed,&e,0));e=note(92,WAIT);CHECK("persistent-wake-no-lost-notification",apply(seed,&e,0));e.flags=EV_DELETE;CHECK("delete-prewoken",apply(seed,&e,0));
 struct waiting b={.loop=seed+1,.ident=93},c={.loop=seed+2,.ident=93};pthread_t tb,tc;CHECK("start-independent-a",start(&b,&tb));CHECK("start-independent-b",start(&c,&tc));e=note(93,WAKE);CHECK("wake-one-loop",apply(b.loop,&e,0));CHECK("join-one-loop",pthread_join(tb,NULL)==0&&b.result);CHECK("other-loop-still-blocked",!atomic_load(&c.done));e.flags=EV_DELETE;CHECK("delete-wakes-real-waiter",apply(c.loop,&e,0));CHECK("join-deleted-waiter",pthread_join(tc,NULL)==0&&c.result);e=note(93,WAKE);e.flags=EV_DELETE;CHECK("deleted-note-absent",apply(c.loop,&e,ENOENT));CHECK("delete-isolated-woken",apply(b.loop,&e,0));
 e=note(98,WAKE);CHECK("add-delete-enable-control-note",apply(seed,&e,0));e.flags=EV_DELETE|EV_ENABLE;CHECK("delete-overrides-enable",apply(seed,&e,0));e.flags=EV_ADD|EV_DELETE|EV_ENABLE;CHECK("soft-delete-overrides-enable",apply(seed,&e,0));e=note(98,WAKE);e.flags=EV_ADD|EV_ENABLE;CHECK("enabled-sync-note-still-refused",apply(seed,&e,EINVAL));
 _Alignas(8) uint64_t value=0x4242;e=note(94,WAKE);e.ext[1]=(uintptr_t)&value;e.ext[2]=UINT64_MAX;e.ext[3]=1;CHECK("stale-state-refused",apply(seed,&e,ESTALE));e.fflags|=IGNORE_STALE;CHECK("ignored-stale-no-update",apply(seed,&e,0));e=note(94,WAKE);e.flags=EV_DELETE;CHECK("stale-created-no-note",apply(seed,&e,ENOENT));
 e=note(95,WAKE);e.ext[1]=8;CHECK("unreadable-state-refused",apply(seed,&e,EFAULT));e=note(95,WAIT);e.flags=EV_ADD;CHECK("enabled-wait-refused",apply(seed,&e,EINVAL));e=note(seed,WAKE);CHECK("request-id-as-waiter-refused",apply(seed,&e,EINVAL));e=note(95,WAIT|END);CHECK("wait-end-invalid",apply(seed,&e,EINVAL));e=note(95,WAKE|DISCOVER);CHECK("owner-discovery-needs-state",apply(seed,&e,EINVAL));/* Bare SYNC_IPC on a name that is no right: filt_wlattach_sync_ipc ENOENT (0081). */
 e=note(95,0x80000000U);CHECK("sync-ipc-invalid-name-refused",apply(seed,&e,ENOENT));
 value=(uint64_t)pthread_mach_thread_np(pthread_self())&~3U;
 e=note(96,WAKE|DISCOVER);e.ext[1]=(uintptr_t)&value;e.ext[3]=value;
 CHECK("discover-real-main-owner",apply(seed,&e,0));
 struct event request=note(seed,1);request.flags=EV_ADD|EV_ENABLE;
 CHECK("enqueue-real-request-while-owned",apply(seed,&request,0));usleep(50000);
 CHECK("owner-blocks-async-callback",atomic_load(&callbacks)==0);
 e=note(96,WAKE|END);CHECK("real-owner-releases",apply(seed,&e,0));
 for(unsigned i=0;atomic_load(&callbacks)==0&&i<1000;i++)usleep(1000);
 CHECK("actual-callback-after-release",atomic_load(&callbacks)==1&&delivered_id==seed);
 e=note(96,WAKE);e.flags=EV_DELETE;CHECK("delete-owner-note",apply(seed,&e,0));
 mach_port_t ordinary=0;CHECK("real-ordinary-port",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&ordinary)==0&&mach_port_insert_right(mach_task_self(),ordinary,ordinary,MACH_MSG_TYPE_MAKE_SEND)==0);
 value=(uint64_t)ordinary&~3U;e=note(97,WAKE|DISCOVER);e.ext[1]=(uintptr_t)&value;e.ext[3]=value;
 CHECK("ordinary-port-is-not-thread-owner",apply(seed,&e,EOWNERDEAD));
 e=note(97,WAKE);e.flags=EV_DELETE;CHECK("bad-owner-created-no-note",apply(seed,&e,ENOENT));
 printf("workloop-sync-complete nonce=%s checks=%u failures=%u\n",argv[2],checks,failures);return failures?1:0;}
