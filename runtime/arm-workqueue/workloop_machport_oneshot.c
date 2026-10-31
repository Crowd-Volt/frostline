/* Delivery of libdispatch's dispatch_mach reply registration shape
 * (mach.c:3277: EV_UDATA_SPECIFIC|EV_DISPATCH|EV_ONESHOT|EV_VANISHED, no
 * MACH_RCV_MSG) on a workloop. Darwin is the reference: the requested
 * EV_VANISHED is stripped at registration and is only reported for a vanished
 * knote; an EV_ONESHOT knote is delivered exactly once and dropped, so a later
 * delete is ENOENT; without MACH_RCV_MSG the message stays queued. Case
 * "idle" fires with no callback active; case "captured" fires while another
 * callback keeps the workloop active, so the native pump must hold it; case
 * "destroyed" destroys the port after its single delivery. The h68
 * app crash (_dispatch_kevent_merge on a freed reply unote, event flags 0x390)
 * is the motivating observation; this control records the delivered flags and
 * counts. No UI/QoS/Darwin-parity credit. */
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
      CHANNEL_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC|VANISHED,REMOVE=EV_DELETE|UDATA_SPECIFIC};
static const char *nonce;static uint64_t loop,token;
static mach_port_t trigger,idle_port,captured_port,destroyed_port;
static _Atomic int idle_count,captured_count,destroyed_count,trigger_count,vanished_flag,foreign,posted_inside;
static _Atomic unsigned idle_flags,captured_flags;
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
  printf("workloop-machport-oneshot-delivery nonce=%s ident=%llx flags=%x fflags=%x data=%lld udata=%llx ext=%llx,%llx\n",nonce,
   (unsigned long long)e[i].ident,e[i].flags,e[i].fflags,(long long)e[i].data,(unsigned long long)e[i].udata,
   (unsigned long long)e[i].ext[0],(unsigned long long)e[i].ext[1]);
  if(e[i].flags&VANISHED)atomic_fetch_add(&vanished_flag,1);
  if(e[i].ident==idle_port&&e[i].udata==(token|0x31)){atomic_fetch_add(&idle_count,1);atomic_store(&idle_flags,e[i].flags);}
  if(e[i].ident==captured_port&&e[i].udata==(token|0x32)){atomic_fetch_add(&captured_count,1);atomic_store(&captured_flags,e[i].flags);}
  if(e[i].ident==destroyed_port&&e[i].udata==(token|0x33))atomic_fetch_add(&destroyed_count,1);
  if(e[i].ident==trigger&&e[i].udata==(token|0x30)&&!atomic_exchange(&trigger_count,1)){
   if(!post(captured_port,0x802)){atomic_store(&posted_inside,1);usleep(300000);}
  }
 }
 *n=0;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(25);signal(SIGPIPE,SIG_IGN);
 token=strtoull(nonce,NULL,16)&~0xffULL;loop=(token>>8)|0x600000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 trigger=new_port();idle_port=new_port();captured_port=new_port();destroyed_port=new_port();if(!trigger||!idle_port||!captured_port||!destroyed_port)return 4;
 /* idle */
 if(change(note(idle_port,REPLY_FLAGS,0x31)))return 10;
 if(post(idle_port,0x801))return 11;
 usleep(600000);
 int idle_delete=change(note(idle_port,REMOVE,0x31));int idle_queued=still_queued(idle_port,0x801);
 printf("workloop-machport-oneshot-case nonce=%s case=idle deliveries=%d flags=%x delete=%d message-still-queued=%d\n",nonce,
  atomic_load(&idle_count),atomic_load(&idle_flags),idle_delete,idle_queued);
 /* captured while another callback is active */
 if(change(note(captured_port,REPLY_FLAGS,0x32))||change(note(trigger,CHANNEL_FLAGS,0x30)))return 12;
 if(post(trigger,0x800))return 13;
 usleep(1200000);
 int captured_delete=change(note(captured_port,REMOVE,0x32));int captured_queued=still_queued(captured_port,0x802);
 printf("workloop-machport-oneshot-case nonce=%s case=captured posted-inside=%d deliveries=%d flags=%x delete=%d message-still-queued=%d\n",nonce,
  atomic_load(&posted_inside),atomic_load(&captured_count),atomic_load(&captured_flags),captured_delete,captured_queued);
 change(note(trigger,REMOVE,0x30));
 /* destroyed: after its single delivery the reply port is destroyed, as
  * libdispatch does with a consumed reply port; nothing may follow. */
 if(change(note(destroyed_port,REPLY_FLAGS,0x33)))return 14;
 if(post(destroyed_port,0x803))return 15;
 for(unsigned i=0;i<2000&&!atomic_load(&destroyed_count);i++)usleep(1000);
 if(mach_port_mod_refs(mach_task_self(),destroyed_port,MACH_PORT_RIGHT_RECEIVE,-1))return 16;
 usleep(600000);
 printf("workloop-machport-oneshot-case nonce=%s case=destroyed deliveries=%d vanished-flag-deliveries=%d\n",nonce,
  atomic_load(&destroyed_count),atomic_load(&vanished_flag));
 int ok=atomic_load(&destroyed_count)==1&&atomic_load(&idle_count)==1&&atomic_load(&captured_count)==1&&atomic_load(&posted_inside)&&!atomic_load(&vanished_flag)&&
  idle_delete==ENOENT&&captured_delete==ENOENT&&idle_queued&&captured_queued&&!atomic_load(&foreign);
 if(!ok){printf("workloop-machport-oneshot-refused nonce=%s vanished-flag-deliveries=%d\n",nonce,atomic_load(&vanished_flag));return 20;}
 printf("workloop-machport-oneshot-complete nonce=%s cases=3 delivered-once=3 vanished-flag=0 delete-after-delivery-enoent=2 messages-preserved=2\n",nonce);
 return 0;
}
