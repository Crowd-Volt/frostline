#include <mach/mach.h>
#include <mach/mach_voucher.h>
#include <mach/mach_voucher_types.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#define VECTOR (1ULL<<32)
#define MQ (1ULL<<34)
#define INVALID_OPTIONS ((mach_msg_return_t)0x10000013)
extern mach_msg_return_t mach_msg2_internal(void *,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
struct vector {uint64_t data,receive;uint32_t send_size,receive_size;};
struct message {mach_msg_header_t h;uint64_t value;};
static unsigned checks,failed;static const char *nonce;
static void check(const char *name,int ok) {checks++;failed+=!ok;printf("msg2-check nonce=%s name=%s passed=%d\n",nonce,name,!!ok);}
static uint64_t pack(uint32_t low,uint32_t high) {return low|((uint64_t)high<<32);}
static mach_msg_return_t call(void *data,uint64_t flags,struct message *m,unsigned sn,unsigned rn,mach_port_t receive) {
 return mach_msg2_internal(data,flags,pack(m->h.msgh_bits,sn),pack(m->h.msgh_remote_port,m->h.msgh_local_port),pack(m->h.msgh_voucher_port,m->h.msgh_id),pack(0,receive),pack(rn,0),0);
}
static int voucher_matches(mach_port_t voucher,uint64_t value) {
 unsigned char out[1024]={0};unsigned size=sizeof(out);
 kern_return_t kr=mach_voucher_extract_attr_recipe(voucher,MACH_VOUCHER_ATTR_KEY_USER_DATA,out,&size);
 uint64_t observed=0;if(size==24)memcpy(&observed,out+16,8);
 if(kr || size!=24 || observed!=value)return 0;
 size=sizeof(out);kr=mach_voucher_extract_attr_recipe(voucher,MACH_VOUCHER_ATTR_KEY_BANK,out,&size);
 char expected[128];snprintf(expected,sizeof(expected)," Bank Context for a pid %d\n",getpid());
 return kr==0 && size==16+strlen(expected)+1 && !memcmp(out+16,expected,strlen(expected)+1);
}
static int received(void *buf,uint64_t value) {struct message *m=buf;return m->h.msgh_size==sizeof(*m) && m->h.msgh_id==0x12345 && m->value==value;}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);uint64_t value=strtoull(nonce,NULL,16);mach_port_t port=0;
 check("allocate-real-receive-right",mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port)==0 && port);
 check("insert-real-send-right",mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND)==0);
 struct message m={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(m),port,0,0,0x12345},value};
 unsigned char out[256];memset(out,0,sizeof(out));
 mach_msg_return_t kr=call(&m,MQ|MACH_SEND_MSG|MACH_SEND_TIMEOUT,&m,sizeof(m),0,0);
 check("scalar-msg2-send",kr==0);
 kr=mach_msg((void *)out,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(out),port,0,0);
 check("legacy-receive-exact-msg2-nonce",kr==0 && received(out,value));
 m.value=~value;kr=mach_msg(&m.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(m),0,0,0,0);
 check("legacy-send",kr==0);memset(out,0,sizeof(out));
 kr=call(out,MACH_RCV_MSG|MACH_RCV_TIMEOUT,&m,0,sizeof(out),port);
 check("msg2-receive-exact-legacy-nonce",kr==0 && received(out,~value));
 m.value=value^0x9988776655443322ULL;
 struct vector v[2]={{(uintptr_t)&m,0,sizeof(m),0},{(uintptr_t)out,0,0,0}};
 kr=call(v,VECTOR|MQ|MACH_SEND_MSG|MACH_SEND_TIMEOUT,&m,2,0,0);
 check("vector-send-empty-aux",kr==0);
 struct message saved=m;v[0].receive=(uintptr_t)out;v[0].receive_size=sizeof(out);memset(out,0,sizeof(out));
 kr=call(v,VECTOR|MACH_RCV_MSG|MACH_RCV_TIMEOUT,&m,0,2,port);
 check("vector-distinct-receive-exact-nonce",kr==0 && received(out,m.value) && !memcmp(&m,&saved,sizeof(m)));
 kr=call(out,MACH_RCV_MSG|MACH_RCV_TIMEOUT,&m,0,sizeof(out),port);
 check("empty-queue-real-timeout",kr==MACH_RCV_TIMED_OUT);
 v[1].send_size=8;kr=call(v,VECTOR|MQ|MACH_SEND_MSG,&m,2,0,0);check("nonempty-aux-refused",kr==INVALID_OPTIONS);v[1].send_size=0;
 kr=call(&m,(1ULL<<63)|MACH_SEND_MSG,&m,sizeof(m),0,0);check("unknown-option-refused",kr==INVALID_OPTIONS);
 kr=call(&m,MQ|MACH_SEND_MSG|0x200,&m,sizeof(m),0,0);check("strict-null-reply-refused",kr==MACH_SEND_INVALID_REPLY);
 kr=call(&m,MQ|MACH_SEND_MSG|MACH_SEND_SYNC_OVERRIDE,&m,sizeof(m),0,0);check("sync-override-refused",kr==INVALID_OPTIONS);
 kr=call((void *)1,VECTOR|MQ|MACH_SEND_MSG,&m,2,0,0);check("invalid-vector-memory-refused",kr==MACH_SEND_INVALID_DATA);
 kr=call(v,VECTOR|MQ|MACH_SEND_MSG,&m,0,0,0);check("zero-vector-count-refused",kr==INVALID_OPTIONS);
 kr=mach_msg2_internal(&m,MQ|MACH_SEND_MSG,pack(m.h.msgh_bits,sizeof(m)),pack(0,0),pack(0,m.h.msgh_id),0,0,0);
 check("inconsistent-header-refused",kr==MACH_SEND_INVALID_HEADER);
 m.h.msgh_remote_port=0;kr=call(&m,MQ|MACH_SEND_MSG|MACH_SEND_TIMEOUT,&m,sizeof(m),0,0);check("real-invalid-destination-error",kr==MACH_SEND_INVALID_DEST);m.h.msgh_remote_port=port;
 unsigned char recipe[40]={0};uint32_t bank[4]={MACH_VOUCHER_ATTR_KEY_BANK,610,0,0};
 uint32_t data_header[4]={MACH_VOUCHER_ATTR_KEY_USER_DATA,MACH_VOUCHER_ATTR_USER_DATA_STORE,0,8};
 memcpy(recipe,bank,16);memcpy(recipe+16,data_header,16);memcpy(recipe+32,&value,8);
 mach_port_t voucher=0,host=mach_host_self();
 kr=host_create_mach_voucher(host,recipe,sizeof(recipe),&voucher);check("real-default-bank-object-created",kr==0 && voucher);
 if(kr==0 && voucher) {
  m.h.msgh_bits|=(MACH_MSG_TYPE_COPY_SEND<<16);m.h.msgh_voucher_port=voucher;
  saved=m;kr=call(&m,MQ|MACH_SEND_MSG|MACH_SEND_TIMEOUT,&m,sizeof(m),0,0);
  check("owned-loopback-voucher-send",kr==0 && !memcmp(&m,&saved,sizeof(m)));
  memset(out,0,sizeof(out));kr=call(out,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_VOUCHER,&m,0,sizeof(out),port);
  mach_port_t got=((mach_msg_header_t *)out)->msgh_voucher_port;
  check("actual-loopback-voucher-and-payload-received",kr==0 && received(out,m.value) && got);
  check("received-bank-pid-and-data-nonce-intact",got && voucher_matches(got,value));
  check("received-voucher-right-released",got && mach_port_deallocate(mach_task_self(),got)==0);
  int lifecycle=1;
  for(unsigned i=0;i<16 && lifecycle;i++) {
   m.value=value^i;kr=call(&m,MQ|MACH_SEND_MSG|MACH_SEND_TIMEOUT,&m,sizeof(m),0,0);
   if(kr){lifecycle=0;break;}memset(out,0,sizeof(out));
   kr=call(out,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_VOUCHER,&m,0,sizeof(out),port);got=((mach_msg_header_t *)out)->msgh_voucher_port;
   lifecycle=kr==0 && received(out,m.value) && got && voucher_matches(got,value);
   if(got && mach_port_deallocate(mach_task_self(),got))lifecycle=0;
  }
  check("repeated-preprocess-redeem-reference-lifecycle",lifecycle);
  m.h.msgh_remote_port=host;saved=m;
  kr=call(&m,MQ|MACH_SEND_MSG,&m,sizeof(m),0,0);
  check("voucher-endpoint-without-owned-receive-right-refused",kr==INVALID_OPTIONS && !memcmp(&m,&saved,sizeof(m)));
  m.h.msgh_remote_port=port;
  mach_port_type_t t=0;check("voucher-right-still-owned",mach_port_type(mach_task_self(),voucher,&t)==0 && (t&MACH_PORT_TYPE_SEND));
  check("voucher-right-released",mach_port_deallocate(mach_task_self(),voucher)==0);
 }
 kr=call(out,MACH_RCV_MSG|MACH_RCV_TIMEOUT,&m,0,sizeof(out),port);check("refused-sends-left-queue-empty",kr==MACH_RCV_TIMED_OUT);
 check("owned-port-destroyed",mach_port_destroy(mach_task_self(),port)==0);
 printf("msg2-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);return failed?3:0;
}
