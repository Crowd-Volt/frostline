/* Ordinary timer updates replace udata; udata-specific multiplexing is separate. */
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
static const char *nonce;static uint64_t loop;static _Atomic uint64_t expected,deadline;static _Atomic unsigned deliveries;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;uint64_t now=mach_continuous_time();
 /* Genuine bounded one-shot expiry only: an EV_ERROR/EV_EOF record with a
  * positive errno in data, stray xflags, or foreign note bits must not
  * masquerade as this timer's real deadline firing. */
 if(*id!=loop||*n!=1||e->filter!=EVFILT_TIMER||e->ident!=(uint64_t)-253||e->udata!=atomic_load(&expected)||e->data<1||now<atomic_load(&deadline)
  ||(e->flags&(EV_ERROR|EV_EOF))||e->xflags||e->fflags!=0x198)_exit(72);
 printf("timer-rebind-delivery nonce=%s udata=%llx flags=%x xflags=%x fflags=%x deadline=%llx now=%llx\n",nonce,(unsigned long long)e->udata,e->flags,e->xflags,e->fflags,(unsigned long long)atomic_load(&deadline),(unsigned long long)now);fflush(stdout);*n=0;atomic_fetch_add(&deliveries,1);
}
static int apply(struct event *e,int error){
 struct event out[16]={{0}},saved=*e;_Alignas(16) unsigned char bytes[32768];memset(bytes,0x5a,sizeof(bytes));size_t left=sizeof(bytes);errno=0;
 int n=kevent_id(loop,e,1,out,16,bytes,&left,0x20401);
 printf("timer-rebind-change nonce=%s flags=%x udata=%llx n=%d errno=%d event_error=%lld\n",nonce,e->flags,(unsigned long long)e->udata,n,errno,n>0?(long long)out[0].data:0);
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
static int wait_count(unsigned n){for(unsigned i=0;i<2000&&atomic_load(&deliveries)<n;i++)usleep(1000);return atomic_load(&deliveries)==n;}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t token=strtoull(nonce,NULL,16);loop=token|0x100000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 mach_port_t port=0;if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port))return 4;
 struct event seed={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_DISABLE|EV_DISPATCH|0x100,.qos=0x8ff,.udata=token,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)},out={0};
 if(kevent_id(loop,&seed,1,&out,1,NULL,NULL,0x403))return 5;
 mach_timebase_info_data_t tb;if(mach_timebase_info(&tb)||!tb.numer||!tb.denom)return 6;
 uint64_t ticks=(uint64_t)(((__uint128_t)200000000*tb.denom)/tb.numer);
 struct event timer={.ident=(uint64_t)-253,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ENABLE|EV_ONESHOT,.qos=0x8ff,.udata=token,.fflags=0x198,.ext={0,1000000}};
 atomic_store(&expected,token);atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);if(!apply(&timer,0))return 7;
 timer.udata=token^1;atomic_store(&expected,timer.udata);atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);
 if(!apply(&timer,0))return 8;
 struct event specific=timer;specific.flags|=0x100;if(!apply(&specific,ENOTSUP)||!wait_count(1))return 9;
 timer.udata=token;atomic_store(&expected,token);atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);if(!apply(&timer,0)||!wait_count(2))return 10;
 atomic_store(&deadline,mach_continuous_time()+ticks);timer.data=(int64_t)atomic_load(&deadline);if(!apply(&timer,0))return 11;
 struct event cancel=timer;cancel.flags=EV_DELETE;cancel.fflags=0;cancel.data=0;memset(cancel.ext,0,sizeof(cancel.ext));if(!apply(&cancel,0))return 12;
 usleep(300000);if(atomic_load(&deliveries)!=2)return 13;
 printf("timer-rebind-complete nonce=%s actual-expiries=2 current-udata=1 expired-reuse=1 specific-refused=1 cancellation=1 arena-unchanged=1\n",nonce);return 0;
}
