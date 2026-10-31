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

@interface ArmUISOwnedListener : NSObject {
    struct arm_uis_listener_inputs _inputs;
    id _registration, _listener, _activation, _endpoint;
    ArmUISInitializationTarget *_target;
    mach_port_t _sendRight;
    unsigned _events;
    BOOL _accepted, _closed;
}
- (instancetype)initWithInputs:(const struct arm_uis_listener_inputs *)inputs;
- (int)start;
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
    if (self) _inputs = *inputs;
    return self;
}

- (void)record:(NSDictionary *)details {
    @synchronized (self) {
        if (_events++ >= 32) return;
        NSMutableDictionary *record = [details mutableCopy];
        [record addEntriesFromDictionary:@{@"scope": @"owned-anonymous-bs-ui-initialization",
            @"ui_passed": @NO, @"actual_input": @NO, @"foreground_assertion_created": @NO,
            @"rbs_application_identity_created": @NO}];
        NSData *json = [NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:nil];
        if (json && json.length <= 8192) _inputs.record_json(_inputs.owner, json.bytes, json.length);
    }
}

- (void)acceptedConnection:(id)connection {
    @synchronized (self) {
        if (_closed || _accepted) {
            [self record:@{@"event": @"connection-refused", @"reason": @"one-owned-child-bound"}];
            [connection invalidate];
            return;
        }
        audit_token_t expected;
        memset(&expected, 0, sizeof(expected));
        int status = _inputs.read_owned_child_audit(_inputs.owner, &expected);
        if (status) {
            [self record:@{@"event": @"connection-refused", @"reason": @"independent-kernel-audit-unavailable", @"error": @(status)}];
            [connection invalidate];
            return;
        }
        __weak ArmUISOwnedListener *weakSelf = self;
        NSError *error = nil;
        ArmUISInitializationTarget *target = [[ArmUISInitializationTarget alloc]
            initWithOwnedChildAuditToken:expected
            framebufferPixels:CGSizeMake(_inputs.framebuffer_width, _inputs.framebuffer_height)
            scale:_inputs.framebuffer_scale freshProviderNamespace:YES
            evidence:^(NSDictionary *record) { [weakSelf record:record]; } error:&error];
        if (!target || ![target configureAcceptedConnection:connection error:&error]) {
            NSMutableDictionary *refusal = [@{@"event": @"connection-refused", @"reason": error.localizedDescription ?: @"genuine-context-or-connection-unavailable"} mutableCopy];
            id observation = error.userInfo[@"ArmUISDisplayObservation"];
            if ([observation isKindOfClass:[NSDictionary class]]) refusal[@"display_observation"] = observation;
            [self record:refusal];
            [target invalidate];
            [connection invalidate];
            return;
        }
        _target = target;
        _accepted = YES;
        /* Genuine BS activation processes the actual connect/child/proxy
         * messages and invokes our target through its own secure coder. */
        [connection activate];
        [self record:@{@"event": @"owned-bs-connection-activated", @"semantic_scope": @"initialization-configuration-only"}];
    }
}

- (int)start {
    int status = [self loadPinnedFramework:_inputs.board_services_path
        digest:@"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260"
        class:"BSServiceConnectionListener" selector:@selector(listenerWithConfiguration:handler:)
        classMethod:YES offset:0x46cac];
    if (status) return status;
    status = [self loadPinnedFramework:_inputs.uikit_services_path
        digest:@"a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e"
        class:"UISApplicationInitializationContext"
        selector:@selector(initWithMainDisplayContext:launchDisplayContext:deviceContext:persistedSceneIdentifiers:supportAppSceneRequests:)
        classMethod:NO offset:0x13920];
    if (status) return status;
    Class configurationClass = NSClassFromString(@"BSServicesConfiguration");
    Class listenerClass = NSClassFromString(@"BSServiceConnectionListener");
    Class listenerConfigurationClass = NSClassFromString(@"BSServiceConnectionListenerConfiguration");
    if (!configurationClass || !listenerClass || !listenerConfigurationClass) return ENOSYS;
    NSString *domain = @"org.ios-linux-lab.owned-ui-initialization";
    NSString *service = @"com.apple.uis.applicationSupportService";
    NSDictionary *plist = @{domain: @{@"Start": @"ManualSession", @"Multiplexing": @"Default",
                                      @"Services": @{service: @{}}}};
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
    return 0;
}

- (mach_port_t)sendRight { return _sendRight; }

- (void)close {
    @synchronized (self) {
        if (_closed) return;
        _closed = YES;
        [_target invalidate];
        [_listener invalidate];
        [_activation invalidate];
        [_registration invalidate];
        if (MACH_PORT_VALID(_sendRight)) mach_port_deallocate(mach_task_self(), _sendRight);
        _sendRight = MACH_PORT_NULL;
        _target = nil; _listener = nil; _activation = nil; _registration = nil; _endpoint = nil;
    }
}

@end

int arm_uis_listener_start(const struct arm_uis_listener_inputs *inputs,
                           void **owner_out, mach_port_t *send_right_out) {
    if (!inputs || !owner_out || !send_right_out || !inputs->board_services_path ||
        !inputs->uikit_services_path || !inputs->framebuffer_width ||
        !inputs->framebuffer_height || !inputs->framebuffer_scale ||
        !inputs->fresh_provider_namespace || !inputs->read_owned_child_audit ||
        !inputs->copy_listener_port || !inputs->record_json) return EINVAL;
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

void arm_uis_listener_stop(void *opaque) {
    if (!opaque) return;
    @autoreleasepool {
        ArmUISOwnedListener *owner = (__bridge_transfer ArmUISOwnedListener *)opaque;
        [owner close];
    }
}
