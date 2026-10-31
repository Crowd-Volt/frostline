/* Explicit experimental display-host launcher for an unchanged app input.
 * A normal child exec inherits the real registered bootstrap service. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern int linux_display_start(const char *);
extern int linux_display_argv(const char *,char *const *,const char *);
#ifdef ARM_UIS_INITIALIZATION
#include <mach/mach.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
extern void linux_display_finish(void);
extern int linux_display_adopt_registry(mach_port_t);
extern long linux_display_clone_image(const char *,char *const *);
extern int linux_display_wait_image(long,int);
/* The sim libxpc initializer reads TASK_BOOTSTRAP_PORT once, during libSystem
 * initialization, and latches "services unavailable" when it is null; every
 * later lookup in that image then fails with 141 (MACH_SEND_INVALID_DEST)
 * without sending. launchd creates the bootstrap before a job starts, so do
 * the same: stage one allocates the registry receive right and installs it as
 * its bootstrap, then runs this unchanged provider as a second image, which
 * inherits the port before its own initializers and receives the receive right
 * back through a real MOVE_RECEIVE descriptor. Only the stage-two image, whose
 * kernel audit PID equals the clone result, is answered. */
enum { STAGE_REQUEST_ID=0x4c445331, STAGE_TIMEOUT_MS=30000 };
struct stage_request { mach_msg_header_t h; };
struct stage_reply { mach_msg_header_t h; mach_msg_body_t body; mach_msg_port_descriptor_t port; };
static int stage_refuse(const void *bytes,size_t length,const char *reason) {
 int fd=open("/frames/bootstrap-stage-refused.msg",O_WRONLY|O_CREAT|O_EXCL,0600);
 if(fd>=0){if(write(fd,bytes,length)!=(ssize_t)length){}close(fd);}
 fprintf(stderr,"linux-display bootstrap-stage refused reason=%s preserved=%zu\n",reason,length);
 return 1;
}
static int bootstrap_stage_one(int argc,char **argv) {
 mach_port_t task=mach_task_self(),registry=MACH_PORT_NULL;
 kern_return_t kr=mach_port_allocate(task,MACH_PORT_RIGHT_RECEIVE,&registry);
 if(!kr)kr=mach_port_insert_right(task,registry,registry,MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr=task_set_special_port(task,TASK_BOOTSTRAP_PORT,registry);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage port kr=%d\n",kr);return 10;}
 if(setenv("LINUX_DISPLAY_BOOTSTRAP_STAGE","2",1)||setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
    setenv("__mldr_host_profile","experimental-darwin23",1)||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 11;
 /* mldr opens a host path; this image's own argv[0] is relative to the exact
  * vchroot prefix it was started under (measured: "/bin/DisplayHost"). */
 char self[4096];
 if(argv[0][0]!='/'||snprintf(self,sizeof(self),"%s%s",argv[4],argv[0])>=(int)sizeof(self))return 12;
 char **image=calloc((size_t)argc+2,sizeof(char *));if(!image)return 12;
 image[0]=argv[1];image[1]=self;for(int i=1;i<argc;i++)image[i+1]=argv[i];
 long child=linux_display_clone_image(argv[1],image);free(image);
 if(child<=0){fprintf(stderr,"linux-display bootstrap-stage clone failed %ld\n",child);return 13;}
 int fd=open("/frames/provider-stage-pid.txt",O_WRONLY|O_CREAT|O_EXCL,0600);
 if(fd<0||dprintf(fd,"%ld\n",child)<=0||close(fd))return linux_display_wait_image(child,1),14;
 fprintf(stderr,"linux-display bootstrap-stage one registry=%u image=%s host-image=%s child=%ld\n",registry,argv[0],self,child);
 union {mach_msg_header_t h;unsigned char bytes[4096];} raw={0};
 kr=mach_msg(&raw.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0)|
             MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT),0,sizeof(raw),registry,STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage receive kr=%d\n",kr);linux_display_wait_image(child,1);return 15;}
 size_t offset=((size_t)raw.h.msgh_size+3)&~(size_t)3;mach_msg_audit_trailer_t trailer;
 if(raw.h.msgh_size!=sizeof(struct stage_request)||offset+sizeof(trailer)>sizeof(raw)) {
  stage_refuse(raw.bytes,sizeof(raw),"size");linux_display_wait_image(child,1);return 16;
 }
 memcpy(&trailer,raw.bytes+offset,sizeof(trailer));
 if((uint32_t)raw.h.msgh_id!=STAGE_REQUEST_ID||(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)||raw.h.msgh_voucher_port||
    MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||!MACH_PORT_VALID(raw.h.msgh_remote_port)||
    trailer.msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0||trailer.msgh_trailer_size<sizeof(trailer)||
    trailer.msgh_audit.val[5]!=(uint32_t)child) {
  stage_refuse(raw.bytes,offset+sizeof(trailer),"identity");linux_display_wait_image(child,1);return 17;
 }
 struct stage_reply reply={0};
 reply.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0)|MACH_MSGH_BITS_COMPLEX;
 reply.h.msgh_size=sizeof(reply);reply.h.msgh_remote_port=raw.h.msgh_remote_port;
 reply.h.msgh_id=STAGE_REQUEST_ID+100;reply.body.msgh_descriptor_count=1;
 reply.port.name=registry;reply.port.disposition=MACH_MSG_TYPE_MOVE_RECEIVE;reply.port.type=MACH_MSG_PORT_DESCRIPTOR;
 kr=mach_msg(&reply.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(reply),0,MACH_PORT_NULL,STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 fprintf(stderr,"linux-display bootstrap-stage receive-right-moved kr=%d audit-pid=%u\n",kr,trailer.msgh_audit.val[5]);
 if(kr){linux_display_wait_image(child,1);return 18;}
 return linux_display_wait_image(child,0);
}
static int bootstrap_stage_two(void) {
 mach_port_t task=mach_task_self(),inherited=MACH_PORT_NULL,reply=MACH_PORT_NULL;
 if(unsetenv("LINUX_DISPLAY_BOOTSTRAP_STAGE"))return errno;
 kern_return_t kr=task_get_special_port(task,TASK_BOOTSTRAP_PORT,&inherited);
 if(kr||!MACH_PORT_VALID(inherited))return EPROTO;
 kr=mach_port_allocate(task,MACH_PORT_RIGHT_RECEIVE,&reply);if(kr)return kr;
 /* One buffer: a combined send/receive mach_msg receives into the message it sent. */
 union {struct stage_request q;struct stage_reply r;unsigned char bytes[sizeof(struct stage_reply)+sizeof(mach_msg_max_trailer_t)];} in={0};
 in.q.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
 in.q.h.msgh_size=sizeof(in.q);in.q.h.msgh_remote_port=inherited;in.q.h.msgh_local_port=reply;
 in.q.h.msgh_id=STAGE_REQUEST_ID;
 kr=mach_msg(&in.q.h,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,sizeof(in.q),sizeof(in),reply,
             STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage two kr=%d\n",kr);return kr;}
 mach_port_type_t received_type=0;mach_port_type(task,in.r.port.name,&received_type);
 fprintf(stderr,"linux-display bootstrap-stage two reply id=%d bits=%x size=%u descriptors=%u type=%u disposition=%u name=%u inherited=%u name-type=%x\n",
  in.r.h.msgh_id,in.r.h.msgh_bits,in.r.h.msgh_size,in.r.body.msgh_descriptor_count,in.r.port.type,in.r.port.disposition,
  in.r.port.name,inherited,received_type);
 if(in.r.h.msgh_id!=STAGE_REQUEST_ID+100||!(in.r.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)||in.r.h.msgh_size!=sizeof(struct stage_reply)||
    in.r.body.msgh_descriptor_count!=1||in.r.port.type!=MACH_MSG_PORT_DESCRIPTOR||
    in.r.port.disposition!=MACH_MSG_TYPE_PORT_RECEIVE||in.r.port.name!=inherited)return EPROTO;
 mach_port_mod_refs(task,reply,MACH_PORT_RIGHT_RECEIVE,-1);
 fprintf(stderr,"linux-display bootstrap-stage two received registry=%u inherited-before-initializers=1\n",inherited);
 return linux_display_adopt_registry(inherited);
}
#endif
int main(int argc,char **argv) {
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 /* mldr, program, exact private socket, exact prefix, optional app arguments */
 if(argc<5)return 2;
#ifdef ARM_UIS_INITIALIZATION
 {
  const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION"),*stage=getenv("LINUX_DISPLAY_BOOTSTRAP_STAGE");
  if(uis&&!strcmp(uis,"1")) {
   if(!stage)return bootstrap_stage_one(argc,argv);
   if(strcmp(stage,"2"))return 19;
   int rc=bootstrap_stage_two();
   if(rc){fprintf(stderr,"linux-display bootstrap-stage two failed %d\n",rc);return 20;}
  }
 }
#endif
 int rc=linux_display_start("/frames/display.rgba");
 if(rc){fprintf(stderr,"linux-display startup failed %d\n",rc);return 3;}
#ifdef ARM_UIS_INITIALIZATION
 /* This is the real child's bundle/service name, not a provider identity.
  * BoardServices' owned anonymous domain is initialized before installing the
  * unchanged app input for its ordinary exec. Remove the provider-only key. */
 const char *child_service=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
 if(child_service) {
  if(!*child_service||strlen(child_service)>255||setenv("XPC_SERVICE_NAME",child_service,1)||
     unsetenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME"))return 7;
 }
#endif
 if(setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
    setenv("__mldr_host_profile","experimental-darwin23",1)||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 4;
 /* This is set only after the provider has initialized, and takes effect in
  * the child's ordinary dyld launch. Never inject UIKit into the provider. */
 const char *observer=getenv("LINUX_CHILD_UI_OBSERVER");
 if(observer) {
  if(strcmp(observer,"/bin/LinuxUIObserver.dylib")||
     setenv("DYLD_INSERT_LIBRARIES",observer,1))return 6;
 }
 char **child=calloc((size_t)argc+1,sizeof(char *));if(!child)return 5;
 child[0]=argv[1];child[1]=argv[2];
 for(int i=5;i<argc;i++)child[i-3]=argv[i];
 rc=linux_display_argv(argv[1],child,"/frames/client-pid.txt");
#ifdef ARM_UIS_INITIALIZATION
 linux_display_finish();
#endif
 free(child);return rc;
}
