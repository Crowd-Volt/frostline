/* Exact timer/data-arena shape measured from the real app's kevent_id call. */
#include <errno.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <pthread.h>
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
static const char *nonce;static uint64_t loop,token;static _Atomic unsigned deliveries;static _Atomic uint64_t deadline;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;uint64_t now=mach_continuous_time();
 /* Genuine bounded one-shot expiry only: an EV_ERROR/EV_EOF record with a
  * positive errno in data, stray xflags, or foreign note bits must not
  * masquerade as this timer's real deadline firing. */
 if(*id!=loop||*n!=1||e->filter!=EVFILT_TIMER||e->ident!=(uint64_t)-253||e->udata!=token||e->data<1||now<atomic_load(&deadline)
  ||(e->flags&(EV_ERROR|EV_EOF))||e->xflags||e->fflags!=0x198)_exit(72);
 printf("native-timer-delivery nonce=%s id=%llx filter=%d flags=%x xflags=%x fflags=%x count=%lld deadline=%llx now=%llx\n",nonce,(unsigned long long)*id,e->filter,e->flags,e->xflags,e->fflags,(long long)e->data,(unsigned long long)atomic_load(&deadline),(unsigned long long)now);fflush(stdout);*n=0;atomic_fetch_add(&deliveries,1);
}
static int apply(struct event *e,int error){
 struct event out[16]={{0}},saved=*e;_Alignas(16) unsigned char bytes[32768];memset(bytes,0x5a,sizeof(bytes));size_t left=sizeof(bytes);errno=0;
 int n=kevent_id(loop,e,1,out,16,bytes,&left,0x20401);int result=errno;
 printf("native-timer-change nonce=%s flags=%x fflags=%x n=%d errno=%d event_error=%lld remaining=%zu\n",nonce,e->flags,e->fflags,n,result,n>0?(long long)out[0].data:0,left);
 if(memcmp(e,&saved,sizeof(saved))||left!=sizeof(bytes))return 0;
 for(size_t i=0;i<sizeof(bytes);i++)if(bytes[i]!=0x5a)return 0;
 /* A refused direct change must be attributed to this exact request: the
  * error record repeats the note identity and udata, the request flags with
  * only EV_ERROR added, the refused note bits, and the bounded timer ext
  * (leeway in ext[1], zeros the contract requires elsewhere). */
 return error?(n==1&&(out[0].flags&EV_ERROR)&&out[0].data==error
  &&out[0].ident==e->ident&&out[0].filter==e->filter&&out[0].udata==e->udata
  &&out[0].flags==(e->flags|EV_ERROR)&&out[0].fflags==e->fflags
  &&out[0].ext[0]==e->ext[0]&&out[0].ext[1]==e->ext[1]&&out[0].ext[2]==e->ext[2]&&out[0].ext[3]==e->ext[3]):(n==0);
}
static int wait_count(unsigned count){for(unsigned i=0;i<2000&&atomic_load(&deliveries)<count;i++)usleep(1000);return atomic_load(&deliveries)==count;}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);token=strtoull(nonce,NULL,16);loop=token|0x100000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 mach_port_t port=0;if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port))return 4;
 struct event seed={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_DISABLE|EV_DISPATCH|0x100,.qos=0x8ff,.udata=token,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)},out={0};
 if(kevent_id(loop,&seed,1,&out,1,NULL,NULL,0x403))return 5;
 mach_timebase_info_data_t tb;if(mach_timebase_info(&tb)||!tb.numer||!tb.denom)return 6;
 uint64_t ticks=(uint64_t)(((__uint128_t)100000000*tb.denom)/tb.numer);
 struct event timer={.ident=(uint64_t)-253,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ENABLE|EV_ONESHOT,.qos=0x8ff,.udata=token,.fflags=0x198,.ext={0,5000000}};
 atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);
 if(!apply(&timer,0))return 7;
 if(!wait_count(1))return 8;
 /* A second actual expiry exercises automatic oneshot deletion + rearm. */
 atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);
 struct event bad=timer;bad.fflags|=0x80000000U;
 if(!apply(&bad,ENOTSUP))return 9;
 if(!apply(&timer,0)||!wait_count(2))return 10;
 /* A live timerfd cannot switch clock domains: refusal keeps its deadline. */
 atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);
 if(!apply(&timer,0))return 14;
 struct event domain=timer;domain.fflags^=NOTE_MACH_CONTINUOUS_TIME;
 if(!apply(&domain,ENOTSUP)||!wait_count(3))return 15;
 /* Cancellation must prevent the pending real clock deadline from firing. */
 atomic_store(&deadline,mach_continuous_time()+ticks*3);timer.data=(int64_t)atomic_load(&deadline);
 if(!apply(&timer,0))return 11;
 struct event cancel=timer;cancel.flags=EV_DELETE;cancel.fflags=0;cancel.data=0;memset(cancel.ext,0,sizeof(cancel.ext));
 if(!apply(&cancel,0))return 12;
 usleep(400000);if(atomic_load(&deliveries)!=3)return 13;
 printf("native-timer-complete nonce=%s real-expiries=3 rearm=1 unknown-modifier-refused=1 cancel-no-event=1 data-arena-unchanged=1\n",nonce);return 0;
}
