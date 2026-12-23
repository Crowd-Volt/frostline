#import "hid_observer.h"
#if CV_HID_TOLERANT
#include <stdio.h>
/* lab 3 0177c: bounded stderr log of tolerant HID decisions (the JSON evidence rows are capped per component). */
static unsigned cv_tolerant_log_count;
#define CV_TOL_LOG(...) do { if (__atomic_fetch_add(&cv_tolerant_log_count, 1, __ATOMIC_RELAXED) < 256) { \
    fprintf(stderr, "frostline-hid-tolerant " __VA_ARGS__); fputc('\n', stderr); } } while (0)
#endif
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "../arm-genuine-ca/dh_image.h"   /* lab 2 t176: dh_code_same (pinned code bytes with a cached image) */
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */

/* Exact erased/extended ABIs are recorded in observer-abi.json. These local
 * declarations provide compiler checking only. The genuine BKS runtime
 * protocols, including the NONEMPTY client protocol, configure BSObjCProtocol.
 * setObservesDeferringChainIdentities: is plain v, NOT Vv (oneway).
 * Builds 24B8117 and 24C64 renamed all four (READ from their protocol metadata, the same in both): the subscription is
 * setObservesDeferringChanges: and answers an array of chains, not a set of observations; the void call names reachability
 * targets; the client side is didUpdateDeferringChains:withReply: and reachableObservedTargetsDidChange:forTargets:. The target
 * implements both shapes; load accepts one of the two whole shapes and nothing in between. */
@protocol CVHIDObserverServerABI
- (NSSet *)setObservesDeferringResolutions:(NSNumber *)observes;
- (void)setObservesDeferringChainIdentities:(NSArray *)identities;
- (NSArray *)setObservesDeferringChanges:(NSNumber *)observes;
- (void)setReachabilityObservationTargets:(NSArray *)targets;
@end
@protocol CVHIDObserverClientABI
- (oneway void)didUpdateDeferringObservations:(NSSet *)observations;
- (oneway void)didUpdateDeferringChains:(NSArray *)chains;
@end
@interface NSObject (CVHIDObserverPinnedAPI)
+ (id)currentContext;
+ (id)interfaceWithIdentifier:(NSString *)identifier;
+ (id)protocolForProtocol:(Protocol *)protocol;
+ (id)queueWithName:(NSString *)name;
- (id)remoteProcess;
- (id)auditToken;
- (audit_token_t)realToken;
- (void)setServer:(id)protocol;
- (void)setClient:(id)protocol;
- (void)setClientMessagingExpectation:(NSInteger)value;
- (NSInteger)clientMessagingExpectation;
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
- (void)setInterruptionHandler:(void (^)(id connection))block;
- (void)invalidate;
@end

_Static_assert(sizeof(audit_token_t)==32, "all eight kernel audit words");
static NSString *const imageHashes[] = {
    @"e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc",
    @"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260",
    @"3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab"
};
static int hashFile(NSString *path, NSString *expected) {
    const struct fl_cached_image *cached=fl_cached_path(path.fileSystemRepresentation);   /* no file: known by its UUID */
    if(cached)return fl_cached_is(cached,expected.UTF8String) ? 0 : EACCES;
    int fd=open(path.fileSystemRepresentation,O_RDONLY);
    if(fd<0)return errno;
    CC_SHA256_CTX h;CC_SHA256_Init(&h);unsigned char b[65536],d[32];ssize_t n;
    while((n=read(fd,b,sizeof(b)))>0)CC_SHA256_Update(&h,b,(CC_LONG)n);
    int e=n<0?errno:0;close(fd);if(e)return e;CC_SHA256_Final(d,&h);
    NSMutableString *s=[NSMutableString stringWithCapacity:64];
    for(unsigned i=0;i<32;i++)[s appendFormat:@"%02x",d[i]];
    return [s isEqual:expected]?0:EACCES;
}
static BOOL signature(id obj, SEL sel, const char *types) {
    if(!obj || ![obj respondsToSelector:sel])return NO;
    NSMethodSignature *a=[obj methodSignatureForSelector:sel];
    NSMethodSignature *b=[NSMethodSignature signatureWithObjCTypes:types];
    if(!a || a.numberOfArguments!=b.numberOfArguments || strcmp(a.methodReturnType,b.methodReturnType))return NO;
    for(NSUInteger i=0;i<a.numberOfArguments;i++)
        if(strcmp([a getArgumentTypeAtIndex:i],[b getArgumentTypeAtIndex:i]))return NO;
    return YES;
}
/* Authenticate requested AND actual mapped images, genuine runtime class,
 * anchor type/IMP offset/live code32. No offset is ever directly invoked. */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("hid-observer.bs-audit-token", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", 0x88be8, 0x88be8, 32);
DH_CACHE_CODE("hid-observer.bs-service-connection", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x168d8, 0x168d8, 32);
DH_CACHE_CODE("hid-observer.bks-event-observer", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", 0x23ac8, 0x23ac8, 32);
DH_CACHE_CODE("hid-observer.bs-objc-protocol", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", 0x283ac, 0x283ac, 32);
DH_CACHE_CODE("hid-observer.bs-service-interface", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x31d6c, 0x31d6c, 32);
DH_CACHE_CODE("hid-observer.bs-dispatch-queue", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x28e04, 0x28e04, 32);
static BOOL methodOrigin(Class cls, SEL sel, BOOL isClass, const char *types,
                         uintptr_t offset, NSString *path, NSString *expected) {
    Method m=isClass?class_getClassMethod(cls,sel):class_getInstanceMethod(cls,sel);
    IMP imp=m?method_getImplementation(m):NULL;Dl_info a={0},b={0};
    const char *actual=m?method_getTypeEncoding(m):NULL;
    if(!actual || strcmp(actual,types) || !imp ||
       !dladdr((const void *)imp,&a) || !dladdr((__bridge const void *)cls,&b) ||
       !a.dli_fname || a.dli_fbase!=b.dli_fbase ||
       (uintptr_t)imp-(uintptr_t)a.dli_fbase!=fl_cached_offset(a.dli_fbase,offset))return NO;
    const struct fl_cached_image *cached=fl_cached_image_at(a.dli_fbase);
    if(cached)return fl_cached_is(cached,expected.UTF8String) && fl_cached_code_same(a.dli_fbase,offset,(const void *)imp);
    unsigned char code[32];int fd=open(path.fileSystemRepresentation,O_RDONLY);
    if(fd<0)return NO;ssize_t n=pread(fd,code,sizeof(code),(off_t)offset);close(fd);
    if(n!=sizeof(code) || !dh_code_same((const void *)imp,code,sizeof(code)))return NO;   /* lab 2 t176: cache rewrites allowed */
    NSString *mapped=@(a.dli_fname);
    if(access(mapped.fileSystemRepresentation,R_OK) && [mapped hasPrefix:@"/"] &&
       ![mapped hasPrefix:@"/Volumes/SystemRoot/"])
        mapped=[@"/Volumes/SystemRoot" stringByAppendingString:mapped];
    return hashFile(mapped,expected)==0;
}
static BOOL exactProtocol(Protocol *p, const char *const *selectors, const char *const *types) {
    if(!p)return NO;
    for(unsigned i=0;i<2;i++){
        struct objc_method_description m=protocol_getMethodDescription(p,sel_registerName(selectors[i]),YES,YES);
        if(!m.types || strcmp(m.types,types[i]))return NO;
    }
    for(unsigned required=0;required<2;required++)for(unsigned instance=0;instance<2;instance++){
        unsigned count=0;
        struct objc_method_description *ms=protocol_copyMethodDescriptionList(p,required,instance,&count);
        free(ms);if(count!=((required && instance)?2U:0U))return NO;
    }
    unsigned count=0;Protocol *__unsafe_unretained *parents=protocol_copyProtocolList(p,&count);
    BOOL ok=count==1 && protocol_isEqual(parents[0],@protocol(NSObject));free(parents);return ok;
}
static NSData *peerAudit(id connection) {
    if(![connection isKindOfClass:objc_getClass("BSServiceConnection")] ||
       !signature(connection,@selector(remoteProcess),"@16@0:8"))return nil;
    id process=[connection remoteProcess];
    if(!signature(process,@selector(auditToken),"@16@0:8"))return nil;
    id audit=[process auditToken];
    if(![audit isKindOfClass:objc_getClass("BSAuditToken")] ||
       !signature(audit,@selector(realToken),"{?=[8I]}16@0:8"))return nil;
    audit_token_t token=[audit realToken];return [NSData dataWithBytes:&token length:sizeof(token)];
}
static NSString *boundedName(Class cls) {
    NSString *name=cls?NSStringFromClass(cls):@"nil";
    return name.length>160?[name substringToIndex:160]:name;
}

@interface CVHIDObserverRefusal : NSObject <CVHIDObserverServerABI> {
    struct cv_hid_delivery_inputs _in;
    NSArray<NSString *> *_paths;
    id _providerOwner, _connection, _queue;
    NSData *_audit;
    audit_token_t _child;
    uint64_t _generation;
    /* Only unsupported refusal claims _semanticClaimed; success never does. */
    BOOL _loaded, _loading, _closed, _reserved, _semanticClaimed;
    BOOL _observesDeferringResolutions, _subscriptionInFlight;
    unsigned _events;
}
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)inputs;
- (void)record:(NSDictionary *)record;
- (int)load;
- (int)configure:(id)connection child:(audit_token_t)child;
- (void)close;
- (int)reopen;   /* lab 4 L4-0141 */
@end
@implementation CVHIDObserverRefusal
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)in {
    self=[super init];if(self){_in=*in;
        _paths=@[@(in->base_board_path),@(in->board_services_path),@(in->back_board_services_path)];
        _in.base_board_path=[_paths[0] UTF8String];_in.board_services_path=[_paths[1] UTF8String];
        _in.back_board_services_path=[_paths[2] UTF8String];
        _providerOwner=(__bridge id)in->retained_provider_owner;
    }return self;
}
- (void)record:(NSDictionary *)details {
    @synchronized(self){if(_events>=24)return;_events++;}
    NSMutableDictionary *r=[details mutableCopy];
    [r addEntriesFromDictionary:@{@"scope":@"owned-hid-observer-boolean-subscription-only",
        @"service":@"BKHIDEventDeliveryObserver",@"hid_delivery_implemented":@NO,
        @"rules_applied":@NO,@"actual_input":@NO,@"ui_passed":@NO,@"client_callbacks_delivered":@NO}];
    NSData *json=[NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:NULL];
    if(json && json.length<=8192)_in.record_json(_in.owner,json.bytes,json.length);
}
- (int)load {
    @synchronized(self){if(_closed || _loaded || _loading)return EALREADY;_loading=YES;}
    for(unsigned i=0;i<3;i++){int e=hashFile(_paths[i],imageHashes[i]);if(e)return e;}
    /* Handles remain until finite provider exit, as in the current listener.
     * Loading does not instantiate observer, invoke sharedInstance or activate. */
    const char *names[]={"BSAuditToken","BSServiceConnection","BKSHIDEventObserver"};
    const SEL sels[]={@selector(realToken),@selector(currentContext),@selector(_initWithConnectionFactory:)};
    const char *types[]={"{?=[8I]}16@0:8","@16@0:8","@24@0:8@16"};
    const uintptr_t offsets[]={0x88be8,0x168d8,0x23ac8};
    for(unsigned i=0;i<3;i++){
        void *h=dlopen(_paths[i].fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);if(!h)return ENOENT;
        NSString *symbol=[@"OBJC_CLASS_$_" stringByAppendingString:@(names[i])];
        Class c=(__bridge Class)dlsym(h,symbol.UTF8String);
        if(!c || c!=objc_getClass(names[i]) ||
           !methodOrigin(c,sels[i],i==1,types[i],offsets[i],_paths[i],imageHashes[i]))return EPROTO;
    }
    if(!methodOrigin(objc_getClass("BSObjCProtocol"),@selector(protocolForProtocol:),YES,
                     "@24@0:8@16",0x283ac,_paths[0],imageHashes[0]) ||
       !methodOrigin(objc_getClass("BSMutableServiceInterface"),@selector(interfaceWithIdentifier:),YES,
                     "@24@0:8@16",0x31d6c,_paths[1],imageHashes[1]) ||
       !methodOrigin(objc_getClass("BSServiceDispatchQueue"),@selector(queueWithName:),YES,
                     "@24@0:8@16",0x28e04,_paths[1],imageHashes[1]))return EPROTO;
    const char *serverSels[]={"setObservesDeferringResolutions:","setObservesDeferringChainIdentities:"};
    const char *serverTypes[]={"@24@0:8@16","v24@0:8@16"};
    const char *clientSels[]={"didUpdateDeferringObservations:","didUpdateDeferringChains:"};
    const char *clientTypes[]={"Vv24@0:8@16","Vv24@0:8@16"};
    const char *changesServerSels[]={"setObservesDeferringChanges:","setReachabilityObservationTargets:"};
    const char *changesServerTypes[]={"@24@0:8@16","v24@0:8@16"};
    const char *changesClientSels[]={"didUpdateDeferringChains:withReply:","reachableObservedTargetsDidChange:forTargets:"};
    const char *changesClientTypes[]={"Vv32@0:8@16@?24","Vv32@0:8@16@24"};
    Protocol *server=NSProtocolFromString(@"BKSHIDEventObserverServerInterface"),*client=NSProtocolFromString(@"BKSHIDEventObserverClientInterface");
    if(!(exactProtocol(server,serverSels,serverTypes) && exactProtocol(client,clientSels,clientTypes)) &&
       !(exactProtocol(server,changesServerSels,changesServerTypes) && exactProtocol(client,changesClientSels,changesClientTypes)))return EPROTO;
    if(!signature(objc_getClass("BSServiceConnection"),@selector(currentContext),"@16@0:8") ||
       !signature(objc_getClass("BSMutableServiceInterface"),@selector(interfaceWithIdentifier:),"@24@0:8@16") ||
       !signature(objc_getClass("BSObjCProtocol"),@selector(protocolForProtocol:),"@24@0:8@16") ||
       !signature(objc_getClass("BSServiceDispatchQueue"),@selector(queueWithName:),"@24@0:8@16"))return EPROTO;
    @synchronized(self){if(_closed)return ECANCELED;_loaded=YES;_loading=NO;}
    [self record:@{@"event":@"hid-observer-pinned-protocols-loaded",@"server_selectors":@2,@"client_selectors":@2}];return 0;
}
- (int)configure:(id)connection child:(audit_token_t)child {
    @synchronized(self){if(_closed || !_loaded || _reserved)return EALREADY;_reserved=YES;}
    uint64_t generation=0;int e=_in.read_live_lease(_in.owner,&child,&generation);
    NSData *audit=[NSData dataWithBytes:&child length:sizeof(child)];
    if(e || !generation || !child.val[5] || !child.val[7] ||
       ![peerAudit(connection) isEqual:audit] ||
       !signature(connection,@selector(configureConnection:),"v24@0:8@?16") ||
       !signature(connection,@selector(activate),"v16@0:8") ||
       !signature(connection,@selector(invalidate),"v16@0:8"))return e?:EACCES;
    id interface=[objc_getClass("BSMutableServiceInterface") interfaceWithIdentifier:@"BKHIDEventDeliveryObserver"];
    if(![interface isKindOfClass:objc_getClass("BSMutableServiceInterface")] ||
       !signature(interface,@selector(setServer:),"v24@0:8@16") ||
       !signature(interface,@selector(setClient:),"v24@0:8@16") ||
       !signature(interface,@selector(setClientMessagingExpectation:),"v24@0:8q16") ||
       !signature(interface,@selector(clientMessagingExpectation),"q16@0:8"))return EPROTO;
    id server=[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSHIDEventObserverServerInterface")];
    id client=[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSHIDEventObserverClientInterface")];
    if(!server || !client)return EPROTO;
    [interface setServer:server];[interface setClient:client];
    /* Accepted ManualSession connections require AfterHandshake=1 at BS
     * +0x16bb4..0x16bc4. Genuine observer's initiating config leaves this
     * implicit (getter default 0 for its nonempty SERVER protocol); this is
     * the accepted-side requirement, not a claim that BKS sets it to 1. */
    [interface setClientMessagingExpectation:1];
    if([interface clientMessagingExpectation]!=1)return EPROTO;
    id queue=[objc_getClass("BSServiceDispatchQueue") queueWithName:@"owned-hid-observer-refusal"];
    if(!queue)return ENOMEM;
    @synchronized(self){if(_closed)return ECANCELED;_child=child;_audit=audit;_generation=generation;_queue=queue;_connection=connection;}
    __weak CVHIDObserverRefusal *weakSelf=self;__block BOOL configured=NO;
    [connection configureConnection:^(id c){
        if(!signature(c,@selector(setInterface:),"v24@0:8@16") ||
           !signature(c,@selector(setInterfaceTarget:),"v24@0:8@16") ||
           !signature(c,@selector(setQueue:),"v24@0:8@16") ||
           !signature(c,@selector(setInterruptionHandler:),"v24@0:8@?16") ||
           !signature(c,@selector(setInvalidationHandler:),"v24@0:8@?16"))return;
        [c setInterface:interface];[c setInterfaceTarget:self];[c setQueue:queue];
#if CV_HID_TOLERANT
        [c setInterruptionHandler:^(id ignored){(void)ignored;CV_TOL_LOG("observer-peer-interrupted");[weakSelf close];}];
        [c setInvalidationHandler:^(id ignored){(void)ignored;CV_TOL_LOG("observer-peer-invalidated");[weakSelf close];}];configured=YES;
#else
        [c setInterruptionHandler:^(id ignored){(void)ignored;[weakSelf close];}];
        [c setInvalidationHandler:^(id ignored){(void)ignored;[weakSelf close];}];configured=YES;
#endif
    }];
    uint64_t after=0;e=_in.read_live_lease(_in.owner,&child,&after);
    BOOL peerAfter=[peerAudit(connection) isEqual:audit];
    @synchronized(self){if(_closed && !e)e=ECANCELED;}
    if(!configured || e || after!=generation || !peerAfter){[self close];return e?:ESTALE;}
    [self record:@{@"event":@"hid-observer-connection-configured",@"generation":@(generation),
        @"full_audit_matched_before_and_after":@YES,@"activation_owned_by_listener":@YES,
        @"client_messaging_expectation":@1,@"semantic_startup_reply_sent":@NO}];return 0;
}
- (int)validateSubscriptionConnection:(id)connection child:(audit_token_t)child audit:(NSData *)audit
                          generation:(uint64_t)generation contextMatched:(BOOL *)same peerMatched:(BOOL *)peer {
    uint64_t live=0;int e=_in.read_live_lease(_in.owner,&child,&live);
    id context=[objc_getClass("BSServiceConnection") currentContext];
    *same=context && context==connection;
    *peer=audit && [peerAudit(context) isEqual:audit];
    if(!e && (!*same || !*peer || !generation || live!=generation))e=EACCES;
    @synchronized(self){
        if(!e && (_closed || !_loaded || _connection!=connection || _generation!=generation ||
                  ![_audit isEqual:audit]))e=ECANCELED;
    }
    return e;
}
- (void)refuse:(SEL)selector argument:(id)argument resultKind:(NSString *)kind {
    audit_token_t child;uint64_t generation;NSData *audit;id connection;BOOL closed;
    @synchronized(self){
        if(_semanticClaimed)return;_semanticClaimed=YES;
        child=_child;generation=_generation;audit=_audit;connection=_connection;closed=_closed;
    }
    uint64_t now=0;int e=closed?ECANCELED:_in.read_live_lease(_in.owner,&child,&now);
    id context=[objc_getClass("BSServiceConnection") currentContext];
    BOOL same=context && context==connection;
    BOOL peer=audit && [peerAudit(context) isEqual:audit];
    if(!e && (!same || !peer || !generation || now!=generation))e=EACCES;
    @synchronized(self){if(_closed && !e)e=ECANCELED;}
    [self record:@{@"event":@"hid-observer-semantic-refused",@"selector":NSStringFromSelector(selector),
        @"errno":@(e?:ENOTSUP),@"generation":@(generation),@"full_audit_matched":@(peer),
        @"current_context_is_observer_connection":@(same),@"result_kind":kind,
        @"argument_class":boundedName(argument?object_getClass(argument):Nil),
        @"argument_retained_as_observer_state":@NO,@"semantic_reply_sent":@NO,
        @"oneway":@NO,@"exception":@"CVHIDObserverUnsupportedSemanticOperation",
        @"provider_may_terminate":@YES}];
    [self close];
}
- (NSSet *)setObservesDeferringResolutions:(NSNumber *)observes {
    audit_token_t child={0};uint64_t generation=0;NSData *audit=nil;id connection=nil;
    int e=0;BOOL beforeContext=NO,beforePeer=NO,afterContext=NO,afterPeer=NO;
    BOOL enabled=NO,inputValid=NO,beforeValid=NO,afterValid=NO,committed=NO;
    NSSet *snapshot=nil;void *retainedSnapshot=NULL;
    @synchronized(self){
        if(_closed || !_loaded || !_connection)e=ECANCELED;
        else if(_subscriptionInFlight || _semanticClaimed)e=EBUSY;
        else{
            _subscriptionInFlight=YES;
            child=_child;generation=_generation;audit=_audit;connection=_connection;
        }
    }
    @try {
        if(!e){
            e=[self validateSubscriptionConnection:connection child:child audit:audit generation:generation
                contextMatched:&beforeContext peerMatched:&beforePeer];beforeValid=!e;
        }
        if(!e){
            inputValid=[observes isKindOfClass:[NSNumber class]];
            if(!inputValid)e=EINVAL;else enabled=[observes boolValue];
        }
        if(!e){
            if(!_in.copy_policy_observations)e=ENOTSUP;
            else e=_in.copy_policy_observations(_in.owner,&child,generation,&retainedSnapshot);
            /* Callback transfers +1 ownership, even on an erroneous error+object.
             * Do not copy/create an Observer-local replacement on any failure. */
            id result=(__bridge_transfer id)retainedSnapshot;retainedSnapshot=NULL;
            if(!e){
                if(![result isKindOfClass:[NSSet class]] || [result isKindOfClass:[NSMutableSet class]])e=EPROTO;
                else if([result count])e=ENOTSUP; /* Only the refusal-only Manager model is qualified. */
                else snapshot=result;
            }
        }
        if(!e){
            e=[self validateSubscriptionConnection:connection child:child audit:audit generation:generation
                contextMatched:&afterContext peerMatched:&afterPeer];afterValid=!e;
        }
        if(!e){
            @synchronized(self){
                if(_closed || !_loaded || _connection!=connection || _generation!=generation ||
                   ![_audit isEqual:audit] || !_subscriptionInFlight || _semanticClaimed)e=ECANCELED;
                else{
                    _observesDeferringResolutions=enabled;_subscriptionInFlight=NO;committed=YES;
                }
            }
        }
        if(!e){
            [self record:@{@"event":@"hid-observer-subscription-committed",@"selector":NSStringFromSelector(_cmd),
                @"generation":@(generation),@"enabled":@(enabled),@"argument_valid_number":@(inputValid),
                @"argument_class":boundedName(object_getClass(observes)),@"snapshot_count":@(snapshot.count),
                @"snapshot_source":@"provider-actual-manager-owned-policy-observations",
                @"model_scope":@"manager-policy-store-no-applied-routing-state-pending-registrations-are-not-observations",
                @"validation_before_passed":@(beforeValid),@"validation_after_passed":@(afterValid),
                @"full_audit_matched_before_and_after":@(beforePeer && afterPeer),
                @"current_context_is_observer_connection_before_and_after":@(beforeContext && afterContext),
                @"subscription_committed":@YES,@"result_kind":@"synchronous-object-NSSet",
                @"result_produced":@YES,@"result_scope":@"method-result-only-wire-reply-unobserved",
                @"wire_reply_observed":@NO,@"oneway":@NO}];
            return snapshot;
        }
    } @catch(NSException *exception){(void)exception;e=EPROTO;}
    @finally {
        /* Also balance a callback which threw after setting its +1 out pointer. */
        if(retainedSnapshot){id discarded=(__bridge_transfer id)retainedSnapshot;retainedSnapshot=NULL;(void)discarded;}
    }
    @try {
        [self record:@{@"event":@"hid-observer-subscription-refused",@"selector":NSStringFromSelector(_cmd),
            @"errno":@(e?:EPROTO),@"generation":@(generation),@"argument_valid_number":@(inputValid),
            @"argument_class":boundedName(observes?object_getClass(observes):Nil),
            @"validation_before_passed":@(beforeValid),@"validation_after_passed":@(afterValid),
            @"full_audit_matched_before":@(beforePeer),@"full_audit_matched_after":@(afterPeer),
            @"current_context_is_observer_connection_before":@(beforeContext),
            @"current_context_is_observer_connection_after":@(afterContext),
            @"subscription_committed_before_failure":@(committed),@"result_produced":@NO,
            @"wire_reply_observed":@NO,@"exception":@"CVHIDObserverSubscriptionRefused"}];
    } @catch(NSException *exception){(void)exception;} /* Logging cannot turn refusal into success. */
#if CV_HID_TOLERANT
    /* lab 3 0177: answer "no deferring observations" and keep the connection, as
     * backboardd does for an observer it has nothing to report to. */
    @synchronized(self){_subscriptionInFlight=NO;}
    [self record:@{@"event":@"hid-observer-tolerant-empty-snapshot",@"errno":@(e?:EPROTO),@"connection_kept":@YES}];
    CV_TOL_LOG("observer-empty-snapshot errno=%d", e?:EPROTO);
    return [NSSet set];
#else
    @finally {[self close];}
    @throw [NSException exceptionWithName:@"CVHIDObserverSubscriptionRefused"
        reason:NSStringFromSelector(_cmd) userInfo:@{@"errno":@(e?:EPROTO)}];
#endif
}
/* The renamed subscription: the same checks and the same owned store. Its answer is the chains; the store that qualifies is empty
 * (anything else is refused above), so there are none to tell. */
- (NSArray *)setObservesDeferringChanges:(NSNumber *)observes {
    NSSet *snapshot=[self setObservesDeferringResolutions:observes];
    return snapshot?@[]:nil;
}
- (void)setReachabilityObservationTargets:(NSArray *)targets {
    [self setObservesDeferringChainIdentities:targets];
}
- (void)setObservesDeferringChainIdentities:(NSArray *)identities {
#if CV_HID_TOLERANT
    [self record:@{@"event":@"hid-observer-tolerant-void-accepted",@"selector":NSStringFromSelector(_cmd),
        @"argument_class":boundedName(identities?object_getClass(identities):Nil),@"connection_kept":@YES}];
    return;
#endif
    [self refuse:_cmd argument:identities resultKind:@"synchronous-void"];
    /* Plain void is not oneway. Do not return a completed setter/ack. */
    @throw [NSException exceptionWithName:@"CVHIDObserverUnsupportedSemanticOperation"
        reason:NSStringFromSelector(_cmd) userInfo:nil];
}
- (int)reopen {   /* lab 4 L4-0141 (app-only): as CVHIDDeliveryRefusal reopen */
    id connection;
    @synchronized(self){if(!_loaded)return ECANCELED;connection=_connection;_connection=nil;_queue=nil;_closed=NO;_reserved=NO;
        _semanticClaimed=NO;_observesDeferringResolutions=NO;_subscriptionInFlight=NO;_audit=nil;_generation=0;
        memset(&_child,0,sizeof(_child));_events=0;}
    [connection invalidate];
    return 0;
}
- (void)close {
    id connection;
    @synchronized(self){if(_closed)return;_closed=YES;connection=_connection;_connection=nil;_queue=nil;
        _observesDeferringResolutions=NO;_subscriptionInFlight=NO;}
#if CV_HID_TOLERANT
    CV_TOL_LOG("observer-close had_connection=%d", connection!=nil); /* lab 3 0177c: bootstrap name stays admitted */
#else
    _in.retire_admission(_in.owner);
#endif
    [connection invalidate];
    [self record:@{@"event":@"hid-observer-admission-retired",@"semantic_reply_sent":@NO}];
}
@end

int cv_hid_observer_create(const struct cv_hid_delivery_inputs *in,void **out) {
    if(!out)return EINVAL;*out=NULL;
    if(!in || !in->read_live_lease || !in->retire_admission || !in->record_json ||
       !in->retained_provider_owner)return EINVAL;
    const char *paths[]={in->base_board_path,in->board_services_path,in->back_board_services_path};
    for(unsigned i=0;i<3;i++)if(!paths[i] || paths[i][0]!='/' || strnlen(paths[i],4097)>4096)return EINVAL;
    @autoreleasepool {
        for(unsigned i=0;i<3;i++){int e=hashFile(@(paths[i]),imageHashes[i]);if(e)return e;}
        CVHIDObserverRefusal *owner=[[CVHIDObserverRefusal alloc] initWithInputs:in];
        if(!owner)return ENOMEM;*out=(__bridge_retained void *)owner;return 0;
    }
}
int cv_hid_observer_load(void *p) {
    if(!p)return EINVAL;@autoreleasepool {
        @try{int e=[(__bridge CVHIDObserverRefusal *)p load];
            if(e)cv_hid_observer_close(p);return e;}
        @catch(NSException *e){[(__bridge CVHIDObserverRefusal *)p record:@{@"event":@"hid-observer-load-refused",@"exception":e.name}];cv_hid_observer_close(p);return EPROTO;}
    }
}
int cv_hid_observer_configure(void *p,void *connection,const audit_token_t *child) {
    if(!p || !connection || !child)return EINVAL;@autoreleasepool {
        @try{int e=[(__bridge CVHIDObserverRefusal *)p configure:(__bridge id)connection child:*child];
            if(e)cv_hid_observer_close(p);return e;}
        @catch(NSException *e){[(__bridge CVHIDObserverRefusal *)p record:@{@"event":@"hid-observer-configure-refused",@"exception":e.name}];cv_hid_observer_close(p);return EPROTO;}
    }
}
int cv_hid_observer_reopen(void *p){if(!p)return EINVAL;@autoreleasepool {@try{return [(__bridge CVHIDObserverRefusal *)p reopen];}@catch(NSException *e){(void)e;return EPROTO;}}}
void cv_hid_observer_close(void *p){if(p){@autoreleasepool {[(__bridge CVHIDObserverRefusal *)p close];}}}
void cv_hid_observer_release(void *p){if(p){@autoreleasepool {CVHIDObserverRefusal *o=(__bridge_transfer CVHIDObserverRefusal *)p;[o close];}}}
