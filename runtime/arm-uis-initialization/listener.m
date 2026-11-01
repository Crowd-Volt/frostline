#import "listener.h"
#import "initialization.h"
#include <errno.h>
#include <string.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <CommonCrypto/CommonDigest.h>
#import <objc/runtime.h>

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

/* BSServiceConnectionEndpoint's public read-only accessor, guarded by respondsToSelector. */
@protocol ArmBSEndpointService
- (id)service;
@end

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
    id _frontboardOwner; /* Keeps callback owner alive through all in-flight handlers and close. */
    mach_port_t _sendRight;
    unsigned _events;
    BOOL _accepted, _accepting, _sceneAccepted, _sceneAccepting, _closed;
}
- (instancetype)initWithInputs:(const struct arm_uis_listener_inputs *)inputs;
- (int)start;
- (int)loadUIKitServices;
- (mach_port_t)sendRight;
- (void)close;
@end

@implementation ArmUISOwnedListener

- (int)loadPinnedFramework:(const char *)path digest:(NSString *)expected
                    class:(const char *)className selector:(SEL)selector
               classMethod:(BOOL)classMethod offset:(uintptr_t)offset {
    if (!path || path[0] != '/' || strlen(path) > 4096) return EINVAL;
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
        memcmp((const void *)implementation, code, sizeof(code))) return EPROTO;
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
- (void)acceptedHIDConnection:(id)connection {
    BOOL reserve=NO;
    @synchronized(self){if(!_closed && !_hidAccepted && !_hidAccepting){_hidAccepting=YES;reserve=YES;}}
    if(!reserve){[connection invalidate];return;}
    audit_token_t child={{0}};int e=_inputs.read_owned_child_audit(_inputs.owner,&child);
    @try{if(!e)e=_inputs.hid_configure(_inputs.hid_owner,(__bridge void *)connection,&child);}
    @catch(NSException *ex){e=EPROTO;[self record:@{@"event":@"hid-connection-exception",@"name":ex.name}];}
    @synchronized(self){_hidAccepting=NO;if(_closed && !e)e=ECANCELED;if(!e)_hidAccepted=YES;}
    if(e){_inputs.hid_close(_inputs.hid_owner);[connection invalidate];
        [self record:@{@"event":@"hid-connection-refused",@"errno":@(e)}];return;}
    [connection activate];
    [self record:@{@"event":@"hid-bs-connection-activated",@"semantic_scope":@"transport-only-first-operation-refusal"}];
}
/* Second genuine service listener of the same HID domain. Own reservation and
 * close; same actual child audit and provider lease guards inside its target. */
- (void)acceptedHIDObserverConnection:(id)connection {
    BOOL reserve=NO;
    @synchronized(self){if(!_closed && !_hidObserverAccepted && !_hidObserverAccepting){_hidObserverAccepting=YES;reserve=YES;}}
    if(!reserve){[connection invalidate];return;}
    audit_token_t child={{0}};int e=_inputs.read_owned_child_audit(_inputs.owner,&child);
    @try{if(!e)e=_inputs.hid_observer_configure(_inputs.hid_observer_owner,(__bridge void *)connection,&child);}
    @catch(NSException *ex){e=EPROTO;[self record:@{@"event":@"hid-observer-connection-exception",@"name":ex.name}];}
    @synchronized(self){_hidObserverAccepting=NO;if(_closed && !e)e=ECANCELED;if(!e)_hidObserverAccepted=YES;}
    if(e){_inputs.hid_observer_close(_inputs.hid_observer_owner);[connection invalidate];
        [self record:@{@"event":@"hid-observer-connection-refused",@"errno":@(e)}];return;}
    [connection activate];
    [self record:@{@"event":@"hid-observer-bs-connection-activated",@"service":@"BKHIDEventDeliveryObserver",
        @"semantic_scope":@"transport-only-first-operation-refusal"}];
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
    return [self startHIDListener];
}

- (mach_port_t)sendRight { return _sendRight; }
- (mach_port_t)hidSendRight { return _hidSendRight; }
- (id)sceneEndpoint {
    id listener;@synchronized(self){if(_closed)return nil;listener=_sceneListener;}
    if(!listener || ![listener respondsToSelector:@selector(endpoint)])return nil;
    NSMethodSignature *m=[listener methodSignatureForSelector:@selector(endpoint)];
    if(!m || m.numberOfArguments!=2 || strcmp(m.methodReturnType,"@"))return nil;
    id endpoint=[listener endpoint];
    return [endpoint isKindOfClass:NSClassFromString(@"BSServiceConnectionEndpoint")]?endpoint:nil;
}

- (void)close {
    ArmUISInitializationTarget *target;id listener,sceneListener,activation,registration;
    id hidListener,hidActivation,hidRegistration,hidObserverListener;
    __attribute__((objc_precise_lifetime)) id hidEndpoint;mach_port_t hidPort;
    __attribute__((objc_precise_lifetime)) id hidObserverEndpoint;mach_port_t hidObserverPort;
    __attribute__((objc_precise_lifetime)) id endpoint;mach_port_t port;
    @synchronized(self){
        if(_closed)return;_closed=YES;
        target=_target;listener=_listener;sceneListener=_sceneListener;activation=_activation;registration=_registration;
        endpoint=_endpoint;port=_sendRight;
        hidListener=_hidListener;hidActivation=_hidActivation;hidRegistration=_hidRegistration;
        hidEndpoint=_hidEndpoint;hidPort=_hidSendRight;
        _hidListener=nil;_hidActivation=nil;_hidRegistration=nil;_hidEndpoint=nil;_hidSendRight=MACH_PORT_NULL;
        hidObserverListener=_hidObserverListener;hidObserverEndpoint=_hidObserverEndpoint;hidObserverPort=_hidObserverSendRight;
        _hidObserverListener=nil;_hidObserverEndpoint=nil;_hidObserverSendRight=MACH_PORT_NULL;
        _target=nil;_listener=nil;_sceneListener=nil;_activation=nil;_registration=nil;_endpoint=nil;_sendRight=MACH_PORT_NULL;
    }
    if(_inputs.hid_observer_close)_inputs.hid_observer_close(_inputs.hid_observer_owner);
    if(_inputs.hid_close)_inputs.hid_close(_inputs.hid_owner);
    [hidObserverListener invalidate];[hidListener invalidate];[hidActivation invalidate];[hidRegistration invalidate];
    if(MACH_PORT_VALID(hidObserverPort))mach_port_deallocate(mach_task_self(),hidObserverPort);
    if(MACH_PORT_VALID(hidPort))mach_port_deallocate(mach_task_self(),hidPort);
    (void)hidEndpoint;(void)hidObserverEndpoint;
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
    if((inputs->hid_configure || inputs->hid_close || inputs->hid_owner) &&
       (!inputs->hid_configure || !inputs->hid_close || !inputs->hid_owner || !inputs->frontboard_configure))return EINVAL;
    if((inputs->hid_observer_configure || inputs->hid_observer_close || inputs->hid_observer_owner) &&
       (!inputs->hid_observer_configure || !inputs->hid_observer_close || !inputs->hid_observer_owner ||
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
