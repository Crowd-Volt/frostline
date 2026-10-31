/* A Mach-port workloop event captured while another callback is active and
 * then removed by its client must never be delivered. Measured on h68
 * (app-h68-N-DNS-20261031T172831Z-7a28f5): a dispatch_mach reply
 * registration (mach.c:3277, EV_UDATA_SPECIFIC|EV_DISPATCH|EV_ONESHOT|
 * EV_VANISHED) was captured by the native pump while a thread-request callback
 * kept the workloop busy; the callback unregistered it with libdispatch's
 * workloop delete shape (_dispatch_unote_unregister_direct: EV_DELETE|
 * EV_ENABLE, DUU_MUST_SUCCEED), freed the unote, and the captured vanish
 * record (flags 0x390, darlingserver dtape_kqchan_mach_port_fill) was then
 * delivered: SIGSEGV in _dispatch_kevent_merge.
 *
 * Darwin (pinned kern_event.c) is the reference: EV_DELETE|EV_ENABLE drops the
 * knote with knote_drop, which dequeues any pending activation, so neither a
 * message nor a vanish activation of the removed knote is delivered, and
 * without MACH_RCV_MSG a message stays in the port. A live capture that is not
 * removed is delivered exactly once without EV_VANISHED. A genuine thread
 * request holds the callback busy while main posts or destroys and removes. */
#include <errno.h>
#include <mach/mach.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
struct event {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct event)==72,"actual qos event ABI");
extern int kevent_id(uint64_t,const struct event*,int,struct event*,int,void*,size_t*,unsigned);
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t serialno,label;};
extern int pthread_workqueue_setup(struct config*,size_t);
enum {WL_FILTER=-17,THREAD_REQUEST=1,UDATA_SPECIFIC=0x100,VANISHED=0x200,LOOP_FLAGS=0x403,APP_QOS=(int32_t)0x840008ff,
      REPLY_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|EV_ONESHOT|UDATA_SPECIFIC|VANISHED,
      CHANNEL_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC|VANISHED,
      UNREGISTER=EV_DELETE|EV_ENABLE|UDATA_SPECIFIC,CASES=4};
enum {MESSAGE,DESTROY};
struct kase {const char *name;uint16_t flags;int action,remove;};
static const struct kase cases[CASES]={
 {"reply-message-removed",REPLY_FLAGS,MESSAGE,1},
 {"reply-vanish-removed",REPLY_FLAGS,DESTROY,1},
 {"channel-message-removed",CHANNEL_FLAGS,MESSAGE,1},
 {"reply-message-live",REPLY_FLAGS,MESSAGE,0}};
static const char *nonce;static uint64_t loop,token;
static mach_port_t target[CASES];
static _Atomic int hold_gate,hold_active,hold_count,hold_timeout,deliveries[CASES],vanished[CASES],foreign;
static _Atomic unsigned last_flags[CASES];
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static mach_port_t new_port(void){
 mach_port_t p=MACH_PORT_NULL;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&p)||
    mach_port_insert_right(mach_task_self(),p,p,MACH_MSG_TYPE_MAKE_SEND))return MACH_PORT_NULL;
 return p;
}
static kern_return_t post(mach_port_t port,int id){
 mach_msg_header_t h={.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),.msgh_size=sizeof(h),.msgh_remote_port=port,.msgh_id=id};
 return mach_msg(&h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(h),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
}
static int still_queued(mach_port_t port,int id){
 struct {mach_msg_header_t h;mach_msg_max_trailer_t t;} m;memset(&m,0,sizeof(m));
 return mach_msg(&m.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(m),port,0,MACH_PORT_NULL)==KERN_SUCCESS&&m.h.msgh_id==id;
}
static struct event note(int c,uint16_t flags){
 return (struct event){.ident=target[c],.filter=EVFILT_MACHPORT,.flags=flags,.qos=APP_QOS,.udata=token|(0x40+c)};
}
static int change(struct event e){
 struct event out[4]={{0}};errno=0;int n=kevent_id(loop,&e,1,out,4,NULL,NULL,LOOP_FLAGS);
 if(n==0)return 0;
 if(n==1&&(out[0].flags&EV_ERROR)&&out[0].ident==e.ident)return (int)out[0].data;
 return -1;
}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;
 if(*id!=loop){atomic_fetch_add(&foreign,1);*n=0;return;}
 for(int i=0;i<*n;i++){
  if(e[i].filter==WL_FILTER&&e[i].fflags==THREAD_REQUEST&&e[i].ident==loop&&e[i].udata==(token^0x5a5a0001ULL)){
   /* The genuine busy callback: hold it while main acts, bounded. */
   atomic_store(&hold_active,1);
   for(unsigned k=0;k<20000&&atomic_load(&hold_gate);k++){sched_yield();usleep(250);}
   if(atomic_load(&hold_gate))atomic_store(&hold_timeout,1);
   atomic_store(&hold_active,0);atomic_fetch_add(&hold_count,1);
   continue;
  }
  printf("workloop-machport-capture-delivery nonce=%s ident=%llx flags=%x fflags=%x data=%lld udata=%llx ext=%llx,%llx\n",nonce,
   (unsigned long long)e[i].ident,e[i].flags,e[i].fflags,(long long)e[i].data,(unsigned long long)e[i].udata,
   (unsigned long long)e[i].ext[0],(unsigned long long)e[i].ext[1]);
  int matched=0;
  for(int c=0;c<CASES;c++)if(e[i].filter==EVFILT_MACHPORT&&e[i].ident==target[c]&&e[i].udata==(token|(0x40+c))){
   matched=1;atomic_fetch_add(&deliveries[c],1);atomic_store(&last_flags[c],e[i].flags);
   if(e[i].flags&VANISHED)atomic_fetch_add(&vanished[c],1);
  }
  if(!matched)atomic_fetch_add(&foreign,1);
 }
 *n=0;
}
static int hold_acquire(void){
 struct event request={.ident=loop,.filter=WL_FILTER,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=token^0x5a5a0001ULL,.fflags=THREAD_REQUEST};
 atomic_store(&hold_timeout,0);atomic_store(&hold_gate,1);
 if(change(request)){atomic_store(&hold_gate,0);return 0;}
 for(unsigned k=0;k<5000&&!atomic_load(&hold_active);k++)usleep(1000);
 if(!atomic_load(&hold_active)){atomic_store(&hold_gate,0);return 0;}
 return 1;
}
static int hold_release(void){
 atomic_store(&hold_gate,0);
 for(unsigned k=0;k<5000&&atomic_load(&hold_active);k++)usleep(1000);
 return !atomic_load(&hold_active)&&!atomic_load(&hold_timeout);
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(40);signal(SIGPIPE,SIG_IGN);
 token=strtoull(nonce,NULL,16)&~0xffULL;loop=(token>>8)|0x700000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 int removed_ok=0,stale=0,preserved=0,live_once=0;
 for(int c=0;c<CASES;c++){
  target[c]=new_port();if(!target[c])return 4;
  if(change(note(c,cases[c].flags)))return 10+c;
  if(!hold_acquire()){printf("workloop-machport-capture-hold-refused nonce=%s case=%s\n",nonce,cases[c].name);return 20+c;}
  /* While the thread-request callback is busy, the native pump captures the
   * real activation and waits for the workloop. */
  if(cases[c].action==MESSAGE){if(post(target[c],0x900+c)){hold_release();return 30+c;}}
  else if(mach_port_mod_refs(mach_task_self(),target[c],MACH_PORT_RIGHT_RECEIVE,-1)){hold_release();return 30+c;}
  usleep(300000);
  int removal=cases[c].remove?change(note(c,UNREGISTER)):0;
  int released=hold_release();
  usleep(600000);
  int queued=cases[c].action==MESSAGE?still_queued(target[c],0x900+c):-1;
  int count=atomic_load(&deliveries[c]);
  printf("workloop-machport-capture-case nonce=%s case=%s removal=%d released=%d deliveries=%d flags=%x vanished=%d message-still-queued=%d\n",
   nonce,cases[c].name,removal,released,count,atomic_load(&last_flags[c]),atomic_load(&vanished[c]),queued);
  if(!released)return 40+c;
  if(cases[c].remove){
   if(!removal)removed_ok++;
   if(count)stale++;
   if(queued==1)preserved++;
  }else{
   if(count==1&&!atomic_load(&vanished[c])&&queued==1)live_once=1;
   change(note(c,UNREGISTER));
  }
 }
 int ok=removed_ok==3&&!stale&&preserved==2&&live_once&&!atomic_load(&foreign)&&atomic_load(&hold_count)==CASES;
 if(!ok){printf("workloop-machport-capture-refused nonce=%s removed-ok=%d stale-deliveries=%d preserved=%d live-once=%d foreign=%d holds=%d\n",
  nonce,removed_ok,stale,preserved,live_once,atomic_load(&foreign),atomic_load(&hold_count));return 50;}
 printf("workloop-machport-capture-complete nonce=%s cases=4 removed=3 stale-deliveries=0 messages-preserved=2 live-delivered-once=1\n",nonce);
 return 0;
}
