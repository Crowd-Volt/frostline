/* Bounded decoder for the measured bootstrap lookup interface (routine 207).
 * This is an explicit local service protocol, not the generic XPC decoder.
 * Port-bearing/complex requests and other routines are refused by the caller.
 * Exact admitted service names are kept below with the real allocated Mach
 * right each one resolves to; every other name is refused. The com.apple.
 * CARenderServer entry only exists after the provider registers its real
 * separately allocated receive/send right pair; until then that name is
 * refused exactly like any unknown service.
 */
#ifndef LINUX_DISPLAY_BOOTSTRAP_WIRE_H
#define LINUX_DISPLAY_BOOTSTRAP_WIRE_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdatomic.h>
struct bootstrap_lookup {
 uint64_t handle,flags,type,lookup_handle;
 int64_t targetpid;
 unsigned char instance[16];
 char name[129];
};
struct bootstrap_cursor {const unsigned char *p;size_t n,offset;};
/* The genuine libxpc client also sends this one port-bearing interface.
 * Recognizing its bounded receive layout permits an honest unsupported error
 * and normal destruction of the received SEND right. It never admits a
 * service, adopts that right, or claims the operation succeeded. */
static int bootstrap_complex_refusal(const void *bytes,size_t n) {
 if(!bytes||n<80)return 0;
 const unsigned char *b=bytes;
 uint32_t h[7];memcpy(h,b,sizeof(h));
 if(h[0]!=0x80001112U||h[1]!=80||!h[2]||!h[3]||h[4]||h[5]!=0x400002c8U||h[6]!=1)return 0;
 uint32_t port,padding;memcpy(&port,b+28,4);memcpy(&padding,b+32,4);
 if(!port||padding||b[36]||b[37]||b[38]!=17||b[39])return 0;
 static const unsigned char payload[40]={
  0x3f,0x63,0x70,0x78,5,0,0,0,0,0xf0,0,0,24,0,0,0,1,0,0,0,
  's','e','r','v','i','c','e','-','p','o','r','t',0,0,0,0,0,0xd0,0,0};
 return !memcmp(b+40,payload,sizeof(payload));
}
static int bootstrap_take(struct bootstrap_cursor *c,void *out,size_t n) {
 if(n>c->n-c->offset)return -1;
 memcpy(out,c->p+c->offset,n);c->offset+=n;return 0;
}
static int bootstrap_u32(struct bootstrap_cursor *c,uint32_t *out) {
 unsigned char b[4];if(bootstrap_take(c,b,4))return -1;
 *out=(uint32_t)b[0]|(uint32_t)b[1]<<8|(uint32_t)b[2]<<16|(uint32_t)b[3]<<24;return 0;
}
static int bootstrap_u64(struct bootstrap_cursor *c,uint64_t *out) {
 uint32_t lo,hi;if(bootstrap_u32(c,&lo)||bootstrap_u32(c,&hi))return -1;
 *out=(uint64_t)lo|(uint64_t)hi<<32;return 0;
}
static int bootstrap_padding(struct bootstrap_cursor *c) {
 while(c->offset&3){unsigned char b;if(bootstrap_take(c,&b,1)||b)return -1;}
 return 0;
}
static int bootstrap_key(struct bootstrap_cursor *c,char key[16]) {
 for(size_t i=0;i<16;i++) {
  if(bootstrap_take(c,key+i,1))return -1;
  if(!key[i])return bootstrap_padding(c);
 }
 return -1;
}
static int bootstrap_decode_request(const void *bytes,size_t n,uint32_t routine,struct bootstrap_lookup *out) {
 struct bootstrap_cursor c={bytes,n,0};uint32_t magic,version,tag,length,count,seen=0;
 memset(out,0,sizeof(*out));
 if(routine!=207&&routine!=804)return -1;
 if(bootstrap_u32(&c,&magic)||magic!=0x7870633f||bootstrap_u32(&c,&version)||version!=5||
    bootstrap_u32(&c,&tag)||tag!=0xf000||bootstrap_u32(&c,&length)||length!=n-c.offset||
    bootstrap_u32(&c,&count)||count!=(routine==207?6U:5U))return -1;
 for(uint32_t i=0;i<count;i++) {
  char key[16];uint32_t bit=0,expected=0;uint64_t value;
  if(bootstrap_key(&c,key)||bootstrap_u32(&c,&tag))return -1;
  if(!strcmp(key,"handle")){bit=1;expected=0x4000;}
  else if(!strcmp(key,"instance")){bit=2;expected=0xa000;}
  else if(!strcmp(key,"flags")){bit=4;expected=0x4000;}
  else if(!strcmp(key,"name")){bit=8;expected=0x9000;}
  else if(!strcmp(key,"type")){bit=16;expected=0x4000;}
  else if(!strcmp(key,"targetpid")){bit=32;expected=0x3000;}
  else if(!strcmp(key,"lookup-handle")){bit=64;expected=0x4000;}
  else return -1;
  if((seen&bit)||tag!=expected)return -1;
  seen|=bit;
  if(bit==2){if(bootstrap_take(&c,out->instance,16))return -1;}
  else if(bit==8) {
   uint32_t size;
   if(bootstrap_u32(&c,&size)||!size||size>sizeof(out->name)||
      bootstrap_take(&c,out->name,size)||out->name[size-1]||
      memchr(out->name,0,size-1)||bootstrap_padding(&c))return -1;
  } else {
   if(bootstrap_u64(&c,&value))return -1;
   if(bit==1)out->handle=value;
   else if(bit==4)out->flags=value;
   else if(bit==16)out->type=value;
   else if(bit==32)memcpy(&out->targetpid,&value,sizeof(value));
   else out->lookup_handle=value;
  }
 }
 return seen==(routine==207?63U:93U)&&c.offset==n?0:-1;
}
static inline int bootstrap_decode_lookup(const void *bytes,size_t n,struct bootstrap_lookup *out) {
 return bootstrap_decode_request(bytes,n,207,out);
}
static int bootstrap_lookup_supported(const struct bootstrap_lookup *r) {
 if(r->handle||r->flags||r->type!=7||r->targetpid||r->lookup_handle)return 0;
 for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 0;
 return 1;
}
/* Admitted exact names, each bound to its own real Mach right (0 = not set
 * up yet). The caller registers a right only after it is actually allocated
 * and its responder exists; lookups never fabricate a port. */
static uint32_t bootstrap_admitted_backboard = 0, bootstrap_admitted_carender = 0;
/* The mutually exclusive raw observer, transport listener or owned-child UIS
 * initialization service binds its own actual right at this exact name.
 * Admission retires before that selected owner stops. */
static _Atomic uint32_t bootstrap_admitted_frontboard_observer = 0;
/* Separate exact-name admission. No aliases to UIS/workspace/CA rights. */
static _Atomic uint32_t bootstrap_admitted_hid_delivery = 0;
static inline void bootstrap_admit_hid_delivery(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_hid_delivery,port,memory_order_release);
}
static inline void bootstrap_admit_frontboard_observer(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_frontboard_observer,port,memory_order_release);
}
static inline void bootstrap_admit_backboard_display_services(uint32_t port) {
 bootstrap_admitted_backboard = port;
}
static inline void bootstrap_admit_carender_server(uint32_t port) {
 bootstrap_admitted_carender = port;
}
static int bootstrap_lookup_error(uint32_t routine,const struct bootstrap_lookup *r) {
 if((routine!=207&&routine!=804)||!r)return 45;
 if(!strcmp(r->name,"com.apple.backboard.hid-services.xpc")) {
  if(!atomic_load_explicit(&bootstrap_admitted_hid_delivery,memory_order_acquire))return 124;
  /* Same genuine BS named endpoint API as FrontBoard: routine804, flags512,
   * zero handles/instance/target, type7. Other shapes get no right. */
  if(routine!=804||r->handle||r->flags!=512||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.frontboard.systemappservices")) {
  if(!atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire))return 124;
  /* Exact B captures bootstrap-81/135: named endpoint lookup, not the
   * routine-207 BKS/CA lookup. This grants only the actual owned port. */
  if(routine!=804||r->handle||r->flags!=512||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.CARenderServer")) {
  if(routine!=207||!bootstrap_lookup_supported(r))return 45;
  /* No right exists at this exact name until the real CA endpoint setup. */
  return bootstrap_admitted_carender?0:124;
 }
 /* No service exists at these other names, regardless of lookup policy.
  * Returning service-not-found neither admits the policy nor grants a right. */
 if(strcmp(r->name,"com.apple.backboard.display.services"))return 124;
 if(routine!=207||!bootstrap_lookup_supported(r))return 45;
 return 0;
}
/* The real right bound to an exact admitted name; 0 when none exists. */
static inline uint32_t bootstrap_lookup_port(const struct bootstrap_lookup *r) {
 if(!r)return 0;
 if(!strcmp(r->name,"com.apple.backboard.hid-services.xpc"))
  return atomic_load_explicit(&bootstrap_admitted_hid_delivery,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.frontboard.systemappservices"))
  return atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.CARenderServer"))return bootstrap_admitted_carender;
 if(!strcmp(r->name,"com.apple.backboard.display.services"))return bootstrap_admitted_backboard;
 return 0;
}
#endif
