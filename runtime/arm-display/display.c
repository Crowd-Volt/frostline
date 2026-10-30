/* Process-local experimental software-display provider. It is not backboardd.
 * Real XPC bootstrap lookup transfers a real Mach send right. The bounded MIG
 * screen-info endpoint describes the actual allocated RGBA framebuffer below.
 * Unknown services and operations return errors; no Apple code is rewritten.
 */
#include <mach/mach.h>
#include <mach/ndr.h>
#include <xpc/xpc.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include "bootstrap_wire.h"
extern mach_port_t bootstrap_port;
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern void xpc_dictionary_set_mach_send(xpc_object_t, const char *, mach_port_t);
static mach_port_t registry, display;
static void *framebuffer;
static const uint32_t width=320, height=640, scale=1;
static pthread_t registry_thread, display_thread;
static void die(const char *name, int rc) {
 fprintf(stderr,"linux-display fatal %s=%d\n",name,rc);fflush(stderr);_exit(90);
}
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
     (raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)||raw.h.msgh_voucher_port||
     MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||
     ((uint32_t)raw.h.msgh_id&0xffff0000U)!=0x40000000U)die("unsupported-bootstrap-framing",1);
  char path[96];snprintf(path,sizeof(path),"/frames/bootstrap-%u.msg",request_index++);
  /* The measured preferences read completes despite hundreds of diagnostic
   * lookups; the full app exceeds 1024 during startup. Retain every request
   * within this finite budget; the harness also limits runtime.
   * This changes storage/work accounting, not service admission or replies. */
  if(request_index>16384)die("bootstrap-request-bound",1);
  FILE *evidence=fopen(path,"wbx");if(!evidence)die("bootstrap-evidence-open",errno);
  size_t length=raw.h.msgh_size+52;
  if(fwrite(raw.bytes,1,length,evidence)!=length||fclose(evidence))die("bootstrap-evidence-write",1);
  uint64_t routine=(uint32_t)raw.h.msgh_id&0xffffU;
  struct bootstrap_lookup request;
  int decoded=!bootstrap_decode_request(raw.bytes+24,raw.h.msgh_size-24,(uint32_t)routine,&request);
  const char *name=decoded?request.name:"<unsupported-interface>";
  int error=bootstrap_lookup_error((uint32_t)routine,decoded?&request:NULL);
  int known=error==0;
  xpc_object_t reply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
  if(!reply)die("bootstrap-reply-context",1);
  raw.h.msgh_remote_port=MACH_PORT_NULL; /* the reply object owns this actual right */
  xpc_dictionary_set_int64(reply,"error",error);
  if(known)xpc_dictionary_set_mach_send(reply,"port",display);
  rc=xpc_pipe_routine_reply(reply);
  fprintf(stderr,"linux-display bootstrap-reply routine=%llu service=%s decoded=%d error=%d provided=%d rc=%d\n",(unsigned long long)routine,name,decoded,error,known,rc);
  xpc_release(reply);mach_msg_destroy(&raw.h);
  if(rc)die("bootstrap-reply",rc);
 }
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
int linux_display_start(const char *path) {
 if(framebuffer)return EALREADY;
 int fd=open(path,O_RDWR|O_CREAT|O_EXCL,0600);if(fd<0)return errno;
 size_t bytes=(size_t)width*height*4;
 if(ftruncate(fd,bytes)){int e=errno;close(fd);return e;}
 framebuffer=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);close(fd);
 if(framebuffer==MAP_FAILED){framebuffer=NULL;return errno;}
 int rc=configure_simulator_screen();if(rc)return rc;
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&registry);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),registry,registry,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&display);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),display,display,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 rc=pthread_create(&display_thread,NULL,display_main,NULL);if(rc)return rc;
 rc=pthread_create(&registry_thread,NULL,registry_main,NULL);if(rc)return rc;
 rc=task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry);if(rc)return rc;
 bootstrap_port=registry;
 fprintf(stderr,"linux-display started registry=%u display=%u framebuffer=%s bytes=%zu %ux%u scale=%u\n",registry,display,path,bytes,width,height,scale);
 return 0;
}
