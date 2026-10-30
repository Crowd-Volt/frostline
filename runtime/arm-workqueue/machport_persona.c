/* Real strict/synchronous request copied out by the Mach-port kqueue filter. */
#include <mach/mach.h>
#include <mach/mach_traps.h>
#include <mach/mach_voucher.h>
#include <sys/event.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
extern mach_port_t thread_get_special_reply_port(void);
struct packet {mach_msg_header_t h;uint64_t value;};
int main(int argc,char**argv){if(argc!=3)return 2;setbuf(stdout,NULL);const char*nonce=argv[2];uint64_t value=strtoull(nonce,0,16);mach_port_t p=0,srp=thread_get_special_reply_port();
 if(!srp || mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&p) || mach_port_insert_right(mach_task_self(),p,p,MACH_MSG_TYPE_MAKE_SEND))return 3;
 unsigned char buffer[1024]={0};int kq=kqueue();struct kevent64_s add={.ident=p,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_ENABLE|EV_CLEAR,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_VOUCHER|MACH_MSG_STRICT_REPLY|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV),.udata=value,.ext={(uintptr_t)buffer,sizeof(buffer)}},ev={0};struct timespec now={0};
 if(kevent64(kq,&add,1,&ev,1,KEVENT_FLAG_IMMEDIATE,&now)<0 || (ev.flags&EV_ERROR && ev.data))return 4;
 uint32_t recipe[4]={MACH_VOUCHER_ATTR_KEY_BANK,610,0,0};mach_port_t bank=0;if(host_create_mach_voucher(mach_host_self(),(void*)recipe,sizeof(recipe),&bank)||!bank)return 9;
 struct packet req={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE),sizeof(req),p,srp,bank,0x3957},value};
 req.h.msgh_bits|=MACH_MSG_TYPE_COPY_SEND<<16;
 kern_return_t kr=mach_msg(&req.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT|MACH_MSG_STRICT_REPLY|MACH_SEND_SYNC_OVERRIDE,sizeof(req),0,0,0,0x44ff00);printf("machport-persona-send nonce=%s kr=%x\n",nonce,kr);if(kr)return 5;
 struct timespec wait={1,0};int n=kevent64(kq,0,0,&ev,1,0,&wait);struct packet*r=(void*)buffer;
 printf("machport-persona-copyout nonce=%s n=%d fflags=%x id=%x remote=%x value=%llx\n",nonce,n,ev.fflags,r->h.msgh_id,r->h.msgh_remote_port,(unsigned long long)r->value);
 if(n!=1 || ev.fflags || r->value!=value || r->h.msgh_id!=0x3957 || !r->h.msgh_remote_port || !r->h.msgh_voucher_port)return 6;
 struct packet answer={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(answer),r->h.msgh_remote_port,0,0,0x3958},value+1};kr=mach_msg(&answer.h,MACH_SEND_MSG,sizeof(answer),0,0,0,0);if(kr)return 7;
 memset(buffer,0,sizeof(buffer));kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),srp,1000,0);int ok=kr==0 && r->value==value+1 && r->h.msgh_id==0x3958;printf("machport-persona-complete nonce=%s kr=%x actual-reply=%d\n",nonce,kr,ok);close(kq);return ok?0:8;}
