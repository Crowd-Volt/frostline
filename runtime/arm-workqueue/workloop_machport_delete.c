/* A Mach-port workloop registration deleted while its event is pending must
 * never be delivered afterwards. Measured on h68 (app-h68-N-DNS-20261031T172831Z
 * -7a28f5): libdispatch's dispatch_mach reply registration (mach.c:3277,
 * EV_UDATA_SPECIFIC|EV_DISPATCH|EV_ONESHOT|EV_VANISHED) was deleted during a
 * workloop callback, _dispatch_kq_unote_update treats every delete result but
 * EINPROGRESS as unregistered (event_kevent.c:1055) and frees the unote, and
 * the event captured before the delete was delivered anyway: SIGSEGV in
 * _dispatch_kevent_merge on the freed unote.
 *
 * Darwin is the reference: a pending knote activation is dropped with the
 * knote (knote_drop), an unprocessed EV_ONESHOT knote still exists so its
 * delete succeeds, and without MACH_RCV_MSG the message stays in the port.
 * Each case: a trigger port's event opens a callback; inside it a message is
 * sent to the target port, the native pump is given time to capture it while
 * the callback is still active, then the target registration is deleted. */
#include <errno.h>
#include <mach/mach.h>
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
enum {UDATA_SPECIFIC=0x100,VANISHED=0x200,LOOP_FLAGS=0x403,APP_QOS=(int32_t)0x840008ff,
      REPLY_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|EV_ONESHOT|UDATA_SPECIFIC|VANISHED,
      CHANNEL_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC|VANISHED,
      REMOVE=EV_DELETE|UDATA_SPECIFIC,CASES=2};
static const char *nonce;static uint64_t loop,token;
static mach_port_t trigger[CASES],target[CASES];
static const uint16_t target_flags[CASES]={REPLY_FLAGS,CHANNEL_FLAGS};
static const char *names[CASES]={"reply-oneshot","channel-dispatch"};
static _Atomic int phase=-1,delete_result[CASES],triggered[CASES],stale[CASES],foreign;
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
static struct event note(mach_port_t port,uint16_t flags,uint64_t tag){
 return (struct event){.ident=port,.filter=EVFILT_MACHPORT,.flags=flags,.qos=APP_QOS,.udata=token|tag};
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
  printf("workloop-machport-delete-delivery nonce=%s ident=%llx flags=%x udata=%llx\n",nonce,
   (unsigned long long)e[i].ident,e[i].flags,(unsigned long long)e[i].udata);
  for(int c=0;c<CASES;c++){
   if(e[i].ident==target[c]&&e[i].udata==(token|(0x20+c)))atomic_fetch_add(&stale[c],1);
   if(e[i].ident==trigger[c]&&e[i].udata==(token|(0x10+c))&&atomic_load(&phase)==c&&!atomic_load(&triggered[c])){
    atomic_store(&triggered[c],1);
    /* Still inside the callback: the target message arrives and the pump
     * captures it while this callback keeps the workloop active. */
    if(post(target[c],0x700+c)){atomic_store(&delete_result[c],-2);continue;}
    usleep(300000);
    atomic_store(&delete_result[c],change(note(target[c],REMOVE,0x20+c)));
   }
  }
 }
 *n=0;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(25);signal(SIGPIPE,SIG_IGN);
 token=strtoull(nonce,NULL,16)&~0xffULL;loop=(token>>8)|0x500000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 for(int c=0;c<CASES;c++){
  trigger[c]=new_port();target[c]=new_port();if(!trigger[c]||!target[c])return 4;
  atomic_store(&delete_result[c],-3);
  if(change(note(target[c],target_flags[c],0x20+c))||change(note(trigger[c],CHANNEL_FLAGS,0x10+c)))return 10+c;
  atomic_store(&phase,c);
  if(post(trigger[c],0x600+c))return 12+c;
  for(unsigned i=0;i<2000&&!atomic_load(&triggered[c]);i++)usleep(1000);
  for(unsigned i=0;i<2000&&atomic_load(&delete_result[c])==-3;i++)usleep(1000);
  usleep(500000);
  int queued=still_queued(target[c],0x700+c);
  printf("workloop-machport-delete-case nonce=%s case=%s triggered=%d delete=%d stale-deliveries=%d message-still-queued=%d\n",
   nonce,names[c],atomic_load(&triggered[c]),atomic_load(&delete_result[c]),atomic_load(&stale[c]),queued);
  if(!atomic_load(&triggered[c])||atomic_load(&delete_result[c])!=0||atomic_load(&stale[c])||!queued)return 20+c;
  if(change(note(trigger[c],REMOVE,0x10+c)))return 30+c;
 }
 if(atomic_load(&foreign))return 40;
 printf("workloop-machport-delete-complete nonce=%s cases=2 delete-succeeded=2 stale-deliveries=0 messages-preserved=2\n",nonce);
 return 0;
}
