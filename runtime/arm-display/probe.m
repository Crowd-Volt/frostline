#import <Foundation/Foundation.h>
#include "screen_geometry.h"
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <stdio.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>
#include <mach/mach.h>
#include <mach/ndr.h>
#include <mach/mig_errors.h>
#include <objc/runtime.h>
#include <objc/message.h>
extern mach_port_t bootstrap_port;
/* Simulator SDK omits the legacy bootstrap header; the real libSystem
 * export uses a Mach port, a service-name pointer and an output port. */
extern kern_return_t bootstrap_look_up(mach_port_t,const char *,mach_port_t *);
extern int linux_display_start(const char *);
extern int linux_display_child(const char *,const char *,const char *);
extern int linux_display_xpc_probe(int,int);
extern int linux_display_xpc_lifecycle_probe(void);
extern int linux_display_workloop_probe(void);
extern int linux_display_workloop_cross_probe(void);
/* Genuine QuartzCore enumeration is exposed through +[CADisplay displays].
 * Its internal C++ CopyDictionaries helper is not a dynamic export. Raw Mach
 * controls below independently test OOL transfer and the actual CF parser. */
static id ca_object_getter(id object,SEL selector) {
 Method method=class_getInstanceMethod(object_getClass(object),selector);
 char *type=method?method_copyReturnType(method):NULL;
 int valid=type&&type[0]=='@'&&method_getNumberOfArguments(method)==2;free(type);
 return valid?((id(*)(id,SEL))objc_msgSend)(object,selector):nil;
}
static int ca_enumeration_probe(void) {
 void *image=dlopen("/System/Library/Frameworks/QuartzCore.framework/QuartzCore",RTLD_NOW);
 if(!image){fprintf(stderr,"CA dlopen: %s\n",dlerror());return 40;}
 mach_port_t port=MACH_PORT_NULL;int rc=bootstrap_look_up(bootstrap_port,"com.apple.CARenderServer",&port);
 if(rc||port==MACH_PORT_NULL)return 44;
 for(unsigned i=0;i<2;i++) {
  mach_port_t reply=MACH_PORT_NULL;
  if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&reply))return 45;
  union {struct {mach_msg_header_t head;NDR_record_t ndr;uint32_t arg;} request;
   struct {mach_msg_header_t head;mach_msg_body_t body;mach_msg_ool_descriptor_t ool;NDR_record_t ndr;uint32_t count;} response;
   unsigned char bytes[128];} message={0};
  _Static_assert(offsetof(typeof(message.response),ool)==28,"real SDK OOL layout");
  message.request.head.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
  message.request.head.msgh_size=36;message.request.head.msgh_remote_port=port;
  message.request.head.msgh_local_port=reply;message.request.head.msgh_id=0x9d27;
  message.request.ndr=NDR_record;
  rc=mach_msg(&message.request.head,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,36,sizeof(message),reply,1000,MACH_PORT_NULL);
  BOOL valid=!rc&&message.response.head.msgh_size==56&&
   (message.response.head.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&message.response.head.msgh_id==0x9d8b&&
   message.response.head.msgh_remote_port==MACH_PORT_NULL&&message.response.body.msgh_descriptor_count==1&&
   message.response.ool.type==MACH_MSG_OOL_DESCRIPTOR&&message.response.ool.address&&
   message.response.count==message.response.ool.size&&message.response.count>0&&message.response.count<=256;
  if(!valid){printf("display-ca-enum-wire index=%u rc=%d valid=0\n",i,rc);return 43;}
  CFDataRef data=CFDataCreate(kCFAllocatorDefault,message.response.ool.address,message.response.ool.size);
  kern_return_t release=vm_deallocate(mach_task_self(),(vm_address_t)(uintptr_t)message.response.ool.address,message.response.ool.size);
  CFPropertyListRef array=data?CFPropertyListCreateWithData(kCFAllocatorDefault,data,kCFPropertyListImmutable,NULL,NULL):NULL;
  if(data)CFRelease(data);
  valid=!release&&array&&CFGetTypeID(array)==CFArrayGetTypeID()&&CFArrayGetCount(array)==1;
  CFDictionaryRef entry=valid?CFArrayGetValueAtIndex(array,0):NULL;
  valid=valid&&entry&&CFGetTypeID(entry)==CFDictionaryGetTypeID();
  CFTypeRef name=valid?CFDictionaryGetValue(entry,CFSTR("kCADisplayName")):NULL;
  CFTypeRef device=valid?CFDictionaryGetValue(entry,CFSTR("kCADisplayDeviceName")):NULL;
  CFTypeRef identity=valid?CFDictionaryGetValue(entry,CFSTR("kCADisplayId")):NULL;
  int number=0;
  valid=valid&&name&&device&&identity&&CFEqual(name,CFSTR("LCD"))&&CFEqual(device,CFSTR("primary"))&&
   CFGetTypeID(identity)==CFNumberGetTypeID()&&CFNumberGetValue(identity,kCFNumberIntType,&number)&&number==1;
  printf("display-ca-enum-received index=%u valid=%d id=%d released=%d\n",i,(int)valid,number,release);
  if(array)CFRelease(array);
  if(mach_port_mod_refs(mach_task_self(),reply,MACH_PORT_RIGHT_RECEIVE,-1))return 47;
  if(!valid)return 43;
 }
 Class displayClass=objc_getClass("CADisplay");
 Method displays=displayClass?class_getClassMethod(displayClass,@selector(displays)):NULL;
 char *returns=displays?method_copyReturnType(displays):NULL;
 BOOL signature=returns&&returns[0]=='@'&&method_getNumberOfArguments(displays)==2;free(returns);
 if(!signature)return 41;
 Dl_info origin={0};if(!dladdr((void *)(uintptr_t)method_getImplementation(displays),&origin)||!origin.dli_fname)return 42;
 id collection=((id(*)(id,SEL))objc_msgSend)((id)displayClass,@selector(displays));
 NSArray *list=[collection isKindOfClass:NSArray.class]?collection:([collection isKindOfClass:NSSet.class]?[collection allObjects]:nil);
 id display=list.count==1?list[0]:nil;
 id name=display?ca_object_getter(display,@selector(name)):nil;
 id device=display?ca_object_getter(display,@selector(deviceName)):nil;
 BOOL genuine=[name isKindOfClass:NSString.class]&&[device isKindOfClass:NSString.class]&&[name isEqualToString:@"LCD"]&&[device isEqualToString:@"primary"];
 printf("display-ca-genuine image=%s count=%lu valid=%d\n",origin.dli_fname,(unsigned long)list.count,(int)genuine);
 if(!genuine)return 48;
 /* Owned boundary controls: unknown calls must
  * return real errors, and nonzero GetDisplays arguments must be refused. */
 const uint32_t ids[]={0x9dfe,0x9dff,0x9d27};
 const int errors[]={MIG_BAD_ID,MIG_BAD_ID,5};
 for(unsigned i=0;i<3;i++) {
  mach_port_t reply=MACH_PORT_NULL;
  if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&reply))return 45;
  union {struct {mach_msg_header_t head;NDR_record_t ndr;uint32_t arg;} request; mig_reply_error_t reply;unsigned char bytes[128];} message={0};
  message.request.head.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
  message.request.head.msgh_size=36;message.request.head.msgh_remote_port=port;
  message.request.head.msgh_local_port=reply;message.request.head.msgh_id=(mach_msg_id_t)ids[i];
  message.request.ndr=NDR_record;message.request.arg=1;
  rc=mach_msg(&message.request.head,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,36,sizeof(message),reply,1000,MACH_PORT_NULL);
  BOOL valid=!rc&&message.reply.Head.msgh_size==36&&!(message.reply.Head.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&
   message.reply.Head.msgh_remote_port==MACH_PORT_NULL&&message.reply.Head.msgh_id==(mach_msg_id_t)(ids[i]+100)&&
   message.reply.RetCode==errors[i]&&memcmp(&message.reply.NDR,&NDR_record,sizeof(NDR_record_t))==0;
  printf("display-ca-refusal id=%u rc=%d error=%d valid=%d\n",ids[i],rc,rc?0:message.reply.RetCode,(int)valid);
  if(mach_port_mod_refs(mach_task_self(),reply,MACH_PORT_RIGHT_RECEIVE,-1))return 47;
  if(!valid)return 46;
 }
 mach_port_deallocate(mach_task_self(),port);
 printf("display-ca-enum-complete replies=2 genuine=1 refusals=3 ui-credit=0\n");return 0;
}
static int ca_unsigned_getter(id object,SEL selector,uint64_t *value) {
 Method method=object?class_getInstanceMethod(object_getClass(object),selector):NULL;
 char *type=method?method_copyReturnType(method):NULL;
 int valid=type&&method_getNumberOfArguments(method)==2;
 if(valid&&type[0]=='Q')*value=((unsigned long long(*)(id,SEL))objc_msgSend)(object,selector);
 else if(valid&&type[0]=='I')*value=((unsigned int(*)(id,SEL))objc_msgSend)(object,selector);
 else valid=0;
 free(type);return valid;
}
static int ca_mode_probe(void) {
 int rc=ca_enumeration_probe();if(rc)return rc;
 Class displayClass=objc_getClass("CADisplay");
 id display=displayClass?ca_object_getter((id)displayClass,@selector(mainDisplay)):nil;
 id mode=display?ca_object_getter(display,@selector(currentMode)):nil;
 uint64_t width=0,height=0,scale=0,bits=0;
 if(!mode||!ca_unsigned_getter(mode,@selector(width),&width)||
    !ca_unsigned_getter(mode,@selector(height),&height)||
    !ca_unsigned_getter(mode,@selector(preferredScale),&scale)||
    !ca_unsigned_getter(mode,@selector(internalRepresentation),&bits))return 60;
 Method boundsMethod=class_getInstanceMethod(object_getClass(display),@selector(bounds));
 char *type=boundsMethod?method_copyReturnType(boundsMethod):NULL;
 BOOL signature=type&&!strcmp(type,"{CGRect={CGPoint=dd}{CGSize=dd}}")&&method_getNumberOfArguments(boundsMethod)==2;free(type);
 if(!signature)return 61;
 CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(display,@selector(bounds));
 BOOL valid=width==FL_SCREEN_PX_W&&height==FL_SCREEN_PX_H&&scale==FL_SCREEN_SCALE&&bits==FL_SCREEN_CA_MODE&&CGRectEqualToRect(bounds,CGRectMake(0,0,FL_SCREEN_PT_W,FL_SCREEN_PT_H));
 printf("display-ca-mode width=%llu height=%llu scale=%llu bits=%llx bounds=%g,%g,%g,%g valid=%d nominal-hz=60 frame-clock-qualified=0\n",(unsigned long long)width,(unsigned long long)height,(unsigned long long)scale,(unsigned long long)bits,bounds.origin.x,bounds.origin.y,bounds.size.width,bounds.size.height,(int)valid);
 if(!valid)return 62;
 UIScreen *screen=UIScreen.mainScreen;
 CGRect actual=screen.bounds,native=screen.nativeBounds;
 valid=screen&&CGRectEqualToRect(actual,CGRectMake(0,0,FL_SCREEN_PT_W,FL_SCREEN_PT_H))&&CGRectEqualToRect(native,CGRectMake(0,0,FL_SCREEN_PX_W,FL_SCREEN_PX_H))&&screen.scale==FL_SCREEN_SCALE&&screen.nativeScale==FL_SCREEN_SCALE;
 printf("display-ca-uikit bounds=%g,%g,%g,%g native=%g,%g,%g,%g scale=%g native-scale=%g valid=%d\n",actual.origin.x,actual.origin.y,actual.size.width,actual.size.height,native.origin.x,native.origin.y,native.size.width,native.size.height,screen.scale,screen.nativeScale,(int)valid);
 if(!valid)return 63;
 printf("display-ca-mode-complete genuine=1 uikit-geometry=1 rendered-frame=0 input=0 frame-clock=0\n");return 0;
}
int main(int argc,char **argv) {
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 @autoreleasepool {
  int rc=0;
  if(argc==5||argc==6){
   rc=linux_display_start("/frames/display.rgba");printf("display-start rc=%d\n",rc);if(rc)return 2;
   if(setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
      setenv("__mldr_host_profile","experimental-darwin23",1)||
      setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 6;
   fprintf(stderr,"display-child-context socket=%s prefix=%s\n",getenv("__mldr_sockpath"),getenv("__mldr_vchroot"));
   return linux_display_child(argv[1],argv[2],argc==6?argv[5]:"--client");
  }
  mach_port_t kernel_bootstrap=0;mach_port_type_t type=0;
  int brc=task_get_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,&kernel_bootstrap);
  int trc=mach_port_type(mach_task_self(),kernel_bootstrap,&type);
  printf("display-client-start pid=%d ppid=%d argc=%d bootstrap-global=%u kernel=%u get-rc=%d type-rc=%d type=%x\n",getpid(),getppid(),argc,bootstrap_port,kernel_bootstrap,brc,trc,type);
  if(argc==2&&!strcmp(argv[1],"--ca-enumeration-client"))return ca_enumeration_probe();
  if(argc==2&&!strcmp(argv[1],"--ca-mode-client"))return ca_mode_probe();
  if(argc==2&&!strcmp(argv[1],"--workloop-cross-client"))return linux_display_workloop_cross_probe();
  if(argc==2&&!strcmp(argv[1],"--workloop-sync-client"))return linux_display_workloop_probe();
  if(argc==2&&!strcmp(argv[1],"--xpc-async-lifecycle-client"))return linux_display_xpc_lifecycle_probe();
  if(argc==2&&!strncmp(argv[1],"--xpc-",6))return linux_display_xpc_probe(strcmp(argv[1],"--xpc-async-client")!=0,!strcmp(argv[1],"--xpc-sync-mutant-client"));
  if(argc==2&&!strcmp(argv[1],"--preferences-client")){
   printf("display-preferences-enter key=AppleLanguages domain=AnyApplication\n");
   CFPropertyListRef value=CFPreferencesCopyAppValue(CFSTR("AppleLanguages"),kCFPreferencesAnyApplication);
   printf("display-preferences-return value=%p\n",value);
   if(value){CFShow(value);CFRelease(value);}
   return 0;
  }
  void *image=dlopen("/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices",RTLD_NOW);
  if(!image){fprintf(stderr,"BKS dlopen: %s\n",dlerror());return 3;}
  int (*start)(void)=dlsym(image,"BKSDisplayServicesStart");
  if(!start){fprintf(stderr,"BKS symbol: %s\n",dlerror());return 4;}
  printf("display-actual-BKS-start-enter\n");
  rc=start();
  printf("display-actual-BKS-start rc=%d\n",rc);
  return rc==1?0:5;
 }
}
