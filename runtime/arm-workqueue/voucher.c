#include <mach/mach.h>
#include <mach/mach_voucher.h>
#include <mach/mach_voucher_types.h>
#include <mach/mach_traps.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
/* Pinned bank_types.h: empty CREATE610, extracted NULL601 debug description. */
#define BANK_CREATE 610
#define BANK_NULL 601
struct recipe { uint32_t key,command,previous,size; uint64_t value; };
_Static_assert(sizeof(mach_voucher_attr_recipe_data_t)==16,"recipe header ABI");
static unsigned checks,failed;
static const char *nonce;
static void check(const char *name,int yes) {
 ++checks;failed+=!yes;printf("voucher-check nonce=%s name=%s passed=%d\n",nonce,name,!!yes);
}
static int send_right(mach_port_t p) {mach_port_type_t type=0;return mach_port_type(mach_task_self(),p,&type)==0 && (type&MACH_PORT_TYPE_SEND);}
static kern_return_t create(mach_port_t host,void *r,unsigned n,mach_port_t *v) {return host_create_mach_voucher(host,r,n,v);}
static int data_matches(mach_port_t voucher,uint64_t value) {
 unsigned char out[1024]={0};unsigned n=sizeof(out);kern_return_t kr=mach_voucher_extract_attr_recipe(voucher,MACH_VOUCHER_ATTR_KEY_USER_DATA,out,&n);
 struct recipe r={0};if(n==sizeof(r))memcpy(&r,out,n);
 printf("voucher-data nonce=%s kr=%d bytes=%u value=%llx\n",nonce,kr,n,(unsigned long long)r.value);
 return kr==0 && n==sizeof(r) && r.key==MACH_VOUCHER_ATTR_KEY_USER_DATA && r.command==MACH_VOUCHER_ATTR_USER_DATA_STORE && r.previous==0 && r.size==8 && r.value==value;
}
static int bank_matches(mach_port_t voucher) {
 unsigned char out[1024]={0};unsigned n=sizeof(out);kern_return_t kr=mach_voucher_extract_attr_recipe(voucher,MACH_VOUCHER_ATTR_KEY_BANK,out,&n);
 struct recipe r={0};memcpy(&r,out,16);char expected[128];snprintf(expected,sizeof(expected)," Bank Context for a pid %d\n",getpid());
 printf("voucher-bank nonce=%s kr=%d bytes=%u pid=%d\n",nonce,kr,n,getpid());
 return kr==0 && n==16+strlen(expected)+1 && r.key==MACH_VOUCHER_ATTR_KEY_BANK && r.command==BANK_NULL && r.previous==0 && r.size==strlen(expected)+1 && !memcmp(out+16,expected,strlen(expected)+1);
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);
 mach_port_t host=mach_host_self(),voucher=0,copy=0;
 uint64_t value=strtoull(nonce,NULL,16)^0x1234567887654321ULL;
 unsigned char recipe[40]={0};struct recipe b={MACH_VOUCHER_ATTR_KEY_BANK,BANK_CREATE,0,0,0},d={MACH_VOUCHER_ATTR_KEY_USER_DATA,MACH_VOUCHER_ATTR_USER_DATA_STORE,0,8,value};
 memcpy(recipe,&b,16);memcpy(recipe+16,&d,24);
 mach_port_t untouched=0xabcdef01; kern_return_t kr=host_create_mach_voucher_trap(host,recipe,sizeof(recipe),&untouched);
 check("optional-create-fast-trap-declines-without-output",kr==MACH_SEND_INVALID_DEST && untouched==0xabcdef01);
 unsigned char untouched_bytes[32];memset(untouched_bytes,0xa5,sizeof(untouched_bytes));unsigned n=sizeof(untouched_bytes);
 kr=mach_voucher_extract_attr_recipe_trap(0,MACH_VOUCHER_ATTR_KEY_BANK,untouched_bytes,&n);
 unsigned char expected_bytes[32];memset(expected_bytes,0xa5,sizeof(expected_bytes));
 check("optional-extract-fast-trap-declines-without-output",kr==MACH_SEND_INVALID_DEST && n==sizeof(untouched_bytes) && !memcmp(untouched_bytes,expected_bytes,n));
 kr=create(host,recipe,sizeof(recipe),&voucher);
 printf("voucher-create nonce=%s kr=%d port=%x\n",nonce,kr,voucher);
 check("real-public-create-send-right",kr==0 && voucher && send_right(voucher));
 if(kr==0 && voucher) {
  check("actual-nonce-data-roundtrip",data_matches(voucher,value));
  check("default-bank-current-process-description",bank_matches(voucher));
  unsigned char out[32]={0};n=sizeof(out);kr=mach_voucher_extract_attr_recipe(voucher,MACH_VOUCHER_ATTR_KEY_BANK,out,&n);
  check("short-bank-output-refused",kr==KERN_NO_SPACE);
  struct recipe clone={MACH_VOUCHER_ATTR_KEY_ALL,MACH_VOUCHER_ATTR_COPY,voucher,0,0};
  kr=create(host,&clone,16,&copy);check("generic-copy-real-send-right",kr==0 && copy && send_right(copy));
  if(kr==0 && copy){check("copy-nonce-data-roundtrip",data_matches(copy,value));check("copy-bank-current-process-description",bank_matches(copy));}
  mach_port_t pre=0,redeemed=0,direct=0;
  struct recipe stage={MACH_VOUCHER_ATTR_KEY_BANK,MACH_VOUCHER_ATTR_SEND_PREPROCESS,voucher,0,0};
  kr=create(host,&stage,16,&pre);check("real-self-task-preprocessing",kr==0 && pre && send_right(pre));
  check("preprocessed-context-bound-to-current-pid",pre && bank_matches(pre));
  stage.command=MACH_VOUCHER_ATTR_AUTO_REDEEM;stage.previous=pre;
  kr=create(host,&stage,16,&redeemed);check("real-self-task-auto-redemption",kr==0 && redeemed && bank_matches(redeemed));
  stage.command=MACH_VOUCHER_ATTR_REDEEM;stage.previous=voucher;
  kr=create(host,&stage,16,&direct);check("default-self-task-redemption",kr==0 && direct && bank_matches(direct));
  check("preprocessed-reference-released",pre && mach_port_deallocate(mach_task_self(),pre)==0);
  check("auto-redeemed-reference-released",redeemed && mach_port_deallocate(mach_task_self(),redeemed)==0);
  check("direct-redeemed-reference-released",direct && mach_port_deallocate(mach_task_self(),direct)==0);
  const unsigned cmds[]={611,999};
  for(unsigned i=0;i<sizeof(cmds)/sizeof(cmds[0]);i++) {
   struct recipe unsupported={MACH_VOUCHER_ATTR_KEY_BANK,cmds[i],voucher,0,0};mach_port_t refused=0;
   kr=create(host,&unsupported,16,&refused);
   printf("voucher-unsupported nonce=%s command=%u kr=%d port=%x\n",nonce,cmds[i],kr,refused);
   check("unsupported-bank-command-refused",kr==KERN_NOT_SUPPORTED && !refused);
  }
 }
 struct recipe invalid={MACH_VOUCHER_ATTR_KEY_BANK,BANK_CREATE,0,1,0};mach_port_t refused=0;
 kr=create(host,&invalid,17,&refused);check("nonempty-create-refused",kr==KERN_INVALID_ARGUMENT && !refused);
 refused=0;kr=create(host,recipe,15,&refused);check("truncated-recipe-refused",kr!=0 && !refused);
 refused=0;kr=create(MACH_PORT_NULL,recipe,16,&refused);check("invalid-host-refused",kr!=0 && !refused);
 if(copy)check("copy-send-right-deallocated",mach_port_deallocate(mach_task_self(),copy)==0);
 if(voucher)check("original-send-right-deallocated",mach_port_deallocate(mach_task_self(),voucher)==0);
 printf("voucher-complete nonce=%s checks=%u failed=%u\n",nonce,checks,failed);
 return failed?3:0;
}
