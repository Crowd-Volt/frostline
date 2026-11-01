/* NEW controlled current-scene fixture, Linux native owner only, source-only.
 * Same audited exec producer: genuine context/root A red-green then NEW genuine
 * context/root B blue-green after command + flush/synchronize + accepted READY.
 * Public first/current APIs only; exact 4096-byte RGBA oracles. Empty/unsupported
 * and unchanged requests copy nothing. No genuine FBS decoding, app presentation,
 * newest-commit fence, global PID/context ownership, ACK or input credit.
 * --provider ... <child|generation|resource> selects ONE terminal scope fault per
 * fresh process; no old fixtures or automatic sequence of native runs. */
#import "genuine_ca_output.h"
#import "ca_fixture_api.h"
#import <mach/task_info.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include "bootstrap_wire.h"
#include <CommonCrypto/CommonDigest.h>
#include <xpc/xpc.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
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
extern char **environ;
extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_look_up(mach_port_t,const char *,mach_port_t *);
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern void xpc_dictionary_set_mach_send(xpc_object_t,const char *,mach_port_t);
extern long linux_display_clone_image(const char *,char *const *);
extern int linux_display_wait_image(long,int);

static NSString *const QCPin=@"674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51";
static const char *const ControlService="org.ios-linux-lab.current-scene-snapshot-fixture.control";
enum { PROBE_ID=0x4c464c30, HELLO_ID=0x4c464c31, READY_ID=0x4c464c32, COMMAND_ID=0x4c464c33,
       PRODUCE_FRAME0=1, PRODUCE_FRAME1=2, RELEASE=3, BUDGET_NS=25000000000ull };
struct fixture_hello { mach_msg_header_t h; };
/* Readiness payload: only the actual contextId and full 64-bit root render id. */
struct fixture_ready { mach_msg_header_t h; uint32_t context_id; uint32_t zero; uint64_t root_render_id; };
struct fixture_command { mach_msg_header_t h; uint32_t command; uint32_t zero; };

static uint64_t nowNS(void) {
    struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))return UINT64_MAX;
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
}
static uint64_t sampleDeadline(uint64_t protocol) {
    uint64_t limit=nowNS()+20000000000ull;return protocol<limit?protocol:limit;
}
static NSString *sha(const void *bytes,size_t length) {
    unsigned char digest[32];CC_SHA256(bytes,(CC_LONG)length,digest);
    NSMutableString *s=[NSMutableString stringWithCapacity:64];
    for(unsigned i=0;i<32;i++)[s appendFormat:@"%02x",digest[i]];return s;
}
static NSString *fileSHA(const char *path) {
    if(!path)return nil;NSString *s=@(path);
    if(access(path,R_OK) && [s hasPrefix:@"/"])s=[@"/Volumes/SystemRoot" stringByAppendingString:s];
    NSData *d=[NSData dataWithContentsOfFile:s];return d?sha(d.bytes,d.length):nil;
}
static BOOL at(const void *function,const void *base,uintptr_t offset) {
    Dl_info i={0};return function && dladdr(function,&i) && i.dli_fbase==base &&
        (uintptr_t)function-(uintptr_t)base==offset;
}
static BOOL method(Class c,const char *sel,const char *types,BOOL cls,const void *base,uintptr_t offset) {
    Method m=cls?class_getClassMethod(c,sel_registerName(sel)):class_getInstanceMethod(c,sel_registerName(sel));
    return m && !strcmp(method_getTypeEncoding(m),types) && at((const void *)method_getImplementation(m),base,offset);
}
static void color(CALayer *layer,CGFloat r,CGFloat g,CGFloat b) {
    CGColorSpaceRef space=CGColorSpaceCreateDeviceRGB();CGFloat v[]={r,g,b,1};
    CGColorRef c=CGColorCreate(space,v);layer.backgroundColor=c;
    CGColorRelease(c);CGColorSpaceRelease(space);
}
static int row(NSDictionary *record) {
    NSData *j=[NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:NULL];
    if(!j || fwrite(j.bytes,1,j.length,stdout)!=j.length || putchar('\n')==EOF || fflush(stdout))return 74;
    return 0;
}
static NSArray *words(const audit_token_t *a) {
    NSMutableArray *w=[NSMutableArray arrayWithCapacity:8];
    for(unsigned i=0;i<8;i++)[w addObject:@(a->val[i])];return w;
}
static int selfAudit(audit_token_t *out) {
    mach_msg_type_number_t n=TASK_AUDIT_TOKEN_COUNT;
    return task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)out,&n) || n!=TASK_AUDIT_TOKEN_COUNT ||
        out->val[5]!=(uint32_t)getpid();
}
/* Pinned QuartzCore image base from an exported anchor, with the file hash. */
static const void *pinnedBase(void *handle,const char *anchor) {
    Dl_info origin={0};void *symbol=dlsym(handle,anchor);
    if(!symbol || !dladdr(symbol,&origin) || ![fileSHA(origin.dli_fname) isEqual:QCPin])return NULL;
    return origin.dli_fbase;
}
typedef uint64_t (*CVGetRenderId)(CALayer *);
typedef void (*CVSynchronize)(id,SEL);
static CVSynchronize pinnedSynchronize(const void *base) {
    if(!method(CATransaction.class,"synchronize","v16@0:8",YES,base,0x267480))return NULL;
    return (CVSynchronize)method_getImplementation(class_getClassMethod(CATransaction.class,sel_registerName("synchronize")));
}

/* ---------------- producer ---------------- */
static mach_port_t producerReply;
/* One combined send/receive per command, as in launcher.c's stage two. */
static int exchange(mach_port_t control,mach_msg_header_t *message,mach_msg_size_t size,uint32_t expected,uint64_t deadline) {
    union {struct fixture_ready r;struct fixture_command c;unsigned char bytes[sizeof(struct fixture_ready)+sizeof(mach_msg_max_trailer_t)];} in={0};
    memcpy(in.bytes,message,size);
    in.r.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
    in.r.h.msgh_size=size;in.r.h.msgh_remote_port=control;in.r.h.msgh_local_port=producerReply;
    uint64_t now=nowNS();if(now>=deadline)return ETIMEDOUT;
    kern_return_t kr=mach_msg(&in.r.h,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,size,sizeof(in),
        producerReply,(mach_msg_timeout_t)((deadline-now)/1000000+1),MACH_PORT_NULL);
    if(kr)return kr;
    if(in.c.h.msgh_id!=COMMAND_ID || (in.c.h.msgh_bits&MACH_MSGH_BITS_COMPLEX) || in.c.h.msgh_size!=sizeof(struct fixture_command) ||
        in.c.command!=expected || in.c.zero)return EPROTO;
    return 0;
}
static int producer(const char *qc) {
    audit_token_t audit={{0}};
    if(selfAudit(&audit))return 65;
    /* Same path spelling the adapter opens: dyld returns the image already mapped by linkage. */
    void *image=dlopen(qc,RTLD_NOW|RTLD_LOCAL);const void *base=image?pinnedBase(image,"CARenderServerStart"):NULL;
    CVGetRenderId renderId=image?(CVGetRenderId)dlsym(image,"CALayerGetRenderId"):NULL;
    Class context=NSClassFromString(@"CAContext");
    CVSynchronize sync=base?pinnedSynchronize(base):NULL;
    if(!base || !at((const void *)renderId,base,0x1e0fd8) || !sync ||
        !method(context,"remoteContextWithOptions:","@24@0:8@16",YES,base,0x2917b4) ||
        !method(context,"contextId","I16@0:8",NO,base,0x28f2e8) ||
        !method(context,"setLayer:","v24@0:8@16",NO,base,0x28fb18) ||
        !method(context,"layer","@16@0:8",NO,base,0x28fb0c)) {
        fprintf(stderr,"producer: pinned QuartzCore ABI refused\n");return 65;}
    mach_port_t control=MACH_PORT_NULL,special=MACH_PORT_NULL;
    kern_return_t specialKr=task_get_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,&special);
    /* Diagnostic: the inherited right's type and one raw send to it (launcher.c
     * stage-two style, no reply expected) separate a wrong/dead inherited right
     * from an init-time libxpc latch. The registry logs and drops the probe. */
    mach_port_type_t specialType=0;kern_return_t typeKr=mach_port_type(mach_task_self(),special,&specialType);
    struct fixture_hello probe={{0}};
    probe.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0);probe.h.msgh_size=sizeof(probe);
    probe.h.msgh_remote_port=special;probe.h.msgh_id=PROBE_ID;
    kern_return_t probeKr=mach_msg(&probe.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(probe),0,MACH_PORT_NULL,5000,MACH_PORT_NULL);
    fprintf(stderr,"producer: inherited special-kr=%d special=%u type-kr=%d type=%x bootstrap_port=%u raw-probe-kr=%d\n",
        specialKr,special,typeKr,specialType,bootstrap_port,probeKr);
    kern_return_t lookupKr=MACH_PORT_VALID(special)?bootstrap_look_up(bootstrap_port,ControlService,&control):KERN_INVALID_NAME;
    kern_return_t replyKr=MACH_PORT_VALID(control)?mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&producerReply):KERN_INVALID_NAME;
    if(specialKr || !MACH_PORT_VALID(special) || lookupKr || !MACH_PORT_VALID(control) || replyKr) {
        fprintf(stderr,"producer: inherited registry/control lookup refused special-kr=%d special=%u bootstrap_port=%u lookup-kr=%d control=%u reply-kr=%d\n",
            specialKr,special,bootstrap_port,lookupKr,control,replyKr);return 69;}
    if(row(@{@"role":@"producer",@"stage":@"exec",@"pid":@(getpid()),@"audit_words":words(&audit),
        @"ca_force_local_server_absent":@YES,@"quartzcore_sha256":QCPin,@"fixture_sha256":@CVGCA_FIXTURE_SHA256,
        @"server_started_here":@NO}))return 74;
    uint64_t deadline=nowNS()+BUDGET_NS;
    struct fixture_hello hello={{0}};hello.h.msgh_id=HELLO_ID;
    int e=exchange(control,&hello.h,sizeof(hello),PRODUCE_FRAME0,deadline);
    if(e){fprintf(stderr,"producer: hello exchange %d\n",e);return 70;}
    CALayer *root=[CALayer layer],*left=[CALayer layer],*right=[CALayer layer];
    root.frame=CGRectMake(0,0,32,32);left.frame=CGRectMake(0,0,16,32);right.frame=CGRectMake(16,0,16,32);
    root.opaque=left.opaque=right.opaque=YES;color(root,0,0,0);color(left,1,0,0);color(right,0,1,0);
    [root addSublayer:left];[root addSublayer:right];
    CVCAContext *ctx=[(id)context remoteContextWithOptions:@{}];
    if(!ctx || !ctx.contextId){fprintf(stderr,"producer: remote RegisterClient produced no context\n");return 71;}
    NSMutableArray *held=[NSMutableArray arrayWithObjects:ctx,root,nil];
    uint32_t cid=0;uint64_t rid=0;
    for(unsigned pass=0;pass<2;pass++) {
        if(pass) {
            /* Keep context/root A alive, so B cannot be a recycled namespace. */
            root=[CALayer layer];left=[CALayer layer];right=[CALayer layer];
            root.frame=CGRectMake(0,0,32,32);left.frame=CGRectMake(0,0,16,32);right.frame=CGRectMake(16,0,16,32);
            root.opaque=left.opaque=right.opaque=YES;color(root,0,0,0);color(left,0,0,1);color(right,0,1,0);
            [root addSublayer:left];[root addSublayer:right];
            ctx=[(id)context remoteContextWithOptions:@{}];
            if(!ctx || !ctx.contextId)return 71;
            [held addObject:ctx];[held addObject:root];
        }
        [CATransaction begin];[CATransaction setDisableActions:YES];ctx.layer=root;
        [CATransaction commit];[CATransaction flush];
        uint64_t entry=nowNS();sync(CATransaction.class,sel_registerName("synchronize"));uint64_t returned=nowNS();
        if(ctx.layer!=root){fprintf(stderr,"producer: context root changed\n");return 72;}
        uint32_t c=ctx.contextId;uint64_t r=renderId(ctx.layer);
        if(!c || !r || (pass && (c==cid || r==rid))) {
            fprintf(stderr,"producer: identity refused pass=%u cid=%u rid=%llu\n",pass,c,(unsigned long long)r);return 72;}
        cid=c;rid=r;
        if(row(@{@"role":@"producer",@"stage":@"ready",@"pass":@(pass),@"context_id":@(cid),@"root_render_id":@(rid),
            @"commit_flush_returned":@YES,@"synchronize_entry_ns":@(entry),@"synchronize_return_ns":@(returned)}))return 74;
        struct fixture_ready ready={0};ready.h.msgh_id=READY_ID;ready.context_id=cid;ready.root_render_id=rid;
        e=exchange(control,&ready.h,sizeof(ready),pass?RELEASE:PRODUCE_FRAME1,deadline);
        if(e){fprintf(stderr,"producer: ready exchange pass=%u %d\n",pass,e);return 73;}
    }
    /* Context and tree were retained until the release command; exit reclaims them. */
    return row(@{@"role":@"producer",@"stage":@"released",@"context_id":@(cid),@"root_render_id":@(rid),@"retained_contexts":@(held.count/2)});
}

/* ---------------- provider ---------------- */
static mach_port_t registry,control,carender;
static long child;
static pthread_mutex_t auditLock=PTHREAD_MUTEX_INITIALIZER;
static int auditFrozen;static audit_token_t childAudit;
static _Atomic unsigned registryRequests,registryRefusals;
static void refuseExit(const char *why,int value) {
    fprintf(stderr,"provider: refused %s %d\n",why,value);
    if(child>0)linux_display_wait_image(child,1);
    _exit(65);
}
/* Kernel audit trailer of the clone child; the first admitted message freezes the
 * full tuple and every later registry/control message must equal it. */
static int admit(const mach_msg_audit_trailer_t *t) {
    if(t->msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0 || t->msgh_trailer_size<sizeof(*t))return EPROTO;
    int e=0;pthread_mutex_lock(&auditLock);
    if(t->msgh_audit.val[5]!=(uint32_t)child)e=EACCES;
    else if(!auditFrozen){childAudit=t->msgh_audit;auditFrozen=1;}
    else if(memcmp(&childAudit,&t->msgh_audit,sizeof(childAudit)))e=EACCES;
    pthread_mutex_unlock(&auditLock);return e;
}
static void preserve(const char *path,const void *bytes,size_t length) {
    int fd=open(path,O_WRONLY|O_CREAT|O_EXCL,0600);
    if(fd>=0){if(write(fd,bytes,length)!=(ssize_t)length){}close(fd);}
}
/* display.c registry_main's framing, decoder and reply, with every request
 * admitted only from the clone child and one extra exact fixture control name. */
static void *registryMain(void *unused) {
    (void)unused;
    for(;;) {
        union {mach_msg_header_t h;unsigned char bytes[8192];} raw={0};
        int rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),registry,0,0);
        if(rc==MACH_RCV_INTERRUPTED)continue;
        if(rc)refuseExit("bootstrap-receive",rc);
        unsigned index=registryRequests++;
        if(index>=4096)refuseExit("bootstrap-request-bound",(int)index);
        if((uint32_t)raw.h.msgh_id==PROBE_ID && raw.h.msgh_size==sizeof(struct fixture_hello) &&
            !(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)) {
            mach_msg_audit_trailer_t t;memcpy(&t,raw.bytes+sizeof(struct fixture_hello),sizeof(t));
            fprintf(stderr,"provider: registry raw-probe received index=%u audit-pid=%u admitted=%d\n",index,t.msgh_audit.val[5],admit(&t)==0);
            mach_msg_destroy(&raw.h);continue;
        }
        if(raw.h.msgh_size<32 || raw.h.msgh_size>sizeof(raw)-52 ||
            ((raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX) && !bootstrap_complex_refusal(raw.bytes,raw.h.msgh_size)) ||
            raw.h.msgh_voucher_port || MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE ||
            ((uint32_t)raw.h.msgh_id&0xffff0000U)!=0x40000000U) {
            preserve("/frames/current-scene-bootstrap-unsupported.msg",raw.bytes,sizeof(raw));
            refuseExit("bootstrap-framing",raw.h.msgh_id);
        }
        mach_msg_audit_trailer_t trailer;memcpy(&trailer,raw.bytes+((raw.h.msgh_size+3u)&~3u),sizeof(trailer));
        uint32_t routine=(uint32_t)raw.h.msgh_id&0xffffU;
        struct bootstrap_lookup request;
        int decoded=!bootstrap_decode_request(raw.bytes+24,raw.h.msgh_size-24,routine,&request);
        const char *name=decoded?request.name:"<unsupported-interface>";
        int audit=admit(&trailer),error;mach_port_t service=MACH_PORT_NULL;
        if(audit)error=45;
        else if(decoded && !strcmp(name,ControlService)){error=routine==207 && bootstrap_lookup_supported(&request)?0:45;service=control;}
        else {service=decoded?(mach_port_t)bootstrap_lookup_port(&request):MACH_PORT_NULL;
              error=bootstrap_lookup_error(routine,decoded?&request:NULL);}
        if(error){service=MACH_PORT_NULL;registryRefusals+=audit!=0;}
        xpc_object_t reply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
        if(!reply)refuseExit("bootstrap-reply-context",0);
        raw.h.msgh_remote_port=MACH_PORT_NULL;
        xpc_dictionary_set_int64(reply,"error",error);
        if(!error)xpc_dictionary_set_mach_send(reply,"port",service);
        rc=xpc_pipe_routine_reply(reply);
        fprintf(stderr,"provider: bootstrap-reply index=%u routine=%u service=%s audit=%d error=%d provided=%d rc=%d\n",
            index,routine,name,audit,error,!error,rc);
        reply=nil;mach_msg_destroy(&raw.h); /* ARC owns the reply object */
        if(rc)refuseExit("bootstrap-reply",rc);
    }
    return NULL;
}
/* One audited control message of the exact expected id/size. The send-once
 * reply right stays with the caller until the frame is copied. */
static int receiveControl(uint32_t id,mach_msg_size_t size,void *out,mach_port_t *reply,audit_token_t *audit,uint64_t deadline) {
    union {mach_msg_header_t h;unsigned char bytes[256];} raw={0};
    uint64_t now=nowNS();if(now>=deadline)return ETIMEDOUT;
    kern_return_t kr=mach_msg(&raw.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0)|
        MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT),0,sizeof(raw),control,(mach_msg_timeout_t)((deadline-now)/1000000+1),MACH_PORT_NULL);
    if(kr)return kr;
    size_t offset=((size_t)raw.h.msgh_size+3)&~(size_t)3;mach_msg_audit_trailer_t trailer={0};
    if(offset+sizeof(trailer)<=sizeof(raw))memcpy(&trailer,raw.bytes+offset,sizeof(trailer));
    if((uint32_t)raw.h.msgh_id!=id || raw.h.msgh_size!=size || (raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX) || raw.h.msgh_voucher_port ||
        MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(raw.h.msgh_remote_port) ||
        admit(&trailer)) {
        preserve("/frames/current-scene-control-refused.msg",raw.bytes,sizeof(raw));mach_msg_destroy(&raw.h);return EACCES;
    }
    memcpy(out,raw.bytes,size);*reply=raw.h.msgh_remote_port;*audit=trailer.msgh_audit;return 0;
}
static int sendCommand(mach_port_t reply,uint32_t command) {
    struct fixture_command c={0};
    c.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0);c.h.msgh_size=sizeof(c);
    c.h.msgh_remote_port=reply;c.h.msgh_id=COMMAND_ID;c.command=command;
    return mach_msg(&c.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(c),0,MACH_PORT_NULL,5000,MACH_PORT_NULL);
}

/* Controlled fixture owner. Setup remains outside the module and its copy
 * lease; no production resource callback is invented here. */
static int provider(const char *qc,const char *destination,const char *mldr,const char *sock,const char *prefix,const char *self,const char *retirement) {
    uint64_t deadline=nowNS()+BUDGET_NS;
    if(getenv("CA_FORCE_LOCAL_SERVER"))return 66;
    NSError *error=nil;
    CVGenuineCAOutput *output=[[CVGenuineCAOutput alloc] initWithPinnedQuartzCore:@(qc) width:32 height:32 error:&error];
    if(!output){fprintf(stderr,"provider: init refused: %s\n",error.description.UTF8String);return 65;}
    NSDictionary *display=output.displaySnapshot;
    if(getenv("CA_FORCE_LOCAL_SERVER") || ![display[@"width"] isEqual:@32] || ![display[@"height"] isEqual:@32] ||
        ![display[@"scale"] isEqual:@1])return 65;
    mach_port_t server=output.borrowedServerPort;
    audit_token_t audit={{0}};if(selfAudit(&audit))return 65;
    int fd=open(destination,O_CREAT|O_EXCL|O_RDWR|O_NOFOLLOW,0600);
    if(fd<0 || ftruncate(fd,4096))return 73;
    unsigned char *mapping=mmap(NULL,4096,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
    if(mapping==MAP_FAILED)return 73;
    struct stat original={0};if(fstat(fd,&original))return 73;
    const struct cv_provider_resource resource={.framebuffer_fd=fd,.framebuffer_address=mapping,
        .framebuffer_bytes=4096,.row_bytes=128,.width=32,.height=32,.scale=1,
        .display_id=[display[@"display_id"] unsignedIntValue],.provider_pid=(uint32_t)getpid(),
        .generation=1,.ca=server,.genuine_ca_server=1,.genuine_display_name="LCD"};

    if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&registry) ||
        mach_port_insert_right(mach_task_self(),registry,registry,MACH_MSG_TYPE_MAKE_SEND) ||
        mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&control) ||
        mach_port_insert_right(mach_task_self(),control,control,MACH_MSG_TYPE_MAKE_SEND))return 69;
    carender=server;bootstrap_admit_carender_server(carender);
    if(task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry))return 69;
    if(setenv("__mldr_sockpath",sock,1) || setenv("__mldr_vchroot",prefix,1) ||
        setenv("__mldr_host_profile","experimental-darwin23",1) ||
        setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1) ||
        getenv("CA_FORCE_LOCAL_SERVER"))return 69;
    char *args[]={(char *)mldr,(char *)self,(char *)"--producer",(char *)qc,NULL};
    child=linux_display_clone_image(mldr,args);
    if(child<=0){fprintf(stderr,"provider: clone failed %ld\n",child);return 69;}
    pthread_t thread;
    if(pthread_create(&thread,NULL,registryMain,NULL) || pthread_detach(thread))refuseExit("registry-thread",0);
    if(row(@{@"role":@"provider",@"stage":@"producer-exec",@"child_pid":@(child),@"display":display,
        @"ca_force_local_server_absent":@YES,@"exec":@"linux_child.c raw clone/execve"}))refuseExit("row",0);
    __block mach_port_t reply=MACH_PORT_NULL;audit_token_t messageAudit={{0}};
    struct fixture_hello hello;
    int e=receiveControl(HELLO_ID,sizeof(hello),&hello,&reply,&messageAudit,deadline);
    if(e)refuseExit("hello",e);
    if(row(@{@"role":@"provider",@"stage":@"admitted",@"child_pid":@(child),@"audit_words":words(&messageAudit),@"generation":@1}))refuseExit("row",0);
    if(sendCommand(reply,PRODUCE_FRAME0))refuseExit("command-frame0",0);
    struct fixture_ready ready;
    e=receiveControl(READY_ID,sizeof(ready),&ready,&reply,&messageAudit,deadline);
    if(e)refuseExit("ready",e);
    if(!ready.context_id || !ready.root_render_id || ready.zero)refuseExit("ready-identity",0);
    uint64_t readyAccepted=nowNS();
    const CVSceneLayerRecord record={.context_id=ready.context_id,.render_id=ready.root_render_id,.level=0};
    __block unsigned leaseCalls=0,copyCalls=0;
    CVGCAWithLease lease=^int(const struct cv_provider_resource *expected,audit_token_t candidate,
                              int (^copy)(const struct cv_provider_resource *live)) {
        /* Mach/task queries precede the owner-copy lock. Child stays blocked
         * on READY and retains its actual root until RELEASE, as before. */
        audit_token_t current={{0}};mach_port_type_t type=0;
        if(selfAudit(&current) || memcmp(&current,&audit,sizeof(audit)) ||
            mach_port_type(mach_task_self(),reply,&type) || type!=MACH_PORT_TYPE_SEND_ONCE)return ESTALE;
        pthread_mutex_lock(&auditLock);
        leaseCalls++;
        struct stat live={0};
        int rc=ESTALE;
        if(leaseCalls<=2 && auditFrozen && !memcmp(&childAudit,&messageAudit,sizeof(messageAudit)) &&
            !memcmp(&candidate,&childAudit,sizeof(candidate)) && candidate.val[5]==(uint32_t)child &&
            expected->provider_pid==resource.provider_pid && expected->generation==resource.generation &&
            expected->ca==server && expected->display_id==resource.display_id &&
            expected->framebuffer_fd==fd && expected->framebuffer_address==mapping &&
            expected->framebuffer_bytes==4096 && expected->row_bytes==128 && expected->width==32 &&
            expected->height==32 && expected->scale==1 && !fstat(fd,&live) &&
            live.st_dev==original.st_dev && live.st_ino==original.st_ino && live.st_size==4096 && nowNS()<deadline) {
            copyCalls++;rc=copy(&resource); /* Existing C copy only: no Apple calls under lock. */
        }
        pthread_mutex_unlock(&auditLock);return rc;
    };
    /* New API's preflight refusals must leave the real destination and lease
     * untouched. Unsupported arrays are refused before any second record read. */
    if([output renderCurrentSceneSnapshot:&record count:1 enabled:NO expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ENOTSUP)refuseExit("current-default-off",0);
    error=nil;
    if([output renderCurrentSceneSnapshot:&record count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=EBUSY)refuseExit("current-before-first",0);
    error=nil;
    const CVSceneLayerRecord wrongLevel={.context_id=record.context_id,.render_id=record.render_id,.level=1};
    const CVSceneLayerRecord unsupported[2]={record,record};
    if([output renderFirstHostedSceneFrame:&record count:1 enabled:NO expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=ENOTSUP)refuseExit("default-off",0);
    error=nil;
    if([output renderFirstHostedSceneFrame:unsupported count:2 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=ENOTSUP)refuseExit("multi-layer",0);
    error=nil;
    if([output renderFirstHostedSceneFrame:&wrongLevel count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=ENOTSUP)refuseExit("level",0);
    for(unsigned i=0;i<4096;i++)if(mapping[i])refuseExit("preflight-destination",0);
    if(leaseCalls || copyCalls)refuseExit("preflight-lease",0);
    error=nil;uint64_t entry=nowNS();
    NSDictionary *result=[output renderFirstHostedSceneFrame:&record count:1 enabled:YES expected:&resource
        child:messageAudit withLease:lease deadlineNS:deadline error:&error];
    uint64_t returned=nowNS();
    if(!result){fprintf(stderr,"provider: first hosted frame refused: %s\n",error.description.UTF8String);refuseExit("first-hosted-frame",(int)error.code);}
    /* The oracle remains in this independent controlled fixture. Production
     * module never receives/pastes expected pixels or colors. */
    unsigned char expectedRGBA[4096];
    for(unsigned i=0;i<1024;i++) {
        unsigned char *v=expectedRGBA+i*4;BOOL leftHalf=(i%32)<16;
        v[0]=leftHalf?255:0;v[1]=leftHalf?0:255;v[2]=0;v[3]=255;
    }
    NSString *bgra=@"d8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39";
    NSString *rgba=@"531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9";
    BOOL full=!memcmp(mapping,expectedRGBA,4096);
    if(!full || ![result[@"actual_bgra_sha256"] isEqual:bgra] || ![result[@"owned_rgba_sha256"] isEqual:rgba] ||
        ![result[@"scene_layer"] isEqual:@{@"context":@(record.context_id),@"render":@(record.render_id),@"level":@0,@"ordinal":@0}] ||
        ![result[@"first_hosted_frame_copied"] isEqual:@YES] || ![result[@"bytes"] isEqual:@4096] ||
        ![result[@"changed_from_prior_copy"] isEqual:@NO] || ![result[@"host_context"] unsignedIntValue] ||
        [result[@"host_context"] unsignedIntValue]==record.context_id || leaseCalls!=1 || copyCalls!=1)refuseExit("oracle-or-identity",0);
    NSData *before=[NSData dataWithBytes:mapping length:4096];error=nil;
    if([output renderFirstHostedSceneFrame:&record count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=EBUSY || leaseCalls!=1 || copyCalls!=1 ||
        memcmp(mapping,before.bytes,4096))refuseExit("one-shot",0);
    NSMutableDictionary *log=[result mutableCopy];
    [log addEntriesFromDictionary:@{@"role":@"provider",@"stage":@"first_hosted_copy",@"pass":@0,
        @"ready_context_id":@(record.context_id),@"ready_root_render_id":@(record.render_id),
        @"audit_words":words(&messageAudit),@"module_sha256":@CVGCA_MODULE_SHA256,@"fixture_sha256":@CVGCA_FIXTURE_SHA256,
        @"ready_accepted_ns":@(readyAccepted),@"call_entry_ns":@(entry),@"call_return_ns":@(returned),@"full_frame_match":@(full),
        @"destination_rgba_sha256":sha(mapping,4096),@"lease_revalidated":@YES,
        @"preflight_refusals_passed":@YES,@"second_attempt_refused":@YES}];
    if(row(log))refuseExit("row",0);
    /* The actual controlled zero-layer snapshot transitions the lane once,
     * but must not render, consult the copy lease or touch the destination. */
    error=nil;
    if([output renderCurrentSceneSnapshot:NULL count:0 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ENODATA ||
        ![error.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] ||
        ![error.userInfo[@"current_scene_snapshot_lane_retired"] isEqual:@NO] || leaseCalls!=1 || copyCalls!=1 || memcmp(mapping,before.bytes,4096))refuseExit("empty-scene",0);
    error=nil;
    if([output renderNextHostedSceneFrame:&record count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=EBUSY)refuseExit("legacy-next-retired",0);
    if(row(@{@"role":@"provider",@"stage":@"current_empty",@"error":@(ENODATA),@"no_copy":@YES,
        @"legacy_next_refused":@YES,@"lease_calls":@(leaseCalls),@"copy_calls":@(copyCalls),
        @"destination_rgba_sha256":sha(mapping,4096)}))refuseExit("row",0);
    if(sendCommand(reply,PRODUCE_FRAME1))refuseExit("command-context-B",0);
    struct fixture_ready later;
    e=receiveControl(READY_ID,sizeof(later),&later,&reply,&messageAudit,deadline);
    if(e)refuseExit("ready-context-B",e);
    if(later.zero || !later.context_id || !later.root_render_id || later.context_id==record.context_id ||
        later.root_render_id==record.render_id || memcmp(&messageAudit,&childAudit,sizeof(messageAudit)))refuseExit("new-ready-identity",0);
    readyAccepted=nowNS();
    const CVSceneLayerRecord currentRecord={.context_id=later.context_id,.render_id=later.root_render_id,.level=0};
    const CVSceneLayerRecord multiple[2]={currentRecord,currentRecord};error=nil;
    if([output renderCurrentSceneSnapshot:multiple count:2 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ENOTSUP ||
        ![error.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] || leaseCalls!=1 || copyCalls!=1 || memcmp(mapping,before.bytes,4096))refuseExit("two-layers-no-drop",0);
    CVSceneLayerRecord nonzeroLevel=currentRecord;nonzeroLevel.level=1;error=nil;
    if([output renderCurrentSceneSnapshot:&nonzeroLevel count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ENOTSUP ||
        ![error.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] || leaseCalls!=1 || copyCalls!=1 || memcmp(mapping,before.bytes,4096))refuseExit("level-shape",0);
    if(row(@{@"role":@"provider",@"stage":@"current_unsupported",@"error":@(ENOTSUP),@"no_copy":@YES,
        @"two_records_no_drop":@YES,@"nonzero_level_refused":@YES,@"lease_calls":@(leaseCalls),@"copy_calls":@(copyCalls),
        @"destination_rgba_sha256":sha(mapping,4096)}))refuseExit("row",0);
    error=nil;entry=nowNS();
    NSDictionary *snapshot=[output renderCurrentSceneSnapshot:&currentRecord count:1 enabled:YES expected:&resource
        child:messageAudit withLease:lease deadlineNS:sampleDeadline(deadline) error:&error];
    returned=nowNS();
    if(!snapshot){fprintf(stderr,"provider: current snapshot refused: %s\n",error.description.UTF8String);refuseExit("current-snapshot",(int)error.code);}
    for(unsigned i=0;i<1024;i++) {
        unsigned char *v=expectedRGBA+i*4;BOOL leftHalf=(i%32)<16;
        v[0]=0;v[1]=leftHalf?0:255;v[2]=leftHalf?255:0;v[3]=255;
    }
    full=!memcmp(mapping,expectedRGBA,4096);
    if(!full || ![snapshot[@"actual_bgra_sha256"] isEqual:rgba] || ![snapshot[@"owned_rgba_sha256"] isEqual:bgra] ||
        ![snapshot[@"scene_layer"] isEqual:@{@"context":@(later.context_id),@"render":@(later.root_render_id),@"level":@0,@"ordinal":@0}] ||
        ![snapshot[@"host_context"] isEqual:result[@"host_context"]] || [snapshot[@"host_context"] unsignedIntValue]==later.context_id ||
        ![snapshot[@"generation"] isEqual:result[@"generation"]] || ![snapshot[@"display"] isEqual:display] ||
        ![snapshot[@"current_scene_snapshot_copied"] isEqual:@YES] || ![snapshot[@"host_root_replaced"] isEqual:@YES] ||
        ![snapshot[@"bytes"] isEqual:@4096] || ![snapshot[@"changed_from_prior_copy"] isEqual:@YES] ||
        leaseCalls!=2 || copyCalls!=2)refuseExit("current-oracle-or-identity",0);
    before=[NSData dataWithBytes:mapping length:4096];error=nil;
    if([output renderCurrentSceneSnapshot:&currentRecord count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=EAGAIN ||
        ![error.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] || leaseCalls!=2 || copyCalls!=2 || memcmp(mapping,before.bytes,4096))refuseExit("current-unchanged",0);
    /* One precise terminal fault per NEW fixture run, selected by native owner.
     * Audit test changes word 7, keeping PID equal; no manufactured credentials
     * are used for admission or copying. Correct scope cannot revive the lane. */
    struct cv_provider_resource badResource=resource;audit_token_t badChild=messageAudit;
    if(!strcmp(retirement,"child"))badChild.val[7]^=1;
    else if(!strcmp(retirement,"generation"))badResource.generation++;
    else badResource.framebuffer_address=mapping+4;
    error=nil;
    if([output renderCurrentSceneSnapshot:&currentRecord count:1 enabled:YES expected:&badResource child:badChild
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ESTALE ||
        ![error.userInfo[@"current_scene_snapshot_retryable"] isEqual:@NO] ||
        ![error.userInfo[@"current_scene_snapshot_lane_retired"] isEqual:@YES])refuseExit("stale-scope",0);
    error=nil;
    if([output renderCurrentSceneSnapshot:&currentRecord count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:sampleDeadline(deadline) error:&error] || error.code!=ESTALE || leaseCalls!=2 || copyCalls!=2 ||
        memcmp(mapping,before.bytes,4096))refuseExit("current-retired",0);
    error=nil;
    if([output renderFirstHostedSceneFrame:&record count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=EBUSY)refuseExit("first-remains-terminal",0);
    error=nil;
    if([output renderNextHostedSceneFrame:&currentRecord count:1 enabled:YES expected:&resource child:messageAudit
        withLease:lease deadlineNS:deadline error:&error] || error.code!=EBUSY)refuseExit("legacy-next-still-retired",0);
    log=[snapshot mutableCopy];
    [log addEntriesFromDictionary:@{@"role":@"provider",@"stage":@"current_snapshot_copy",@"pass":@1,
        @"ready_context_id":@(later.context_id),@"ready_root_render_id":@(later.root_render_id),
        @"audit_words":words(&messageAudit),@"module_sha256":@CVGCA_MODULE_SHA256,@"fixture_sha256":@CVGCA_FIXTURE_SHA256,
        @"ready_accepted_ns":@(readyAccepted),@"call_entry_ns":@(entry),@"call_return_ns":@(returned),
        @"full_frame_match":@(full),@"destination_rgba_sha256":sha(mapping,4096),@"lease_revalidated":@YES,
        @"unchanged_no_copy":@YES,@"retirement_case":@(retirement),@"retirement_error":@(ESTALE),
        @"retired_correct_scope_refused":@YES,@"first_api_remains_terminal":@YES,@"legacy_next_refused":@YES,
        @"lease_calls":@(leaseCalls),@"copy_calls":@(copyCalls)}];
    if(row(log))refuseExit("row",0);
    if(sendCommand(reply,RELEASE))refuseExit("release",0);
    int status=linux_display_wait_image(child,0);child=0;
    error=nil;BOOL attachRefused=![output attachSceneLayers:@{} error:&error] && error.code==ENOTSUP;
    if(msync(mapping,4096,MS_SYNC))return 74;
    BOOL passed=status==0 && !registryRefusals && attachRefused;
    if(row(@{@"role":@"provider",@"stage":@"final",@"producer_exit":@(status),@"registry_requests":@(registryRequests),
        @"registry_audit_refusals":@(registryRefusals),@"production_attach_enotsup":@(attachRefused),
        @"current_scene_snapshot_fixture_passed":@(passed),@"retirement_case":@(retirement),@"presentation_passed":@NO,@"Demoapp_success":@NO}))return 74;
    return passed?0:65;
}
int main(int argc,char **argv) {
    /* Checked before any QuartzCore use in this image. */
    if(getenv("CA_FORCE_LOCAL_SERVER"))return 66;
    /* libxpc's initializer folds a null bootstrap into its flags and rewrites an
     * existing XPC_FLAGS with them; a child parses that first. Record both. */
    const char *flags=getenv("XPC_FLAGS"),*null=getenv("XPC_NULL_BOOTSTRAP"),*off=getenv("XPC_SERVICES_UNAVAILABLE");
    fprintf(stderr,"%s: environment XPC_FLAGS=%s XPC_NULL_BOOTSTRAP=%s XPC_SERVICES_UNAVAILABLE=%s bootstrap_port=%u\n",
        argc>1?argv[1]:"?",flags?flags:"(absent)",null?null:"(absent)",off?off:"(absent)",bootstrap_port);
    if(argc==3 && !strcmp(argv[1],"--producer") && argv[2][0]=='/') {
        alarm(27);
        @autoreleasepool {return producer(argv[2]);}
    }
    if(argc!=8 || strcmp(argv[1],"--provider") || argv[0][0]!='/')return 64;
    if(strcmp(argv[7],"child") && strcmp(argv[7],"generation") && strcmp(argv[7],"resource"))return 64;
    for(int i=2;i<7;i++)if(argv[i][0]!='/')return 64;
    /* mldr opens a host path; argv[0] is relative to the exact vchroot prefix. */
    char self[4096];
    if(snprintf(self,sizeof(self),"%s%s",argv[6],argv[0])>=(int)sizeof(self))return 64;
    alarm(28);
    @autoreleasepool {return provider(argv[2],argv[3],argv[4],argv[5],argv[6],self,argv[7]);}
}
