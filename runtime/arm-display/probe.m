#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <stdio.h>
#include <unistd.h>
#include <stdlib.h>
extern int linux_display_start(const char *);
extern int linux_display_child(const char *,const char *,const char *);
int main(int argc,char **argv) {
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 @autoreleasepool {
  int rc=0;
  if(argc==5){
   rc=linux_display_start("/frames/display.rgba");printf("display-start rc=%d\n",rc);if(rc)return 2;
   if(setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
      setenv("__mldr_host_profile","experimental-darwin23",1)||
      setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 6;
   fprintf(stderr,"display-child-context socket=%s prefix=%s\n",getenv("__mldr_sockpath"),getenv("__mldr_vchroot"));
   return linux_display_child(argv[1],argv[2],"--client");
  }
  printf("display-client-start pid=%d argc=%d\n",getpid(),argc);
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
