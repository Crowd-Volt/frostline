#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <unistd.h>
struct qevent { uint64_t ident; int16_t filter; uint16_t flags; int32_t qos;
 uint64_t udata; uint32_t fflags,xflags; int64_t data; uint64_t ext[4]; };
_Static_assert(sizeof(struct qevent)==72 && offsetof(struct qevent,data)==32,"kevent_qos ABI");
extern int runtime_kevent_id(uint64_t,const struct qevent *,int,struct qevent *,int,void *,size_t *,unsigned) __asm__("_kevent_id");
struct config {uint32_t flags,version;void (*kevent_cb)(void **,int *);
 void (*workloop_cb)(uint64_t *,void **,int *);void (*workq_cb)(unsigned long);
 uint64_t queue_serialno_offs,queue_label_offs;};
extern int pthread_workqueue_setup(struct config *,size_t);
extern int _pthread_workqueue_supported(void);
extern int pthread_get_qos_class_np(pthread_t,unsigned *,int *);
static _Atomic unsigned callbacks;
static pthread_t main_thread;
static const char *nonce;
static uint64_t loop_id,tags[2];
static int all_ok=1;
static void wrong_normal(unsigned long p){_exit(60);}
static void wrong_kevent(void **p,int *n){_exit(61);}
static void workloop(uint64_t *id,void **buffer,int *count) {
 unsigned slot=atomic_load_explicit(&callbacks,memory_order_acquire);
 if(slot>1 || *count!=1)_exit(62);
 struct qevent *e=*buffer;
 unsigned qos=0;int rel=999;
 int rc=pthread_get_qos_class_np(pthread_self(),&qos,&rel);
 unsigned long packed=(uintptr_t)pthread_getspecific(4);
 int ok=*id==loop_id && e->ident==loop_id && e->filter==-17 &&
   !(e->flags&EV_ERROR) && e->udata==tags[slot] && e->data==0 &&
   pthread_self()!=main_thread && !rc && !rel && qos==(slot?25:21) &&
   packed==((slot?0x10ff:0x8ff)|0x01000000);
 printf("workloop-callback nonce=%s slot=%u id=%llx ident=%llx self=%p main=%p flags=%x fflags=%x qos=%u packed=%lx tag=%llx ok=%d\n",nonce,slot,*id,e->ident,(void *)pthread_self(),(void *)main_thread,e->flags,e->fflags,qos,packed,e->udata,ok);
 if(!ok)all_ok=0;
 if(slot==1) {*e=(struct qevent){.ident=loop_id,.filter=-17,.flags=EV_ADD|EV_DELETE|EV_ENABLE,.fflags=1};*count=1;}
 else *count=0;
 atomic_store_explicit(&callbacks,slot+1,memory_order_release);
}
static int call(struct qevent *e,struct qevent *out) {
 errno=0;int rc=runtime_kevent_id(e->ident,e,1,out,1,NULL,NULL,0x403);
 printf("workloop-request nonce=%s id=%llx flags=%x fflags=%x rc=%d errno=%d error=%lld\n",nonce,e->ident,e->flags,e->fflags,rc,errno,rc>0?out->data:0);
 return rc;
}
static int error_is(struct qevent e,int expected) {
 struct qevent out={0};int rc=call(&e,&out);
 return rc==1 && out.ident==e.ident && out.filter==e.filter && out.flags&EV_ERROR && out.data==expected;
}
static int wait_for(unsigned n) {
 for(int i=0;i<300;i++){if(atomic_load_explicit(&callbacks,memory_order_acquire)==n)return 1;usleep(10000);}
 return 0;
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);main_thread=pthread_self();
 uint64_t seed=strtoull(nonce,NULL,16);loop_id=seed|0x100000000ULL;tags[0]=seed^0x81818283;tags[1]=seed^0x91919293;
 int advertised=!!(_pthread_workqueue_supported()&0x80);
 struct config cfg={.version=2,.kevent_cb=wrong_kevent,.workloop_cb=advertised?workloop:NULL,.workq_cb=wrong_normal};
 int setup=pthread_workqueue_setup(&cfg,sizeof(cfg));
 printf("workloop-main nonce=%s setup=%d features=%x\n",nonce,setup,_pthread_workqueue_supported());if(setup || !advertised)return 3;
 volatile uint64_t state=0xabcdef0000000001ULL;
 struct qevent e={.ident=loop_id,.filter=-17,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=tags[0],.fflags=0x11,.ext={0,(uintptr_t)&state,0xff,state}};
 struct qevent out={0};
 /* Both stale paths must leave no registration and deliver no callback. */
 e.ext[3]^=1;if(!error_is(e,ESTALE))return 4;
 e.fflags|=0x100;if(call(&e,&out)!=0)return 5;
 e=(struct qevent){.ident=loop_id,.filter=-17,.flags=EV_DELETE,.fflags=1};
 if(!error_is(e,ENOENT))return 6;
 usleep(50000);if(atomic_load(&callbacks))return 7;
 e=(struct qevent){.ident=loop_id,.filter=-17,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=tags[0],.fflags=0x11,.ext={0,(uintptr_t)&state,0xff,state}};
 if(call(&e,&out)!=0 || !wait_for(1))return 8;
 usleep(100000);if(atomic_load(&callbacks)!=1)return 9;
 /* An explicit touch is required to reactivate; update the real worker QoS. */
 e.qos=0x10ff;e.udata=tags[1];
 if(call(&e,&out)!=0 || !wait_for(2))return 10;
 usleep(100000);
 e=(struct qevent){.ident=loop_id,.filter=-17,.flags=EV_DELETE,.fflags=1};
 int deleted=error_is(e,ENOENT);
 if(!deleted)return 11;
 /* The genuine callback's combined flags also delete an absent registration
  * without creating it; DISABLE similarly overrules ENABLE on registration. */
 e.flags=EV_ADD|EV_DELETE|EV_ENABLE;
 int soft_deleted=call(&e,&out)==0;
 e=(struct qevent){.ident=loop_id+1,.filter=-17,.flags=EV_ADD|EV_ENABLE|EV_DISABLE,.qos=0x8ff,.fflags=1};
 int disabled=call(&e,&out)==0;
 usleep(50000);disabled &= atomic_load(&callbacks)==2;
 e.flags=EV_DELETE;disabled &= call(&e,&out)==0;
 e=(struct qevent){.ident=loop_id+1,.filter=-17,.flags=EV_ADD,.qos=0x8ff,.fflags=0x81};
 int refused=error_is(e,ENOTSUP);e.fflags=4;refused &=error_is(e,ENOTSUP);
 e.fflags=1;e.filter=EVFILT_USER;refused &=error_is(e,ENOTSUP);
 e.filter=-17;e.ext[1]=8;refused &=error_is(e,EFAULT);
 /* The direct-request feature selects the genuine registered callback.
  * Unsupported per-operation semantics still refuse above. */
 int feature_honest=!!(_pthread_workqueue_supported()&0x80);
 printf("workloop-complete nonce=%s callbacks=%u returned_delete=%d soft_delete=%d disable_precedence=%d unsupported_refused=%d feature_honest=%d all_ok=%d\n",nonce,atomic_load(&callbacks),deleted,soft_deleted,disabled,refused,feature_honest,all_ok);
 return all_ok && deleted && soft_deleted && disabled && refused && feature_honest && atomic_load(&callbacks)==2?0:12;
}
