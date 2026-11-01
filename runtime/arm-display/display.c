/* Process-local experimental software-display provider. It is not backboardd
 * and it is not the CARenderServer. Real XPC bootstrap lookup transfers real
 * Mach send rights: one for the bounded BKS screen-info endpoint describing
 * the actually allocated RGBA framebuffer below, and a separate one for the
 * bounded com.apple.CARenderServer responder. Unknown services and CA
 * operations return genuine errors; no Apple code is rewritten. An explicit
 * diagnostic switch can add a capture-only FrontBoard endpoint or a genuine
 * XPC transport listener. A separate opt-in serves an owned child's bounded
 * UIS initialization configuration through the genuine BS protocol; it creates
 * no foreground assertion, scene or input and is not a full FrontBoard host.
 */
#include <mach/mach.h>
#include <mach/ndr.h>
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <math.h>
#include <pthread.h>
#ifdef ARM_HID_DELIVERY_REFUSAL
#include <CoreFoundation/CoreFoundation.h>
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include "bootstrap_wire.h"
#define CA_DISPLAY_WIRE_MACH
#include "ca_display_wire.h"
#include "ca_display_info.h"
#ifdef ARM_UIS_INITIALIZATION
#include "../arm-uis-initialization/listener.h"
#ifdef ARM_FRONTBOARD_PROVIDER
#include "../arm-frontboard-provider/provider_bridge.h"
#ifdef ARM_HID_DELIVERY_REFUSAL
#include "../arm-hid-delivery/hid_delivery.h"
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
#ifndef ARM_HID_DELIVERY_REFUSAL
#error "the HID Observer service shares the HID delivery domain"
#endif
#include "../arm-hid-delivery/hid_observer.h"
#endif
#ifdef ARM_GENUINE_CA
#include "../arm-genuine-ca/genuine_ca_startup.h"
#endif
#endif
#endif
#ifdef ARM_GENUINE_CA_FIRST_FRAME
#if !defined(ARM_GENUINE_CA) || !defined(ARM_FRONTBOARD_PROVIDER) || !defined(ARM_UIS_INITIALIZATION)
#error "the first-frame lease needs the genuine CA server, the host scene and the full child audit"
#endif
#endif
extern mach_port_t bootstrap_port;
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern void xpc_dictionary_set_mach_send(xpc_object_t, const char *, mach_port_t);
static mach_port_t registry, display, ca, frontboard_observer;
static void *framebuffer;
static const uint32_t width=320, height=640, scale=1;
static pthread_t registry_thread, display_thread, ca_thread, frontboard_observer_thread;
enum { FRONTBOARD_XPC_MAX_PEERS=4, FRONTBOARD_XPC_MAX_MESSAGES=8 };
static dispatch_queue_t frontboard_xpc_queue;
static xpc_connection_t frontboard_xpc_listener, frontboard_xpc_peers[FRONTBOARD_XPC_MAX_PEERS];
static xpc_endpoint_t frontboard_xpc_endpoint;
static mach_port_t frontboard_xpc_port;
static xpc_object_t frontboard_xpc_messages[FRONTBOARD_XPC_MAX_MESSAGES];
static unsigned frontboard_xpc_peer_count, frontboard_xpc_message_count;
static unsigned frontboard_xpc_listener_errors, frontboard_xpc_peer_overflows;
static unsigned frontboard_xpc_peer_errors[FRONTBOARD_XPC_MAX_PEERS];
static int frontboard_xpc_peer_cancelled[FRONTBOARD_XPC_MAX_PEERS];
#ifdef ARM_UIS_INITIALIZATION
static int uis_initialization;
static void *uis_listener_owner;
static _Atomic long uis_actual_child;
static _Atomic int uis_child_alive,uis_audit_state;
static audit_token_t uis_expected_audit; /* immutable after release publication */
static _Atomic unsigned uis_record_count;
#ifdef ARM_FRONTBOARD_PROVIDER
static int frontboard_provider_enabled, frontboard_framebuffer_fd=-1;
static void *frontboard_provider_owner;
#ifdef ARM_HID_DELIVERY_REFUSAL
static void *hid_delivery_owner;
static int hid_delivery_enabled;
/* Snapshot readers and final release share this handle-lifetime guard. */
static pthread_mutex_t hid_policy_owner_lock=PTHREAD_MUTEX_INITIALIZER;
/* +1 genuine workspace listener endpoint for the HID scene-token binding;
 * guarded so final release cannot race a binding read. */
static pthread_mutex_t hid_binding_lock=PTHREAD_MUTEX_INITIALIZER;
static void *hid_scene_endpoint;
static void hid_release_delivery_owner(void);
static int hid_read_live_lease(void *unused,const audit_token_t *child,uint64_t *generation);
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
static void *hid_observer_owner;
#endif
#ifdef ARM_GENUINE_CA
/* Opt-in genuine QuartzCore render server: its returned right is the published
 * com.apple.CARenderServer and the owner stays retained until process exit. */
static int genuine_ca_enabled;
static void *genuine_ca_owner;
static struct cv_gca_startup_result genuine_ca;
#endif
static _Atomic uint64_t frontboard_resource_generation;
static _Atomic int frontboard_resource_live, frontboard_self_init_refused;
#ifdef ARM_GENUINE_CA_FIRST_FRAME
/* Lease and retirement share this lock: a copy into the framebuffer and the
 * retirement of its generation never overlap. File identity is captured at
 * mmap time; the mapping and fd are never unmapped/closed before exit. */
static pthread_mutex_t frontboard_lease_lock=PTHREAD_MUTEX_INITIALIZER;
static dev_t frontboard_framebuffer_dev;
static ino_t frontboard_framebuffer_ino;
static int frontboard_with_lease(void *unused,const struct cv_provider_resource *expected,const audit_token_t *child,
 int (*copy)(void *,const struct cv_provider_resource *),void *context);
#endif
/* Exactly one allocation in this provider process. Generation 1 is assigned
 * at registration; retirement makes it permanently unavailable, never reused. */
static int frontboard_read_resource(void *unused,struct cv_provider_resource *out);
#endif
#endif
/* The provider-owned out-of-line page: page-aligned vm_allocate region kept
 * by the sender (deallocate false on send), holding the verified binary
 * plist enumeration blob and a canonical copy for post-send comparison. */
static vm_address_t ca_ool_page;
static unsigned char ca_ool_canonical[CA_BPLIST_MAX];
static mach_msg_size_t ca_ool_len;
static struct ca_display_info_resource ca_mode_resource;
static char ca_display_uuid[37];
static void die(const char *name, int rc) {
 fprintf(stderr,"linux-display fatal %s=%d\n",name,rc);fflush(stderr);_exit(90);
}
#ifdef ARM_UIS_INITIALIZATION
static void uis_record_json(void *unused,const char *bytes,size_t length) {
 (void)unused;
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
 const size_t evidence_limit=65536;
#else
 const size_t evidence_limit=8192;
#endif
 if(!bytes||!length||length>evidence_limit)die("uis-evidence-size",EINVAL);
 unsigned index=atomic_fetch_add_explicit(&uis_record_count,1,memory_order_relaxed);
 unsigned bound=64;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled)bound=160;
#endif
 if(index>=bound)die("uis-evidence-bound",ENOSPC);
 char path[96];snprintf(path,sizeof(path),"/frames/uis-initialization-%u.json",index);
 FILE *file=fopen(path,"wbx");if(!file)die("uis-evidence-open",errno);
 if(fwrite(bytes,1,length,file)!=length||fputc('\n',file)==EOF||fclose(file))die("uis-evidence-write",EIO);
}
void linux_display_publish_child(long child) {
 if(!uis_initialization)return;
 if(child<=0||child>INT32_MAX||atomic_load_explicit(&uis_actual_child,memory_order_relaxed))
  die("uis-child-publication",EINVAL);
 atomic_store_explicit(&uis_actual_child,child,memory_order_relaxed);
 atomic_store_explicit(&uis_child_alive,1,memory_order_release);
 char record[256];int n=snprintf(record,sizeof(record),
  "{\"event\":\"actual-linux-child-published\",\"pid\":%ld,\"source\":\"parent-clone-return\",\"ui_passed\":false,\"actual_input\":false}",child);
 uis_record_json(NULL,record,(size_t)n);
}
void linux_display_child_exited(long child) {
 if(!uis_initialization)return;
 if(child!=atomic_load_explicit(&uis_actual_child,memory_order_acquire))die("uis-child-exit-owner",EINVAL);
 bootstrap_admit_hid_delivery(0);
 atomic_store_explicit(&uis_child_alive,0,memory_order_release);
 atomic_store_explicit(&uis_audit_state,2,memory_order_release);
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_close(hid_observer_owner);
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 cv_hid_delivery_close(hid_delivery_owner);
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_lock(&frontboard_lease_lock);
#endif
  atomic_store_explicit(&frontboard_resource_live,0,memory_order_release);
  atomic_store_explicit(&frontboard_resource_generation,0,memory_order_release);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_unlock(&frontboard_lease_lock);
#endif
  bootstrap_admit_frontboard_observer(0);
 }
#endif
}
static int uis_read_owned_child_audit(void *unused,audit_token_t *out) {
 (void)unused;
 if(!out||!atomic_load_explicit(&uis_child_alive,memory_order_acquire)||
    atomic_load_explicit(&uis_audit_state,memory_order_acquire)!=1)return EACCES;
 memcpy(out,&uis_expected_audit,sizeof(*out));
 if(atomic_load_explicit(&uis_audit_state,memory_order_acquire)!=1||
    !atomic_load_explicit(&uis_child_alive,memory_order_acquire))return EACCES;
 return 0;
}
static int uis_capture_child_audit(const void *bytes,size_t length,const struct bootstrap_lookup *request,
                                  uint32_t routine,unsigned bootstrap_index) {
 if(!uis_initialization||routine!=804||strcmp(request->name,"com.apple.frontboard.systemappservices"))return 0;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
  audit_token_t self;
  if(!arm_uis_capture_bootstrap_audit(bytes,length,routine,request->name,getpid(),&self)){
   atomic_store_explicit(&frontboard_self_init_refused,1,memory_order_release);
   return EACCES; /* Provider is never admitted as its own application. */
  }
 }
#endif
 /* The raw child can reach exec before its parent gets scheduled. Wait only
  * for the real parent publication; never infer a PID or substitute a token. */
 for(unsigned i=0;i<1000&&!atomic_load_explicit(&uis_child_alive,memory_order_acquire);i++)usleep(1000);
 long child=atomic_load_explicit(&uis_actual_child,memory_order_acquire);
 if(!atomic_load_explicit(&uis_child_alive,memory_order_acquire)||child<=0)return EACCES;
 audit_token_t token;
 int rc=arm_uis_capture_bootstrap_audit(bytes,length,routine,request->name,(pid_t)child,&token);
 if(rc)return rc;
 int state=atomic_load_explicit(&uis_audit_state,memory_order_acquire);
 if(state==2)return EACCES;
 if(state==1) {
  if(memcmp(&token,&uis_expected_audit,sizeof(token))) {
   atomic_store_explicit(&uis_audit_state,2,memory_order_release);return EACCES;
  }
  return 0;
 }
 char path[96];snprintf(path,sizeof(path),"/frames/uis-independent-audit.msg");
 FILE *file=fopen(path,"wbx");if(!file)die("uis-audit-open",errno);
 if(length>8192||fwrite(bytes,1,length,file)!=length||fclose(file))die("uis-audit-write",EIO);
 memcpy(&uis_expected_audit,&token,sizeof(token));
 char record[768];int n=snprintf(record,sizeof(record),
  "{\"event\":\"independent-kernel-audit-frozen\",\"source\":\"exact-routine804-bootstrap-audit-trailer\",\"bootstrap_index\":%u,\"raw_file\":\"uis-independent-audit.msg\",\"actual_child_pid\":%ld,\"audit_words\":[%u,%u,%u,%u,%u,%u,%u,%u],\"ui_passed\":false,\"actual_input\":false}",
  bootstrap_index,child,token.val[0],token.val[1],token.val[2],token.val[3],token.val[4],token.val[5],token.val[6],token.val[7]);
 uis_record_json(NULL,record,(size_t)n);
 /* Publish only after both independent raw evidence and all immutable token
  * words exist, before the successful port reply allows library adoption. */
 atomic_store_explicit(&uis_audit_state,1,memory_order_release);
 return 0;
}
static mach_port_t uis_copy_listener_port(xpc_endpoint_t endpoint) {
 typedef mach_port_t (*copy_fn)(xpc_endpoint_t);
 void *symbol=dlsym(RTLD_DEFAULT,"xpc_endpoint_copy_listener_port_4sim");
 Dl_info binding={0},anchor={0};
 static const unsigned char code[32]={0xc1,0xfe,0xff,0x17,0x71,0x8d,0xff,0x17,0x08,0x0c,0x40,0xf9,0x29,0x0c,0x40,0xf9,0x1f,0x01,0x09,0xeb,0xe0,0x17,0x9f,0x1a,0xc0,0x03,0x5f,0xd6,0x00,0x60,0x00,0x91};
 if(!symbol||!dladdr(symbol,&binding)||!dladdr((const void *)xpc_endpoint_create,&anchor)||
    !binding.dli_fname||binding.dli_fbase!=anchor.dli_fbase||
    (uintptr_t)symbol-(uintptr_t)binding.dli_fbase!=0x22e04||memcmp(symbol,code,sizeof(code)))return MACH_PORT_NULL;
 const char *suffix="/usr/lib/system/libxpc.dylib";
 size_t length=strlen(binding.dli_fname),suffix_length=strlen(suffix);
 if(length<suffix_length||strcmp(binding.dli_fname+length-suffix_length,suffix))return MACH_PORT_NULL;
 mach_port_t port=((copy_fn)symbol)(endpoint);
 char record[384];int n=snprintf(record,sizeof(record),
  "{\"event\":\"listener-port-export\",\"expected_libxpc_sha256\":\"881bf664546a48e7a3ad84da34c794f76e2557ff5cd96ce8f987aa7baac22c5b\",\"export_offset\":\"0x22e04\",\"live_code32_matched\":true,\"port\":%u,\"ui_passed\":false,\"actual_input\":false}",port);
 uis_record_json(NULL,record,(size_t)n);return port;
}
void linux_display_finish(void) {
 bootstrap_admit_hid_delivery(0);
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_close(hid_observer_owner);
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 cv_hid_delivery_close(hid_delivery_owner);
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
  bootstrap_admit_frontboard_observer(0);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_lock(&frontboard_lease_lock);
#endif
  atomic_store_explicit(&frontboard_resource_live,0,memory_order_release);
  atomic_store_explicit(&frontboard_resource_generation,0,memory_order_release);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_unlock(&frontboard_lease_lock);
#endif
 }
#endif
 if(!uis_listener_owner){
#ifdef ARM_HID_DELIVERY_REFUSAL
  hid_release_delivery_owner();
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_release(hid_observer_owner);hid_observer_owner=NULL;
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
  cv_provider_bridge_release(frontboard_provider_owner);frontboard_provider_owner=NULL;
#endif
  return;
 }
 bootstrap_admit_frontboard_observer(0);
 atomic_store_explicit(&uis_child_alive,0,memory_order_release);
 atomic_store_explicit(&uis_audit_state,2,memory_order_release);
 arm_uis_listener_stop(uis_listener_owner);uis_listener_owner=NULL;
#ifdef ARM_HID_DELIVERY_REFUSAL
 hid_release_delivery_owner();
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_release(hid_observer_owner);hid_observer_owner=NULL;
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 cv_provider_bridge_release(frontboard_provider_owner);frontboard_provider_owner=NULL;
 /* Mapping and original fd intentionally retained until finite process exit,
  * so an already executing resource check can never touch unmapped storage. */
#endif
}
#endif
/* The sim variant of MobileGestalt reads its geometry from these ordinary
 * CoreSimulator inputs. Derive them from this actual allocated display;
 * UIKit/GraphicsServices then compute their own screen and window bounds.
 * A conflicting inherited device configuration is refused, not overwritten. */
static int configure_simulator_screen(void) {
 const char *names[]={"SIMULATOR_MAINSCREEN_WIDTH","SIMULATOR_MAINSCREEN_HEIGHT","SIMULATOR_MAINSCREEN_SCALE"};
 uint32_t dimensions[]={width,height,scale};char values[3][16];
 if(!width||!height||width>=65536||height>=65536||!scale||scale>255)return EINVAL;
 for(unsigned i=0;i<3;i++) {
  snprintf(values[i],sizeof(values[i]),"%u",dimensions[i]);
  const char *inherited=getenv(names[i]);
  if(inherited&&strcmp(inherited,values[i]))return EINVAL;
 }
 for(unsigned i=0;i<3;i++)if(setenv(names[i],values[i],1))return errno;
 fprintf(stderr,"linux-display simulator-screen width=%u height=%u scale=%u source=allocated-framebuffer\n",width,height,scale);
 return 0;
}
static void *registry_main(void *unused) {
 (void)unused;unsigned request_index=0;
 for (;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} raw={0};
  /* Exact receive options observed at the genuine xpc_pipe_receive boundary:
   * message/large/interrupt/voucher plus the format-0 audit trailer. Bootstrap
   * interface messages have ID 0x40000000|routine; the ordinary XPC receive
   * helper intentionally refuses that framing. Decode the untouched inline
   * serialization with the bounded measured-interface decoder below.
   */
  int rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),registry,0,0);
  if(rc==MACH_RCV_INTERRUPTED)continue;
  if(rc)die("bootstrap-mach-receive",rc);
  if(raw.h.msgh_size<32||raw.h.msgh_size>sizeof(raw)-52||
     ((raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&!bootstrap_complex_refusal(raw.bytes,raw.h.msgh_size))||raw.h.msgh_voucher_port||
     MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||
     ((uint32_t)raw.h.msgh_id&0xffff0000U)!=0x40000000U) {
   /* Preserve the receive buffer before refusing an unknown frame. It was
    * zero-initialized above; no descriptor address is followed or admitted. */
   FILE *unknown=fopen("/frames/bootstrap-unsupported.msg","wbx");
   if(!unknown)die("unsupported-bootstrap-evidence-open",errno);
   if(fwrite(raw.bytes,1,sizeof(raw),unknown)!=sizeof(raw)||fclose(unknown))
    die("unsupported-bootstrap-evidence-write",EIO);
   fprintf(stderr,"linux-display unsupported-bootstrap id=%u size=%u bits=%x remote=%u local=%u voucher=%u buffer=%zu\n",
    (unsigned)raw.h.msgh_id,raw.h.msgh_size,raw.h.msgh_bits,raw.h.msgh_remote_port,
    raw.h.msgh_local_port,raw.h.msgh_voucher_port,sizeof(raw));
   die("unsupported-bootstrap-framing",1);
  }
  char path[96];snprintf(path,sizeof(path),"/frames/bootstrap-%u.msg",request_index++);
  /* The measured preferences read completes despite hundreds of diagnostic
   * lookups; the full app exceeds 1024 during startup and its repeated
   * diagnosticd lookups reached 16384 after 122s on h71. Retain the raw bytes
   * of the first 16384 requests; later requests are still decoded, answered
   * and logged below, only without a per-request evidence file. The harness
   * limits runtime and the request count stays finite.
   * This changes storage/work accounting, not service admission or replies. */
  if(request_index>1048576)die("bootstrap-request-bound",1);
  size_t length=raw.h.msgh_size+52;
  if(request_index<=16384) {
   FILE *evidence=fopen(path,"wbx");if(!evidence)die("bootstrap-evidence-open",errno);
   if(fwrite(raw.bytes,1,length,evidence)!=length||fclose(evidence))die("bootstrap-evidence-write",1);
  } else if(request_index==16385) {
   fprintf(stderr,"linux-display bootstrap-evidence-retention-complete files=16384 later-requests-logged-only=1\n");
  }
  uint64_t routine=(uint32_t)raw.h.msgh_id&0xffffU;
  struct bootstrap_lookup request;
  int decoded=!bootstrap_decode_request(raw.bytes+24,raw.h.msgh_size-24,(uint32_t)routine,&request);
  const char *name=decoded?request.name:"<unsupported-interface>";
  /* Snapshot the real right before the policy check. The optional observer
   * only retires its admission; its right remains alive until process exit. */
  mach_port_t service=decoded?(mach_port_t)bootstrap_lookup_port(&request):MACH_PORT_NULL;
  int error=bootstrap_lookup_error((uint32_t)routine,decoded?&request:NULL);
#ifdef ARM_UIS_INITIALIZATION
  if(!error&&uis_initialization) {
   int audit_error=uis_capture_child_audit(raw.bytes,length,&request,(uint32_t)routine,request_index-1);
   if(audit_error) {
    error=45;bootstrap_admit_frontboard_observer(0);
    fprintf(stderr,"linux-display uis-independent-audit-refused error=%d child=%ld\n",audit_error,
     atomic_load_explicit(&uis_actual_child,memory_order_acquire));
   }
  }
#endif
  int known=error==0;
  if(!known)service=MACH_PORT_NULL;
  xpc_object_t reply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
  if(!reply)die("bootstrap-reply-context",1);
  raw.h.msgh_remote_port=MACH_PORT_NULL; /* the reply object owns this actual right */
  xpc_dictionary_set_int64(reply,"error",error);
  /* Each exact admitted name routes to its own separately allocated right. */
  if(known&&!service)die("bootstrap-service-port",1);
  if(known)xpc_dictionary_set_mach_send(reply,"port",service);
  rc=xpc_pipe_routine_reply(reply);
  fprintf(stderr,"linux-display bootstrap-reply routine=%llu service=%s decoded=%d error=%d provided=%d port=%u rc=%d\n",(unsigned long long)routine,name,decoded,error,known,service,rc);
  xpc_release(reply);mach_msg_destroy(&raw.h);
  if(rc)die("bootstrap-reply",rc);
 }
}

/* Validate only inline descriptor bounds/types before asking genuine
 * mach_msg_destroy to release received rights/OOL. No attached address is
 * dereferenced by this observer. Unknown layouts remain owned by this finite
 * provider until process exit rather than guessing how to walk them. */
static int frontboard_destroyable(const unsigned char *bytes,size_t size,uint32_t *count) {
 const mach_msg_header_t *head=(const mach_msg_header_t *)bytes;*count=0;
 if(!(head->msgh_bits&MACH_MSGH_BITS_COMPLEX))return 1;
 size_t offset=sizeof(*head)+sizeof(mach_msg_body_t);
 if(size<offset)return 0;
 mach_msg_body_t body;memcpy(&body,bytes+sizeof(*head),sizeof(body));
 *count=body.msgh_descriptor_count;
 if(*count>(size-offset)/sizeof(mach_msg_type_descriptor_t))return 0;
 for(uint32_t i=0;i<*count;i++) {
  mach_msg_type_descriptor_t descriptor;
  if(size-offset<sizeof(descriptor))return 0;
  memcpy(&descriptor,bytes+offset,sizeof(descriptor));
  size_t length;
  switch(descriptor.type) {
   case MACH_MSG_PORT_DESCRIPTOR:length=sizeof(mach_msg_port_descriptor_t);break;
   case MACH_MSG_OOL_DESCRIPTOR:
   case MACH_MSG_OOL_VOLATILE_DESCRIPTOR:length=sizeof(mach_msg_ool_descriptor_t);break;
   case MACH_MSG_OOL_PORTS_DESCRIPTOR:length=sizeof(mach_msg_ool_ports_descriptor_t);break;
   case MACH_MSG_GUARDED_PORT_DESCRIPTOR:length=sizeof(mach_msg_guarded_port_descriptor_t);break;
   default:return 0;
  }
  if(length>size-offset)return 0;
  offset+=length;
 }
 return 1;
}
static void *frontboard_observer_main(void *unused) {
 (void)unused;unsigned index=0;
 /* At most 32 consumed requests and 120 one-second receive attempts. The
  * harness additionally bounds the whole app. No semantic reply is sent. */
 for(unsigned attempt=0;attempt<120&&index<32;attempt++) {
  union {mach_msg_header_t h;unsigned char bytes[16384];} raw={0};
  int rc=mach_msg(&raw.h,0x03000a06U|MACH_RCV_TIMEOUT,0,sizeof(raw),frontboard_observer,1000,0);
  if(rc==MACH_RCV_INTERRUPTED||rc==MACH_RCV_TIMED_OUT)continue;
  if(rc) {
   /* TOO_LARGE is not dequeued: its attached resources remain kernel-owned.
    * Retire admission and retain this receive right until provider exit. */
   fprintf(stderr,"linux-display frontboard-observation receive-error=%d required-size=%u cap=%zu no-reply=1\n",rc,raw.h.msgh_size,sizeof(raw));
   break;
  }
  if(raw.h.msgh_size<sizeof(raw.h)||raw.h.msgh_size>sizeof(raw)-sizeof(mach_msg_trailer_t)) {
   fprintf(stderr,"linux-display frontboard-observation unsupported-framing size=%u retained-until-exit=1\n",raw.h.msgh_size);
   break;
  }
  mach_msg_header_t head=raw.h;
  size_t offset=(head.msgh_size+3u)&~(size_t)3u;
  mach_msg_trailer_t trailer={0};memcpy(&trailer,raw.bytes+offset,sizeof(trailer));
  int trailer_valid=trailer.msgh_trailer_size>=sizeof(trailer)&&trailer.msgh_trailer_size<=sizeof(raw)-offset;
  size_t length=trailer_valid?offset+trailer.msgh_trailer_size:head.msgh_size;
  uint32_t descriptors=0;
  int destroyable=frontboard_destroyable(raw.bytes,head.msgh_size,&descriptors);
  char path[96];snprintf(path,sizeof(path),"/frames/frontboard-request-%u.msg",index);
  FILE *file=fopen(path,"wbx");if(!file)die("frontboard-evidence-open",errno);
  if(fwrite(raw.bytes,1,length,file)!=length||fclose(file))die("frontboard-evidence-write",1);
  fprintf(stderr,"linux-display frontboard-observation index=%u id=%d bits=%x size=%u captured=%zu descriptors=%u destroyable=%d no-reply=1 activation-qualified=0\n",index,head.msgh_id,head.msgh_bits,head.msgh_size,length,descriptors,destroyable);
  if(destroyable)mach_msg_destroy(&raw.h);
  snprintf(path,sizeof(path),"/frames/frontboard-request-%u.json",index++);
  file=fopen(path,"wbx");if(!file)die("frontboard-metadata-open",errno);
  int written=fprintf(file,"{\"id\":%d,\"bits\":%u,\"message_size\":%u,\"captured_bytes\":%zu,\"complex\":%s,\"descriptor_count\":%u,\"trailer_valid\":%s,\"trailer_size\":%u,\"message_destroyed\":%s,\"retained_until_provider_exit\":%s,\"capture_scope\":\"received-inline-and-trailer-only\",\"attached_addresses_dereferenced\":false,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false}\n",
   head.msgh_id,head.msgh_bits,head.msgh_size,length,(head.msgh_bits&MACH_MSGH_BITS_COMPLEX)?"true":"false",descriptors,
   trailer_valid?"true":"false",trailer_valid?trailer.msgh_trailer_size:0,destroyable?"true":"false",destroyable?"false":"true");
  int closed=fclose(file);if(written<0||closed)die("frontboard-metadata-write",1);
  if(!destroyable||!trailer_valid)break;
 }
 bootstrap_admit_frontboard_observer(0);
 fprintf(stderr,"linux-display frontboard-observation retired requests=%u semantic-replies=0 endpoint-right-retained-until-exit=1\n",index);
 return NULL;
}

/* Transport observation only. Genuine libxpc owns the check-in receive/send
 * rights and constructs peers. Retaining the first messages also retains their
 * unanswered reply resources until this finite provider exits. No semantic
 * reply, empty acknowledgement, activation or application-state change occurs.
 * All peer handlers target the same serial queue, which owns these bounds. */
static const char *frontboard_xpc_type(xpc_object_t value) {
 if(!value)return "null-input";
 xpc_type_t type=xpc_get_type(value);
 if(type==XPC_TYPE_DICTIONARY)return "dictionary";
 if(type==XPC_TYPE_CONNECTION)return "connection";
 if(type==XPC_TYPE_ERROR)return "error";
 if(type==XPC_TYPE_STRING)return "string";
 if(type==XPC_TYPE_UINT64)return "uint64";
 if(type==XPC_TYPE_INT64)return "int64";
 if(type==XPC_TYPE_BOOL)return "bool";
 if(type==XPC_TYPE_DOUBLE)return "double";
 if(type==XPC_TYPE_DATA)return "data";
 if(type==XPC_TYPE_ARRAY)return "array";
 if(type==XPC_TYPE_ENDPOINT)return "endpoint";
 if(type==XPC_TYPE_UUID)return "uuid";
 if(type==XPC_TYPE_NULL)return "null";
 return "other";
}
static void frontboard_json_string(FILE *file,const char *bytes,size_t length,size_t bound) {
 fputc('"',file);
 if(bytes)for(size_t i=0;i<length&&i<bound;i++) {
  unsigned char c=(unsigned char)bytes[i];
  if(c=='"'||c=='\\')fprintf(file,"\\%c",c);
  else if(c<0x20||c>=0x7f)fprintf(file,"\\u%04x",c);
  else fputc(c,file);
 }
 fputc('"',file);
}
static void frontboard_xpc_value(FILE *file,xpc_object_t value) {
 fprintf(file,"{\"type\":\"%s\"",frontboard_xpc_type(value));
 if(value) {
  xpc_type_t type=xpc_get_type(value);
  if(type==XPC_TYPE_UINT64)fprintf(file,",\"value\":%llu",(unsigned long long)xpc_uint64_get_value(value));
  else if(type==XPC_TYPE_INT64)fprintf(file,",\"value\":%lld",(long long)xpc_int64_get_value(value));
  else if(type==XPC_TYPE_BOOL)fprintf(file,",\"value\":%s",xpc_bool_get_value(value)?"true":"false");
  else if(type==XPC_TYPE_DOUBLE) {
   double number=xpc_double_get_value(value);uint64_t bits;memcpy(&bits,&number,sizeof(bits));
   if(isfinite(number))fprintf(file,",\"value\":%.17g",number);
   else fprintf(file,",\"nonfinite_bits\":\"%016llx\"",(unsigned long long)bits);
  } else if(type==XPC_TYPE_STRING) {
   size_t length=xpc_string_get_length(value);const char *bytes=xpc_string_get_string_ptr(value);
   fprintf(file,",\"bytes\":%zu,\"truncated\":%s,\"value\":",length,length>256?"true":"false");
   frontboard_json_string(file,bytes,bytes?length:0,256);
  } else if(type==XPC_TYPE_DATA)fprintf(file,",\"bytes\":%zu",xpc_data_get_length(value));
  else if(type==XPC_TYPE_ARRAY)fprintf(file,",\"count\":%zu",xpc_array_get_count(value));
  else if(type==XPC_TYPE_DICTIONARY)fprintf(file,",\"count\":%zu",xpc_dictionary_get_count(value));
  else if(type==XPC_TYPE_UUID) {
   const unsigned char *bytes=xpc_uuid_get_bytes(value);fputs(",\"hex\":\"",file);
   if(bytes)for(unsigned i=0;i<16;i++)fprintf(file,"%02x",bytes[i]);
   fputc('"',file);
  }
 }
 fputc('}',file);
}
static void frontboard_xpc_record(unsigned index,unsigned peer_index,xpc_object_t message) {
 char path[96];snprintf(path,sizeof(path),"/frames/frontboard-xpc-%u.json",index);
 FILE *file=fopen(path,"wbx");if(!file)die("frontboard-xpc-evidence-open",errno);
 fprintf(file,"{\"kind\":\"frontboard-xpc-transport-observation\",\"index\":%u,\"peer_index\":%u,\"peer_pid_observed\":false,\"listener_binding\":\"frontboard-xpc-listener.json\",\"type\":\"%s\",\"string_encoding\":\"escaped-byte-prefix\",\"retained_until_provider_exit\":true,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false",
  index,peer_index,frontboard_xpc_type(message));
 char *description=xpc_copy_description(message);
 if(description) {
  size_t length=strnlen(description,8193);
  char raw_path[112];snprintf(raw_path,sizeof(raw_path),"/frames/frontboard-xpc-%u.description.txt",index);
  FILE *raw=fopen(raw_path,"wbx");if(!raw)die("frontboard-xpc-description-open",errno);
  size_t raw_length=length>8192?8192:length;
  int raw_failed=fwrite(description,1,raw_length,raw)!=raw_length;
  if(fclose(raw)||raw_failed)die("frontboard-xpc-description-write",1);
  fprintf(file,",\"description_truncated\":%s,\"description\":",length>8192?"true":"false");
  frontboard_json_string(file,description,length,1024);
  fprintf(file,",\"description_json_prefix_truncated\":%s,\"description_file\":\"frontboard-xpc-%u.description.txt\"",length>1024?"true":"false",index);
  free(description);
 } else fputs(",\"description_unavailable\":true",file);
 if(xpc_get_type(message)==XPC_TYPE_DICTIONARY) {
  size_t count=xpc_dictionary_get_count(message);__block unsigned entries=0;__block int budget_truncated=0;
  fprintf(file,",\"dictionary_count\":%zu,\"entries_truncated\":%s,\"entries\":[",count,count>64?"true":"false");
  xpc_dictionary_apply(message,^bool(const char *key,xpc_object_t value) {
   if(entries>=64)return false;
   long position=ftell(file);if(position<0)die("frontboard-xpc-evidence-position",errno);
   /* Worst-case byte escaping for one key/value stays below the 16 KiB
    * record cap. The separate raw description has its own 8 KiB cap. */
   if(position>11000){budget_truncated=1;return false;}
   if(entries++)fputc(',',file);
   size_t length=strnlen(key,257);fputs("{\"key\":",file);frontboard_json_string(file,key,length,256);
   fprintf(file,",\"key_truncated\":%s,\"value\":",length>256?"true":"false");
   frontboard_xpc_value(file,value);fputc('}',file);return true;
  });
  fprintf(file,"],\"entries_budget_truncated\":%s",budget_truncated?"true":"false");
 } else {fputs(",\"value\":",file);frontboard_xpc_value(file,message);}
 fputs("}\n",file);int failed=ferror(file);if(fclose(file)||failed)die("frontboard-xpc-evidence-write",1);
 fprintf(stderr,"linux-display frontboard-xpc-message index=%u peer=%u peer-pid-unobserved=1 type=%s retained=1 semantic-reply=0 activation-qualified=0\n",
  index,peer_index,frontboard_xpc_type(message));
}
static void frontboard_xpc_peer_event(unsigned peer_index,xpc_object_t message) {
 if(!message||xpc_get_type(message)==XPC_TYPE_ERROR) {
  if(frontboard_xpc_peer_errors[peer_index]++<4)
   fprintf(stderr,"linux-display frontboard-xpc-peer-event peer=%u type=%s semantic-reply=0\n",peer_index,frontboard_xpc_type(message));
  return;
 }
 if(frontboard_xpc_peer_cancelled[peer_index])return;
 if(frontboard_xpc_message_count>=FRONTBOARD_XPC_MAX_MESSAGES) {
  frontboard_xpc_peer_cancelled[peer_index]=1;
  bootstrap_admit_frontboard_observer(0);
  fprintf(stderr,"linux-display frontboard-xpc-refused peer=%u error=%d reason=message-retention-bound semantic-reply=0\n",peer_index,ENOSPC);
  xpc_connection_cancel(frontboard_xpc_peers[peer_index]);return;
 }
 unsigned index=frontboard_xpc_message_count++;
 xpc_retain(message);frontboard_xpc_messages[index]=message;
 frontboard_xpc_record(index,peer_index,message);
}
static int frontboard_xpc_start(void) {
 typedef mach_port_t (*copy_listener_port_fn)(xpc_endpoint_t);
 void *symbol=dlsym(RTLD_DEFAULT,"xpc_endpoint_copy_listener_port_4sim");
 Dl_info binding={0},anchor={0};
 static const unsigned char pinned_code[32]={0xc1,0xfe,0xff,0x17,0x71,0x8d,0xff,0x17,0x08,0x0c,0x40,0xf9,0x29,0x0c,0x40,0xf9,0x1f,0x01,0x09,0xeb,0xe0,0x17,0x9f,0x1a,0xc0,0x03,0x5f,0xd6,0x00,0x60,0x00,0x91};
 if(!symbol||!dladdr(symbol,&binding)||!dladdr((const void *)xpc_endpoint_create,&anchor)||
    !binding.dli_fname||binding.dli_fbase!=anchor.dli_fbase||
    (uintptr_t)symbol-(uintptr_t)binding.dli_fbase!=0x22e04||
    memcmp(symbol,pinned_code,sizeof(pinned_code)))return ENOTSUP;
 const char *suffix="/usr/lib/system/libxpc.dylib";size_t path_length=strlen(binding.dli_fname),suffix_length=strlen(suffix);
 if(path_length<suffix_length||strcmp(binding.dli_fname+path_length-suffix_length,suffix))return ENOTSUP;
 frontboard_xpc_queue=dispatch_queue_create("com.rowan.display.frontboard-xpc",DISPATCH_QUEUE_SERIAL);
 if(!frontboard_xpc_queue)return ENOMEM;
 int rc=0;
 frontboard_xpc_listener=xpc_connection_create(NULL,frontboard_xpc_queue);
 if(!frontboard_xpc_listener){rc=ENOMEM;goto failed;}
 xpc_connection_set_event_handler(frontboard_xpc_listener,^(xpc_object_t event) {
  if(!event||xpc_get_type(event)!=XPC_TYPE_CONNECTION) {
   if(frontboard_xpc_listener_errors++<4)
    fprintf(stderr,"linux-display frontboard-xpc-listener-event type=%s semantic-reply=0\n",frontboard_xpc_type(event));
   return;
  }
  xpc_connection_t peer=(xpc_connection_t)event;
  if(frontboard_xpc_peer_count>=FRONTBOARD_XPC_MAX_PEERS) {
   bootstrap_admit_frontboard_observer(0);
   if(!frontboard_xpc_peer_overflows++)
    fprintf(stderr,"linux-display frontboard-xpc-refused error=%d reason=peer-retention-bound semantic-reply=0\n",ENOSPC);
   xpc_connection_cancel(peer);return;
  }
  unsigned index=frontboard_xpc_peer_count++;
  xpc_retain(peer);frontboard_xpc_peers[index]=peer;
  xpc_connection_set_target_queue(peer,frontboard_xpc_queue);
  xpc_connection_set_event_handler(peer,^(xpc_object_t message){frontboard_xpc_peer_event(index,message);});
  fprintf(stderr,"linux-display frontboard-xpc-peer index=%u peer-pid-unobserved=1 retained=1 semantic-reply=0\n",index);
  xpc_connection_resume(peer);
 });
 xpc_connection_resume(frontboard_xpc_listener);
 frontboard_xpc_endpoint=xpc_endpoint_create(frontboard_xpc_listener);
 if(!frontboard_xpc_endpoint){rc=EIO;goto failed;}
 frontboard_xpc_port=((copy_listener_port_fn)symbol)(frontboard_xpc_endpoint);
 if(!MACH_PORT_VALID(frontboard_xpc_port)){rc=EIO;goto failed;}
 mach_port_type_t type=0;rc=mach_port_type(mach_task_self(),frontboard_xpc_port,&type);
 if(rc)goto failed;
 if(!(type&MACH_PORT_TYPE_SEND)){rc=EPROTO;goto failed;}
 FILE *file=fopen("/frames/frontboard-xpc-listener.json","wbx");if(!file){rc=errno;goto failed;}
 fprintf(file,"{\"kind\":\"frontboard-xpc-transport-listener\",\"image\":");frontboard_json_string(file,binding.dli_fname,path_length,1024);
 fputs(",\"symbol\":",file);frontboard_json_string(file,binding.dli_sname,binding.dli_sname?strlen(binding.dli_sname):0,128);
 fprintf(file,",\"expected_image_sha256\":\"881bf664546a48e7a3ad84da34c794f76e2557ff5cd96ce8f987aa7baac22c5b\",\"image_base\":\"%p\",\"export_address\":\"%p\",\"export_offset\":\"0x22e04\",\"live_code32_matched\":true,\"listener_port\":%u,\"send_right_verified\":true,\"max_retained_peers\":%u,\"max_retained_messages\":%u,\"retained_until_provider_exit\":true,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false}\n",
  binding.dli_fbase,symbol,frontboard_xpc_port,FRONTBOARD_XPC_MAX_PEERS,FRONTBOARD_XPC_MAX_MESSAGES);
 int write_failed=ferror(file);if(fclose(file)||write_failed){rc=EIO;goto failed;}
 bootstrap_admit_frontboard_observer(frontboard_xpc_port);
 fprintf(stderr,"linux-display frontboard-xpc-listener started port=%u peers-bound=%u messages-bound=%u transport-only=1 semantic-replies=0\n",frontboard_xpc_port,FRONTBOARD_XPC_MAX_PEERS,FRONTBOARD_XPC_MAX_MESSAGES);
 return 0;
failed:
 if(MACH_PORT_VALID(frontboard_xpc_port))mach_port_deallocate(mach_task_self(),frontboard_xpc_port);
 frontboard_xpc_port=MACH_PORT_NULL;
 if(frontboard_xpc_endpoint)xpc_release(frontboard_xpc_endpoint);
 frontboard_xpc_endpoint=NULL;
 if(frontboard_xpc_listener){xpc_connection_cancel(frontboard_xpc_listener);xpc_release(frontboard_xpc_listener);}
 frontboard_xpc_listener=NULL;
 dispatch_release(frontboard_xpc_queue);frontboard_xpc_queue=NULL;
 return rc;
}

struct info_reply {mach_msg_header_t h;NDR_record_t ndr;int32_t rc;float w,hgt,scale,reserved;uint32_t external,disabled;};
_Static_assert(sizeof(struct info_reply)==60,"pinned BKS screen-info response layout");
static void *display_main(void *unused) {
 (void)unused;
 for (;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} request={0};
  int rc=mach_msg(&request.h,MACH_RCV_MSG|MACH_RCV_LARGE,0,sizeof(request),display,0,0);
  if(rc)die("display-receive",rc);
  fprintf(stderr,"linux-display mach-request id=%d size=%u bits=%x reply=%u\n",request.h.msgh_id,request.h.msgh_size,request.h.msgh_bits,request.h.msgh_remote_port);
  int known=request.h.msgh_id==6001012 && request.h.msgh_size==24 && !(request.h.msgh_bits&MACH_MSGH_BITS_COMPLEX);
  struct info_reply reply={0};reply.h.msgh_bits=MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(request.h.msgh_bits),0);
  reply.h.msgh_size=known?sizeof(reply):36;reply.h.msgh_remote_port=request.h.msgh_remote_port;
  reply.h.msgh_id=request.h.msgh_id+100;reply.ndr=NDR_record;reply.rc=known?0:-303;
  if(known){reply.w=(float)width;reply.hgt=(float)height;reply.scale=(float)scale;reply.reserved=0;}
  rc=mach_msg(&reply.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,reply.h.msgh_size,0,0,1000,0);
  fprintf(stderr,"linux-display mach-reply known=%d rc=%d dimensions=%ux%u framebuffer=%p\n",known,rc,width,height,framebuffer);
  request.h.msgh_remote_port=MACH_PORT_NULL;mach_msg_destroy(&request.h);
  if(rc)die("display-reply",rc);
 }
}

/* Encode and verify the enumeration blob once, then keep it in a page-aligned
 * Mach-allocated region the provider owns for the process lifetime. The
 * encoding is pure C and re-checked by an independent structural walk; a
 * failure refuses to start the endpoint instead of sending bad bytes. */
static int ca_prepare_display_blob(void) {
 size_t n=ca_display_bplist_encode(ca_ool_canonical,sizeof(ca_ool_canonical),CA_DISPLAY_ID,CA_DISPLAY_NAME,CA_DISPLAY_DEVICE_NAME);
 if(!n||!ca_display_bplist_verify(ca_ool_canonical,n,CA_DISPLAY_ID,CA_DISPLAY_NAME,CA_DISPLAY_DEVICE_NAME))return EINVAL;
 vm_address_t page=0;
 kern_return_t rc=vm_allocate(mach_task_self(),&page,CA_BPLIST_MAX,VM_FLAGS_ANYWHERE);
 if(rc)return (int)rc;
 memcpy((void *)(uintptr_t)page,ca_ool_canonical,n);
 ca_ool_page=page;ca_ool_len=(mach_msg_size_t)n;
 fprintf(stderr,"linux-display ca-bplist bytes=%zu page=%p verified=1\n",n,(void *)(uintptr_t)page);
 return 0;
}
static int ca_prepare_display_mode(void) {
 int page_size=getpagesize();if(page_size<4096)return EINVAL;
 vm_address_t page=0;
 kern_return_t rc=vm_allocate(mach_task_self(),&page,(vm_size_t)page_size,VM_FLAGS_ANYWHERE);
 if(rc)return (int)rc;
 uint64_t mode=ca_display_info_mode(width,height);if(!mode)return EINVAL;
 ca_display_info_put64((unsigned char *)(uintptr_t)page,mode);
 /* This namespace owns one display. Assign its identity from the provider
  * process and resource id; it is not an Apple hardware/device identifier. */
 snprintf(ca_display_uuid,sizeof(ca_display_uuid),"%08x-0000-4000-8000-%012x",(unsigned)getpid(),CA_DISPLAY_ID);
 static const char product[]="Linux software framebuffer";
 ca_mode_resource=(struct ca_display_info_resource){
  .width=width,.height=height,.scale=scale,.display_id=CA_DISPLAY_ID,.provider_pid=(uint32_t)getpid(),
  .modes_address=page,.modes_allocation_bytes=(size_t)page_size,.page_size=(size_t)page_size,
  .uuid={ca_display_uuid,sizeof(ca_display_uuid)},.container_id={ca_display_uuid,sizeof(ca_display_uuid)},
  .product_name={product,sizeof(product)}
 };
 memcpy(ca_mode_resource.ndr,&NDR_record,sizeof(NDR_record_t));
 unsigned char proof[CA_DISPLAY_INFO_MAX_REPLY_SIZE];size_t fixed=0;
 if(!ca_display_info_encode(proof,sizeof(proof),&ca_mode_resource,&fixed))return EINVAL;
 FILE *f=fopen("/frames/ca-mode.bin","wbx");if(!f)return errno;
 if(fwrite((void *)(uintptr_t)page,1,8,f)!=8||fclose(f))return EIO;
 fprintf(stderr,"linux-display ca-mode id=%u uuid=%s page=%p allocated=%d mode=%llx framebuffer=%ux%u scale=%u nominal-hz=%u frame-clock-qualified=0\n",CA_DISPLAY_ID,ca_display_uuid,(void *)(uintptr_t)page,page_size,(unsigned long long)mode,width,height,scale,CA_DISPLAY_INFO_NOMINAL_HZ);
 return 0;
}
/* com.apple.CARenderServer responder: a real separately allocated receive
 * right with its own bounded thread, distinct from the BKS endpoint above.
 * The validation ladder mirrors the pinned __XGetDisplays exactly: complex
 * bit, exact 36-byte size, format-0 trailer type and a trailer larger than
 * 0x1f, then the scalar arg (the pinned client always sends zero; the pinned
 * server answers any other value with RetCode 5). The NDR equality check is
 * an extra strict gate on top. GetDisplayInfo describes this allocated
 * software framebuffer and retained mode page. Optional resources are absent
 * through the pinned server's null paths; opaque metadata remains experimental
 * defaults. All other operations return real errors. This advertises no
 * render submission, frame-clock, input or UIKit acceptance qualification. */
static void *ca_main(void *unused) {
 (void)unused;unsigned request_index=0;
 for(;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} raw={0};
  /* Receive with the same measured options as the bootstrap boundary:
   * message/large/voucher plus the format-0 audit trailer (52 bytes
   * observed). The pinned server validates that trailer, so the mirrored
   * checks below need it present. */
  int rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),ca,0,0);
  if(rc==MACH_RCV_INTERRUPTED)continue;
  if(rc)die("ca-mach-receive",rc);
  if(raw.h.msgh_size<24||raw.h.msgh_size>sizeof(raw)-52)die("ca-request-bound",1);
  if(request_index>=16384)die("ca-request-bound",1);
  unsigned index=request_index++;
  /* Preserve the raw bounded request bytes plus the actual received trailer. */
  size_t trailer_offset=(raw.h.msgh_size+3u)&~(size_t)3u;
  mach_msg_trailer_t *trailer=(mach_msg_trailer_t *)(raw.bytes+trailer_offset);
  size_t trailer_bytes=trailer->msgh_trailer_size>=8&&trailer->msgh_trailer_size<=sizeof(raw)-trailer_offset?trailer->msgh_trailer_size:8;
  char path[96];snprintf(path,sizeof(path),"/frames/ca-request-%u.msg",index);
  FILE *evidence=fopen(path,"wbx");if(!evidence)die("ca-evidence-open",errno);
  size_t length=trailer_offset+trailer_bytes;
  if(fwrite(raw.bytes,1,length,evidence)!=length||fclose(evidence))die("ca-evidence-write",1);
  uint32_t id=(uint32_t)raw.h.msgh_id,arg=0;
  int ndr_ok=raw.h.msgh_size>=CA_GETDISPLAYS_REQUEST_SIZE&&memcmp(raw.bytes+24,&NDR_record,sizeof(NDR_record_t))==0;
  kern_return_t retcode=MIG_BAD_ID;
  if(id==CA_GETDISPLAYS_REQUEST_ID||id==CA_GETDISPLAYINFO_REQUEST_ID) {
   if(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)retcode=MIG_BAD_ARGUMENTS;
   else if(raw.h.msgh_size!=CA_GETDISPLAYS_REQUEST_SIZE)retcode=MIG_BAD_ARGUMENTS;
   else if(trailer->msgh_trailer_type!=0||trailer->msgh_trailer_size<=0x1f)retcode=MIG_ARRAY_TOO_LARGE;
   else {
    memcpy(&arg,raw.bytes+32,4);
    if(!ndr_ok)retcode=MIG_TYPE_ERROR;
    else if(id==CA_GETDISPLAYS_REQUEST_ID)retcode=arg?5:0;
    else retcode=arg==CA_DISPLAY_ID?0:KERN_INVALID_ARGUMENT;
   }
  }
  if(id==CA_GETDISPLAYS_REQUEST_ID&&retcode==0) {
   struct ca_getdisplays_reply reply;memset(&reply,0,sizeof(reply));
   reply.head.msgh_bits=MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.head.msgh_size=CA_GETDISPLAYS_REPLY_SIZE;
   reply.head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.head.msgh_local_port=MACH_PORT_NULL; /* the pinned client requires a null received remote port */
   reply.head.msgh_voucher_port=MACH_PORT_NULL;
   reply.head.msgh_id=(mach_msg_id_t)CA_GETDISPLAYS_REPLY_ID;
   reply.body.msgh_descriptor_count=1;
   /* Out-of-line ownership: the page-aligned vm_allocate region is kept by
    * the provider (deallocate false) and never written again, so it can be
    * re-sent. The pinned server instead deallocates a fresh page per call;
    * the pinned client accepts both since it only checks the descriptor
    * type byte, the size and the byte count. */
   reply.displays.address=(void *)(uintptr_t)ca_ool_page;
   reply.displays.size=ca_ool_len;
   reply.displays.deallocate=0;
   reply.displays.copy=MACH_MSG_VIRTUAL_COPY;
   reply.displays.pad1=0;
   reply.displays.type=MACH_MSG_OOL_DESCRIPTOR;
   reply.ndr=NDR_record;
   reply.count=ca_ool_len; /* the pinned client requires count == descriptor size */
   rc=mach_msg(&reply.head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(reply),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-reply",rc);
   /* The kept owned page must still hold exactly the emitted bytes. */
   if(memcmp((const void *)(uintptr_t)ca_ool_page,ca_ool_canonical,ca_ool_len)!=0)die("ca-ool-unchanged",1);
   snprintf(path,sizeof(path),"/frames/ca-request-%u.bplist",index);
   FILE *blob=fopen(path,"wbx");if(!blob)die("ca-evidence-open",errno);
   if(fwrite((const void *)(uintptr_t)ca_ool_page,1,ca_ool_len,blob)!=ca_ool_len||fclose(blob))die("ca-evidence-write",1);
   fprintf(stderr,"linux-display ca-reply getdisplays index=%u arg=%u ool=%u page=%p rc=%d unchanged=1\n",index,arg,(unsigned)ca_ool_len,(void *)(uintptr_t)ca_ool_page,rc);
  } else if(id==CA_GETDISPLAYINFO_REQUEST_ID&&retcode==0) {
   union {mach_msg_header_t head;unsigned char bytes[CA_DISPLAY_INFO_MAX_REPLY_SIZE];} reply;
   size_t fixed=0,size=ca_display_info_encode(reply.bytes,sizeof(reply),&ca_mode_resource,&fixed);
   if(!size)die("ca-info-encode",1);
   reply.head.msgh_bits=MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.head.msgh_size=(mach_msg_size_t)size;reply.head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.head.msgh_id=CA_GETDISPLAYINFO_REPLY_ID;
   snprintf(path,sizeof(path),"/frames/ca-request-%u.info",index);
   FILE *f=fopen(path,"wbx");if(!f)die("ca-info-evidence-open",errno);
   if(fwrite(reply.bytes,1,size,f)!=size||fclose(f))die("ca-info-evidence-write",1);
   rc=mach_msg(&reply.head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,(mach_msg_size_t)size,0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-info-reply",rc);
   uint64_t mode=ca_display_info_mode(width,height);unsigned char expected[8];ca_display_info_put64(expected,mode);
   if(memcmp((void *)(uintptr_t)ca_mode_resource.modes_address,expected,8))die("ca-mode-unchanged",1);
   fprintf(stderr,"linux-display ca-reply getdisplayinfo index=%u id=%u size=%zu fixed=%zu mode=%llx nominal-hz=%u rc=0 retained=1 frame-clock-qualified=0\n",index,arg,size,fixed,(unsigned long long)mode,CA_DISPLAY_INFO_NOMINAL_HZ);
  } else {
   mig_reply_error_t reply;memset(&reply,0,sizeof(reply));
   reply.Head.msgh_bits=MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.Head.msgh_size=sizeof(reply);
   reply.Head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.Head.msgh_local_port=MACH_PORT_NULL;
   reply.Head.msgh_voucher_port=MACH_PORT_NULL;
   reply.Head.msgh_id=(mach_msg_id_t)(id+100);
   reply.NDR=NDR_record;
   reply.RetCode=retcode;
   rc=mach_msg(&reply.Head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(reply),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-reply",rc);
   fprintf(stderr,"linux-display ca-reply error id=%u reply-id=%u retcode=%d size=%u\n",id,id+100,(int)retcode,(unsigned)sizeof(reply));
  }
  fprintf(stderr,"linux-display ca-request index=%u id=%u size=%u bits=%x voucher=%u arg=%u ndr=%d trailer=%u trailer-type=%u retcode=%d\n",index,id,raw.h.msgh_size,raw.h.msgh_bits,raw.h.msgh_voucher_port,arg,ndr_ok,(unsigned)trailer_bytes,trailer->msgh_trailer_type,(int)retcode);
  raw.h.msgh_remote_port=MACH_PORT_NULL;mach_msg_destroy(&raw.h);
 }
}
#ifdef ARM_FRONTBOARD_PROVIDER
static int frontboard_read_resource(void *unused,struct cv_provider_resource *out) {
 (void)unused;
 if(!out || !frontboard_provider_enabled || !atomic_load_explicit(&frontboard_resource_live,memory_order_acquire) ||
    atomic_load_explicit(&frontboard_self_init_refused,memory_order_acquire))return ECANCELED;
 uint64_t generation=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire);
 mach_port_t workspace=atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire);
 if(!generation || !workspace || !framebuffer || framebuffer==MAP_FAILED || frontboard_framebuffer_fd<0 ||
    bootstrap_admitted_backboard!=display || bootstrap_admitted_carender!=ca)return ESTALE;
#ifdef ARM_GENUINE_CA
 /* Genuine server: the published right is the one the genuine receiver returned,
  * still held SEND+RECEIVE below, and the display is its registered virtual display. */
 if(genuine_ca_enabled){
  if(!genuine_ca_owner || ca!=genuine_ca.server_port || !genuine_ca.display_id ||
     genuine_ca.width!=width || genuine_ca.height!=height || genuine_ca.scale!=(double)scale)return ESTALE;
 } else
#endif
 if(ca_mode_resource.display_id!=CA_DISPLAY_ID || ca_mode_resource.provider_pid!=(uint32_t)getpid() ||
    ca_mode_resource.width!=width || ca_mode_resource.height!=height || ca_mode_resource.scale!=scale ||
    !ca_mode_resource.modes_address || ca_mode_resource.modes_allocation_bytes<4096)return ESTALE;
 struct stat st;
 if(fstat(frontboard_framebuffer_fd,&st))return errno;
 if(!S_ISREG(st.st_mode) || st.st_size!=(off_t)((size_t)width*height*4))return ESTALE;
 /* All four rights are the existing owned receive/send pairs. */
 mach_port_t rights[]={registry,display,ca,workspace};
 for(unsigned i=0;i<4;i++){
  mach_port_type_t type=0;kern_return_t kr=mach_port_type(mach_task_self(),rights[i],&type);
  if(kr || !(type&MACH_PORT_TYPE_SEND) || (i<3 && !(type&MACH_PORT_TYPE_RECEIVE)))return ESTALE;
 }
#ifdef ARM_GENUINE_CA
 if(genuine_ca_enabled){
  /* No synthetic mode page or UUID exists in this mode; genuine_ca names the server and display. */
  *out=(struct cv_provider_resource){.framebuffer_fd=frontboard_framebuffer_fd,
   .framebuffer_address=framebuffer,.framebuffer_bytes=(size_t)width*height*4,.row_bytes=(size_t)width*4,
   .width=width,.height=height,.scale=scale,.display_id=genuine_ca.display_id,
   .provider_pid=(uint32_t)getpid(),.generation=generation,.registry=registry,.bks=display,.ca=ca,.workspace=workspace,
   .genuine_ca_server=1};
  memcpy(out->genuine_display_name,genuine_ca.name,sizeof(out->genuine_display_name));
 } else {
#endif
 uint64_t actual_mode=0;memcpy(&actual_mode,(const void *)(uintptr_t)ca_mode_resource.modes_address,sizeof(actual_mode));
 if(actual_mode!=ca_display_info_mode(width,height))return ESTALE;
 *out=(struct cv_provider_resource){.framebuffer_fd=frontboard_framebuffer_fd,
  .framebuffer_address=framebuffer,.framebuffer_bytes=(size_t)width*height*4,.row_bytes=(size_t)width*4,
  .width=width,.height=height,.scale=scale,.display_id=ca_mode_resource.display_id,
  .provider_pid=(uint32_t)getpid(),.generation=generation,.registry=registry,.bks=display,.ca=ca,.workspace=workspace,
  .mode_address=(uintptr_t)ca_mode_resource.modes_address,.mode_allocation_bytes=ca_mode_resource.modes_allocation_bytes};
 memcpy(out->display_uuid,ca_display_uuid,sizeof(out->display_uuid));
#ifdef ARM_GENUINE_CA
 }
#endif
 if(!atomic_load_explicit(&frontboard_resource_live,memory_order_acquire) ||
    generation!=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire) ||
    workspace!=atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire) ||
    atomic_load_explicit(&frontboard_self_init_refused,memory_order_acquire))return ECANCELED;
 return 0;
}
#ifdef ARM_GENUINE_CA_FIRST_FRAME
static int frontboard_same_resource(const struct cv_provider_resource *a,const struct cv_provider_resource *b) {
 /* Field comparisons: no padding bytes compared. */
 return a->framebuffer_fd==b->framebuffer_fd && a->framebuffer_address==b->framebuffer_address &&
  a->framebuffer_bytes==b->framebuffer_bytes && a->row_bytes==b->row_bytes && a->width==b->width &&
  a->height==b->height && a->scale==b->scale && a->display_id==b->display_id &&
  a->provider_pid==b->provider_pid && a->generation==b->generation && a->registry==b->registry &&
  a->bks==b->bks && a->ca==b->ca && a->workspace==b->workspace && a->mode_address==b->mode_address &&
  a->mode_allocation_bytes==b->mode_allocation_bytes &&
  !memcmp(a->display_uuid,b->display_uuid,sizeof(a->display_uuid)) &&
  a->genuine_ca_server==b->genuine_ca_server &&
  !strncmp(a->genuine_display_name,b->genuine_display_name,sizeof(a->genuine_display_name));
}
/* FIRST_FRAME_KERNEL_WATCHDOG_BEGIN
 * Linux process-owned monotonic timer, independent of Darwin RPC and queues.
 * SIGKILL cannot be blocked by the framework/RPC signal masks. Timer lifetime
 * is owned by this process, so no numeric PID reuse or helper process exists.
 * ARM64 Linux UAPI: timer_create=107, timer_settime=110, timer_delete=111;
 * CLOCK_MONOTONIC=1, SIGEV_SIGNAL=0, SIGKILL=9. Native ELF control authenticates
 * the UAPI layouts/constants against this lab's headers and exercises the
 * exact functions with blocked signals and the production 25-second arm.
 */
struct cv_ff_linux_sigevent { uint64_t value; int32_t signo,notify; uint64_t pad[6]; };
struct cv_ff_linux_itimerspec { int64_t interval_s,interval_ns,value_s,value_ns; };
_Static_assert(sizeof(struct cv_ff_linux_sigevent)==64,"Linux ARM64 sigevent size");
_Static_assert(__builtin_offsetof(struct cv_ff_linux_sigevent,signo)==8,"Linux ARM64 signo offset");
_Static_assert(__builtin_offsetof(struct cv_ff_linux_sigevent,notify)==12,"Linux ARM64 notify offset");
_Static_assert(sizeof(struct cv_ff_linux_itimerspec)==32,"Linux ARM64 itimerspec size");
static long frontboard_watchdog_linux_call(long number,long a,long b,long c,long d) {
 register long x8 __asm__("x8")=number,x0 __asm__("x0")=a,x1 __asm__("x1")=b,
  x2 __asm__("x2")=c,x3 __asm__("x3")=d;
 __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3):"memory","cc");
 return x0;
}
static void frontboard_disarm_render_watchdog(void *unused,int timer) {
 (void)unused;
 if(timer<0 || frontboard_watchdog_linux_call(111,timer,0,0,0)<0) {
  /* A failed cancel cannot leave a live timer around after frame credit. */
  static const char message[]="linux-display fatal first-frame-watchdog-disarm\n";
  frontboard_watchdog_linux_call(64,2,(long)message,sizeof(message)-1,0);
  frontboard_watchdog_linux_call(94,90,0,0,0);__builtin_unreachable();
 }
}
static int frontboard_arm_render_watchdog(void *unused,uint32_t seconds,int *out) {
 (void)unused;
 if(!out || !seconds || seconds>25)return EINVAL;
 *out=-1;
 struct cv_ff_linux_sigevent event={.signo=9,.notify=0};
 int timer=-1;
 long rc=frontboard_watchdog_linux_call(107,1,(long)&event,(long)&timer,0);
 if(rc<0)return (int)-rc;
 struct cv_ff_linux_itimerspec spec={.value_s=seconds};
 rc=frontboard_watchdog_linux_call(110,timer,0,(long)&spec,0);
 if(rc<0) {frontboard_disarm_render_watchdog(NULL,timer);return (int)-rc;}
 *out=timer;return 0;
}
/* FIRST_FRAME_KERNEL_WATCHDOG_END */
/* The REAL linearized framebuffer lease: the existing MAP_SHARED mapping of
 * /frames/display.rgba (width*4 rows, no padding). Under the retirement lock it
 * revalidates the live generation/rights (frontboard_read_resource), the full
 * eight-word child audit, exact equality with the caller's expected snapshot and
 * the fd's dev/ino/size captured at mmap, then calls copy exactly once and
 * returns its result. Nothing here calls into an Apple framework. */
static int frontboard_with_lease(void *unused,const struct cv_provider_resource *expected,const audit_token_t *child,
 int (*copy)(void *,const struct cv_provider_resource *),void *context) {
 (void)unused;
 if(!expected||!child||!copy||!genuine_ca_enabled)return EINVAL;
 pthread_mutex_lock(&frontboard_lease_lock);
 struct cv_provider_resource live;audit_token_t actual;struct stat st;
 int e=frontboard_read_resource(NULL,&live);
 if(!e)e=uis_read_owned_child_audit(NULL,&actual);
 if(!e&&memcmp(&actual,child,sizeof(actual)))e=EACCES;
 if(!e&&(!live.genuine_ca_server||!frontboard_same_resource(&live,expected)||
    live.framebuffer_address!=framebuffer||live.framebuffer_fd!=frontboard_framebuffer_fd||
    live.row_bytes!=(size_t)width*4||live.framebuffer_bytes!=live.row_bytes*height))e=ESTALE;
 if(!e&&(fstat(frontboard_framebuffer_fd,&st)||st.st_dev!=frontboard_framebuffer_dev||
    st.st_ino!=frontboard_framebuffer_ino||st.st_size!=(off_t)live.framebuffer_bytes))e=ESTALE;
 if(!e)e=copy(context,&live);
 pthread_mutex_unlock(&frontboard_lease_lock);
 return e;
}
#endif
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
static void hid_release_delivery_owner(void) {
 pthread_mutex_lock(&hid_policy_owner_lock);
 void *owner=hid_delivery_owner;hid_delivery_owner=NULL;
 pthread_mutex_unlock(&hid_policy_owner_lock);
 cv_hid_delivery_release(owner);
 pthread_mutex_lock(&hid_binding_lock);
 void *endpoint=hid_scene_endpoint;hid_scene_endpoint=NULL;
 pthread_mutex_unlock(&hid_binding_lock);
 if(endpoint)CFRelease(endpoint);
}
/* Manager input: actual owned host binding for pending rule registration.
 * provider is the Manager's retained bridge owner. Lease checked before and
 * after; the bridge/host recheck their own identity and resources. */
static int hid_copy_host_binding(void *provider,const audit_token_t *child,uint64_t generation,void **out) {
 if(!out)return EINVAL;*out=NULL;
 if(!provider || !child || !generation)return EINVAL;
 uint64_t live=0;int e=hid_read_live_lease(NULL,child,&live);
 if(e)return e;if(live!=generation)return ESTALE;
 pthread_mutex_lock(&hid_binding_lock);
 e=cv_provider_bridge_copy_hid_binding(provider,child,generation,hid_scene_endpoint,out);
 pthread_mutex_unlock(&hid_binding_lock);
 if(e)return e;
 live=0;e=hid_read_live_lease(NULL,child,&live);
 if(e || live!=generation){if(*out)CFRelease(*out);*out=NULL;return e?:ESTALE;}
 return 0;
}
#ifdef ARM_HID_OBSERVER_REFUSAL
/* Borrowed callback inputs; success transfers a +1 immutable real-store NSSet
 * through out. Mutex prevents Manager release while the readonly API runs.
 * Observer calls this without its own lock; Manager performs no rule changes. */
static int hid_copy_policy_observations(void *unused,const audit_token_t *child,
                                       uint64_t generation,void **out) {
 (void)unused;if(!out)return EINVAL;*out=NULL;
 pthread_mutex_lock(&hid_policy_owner_lock);
 int e=hid_delivery_owner?cv_hid_delivery_copy_policy_observations(hid_delivery_owner,child,generation,out):ECANCELED;
 pthread_mutex_unlock(&hid_policy_owner_lock);
 return e;
}
#endif
static void hid_retire_admission(void *unused){(void)unused;bootstrap_admit_hid_delivery(0);}
static int hid_read_live_lease(void *unused,const audit_token_t *child,uint64_t *generation) {
 (void)unused;if(!child||!generation)return EINVAL;
 audit_token_t actual;struct cv_provider_resource resource;
 int e=uis_read_owned_child_audit(NULL,&actual);if(e)return e;
 if(memcmp(&actual,child,sizeof(actual)))return EACCES;
 e=frontboard_read_resource(NULL,&resource);if(e)return e;
 if(!resource.genuine_ca_server || !resource.generation)return ESTALE;
 e=uis_read_owned_child_audit(NULL,&actual);if(e)return e;
 if(memcmp(&actual,child,sizeof(actual)))return EACCES;
 *generation=resource.generation;return 0;
}
#endif
static int registry_adopted;
/* A receive right already installed as this task's bootstrap special port
 * before its libSystem initializers ran (see launcher.c). Adopting it keeps
 * libxpc's init-time bootstrap pipe pointed at the registry served here. */
int linux_display_adopt_registry(mach_port_t port) {
 mach_port_t special=MACH_PORT_NULL;mach_port_type_t type=0;
 if(framebuffer||registry_adopted||!MACH_PORT_VALID(port))return EINVAL;
 kern_return_t special_kr=task_get_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,&special);
 kern_return_t type_kr=mach_port_type(mach_task_self(),port,&type);
 fprintf(stderr,"linux-display registry adoption port=%u special-kr=%d special=%u type-kr=%d type=%x\n",port,special_kr,special,type_kr,type);
 if(special_kr||special!=port)return EPROTO;
 if(type_kr||!(type&MACH_PORT_TYPE_RECEIVE)||!(type&MACH_PORT_TYPE_SEND))return EPROTO;
 registry=port;registry_adopted=1;
 fprintf(stderr,"linux-display registry adopted port=%u type=%x source=pre-initialization-bootstrap\n",port,type);
 return 0;
}
int linux_display_start(const char *path) {
 if(framebuffer)return EALREADY;
 const char *observe=getenv("LINUX_DISPLAY_OBSERVE_FRONTBOARD");
 const char *listener=getenv("LINUX_DISPLAY_FRONTBOARD_LISTENER");
 const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION");
 int observe_frontboard=observe!=NULL;
 int listen_frontboard=listener!=NULL;
 int initialize_uis=uis!=NULL;
 const char *host_scene=getenv("LINUX_DISPLAY_FRONTBOARD_HOST_SCENE");
 int enable_host_scene=host_scene!=NULL;
 if(enable_host_scene && (strcmp(host_scene,"1") || !initialize_uis ||
    getenv("LINUX_UI_OBSERVER_DRIVE_LAUNCH")))return EINVAL;
#if !defined(ARM_FRONTBOARD_PROVIDER) || !defined(ARM_UIS_INITIALIZATION)
 if(enable_host_scene)return ENOTSUP;
#else
 frontboard_provider_enabled=enable_host_scene;
#endif
 const char *hid=getenv("LINUX_DISPLAY_HID_DELIVERY_REFUSAL");
 if(hid && (strcmp(hid,"1") || !enable_host_scene))return EINVAL;
#ifndef ARM_HID_DELIVERY_REFUSAL
 if(hid)return ENOTSUP;
#else
 hid_delivery_enabled=hid!=NULL;
 if(hid_delivery_enabled && unsetenv("LINUX_DISPLAY_HID_DELIVERY_REFUSAL"))return errno;
#endif
 const char *genuine=getenv("LINUX_DISPLAY_GENUINE_CA");
 if(hid && !genuine)return EINVAL;
 if(genuine && (strcmp(genuine,"1") || !enable_host_scene))return EINVAL;
#ifndef ARM_GENUINE_CA
 if(genuine)return ENOTSUP;
#else
 genuine_ca_enabled=genuine!=NULL;
 if(genuine_ca_enabled&&unsetenv("LINUX_DISPLAY_GENUINE_CA"))return errno;
#endif
 if((observe_frontboard&&strcmp(observe,"1"))||(listen_frontboard&&strcmp(listener,"1"))||
    (initialize_uis&&strcmp(uis,"1"))||observe_frontboard+listen_frontboard+initialize_uis>1)return EINVAL;
#ifndef ARM_UIS_INITIALIZATION
 if(initialize_uis)return ENOTSUP;
#else
 uis_initialization=initialize_uis;
#endif
 /* This provider-only switch is not part of the app's launch environment. */
 if(observe_frontboard&&unsetenv("LINUX_DISPLAY_OBSERVE_FRONTBOARD"))return errno;
 if(listen_frontboard&&unsetenv("LINUX_DISPLAY_FRONTBOARD_LISTENER"))return errno;
 if(initialize_uis&&unsetenv("LINUX_DISPLAY_UIS_INITIALIZATION"))return errno;
 if(enable_host_scene&&unsetenv("LINUX_DISPLAY_FRONTBOARD_HOST_SCENE"))return errno;
 int fd=open(path,O_RDWR|O_CREAT|O_EXCL,0600);if(fd<0)return errno;
 size_t bytes=(size_t)width*height*4;
 if(ftruncate(fd,bytes)){int e=errno;close(fd);return e;}
 framebuffer=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
#ifdef ARM_FRONTBOARD_PROVIDER
 if(enable_host_scene && framebuffer!=MAP_FAILED){
  if(fcntl(fd,F_SETFD,FD_CLOEXEC)){int e=errno;close(fd);return e;}
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  struct stat identity;
  if(fstat(fd,&identity)){int e=errno;close(fd);return e;}
  frontboard_framebuffer_dev=identity.st_dev;frontboard_framebuffer_ino=identity.st_ino;
#endif
  frontboard_framebuffer_fd=fd;
 }else close(fd);
#else
 close(fd);
#endif
 if(framebuffer==MAP_FAILED){framebuffer=NULL;return errno;}
 int rc=configure_simulator_screen();if(rc)return rc;
 if(!registry_adopted) {
  rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&registry);if(rc)return rc;
  rc=mach_port_insert_right(mach_task_self(),registry,registry,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 }
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&display);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),display,display,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 /* A real separately allocated receive/send right pair for the exact
  * com.apple.CARenderServer name, with its own bounded responder and its
  * verified out-of-line enumeration blob. */
#ifdef ARM_GENUINE_CA
 /* Genuine mode starts QuartzCore's server after the registry serves (below). */
 if(!genuine_ca_enabled){
#endif
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&ca);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),ca,ca,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 rc=ca_prepare_display_blob();if(rc)return rc;
 rc=ca_prepare_display_mode();if(rc)return rc;
#ifdef ARM_GENUINE_CA
 }
#endif
 rc=pthread_create(&display_thread,NULL,display_main,NULL);if(rc)return rc;
#ifdef ARM_GENUINE_CA
 if(!genuine_ca_enabled)
#endif
 {rc=pthread_create(&ca_thread,NULL,ca_main,NULL);if(rc)return rc;}
 /* The bootstrap allowlist expands to the exact CARenderServer name only
  * here, after its real rights, responder and owned OOL buffer exist. */
 bootstrap_admit_backboard_display_services(display);
#ifdef ARM_GENUINE_CA
 if(!genuine_ca_enabled)
#endif
 bootstrap_admit_carender_server(ca);
 if(observe_frontboard) {
  rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&frontboard_observer);if(rc)return rc;
  rc=mach_port_insert_right(mach_task_self(),frontboard_observer,frontboard_observer,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
  rc=pthread_create(&frontboard_observer_thread,NULL,frontboard_observer_main,NULL);if(rc)return rc;
  rc=pthread_detach(frontboard_observer_thread);if(rc)return rc;
  bootstrap_admit_frontboard_observer(frontboard_observer);
  fprintf(stderr,"linux-display frontboard-observation started port=%u capture-only=1 semantic-replies=0\n",frontboard_observer);
 }
 if(listen_frontboard) {rc=frontboard_xpc_start();if(rc)return rc;}
 rc=pthread_create(&registry_thread,NULL,registry_main,NULL);if(rc)return rc;
 rc=task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry);if(rc)return rc;
 bootstrap_port=registry;
#ifdef ARM_GENUINE_CA
 if(genuine_ca_enabled){
  /* QuartzCore's own render server and a registered virtual display, after the
   * registry serves (its startup reads preferences through bootstrap: cfprefsd
   * against an unserved registry trapped in libxpc, app-h84-N-DNS-20261101T030327Z-cc024d)
   * and before any BoardServices/UIKit load or app exists. Its receiver alone serves
   * the right; no owned CA receive right, enumeration page, mode page or ca_main exists. */
  rc=cv_gca_provider_startup(getenv("LINUX_DISPLAY_FB_QUARTZCORE"),width,height,&genuine_ca_owner,&genuine_ca);
  fprintf(stderr,"linux-display genuine-ca-startup rc=%d port=%u display-id=%u name=%s %ux%u scale=%g bounds=%g,%g,%g,%g\n",
   rc,genuine_ca.server_port,genuine_ca.display_id,genuine_ca.name,genuine_ca.width,genuine_ca.height,
   genuine_ca.scale,genuine_ca.bounds[0],genuine_ca.bounds[1],genuine_ca.bounds[2],genuine_ca.bounds[3]);
  if(rc)return rc;
  ca=genuine_ca.server_port;
  bootstrap_admit_carender_server(ca);
 }
#endif
#ifdef ARM_UIS_INITIALIZATION
 if(initialize_uis) {
  const char *board=getenv("LINUX_DISPLAY_UIS_BOARD_SERVICES");
  const char *uikit=getenv("LINUX_DISPLAY_UIS_UIKIT_SERVICES");
  if(!board||!uikit)return EINVAL;
  struct arm_uis_listener_inputs inputs={
   .board_services_path=board,.uikit_services_path=uikit,
   .framebuffer_width=width,.framebuffer_height=height,.framebuffer_scale=scale,
   .fresh_provider_namespace=1,.read_owned_child_audit=uis_read_owned_child_audit,
   .copy_listener_port=uis_copy_listener_port,.record_json=uis_record_json,.owner=NULL};
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   const char *keys[CV_IMAGE_COUNT]={"LINUX_DISPLAY_FB_BASEBOARD","LINUX_DISPLAY_UIS_BOARD_SERVICES",
    "LINUX_DISPLAY_FB_FRONTBOARDSERVICES","LINUX_DISPLAY_FB_QUARTZCORE",
    "LINUX_DISPLAY_UIS_UIKIT_SERVICES","LINUX_DISPLAY_FB_UIKITCORE"};
   struct cv_provider_bridge_inputs bridge={.read_resource=frontboard_read_resource,
    .read_owned_child_audit=uis_read_owned_child_audit,.record_json=uis_record_json,.owner=NULL};
#ifdef ARM_GENUINE_CA_FIRST_FRAME
   /* Opt-in only with the genuine server; the owner object stays retained here
    * until process exit, so the bridge's borrowed reference cannot dangle. */
   if(genuine_ca_enabled){bridge.with_lease=frontboard_with_lease;bridge.genuine_ca_owner=genuine_ca_owner;
    bridge.arm_render_watchdog=frontboard_arm_render_watchdog;bridge.disarm_render_watchdog=frontboard_disarm_render_watchdog;}
#endif
   for(unsigned i=0;i<CV_IMAGE_COUNT;i++)bridge.image_paths[i]=getenv(keys[i]);
   rc=cv_provider_bridge_create(&bridge,&frontboard_provider_owner);if(rc)return rc;
   /* Bridge copied all paths; do not mutate getenv storage before listener start. */
   inputs.frontboard_configure=cv_provider_bridge_configure;
   inputs.frontboard_close=cv_provider_bridge_close;inputs.frontboard_owner=frontboard_provider_owner;
  }
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
  if(hid_delivery_enabled){
   struct cv_hid_delivery_inputs hid_inputs={
    .base_board_path=getenv("LINUX_DISPLAY_FB_BASEBOARD"),.board_services_path=board,
    .back_board_services_path=getenv("LINUX_DISPLAY_HID_BACKBOARDSERVICES"),
    .read_live_lease=hid_read_live_lease,.retire_admission=hid_retire_admission,
    .record_json=uis_record_json,.owner=NULL,.retained_provider_owner=frontboard_provider_owner,
    .copy_host_binding=hid_copy_host_binding};
   rc=cv_hid_delivery_create(&hid_inputs,&hid_delivery_owner);if(rc){linux_display_finish();return rc;}
   inputs.hid_configure=cv_hid_delivery_configure;inputs.hid_close=cv_hid_delivery_close;inputs.hid_owner=hid_delivery_owner;
#ifdef ARM_HID_OBSERVER_REFUSAL
   /* Same independently authenticated lease and actual Manager store; own
    * Observer connection and per-client subscription. No rules are applied. */
   hid_inputs.copy_policy_observations=hid_copy_policy_observations;
   rc=cv_hid_observer_create(&hid_inputs,&hid_observer_owner);if(rc){linux_display_finish();return rc;}
   inputs.hid_observer_configure=cv_hid_observer_configure;inputs.hid_observer_close=cv_hid_observer_close;
   inputs.hid_observer_owner=hid_observer_owner;
#endif
   if(unsetenv("LINUX_DISPLAY_HID_BACKBOARDSERVICES")){int e=errno;linux_display_finish();return e;}
  }
#endif
  mach_port_t port=MACH_PORT_NULL;
  rc=arm_uis_listener_start(&inputs,&uis_listener_owner,&port);
  int unset_failed=unsetenv("LINUX_DISPLAY_UIS_BOARD_SERVICES")||unsetenv("LINUX_DISPLAY_UIS_UIKIT_SERVICES");
  if(rc){linux_display_finish();return rc;}
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   const char *keys[]={"LINUX_DISPLAY_FB_BASEBOARD","LINUX_DISPLAY_FB_FRONTBOARDSERVICES",
    "LINUX_DISPLAY_FB_QUARTZCORE","LINUX_DISPLAY_FB_UIKITCORE"};
   for(unsigned i=0;i<sizeof(keys)/sizeof(keys[0]);i++)if(unsetenv(keys[i]))unset_failed=1;
  }
#endif
  if(unset_failed){int error=errno;linux_display_finish();return error;}
  bootstrap_admit_frontboard_observer(port);
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   atomic_store_explicit(&frontboard_resource_generation,1,memory_order_relaxed);
   atomic_store_explicit(&frontboard_resource_live,1,memory_order_release);
   /* UIS domain and CA/bootstrap are published BEFORE any explicit UIKitCore
    * load. No listener monitor held; reentrant self-calls still fail audit. */
#ifdef ARM_HID_DELIVERY_REFUSAL
   if(hid_delivery_enabled){
    mach_port_t hid_port=arm_uis_listener_hid_port(uis_listener_owner);
    if(!MACH_PORT_VALID(hid_port)){linux_display_finish();return EPROTO;}
    bootstrap_admit_hid_delivery(hid_port);
    rc=cv_hid_delivery_load(hid_delivery_owner);
#ifdef ARM_HID_OBSERVER_REFUSAL
    if(!rc)rc=cv_hid_observer_load(hid_observer_owner);
#endif
    if(rc){linux_display_finish();return rc;}
    /* Absent endpoint leaves the canonical scene token unavailable; it is
     * reported per rule, never replaced by the UIS endpoint or payload text. */
    pthread_mutex_lock(&hid_binding_lock);
    if(!hid_scene_endpoint)hid_scene_endpoint=arm_uis_listener_copy_scene_endpoint(uis_listener_owner);
    pthread_mutex_unlock(&hid_binding_lock);
   }
#endif
   rc=arm_uis_listener_load_uikit_services(uis_listener_owner);
   if(!rc)rc=cv_provider_bridge_load(frontboard_provider_owner);
   if(rc){linux_display_finish();return rc;}
  }
#endif
  fprintf(stderr,"linux-display uis-initialization started real-port=%u scope=owned-child-configuration ui-qualified=0\n",port);
 }
#endif
 fprintf(stderr,"linux-display started registry=%u display=%u ca=%u ool=%u framebuffer=%s bytes=%zu %ux%u scale=%u\n",registry,display,ca,(unsigned)ca_ool_len,path,bytes,width,height,scale);
 return 0;
}
