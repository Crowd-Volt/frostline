/* Genuine preallocated Mach timer creation, delivery, reuse and cancellation. */
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern mach_port_name_t mk_timer_create(void);
extern kern_return_t mk_timer_destroy(mach_port_name_t);
extern kern_return_t mk_timer_arm(mach_port_name_t,uint64_t);
extern kern_return_t mk_timer_cancel(mach_port_name_t,uint64_t*);
struct expire {mach_msg_header_t header;uint64_t unused[3];} __attribute__((packed,aligned(4)));
static int receive(mach_port_t port,unsigned timeout) {
 unsigned char bytes[1024]={0};mach_msg_return_t kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),port,timeout,0);
 struct expire *m=(void*)bytes;
 if(kr)return kr==MACH_RCV_TIMED_OUT?1:2;
 return m->header.msgh_size==sizeof(*m) && m->header.msgh_id==0 && m->header.msgh_local_port==port && !m->header.msgh_remote_port && !m->unused[0] && !m->unused[1] && !m->unused[2]?0:3;
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;setbuf(stdout,NULL);printf("timer-create-enter nonce=%s\n",argv[2]);
 mach_port_t port=mk_timer_create();printf("timer-created nonce=%s port=%u\n",argv[2],port);if(!port)return 3;
 mach_timebase_info_data_t tb;if(mach_timebase_info(&tb) || !tb.numer || !tb.denom)return 4;
 uint64_t ticks=(uint64_t)(((__uint128_t)20000000*tb.denom)/tb.numer);
 for(int i=0;i<3;i++) {
  uint64_t before=mach_absolute_time(),deadline=before+ticks;
  kern_return_t kr=mk_timer_arm(port,deadline);if(kr)return 5;
  int got=receive(port,1000);uint64_t after=mach_absolute_time();
  printf("timer-delivery nonce=%s iteration=%d status=%d before=%llx deadline=%llx after=%llx\n",argv[2],i,got,(unsigned long long)before,(unsigned long long)deadline,(unsigned long long)after);
  if(got || after<deadline)return 6;
 }
 uint64_t deadline=mach_absolute_time()+ticks*50,remaining=0;
 if(mk_timer_arm(port,deadline) || mk_timer_cancel(port,&remaining))return 7;
 if(receive(port,30)!=1)return 8;
 if(mk_timer_destroy(port))return 9;
 if(mk_timer_arm(port,mach_absolute_time())==KERN_SUCCESS)return 10;
 printf("timer-complete nonce=%s real-deliveries=3 same-preallocated-port=1 cancelled-no-delivery=1 destroyed-port-refused=1\n",argv[2]);return 0;
}
