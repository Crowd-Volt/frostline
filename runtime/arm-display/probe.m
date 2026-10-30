#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <stdio.h>
#include <unistd.h>
extern int linux_display_start(const char *);
int main(void) {
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 @autoreleasepool {
  int rc=linux_display_start("/frames/display.rgba");printf("display-start rc=%d\n",rc);if(rc)return 2;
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
