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
#include <pthread.h>
#include <unistd.h>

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
static NSDictionary<NSNumber *, NSString *> *rb_app_bundles_copy;   /* rb_app_bundles for other queues, under rb_app_bundles_lock */
static pthread_mutex_t rb_app_bundles_lock = PTHREAD_MUTEX_INITIALIZER;
static void rb_app_bundles_changed(void) {   /* on rb_queue, after each change to rb_app_bundles */
    NSDictionary *now = [rb_app_bundles copy];
    pthread_mutex_lock(&rb_app_bundles_lock);
    NSDictionary *old = rb_app_bundles_copy; rb_app_bundles_copy = now;
    pthread_mutex_unlock(&rb_app_bundles_lock);
    (void)old;   /* released here, outside the lock */
}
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

/* lab 2 C95: extension jobs DisplayHost launched for a launch request: pid -> the request's identity and the extension bundle */
static NSMutableDictionary<NSNumber *, id> *rb_ext_identities;
static NSMutableDictionary<NSNumber *, FrostlineRBBundleSource *> *rb_ext_sources;
static NSMutableDictionary<NSNumber *, NSString *> *rb_ext_viewservice;   /* pid -> its view-service domain name */
/* lab 2 t119: on the UI-test route SpringBoard's accessibility helper (FrostlineSpringBoard, ax_systemwide.m in its SpringBoard
 * role) serves the system alerts DisplayHost draws as SpringBoard's accessibility tree. XCTest finds an application's bundle id
 * and foreground state through RunningBoard (testmanagerd's XCTDProcessMonitor), so that process is named com.apple.springboard
 * here, a visible application, with the runtime's SpringBoard.app as its bundle. LINUX_DISPLAY_SB_ALERT_AX=1 (run.py;
 * FROSTLINE_UITEST_SB_ALERT=0 = off). */
#define RB_SPRINGBOARD_ID @"com.apple.springboard"
#define RB_SPRINGBOARD_PATH @"/System/Library/CoreServices/SpringBoard.app"
static BOOL rb_is_system_app_helper(NSString *exe) {
    const char *on = getenv("LINUX_DISPLAY_SB_ALERT_AX");
    return on && !strcmp(on, "1") && [exe.lastPathComponent isEqualToString:@"FrostlineSpringBoard"];
}
static id rb_identity_for(pid_t pid, NSString **bundleOut) {
    Class identity = objc_getClass("RBSProcessIdentity");
    if (rb_ext_identities[@(pid)]) { if (bundleOut) *bundleOut = nil; return rb_ext_identities[@(pid)]; }   /* lab 2 C95 */
    NSString *exe = rb_executable_path(pid);
    NSString *bundleID = nil;
    for (NSString *p = exe.stringByDeletingLastPathComponent; p.length > 1; p = p.stringByDeletingLastPathComponent) {
        if ([p.pathExtension isEqualToString:@"app"]) { bundleID = [NSBundle bundleWithPath:p].bundleIdentifier; break; }
    }
    if (!bundleID && rb_is_system_app_helper(exe)) bundleID = RB_SPRINGBOARD_ID;   /* lab 2 t119 */
    if (bundleOut) *bundleOut = bundleID;
    if (bundleID) {
        id r = rb_invoke(identity, "identityForEmbeddedApplicationIdentifier:", @[bundleID]);
        if (r) return r;
    }
    NSString *label = exe.lastPathComponent ?: [NSString stringWithFormat:@"pid-%d", pid];
    return rb_invoke(identity, "identityForDaemonJobLabel:", @[label]);
}

/* The audit token of a hosted job that never spoke to this stub: the kernel's own answer for the process a pidfd holds (the core's
 * task-identity-for-pidfd), so it is never one a process gave of itself. nil = no such process, or a core without the call. */
static id rb_job_token(pid_t pid) {
    int (*ask)(int, uint32_t *, uint64_t *) = (int (*)(int, uint32_t *, uint64_t *))dlsym(RTLD_DEFAULT, "__frostline_task_identity_for_pidfd");
    if (!ask) return nil;
    register long x8 __asm__("x8") = 434 /* Linux pidfd_open */, x0 __asm__("x0") = pid, x1 __asm__("x1") = 0;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1) : "memory", "cc");
    int fd = (int)x0; if (fd < 0) return nil;
    audit_token_t token = {{0}}; uint64_t eid = 0;
    int rc = ask(fd, token.val, &eid); close(fd);
    Class c = objc_getClass("RBSAuditToken");
    if (rc || token.val[5] != (uint32_t)pid || ![c respondsToSelector:sel_registerName("tokenFromAuditToken:")]) return nil;
    return ((id (*)(id, SEL, audit_token_t))objc_msgSend)((id)c, sel_registerName("tokenFromAuditToken:"), token);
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
        id token = peer ? ((id (*)(id, SEL, id))objc_msgSend)((id)objc_getClass("RBSAuditToken"), sel_registerName("tokenFromXPCConnection:"), (id)peer) : rb_job_token(pid);
        FrostlineRBBundleSource *source = nil;
        if (rb_ext_sources[@(pid)]) { source = rb_ext_sources[@(pid)]; rb_bundle_sources[@(pid)] = source; }   /* lab 2 C95 */
        for (NSString *p = exe.stringByDeletingLastPathComponent; bundleID && p.length > 1; p = p.stringByDeletingLastPathComponent) {
            if (![p.pathExtension isEqualToString:@"app"]) continue;
            source = [FrostlineRBBundleSource new];
            source.bundleIdentifier = bundleID; source.bundlePath = p; source.executablePath = exe;
            rb_bundle_sources[@(pid)] = source;
            break;
        }
        if (!source && [bundleID isEqualToString:RB_SPRINGBOARD_ID] && rb_is_system_app_helper(exe)) {   /* lab 2 t119 */
            source = [FrostlineRBBundleSource new];
            source.bundleIdentifier = bundleID; source.bundlePath = RB_SPRINGBOARD_PATH; source.executablePath = exe;
            rb_bundle_sources[@(pid)] = source;
            RB_LOG("system-app pid=%d bundle=%s\n", pid, bundleID.UTF8String);
        }
        /* lab 2 t118: a daemon (no .app around its executable) gets the bundle data runningboardd reads from the executable's
         * embedded Info.plist (__TEXT,__info_plist), so RBSProcessBundleIdentifierPredicate "com.apple.chronod" matches it.
         * Without it liveactivitiesd's lookup of chronod failed and it rejected every task for chronod as "process is
         * unavailable" (MEASURED t118 a1). Off: LINUX_DISPLAY_RB_DAEMON_BUNDLE=0. */
        const char *dbOff = getenv("LINUX_DISPLAY_RB_DAEMON_BUNDLE");
        if (!source && !bundleID && exe.length && !(dbOff && !strcmp(dbOff, "0"))) {
            NSDictionary *ip = CFBridgingRelease(CFBundleCopyInfoDictionaryForURL((__bridge CFURLRef)[NSURL fileURLWithPath:exe]));
            NSString *dbid = [ip isKindOfClass:[NSDictionary class]] && [ip[@"CFBundleIdentifier"] isKindOfClass:[NSString class]] ? ip[@"CFBundleIdentifier"] : nil;
            if (dbid.length) {
                source = [FrostlineRBBundleSource new];
                source.bundleIdentifier = dbid; source.executablePath = exe;
                rb_bundle_sources[@(pid)] = source;
                RB_LOG("daemon-bundle pid=%d bundle=%s\n", pid, dbid.UTF8String);
            }
        }
        /* An application is a reported process (manageFlags 2), as runningboardd's own are: +[RBSProcessBKSLegacyPredicate] takes those alone, and
         * with it BKSApplicationStateMonitor looks for an app. Without it every service that asks so was told that the app does not run
         * (MEASURED iOS 26.5, callservicesd: 24 of 24 lookups "no such process"). Off: LINUX_DISPLAY_RB_REPORTED=0. */
        const char *reported = getenv("LINUX_DISPLAY_RB_REPORTED");
        NSNumber *flags = bundleID && source && !(reported && !strcmp(reported, "0")) ? @2 : @0;
        if (token)
            handle = rb_invoke(alloc, "initWithInstance:auditToken:bundleData:manageFlags:beforeTranslocationBundlePath:executablePath:cache:",
                               @[instance, token, source ?: (id)[NSNull null], flags, [NSNull null], exe ?: [NSNull null], @NO]);
    }
    RB_LOG("handle pid=%d bundle=%s identity=%s handle=%s\n", pid, bundleID.UTF8String ?: "-",
           [[ident description] UTF8String] ?: "nil", [[handle description] UTF8String] ?: "nil");
    if (handle) rb_handles[@(pid)] = handle;
    if (handle && bundleID) { rb_app_bundles[@(pid)] = bundleID; rb_app_bundles_changed(); }   /* lab 2 C50 */
    return handle;
}

/* visible: running-active + the FrontBoard visibility endowment (an application, which under Frostline is always the
 * foreground app, or the asking peer itself as before C50); otherwise running (a daemon). */
static NSMutableDictionary *rb_saved_endowments;   /* lab 2 C59d: key -> endowment (saveEndowment:withError:) */
static NSMutableDictionary *rb_pid_endowments;     /* lab 2 C59d: pid -> {namespace: endowment} */
static NSMutableSet<NSNumber *> *rb_backgrounded;   /* lab 2 C106: application pids the host sent to the background (Home) */
static id rb_state_for(id handle, BOOL visible) {
    /* lab 2 C106: a backgrounded application is running without the FrontBoard visibility endowment, as after Home */
    if (visible && rb_backgrounded.count && rb_responds(handle, "pid") &&
        [rb_backgrounded containsObject:@(((int (*)(id, SEL))objc_msgSend)(handle, sel_registerName("pid")))]) visible = NO;
    id state = rb_invoke(objc_getClass("RBSProcessState"), "stateWithProcess:", @[handle]);
    if (!state) return nil;
    /* RBSTaskState (NSStringFromRBSTaskState, 23F77): 0 unknown, 1 none, 2 running, 3 running-suspended, 4 running-active. */
    if (rb_responds(state, "setTaskState:")) rb_invoke(state, "setTaskState:", @[visible ? @4 : @2]);
    if (visible && rb_responds(state, "setEndowmentNamespaces:"))
        rb_invoke(state, "setEndowmentNamespaces:", @[[NSSet setWithObject:@"com.apple.frontboard.visibility"]]);
    /* lab 2 C59d: injected endowments of this process (namespace + info) */
    id hpid = rb_responds(handle, "pid") ? @(((int (*)(id, SEL))objc_msgSend)(handle, sel_registerName("pid"))) : nil;
    NSDictionary *mine = hpid ? rb_pid_endowments[hpid] : nil;
    if (mine.count) {
        NSMutableSet *ns = [NSMutableSet setWithArray:mine.allKeys]; if (visible) [ns addObject:@"com.apple.frontboard.visibility"];
        if (rb_responds(state, "setEndowmentNamespaces:")) rb_invoke(state, "setEndowmentNamespaces:", @[ns]);
        NSMutableSet *infos = [NSMutableSet set];
        Class ic = objc_getClass("RBSProcessEndowmentInfo");
        for (NSString *k in mine) {
            id info = ic ? ((id (*)(id, SEL, id, id, id))objc_msgSend)([ic alloc], sel_registerName("_initWithNamespace:environment:encodedEndowment:"), k, nil, mine[k]) : nil;
            if (info) [infos addObject:info];
        }
        if (infos.count && rb_responds(state, "setEndowmentInfos:")) rb_invoke(state, "setEndowmentInfos:", @[infos]);
    }
    return state;
}

static void rb_push_states(xpc_connection_t peer, NSArray *states, const char *why);
extern int linux_display_job_terminate(long pid, int wait_ms) __attribute__((weak));   /* lab 2 C154 (launcher.c) */
/* lab 2 C154: a process that is gone. runningboardd's observers get its last state (task state 1, "none") and it is forgotten,
 * so statesForPredicate: no longer reports it running (XCTest waits for the target's not-running state after terminate and
 * before relaunching it). Runs on rb_queue. */
static int rb_forget_process(pid_t gone, const char *why) {
    id handle = rb_handles[@(gone)];
    if (!handle) return 0;
    id state = rb_invoke(objc_getClass("RBSProcessState"), "stateWithProcess:", @[handle]);
    if (state && rb_responds(state, "setTaskState:")) rb_invoke(state, "setTaskState:", @[@1]);
    NSUInteger observers = rb_observers.count;
    if (state) for (xpc_connection_t o in [rb_observers copy]) rb_push_states(o, @[state], why);
    [rb_handles removeObjectForKey:@(gone)]; [rb_app_bundles removeObjectForKey:@(gone)]; rb_app_bundles_changed();
    [rb_bundle_sources removeObjectForKey:@(gone)]; [rb_backgrounded removeObject:@(gone)];
    RB_LOG("process-gone pid=%d why=%s observers=%lu\n", gone, why, (unsigned long)observers);
    return 1;
}
__attribute__((visibility("default"))) int cv_runningboard_process_exited(long gone) {   /* lab 2 C154 (launcher.c reaper) */
    if (!rb_queue || gone <= 0) return EAGAIN;
    dispatch_async(rb_queue, ^{ @autoreleasepool { rb_forget_process((pid_t)gone, "exit"); } });
    return 0;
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

extern int linux_display_job_is_daemon(long pid) __attribute__((weak));   /* launcher.c */
extern int linux_display_job_is_view_service(long pid) __attribute__((weak));   /* lab 2 C65b (launcher.c, C64) */
static NSMutableArray *rb_vs_lookups;   /* lab 2 C65b: deferred lookups {peer, event, predicate, pid} */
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
    /* lab 2 C65: extra reply keys a handler set for this reply (executeLaunchRequest's "assertion-identifier") */
    NSDictionary *extra = td[@"FrostlineRBReplyExtra"];
    if (!error) for (NSString *k in extra)   /* lab 2 C67: a dictionary value (the managed endpoints) is encoded as one */
        ((void (*)(id, SEL, id, id))objc_msgSend)(coder, sel_registerName([extra[k] isKindOfClass:[NSDictionary class]] ? "encodeDictionary:forKey:" : "encodeObject:forKey:"), extra[k], k);
    [td removeObjectForKey:@"FrostlineRBReplyExtra"];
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

/* lab 2 C59f helpers */
static NSString *rb_view_service_bundle(pid_t pid) {   /* the bundle id of a peer inside an app that declares SBMachServices */
    NSString *vp = rb_executable_path(pid);
    for (NSString *p = vp; p.length > 1; p = p.stringByDeletingLastPathComponent) {
        if ([p.pathExtension isEqualToString:@"appex"]) return nil;   /* lab 2 C95: an app's extension is not the app's view service */
        if ([p.pathExtension isEqualToString:@"app"]) { NSBundle *b = [NSBundle bundleWithPath:p];
            for (NSString *n in b.infoDictionary[@"SBMachServices"] ?: @[]) if ([n hasPrefix:@"com.apple.uikit.viewservice."]) return b.bundleIdentifier;
            return nil; }
    }
    return nil;
}
static void rb_vs_add_endpoint(id response, pid_t pid) {
    id value = rb_saved_endowments[@"com.apple.frontboard.workspace-service"];
    id e = [value isKindOfClass:[NSDictionary class]] ? value[@"e"] : nil;
    id xe = rb_responds(e, "_endpoint") ? rb_send0(e, "_endpoint") : nil;
    typedef mach_port_t (*copy_fn)(xpc_object_t); copy_fn cp = (copy_fn)dlsym(RTLD_DEFAULT, "xpc_endpoint_copy_listener_port_4sim");
    mach_port_t port = (xe && cp) ? cp((xpc_object_t)xe) : MACH_PORT_NULL;
    typedef xpc_object_t (*send_fn)(mach_port_t); send_fn ms = (send_fn)dlsym(RTLD_DEFAULT, "xpc_mach_send_create");
    id mp = (MACH_PORT_VALID(port) && ms) ? (id)ms(port) : nil;   /* RBSMachEndpoint holds an xpc mach_send (RBSMachPort: "unexpected port type", MEASURED) */
    NSString *mn = [@"com.apple.uikit.viewservice." stringByAppendingString:rb_view_service_bundle(pid) ?: @""];
    id ep = mp ? ((id (*)(id, SEL, id, BOOL, id))objc_msgSend)([objc_getClass("RBSMachEndpoint") alloc], sel_registerName("_initWithName:nonLaunching:port:"), mn, YES, mp) : nil;
    if (ep && rb_responds(response, "setManagedEndpointByLaunchIdentifier:"))
        rb_send1(response, "setManagedEndpointByLaunchIdentifier:", @{@"com.apple.frontboard.workspace-service": ep});
    RB_LOG("view-service-handshake pid=%d name=%s port=%u endpoint=%d\n", pid, mn.UTF8String, port, ep != nil);
}
/* lab 2 C67: the managed endpoints of a view-service launch. A view service runs its own FBWorkspaceDomain listener in its
 * view-service domain (mach name com.apple.uikit.viewservice.<bundle>, service com.apple.frontboard.workspace-service;
 * +[FBSWorkspace startViewServiceDomain]). Its host's FrontBoard connects to that listener through the endpoint runningboardd
 * returns for the launch identifier com.apple.frontboard.workspace-service (+[FBSSceneClientIdentity
 * identityForManagedEndpointOfProcessIdentity:]). Without it the host creates and activates the scene but has no connection to
 * the service, which never gets a scene (MEASURED lab 2 t24vs2: the only workspace handshake the host saw was its own). The
 * endpoint is a send right to the service's reserved view-service name (DisplayHost owns the bootstrap). */
extern int linux_display_reserved_send_right(const char *name, uint32_t *port) __attribute__((weak));   /* display.c */
static NSDictionary *rb_vs_managed_endpoints(id ctx, NSString *bid) {
    NSSet *ids = rb_responds(ctx, "managedEndpointLaunchIdentifiers") ? rb_send0(ctx, "managedEndpointLaunchIdentifiers") : nil;
    if (![ids containsObject:@"com.apple.frontboard.workspace-service"] || !bid.length || !linux_display_reserved_send_right) return nil;
    NSString *mn = [@"com.apple.uikit.viewservice." stringByAppendingString:bid];
    uint32_t port = 0;
    if (linux_display_reserved_send_right(mn.UTF8String, &port)) { RB_LOG("view-service-managed-endpoint name=%s missing\n", mn.UTF8String); return nil; }
    typedef xpc_object_t (*send_fn)(mach_port_t); send_fn ms = (send_fn)dlsym(RTLD_DEFAULT, "xpc_mach_send_create");
    id mp = ms ? (id)ms(port) : nil;
    id ep = mp ? ((id (*)(id, SEL, id, BOOL, id))objc_msgSend)([objc_getClass("RBSMachEndpoint") alloc], sel_registerName("_initWithName:nonLaunching:port:"), mn, YES, mp) : nil;
    RB_LOG("view-service-managed-endpoint name=%s port=%u endpoint=%d\n", mn.UTF8String, port, ep != nil);
    return ep ? @{@"com.apple.frontboard.workspace-service": ep} : nil;
}
static NSMutableArray *rb_vs_pending;   /* {peer, event, response, pid} */
static void rb_vs_answer(const char *why) {
    NSArray *held = [rb_vs_pending copy]; [rb_vs_pending removeAllObjects];
    for (NSDictionary *h in held) {
        pid_t hp = [h[@"pid"] intValue];
        if (rb_saved_endowments[@"com.apple.frontboard.workspace-service"]) rb_vs_add_endpoint(h[@"response"], hp);
        rb_reply((xpc_connection_t)h[@"peer"], (xpc_object_t)h[@"event"], h[@"response"], nil);
        RB_LOG("view-service-handshake-answered pid=%d why=%s\n", hp, why);
    }
}
static void rb_vs_hold(xpc_connection_t peer, xpc_object_t event, id response, pid_t pid) {
    if (!rb_vs_pending) rb_vs_pending = [NSMutableArray array];
    [rb_vs_pending addObject:@{@"peer": (id)peer, @"event": (id)event, @"response": response, @"pid": @(pid)}];
    RB_LOG("view-service-handshake-held pid=%d\n", pid);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC), dispatch_get_current_queue(), ^{ rb_vs_answer("timeout"); });
}

/* lab 2 C65b: answer the deferred lookups of pid */
static void rb_vs_lookup_answer(pid_t pid, const char *why) {
    for (NSDictionary *h in [rb_vs_lookups copy]) {
        pid_t want = [h[@"pid"] intValue]; if (want != pid) continue;
        id handle = rb_handles[@(want)];
        BOOL match = handle && rb_predicate_matches(h[@"predicate"], handle);
        rb_reply((xpc_connection_t)h[@"peer"], (xpc_object_t)h[@"event"], match ? handle : nil, match ? nil : rb_error(@"no such process"));
        [rb_vs_lookups removeObject:h];
        RB_LOG("view-service-lookup-answered pid=%d found=%d why=%s\n", want, match, why);
    }
}
/* The answer to FrontBoard's request for the process of a view service, which DisplayHost may be starting this moment: it is looked for
 * every 100 ms, TRIES times, and then the answer is that there is none. This queue answers every other request of every process too, so it
 * is not held meanwhile. It was: an app on iOS 27.2 with its keyboard up asks for a process that no phone here has (com.apple.InputUI), and again
 * as soon as it is told so (MEASURED 24B8117: 4 times in 14 s, on 26.5 never), and each request of its own stood behind 4 s of looking (the same for
 * a document picker's four, 16 s, before C95). iOS 26.5 goes this way too: each of its view services is waited for here, as long as before, and
 * the queue answers the others meanwhile. A launch of an extension that rb_ext_launch declined is looked up once, as since C95. The answer itself still takes its 4 s: it is what keeps such an app from asking all the time. */
static void rb_vs_launch_answer(xpc_connection_t peer, xpc_object_t event, id ctx, NSString *bid, pid_t pid, int tries) {
    id found = nil;
    for (NSNumber *q in rb_app_bundles) if ([rb_app_bundles[q] isEqualToString:bid]) { found = rb_handles[q]; break; }
    if (!found && tries > 0) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_MSEC), rb_queue, ^{ @autoreleasepool { rb_vs_launch_answer(peer, event, ctx, bid, pid, tries - 1); } });
        return;
    }
    /* lab 2 C65: runningboardd's reply keys (the client builds RBSLaunchResponse from them): the process handle and the
     * launch assertion's identifier (the host's FrontBoard keeps that assertion for the launched process) */
    id aid = found ? rb_invoke(objc_getClass("RBSAssertionIdentifier"), "identifierWithClientPid:", @[@(pid)]) : nil;
    if (found && aid) {
        NSMutableDictionary *extra = [NSMutableDictionary dictionaryWithObject:aid forKey:@"assertion-identifier"];
        NSDictionary *mep = rb_vs_managed_endpoints(ctx, bid);   /* lab 2 C67 */
        if (mep) extra[@"managed-endpoint-by-launch-identifier"] = mep;
        [NSThread currentThread].threadDictionary[@"FrostlineRBReplyExtra"] = extra;
    }
    RB_LOG("view-service-launch-answered pid=%d bundle=%s process=%d\n", pid, bid.UTF8String ?: "none", found && aid);
    rb_reply(peer, event, found && aid ? found : nil, found && aid ? nil : rb_error(@"launch: no such view service process"));
}
/* lab 2 C95: RunningBoard extension launch. pkd / ExtensionKit hosts ask runningboardd to launch an extension
 * (RBSLaunchRequest whose identity is an xpcservice: the document picker's DocumentManagerUICore.Service, PHPicker, QuickLook,
 * an app's share or action extension). runningboardd resolves the extension bundle, starts its executable as a launchd job in
 * the host's domain with the context's environment and Mach services, and replies with the new process's handle, a launch
 * assertion and the context's managed endpoints (send rights to the job's services). Here: the bundle comes from the context
 * (executablePath / bundleIdentifier) or, failing that, from the host app's and the runtime's extension directories; DisplayHost
 * starts it as a hosted job (launcher.c linux_display_job_spawn_extension) with its service names reserved, and the reply is
 * held until the new process handshakes (its handle needs its audit token), at most RB_EXT_WAIT_S. Before C95 every such
 * request was answered with an error after a 4 s poll for a view service of that bundle (MEASURED t35: the document picker
 * presented without its browser after 4.5-5.7 s). LINUX_DISPLAY_EXTENSION_LAUNCH=1|all (run.py FROSTLINE_EXTENSION_LAUNCH,
 * default 1 since lab 2 C97: the extension now runs UIKit and draws, xpc_service_role.m). */
#define RB_EXT_WAIT_S 12
extern long linux_display_job_spawn_extension(const char *, const char *, const char *, const char *, const char *, const char *, size_t, int, long, unsigned long long, int *) __attribute__((weak));
extern int linux_display_job_extension_slot(long) __attribute__((weak));
extern void linux_display_job_set_keyboard(long) __attribute__((weak));
static NSMutableArray *rb_ext_pending;   /* {peer, event, pid, endpoints (launch id -> name), bid, requester} */
/* Immutable after publication on rb_queue. Prewarm scans against its own snapshot. */
static NSDictionary<NSString *, NSString *> *rb_ext_index;
static unsigned long long rb_ext_mono_us(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (unsigned long long)ts.tv_sec * 1000000ULL + (unsigned long long)ts.tv_nsec / 1000ULL; }
static NSString *rb_ext_guest_path(NSString *p) {   /* a simulator path as DisplayHost reaches it, or nil */
    if (!p.length) return nil;
    NSFileManager *fm = [NSFileManager defaultManager];
    if ([p hasPrefix:@"/Volumes/SystemRoot/"] && [fm fileExistsAtPath:p]) return p;
    const char *sr = getenv("SIMULATOR_ROOT");
    if (sr && *sr && ![p hasPrefix:@(sr)]) { NSString *q = [@(sr) stringByAppendingString:p]; if ([fm fileExistsAtPath:q]) return q; }
    return [fm fileExistsAtPath:p] ? p : nil;
}
static void rb_ext_index_dir(NSString *dir, NSMutableDictionary *into) {
    for (NSString *n in [[NSFileManager defaultManager] contentsOfDirectoryAtPath:dir error:nil]) {
        if (![n.pathExtension isEqualToString:@"appex"]) continue;
        NSString *b = [dir stringByAppendingPathComponent:n];
        NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[b stringByAppendingPathComponent:@"Info.plist"]];
        NSString *bid = [info[@"CFBundleIdentifier"] isKindOfClass:[NSString class]] ? info[@"CFBundleIdentifier"] : nil;
        if (bid.length && !into[bid]) into[bid] = b;
    }
}
/* Prefer the host app's extensions. The caller owns its runtime-index reference. */
static NSString *rb_ext_find(NSString *bid, NSString *hostBundle, NSDictionary<NSString *, NSString *> *__strong *runtimeIndex) {
    if (!bid.length) return nil;
    if (hostBundle.length) {
        NSMutableDictionary *app = [NSMutableDictionary dictionary];
        rb_ext_index_dir([hostBundle stringByAppendingPathComponent:@"PlugIns"], app);
        rb_ext_index_dir([hostBundle stringByAppendingPathComponent:@"Extensions"], app);
        if (app[bid]) return app[bid];
    }
    if (!*runtimeIndex) {
        unsigned long long t0 = rb_ext_mono_us();
        NSMutableDictionary *index = [NSMutableDictionary dictionary];
        const char *sr = getenv("SIMULATOR_ROOT");
        NSFileManager *fm = [NSFileManager defaultManager];
        for (NSString *root in sr ? @[@(sr), [@(sr) stringByAppendingString:@"/System/Cryptexes/OS"]] : @[]) {
            rb_ext_index_dir([root stringByAppendingString:@"/System/Library/ExtensionKit/Extensions"], index);
            for (NSString *fw in @[@"/System/Library/Frameworks", @"/System/Library/PrivateFrameworks"]) {
                NSString *d = [root stringByAppendingString:fw];
                for (NSString *n in [fm contentsOfDirectoryAtPath:d error:nil])
                    if ([n.pathExtension isEqualToString:@"framework"]) rb_ext_index_dir([[d stringByAppendingPathComponent:n] stringByAppendingPathComponent:@"PlugIns"], index);
            }
            NSString *apps = [root stringByAppendingString:@"/Applications"];
            for (NSString *n in [fm contentsOfDirectoryAtPath:apps error:nil]) {
                if (![n.pathExtension isEqualToString:@"app"]) continue;
                rb_ext_index_dir([[apps stringByAppendingPathComponent:n] stringByAppendingPathComponent:@"PlugIns"], index);
                rb_ext_index_dir([[apps stringByAppendingPathComponent:n] stringByAppendingPathComponent:@"Extensions"], index);
            }
        }
        *runtimeIndex = [index copy];
        RB_LOG("extension-index entries=%lu ms=%llu\n", (unsigned long)index.count, (rb_ext_mono_us() - t0) / 1000ULL);
    }
    return (*runtimeIndex)[bid];
}
/* launch id -> RBSMachEndpoint (a send right to the reserved name). lab 2 C112: nonLaunching is NO for an extension launch's
 * managed endpoints (BoardServices copies it into the host's endpoint: +[BSServiceConnectionEndpoint
 * endpointOfLaunchIdentifier:fromLaunchResponse:...]; a non-launching endpoint needs assertion attributes on every message, which
 * ExtensionFoundation's connection never sets (its configurator only sets activate-on-resume and fault-on-suspend), so the host
 * trapped: "BSNSXPCTransport.m:600 cannot send to non-launching services without specifying launching attributes", MEASURED t51
 * in fileproviderd). FrontBoard's workspace endpoint keeps YES. LINUX_DISPLAY_EXTENSION_ENDPOINT_NONLAUNCHING=1 = YES for all. */
static BOOL rb_ext_nonlaunching(NSString *lid) {
    const char *nl = getenv("LINUX_DISPLAY_EXTENSION_ENDPOINT_NONLAUNCHING");
    return (nl && !strcmp(nl, "1")) || [lid isEqualToString:@"com.apple.frontboard.workspace-service"];
}
static NSDictionary *rb_ext_endpoints(NSDictionary *names) {
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    typedef xpc_object_t (*send_fn)(mach_port_t); send_fn ms = (send_fn)dlsym(RTLD_DEFAULT, "xpc_mach_send_create");
    for (NSString *lid in names) {
        uint32_t port = 0;
        if (!ms || !linux_display_reserved_send_right || linux_display_reserved_send_right([names[lid] UTF8String], &port)) continue;
        id mp = (id)ms(port);
        id ep = mp ? ((id (*)(id, SEL, id, BOOL, id))objc_msgSend)([objc_getClass("RBSMachEndpoint") alloc], sel_registerName("_initWithName:nonLaunching:port:"), names[lid], rb_ext_nonlaunching(lid), mp) : nil;
        if (ep) out[lid] = ep;
    }
    return out;
}
static void rb_ext_answer(pid_t pid, const char *why) {
    for (NSDictionary *h in [rb_ext_pending copy]) {
        if ([h[@"pid"] intValue] != pid) continue;
        [rb_ext_pending removeObject:h];
        id handle = rb_handles[@(pid)];
        id aid = handle ? rb_invoke(objc_getClass("RBSAssertionIdentifier"), "identifierWithClientPid:", @[h[@"requester"]]) : nil;
        NSDictionary *eps = handle ? rb_ext_endpoints(h[@"endpoints"]) : nil;
        if (handle && aid) {
            NSMutableDictionary *extra = [NSMutableDictionary dictionaryWithObject:aid forKey:@"assertion-identifier"];
            if (eps.count) extra[@"managed-endpoint-by-launch-identifier"] = eps;
            [NSThread currentThread].threadDictionary[@"FrostlineRBReplyExtra"] = extra;
        }
        rb_reply((xpc_connection_t)h[@"peer"], (xpc_object_t)h[@"event"], handle && aid ? handle : nil, handle && aid ? nil : rb_error(@"launch: extension did not start"));
        RB_LOG("extension-launch-answered bundle=%s pid=%d handle=%d endpoints=%lu/%lu why=%s ms=%llu\n", [h[@"bid"] UTF8String], pid, handle != nil,
               (unsigned long)eps.count, (unsigned long)[h[@"endpoints"] count], why, (rb_ext_mono_us() - [h[@"t0"] unsignedLongLongValue]) / 1000ULL);
    }
}
/* lab 2 C95: launchd's attributes of an extension job (routines 711/712: launch_copy_extension_properties_for_pid and the
 * connection's attrs), recorded at its spawn; read from DisplayHost's registry thread, so kept behind their own lock. */
static NSMutableDictionary<NSNumber *, NSDictionary *> *rb_ext_attrs;
__attribute__((visibility("default"))) xpc_object_t cv_runningboard_extension_attrs(long pid) {
    NSDictionary *a = nil;
    @synchronized ([FrostlineRBBundleSource class]) { a = rb_ext_attrs[@(pid)]; }
    if (!a) return NULL;
    xpc_object_t d = xpc_dictionary_create(NULL, NULL, 0);
    xpc_dictionary_set_bool(d, "extension", true);
    xpc_dictionary_set_bool(d, "XPCExtensionXPCBundle", false);
    for (NSString *k in a) {
        if ([a[k] isKindOfClass:[NSString class]]) xpc_dictionary_set_string(d, k.UTF8String, [a[k] UTF8String]);
        else if ([a[k] isKindOfClass:[NSNumber class]]) xpc_dictionary_set_int64(d, k.UTF8String, [a[k] longLongValue]);
    }
    return d;
}
static void rb_ext_record_attrs(long jp, NSString *bundle, NSString *bid, pid_t host) {   /* lab 2 C95 (C97: shared with the prewarm) */
    /* launchd's extension attributes for this job (launch_copy_extension_properties_for_pid) */
    NSDictionary *info = bundle ? [NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]] : nil;
    NSMutableDictionary *a = [NSMutableDictionary dictionary];
    if (bundle) a[@"path"] = bundle;
    a[@"bundle-id"] = bid;
    if ([info[@"CFBundleVersion"] isKindOfClass:[NSString class]]) a[@"version"] = info[@"CFBundleVersion"];
    /* a custom keyboard: its key taps must not move key focus off the field it types into (display.c vs_hid_route) */
    NSDictionary *ext = [info[@"NSExtension"] isKindOfClass:[NSDictionary class]] ? info[@"NSExtension"] : nil;
    if ([ext[@"NSExtensionPointIdentifier"] isEqual:@"com.apple.keyboard-service"] && linux_display_job_set_keyboard) {
        linux_display_job_set_keyboard(jp);
        RB_LOG("extension-keyboard pid=%ld bundle=%s\n", jp, bid.UTF8String);
    }
    if (host > 0) { a[@"XPCExtensionHostPID"] = @(host); if (rb_app_bundles[@(host)]) a[@"XPCExtensionHostBundleIdentifier"] = rb_app_bundles[@(host)]; }
    a[@"XPCExtensionPID"] = @(jp);
    @synchronized ([FrostlineRBBundleSource class]) { if (!rb_ext_attrs) rb_ext_attrs = [NSMutableDictionary dictionary]; rb_ext_attrs[@((pid_t)jp)] = a; }
}
/* lab 2 C97: extension prewarm. LINUX_DISPLAY_EXTENSION_PREWARM=<bundle id>[,...] (run.py; default the system document
 * picker's com.apple.DocumentManagerUICore.Service) starts those extensions for the app LINUX_DISPLAY_EXTENSION_PREWARM_DELAY_MS
 * (default 1000) after its handshake. Their own handshake is held until a launch request claims the job (rb_ext_launch: same
 * tag, so it is reused), and is then answered with that request's identity: the extension ends up exactly as launched cold, but
 * the request no longer waits for process creation, dyld and the role library (spawn -> handshake 3.0-3.3 s, MEASURED t40/t41;
 * ~2 s of it before the job's first instruction). A prewarmed job nobody claims stays parked in its handshake. */
static NSMutableSet<NSNumber *> *rb_ext_prewarmed;                 /* pids started by the prewarm, not yet claimed */
static NSMutableDictionary<NSNumber *, NSDictionary *> *rb_ext_prewarm_held;   /* pid -> {peer, event} of its held handshake */
static void rb_handle_message(xpc_connection_t peer, xpc_object_t event);
static NSString *rb_ext_tag(NSString *exeGuest) {
    NSString *en = exeGuest.lastPathComponent.lowercaseString, *tag = @"vs_x_";
    for (NSUInteger i = 0; i < en.length && tag.length < 45; i++) { unichar c = [en characterAtIndex:i]; if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_') tag = [tag stringByAppendingFormat:@"%C", c]; }
    return tag;
}
static void rb_ext_prewarm(pid_t host) {
    const char *list = getenv("LINUX_DISPLAY_EXTENSION_PREWARM"), *on = getenv("LINUX_DISPLAY_EXTENSION_LAUNCH");
    if (!list || !*list || !strcmp(list, "0") || !on || (strcmp(on, "1") && strcmp(on, "ek") && strcmp(on, "all")) || !linux_display_job_spawn_extension) return;
    FrostlineRBBundleSource *source = rb_bundle_sources[@(host)];
    NSString *hostBundle = source.bundlePath;
    NSArray<NSString *> *ids = [@(list) componentsSeparatedByString:@","];
    NSDictionary *cachedIndex = rb_ext_index;
    /* Cold bundle enumeration can take seconds. Keep it off the queue that answers
     * synchronous state requests, and return to that queue for all launch mutations. */
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        @autoreleasepool {
            NSDictionary<NSString *, NSString *> *index = cachedIndex;
            NSMutableArray<NSArray<NSString *> *> *resolved = [NSMutableArray array];
            for (NSString *bid in ids) {
                if (!bid.length) continue;
                NSString *bundle = rb_ext_find(bid, hostBundle, &index);
                NSDictionary *info = bundle ? [NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]] : nil;
                NSString *en = [info[@"CFBundleExecutable"] isKindOfClass:[NSString class]] ? info[@"CFBundleExecutable"] : nil;
                NSString *exeGuest = en.length ? [bundle stringByAppendingPathComponent:en] : nil;
                if (![exeGuest hasPrefix:@"/Volumes/SystemRoot/"]) {
                    RB_LOG("extension-prewarm-unresolved bundle=%s\n", bid.UTF8String);
                    continue;
                }
                [resolved addObject:@[bid, bundle, exeGuest]];
            }
            dispatch_async(rb_queue, ^{
                if (!rb_ext_index) rb_ext_index = index;
                for (NSArray<NSString *> *extension in resolved) {
                    NSString *bid = extension[0];
                    NSString *bundle = extension[1];
                    NSString *exeGuest = extension[2];
                    NSString *names = [@[bid, [bid stringByAppendingString:@".viewservice"]] componentsJoinedByString:@","];
                    int reused = 0;
                    long jp = linux_display_job_spawn_extension(rb_ext_tag(exeGuest).UTF8String, [exeGuest substringFromIndex:19].UTF8String, names.UTF8String, bid.UTF8String, "", NULL, 0, 0, 0, 0, &reused);
                    RB_LOG("extension-prewarm-spawn bundle=%s host=%d pid=%ld reused=%d\n", bid.UTF8String, host, jp, reused);
                    if (jp <= 0 || reused) continue;
                    if (!rb_ext_prewarmed) rb_ext_prewarmed = [NSMutableSet set];
                    [rb_ext_prewarmed addObject:@((pid_t)jp)];
                    rb_ext_record_attrs(jp, bundle, bid, host);
                    if (!rb_ext_viewservice) rb_ext_viewservice = [NSMutableDictionary dictionary];
                    rb_ext_viewservice[@((pid_t)jp)] = [bid stringByAppendingString:@".viewservice"];
                }
            });
        }
    });
}
/* lab 2 C101: rb_ext_prewarm once the app's first UI is up (polled every 100 ms, 60 s at most), then after ms */
static void rb_ext_prewarm_after_ui(pid_t host, long ms, int waited) {
    if (access("/frames/frostline-ui-ready", F_OK) && waited < 60000) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_MSEC), rb_queue, ^{ rb_ext_prewarm_after_ui(host, ms, waited + 100); });
        return;
    }
    RB_LOG("extension-prewarm-after-ui waited_ms=%d ready=%d delay_ms=%ld\n", waited, !access("/frames/frostline-ui-ready", F_OK), ms);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)ms * NSEC_PER_MSEC), rb_queue, ^{ @autoreleasepool { rb_ext_prewarm(host); } });
}
/* Two rules in rb_ext_launch keep ExtensionKit's own extensions from starting: one for a host that trapped on a UI extension's endpoints,
 * one for extensions that had nothing to show. They say nothing about an extension that never draws, whose host only talks to it.
 * "...-nonui" is Apple's own word for that (the File Provider's); the other three are the engines behind the system's voices
 * (AVSpeechSynthesizer: without them axassetsd's list of voices stays empty) and QuickLook's makers of small pictures
 * (QLThumbnailGenerator: without them every file is QLThumbnailErrorDomain 0). The photo picker draws, and has what it shows since
 * assetsd runs here (launcher.c tcc_runtime_ext lets it read the library). */
/* point rule (begin): plain C, compiled on the host by runtime/arm-display/tests/test_extension_points.py */
static int rb_ext_point_draws_nothing(const char *point) {
    static const char *const engines[] = {"com.apple.AudioUnit-Speech", "com.apple.quicklook.thumbnail", "com.apple.quicklook.thumbnail.secure"};
    size_t n = strlen(point);
    if (n > 6 && !strcmp(point + n - 6, "-nonui")) return 1;
    for (size_t i = 0; i < sizeof engines / sizeof engines[0]; i++) if (!strcmp(point, engines[i])) return 1;
    return 0;
}
static int rb_ext_point_starts(const char *point) {
    return rb_ext_point_draws_nothing(point) || !strcmp(point, "com.apple.mobileslideshow.photo-picker");
}
/* Up to iOS 26 the host of an ExtensionKit extension names the endpoints that it wants with its launch. From iOS 27 on it names none, nor the program,
 * and looks for two in the answer: the extension's own service and <service>.xpc-session (READ, 24B8117 ExtensionFoundation, AppExtensionProcess.launch).
 * With one of them missing it says "Failed to get XPC endpoint for ..." (MEASURED: no small picture of an image or a text, a picked photo never came). */
static int rb_ext_wants_own_endpoints(long ios, int has_program, unsigned long named) { return ios >= 27 && !has_program && !named; }
/* point rule (end) */
static BOOL rb_ext_point_is(NSString *bundle, int (*rule)(const char *)) {
    NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]];
    id ns = info[@"NSExtension"], ex = info[@"EXAppExtensionAttributes"];
    id point = [ns isKindOfClass:[NSDictionary class]] ? ns[@"NSExtensionPointIdentifier"] : [ex isKindOfClass:[NSDictionary class]] ? ex[@"EXExtensionPointIdentifier"] : nil;
    return [point isKindOfClass:[NSString class]] && rule([point UTF8String]);
}
/* iOS 27: an extension of ExtensionKit is told what it is on its command line (ExtensionFoundation, EXExtensionMain: LaunchArguments,
 * BSServiceDomains). One that is not told takes itself for one of PlugInKit's and understands no message of its host ("no exported object
 * to receive message"; MEASURED 27.2, small pictures and a picked photo). What to say is ExtensionFoundation's own: runningboardd asks the
 * identity for the job's description and starts that (READ), and so does this. The description looks up the host's handle; that lookup is a
 * request to com.apple.runningboard, which is this queue, so on this queue it is answered from here. */
static id rb_ext_own_identity(id ident) { return rb_responds(ident, "extensionIdentity") ? rb_send0(ident, "extensionIdentity") : nil; }
/* which of its host's instances an extension on iOS 27 is; 0 = the host names none. On iOS 26 one process serves a host, as before */
static unsigned long long rb_ext_instance(id ident) {
    NSUUID *uuid = NSProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 && rb_ext_own_identity(ident) && rb_responds(ident, "uuid") ? rb_send0(ident, "uuid") : nil;
    if (![uuid isKindOfClass:[NSUUID class]]) return 0;
    unsigned long long two[2] = {0}; [uuid getUUIDBytes:(unsigned char *)two];
    return two[0] ^ two[1];
}
/* That identity travels inside the process identity as data, and stays nil where ExtensionFoundation is not loaded (RBSExtensionProcessIdentity
 * looks its class up by name). It is loaded with the first launch that brings one, and the request is read once more. */
static id rb_launch_request(id message) {
    Class cls = objc_getClass("RBSLaunchRequest");
    id req = rb_arg(message, cls, 0), ctx = rb_responds(req, "context") ? rb_send0(req, "context") : nil;
    id ident = rb_responds(ctx, "identity") ? rb_send0(ctx, "identity") : nil;
    if (NSProcessInfo.processInfo.operatingSystemVersion.majorVersion < 27 || !rb_responds(ident, "extensionIdentity") || rb_ext_own_identity(ident)) return req;
    return dlopen("/System/Library/Frameworks/ExtensionFoundation.framework/ExtensionFoundation", RTLD_NOW) ? rb_arg(message, cls, 0) ?: req : req;
}
static NSData *rb_ext_arguments(id ident, pid_t host, int *argc) {
    *argc = 0;
    if (NSProcessInfo.processInfo.operatingSystemVersion.majorVersion < 27 || host <= 0) return nil;
    id mine = rb_ext_own_identity(ident);
    if (!rb_responds(mine, "launchdJobDescriptorFor:error:") || !rb_handle_for(host, nil)) return nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Method m = class_getClassMethod(objc_getClass("RBSProcessHandle"), sel_registerName("handleForIdentifier:error:"));
        if (!m) return;
        SEL sel = method_getName(m);
        id (*was)(id, SEL, id, NSError **) = (id (*)(id, SEL, id, NSError **))method_getImplementation(m);
        dispatch_queue_set_specific(rb_queue, &rb_queue, &rb_queue, NULL);
        method_setImplementation(m, imp_implementationWithBlock(^id(id cls, id who, NSError **error) {
            if (!dispatch_get_specific(&rb_queue)) return was(cls, sel, who, error);
            id found = rb_responds(who, "rbs_pid") ? rb_handle_for(((pid_t (*)(id, SEL))objc_msgSend)(who, sel_registerName("rbs_pid")), nil) : nil;
            if (!found && error) *error = rb_error(@"no such process");
            return found;
        }));
    });
    NSError *error = nil;
    id job = ((id (*)(id, SEL, id, NSError **))objc_msgSend)(mine, sel_registerName("launchdJobDescriptorFor:error:"), ident, &error);
    id properties = rb_responds(job, "jobProperties") ? rb_send0(job, "jobProperties") : nil;
    NSArray *all = rb_responds(properties, "programArguments") ? rb_send0(properties, "programArguments") : nil;
    NSMutableData *own = [NSMutableData data];
    NSMutableArray *named = [NSMutableArray array];
    for (NSString *a in all) {
        if (!*argc && ![a hasPrefix:@"-"]) continue;   /* the program itself */
        const char *z = a.UTF8String; if (!z) continue;
        [own appendBytes:z length:strlen(z) + 1]; (*argc)++;
        if ([a hasPrefix:@"-"]) [named addObject:a];
    }
    RB_LOG("extension-arguments n=%d bytes=%lu names=%s error=%s\n", *argc, (unsigned long)own.length, [[named componentsJoinedByString:@","] UTF8String], error ? error.description.UTF8String : "-");
    return own;
}
/* returns YES when the request is an extension launch it took (answered now or held) */
static BOOL rb_ext_launch(xpc_connection_t peer, xpc_object_t event, id req, pid_t requester) {
    id ctx = rb_responds(req, "context") ? rb_send0(req, "context") : nil;
    id ident = rb_responds(ctx, "identity") ? rb_send0(ctx, "identity") : nil;
    BOOL isExt = rb_responds(ident, "isXPCService") && ((BOOL (*)(id, SEL))objc_msgSend)(ident, sel_registerName("isXPCService"));
    if (!isExt && rb_responds(ident, "isExtension")) isExt = ((BOOL (*)(id, SEL))objc_msgSend)(ident, sel_registerName("isExtension"));
    if (!isExt) return NO;
    const char *off = getenv("LINUX_DISPLAY_EXTENSION_LAUNCH");
    NSString *xpcId = rb_responds(ident, "xpcServiceIdentifier") ? rb_send0(ident, "xpcServiceIdentifier") : nil;
    NSString *bid = rb_responds(ctx, "bundleIdentifier") ? rb_send0(ctx, "bundleIdentifier") : nil;
    if (![bid isKindOfClass:[NSString class]] || !bid.length) bid = xpcId;
    NSString *exe = rb_responds(ctx, "executablePath") ? rb_send0(ctx, "executablePath") : nil;
    NSSet *ids = rb_responds(ctx, "managedEndpointLaunchIdentifiers") ? rb_send0(ctx, "managedEndpointLaunchIdentifiers") : nil;
    NSDictionary *map = rb_responds(ctx, "launchRequestIdentifierToMachNameMap") ? rb_send0(ctx, "launchRequestIdentifierToMachNameMap") : nil;
    NSDictionary *env = rb_responds(ctx, "environment") ? rb_send0(ctx, "environment") : nil;
    id hostPidObj = rb_responds(ctx, "hostPid") ? @(((int (*)(id, SEL))objc_msgSend)(ctx, sel_registerName("hostPid"))) : nil;
    id hostId = rb_responds(ident, "hostIdentifier") ? rb_send0(ident, "hostIdentifier") : nil;
    pid_t host = [hostPidObj intValue];
    if (host <= 0 && rb_responds(hostId, "pid")) host = ((int (*)(id, SEL))objc_msgSend)(hostId, sel_registerName("pid"));
    NSString *epId = rb_responds(ctx, "extensionPointIdentifier") ? rb_send0(ctx, "extensionPointIdentifier") : nil;
    RB_LOG("extension-launch-request requester=%d host=%d bundle=%s xpc=%s exe=%s point=%s ids=%s map=%s env=%s overlay=%d\n", requester, host,
           bid.UTF8String ?: "-", xpcId.UTF8String ?: "-", [exe description].UTF8String ?: "-", [epId description].UTF8String ?: "-",
           [[[ids allObjects] componentsJoinedByString:@","] UTF8String] ?: "-", [[map description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String ?: "-",
           [[env.allKeys componentsJoinedByString:@","] UTF8String] ?: "-", rb_responds(ctx, "extensionOverlay") && rb_send0(ctx, "extensionOverlay") != nil);
    if (!off || (strcmp(off, "1") && strcmp(off, "ek") && strcmp(off, "all"))) return NO;   /* run.py FROSTLINE_EXTENSION_LAUNCH (default 1) */
    if (!linux_display_job_spawn_extension || !bid.length) return NO;
    /* ExtensionKit launches that ask for managed endpoints (QuickLook's UI extension: EXTENSION_KIT_EXTENSION_TYPE, BoardServices
     * service domains) keep the old answer unless LINUX_DISPLAY_EXTENSION_LAUNCH=all: answered with endpoints to the services the
     * job checked in, the host's BoardServices trapped in -[BSNSXPCTransport sendMessageWithReplySync:] 70 ms later (MEASURED t40
     * e1, CompatProbe quicklook.preview-controller; before C95 it presents without the extension). PlugInKit/NSExtension launches
     * (document picker, PHPicker, app share/action extensions) carry no managed endpoints. */
    /* the host's own FrontBoard launching the extension's view-service session asks only for com.apple.frontboard.workspace-service
     * (MEASURED t40 e12, after pkd's launch): answered with the running job and that endpoint */
    NSMutableSet *ekIds = [ids mutableCopy]; [ekIds removeObject:@"com.apple.frontboard.workspace-service"];
    /* iOS 27: the same second launch names the view-service domain itself, <service>.viewservice (MEASURED 27.2, a share extension:
     * declined, its host said "Failed to link to pid"). Only of an extension that runs already: a first launch that asks for it is ExtensionKit's. */
    NSString *ownDomain = [(xpcId.length ? xpcId : bid) stringByAppendingString:@".viewservice"];
    if (NSProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 && [rb_ext_viewservice.allValues containsObject:ownDomain]) [ekIds removeObject:ownDomain];
    /* lab 2 C112: a non-UI extension (NSExtensionPointIdentifier "...-nonui", e.g. the File Provider's LocalStorage that "On My
     * iPhone" lists) has no scene to host, so the UI-extension trap above does not apply; with launching endpoints its host
     * connects (MEASURED t51 k2-k3). It is launched in the default mode too; LINUX_DISPLAY_EXTENSION_NONUI_LAUNCH=0 = declined. */
    BOOL nonui = NO;
    if (ekIds.count && [exe isKindOfClass:[NSString class]]) {
        const char *nu = getenv("LINUX_DISPLAY_EXTENSION_NONUI_LAUNCH");
        NSString *g = rb_ext_guest_path(exe);
        for (NSString *p = g.stringByDeletingLastPathComponent; !(nu && !strcmp(nu, "0")) && p.length > 1; p = p.stringByDeletingLastPathComponent)
            if ([p.pathExtension isEqualToString:@"appex"]) { nonui = rb_ext_point_is(p, rb_ext_point_draws_nothing); break; }
    }
    if (ekIds.count && !nonui && !(off && !strcmp(off, "all"))) {
        RB_LOG("extension-launch-declined bundle=%s managed-endpoints=%lu (ExtensionKit; LINUX_DISPLAY_EXTENSION_LAUNCH=all to launch)\n", bid.UTF8String, (unsigned long)ids.count);
        return NO;
    }
    /* the extension bundle and executable */
    NSString *exeGuest = [exe isKindOfClass:[NSString class]] ? rb_ext_guest_path(exe) : nil, *bundle = nil;
    if (exeGuest) for (NSString *p = exeGuest.stringByDeletingLastPathComponent; p.length > 1; p = p.stringByDeletingLastPathComponent)
        if ([p.pathExtension isEqualToString:@"appex"]) { bundle = p; break; }
    if (!exeGuest) {
        /* lab 2 C97: the host FrontBoard's second launch (no executablePath) names an extension this stub already started: its
         * recorded bundle, not a fresh index of the runtime (MEASURED t41 x2: 287 ms on the picker's critical path) */
        for (NSNumber *k in rb_ext_sources) { FrostlineRBBundleSource *src = rb_ext_sources[k];
            if ([src.bundleIdentifier isEqual:bid] && src.bundlePath.length) { bundle = src.bundlePath; break; } }
        if (!bundle) {
            FrostlineRBBundleSource *source = host > 0 ? rb_bundle_sources[@(host)] : nil;
            bundle = rb_ext_find(bid, source.bundlePath, &rb_ext_index);
        }
        NSDictionary *info = bundle ? [NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]] : nil;
        NSString *en = [info[@"CFBundleExecutable"] isKindOfClass:[NSString class]] ? info[@"CFBundleExecutable"] : nil;
        if (en.length) exeGuest = [bundle stringByAppendingPathComponent:en];
    }
    if (![exeGuest hasPrefix:@"/Volumes/SystemRoot/"]) {
        RB_LOG("extension-launch-unresolved bundle=%s exe=%s\n", bid.UTF8String, exeGuest.UTF8String ?: "-");
        rb_reply(peer, event, nil, rb_error(@"launch: extension bundle not found"));
        return YES;
    }
    /* lab 2 C97: mode 1 (the default) launches PlugInKit/NSExtension extensions, and of ExtensionKit's own (the runtime's
     * ExtensionKit/Extensions, or an EXAppExtensionAttributes bundle) those of rb_ext_point_starts. "ek" or "all" launch the others too. */
    if (!strcmp(off, "1") && bundle && !rb_ext_point_is(bundle, rb_ext_point_starts) && ([bundle containsString:@"/ExtensionKit/Extensions/"] ||
            [NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]][@"EXAppExtensionAttributes"])) {
        RB_LOG("extension-launch-declined bundle=%s extensionkit=1 (LINUX_DISPLAY_EXTENSION_LAUNCH=ek to launch)\n", bid.UTF8String);
        return NO;
    }
    /* the service names: the extension's own (xpc_main listens on it), the managed endpoints' and the requested Mach names. A
     * launch id that is not one of the extension's own names (com.apple.frontboard.workspace-service) is its view-service domain */
    NSString *svc = xpcId.length ? xpcId : bid;
    NSMutableDictionary *endpoints = [NSMutableDictionary dictionary];
    /* the extension's view-service domain (BoardServices: <service>.viewservice), reserved now so its handshake can name it */
    NSMutableOrderedSet *names = [NSMutableOrderedSet orderedSetWithObjects:svc, [svc stringByAppendingString:@".viewservice"], nil];
    for (NSString *lid in ids) {
        /* com.apple.frontboard.workspace-service: the host's FrontBoard reaches the extension's scene workspace through it (as C67
         * for view services); an extension's view-service domain is its BoardServices sub-service <service>.viewservice */
        NSString *mn = [lid isEqualToString:svc] || [lid hasPrefix:[svc stringByAppendingString:@"."]] ? lid :
                       [lid isEqualToString:@"com.apple.frontboard.workspace-service"] ? [svc stringByAppendingString:@".viewservice"] :
                       [@"com.apple.uikit.viewservice." stringByAppendingString:bid];
        endpoints[lid] = mn; [names addObject:mn];
    }
    for (id k in map) if ([map[k] isKindOfClass:[NSString class]]) { endpoints[k] = map[k]; [names addObject:map[k]]; }
    if (rb_ext_wants_own_endpoints((long)NSProcessInfo.processInfo.operatingSystemVersion.majorVersion, exe != nil, (unsigned long)(ids.count + map.count)))
        for (NSString *n in @[svc, [svc stringByAppendingString:@".xpc-session"]]) { endpoints[n] = n; [names addObject:n]; }
    NSMutableString *envLines = [NSMutableString string];
    for (NSString *k in env) if ([k isKindOfClass:[NSString class]] && [env[k] isKindOfClass:[NSString class]] && ![k containsString:@"="] && ![env[k] containsString:@"\n"])
        [envLines appendFormat:@"%@=%@\n", k, env[k]];
    int argc = 0; NSData *told = rb_ext_arguments(ident, host, &argc);
    NSString *tag = rb_ext_tag(exeGuest);
    int reused = 0;
    unsigned long long t0 = rb_ext_mono_us();
    /* one process for each host, as iOS has it, where nothing is drawn (launcher.c, extension per host); one that draws keeps a single one */
    long jp = linux_display_job_spawn_extension(tag.UTF8String, [exeGuest substringFromIndex:19].UTF8String, [names.array componentsJoinedByString:@","].UTF8String,
                                                svc.UTF8String, envLines.UTF8String, told.bytes, told.length, argc,
                                                bundle && rb_ext_point_is(bundle, rb_ext_point_draws_nothing) ? host : 0, rb_ext_instance(ident), &reused);
    int slot = linux_display_job_extension_slot ? linux_display_job_extension_slot(jp) : 0;
    NSString *own = slot > 1 ? [NSString stringWithFormat:@"#%d", slot] : @"";   /* how this bootstrap names the further ones */
    if (own.length) for (NSString *k in endpoints.allKeys) endpoints[k] = [endpoints[k] stringByAppendingString:own];
    RB_LOG("extension-launch-spawn bundle=%s tag=%s slot=%d host=%d pid=%ld reused=%d names=%lu exe=%s\n", bid.UTF8String, tag.UTF8String, slot, host, jp, reused, (unsigned long)names.count, exeGuest.UTF8String);
    if (jp <= 0) { rb_reply(peer, event, nil, rb_error(@"launch: extension spawn failed")); return YES; }
    if (!rb_ext_identities) rb_ext_identities = [NSMutableDictionary dictionary];
    if (!rb_ext_sources) rb_ext_sources = [NSMutableDictionary dictionary];
    if (!rb_ext_viewservice) rb_ext_viewservice = [NSMutableDictionary dictionary];
    rb_ext_record_attrs(jp, bundle, bid, host);
    BOOL prewarmed = reused && [rb_ext_prewarmed containsObject:@((pid_t)jp)];   /* lab 2 C97: claimed now */
    if (prewarmed) { [rb_ext_prewarmed removeObject:@((pid_t)jp)]; RB_LOG("extension-prewarm-claimed bundle=%s pid=%ld held=%d\n", bid.UTF8String, jp, rb_ext_prewarm_held[@((pid_t)jp)] != nil); }
    if (!reused || prewarmed) {
        [rb_handles removeObjectForKey:@((pid_t)jp)];
        rb_ext_identities[@((pid_t)jp)] = ident;
        FrostlineRBBundleSource *src = [FrostlineRBBundleSource new];
        src.bundleIdentifier = bid; src.bundlePath = bundle; src.executablePath = exeGuest;
        if ([epId isKindOfClass:[NSString class]]) src.extensionPointIdentifier = epId;
        rb_ext_sources[@((pid_t)jp)] = src;
    }
    rb_ext_viewservice[@((pid_t)jp)] = [[svc stringByAppendingString:@".viewservice"] stringByAppendingString:own];
    if (prewarmed && rb_ext_prewarm_held[@((pid_t)jp)]) {   /* lab 2 C97: its held handshake, answered now with this identity */
        NSDictionary *h = rb_ext_prewarm_held[@((pid_t)jp)]; [rb_ext_prewarm_held removeObjectForKey:@((pid_t)jp)];
        rb_handle_message((xpc_connection_t)h[@"peer"], (xpc_object_t)h[@"event"]);
    }
    if (!rb_ext_pending) rb_ext_pending = [NSMutableArray array];
    [rb_ext_pending addObject:@{@"peer": (id)peer, @"event": (id)event, @"pid": @((pid_t)jp), @"endpoints": endpoints, @"bid": bid,
                                @"requester": @(requester), @"t0": @(t0)}];
    if (rb_handles[@((pid_t)jp)]) rb_ext_answer((pid_t)jp, "running");
    else dispatch_after(dispatch_time(DISPATCH_TIME_NOW, RB_EXT_WAIT_S * NSEC_PER_SEC), dispatch_get_current_queue(), ^{ rb_ext_answer((pid_t)jp, "timeout"); });
    return YES;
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
            pid_t deferLookup = 0;   /* lab 2 C65b */
            if ([name isEqualToString:@"handshakeWithRequest:"] && [rb_ext_prewarmed containsObject:@(pid)]) {   /* lab 2 C97 */
                if (!rb_ext_prewarm_held) rb_ext_prewarm_held = [NSMutableDictionary dictionary];
                rb_ext_prewarm_held[@(pid)] = @{@"peer": (id)peer, @"event": (id)event};
                RB_LOG("extension-prewarm-handshake-held pid=%d\n", pid);
                return;
            }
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
                /* lab 2 C95: an extension job's own launch identifier for its view-service domain (FBSWorkspace looks it up in
                 * its launch's managed endpoints: "FBSWorkspace can't find launchIdentifier for viewService domain" and "no
                 * listener at ViewService backstop" without it, and the extension never gets a scene, MEASURED t40 e10).
                 * lab 2 C97: default. +[FBSWorkspace startViewServiceDomain] starts the workspace listener only when the
                 * domain's mach name maps to com.apple.frontboard.workspace-service in -[BSRBSService launchIdentifiersForMachName:],
                 * which inverts the handshake's managedEndpointByLaunchIdentifier and caches it, an empty map included (MEASURED
                 * t41 RE of 23F77 FrontBoardServices/BoardServices; t40 e11-e13: with it the backstop errors are gone).
                 * LINUX_DISPLAY_EXTENSION_HANDSHAKE_ENDPOINT=0 = off. */
                NSString *xvs = rb_ext_viewservice[@(pid)];
                const char *xhe = getenv("LINUX_DISPLAY_EXTENSION_HANDSHAKE_ENDPOINT");
                if (xvs && !(xhe && !strcmp(xhe, "0")) && rb_responds(response, "setManagedEndpointByLaunchIdentifier:")) {
                    NSDictionary *xep = rb_ext_endpoints(@{@"com.apple.frontboard.workspace-service": xvs});
                    if (xep.count) rb_send1(response, "setManagedEndpointByLaunchIdentifier:", xep);
                    RB_LOG("extension-handshake-endpoint pid=%d name=%s endpoint=%lu\n", pid, xvs.UTF8String, (unsigned long)xep.count);
                }
                /* lab 2 C59f: held until the host saved its workspace endowment (rb_vs_answer) */
                NSString *vsBundle = getenv("LINUX_DISPLAY_VIEW_SERVICES") ? rb_view_service_bundle(pid) : nil;
                result = response;
                note = [NSString stringWithFormat:@"reacquired=%lu handle=%d", (unsigned long)ids.count, handle != nil];
                if (!handle) { result = nil; error = rb_error(@"no handle for peer"); }
            } else if ([name isEqualToString:@"acquireAssertionWithDescriptor:error:"]) {
                id descriptor = rb_arg(message, objc_getClass("RBSAssertionDescriptor"), 0);
                result = rb_invoke(objc_getClass("RBSAssertionIdentifier"), "identifierWithClientPid:", @[@(pid)]);
                if (!result) error = rb_error(@"identifier");
                atomic_fetch_add(&rb_granted, 1);
                note = [NSString stringWithFormat:@"granted %@", [descriptor description]];
                /* lab 2 C59d: FrontBoard's workspace endpoint injection into the target (its saved endowment, same key and namespace) */
                for (id at in (rb_responds(descriptor, "attributes") ? rb_send0(descriptor, "attributes") : nil)) {
                    if (![at isKindOfClass:objc_getClass("RBSDomainAttribute")] || !rb_responds(at, "name")) continue;
                    if (![rb_send0(at, "name") isEqual:@"WorkspaceEndpointInjection"]) continue;
                    id tgt = rb_send0(descriptor, "target"); id tid = rb_responds(tgt, "processIdentifier") ? rb_send0(tgt, "processIdentifier") : nil;
                    int tpid = rb_responds(tid, "pid") ? ((int (*)(id, SEL))objc_msgSend)(tid, sel_registerName("pid")) : 0;
                    id value = rb_saved_endowments[@"com.apple.frontboard.workspace-service"];
                    if (tpid > 0 && value) {
                        if (!rb_pid_endowments) rb_pid_endowments = [NSMutableDictionary dictionary];
                        rb_pid_endowments[@(tpid)] = @{@"com.apple.frontboard.workspace-service": value};
                        id th = rb_handles[@(tpid)]; id st = th ? rb_state_for(th, YES) : nil;
                        for (xpc_connection_t o in [rb_observers copy]) if (st) rb_push_states(o, @[st], "endowment-injection");
                    }
                    RB_LOG("endowment-injection pid=%d target=%d value=%d\n", pid, tpid, value != nil);
                }
                /* lab 2 C59 DIAG: assertion attributes (a saved endowment grant names its key and namespace) */
                for (id at in (rb_responds(descriptor, "attributes") ? rb_send0(descriptor, "attributes") : nil))
                    RB_LOG("diag-attr pid=%d class=%s desc=%.600s target=%.300s\n", pid, class_getName([at class]), [[at description] UTF8String] ?: "",
                           [[rb_send0(descriptor, "target") description] UTF8String] ?: "");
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
                /* runningboardd knows a daemon from its spawn. One that never asks RunningBoard anything has no handle here, and ExtensionKit
                 * cannot start an extension for a host without one (MEASURED: QuickLook's ThumbnailsAgent, "Failed to create process
                 * identity"): a lookup by pid of a job DisplayHost runs makes it. An extension's or a view service's waits for its own
                 * handshake (below), which names it better. */
                if (!found && linux_display_job_is_daemon) {
                    id byPid = rb_responds(predicate, "processIdentifier") ? rb_send0(predicate, "processIdentifier") : nil;
                    int asked = rb_responds(byPid, "pid") ? ((int (*)(id, SEL))objc_msgSend)(byPid, sel_registerName("pid")) : 0;
                    if (asked > 0 && linux_display_job_is_daemon(asked)) found = rb_handle_for(asked, nil);
                }
                /* lab 2 C65b: runningboardd knows a process from its spawn; here a hosted view service is known from its handshake,
                 * 2-3 s after DisplayHost starts it for its host's open request (MEASURED t23sv5: the host's lookup 0.16 s after the
                 * spawn got "no such process"; its FrontBoard gave that open up and opened it again 2-10 s later). A lookup of a
                 * running view-service job's pid is answered when that job's handshake comes (rb_vs_lookup_answer), at most 8 s
                 * later. The reply is deferred, never waited for: this queue also serves the job's own handshake. */
                if (!found && getenv("LINUX_DISPLAY_VIEW_SERVICES") && linux_display_job_is_view_service) {
                    id pident = rb_responds(predicate, "processIdentifier") ? rb_send0(predicate, "processIdentifier") : nil;
                    int want = rb_responds(pident, "pid") ? ((int (*)(id, SEL))objc_msgSend)(pident, sel_registerName("pid")) : 0;
                    if (want > 0 && linux_display_job_is_view_service(want)) deferLookup = want;
                }
                if (found) result = found; else if (!deferLookup) error = rb_error(@"no such process");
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
            } else if ([name isEqualToString:@"executeTerminateRequest:identifier:error:"] && linux_display_job_terminate &&
                       !(getenv("LINUX_DISPLAY_UITEST_TERMINATE") && !strcmp(getenv("LINUX_DISPLAY_UITEST_TERMINATE"), "0"))) {
                /* lab 2 C154: XCUIApplication.terminate (testmanagerd) and FrontBoard's kill: the processes the request's predicate
                 * matches. Only hosted top-level application jobs are terminated here (launcher.c refuses anything else); the
                 * reply comes after the job is reaped and its not-running state is pushed. */
                id req = rb_arg(message, objc_getClass("RBSTerminateRequest"), 0);
                id predicate = rb_responds(req, "predicate") ? rb_send0(req, "predicate") : nil;
                int matched = 0, killed = 0, refused = 0;
                for (NSNumber *k in [rb_handles.allKeys copy]) {
                    if (!predicate || !rb_predicate_matches(predicate, rb_handles[k])) continue;
                    matched++;
                    int r = linux_display_job_terminate(k.longValue, 5000);
                    if (r == 0 || r == 1) { killed++; rb_forget_process(k.intValue, "terminate"); } else refused++;
                }
                if (killed) result = @YES; else error = rb_error(matched ? @"terminate: not a hosted application" : @"terminate: no such process");
                note = [NSString stringWithFormat:@"predicate=%@ matched=%d terminated=%d refused=%d", [predicate description], matched, killed, refused];
            } else if ([name isEqualToString:@"limitationsForInstance:error:"]) {
                /* UIKit asks for its own limitations (MEASURED l3-361, Wikipedia); none apply to a foreground app. */
                result = [objc_getClass("RBSProcessLimitations") new];
                if (!result) error = rb_error(@"limitations");
            } else if (!method) {
                /* an empty dictionary (MEASURED l3-361: count = 0, once per connection) gets an empty reply */
            } else if ([name hasPrefix:@"void_"] || [name hasPrefix:@"async_"] || [name isEqualToString:@"subscribeToProcessDeath:error:"]) {
                /* accepted; nothing to return */
            } else if ([name isEqualToString:@"saveEndowment:withError:"] && getenv("LINUX_DISPLAY_VIEW_SERVICES")) {   /* lab 2 C59d: only with --view-services */
                /* lab 2 C59d: keep it; a WorkspaceEndpointInjection assertion hands it to its target */
                id saved = rb_arg(message, objc_getClass("RBSSavedEndowment"), 0);
                id key = rb_responds(saved, "key") ? rb_send0(saved, "key") : nil, value = rb_responds(saved, "endowment") ? rb_send0(saved, "endowment") : nil;
                if (key && value) { if (!rb_saved_endowments) rb_saved_endowments = [NSMutableDictionary dictionary]; rb_saved_endowments[key] = value; }
                else error = rb_error(@"saved endowment");
                note = [NSString stringWithFormat:@"key=%@ saved=%d", key, key && value];
            } else if ([name isEqualToString:@"executeLaunchRequest:error:"] && rb_ext_launch(peer, event, rb_launch_request(message), pid)) {
                /* lab 2 C95: an extension launch (answered or held in rb_ext_launch) */
                deferLookup = -1;
                note = @"extension";
            } else if ([name isEqualToString:@"executeLaunchRequest:error:"] && getenv("LINUX_DISPLAY_VIEW_SERVICES")) {
                /* lab 2 C59d: FrontBoard (the view service's host) launches a view service DisplayHost already started for its open
                 * request: the response names that process */
                id req = rb_arg(message, objc_getClass("RBSLaunchRequest"), 0);
                id ctx = rb_responds(req, "context") ? rb_send0(req, "context") : nil;
                NSString *bid = nil; id ident = rb_responds(ctx, "identity") ? rb_send0(ctx, "identity") : nil;
                if (rb_responds(ident, "embeddedApplicationIdentifier")) bid = rb_send0(ident, "embeddedApplicationIdentifier");
                if (!bid && rb_responds(ctx, "bundleIdentifier")) bid = rb_send0(ctx, "bundleIdentifier");
                /* lab 2 C95: no 4 s poll for an xpcservice launch (an extension, never a view service DisplayHost is starting). */
                BOOL xpcLaunch = rb_responds(ident, "isXPCService") && ((BOOL (*)(id, SEL))objc_msgSend)(ident, sel_registerName("isXPCService"));
                rb_vs_launch_answer(peer, event, ctx, bid, pid, xpcLaunch ? 0 : 40);
                deferLookup = -1;
                note = bid ? [@"bundle=" stringByAppendingString:bid] : [NSString stringWithFormat:@"bundle=none identity=%.200s", [[ident description] UTF8String] ?: "none"];
            } else if ([name isEqualToString:@"executeLaunchRequest:error:"] || [name isEqualToString:@"saveEndowment:withError:"]) {
                /* lab 2 C59 DIAG: what an app-based view service host asks RunningBoard for */
                Class cls = objc_getClass([name hasPrefix:@"execute"] ? "RBSLaunchRequest" : "RBSSavedEndowment");
                id arg = rb_arg(message, cls, 0);
                id ctx = rb_responds(arg, "context") ? rb_send0(arg, "context") : nil;
                RB_LOG("diag pid=%d method=%s arg=%.1500s ctx=%.2500s\n", pid, name.UTF8String, [[arg description] UTF8String] ?: "nil",
                       ctx ? [[NSString stringWithFormat:@"%@ ids=%@ map=%@ env=%@", ctx, rb_responds(ctx, "managedEndpointLaunchIdentifiers") ? rb_send0(ctx, "managedEndpointLaunchIdentifiers") : nil,
                              rb_responds(ctx, "launchRequestIdentifierToMachNameMap") ? rb_send0(ctx, "launchRequestIdentifierToMachNameMap") : nil,
                              rb_responds(ctx, "environment") ? rb_send0(ctx, "environment") : nil] UTF8String] : "nil");
                error = rb_error([@"unsupported " stringByAppendingString:name]);
                atomic_fetch_add(&rb_errors, 1);
            } else {
                error = rb_error([@"unsupported " stringByAppendingString:name]);
                atomic_fetch_add(&rb_errors, 1);
            }
            if (deferLookup < 0) {
                /* lab 2 C95: replied (or held) by its handler */
            } else if (deferLookup) {   /* lab 2 C65b */
                if (!rb_vs_lookups) rb_vs_lookups = [NSMutableArray array];
                [rb_vs_lookups addObject:@{@"peer": (id)peer, @"event": (id)event, @"predicate": rb_arg(message, objc_getClass("RBSProcessPredicate"), 0) ?: [NSNull null], @"pid": @(deferLookup)}];
                RB_LOG("view-service-lookup-deferred pid=%d\n", deferLookup);
                pid_t dl = deferLookup;
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC), dispatch_get_current_queue(), ^{ rb_vs_lookup_answer(dl, "timeout"); });
            } else
            if ([name isEqualToString:@"handshakeWithRequest:"] && result && getenv("LINUX_DISPLAY_VIEW_SERVICES") && rb_view_service_bundle(pid)
                    && !rb_saved_endowments[@"com.apple.frontboard.workspace-service"]) {
                rb_vs_hold(peer, event, result, pid);   /* lab 2 C59f */
            } else {
                if ([name isEqualToString:@"handshakeWithRequest:"] && result && getenv("LINUX_DISPLAY_VIEW_SERVICES") && rb_view_service_bundle(pid))
                    rb_vs_add_endpoint(result, pid);
                rb_reply(peer, event, result, error);
            }
            if ([name isEqualToString:@"saveEndowment:withError:"] && !error) rb_vs_answer("endowment");
            if ([name isEqualToString:@"handshakeWithRequest:"] && result && rb_vs_lookups.count) rb_vs_lookup_answer(pid, "handshake");   /* lab 2 C65b */
            if ([name isEqualToString:@"handshakeWithRequest:"] && result && rb_ext_pending.count) rb_ext_answer(pid, "handshake");   /* lab 2 C95 */
            /* lab 2 C50: a new application tells every observer it is running and visible (after its own reply) */
            if ([name isEqualToString:@"handshakeWithRequest:"] && rb_should_log(n))
                RB_LOG("handshake-observers pid=%d app=%s observers=%lu\n", pid, rb_app_bundles[@(pid)].UTF8String ?: "-", (unsigned long)rb_observers.count);
            if ([name isEqualToString:@"handshakeWithRequest:"] && result && rb_app_bundles[@(pid)] && !rb_ext_identities[@(pid)]) {   /* lab 2 C97 */
                static BOOL prewarm_armed;
                const char *pw = getenv("LINUX_DISPLAY_EXTENSION_PREWARM"), *pd = getenv("LINUX_DISPLAY_EXTENSION_PREWARM_DELAY_MS");
                if (!prewarm_armed && pw && *pw && strcmp(pw, "0")) {
                    prewarm_armed = YES; pid_t host = pid; long ms = pd ? atol(pd) : 1000;
                    /* lab 2 C101: the prewarm waits for the app's first UI as well (the UI observer's /frames/frostline-ui-ready,
                     * as C73's @ui jobs do; 60 s at most), then the delay. Started 1 s after the handshake it booted a second UIKit
                     * process while the app drew its first screen: Ice Cubes ui-ready +1.2 s, up 11.7 -> 13.0 s (MEASURED lab 2
                     * t45, canon4.26, 6 + 6 launches). LINUX_DISPLAY_EXTENSION_PREWARM_AT=handshake = the old start. */
                    const char *at = getenv("LINUX_DISPLAY_EXTENSION_PREWARM_AT");
                    if (at && !strcmp(at, "handshake"))
                        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)ms * NSEC_PER_MSEC), rb_queue, ^{ @autoreleasepool { rb_ext_prewarm(host); } });
                    else rb_ext_prewarm_after_ui(host, ms, 0);
                }
            }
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
/* Copies the bundle id of the application peer pid into out and returns 0, or returns ESRCH with "" in out. It waits on no queue, so the TCC stub asks from its own:
 * the one identity both the privacy follower's running check and the stub's answers use. */
__attribute__((visibility("default"))) int cv_runningboard_bundle_of_pid(long pid, char *out, size_t size) {
    if (!out || !size) return EINVAL;
    out[0] = 0;
    @autoreleasepool {
        pthread_mutex_lock(&rb_app_bundles_lock);
        NSString *bundle = rb_app_bundles_copy[@(pid)];
        pthread_mutex_unlock(&rb_app_bundles_lock);
        if (!bundle || ![bundle getCString:out maxLength:size encoding:NSUTF8StringEncoding]) { out[0] = 0; return ESRCH; }
    }
    return 0;
}

__attribute__((visibility("default"))) NSArray *cv_runningboard_application_bundles(void) {
    if (!rb_queue) return @[];
    __block NSArray *r = nil;
    dispatch_sync(rb_queue, ^{ r = [rb_app_bundles.allValues copy]; });
    return r ?: @[];
}

/* lab 2 C106: the host's Home / go-to-background action (and its return to the foreground). The application's state loses
 * (or regains) the FrontBoard visibility endowment and every state observer is sent it, as runningboardd does when
 * SpringBoard backgrounds an app. pid 0 = every application peer. */
__attribute__((visibility("default"))) int cv_runningboard_set_foreground(long pid, int foreground) {
    if (!rb_queue) return EAGAIN;
    __block int n = 0;
    dispatch_sync(rb_queue, ^{ @autoreleasepool {
        if (!rb_backgrounded) rb_backgrounded = [NSMutableSet set];
        NSMutableArray *states = [NSMutableArray array];
        for (NSNumber *p in [rb_app_bundles.allKeys copy]) {
            if (pid > 0 && p.longValue != pid) continue;
            if (foreground) [rb_backgrounded removeObject:p]; else [rb_backgrounded addObject:p];
            id handle = rb_handles[p]; id st = handle ? rb_state_for(handle, YES) : nil;
            if (st) [states addObject:st];
            n++;
        }
        for (xpc_connection_t o in [rb_observers copy]) rb_push_states(o, states, foreground ? "host-foreground" : "host-background");
        RB_LOG("host-%s pid=%ld apps=%d observers=%lu\n", foreground ? "foreground" : "background", pid, n, (unsigned long)rb_observers.count);
    } });
    return n ? 0 : ESRCH;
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
        rb_queue = dispatch_queue_create("dev.frostline.display.runningboard", DISPATCH_QUEUE_SERIAL);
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


/* Which apps this one may take data from: the one question of ManagedConfiguration's service (profiled,
 * com.apple.managedconfiguration.profiled.public) an app cannot do without. When an extension has answered, ExtensionFoundation
 * hands its items to the app only if the extension is among allowedImportFromAppBundleIDs (_EXConcreteExtensionFilterItemsWithMCProfile;
 * READ). No profiled runs here, so nobody was on the list and every item was dropped: the app heard that its extension
 * was done, and got nothing (MEASURED).
 * A device without a management profile, as every one here is, allows all of them: the answer is the list that was asked about.
 * Any other message of that service stays what it was, a call that fails at once: it is not in this protocol. */
@protocol FrostlineOpenInAnswers
- (void)allowedImportFromAppBundleIDs:(NSArray<NSString *> *)ids importingAppBundleID:(NSString *)app importingIsManaged:(BOOL)managed completion:(void (^)(NSArray<NSString *> *, NSError *))reply;
@end
@interface FrostlineOpenIn : NSObject <NSXPCListenerDelegate, FrostlineOpenInAnswers>
@end
static FrostlineOpenIn *oi_host;
static NSXPCListener *oi_listener;
@implementation FrostlineOpenIn
- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)c {
    (void)listener;
    c.exportedInterface = [NSXPCInterface interfaceWithProtocol:@protocol(FrostlineOpenInAnswers)]; c.exportedObject = self; [c resume];
    return YES;
}
- (void)allowedImportFromAppBundleIDs:(NSArray<NSString *> *)ids importingAppBundleID:(NSString *)app importingIsManaged:(BOOL)managed completion:(void (^)(NSArray<NSString *> *, NSError *))reply {
    (void)managed; RB_LOG("open-in import into=%s from=%lu all allowed\n", app.UTF8String ?: "-", (unsigned long)ids.count);
    if (reply) reply(ids, nil);
}
@end
__attribute__((visibility("default"))) int cv_open_in_service_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    @autoreleasepool {
        oi_host = [FrostlineOpenIn new];
        oi_listener = [NSXPCListener anonymousListener]; oi_listener.delegate = oi_host; [oi_listener resume];
        NSXPCListenerEndpoint *endpoint = oi_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        mach_port_t right = xpc ? copy_listener_port(xpc) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        RB_LOG("open-in listening port=%u service=com.apple.managedconfiguration.profiled.public\n", right);
    }
    return 0;
}


/* lab 2 C61: LaunchServices' device identifier service (lsd's com.apple.lsd.advertisingidentifiers, NSXPC interface
 * +[_LSDDeviceIdentifierService XPCInterface], protocol _LSDDeviceIdentifierProtocol) in DisplayHost.
 * -[UIDevice identifierForVendor] asks it; without lsd the lookup answered 124 and the property was nil (MEASURED lab 2 t22ksN,
 * Kickstarter; lab 4 TRIAGE #15: Swiftfin force-unwraps it and exits as it connects). With lsd hosted it was not stable either
 * (two launches, two UUIDs, MEASURED t22ksS/t22ksS2): lsd's identifier store lives in the launch's prefix. Here an identifier is
 * SHA-256(device seed ‖ type ‖ vendor) with the UUID version-4 bits, the seed (LINUX_DISPLAY_DEVICE_ID_SEED, 32 bytes kept per
 * device by run.py) stable for the device, so it is stable across launches and shared by one vendor's apps, as on a simulator.
 * Vendor = the asking app's bundle identifier without its last component (Apple's rule for apps not from the App Store; one
 * component: the whole identifier). */
#include <CommonCrypto/CommonDigest.h>
@interface FrostlineDeviceIdentifiers : NSObject <NSXPCListenerDelegate>
@end
static NSData *did_seed;
static FrostlineDeviceIdentifiers *did_host;
static NSXPCListener *did_listener;
static NSString *did_vendor_for_pid(pid_t pid) {
    NSString *p = rb_executable_path(pid), *bid = nil;
    for (NSString *q = p; q.length > 1; q = q.stringByDeletingLastPathComponent)
        if ([q.pathExtension isEqualToString:@"app"] || [q.pathExtension isEqualToString:@"appex"]) { bid = [NSBundle bundleWithPath:q].bundleIdentifier; if ([q.pathExtension isEqualToString:@"app"]) break; }
    if (!bid.length) return nil;
    NSArray *c = [bid componentsSeparatedByString:@"."];
    return c.count > 1 ? [[c subarrayWithRange:NSMakeRange(0, c.count - 1)] componentsJoinedByString:@"."] : bid;
}
static NSUUID *did_uuid(NSInteger type, NSString *vendor) {
    if (!did_seed || !vendor.length) return nil;
    /* type 0 = vendor (-[UIDevice identifierForVendor], MEASURED); any other type (I: the advertising identifier) is the zero UUID a
     * simulator answers while tracking is not authorized */
    if (type != 0) { unsigned char z[16] = {0}; return [[NSUUID alloc] initWithUUIDBytes:z]; }
    NSMutableData *in = [did_seed mutableCopy];
    [in appendData:[[NSString stringWithFormat:@"|%ld|%@", (long)type, vendor] dataUsingEncoding:NSUTF8StringEncoding]];
    unsigned char h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(in.bytes, (CC_LONG)in.length, h);
    h[6] = (h[6] & 0x0f) | 0x40; h[8] = (h[8] & 0x3f) | 0x80;
    return [[NSUUID alloc] initWithUUIDBytes:h];
}
@implementation FrostlineDeviceIdentifiers
- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)c {
    (void)listener;
    id iface = rb_send0((id)objc_getClass("_LSDDeviceIdentifierService"), "XPCInterface");
    if (!iface) return NO;
    c.exportedInterface = iface; c.exportedObject = self; [c resume];
    return YES;
}
- (void)getIdentifierOfType:(NSInteger)type completionHandler:(void (^)(NSUUID *))reply {
    pid_t pid = [NSXPCConnection currentConnection].processIdentifier;
    NSString *vendor = did_vendor_for_pid(pid); NSUUID *u = did_uuid(type, vendor);
    RB_LOG("device-identifier pid=%d type=%ld vendor=%s uuid=%s\n", pid, (long)type, vendor.UTF8String ?: "-", u.UUIDString.UTF8String ?: "nil");
    if (reply) reply(u);
}
- (void)getIdentifierOfType:(NSInteger)type vendorName:(NSString *)vendor bundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSUUID *))reply {
    (void)bid; NSUUID *u = did_uuid(type, vendor);
    RB_LOG("device-identifier type=%ld vendor=%s (named) uuid=%s\n", (long)type, vendor.UTF8String ?: "-", u.UUIDString.UTF8String ?: "nil");
    if (reply) reply(u);
}
- (void)generateIdentifiersWithVendorName:(NSString *)v bundleIdentifier:(NSString *)b { (void)v; (void)b; }
- (void)clearIdentifiersForUninstallationWithVendorName:(NSString *)v bundleIdentifier:(NSString *)b { (void)v; (void)b; }
- (void)urlContainsDeviceIdentifierForAdvertising:(NSString *)u completionHandler:(void (^)(BOOL))reply { (void)u; if (reply) reply(NO); }
- (void)clearAllIdentifiersOfType:(NSInteger)t { (void)t; }
@end
__attribute__((visibility("default"))) int cv_device_identifier_service_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    const char *hex = getenv("LINUX_DISPLAY_DEVICE_ID_SEED");
    if (!copy_listener_port || !port || !hex || strlen(hex) != 64) return EINVAL;
    if (!dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_NOW | RTLD_GLOBAL) || !objc_getClass("_LSDDeviceIdentifierService")) return ENOTSUP;
    @autoreleasepool {
        unsigned char b[32]; for (int i = 0; i < 32; i++) { unsigned v = 0; if (sscanf(hex + 2 * i, "%2x", &v) != 1) return EINVAL; b[i] = (unsigned char)v; }
        did_seed = [NSData dataWithBytes:b length:32];
        Protocol *proto = objc_getProtocol("_LSDDeviceIdentifierProtocol");   /* NSXPC exports an object that conforms */
        if (proto) class_addProtocol([FrostlineDeviceIdentifiers class], proto);
        did_host = [FrostlineDeviceIdentifiers new];
        did_listener = [NSXPCListener anonymousListener]; did_listener.delegate = did_host; [did_listener resume];
        NSXPCListenerEndpoint *endpoint = did_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        mach_port_t right = xpc ? copy_listener_port(xpc) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        RB_LOG("device-identifier listening port=%u service=com.apple.lsd.advertisingidentifiers\n", right);
    }
    return 0;
}

/* A service that is there and does nothing: for a name whose absence harms its client. Safari's tab groups (WebBookmarks'
 * WBTabGroupSyncAgentProxy) ask com.apple.SafariBookmarksSyncAgent on one thread while the end of a refused connection takes that
 * very connection away on another, without a lock between the two (READ); when they meet, Safari ends with signal 11 as it starts
 * (MEASURED). iOS has the service, so there the connection stays.
 * The service syncs bookmarks, tabs and tab groups with iCloud. No phone here has an account, so there is nothing to sync: the
 * connection is taken and kept, what comes is let go unread, and whoever waits for an answer gets an error at once (libxpc
 * sends it when a request is let go), as from the refused connection before. */
static xpc_connection_t quiet_listener;
static NSMutableArray *quiet_peers;
__attribute__((visibility("default"))) int cv_quiet_service_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    @autoreleasepool {
        dispatch_queue_t queue = dispatch_queue_create("dev.frostline.display.quiet", DISPATCH_QUEUE_SERIAL);
        quiet_peers = [NSMutableArray array];
        quiet_listener = xpc_connection_create(NULL, queue);
        if (!quiet_listener) return ENOMEM;
        xpc_connection_set_event_handler(quiet_listener, ^(xpc_object_t event) {
            if (xpc_get_type(event) != XPC_TYPE_CONNECTION) return;
            xpc_connection_t peer = (xpc_connection_t)event;
            static unsigned long peers;
            [quiet_peers addObject:peer]; peers++;
            xpc_connection_set_target_queue(peer, queue);
            xpc_connection_set_event_handler(peer, ^(xpc_object_t message) {
                if (message == XPC_ERROR_CONNECTION_INVALID) [quiet_peers removeObjectIdenticalTo:peer];
            });
            if (rb_should_log(peers)) RB_LOG("quiet peer n=%lu pid=%d open=%lu\n", peers, rb_peer_pid(peer), (unsigned long)quiet_peers.count);
            xpc_connection_resume(peer);
        });
        xpc_connection_resume(quiet_listener);
        xpc_endpoint_t endpoint = xpc_endpoint_create(quiet_listener);
        mach_port_t right = endpoint ? copy_listener_port(endpoint) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        RB_LOG("quiet listening port=%u service=com.apple.SafariBookmarksSyncAgent\n", right);
    }
    return 0;
}
