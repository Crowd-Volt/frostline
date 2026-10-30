#include <mach/mach.h>
#include <mach/mach_voucher.h>
#include <mach/mach_traps.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern mach_port_t thread_get_special_reply_port(void);
extern kern_return_t mach_port_kernel_object(mach_port_t,mach_port_t,natural_t*,mach_vm_address_t*);
extern mach_msg_return_t mach_msg2_internal(void*,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
struct vector {uint64_t data,receive;uint32_t send_size,receive_size;};
struct packet {mach_msg_header_t h;uint64_t value;};
struct transfer {mach_msg_header_t h;mach_msg_body_t body;mach_msg_port_descriptor_t port;uint64_t value;};
static unsigned failed,checks;static const char *nonce;
static void check(const char*n,int ok){checks++;failed+=!ok;printf("transit-check nonce=%s name=%s passed=%d\n",nonce,n,!!ok);}
int main(int argc,char**argv){if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t value=strtoull(nonce,NULL,16);mach_port_t q=0,p=0,srp=thread_get_special_reply_port();
 check("allocate-carrier",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&q)==0);
 check("carrier-send-right",mach_port_insert_right(mach_task_self(),q,q,MACH_MSG_TYPE_MAKE_SEND)==0);
 check("allocate-target",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&p)==0);
 check("target-send-right",mach_port_insert_right(mach_task_self(),p,p,MACH_MSG_TYPE_MAKE_SEND)==0);
 natural_t type=999;mach_vm_address_t object=0;kern_return_t kr=mach_port_kernel_object(mach_task_self(),p,&type,&object);
 printf("transit-class nonce=%s role=ordinary kr=%d type=%u object=%llx\n",nonce,kr,type,(unsigned long long)object);check("real-ordinary-queue-class",kr==0 && type==0);
 type=999;object=0;kr=mach_port_kernel_object(mach_task_self(),mach_host_self(),&type,&object);
 printf("transit-class nonce=%s role=host kr=%d type=%u object=%llx\n",nonce,kr,type,(unsigned long long)object);check("real-kernel-object-class",kr==0 && type!=0 && type!=999);
 struct transfer transfer={.h={MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(transfer),q,0,0,0x1010},.body={1},.port={.name=p,.disposition=MACH_MSG_TYPE_MOVE_RECEIVE,.type=MACH_MSG_PORT_DESCRIPTOR},.value=value};
 check("move-real-receive-right-into-carrier",mach_msg(&transfer.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(transfer),0,0,0,0)==0);
 mach_port_type_t rights=0;kr=mach_port_type(mach_task_self(),p,&rights);check("target-now-send-only",kr==0 && (rights&MACH_PORT_TYPE_SEND) && !(rights&MACH_PORT_TYPE_RECEIVE));
 type=999;object=0;kr=mach_port_kernel_object(mach_task_self(),p,&type,&object);
 printf("transit-class nonce=%s role=in-transit kr=%d type=%u object=%llx\n",nonce,kr,type,(unsigned long long)object);check("in-transit-target-still-ordinary-queue",kr==0 && type==0);
 uint32_t recipe[4]={MACH_VOUCHER_ATTR_KEY_BANK,610,0,0};mach_port_t voucher=0;check("real-voucher",host_create_mach_voucher(mach_host_self(),(void*)recipe,sizeof(recipe),&voucher)==0 && voucher);
 struct packet packet={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE)|(MACH_MSG_TYPE_COPY_SEND<<16),sizeof(packet),p,srp,voucher,0x1011},value+1};
 struct vector vectors[2]={{(uintptr_t)&packet,0,sizeof(packet),0},{0}};
 kr=mach_msg2_internal(vectors,UINT64_C(0x500100231),((uint64_t)2<<32)|packet.h.msgh_bits,((uint64_t)srp<<32)|p,((uint64_t)(uint32_t)packet.h.msgh_id<<32)|voucher,0,UINT64_C(0x44ff00)<<32,0);
 printf("transit-modern-send nonce=%s kr=%x\n",nonce,kr);check("modern-voucher-send-to-in-transit-queue",kr==0);
 unsigned char bytes[1024]={0};kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),q,500,0);
 struct transfer*received=(void*)bytes;check("carrier-restores-original-receive-right",kr==0 && received->port.name==p && received->value==value);
 memset(bytes,0,sizeof(bytes));kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_VOUCHER,0,sizeof(bytes),p,0,0);
 struct packet*r=(void*)bytes;check("queued-request-kept-actual-payload",kr==0 && r->h.msgh_id==0x1011 && r->value==value+1 && r->h.msgh_voucher_port);
 if(kr==0){if(r->h.msgh_voucher_port)mach_port_deallocate(mach_task_self(),r->h.msgh_voucher_port);struct packet answer={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(answer),r->h.msgh_remote_port,0,0,0x1012},value+2};check("actual-reply-to-srp",mach_msg(&answer.h,MACH_SEND_MSG,sizeof(answer),0,0,0,0)==0);memset(bytes,0,sizeof(bytes));kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),srp,500,0);check("actual-reply-payload-received",kr==0 && r->value==value+2);}
 if(voucher)mach_port_deallocate(mach_task_self(),voucher);mach_port_destroy(mach_task_self(),q);mach_port_destroy(mach_task_self(),p);mach_port_destroy(mach_task_self(),srp);
 printf("transit-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);return failed?3:0;}
