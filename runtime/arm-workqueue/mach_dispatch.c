/* Genuine libdispatch Mach receive source and real workqueue event delivery. */
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
struct packet {mach_msg_header_t h;uint64_t value;};
struct state {mach_port_t port;dispatch_semaphore_t done;uint64_t expected;unsigned seen,failed;const char*nonce;};
static void async_handler(void*raw){struct state*s=raw;s->seen++;printf("dispatch-async-handler nonce=%s seen=%u\n",s->nonce,s->seen);dispatch_semaphore_signal(s->done);}
static void handler(void*raw){struct state*s=raw;unsigned char buf[512]={0};kern_return_t k=mach_msg((void*)buf,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buf),s->port,0,0);struct packet*p=(void*)buf;
 printf("mach-dispatch-handler nonce=%s kr=%x id=%x value=%llx expected=%llx\n",s->nonce,k,p->h.msgh_id,(unsigned long long)p->value,(unsigned long long)s->expected);
 s->failed+=k!=0 || p->value!=s->expected || p->h.msgh_id!=0x1729;s->seen++;dispatch_semaphore_signal(s->done);}
int main(int argc,char**argv){if(argc!=3)return 2;setbuf(stdout,NULL);struct state s={.nonce=argv[2],.expected=strtoull(argv[2],0,16),.done=dispatch_semaphore_create(0)};
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&s.port)||mach_port_insert_right(mach_task_self(),s.port,s.port,MACH_MSG_TYPE_MAKE_SEND))return 3;
 printf("mach-dispatch-port nonce=%s name=%u\n",s.nonce,s.port);
 dispatch_queue_t q=dispatch_queue_create("actual-mach-receive",DISPATCH_QUEUE_SERIAL);
 dispatch_async_f(q,&s,async_handler);long aw=dispatch_semaphore_wait(s.done,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC));printf("dispatch-async-wait nonce=%s result=%ld seen=%u\n",s.nonce,aw,s.seen);if(aw || s.seen!=1)return 8;s.seen=0;
 dispatch_source_t source=dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV,s.port,0,q);if(!source)return 4;
 dispatch_set_context(source,&s);dispatch_source_set_event_handler_f(source,handler);dispatch_resume(source);
 for(unsigned i=0;i<2;i++) {s.expected+=i;struct packet p={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(p),s.port,0,0,0x1729},s.expected};if(mach_msg(&p.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(p),0,0,0,0))return 5;
  long w=dispatch_semaphore_wait(s.done,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC));printf("mach-dispatch-wait nonce=%s iteration=%u result=%ld seen=%u failed=%u\n",s.nonce,i,w,s.seen,s.failed);if(w || s.seen!=i+1 || s.failed)return 6;}
 printf("mach-dispatch-complete nonce=%s seen=%u failed=%u\n",s.nonce,s.seen,s.failed);return s.failed?7:0;}
