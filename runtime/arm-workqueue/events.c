#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
#include <time.h>

int main(int argc, char **argv) {
  if (argc != 3) return 2;
  setbuf(stdout, NULL);
  int kq = kqueue();
  printf("kevent-open nonce=%s kq=%d errno=%d\n", argv[2], kq, errno);
  if (kq < 0) return 3;
  int fds[2]; if (pipe(fds)) return 4;
  struct kevent64_s change = {.ident=fds[0], .filter=EVFILT_READ, .flags=EV_ADD|EV_ONESHOT, .udata=0x123456789abcULL};
  struct kevent64_s event = {0}; struct timespec timeout = {1,0};
  int reg=kevent64(kq,&change,1,NULL,0,0,&timeout);
  if (write(fds[1],"k",1)!=1) return 5;
  int rc=kevent64(kq,NULL,0,&event,1,0,&timeout);
  int ok=reg==0 && rc==1 && event.ident==(uint64_t)fds[0] && event.filter==EVFILT_READ && event.udata==change.udata && event.data>=1 && !(event.flags&EV_ERROR);
  printf("kevent-pipe nonce=%s reg=%d rc=%d ident=%llu filter=%d flags=%x data=%lld udata=%llx ok=%d\n",argv[2],reg,rc,event.ident,event.filter,event.flags,event.data,event.udata,ok);
  if(!ok)return 6;
  change=(struct kevent64_s){.ident=0x7645,.filter=EVFILT_TIMER,.flags=EV_ADD|EV_ONESHOT,.data=20,.udata=0xdeadbeef};
  memset(&event,0,sizeof(event));errno=0;
  rc=kevent64(kq,&change,1,&event,1,0,&timeout);
  ok=rc==1 && event.filter==EVFILT_TIMER && event.ident==change.ident && event.udata==change.udata && event.data>=1 && !(event.flags&EV_ERROR);
  printf("kevent-timer nonce=%s rc=%d errno=%d ident=%llu filter=%d flags=%x data=%lld udata=%llx ok=%d\n",argv[2],rc,errno,event.ident,event.filter,event.flags,event.data,event.udata,ok);
  close(fds[0]);close(fds[1]);close(kq);
  printf("kevent-complete nonce=%s ok=%d\n",argv[2],ok);
  return ok?0:7;
}
