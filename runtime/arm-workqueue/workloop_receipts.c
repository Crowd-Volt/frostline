/* Genuine workloop lookup and request updates with unused data storage. */
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
struct qevent {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct qevent)==72,"native kevent_qos layout");
extern int runtime_kevent_id(uint64_t,const struct qevent*,int,struct qevent*,int,void*,size_t*,unsigned) __asm__("_kevent_id");
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t queue_serialno_offs,queue_label_offs;};
extern int pthread_workqueue_setup(struct config*,size_t);
static _Atomic unsigned seen;static uint64_t loop,tag;static pthread_t main_thread;
static void wrong_k(void**p,int*n){_exit(60);}static void wrong_q(unsigned long n){_exit(61);}
static void callback(uint64_t*id,void**buffer,int*count){struct qevent*e=*buffer;int ok=*id==loop&&*count==1&&e->filter==-17&&e->ident==loop&&e->udata==tag&&pthread_self()!=main_thread;if(!ok)_exit(62);*count=0;atomic_fetch_add_explicit(&seen,1,memory_order_release);}
static int wait_for(unsigned n){for(int i=0;i<300;i++){if(atomic_load_explicit(&seen,memory_order_acquire)==n)return 1;usleep(10000);}return 0;}
static int refused(uint64_t id,struct qevent*e,void*data,size_t*available,unsigned flags,int error){struct qevent out={0};errno=0;int rc=runtime_kevent_id(id,e,1,&out,1,data,available,flags);printf("workloop-receipts-refusal flags=%x rc=%d errno=%d expected=%d\n",flags,rc,errno,error);return rc==-1&&errno==error;}
int main(int argc,char**argv){if(argc!=3)return 2;setbuf(stdout,0);tag=strtoull(argv[2],0,16);loop=tag|0x100000000ULL;main_thread=pthread_self();struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=callback,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 struct qevent e={.ident=loop,.filter=-17,.flags=EV_ADD|EV_ENABLE,.qos=0x8ff,.udata=tag,.fflags=0x11},out={0};unsigned flags=0x403;int ok=refused(loop,&e,0,0,flags|0x20000,ENOENT)&&refused(loop,&e,0,0,flags|0x60000,EINVAL);if(!ok)return 4;
 int rc=runtime_kevent_id(loop,&e,1,&out,1,0,0,flags|0x40000);if(rc||!wait_for(1))return 5;
 if(!refused(loop,&e,0,0,flags|0x40000,EEXIST))return 6;
 unsigned char storage[32768];memset(storage,0x5a,sizeof(storage));size_t available=sizeof(storage);
 if(!refused(loop,&e,storage,0,flags|0x20000,EINVAL)||!refused(loop,&e,storage,(void*)8,flags|0x20000,EFAULT))return 7;
 rc=runtime_kevent_id(loop,&e,1,&out,1,storage,&available,0x20401);if(rc||!wait_for(2))return 8;
 int untouched=available==sizeof(storage);for(size_t i=0;i<sizeof(storage);i++)untouched&=storage[i]==0x5a;
 struct qevent port=e;port.filter=EVFILT_MACHPORT;if(!refused(loop,&port,storage,&available,0x20401,ENOTSUP))return 9;
 if(!refused(loop,&e,storage,&available,0x20409,ENOTSUP))return 10;
 e.flags=EV_ADD|EV_DELETE;rc=runtime_kevent_id(loop,&e,1,&out,1,storage,&available,0x20401);usleep(50000);
 ok=untouched&&!rc&&atomic_load(&seen)==2;printf("workloop-receipts-complete nonce=%s callbacks=%u buffer-unchanged=%d size=%zu ok=%d\n",argv[2],atomic_load(&seen),untouched,available,ok);return ok?0:11;}
