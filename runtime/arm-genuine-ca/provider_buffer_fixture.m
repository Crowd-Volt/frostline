/* Independent 32x32 fixture ONLY. No app, FrontBoard, or presentation credit.
 * Repeats the exercised red/green -> blue/green tree through the new adapter.
 * Native owner builds/runs on unchanged qualified h84; never execute on Mac. */
#import "genuine_ca_output.h"
#import <mach/task_info.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#ifndef CVGCA_MODULE_SHA256
#error Bind the exact adapter source hash in the native-owner build plan
#endif
#ifndef CVGCA_FIXTURE_SHA256
#error Bind this exact independent fixture source hash
#endif
static uint64_t nowNS(void) {
    struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))return UINT64_MAX;
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
}
static void color(CALayer *layer,CGFloat r,CGFloat g,CGFloat b) {
    CGColorSpaceRef space=CGColorSpaceCreateDeviceRGB();CGFloat v[]={r,g,b,1};
    CGColorRef c=CGColorCreate(space,v);layer.backgroundColor=c;
    CGColorRelease(c);CGColorSpaceRelease(space);
}
static BOOL regions(const unsigned char *p,unsigned pass) {
    for(unsigned y=4;y<28;y+=19)for(unsigned x=4;x<28;x+=19) {
        const unsigned char *v=p+(y*32+x)*4;
        unsigned r=x<16?(pass?0:255):0,g=x<16?0:255,b=x<16?(pass?255:0):0;
        if(v[0]!=r || v[1]!=g || v[2]!=b || v[3]!=255)return NO;
    }
    return YES;
}
static int run(NSString *qc,const char *destination) {
    NSError *error=nil;
    CVGenuineCAOutput *output=[[CVGenuineCAOutput alloc] initWithPinnedQuartzCore:qc width:32 height:32 error:&error];
    if(!output){fprintf(stderr,"init refused: %s\n",error.description.UTF8String);return 65;}
    if(getenv("CA_FORCE_LOCAL_SERVER"))return 66;
    int fd=open(destination,O_CREAT|O_EXCL|O_RDWR|O_NOFOLLOW,0600);
    if(fd<0 || ftruncate(fd,4096))return 73;
    void *mapping=mmap(NULL,4096,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
    if(mapping==MAP_FAILED)return 73;
    audit_token_t audit={{0}};mach_msg_type_number_t count=TASK_AUDIT_TOKEN_COUNT;
    if(task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)&audit,&count) ||
        count!=TASK_AUDIT_TOKEN_COUNT || audit.val[5]!=(uint32_t)getpid())return 65;
    struct stat original={0};if(fstat(fd,&original))return 73;
    struct cv_provider_resource resource={.framebuffer_fd=fd,.framebuffer_address=mapping,
        .framebuffer_bytes=4096,.row_bytes=128,.width=32,.height=32,.scale=1,
        .display_id=[output.displaySnapshot[@"display_id"] unsignedIntValue],
        .provider_pid=(uint32_t)getpid(),.generation=1,.ca=output.borrowedServerPort};
    CVGCAWithLease lease=^int(const struct cv_provider_resource *expected,audit_token_t child,
                              int (^copy)(const struct cv_provider_resource *live)) {
        /* Single synchronous fixture thread; no retirement/reuse exists. This
         * is a real file/mapping, NOT the production child lease callback. */
        audit_token_t current={{0}};mach_msg_type_number_t n=TASK_AUDIT_TOKEN_COUNT;struct stat live={0};
        if(task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)&current,&n) ||
            memcmp(&current,&audit,sizeof(audit)) || memcmp(&child,&audit,sizeof(audit)) ||
            fstat(fd,&live) || live.st_dev!=original.st_dev || live.st_ino!=original.st_ino ||
            live.st_size!=4096 || expected->framebuffer_fd!=fd || expected->framebuffer_address!=mapping)return ESTALE;
        return copy(&resource);
    };
    CALayer *root=[CALayer layer],*left=[CALayer layer],*right=[CALayer layer];
    root.frame=CGRectMake(0,0,32,32);left.frame=CGRectMake(0,0,16,32);right.frame=CGRectMake(16,0,16,32);
    root.opaque=left.opaque=right.opaque=YES;color(root,0,0,0);color(left,1,0,0);color(right,0,1,0);
    [root addSublayer:left];[root addSublayer:right];
    uint64_t deadline=nowNS()+20000000000ull;
    uint32_t actualHostContext=0;
    for(unsigned pass=0;pass<2;pass++) {
        [CATransaction begin];[CATransaction setDisableActions:YES];if(pass)color(left,0,0,1);[CATransaction commit];
        NSDictionary *result=[output renderOwnedRoot:root expected:&resource child:audit withLease:lease
            requireChanged:pass!=0 deadlineNS:deadline error:&error];
        NSString *expectedBGRA=pass?@"531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9":
            @"d8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39";
        NSString *expectedRGBA=pass?@"d8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39":
            @"531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9";
        if(!result || !regions(mapping,pass) || ![result[@"actual_bgra_sha256"] isEqual:expectedBGRA] ||
            ![result[@"owned_rgba_sha256"] isEqual:expectedRGBA]) {
            fprintf(stderr,"pass %u refused: %s\n",pass,error.description.UTF8String?:"actual RGBA region mismatch");return 65;}
        actualHostContext=[result[@"host_context"] unsignedIntValue];
        NSMutableDictionary *record=[result mutableCopy];
        [record addEntriesFromDictionary:@{@"stage":@"actual_fixture_copy",@"pass":@(pass),
            @"module_sha256":@CVGCA_MODULE_SHA256,@"fixture_sha256":@CVGCA_FIXTURE_SHA256,
            @"scope":@"independent_fixture_not_foreign_app",@"region_match":@YES}];
        NSData *j=[NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:NULL];
        if(!j || fwrite(j.bytes,1,j.length,stdout)!=j.length || putchar('\n')==EOF || fflush(stdout))return 74;
    }
    NSData *before=[NSData dataWithBytes:mapping length:4096];error=nil;
    if([output renderOwnedRoot:root expected:&resource child:audit withLease:lease requireChanged:YES
        deadlineNS:deadline error:&error] || error.code!=EAGAIN || memcmp(mapping,before.bytes,4096))return 65;
    CVSceneLayerRecord numeric={.context_id=actualHostContext,.render_id=0,.level=0};
    /* Only the numeric-token constructor for our ACTUAL host context is checked.
     * It is NOT attached and NOT claimed to prove a foreign context binding. */
    if(![output prepareNumericReferences:&numeric count:1 error:&error])return 65;
    if([output attachSceneLayers:@{} error:&error] || error.code!=ENOTSUP)return 65;
    if(msync(mapping,4096,MS_SYNC))return 74;
    puts("{\"fixture_passed\":true,\"presentation_passed\":false,\"foreign_attachment_supported\":false,\"unchanged_refused\":true}");
    /* Fresh process exit owns server threads, context, mapping and open FD. */
    return 0;
}
int main(int argc,char **argv) {
    if(argc!=4 || strcmp(argv[1],"--fixture-only") || argv[2][0]!='/' || argv[3][0]!='/')return 64;
    alarm(25);
    @autoreleasepool {return run(@(argv[2]),argv[3]);}
}
