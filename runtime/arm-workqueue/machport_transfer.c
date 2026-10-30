/* Genuine transferred receive right copied out through an actual Mach knote. */
#include <mach/mach.h>
#include <sys/event.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
struct message {mach_msg_header_t h;mach_msg_body_t body;mach_msg_port_descriptor_t port;uint64_t value;};
struct packet {mach_msg_header_t h;uint64_t value;};
static int queue(mach_port_t*p){return mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,p)||mach_port_insert_right(mach_task_self(),*p,*p,MACH_MSG_TYPE_MAKE_SEND);}
int main(int argc,char**argv){if(argc!=3)return 2;setbuf(stdout,0);const char*nonce=argv[2];uint64_t val=strtoull(nonce,0,16);mach_port_t carrier=0,target=0;if(queue(&carrier)||queue(&target))return 3;
 int kq=kqueue();unsigned char buffer[1024]={0};struct kevent64_s add={.ident=carrier,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_ENABLE|EV_CLEAR,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV),.udata=val,.ext={(uintptr_t)buffer,sizeof(buffer)}},ev={0};struct timespec now={0};if(kevent64(kq,&add,1,&ev,1,KEVENT_FLAG_IMMEDIATE,&now)<0||(ev.flags&EV_ERROR&&ev.data))return 4;
 struct message m={.h={MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(m),carrier,0,0,0x3721},.body={1},.port={.name=target,.disposition=MACH_MSG_TYPE_MOVE_RECEIVE,.type=MACH_MSG_PORT_DESCRIPTOR},.value=val};kern_return_t kr=mach_msg(&m.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(m),0,0,0,0);printf("machport-transfer-send nonce=%s kr=%x target=%u\n",nonce,kr,target);if(kr)return 5;
 struct timespec wait={1,0};int n=kevent64(kq,0,0,&ev,1,0,&wait);struct message*r=(void*)buffer;printf("machport-transfer-copyout nonce=%s n=%d fflags=%x id=%x port=%u value=%llx\n",nonce,n,ev.fflags,r->h.msgh_id,r->port.name,(unsigned long long)r->value);if(n!=1||ev.fflags||r->h.msgh_id!=0x3721||r->value!=val||r->port.name!=target)return 6;
 mach_port_type_t type=0;kr=mach_port_type(mach_task_self(),target,&type);if(kr||!(type&MACH_PORT_TYPE_RECEIVE))return 7;
 struct packet p={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(p),target,0,0,0x3722},val+1};kr=mach_msg(&p.h,MACH_SEND_MSG,sizeof(p),0,0,0,0);if(kr)return 8;memset(buffer,0,sizeof(buffer));kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),target,1000,0);struct packet*got=(void*)buffer;int ok=!kr&&got->h.msgh_id==0x3722&&got->value==val+1;printf("machport-transfer-complete nonce=%s real-restored-queue=%d\n",nonce,ok);return ok?0:9;}
