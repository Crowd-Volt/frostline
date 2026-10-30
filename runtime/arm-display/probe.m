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
  int (*get)(float*,float*,float*,float*,unsigned char*,unsigned char*)=dlsym(image,"_BKSDisplayServicesGetMainScreenInfo");
  if(!get){fprintf(stderr,"BKS symbol: %s\n",dlerror());return 4;}
  float w=0,h=0,scale=0,other=0;unsigned char external=99,disabled=99;
  rc=get(&w,&h,&scale,&other,&external,&disabled);
  printf("display-actual-BKS rc=%d width=%f height=%f scale=%f other=%f external=%u disabled=%u\n",rc,w,h,scale,other,external,disabled);
  return rc||w!=320||h!=640||scale!=1||external||disabled?5:0;
 }
}
