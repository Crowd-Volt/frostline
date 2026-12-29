// lab 2 C17: hosted framework XPC services (port of lab 4 L4-0025 + L4-0033, the XPC-service role of the WebKit bridge,
// without the bridge; the GOT rebind helper is lab 4 L4-0003's wkb_rebind, unchanged).
//
// launchd_sim starts a framework XPC service (e.g. ExtensionFoundation.framework/XPCServices/extensionkitservice.xpc, the
// ExtensionKit discovery service com.apple.extensionkitservice) per client from launchd's per-service dictionary. Frostline has
// no launchd: DisplayHost hosts the genuine service executable as a demand job under the reserved service name (C16), with this
// library inserted and FROSTLINE_XPC_SERVICE=<name>. Then:
//  - xpc_main (called by the executable, Foundation's NSXPCListener serviceListener or ExtensionFoundation) becomes a
//    mach-service listener on the reserved name whose peers go to the genuine handler;
//  - BoardServices' XPCService domain asks libxpc for the service's own listener (xpc_connection_create_bs_service_listener),
//    which libxpc refuses outside launchd ("An XPC service cannot be launched directly", MEASURED lab 4): it gets a mach-service
//    listener on the reserved name (sub-services on <name>.<sub>), activated by the replaced +activateXPCService (L4-0033);
//  - xpc_get_instance answers the null UUID: the hosted service is one shared instance (libxpc traps outside a launchd instance:
//    MEASURED lab 4, _xpc_get_service_instance.cold.1 <- BoardServices __xpcInstance).
// Nothing here names a service: the name comes from the job (run.py), the handler from the genuine executable.
// Logged with the prefix "frostline-xpcservice".
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <xpc/xpc.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <unistd.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include "../linux-ui-observer/entry_patch.h"
#include "../linux-ui-observer/shared_slots.h"

extern xpc_connection_t fxs_xpc_connection_create_mach_service(const char *name, dispatch_queue_t q, uint64_t flags)
    __asm__("_xpc_connection_create_mach_service");
extern pid_t fxs_xpc_connection_get_pid(xpc_connection_t c) __asm__("_xpc_connection_get_pid");
extern void fxs_xpc_connection_activate(xpc_connection_t c) __asm__("_xpc_connection_activate");
#define FXS_MACH_SERVICE_LISTENER (1 << 0)
#define FXS_LOG(fmt, ...) do { fprintf(stderr, "frostline-xpcservice pid=%d " fmt "\n", getpid(), ##__VA_ARGS__); fflush(stderr); } while (0)

/* lab 4 L4-0003 wkb_rebind: every pointer slot in __got/__auth_got/__la_symbol_ptr/__nl_symbol_ptr of an image that holds
 * the resolved address of `old` is rewritten to `replacement` (dyld_sim does not apply an inserted image's __interpose tuples to
 * other images' binds: MEASURED lab 4 l4-wk6). */
static int fxs_rebind_image(const struct mach_header *mh0, intptr_t slide, const char *name, const void *old, const void *replacement) {
    int changed = 0;
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    if (!mh || mh->magic != MH_MAGIC_64) return 0;
    const struct load_command *lc = (const void *)(mh + 1);
    for (uint32_t c = 0; c < mh->ncmds; c++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const void *)lc;
        const struct section_64 *sec = (const void *)(seg + 1);
        for (uint32_t k = 0; k < seg->nsects; k++, sec++) {
            if (strcmp(sec->sectname, "__got") && strcmp(sec->sectname, "__auth_got") &&
                strcmp(sec->sectname, "__la_symbol_ptr") && strcmp(sec->sectname, "__nl_symbol_ptr")) continue;
            void **slots = (void **)(sec->addr + slide);
            for (uint64_t j = 0; j < sec->size / sizeof(void *); j++) {
                if (slots[j] != old) continue;
                uintptr_t page = (uintptr_t)&slots[j] & ~(uintptr_t)(getpagesize() - 1);
                kern_return_t kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);
                if (kr) kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE);
                if (kr) { FXS_LOG("rebind %s %s slot %p protect kr=%d", name ? name : "?", sec->sectname, (void *)&slots[j], kr); continue; }
                slots[j] = (void *)replacement;
                changed++;
            }
        }
    }
    return changed;
}
/* Whether an image is the one SUFFIX names (NULL = the main executable). */
static int fxs_image_is(const struct mach_header *mh, const char *name, const char *suffix) {
    if (!suffix) return mh && mh->filetype == MH_EXECUTE;
    size_t n = name ? strlen(name) : 0, k = strlen(suffix);
    return n >= k && !strcmp(name + n - k, suffix);
}

typedef void (*fxs_xpc_handler_t)(xpc_connection_t);
static _Atomic int fxs_bs_listener_made;
static xpc_connection_t fxs_bs_main_listener;

static xpc_connection_t fxs_bs_service_listener(const char *sub, dispatch_queue_t q) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    char buf[256];
    if (sub && *sub) { snprintf(buf, sizeof(buf), "%s.%s", name, sub); name = buf; }
    xpc_connection_t l = fxs_xpc_connection_create_mach_service(name, q, FXS_MACH_SERVICE_LISTENER);
    if (!sub || !*sub) { atomic_store(&fxs_bs_listener_made, 1); fxs_bs_main_listener = l; }
    FXS_LOG("bs service listener sub=%s -> %s %p", sub ? sub : "(main)", name, (__bridge void *)l);
    return l;
}
/* lab 2 C97: the service's run loop, as libxpc's _xpc_objc_main picks it. libxpc reads RunLoopType from the job's XPCService
 * dictionary (xpc_copy_bootstrap), which launchd builds for an app extension from the extension point's entry in
 * /System/Library/xpc/extensions.plist plus the bundle's own keys. "_UIApplicationMain" = _xpc_objc_uimain: UIApplicationMain
 * with _UIApplicationClass / _UIApplicationDelegateClass, so a UI extension (document picker, share and action extensions,
 * PhotosPicker) runs UIKit, its FBSWorkspace takes the host's scene and it draws. Frostline answers xpc_copy_bootstrap with
 * no dictionary (routine 711), so the hosted job read none and parked in dispatch_main: the extension started, its host
 * connected, but it never set up a scene (MEASURED t40 e10-e15: 0 UIS lookups, hosted tree nodes=0). Anything else keeps
 * dispatch_main (NSRunLoop / dispatch services as before). FROSTLINE_XPC_UIMAIN=0 = off. */
#include <crt_externs.h>
static NSDictionary *fxs_xpcservice_dictionary(void) {
    NSDictionary *info = [NSBundle mainBundle].infoDictionary;
    NSMutableDictionary *d = [NSMutableDictionary dictionary];
    NSDictionary *ext = [info[@"NSExtension"] isKindOfClass:[NSDictionary class]] ? info[@"NSExtension"] : nil;
    NSString *point = [ext[@"NSExtensionPointIdentifier"] isKindOfClass:[NSString class]] ? ext[@"NSExtensionPointIdentifier"] : nil;
    if (point) {   /* the simulator runtime root (the job's IPHONE_SIMULATOR_ROOT, as dyld_sim's), else where Foundation lives */
        NSMutableArray *roots = [NSMutableArray array];
        const char *envs[] = {"IPHONE_SIMULATOR_ROOT", "SIMULATOR_ROOT", "DYLD_ROOT_PATH"};
        for (unsigned i = 0; i < sizeof(envs) / sizeof(envs[0]); i++) { const char *v = getenv(envs[i]); if (v && *v) [roots addObject:[NSString stringWithUTF8String:v]]; }
        Dl_info di; const char *suffix = "/System/Library/Frameworks/Foundation.framework/Foundation";
        if (dladdr((const void *)&NSStringFromClass, &di) && di.dli_fname && strlen(di.dli_fname) >= strlen(suffix) &&
            !strcmp(di.dli_fname + strlen(di.dli_fname) - strlen(suffix), suffix))
            [roots addObject:[[NSString stringWithUTF8String:di.dli_fname] substringToIndex:strlen(di.dli_fname) - strlen(suffix)]];
        [roots addObject:@""];
        NSDictionary *bySdk = nil; NSString *used = nil;
        for (NSString *root in roots) {
            NSDictionary *sdks = [NSDictionary dictionaryWithContentsOfFile:[root stringByAppendingString:@"/System/Library/xpc/extensions.plist"]];
            if (!sdks) continue;
            used = root; bySdk = [sdks[point] isKindOfClass:[NSDictionary class]] ? sdks[point] : nil;
            break;
        }
        for (NSString *sdk in [bySdk.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
            NSDictionary *x = [bySdk[sdk] isKindOfClass:[NSDictionary class]] ? bySdk[sdk][@"XPCService"] : nil;
            if ([x isKindOfClass:[NSDictionary class]]) { [d addEntriesFromDictionary:x]; break; }
        }
        FXS_LOG("extension point %s: extensions.plist %s, entry %d", point.UTF8String, used ? (used.length ? used.UTF8String : "/") : "not found", bySdk != nil);
    }
    if ([info[@"XPCService"] isKindOfClass:[NSDictionary class]]) [d addEntriesFromDictionary:info[@"XPCService"]];
    if ([ext[@"RunLoopType"] isKindOfClass:[NSString class]]) d[@"RunLoopType"] = ext[@"RunLoopType"];   /* ExtensionKit appexes */
    return d;
}
static void fxs_run_service_loop(void) {
    const char *off = getenv("FROSTLINE_XPC_UIMAIN");
    NSDictionary *d = (off && !strcmp(off, "0")) ? nil : fxs_xpcservice_dictionary();
    if ([d[@"RunLoopType"] isEqual:@"_UIApplicationMain"]) {
        typedef int (*uimain_fn)(int, char **, NSString *, NSString *);
        uimain_fn um = (uimain_fn)dlsym(RTLD_DEFAULT, "UIApplicationMain");
        if (!um && dlopen("/System/Library/Frameworks/UIKit.framework/UIKit", RTLD_LAZY | RTLD_GLOBAL)) um = (uimain_fn)dlsym(RTLD_DEFAULT, "UIApplicationMain");
        NSString *app = [d[@"_UIApplicationClass"] isKindOfClass:[NSString class]] ? d[@"_UIApplicationClass"] : nil;
        NSString *del = [d[@"_UIApplicationDelegateClass"] isKindOfClass:[NSString class]] ? d[@"_UIApplicationDelegateClass"] : nil;
        FXS_LOG("run loop _UIApplicationMain (UIApplicationMain=%d app=%s delegate=%s)", um != NULL, app.UTF8String ?: "-", del.UTF8String ?: "-");
        if (um) um(*_NSGetArgc(), *_NSGetArgv(), app, del);
    } else if (d.count || [NSBundle mainBundle].infoDictionary[@"NSExtension"]) {
        FXS_LOG("run loop %s: dispatch_main (keys=%lu)", [d[@"RunLoopType"] description].UTF8String ?: "default", (unsigned long)d.count);
    }
    dispatch_main();
}
static void fxs_xpc_service_main(fxs_xpc_handler_t handler) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    FXS_LOG("%s: xpc_main intercepted, handler=%p bs_listener=%d", name, (void *)handler, atomic_load(&fxs_bs_listener_made));
    if (atomic_load(&fxs_bs_listener_made)) fxs_run_service_loop();   /* BoardServices already owns the name's listener */
    xpc_connection_t listener = fxs_xpc_connection_create_mach_service(name, dispatch_get_main_queue(), FXS_MACH_SERVICE_LISTENER);
    xpc_connection_set_event_handler(listener, ^(xpc_object_t peer) {
        if (xpc_get_type(peer) == XPC_TYPE_CONNECTION) {
            static _Atomic int n;
            if (atomic_fetch_add(&n, 1) < 32) FXS_LOG("%s: peer from pid %d", name, fxs_xpc_connection_get_pid(peer));
            if (handler) handler(peer); else xpc_connection_cancel(peer);
        } else {
            char *d = xpc_copy_description(peer); FXS_LOG("%s: listener event %s", name, d ? d : "?"); free(d);
        }
    });
    xpc_connection_resume(listener);
    fxs_run_service_loop();
}
static void fxs_xpc_get_instance(unsigned char *uuid) { if (uuid) memset(uuid, 0, 16); }

/* The libxpc entry points a service job's images must reach through us, and the images whose binds hold them (NULL = the main
 * executable). lab 2 C95: an extension job (RunningBoard extension launch) reaches xpc_main through PlugInKit's PKService. */
static struct fxs_target {
    const char *symbol; const void *replacement;
    int main;                       /* the main executable's binds too */
    const char *images[9];          /* image path suffixes, NULL-terminated */
    const void *old; int slots;     /* the resolved libxpc address (NULL = not yet), slots rewritten so far */
} fxs_targets[] = {
    {.symbol = "xpc_get_instance", .replacement = (const void *)&fxs_xpc_get_instance,
     .images = {"/BoardServices.framework/BoardServices", "/ExtensionFoundation.framework/ExtensionFoundation",
                "/Foundation.framework/Foundation", NULL}},
    {.symbol = "xpc_connection_create_bs_service_listener", .replacement = (const void *)&fxs_bs_service_listener,
     .images = {"/BoardServices.framework/BoardServices", NULL}},
    {.symbol = "xpc_main", .replacement = (const void *)&fxs_xpc_service_main, .main = 1,
     .images = {"/Foundation.framework/Foundation", "/ExtensionFoundation.framework/ExtensionFoundation",
                "/BoardServices.framework/BoardServices", "/PlugInKit.framework/PlugInKit",
                /* the other frameworks of iOS 26.5 that call it for a service (READ: their import lists); a helper of theirs ended with
                 * "An XPC service cannot be launched directly" (MEASURED: SetStoreUpdateService, which HomeKit's service asks) */
                "/BiomeFoundation.framework/BiomeFoundation", "/VoiceShortcutClient.framework/VoiceShortcutClient",
                "/AudioToolboxCore.framework/AudioToolboxCore", "/AccessibilityUIService.framework/AccessibilityUIService", NULL}},
};
#define FXS_TARGETS (sizeof(fxs_targets) / sizeof(fxs_targets[0]))

/* iOS 27 brings its libraries in Apple's own cache, where a library calls another one directly: there is no slot to rewrite, and an
 * extension's xpc_main ended its process ("An XPC service cannot be launched directly", MEASURED on 24B8117: 0 slots). So there the
 * function itself leads to ours, for every caller. iOS 26 keeps the slots, and nothing of it is written here. */
static int fxs_calls_are_direct(void) {
    static int direct = -1;
    if (direct < 0) direct = NSProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27;
    return direct;
}
/* b, br, ret (with or without a signed address): the function may end here */
static int fxs_may_end(uint32_t word) {
    return (word & 0xfc000000u) == 0x14000000u || (word & 0xfebff000u) == 0xd61f0000u;
}
/* Every call of the function at SITE goes to TO; Apple's own is not needed again, so nothing of it is kept. NULL when all is well. */
static const char *fxs_lead_entry(uint32_t *site, const void *to) {
    for (int i = 0; i < 4; i++)   /* 16 bytes are written, and all of them must be this function's */
        if (fxs_may_end(site[i])) return "off: the function is too short";
    uintptr_t page = (uintptr_t)getpagesize(), at = (uintptr_t)site & ~(page - 1);
    size_t size = (uintptr_t)site + 16 - at;
    if (mprotect((void *)at, size, PROT_READ | PROT_WRITE | PROT_EXEC)) return "off: no page to write";
    fl_entry_write(site, (uint64_t)to);
    return mprotect((void *)at, size, PROT_READ | PROT_EXEC) ? "on, its code page stays writable" : NULL;
}
static int fxs_rebind_into(struct fxs_target *t, const struct mach_header *mh, intptr_t slide, const char *name, int first) {
    int main = t->main && fxs_image_is(mh, name, NULL), hit = main;
    for (int k = 0; !hit && t->images[k]; k++) hit = fxs_image_is(mh, name, t->images[k]);
    int changed = hit ? fxs_rebind_image(mh, slide, name, t->old, t->replacement) : 0;
    if (changed) {
        t->slots += changed;
        FXS_LOG("%s rebound slots=%d (total %d) in %s%s", t->symbol, changed, t->slots, main ? "the main executable" : name,
                first ? " (first pass over the loaded images)" : "");
    }
    return changed;
}
/* An image's install name from its own LC_ID_DYLIB (NULL for the main executable): no search of the loaded images, as dladdr
 * would do for every dyld cache image under dyld_sim. */
static const char *fxs_install_name(const struct mach_header *mh0) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    if (!mh || mh->magic != MH_MAGIC_64) return NULL;
    const struct load_command *lc = (const void *)(mh + 1);
    for (uint32_t c = 0; c < mh->ncmds; c++, lc = (const void *)((const char *)lc + lc->cmdsize))
        if (lc->cmd == LC_ID_DYLIB) return (const char *)lc + ((const struct dylib_command *)lc)->dylib.name.offset;
    return NULL;
}
static void fxs_swap_activate_xpc_service(void) {
    /* +[BSServicesConfiguration activateXPCService] ends in libxpc's xpc_main (its GOT slot is not reached by the rebind) */
    static _Atomic int swapped;
    Class bsc = objc_getClass("BSServicesConfiguration");
    Method m = bsc ? class_getClassMethod(bsc, sel_registerName("activateXPCService")) : NULL;
    if (m && !atomic_exchange(&swapped, 1)) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self) {
            (void)self;
            FXS_LOG("+[BSServicesConfiguration activateXPCService] -> main queue (listener on the reserved name: %d)",
                    atomic_load(&fxs_bs_listener_made));
            if (!atomic_load(&fxs_bs_listener_made)) fxs_xpc_service_main(NULL);
            /* L4-0033: the genuine method ends in xpc_main, which activates the service's listener. */
            if (fxs_bs_main_listener) { fxs_xpc_connection_activate(fxs_bs_main_listener); FXS_LOG("bs listener activated"); }
            fxs_run_service_loop();
        }));
        FXS_LOG("+[BSServicesConfiguration activateXPCService] replaced");
    }
}
/* dyld calls this once for every image loaded before registration, then once per new image. Only the added image is rebound
 * (parity-ui-f profile, DocumentManager view service: rebinding every target image on every add walked all ~1200 images 9 times
 * per add, plus a search for the main executable per image, 0.62 s of its 0.72 s initializer phase). A target that resolves for
 * the first time gets one pass over every image loaded so far, so an image added before its symbol resolved is not missed. */
static void fxs_image_added(const struct mach_header *mh, intptr_t slide) {
    fxs_swap_activate_xpc_service();
    const char *name = fxs_install_name(mh);
    for (size_t t = 0; t < FXS_TARGETS; t++) {
        struct fxs_target *x = &fxs_targets[t];
        if (x->old) fxs_rebind_into(x, mh, slide, name, 0);
        else if ((x->old = dlsym(RTLD_DEFAULT, x->symbol))) {
            if (fxs_calls_are_direct()) FXS_LOG("%s leads to ours at its entry: %s", x->symbol, fxs_lead_entry((uint32_t *)x->old, x->replacement) ?: "on");
            for (uint32_t i = 0, count = _dyld_image_count(); i < count; i++)
                fxs_rebind_into(x, _dyld_get_image_header(i), _dyld_get_image_vmaddr_slide(i), _dyld_get_image_name(i), 1);
        }
    }
}

/* lab 2 C95 (diagnostic): an extension job that aborts says why. Apple's assertions leave their message in an image's
 * __DATA,__crash_info (crashreporter annotations) before abort(); the SIGABRT handler prints those messages and the
 * backtrace (image + offset) to the job's stderr, then aborts as before. FROSTLINE_XPC_ABORT_TRACE=0 = off. */
#include <execinfo.h>
#include <signal.h>
#include <mach-o/getsect.h>
struct fxs_crash_info { uint64_t version; uint64_t message; uint64_t signature; uint64_t backtrace; uint64_t message2; uint64_t thread; uint64_t dialog_mode; uint64_t abort_cause; };
static void fxs_abort_trace(int sig, siginfo_t *si, void *uc) {
    (void)si; (void)uc;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        unsigned long size = 0;
        const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header(i);
        uint8_t *d = mh ? getsectiondata(mh, "__DATA", "__crash_info", &size) : NULL;
        if (!d) d = mh ? getsectiondata(mh, "__DATA_DIRTY", "__crash_info", &size) : NULL;
        if (!d || size < sizeof(struct fxs_crash_info)) continue;
        struct fxs_crash_info *ci = (struct fxs_crash_info *)d;
        const char *name = _dyld_get_image_name(i), *base = name ? strrchr(name, '/') : NULL;
        if (ci->message) FXS_LOG("abort-trace crash-info image=%s message=%.900s", base ? base + 1 : "?", (const char *)ci->message);
        if (ci->message2) FXS_LOG("abort-trace crash-info image=%s message2=%.900s", base ? base + 1 : "?", (const char *)ci->message2);
    }
    void *frames[64]; int n = backtrace(frames, 64);
    for (int k = 0; k < n; k++) {
        Dl_info info; const char *img = "?"; uintptr_t off = 0;
        if (dladdr(frames[k], &info) && info.dli_fname) { img = strrchr(info.dli_fname, '/') ? strrchr(info.dli_fname, '/') + 1 : info.dli_fname; off = (uintptr_t)frames[k] - (uintptr_t)info.dli_fbase; }
        FXS_LOG("abort-trace frame=%d %s+0x%lx %s", k, img, (unsigned long)off, info.dli_sname ? info.dli_sname : "");
    }
    signal(sig, SIG_DFL); raise(sig);
}
static void fxs_uncaught(NSException *e) {
    FXS_LOG("abort-trace uncaught-exception name=%s reason=%.900s", e.name.UTF8String ?: "?", e.reason.UTF8String ?: "?");
}

/* lab 2 C113: file-system compat for hosted XPC services and extension jobs (scope: FROSTLINE_XPC_SERVICE jobs).
 * 1. (fgetxattr/flistxattr/fsetxattr/fremovexattr) Darling opens Darwin's event-only/no-follow descriptors (fpfs: O_NONBLOCK|O_NOFOLLOW|O_EVTONLY) as Linux O_PATH, and Linux
 *    answers fgetxattr/flistxattr on an O_PATH descriptor with EBADF; Darwin reads the attributes. FileProvider's fpfs item
 *    lookup reads its "com.apple.fileprovider.dir#N" attribute that way, so LocalStorageFileProvider failed every item ("can't
 *    obtain VFSItem ... [9: Bad file descriptor]", MEASURED t51 k6/k7 strace). On EBADF of a descriptor that F_GETPATH still
 *    names, the call is answered by path, without following a final symlink (the descriptor was opened O_NOFOLLOW).
 * 2. ffsctl _IOR('J', 74, uint64_t) asks APFS for a file's parent sync root (FileProvider fpfs_fget_parent_syncroot). Darling's
 *    ffsctl answers ENOTTY for every selector (D09), which fpfs_fgetfileattrs_detailed treats as a failure; on APFS a file
 *    outside any sync root answers 0 with root id 0 (V, FileProvider 23F77), which is the truth here: no Linux file is in one.
 *    FSIOC_CAS_BSDFLAGS (GenerationalStorage's GSFchflags sets UF_TRACKED on a file before it names it) also answered ENOTTY,
 *    so every file item failed ("can't obtain VFSItem ... [45: Operation not supported]", MEASURED t51 i3): the swap is
 *    answered as matched. Linux stores no BSD flags, so a later stat still shows the old flags (as on a filesystem without them).
 *    Then GenerationalStorage reads the file's document ID (getattrlist ATTR_CMN_FLAGS|ATTR_CMN_DOCUMENT_ID): APFS gives a tracked
 *    file one, Darling answers 0 (or leaves the attribute out), and GSLibraryGetOrAllocateDocumentId fell through to the GS daemon
 *    (not hosted): "can't obtain VFSItem ... [25]" (MEASURED t51 k14-k19; V GenerationalStorage 23F77). A document ID of 0 for a
 *    regular file or directory is answered with its inode number (32 bits, never 0), which is stable for the file's life.
 *    Opening an item by its file id uses macOS's volfs path "/.vol/<device>/<file id>" when no simulator host answers
 *    sim_openByID (FileProvider fpfs_openbyid64_np, V 23F77; a Mac's CoreSimulator serves com.apple.FileProvider.sim2host).
 *    Darling has no volfs, so picking a file failed ("Cannot get URL for item ID localstorage/did=N": -1005, MEASURED t51 i8-i11).
 *    open/openat of such a path resolve it: Darling's fsgetpath first, else a bounded walk of the device home (HOME, depth 12,
 *    50,000 entries) for the same device and inode, then the real call on that path.
 * 3. FSEventsCopyUUIDForDevice asks fseventsd for a volume's UUID; a simulator gets the Mac's fseventsd, Frostline hosts none, so it
 *    answered NULL and LocalStorageFileProvider could not form any item's identifier: the root item was "The file doesn't
 *    exist" (-1005) with every file call succeeding (MEASURED t51 k8-k11). When the genuine call answers NULL, the device's data
 *    volume gets a stable name-based UUID (SHA-1 of "frostline-data-volume:" + SIMULATOR_UDID, else HOME; RFC 4122 v5 bits).
 *    MEASURED t51 k12: "On My iPhone is Empty" instead of "Content Unavailable".
 * Rebound per image in every loaded image's GOT (resolved-value match). FROSTLINE_XPC_FS_COMPAT=0 = off. */
#include <sys/xattr.h>
#include <execinfo.h>
#include <fcntl.h>
#include <errno.h>
#include <sys/param.h>
#include <CommonCrypto/CommonDigest.h>
#include <CoreFoundation/CoreFoundation.h>
#include <sys/attr.h>
#include <sys/stat.h>
#include <stdarg.h>
#include <dirent.h>
#include <sys/fsgetpath.h>
#include "../linux-ui-observer/file_by_number.h"
#include <sys/mount.h>
#define FXS_FS_N 10
static void *fxs_fs_old[FXS_FS_N], *fxs_fs_new[FXS_FS_N];
static ssize_t (*fxs_real_fgetxattr)(int, const char *, void *, size_t, uint32_t, int);
static ssize_t (*fxs_real_flistxattr)(int, char *, size_t, int);
static int (*fxs_real_ffsctl)(int, unsigned long, void *, unsigned int);
static CFUUIDRef (*fxs_real_fsuuid)(dev_t);
static int (*fxs_real_getattrlist)(const char *, void *, void *, size_t, unsigned int), (*fxs_real_fgetattrlist)(int, void *, void *, size_t, unsigned int);
static _Atomic unsigned long fxs_fs_docid, fxs_fs_volfs;
static int (*fxs_real_open)(const char *, int, ...), (*fxs_real_openat)(int, const char *, int, ...);
static int fxs_volfs(const char *path, char *out) {   /* "/.vol/<dev>/<id>" -> a path on that device with that inode */
    if (!path || strncmp(path, "/.vol/", 6)) return 0;
    char *end; long dev = strtol(path + 6, &end, 10); if (*end != '/') return 0;
    unsigned long long id = strtoull(end + 1, &end, 10); if (*end || !id) return 0;
    fsid_t fsid = {{(int32_t)dev, 0}};
    if (fsgetpath(out, MAXPATHLEN, &fsid, id) > 0) return 1;
    const char *home = getenv("HOME"); unsigned budget = 50000;
    return home && fl_file_by_number(home, (dev_t)dev, (ino_t)id, 12, &budget, out);
}
static int fxs_open(const char *p, int fl, ...) {
    int m = 0; if (fl & O_CREAT) { va_list ap; va_start(ap, fl); m = va_arg(ap, int); va_end(ap); }
    char r[MAXPATHLEN];
    if (p && p[0] == '/' && p[1] == '.' && fxs_volfs(p, r)) { if (!atomic_fetch_add(&fxs_fs_volfs, 1)) FXS_LOG("fs-compat volfs open by id"); p = r; }
    return fxs_real_open(p, fl, m);
}
static int fxs_openat(int fd, const char *p, int fl, ...) {
    int m = 0; if (fl & O_CREAT) { va_list ap; va_start(ap, fl); m = va_arg(ap, int); va_end(ap); }
    char r[MAXPATHLEN];
    if (p && p[0] == '/' && p[1] == '.' && fxs_volfs(p, r)) { if (!atomic_fetch_add(&fxs_fs_volfs, 1)) FXS_LOG("fs-compat volfs open by id"); p = r; }
    return fxs_real_openat(fd, p, fl, m);
}
static void fxs_docid(const struct attrlist *al, void *buf, size_t size, const struct stat *st) {
    if (!al || al->bitmapcount != ATTR_BIT_MAP_COUNT || !(al->commonattr & ATTR_CMN_DOCUMENT_ID) || size < 8) return;
    if (!S_ISREG(st->st_mode) && !S_ISDIR(st->st_mode)) return;
    static const struct { uint32_t bit, size; } before[] = {{ATTR_CMN_NAME, 8}, {ATTR_CMN_DEVID, 4}, {ATTR_CMN_FSID, 8}, {ATTR_CMN_OBJTYPE, 4},
        {ATTR_CMN_OBJTAG, 4}, {ATTR_CMN_OBJID, 8}, {ATTR_CMN_OBJPERMANENTID, 8}, {ATTR_CMN_PAROBJID, 8}, {ATTR_CMN_SCRIPT, 4},
        {ATTR_CMN_CRTIME, 16}, {ATTR_CMN_MODTIME, 16}, {ATTR_CMN_CHGTIME, 16}, {ATTR_CMN_ACCTIME, 16}, {ATTR_CMN_BKUPTIME, 16},
        {ATTR_CMN_FNDRINFO, 32}, {ATTR_CMN_OWNERID, 4}, {ATTR_CMN_GRPID, 4}, {ATTR_CMN_ACCESSMASK, 4}, {ATTR_CMN_FLAGS, 4}, {ATTR_CMN_GEN_COUNT, 4}};
    size_t off = 4 + ((al->commonattr & ATTR_CMN_RETURNED_ATTRS) ? sizeof(attribute_set_t) : 0);
    for (size_t i = 0; i < sizeof before / sizeof before[0]; i++) if (al->commonattr & before[i].bit) off += before[i].size;
    uint32_t *len = buf, docid = (uint32_t)st->st_ino ? (uint32_t)st->st_ino : 1;
    int last = !(al->commonattr & ~(ATTR_CMN_DOCUMENT_ID * 2 - 1)) && !al->volattr && !al->dirattr && !al->fileattr && !al->forkattr;
    if (*len >= off + 4) { if (*(uint32_t *)((char *)buf + off)) return; }   /* present: 0 is replaced, an ID is kept */
    else if (*len == off && last && size >= off + 4) *len = (uint32_t)(off + 4);   /* left out at the end: appended */
    else return;
    *(uint32_t *)((char *)buf + off) = docid;
    if (al->commonattr & ATTR_CMN_RETURNED_ATTRS) ((attribute_set_t *)((char *)buf + 4))->commonattr |= ATTR_CMN_DOCUMENT_ID;
    if (!atomic_fetch_add(&fxs_fs_docid, 1)) FXS_LOG("fs-compat document id 0 -> inode (APFS tracked-file answer)");
}
static int fxs_getattrlist(const char *p, void *al, void *buf, size_t size, unsigned int o) {
    int r = fxs_real_getattrlist(p, al, buf, size, o); int e = errno; struct stat st;
    if (!r && al && (((struct attrlist *)al)->commonattr & ATTR_CMN_DOCUMENT_ID) && !((o & FSOPT_NOFOLLOW) ? lstat(p, &st) : stat(p, &st))) fxs_docid(al, buf, size, &st);
    errno = e; return r;
}
static int fxs_fgetattrlist(int fd, void *al, void *buf, size_t size, unsigned int o) {
    int r = fxs_real_fgetattrlist(fd, al, buf, size, o); int e = errno; struct stat st;
    if (!r && al && (((struct attrlist *)al)->commonattr & ATTR_CMN_DOCUMENT_ID) && !fstat(fd, &st)) fxs_docid(al, buf, size, &st);
    errno = e; return r;
}
static _Atomic unsigned long fxs_fs_byname, fxs_fs_syncroot, fxs_fs_uuid, fxs_fs_cas, fxs_fs_other;
static int fxs_fd_path(int fd, char *p) { p[0] = 0; return fcntl(fd, F_GETPATH, p) == 0 && p[0] == '/'; }
static ssize_t fxs_fgetxattr(int fd, const char *n, void *v, size_t sz, uint32_t pos, int o) {
    ssize_t r = fxs_real_fgetxattr(fd, n, v, sz, pos, o); int e = errno; char p[MAXPATHLEN];
    if (r < 0 && e == EBADF && fxs_fd_path(fd, p)) { if (!atomic_fetch_add(&fxs_fs_byname, 1)) FXS_LOG("fs-compat fgetxattr by path (O_PATH descriptor)");
        return getxattr(p, n, v, sz, pos, o | XATTR_NOFOLLOW); }
    errno = e; return r;
}
static int (*fxs_real_fsetxattr)(int, const char *, const void *, size_t, uint32_t, int), (*fxs_real_fremovexattr)(int, const char *, int);
static int fxs_fsetxattr(int fd, const char *n, const void *v, size_t sz, uint32_t pos, int o) {
    int r = fxs_real_fsetxattr(fd, n, v, sz, pos, o), e = errno; char p[MAXPATHLEN];
    if (r < 0 && e == EBADF && fxs_fd_path(fd, p)) { atomic_fetch_add(&fxs_fs_byname, 1); return setxattr(p, n, v, sz, pos, o | XATTR_NOFOLLOW); }
    errno = e; return r;
}
static int fxs_fremovexattr(int fd, const char *n, int o) {
    int r = fxs_real_fremovexattr(fd, n, o), e = errno; char p[MAXPATHLEN];
    if (r < 0 && e == EBADF && fxs_fd_path(fd, p)) { atomic_fetch_add(&fxs_fs_byname, 1); return removexattr(p, n, o | XATTR_NOFOLLOW); }
    errno = e; return r;
}
static ssize_t fxs_flistxattr(int fd, char *nb, size_t sz, int o) {
    ssize_t r = fxs_real_flistxattr(fd, nb, sz, o); int e = errno; char p[MAXPATHLEN];
    if (r < 0 && e == EBADF && fxs_fd_path(fd, p)) { atomic_fetch_add(&fxs_fs_byname, 1); return listxattr(p, nb, sz, o | XATTR_NOFOLLOW); }
    errno = e; return r;
}
static int fxs_ffsctl(int fd, unsigned long cmd, void *d, unsigned int o) {
    int r = fxs_real_ffsctl(fd, cmd, d, o), e = errno;
    if (r && e == ENOTTY && (uint32_t)cmd == 0x40084a4aU && d) {   /* _IOR('J', 74, uint64_t): parent sync root -> none */
        *(uint64_t *)d = 0; if (!atomic_fetch_add(&fxs_fs_syncroot, 1)) FXS_LOG("fs-compat ffsctl parent-syncroot: none"); return 0; }
    if (r && e == ENOTTY && (uint32_t)cmd == 0xc00c4114U && d) {   /* FSIOC_CAS_BSDFLAGS _IOWR('A', 20, {expected, new, actual}), V GenerationalStorage GSFchflags */
        uint32_t *f = d; f[2] = f[0];   /* the swap "matched": Linux keeps no BSD flags (UF_TRACKED), so nothing else changes */
        if (!atomic_fetch_add(&fxs_fs_cas, 1)) FXS_LOG("fs-compat ffsctl cas-bsdflags: matched (flags not stored)"); return 0; }
    if (r && e == ENOTTY && atomic_fetch_add(&fxs_fs_other, 1) < 12) {   /* diagnostic: selectors left unanswered (D09 ENOTTY) */
        void *bt[4]; int n = backtrace(bt, 4); Dl_info di; const char *who = n > 1 && dladdr(bt[1], &di) && di.dli_sname ? di.dli_sname : "?";
        FXS_LOG("fs-compat ffsctl selector=0x%08x ENOTTY caller=%s", (uint32_t)cmd, who); }
    errno = e; return r;
}
static CFUUIDRef fxs_fsuuid(dev_t dev) {
    CFUUIDRef u = fxs_real_fsuuid(dev);
    if (u) return u;
    const char *seed = getenv("SIMULATOR_UDID"); if (!seed || !*seed) seed = getenv("HOME");
    char in[512]; snprintf(in, sizeof in, "frostline-data-volume:%s", seed ? seed : "device");
    unsigned char h[20];
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    CC_SHA1(in, (CC_LONG)strlen(in), h);   /* a name-based UUID (v5), not security */
#pragma clang diagnostic pop
    h[6] = (unsigned char)((h[6] & 0x0f) | 0x50); h[8] = (unsigned char)((h[8] & 0x3f) | 0x80);
    CFUUIDBytes b; memcpy(&b, h, sizeof b);
    if (!atomic_fetch_add(&fxs_fs_uuid, 1)) FXS_LOG("fs-compat FSEventsCopyUUIDForDevice dev=%d: no fseventsd, data-volume UUID", (int)dev);
    return CFUUIDCreateFromUUIDBytes(kCFAllocatorDefault, b);
}
static void fxs_fs_image_added(const struct mach_header *mh0, intptr_t slide) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    if (!mh || mh->magic != MH_MAGIC_64) return;
    const struct load_command *lc = (const void *)(mh + 1);
    for (uint32_t c = 0; c < mh->ncmds; c++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const void *)lc; const struct section_64 *sec = (const void *)(seg + 1);
        for (uint32_t k = 0; k < seg->nsects; k++, sec++) {
            if (strcmp(sec->sectname, "__got") && strcmp(sec->sectname, "__auth_got") && strcmp(sec->sectname, "__la_symbol_ptr") &&
                strcmp(sec->sectname, "__nl_symbol_ptr")) continue;
            void **slots = (void **)(sec->addr + slide);
            for (uint64_t j = 0; j < sec->size / sizeof(void *); j++)
                for (int t = 0; t < FXS_FS_N; t++) {
                    if (!fxs_fs_old[t] || slots[j] != fxs_fs_old[t]) continue;
                    uintptr_t page = (uintptr_t)&slots[j] & ~(uintptr_t)(getpagesize() - 1);
                    kern_return_t kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);
                    if (kr) kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE);
                    if (!kr) slots[j] = fxs_fs_new[t];
                    break;
                }
        }
    }
    fl_shared_rebind(mh0, slide, fxs_fs_old, fxs_fs_new, FXS_FS_N);
}
static void fxs_fs_compat_init(void) {
    const char *fc = getenv("FROSTLINE_XPC_FS_COMPAT");
    if (fc && !strcmp(fc, "0")) { FXS_LOG("fs-compat off"); return; }
    const char *n[FXS_FS_N] = {"fgetxattr", "flistxattr", "ffsctl", "FSEventsCopyUUIDForDevice", "getattrlist", "fgetattrlist", "open", "openat",
                               "fsetxattr", "fremovexattr"};
    void *w[FXS_FS_N] = {(void *)fxs_fgetxattr, (void *)fxs_flistxattr, (void *)fxs_ffsctl, (void *)fxs_fsuuid, (void *)fxs_getattrlist,
                         (void *)fxs_fgetattrlist, (void *)fxs_open, (void *)fxs_openat, (void *)fxs_fsetxattr, (void *)fxs_fremovexattr};
    for (int t = 0; t < FXS_FS_N; t++) { fxs_fs_old[t] = dlsym(RTLD_DEFAULT, n[t]); fxs_fs_new[t] = w[t]; }
    fxs_real_fgetxattr = fxs_fs_old[0]; fxs_real_flistxattr = fxs_fs_old[1]; fxs_real_ffsctl = fxs_fs_old[2];
    fxs_real_fsuuid = (CFUUIDRef (*)(dev_t))fxs_fs_old[3];   /* NULL when CoreServices is not loaded: that slot stays unbound */
    fxs_real_getattrlist = fxs_fs_old[4]; fxs_real_fgetattrlist = fxs_fs_old[5];
    if (!fxs_real_getattrlist || !fxs_real_fgetattrlist) { fxs_fs_old[4] = fxs_fs_old[5] = NULL; }
    fxs_real_open = fxs_fs_old[6]; fxs_real_openat = fxs_fs_old[7];
    fxs_real_fsetxattr = fxs_fs_old[8]; fxs_real_fremovexattr = fxs_fs_old[9];
    if (!fxs_real_fsetxattr || !fxs_real_fremovexattr) { fxs_fs_old[8] = fxs_fs_old[9] = NULL; }
    if (!fxs_real_open || !fxs_real_openat) { fxs_fs_old[6] = fxs_fs_old[7] = NULL; }
    if (!fxs_real_fgetxattr || !fxs_real_flistxattr || !fxs_real_ffsctl) { FXS_LOG("fs-compat missing symbols"); return; }
    _dyld_register_func_for_add_image(fxs_fs_image_added);   /* every image loaded so far, then each new one */
}

__attribute__((constructor)) static void fxs_init(void) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    if (!name || !*name) return;
    FXS_LOG("xpc-service role loaded for %s", name);
    const char *at = getenv("FROSTLINE_XPC_ABORT_TRACE");
    if (!at || strcmp(at, "0")) {   /* lab 2 C95 (diagnostic) */
        struct sigaction sa; memset(&sa, 0, sizeof(sa)); sa.sa_sigaction = fxs_abort_trace; sa.sa_flags = SA_SIGINFO;
        sigaction(SIGABRT, &sa, NULL);
        NSSetUncaughtExceptionHandler(fxs_uncaught);
    }
    _dyld_register_func_for_add_image(fxs_image_added);
    fxs_fs_compat_init();   /* lab 2 C113 */
}
