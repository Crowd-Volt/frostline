#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <stdio.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>
#include <mach/mach.h>
extern mach_port_t bootstrap_port;
extern int linux_display_start(const char *);
extern int linux_display_child(const char *,const char *,const char *);
extern int linux_display_xpc_probe(int,int);
extern int linux_display_xpc_lifecycle_probe(void);
extern int linux_display_workloop_probe(void);
extern int linux_display_workloop_cross_probe(void);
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
