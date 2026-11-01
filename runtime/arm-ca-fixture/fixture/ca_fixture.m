/* Source-only candidate. Native owner must build/run on the pinned Linux lane.
 * This is an independent 32x32 fixture, never Demoapp UI or presentation.
 * No renderInContext/drawViewHierarchy, output-pixel writes, swizzles, raw
 * offsets, service registration, security flags, or native owner machinery.
 * Output bytes are read ONLY through genuine CARenderServer buffer accessors.
 */
#import "ca_fixture_api.h"
#import <CommonCrypto/CommonDigest.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifndef CV_SOURCE_SHA256
#error Native owner must use source_config.py and its pinned build plan
#endif
#ifndef CV_BINDING_SHA256
#error Missing source-only configuration binding
#endif
#define QC_SHA "674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51"
static const size_t W = 32, H = 32;
static unsigned sequence;

static NSString *digest(NSData *data) {
    if (!data || data.length > UINT32_MAX) return nil;
    unsigned char bytes[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, bytes);
    NSMutableString *s = [NSMutableString string];
    for (size_t i = 0; i < sizeof(bytes); ++i) [s appendFormat:@"%02x", bytes[i]];
    return s;
}
static void event(NSString *stage, NSDictionary *details) {
    NSMutableDictionary *d = [@{@"sequence": @(sequence++), @"stage": stage,
        @"scope": @"independent_fixture_not_demoapp_ui",
        @"source_sha256": @CV_SOURCE_SHA256} mutableCopy];
    [d addEntriesFromDictionary:details];
    NSData *j = [NSJSONSerialization dataWithJSONObject:d options:NSJSONWritingSortedKeys error:NULL];
    if (!j || fwrite(j.bytes, 1, j.length, stdout) != j.length || putchar('\n') == EOF || fflush(stdout)) _exit(74);
}
static int refuse(NSString *stage, NSString *reason) {
    event(@"refused", @{@"unpassed_stage": stage, @"reason": reason,
        @"presentation_passed": @NO, @"fixture_passed": @NO});
    return 65;
}
static BOOL methodOK(Class c, const char *selector, const char *encoding, BOOL cls) {
    Method m = cls ? class_getClassMethod(c, sel_registerName(selector)) :
                     class_getInstanceMethod(c, sel_registerName(selector));
    return m && strcmp(method_getTypeEncoding(m), encoding) == 0;
}
static BOOL writeNew(NSString *path, NSData *bytes) {
    int fd = open(path.fileSystemRepresentation, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0) return NO;
    const unsigned char *p = bytes.bytes; size_t left = bytes.length;
    while (left) { ssize_t n = write(fd, p, left); if (n <= 0) { close(fd); return NO; }
        p += n; left -= (size_t)n; }
    return close(fd) == 0;
}
static NSData *readConsumer(CVCAAPI *a, CVRenderBuffer buffer) {
    size_t row = a->rowBytes(buffer), size = a->dataSize(buffer);
    const unsigned char *p = a->data(buffer);
    if (a->width(buffer) != W || a->height(buffer) != H || !p ||
        row < W * 4 || row > 4096 || size < row * H || size > 1024 * 1024) return nil;
    NSMutableData *packed = [NSMutableData dataWithLength:W * H * 4];
    for (size_t y = 0; y < H; ++y)
        memcpy((unsigned char *)packed.mutableBytes + y * W * 4, p + y * row, W * 4);
    return packed;
}
/* Check two disjoint, opaque colored regions in actual bytes. The format is
 * Apple's internal format 1 / MemorySurface fourcc BGRA, statically recovered.
 * Symmetric y coordinates avoid presuming the target's vertical orientation. */
static BOOL matches(NSData *data, BOOL mutated) {
    if (data.length != W * H * 4) return NO;
    const unsigned char *p = data.bytes;
    for (size_t y = 4; y < 28; y += 19) for (size_t x = 4; x < 28; x += 19) {
        const unsigned char *v = p + (y * W + x) * 4;
        unsigned char r = x < 16 ? (mutated ? 0 : 255) : 0;
        unsigned char g = x < 16 ? 0 : 255;
        unsigned char b = x < 16 ? (mutated ? 255 : 0) : 0;
        if (abs(v[0]-b)>2 || abs(v[1]-g)>2 || abs(v[2]-r)>2 || v[3]<253) return NO;
    }
    return YES;
}
static void color(CALayer *layer, CGFloat r, CGFloat g, CGFloat b) {
    CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
    CGFloat components[] = {r,g,b,1};
    CGColorRef c = CGColorCreate(space, components);
    layer.backgroundColor = c;
    CGColorRelease(c); CGColorSpaceRelease(space);
}
static int run(NSString *bindingPath, NSString *prefix) {
    NSData *bindingBytes = [NSData dataWithContentsOfFile:bindingPath];
    if (![[digest(bindingBytes) lowercaseString] isEqualToString:@CV_BINDING_SHA256])
        return refuse(@"configuration", @"binding hash mismatch");
    NSDictionary *binding = [NSJSONSerialization JSONObjectWithData:bindingBytes options:0 error:NULL];
    if (![binding isKindOfClass:NSDictionary.class] ||
        ![binding[@"quartzcore_sha256"] isEqual:@QC_SHA] ||
        ![binding[@"fixture_sha256"] isEqual:@CV_SOURCE_SHA256] ||
        ![binding[@"target"] isEqual:@"arm64-apple-ios15.1-simulator"] ||
        ![binding[@"sdk_version"] isEqual:@"26.5.0"] ||
        ![binding[@"scope"] isEqual:@"fixture_only"]) return refuse(@"configuration", @"wrong pin or scope");
    /* Before loading QuartzCore explicitly: backend selection is launcher-only.
     * Presence is the pinned getenv condition. Never set/unset any CA flag here. */
    if (!getenv("CA_FORCE_LOCAL_SERVER")) return refuse(@"backend_selection", @"fixture launch requires CA_FORCE_LOCAL_SERVER already present");
    event(@"begin", @{@"binding_sha256": @CV_BINDING_SHA256, @"binding": binding});
    void *handle = dlopen("/System/Library/Frameworks/QuartzCore.framework/QuartzCore", RTLD_NOW | RTLD_LOCAL);
    if (!handle) return refuse(@"quartzcore_load", @"dlopen failed; preserve loader stderr");
    CVCAAPI a = {0};
#define LOAD(member, symbol) do { *(void **)(&a.member) = dlsym(handle, symbol); \
    if (!a.member) return refuse(@"exports", @symbol); } while (0)
    LOAD(start,"CARenderServerStart"); LOAD(isRunning,"CARenderServerIsRunning");
    LOAD(serverPort,"CARenderServerGetServerPort"); LOAD(createBuffer,"CARenderServerCreateBuffer");
    LOAD(bufferType,"CARenderServerBufferGetTypeID"); LOAD(width,"CARenderServerGetBufferWidth");
    LOAD(height,"CARenderServerGetBufferHeight"); LOAD(rowBytes,"CARenderServerGetBufferRowBytes");
    LOAD(dataSize,"CARenderServerGetBufferDataSize"); LOAD(data,"CARenderServerGetBufferData");
    LOAD(renderLayer,"CARenderServerRenderLayer");
#undef LOAD
    Dl_info info = {0};
    if (!dladdr((const void *)a.start, &info) || !info.dli_fname)
        return refuse(@"loaded_image_pin", @"dladdr missing QuartzCore path");
    NSString *loaded = [NSString stringWithUTF8String:info.dli_fname];
    if (![digest([NSData dataWithContentsOfFile:loaded]) isEqual:@QC_SHA])
        return refuse(@"loaded_image_pin", @"loaded QuartzCore file differs from pinned image");
    Class ctxClass = NSClassFromString(@"CAContext"), wsClass = NSClassFromString(@"CAWindowServer");
    Class vdClass = NSClassFromString(@"CAWindowServerVirtualDisplay");
    if (!methodOK(ctxClass,"remoteContextWithOptions:","@24@0:8@16",YES) ||
        !methodOK(ctxClass,"contextId","I16@0:8",NO) ||
        !methodOK(ctxClass,"setLayer:","v24@0:8@16",NO) ||
        !methodOK(ctxClass,"invalidate","v16@0:8",NO) ||
        !methodOK(wsClass,"serverWithOptions:","@24@0:8@16",YES) ||
        !methodOK(wsClass,"serverIfRunning","@16@0:8",YES) ||
        !methodOK(wsClass,"addDisplay:","v24@0:8@16",NO) ||
        !methodOK(wsClass,"displays","@16@0:8",NO) ||
        !methodOK(vdClass,"initWithOptions:","@24@0:8@16",NO) ||
        !methodOK(vdClass,"setDisablesUpdates:","v20@0:8B16",NO) ||
        !methodOK(vdClass,"name","@16@0:8",NO)) return refuse(@"objc_abi", @"private method type encoding mismatch");
    event(@"image_and_abi_bound", @{@"quartzcore_path": loaded, @"quartzcore_sha256": @QC_SHA});
    if (a.isRunning() || [(id)wsClass serverIfRunning])
        return refuse(@"exclusive_fixture_process", @"server already running; do not attach to an app or another owner");
    event(@"server_start_enter", @{});
    if (!a.start() || !a.isRunning()) return refuse(@"server_start", @"genuine receiver thread did not start");
    mach_port_t port = a.serverPort(NULL); mach_port_type_t type = 0;
    kern_return_t kr = mach_port_type(mach_task_self(), port, &type);
    if (!MACH_PORT_VALID(port) || kr || !(type & MACH_PORT_TYPE_SEND) || !(type & MACH_PORT_TYPE_RECEIVE))
        return refuse(@"server_port", @"no real in-process receive/send right");
    /* GetServerPort gives +1 SEND in the local branch. Retained until process
     * teardown: never destroy the receive right owned by the genuine server. */
    event(@"server_port_owned", @{@"port": @(port), @"type": @(type), @"send_reference_retained": @YES});
    event(@"window_server_enter", @{});
    CVWindowServer *server = [(id)wsClass serverWithOptions:@{@"local": @YES}];
    if (!server || server.displays.count) return refuse(@"window_server", @"local:true did not yield an empty private display owner");
    event(@"virtual_display_enter", @{});
    CVVirtualDisplay *display = [(CVVirtualDisplay *)[vdClass alloc] initWithOptions:@{
        @"kCAVirtualDisplayWidth": @(W), @"kCAVirtualDisplayHeight": @(H),
        @"kCAVirtualDisplayName": @"defaultDisplay"}];
    if (!display || ![display.name isEqual:@"defaultDisplay"])
        return refuse(@"virtual_display", @"genuine VirtualDisplay/VirtualServer allocation failed");
    /* Fixture-only: stop unsolicited vsync rendering. Explicit render requests
     * still go through the genuine registered RenderDisplayLayer observer.
     * No renderer/security flags are set or cleared. */
    display.disablesUpdates = YES;
    [server addDisplay:display];
    if (![server.displays containsObject:display]) return refuse(@"display_registration", @"display not retained by genuine window server");
    event(@"context_register_enter", @{});
    CVCAContext *context = [(id)ctxClass remoteContextWithOptions:@{}];
    if (!context || !context.contextId) return refuse(@"context_register", @"genuine RegisterClient did not create a context");
    CALayer *root = [CALayer layer], *left = [CALayer layer], *right = [CALayer layer];
    root.frame = CGRectMake(0,0,W,H); root.opaque = YES;
    left.frame = CGRectMake(0,0,16,H); right.frame = CGRectMake(16,0,16,H);
    left.opaque = right.opaque = YES;
    color(root,0,0,0); color(left,1,0,0); color(right,0,1,0);
    [root addSublayer:left]; [root addSublayer:right];
    context.layer = root;
    CVRenderBuffer buffer = a.createBuffer(W,H);
    if (!buffer || CFGetTypeID(buffer) != a.bufferType()) return refuse(@"consumer_buffer", @"genuine Shmem allocation failed");
    /* CreateBuffer returns an owned CF object. Keep buffer, root/context,
     * display/server and framework handle live through both synchronous RPCs.
     * Process exit reclaims them on any refusal; no fake right or surface ID. */
    event(@"consumer_buffer_owned", @{@"context_id": @(context.contextId),
        @"width": @(a.width(buffer)), @"height": @(a.height(buffer)),
        @"row_bytes": @(a.rowBytes(buffer)), @"allocation_bytes": @(a.dataSize(buffer)),
        @"destination": @"CARenderServerBuffer/CA::Render::Shmem",
        @"backend_static_route": @"MemorySurface -> VirtualServer::render_surface -> Server::sw_renderer -> SWContext"});
    NSData *initial = readConsumer(&a,buffer);
    if (!initial) return refuse(@"consumer_buffer", @"invalid genuine allocation/accessor bounds");
    const unsigned char *initialBytes = initial.bytes;
    for (size_t i = 0; i < initial.length; ++i)
        if (initialBytes[i]) return refuse(@"fresh_consumer_buffer", @"new vm_allocate-backed buffer was not zero-filled");
    event(@"fresh_consumer_buffer", @{@"sha256": digest(initial), @"bytes": @(initial.length), @"all_zero": @YES});
    NSData *baseline = nil;
    for (unsigned pass = 0; pass != 2; ++pass) {
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        if (pass) color(left,0,0,1); /* red -> blue; right remains green */
        [CATransaction commit];
        event(@"commit_enter", @{@"pass": @(pass)});
        [CATransaction flush]; /* returned != consumer/completion proof */
        event(@"commit_returned", @{@"pass": @(pass)});
        event(@"consumer_render_enter", @{@"pass": @(pass)});
        BOOL completed = a.renderLayer(port, context.contextId, root, buffer, 0, 0);
        event(@"consumer_render_returned", @{@"pass": @(pass), @"completed": @(completed)});
        if (!completed) return refuse(@"consumer_render", @"genuine synchronous render RPC returned false; trace notification 0x14, MemorySurface, SWContext");
        NSData *actual = readConsumer(&a,buffer);
        if (!matches(actual,pass != 0)) {
            /* Keep the actual bytes of a mismatching pass for diagnosis; the pass still fails. */
            NSString *path = [prefix stringByAppendingFormat:@"-pass%u-mismatch.bgra",pass];
            BOOL written = actual && writeNew(path,actual);
            event(@"consumer_readback_mismatch", @{@"pass": @(pass), @"bytes": @(actual.length),
                @"path": written ? path : [NSNull null], @"sha256": actual ? digest(actual) : [NSNull null],
                @"equals_previous_pass": @(pass && [actual isEqualToData:baseline])});
            return refuse(@"consumer_readback", @"actual BGRA region bytes do not match committed fixture");
        }
        if (pass && [actual isEqualToData:baseline]) return refuse(@"mutation", @"real consumer output did not change");
        NSString *path = [prefix stringByAppendingFormat:@"-pass%u.bgra",pass];
        if (!writeNew(path,actual)) return refuse(@"output", @"refused existing/unwritable byte artifact");
        event(@"consumer_readback", @{@"pass": @(pass), @"path": path,
            @"sha256": digest(actual), @"bytes": @(actual.length), @"region_match": @YES});
        if (!pass) baseline = actual;
    }
    [context invalidate];
    CFRelease(buffer);
    mach_port_deallocate(mach_task_self(), port); /* release only our SEND ref */
    event(@"result", @{@"fixture_passed": @YES, @"presentation_passed": @NO,
        @"backend": @"pinned_memory_target_software_route_requires_owner_trace_confirmation",
        @"remaining": @"normal Demoapp context attachment and actual display surface ownership"});
    /* Do not dlclose or stop shared CA internals. Fresh fixture process ends;
     * genuine server/display threads and remaining rights die with its task. */
    return 0;
}
int main(int argc, char **argv) {
    if (argc != 5 || strcmp(argv[1],"--fixture-only")) return 64;
    @autoreleasepool {
        NSString *binding = [NSString stringWithUTF8String:argv[2]];
        NSString *prefix = [NSString stringWithUTF8String:argv[3]];
        NSString *nonce = [NSString stringWithUTF8String:argv[4]];
        NSCharacterSet *invalid = [[NSCharacterSet characterSetWithCharactersInString:@"0123456789abcdef"] invertedSet];
        if (![binding isAbsolutePath] || ![prefix isAbsolutePath] || nonce.length != 32 ||
            [nonce rangeOfCharacterFromSet:invalid].location != NSNotFound) return 64;
        /* Fresh claim file prevents replay/overwrite and makes the nonce part
         * of every transcript via begin's binding and invocation event. */
        if (!writeNew([prefix stringByAppendingString:@"-claim"], [nonce dataUsingEncoding:NSUTF8StringEncoding])) return 73;
        event(@"invocation", @{@"nonce": nonce, @"output_prefix": prefix});
        alarm(25); /* owner also needs an external deadline for loader hangs */
        @try { return run(binding,prefix); }
        @catch (NSException *e) { return refuse(@"objc_exception", e.name ?: @"unknown"); }
    }
}
