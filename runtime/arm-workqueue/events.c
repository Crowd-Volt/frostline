#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
#include <time.h>

static void *writer(void *arg) { usleep(50000); errno=0; ssize_t rc=write(*(int *)arg,"k",1); printf("kevent-writer fd=%d rc=%ld errno=%d\n",*(int *)arg,rc,errno); return (void *)(uintptr_t)(rc != 1); }

int main(int argc, char **argv) {
  if (argc != 3) return 2;
  setbuf(stdout, NULL);
  int kq = kqueue();
  printf("kevent-open nonce=%s kq=%d errno=%d\n", argv[2], kq, errno);
  if (kq < 0) return 3;
  int (*volatile failpipe)(int *)=pipe;
  errno=0;int bad=failpipe(NULL),bad_errno=errno;
  printf("kevent-pipe-error rc=%d errno=%d ok=%d\n",bad,bad_errno,bad==-1 && bad_errno==EFAULT);
  if (bad!=-1 || bad_errno!=EFAULT) return 10;
  int fds[2]={-1,-1}; if (pipe(fds)) return 4;
  printf("kevent-pipe-fds read=%d write=%d\n",fds[0],fds[1]);
  struct kevent64_s change = {.ident=fds[0], .filter=EVFILT_READ, .flags=EV_ADD|EV_ONESHOT, .udata=0x123456789abcULL};
  struct kevent64_s event = {0}; struct timespec timeout = {1,0};
  int reg=kevent64(kq,&change,1,NULL,0,0,&timeout);
  pthread_t thread;
  if (pthread_create(&thread,NULL,writer,&fds[1])) return 5;
  int rc=kevent64(kq,NULL,0,&event,1,0,&timeout);
  void *thread_result = (void *)1;
  int join_rc=pthread_join(thread,&thread_result);
  printf("kevent-thread join=%d result=%p event_rc=%d reg=%d errno=%d\n",join_rc,thread_result,rc,reg,errno);
  if (join_rc || thread_result) return 8;
  int ok=reg==0 && rc==1 && event.ident==(uint64_t)fds[0] && event.filter==EVFILT_READ && event.udata==change.udata && event.data>=1 && !(event.flags&EV_ERROR);
  printf("kevent-pipe nonce=%s reg=%d rc=%d ident=%llu filter=%d flags=%x data=%lld udata=%llx ok=%d\n",argv[2],reg,rc,event.ident,event.filter,event.flags,event.data,event.udata,ok);
  if(!ok)return 6;
  change=(struct kevent64_s){.ident=0x7645,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ONESHOT,.data=20,.udata=0xdeadbeef};
  memset(&event,0,sizeof(event));errno=0;
  rc=kevent64(kq,&change,1,&event,1,0,&timeout);
  ok=rc==1 && event.filter==EVFILT_TIMER && event.ident==change.ident && event.udata==change.udata && event.data>=1 && !(event.flags&EV_ERROR);
  printf("kevent-timer nonce=%s rc=%d errno=%d ident=%llu filter=%d flags=%x data=%lld udata=%llx ok=%d\n",argv[2],rc,errno,event.ident,event.filter,event.flags,event.data,event.udata,ok);
  if (!ok) return 7;
  change=(struct kevent64_s){.ident=0x9281,.filter=EVFILT_USER,.flags=EV_ADD|EV_CLEAR,.udata=0xaabbccdd};
  rc=kevent64(kq,&change,1,NULL,0,0,&timeout);
  change.flags=0; change.fflags=NOTE_TRIGGER;
  if (rc || kevent64(kq,&change,1,NULL,0,0,&timeout)) return 9;
  rc=kevent64(kq,NULL,0,&event,1,0,&timeout);
  ok=rc==1 && event.filter==EVFILT_USER && event.ident==change.ident && event.udata==change.udata && !(event.flags&EV_ERROR);
  printf("kevent-user nonce=%s rc=%d ident=%llu filter=%d flags=%x udata=%llx ok=%d\n",argv[2],rc,event.ident,event.filter,event.flags,event.udata,ok);
  struct timespec zero={0,0};
  rc=kevent64(kq,NULL,0,&event,1,0,&zero);
  printf("kevent-cleared nonce=%s rc=%d ok=%d\n",argv[2],rc,rc==0);ok &= rc==0;
  close(fds[0]);close(fds[1]);close(kq);
  printf("kevent-complete nonce=%s ok=%d\n",argv[2],ok);
  return ok?0:7;
}
