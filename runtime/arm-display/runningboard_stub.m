/* lab 3 verdict26 (0184): minimal RunningBoard service (com.apple.runningboard) hosted in DisplayHost.
 *
 * No runningboardd runs under Frostline. Every RunningBoardServices client in an app (UIKit background tasks,
 * +[RBSProcessHandle currentProcess], FrontBoardServices workspaces, CoreData's background-runtime voucher) sees
 * its bootstrap lookup fail (124), so -[UIApplication beginBackgroundTask...] returns UIBackgroundTaskInvalid and
 * CoreData's +[_PFSuspendingBackgroundRuntimeVoucher _beginPowerAssertionNamed:] waits up to 120 s, retried, for an
 * activation notification an already-active app never posts (lab 3 verdict25 gap a3: 19 of 19 Wikipedia hangs).
 *
 * This is an anonymous XPC listener whose listener port display.c admits at the exact name com.apple.runningboard
 * (routine 804/207 lookups, zero handle/instance/target). The wire protocol is RunningBoardServices' own
 * (MEASURED, 23F77 RunningBoardServices disassembly): a request is an XPC dictionary written by RBSXPCCoder with
 * "rbs_selector" = NSStringFromSelector(server method) and up to two arguments "rbs_argument_0"/"rbs_argument_1";
 * a reply carries "return-value" (object or collection) or "__RBSXPCError__" (NSError). Requests and replies are
 * decoded and encoded here with the genuine RBSXPCMessage / RBSXPCCoder classes, so object encodings are Apple's.
 *
 * Semantics (deliberately minimal; Frostline apps are always foreground, never suspended or jetsammed):
 *   handshakeWithRequest:                 RBSHandshakeResponse with a handle for the peer (pid from the audit
 *                                          token; identity = embedded application of the peer's bundle, or a
 *                                          daemon job label for unbundled executables); re-handshake assertions
 *                                          are re-identified one to one.
 *   acquireAssertionWithDescriptor:error: granted: a fresh RBSAssertionIdentifier for the client pid. Nothing is
 *                                          enforced and nothing ever expires.
 *   [void_|async_]invalidateAssertion...  accepted (the grant is forgotten).
 *   statesForPredicate:descriptor:error:  lab 2 C50: the state of every known process (every peer that handshook)
 *                                          the predicate matches. An application (a peer inside an .app bundle) and
 *                                          the asking peer itself: task state running-active, endowment namespace
 *                                          com.apple.frontboard.visibility (visible, foreground); any other daemon:
 *                                          running.
 *   void_subscribeToProcessStateChanges.. lab 2 C50: the peer becomes a state observer. It is sent the states of the
 *                                          applications already known, and each new application's state when that
 *                                          application handshakes (async_observedProcessStatesDidChange:completion:,
 *                                          an NSArray of RBSProcessState, as runningboardd pushes it; the client's
 *                                          monitors filter by their own predicates). Daemons that track foreground
 *                                          apps (locationd's in-use level) depend on this.
 *   lookupHandleForPredicate:             lab 2 C50: the handle of the known process the RBSProcessPredicate matches
 *                                          (the argument was decoded as NSObject before, which always failed).
 *   lookupHandleForKey:                   the peer's handle.
 *   infoPlistResultForInstance:forKeys:   lab 2 C50: RBSProcessInfoPlistResult whose value is the requested keys of
 *                                          the instance's bundle Info.plist (pid from the instance identifier).
 *   anything else                         an NSError reply (or nothing for async_), logged by name.
 * Bounded logging: the first 64 requests and then every power of two, per method name totals at exit points.
 * Opt-in: run.py --runningboard-stub (env LINUX_DISPLAY_RUNNINGBOARD_STUB=1, ARM_RUNNINGBOARD_STUB). */
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <dlfcn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

extern int proc_pidpath(int pid, void *buffer, uint32_t buffersize);
/* Exported by the simulator's libxpc; the iOS SDK headers mark them unavailable or private. */
extern bool xpc_dictionary_expects_reply(xpc_object_t);
extern pid_t rb_peer_pid(xpc_connection_t) __asm__("_xpc_connection_get_pid");
#define RB_PATH_MAX 4096
#define RB_LOG(...) fprintf(stderr, "linux-display runningboard " __VA_ARGS__)
#define RB_MAX_PEERS 256

static dispatch_queue_t rb_queue;
static xpc_connection_t rb_listener;
static _Atomic unsigned long rb_requests, rb_granted, rb_invalidated, rb_errors, rb_peers;
static NSMutableDictionary<NSString *, NSNumber *> *rb_counts;
static NSMutableDictionary<NSNumber *, id> *rb_handles;   /* pid -> RBSProcessHandle (queue-confined) */
static NSMutableArray *rb_live_peers;                       /* keeps accepted peers alive until they close */
static NSMutableDictionary<NSNumber *, NSString *> *rb_app_bundles;   /* lab 2 C50: pid -> bundle id of application peers */
static NSMutableArray *rb_observers;                        /* lab 2 C50: peers subscribed to process state changes */
static _Atomic unsigned long rb_pushes;
static NSMutableDictionary<NSNumber *, id> *rb_bundle_sources;   /* lab 2 C50: pid -> bundle data source (RBSProcessBundle holds it weakly) */

/* lab 2 C50: the bundle data source of an application handle. -[RBSProcessHandle initWithInstance:auditToken:bundleData:...]
 * makes its RBSProcessBundle with +bundleWithDataSource:, which reads exactly these four properties (MEASURED, 23F77
 * disassembly) and encodes them with the handle. Without it an application's bundle had no identifier and no path, and
 * observers discarded its state updates (MEASURED lo13h, locationd: "have a bundle but no path? discarding"). */
@interface FrostlineRBBundleSource : NSObject
@property (nonatomic, copy) NSString *bundleIdentifier;
@property (nonatomic, copy) NSString *bundlePath;
@property (nonatomic, copy) NSString *executablePath;
@property (nonatomic, copy) NSString *extensionPointIdentifier;
@end
@implementation FrostlineRBBundleSource
@end

static id rb_send0(id o, const char *sel) { return o ? ((id (*)(id, SEL))objc_msgSend)(o, sel_registerName(sel)) : nil; }
static id rb_send1(id o, const char *sel, id a) { return o ? ((id (*)(id, SEL, id))objc_msgSend)(o, sel_registerName(sel), a) : nil; }
static BOOL rb_responds(id o, const char *sel) { return o && [o respondsToSelector:sel_registerName(sel)]; }

static int rb_should_log(unsigned long n) { return n <= 64 || !(n & (n - 1)); }

/* Calls a class or instance method with object/integer/struct arguments taken from `args` (NSNull = nil / zero)
 * through its runtime signature, so the stub does not hard-code private ABI details. Returns the object result. */
static id rb_invoke(id target, const char *sel, NSArray *args) {
    SEL s = sel_registerName(sel);
    if (!target || ![target respondsToSelector:s]) return nil;
    NSMethodSignature *sig = [target methodSignatureForSelector:s];
    if (!sig || sig.numberOfArguments != args.count + 2) {
        RB_LOG("invoke-signature-mismatch sel=%s args=%lu\n", sel, (unsigned long)args.count);
        return nil;
    }
    NSInvocation *inv = [NSInvocation invocationWithMethodSignature:sig];
    inv.target = target; inv.selector = s;
    for (NSUInteger i = 0; i < args.count; i++) {
        const char *t = [sig getArgumentTypeAtIndex:i + 2];
        id a = args[i] == (id)[NSNull null] ? nil : args[i];
        NSUInteger size = 0, align = 0; NSGetSizeAndAlignment(t, &size, &align);
        if (t[0] == '@' || t[0] == '#') { __unsafe_unretained id v = a; [inv setArgument:&v atIndex:i + 2]; }
        else {
            unsigned char buf[256] = {0};
            if (size > sizeof(buf)) return nil;
            if (a && [a isKindOfClass:[NSNumber class]]) {
                long long v = [a longLongValue];
                memcpy(buf, &v, size < sizeof(v) ? size : sizeof(v));
            }
            [inv setArgument:buf atIndex:i + 2];
        }
    }
    [inv retainArguments];
    [inv invoke];
    if (sig.methodReturnType[0] != '@') return nil;
    __unsafe_unretained id r = nil; [inv getReturnValue:&r];
    return r;
}

/* The peer's executable: proc_pidpath when it names a bundle, else argv[0] of the Linux process through the vchroot's
 * host view (/Volumes/SystemRoot/proc/<pid>/cmdline, as display.c's pid_owner_match reads /proc). */
static NSString *rb_executable_path(pid_t pid) {
    char path[RB_PATH_MAX] = {0};
    NSString *viaProc = nil;
    if (pid > 0 && proc_pidpath(pid, path, sizeof(path)) > 0) viaProc = [NSString stringWithUTF8String:path];
    if ([viaProc containsString:@".app/"]) return viaProc;
    NSData *cmd = [NSData dataWithContentsOfFile:[NSString stringWithFormat:@"/Volumes/SystemRoot/proc/%d/cmdline", pid]];
    if (cmd.length) {
        NSString *argv0 = [NSString stringWithUTF8String:(const char *)cmd.bytes];  /* NUL-terminated first argument */
        if ([argv0 hasPrefix:@"/"]) {
            NSString *host = [@"/Volumes/SystemRoot" stringByAppendingString:argv0];
            if ([[NSFileManager defaultManager] fileExistsAtPath:host]) return host;
            if ([[NSFileManager defaultManager] fileExistsAtPath:argv0]) return argv0;
        }
    }
    return viaProc;
}

static id rb_identity_for(pid_t pid, NSString **bundleOut) {
    Class identity = objc_getClass("RBSProcessIdentity");
    NSString *exe = rb_executable_path(pid);
    NSString *bundleID = nil;
    for (NSString *p = exe.stringByDeletingLastPathComponent; p.length > 1; p = p.stringByDeletingLastPathComponent) {
        if ([p.pathExtension isEqualToString:@"app"]) { bundleID = [NSBundle bundleWithPath:p].bundleIdentifier; break; }
    }
    if (bundleOut) *bundleOut = bundleID;
    if (bundleID) {
        id r = rb_invoke(identity, "identityForEmbeddedApplicationIdentifier:", @[bundleID]);
        if (r) return r;
    }
    NSString *label = exe.lastPathComponent ?: [NSString stringWithFormat:@"pid-%d", pid];
    return rb_invoke(identity, "identityForDaemonJobLabel:", @[label]);
}

static id rb_handle_for(pid_t pid, xpc_connection_t peer) {
    id cached = rb_handles[@(pid)];
    if (cached) return cached;
    NSString *bundleID = nil;
    id ident = rb_identity_for(pid, &bundleID);
    id pidObj = rb_invoke(objc_getClass("RBSProcessIdentifier"), "identifierWithPid:", @[@(pid)]);
    id instance = rb_invoke(objc_getClass("RBSProcessInstance"), "instanceWithIdentifier:identity:", @[pidObj ?: [NSNull null], ident ?: [NSNull null]]);
    id handle = nil;
    if (instance) {
        id alloc = [objc_getClass("RBSProcessHandle") alloc];
        NSString *exe = rb_executable_path(pid);
        /* the handle requires the peer's audit token (MEASURED l3-360: "Invalid parameter not satisfying: auditToken") */
        id token = peer ? ((id (*)(id, SEL, id))objc_msgSend)((id)objc_getClass("RBSAuditToken"), sel_registerName("tokenFromXPCConnection:"), (id)peer) : nil;
        FrostlineRBBundleSource *source = nil;
        for (NSString *p = exe.stringByDeletingLastPathComponent; bundleID && p.length > 1; p = p.stringByDeletingLastPathComponent) {
            if (![p.pathExtension isEqualToString:@"app"]) continue;
            source = [FrostlineRBBundleSource new];
            source.bundleIdentifier = bundleID; source.bundlePath = p; source.executablePath = exe;
            rb_bundle_sources[@(pid)] = source;
            break;
        }
        if (token)
            handle = rb_invoke(alloc, "initWithInstance:auditToken:bundleData:manageFlags:beforeTranslocationBundlePath:executablePath:cache:",
                               @[instance, token, source ?: (id)[NSNull null], @0, [NSNull null], exe ?: [NSNull null], @NO]);
    }
    RB_LOG("handle pid=%d bundle=%s identity=%s handle=%s\n", pid, bundleID.UTF8String ?: "-",
           [[ident description] UTF8String] ?: "nil", [[handle description] UTF8String] ?: "nil");
    if (handle) rb_handles[@(pid)] = handle;
    if (handle && bundleID) rb_app_bundles[@(pid)] = bundleID;   /* lab 2 C50 */
    return handle;
}

/* visible: running-active + the FrontBoard visibility endowment (an application, which under Frostline is always the
 * foreground app, or the asking peer itself as before C50); otherwise running (a daemon). */
static id rb_state_for(id handle, BOOL visible) {
    id state = rb_invoke(objc_getClass("RBSProcessState"), "stateWithProcess:", @[handle]);
    if (!state) return nil;
    /* RBSTaskState (NSStringFromRBSTaskState, 23F77): 0 unknown, 1 none, 2 running, 3 running-suspended, 4 running-active. */
    if (rb_responds(state, "setTaskState:")) rb_invoke(state, "setTaskState:", @[visible ? @4 : @2]);
    if (visible && rb_responds(state, "setEndowmentNamespaces:"))
        rb_invoke(state, "setEndowmentNamespaces:", @[[NSSet setWithObject:@"com.apple.frontboard.visibility"]]);
    return state;
}

static BOOL rb_predicate_matches(id predicate, id handle) {
    if (!predicate || !handle) return NO;
    static const char *sels[] = {"matchesProcess:", "matchesHandle:"};
    for (unsigned i = 0; i < 2; i++)
        if (rb_responds(predicate, sels[i]))
            return ((BOOL (*)(id, SEL, id))objc_msgSend)(predicate, sel_registerName(sels[i]), handle);
    return NO;
}

static NSError *rb_error(NSString *what) {
    return [NSError errorWithDomain:@"RBSRequestErrorDomain" code:1
                           userInfo:@{NSLocalizedFailureReasonErrorKey: [@"Frostline RunningBoard stub: " stringByAppendingString:what]}];
}

static id rb_arg(id message, Class cls, NSUInteger index) {
    NSError *e = nil;
    if (!cls || !rb_responds(message, "decodeArgumentWithClass:atIndex:allowNil:error:")) return nil;
    id r = ((id (*)(id, SEL, Class, NSUInteger, BOOL, NSError **))objc_msgSend)(message,
             sel_registerName("decodeArgumentWithClass:atIndex:allowNil:error:"), cls, index, YES, &e);
    if (e) RB_LOG("decode-error index=%lu class=%s error=%s\n", (unsigned long)index, class_getName(cls), e.description.UTF8String);
    return r;
}

static void rb_reply(xpc_connection_t peer, xpc_object_t event, id result, NSError *error) {
    if (!xpc_dictionary_expects_reply(event)) return;
    xpc_object_t reply = xpc_dictionary_create_reply(event);
    if (!reply) return;
    id coder = ((id (*)(id, SEL, id))objc_msgSend)((id)objc_getClass("RBSXPCCoder"), sel_registerName("coderWithMessage:"), (id)reply);
    /* -[RBSProcessHandle encodeWithRBSXPCCoder:] writes only its IPC key ("&") unless the encoding thread's dictionary holds
     * RBSProcessHandleFullEncode, as runningboardd's does. A key-only handle makes the client decode it through
     * +[RBSProcessHandle handleForKey:fetchIfNeeded:] -> lookupHandleForKey: -> another key-only handle ... until the stack
     * overflows (MEASURED l3-363 NetNewsWire SIGSEGV, symbolized). */
    NSMutableDictionary *td = [NSThread currentThread].threadDictionary;
    td[@"RBSProcessHandleFullEncode"] = @YES;
    if (error)
        ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName("encodeObject:forKey:"), error, @"__RBSXPCError__");
    else if (result && ([result isKindOfClass:[NSArray class]] || [result isKindOfClass:[NSSet class]]))
        ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName("encodeCollection:forKey:"), result, @"return-value");
    else if (result)
        ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName("encodeObject:forKey:"), result, @"return-value");
    xpc_object_t out = (xpc_object_t)rb_send0(coder, "createMessage");
    [td removeObjectForKey:@"RBSProcessHandleFullEncode"];
    xpc_connection_send_message(peer, out ?: reply);
}

/* lab 2 C50 helpers. */
static id rb_arg_collection(id message, Class collection, Class entry, NSUInteger index) {
    NSError *e = nil;
    if (!collection || !entry || !rb_responds(message, "decodeArgumentCollection:withClass:atIndex:allowNil:error:")) return nil;
    id r = ((id (*)(id, SEL, Class, Class, NSUInteger, BOOL, NSError **))objc_msgSend)(message,
             sel_registerName("decodeArgumentCollection:withClass:atIndex:allowNil:error:"), collection, entry, index, YES, &e);
    return e ? nil : r;
}

/* The states of the known processes `predicate` matches (nil predicate: every application). */
static NSArray *rb_states_matching(id predicate, pid_t asker) {
    NSMutableArray *out = [NSMutableArray array];
    for (NSNumber *pid in rb_handles) {
        id handle = rb_handles[pid];
        BOOL app = rb_app_bundles[pid] != nil;
        if (predicate ? !rb_predicate_matches(predicate, handle) : !app) continue;
        id state = rb_state_for(handle, app || pid.intValue == asker);
        if (state) [out addObject:state];
    }
    return out;
}

/* Sends runningboardd's state-change callout to one observer (no reply expected). RBSXPCMessage's own builder
 * (+messageForMethod:arguments:) is an objc_direct method, so the message is written the way it writes one (MEASURED,
 * 23F77 disassembly): an XPC dictionary through RBSXPCCoder, "rbs_selector" = the selector name, "rbs_argument_0" = the
 * argument through -encodeObject:forKey:. */
static void rb_push_states(xpc_connection_t peer, NSArray *states, const char *why) {
    if (!peer || !states.count) return;
    xpc_object_t dict = xpc_dictionary_create(NULL, NULL, 0);
    id coder = ((id (*)(id, SEL, id))objc_msgSend)((id)objc_getClass("RBSXPCCoder"), sel_registerName("coderWithMessage:"), (id)dict);
    if (!coder) { RB_LOG("state-push-unavailable why=%s\n", why); return; }
    NSMutableDictionary *td = [NSThread currentThread].threadDictionary;
    td[@"RBSProcessHandleFullEncode"] = @YES;   /* full handles, as in rb_reply */
    ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName("encodeObject:forKey:"), states, @"rbs_argument_0");
    ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName("encodeObject:forKey:"),
        @"async_observedProcessStatesDidChange:completion:", @"rbs_selector");
    xpc_object_t out = (xpc_object_t)rb_send0(coder, "createMessage");
    [td removeObjectForKey:@"RBSProcessHandleFullEncode"];
    xpc_connection_send_message(peer, out ?: dict);
    unsigned long n = atomic_fetch_add(&rb_pushes, 1) + 1;
    if (rb_should_log(n))
        RB_LOG("state-push n=%lu observer=%d states=%lu why=%s\n", n, rb_peer_pid(peer), (unsigned long)states.count, why);
}

/* The requested keys of the bundle Info.plist of the process `instance` names. */
static id rb_info_plist_result(id instance, id keys) {
    id identifier = rb_responds(instance, "identifier") ? rb_send0(instance, "identifier") : nil;
    pid_t pid = identifier && rb_responds(identifier, "rbs_pid") ? ((int (*)(id, SEL))objc_msgSend)(identifier, sel_registerName("rbs_pid")) : 0;
    NSString *exe = pid > 0 ? rb_executable_path(pid) : nil;
    NSDictionary *info = nil;
    for (NSString *p = exe.stringByDeletingLastPathComponent; p.length > 1 && !info; p = p.stringByDeletingLastPathComponent)
        if ([p.pathExtension isEqualToString:@"app"] || [p.pathExtension isEqualToString:@"appex"]) info = [NSBundle bundleWithPath:p].infoDictionary;
    NSMutableDictionary *value = [NSMutableDictionary dictionary];
    if ([keys isKindOfClass:[NSArray class]] || [keys isKindOfClass:[NSSet class]]) {
        for (id k in keys) if ([k isKindOfClass:[NSString class]] && info[k]) value[k] = info[k];
    } else if (info) {
        [value addEntriesFromDictionary:info];
    }
    id result = [objc_getClass("RBSProcessInfoPlistResult") new];
    rb_send1(result, "setValue:", value);
    return result;
}

static void rb_handle_message(xpc_connection_t peer, xpc_object_t event) {
    if (xpc_get_type(event) != XPC_TYPE_DICTIONARY) return;
    unsigned long n = atomic_fetch_add(&rb_requests, 1) + 1;
    pid_t pid = rb_peer_pid(peer);
    @autoreleasepool {
        NSString *name = @"?";
        @try {
            id message = ((id (*)(id, SEL, id))objc_msgSend)((id)objc_getClass("RBSXPCMessage"), sel_registerName("messageForXPCMessage:"), (id)event);
            SEL method = message ? ((SEL (*)(id, SEL))objc_msgSend)(message, sel_registerName("method")) : NULL;
            name = method ? NSStringFromSelector(method) : @"(none)";
            if (!method && rb_should_log(n)) {
                char *d = xpc_copy_description(event);
                RB_LOG("no-method n=%lu pid=%d message=%.400s\n", n, pid, d ?: "?");
                free(d);
            }
            rb_counts[name] = @(rb_counts[name].unsignedLongValue + 1);
            id result = nil; NSError *error = nil; NSString *note = @"";
            if ([name isEqualToString:@"handshakeWithRequest:"]) {
                id request = rb_arg(message, objc_getClass("RBSHandshakeRequest"), 0);
                id handle = rb_handle_for(pid, peer);
                id response = [objc_getClass("RBSHandshakeResponse") new];
                rb_send1(response, "setHandle:", handle);
                NSMutableDictionary *ids = [NSMutableDictionary dictionary];
                NSArray *old = rb_responds(request, "assertionDescriptors") ? rb_send0(request, "assertionDescriptors") : nil;
                for (id d in old) {
                    id oldID = rb_responds(d, "identifier") ? rb_send0(d, "identifier") : nil;
                    id newID = rb_invoke(objc_getClass("RBSAssertionIdentifier"), "identifierWithClientPid:", @[@(pid)]);
                    if (oldID && newID) ids[oldID] = newID;
                }
                rb_send1(response, "setAssertionIdentifiersByOldIdentifier:", ids);
                rb_send1(response, "setAssertionErrorsByOldIdentifier:", @{});
                result = response;
                note = [NSString stringWithFormat:@"reacquired=%lu handle=%d", (unsigned long)ids.count, handle != nil];
                if (!handle) { result = nil; error = rb_error(@"no handle for peer"); }
            } else if ([name isEqualToString:@"acquireAssertionWithDescriptor:error:"]) {
                id descriptor = rb_arg(message, objc_getClass("RBSAssertionDescriptor"), 0);
                result = rb_invoke(objc_getClass("RBSAssertionIdentifier"), "identifierWithClientPid:", @[@(pid)]);
                if (!result) error = rb_error(@"identifier");
                atomic_fetch_add(&rb_granted, 1);
                note = [NSString stringWithFormat:@"granted %@", [descriptor description]];
            } else if ([name hasSuffix:@"invalidateAssertionWithIdentifier:"] || [name hasSuffix:@"invalidateAssertionWithIdentifier:error:"]) {
                atomic_fetch_add(&rb_invalidated, 1);
            } else if ([name isEqualToString:@"statesForPredicate:descriptor:error:"]) {
                id predicate = rb_arg(message, objc_getClass("RBSProcessPredicate"), 0);
                rb_handle_for(pid, peer);   /* the peer is known even if it never handshook */
                result = predicate ? rb_states_matching(predicate, pid) : @[];
                note = [NSString stringWithFormat:@"predicate=%@ states=%lu", [predicate description], (unsigned long)[result count]];
            } else if ([name isEqualToString:@"void_subscribeToProcessStateChangesWithConfiguration:error:"]) {
                /* lab 2 C50: the peer observes; it gets the applications already known now, later ones at their handshake */
                if (![rb_observers containsObject:peer]) [rb_observers addObject:peer];
                rb_push_states(peer, rb_states_matching(nil, 0), "subscribe");
                note = [NSString stringWithFormat:@"observers=%lu", (unsigned long)rb_observers.count];
            } else if ([name isEqualToString:@"lookupHandleForPredicate:error:"]) {
                id predicate = rb_arg(message, objc_getClass("RBSProcessPredicate"), 0);
                rb_handle_for(pid, peer);
                id found = nil;
                for (NSNumber *k in rb_handles) if (rb_predicate_matches(predicate, rb_handles[k])) { found = rb_handles[k]; break; }
                if (found) result = found; else error = rb_error(@"no such process");
                note = [NSString stringWithFormat:@"predicate=%@ match=%d", [predicate description], found != nil];
            } else if ([name isEqualToString:@"lookupHandleForKey:error:"]) {
                id handle = rb_handle_for(pid, peer);
                if (handle) result = handle; else error = rb_error(@"no such process");
            } else if ([name isEqualToString:@"infoPlistResultForInstance:forKeys:error:"]) {
                id instance = rb_arg(message, objc_getClass("RBSProcessInstance"), 0);
                id keys = rb_arg_collection(message, [NSArray class], [NSString class], 1) ?: rb_arg_collection(message, [NSSet class], [NSString class], 1);
                result = instance ? rb_info_plist_result(instance, keys) : nil;
                if (!result) error = rb_error(@"no instance");
                note = [NSString stringWithFormat:@"instance=%@ keys=%lu found=%lu", [instance description], (unsigned long)[keys count],
                        (unsigned long)[(NSDictionary *)rb_send0(result, "value") count]];
            } else if ([name isEqualToString:@"limitationsForInstance:error:"]) {
                /* UIKit asks for its own limitations (MEASURED l3-361, Wikipedia); none apply to a foreground app. */
                result = [objc_getClass("RBSProcessLimitations") new];
                if (!result) error = rb_error(@"limitations");
            } else if (!method) {
                /* an empty dictionary (MEASURED l3-361: count = 0, once per connection) gets an empty reply */
            } else if ([name hasPrefix:@"void_"] || [name hasPrefix:@"async_"] || [name isEqualToString:@"subscribeToProcessDeath:error:"]) {
                /* accepted; nothing to return */
            } else {
                error = rb_error([@"unsupported " stringByAppendingString:name]);
                atomic_fetch_add(&rb_errors, 1);
            }
            rb_reply(peer, event, result, error);
            /* lab 2 C50: a new application tells every observer it is running and visible (after its own reply) */
            if ([name isEqualToString:@"handshakeWithRequest:"] && rb_should_log(n))
                RB_LOG("handshake-observers pid=%d app=%s observers=%lu\n", pid, rb_app_bundles[@(pid)].UTF8String ?: "-", (unsigned long)rb_observers.count);
            if ([name isEqualToString:@"handshakeWithRequest:"] && result && rb_app_bundles[@(pid)] && rb_observers.count) {
                id state = rb_state_for(rb_handles[@(pid)], YES);
                for (xpc_connection_t o in [rb_observers copy]) if (o != peer && state) rb_push_states(o, @[state], "app-handshake");
            }
            if (rb_should_log(n))
                RB_LOG("request n=%lu pid=%d method=%s reply=%s %s\n", n, pid, name.UTF8String,
                       error ? "error" : (result ? "value" : "empty"), [note UTF8String] ?: "");
        } @catch (NSException *exception) {
            atomic_fetch_add(&rb_errors, 1);
            RB_LOG("exception n=%lu pid=%d method=%s %s: %s\n", n, pid, name.UTF8String, exception.name.UTF8String, exception.reason.UTF8String);
            @try { rb_reply(peer, event, nil, rb_error(@"exception")); } @catch (NSException *ignored) { (void)ignored; }
        }
    }
}

/* lab 2 C51: bundle identifiers of the application peers (Frostline's foreground apps), for DisplayHost's notification host. */
__attribute__((visibility("default"))) NSArray *cv_runningboard_application_bundles(void) {
    if (!rb_queue) return @[];
    __block NSArray *r = nil;
    dispatch_sync(rb_queue, ^{ r = [rb_app_bundles.allValues copy]; });
    return r ?: @[];
}

/* Starts the listener and returns a send right to its listener port (for the bootstrap). */
int cv_runningboard_stub_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    if (!dlopen("/System/Library/PrivateFrameworks/RunningBoardServices.framework/RunningBoardServices", RTLD_NOW | RTLD_GLOBAL)) {
        RB_LOG("dlopen-failed %s\n", dlerror());
        return ENOENT;
    }
    if (!objc_getClass("RBSXPCMessage") || !objc_getClass("RBSXPCCoder") || !objc_getClass("RBSHandshakeResponse")) return ENOTSUP;
    @autoreleasepool {
        rb_counts = [NSMutableDictionary dictionary];
        rb_handles = [NSMutableDictionary dictionary];
        rb_live_peers = [NSMutableArray array];
        rb_app_bundles = [NSMutableDictionary dictionary];
        rb_observers = [NSMutableArray array];
        rb_bundle_sources = [NSMutableDictionary dictionary];
        Method m = class_getInstanceMethod(objc_getClass("RBSProcessHandle"),
            sel_registerName("initWithInstance:auditToken:bundleData:manageFlags:beforeTranslocationBundlePath:executablePath:cache:"));
        RB_LOG("types handle-init=%s\n", m ? method_getTypeEncoding(m) : "missing");
        rb_queue = dispatch_queue_create("com.rowan.display.runningboard", DISPATCH_QUEUE_SERIAL);
        rb_listener = xpc_connection_create(NULL, rb_queue);
        if (!rb_listener) return ENOMEM;
        xpc_connection_set_event_handler(rb_listener, ^(xpc_object_t event) {
            if (xpc_get_type(event) != XPC_TYPE_CONNECTION) return;
            xpc_connection_t peer = (xpc_connection_t)event;
            unsigned long p = atomic_fetch_add(&rb_peers, 1) + 1;
            if (p > RB_MAX_PEERS) { RB_LOG("peer-refused n=%lu bound=%d\n", p, RB_MAX_PEERS); xpc_connection_cancel(peer); return; }
            [rb_live_peers addObject:peer];
            xpc_connection_set_target_queue(peer, rb_queue);
            xpc_connection_set_event_handler(peer, ^(xpc_object_t message) {
                if (xpc_get_type(message) == XPC_TYPE_ERROR) {
                    if (message == XPC_ERROR_CONNECTION_INVALID) {
                        RB_LOG("peer-closed pid=%d requests=%lu granted=%lu invalidated=%lu errors=%lu\n", rb_peer_pid(peer),
                               rb_requests, rb_granted, rb_invalidated, rb_errors);
                        [rb_live_peers removeObjectIdenticalTo:peer];
                        [rb_observers removeObjectIdenticalTo:peer];   /* lab 2 C50 */
                    }
                    return;
                }
                rb_handle_message(peer, message);
            });
            if (rb_should_log(p)) RB_LOG("peer n=%lu pid=%d\n", p, rb_peer_pid(peer));
            xpc_connection_resume(peer);
        });
        xpc_connection_resume(rb_listener);
        xpc_endpoint_t endpoint = xpc_endpoint_create(rb_listener);
        if (!endpoint) return EIO;
        mach_port_t right = copy_listener_port(endpoint);
        mach_port_type_t type = 0;
        if (!MACH_PORT_VALID(right) || mach_port_type(mach_task_self(), right, &type) || !(type & MACH_PORT_TYPE_SEND)) return EIO;
        *port = right;
        RB_LOG("listening port=%u service=com.apple.runningboard\n", right);
    }
    return 0;
}
