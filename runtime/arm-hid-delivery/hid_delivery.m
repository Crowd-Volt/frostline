#import "hid_delivery.h"
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>
#import "hid_rule_inspector.inc"
#import "hid_rule_registration.inc"
#include "../arm-genuine-ca/dh_image.h"   /* lab 2 t176: dh_code_same (pinned code bytes with a cached image) */
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */
#if CV_HID_TOLERANT
#include <stdio.h>
/* lab 3 0177c: bounded stderr log of tolerant HID decisions (the JSON evidence rows are capped per component). */
static unsigned cv_tolerant_log_count;
#define CV_TOL_LOG(...) do { if (__atomic_fetch_add(&cv_tolerant_log_count, 1, __ATOMIC_RELAXED) < 256) { \
    fprintf(stderr, "frostline-hid-tolerant " __VA_ARGS__); fputc('\n', stderr); } } while (0)
#endif

@class BKSHIDEventDeliveryRuleChangeTransaction, _BKSHIDEventDeferringRuleIdentity;
@class BKSHIDEventDescriptor, BKSHIDEventSenderDescriptor, BKSHIDEventKeyCommand;
/* These are the exact pinned protocol ABIs, not implementations of Apple
 * classes. Genuine BSObjCProtocol receives the genuine BKS runtime protocols. */
@protocol CVHIDDeliveryServerABI
- (oneway void)submitRuleChanges:(BKSHIDEventDeliveryRuleChangeTransaction *)transaction;
- (NSString *)deliveryGraphDescription;
- (NSString *)deliveryChainsDescription;
- (NSString *)connectionDescriptionForDeferringRuleIdentity:(_BKSHIDEventDeferringRuleIdentity *)identity;
- (NSString *)resolutionDescriptionForEventDescriptor:(BKSHIDEventDescriptor *)event
                                   senderDescriptor:(BKSHIDEventSenderDescriptor *)sender;
- (NSString *)resolutionDescriptionForKeyCommand:(BKSHIDEventKeyCommand *)command
                              senderDescriptor:(BKSHIDEventSenderDescriptor *)sender;
- (BOOL)authenticationMessage:(id)message matchesDeferringNamespacePredicate:(id)predicate;   /* builds 24B8117 and 24C64 only */
@end
@interface NSObject (CVHIDPinnedAPI)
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
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
- (void)setInterruptionHandler:(void (^)(id connection))block;
- (void)invalidate;
@end

_Static_assert(sizeof(audit_token_t)==32, "complete kernel identity");
static NSString *const hashes[] = {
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
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("hid-delivery.bs-audit-token", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", 0x88be8, 0x88be8, 32);
DH_CACHE_CODE("hid-delivery.bs-service-connection", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x168d8, 0x168d8, 32);
DH_CACHE_CODE("hid-delivery.bks-delivery-manager", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", 0x53554, 0x53554, 32);
static BOOL methodOrigin(Class cls, SEL sel, BOOL isClass, uintptr_t offset, NSString *path) {
    Method m=isClass?class_getClassMethod(cls,sel):class_getInstanceMethod(cls,sel);
    IMP imp=m?method_getImplementation(m):NULL;Dl_info a={0},b={0};
    if(!imp || !dladdr((const void *)imp,&a) || !dladdr((__bridge const void *)cls,&b) ||
       !a.dli_fname || a.dli_fbase!=b.dli_fbase ||
       (uintptr_t)imp-(uintptr_t)a.dli_fbase!=fl_cached_offset(a.dli_fbase,offset))return NO;
    NSString *expected=cls==objc_getClass("BSAuditToken")?hashes[0]:
        cls==objc_getClass("BKSHIDEventDeliveryManager")?hashes[2]:hashes[1];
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
static NSData *peerAudit(id connection) {
    if(!signature(connection,@selector(remoteProcess),"@16@0:8"))return nil;
    id process=[connection remoteProcess];
    if(!signature(process,@selector(auditToken),"@16@0:8"))return nil;
    id audit=[process auditToken];
    if(![audit isKindOfClass:objc_getClass("BSAuditToken")] ||
       !signature(audit,@selector(realToken),"{?=[8I]}16@0:8"))return nil;
    audit_token_t token=[audit realToken];return [NSData dataWithBytes:&token length:sizeof(token)];
}

@interface CVHIDDeliveryRefusal : NSObject <CVHIDDeliveryServerABI> {
    struct cv_hid_delivery_inputs _in;
    NSArray<NSString *> *_paths;
    id _providerOwner, _connection, _queue;
    NSData *_audit;
    /* Authoritative applied-policy observations. This refusal-only Manager
     * has no apply path: initialize once, never add incoming inspected rules.
     * Nonempty/unqualified state is unsupported, never replaced with empty. */
    NSSet *_policyObservations;
    NSData *_policyObservationAudit;
    uint64_t _policyObservationGeneration;
    /* Per-client PENDING deferring category: the actual immutable rule objects
     * and their complete validated records. Not observations, not routing,
     * not resolution; replaced only by a fully valid category snapshot and
     * retired with this connection. */
    NSArray *_pendingDeferringRules;
    NSArray<NSDictionary *> *_pendingDeferringRecords;
    uint64_t _registrationSequence;
    audit_token_t _child;
    uint64_t _generation;
    BOOL _loaded, _closed, _reserved;
    unsigned _events;
}
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)inputs;
- (void)record:(NSDictionary *)record;
- (int)load;
- (int)configure:(id)connection child:(audit_token_t)child;
- (int)readPolicyObservationsForChild:(audit_token_t)child generation:(uint64_t)generation
                            snapshot:(NSSet *__strong *)out;
- (void)close;
- (int)reopen;   /* lab 4 L4-0141 */
@end
@implementation CVHIDDeliveryRefusal
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)in {
    self=[super init];if(self){_in=*in;
        _paths=@[@(in->base_board_path),@(in->board_services_path),@(in->back_board_services_path)];
        _providerOwner=(__bridge id)in->retained_provider_owner;
        _policyObservations=[[NSSet alloc] init];
    }return self;
}
- (void)record:(NSDictionary *)details {
    @synchronized(self){if(_events++>=24)return;}
    NSMutableDictionary *r=[details mutableCopy];
    [r addEntriesFromDictionary:@{@"scope":_in.copy_host_binding?@"owned-hid-delivery-pending-registration":@"owned-hid-delivery-transport-refusal",
        @"hid_delivery_implemented":@NO,@"rules_applied":@NO,@"actual_input":@NO,@"ui_passed":@NO}];
    NSData *json=[NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:NULL];
    if(json && json.length<=8192)_in.record_json(_in.owner,json.bytes,json.length);
}
- (int)load {
    @synchronized(self){if(_closed || _loaded)return EALREADY;}
    /* All three are authenticated before any explicit load. dlopen handles
     * stay until finite provider exit, as in the existing UIS listener. */
    for(unsigned i=0;i<3;i++){int e=hashFile(_paths[i],hashes[i]);if(e)return e;}
    const char *names[]={"BSAuditToken","BSServiceConnection","BKSHIDEventDeliveryManager"};
    const SEL sels[]={@selector(realToken),@selector(currentContext),@selector(_initWithConnectionFactory:forTesting:)};
    const uintptr_t offsets[]={0x88be8,0x168d8,0x53554};
    for(unsigned i=0;i<3;i++){
        void *h=dlopen(_paths[i].fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);if(!h)return ENOENT;
        NSString *symbol=[@"OBJC_CLASS_$_" stringByAppendingString:@(names[i])];
        Class c=(__bridge Class)dlsym(h,symbol.UTF8String);
        if(!c || c!=objc_getClass(names[i]) || !methodOrigin(c,sels[i],i==1,offsets[i],_paths[i]))return EPROTO;
    }
    Protocol *server=NSProtocolFromString(@"BKSHIDEventDeliveryManagerServerInterface");
    Protocol *client=NSProtocolFromString(@"BKSHIDEventDeliveryManagerClientInterface");
    const char *selectors[]={"submitRuleChanges:","deliveryGraphDescription","deliveryChainsDescription",
        "connectionDescriptionForDeferringRuleIdentity:","resolutionDescriptionForEventDescriptor:senderDescriptor:",
        "resolutionDescriptionForKeyCommand:senderDescriptor:"};
    const char *types[]={"Vv24@0:8@16","@16@0:8","@16@0:8","@24@0:8@16","@32@0:8@16@24","@32@0:8@16@24"};
    if(!server || !client)return ENOSYS;
    for(unsigned i=0;i<6;i++){
        struct objc_method_description m=protocol_getMethodDescription(server,sel_registerName(selectors[i]),YES,YES);
        if(!m.types || strcmp(m.types,types[i]))return EPROTO;
    }
    unsigned count=0;struct objc_method_description *methods=protocol_copyMethodDescriptionList(server,YES,YES,&count);
    free(methods);
    /* 24B8117 and 24C64 have these six and one more (READ, the same in both): six, or exactly those seven */
    struct objc_method_description match=protocol_getMethodDescription(server,
        @selector(authenticationMessage:matchesDeferringNamespacePredicate:),YES,YES);
    if(count!=6 && !(count==7 && match.types && !strcmp(match.types,"B32@0:8@16@24")))return EPROTO;
    methods=protocol_copyMethodDescriptionList(client,YES,YES,&count);free(methods);if(count)return EPROTO;
    Class bs=objc_getClass("BSServiceConnection"),iface=objc_getClass("BSMutableServiceInterface");
    if(!signature(bs,@selector(currentContext),"@16@0:8") ||
       !signature(iface,@selector(interfaceWithIdentifier:),"@24@0:8@16") ||
       !signature(objc_getClass("BSObjCProtocol"),@selector(protocolForProtocol:),"@24@0:8@16") ||
       !signature(objc_getClass("BSServiceDispatchQueue"),@selector(queueWithName:),"@24@0:8@16"))return EPROTO;
    @synchronized(self){if(_closed)return ECANCELED;_loaded=YES;}
    [self record:@{@"event":@"hid-pinned-protocols-loaded",@"server_selectors":@6,@"client_selectors":@0}];return 0;
}
- (int)configure:(id)connection child:(audit_token_t)child {
    @synchronized(self){if(_closed || !_loaded || _reserved)return EALREADY;_reserved=YES;}
    uint64_t generation=0;int e=_in.read_live_lease(_in.owner,&child,&generation);
    NSData *audit=[NSData dataWithBytes:&child length:sizeof(child)];
    if(e || !generation || !child.val[5] || !child.val[7] ||
       ![connection isKindOfClass:objc_getClass("BSServiceConnection")] ||
       ![peerAudit(connection) isEqual:audit] ||
       !signature(connection,@selector(configureConnection:),"v24@0:8@?16") ||
       !signature(connection,@selector(activate),"v16@0:8") ||
       !signature(connection,@selector(invalidate),"v16@0:8"))return e?:EACCES;
    id interface=[objc_getClass("BSMutableServiceInterface") interfaceWithIdentifier:@"BKHIDEventDeliveryManager"];
    if(!signature(interface,@selector(setServer:),"v24@0:8@16") ||
       !signature(interface,@selector(setClient:),"v24@0:8@16") ||
       !signature(interface,@selector(setClientMessagingExpectation:),"v24@0:8q16"))return EPROTO;
    [interface setServer:[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSHIDEventDeliveryManagerServerInterface")]];
    [interface setClient:[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSHIDEventDeliveryManagerClientInterface")]];
    [interface setClientMessagingExpectation:1];
    id queue=[objc_getClass("BSServiceDispatchQueue") queueWithName:@"owned-hid-delivery-refusal"];
    if(!queue)return ENOMEM;
    @synchronized(self){if(_closed)return ECANCELED;_child=child;_audit=audit;_generation=generation;_queue=queue;_connection=connection;}
    __weak CVHIDDeliveryRefusal *weakSelf=self;__block BOOL configured=NO;
    [connection configureConnection:^(id c){
        if(!signature(c,@selector(setInterface:),"v24@0:8@16") ||
           !signature(c,@selector(setInterfaceTarget:),"v24@0:8@16") ||
           !signature(c,@selector(setQueue:),"v24@0:8@16") ||
           !signature(c,@selector(setInterruptionHandler:),"v24@0:8@?16") ||
           !signature(c,@selector(setInvalidationHandler:),"v24@0:8@?16"))return;
        [c setInterface:interface];[c setInterfaceTarget:self];[c setQueue:queue];
#if CV_HID_TOLERANT
        [c setInterruptionHandler:^(id ignored){(void)ignored;CV_TOL_LOG("manager-peer-interrupted");[weakSelf close];}];
        [c setInvalidationHandler:^(id ignored){(void)ignored;CV_TOL_LOG("manager-peer-invalidated");[weakSelf close];}];configured=YES;
#else
        [c setInterruptionHandler:^(id ignored){(void)ignored;[weakSelf close];}];
        [c setInvalidationHandler:^(id ignored){(void)ignored;[weakSelf close];}];configured=YES;
#endif
    }];
    uint64_t after=0;e=_in.read_live_lease(_in.owner,&child,&after);
    if(!configured || e || after!=generation){[self close];return e?:ESTALE;}
    [self record:@{@"event":@"hid-connection-configured",@"generation":@(generation),
        @"full_audit_matched":@YES,@"activation_owned_by_listener":@YES,
        @"client_messaging_expectation":@1,@"semantic_registration_reply_required":@NO}];return 0;
}
- (int)readPolicyObservationsForChild:(audit_token_t)child generation:(uint64_t)generation
                            snapshot:(NSSet *__strong *)out {
    *out=nil;
    if(!generation || !child.val[5] || !child.val[7])return EINVAL;
    uint64_t live=0;int e=_in.read_live_lease(_in.owner,&child,&live);
    if(e)return e;if(live!=generation)return ESTALE;
    NSData *audit=[NSData dataWithBytes:&child length:sizeof(child)];
    NSSet *snapshot;
    @synchronized(self){
        if(_closed || !_loaded)return ECANCELED;
        if(_audit && (![_audit isEqual:audit] || _generation!=generation))return EACCES;
        if(!_policyObservations || ![_policyObservations isKindOfClass:[NSSet class]] ||
           [_policyObservations isKindOfClass:[NSMutableSet class]] || _policyObservations.count)return ENOTSUP;
        if(_policyObservationAudit){
            if(![_policyObservationAudit isEqual:audit] || _policyObservationGeneration!=generation)return ESTALE;
        }else{
            _policyObservationAudit=audit;_policyObservationGeneration=generation;
        }
        snapshot=[_policyObservations copy];
    }
    /* Provider callouts never run under the store lock. The store is immutable
     * for this model; close is the only possible lifetime transition. */
    live=0;e=_in.read_live_lease(_in.owner,&child,&live);
    if(e)return e;if(live!=generation)return ESTALE;
    @synchronized(self){
        if(_closed || !_loaded)return ECANCELED;
        if(![_policyObservationAudit isEqual:audit] || _policyObservationGeneration!=generation ||
           (_audit && (![_audit isEqual:audit] || _generation!=generation)))return ESTALE;
        if(!snapshot || !_policyObservations || _policyObservations.count ||
           [snapshot isKindOfClass:[NSMutableSet class]])return ENOTSUP;
        *out=snapshot;
    }
    return 0;
}
- (void)refuse:(SEL)selector argument:(id)argument {
    audit_token_t child;uint64_t generation;NSData *audit;BOOL closed;
    @synchronized(self){child=_child;generation=_generation;audit=_audit;closed=_closed;}
    uint64_t now=0;int e=closed?ECANCELED:_in.read_live_lease(_in.owner,&child,&now);
    BOOL peer=[peerAudit([objc_getClass("BSServiceConnection") currentContext]) isEqual:audit];
    if(!e && (!peer || now!=generation))e=EACCES;
    /* Observation only, strictly after existing full-audit/live-lease checks.
     * Original refusal/close below always runs, including snapshot failure. */
    if(!e && selector==@selector(submitRuleChanges:)) {
        @try { [self record:@{@"event":@"hid-rule-transaction-snapshot",
            @"snapshot":CVHIDRuleTransactionSnapshot(argument,_paths[2].fileSystemRepresentation)}]; }
        @catch(id ignored) { (void)ignored; } /* Observation cannot bypass refusal. */
    }
    [self record:@{@"event":@"hid-semantic-refused",@"selector":NSStringFromSelector(selector),
        @"errno":@(e?:ENOTSUP),@"generation":@(generation),@"full_audit_matched":@(peer),
        @"argument_class":argument?NSStringFromClass([argument class]):@"nil",
        @"argument_retained_as_delivery_state":@NO,@"semantic_reply_sent":@NO}];
    [self close];
}
/* Pending registration of one complete deferring-category snapshot. Authority
 * is the stored kernel audit, the actual current connection and the live lease
 * generation; payload PIDs, tokens and strings are only compared against those
 * and against the provider's actual owned binding. Callouts run unlocked. */
- (int)registerDeferringCategory:(id)transaction stage:(NSString **)stage {
    audit_token_t child;uint64_t generation;NSData *audit;id connection;BOOL closed;
    @synchronized(self){child=_child;generation=_generation;audit=_audit;connection=_connection;closed=_closed;}
    if(closed){*stage=@"closed";return ECANCELED;}
    if(!audit || !generation || !connection){*stage=@"not-configured";return EACCES;}
    id context=[objc_getClass("BSServiceConnection") currentContext];
    if(context!=connection){*stage=@"current-context-not-manager-connection";return EACCES;}
    if(![peerAudit(context) isEqual:audit]){*stage=@"peer-audit";return EACCES;}
    uint64_t now=0;int e=_in.read_live_lease(_in.owner,&child,&now);
    if(e || now!=generation){*stage=@"live-lease-before";return e?:ESTALE;}
    void *raw=NULL;e=_in.copy_host_binding((__bridge void *)_providerOwner,&child,generation,&raw);
    NSDictionary *binding=raw?(__bridge_transfer NSDictionary *)raw:nil;
    if(e || ![binding isKindOfClass:[NSDictionary class]]){*stage=@"host-binding";return e?:EPROTO;}
    if(![binding[CV_HID_BINDING_GENERATION] isEqual:@(generation)]){*stage=@"host-binding-generation";return ESTALE;}
    NSString *hardware=binding[CV_HID_BINDING_DISPLAY_HARDWARE_IDENTIFIER];
    if(![hardware isKindOfClass:[NSString class]] || !hardware.length){*stage=@"actual-display-hardware-identifier-absent";return ENODEV;}
    NSString *canonical=binding[CV_HID_BINDING_CANONICAL_SCENE_TOKEN];
    if(canonical && ![canonical isKindOfClass:[NSString class]]){*stage=@"canonical-scene-token-type";return EPROTO;}
    NSArray *rules=nil;NSArray<NSDictionary *> *records=nil;
    e=CVHIDDeferringCategoryExtract(transaction,_paths[2].fileSystemRepresentation,(pid_t)child.val[5],&rules,&records,stage);
    if(e)return e;
    NSMutableArray *bound=[NSMutableArray array];
    for(NSDictionary *record in records){
        /* Display: actual retained FBSDisplayConfiguration.hardwareIdentifier. */
        if(![record[@"display_hardware_identifier"] isEqualToString:hardware]){*stage=@"display-hardware-identifier-mismatch";return ENODEV;}
        NSMutableDictionary *m=[record mutableCopy];
        /* Scene: genuine canonical token from the provider's own workspace
         * endpoint + frozen identity. Not proven equal to the client's
         * endpoint representation; any result is recorded, never assumed. */
        BOOL matched=canonical && [canonical isEqualToString:record[@"predicate_scene_token"]];
        m[@"scene_token_binding"]=!canonical?@"canonical-token-unavailable":
            matched?@"matched-genuine-canonical-token":@"mismatched-genuine-canonical-token";
        if(canonical)m[@"canonical_scene_token"]=canonical;
        else m[@"canonical_scene_token_errno"]=binding[CV_HID_BINDING_CANONICAL_SCENE_TOKEN_ERRNO]?:[NSNull null];
        m[@"context_binding"]=@"pending-no-independent-fbs-layer-or-render-server-namespace-proof";
        m[@"state"]=matched?@"accepted-pending":@"accepted-pending-scene-unverified";
        m[@"routed"]=@NO;m[@"resolved"]=@NO;
        [bound addObject:[m copy]];
    }
    now=0;e=_in.read_live_lease(_in.owner,&child,&now);
    if(e || now!=generation){*stage=@"live-lease-after";return e?:ESTALE;}
    NSUInteger previous;uint64_t sequence;
    @synchronized(self){
        if(_closed){*stage=@"closed-before-commit";return ECANCELED;}
        if(_connection!=connection || ![_audit isEqual:audit] || _generation!=generation){*stage=@"identity-changed-before-commit";return ESTALE;}
        previous=_pendingDeferringRecords.count;
        _pendingDeferringRules=[rules copy];_pendingDeferringRecords=[bound copy];sequence=++_registrationSequence;
    }
    [self record:@{@"event":@"hid-deferring-category-registered-pending",@"category":@"deferringRules",
        @"contents_mask":@(CV_REG_DEFERRING_RULES_BIT),@"other_categories":@"unchanged",
        @"sequence":@(sequence),@"replaced_previous_count":@(previous),@"count":@(bound.count),@"rules":bound,
        @"generation":@(generation),@"full_audit_matched":@YES,@"current_context_is_manager_connection":@YES,
        @"policy_observations_changed":@NO,@"client_callbacks_sent":@NO,@"semantic_reply_sent":@NO,
        @"oneway_unanswered":@YES,@"input_routed":@NO,@"rule_resolved":@NO}];
    return 0;
}
- (oneway void)submitRuleChanges:(BKSHIDEventDeliveryRuleChangeTransaction *)transaction {
#if CV_HID_TOLERANT
    if(!_in.copy_host_binding){[self record:@{@"event":@"hid-tolerant-submit-dropped",@"errno":@(ENOTSUP),
        @"connection_kept":@YES}];return;}
#endif
    if(!_in.copy_host_binding){[self refuse:_cmd argument:transaction];return;} /* Oneway: no reply exists. */
    NSString *stage=nil;int e;
    @try{e=[self registerDeferringCategory:transaction stage:&stage];}
    @catch(id ignored){(void)ignored;e=EPROTO;stage=@"registration-exception";}
    if(!e)return; /* Pending only; the genuine oneway submit has no acknowledgement. */
    [self record:@{@"event":@"hid-deferring-registration-refused",@"stage":stage?:@"unknown",@"errno":@(e),
        @"partial_replacement":@NO}];
#if CV_HID_TOLERANT
    /* lab 3 0177: backboardd never drops a client for a rule submission it cannot
     * apply. The submit is oneway (no reply exists), so the tolerant Manager
     * leaves this transaction unapplied and keeps the connection: invalidating it
     * makes BackBoardServices call exit() (BKS +0x5b188). */
    [self record:@{@"event":@"hid-tolerant-submit-dropped",@"errno":@(e),@"connection_kept":@YES}];
    CV_TOL_LOG("manager-submit-dropped errno=%d stage=%s", e, stage.UTF8String ?: "-");
#else
    [self refuse:_cmd argument:transaction];
#endif
}
/* An authentication message is signed by the event system's own server. This provider signs none, so none is ever a match. */
- (BOOL)authenticationMessage:(id)message matchesDeferringNamespacePredicate:(id)predicate {
    (void)message;(void)predicate;return NO;
}
#if CV_HID_TOLERANT
/* lab 3 0177: diagnostic description queries answer an empty description and
 * keep the connection (backboardd answers them; an exception or invalidation is fatal to BKS). */
- (NSString *)tolerantQuery:(SEL)sel {
    [self record:@{@"event":@"hid-tolerant-query-empty",@"selector":NSStringFromSelector(sel),@"connection_kept":@YES}];
    return @"";
}
- (NSString *)deliveryGraphDescription {return [self tolerantQuery:_cmd];}
- (NSString *)deliveryChainsDescription {return [self tolerantQuery:_cmd];}
- (NSString *)connectionDescriptionForDeferringRuleIdentity:(_BKSHIDEventDeferringRuleIdentity *)identity {
    (void)identity;return [self tolerantQuery:_cmd];
}
- (NSString *)resolutionDescriptionForEventDescriptor:(BKSHIDEventDescriptor *)event senderDescriptor:(BKSHIDEventSenderDescriptor *)sender {
    (void)event;(void)sender;return [self tolerantQuery:_cmd];
}
- (NSString *)resolutionDescriptionForKeyCommand:(BKSHIDEventKeyCommand *)command senderDescriptor:(BKSHIDEventSenderDescriptor *)sender {
    (void)command;(void)sender;return [self tolerantQuery:_cmd];
}
#else
- (NSException *)queryRefusal:(SEL)sel argument:(id)arg {
    [self refuse:sel argument:arg];
    return [NSException exceptionWithName:@"CVHIDDeliveryUnsupportedSemanticOperation"
        reason:NSStringFromSelector(sel) userInfo:nil];
}
- (NSString *)deliveryGraphDescription {@throw [self queryRefusal:_cmd argument:nil];}
- (NSString *)deliveryChainsDescription {@throw [self queryRefusal:_cmd argument:nil];}
- (NSString *)connectionDescriptionForDeferringRuleIdentity:(_BKSHIDEventDeferringRuleIdentity *)identity {
    @throw [self queryRefusal:_cmd argument:identity];
}
- (NSString *)resolutionDescriptionForEventDescriptor:(BKSHIDEventDescriptor *)event senderDescriptor:(BKSHIDEventSenderDescriptor *)sender {
    (void)sender;@throw [self queryRefusal:_cmd argument:event];
}
- (NSString *)resolutionDescriptionForKeyCommand:(BKSHIDEventKeyCommand *)command senderDescriptor:(BKSHIDEventSenderDescriptor *)sender {
    (void)sender;@throw [self queryRefusal:_cmd argument:command];
}
#endif
/* lab 4 L4-0141 (app-only): the old child's connection (closed by its invalidation, or still open) goes; the next child's
 * configure runs the same lease and audit checks. */
- (int)reopen {
    id connection;
    @synchronized(self){if(!_loaded)return ECANCELED;connection=_connection;_connection=nil;_queue=nil;_closed=NO;_reserved=NO;
        _policyObservations=nil;_policyObservationAudit=nil;_policyObservationGeneration=0;_pendingDeferringRules=nil;
        _pendingDeferringRecords=nil;_audit=nil;_generation=0;memset(&_child,0,sizeof(_child));_events=0;}
    [connection invalidate];
    return 0;
}
- (void)close {
    id connection;NSUInteger retired;
    @synchronized(self){if(_closed)return;_closed=YES;connection=_connection;_connection=nil;_queue=nil;
        _policyObservations=nil;_policyObservationAudit=nil;_policyObservationGeneration=0;
        retired=_pendingDeferringRecords.count;_pendingDeferringRules=nil;_pendingDeferringRecords=nil;}
#if CV_HID_TOLERANT
    /* lab 3 0177c: the bootstrap name stays admitted, so later BKS connections reach the listener (inert) instead of a
     * failed lookup, which BKS also treats as fatal. */
    CV_TOL_LOG("manager-close had_connection=%d pending=%lu", connection!=nil, (unsigned long)retired);
#else
    _in.retire_admission(_in.owner);
#endif
    [connection invalidate];
    [self record:@{@"event":@"hid-admission-retired",@"semantic_reply_sent":@NO,
        @"pending_deferring_rules_retired":@(retired)}];
}
@end

int cv_hid_delivery_create(const struct cv_hid_delivery_inputs *in,void **out) {
    if(!in || !out || !in->read_live_lease || !in->retire_admission || !in->record_json ||
       !in->retained_provider_owner)return EINVAL;
    *out=NULL;
    const char *paths[]={in->base_board_path,in->board_services_path,in->back_board_services_path};
    for(unsigned i=0;i<3;i++)if(!paths[i] || paths[i][0]!='/' || strnlen(paths[i],4097)>4096)return EINVAL;
    @autoreleasepool {
        CVHIDDeliveryRefusal *owner=[[CVHIDDeliveryRefusal alloc] initWithInputs:in];
        for(unsigned i=0;i<3;i++){int e=hashFile(@(paths[i]),hashes[i]);if(e)return e;}
        *out=(__bridge_retained void *)owner;return 0;
    }
}
int cv_hid_delivery_load(void *p) {
    if(!p)return EINVAL;@autoreleasepool {
        @try{return [(__bridge CVHIDDeliveryRefusal *)p load];}
        @catch(NSException *e){[(__bridge CVHIDDeliveryRefusal *)p record:@{@"event":@"hid-load-refused",@"exception":e.name}];return EPROTO;}
    }
}
int cv_hid_delivery_configure(void *p,void *connection,const audit_token_t *child) {
    if(!p || !connection || !child)return EINVAL;@autoreleasepool {
        @try{int e=[(__bridge CVHIDDeliveryRefusal *)p configure:(__bridge id)connection child:*child];
            if(e)cv_hid_delivery_close(p);return e;}
        @catch(NSException *e){[(__bridge CVHIDDeliveryRefusal *)p record:@{@"event":@"hid-configure-refused",@"exception":e.name}];cv_hid_delivery_close(p);return EPROTO;}
    }
}
int cv_hid_delivery_copy_policy_observations(void *p,const audit_token_t *child,
                                            uint64_t generation,void **out) {
    if(!out)return EINVAL;*out=NULL;
    if(!p || !child || !generation)return EINVAL;
    @autoreleasepool {
        @try {
            NSSet *snapshot=nil;
            int e=[(__bridge CVHIDDeliveryRefusal *)p readPolicyObservationsForChild:*child
                generation:generation snapshot:&snapshot];
            if(e)return e;if(!snapshot)return EPROTO;
            *out=(__bridge_retained void *)snapshot;return 0;
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_hid_delivery_reopen(void *p){if(!p)return EINVAL;@autoreleasepool {@try{return [(__bridge CVHIDDeliveryRefusal *)p reopen];}@catch(NSException *e){(void)e;return EPROTO;}}}
void cv_hid_delivery_close(void *p){if(p){@autoreleasepool {[(__bridge CVHIDDeliveryRefusal *)p close];}}}
void cv_hid_delivery_release(void *p){if(p){@autoreleasepool {CVHIDDeliveryRefusal *o=(__bridge_transfer CVHIDDeliveryRefusal *)p;[o close];}}}
