/* A genuine received send-once right must reach the real message queue through
 * the packed ABI. Classification is observed separately from payload delivery. */
#include <mach/mach.h>
#include <mach/mach_traps.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern mach_msg_return_t mach_msg2_internal(void*,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
struct packet {mach_msg_header_t h;uint64_t nonce;};
struct vector {uint64_t data,receive;uint32_t send_size,receive_size;};
static unsigned checks,failed;static const char *nonce;
static void check(const char *name,int ok){checks++;failed+=!ok;printf("reply-once-check nonce=%s name=%s passed=%d\n",nonce,name,!!ok);}
static mach_msg_return_t modern(struct packet *p){
 struct vector v[2]={{(uintptr_t)p,0,sizeof(*p),0},{0}};
 return mach_msg2_internal(v,UINT64_C(0x500000001),((uint64_t)2<<32)|p->h.msgh_bits,
  p->h.msgh_remote_port,((uint64_t)(uint32_t)p->h.msgh_id<<32),0,0,0);
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t value=strtoull(nonce,NULL,16);
 mach_port_t channel=0,reply=0;check("request-receive",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&channel)==0);
 check("request-send",mach_port_insert_right(mach_task_self(),channel,channel,MACH_MSG_TYPE_MAKE_SEND)==0);
 check("reply-receive",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&reply)==0);
 struct packet request={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE),sizeof(request),channel,reply,0,0x7351},value};
 check("genuine-request-sent",mach_msg(&request.h,MACH_SEND_MSG,sizeof(request),0,0,0,0)==0);
 unsigned char buffer[1024]={0};struct packet *received=(void*)buffer;
 kern_return_t kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),channel,500,0);
 check("request-value-and-send-once",kr==0 && received->nonce==value && MACH_MSGH_BITS_REMOTE(received->h.msgh_bits)==MACH_MSG_TYPE_MOVE_SEND_ONCE);
 mach_port_t once=received->h.msgh_remote_port;mach_port_type_t rights=0;
 check("actual-send-once-type",mach_port_type(mach_task_self(),once,&rights)==0 && rights==MACH_PORT_TYPE_SEND_ONCE);
 natural_t kind=~0U;unsigned address=~0U;kr=mach_port_kernel_object(mach_task_self(),once,&kind,&address);
 printf("reply-once-class nonce=%s name=%x kr=%d kind=%u address=%x rights=%x\n",nonce,once,kr,kind,address,rights);
 /* The experimental non-debug classifier is intentionally address-free. */
 check("ordinary-send-once-class",kr==KERN_SUCCESS && kind==0 && address==0);
 check("classification-kept-right",mach_port_type(mach_task_self(),once,&rights)==0 && rights==MACH_PORT_TYPE_SEND_ONCE);
 struct packet answer={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(answer),once,0,0,0x7352},value^UINT64_C(0x73ab)};
 struct packet saved=answer;mach_msg_return_t sent=modern(&answer);
 printf("reply-once-send nonce=%s result=%x\n",nonce,sent);check("modern-send-once-reply",sent==MACH_MSG_SUCCESS);
 check("caller-bytes-unchanged",memcmp(&answer,&saved,sizeof(saved))==0);
 if(sent){
  check("refusal-preserved-real-right",mach_port_type(mach_task_self(),once,&rights)==0 && rights==MACH_PORT_TYPE_SEND_ONCE);
  check("legacy-fallback-reaches-same-queue",mach_msg(&answer.h,MACH_SEND_MSG,sizeof(answer),0,0,0,0)==0);
 }else{
  check("send-once-consumed",mach_port_type(mach_task_self(),once,&rights)==KERN_INVALID_NAME);
 }
 memset(buffer,0,sizeof(buffer));kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),reply,500,0);
 check("actual-reply-not-notification",kr==0 && received->h.msgh_id==0x7352 && received->nonce==(value^UINT64_C(0x73ab)));
 kind=~0U;address=~0U;kr=mach_port_kernel_object(mach_task_self(),mach_host_self(),&kind,&address);
 check("kernel-object-still-classified",kr==0 && kind!=0 && kind!=~0U && address==0);
 answer.h.msgh_remote_port=mach_host_self();answer.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0);
 check("modern-kernel-destination-refused",modern(&answer)==(mach_msg_return_t)0x10000013);
 answer.h.msgh_remote_port=once;answer.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0);
 check("consumed-right-refused",modern(&answer)==MACH_SEND_INVALID_DEST);
 mach_port_destroy(mach_task_self(),channel);mach_port_destroy(mach_task_self(),reply);
 printf("reply-once-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);return failed?3:0;
}
