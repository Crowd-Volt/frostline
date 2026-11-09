#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>
static BOOL (*originalRender)(id,SEL);
static BOOL unavailableRender(id self,SEL cmd){
    static unsigned logged;
    if(!logged++)fprintf(stderr,"MEASURED cv18-map-no-renderer nil Metal device; skipped renderSync\n");
    return NO;
}
static void installMapGuard(void){
    Class cls=objc_getClass("MLNMapView");SEL sel=sel_registerName("renderSync");
    Method m=cls?class_getInstanceMethod(cls,sel):NULL;Dl_info di={0};
    if(!m || strcmp(method_getTypeEncoding(m),"B16@0:8") || !dladdr((void *)method_getImplementation(m),&di) ||
        (uintptr_t)method_getImplementation(m)-(uintptr_t)di.dli_fbase!=0xa32f8){fprintf(stderr,"MEASURED cv18-map-guard refused ABI\n");return;}
    NSString *path=@(di.dli_fname);NSData *d=[NSData dataWithContentsOfFile:path];
    if(!d)d=[NSData dataWithContentsOfFile:[@"/Volumes/SystemRoot" stringByAppendingString:path]];
    unsigned char hash[32];if(!d || d.length>UINT32_MAX)return;CC_SHA256(d.bytes,(CC_LONG)d.length,hash);
    NSMutableString *hex=[NSMutableString string];for(unsigned i=0;i<32;i++)[hex appendFormat:@"%02x",hash[i]];
    if(![hex isEqual:@"d33ab09c845167b9f18cc8a34653325a3eb3f824a66ae5d033d5737f5c6e29ce"]){fprintf(stderr,"MEASURED cv18-map-guard refused image\n");return;}
    id (*device)(void)=dlsym(RTLD_DEFAULT,"MTLCreateSystemDefaultDevice");
    if(!device){fprintf(stderr,"MEASURED cv18-map-guard no Metal entry\n");return;}
    if(device()){fprintf(stderr,"MEASURED cv18-map-guard real device; original renderer retained\n");return;}
    originalRender=(void *)method_setImplementation(m,(IMP)unavailableRender);
    fprintf(stderr,"MEASURED cv18-map-guard installed nil-device renderer gate\n");
}
__attribute__((constructor)) static void startMapGuard(void){dispatch_async(dispatch_get_main_queue(),^{installMapGuard();});}
