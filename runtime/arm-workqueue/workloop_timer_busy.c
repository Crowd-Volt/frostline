/* Real busy-callback capture ordering: a native thread request holds a genuine
 * workloop callback busy while the real event pump captures a fired one-shot
 * timer (ident -253, flags 0x15, fflags 0x198) and waits in wl_deliver; main
 * then rearms or deletes the same live note before releasing the callback.
 * The captured old-udata record must never be delivered after a successful
 * rearm or deletion: only the new arm may expire, at its real new deadline. */
#include <errno.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <sched.h>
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
enum {WL_FILTER=-17,THREAD_REQUEST=1};
static const char *nonce;static uint64_t loop,token,hold_limit;static mach_timebase_info_data_t g_tb;
static _Atomic unsigned hold_gate,hold_active,hold_count,hold_timeout;
struct arm {_Atomic uint64_t udata,deadline,first_now;_Atomic unsigned delivered,early;};
static struct arm arms[8];
struct observation {int n,reported_errno,event_flags;long long event_error;uint64_t event_udata;int arena_ok;};
static struct observation g_obs;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void anomaly(const char *where,uint64_t id,struct event *e,int n){
 printf("timer-busy-anomaly nonce=%s where=%s id=%llx n=%d ident=%llx filter=%d flags=%x xflags=%x fflags=%x udata=%llx data=%lld\n",
  nonce,where,(unsigned long long)id,n,(unsigned long long)e->ident,e->filter,e->flags,e->xflags,e->fflags,(unsigned long long)e->udata,(long long)e->data);
}
static struct arm *find_arm(uint64_t udata){for(unsigned i=0;i<8;i++)if(atomic_load(&arms[i].udata)==udata)return &arms[i];return NULL;}
static struct arm *rearm_arm(uint64_t udata,uint64_t deadline){
 struct arm *a=find_arm(udata);
 if(!a)for(unsigned i=0;i<8;i++)if(!atomic_load(&arms[i].udata)){a=&arms[i];atomic_store(&a->udata,udata);break;}
 if(!a)return NULL;
 /* Published only while no delivery can run (the callback is held busy). */
 atomic_store(&a->delivered,0);atomic_store(&a->early,0);atomic_store(&a->first_now,0);
 atomic_store(&a->deadline,deadline);atomic_store(&a->udata,udata);return a;
}
static uint64_t ns(uint64_t nanoseconds){return (uint64_t)(((__uint128_t)nanoseconds*g_tb.denom)/g_tb.numer);}
static struct event timer_note(uint64_t udata){struct event t={.ident=(uint64_t)-253,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ENABLE|EV_ONESHOT,.qos=0x8ff,.udata=udata,.fflags=0x198,.ext={0,1000000}};return t;}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;
 for(int i=0;i<*n;i++){
  uint64_t now=mach_continuous_time();
  if(e[i].filter==WL_FILTER&&e[i].fflags==THREAD_REQUEST){
   /* Genuine thread-request delivery: this is the real callback we hold busy. */
   if(*id!=loop||e[i].ident!=loop||e[i].udata!=(token^0x5a5a0001ULL)||e[i].xflags||e[i].data
    ||(e[i].flags&(EV_ERROR|EV_EOF))){anomaly("request",*id,&e[i],*n);_exit(72);}
   unsigned index=atomic_load(&hold_count);
   printf("timer-busy-hold-entered nonce=%s index=%u now=%llx\n",nonce,index,(unsigned long long)now);
   atomic_store(&hold_active,1);
   /* Actual atomics plus native yield/wait keep this real callback genuinely
    * busy while the pump and main still run; the bound is finite. */
   uint64_t limit=now+hold_limit;
   while(atomic_load(&hold_gate)&&mach_continuous_time()<limit){sched_yield();usleep(250);}
   if(atomic_load(&hold_gate))atomic_store(&hold_timeout,1);
   printf("timer-busy-hold-exited nonce=%s index=%u timeout=%u now=%llx\n",nonce,index,atomic_load(&hold_timeout),(unsigned long long)mach_continuous_time());
   atomic_store(&hold_active,0);atomic_fetch_add(&hold_count,1);
  }else{
   /* Genuine bounded one-shot expiry only: an EV_ERROR/EV_EOF record with a
    * positive errno in data, stray xflags, or foreign note bits must not
    * masquerade as this timer's real deadline firing. */
   if(*id!=loop||e[i].filter!=EVFILT_TIMER||e[i].ident!=(uint64_t)-253
    ||(e[i].flags&(EV_ERROR|EV_EOF))||e[i].xflags||e[i].fflags!=0x198||e[i].data<1){anomaly("timer",*id,&e[i],*n);_exit(72);}
   struct arm *a=find_arm(e[i].udata);
   if(!a){anomaly("unknown-udata",*id,&e[i],*n);_exit(72);}
   uint64_t deadline=atomic_load(&a->deadline);
   int early=now<deadline;
   atomic_fetch_add(&a->delivered,1);
   if(early)atomic_store(&a->early,1);
   if(!atomic_load(&a->first_now))atomic_store(&a->first_now,now);
   printf("timer-busy-delivery nonce=%s udata=%llx flags=%x xflags=%x fflags=%x data=%lld arm-deadline=%llx now=%llx early=%d\n",
    nonce,(unsigned long long)e[i].udata,e[i].flags,e[i].xflags,e[i].fflags,(long long)e[i].data,(unsigned long long)deadline,(unsigned long long)now,early);
  }
 }
 *n=0;
}
static int apply_op(const char *op,struct event *e,int expect_error,int arena){
 struct event out[16]={{0}},saved=*e;_Alignas(16) unsigned char bytes[32768];
 memset(bytes,0x5a,sizeof(bytes));size_t left=sizeof(bytes);errno=0;
 int n=arena?kevent_id(loop,e,1,out,16,bytes,&left,0x20401):kevent_id(loop,e,1,out,16,NULL,NULL,0x403);
 g_obs.n=n;g_obs.reported_errno=errno;g_obs.event_error=n>0?(long long)out[0].data:0;
 g_obs.event_flags=n>0?(int)out[0].flags:0;g_obs.event_udata=n>0?out[0].udata:0;g_obs.arena_ok=1;
 if(arena){
  if(memcmp(e,&saved,sizeof(saved))||left!=sizeof(bytes))g_obs.arena_ok=0;
  for(size_t i=0;i<sizeof(bytes);i++)if(bytes[i]!=0x5a){g_obs.arena_ok=0;break;}
 }
 /* Control records must distinguish a successful change from an actual
  * observed error, and a refusal must be attributed to this exact request:
  * the error record repeats the note identity and udata, the request flags
  * with only EV_ERROR added, the refused note bits, and the bounded ext. */
 printf("timer-busy-change nonce=%s op=%s flags=%x udata=%llx n=%d errno=%d event_error=%lld arena-ok=%d\n",
  nonce,op,e->flags,(unsigned long long)e->udata,n,g_obs.reported_errno,g_obs.event_error,g_obs.arena_ok);
 if(!g_obs.arena_ok)return 0;
 return expect_error?(n==1&&(out[0].flags&EV_ERROR)&&out[0].data==expect_error
  &&out[0].ident==e->ident&&out[0].filter==e->filter&&out[0].udata==e->udata
  &&out[0].flags==(e->flags|EV_ERROR)&&out[0].fflags==e->fflags
  &&out[0].ext[0]==e->ext[0]&&out[0].ext[1]==e->ext[1]&&out[0].ext[2]==e->ext[2]&&out[0].ext[3]==e->ext[3]):(n==0);
}
static int hold_acquire(const char *op,struct event *request){
 atomic_store(&hold_timeout,0);atomic_store(&hold_active,0);atomic_store(&hold_gate,1);
 if(!apply_op(op,request,0,0)){
  printf("timer-busy-hold-refused nonce=%s op=%s n=%d errno=%d event_error=%lld\n",nonce,op,g_obs.n,g_obs.reported_errno,g_obs.event_error);
  atomic_store(&hold_gate,0);return 0;
 }
 uint64_t limit=mach_continuous_time()+hold_limit;
 while(!atomic_load(&hold_active)&&mach_continuous_time()<limit)usleep(1000);
 if(!atomic_load(&hold_active)){printf("timer-busy-hold-timeout nonce=%s op=%s\n",nonce,op);atomic_store(&hold_gate,0);return 0;}
 printf("timer-busy-hold-acquired nonce=%s op=%s index=%u\n",nonce,op,atomic_load(&hold_count));
 return 1;
}
static void hold_release(void){
 atomic_store(&hold_gate,0);
 uint64_t limit=mach_continuous_time()+hold_limit;
 while(atomic_load(&hold_active)&&mach_continuous_time()<limit)usleep(1000);
 printf("timer-busy-hold-released nonce=%s active=%u timeout=%u\n",nonce,atomic_load(&hold_active),atomic_load(&hold_timeout));
}
static struct arm *arm_timer(const char *op,struct event *t,uint64_t nanoseconds){
 struct arm *a=rearm_arm(t->udata,mach_continuous_time()+ns(nanoseconds));
 if(!a)return NULL;
 t->data=(int64_t)atomic_load(&a->deadline);
 return apply_op(op,t,0,1)?a:NULL;
}
static const char *verdict_name(int code){
 switch(code){
  case 0:return "ok";case 7:return "hold-precondition";case 8:return "arm-observed-error";case 9:return "arm-table-full";
  case 10:case 30:case 40:return "rearm-observed-error";case 11:return "stale-capture";case 12:return "missing-new-expiry";
  case 13:return "early-new-expiry";case 14:return "multiple-new-expiry";case 20:return "delete-observed-error";
  case 21:return "queued-fire-after-delete";case 31:return "same-udata-early-fire";case 32:return "same-udata-missing";
  case 33:return "same-udata-multiple";case 41:return "old-udata-delivered";case 42:return "missing-earlier-expiry";
  case 43:return "early-earlier-expiry";case 44:return "multiple-earlier-expiry";case 50:return "unrelated-delete-accepted";
  case 16:return "hold-selftimeout";
  default:return "unexpected";
 }
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);token=strtoull(nonce,NULL,16);loop=token|0x100000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 mach_port_t port=0;if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port))return 4;
 struct event seed={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_DISABLE|EV_DISPATCH|0x100,.qos=0x8ff,.udata=token,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)},seed_out={0};
 if(kevent_id(loop,&seed,1,&seed_out,1,NULL,NULL,0x403))return 5;
 if(mach_timebase_info(&g_tb)||!g_tb.numer||!g_tb.denom)return 6;
 hold_limit=ns(5000000000ULL);
 uint64_t hold=token^0x5a5a0001ULL,u1=token^0x5a5a1001ULL,u2=token^0x5a5a1002ULL,u3=token^0x5a5a1003ULL,u4=token^0x5a5a1004ULL,u5=token^0x5a5a1005ULL,u6=token^0x5a5a1006ULL;
 struct event request={.ident=loop,.filter=WL_FILTER,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=hold,.fflags=THREAD_REQUEST};
 int code[5]={0,0,0,0,0};
 /* Phase A: stale capture across a successful rearm. The real pump captures
  * the expired 50ms U1 one-shot while the callback is busy; a successful U2
  * rearm at a clearly later 400ms deadline must drop that captured record. */
 unsigned c1=0,c2=0;int rearm_a=0;
 if(hold_acquire("request-a",&request)){
  struct event t=timer_note(u1);struct arm *a1=arm_timer("arm-a",&t,50000000ULL);
  if(a1){
   usleep(300000);/* 250ms past the 50ms deadline: the pump has captured it */
   uint64_t d2=mach_continuous_time()+ns(400000000ULL);
   struct event r=timer_note(u2);r.data=(int64_t)d2;
   struct arm *a2=rearm_arm(u2,d2);
   rearm_a=a2?apply_op("rearm-a",&r,0,1):0;
   if(!rearm_a&&g_obs.n==1&&!(g_obs.event_flags&EV_ERROR)&&g_obs.event_udata==u1)
    printf("timer-busy-capture-race nonce=%s where=rearm-a\n",nonce);
   hold_release();usleep(900000);
   c1=atomic_load(&a1->delivered);c2=a2?atomic_load(&a2->delivered):0;
   if(atomic_load(&hold_timeout))code[0]=16;
   else if(!rearm_a)code[0]=10;
   else if(c1){code[0]=11;printf("timer-busy-stale-capture nonce=%s phase=a old-udata=%llx rearm-ok=1 new-delivered=%u\n",nonce,(unsigned long long)u1,c2);}
   else if(!c2)code[0]=12;
   else if(atomic_load(&a2->early))code[0]=13;
   else if(c2>1)code[0]=14;
  }else{code[0]=8;hold_release();}
 }else code[0]=7;
 printf("timer-busy-phase-a nonce=%s verdict=%s u1-delivered=%u u2-delivered=%u rearm-ok=%d\n",nonce,verdict_name(code[0]),c1,c2,rearm_a);
 /* Phase B: captured pending cancellation. The expired 50ms U3 one-shot is
  * captured while the callback is busy; deleting the live note must cancel
  * the queued fire, so no timer callback may run after the release. */
 unsigned c3=0;int deleted_b=0;
 if(hold_acquire("request-b",&request)){
  struct event t=timer_note(u3);struct arm *a3=arm_timer("arm-b",&t,50000000ULL);
  if(a3){
   usleep(300000);
   struct event d=t;d.flags=EV_DELETE;d.fflags=0;d.data=0;memset(d.ext,0,sizeof(d.ext));
   deleted_b=apply_op("delete-b",&d,0,1);
   hold_release();usleep(400000);
   c3=atomic_load(&a3->delivered);
   if(atomic_load(&hold_timeout))code[1]=16;
   else if(c3){code[1]=deleted_b?21:20;printf("timer-busy-queued-fire nonce=%s phase=b udata=%llx delete-ok=%d\n",nonce,(unsigned long long)u3,deleted_b);}
   else if(!deleted_b)code[1]=20;
  }else{code[1]=8;hold_release();}
 }else code[1]=7;
 printf("timer-busy-phase-b nonce=%s verdict=%s u3-delivered=%u delete-ok=%d\n",nonce,verdict_name(code[1]),c3,deleted_b);
 /* Phase C: same-udata rearm must not early-fire. The captured U4 record
  * carries the same udata as the rearm, so only its timing relative to the
  * clearly later 400ms new deadline separates a stale capture from the real
  * expiry. */
 unsigned c4=0,e4=0;int rearm_c=0;
 if(hold_acquire("request-c",&request)){
  struct event t=timer_note(u4);struct arm *a4=arm_timer("arm-c",&t,50000000ULL);
  if(a4){
   usleep(300000);
   uint64_t d4=mach_continuous_time()+ns(400000000ULL);
   struct event r=timer_note(u4);r.data=(int64_t)d4;
   rearm_c=rearm_arm(u4,d4)&&apply_op("rearm-c",&r,0,1);
   hold_release();usleep(850000);
   c4=atomic_load(&a4->delivered);e4=atomic_load(&a4->early);
   if(atomic_load(&hold_timeout))code[2]=16;
   else if(!rearm_c)code[2]=30;
   else if(e4){code[2]=31;printf("timer-busy-early-fire nonce=%s phase=c udata=%llx new-deadline=%llx\n",nonce,(unsigned long long)u4,(unsigned long long)d4);}
   else if(!c4)code[2]=32;
   else if(c4>1)code[2]=33;
  }else{code[2]=8;hold_release();}
 }else code[2]=7;
 printf("timer-busy-phase-c nonce=%s verdict=%s u4-delivered=%u early=%u rearm-ok=%d\n",nonce,verdict_name(code[2]),c4,e4,rearm_c);
 /* Phase D: earlier-deadline rearm while busy. Nothing is captured yet (the
  * 400ms U5 arm has not expired), so rearming the same ident to a clearly
  * earlier 60ms U6 deadline must fire exactly once, with the new udata. */
 unsigned c5=0,c6=0;int rearm_d=0;
 if(hold_acquire("request-d",&request)){
  struct event t=timer_note(u5);struct arm *a5=arm_timer("arm-d",&t,400000000ULL);
  if(a5){
   usleep(120000);
   uint64_t d6=mach_continuous_time()+ns(60000000ULL);
   struct event r=timer_note(u6);r.data=(int64_t)d6;
   struct arm *a6=rearm_arm(u6,d6);
   rearm_d=a6?apply_op("rearm-d",&r,0,1):0;
   hold_release();usleep(500000);
   c5=atomic_load(&a5->delivered);c6=a6?atomic_load(&a6->delivered):0;
   if(atomic_load(&hold_timeout))code[3]=16;
   else if(!rearm_d)code[3]=40;
   else if(c5){code[3]=41;printf("timer-busy-old-udata nonce=%s phase=d udata=%llx\n",nonce,(unsigned long long)u5);}
   else if(!c6)code[3]=42;
   else if(a6&&atomic_load(&a6->early))code[3]=43;
   else if(c6>1)code[3]=44;
  }else{code[3]=8;hold_release();}
 }else code[3]=7;
 printf("timer-busy-phase-d nonce=%s verdict=%s u5-delivered=%u u6-delivered=%u rearm-ok=%d\n",nonce,verdict_name(code[3]),c5,c6,rearm_d);
 /* A delete for a note that was never registered must remain refused. */
 struct event missing={.ident=(uint64_t)-250,.filter=EVFILT_TIMER,.flags=EV_DELETE,.qos=0x8ff,.udata=token};
 if(!apply_op("delete-missing",&missing,ENOENT,1))code[4]=50;
 printf("timer-busy-phase-e nonce=%s verdict=%s\n",nonce,verdict_name(code[4]));
 int first=0;for(int i=0;i<5;i++)if(code[i]&&!first)first=code[i];
 printf("timer-busy-verdict nonce=%s phase-a=%s phase-b=%s phase-c=%s phase-d=%s unrelated-delete=%s holds=%u\n",
  nonce,verdict_name(code[0]),verdict_name(code[1]),verdict_name(code[2]),verdict_name(code[3]),verdict_name(code[4]),atomic_load(&hold_count));
 if(first){printf("timer-busy-fail nonce=%s first=%d\n",nonce,first);return first;}
 printf("timer-busy-complete nonce=%s holds=4 stale-capture=0 pending-cancel=1 same-udata-early-fire=0 earlier-deadline-rearm=1 unrelated-delete-refused=1\n",nonce);
 return 0;
}
