/* Real callback-return errors must reach the next genuine workloop callback. */
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <unistd.h>
struct event {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct event)==72,"actual kevent_qos ABI");
extern int kevent_id(uint64_t,const struct event*,int,struct event*,int,void*,size_t*,unsigned);
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t serialno,label;};
extern int pthread_workqueue_setup(struct config*,size_t);
static const char *nonce;static uint64_t loop,token;
static _Alignas(8) uint64_t actual_word;
static _Atomic unsigned stage;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}
static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;unsigned step=atomic_load(&stage);
 if(*id!=loop||*n!=1||e->filter!=-17||e->ident!=loop||e->udata!=token)_exit(72);
 if(step==0){
  if(e->flags&EV_ERROR)_exit(73);
  *e=(struct event){.ident=loop,.filter=-17,.flags=EV_DISABLE,.qos=0x8ff,.udata=token,.fflags=1,
   .ext={0,(uintptr_t)&actual_word,UINT64_MAX,actual_word^1}};
  printf("workloop-return-change nonce=%s kind=stale expected=%llx actual=%llx\n",nonce,(unsigned long long)e->ext[3],(unsigned long long)actual_word);
 }else if(step==1){
  /* The stale record must stay attributed to the returned change: its note
   * bits, lane and mask echo the request, while ext[3] intentionally reports
   * the actual current word rather than the expected value that was sent. */
  if(!(e->flags&EV_ERROR)||!(e->flags&EV_DISABLE)||e->data!=ESTALE||e->fflags!=1
   ||e->ext[0]||e->ext[2]!=UINT64_MAX||e->ext[1]!=(uintptr_t)&actual_word||e->ext[3]!=actual_word)_exit(74);
  printf("workloop-return-error nonce=%s kind=stale errno=%lld fflags=%x lane=%llx mask=%llx actual=%llx\n",nonce,(long long)e->data,e->fflags,(unsigned long long)e->ext[0],(unsigned long long)e->ext[2],(unsigned long long)e->ext[3]);
  *e=(struct event){.ident=loop,.filter=-17,.flags=EV_DISABLE,.qos=0x8ff,.udata=token,.fflags=0x80000001U};
 }else if(step==2){
  /* The unsupported refusal echoes the request exactly; it must not
   * fabricate ext values the returned change never carried. */
  if(!(e->flags&EV_ERROR)||!(e->flags&EV_DISABLE)||e->data!=ENOTSUP||e->fflags!=0x80000001U
   ||e->ext[0]||e->ext[1]||e->ext[2]||e->ext[3])_exit(75);
  printf("workloop-return-error nonce=%s kind=unsupported errno=%lld fflags=%x ext=%llx,%llx,%llx,%llx\n",nonce,(long long)e->data,e->fflags,(unsigned long long)e->ext[0],(unsigned long long)e->ext[1],(unsigned long long)e->ext[2],(unsigned long long)e->ext[3]);
  /* Returning no changes only ends this callback round; the note itself
   * stays present until main's explicit delete below. */
  *n=0;
 }else _exit(76);
 fflush(stdout);atomic_store(&stage,step+1);
}
int main(int argc,char **argv){
 if(argc!=3)return 2;setbuf(stdout,NULL);nonce=argv[2];token=strtoull(nonce,NULL,16);loop=token|0x100000000ULL;actual_word=token;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 struct event change={.ident=loop,.filter=-17,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=token,.fflags=1},out={0};
 if(kevent_id(loop,&change,1,&out,1,NULL,NULL,0x403))return 4;
 for(unsigned i=0;atomic_load(&stage)<3&&i<2000;i++)usleep(1000);
 if(atomic_load(&stage)!=3)return 5;
 change.flags=EV_DELETE;if(kevent_id(loop,&change,1,&out,1,NULL,NULL,0x403))return 6;
 usleep(30000);if(atomic_load(&stage)!=3)return 7;
 printf("workloop-return-complete nonce=%s callbacks=3 actual-stale=1 actual-unsupported=1 no-error-swallowed=1\n",nonce);return 0;
}
