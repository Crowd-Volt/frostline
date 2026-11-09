#import "keyboard_client_probe.h"
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdatomic.h>
#include <string.h>
#include <unistd.h>
#include <mach/task_info.h>
@interface NSObject (CVKeyboardClientAPI)
+ (id)sharedInstance;
- (NSArray *)allKeyboardDevices;
@end
static int hashFile(NSString *path, NSString *expected) {
    int fd=open(path.fileSystemRepresentation,O_RDONLY);
    if(fd<0)return errno;
    CC_SHA256_CTX h;CC_SHA256_Init(&h);unsigned char b[65536],d[32];ssize_t n;
    while((n=read(fd,b,sizeof(b)))>0)CC_SHA256_Update(&h,b,(CC_LONG)n);
    int e=n<0?errno:0;close(fd);if(e)return e;CC_SHA256_Final(d,&h);
    NSMutableString *s=[NSMutableString stringWithCapacity:64];
    for(unsigned i=0;i<32;i++)[s appendFormat:@"%02x",d[i]];
    return [s isEqual:expected]?0:EACCES;
}
/* Authenticate requested AND actual mapped images, genuine runtime class,
 * anchor type/IMP offset/live code32. No offset is ever directly invoked. */
static BOOL methodOrigin(Class cls, SEL sel, BOOL isClass, const char *types,
                         uintptr_t offset, NSString *path, NSString *expected) {
    Method m=isClass?class_getClassMethod(cls,sel):class_getInstanceMethod(cls,sel);
    IMP imp=m?method_getImplementation(m):NULL;Dl_info a={0},b={0};
    const char *actual=m?method_getTypeEncoding(m):NULL;
    if(!actual || strcmp(actual,types) || !imp ||
       !dladdr((const void *)imp,&a) || !dladdr((__bridge const void *)cls,&b) ||
       !a.dli_fname || a.dli_fbase!=b.dli_fbase ||
       (uintptr_t)imp-(uintptr_t)a.dli_fbase!=offset)return NO;
    unsigned char code[32];int fd=open(path.fileSystemRepresentation,O_RDONLY);
    if(fd<0)return NO;ssize_t n=pread(fd,code,sizeof(code),(off_t)offset);close(fd);
    if(n!=sizeof(code) || memcmp(code,(const void *)imp,sizeof(code)))return NO;
    NSString *mapped=@(a.dli_fname);
    if(access(mapped.fileSystemRepresentation,R_OK) && [mapped hasPrefix:@"/"] &&
       ![mapped hasPrefix:@"/Volumes/SystemRoot/"])
        mapped=[@"/Volumes/SystemRoot" stringByAppendingString:mapped];
    return hashFile(mapped,expected)==0;
}

static void timeout_exit(int sig) {
    (void)sig;static const char row[]="{\"role\":\"keyboard-client\",\"stage\":\"20s-timeout\",\"passed\":false}\n";
    (void)write(STDERR_FILENO,row,sizeof(row)-1);_exit(124);
}
static int lease(const struct cv_keyboard_probe_inputs *in,audit_token_t self,uint64_t generation,uint64_t *out) {
    audit_token_t expected={{0}};uint64_t g=0;int e=in->read_live_lease(in->context,&expected,&g);
    if(e || !g || (generation && generation!=g) || memcmp(&self,&expected,sizeof(self)))return e?:ESTALE;
    *out=g;return 0;
}
static void emit(const struct cv_keyboard_probe_inputs *in,NSString *stage,int result,audit_token_t audit,uint64_t generation) {
    NSDictionary *r=@{@"role":@"keyboard-client",@"stage":stage,@"result":@(result),
        @"audit_words":@[@(audit.val[0]),@(audit.val[1]),@(audit.val[2]),@(audit.val[3]),@(audit.val[4]),@(audit.val[5]),@(audit.val[6]),@(audit.val[7])],
        @"generation":@(generation),@"registered_keyboard_claim":@NO,@"actual_input":@NO,@"ui_passed":@NO};
    NSData *d=[NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:NULL];
    if(d && d.length<4096)in->emit_json(in->context,d.bytes,d.length);
}
int cv_keyboard_client_probe(const struct cv_keyboard_probe_inputs *in) {
    static atomic_int used;
    if(!in || !in->back_board_services_path || in->back_board_services_path[0]!='/' ||
       !in->read_live_lease || !in->emit_json)return 64;
    if(atomic_exchange(&used,1))return 65;
    struct sigaction action={0};action.sa_handler=timeout_exit;sigemptyset(&action.sa_mask);
    if(sigaction(SIGALRM,&action,NULL))return 66;
    alarm(20); /* Keep armed through worker exit, including genuine teardown. */
    audit_token_t self={{0}};mach_msg_type_number_t n=TASK_AUDIT_TOKEN_COUNT;
    if(task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)&self,&n) || n!=TASK_AUDIT_TOKEN_COUNT ||
       self.val[5]!=(uint32_t)getpid() || !self.val[7])return 67;
    uint64_t generation=0;int e=lease(in,self,0,&generation);if(e)return 68;
    @autoreleasepool {@try {
        NSString *path=@(in->back_board_services_path);
        NSString *pin=@"3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab";
        if(hashFile(path,pin))return 69;
        void *handle=dlopen(path.fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);if(!handle)return 70;
        Class cls=(__bridge Class)dlsym(handle,"OBJC_CLASS_$_BKSHIDKeyboardService");
        if(!cls || cls!=objc_getClass("BKSHIDKeyboardService") ||
           !methodOrigin(cls,@selector(sharedInstance),YES,"@16@0:8",0x2c4c,path,pin) ||
           !methodOrigin(cls,@selector(allKeyboardDevices),NO,"@16@0:8",0x1f98,path,pin))return 71;
        if(lease(in,self,generation,&generation))return 72;
        emit(in,@"sharedInstance-enter",0,self,generation);
        id client=[cls sharedInstance]; /* Genuine absent-remote-target BRK stays intact. */
        if(![client isKindOfClass:cls])return 73;
        if(lease(in,self,generation,&generation))return 74;
        emit(in,@"allKeyboardDevices-enter",0,self,generation);
        /* Genuine method acquires a temporary observer assertion +0x1fb8,
         * consumes the synchronous registry result +0x33f8..3418, then
         * invalidates the assertion +0x2014 (disable). No private toggles. */
        NSArray *devices=[client allKeyboardDevices];
        if(lease(in,self,generation,&generation))return 75;
        if(![devices isKindOfClass:[NSArray class]] || devices.count)return 76;
        emit(in,@"genuine-empty-array-returned-parent-validation-required",0,self,generation);return 0;
    }@catch(NSException *exception){(void)exception;emit(in,@"exception",77,self,generation);return 77;}}
}
