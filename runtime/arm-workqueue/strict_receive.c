/* Genuine strict receive plus actual BANK voucher; flags are retained. */
#include <mach/mach.h>
#include <mach/mach_voucher.h>
#include <mach/mach_traps.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern mach_port_t thread_get_special_reply_port(void);
extern mach_msg_return_t mach_msg2_internal(void*,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
struct vector {uint64_t data,receive;uint32_t send_size,receive_size;};
struct packet {mach_msg_header_t h;uint64_t value;};
static unsigned checks,failed;static const char *nonce;
static void check(const char *n,int ok) {++checks;failed+=!ok;printf("strict-receive-check nonce=%s name=%s passed=%d\n",nonce,n,!!ok);}
static int exchange(mach_port_t channel,mach_port_t reply,unsigned options,uint64_t value,mach_port_t voucher,int modern) {
 struct packet p={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE),sizeof(p),channel,reply,voucher,0x1983},value};
 if(voucher)p.h.msgh_bits|=MACH_MSG_TYPE_COPY_SEND<<16;
 kern_return_t kr;
 if(modern) {
  struct vector vectors[2]={{(uintptr_t)&p,0,sizeof(p),0},{0}};
  kr=mach_msg2_internal(vectors,UINT64_C(0x500000000)|MACH_SEND_MSG|MACH_SEND_TIMEOUT|MACH_SEND_OVERRIDE|options,
   ((uint64_t)2<<32)|p.h.msgh_bits,((uint64_t)reply<<32)|channel,((uint64_t)(uint32_t)p.h.msgh_id<<32)|voucher,0,UINT64_C(0x44ff00)<<32,0);
 } else kr=mach_msg(&p.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT|MACH_SEND_OVERRIDE|options,sizeof(p),0,0,0,0x44ff00);
 printf("strict-receive-send nonce=%s options=%x voucher=%x kr=%x\n",nonce,options,voucher,kr);if(kr)return 0;
 unsigned char bytes[1024]={0};kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_VOUCHER|0x200,0,sizeof(bytes),channel,500,0);
 struct packet *r=(void*)bytes;printf("strict-receive-request nonce=%s kr=%x bits=%x remote=%x value=%llx\n",nonce,kr,r->h.msgh_bits,r->h.msgh_remote_port,(unsigned long long)r->value);
 if(kr || r->value!=value || (r->h.msgh_bits&0xff)!=MACH_MSG_TYPE_MOVE_SEND_ONCE || !r->h.msgh_remote_port)return 0;
 if(r->h.msgh_voucher_port)mach_port_deallocate(mach_task_self(),r->h.msgh_voucher_port);
 struct packet a={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(a),r->h.msgh_remote_port,0,0,0x1984},value^0x1234};
 kr=mach_msg(&a.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(a),0,0,0,0);if(kr)return 0;
 memset(bytes,0,sizeof(bytes));kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),reply,500,0);
 printf("strict-receive-reply nonce=%s kr=%x id=%x value=%llx\n",nonce,kr,r->h.msgh_id,(unsigned long long)r->value);
 return kr==0 && r->h.msgh_id==0x1984 && r->value==(value^0x1234);
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t value=strtoull(nonce,NULL,16);mach_port_t channel=0,reply=thread_get_special_reply_port();
 check("actual-special-reply-port",reply!=0);
 check("actual-request-queue",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&channel)==0 && channel);
 check("queue-send-right",mach_port_insert_right(mach_task_self(),channel,channel,MACH_MSG_TYPE_MAKE_SEND)==0);
 const unsigned profiles[]={0,0x200,MACH_SEND_SYNC_OVERRIDE,0x200|MACH_SEND_SYNC_OVERRIDE};
 for(unsigned i=0;i<4;i++)check("request-reply-profile",exchange(channel,reply,profiles[i],value+i,0,0));
 uint32_t recipe[4]={MACH_VOUCHER_ATTR_KEY_BANK,610,0,0};mach_port_t voucher=0;
 check("actual-bank-voucher",host_create_mach_voucher(mach_host_self(),(void*)recipe,sizeof(recipe),&voucher)==0 && voucher);
 if(voucher)check("strict-sync-real-voucher-roundtrip",exchange(channel,reply,0x200|MACH_SEND_SYNC_OVERRIDE,value+4,voucher,0));
 struct packet p={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE),sizeof(p),channel,reply,0,0x1983},value+5};
 unsigned flags=MACH_SEND_MSG|MACH_SEND_TIMEOUT|0x200|MACH_SEND_SYNC_OVERRIDE;
 kern_return_t first=mach_msg(&p.h,flags,sizeof(p),0,0,0,0x44ff00),second=mach_msg(&p.h,flags,sizeof(p),0,0,0,0x44ff00);
 printf("strict-receive-duplicate nonce=%s first=%x second=%x\n",nonce,first,second);
 check("in-use-reply-rejected",first==0 && second==MACH_SEND_INVALID_REPLY);
 unsigned char bytes[1024]={0};kern_return_t kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),channel,500,0);
 struct packet *pending=(void*)bytes;check("original-pending-payload-retained",kr==0 && pending->value==value+5 && pending->h.msgh_id==0x1983);
 mach_port_t answer_port=pending->h.msgh_remote_port;
 struct packet answer={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(answer),answer_port,0,0,0x1984},value+6};
 check("original-pending-reply-sent",answer_port && mach_msg(&answer.h,MACH_SEND_MSG,sizeof(answer),0,0,0,0)==0);
 int got=0;unsigned notifications=0;
 for(unsigned i=0;i<3 && !got;i++) {
  memset(bytes,0,sizeof(bytes));kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),reply,500,0);
  if(kr)break;
  if(pending->h.msgh_id==71){notifications++;continue;}
  got=pending->h.msgh_id==0x1984 && pending->value==value+6;
 }
 check("reply-completed-after-duplicate-refusal",got && notifications==1);
 memset(bytes,0,sizeof(bytes));kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),channel,0,0);
 check("rejected-duplicate-left-no-second-payload",kr==MACH_RCV_TIMED_OUT);
 check("special-reply-reusable-after-completion",exchange(channel,reply,0x200|MACH_SEND_SYNC_OVERRIDE,value+7,voucher,0));
 check("modern-strict-send-actual-reply",exchange(channel,reply,0x200,value+8,0,1));
 if(voucher)check("modern-strict-sync-voucher-actual-reply",exchange(channel,reply,0x200|MACH_SEND_SYNC_OVERRIDE,value+9,voucher,1));
 if(voucher)mach_port_deallocate(mach_task_self(),voucher);
 mach_port_destroy(mach_task_self(),channel);mach_port_destroy(mach_task_self(),reply);
 printf("strict-receive-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);return failed?3:0;
}
