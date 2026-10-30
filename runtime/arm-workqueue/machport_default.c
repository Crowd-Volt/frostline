/* Actual Mach receive queue -> pinned kqueue backend -> received message bytes. */
#include <mach/mach.h>
#include <sys/event.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
struct packet {mach_msg_header_t h;uint64_t value;};
static const char*nonce;static unsigned checks,failed;
static void check(const char*name,int ok){++checks;failed+=!ok;printf("machport-check nonce=%s name=%s passed=%d\n",nonce,name,!!ok);}
int main(int argc,char**argv){if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t val=strtoull(nonce,NULL,16);mach_port_t p=0;
 check("allocate-receive",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&p)==0);
 check("insert-send",mach_port_insert_right(mach_task_self(),p,p,MACH_MSG_TYPE_MAKE_SEND)==0);
 int kq=kqueue();check("create-real-kqueue",kq>=0);
 unsigned char buffer[4096]={0};
 struct kevent64_s change={.ident=p,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_ENABLE|EV_DISPATCH|EV_UDATA_SPECIFIC|EV_VANISHED,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_LARGE_IDENTITY|MACH_RCV_VOUCHER|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV),.udata=val,.ext={0,0}};
 struct kevent64_s event={0};struct timespec now={0};
 int n=kevent64(kq,&change,1,&event,1,KEVENT_FLAG_IMMEDIATE,&now);
 printf("machport-registration nonce=%s n=%d errno=%d flags=%x data=%lld\n",nonce,n,errno,event.flags,(long long)event.data);
 check("register-real-receive-port",n>=0 && !(n && (event.flags&EV_ERROR) && event.data));
 for(unsigned i=0;i<1;i++){
  struct packet packet={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(packet),p,0,0,0x7100+(int)i},val+i};
  check("send-real-message",mach_msg(&packet.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(packet),0,0,0,0)==0);
  memset(&event,0,sizeof(event));struct timespec wait={1,0};n=kevent64(kq,NULL,0,&event,1,0,&wait);
  printf("machport-event nonce=%s iteration=%u n=%d errno=%d filter=%d flags=%x fflags=%x ident=%llu data=%lld ext0=%llx ext1=%llu\n",nonce,i,n,errno,event.filter,event.flags,event.fflags,event.ident,(long long)event.data,event.ext[0],event.ext[1]);
  check("event-from-actual-queue",n==1 && event.filter==EVFILT_MACHPORT && event.ident==p && event.udata==val && !(event.flags&EV_ERROR));
  struct packet*got=event.ext[0]?(void*)(uintptr_t)event.ext[0]:(void*)buffer;
  printf("machport-actual nonce=%s header-id=%x value=%llx expected=%llx\n",nonce,got->h.msgh_id,(unsigned long long)got->value,(unsigned long long)(val+i));
  check("actual-message-received",n==1 && got->h.msgh_id==0x7100+(int)i && got->value==val+i);
  memset(buffer,0,sizeof(buffer));
 }
 close(kq);mach_port_destroy(mach_task_self(),p);printf("machport-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);return failed?3:0;}
