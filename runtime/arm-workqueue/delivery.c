#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <unistd.h>

/* Pinned XNU kevent_qos_s ABI; a private API, not a platform substitute. */
struct qevent { uint64_t ident; int16_t filter; uint16_t flags; int32_t qos;
  uint64_t udata; uint32_t fflags,xflags; int64_t data; uint64_t ext[4]; };
_Static_assert(sizeof(struct qevent)==72 && offsetof(struct qevent,data)==32,"kevent_qos ABI");
extern int runtime_kevent_qos(int,const struct qevent *,int,struct qevent *,int,void *,size_t *,unsigned) __asm__("_kevent_qos");
struct config { uint32_t flags,version; void (*kevent_cb)(void **,int *);
  void (*workloop_cb)(uint64_t *,void **,int *); void (*workq_cb)(unsigned long);
  uint64_t queue_serialno_offs,queue_label_offs; };
extern int pthread_workqueue_setup(struct config *,size_t);
extern int _pthread_workqueue_supported(void);
extern int pthread_get_qos_class_np(pthread_t,unsigned *,int *);
static _Atomic unsigned completed;
static int all_ok=1,pipefd;
static uint64_t tags[5];
static pthread_t main_thread;
static const char *nonce;
static long policy(void) {
  register long x0 __asm__("x0")=0; register long x8 __asm__("x8")=120;
  __asm__ volatile("svc #0":"+r"(x0):"r"(x8):"memory","cc");return x0;
}
static void unexpected_work(unsigned long pp) {printf("unexpected-normal-worker priority=%lx\n",pp);_exit(20);}
static void callback(void **buffer,int *count) {
  struct qevent *e=*buffer;int n=*count;
  if(n!=1)_exit(21);
  unsigned slot=atomic_load_explicit(&completed,memory_order_acquire);
  if(slot>=5)_exit(22);
  unsigned qos=0;int relative=999;int rc=pthread_get_qos_class_np(pthread_self(),&qos,&relative);
  long native_policy=policy();
  /* __TSD_THREAD_QOS_CLASS is slot4 in the pinned libsyscall/os/tsd.h.
   * The real public getter exposes the actual packed libpthread role. */
  unsigned long packed=(uintptr_t)pthread_getspecific(4);
  unsigned long expected=slot==1?0x1ff:(slot==3?0x02000000:0x8ff);
  int ok=e->udata==tags[slot] && !(e->flags&EV_ERROR) && !rc && relative==0 && pthread_self()!=main_thread;
  /* libpthread adds NEEDS_UNBIND to every kevent worker priority. */
  ok &= packed==(expected|0x01000000);
  if(slot==0) {char c=0;ok &= e->filter==EVFILT_READ && e->ident==(uint64_t)pipefd && e->data>=1 && read(pipefd,&c,1)==1 && c=='q' && qos==21 && native_policy==0;}
  if(slot==1) ok &= e->filter==EVFILT_TIMER && e->ident==0x9821 && e->data>=1 && qos==5 && native_policy==3;
  if(slot==2) ok &= e->filter==EVFILT_USER && e->ident==0x9822 && qos==21 && native_policy==0;
  if(slot==3) ok &= e->filter==EVFILT_USER && e->ident==0x9823 && qos==0 && native_policy==0 && e->qos==0x02000000;
  if(slot==4) ok &= e->filter==EVFILT_USER && e->ident==0x9824 && qos==21 && native_policy==0;
  printf("kevent-callback nonce=%s slot=%u self=%p main=%p count=%d ident=%llx filter=%d flags=%x data=%lld udata=%llx event_qos=%x packed=%lx thread_qos=%u policy=%ld ok=%d\n",nonce,slot,(void *)pthread_self(),(void *)main_thread,n,e->ident,e->filter,e->flags,e->data,e->udata,e->qos,packed,qos,native_policy,ok);
  if(!ok)all_ok=0;
  if(slot==2) {e->flags=EV_DELETE;e->fflags=0;*count=1;} else *count=0;
  atomic_store_explicit(&completed,slot+1,memory_order_release);
}
static int register_event(struct qevent *e) {
  struct qevent errors[1];errno=0;
  int rc=runtime_kevent_qos(-1,e,1,errors,1,NULL,NULL,0x20|0x2|0x1);
  printf("kevent-register nonce=%s ident=%llx filter=%d rc=%d errno=%d error_data=%lld\n",nonce,e->ident,e->filter,rc,errno,rc>0?errors[0].data:0);
  return rc==0;
}
static int wait_for(unsigned n) {
  for(unsigned i=0;i<300;i++) {if(atomic_load_explicit(&completed,memory_order_acquire)>=n)return 1;usleep(10000);}
  printf("kevent-callback-timeout expected=%u actual=%u\n",n,atomic_load(&completed));return 0;
}
int main(int argc,char **argv) {
  if(argc!=3)return 2;
  nonce=argv[2];setbuf(stdout,NULL);main_thread=pthread_self();
  uint64_t seed=strtoull(nonce,NULL,16);for(int i=0;i<5;i++)tags[i]=seed^(0xdeadbeefULL+i);
  struct config cfg={.version=2,.kevent_cb=callback,.workq_cb=unexpected_work};
  int setup=pthread_workqueue_setup(&cfg,sizeof(cfg));
  printf("kevent-delivery-main nonce=%s features=%x setup=%d\n",nonce,_pthread_workqueue_supported(),setup);
  if(setup)return 3;
  int fds[2];if(pipe(fds))return 4;pipefd=fds[0];
  struct qevent e={.ident=pipefd,.filter=EVFILT_READ,.flags=EV_ADD|EV_ONESHOT,.qos=0x8ff,.udata=tags[0]};
  if(!register_event(&e))return 5;
  usleep(30000);if(atomic_load(&completed))return 6;
  if(write(fds[1],"q",1)!=1 || !wait_for(1))return 7;
  e=(struct qevent){.ident=0x9821,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ONESHOT,.qos=0x1ff,.udata=tags[1],.data=20};
  if(!register_event(&e) || !wait_for(2))return 8;
  e=(struct qevent){.ident=0x9822,.filter=EVFILT_USER,.flags=EV_ADD|EV_CLEAR,.qos=0x8ff,.udata=tags[2]};
  if(!register_event(&e))return 9;
  usleep(30000);if(atomic_load(&completed)!=2)return 10;
  e.flags=0;e.fflags=NOTE_TRIGGER;
  if(!register_event(&e) || !wait_for(3))return 11;
  /* The callback returns an EV_DELETE change. Poll without triggering another
   * event until the real backend reports that registration is gone. */
  int deleted=0;
  for(unsigned i=0;i<100;i++) {
    struct qevent error={0};e.flags=0;e.fflags=0;
    int rc=runtime_kevent_qos(-1,&e,1,&error,1,NULL,NULL,0x23);
    if(rc==1 && (error.flags&EV_ERROR) && error.data==ENOENT) {deleted=1;break;}
    if(rc!=0)return 12;usleep(10000);
  }
  if(!deleted)return 14;
  usleep(100000);
  e=(struct qevent){.ident=0x9823,.filter=EVFILT_USER,.flags=EV_ADD|EV_CLEAR,.qos=0x02000000,.udata=tags[3]};
  if(!register_event(&e))return 15;
  e.flags=0;e.fflags=NOTE_TRIGGER;
  if(!register_event(&e) || !wait_for(4))return 16;
  usleep(100000);
  e=(struct qevent){.ident=0x9824,.filter=EVFILT_USER,.flags=EV_ADD|EV_CLEAR,.qos=0x8ff,.udata=tags[4]};
  if(!register_event(&e))return 17;
  e.flags=0;e.fflags=NOTE_TRIGGER;
  if(!register_event(&e) || !wait_for(5))return 18;
  errno=0;int bad=runtime_kevent_qos(-1,NULL,0,NULL,0,NULL,NULL,0x400);
  int refused=bad==-1 && errno==ENOTSUP;
  printf("kevent-delivery-complete nonce=%s callbacks=%u returned_delete=%d unsupported_refused=%d all_ok=%d\n",nonce,atomic_load(&completed),deleted,refused,all_ok);
  return all_ok && deleted && refused && atomic_load(&completed)==5 && (_pthread_workqueue_supported()&0x40) ? 0:13;
}
