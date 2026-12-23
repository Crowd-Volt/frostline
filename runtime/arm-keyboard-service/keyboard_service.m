#import "keyboard_service.h"
#include "keyboard_store.h"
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
/* Local declarations are compile-time ABI checking only. BS receives the
 * genuine image-owned protocols with their extended collection/block types. */
@protocol CVKeyboardServerABI
- (NSArray *)setObservingUsableKeyboardConnections:(NSNumber *)observes;
@end
@interface NSObject (CVKeyboardPinnedAPI)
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
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("keyboard.bs-audit-token", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", 0x88be8, 0x88be8, 32);
DH_CACHE_CODE("keyboard.bs-service-connection", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x168d8, 0x168d8, 32);
DH_CACHE_CODE("keyboard.bks-keyboard-service", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", 0x2c4c, 0x2c4c, 32);
DH_CACHE_CODE("keyboard.bs-objc-protocol", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", 0x283ac, 0x283ac, 32);
DH_CACHE_CODE("keyboard.bs-service-interface", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x31d6c, 0x31d6c, 32);
DH_CACHE_CODE("keyboard.bs-dispatch-queue", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", 0x28e04, 0x28e04, 32);
DH_CACHE_CODE("keyboard.bks-sender-id", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", 0x4e838, 0x4e838, 32);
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
    for(unsigned i=0;i<1;i++){
        struct objc_method_description m=protocol_getMethodDescription(p,sel_registerName(selectors[i]),YES,YES);
        if(!m.types || strcmp(m.types,types[i]))return NO;
    }
    for(unsigned required=0;required<2;required++)for(unsigned instance=0;instance<2;instance++){
        unsigned count=0;
        struct objc_method_description *ms=protocol_copyMethodDescriptionList(p,required,instance,&count);
        free(ms);if(count!=((required && instance)?1U:0U))return NO;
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

@class CVKeyboardPeer;
@interface CVKeyboardService : NSObject {
@public
    struct cv_hid_delivery_inputs _in;
    struct cv_keyboard_store _store;
    NSArray *_devices; /* Immutable actual owned registry collection. No writers. */
    Class _propertiesClass;
    NSArray<NSString *> *_paths;
    id _providerOwner;
    CVKeyboardPeer *_peers[8];
    BOOL _loaded, _loading, _closed, _storeInitialized;
    unsigned _events;
}
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)inputs;
- (void)record:(NSDictionary *)details;
- (int)load;
- (int)configure:(id)connection child:(audit_token_t)child;
- (void)close;
- (int)reopen;   /* lab 4 L4-0141 */
- (void)forgetPeer:(CVKeyboardPeer *)peer;
@end
@interface CVKeyboardPeer : NSObject <CVKeyboardServerABI> {
    CVKeyboardService *_owner; /* Retains store/provider until connection invalidated. */
    id _connection, _queue;
    audit_token_t _child;
    NSData *_audit;
    uint64_t _generation;
    BOOL _closed, _busy, _observing;
}
- (instancetype)initWithOwner:(CVKeyboardService *)owner connection:(id)connection child:(audit_token_t)child generation:(uint64_t)g;
- (int)configure;
- (int)validate;
- (void)close;
@end
@implementation CVKeyboardService
- (instancetype)initWithInputs:(const struct cv_hid_delivery_inputs *)in {
    self=[super init];if(self){
        _in=*in;_paths=@[@(in->base_board_path),@(in->board_services_path),@(in->back_board_services_path)];
        _providerOwner=(__bridge id)in->retained_provider_owner;
        if(cv_keyboard_store_init(&_store))return nil;_storeInitialized=YES;
        _devices=[[NSArray alloc] initWithObjects:NULL count:0];
    }return self;
}
- (void)dealloc {if(_storeInitialized)cv_keyboard_store_destroy(&_store);}
- (void)record:(NSDictionary *)details {
    @try {
        @synchronized(self){if(_events>=48)return;_events++;}
        NSMutableDictionary *r=[details mutableCopy];
        [r addEntriesFromDictionary:@{@"service":@"BKKeyboardService",@"scope":@"owned-keyboard-registry",
            @"registration_enabled":@NO,@"actual_input":@NO,@"ui_passed":@NO,@"callbacks_sent":@0}];
        NSData *json=[NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:NULL];
        if(json && json.length<=8192)_in.record_json(_in.owner,json.bytes,json.length);
    } @catch(NSException *e){(void)e;}
}
- (int)load {
    @synchronized(self){if(_closed || _loaded || _loading)return EALREADY;_loading=YES;}
    for(unsigned i=0;i<3;i++){int e=hashFile(_paths[i],imageHashes[i]);if(e)return e;}
    /* Handles remain until finite provider exit, as in the current listener.
     * Loading does not instantiate observer, invoke sharedInstance or activate. */
    const char *names[]={"BSAuditToken","BSServiceConnection","BKSHIDKeyboardService"};
    const SEL sels[]={@selector(realToken),@selector(currentContext),@selector(sharedInstance)};
    const char *types[]={"{?=[8I]}16@0:8","@16@0:8","@16@0:8"};
    const uintptr_t offsets[]={0x88be8,0x168d8,0x2c4c};
    for(unsigned i=0;i<3;i++){
        void *h=dlopen(_paths[i].fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);if(!h)return ENOENT;
        NSString *symbol=[@"OBJC_CLASS_$_" stringByAppendingString:@(names[i])];
        Class c=(__bridge Class)dlsym(h,symbol.UTF8String);
        if(!c || c!=objc_getClass(names[i]) ||
           !methodOrigin(c,sels[i],i!=0,types[i],offsets[i],_paths[i],imageHashes[i]))return EPROTO;
    }
    if(!methodOrigin(objc_getClass("BSObjCProtocol"),@selector(protocolForProtocol:),YES,
                     "@24@0:8@16",0x283ac,_paths[0],imageHashes[0]) ||
       !methodOrigin(objc_getClass("BSMutableServiceInterface"),@selector(interfaceWithIdentifier:),YES,
                     "@24@0:8@16",0x31d6c,_paths[1],imageHashes[1]) ||
       !methodOrigin(objc_getClass("BSServiceDispatchQueue"),@selector(queueWithName:),YES,
                     "@24@0:8@16",0x28e04,_paths[1],imageHashes[1]))return EPROTO;
    if(!methodOrigin(objc_getClass("BKSHIDKeyboardDeviceProperties"),@selector(senderID),NO,
        "Q16@0:8",0x4e838,_paths[2],imageHashes[2]))return EPROTO;
    const char *serverSels[]={"setObservingUsableKeyboardConnections:"};
    const char *serverTypes[]={"@24@0:8@16"};
    const char *clientSels[]={"setConnectedKeyboards:withReply:"};
    const char *clientTypes[]={"Vv32@0:8@16@?24"};
    if(!exactProtocol(NSProtocolFromString(@"BKSKeyboardServiceClientToServerIPC"),serverSels,serverTypes) ||
       !exactProtocol(NSProtocolFromString(@"BKSKeyboardServiceServerToClientIPC"),clientSels,clientTypes))return EPROTO;

    _propertiesClass=objc_getClass("BKSHIDKeyboardDeviceProperties");
    @synchronized(self){if(_closed)return ECANCELED;_loaded=YES;_loading=NO;}
    [self record:@{@"event":@"keyboard-protocols-loaded",@"stage":@"load",@"registered_sources":@0}];return 0;
}
- (int)configure:(id)connection child:(audit_token_t)child {
    unsigned slot=8;
    @synchronized(self){if(_closed || !_loaded)return ECANCELED;
        for(unsigned i=0;i<8;i++)if(!_peers[i]){slot=i;break;}}
    if(slot==8)return ENOSPC;
    uint64_t g=0;int e=_in.read_live_lease(_in.owner,&child,&g);if(e || !g)return e?:ESTALE;
    struct cv_keyboard_view view;
    if((e=cv_keyboard_store_read(&_store,child.val,g,&view)))return e;
    CVKeyboardPeer *peer=[[CVKeyboardPeer alloc] initWithOwner:self connection:connection child:child generation:g];
    if(!peer)return ENOMEM;
    @synchronized(self){if(_closed || _peers[slot])e=EBUSY;else _peers[slot]=peer;}
    if(!e)e=[peer configure];
    if(e){[peer close];[self record:@{@"event":@"keyboard-connection-refused",@"stage":@"configure",@"errno":@(e)}];}
    return e;
}
- (void)forgetPeer:(CVKeyboardPeer *)peer {
    __attribute__((objc_precise_lifetime)) CVKeyboardPeer *retired=nil;
    @synchronized(self){for(unsigned i=0;i<8;i++)if(_peers[i]==peer){retired=_peers[i];_peers[i]=nil;break;}}
    (void)retired; /* Release outside the monitor. No Apple callout under it. */
}
/* lab 4 L4-0141 (app-only): the old child's peers close; the owned registry binds to the next child (its first read). */
- (int)reopen {
    __attribute__((objc_precise_lifetime)) CVKeyboardPeer *peers[8];
    @synchronized(self){if(_closed || !_loaded)return ECANCELED;for(unsigned i=0;i<8;i++){peers[i]=_peers[i];_peers[i]=nil;}_events=0;}
    for(unsigned i=0;i<8;i++)[peers[i] close];
    pthread_mutex_lock(&_store.lock);
    int e=_store.closed?ECANCELED:0;
    if(!e){_store.bound=0;_store.generation=0;memset(_store.child,0,sizeof(_store.child));_store.revision++;}
    pthread_mutex_unlock(&_store.lock);
    return e;
}
- (void)close {
    __attribute__((objc_precise_lifetime)) CVKeyboardPeer *peers[8];
    @synchronized(self){if(_closed)return;_closed=YES;
        for(unsigned i=0;i<8;i++){peers[i]=_peers[i];_peers[i]=nil;}}
    cv_keyboard_store_close(&_store);
    for(unsigned i=0;i<8;i++)[peers[i] close];
}
@end
@implementation CVKeyboardPeer
- (instancetype)initWithOwner:(CVKeyboardService *)owner connection:(id)c child:(audit_token_t)a generation:(uint64_t)g {
    self=[super init];if(self){_owner=owner;_connection=c;_child=a;_generation=g;
        _audit=[NSData dataWithBytes:&a length:sizeof(a)];}return self;
}
- (int)validate {
    CVKeyboardService *owner;id connection;BOOL closed;
    @synchronized(self){owner=_owner;connection=_connection;closed=_closed;}
    if(closed || !owner || !connection)return ECANCELED;
    id context=[objc_getClass("BSServiceConnection") currentContext];
    if(context!=connection || ![peerAudit(context) isEqual:_audit])return EACCES;
    uint64_t live=0;int e=owner->_in.read_live_lease(owner->_in.owner,&_child,&live);
    if(e || live!=_generation)return e?:ESTALE;
    @synchronized(self){if(_closed || _connection!=connection)return ECANCELED;}
    return 0;
}
- (int)configure {
    CVKeyboardService *owner;id connection;
    @synchronized(self){if(_closed)return ECANCELED;owner=_owner;connection=_connection;}
    if(!owner || !connection)return ECANCELED;
    if(![peerAudit(connection) isEqual:_audit] ||
       !signature(connection,@selector(configureConnection:),"v24@0:8@?16") ||
       !signature(connection,@selector(activate),"v16@0:8") ||
       !signature(connection,@selector(invalidate),"v16@0:8"))return EACCES;
    uint64_t before=0;int e=owner->_in.read_live_lease(owner->_in.owner,&_child,&before);
    if(e || before!=_generation)return e?:ESTALE;
    id interface=[objc_getClass("BSMutableServiceInterface") interfaceWithIdentifier:@"BKKeyboardService"];
    if(![interface isKindOfClass:objc_getClass("BSMutableServiceInterface")] ||
       !signature(interface,@selector(setServer:),"v24@0:8@16") ||
       !signature(interface,@selector(setClient:),"v24@0:8@16") ||
       !signature(interface,@selector(setClientMessagingExpectation:),"v24@0:8q16") ||
       !signature(interface,@selector(clientMessagingExpectation),"q16@0:8"))return EPROTO;
    id server=[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSKeyboardServiceClientToServerIPC")];
    id client=[objc_getClass("BSObjCProtocol") protocolForProtocol:NSProtocolFromString(@"BKSKeyboardServiceServerToClientIPC")];
    if(!server || !client)return EPROTO;
    [interface setServer:server];[interface setClient:client];
    /* Accepted ManualSession requirement, BoardServices +0x16bb4..16bc4.
     * Genuine initiating keyboard block +0x3100 leaves this implicit. */
    [interface setClientMessagingExpectation:1];
    if([interface clientMessagingExpectation]!=1)return EPROTO;
    id queue=[objc_getClass("BSServiceDispatchQueue") queueWithName:@"owned-keyboard-peer"];
    if(!queue)return ENOMEM;
    @synchronized(self){if(_closed)return ECANCELED;_queue=queue;}
    __weak CVKeyboardPeer *weakSelf=self;__block BOOL configured=NO;
    [connection configureConnection:^(id c){
        if(!signature(c,@selector(setInterface:),"v24@0:8@16") ||
           !signature(c,@selector(setInterfaceTarget:),"v24@0:8@16") ||
           !signature(c,@selector(setQueue:),"v24@0:8@16") ||
           !signature(c,@selector(setInterruptionHandler:),"v24@0:8@?16") ||
           !signature(c,@selector(setInvalidationHandler:),"v24@0:8@?16"))return;
        [c setInterface:interface];[c setInterfaceTarget:self];[c setQueue:queue];
        [c setInterruptionHandler:^(id ignored){(void)ignored;[weakSelf close];}];
        [c setInvalidationHandler:^(id ignored){(void)ignored;[weakSelf close];}];configured=YES;
    }];
    uint64_t after=0;e=owner->_in.read_live_lease(owner->_in.owner,&_child,&after);
    if(!configured || e || after!=_generation || ![peerAudit(connection) isEqual:_audit])return e?:ESTALE;
    @synchronized(self){if(_closed)return ECANCELED;}
    [owner record:@{@"event":@"keyboard-connection-configured",@"stage":@"configure",
        @"generation":@(_generation),@"full_audit_before_after":@YES}];return 0;
}
- (NSArray *)setObservingUsableKeyboardConnections:(NSNumber *)observes {
    CVKeyboardService *owner;int e=0;BOOL enabled=NO;NSArray *snapshot=nil;
    NSString *stage=@"entry";
    @synchronized(self){owner=_owner;if(_closed || _busy)e=ECANCELED;else _busy=YES;}
    @try {
        if(!e){stage=@"context-audit-lease-before";e=[self validate];}
        if(!e){stage=@"typed-number";if(![observes isKindOfClass:[NSNumber class]])e=EINVAL;else enabled=[observes boolValue];}
        struct cv_keyboard_view before={0},after={0};
        if(!e){stage=@"owned-registry-read";e=cv_keyboard_store_read(&owner->_store,_child.val,_generation,&before);}
        if(!e){
            snapshot=[owner->_devices copy];
            if(![snapshot isKindOfClass:[NSArray class]] || [snapshot isKindOfClass:[NSMutableArray class]] ||
               snapshot.count!=before.registered_sources || before.registration_enabled)e=EPROTO;
            for(id device in snapshot)if(![device isKindOfClass:owner->_propertiesClass]){e=EPROTO;break;}
        }
        if(!e){stage=@"context-audit-lease-after";e=[self validate];}
        if(!e)e=cv_keyboard_store_read(&owner->_store,_child.val,_generation,&after);
        if(!e && (before.revision!=after.revision || before.registered_sources!=after.registered_sources))e=ESTALE;
        if(!e){stage=@"subscription-commit";@synchronized(self){if(_closed || !_busy || _owner!=owner)e=ECANCELED;
            else{_observing=enabled;_busy=NO;}}}
        if(!e){
            [owner record:@{@"event":@"keyboard-subscription-committed",@"stage":stage,@"enabled":@(enabled),
                @"audit_words":@[@(_child.val[0]),@(_child.val[1]),@(_child.val[2]),@(_child.val[3]),
                    @(_child.val[4]),@(_child.val[5]),@(_child.val[6]),@(_child.val[7])],
                @"generation":@(_generation),@"registry_revision":@(after.revision),@"registered_sources":@(after.registered_sources),
                @"snapshot_count":@(snapshot.count),@"snapshot_immutable":@YES,@"snapshot_source":@"actual-owned-registry",
                @"full_audit_current_context_live_lease_before_after":@YES,@"wire_reply_observed":@NO}];
            return snapshot;
        }
    } @catch(NSException *exception){(void)exception;e=EPROTO;}
    [owner record:@{@"event":@"keyboard-operation-refused",@"stage":stage,@"errno":@(e?:EPROTO),
        @"semantic_success":@NO,@"connection_invalidated":@YES}];
    [self close];return nil; /* Explicit failure after invalidation, never an empty success substitute. */
}
- (void)close {
    __attribute__((objc_precise_lifetime)) CVKeyboardPeer *keepAlive=self;
    __attribute__((objc_precise_lifetime)) id connection,queue;
    __attribute__((objc_precise_lifetime)) CVKeyboardService *owner;
    @synchronized(self){if(_closed)return;_closed=YES;_observing=NO;_busy=NO;
        connection=_connection;_connection=nil;queue=_queue;_queue=nil;owner=_owner;_owner=nil;}
    @try {[connection invalidate];}@catch(NSException *e){(void)e;}
    (void)queue;(void)keepAlive;
    [owner forgetPeer:self];
    [owner record:@{@"event":@"keyboard-peer-closed",@"stage":@"close"}];
}
@end
int cv_keyboard_service_create(const struct cv_hid_delivery_inputs *in,void **out) {
    if(!out)return EINVAL;*out=NULL;
    if(!in || !in->read_live_lease || !in->record_json || !in->retained_provider_owner)return EINVAL;
    const char *paths[]={in->base_board_path,in->board_services_path,in->back_board_services_path};
    for(unsigned i=0;i<3;i++)if(!paths[i] || paths[i][0]!='/' || strnlen(paths[i],4097)>4096)return EINVAL;
    @autoreleasepool {@try {
        for(unsigned i=0;i<3;i++){int e=hashFile(@(paths[i]),imageHashes[i]);if(e)return e;}
        CVKeyboardService *owner=[[CVKeyboardService alloc] initWithInputs:in];if(!owner)return ENOMEM;
        *out=(__bridge_retained void *)owner;return 0;
    }@catch(NSException *e){(void)e;return EPROTO;}}
}
int cv_keyboard_service_load(void *p) {
    if(!p)return EINVAL;
    @autoreleasepool {@try {int e=[(__bridge CVKeyboardService *)p load];
        if(e){[(__bridge CVKeyboardService *)p record:@{@"event":@"keyboard-load-refused",@"stage":@"load-authenticate",@"errno":@(e)}];cv_keyboard_service_close(p);}return e;}
        @catch(NSException *e){(void)e;
            [(__bridge CVKeyboardService *)p record:@{@"event":@"keyboard-export-refused",@"stage":@"exception-boundary",@"errno":@(EPROTO)}];
            cv_keyboard_service_close(p);return EPROTO;}}
}
int cv_keyboard_service_configure(void *p,void *connection,const audit_token_t *child) {
    if(!p || !connection || !child)return EINVAL;
    @autoreleasepool {@try {return [(__bridge CVKeyboardService *)p configure:(__bridge id)connection child:*child];}
        @catch(NSException *e){(void)e;
            [(__bridge CVKeyboardService *)p record:@{@"event":@"keyboard-export-refused",@"stage":@"exception-boundary",@"errno":@(EPROTO)}];
            cv_keyboard_service_close(p);return EPROTO;}}
}
int cv_keyboard_service_reopen(void *p) {   /* lab 4 L4-0141 */
    if(!p)return EINVAL;
    @autoreleasepool {@try {return [(__bridge CVKeyboardService *)p reopen];}@catch(NSException *e){(void)e;return EPROTO;}}
}
void cv_keyboard_service_close(void *p) {
    if(p){@autoreleasepool {@try {[(__bridge CVKeyboardService *)p close];}@catch(NSException *e){(void)e;}}}
}
void cv_keyboard_service_release(void *p) {
    if(p){@autoreleasepool {CVKeyboardService *owner=(__bridge_transfer CVKeyboardService *)p;
        @try {[owner close];}@catch(NSException *e){(void)e;}}}
}
