#include <mach/mach.h>
#include <mach/mach_voucher_types.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* The pinned host.c calls these real MIG consumers after the trap declines. */
extern kern_return_t _kernelrpc_host_create_mach_voucher(mach_port_t,unsigned char *,unsigned,mach_port_t *);
extern kern_return_t _kernelrpc_mach_voucher_extract_attr_recipe(mach_port_t,unsigned,unsigned char *,unsigned *);
struct recipe {uint32_t key,command,previous,size;uint64_t value;};
_Static_assert(sizeof(mach_voucher_attr_recipe_data_t)==16,"recipe header ABI");
static int send_right(mach_port_t p) {mach_port_type_t type=0;return mach_port_type(mach_task_self(),p,&type)==0 && (type&MACH_PORT_TYPE_SEND);}
int main(int argc,char **argv) {
 if(argc!=3)return 2;setbuf(stdout,NULL);const char *nonce=argv[2];
 uint64_t value=strtoull(nonce,NULL,16)^0x1234567887654321ULL;
 mach_port_t host=mach_host_self(),bank=MACH_PORT_NULL,data=MACH_PORT_NULL;
 /* Captured genuine libdispatch request: BANK key3, BANK_CREATE610, no content. */
 struct recipe b={3,610,0,0,0};
 kern_return_t kb=_kernelrpc_host_create_mach_voucher(host,(void *)&b,16,&bank);
 printf("voucher-bank-rpc nonce=%s kr=%d port=%x send_right=%d\n",nonce,kb,bank,kb==0 && bank && send_right(bank));
 struct recipe input={MACH_VOUCHER_ATTR_KEY_USER_DATA,MACH_VOUCHER_ATTR_USER_DATA_STORE,0,8,value};
 kern_return_t kd=_kernelrpc_host_create_mach_voucher(host,(void *)&input,sizeof(input),&data);
 printf("voucher-data-rpc nonce=%s kr=%d port=%x send_right=%d\n",nonce,kd,data,kd==0 && data && send_right(data));
 unsigned char output[128]={0};unsigned size=sizeof(output);kern_return_t ke=KERN_FAILURE;int roundtrip=0;
 if(kd==0 && data) {
  ke=_kernelrpc_mach_voucher_extract_attr_recipe(data,MACH_VOUCHER_ATTR_KEY_USER_DATA,output,&size);
  if(ke==0 && size==sizeof(struct recipe)) {
   struct recipe r;memcpy(&r,output,sizeof(r));roundtrip=r.key==input.key && r.command==input.command && r.size==8 && r.value==value;
  }
 }
 printf("voucher-data-extract nonce=%s kr=%d bytes=%u roundtrip=%d\n",nonce,ke,size,roundtrip);
 int ok=kb==0 && bank && send_right(bank) && kd==0 && data && send_right(data) && roundtrip;
 if(kb==0 && bank)mach_port_deallocate(mach_task_self(),bank);
 if(kd==0 && data)mach_port_deallocate(mach_task_self(),data);
 printf("voucher-rpc-complete nonce=%s bank_and_data_passed=%d\n",nonce,ok);return ok?0:3;
}
