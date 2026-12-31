#import "listener.h"
#import "initialization.h"
#include "../arm-display/secondary_open_auth.h"
#include "../arm-display/screen_geometry.h"   /* SEC-2618 F3: fl_log_due */
#include "../arm-display/kept_scene.h"
#include <errno.h>
#include <objc/message.h>   /* #2606: FBSOrientationUpdate init */
#include <stdatomic.h>
#include <stdio.h>
#include <signal.h>   /* lab 2 C154: kill(pid, 0) */
#include <stdlib.h>   /* lab 3 v134: strtol */
#include <string.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <CommonCrypto/CommonDigest.h>
#import <objc/runtime.h>
#import <objc/message.h>   /* lab 2 C18 */
#include "../arm-genuine-ca/dh_image.h"   /* lab 2 t176: dh_code_same (pinned code bytes with a cached image) */
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */
#if CV_HID_TOLERANT
#include <stdio.h>
/* lab 3 0177c: bounded stderr log of tolerant HID decisions (the JSON evidence rows are capped per component). */
static unsigned cv_tolerant_log_count;
#define CV_TOL_LOG(...) do { if (__atomic_fetch_add(&cv_tolerant_log_count, 1, __ATOMIC_RELAXED) < 256) { \
    fprintf(stderr, "frostline-hid-tolerant " __VA_ARGS__); fputc('\n', stderr); } } while (0)
#endif

_Static_assert(sizeof(audit_token_t) == 32, "pinned eight-word kernel audit identity");
_Static_assert(sizeof(mach_msg_audit_trailer_t) == 52, "measured format-0 audit trailer");
_Static_assert(offsetof(mach_msg_audit_trailer_t, msgh_audit) == 20, "pinned audit-token offset");

/* Pinned BoardServices 2ab610ba... supports process-local dynamic domains
 * only when MachName is absent and Start is ManualSession (enum 3):
 * +validateDynamicConfiguration +0x36800..0x36828.
 * The anonymous listener path +0x412c8 creates xpc_connection_create(NULL),
 * sets real BS type 2, and seals a real endpoint. It does not check in a
 * launchd Mach service or manufacture a service-owner identity.
 * All calls here are ordinary ObjC methods; no objc_direct offset is called.
 */
@interface NSObject (ArmUISListenerPinnedAPI)
+ (id)registerDynamicDomainsFromPlist:(NSDictionary *)plist;
+ (id)activateManualDomain:(NSString *)domain;
+ (id)configurationWithDomain:(NSString *)domain service:(NSString *)service;
+ (id)listenerWithConfiguration:(id)configuration handler:(void (^)(id connection))handler;
- (id)endpoint;
- (void)encodeWithXPCDictionary:(xpc_object_t)dictionary;
- (id)targetDescription;                          /* BSServiceConnectionEndpoint (lab 3 v75, L3-0387) */
- (id)initWithXPCDictionary:(xpc_object_t)dictionary;
- (void)activate;
- (void)invalidate;
@end

int arm_uis_capture_bootstrap_audit(const void *received, size_t length,
                                   uint32_t routine, const char *name,
                                   pid_t child, audit_token_t *token_out) {
    if (!received || !token_out || child <= 0 || routine != 804 || !name ||
        strcmp(name, "com.apple.frontboard.systemappservices") ||
        length < sizeof(mach_msg_header_t)) return EINVAL;
    mach_msg_header_t header;
    memcpy(&header, received, sizeof(header));
    size_t trailer_offset = ((size_t)header.msgh_size + 3) & ~(size_t)3;
    if (header.msgh_size < sizeof(header) || trailer_offset > length ||
        length - trailer_offset < sizeof(mach_msg_audit_trailer_t) ||
        (header.msgh_bits & MACH_MSGH_BITS_COMPLEX) || header.msgh_voucher_port ||
        MACH_MSGH_BITS_REMOTE(header.msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE ||
        (uint32_t)header.msgh_id != (0x40000000U | 804U)) return EPROTO;
    mach_msg_audit_trailer_t trailer;
    memcpy(&trailer, (const unsigned char *)received + trailer_offset, sizeof(trailer));
    if (trailer.msgh_trailer_type != MACH_MSG_TRAILER_FORMAT_0 ||
        trailer.msgh_trailer_size < sizeof(trailer) ||
        trailer.msgh_trailer_size > length - trailer_offset ||
        trailer.msgh_audit.val[5] != (uint32_t)child ||
        trailer.msgh_audit.val[7] == 0) return EACCES;
    *token_out = trailer.msgh_audit;
    return 0;
}


#if CV_HID_TOLERANT
/* lab 3 0177: backboardd serves every BKS client connection. A connection this
 * provider cannot admit (a second one, an unleased peer, or one arriving after
 * the owned Manager/Observer retired) is configured with the genuine interface
 * and an inert target and activated, never invalidated: BKS treats invalidation
 * of its HID connection as fatal and calls exit(). The inert target applies no
 * rules, delivers no events and answers empty values. */
@interface NSObject (ArmHIDInertPinnedAPI)
+ (id)interfaceWithIdentifier:(NSString *)identifier;
+ (id)protocolForProtocol:(Protocol *)protocol;
+ (id)queueWithName:(NSString *)name;
- (void)setServer:(id)protocol;
- (void)setClient:(id)protocol;
- (void)setClientMessagingExpectation:(NSInteger)value;
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
- (void)setInterruptionHandler:(void (^)(id connection))block;
@end
@interface ArmHIDInertTarget : NSObject
@end
@implementation ArmHIDInertTarget
- (oneway void)submitRuleChanges:(id)transaction {(void)transaction;}
- (NSString *)deliveryGraphDescription {return @"";}
- (NSString *)deliveryChainsDescription {return @"";}
- (NSString *)connectionDescriptionForDeferringRuleIdentity:(id)identity {(void)identity;return @"";}
- (NSString *)resolutionDescriptionForEventDescriptor:(id)event senderDescriptor:(id)sender {(void)event;(void)sender;return @"";}
- (NSString *)resolutionDescriptionForKeyCommand:(id)command senderDescriptor:(id)sender {(void)command;(void)sender;return @"";}
- (NSSet *)setObservesDeferringResolutions:(NSNumber *)observes {(void)observes;return [NSSet set];}
- (void)setObservesDeferringChainIdentities:(NSArray *)identities {(void)identities;}
@end
#endif
/* BSServiceConnectionEndpoint's public read-only accessor, guarded by respondsToSelector. */
@protocol ArmBSEndpointService
- (id)service;
@end

/* lab 2 C18: FrontBoard's open-application service (FBSOpenApplicationServiceServerInterface, service com.apple.frontboard.open
 * on the com.apple.frontboard.systemappservices endpoint). lsd opens a URL by asking FrontBoard to open the handling application
 * with the URL as payload (FBSOpenApplicationOptionKeyPayloadURL "__PayloadURL"). MEASURED fo1: lsd looked up
 * com.apple.frontboard.systemappservices, the provider answered 124 (only the app child is that endpoint's client), and
 * UIApplication's open completion was NO. Here hosted daemons get this separate domain's endpoint; a request for the hosted
 * application's own bundle (its receipt bundle id, the only application of the launch) with a payload URL becomes the genuine
 * open-URL scene action. Any other request completes with an error (no other application exists to open). */
@interface NSObject (ArmOpenApplicationPinnedAPI)   /* lab 2 C18: BoardServices selectors (as initialization.m uses them) */
+ (id)interface;
+ (id)interfaceWithIdentifier:(NSString *)identifier;
+ (id)protocolForProtocol:(Protocol *)protocol;
+ (id)queueWithName:(NSString *)name;
- (void)setServer:(id)protocol;
- (void)setClientMessagingExpectation:(NSInteger)value;
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
@end
@protocol ArmOpenApplicationOptions
- (NSDictionary *)dictionary;
@end
extern int linux_display_job_start_tag(const char *tag) __attribute__((weak));   /* lab 2 C59b (launcher.c) */
extern long linux_display_job_open_view_service(const char *bundle_id,int wait_ms) __attribute__((weak));   /* review of #1137 (launcher.c): typed, kind-checked */
extern long linux_display_job_pid(int idx) __attribute__((weak));   /* lab 2 C59c (launcher.c) */
extern int linux_display_job_set_launch_options(const char *tag,const char *args,size_t args_len,int argc,const char *env) __attribute__((weak));   /* lab 2 C153 */
/* lab 2 C153: the open request's launch arguments and environment handed to the job's next spawn. testmanagerd puts
 * XCUIApplication.launchArguments/launchEnvironment in the request's debug options (FBSOpenApplicationOptionKeyDebuggingOptions
 * "__DebugOptions", keys "__Arguments" / "__Environment"; MEASURED t56: option keys __ActivateSuspended, __DebugOptions,
 * __LaunchIntent, __UnlockDevice); the same keys at the top level are accepted too. Returns the launcher's status, or 0 when the
 * route is off (LINUX_DISPLAY_UITEST_LAUNCH_OPTIONS=0) or the job is not a top-level application. Values are never logged. */
static int arm_open_set_launch_options(NSString *tag,NSDictionary *dict,NSUInteger *argcOut,NSArray **envKeysOut,NSArray **debugKeysOut) {
    const char *off=getenv("LINUX_DISPLAY_UITEST_LAUNCH_OPTIONS");
    if(!linux_display_job_set_launch_options || (off && !strcmp(off,"0")) || [tag hasPrefix:@"vs_"])return 0;
    id dbg=dict[@"__DebugOptions"];
    if(dbg && ![dbg isKindOfClass:[NSDictionary class]]){   /* an options object: its dictionary form, else its arguments/environment */
        if([dbg respondsToSelector:@selector(dictionary)])dbg=((id (*)(id,SEL))objc_msgSend)(dbg,@selector(dictionary));
        else { NSMutableDictionary *m=[NSMutableDictionary dictionary];
            if([dbg respondsToSelector:NSSelectorFromString(@"arguments")])m[@"__Arguments"]=((id (*)(id,SEL))objc_msgSend)(dbg,NSSelectorFromString(@"arguments"));
            if([dbg respondsToSelector:NSSelectorFromString(@"environment")])m[@"__Environment"]=((id (*)(id,SEL))objc_msgSend)(dbg,NSSelectorFromString(@"environment"));
            dbg=m; } }
    NSDictionary *src=[dbg isKindOfClass:[NSDictionary class]]?dbg:@{};
    id a=src[@"__Arguments"]?:dict[@"__Arguments"], e=src[@"__Environment"]?:dict[@"__Environment"];
    if(debugKeysOut)*debugKeysOut=[[[src allKeys] valueForKey:@"description"] sortedArrayUsingSelector:@selector(compare:)];
    NSMutableData *args=[NSMutableData data]; int argc=0; NSMutableString *env=[NSMutableString string]; NSMutableArray *keys=[NSMutableArray array];
    if([a isKindOfClass:[NSArray class]]) for(id x in (NSArray *)a){
        if(![x isKindOfClass:[NSString class]])return -3;
        const char *u=[(NSString *)x UTF8String]; if(!u)return -3; [args appendBytes:u length:strlen(u)+1]; argc++; }
    if([e isKindOfClass:[NSDictionary class]]) for(id k in [[(NSDictionary *)e allKeys] sortedArrayUsingSelector:@selector(compare:)]){
        id v=((NSDictionary *)e)[k];
        if(![k isKindOfClass:[NSString class]] || ![v isKindOfClass:[NSString class]] || ![k length] ||
           [k rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"=\n"]].location!=NSNotFound ||
           [v rangeOfString:@"\n"].location!=NSNotFound)return -3;
        [env appendFormat:@"%@=%@\n",k,v]; [keys addObject:k]; }
    if(argcOut)*argcOut=(NSUInteger)argc; if(envKeysOut)*envKeysOut=keys;
    int r=linux_display_job_set_launch_options(tag.UTF8String,argc?(const char *)args.bytes:NULL,argc?args.length:0,argc,env.length?env.UTF8String:NULL);
    return r==-1?0:r;
}
/* The process handle that an open request is answered with. FrontBoardServices asks it in the caller whether it is valid, and tells a launch
 * whose handle is not as "The process did launch, but has since exited or crashed." A handle has the process's task name only when the program
 * has begun, and a job has its number before that: on a busy machine the answer was given in between, and a UI test gave its app up while it was
 * starting (MEASURED once in 153 starts, and 5 times in 5 with the program held back by 0.3 s or more). So the answer waits for the name: at most
 * WAIT_MS, and no longer than the process lives. Not for isValid: here that says yes to the number alone, and the caller still said no
 * (MEASURED, 7 times in 7; with the name 9 starts in 9 are right). */
@interface NSObject (ArmOpenProcessHandle)
- (id)taskNameRight;
- (BOOL)isUsable;
@end
static id arm_open_handle(pid_t pid) {
    Class ph=NSClassFromString(@"BSProcessHandle");
    return pid>0&&ph&&[ph respondsToSelector:@selector(processHandleForPID:)]?((id (*)(id,SEL,pid_t))objc_msgSend)(ph,@selector(processHandleForPID:),pid):nil;
}
static int arm_open_handle_valid(id handle) {
    if(![handle respondsToSelector:@selector(taskNameRight)])return 1;
    id name=[handle taskNameRight];
    return name&&(![name respondsToSelector:@selector(isUsable)]||[name isUsable]);
}
enum { ARM_OPEN_STEP_MS = 10 };
static id arm_open_process_handle(pid_t pid, int wait_ms) {
    for(int waited=0;;waited+=ARM_OPEN_STEP_MS){
        id handle=arm_open_handle(pid);int valid=handle&&arm_open_handle_valid(handle);
        if(!handle||valid||waited>=wait_ms||kill(pid,0)){
            if(waited)fprintf(stderr,"frostline-open-application program-late pid=%ld waited_ms=%d valid=%d\n",(long)pid,waited,valid);
            return handle; }
        usleep(ARM_OPEN_STEP_MS*1000);
    }
}
/* The protocol of FrontBoard's open-application service, nil when this iOS has none. On 23F77 FrontBoardServices is in this process
 * before the listener starts; on 24B8117 nothing has loaded it by then and its protocols are unknown to the runtime: the service was not
 * set up (errno 78), lsd's request was answered 124, and UIKit declined every URL of the app's own (MEASURED). So it is loaded where
 * its protocol is missing, by its own name, as the image that the authenticated closure brings in a moment later. */
static Protocol *arm_open_application_protocol(void) {
    Protocol *known=NSProtocolFromString(@"FBSOpenApplicationServiceServerInterface");
    if(!known && dlopen("/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices",RTLD_NOW|RTLD_LOCAL))
        known=NSProtocolFromString(@"FBSOpenApplicationServiceServerInterface");
    return known;
}
@interface ArmOpenApplicationTarget : NSObject
@property (nonatomic, copy) NSString *bundleIdentifier;
@property (nonatomic, copy) int (^deliver)(NSURL *url);
@property (nonatomic, copy) int (^deliverToJob)(long pid, NSURL *url);
@property (nonatomic, copy) void (^record)(NSDictionary *row);
@property (nonatomic) pid_t childPid;
@property (nonatomic) BOOL viewServicesOnly;
/* review of #1137: a view-services-only target (the XCTest target's restricted open) holds no standing authority. `authorize`
 * asks the host again, at each request, whether the target that was granted this connection is still the committed foreground
 * instance holding the audit token it was granted under; the first refusal revokes the target and invalidates the connection. */
@property (nonatomic, copy) int (^authorize)(void);
@property (nonatomic) BOOL revoked;
@property (nonatomic, weak) id connection;
@end
@implementation ArmOpenApplicationTarget
/* The server protocol's wire method (FBSOpenApplicationServiceServerInterface, 23F77 type
 * Vv56@0:8@"NSString"16@"FBSOpenApplicationOptions"24@"BSProcessHandle"32@"NSString"40@?48). MEASURED fo4: implementing only
 * the client-side clientHandle: selector left the request undispatched ("InvalidResponse" in lsd). */
- (oneway void)openApplication:(NSString *)bundleID withOptions:(id)options originator:(id)originator requestID:(NSString *)requestID
                    completion:(void (^)(id, NSError *))completion {
    (void)requestID;
    [self openApplication:bundleID withOptions:options clientHandle:originator completion:completion];
}
/* review of #1137: the restricted open. A view-services-only target may only start a hosted VIEW SERVICE: the bundle id is resolved
 * once by the launcher to its registered job record and the record's kind decides (not a label prefix here and another lookup
 * there). The answer is typed: a live process, or an error; never "accepted" for a start that did not happen. */
- (void)openRestrictedViewService:(NSString *)bundleID completion:(void (^)(id, NSError *))completion {
    long vpid=([bundleID isKindOfClass:[NSString class]] && bundleID.length && getenv("LINUX_DISPLAY_VIEW_SERVICES") && linux_display_job_open_view_service)
        ?linux_display_job_open_view_service(bundleID.UTF8String,5000):-1;
    if(self.record)self.record(@{@"event":@"open-application-view-service",@"bundle":[bundleID isKindOfClass:[NSString class]]?bundleID:@"",
        @"restricted":@YES,@"started":@(vpid>0),@"status":@(vpid>0?0:vpid)});
    if(vpid<=0){
        fprintf(stderr,"frostline-open-application view-service-refused bundle=%s status=%ld\n",[bundleID isKindOfClass:[NSString class]]?bundleID.UTF8String:"?",vpid);
        if(completion)completion(nil,[NSError errorWithDomain:@"FBSOpenApplicationServiceErrorDomain" code:(vpid==-3||vpid==-4)?1:4
            userInfo:@{NSLocalizedDescriptionKey:vpid==-3?@"the view service did not start":@"no such view service in this launch"}]);
        return; }
    id vproc=arm_open_process_handle((pid_t)vpid,5000);
    if(self.record)self.record(@{@"event":@"open-application-view-service-handle",@"pid":@(vpid),@"handle":@(vproc!=nil)});
    if(completion)completion(vproc,nil);
}
- (void)openApplication:(NSString *)bundleID withOptions:(id)options clientHandle:(id)handle
             completion:(void (^)(id, NSError *))completion {
    (void)handle;
    if(self.viewServicesOnly){
        /* every request, not just the connection, is authorized against the host's committed foreground lease; the first refusal
         * revokes this target for good and invalidates its connection */
        int auth=self.revoked?EPERM:(self.authorize?self.authorize():ENOTSUP);
        if(auth){
            self.revoked=YES;
            if(self.record)self.record(@{@"event":@"open-application-revoked",@"errno":@(auth)});
            fprintf(stderr,"frostline-open-application refused bundle=%s reason=authority-gone errno=%d\n",[bundleID isKindOfClass:[NSString class]]?bundleID.UTF8String:"?",auth);
            if(completion)completion(nil,[NSError errorWithDomain:@"FBSOpenApplicationServiceErrorDomain" code:4
                userInfo:@{NSLocalizedDescriptionKey:@"this process may no longer open view services"}]);
            id c=self.connection;if(c&&[c respondsToSelector:@selector(invalidate)])[c invalidate];
            return; }
        [self openRestrictedViewService:bundleID completion:completion];
        return; }
    NSDictionary *dict=[options respondsToSelector:@selector(dictionary)]?[(id<ArmOpenApplicationOptions>)options dictionary]:nil;
    id payload=[dict isKindOfClass:[NSDictionary class]]?dict[@"__PayloadURL"]:nil;
    NSURL *url=[payload isKindOfClass:[NSURL class]]?payload:([payload isKindOfClass:[NSString class]]?[NSURL URLWithString:payload]:nil);
    /* lab 3 v194: a warm-pool standby generation starts this listener before the claimed app is bound (no identity yet); the
     * launch's app is then read when a request first needs it */
    if(!self.viewServicesOnly && !self.bundleIdentifier.length){
        const char *late=getenv("LINUX_DISPLAY_APP_BUNDLE_ID"); if(!late)late=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
        if(late&&*late)self.bundleIdentifier=[NSString stringWithUTF8String:late]; }
    BOOL own=!self.viewServicesOnly && self.bundleIdentifier.length && [bundleID isKindOfClass:[NSString class]] && [bundleID isEqualToString:self.bundleIdentifier];
    /* lab 2 C59b: a hosted view service (run.py --view-services: LINUX_DISPLAY_JOB_LABELS tag=UIKitApplication:<bundle id>) is
     * started through its demand job; the host then connects to its SBMachServices */
    if(!own && [bundleID isKindOfClass:[NSString class]] && getenv("LINUX_DISPLAY_VIEW_SERVICES")){
        const char *labels=getenv("LINUX_DISPLAY_JOB_LABELS"); NSString *want=[@"UIKitApplication:" stringByAppendingString:bundleID]; NSString *tag=nil;
        for(NSString *pair in [[NSString stringWithUTF8String:labels?labels:""] componentsSeparatedByString:@","]){
            NSRange r=[pair rangeOfString:@"="]; if(r.location!=NSNotFound && [[pair substringFromIndex:r.location+1] isEqualToString:want]){tag=[pair substringToIndex:r.location];break;} }
        if(tag && !fl_open_target_tag_allowed(tag.UTF8String,self.viewServicesOnly?1:0))tag=nil;
        NSUInteger optArgc=0; NSArray *optEnvKeys=nil, *optDebugKeys=nil;
        int optStatus=(tag && !self.viewServicesOnly)?arm_open_set_launch_options(tag,[dict isKindOfClass:[NSDictionary class]]?dict:nil,&optArgc,&optEnvKeys,&optDebugKeys):0;   /* lab 2 C153 */
        if(optStatus<0){   /* the request's options could not be carried: refuse it rather than launch without them */
            fprintf(stderr,"frostline-open-application launch-options-refused bundle=%s status=%d\n",bundleID.UTF8String,optStatus);
            if(completion)completion(nil,[NSError errorWithDomain:@"FBSOpenApplicationServiceErrorDomain" code:1
                userInfo:@{NSLocalizedDescriptionKey:@"launch options over the hosted job's bounds"}]);
            return; }
        { static int optLines; if(tag && ![tag hasPrefix:@"vs_"] && optLines++<16)   /* lab 2 C153: names and counts only */
            fprintf(stderr,"frostline-open-application launch-options bundle=%s tag=%s option_keys=%s debug_keys=%s arguments=%lu environment_keys=%s status=%d\n",
                bundleID.UTF8String,tag.UTF8String,[[[[dict allKeys] valueForKey:@"description"] sortedArrayUsingSelector:@selector(compare:)] componentsJoinedByString:@","].UTF8String ?: "",
                [optDebugKeys componentsJoinedByString:@","].UTF8String ?: "",
                (unsigned long)optArgc,[optEnvKeys componentsJoinedByString:@","].UTF8String ?: "",optStatus); }
        int idx=(tag && linux_display_job_start_tag)?linux_display_job_start_tag(tag.UTF8String):-1;
        /* lab 2 C153: the option keys, argument count and environment key names only (C59's description logged values) */
        if(self.record)self.record(@{@"event":@"open-application-view-service",@"bundle":bundleID,@"tag":tag?:[NSNull null],@"started":@(idx>=0),
            @"option_keys":[[[dict allKeys] valueForKey:@"description"] sortedArrayUsingSelector:@selector(compare:)] ?: @[],
            @"launch_arguments":@(optArgc),@"launch_environment_keys":optEnvKeys ?: @[]});
        if(idx>=0){   /* lab 2 C59c: complete with the started process's handle, as FrontBoard does (the host waits on it) */
            /* lab 2 C154: a live pid only. After a terminate or exit the job's slot keeps the reaped pid until the next spawn
             * replaces it; answering with that pid made XCTest report the relaunch as "did launch, but has since exited". */
            long vpid=0; for(int k=0;k<100 && linux_display_job_pid && ((vpid=linux_display_job_pid(idx))<=0||vpid>=0x7F000000||kill((pid_t)vpid,0));k++)usleep(50000);   /* 0x7F000000+: a placeholder owner id */
            if (url && ![tag hasPrefix:@"vs_"]) {
                int error = vpid > 0 && vpid < 0x7F000000 && kill((pid_t)vpid, 0) == 0 && self.deliverToJob
                    ? self.deliverToJob(vpid, url) : EAGAIN;
                if (self.record) self.record(@{@"event": @"open-application-job-url", @"errno": @(error),
                    @"pid": @(vpid), @"scheme": url.scheme ?: [NSNull null]});
                if (error) {
                    if (completion) completion(nil, [NSError errorWithDomain:@"FBSOpenApplicationServiceErrorDomain"
                        code:1 userInfo:@{NSLocalizedDescriptionKey: @"open-URL delivery to the hosted job's scene failed"}]);
                    return;
                }
            }
            id vproc=arm_open_process_handle((pid_t)vpid,5000);
            if(self.record)self.record(@{@"event":@"open-application-view-service-handle",@"pid":@(vpid),@"handle":@(vproc!=nil)});
            if(completion)completion(vproc,nil); return; }
    }
    int e=own?(url?(self.deliver?self.deliver(url):ENOSYS):0):ESRCH;
    id process=nil;
    if(!e){ Class ph=NSClassFromString(@"BSProcessHandle");
        if(ph && self.childPid>0 && [ph respondsToSelector:@selector(processHandleForPID:)])
            process=((id (*)(id,SEL,pid_t))objc_msgSend)(ph,@selector(processHandleForPID:),self.childPid); }
    if(self.record)self.record(@{@"event":@"open-application-request",@"own_bundle":@(own),@"payload_url":@(url!=nil),
        @"scheme":url.scheme ?: [NSNull null],@"errno":@(e),@"process_handle":@(process!=nil)});
    /* lab 2 C106: a bundle this launch does not host (a UI test's target app: one app per device today) is refused at once;
     * the request's bundle and option keys are logged so the second-app piece has its input */
    if(!own) fprintf(stderr,"frostline-open-application refused bundle=%s option_keys=%s\n",
        [bundleID isKindOfClass:[NSString class]]?bundleID.UTF8String:"?",
        [[[dict allKeys] componentsJoinedByString:@","] UTF8String] ?: "");
    if(completion)completion(process,e?[NSError errorWithDomain:@"FBSOpenApplicationServiceErrorDomain" code:(own?1:4)
        userInfo:@{NSLocalizedDescriptionKey:own?@"open-URL delivery to the hosted scene failed":@"no such application in this launch"}]:nil);
}
@end

/* #2606: FrontBoard's orientation observer service (com.apple.frontboard.orientation-observer) for the hosted daemons this
 * listener's open-application endpoint serves. testmanagerd reads the active interface orientation from it
 * (XCTDOrientationManager -> FBSOrientationObserver, READ from the disassembly of the pinned runtime) and XCTest turns the display-space AX
 * frames into interface space with that orientation (XCUIApplication.interfaceOrientation, the window frame of a landscape app,
 * a landscape element's activation point). Unserved, every hosted XCTest read portrait: once the AX hosted conversions turn a
 * rotated scene's frames onto the display (ax_systemwide.m, #2606) a landscape window read portrait-sized. Server protocol
 * FBSOrientationServiceServerInterface, all three methods (BoardServices traps on a target that lacks one: MEASURED lab 4, the
 * first build had two and DisplayHost died with SIGTRAP when testmanagerd connected): requestActiveOrientation (an
 * FBSOrientationUpdate), requestActiveOrientationCompletion: and registerOrientationInterest:completion: (update, error; nil
 * update = orientation 0), then pushes to the client's activeOrientationDidUpdate:. The
 * orientation is the FrontBoard host's live scene orientation (host_scene.m cv_live_scene_orientation, the same weak object the
 * touch injector reads), else the launch orientation. Off: FROSTLINE_ORIENTATION_OBSERVER=0 (the service is refused as before).
 *
 * A later runtime renamed every method (READ from the protocol metadata of builds 24B8117 and 24C64, the same in both): the server
 * interface is activeInterfaceOrientationStateUpdate, activeInterfaceOrientationStateUpdateWithCompletion:,
 * registerInterestWithCompletion: and unregisterInterest; the client hears activeInterfaceOrientationStateDidChange:. Its update
 * carries a state, and a state names the display. The target answers both sets. BoardServices calls only the methods of the
 * interface the runtime's own FBSOrientationServiceSpecification names, so on the default runtime the second set is never called. */
@interface NSObject (ArmOrientationObserverPinnedAPI)   /* #2606: BoardServices connection and FBS client selectors */
- (id)remoteTarget;
- (void)activeOrientationDidUpdate:(id)update;
- (void)activeInterfaceOrientationStateDidChange:(id)update;
- (id)displayConfiguration;
+ (id)defaultContext;
+ (id)currentContext;
- (void)setInterruptionHandler:(void (^)(id connection))block;
@end
__attribute__((weak)) _Atomic long cv_live_scene_orientation = 0;
static long arm_uis_interface_orientation(void) {
    long live = atomic_load(&cv_live_scene_orientation);
    if (live >= 1 && live <= 4) return live;
    const char *e = getenv("FROSTLINE_SCENE_INTERFACE_ORIENTATION");
    return (e && e[0] >= '1' && e[0] <= '4' && !e[1]) ? e[0] - '0' : 1;
}
static int arm_uis_orientation_observer_on(void) {
    const char *v = getenv("FROSTLINE_ORIENTATION_OBSERVER");
    return !(v && !strcmp(v, "0"));
}
static NSMutableArray *armOrientationConnections;   /* @synchronized on the class below */
static NSUInteger armOrientationReserved;   /* slots taken by connections being set up; same lock */
/* the clients are the device's hosted daemons (testmanagerd keeps one); more than this many live ones are refused */
#define ARM_ORIENTATION_OBSERVER_MAX 8
/* SEC-2618 F3: the per-request lines are bounded (fl_log_due: the first 64, then powers of ten); the refusal and connection
 * records only at 1, 10, 100, ... (fl_record_due), so a connect loop cannot use up record:'s 32 events */
static _Atomic unsigned long long armOrientationLogN, armOrientationRefusedN, armOrientationConnectionN;
static int arm_uis_orientation_log_due(void) { return fl_log_due(atomic_fetch_add(&armOrientationLogN, 1) + 1); }
static unsigned long long armOrientationSequence;
static unsigned long long arm_uis_orientation_sequence(void) {
    @synchronized([NSObject class]) { return ++armOrientationSequence; }
}
static id arm_uis_orientation_update(long orientation) {
    Class updates = NSClassFromString(@"FBSOrientationUpdate");
    unsigned long long seq = arm_uis_orientation_sequence();
    id u = [updates alloc];
    SEL init = NSSelectorFromString(@"initWithOrientation:sequenceNumber:duration:rotationDirection:");
    if (!u || ![u respondsToSelector:init]) return nil;
    return ((id (*)(id, SEL, long long, unsigned long long, double, long long))objc_msgSend)(u, init, orientation, seq, 0.0, 0);
}
/* the class's own method with exactly this type string, or NULL: a changed ABI is never called */
static IMP arm_uis_typed_method(Class cls, SEL selector, const char *types) {
    Method m = cls ? class_getInstanceMethod(cls, selector) : NULL;
    const char *actual = m ? method_getTypeEncoding(m) : NULL;
    return actual && !strcmp(actual, types) ? method_getImplementation(m) : NULL;
}
/* the main display's identity, from the same producer as the app's initialization context (initialization.m) */
static id arm_uis_main_display_identity(void) {
    Class contexts = NSClassFromString(@"UISDisplayContext");
    id context = [contexts respondsToSelector:@selector(defaultContext)] ? [contexts defaultContext] : nil;
    id configuration = [context respondsToSelector:@selector(displayConfiguration)] ? [context displayConfiguration] : nil;
    SEL identity = NSSelectorFromString(@"identity");   /* the SDK declares another -identity: a typed call, not the bare name */
    return [configuration respondsToSelector:identity] ? ((id (*)(id, SEL))objc_msgSend)(configuration, identity) : nil;
}
/* the renamed form's update; nil when this runtime has no such classes, their ABI differs or no display is known (the state
 * asserts on a missing identity) */
static id arm_uis_orientation_state_update(long orientation) {
    Class states = NSClassFromString(@"FBSActiveInterfaceOrientationState"), updates = NSClassFromString(@"FBSActiveInterfaceOrientationStateUpdate");
    SEL initState = NSSelectorFromString(@"_initWithDisplayIdentity:interfaceOrientation:");
    SEL initUpdate = NSSelectorFromString(@"_initWithState:animationDuration:rotationDirection:sequenceNumber:");
    if (!arm_uis_typed_method(states, initState, "@32@0:8@16q24") || !arm_uis_typed_method(updates, initUpdate, "@48@0:8@16d24q32Q40")) return nil;
    id identity = arm_uis_main_display_identity();
    if (!identity) return nil;
    id state = ((id (*)(id, SEL, id, long long))objc_msgSend)([states alloc], initState, identity, orientation);
    if (!state) return nil;
    return ((id (*)(id, SEL, id, double, long long, unsigned long long))objc_msgSend)([updates alloc], initUpdate, state, 0.0, 0,
                                                                                     arm_uis_orientation_sequence());
}
static const char armOrientationInterestKey;   /* on a connection: it registered interest in the renamed form */
static void arm_uis_set_orientation_interest(BOOL interested) {
    Class connections = NSClassFromString(@"BSServiceConnection");
    id connection = [connections respondsToSelector:@selector(currentContext)] ? [connections currentContext] : nil;
    if (connection) objc_setAssociatedObject(connection, &armOrientationInterestKey, interested ? @YES : nil, OBJC_ASSOCIATION_RETAIN);
}
@interface ArmOrientationObserverTarget : NSObject
@end
@implementation ArmOrientationObserverTarget
- (id)activeInterfaceOrientationStateUpdate {
    long o = arm_uis_interface_orientation();
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer state-sync orientation=%ld\n", o);
    return arm_uis_orientation_state_update(o);
}
- (void)activeInterfaceOrientationStateUpdateWithCompletion:(void (^)(id, NSError *))completion {
    long o = arm_uis_interface_orientation();
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer state orientation=%ld\n", o);
    if (completion) completion(arm_uis_orientation_state_update(o), nil);
}
- (void)registerInterestWithCompletion:(void (^)(id, NSError *))completion {
    long o = arm_uis_interface_orientation();
    arm_uis_set_orientation_interest(YES);
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer interest=on orientation=%ld\n", o);
    if (completion) completion(arm_uis_orientation_state_update(o), nil);
}
- (void)unregisterInterest {
    arm_uis_set_orientation_interest(NO);
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer interest=off\n");
}
- (void)requestActiveOrientationCompletion:(void (^)(id, NSError *))completion {
    long o = arm_uis_interface_orientation();
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer request orientation=%ld\n", o);
    if (completion) completion(arm_uis_orientation_update(o), nil);
}
- (id)requestActiveOrientation {
    long o = arm_uis_interface_orientation();
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer request-sync orientation=%ld\n", o);
    return arm_uis_orientation_update(o);
}
- (void)registerOrientationInterest:(NSNumber *)interest completion:(void (^)(id, NSError *))completion {
    long o = arm_uis_interface_orientation();
    /* the client's value is only logged, as a number (a client string never reaches the log) */
    long long n = [interest isKindOfClass:[NSNumber class]] ? interest.longLongValue : -1;
    if (arm_uis_orientation_log_due()) fprintf(stderr, "frostline-orientation-observer interest=%lld orientation=%ld\n", n, o);
    if (completion) completion(arm_uis_orientation_update(o), nil);
}
@end
/* host_scene.m, after it turns the scene (the live orientation is stored first): every observer's client hears the new one */
__attribute__((visibility("default"))) void cv_uis_orientation_changed(long orientation);
void cv_uis_orientation_changed(long orientation) {
    NSArray *conns; @synchronized([ArmOrientationObserverTarget class]) { conns = [armOrientationConnections copy]; }
    if (!conns.count) return;
    id update = arm_uis_orientation_update(orientation);
    for (id c in conns) {
        id remote = [c respondsToSelector:@selector(remoteTarget)] ? [c remoteTarget] : nil;
        if (objc_getAssociatedObject(c, &armOrientationInterestKey)) {   /* only a renamed-form client ever sets it */
            id state = arm_uis_orientation_state_update(orientation);
            if (state && [remote respondsToSelector:@selector(activeInterfaceOrientationStateDidChange:)]) [remote activeInterfaceOrientationStateDidChange:state];
        } else if (update && [remote respondsToSelector:@selector(activeOrientationDidUpdate:)]) [remote activeOrientationDidUpdate:update];
    }
    fprintf(stderr, "frostline-orientation-observer pushed orientation=%ld clients=%lu\n", orientation, (unsigned long)conns.count);
}

@interface ArmUISOwnedListener : NSObject {
    struct arm_uis_listener_inputs _inputs;
    NSString *_boardServicesPath, *_uikitServicesPath; /* Own deferred getenv-backed paths. */
    id _registration, _listener, _sceneListener, _activation, _endpoint;
    ArmUISInitializationTarget *_target;
    id _hidOwner, _hidRegistration, _hidActivation, _hidListener, _hidEndpoint;
    mach_port_t _hidSendRight;
    BOOL _hidAccepted, _hidAccepting;
    id _hidObserverOwner, _hidObserverListener, _hidObserverEndpoint;
    mach_port_t _hidObserverSendRight;
    BOOL _hidObserverAccepted, _hidObserverAccepting;
    id _keyboardOwner, _keyboardListener, _keyboardEndpoint;
    mach_port_t _keyboardSendRight;
    id _frontboardOwner; /* Keeps callback owner alive through all in-flight handlers and close. */
    id _openRegistration, _openListener, _openActivation, _openEndpoint; /* lab 2 C18 */
    NSArray *_openRefusers;
    mach_port_t _openSendRight;
    NSMutableArray *_openConnections;
    mach_port_t _sendRight;
    unsigned _events;
#if CV_HID_TOLERANT
    NSMutableArray *_inertHIDConnections; /* lab 3 0177: kept until the peer invalidates or provider close */
#endif
    BOOL _accepted, _accepting, _sceneAccepted, _sceneAccepting, _closed;
}
- (instancetype)initWithInputs:(const struct arm_uis_listener_inputs *)inputs;
- (int)start;
- (int)loadUIKitServices;
- (mach_port_t)sendRight;
- (mach_port_t)openSendRight;   /* lab 2 C18 */
- (int)startOpenApplicationListener;
- (int)configureOpenConnection:(id)connection viewServicesOnly:(BOOL)viewServicesOnly;
- (void)acceptedOpenConnection:(id)connection;
- (int)startViewServiceListener;   /* lab 2 C64 */
- (void)acceptedViewServiceConnection:(id)connection;
- (mach_port_t)viewServiceSendRight;
- (BOOL)acceptedDaemonApplicationSupport:(id)connection;   /* lab 2 t58 C160 */
- (BOOL)acceptedOrientationObserver:(id)connection;   /* #2606 */
- (void)close;
- (int)reopen;   /* lab 4 L4-0141 */
@end

/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("uis.uikit-services-initialization-context", "/System/Library/PrivateFrameworks/UIKitServices.framework/UIKitServices", 0x13920, 0x13920, 32);
DH_CACHE_CODE("uis.bs-service-connection-listener", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x46cac, 0x46cac, 32);
extern int cv_system_sheet_accept(void *connection,long pid,int workspace) __attribute__((weak));   /* system_sheet.h: ENOTSUP = not a sheet */
@implementation ArmUISOwnedListener

/* loadPinnedFramework for a framework that this iOS build has only in its library cache: the same class, method, place and first bytes,
 * by the rows for the image's UUID */
- (int)loadCachedFramework:(const char *)path image:(const struct fl_cached_image *)image
                     class:(const char *)className selector:(SEL)selector
               classMethod:(BOOL)classMethod offset:(uintptr_t)offset {
    void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);   /* kept until exit, as below */
    if (!handle) return ENOENT;
    NSString *symbolName = [@"OBJC_CLASS_$_" stringByAppendingString:@(className)];
    Class pinnedClass = (__bridge Class)dlsym(handle, symbolName.UTF8String);
    if (!pinnedClass || objc_getClass(className) != pinnedClass) return EPROTO;
    Method method = classMethod ? class_getClassMethod(pinnedClass, selector) : class_getInstanceMethod(pinnedClass, selector);
    IMP implementation = method ? method_getImplementation(method) : NULL;
    Dl_info binding = {0}, classBinding = {0};
    if (!implementation || !dladdr((const void *)implementation, &binding) ||
        !dladdr((__bridge const void *)pinnedClass, &classBinding) || binding.dli_fbase != classBinding.dli_fbase ||
        fl_cached_image_at(binding.dli_fbase) != image ||
        !fl_cached_code_same(binding.dli_fbase, offset, (const void *)implementation)) return EPROTO;   /* the place and the bytes */
    [self record:@{@"event": @"framework-authenticated", @"requested_path": @(path), @"library_cache_build": @(image->build),
                  @"uuid": [[NSUUID alloc] initWithUUIDBytes:image->uuid].UUIDString,
                  @"class": @(className), @"selector": NSStringFromSelector(selector),
                  @"implementation_offset": @((uintptr_t)implementation - (uintptr_t)binding.dli_fbase), @"live_code32_matched": @YES}];
    return 0;
}

- (int)loadPinnedFramework:(const char *)path digest:(NSString *)expected
                    class:(const char *)className selector:(SEL)selector
               classMethod:(BOOL)classMethod offset:(uintptr_t)offset {
    if (!path || path[0] != '/' || strlen(path) > 4096) return EINVAL;
    const struct fl_cached_image *cached = fl_cached_path(path);   /* then PATH is no file: the image is known by its UUID */
    if (cached) return fl_cached_is(cached, expected.UTF8String)
        ? [self loadCachedFramework:path image:cached class:className selector:selector classMethod:classMethod offset:offset] : EACCES;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return errno;
    CC_SHA256_CTX hash;
    CC_SHA256_Init(&hash);
    unsigned char buffer[65536], digest[CC_SHA256_DIGEST_LENGTH], code[32];
    ssize_t count;
    while ((count = read(fd, buffer, sizeof(buffer))) > 0)
        CC_SHA256_Update(&hash, buffer, (CC_LONG)count);
    if (count < 0 || pread(fd, code, sizeof(code), (off_t)offset) != sizeof(code)) {
        int error = errno ?: EIO; close(fd); return error;
    }
    CC_SHA256_Final(digest, &hash);
    close(fd);
    NSMutableString *actual = [NSMutableString stringWithCapacity:64];
    for (unsigned i = 0; i < sizeof(digest); i++) [actual appendFormat:@"%02x", digest[i]];
    if (![actual isEqualToString:expected]) return EACCES;
    /* Keep ObjC framework handles until finite process exit; unloading a
     * registered class image is unsafe. This never loads a replacement. */
    void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!handle) return ENOENT;
    NSString *symbolName = [@"OBJC_CLASS_$_" stringByAppendingString:@(className)];
    Class pinnedClass = (__bridge Class)dlsym(handle, symbolName.UTF8String);
    if (!pinnedClass || objc_getClass(className) != pinnedClass) return EPROTO;
    Method method = classMethod ? class_getClassMethod(pinnedClass, selector) : class_getInstanceMethod(pinnedClass, selector);
    IMP implementation = method ? method_getImplementation(method) : NULL;
    Dl_info binding = {0}, classBinding = {0};
    if (!implementation || !dladdr((const void *)implementation, &binding) ||
        !dladdr((__bridge const void *)pinnedClass, &classBinding) ||
        !binding.dli_fname || binding.dli_fbase != classBinding.dli_fbase ||
        (uintptr_t)implementation - (uintptr_t)binding.dli_fbase != offset ||
        !dh_code_same((const void *)implementation, code, sizeof(code))) return EPROTO;   /* lab 2 t176: cache rewrites allowed */
    /* The original input and a resource-view image copy can have different
     * inodes. Authenticate the actual mapped file too, not only its input. */
    const char *mapped = binding.dli_fname;
    fd = open(mapped, O_RDONLY);
    char systemRoot[8192];
    if (fd < 0 && mapped[0] == '/' && strncmp(mapped, "/Volumes/SystemRoot/", 20)) {
        int n = snprintf(systemRoot, sizeof(systemRoot), "/Volumes/SystemRoot%s", mapped);
        if (n > 0 && (size_t)n < sizeof(systemRoot)) { fd = open(systemRoot, O_RDONLY); mapped = systemRoot; }
    }
    if (fd < 0) return errno;
    struct stat mappedStat;
    if (fstat(fd, &mappedStat)) { int error = errno; close(fd); return error; }
    CC_SHA256_Init(&hash);
    while ((count = read(fd, buffer, sizeof(buffer))) > 0)
        CC_SHA256_Update(&hash, buffer, (CC_LONG)count);
    if (count < 0) { int error = errno; close(fd); return error; }
    CC_SHA256_Final(digest, &hash); close(fd);
    actual = [NSMutableString stringWithCapacity:64];
    for (unsigned i = 0; i < sizeof(digest); i++) [actual appendFormat:@"%02x", digest[i]];
    if (![actual isEqualToString:expected]) return EACCES;
    [self record:@{@"event": @"framework-authenticated", @"requested_path": @(path),
                  @"mapped_path": @(mapped), @"sha256": expected,
                  @"device": @((uint64_t)mappedStat.st_dev), @"inode": @((uint64_t)mappedStat.st_ino),
                  @"class": @(className), @"selector": NSStringFromSelector(selector),
                  @"implementation_offset": @(offset), @"live_code32_matched": @YES}];
    return 0;
}

- (instancetype)initWithInputs:(const struct arm_uis_listener_inputs *)inputs {
    self = [super init];
    if (self) {
        _inputs = *inputs;
        /* display.c removes these environment variables before the deferred
         * UIKitServices load. Retain independent strings for the listener's
         * entire lifetime rather than borrowing getenv storage across unsetenv. */
        const char *board=inputs->board_services_path, *uikit=inputs->uikit_services_path;
        if(board && board[0]=='/' && strnlen(board,4097)<=4096)
            _boardServicesPath=[[NSString alloc] initWithUTF8String:board];
        if(uikit && uikit[0]=='/' && strnlen(uikit,4097)<=4096)
            _uikitServicesPath=[[NSString alloc] initWithUTF8String:uikit];
        _inputs.board_services_path=_boardServicesPath.UTF8String;
        _inputs.uikit_services_path=_uikitServicesPath.UTF8String;
        _frontboardOwner=(__bridge id)inputs->frontboard_owner;
        _hidOwner=(__bridge id)inputs->hid_owner;
        _hidObserverOwner=(__bridge id)inputs->hid_observer_owner;
        _keyboardOwner=(__bridge id)inputs->keyboard_owner;
    }
    return self;
}

- (void)record:(NSDictionary *)details {
    @synchronized(self) { if (_events++>=32) return; }
    NSMutableDictionary *record=[details mutableCopy];
    [record addEntriesFromDictionary:@{@"scope":@"owned-anonymous-bs-ui-initialization",
        @"ui_passed":@NO,@"actual_input":@NO,@"foreground_assertion_created":@NO,
        @"rbs_application_identity_created":@NO}];
    NSData *json=[NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:nil];
    if(json && json.length<=8192)_inputs.record_json(_inputs.owner,json.bytes,json.length);
}
- (void)acceptedConnection:(id)connection {
    BOOL reserved=NO;
    @synchronized(self) { if(!_closed && !_accepted && !_accepting){_accepting=YES;reserved=YES;} }
    if(!reserved){[connection invalidate];return;}
    audit_token_t expected={{0}};
    int status=_inputs.read_owned_child_audit(_inputs.owner,&expected);
    NSError *error=nil;ArmUISInitializationTarget *target=nil;
    __weak ArmUISOwnedListener *weakSelf=self;
    /* Context producers/configuration/activation can synchronously call back
     * into the same listener. No @synchronized spans these callouts. */
    @try {
        if(!status)target=[[ArmUISInitializationTarget alloc] initWithOwnedChildAuditToken:expected
            framebufferPixels:CGSizeMake(_inputs.framebuffer_width,_inputs.framebuffer_height)
            scale:_inputs.framebuffer_scale freshProviderNamespace:YES
            evidence:^(NSDictionary *r){[weakSelf record:r];} error:&error];
        /* The first start of an app in a test run gets nothing back from before the run (run.py, SCENE_FORGET): once, for this start. The
         * app before it has ended, and this one waits for its context before it reads what is kept. */
        if(!status && target && !unlink("/frames/forget-scene")){
            int e=forgetKeptScene(NSHomeDirectory().fileSystemRepresentation,getenv("LINUX_DISPLAY_APP_BUNDLE_ID"));
            fprintf(stderr,"frostline-scene-forget error=%d\n",e);}
        if(!status && target)[self applyDefaultSceneTokenTo:target scenePid:0];   /* lab 3 v75 (L3-0387) */
        if(!status && (!target || ![target configureAcceptedConnection:connection error:&error]))status=EPROTO;
    } @catch(NSException *exception) {status=EPROTO;[self record:@{@"event":@"uis-configuration-exception",@"name":exception.name}];}
    @synchronized(self) {
        _accepting=NO;if(!status && _closed)status=ECANCELED;
        if(!status){_target=target;_accepted=YES;}
    }
    if(status){
        NSMutableDictionary *r=[@{@"event":@"connection-refused",@"errno":@(status),
            @"reason":error.localizedDescription ?: @"independent-child-or-context-unavailable"} mutableCopy];
        id observation=error.userInfo[@"ArmUISDisplayObservation"];if(observation)r[@"display_observation"]=observation;
        [self record:r];[target invalidate];[connection invalidate];
        /* A UIKit self-initialization/context failure in this exclusive opt-in
         * poisons the bridge; never continue by admitting the provider as app. */
        if(_inputs.frontboard_close)_inputs.frontboard_close(_inputs.frontboard_owner);
        return;
    }
    [connection activate];
    [self record:@{@"event":@"owned-bs-connection-activated",@"semantic_scope":@"initialization-configuration-only"}];
}
- (void)acceptedSceneConnection:(id)connection {
    BOOL reserved=NO;
    @synchronized(self) {if(!_closed && !_sceneAccepted && !_sceneAccepting && _inputs.frontboard_configure){_sceneAccepting=YES;reserved=YES;}}
    if(!reserved){[connection invalidate];return;}
    audit_token_t child={{0}};int status=_inputs.read_owned_child_audit(_inputs.owner,&child);
    if(!status)status=_inputs.frontboard_configure(_inputs.frontboard_owner,(__bridge void *)connection,&child);
    @synchronized(self) {
        _sceneAccepting=NO;if(!status && _closed)status=ECANCELED;
        if(!status)_sceneAccepted=YES;
    }
    if(status){
        [self record:@{@"event":@"scene-connection-refused",@"errno":@(status)}];[connection invalidate];
        if(_inputs.frontboard_close)_inputs.frontboard_close(_inputs.frontboard_owner);
        return;
    }
    [connection activate];
    [self record:@{@"event":@"scene-connection-activated",@"scene_created":@NO}];
}

- (int)loadUIKitServices {
    return [self loadPinnedFramework:_inputs.uikit_services_path
        digest:@"a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e"
        class:"UISApplicationInitializationContext"
        selector:@selector(initWithMainDisplayContext:launchDisplayContext:deviceContext:persistedSceneIdentifiers:supportAppSceneRequests:)
        classMethod:NO offset:0x13920];
}

/* The same genuine anonymous BS transport and existing pinned endpoint
 * exporter as UIS, in its OWN domain. No raw transport/wire is reimplemented. */
#if CV_HID_TOLERANT
- (void)acceptInertHIDConnection:(id)connection service:(NSString *)service reason:(NSString *)reason code:(int)e {
    BOOL closed;@synchronized(self){closed=_closed;}
    if(closed){[connection invalidate];return;}
    BOOL manager=[service isEqualToString:@"BKHIDEventDeliveryManager"];
    NSString *serverName=manager?@"BKSHIDEventDeliveryManagerServerInterface":@"BKSHIDEventObserverServerInterface";
    NSString *clientName=manager?@"BKSHIDEventDeliveryManagerClientInterface":@"BKSHIDEventObserverClientInterface";
    Protocol *server=NSProtocolFromString(serverName),*client=NSProtocolFromString(clientName);
    Class interfaces=NSClassFromString(@"BSMutableServiceInterface"),protocols=NSClassFromString(@"BSObjCProtocol");
    Class queues=NSClassFromString(@"BSServiceDispatchQueue");
    BOOL ok=NO;
    @try {
        id interface=(server && client)?[interfaces interfaceWithIdentifier:service]:nil;
        id queue=interface?[queues queueWithName:manager?@"owned-hid-delivery-inert":@"owned-hid-observer-inert"]:nil;
        if(interface && queue && [connection respondsToSelector:@selector(configureConnection:)]){
            [interface setServer:[protocols protocolForProtocol:server]];
            [interface setClient:[protocols protocolForProtocol:client]];
            [interface setClientMessagingExpectation:1];
            ArmHIDInertTarget *target=[ArmHIDInertTarget new];
            __weak ArmUISOwnedListener *weakSelf=self;__weak id weakConnection=connection;
            __block BOOL configured=NO;
            [connection configureConnection:^(id c){
                [c setInterface:interface];[c setInterfaceTarget:target];[c setQueue:queue];
                void (^gone)(id)=^(id ignored){(void)ignored;ArmUISOwnedListener *owner=weakSelf;id conn=weakConnection;
                    if(owner && conn)@synchronized(owner){[owner->_inertHIDConnections removeObjectIdenticalTo:conn];}};
                [c setInterruptionHandler:gone];[c setInvalidationHandler:gone];configured=YES;
            }];
            if(configured){
                @synchronized(self){if(!_inertHIDConnections)_inertHIDConnections=[NSMutableArray array];
                    [_inertHIDConnections addObject:connection];}
                [connection activate];ok=YES;
            }
        }
    } @catch(NSException *exception){(void)exception;ok=NO;}
    CV_TOL_LOG("inert service=%s reason=%s errno=%d activated=%d", service.UTF8String, reason.UTF8String, e, ok);
    [self record:@{@"event":@"hid-inert-connection",@"service":service,@"reason":reason,@"errno":@(e),
        @"activated":@(ok),@"invalidated":@NO,@"rules_applied":@NO,@"events_delivered":@NO}];
}
#endif
- (void)acceptedHIDConnection:(id)connection {
    BOOL reserve=NO;
    @synchronized(self){if(!_closed && !_hidAccepted && !_hidAccepting){_hidAccepting=YES;reserve=YES;}}
#if CV_HID_TOLERANT
    if(!reserve){[self acceptInertHIDConnection:connection service:@"BKHIDEventDeliveryManager" reason:@"additional-connection" code:EALREADY];return;}
#endif
    if(!reserve){[connection invalidate];return;}
    audit_token_t child={{0}};int e=_inputs.read_owned_child_audit(_inputs.owner,&child);
    @try{if(!e)e=_inputs.hid_configure(_inputs.hid_owner,(__bridge void *)connection,&child);}
    @catch(NSException *ex){e=EPROTO;[self record:@{@"event":@"hid-connection-exception",@"name":ex.name}];}
    @synchronized(self){_hidAccepting=NO;if(_closed && !e)e=ECANCELED;if(!e)_hidAccepted=YES;}
#if CV_HID_TOLERANT
    if(e){@synchronized(self){_hidAccepted=NO;} /* the owned Manager stays free for the leased child */
        [self record:@{@"event":@"hid-connection-refused",@"errno":@(e),@"tolerant":@YES}];
        [self acceptInertHIDConnection:connection service:@"BKHIDEventDeliveryManager" reason:@"owned-admission-refused" code:e];return;}
#endif
    if(e){_inputs.hid_close(_inputs.hid_owner);[connection invalidate];
        [self record:@{@"event":@"hid-connection-refused",@"errno":@(e)}];return;}
#if CV_HID_TOLERANT
    CV_TOL_LOG("manager-owned-activated");
#endif
    [connection activate];
    [self record:@{@"event":@"hid-bs-connection-activated",@"semantic_scope":@"transport-only-first-operation-refusal"}];
}
/* Second genuine service listener of the same HID domain. Own reservation and
 * close; same actual child audit and provider lease guards inside its target. */
- (void)acceptedHIDObserverConnection:(id)connection {
    BOOL reserve=NO;
    @synchronized(self){if(!_closed && !_hidObserverAccepted && !_hidObserverAccepting){_hidObserverAccepting=YES;reserve=YES;}}
#if CV_HID_TOLERANT
    if(!reserve){[self acceptInertHIDConnection:connection service:@"BKHIDEventDeliveryObserver" reason:@"additional-connection" code:EALREADY];return;}
#endif
    if(!reserve){[connection invalidate];return;}
    audit_token_t child={{0}};int e=_inputs.read_owned_child_audit(_inputs.owner,&child);
    @try{if(!e)e=_inputs.hid_observer_configure(_inputs.hid_observer_owner,(__bridge void *)connection,&child);}
    @catch(NSException *ex){e=EPROTO;[self record:@{@"event":@"hid-observer-connection-exception",@"name":ex.name}];}
    @synchronized(self){_hidObserverAccepting=NO;if(_closed && !e)e=ECANCELED;if(!e)_hidObserverAccepted=YES;}
#if CV_HID_TOLERANT
    if(e){[self record:@{@"event":@"hid-observer-connection-refused",@"errno":@(e),@"tolerant":@YES}];
        [self acceptInertHIDConnection:connection service:@"BKHIDEventDeliveryObserver" reason:@"owned-admission-refused" code:e];return;}
#endif
    if(e){_inputs.hid_observer_close(_inputs.hid_observer_owner);[connection invalidate];
        [self record:@{@"event":@"hid-observer-connection-refused",@"errno":@(e)}];return;}
#if CV_HID_TOLERANT
    CV_TOL_LOG("observer-owned-activated");
#endif
    [connection activate];
    [self record:@{@"event":@"hid-observer-bs-connection-activated",@"service":@"BKHIDEventDeliveryObserver",
        @"semantic_scope":@"transport-only-first-operation-refusal"}];
}
/* Independent peer objects own subscription/lifetime; service enforces its
 * explicit bound. All configure, activate, invalidate and log calls are outside
 * the listener monitor. Exceptions here become staged close/refusals. */
- (void)acceptedKeyboardConnection:(id)connection {
    BOOL closed;@synchronized(self){closed=_closed;}
    audit_token_t child={{0}};int e=closed?ECANCELED:0;
    @try {
        if(!e)e=_inputs.read_owned_child_audit(_inputs.owner,&child);
        if(!e)e=_inputs.keyboard_configure(_inputs.keyboard_owner,(__bridge void *)connection,&child);
        @synchronized(self){if(_closed && !e)e=ECANCELED;}
        if(!e)[connection activate];
    } @catch(NSException *exception){(void)exception;e=EPROTO;}
    if(e){
        @try {[connection invalidate];}@catch(NSException *exception){(void)exception;}
        @try {[self record:@{@"event":@"keyboard-connection-refused",@"stage":@"accept-configure-activate",@"errno":@(e)}];}
        @catch(NSException *exception){(void)exception;}
        return;
    }
    @try {[self record:@{@"event":@"keyboard-bs-connection-activated",@"service":@"BKKeyboardService"}];}@catch(NSException *exception){(void)exception;}
}
- (int)keyboardStage:(NSString *)stage {
    [self record:@{@"event":@"keyboard-listener-refused",@"service":@"BKKeyboardService",@"stage":stage}];return EPROTO;
}
- (int)hidObserverStage:(NSString *)stage details:(NSDictionary *)details {
    NSMutableDictionary *r=[@{@"event":@"hid-observer-listener-stage-failed",@"stage":stage,
        @"service":@"BKHIDEventDeliveryObserver"} mutableCopy];
    if(details)[r addEntriesFromDictionary:details];
    [self record:r];return EPROTO;
}
/* The genuine endpoint's own service, read only through its public accessor. */
- (NSString *)endpointService:(id)endpoint {
    if(![endpoint respondsToSelector:@selector(service)])return nil;
    id value=[(id<ArmBSEndpointService>)endpoint service];
    return [value isKindOfClass:[NSString class]]?value:nil;
}
- (int)startHIDListener {
    if(!_inputs.hid_configure)return 0;
    Class domains=NSClassFromString(@"BSServicesConfiguration");
    Class configurations=NSClassFromString(@"BSServiceConnectionListenerConfiguration");
    Class listeners=NSClassFromString(@"BSServiceConnectionListener");
    NSString *domain=@"org.ios-linux-lab.owned-hid-delivery-refusal";
    NSString *service=@"BKHIDEventDeliveryManager";
    NSString *observerService=@"BKHIDEventDeliveryObserver";
    BOOL observer=_inputs.hid_observer_configure!=NULL;
    NSMutableDictionary *services=[@{service:@{}} mutableCopy];
    if(observer)services[observerService]=@{};
    if(_inputs.keyboard_configure)services[@"BKKeyboardService"]=@{};
    _hidRegistration=[domains registerDynamicDomainsFromPlist:@{domain:@{
        @"Start":@"ManualSession",@"Multiplexing":@"Default",@"Services":services}}];
    if(!_hidRegistration)return EPROTO;
    id config=[configurations configurationWithDomain:domain service:service];if(!config)return EPROTO;
    __weak ArmUISOwnedListener *weakSelf=self;
    _hidListener=[listeners listenerWithConfiguration:config handler:^(id connection){
        ArmUISOwnedListener *owner=weakSelf;if(owner)[owner acceptedHIDConnection:connection];else [connection invalidate];
    }];
    if(!_hidListener)return EPROTO;[_hidListener activate];
    if(observer){
        id observerConfig=[configurations configurationWithDomain:domain service:observerService];
        if(!observerConfig)return [self hidObserverStage:@"listener-configuration" details:nil];
        _hidObserverListener=[listeners listenerWithConfiguration:observerConfig handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf;if(owner)[owner acceptedHIDObserverConnection:connection];else [connection invalidate];
        }];
        if(!_hidObserverListener)return [self hidObserverStage:@"listener-create" details:nil];
        [_hidObserverListener activate];
    }
    if(_inputs.keyboard_configure){
        id keyboardConfig=[configurations configurationWithDomain:domain service:@"BKKeyboardService"];
        if(!keyboardConfig)return [self keyboardStage:@"configuration"];
        _keyboardListener=[listeners listenerWithConfiguration:keyboardConfig handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf;
            if(owner)[owner acceptedKeyboardConnection:connection];else [connection invalidate];
        }];
        if(!_keyboardListener)return [self keyboardStage:@"listener-create"];
        [_keyboardListener activate];
    }
    _hidActivation=[domains activateManualDomain:domain];if(!_hidActivation)return EPROTO;
    _hidEndpoint=[_hidListener endpoint];if(!_hidEndpoint)return EPROTO;
    xpc_object_t dictionary=xpc_dictionary_create(NULL,NULL,0);if(!dictionary)return ENOMEM;
    [_hidEndpoint encodeWithXPCDictionary:dictionary];
    xpc_object_t endpoint=xpc_dictionary_get_value(dictionary,"e");
    if(!endpoint || xpc_get_type(endpoint)!=XPC_TYPE_ENDPOINT)return EPROTO;
    _hidSendRight=_inputs.copy_listener_port((xpc_endpoint_t)endpoint);
    mach_port_type_t type=0;
    if(!MACH_PORT_VALID(_hidSendRight) || mach_port_type(mach_task_self(),_hidSendRight,&type) ||
       !(type&MACH_PORT_TYPE_SEND))return EPROTO;
    NSMutableDictionary *ready=[@{@"event":@"hid-anonymous-bs-listener-ready",@"domain":domain,@"service":service,
        @"services":services.allKeys,@"mach_name":@"com.apple.backboard.hid-services.xpc",@"port":@(_hidSendRight),
        @"start":@"ManualSession",@"mach_name_absent_from_dynamic_configuration":@YES} mutableCopy];
    if(observer){
        /* One app Mach name carries ONE root endpoint; BS carries the service.
         * The Observer endpoint must be the genuine framework's own object whose
         * exported "e" names, in this task, the same port as the Manager's. A
         * send right to one port has one name per task, so name equality is
         * port identity. Distinct roots are surfaced, never routed around. */
        _hidObserverEndpoint=[_hidObserverListener endpoint];
        if(!_hidObserverEndpoint || ![_hidObserverEndpoint respondsToSelector:@selector(encodeWithXPCDictionary:)])
            return [self hidObserverStage:@"listener-endpoint" details:nil];
        NSString *managerEndpointService=[self endpointService:_hidEndpoint];
        NSString *observerEndpointService=[self endpointService:_hidObserverEndpoint];
        NSDictionary *carried=@{@"manager_endpoint_service":managerEndpointService?:[NSNull null],
            @"observer_endpoint_service":observerEndpointService?:[NSNull null]};
        if((managerEndpointService && ![managerEndpointService isEqualToString:service]) ||
           (observerEndpointService && ![observerEndpointService isEqualToString:observerService]))
            return [self hidObserverStage:@"endpoint-service-mismatch" details:carried];
        xpc_object_t observerDictionary=xpc_dictionary_create(NULL,NULL,0);if(!observerDictionary)return ENOMEM;
        [_hidObserverEndpoint encodeWithXPCDictionary:observerDictionary];
        xpc_object_t observerEndpoint=xpc_dictionary_get_value(observerDictionary,"e");
        if(!observerEndpoint || xpc_get_type(observerEndpoint)!=XPC_TYPE_ENDPOINT)
            return [self hidObserverStage:@"endpoint-encode" details:carried];
        _hidObserverSendRight=_inputs.copy_listener_port((xpc_endpoint_t)observerEndpoint);
        mach_port_type_t observerType=0;
        if(!MACH_PORT_VALID(_hidObserverSendRight) || mach_port_type(mach_task_self(),_hidObserverSendRight,&observerType) ||
           !(observerType&MACH_PORT_TYPE_SEND))
            return [self hidObserverStage:@"endpoint-port-copy" details:carried];
        if(_hidObserverSendRight!=_hidSendRight){
            NSMutableDictionary *d=[carried mutableCopy];
            [d addEntriesFromDictionary:@{@"manager_port":@(_hidSendRight),@"observer_port":@(_hidObserverSendRight)}];
            return [self hidObserverStage:@"endpoint-distinct-root" details:d];
        }
        [ready addEntriesFromDictionary:carried];
        ready[@"observer_root_port_same_task_name"]=@YES;
    }
    if(_inputs.keyboard_configure){
        _keyboardEndpoint=[_keyboardListener endpoint];
        if(![_keyboardEndpoint isKindOfClass:NSClassFromString(@"BSServiceConnectionEndpoint")] ||
           ![_keyboardEndpoint respondsToSelector:@selector(encodeWithXPCDictionary:)])
            return [self keyboardStage:@"endpoint"];
        NSString *description=[self endpointService:_keyboardEndpoint];
        NSString *managerDescription=[self endpointService:_hidEndpoint];
        /* Unlike the older optional Observer check, this candidate requires
         * genuine endpoint self-description, including the Manager root. */
        if(![description isEqualToString:@"BKKeyboardService"] ||
           ![managerDescription isEqualToString:service])return [self keyboardStage:@"endpoint-service"];
        xpc_object_t d=xpc_dictionary_create(NULL,NULL,0);if(!d)return ENOMEM;
        [_keyboardEndpoint encodeWithXPCDictionary:d];
        xpc_object_t e=xpc_dictionary_get_value(d,"e");
        if(!e || xpc_get_type(e)!=XPC_TYPE_ENDPOINT)return [self keyboardStage:@"endpoint-encode"];
        _keyboardSendRight=_inputs.copy_listener_port((xpc_endpoint_t)e);
        mach_port_type_t keyboardType=0;
        if(!MACH_PORT_VALID(_keyboardSendRight) ||
           mach_port_type(mach_task_self(),_keyboardSendRight,&keyboardType) ||
           !(keyboardType&MACH_PORT_TYPE_SEND))return [self keyboardStage:@"endpoint-port"];
        if(_keyboardSendRight!=_hidSendRight)return [self keyboardStage:@"endpoint-distinct-root"];
        ready[@"keyboard_endpoint_service"]=description;
        ready[@"keyboard_port"]=@(_keyboardSendRight);
        ready[@"keyboard_root_port_same_task_name"]=@YES;
    }
    [self record:ready];return 0;
}
- (int)start {
    int status = [self loadPinnedFramework:_inputs.board_services_path
        digest:@"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260"
        class:"BSServiceConnectionListener" selector:@selector(listenerWithConfiguration:handler:)
        classMethod:YES offset:0x46cac];
    if (status) return status;
    /* Host-scene mode defers even UIKitServices until the SAME domain's
     * endpoint is published by display.c. No UIKit-dependent load may race
     * its own bootstrap/UIS producer. UIS-only mode keeps its old order. */
    if(!_inputs.frontboard_configure){status=[self loadUIKitServices];if(status)return status;}
    Class configurationClass = NSClassFromString(@"BSServicesConfiguration");
    Class listenerClass = NSClassFromString(@"BSServiceConnectionListener");
    Class listenerConfigurationClass = NSClassFromString(@"BSServiceConnectionListenerConfiguration");
    if (!configurationClass || !listenerClass || !listenerConfigurationClass) return ENOSYS;
    NSString *domain = @"org.ios-linux-lab.owned-ui-initialization";
    NSString *service = @"com.apple.uis.applicationSupportService";
    NSMutableDictionary *services=[@{service:@{}} mutableCopy];
    if(_inputs.frontboard_configure)services[@"com.apple.frontboard.workspace-service"]=@{};
    BOOL appOpen=getenv("LINUX_DISPLAY_VIEW_SERVICES")&&arm_open_application_protocol();   /* lab 2 C59b */
    if(appOpen)services[@"com.apple.frontboard.open"]=@{};
    NSDictionary *plist = @{domain: @{@"Start": @"ManualSession", @"Multiplexing": @"Default",
                                      @"Services": services}};
    _registration = [configurationClass registerDynamicDomainsFromPlist:plist];
    if (!_registration) return EPROTO;
    id configuration = [listenerConfigurationClass configurationWithDomain:domain service:service];
    if (!configuration) return EPROTO;
    __weak ArmUISOwnedListener *weakSelf = self;
    /* The internal callback receives (listener, connection), but the public
     * factory's +0x46ed4 wrapper moves incoming x2 to x1 and tail-calls our
     * block with ONE connection argument. x2 then holds its invoke pointer. */
    _listener = [listenerClass listenerWithConfiguration:configuration handler:^(id connection) {
        ArmUISOwnedListener *owner = weakSelf;
        if (owner) [owner acceptedConnection:connection];
        else [connection invalidate];
    }];
    if (!_listener) return EPROTO;
    /* Register the actual service listener before activating the domain:
     * BSServiceDomain._activate enforces its service registrations. Retain
     * both genuine tokens so neither registration nor session ends early. */
    [_listener activate];
    if(_inputs.frontboard_configure){
        id config=[listenerConfigurationClass configurationWithDomain:domain service:@"com.apple.frontboard.workspace-service"];
        if(!config)return EPROTO;
        _sceneListener=[listenerClass listenerWithConfiguration:config handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf;
            if(owner)[owner acceptedSceneConnection:connection];else [connection invalidate];
        }];
        if(!_sceneListener)return EPROTO;[_sceneListener activate];
    }
    if(appOpen){   /* lab 2 C59b: the app's own open requests (FBSSystemService openApplication: a view service for its host) */
        static id appOpenListener;
        id oc=[listenerConfigurationClass configurationWithDomain:domain service:@"com.apple.frontboard.open"];
        if(oc){ appOpenListener=[listenerClass listenerWithConfiguration:oc handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf; if(owner)[owner acceptedOpenConnection:connection];else [connection invalidate]; }];
            [appOpenListener activate]; [self record:@{@"event":@"app-open-application-listener-ready",@"domain":domain}]; }
    }
    _activation = [configurationClass activateManualDomain:domain];
    if (!_activation) return EPROTO;
    _endpoint = [_listener endpoint];
    if (!_endpoint || ![_endpoint respondsToSelector:@selector(encodeWithXPCDictionary:)]) return EPROTO;
    xpc_object_t dictionary = xpc_dictionary_create(NULL, NULL, 0);
    if (!dictionary) return ENOMEM;
    [_endpoint encodeWithXPCDictionary:dictionary];
    /* The library's own encoder +0x5bf48..0x5bf60 exports its real endpoint
     * under literal CFString "e" (+0x8ae00), not a port we invent or inspect
     * in an Apple object ivar. Root's already-pinned export copies its right. */
    xpc_object_t endpoint = xpc_dictionary_get_value(dictionary, "e");
    if (!endpoint || xpc_get_type(endpoint) != XPC_TYPE_ENDPOINT) return EPROTO;
    _sendRight = _inputs.copy_listener_port((xpc_endpoint_t)endpoint);
    if (!MACH_PORT_VALID(_sendRight)) return EPROTO;
    mach_port_type_t type = 0;
    kern_return_t kr = mach_port_type(mach_task_self(), _sendRight, &type);
    if (kr != KERN_SUCCESS || !(type & MACH_PORT_TYPE_SEND)) return EPROTO;
    [self record:@{@"event": @"anonymous-bs-listener-ready", @"domain": domain,
                  @"service": service, @"send_right": @(_sendRight),
                  @"mach_name_absent": @YES, @"start": @"ManualSession",
                  @"registration_and_session_retained": @YES,
                  @"launchd_check_in_implemented": @NO}];
    if(appOpen){ int ve=[self startViewServiceListener];   /* lab 2 C64 (viewsvc): optional, never fatal */
        if(ve)fprintf(stderr,"frostline-viewsvc-uis listener-unavailable errno=%d\n",ve); }
    if(_inputs.frontboard_open_url){ int oe=[self startOpenApplicationListener];   /* lab 2 C18: optional, never fatal */
        if(oe)[self record:@{@"event":@"open-application-listener-unavailable",@"errno":@(oe)}]; }
    return [self startHIDListener];
}
- (int)startOpenApplicationListener {
    Class domains=NSClassFromString(@"BSServicesConfiguration"),listeners=NSClassFromString(@"BSServiceConnectionListener");
    Class configurations=NSClassFromString(@"BSServiceConnectionListenerConfiguration");
    if(!domains||!listeners||!configurations||!arm_open_application_protocol())return ENOSYS;
    NSString *domain=@"org.ios-linux-lab.open-application",*service=@"com.apple.frontboard.open";
    /* The other services a daemon's FrontBoardServices/UIKit asks this endpoint for are registered too and refused at once
     * (their connections invalidated): an unregistered service is never answered, so a daemon's UIKit blocked forever in
     * -[_UIApplicationConfigurationLoader _loadInitializationContext] (MEASURED fh1: sharingd, +[UIScreen initialize] from
     * +[UIAirDropActivity _thumbnailSize], and the app's share sheet waited on sharingd). The app's own endpoint serves them. */
    NSArray *refused=@[@"com.apple.uis.applicationSupportService",@"com.apple.frontboard.workspace-service",
        @"com.apple.frontboard.orientation-observer"];   /* #2606: served below unless FROSTLINE_ORIENTATION_OBSERVER=0 */
    /* the last, on a phone with a daemon that asks for a sheet of iOS's own (tccd, iOS 27): SpringBoard's service for it (system_sheet.h) */
    NSString *alerts=@"com.apple.springboard.remote-alert-service"; const char *askers=getenv("LINUX_DISPLAY_SHEET_ASKERS");
    if(askers&&*askers&&cv_system_sheet_accept)refused=[refused arrayByAddingObject:alerts];
    NSMutableDictionary *svc=[@{service:@{}} mutableCopy]; for(NSString *r in refused)svc[r]=@{};
    _openRegistration=[domains registerDynamicDomainsFromPlist:@{domain:@{@"Start":@"ManualSession",@"Multiplexing":@"Default",
        @"Services":svc}}];
    if(!_openRegistration)return EPROTO;
    id config=[configurations configurationWithDomain:domain service:service];if(!config)return EPROTO;
    __weak ArmUISOwnedListener *weakSelf=self;
    _openListener=[listeners listenerWithConfiguration:config handler:^(id connection){
        ArmUISOwnedListener *owner=weakSelf;
        if(owner)[owner acceptedOpenConnection:connection];else [connection invalidate];
    }];
    if(!_openListener)return EPROTO;
    [_openListener activate];
    NSMutableArray *refusers=[NSMutableArray array];
    for(NSString *r in refused){
        id rc=[configurations configurationWithDomain:domain service:r];if(!rc)return EPROTO;
        id rl=[listeners listenerWithConfiguration:rc handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf;
            /* lab 2 t58 C160: on the UI-test route the hosted UIKit daemon this endpoint is handed to (testmanagerd) gets its
             * own genuine initialization context, as a view service does (C64), instead of an invalidated connection. */
            if(owner&&[r isEqualToString:@"com.apple.uis.applicationSupportService"]&&[owner acceptedDaemonApplicationSupport:connection])return;
            if(owner&&[r isEqualToString:@"com.apple.frontboard.orientation-observer"]&&[owner acceptedOrientationObserver:connection])return;
            if(owner&&[r isEqualToString:alerts]){
                id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
                if([process respondsToSelector:@selector(pid)]&&
                   !cv_system_sheet_accept((__bridge void *)connection,(long)((int (*)(id,SEL))objc_msgSend)(process,@selector(pid)),0)){ [connection activate]; return; }
            }
            [connection invalidate];
            if(owner)[owner record:@{@"event":@"open-domain-service-refused",@"service":r}];
        }];
        if(!rl)return EPROTO;
        [rl activate];[refusers addObject:rl];
    }
    _openRefusers=refusers;
    _openActivation=[domains activateManualDomain:domain];if(!_openActivation)return EPROTO;
    _openEndpoint=[_openListener endpoint];
    if(!_openEndpoint||![_openEndpoint respondsToSelector:@selector(encodeWithXPCDictionary:)])return EPROTO;
    xpc_object_t dictionary=xpc_dictionary_create(NULL,NULL,0);if(!dictionary)return ENOMEM;
    [_openEndpoint encodeWithXPCDictionary:dictionary];
    xpc_object_t endpoint=xpc_dictionary_get_value(dictionary,"e");
    if(!endpoint||xpc_get_type(endpoint)!=XPC_TYPE_ENDPOINT)return EPROTO;
    mach_port_t port=_inputs.copy_listener_port((xpc_endpoint_t)endpoint);
    mach_port_type_t type=0;
    if(!MACH_PORT_VALID(port)||mach_port_type(mach_task_self(),port,&type)||!(type&MACH_PORT_TYPE_SEND))return EPROTO;
    @synchronized(self){_openSendRight=port;_openConnections=[NSMutableArray array];}
    [self record:@{@"event":@"open-application-listener-ready",@"domain":domain,@"service":service,@"send_right":@(port),
        @"clients":@"hosted daemons (provider-reserved owners)"}];
    return 0;
}
- (int)configureOpenConnection:(id)connection viewServicesOnly:(BOOL)viewServicesOnly {
    Class interfaceClass=NSClassFromString(@"BSMutableServiceInterface"),protocolClass=NSClassFromString(@"BSObjCProtocol");
    Class queueClass=NSClassFromString(@"BSServiceDispatchQueue");
    Protocol *protocol=arm_open_application_protocol();
    if(!interfaceClass||!protocolClass||!queueClass||!protocol)return ENOSYS;
    BOOL ok=NO;
    @synchronized(self){
        if(!_openConnections)_openConnections=[NSMutableArray array];
        ok=!_closed && _openConnections.count<8;
        if(ok)[_openConnections addObject:connection];
    }
    if(!ok)return EBUSY;
    /* The genuine service interface (FBSOpenApplicationServiceSpecification, its method and argument-class schema), copied so the
     * ManualSession domain's AfterHandshake expectation can be set (see initialization.m). A hand-built interface from the bare
     * runtime protocol was activated but never dispatched lsd's request (MEASURED fo3: lsd "InvalidResponse", target unreached). */
    id interface=nil; NSString *interfaceSource=@"genuine-specification-copy";
    Class spec=NSClassFromString(@"FBSOpenApplicationServiceSpecification");
    id genuine=[spec respondsToSelector:@selector(interface)]?[spec interface]:nil;
    if([genuine respondsToSelector:@selector(mutableCopyWithZone:)])interface=[genuine mutableCopy];
    if(![interface respondsToSelector:@selector(setClientMessagingExpectation:)]){
        interface=[interfaceClass interfaceWithIdentifier:@"com.apple.frontboard.open"];
        [interface setServer:[protocolClass protocolForProtocol:protocol]];interfaceSource=@"runtime-protocol";
    }
    [interface setClientMessagingExpectation:1];   /* ManualSession domains: AfterHandshake (see initialization.m) */
    [self record:@{@"event":@"open-application-interface",@"source":interfaceSource,
        @"interface_class":interface?NSStringFromClass([interface class]):[NSNull null],
        @"view_services_only":@(viewServicesOnly)}];
    id queue=[queueClass queueWithName:@"linux-open-application"];
    ArmOpenApplicationTarget *target=[ArmOpenApplicationTarget new];
    target.viewServicesOnly=viewServicesOnly;
    if(!viewServicesOnly){
        const char *bid=getenv("LINUX_DISPLAY_APP_BUNDLE_ID");   /* the receipt bundle id (run.py), the launch's app */
        if(!bid)bid=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
        target.bundleIdentifier=bid?[NSString stringWithUTF8String:bid]:@"";
        audit_token_t child={{0}};
        if(!_inputs.read_owned_child_audit(_inputs.owner,&child))target.childPid=(pid_t)child.val[5];
        int (*openURL)(void *,const char *)=_inputs.frontboard_open_url; void *fbOwner=_inputs.frontboard_owner;
        target.deliver=^int(NSURL *url){ return openURL?openURL(fbOwner,url.absoluteString.UTF8String):ENOSYS; };
        int (*openJobURL)(void *, long, const char *) = _inputs.frontboard_open_job_url;   /* the primary's own job URLs only */
        if (openJobURL) target.deliverToJob = ^int(long pid, NSURL *url) {
            return openJobURL(fbOwner, pid, url.absoluteString.UTF8String);
        };
    } else {
        target.bundleIdentifier=@"";
    }
    __weak ArmUISOwnedListener *weakSelf=self;
    target.record=^(NSDictionary *row){ [weakSelf record:row]; };
    [connection configureConnection:^(id configuration){
        [configuration setInterface:interface];
        [configuration setInterfaceTarget:target];
        [configuration setQueue:queue];
        [configuration setInvalidationHandler:^(id c){ ArmUISOwnedListener *o=weakSelf;
            if(o){@synchronized(o){[o->_openConnections removeObject:c];}} }];
    }];
    objc_setAssociatedObject(connection,(__bridge const void *)self,target,OBJC_ASSOCIATION_RETAIN);
    return 0;
}
- (void)acceptedOpenConnection:(id)connection {
    if([self configureOpenConnection:connection viewServicesOnly:NO]){[connection invalidate];return;}
    [connection activate];
    [self record:@{@"event":@"open-application-connection-activated"}];
}
/* lab 2 C64 (experiment, viewsvc): UIS application support for hosted view services (SafariViewService for
 * SFSafariViewController / ASWebAuthenticationSession, ...). A view service is a UIKit application: UIApplicationMain asks
 * com.apple.frontboard.systemappservices for com.apple.uis.applicationSupportService (its initialization context: display,
 * device). The app's own listener admits only the app child (its frozen audit). This separate process-local domain admits a
 * connection only when its remote process is a running view-service job (launcher.c linux_display_job_is_ui_application), and
 * gives each such process its own genuine initialization context under that process's own audit token (initialization.m, the
 * same producer as the app's). Its scene comes from the host's FrontBoard (C59 endowment), so workspace and open are refused
 * here (connections invalidated at once, never left unanswered). Bound: 8 view-service connections per launch. */
static id c64Registration, c64Listener, c64Activation, c64Endpoint; static NSArray *c64Refusers; static NSMutableArray *c64Targets;
/* lab 2 C186b (t155): the view-service domain's com.apple.frontboard.workspace-service listener, whose connections become the UI
 * test target's secondary scene; its endpoint is that scene's host endpoint. Written once on the start path before the domain
 * is activated (no connection, so no reader, exists before that); never replaced. */
static id c64WorkspaceListener;
static NSMutableArray<NSNumber *> *c64Pids;   /* lab 2 t59 C162: the pid each target serves (same index) */
static mach_port_t c64SendRight;
extern int linux_display_job_is_ui_application(long pid) __attribute__((weak));
extern const char *linux_display_job_program(long pid,const char *tag) __attribute__((weak));   /* lab 2 C184/C186 (launcher.c) */
- (int)startViewServiceListener {
    Class domains=NSClassFromString(@"BSServicesConfiguration"),listeners=NSClassFromString(@"BSServiceConnectionListener");
    Class configurations=NSClassFromString(@"BSServiceConnectionListenerConfiguration");
    if(!domains||!listeners||!configurations||!linux_display_job_is_ui_application)return ENOSYS;
    NSString *domain=@"org.ios-linux-lab.view-service-ui-initialization",*service=@"com.apple.uis.applicationSupportService";
    /* the last: SpringBoard's service for a sheet of the system above the app, for iOS's own sheets alone (arm-display/system_sheet.h) */
    NSArray *refused=@[@"com.apple.frontboard.workspace-service",@"com.apple.frontboard.open",@"com.apple.springboard.remote-alert-service"];
    NSMutableDictionary *svc=[@{service:@{}} mutableCopy]; for(NSString *r in refused)svc[r]=@{};
    c64Registration=[domains registerDynamicDomainsFromPlist:@{domain:@{@"Start":@"ManualSession",@"Multiplexing":@"Default",@"Services":svc}}];
    if(!c64Registration)return EPROTO;
    id config=[configurations configurationWithDomain:domain service:service];if(!config)return EPROTO;
    __weak ArmUISOwnedListener *weakSelf=self;
    c64Listener=[listeners listenerWithConfiguration:config handler:^(id connection){
        ArmUISOwnedListener *owner=weakSelf; if(owner)[owner acceptedViewServiceConnection:connection];else [connection invalidate]; }];
    if(!c64Listener)return EPROTO;
    [c64Listener activate];
    NSMutableArray *refusers=[NSMutableArray array];
    for(NSString *r in refused){
        id rc=[configurations configurationWithDomain:domain service:r];if(!rc)return EPROTO;
        id rl=[listeners listenerWithConfiguration:rc handler:^(id connection){
            ArmUISOwnedListener *owner=weakSelf;int result=ENOTSUP;
            BOOL workspace=[r isEqualToString:@"com.apple.frontboard.workspace-service"];
            if(owner && cv_system_sheet_accept && ![r isEqualToString:@"com.apple.frontboard.open"]){
                id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
                if([process respondsToSelector:@selector(pid)])
                    result=cv_system_sheet_accept((__bridge void *)connection,(long)((int (*)(id,SEL))objc_msgSend)(process,@selector(pid)),workspace);
            }
            if(result!=ENOTSUP){
            } else if(workspace && owner && owner->_inputs.frontboard_configure_secondary){
                id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
                id object=[process respondsToSelector:@selector(auditToken)]?((id (*)(id,SEL))objc_msgSend)(process,@selector(auditToken)):nil;
                NSMethodSignature *sig=[object methodSignatureForSelector:@selector(realToken)];
                if(sig && !strcmp(sig.methodReturnType,@encode(audit_token_t))){
                    audit_token_t token=((audit_token_t (*)(id,SEL))objc_msgSend)(object,@selector(realToken));
                    result=owner->_inputs.frontboard_configure_secondary(owner->_inputs.frontboard_owner,(__bridge void *)connection,&token);
                }
            } else if([r isEqualToString:@"com.apple.frontboard.open"] && owner && owner->_inputs.frontboard_authorize_secondary_open){
                id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
                id object=[process respondsToSelector:@selector(auditToken)]?((id (*)(id,SEL))objc_msgSend)(process,@selector(auditToken)):nil;
                NSMethodSignature *sig=[object methodSignatureForSelector:@selector(realToken)];
                if(sig && !strcmp(sig.methodReturnType,@encode(audit_token_t))){
                    audit_token_t token=((audit_token_t (*)(id,SEL))objc_msgSend)(object,@selector(realToken));
                    result=owner->_inputs.frontboard_authorize_secondary_open(owner->_inputs.frontboard_owner,&token);
                    if(!result)result=[owner configureOpenConnection:connection viewServicesOnly:YES];
                    if(!result){   /* review of #1137: the grant is re-checked at each request, under the token it was given to */
                        ArmOpenApplicationTarget *granted=objc_getAssociatedObject(connection,(__bridge const void *)owner);
                        audit_token_t given=token;__weak ArmUISOwnedListener *weakOwner=owner;
                        granted.connection=connection;
                        granted.authorize=^int{ ArmUISOwnedListener *o=weakOwner;
                            if(!o||!o->_inputs.frontboard_authorize_secondary_open)return ENOTSUP;
                            return o->_inputs.frontboard_authorize_secondary_open(o->_inputs.frontboard_owner,&given); };
                        if(!granted)result=EPROTO; }
                }
            }
            if(!result)[connection activate];else [connection invalidate];
            fprintf(stderr,"frostline-application-workspace service=%s result=%d\n",r.UTF8String,result); }];
        if(!rl)return EPROTO;
        [rl activate];[refusers addObject:rl];
        if([r isEqualToString:@"com.apple.frontboard.workspace-service"])c64WorkspaceListener=rl;   /* lab 2 C186b */
    }
    c64Refusers=refusers;
    c64Activation=[domains activateManualDomain:domain];if(!c64Activation)return EPROTO;
    c64Endpoint=[c64Listener endpoint];
    if(!c64Endpoint||![c64Endpoint respondsToSelector:@selector(encodeWithXPCDictionary:)])return EPROTO;
    xpc_object_t dictionary=xpc_dictionary_create(NULL,NULL,0);if(!dictionary)return ENOMEM;
    [c64Endpoint encodeWithXPCDictionary:dictionary];
    xpc_object_t endpoint=xpc_dictionary_get_value(dictionary,"e");
    if(!endpoint||xpc_get_type(endpoint)!=XPC_TYPE_ENDPOINT)return EPROTO;
    mach_port_t port=_inputs.copy_listener_port((xpc_endpoint_t)endpoint);
    mach_port_type_t type=0;
    if(!MACH_PORT_VALID(port)||mach_port_type(mach_task_self(),port,&type)||!(type&MACH_PORT_TYPE_SEND))return EPROTO;
    @synchronized(self){c64SendRight=port;c64Targets=[NSMutableArray array];c64Pids=[NSMutableArray array];}
    fprintf(stderr,"frostline-viewsvc-uis listener-ready domain=%s send_right=%u\n",domain.UTF8String,port);
    return 0;
}
- (void)acceptedViewServiceConnection:(id)connection {
    id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
    id tokenObject=[process respondsToSelector:@selector(auditToken)]?((id (*)(id,SEL))objc_msgSend)(process,@selector(auditToken)):nil;
    NSMethodSignature *m=[tokenObject methodSignatureForSelector:@selector(realToken)];
    if(!m||strcmp(m.methodReturnType,@encode(audit_token_t))){
        fprintf(stderr,"frostline-viewsvc-uis refused: no typed audit token\n");[connection invalidate];return; }
    audit_token_t token=((audit_token_t (*)(id,SEL))objc_msgSend)(tokenObject,@selector(realToken)); long pid=(long)token.val[5];
    BOOL admit=NO; unsigned pruned=0;
    /* lab 2 t59 C162: the bound is 8 LIVE targets. A target whose process is no longer a running UI job (exited, or a
     * relaunched job's previous pid) frees its slot. Before, slots were never freed: a UI-test run relaunches the app
     * under test for every test, and the 9th launch's UIKit was refused without end (MEASURED t59: 3,199 refusals,
     * "has not loaded accessibility"). LINUX_DISPLAY_UIS_PRUNE=0 = the old fixed count. */
    const char *prune=getenv("LINUX_DISPLAY_UIS_PRUNE");
    @synchronized(self){
        if(!(prune&&!strcmp(prune,"0")))
            for(NSInteger i=(NSInteger)c64Pids.count-1;i>=0;i--){ long p=c64Pids[(NSUInteger)i].longValue;
                if(!linux_display_job_is_ui_application(p)){[c64Targets removeObjectAtIndex:(NSUInteger)i];[c64Pids removeObjectAtIndex:(NSUInteger)i];pruned++;} }
        admit=!_closed&&c64Targets.count<8&&linux_display_job_is_ui_application(pid); }
    if(pruned)fprintf(stderr,"frostline-viewsvc-uis pruned=%u (exited jobs) live=%lu\n",pruned,(unsigned long)c64Targets.count);
    if(!admit){ fprintf(stderr,"frostline-viewsvc-uis refused pid=%ld (not a running view-service job, or bound)\n",pid);
        [connection invalidate];return; }
    NSError *error=nil; ArmUISInitializationTarget *target=nil;
    @try {
        target=[[ArmUISInitializationTarget alloc] initWithOwnedChildAuditToken:token
            framebufferPixels:CGSizeMake(_inputs.framebuffer_width,_inputs.framebuffer_height)
            scale:_inputs.framebuffer_scale freshProviderNamespace:YES
            evidence:^(NSDictionary *r){ fprintf(stderr,"frostline-viewsvc-uis pid=%ld %s\n",pid,
                [[r[@"event"] description] UTF8String]?:"?"); } error:&error];
        /* lab 2 C186 (t155): the UI test's app under test (job tag uitarget) gets the default scene token of ITS scene, the
         * secondary scene DisplayHost makes for it (provider_bridge.m: the host identifier + ".<pid>"), as the app child does
         * (lab 3 v75). Without it UIKit loaded the target's first view controller against the no-window orientation (portrait)
         * before its landscape scene came (MEASURED t155: Moonlight on up without the token lays out 402 wide, as on the test
         * route). View services get none, as before. FROSTLINE_UITARGET_SCENE_TOKEN=0 = off. */
        {   const char *off=getenv("FROSTLINE_UITARGET_SCENE_TOKEN");
            if(target && !(off&&!strcmp(off,"0")) && linux_display_job_program && linux_display_job_program(pid,"uitarget"))
                [self applyDefaultSceneTokenTo:target scenePid:pid]; }
        if(target&&![target configureAcceptedConnection:connection error:&error])target=nil;
    } @catch(NSException *e){ target=nil; fprintf(stderr,"frostline-viewsvc-uis exception %s\n",e.name.UTF8String); }
    if(!target){ fprintf(stderr,"frostline-viewsvc-uis refused pid=%ld: %s\n",pid,error.localizedDescription.UTF8String?:"?");
        [connection invalidate];return; }
    @synchronized(self){[c64Targets addObject:target];[c64Pids addObject:@(pid)];}
    [connection activate];
    fprintf(stderr,"frostline-viewsvc-uis admitted pid=%ld\n",pid);
}
/* lab 2 t58 C160: UIKit in a hosted daemon (testmanagerd: +[UIScreen initialize] for every XCTest screenshot) asks
 * com.apple.frontboard.systemappservices for com.apple.uis.applicationSupportService. On the UI-test route (C106) its lookup
 * gets this open-application endpoint, which invalidated the connection; UIKitServices then looked the name up again without
 * end inside -[_UIApplicationConfigurationLoader _loadInitializationContext]'s dispatch_once, so +[UIScreen initialize] never
 * returned. MEASURED t58: each XCTest diagnostic screenshot (attached to every element resolution) waited ~14 s for its
 * timeout, which spent the 15 s budget of a hittability wait, and the frame faults after it failed at once
 * (XCTFuture 1001): "Activation point invalid and no suggested hit points". A device's SpringBoard serves this service
 * to such daemons. The daemon gets its own context under its own audit token (initialization.m, the producer the app and
 * view services use). Only clients of this endpoint (hosted jobs, display.c) reach here; bound 16 (lab 3 v134, was 4).
 * Switch: FROSTLINE_UITEST_DAEMON_UIS=0 (run.py LINUX_DISPLAY_DAEMON_UIS). */
/* lab 3 v134: the live-client bound was 4. An app with several web views starts more WebKit processes than that (S18-CodeApp
 * (VS Code): 7 WebContent/Networking helpers plus testmanagerd); the 5th and later were refused and looked the name up again
 * every ~30 ms for the whole session (MEASURED lab 3 v134: 2,384 and 2,615 refusals for two helper pids in one run), their
 * main threads never left +[UIScreen initialize], so their AX servers never answered and every XCTest snapshot that reached
 * the web views waited ~60 s per helper: the app "hung" in Find the Target Application. Now 16 live clients (exited ones are
 * pruned as before); LINUX_DISPLAY_DAEMON_UIS_MAX=N (1..64) overrides. */
static NSUInteger fl_daemon_uis_max(void) {
    const char *v=getenv("LINUX_DISPLAY_DAEMON_UIS_MAX"); long n=v&&*v?strtol(v,NULL,10):16;
    return n>=1&&n<=64?(NSUInteger)n:16;
}
static NSMutableArray *c160Targets;
static NSMutableArray<NSNumber *> *c160Pids;   /* lab 2 t61 C168 */
- (BOOL)acceptedOrientationObserver:(id)connection {
    BOOL closed;@synchronized(self){closed=_closed;}
    if(closed||!arm_uis_orientation_observer_on()||![connection respondsToSelector:@selector(configureConnection:)])return NO;
    /* SEC-2618 F2: the slot is taken in the same critical section as the count (and given back below if setup fails) */
    NSUInteger live;BOOL reserved;
    @synchronized([ArmOrientationObserverTarget class]){
        if(!armOrientationConnections)armOrientationConnections=[NSMutableArray array];
        live=armOrientationConnections.count+armOrientationReserved;reserved=live<ARM_ORIENTATION_OBSERVER_MAX;
        if(reserved)armOrientationReserved++;
    }
    if(!reserved){
        unsigned long long refused=atomic_fetch_add(&armOrientationRefusedN,1)+1;
        if(fl_record_due(refused))[self record:@{@"event":@"orientation-observer-refused",@"live":@(live),@"refused":@(refused)}];
        return NO;
    }
    Class spec=NSClassFromString(@"FBSOrientationServiceSpecification"),queues=NSClassFromString(@"BSServiceDispatchQueue");
    BOOL ok=NO,held=YES;
    @try {
        /* the genuine interface, copied so the ManualSession domain's AfterHandshake expectation can be set, as
         * configureOpenConnection: does (the genuine one as is: BoardServices trapped, MEASURED lab 4) */
        id genuine=[spec respondsToSelector:@selector(interface)]?[spec interface]:nil;
        id interface=[genuine respondsToSelector:@selector(mutableCopyWithZone:)]?[genuine mutableCopy]:nil;
        if(![interface respondsToSelector:@selector(setClientMessagingExpectation:)])interface=nil;
        [interface setClientMessagingExpectation:1];
        id queue=interface?[queues queueWithName:@"org.frostline.orientation-observer"]:nil;
        if(interface&&queue){
            ArmOrientationObserverTarget *target=[ArmOrientationObserverTarget new];
            __weak id weakConnection=connection;__block BOOL configured=NO;
            [connection configureConnection:^(id c){
                [c setInterface:interface];[c setInterfaceTarget:target];[c setQueue:queue];
                void (^gone)(id)=^(id ignored){(void)ignored;id conn=weakConnection;
                    if(conn)@synchronized([ArmOrientationObserverTarget class]){[armOrientationConnections removeObjectIdenticalTo:conn];}};
                [c setInterruptionHandler:gone];[c setInvalidationHandler:gone];configured=YES;
            }];
            if(configured){   /* the reserved slot becomes the listed connection, then it is activated (as measured on lab 4) */
                @synchronized([ArmOrientationObserverTarget class]){armOrientationReserved--;held=NO;[armOrientationConnections addObject:connection];}
                [connection activate];ok=YES;
            }
        }
    } @catch(NSException *exception){(void)exception;ok=NO;}
    @synchronized([ArmOrientationObserverTarget class]){
        if(held)armOrientationReserved--;
        if(!ok)[armOrientationConnections removeObjectIdenticalTo:connection];
    }
    unsigned long long connections=atomic_fetch_add(&armOrientationConnectionN,1)+1;
    if(fl_record_due(connections))[self record:@{@"event":@"orientation-observer-connection",@"activated":@(ok),
        @"orientation":@(arm_uis_interface_orientation()),@"connections":@(connections)}];
    return ok;
}
- (BOOL)acceptedDaemonApplicationSupport:(id)connection {
    const char *on=getenv("LINUX_DISPLAY_DAEMON_UIS");
    if(!on||strcmp(on,"1")||!getenv("LINUX_DISPLAY_OPEN_FOR_UIKIT_JOBS"))return NO;
    id process=[connection respondsToSelector:@selector(remoteProcess)]?((id (*)(id,SEL))objc_msgSend)(connection,@selector(remoteProcess)):nil;
    id tokenObject=[process respondsToSelector:@selector(auditToken)]?((id (*)(id,SEL))objc_msgSend)(process,@selector(auditToken)):nil;
    NSMethodSignature *m=[tokenObject methodSignatureForSelector:@selector(realToken)];
    if(!m||strcmp(m.methodReturnType,@encode(audit_token_t))){fprintf(stderr,"frostline-daemon-uis refused: no typed audit token\n");return NO;}
    audit_token_t token=((audit_token_t (*)(id,SEL))objc_msgSend)(tokenObject,@selector(realToken));long pid=(long)token.val[5];
    BOOL admit=NO; unsigned pruned=0;
    /* lab 2 t61 C168: a slot is freed when its process has exited (C162's rule for view services). With the WebKit bridge in the
     * UI test's app under test (L3-0383) each relaunched target's WebContent is such a client; the 5th test's was refused and
     * looked the name up again every ~33 ms for the rest of the session (MEASURED t61: 4 admitted, then 9.4M log lines and a
     * WebContent busy loop in one 25-test session). FROSTLINE_UITEST_DAEMON_UIS_PRUNE=0 (LINUX_DISPLAY_DAEMON_UIS_PRUNE) = off. */
    const char *c168=getenv("LINUX_DISPLAY_DAEMON_UIS_PRUNE");
    @synchronized(self){ if(!c160Targets){c160Targets=[NSMutableArray array];c160Pids=[NSMutableArray array];}
        if(!(c168&&!strcmp(c168,"0")))
            for(NSInteger i=(NSInteger)c160Pids.count-1;i>=0;i--){ pid_t p=(pid_t)c160Pids[(NSUInteger)i].longValue;
                if(p>1&&kill(p,0)&&errno==ESRCH){[c160Targets removeObjectAtIndex:(NSUInteger)i];[c160Pids removeObjectAtIndex:(NSUInteger)i];pruned++;} }
        admit=!_closed&&c160Targets.count<fl_daemon_uis_max()&&pid>1&&pid!=(long)getpid(); }
    if(pruned)fprintf(stderr,"frostline-daemon-uis pruned=%u (exited) live=%lu\n",pruned,(unsigned long)c160Targets.count);
    if(!admit){fprintf(stderr,"frostline-daemon-uis refused pid=%ld (bound or provider)\n",pid);
        /* lab 3 v137 (census of fixed limits row 3): the bound, as the shared limit line (DisplayHost stderr, kept by the run) */
        static unsigned long long hits; unsigned long long n=++hits; NSUInteger live,max=fl_daemon_uis_max();
        @synchronized(self){live=c160Targets.count;}
        if(live>=max && !(n&(n-1))){struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);
            fprintf(stderr,"frostline-limit-hit name=uis-daemon-clients lane=lab3 pid=%d proc=%s value=%lu limit=%lu real=unbounded action=refused n=%llu t_us=%llu\n",
                (int)getpid(),getprogname()?:"?",(unsigned long)live,(unsigned long)max,n,(unsigned long long)ts.tv_sec*1000000ULL+(unsigned long long)ts.tv_nsec/1000ULL);}
        return NO;}
    NSError *error=nil;ArmUISInitializationTarget *target=nil;
    @try {
        target=[[ArmUISInitializationTarget alloc] initWithOwnedChildAuditToken:token
            framebufferPixels:CGSizeMake(_inputs.framebuffer_width,_inputs.framebuffer_height)
            scale:_inputs.framebuffer_scale freshProviderNamespace:YES
            evidence:^(NSDictionary *r){ fprintf(stderr,"frostline-daemon-uis pid=%ld %s\n",pid,[[r[@"event"] description] UTF8String]?:"?"); }
            error:&error];
        if(target&&![target configureAcceptedConnection:connection error:&error])target=nil;
    } @catch(NSException *e){ target=nil; fprintf(stderr,"frostline-daemon-uis exception %s\n",e.name.UTF8String); }
    if(!target){fprintf(stderr,"frostline-daemon-uis refused pid=%ld: %s\n",pid,error.localizedDescription.UTF8String?:"?");return NO;}
    @synchronized(self){[c160Targets addObject:target];[c160Pids addObject:@(pid)];}
    [connection activate];
    fprintf(stderr,"frostline-daemon-uis admitted pid=%ld\n",pid);
    return YES;
}
- (mach_port_t)viewServiceSendRight { @synchronized(self){return _closed?MACH_PORT_NULL:c64SendRight;} }
- (mach_port_t)openSendRight { @synchronized(self){return _closed?MACH_PORT_NULL:_openSendRight;} }

- (mach_port_t)sendRight { return _sendRight; }
- (mach_port_t)hidSendRight { return _hidSendRight; }
/* lab 3 v75 (L3-0387): the identity token of the legacy scene the host will create for this child, made by the genuine
 * factories: the endpoint the app's FBSWorkspace client builds for FrontBoard's workspace service (target Mach name
 * com.apple.frontboard.systemappservices, service com.apple.frontboard.workspace-service: MEASURED from the app's own scene
 * token's hostEndpoint), FrontBoard's legacy workspace and the host's scene identifier. FBSSceneIdentityToken equality is its
 * string form "<target>/<workspace>:<identifier>" AND its host endpoint (lab 2 C186b, MEASURED t155), so the endpoint must be the
 * one of the listener the scene comes through: the main one for the app child, the view-service one for a UI test target. */
- (void)applyDefaultSceneTokenTo:(ArmUISInitializationTarget *)target scenePid:(long)scenePid {
    if(!_inputs.default_scene_identifier)return;
    char buf[256]={0};NSString *problem=nil;id token=nil;
    int e=_inputs.default_scene_identifier(_inputs.frontboard_owner,buf,sizeof(buf));
    /* lab 2 C186: a secondary scene's identifier is the host identifier + ".<pid>" (provider_bridge.m, configure secondary) */
    if(!e && scenePid>0){size_t n=strlen(buf);int w=snprintf(buf+n,sizeof(buf)-n,".%ld",scenePid);if(w<0||(size_t)w>=sizeof(buf)-n)e=ENOSPC;}
    /* No Mach-name lookup here: +[BSServiceConnectionEndpoint endpointForMachName:service:instance:] makes an XPC endpoint for
     * the name, which this provider then answers as an unauthenticated peer: the child's audit was refused and no scene was
     * created (MEASURED lab 3 v75, Settings). The endpoint's own initializers are direct methods (not message-sendable). The token
     * is the endpoint's target description, so the endpoint is decoded by its genuine BSXPC decoder from this listener's own scene
     * XPC endpoint ("e") with FrontBoard's target description ("t") and workspace service ("s"): the three keys the app's own
     * endpoint encodes (MEASURED). It is never connected. */
    static NSString *const frontboardTarget=@"com.apple.frontboard.systemappservices";
    id endpoint=nil;NSString *endpointProblem=nil;
    if(!e){
        /* lab 2 C186b: the endpoint of the listener that carries the scene this token names. FBSSceneIdentityToken equality
         * compares the host endpoint too, not only the string (MEASURED t155: same text and hash, isEqual: 0 when the UI test
         * target's token carried the main listener's endpoint while its scene came through the view-service listener). */
        Class endpoints=NSClassFromString(@"BSServiceConnectionEndpoint");id scene=scenePid>0?[self viewServiceSceneEndpoint]:[self sceneEndpoint];
        if(!endpoints || ![endpoints instancesRespondToSelector:@selector(initWithXPCDictionary:)] ||
           ![endpoints instancesRespondToSelector:@selector(targetDescription)])endpointProblem=@"endpoint XPC decoder unavailable";
        else if(!scene || ![scene respondsToSelector:@selector(encodeWithXPCDictionary:)])endpointProblem=@"no scene endpoint";
        else @try {
            xpc_object_t own=xpc_dictionary_create(NULL,NULL,0);[scene encodeWithXPCDictionary:own];
            xpc_object_t x=xpc_dictionary_get_value(own,"e");
            if(!x || xpc_get_type(x)!=XPC_TYPE_ENDPOINT)endpointProblem=@"scene endpoint has no XPC endpoint";
            else {
                xpc_object_t d=xpc_dictionary_create(NULL,NULL,0);
                xpc_dictionary_set_value(d,"e",x);xpc_dictionary_set_string(d,"t",frontboardTarget.UTF8String);
                xpc_dictionary_set_string(d,"s","com.apple.frontboard.workspace-service");
                endpoint=[[endpoints alloc] initWithXPCDictionary:d];
                if(endpoint && ![[endpoint targetDescription] isEqual:frontboardTarget]){endpointProblem=@"decoded endpoint has another target";endpoint=nil;}
            }
        } @catch(NSException *exception){endpointProblem=[NSString stringWithFormat:@"endpoint decode raised %@",exception.name];}
    }
    Class tokens=NSClassFromString(@"FBSSceneIdentityToken");
    SEL factory=@selector(tokenWithHostEndpoint:workspace:identifier:);
    if(e)problem=[NSString stringWithFormat:@"no scene identifier (errno %d)",e];
    else if(!endpoint)problem=endpointProblem ?: @"no FrontBoard workspace endpoint";
    else if(!tokens || ![tokens respondsToSelector:factory])problem=@"no FBSSceneIdentityToken factory";
    else @try {
        token=((id (*)(id,SEL,id,id,id))objc_msgSend)(tokens,factory,endpoint,@"FBSceneManager",[NSString stringWithUTF8String:buf]);
        if(!token)problem=@"factory returned nil";
    } @catch(NSException *exception){problem=[NSString stringWithFormat:@"factory raised %@",exception.name];}
    if(!problem)problem=[target applyDefaultSceneToken:token];
    NSString *text=token && [token respondsToSelector:@selector(stringRepresentation)]?[token performSelector:@selector(stringRepresentation)]:nil;
    fprintf(stderr,"frostline-default-scene-token%s %s token=%s%s%s\n",scenePid>0?" uitarget":"",problem?"not-applied":"applied",text.UTF8String ?: "-",
            problem?" reason=":"",problem?problem.UTF8String:"");
}

/* lab 2 C186b: the view-service domain's workspace-service endpoint (the UI test target's scene arrives through it) */
- (id)viewServiceSceneEndpoint {
    id listener=c64WorkspaceListener;
    if(!listener || ![listener respondsToSelector:@selector(endpoint)])return nil;
    NSMethodSignature *m=[listener methodSignatureForSelector:@selector(endpoint)];
    if(!m || m.numberOfArguments!=2 || strcmp(m.methodReturnType,"@"))return nil;
    id endpoint=[listener endpoint];
    return [endpoint isKindOfClass:NSClassFromString(@"BSServiceConnectionEndpoint")]?endpoint:nil;
}

- (id)sceneEndpoint {
    id listener;@synchronized(self){if(_closed)return nil;listener=_sceneListener;}
    if(!listener || ![listener respondsToSelector:@selector(endpoint)])return nil;
    NSMethodSignature *m=[listener methodSignatureForSelector:@selector(endpoint)];
    if(!m || m.numberOfArguments!=2 || strcmp(m.methodReturnType,"@"))return nil;
    id endpoint=[listener endpoint];
    return [endpoint isKindOfClass:NSClassFromString(@"BSServiceConnectionEndpoint")]?endpoint:nil;
}

/* lab 4 L4-0141 (app-only): the next app child of this provider connects again to the same listeners. Its initialization
 * target, scene, HID and observer connections are accepted once per child, so the old child's reservations (and any inert HID
 * connection it left) go; the owners reopened by display.c run every audit and lease check again for the new child. */
- (int)reopen {
    ArmUISInitializationTarget *target;
#if CV_HID_TOLERANT
    NSArray *inert;
#endif
    @synchronized(self){
        if(_closed)return ECANCELED;
        if(_accepting || _sceneAccepting || _hidAccepting || _hidObserverAccepting)return EBUSY;
        target=_target;_target=nil;_accepted=NO;_sceneAccepted=NO;_hidAccepted=NO;_hidObserverAccepted=NO;_events=0;
#if CV_HID_TOLERANT
        inert=[_inertHIDConnections copy];[_inertHIDConnections removeAllObjects];
#endif
    }
    [target invalidate];
#if CV_HID_TOLERANT
    for(id c in inert)[c invalidate];
#endif
    [self record:@{@"event":@"listener-reopened-for-next-child",@"previous_target":@(target!=nil)}];
    return 0;
}
- (void)close {
    ArmUISInitializationTarget *target;id listener,sceneListener,activation,registration;
    id keyboardListener;__attribute__((objc_precise_lifetime)) id keyboardEndpoint;mach_port_t keyboardPort;
    id hidListener,hidActivation,hidRegistration,hidObserverListener;
    __attribute__((objc_precise_lifetime)) id hidEndpoint;mach_port_t hidPort;
    __attribute__((objc_precise_lifetime)) id hidObserverEndpoint;mach_port_t hidObserverPort;
    __attribute__((objc_precise_lifetime)) id endpoint;mach_port_t port;
    @synchronized(self){
        if(_closed)return;_closed=YES;
        keyboardListener=_keyboardListener;keyboardEndpoint=_keyboardEndpoint;keyboardPort=_keyboardSendRight;
        _keyboardListener=nil;_keyboardEndpoint=nil;_keyboardSendRight=MACH_PORT_NULL;
        target=_target;listener=_listener;sceneListener=_sceneListener;activation=_activation;registration=_registration;
        endpoint=_endpoint;port=_sendRight;
        hidListener=_hidListener;hidActivation=_hidActivation;hidRegistration=_hidRegistration;
        hidEndpoint=_hidEndpoint;hidPort=_hidSendRight;
        _hidListener=nil;_hidActivation=nil;_hidRegistration=nil;_hidEndpoint=nil;_hidSendRight=MACH_PORT_NULL;
        hidObserverListener=_hidObserverListener;hidObserverEndpoint=_hidObserverEndpoint;hidObserverPort=_hidObserverSendRight;
        _hidObserverListener=nil;_hidObserverEndpoint=nil;_hidObserverSendRight=MACH_PORT_NULL;
        _target=nil;_listener=nil;_sceneListener=nil;_activation=nil;_registration=nil;_endpoint=nil;_sendRight=MACH_PORT_NULL;
    }
    if(_inputs.keyboard_close)_inputs.keyboard_close(_inputs.keyboard_owner);
    [keyboardListener invalidate];
    if(MACH_PORT_VALID(keyboardPort))mach_port_deallocate(mach_task_self(),keyboardPort);
    (void)keyboardEndpoint;
    if(_inputs.hid_observer_close)_inputs.hid_observer_close(_inputs.hid_observer_owner);
    if(_inputs.hid_close)_inputs.hid_close(_inputs.hid_owner);
    [hidObserverListener invalidate];[hidListener invalidate];[hidActivation invalidate];[hidRegistration invalidate];
    if(MACH_PORT_VALID(hidObserverPort))mach_port_deallocate(mach_task_self(),hidObserverPort);
    if(MACH_PORT_VALID(hidPort))mach_port_deallocate(mach_task_self(),hidPort);
    (void)hidEndpoint;(void)hidObserverEndpoint;
#if CV_HID_TOLERANT
    NSArray *inert;@synchronized(self){inert=[_inertHIDConnections copy];_inertHIDConnections=nil;}
    for(id c in inert)[c invalidate];
#endif
    { NSArray *oc;id ol,oa,orr;mach_port_t op;   /* lab 2 C18 */
      @synchronized(self){oc=[_openConnections copy];_openConnections=nil;ol=_openListener;oa=_openActivation;orr=_openRegistration;
        op=_openSendRight;_openListener=nil;_openActivation=nil;_openRegistration=nil;_openSendRight=MACH_PORT_NULL;}
      NSArray *rf; @synchronized(self){rf=_openRefusers;_openRefusers=nil;} for(id l in rf)[l invalidate];
      for(id c in oc)[c invalidate];[ol invalidate];[oa invalidate];[orr invalidate];
      /* SEC-2618 F2: the orientation observers' connections go with the endpoint (a reopened listener starts with no slots used) */
      NSArray *obs; @synchronized([ArmOrientationObserverTarget class]){obs=[armOrientationConnections copy];[armOrientationConnections removeAllObjects];}
      for(id c in obs)[c invalidate];
      if(MACH_PORT_VALID(op))mach_port_deallocate(mach_task_self(),op); }
    [target invalidate];
    if(_inputs.frontboard_close)_inputs.frontboard_close(_inputs.frontboard_owner);
    [sceneListener invalidate];[listener invalidate];[activation invalidate];[registration invalidate];
    if(MACH_PORT_VALID(port))mach_port_deallocate(mach_task_self(),port);
    (void)endpoint; /* Keep endpoint alive through listener invalidation. */
}

@end

int arm_uis_listener_start(const struct arm_uis_listener_inputs *inputs,
                           void **owner_out, mach_port_t *send_right_out) {
    if (!inputs || !owner_out || !send_right_out || !inputs->board_services_path ||
        !inputs->uikit_services_path || !inputs->framebuffer_width ||
        !inputs->framebuffer_height || !inputs->framebuffer_scale ||
        !inputs->fresh_provider_namespace || !inputs->read_owned_child_audit ||
        !inputs->copy_listener_port || !inputs->record_json) return EINVAL;
    if((inputs->frontboard_configure || inputs->frontboard_close || inputs->frontboard_owner) &&
       (!inputs->frontboard_configure || !inputs->frontboard_close || !inputs->frontboard_owner))return EINVAL;
    if(inputs->frontboard_authorize_secondary_open &&
       (!inputs->frontboard_configure_secondary || !inputs->frontboard_configure))return EINVAL;
    if((inputs->hid_configure || inputs->hid_close || inputs->hid_owner) &&
       (!inputs->hid_configure || !inputs->hid_close || !inputs->hid_owner || !inputs->frontboard_configure))return EINVAL;
    if((inputs->hid_observer_configure || inputs->hid_observer_close || inputs->hid_observer_owner) &&
       (!inputs->hid_observer_configure || !inputs->hid_observer_close || !inputs->hid_observer_owner ||
        !inputs->hid_configure))return EINVAL;
    if((inputs->keyboard_configure || inputs->keyboard_close || inputs->keyboard_owner) &&
       (!inputs->keyboard_configure || !inputs->keyboard_close || !inputs->keyboard_owner ||
        !inputs->hid_configure))return EINVAL;
    *owner_out = NULL; *send_right_out = MACH_PORT_NULL;
    @autoreleasepool {
        ArmUISOwnedListener *owner = [[ArmUISOwnedListener alloc] initWithInputs:inputs];
        int status;
        @try { status = [owner start]; }
        @catch (NSException *exception) {
            [owner record:@{@"event": @"listener-start-exception", @"name": exception.name}];
            status = EPROTO;
        }
        if (status) { [owner close]; return status; }
        *send_right_out = [owner sendRight];
        *owner_out = (__bridge_retained void *)owner;
        return 0;
    }
}

mach_port_t arm_uis_listener_view_service_port(void *opaque) {   /* lab 2 C64 */
    return opaque?[(__bridge ArmUISOwnedListener *)opaque viewServiceSendRight]:MACH_PORT_NULL;
}
mach_port_t arm_uis_listener_open_port(void *opaque) {   /* lab 2 C18 */
    return opaque?[(__bridge ArmUISOwnedListener *)opaque openSendRight]:MACH_PORT_NULL;
}
mach_port_t arm_uis_listener_hid_port(void *opaque) {
    return opaque?[(__bridge ArmUISOwnedListener *)opaque hidSendRight]:MACH_PORT_NULL;
}
void *arm_uis_listener_copy_scene_endpoint(void *opaque) {
    if(!opaque)return NULL;
    @autoreleasepool {
        id endpoint=[(__bridge ArmUISOwnedListener *)opaque sceneEndpoint];
        return endpoint?(__bridge_retained void *)endpoint:NULL;
    }
}
int arm_uis_listener_reopen(void *opaque) {   /* lab 4 L4-0141 */
    if(!opaque)return EINVAL;
    @autoreleasepool {@try{return [(__bridge ArmUISOwnedListener *)opaque reopen];}@catch(NSException *e){(void)e;return EPROTO;}}
}
void arm_uis_listener_stop(void *opaque) {
    if (!opaque) return;
    @autoreleasepool {
        ArmUISOwnedListener *owner = (__bridge_transfer ArmUISOwnedListener *)opaque;
        [owner close];
    }
}

/* Called only after the existing bootstrap name points at this same-domain
 * endpoint. No monitor held while loading an image that may call back. */
int arm_uis_listener_load_uikit_services(void *opaque) {
    if(!opaque)return EINVAL;
    @autoreleasepool {
        ArmUISOwnedListener *owner=(__bridge ArmUISOwnedListener *)opaque;
        @try{return [owner loadUIKitServices];}
        @catch(NSException *exception){[owner record:@{@"event":@"uis-load-exception",@"name":exception.name}];return EPROTO;}
    }
}
