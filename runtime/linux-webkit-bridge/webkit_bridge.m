/* Frostline lab 4 (L4-0003): BrowserEngineKit extension-launch bridge for WKWebView.
 *
 * iOS 26.5 WebKit launches its helpers (WebContent, Networking, GPU) as ExtensionKit app extensions through
 * BrowserEngineKit: +[BEWebContentProcess webContentProcessWithBundleID:interruptionHandler:completion:] and the
 * Networking/Rendering twins, then -[process makeLibXPCConnectionError:] and WebKit's own bootstrap message over that
 * libxpc connection (MEASURED: WebKit ProcessLauncher::launchProcess, ExtensionProcess::makeLibXPCConnection). Frostline
 * has no lsd/pkd/ExtensionFoundation host, so the factories never complete (MEASURED: WKProbe l4-wk4 stays at
 * loadHTMLString, no navigation callback).
 *
 * One dylib, two roles:
 *  - UI process (inserted next to LinuxUIObserver.dylib): the three factories are replaced. Each launch spawns (raw clone + execve of mldr, as the provider launcher does)
 *    the genuine helper executable from the runtime view as a Darling child, with this dylib as its only insert and a
 *    private service name org.frostline.webkit.<id>.<ppid>.<n>. The process object is a runtime subclass of the genuine
 *    BE class; makeLibXPCConnectionError: returns xpc_connection_create_mach_service(name). The DisplayHost bootstrap
 *    provider (L4-0002) reserves such names on first lookup or check-in, so messages queue until the helper checks in.
 *  - Helper (FROSTLINE_WK_SERVICE set): NSExtensionMain is interposed. The helper's own WKProcessExtension subclass is
 *    instantiated (its init calls setSharedInstance:), the listener checks in the private name, and every peer goes to
 *    WebKit's exported ExtensionEventHandler (= WebKit::XPCServiceEventHandler), exactly what the helper's
 *    handle(xpcConnection:) does. WebKit's bootstrap dictionary, its Mach rights and IPC are then WebKit's own.
 *
 * Software rendering defaults (UI process): WebKit2GPUProcessForDOMRendering=NO (MEASURED override site,
 * WebPageProxy::useGPUProcessForDOMRenderingEnabled reads standardUserDefaults objectForKey:).
 * Everything is logged with the prefix "frostline-wkbridge". */
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <xpc/xpc.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <sys/mman.h>
#include <signal.h>
#include <stdatomic.h>
#include <sys/wait.h>
#include <pthread.h>
#include <execinfo.h>
#include <sys/ucontext.h>
#include <unistd.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include <malloc/malloc.h>
#include "../linux-ui-observer/shared_slots.h"
#include "wkb_webgl.h"   /* helper roles (wkb_helpers) and the WebGL receipt (run.py --webgl) */

extern char **environ;
/* Exported by libxpc in the simulator runtime; the iOS SDK headers mark them unavailable. */
extern xpc_connection_t wkb_xpc_connection_create_mach_service(const char *name, dispatch_queue_t q, uint64_t flags)
    __asm__("_xpc_connection_create_mach_service");
extern pid_t wkb_xpc_connection_get_pid(xpc_connection_t c) __asm__("_xpc_connection_get_pid");
#define WKB_MACH_SERVICE_LISTENER (1 << 0)
/* the iOS SDK ships no <servers/bootstrap.h> */
extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_check_in(mach_port_t bp, const char *name, mach_port_t *port);
extern int NSExtensionMain(int argc, char *argv[]);

#define WKB_LOG(fmt, ...) do { fprintf(stderr, "frostline-wkbridge pid=%d " fmt "\n", getpid(), ##__VA_ARGS__); fflush(stderr); } while (0)

static const char *wkb_self_path(void) {
    static char path[1024];
    if (!path[0]) { Dl_info info; if (dladdr((const void *)&wkb_self_path, &info) && info.dli_fname) strlcpy(path, info.dli_fname, sizeof(path)); }
    return path;
}



/* The main executable's dyld image index (in dyld_sim image 0 is the first inserted library: MEASURED l4-wk12). */
static int32_t wkb_main_index(void) {
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const struct mach_header *h = _dyld_get_image_header(i);
        if (h && h->filetype == MH_EXECUTE) return (int32_t)i;
    }
    return -1;
}

/* GOT rebinding (dyld_sim here does not apply this image's __interpose tuples to other images' binds: MEASURED
 * l4-wk6). Every pointer slot in __got/__auth_got/__la_symbol_ptr/__nl_symbol_ptr of the matching images that holds
 * the resolved address of `old` is rewritten to `replacement`. suffix NULL = the main executable only. Where the library has no table
 * of its own (iOS 27) its stubs are aimed at an entry of ours (shared_slots.h). */
static int wkb_rebind(const char *suffix, const void *old, const void *replacement) {
    int changed = 0;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const char *name = _dyld_get_image_name(i);
        if (suffix ? (!name || strlen(name) < strlen(suffix) || strcmp(name + strlen(name) - strlen(suffix), suffix)) : (int32_t)i != wkb_main_index()) continue;
        const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header(i);
        intptr_t slide = _dyld_get_image_vmaddr_slide(i);
        changed += fl_stubs_rebind(_dyld_get_image_header(i), slide, old, replacement);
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
                    if (kr) { WKB_LOG("rebind %s %s slot %p protect kr=%d", name, sec->sectname, (void *)&slots[j], kr); continue; }
                    slots[j] = (void *)replacement;
                    changed++;
                }
            }
        }
    }
    return changed;
}

/* Rebind every GOT slot of the main executable whose target's dladdr symbol contains both substrings. */
static int wkb_rebind_named(const char *suffix, const char *a, const char *b, const void *replacement) {
    (void)suffix;
    int changed = 0;
    int32_t mi = wkb_main_index();
    if (mi < 0) return 0;
    const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header((uint32_t)mi);
    intptr_t slide = _dyld_get_image_vmaddr_slide((uint32_t)mi);
    const struct load_command *lc = (const void *)(mh + 1);
    for (uint32_t c = 0; c < mh->ncmds; c++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const void *)lc;
        const struct section_64 *sec = (const void *)(seg + 1);
        for (uint32_t k = 0; k < seg->nsects; k++, sec++) {
            if (strcmp(sec->sectname, "__got") && strcmp(sec->sectname, "__auth_got")) continue;
            void **slots = (void **)(sec->addr + slide);
            for (uint64_t j = 0; j < sec->size / sizeof(void *); j++) {
                Dl_info info;
                if (!slots[j] || !dladdr(slots[j], &info)) continue;
                if (getenv("FROSTLINE_WK_GOTLOG"))
                    WKB_LOG("got slot %p -> %p %s+%ld (%s)", (void *)&slots[j], slots[j], info.dli_sname ? info.dli_sname : "?",
                            info.dli_saddr ? (long)((char *)slots[j] - (char *)info.dli_saddr) : -1L, info.dli_fname);
                if (!info.dli_sname || info.dli_saddr != slots[j]) continue;
                if (!strstr(info.dli_sname, a) || !strstr(info.dli_sname, b)) continue;
                uintptr_t page = (uintptr_t)&slots[j] & ~(uintptr_t)(getpagesize() - 1);
                kern_return_t kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);
                if (kr) kr = vm_protect(mach_task_self(), (vm_address_t)page, (vm_size_t)getpagesize(), 0, VM_PROT_READ | VM_PROT_WRITE);
                WKB_LOG("rebind-named slot %p %s (%s) kr=%d", (void *)&slots[j], info.dli_sname, info.dli_fname, kr);
                if (kr) continue;
                slots[j] = (void *)replacement;
                changed++;
            }
        }
    }
    return changed;
}

/* Helper diagnostics: helpers inherit OS_ACTIVITY_MODE=disable and have no observer, so a WebKit CRASH() is silent
 * (MEASURED l4-wk13: WebContent exit 0x84 with no log). Fatal signals print pc, fault address and a dladdr backtrace
 * once, then re-raise with the default action. */
static void wkb_fatal(int sig, siginfo_t *si, void *ctx) {
    static volatile int once;
    if (!once) {
        once = 1;
        ucontext_t *uc = ctx;
        uintptr_t pc = uc && uc->uc_mcontext ? (uintptr_t)uc->uc_mcontext->__ss.__pc : 0;
        uintptr_t lr = uc && uc->uc_mcontext ? (uintptr_t)uc->uc_mcontext->__ss.__lr : 0;
        Dl_info i1 = {0}, i2 = {0}; dladdr((void *)pc, &i1); dladdr((void *)lr, &i2);
        fprintf(stderr, "frostline-wkbridge pid=%d helper FATAL signal=%d code=%d addr=%p pc=%p %s+0x%lx (%s) lr=%p %s+0x%lx\n",
                getpid(), sig, si ? si->si_code : 0, si ? si->si_addr : NULL, (void *)pc,
                i1.dli_sname ? i1.dli_sname : "?", i1.dli_saddr ? (unsigned long)(pc - (uintptr_t)i1.dli_saddr) : 0UL,
                i1.dli_fname ? strrchr(i1.dli_fname, '/') + 1 : "?", (void *)lr,
                i2.dli_sname ? i2.dli_sname : "?", i2.dli_saddr ? (unsigned long)(lr - (uintptr_t)i2.dli_saddr) : 0UL);
        if (pc) { uint32_t insn = 0; memcpy(&insn, (void *)pc, 4); fprintf(stderr, "frostline-wkbridge pid=%d helper FATAL insn=0x%08x\n", getpid(), insn); }
        void *frames[48]; int n = backtrace(frames, 48);
        for (int k = 0; k < n; k++) {
            Dl_info d = {0}; dladdr(frames[k], &d);
            fprintf(stderr, "frostline-wkbridge pid=%d helper FATAL frame %d %p %s+0x%lx (%s)\n", getpid(), k, frames[k],
                    d.dli_sname ? d.dli_sname : "?", d.dli_saddr ? (unsigned long)((char *)frames[k] - (char *)d.dli_saddr) : 0UL,
                    d.dli_fname ? strrchr(d.dli_fname, '/') + 1 : "?");
        }
        fflush(stderr);
    }
    signal(sig, SIG_DFL);
    raise(sig);
}
static void wkb_install_fatal(void) {
    struct sigaction sa; memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = wkb_fatal; sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    int sigs[] = { SIGILL, SIGTRAP, SIGSEGV, SIGBUS, SIGABRT, SIGFPE };
    for (unsigned k = 0; k < sizeof(sigs) / sizeof(sigs[0]); k++) sigaction(sigs[k], &sa, NULL);
}

/* Sandbox extensions (stage 2, loadFileURL:allowingReadAccessToURL:): Darling has no __mac_syscall (syscall 381 is
 * ENOSYS), so libsystem_sandbox cannot issue the read-access token the UI process hands to WebContent and WebKit
 * refuses the load "because it is outside the sandbox" (MEASURED l4-s2-r2). Nothing here is sandboxed, so in WebKit's
 * image only: issue returns a token naming the path, consume returns a handle, release succeeds. */
static _Atomic int64_t wkb_sb_handles = 1;
static char *wkb_sb_issue_file(const char *cls, const char *path, uint32_t flags) {
    WKB_LOG("sandbox_extension_issue_file class=%s path=%s flags=0x%x -> token", cls ? cls : "-", path ? path : "-", flags);
    char *t = NULL; asprintf(&t, "frostline-sandbox-extension;%s;%s", cls ? cls : "", path ? path : ""); return t;
}
static char *wkb_sb_issue_generic(const char *cls, const char *what, uint32_t flags) {
    WKB_LOG("sandbox_extension_issue class=%s what=%s flags=0x%x -> token", cls ? cls : "-", what ? what : "-", flags);
    char *t = NULL; asprintf(&t, "frostline-sandbox-extension;%s;%s", cls ? cls : "", what ? what : ""); return t;
}
static int64_t wkb_sb_consume(const char *token) {
    int64_t h = atomic_fetch_add(&wkb_sb_handles, 1);
    WKB_LOG("sandbox_extension_consume %.80s -> %lld", token ? token : "(null)", (long long)h); return h;
}
static int wkb_sb_release(int64_t h) { (void)h; return 0; }
static void wkb_rebind_sandbox(void) {
    struct { const char *name; const void *rep; } m[] = {
        {"sandbox_extension_issue_file", (const void *)&wkb_sb_issue_file},
        {"sandbox_extension_issue_file_to_process", (const void *)&wkb_sb_issue_file},
        {"sandbox_extension_issue_file_to_process_by_pid", (const void *)&wkb_sb_issue_file},
        {"sandbox_extension_issue_mach", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_issue_mach_to_process", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_issue_mach_to_process_by_pid", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_issue_generic", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_issue_generic_to_process", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_issue_iokit_user_client_class", (const void *)&wkb_sb_issue_generic},
        {"sandbox_extension_consume", (const void *)&wkb_sb_consume},
        {"sandbox_extension_release", (const void *)&wkb_sb_release},
    };
    int total = 0;
    for (unsigned i = 0; i < sizeof(m) / sizeof(m[0]); i++) {
        const void *orig = dlsym(RTLD_DEFAULT, m[i].name);
        if (orig) total += wkb_rebind("/WebKit.framework/WebKit", orig, m[i].rep);
    }
    WKB_LOG("sandbox extension calls rebound in WebKit: slots=%d", total);
}

/* A page process closes the connection it was started over as soon as it is set up (WebProcess::platformInitializeWebProcess), and
 * the app sends the address of the network process over that same connection, for which the page's main thread waits up to five
 * seconds (LaunchServicesDatabaseManager::waitForDatabaseUpdate). Sent just before the close, the message was lost with the
 * connection; sent after it, it came over a second one, which only the waiting main thread could take. Both gave a page that began
 * five seconds late. Here that one connection stays open until the process ends. */
static xpc_connection_t wkb_launch_peer;   /* the first one the listener takes: set on the main thread, where the page closes it */
static void wkb_xpc_connection_cancel(xpc_connection_t c) {
    if (c && c == wkb_launch_peer) { WKB_LOG("helper keeps the connection it was started over %p", (__bridge void *)c); return; }
    xpc_connection_cancel(c);
}
static void wkb_rebind_cancel(void) {
    int n = wkb_rebind("/WebKit.framework/WebKit", (const void *)dlsym(RTLD_DEFAULT, "xpc_connection_cancel"), (const void *)&wkb_xpc_connection_cancel);
    WKB_LOG("helper rebound WebKit xpc_connection_cancel slots=%d", n);
}

/* Type lookups without lsd (stage 2): CFNetwork derives a response's MIME type through
 * UTTypeCreatePreferredIdentifierForTag + UTTypeCopyPreferredTagWithClass and WebKit/WebCore use UTType tag lookups; both
 * need LaunchServices (no lsd here: MEASURED l4-s2-r4 page.html -> application/octet-stream, WebKitErrorDomain 102).
 * L4-0007: the answers come from the genuine type declarations lsd itself indexes in the runtime:
 * System/Library/CoreServices/MobileCoreTypes.bundle/Info.plist and every CoreTypes.bundle/.../Info.plist
 * (UTExportedTypeDeclarations first, then UTImportedTypeDeclarations; the first declaration of a tag wins). Unknown tags
 * fall through to the original (dynamic) answer, as with lsd. */
static CFStringRef (*wkb_uti_create_orig)(CFStringRef, CFStringRef, CFStringRef);
static CFStringRef (*wkb_uti_tag_orig)(CFStringRef, CFStringRef);
static NSDictionary<NSString *, NSString *> *wkb_ext2uti, *wkb_mime2uti, *wkb_uti2mime, *wkb_uti2ext;
static NSArray *wkb_tag_list(id v) {
    if ([v isKindOfClass:[NSString class]]) return @[v];
    if ([v isKindOfClass:[NSArray class]]) return v;
    return @[];
}
static void wkb_load_types(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        NSMutableDictionary *e2u = [NSMutableDictionary dictionary], *m2u = [NSMutableDictionary dictionary],
                            *u2m = [NSMutableDictionary dictionary], *u2e = [NSMutableDictionary dictionary];
        NSString *root = [[[NSProcessInfo processInfo] environment][@"DYLD_ROOT_PATH"] componentsSeparatedByString:@":"].firstObject ?: @"";
        NSString *cs = [root stringByAppendingPathComponent:@"System/Library/CoreServices"];
        NSMutableArray *plists = [NSMutableArray arrayWithObject:[cs stringByAppendingPathComponent:@"MobileCoreTypes.bundle/Info.plist"]];
        NSString *ct = [cs stringByAppendingPathComponent:@"CoreTypes.bundle"];
        for (NSString *rel in [[NSFileManager defaultManager] enumeratorAtPath:ct])
            if ([rel.lastPathComponent isEqualToString:@"Info.plist"]) [plists addObject:[ct stringByAppendingPathComponent:rel]];
        NSUInteger decls = 0, files = 0;
        NSMutableArray *loaded = [NSMutableArray array];
        for (NSString *f in plists) { NSDictionary *d = [NSDictionary dictionaryWithContentsOfFile:f]; if (d) { [loaded addObject:d]; files++; } }
        for (NSString *key in @[@"UTExportedTypeDeclarations", @"UTImportedTypeDeclarations"])
            for (NSDictionary *d in loaded)
                for (NSDictionary *t in wkb_tag_list(d[key])) {
                    if (![t isKindOfClass:[NSDictionary class]]) continue;
                    NSString *uti = t[@"UTTypeIdentifier"]; NSDictionary *ts = t[@"UTTypeTagSpecification"];
                    if (![uti isKindOfClass:[NSString class]] || ![ts isKindOfClass:[NSDictionary class]]) continue;
                    decls++;
                    NSArray *exts = wkb_tag_list(ts[@"public.filename-extension"]), *mimes = wkb_tag_list(ts[@"public.mime-type"]);
                    for (NSString *e in exts) if ([e isKindOfClass:[NSString class]] && !e2u[e.lowercaseString]) e2u[e.lowercaseString] = uti;
                    for (NSString *m in mimes) if ([m isKindOfClass:[NSString class]] && !m2u[m.lowercaseString]) m2u[m.lowercaseString] = uti;
                    if (exts.count && !u2e[uti]) u2e[uti] = exts[0];
                    if (mimes.count && !u2m[uti]) u2m[uti] = mimes[0];
                }
        wkb_ext2uti = e2u; wkb_mime2uti = m2u; wkb_uti2mime = u2m; wkb_uti2ext = u2e;
        WKB_LOG("genuine type declarations loaded: files=%lu decls=%lu ext=%lu mime=%lu (root %s)", (unsigned long)files,
                (unsigned long)decls, (unsigned long)e2u.count, (unsigned long)m2u.count, cs.UTF8String);
    });
}
static NSString *wkb_uti_for_tag(NSString *tag, NSString *tagClass) {
    wkb_load_types();
    if (![tag isKindOfClass:[NSString class]]) return nil;
    if ([tagClass isEqualToString:@"public.filename-extension"]) return wkb_ext2uti[tag.lowercaseString];
    if ([tagClass isEqualToString:@"public.mime-type"]) return wkb_mime2uti[tag.lowercaseString];
    return nil;
}
static _Atomic int wkb_uti_logs;
static void wkb_install_types_objc(void);
static CFStringRef wkb_uti_create(CFStringRef tagClass, CFStringRef tag, CFStringRef conforming) {
    if (atomic_fetch_add(&wkb_uti_logs, 1) < 24) WKB_LOG("UTTypeCreatePreferredIdentifierForTag(%s, %s)", [(__bridge NSString *)tagClass UTF8String], [(__bridge NSString *)tag UTF8String]);
    NSString *uti = tagClass && tag ? wkb_uti_for_tag((__bridge NSString *)tag, (__bridge NSString *)tagClass) : nil;
    if (uti) return (CFStringRef)CFBridgingRetain(uti);
    return wkb_uti_create_orig ? wkb_uti_create_orig(tagClass, tag, conforming) : NULL;
}
static CFStringRef wkb_uti_tag(CFStringRef uti, CFStringRef tagClass) {
    if (atomic_fetch_add(&wkb_uti_logs, 1) < 24) WKB_LOG("UTTypeCopyPreferredTagWithClass(%s, %s)", [(__bridge NSString *)uti UTF8String], [(__bridge NSString *)tagClass UTF8String]);
    wkb_load_types();
    NSString *r = nil;
    if (uti && tagClass && CFEqual(tagClass, CFSTR("public.mime-type"))) r = wkb_uti2mime[(__bridge NSString *)uti];
    if (uti && tagClass && CFEqual(tagClass, CFSTR("public.filename-extension"))) r = wkb_uti2ext[(__bridge NSString *)uti];
    if (r) return (CFStringRef)CFBridgingRetain(r);
    return wkb_uti_tag_orig ? wkb_uti_tag_orig(uti, tagClass) : NULL;
}
static void wkb_rebind_types(void) {
    wkb_uti_create_orig = dlsym(RTLD_DEFAULT, "UTTypeCreatePreferredIdentifierForTag");
    wkb_uti_tag_orig = dlsym(RTLD_DEFAULT, "UTTypeCopyPreferredTagWithClass");
    int a = wkb_uti_create_orig ? wkb_rebind("/CFNetwork.framework/CFNetwork", (const void *)wkb_uti_create_orig, (const void *)&wkb_uti_create) : -1;
    int b = wkb_uti_tag_orig ? wkb_rebind("/CFNetwork.framework/CFNetwork", (const void *)wkb_uti_tag_orig, (const void *)&wkb_uti_tag) : -1;
    WKB_LOG("genuine type declarations rebound in CFNetwork: create=%d tag=%d", a, b);
    wkb_install_types_objc();
}

/* The same declarations behind UniformTypeIdentifiers' ObjC entry points (WebKit/WebCore/CFNetwork use UTType, MEASURED
 * l4-s2-r6: the C UTType functions are never called). A declared extension/MIME type maps to its genuine type
 * (+typeWithIdentifier:); everything else is the original result. */
static id wkb_core_type(NSString *uti) {
    Class ut = objc_getClass("UTType");
    return ut && uti ? ((id (*)(id, SEL, id))objc_msgSend)(ut, sel_registerName("typeWithIdentifier:"), uti) : nil;
}
static BOOL wkb_is_dynamic(id type) {
    NSString *ident = type ? [type valueForKey:@"identifier"] : nil;
    return !ident || [ident hasPrefix:@"dyn."];
}
static void wkb_wrap_utt_class(const char *selname, int tagArg /* 0: (ext), 2: (ext, conforming), 1: (tag, tagClass, conforming) */) {
    Class meta = object_getClass(objc_getClass("UTType"));
    Method m = meta ? class_getInstanceMethod(meta, sel_registerName(selname)) : NULL;
    if (!m) { WKB_LOG("UTType +%s missing", selname); return; }
    IMP orig = method_getImplementation(m);
    SEL sel = sel_registerName(selname);
    if (tagArg == 0) {
        method_setImplementation(m, imp_implementationWithBlock(^id(id self, NSString *ext) {
            id r = ((id (*)(id, SEL, id))orig)(self, sel, ext);
            NSString *row = wkb_is_dynamic(r) ? wkb_uti_for_tag(ext, @"public.filename-extension") : nil;
            if (row) { r = wkb_core_type(row) ?: r; }
            if (atomic_fetch_add(&wkb_uti_logs, 1) < 32) WKB_LOG("UTType +%s %s -> %s", selname, ext.UTF8String, [[r valueForKey:@"identifier"] UTF8String]);
            return r;
        }));
    } else if (tagArg == 2) {
        method_setImplementation(m, imp_implementationWithBlock(^id(id self, NSString *ext, id conforming) {
            id r = ((id (*)(id, SEL, id, id))orig)(self, sel, ext, conforming);
            NSString *row = wkb_is_dynamic(r) ? wkb_uti_for_tag(ext, @"public.filename-extension") : nil;
            if (row) { r = wkb_core_type(row) ?: r; }
            if (atomic_fetch_add(&wkb_uti_logs, 1) < 32) WKB_LOG("UTType +%s %s -> %s", selname, ext.UTF8String, [[r valueForKey:@"identifier"] UTF8String]);
            return r;
        }));
    } else {
        method_setImplementation(m, imp_implementationWithBlock(^id(id self, NSString *tag, NSString *tagClass, id conforming) {
            id r = ((id (*)(id, SEL, id, id, id))orig)(self, sel, tag, tagClass, conforming);
            NSString *row = wkb_is_dynamic(r) ? wkb_uti_for_tag(tag, tagClass) : nil;
            if (row) { r = wkb_core_type(row) ?: r; }
            if (atomic_fetch_add(&wkb_uti_logs, 1) < 32) WKB_LOG("UTType +%s %s/%s -> %s", selname, tag.UTF8String, tagClass.UTF8String, [[r valueForKey:@"identifier"] UTF8String]);
            return r;
        }));
    }
}
static void wkb_wrap_utt_mime(void) {
    Class ut = objc_getClass("UTType");
    Method m = ut ? class_getInstanceMethod(ut, sel_registerName("preferredMIMEType")) : NULL;
    if (!m) return;
    IMP orig = method_getImplementation(m); SEL sel = sel_registerName("preferredMIMEType");
    method_setImplementation(m, imp_implementationWithBlock(^id(id self) {
        NSString *r = ((id (*)(id, SEL))orig)(self, sel);
        if (!r) { wkb_load_types(); r = wkb_uti2mime[[self valueForKey:@"identifier"]]; }
        return r;
    }));
}
static void wkb_install_types_objc(void) {
    static _Atomic int done;
    if (!objc_getClass("UTType") || atomic_exchange(&done, 1)) return;
    wkb_wrap_utt_class("typeWithFilenameExtension:", 0);
    wkb_wrap_utt_class("typeWithFilenameExtension:conformingToType:", 2);
    wkb_wrap_utt_class("typeWithTag:tagClass:conformingToType:", 1);
    wkb_wrap_utt_mime();
    WKB_LOG("UTType genuine type declarations installed");
}

/* L4-0008: AccessibilityUtilities without backboardd. libAccessibility reads app preferences through
 * -[AXBackBoardServer accessibilityPreferenceAsMobile:domain:] -> -[AXServer _connectIfNecessary] -> -[AXIPCClient
 * connectWithError:], whose bootstrap lookup of com.apple.accessibility.AXBackBoardServer fails here (MEASURED: error
 * 124 replies) on every call. WebKit triggers those reads from several threads at once (UI: web process creation
 * parameters; WebContent: _AXSApplicationAccessibilitySetEnabled in platformInitializeWebProcess), and the concurrent
 * connect failure paths crashed (MEASURED lab 4: WebContent SIGSEGV in -[AXIPCClient connectWithError:] stringWithFormat
 * and in libobjc under _copyPrefValueWithCustomCallback; INFERRED: a race on the shared client). One recursive lock
 * serializes -[AXServer _connectIfNecessary] per process; the genuine method still runs and still fails. */
static pthread_mutex_t wkb_ax_lock;
static _Atomic int wkb_ax_calls;
static void wkb_install_ax_lock(void) {
    static _Atomic int done;
    Class c = objc_getClass("AXServer");
    if (!c || atomic_exchange(&done, 1)) return;
    pthread_mutexattr_t a; pthread_mutexattr_init(&a); pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&wkb_ax_lock, &a);
    Method m = class_getInstanceMethod(c, sel_registerName("_connectIfNecessary"));
    if (!m) { WKB_LOG("AXServer -_connectIfNecessary missing"); return; }
    IMP orig = method_getImplementation(m); SEL sel = method_getName(m);
    const char *types = method_getTypeEncoding(m);
    BOOL returnsObject = types && types[0] == '@';
    if (types && (types[0] == 'v')) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self) {
            pthread_mutex_lock(&wkb_ax_lock); ((void (*)(id, SEL))orig)(self, sel); pthread_mutex_unlock(&wkb_ax_lock);
            atomic_fetch_add(&wkb_ax_calls, 1);
        }));
    } else if (!returnsObject) {
        method_setImplementation(m, imp_implementationWithBlock(^long(id self) {
            pthread_mutex_lock(&wkb_ax_lock); long r = ((long (*)(id, SEL))orig)(self, sel); pthread_mutex_unlock(&wkb_ax_lock);
            atomic_fetch_add(&wkb_ax_calls, 1); return r;
        }));
    } else {
        method_setImplementation(m, imp_implementationWithBlock(^id(id self) {
            pthread_mutex_lock(&wkb_ax_lock); id r = ((id (*)(id, SEL))orig)(self, sel); pthread_mutex_unlock(&wkb_ax_lock);
            atomic_fetch_add(&wkb_ax_calls, 1); return r;
        }));
    }
    WKB_LOG("AXServer -_connectIfNecessary serialized (types %s)", types ? types : "?");
}
static void wkb_ax_image_added(const struct mach_header *mh, intptr_t slide) { (void)mh; (void)slide; wkb_install_ax_lock(); }

/* Hang diagnostics: SIGUSR2 prints the receiving thread's backtrace (lab tools send it with tgkill to a main thread). */
static void wkb_usr2(int sig) {
    (void)sig;
    void *frames[64]; int n = backtrace(frames, 64);
    for (int k = 0; k < n; k++) {
        Dl_info d = {0}; dladdr(frames[k], &d);
        fprintf(stderr, "frostline-wkbridge pid=%d stack frame %d %p %s+0x%lx (%s)\n", getpid(), k, frames[k],
                d.dli_sname ? d.dli_sname : "?", d.dli_saddr ? (unsigned long)((char *)frames[k] - (char *)d.dli_saddr) : 0UL,
                d.dli_fname ? strrchr(d.dli_fname, '/') + 1 : "?");
    }
    fflush(stderr);
}

/* ------------------------------------------------------------------ helper role */

typedef void (*wkb_event_handler_t)(xpc_connection_t);

static int wkb_helper_serve(const char *service, const char *via);
static int wkb_NSExtensionMain(int argc, char *argv[]) {
    const char *service = getenv("FROSTLINE_WK_SERVICE");
    if (!service || !*service) return NSExtensionMain(argc, argv);
    return wkb_helper_serve(service, argc > 0 ? argv[0] : "NSExtensionMain");
}

/* The helper's Swift @main calls ExtensionFoundation's `static AppExtension.main()` (metatype x0, witness table x1,
 * swift error x21 checked on return), which starts ExtensionKit's own launchd-service bootstrap and aborts "An XPC
 * service cannot be launched directly" here (MEASURED l4-wk10). Its GOT slot is rebound to this entry. */
static void wkb_AppExtension_main(void *metatype, void *witness) {
    WKB_LOG("helper AppExtension.main intercepted metatype=%p witness=%p", metatype, witness);
    wkb_helper_serve(getenv("FROSTLINE_WK_SERVICE"), "AppExtension.main");
    exit(0);
}

static int wkb_helper_serve(const char *service, const char *via) {
    WKB_LOG("helper serve service=%s via=%s", service, via);
    wkb_install_fatal();
    {   /* L4-0008 diagnostics: the helper's own identity as CF/dyld see it */
        char exe[1024] = {0}; uint32_t n = sizeof(exe); _NSGetExecutablePath(exe, &n);
        CFBundleRef mb = CFBundleGetMainBundle();
        CFURLRef u = mb ? CFBundleCopyBundleURL(mb) : NULL;
        char ub[1024] = {0}; if (u) { CFURLGetFileSystemRepresentation(u, true, (UInt8 *)ub, sizeof(ub)); CFRelease(u); }
        CFStringRef bid = mb ? CFBundleGetIdentifier(mb) : NULL;
        malloc_zone_t *z = malloc_default_zone();
        WKB_LOG("helper identity exe=%s mainBundle=%p url=%s id=%s zone=%s", exe, (void *)mb, ub,
                bid ? CFStringGetCStringPtr(bid, kCFStringEncodingUTF8) ?: "?" : "-", z && z->zone_name ? z->zone_name : "?");
    }
    /* The helper's principal class: its own WKProcessExtension subclass (Swift init calls setSharedInstance:). */
    Class base = objc_getClass("WKProcessExtension");
    int32_t mi = wkb_main_index();
    const char *image = mi >= 0 ? _dyld_get_image_name((uint32_t)mi) : NULL;
    unsigned int count = 0;
    const char **names = image ? objc_copyClassNamesForImage(image, &count) : NULL;
    for (unsigned int i = 0; base && i < count; i++) {
        Class c = objc_getClass(names[i]);
        if (c && class_getSuperclass(c) == base) {
            id instance = [[c alloc] init];
            WKB_LOG("helper principal class %s instance=%p shared=%p", names[i], (__bridge void *)instance,
                    (__bridge void *)((id (*)(id, SEL))objc_msgSend)(base, sel_registerName("sharedInstance")));
            (void)CFBridgingRetain(instance);
            break;
        }
    }
    free(names);
    wkb_event_handler_t handler = (wkb_event_handler_t)dlsym(RTLD_DEFAULT, "ExtensionEventHandler");
    if (!handler) { WKB_LOG("helper ExtensionEventHandler missing: %s", dlerror()); return 70; }
    xpc_connection_t listener = wkb_xpc_connection_create_mach_service(service, dispatch_get_main_queue(), WKB_MACH_SERVICE_LISTENER);
    xpc_connection_set_event_handler(listener, ^(xpc_object_t peer) {
        if (xpc_get_type(peer) == XPC_TYPE_CONNECTION) {
            WKB_LOG("helper peer connection %p from pid %d", (__bridge void *)peer, wkb_xpc_connection_get_pid(peer));
            if (!wkb_launch_peer) wkb_launch_peer = (xpc_connection_t)peer;
            handler(peer);
        } else {
            char *d = xpc_copy_description(peer);
            WKB_LOG("helper listener event %s", d ? d : "?");
            free(d);
        }
    });
    xpc_connection_resume(listener);
    WKB_LOG("helper listener resumed; entering main run loop");
    CFRunLoopRun();
    WKB_LOG("helper main run loop returned");
    return 0;
}

__attribute__((used)) static struct { const void *replacement; const void *replacee; } wkb_interpose_NSExtensionMain
    __attribute__((section("__DATA,__interpose"))) = { (const void *)(unsigned long)&wkb_NSExtensionMain,
                                                       (const void *)(unsigned long)&NSExtensionMain };

/* ------------------------------------------------------------------ XPC service role (L4-0025)
 * lab 4 L4-0025: a genuine framework XPC service hosted by DisplayHost under its own name (FROSTLINE_XPC_SERVICE), e.g.
 * ExtensionFoundation's extensionkitservice for com.apple.extensionkitservice (ExtensionKit discovery: without it the
 * client's NSXPC proxy fails `as! _EXDiscoveryServiceProtocol` and aborts; lab 3 verdict27, Wikipedia tests). launchd
 * would start it per client; here xpc_main (in the executable, Foundation's NSXPCListener serviceListener or
 * ExtensionFoundation) becomes a mach-service listener on the reserved name whose peers go to the genuine handler. */
typedef void (*wkb_xpc_handler_t)(xpc_connection_t);
static _Atomic int wkb_bs_listener_made;
static xpc_connection_t wkb_bs_main_listener;   /* L4-0034 */
/* BoardServices' XPCService domain (BSServiceDomains in the service's Info.plist) asks libxpc for the service's own
 * listener, which libxpc builds from launchd's per-service dictionary and refuses otherwise ("An XPC service cannot be
 * launched directly": MEASURED lab 4). Here the main listener is a mach-service listener on the reserved name. */
static xpc_connection_t wkb_bs_service_listener(const char *sub, dispatch_queue_t q) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    char buf[256];
    if (sub && *sub) { snprintf(buf, sizeof(buf), "%s.%s", name, sub); name = buf; }
    xpc_connection_t l = wkb_xpc_connection_create_mach_service(name, q, WKB_MACH_SERVICE_LISTENER);
    if (!sub || !*sub) { atomic_store(&wkb_bs_listener_made, 1); wkb_bs_main_listener = l; }
    WKB_LOG("xpc-service: bs service listener sub=%s -> %s %p", sub ? sub : "(main)", name, (__bridge void *)l);
    return l;
}
static void wkb_xpc_service_main(wkb_xpc_handler_t handler) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    WKB_LOG("xpc-service %s: xpc_main intercepted, handler=%p bs_listener=%d", name, (void *)handler, atomic_load(&wkb_bs_listener_made));
    if (atomic_load(&wkb_bs_listener_made)) dispatch_main();   /* BoardServices already owns the name's listener */
    xpc_connection_t listener = wkb_xpc_connection_create_mach_service(name, dispatch_get_main_queue(), WKB_MACH_SERVICE_LISTENER);
    xpc_connection_set_event_handler(listener, ^(xpc_object_t peer) {
        if (xpc_get_type(peer) == XPC_TYPE_CONNECTION) {
            static _Atomic int n;
            if (atomic_fetch_add(&n, 1) < 32) WKB_LOG("xpc-service %s: peer from pid %d", name, wkb_xpc_connection_get_pid(peer));
            if (handler) handler(peer); else xpc_connection_cancel(peer);
        } else {
            char *d = xpc_copy_description(peer); WKB_LOG("xpc-service %s: listener event %s", name, d ? d : "?"); free(d);
        }
    });
    xpc_connection_resume(listener);
    dispatch_main();
}
/* A launchd-started Application-type XPC service has one instance per client and xpc_get_instance answers its UUID; this
 * hosted service is one shared instance, so the answer is the null UUID (libxpc traps outside a launchd instance:
 * MEASURED lab 4, _xpc_get_service_instance.cold.1 <- BoardServices __xpcInstance). */
static void wkb_xpc_get_instance(unsigned char *uuid) { if (uuid) memset(uuid, 0, 16); }
static void wkb_xpc_service_rebind(void) {
    const void *gi = dlsym(RTLD_DEFAULT, "xpc_get_instance");
    if (gi) {
        int e = wkb_rebind("/BoardServices.framework/BoardServices", gi, (const void *)&wkb_xpc_get_instance) +
                wkb_rebind("/ExtensionFoundation.framework/ExtensionFoundation", gi, (const void *)&wkb_xpc_get_instance) +
                wkb_rebind("/Foundation.framework/Foundation", gi, (const void *)&wkb_xpc_get_instance);
        if (e) WKB_LOG("xpc-service: xpc_get_instance rebound slots=%d (null instance)", e);
    }
    const void *bs = dlsym(RTLD_DEFAULT, "xpc_connection_create_bs_service_listener");
    if (bs) {
        int f = wkb_rebind("/BoardServices.framework/BoardServices", bs, (const void *)&wkb_bs_service_listener);
        if (f) WKB_LOG("xpc-service: xpc_connection_create_bs_service_listener rebound slots=%d", f);
    }
    {   /* +[BSServicesConfiguration activateXPCService] ends in libxpc's xpc_main (its GOT slot is not reached by the rebind) */
        static _Atomic int swapped;
        Class bsc = objc_getClass("BSServicesConfiguration");
        Method m = bsc ? class_getClassMethod(bsc, sel_registerName("activateXPCService")) : NULL;
        if (m && !atomic_exchange(&swapped, 1)) {
            method_setImplementation(m, imp_implementationWithBlock(^(id self) {
                (void)self;
                WKB_LOG("xpc-service: +[BSServicesConfiguration activateXPCService] -> main queue (listener on the reserved name: %d)",
                        atomic_load(&wkb_bs_listener_made));
                if (!atomic_load(&wkb_bs_listener_made)) wkb_xpc_service_main(NULL);
                /* lab 4 L4-0034: the genuine method ends in xpc_main, which activates the service's listener; this
                 * replacement skipped it, so BoardServices' listener on the reserved name never delivered a peer.
                 * xpc_connection_activate is a no-op on an active connection. */
                if (wkb_bs_main_listener) { xpc_connection_activate(wkb_bs_main_listener); WKB_LOG("xpc-service: bs listener activated"); }
                dispatch_main();
            }));
            WKB_LOG("xpc-service: +[BSServicesConfiguration activateXPCService] replaced");
        }
    }
    const void *orig = dlsym(RTLD_DEFAULT, "xpc_main");
    if (!orig) return;
    int a = wkb_rebind(NULL, orig, (const void *)&wkb_xpc_service_main);
    int b = wkb_rebind("/Foundation.framework/Foundation", orig, (const void *)&wkb_xpc_service_main);
    int c = wkb_rebind("/ExtensionFoundation.framework/ExtensionFoundation", orig, (const void *)&wkb_xpc_service_main);
    int d = wkb_rebind("/BoardServices.framework/BoardServices", orig, (const void *)&wkb_xpc_service_main);
    if (a + b + c + d) WKB_LOG("xpc-service: xpc_main rebound main=%d Foundation=%d ExtensionFoundation=%d BoardServices=%d", a, b, c, d);
    static int logged; if (!logged) { logged = 1; CFBundleRef mb = CFBundleGetMainBundle(); CFStringRef bid = mb ? CFBundleGetIdentifier(mb) : NULL;
        WKB_LOG("xpc-service: main bundle %p id=%s", (void *)mb, bid ? (CFStringGetCStringPtr(bid, kCFStringEncodingUTF8) ?: "?") : "-"); }
}
static void wkb_xpc_service_image_added(const struct mach_header *mh, intptr_t slide) { (void)mh; (void)slide; wkb_xpc_service_rebind(); }

/* ------------------------------------------------------------------ UI role */

/* WebKit's bootstrap passes stdout/stderr as XPC fds (xpc_dictionary_set_fd -> fileport_makeport). Darling's
 * fileport_makeport traps in lkm_call (MEASURED l4-wk5: SIGTRAP _lkm_call <- sys_fileport_makeport <- _xpc_fd_create <-
 * WebKit). The bridge's helpers are direct children that already inherit both descriptors, so exactly these two keys
 * carrying descriptors 1 and 2 are left out; every other fd goes to libxpc unchanged. */
/* L4-0008: a core with real fileports (lab 4 L4-D03: darlingserver fileport_makeport/makefd RPCs) passes every fd. The
 * capability is read from libsystem_kernel's own image (the generated RPC wrapper's name is in its __cstring). */
static int wkb_core_has_fileports(void) {
    static int known = -1;
    if (known >= 0) return known;
    Dl_info info = {0};
    known = 0;
    if (dladdr((const void *)&mach_msg, &info) && info.dli_fname) {
        NSData *img = [NSData dataWithContentsOfFile:@(info.dli_fname) options:NSDataReadingMappedIfSafe error:nil];
        const char *needle = "dserver_rpc_explicit_fileport_makefd";
        known = img && memmem(img.bytes, img.length, needle, strlen(needle)) ? 1 : 0;
    }
    WKB_LOG("libsystem_kernel %s: fileports=%s", info.dli_fname ? info.dli_fname : "?", known ? "yes (stdio passed)" : "no (stdio left out)");
    return known;
}
/* L4-0011: a core whose libsystem_kernel aliases copy=FALSE VM_FLAGS_ANYWHERE remaps (lab 4 L4-D06) can run JSC's
 * separated W^X JIT heap, so the helpers keep the JIT. Detected from libsystem_kernel's own image like fileports. */
static int wkb_core_has_jit_alias(void) {
    static int known = -1;
    if (known >= 0) return known;
    Dl_info info = {0};
    known = 0;
    if (dladdr((const void *)&mach_msg, &info) && info.dli_fname) {
        NSData *img = [NSData dataWithContentsOfFile:@(info.dli_fname) options:NSDataReadingMappedIfSafe error:nil];
        const char *needle = "pass-anywhere-reserve";
        known = img && memmem(img.bytes, img.length, needle, strlen(needle)) ? 1 : 0;
    }
    WKB_LOG("libsystem_kernel: anywhere-remap alias=%s", known ? "yes (JIT on)" : "no (JIT off)");
    return known;
}
static void wkb_xpc_dictionary_set_fd(xpc_object_t d, const char *key, int fd) {
    if (!getenv("FROSTLINE_WK_SERVICE") && key && (fd == 1 || fd == 2) && (!strcmp(key, "stdout") || !strcmp(key, "stderr")) &&
        !wkb_core_has_fileports()) {
        WKB_LOG("ui xpc_dictionary_set_fd %s=%d left out (inherited by the helper; no Darling fileports)", key, fd);
        return;
    }
    xpc_dictionary_set_fd(d, key, fd);
}
__attribute__((used)) static struct { const void *replacement; const void *replacee; } wkb_interpose_set_fd
    __attribute__((section("__DATA,__interpose"))) = { (const void *)(unsigned long)&wkb_xpc_dictionary_set_fd,
                                                       (const void *)(unsigned long)&xpc_dictionary_set_fd };

@interface FrostlineWKGrant : NSObject
@property (atomic) BOOL valid;
@end
@implementation FrostlineWKGrant
- (instancetype)init { if ((self = [super init])) _valid = YES; return self; }
- (BOOL)isValid { return self.valid; }
- (void)invalidate { self.valid = NO; }
@end

@interface FrostlineWKInteraction : NSObject <UIInteraction>
@property (nonatomic, weak, readwrite) UIView *view;
@end
@implementation FrostlineWKInteraction
- (void)willMoveToView:(UIView *)view { (void)view; }
- (void)didMoveToView:(UIView *)view { self.view = view; }
@end

static const void *kWKBService = &kWKBService, *kWKBPid = &kWKBPid, *kWKBBundle = &kWKBBundle;
static _Atomic unsigned wkb_counter;

static NSString *wkb_appex_for(NSString *bundleID) {
    const struct wkb_helper *h = wkb_helper_for(bundleID.UTF8String);   /* wkb_webgl.h: the one identity -> helper table */
    if (!h) return nil;
    NSString *root = [[NSProcessInfo processInfo] environment][@"DYLD_ROOT_PATH"] ?: @"";
    root = [root componentsSeparatedByString:@":"].firstObject ?: @"";
    return [NSString stringWithFormat:@"%@/System/Library/ExtensionKit/Extensions/%s/%s", root, h->appex, h->exe];
}

/* Raw Linux calls, exactly the provider's launcher boundary (arm-display/linux_child.c): Darling children are
 * clone(SIGCHLD) + execve(mldr, [mldr, host program path], env with the __mldr_* launch variables). */
static long wkb_linux(long n, long a, long b, long c, long d, long e) {
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c, x3 __asm__("x3") = d, x4 __asm__("x4") = e;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory", "cc");
    return x0;
}
#define WKB_L_OPENAT 56
#define WKB_L_CLOSE 57
#define WKB_L_READ 63
#define WKB_L_READLINKAT 78
#define WKB_L_EXIT 93
#define WKB_L_KILL 129
#define WKB_L_CLONE 220
#define WKB_L_EXECVE 221
#define WKB_L_WAIT4 260
#define WKB_L_CLOSE_RANGE 436
#define WKB_CLOSE_RANGE_CLOEXEC 4
/* lab 3 v76 (L3-0391): a helper starts with only its standard descriptors, as launchd starts an XPC service on iOS. The raw
 * clone child used to execve with the app's whole table (no O_CLOEXEC in Darwin code), so WebContent, Networking and GPU held
 * the app's listening sockets (Code App's GCDWebServer on 20233/20234, MEASURED v75), files and pipes for their lifetime.
 * The child marks every descriptor from 3 up close-on-exec with close_range(CLOSE_RANGE_CLOEXEC) (Linux 5.11), except any a
 * launch variable names (NAME_FD=<n> in the helper's environment), so execve drops them; mldr then opens its own
 * darlingserver connection from __mldr_sockpath. The ranges are computed before clone (the child only makes syscalls).
 * FROSTLINE_WK_KEEP_FDS=1 keeps the old inheritance. */
#define WKB_KEEP_MAX 16
static int wkb_keep_fds(char **envp, long *keep) {
    int n = 0;
    for (char **e = envp; *e && n < WKB_KEEP_MAX; e++) {
        const char *eq = strchr(*e, '='); if (!eq || eq - *e < 3 || strncmp(eq - 3, "_FD", 3)) continue;
        char *end = NULL; long v = strtol(eq + 1, &end, 10); if (end != eq + 1 && !*end && v >= 3 && v < 65536) keep[n++] = v;
    }
    for (int i = 1; i < n; i++) for (int j = i; j > 0 && keep[j - 1] > keep[j]; j--) { long t = keep[j]; keep[j] = keep[j - 1]; keep[j - 1] = t; }
    return n;
}
static char wkb_mldr[1024];
static NSMutableArray<NSString *> *wkb_mldr_env;   /* __mldr_* from this process's own Linux launch environment */
static void wkb_linux_launch_info(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        long n = wkb_linux(WKB_L_READLINKAT, -100, (long)"/proc/self/exe", (long)wkb_mldr, sizeof(wkb_mldr) - 1, 0);
        if (n > 0) wkb_mldr[n] = 0; else wkb_mldr[0] = 0;
        wkb_mldr_env = [NSMutableArray array];
        long fd = wkb_linux(WKB_L_OPENAT, -100, (long)"/proc/self/environ", 0, 0, 0);
        if (fd >= 0) {
            NSMutableData *buf = [NSMutableData data]; char chunk[16384]; long r;
            while ((r = wkb_linux(WKB_L_READ, fd, (long)chunk, sizeof(chunk), 0, 0)) > 0) [buf appendBytes:chunk length:(NSUInteger)r];
            wkb_linux(WKB_L_CLOSE, fd, 0, 0, 0, 0);
            const char *b = buf.bytes; NSUInteger len = buf.length, i = 0;
            while (i < len) { NSUInteger j = i; while (j < len && b[j]) j++;
                NSString *e = [[NSString alloc] initWithBytes:b + i length:j - i encoding:NSUTF8StringEncoding];
                if ([e hasPrefix:@"__mldr_"]) [wkb_mldr_env addObject:e];
                i = j + 1; }
        }
        WKB_LOG("ui linux launch info mldr=%s mldr_env=%lu fd=%ld", wkb_mldr, (unsigned long)wkb_mldr_env.count, fd);
    });
}


#define WKB_L_MKDIRAT 34
#define WKB_L_SYMLINKAT 36
/* libmalloc maps the WebKit helper program names (com.apple.WebKit.WebContent, ...) to __xzm_browser_process_config,
 * whose hardened xzone needs the kernel's executable_boothash apple[] string; mldr provides only executable_path=
 * (MEASURED l4-wk6/7: "BUG IN LIBMALLOC: couldn't find executable_boothash"; MallocSecureAllocator=0 is ignored).
 * Bring-up route until mldr supplies a boothash: run the genuine executable from a private mirror appex in the prefix (<prefix>/frostline-webkit/X.appex:
 * (relative links to the genuine Info.plist/_CodeSignature, the genuine executable under a non-WebKit program name). */
static NSString *wkb_mirror(NSString *guestExe) {
    NSString *vchroot = nil;
    for (NSString *e in wkb_mldr_env) if ([e hasPrefix:@"__mldr_vchroot="]) vchroot = [e substringFromIndex:15];
    NSString *root = [[NSProcessInfo processInfo] environment][@"DYLD_ROOT_PATH"];
    root = [root componentsSeparatedByString:@":"].firstObject;
    if (!vchroot.length || ![root hasPrefix:@"/Volumes/SystemRoot"]) return nil;
    NSString *hostRoot = [root substringFromIndex:19];                       /* <vchroot>/runtime-resources */
    if (![hostRoot hasPrefix:vchroot]) return nil;
    NSString *appex = guestExe.stringByDeletingLastPathComponent, *exe = guestExe.lastPathComponent;
    NSString *rel = [appex substringFromIndex:root.length];                  /* /System/Library/ExtensionKit/Extensions/X.appex */
    NSString *inPrefix = [[hostRoot substringFromIndex:vchroot.length] stringByAppendingString:rel];   /* /runtime-resources/... */
    NSString *mdir = [vchroot stringByAppendingFormat:@"/frostline-webkit/%@", appex.lastPathComponent];
    NSString *name = [@"FrostlineHelper-" stringByAppendingString:[exe stringByReplacingOccurrencesOfString:@"com.apple.WebKit." withString:@""]];
    NSString *up = @"../..";                                                 /* X.appex -> frostline-webkit -> prefix */
    for (NSString *d in @[[vchroot stringByAppendingString:@"/frostline-webkit"], mdir])
        wkb_linux(WKB_L_MKDIRAT, -100, (long)d.fileSystemRepresentation, 0755, 0, 0);
    NSArray *entries = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:appex error:nil];
    for (NSString *n in entries) {
        NSString *target = [NSString stringWithFormat:@"%@%@/%@", up, inPrefix, n];
        NSString *link = [mdir stringByAppendingPathComponent:[n isEqualToString:exe] ? name : n];
        long r = wkb_linux(WKB_L_SYMLINKAT, (long)target.fileSystemRepresentation, -100, (long)link.fileSystemRepresentation, 0, 0);
        if (r && r != -17 /* -EEXIST */) WKB_LOG("ui mirror link %s -> %s rc=%ld", link.UTF8String, target.UTF8String, r);
    }
    return [mdir stringByAppendingPathComponent:name];                       /* host path for mldr */
}

/* L4-0008: a core whose mldr passes executable_boothash (L4-D01) runs the helpers under their genuine program names; the
 * mirror appex above stays only for older cores. The capability is read from this process's own mldr image. */
static int wkb_mldr_has_boothash(void) {
    static int known = -1;
    if (known >= 0) return known;
    known = 0;
    long fd = wkb_mldr[0] ? wkb_linux(WKB_L_OPENAT, -100, (long)wkb_mldr, 0, 0, 0) : -1;
    if (fd < 0) return known;
    static char buf[65536 + 32]; const char *needle = "executable_boothash="; size_t nl = strlen(needle), carry = 0; long r;
    while ((r = wkb_linux(WKB_L_READ, fd, (long)(buf + carry), 65536, 0, 0)) > 0) {
        size_t len = carry + (size_t)r;
        if (memmem(buf, len, needle, nl)) { known = 1; break; }
        carry = len < nl ? len : nl - 1; memmove(buf, buf + len - carry, carry);
    }
    wkb_linux(WKB_L_CLOSE, fd, 0, 0, 0, 0);
    WKB_LOG("ui mldr %s executable_boothash=%s", wkb_mldr, known ? "yes (genuine helper names)" : "no (mirror appex)");
    return known;
}

/* WebGL (wkb_webgl.h): the runner's receipt, read once when the UI role loads (wkb_webgl_snapshot); 0 = WebGL off. The checks
 * make raw Linux calls on host paths (Darling's stat reports euid 0, and its open flags are Darwin's). Linux arm64 open flags. */
#define WKB_L_STATX 291
#define WKB_L_GETUID 174
#define WKB_LO_NONBLOCK 04000
#define WKB_LO_DIRECTORY 040000
#define WKB_LO_NOFOLLOW 0100000
#define WKB_LO_CLOEXEC 02000000
#define WKB_LO_PATH 010000000
#define WKB_L_AT_EMPTY_PATH 0x1000
static long wkb_l_open_at(long dirfd, const char *name, enum wkb_open how) {
    long flags = how == WKB_OPEN_DIR ? WKB_LO_PATH | WKB_LO_DIRECTORY | WKB_LO_NOFOLLOW
               : how == WKB_OPEN_READ ? WKB_LO_NONBLOCK | WKB_LO_NOFOLLOW /* O_RDONLY */
               : 1 /* O_WRONLY */ | WKB_LO_NONBLOCK;   /* WKB_OPEN_REWRITE: /proc/self/fd/<n> is a magic link */
    return wkb_linux(WKB_L_OPENAT, dirfd, (long)name, flags | WKB_LO_CLOEXEC, 0, 0);
}
static long wkb_l_stat_fd(long fd, struct wkb_statx *st) {
    return wkb_linux(WKB_L_STATX, fd, (long)"", WKB_L_AT_EMPTY_PATH, 0x7ff /* STATX_BASIC_STATS */, (long)st);
}
static long wkb_l_read_fd(long fd, void *buf, unsigned long n) { return wkb_linux(WKB_L_READ, fd, (long)buf, (long)n, 0, 0); }
static void wkb_l_close_fd(long fd) { wkb_linux(WKB_L_CLOSE, fd, 0, 0, 0, 0); }
static struct wkb_webgl wkb_webgl;
static int wkb_webgl_ready;
static void wkb_webgl_snapshot(void) {
    const char *r = getenv("FROSTLINE_WK_WEBGL_RECEIPT");
    char receipt[WKB_WEBGL_PATH]; snprintf(receipt, sizeof receipt, "%s", r ?: "");
    wkb_webgl_scrub(environ);   /* no WebGL variable stays in this process's environment */
    if (!r) return;
    struct wkb_sys sys = {wkb_l_open_at, wkb_l_stat_fd, wkb_l_read_fd, wkb_l_close_fd,
                          (unsigned int)wkb_linux(WKB_L_GETUID, 0, 0, 0, 0, 0), .kit_owner = 0 /* root only */};
    const char *why = wkb_webgl_load(&sys, receipt, &wkb_webgl);
    wkb_webgl_ready = !why;
    if (why) WKB_LOG("ui WebGL off: %s (%s)", why, receipt);
    else WKB_LOG("ui WebGL on: GPU helper layer %s, Vulkan %s, MSL cache %s", wkb_webgl.layer, wkb_webgl.vulkan, wkb_webgl.msl[0] ? wkb_webgl.msl : "none");
}

/* WebGL off: WebKit's WebGL context creation in WebContent (GraphicsContextGLCocoa::platformInitializeContext) asks Metal for
 * a device through WebCore's slot and gets none (MEASURED webgl lane, 12-04, lab 4: webgl, webgl2, experimental-webgl and a
 * main-thread OffscreenCanvas; no call from 2D canvas, CSS 3D, SVG or video pages; a request from a Worker made no call). The
 * answer stays Metal's own, so the page gets what it got before. The first refused request logs one line, which the core reads
 * from the app's stderr (canon/go/service/webgl) to tell the agent and to start this app with WebGL from its next launch. */
static void *(*wkb_metal_device)(void);
static void *wkb_webgl_asked(void) {
    void *device = wkb_metal_device();
    static atomic_int said;
    Dl_info caller;
    if (!device && !atomic_load(&said) && dladdr(__builtin_return_address(0), &caller) && caller.dli_sname &&
        strstr(caller.dli_sname, "GraphicsContextGL") && !atomic_exchange(&said, 1))
        WKB_LOG("frostline-webgl-wanted: a page asked for WebGL and this launch has it off");
    return device;
}
static void wkb_watch_webgl(void) {
    wkb_metal_device = (void *(*)(void))dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
    int slots = wkb_metal_device ? wkb_rebind("/WebCore.framework/WebCore", (const void *)wkb_metal_device, (const void *)&wkb_webgl_asked) : 0;
    WKB_LOG("helper WebGL off: watching WebCore's Metal device requests, slots=%d", slots);
}

static char **wkb_child_env(const char *service, const char *bundle) {
    NSMutableArray<NSString *> *out = [NSMutableArray array];
    NSString *inserts = nil;
    const struct wkb_helper *helper = wkb_helper_for(bundle);   /* the role of the executable wkb_appex_for picked */
    int webgl = wkb_webgl_ready && helper && helper->role == WKB_ROLE_GPU;
    char webglEnv[WKB_WEBGL_MAX][WKB_WEBGL_LEN]; int nwebgl = webgl ? wkb_webgl_helper_env(&wkb_webgl, webglEnv) : 0;
    for (char **e = environ; *e; e++) {
        NSString *s = @(*e);
        if ([s hasPrefix:@"DYLD_INSERT_LIBRARIES="]) { inserts = [s substringFromIndex:22]; continue; }
        if ([s hasPrefix:@"LINUX_UI_OBSERVER"] || [s hasPrefix:@"FROSTLINE_WK_"] || [s hasPrefix:@"XPC_SERVICE_NAME="]) continue;
        if (webgl && wkb_webgl_inherited(*e)) continue;
        [out addObject:s];
    }
    /* this bridge, the runner's TLV native-TSD guard (lab 3 0149) and AX cache (L4-0139) by their exact paths; the WebGL GPU
     * helper gets the layer instead and nothing from the app's list (wkb_helper_inserts) */
    char keep[2 * WKB_WEBGL_PATH + 256];
    if (wkb_helper_inserts(wkb_self_path(), inserts.UTF8String, &wkb_webgl, webgl, keep, sizeof keep)) {
        snprintf(keep, sizeof keep, "%s", wkb_self_path());
        webgl = 0; nwebgl = 0;
        WKB_LOG("ui helper %s: inserts too long; WebGL off for it", service);
    }
    for (int i = 0; i < nwebgl; i++) [out addObject:@(webglEnv[i])];
    if (webgl) WKB_LOG("ui helper %s: WebGL on (Indium layer %s, device for WebCore and ANGLE only)", service, wkb_webgl.layer);
    [out addObject:[@"DYLD_INSERT_LIBRARIES=" stringByAppendingString:@(keep)]];
    [out addObject:[NSString stringWithFormat:@"FROSTLINE_WK_SERVICE=%s", service]];
    if (!wkb_webgl_ready && helper && helper->role == WKB_ROLE_WEBCONTENT) [out addObject:@"FROSTLINE_WK_WEBGL_WATCH=1"];
    if (getenv("FROSTLINE_WK_GOTLOG_CHILD")) [out addObject:@"FROSTLINE_WK_GOTLOG=1"];
    /* JIT-less helpers for bring-up: the WebContent process jumped into invalid CSS selector JIT code
     * (MEASURED l4-wk14: SIGILL pc=0xfffffc10c insn 0 from WebCore::Style::ElementRuleCollector::ruleMatches).
     * Darling's JIT executable memory is a separate work item; the interpreters render the same DOM. */
    /* bmalloc enables Gigacage for the genuine com.apple.WebKit.WebContent program name only (the renamed mirror helper
     * never had it); its cage reservations do not fit the app's 32 GiB RLIMIT_AS hard limit (P35), which the helpers
     * inherit (MEASURED l4-b4: trap in Gigacage::ensureGigacage). bmalloc's own runtime switch turns it off. */
    [out addObject:@"GIGACAGE_ENABLED=no"];
    /* L4-0009: FROSTLINE_WK_JIT=1 in the UI process (lab A/B) leaves the JIT on in the helpers. */
    /* FROSTLINE_WK_JIT=1 / =0 force the JIT on / off (lab A/B); otherwise it follows the core's capability. */
    const char *jit = getenv("FROSTLINE_WK_JIT");
    BOOL jitOn = jit ? !strcmp(jit, "1") : wkb_core_has_jit_alias();
    if (!jitOn) [out addObject:@"JSC_useJIT=false"];
    WKB_LOG("ui helper %s: JIT %s", service, jitOn ? "on" : "off (JSC_useJIT=false)");
    /* No XPC_SERVICE_NAME: with it, libxpc asks launchd for the service's own info at startup (routines 711/718), which
     * the provider refuses, and aborts "An XPC service cannot be launched directly" (MEASURED l4-wk9). */
    for (NSString *m in wkb_mldr_env) {   /* the launch variables mldr consumed from this process's environment */
        NSString *key = [m componentsSeparatedByString:@"="].firstObject;
        BOOL present = NO; for (NSString *o in out) if ([o hasPrefix:[key stringByAppendingString:@"="]]) present = YES;
        if (!present) [out addObject:m];
    }
    char **envp = calloc(out.count + 1, sizeof(char *));
    for (NSUInteger i = 0; i < out.count; i++) envp[i] = strdup(out[i].UTF8String);
    return envp;
}

struct wkb_reap { pid_t pid; void (^interruption)(void); char bundle[160], service[160]; };
static void *wkb_reaper(void *arg) {
    struct wkb_reap *r = arg; int status = 0; pid_t w;
    do { w = (pid_t)wkb_linux(WKB_L_WAIT4, r->pid, (long)&status, 0, 0, 0); } while (w == -4 /* -EINTR */);
    WKB_LOG("helper %s pid=%d exited waited=%d status=0x%x", r->bundle, r->pid, w, status);
    /* Issue #3287: this helper's name ends with it. One that ended before its own check-in left a port with the provider that nobody
     * will take; the provider drops it when this process, the name's UI process, checks the name in. The answer is always an error
     * (124, no such service): the right never comes here. */
    mach_port_t none = MACH_PORT_NULL;
    if (bootstrap_check_in(bootstrap_port, r->service, &none) == KERN_SUCCESS && none != MACH_PORT_NULL) mach_port_mod_refs(mach_task_self(), none, MACH_PORT_RIGHT_RECEIVE, -1);
    if (r->interruption) { void (^h)(void) = r->interruption; dispatch_async(dispatch_get_main_queue(), ^{ h(); }); }
    return NULL;
}

static Class wkb_subclass(Class genuine) {
    char name[128]; snprintf(name, sizeof(name), "Frostline_%s", class_getName(genuine));
    Class existing = objc_getClass(name);
    if (existing) return existing;
    Class c = objc_allocateClassPair(genuine, name, 0);
    class_addMethod(c, sel_registerName("makeLibXPCConnectionError:"), imp_implementationWithBlock(^xpc_connection_t(id self, NSError **error) {
        NSString *service = objc_getAssociatedObject(self, kWKBService);
        if (!service) { if (error) *error = [NSError errorWithDomain:@"FrostlineWebKitBridge" code:1 userInfo:nil]; return nil; }
        xpc_connection_t conn = wkb_xpc_connection_create_mach_service(service.UTF8String, NULL, 0);
        WKB_LOG("ui makeLibXPCConnection %s -> %p", service.UTF8String, (__bridge void *)conn);
        return conn;
    }), "@@:^@");
    id (^grant)(id, id, NSError **) = ^id(id self, id capability, NSError **error) {
        (void)error;
        WKB_LOG("ui grantCapability %s on %s", [[capability description] UTF8String], [objc_getAssociatedObject(self, kWKBBundle) UTF8String]);
        return [FrostlineWKGrant new];
    };
    class_addMethod(c, sel_registerName("grantCapability:error:"), imp_implementationWithBlock(grant), "@@:@^@");
    class_addMethod(c, sel_registerName("grantCapability:error:invalidationHandler:"),
                    imp_implementationWithBlock(^id(id self, id capability, NSError **error, id handler) { (void)handler; return grant(self, capability, error); }), "@@:@^@@?");
    class_addMethod(c, sel_registerName("invalidate"), imp_implementationWithBlock(^(id self) {
        NSNumber *pid = objc_getAssociatedObject(self, kWKBPid);
        WKB_LOG("ui invalidate %s pid=%d", [objc_getAssociatedObject(self, kWKBBundle) UTF8String], pid.intValue);
        /* lab 4 t129: SIGKILL, not SIGTERM. WebKit can invalidate a helper right after spawning it (a WKWebView reading its
         * cookie store), while the raw clone child is still a copy of the app before its execve: a SIGTERM then ran the app's
         * own (Darling) signal handling in that copy and the app itself died, status 0xf (ParityLab cookies-ats-localnet,
         * MEASURED t129: 3 of 3 UI-test runs and a CLI repro). iOS ends an invalidated extension process outright too. */
        if (pid.intValue > 0) wkb_linux(WKB_L_KILL, pid.intValue, SIGKILL, 0, 0, 0);   /* exactly the helper this object spawned */
    }), "v@:");
    class_addMethod(c, sel_registerName("createVisibilityPropagationInteraction"), imp_implementationWithBlock(^id(id self) {
        (void)self; return [FrostlineWKInteraction new];
    }), "@@:");
    /* The genuine Swift BE class's .cxx_destruct expects ivars its Swift init would have set (MEASURED l4-wk7: SIGSEGV in
     * swift_cvw_destroyImpl <- BrowserEngineKit <- object_cxxDestructFromClass). This instance never ran that init, so
     * its dealloc drops our associated state and does not chain to the genuine one (one small leak per helper). */
    class_addMethod(c, sel_registerName("dealloc"), imp_implementationWithBlock(^(__unsafe_unretained id self) {
        objc_removeAssociatedObjects(self);
    }), "v@:");
    objc_registerClassPair(c);
    return c;
}

/* The helper's file in the resource view is a link whose text is Darling's form of a host path, /Volumes/SystemRoot/<host path>,
 * when the view's builder could not hard link the layer file (the layer and the view are different mounts of the shared store:
 * EXDEV on a one-person box, canary 12-01 r16: every web launch, "Cannot open ...: No such file or directory"). The Darwin side
 * follows such a link; the raw open() of mldr does not, so the final link is resolved here, the way the Darwin side reads it
 * (a few hops at most; a link of any other form is the kernel's to follow). */
static NSString *wkb_host_target(NSString *host) {
    for (int hop = 0; hop < 8; hop++) {
        char text[PATH_MAX];
        long n = wkb_linux(WKB_L_READLINKAT, -100, (long)host.fileSystemRepresentation, (long)text, sizeof(text) - 1, 0);
        if (n <= 0 || n >= (long)sizeof(text) - 1) break;   /* not a link (EINVAL), or nothing sensible */
        text[n] = 0;
        NSString *target = @(text);
        if ([target hasPrefix:@"/Volumes/SystemRoot/"]) host = [target substringFromIndex:19];
        else break;
    }
    return host;
}

static void wkb_launch(Class genuine, NSString *bundleID, id interruption, id completion) {
    void (^done)(id, NSError *) = completion;
    NSString *path = wkb_appex_for(bundleID);
    unsigned n = atomic_fetch_add(&wkb_counter, 1);
    NSString *service = [NSString stringWithFormat:@"org.frostline.webkit.%@.%d.%u", [bundleID stringByReplacingOccurrencesOfString:@"com.apple.WebKit." withString:@""], getpid(), n];
    WKB_LOG("ui launch request class=%s bundle=%s path=%s service=%s", class_getName(genuine), bundleID.UTF8String, path.UTF8String, service.UTF8String);
    if (!path || access(path.fileSystemRepresentation, X_OK)) {
        NSError *e = [NSError errorWithDomain:@"FrostlineWebKitBridge" code:2 userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"no helper for %@", bundleID]}];
        WKB_LOG("ui no helper executable for %s (%s)", bundleID.UTF8String, path.UTF8String);
        dispatch_async(dispatch_get_main_queue(), ^{ done(nil, e); });
        return;
    }
    wkb_linux_launch_info();
    NSString *host = getenv("FROSTLINE_WK_NO_MIRROR") || wkb_mldr_has_boothash() ? nil : wkb_mirror(path);
    if (!host) {
        /* The resource view links System/Library/ExtensionKit into the base layer with a relative link that climbs above
         * the prefix, so the helper's bundle is unreadable at /runtime-resources/... (MEASURED l4-b2: CFBundleGetMainBundle
         * NULL in both helpers). The resolved path is outside the prefix and mldr presents it as /Volumes/SystemRoot/...,
         * the form the app and every framework already use. */
        host = [path hasPrefix:@"/Volumes/SystemRoot/"] ? [path substringFromIndex:19] : path;   /* mldr opens a host path */
        host = wkb_host_target(host);
        long pfd = wkb_linux(WKB_L_OPENAT, -100, (long)host.fileSystemRepresentation, 0x200000 /* O_PATH */, 0, 0);
        if (pfd >= 0) {   /* the kernel's canonical path of the opened file (Darwin realpath stays inside the vchroot) */
            char link[64], rp[PATH_MAX]; snprintf(link, sizeof(link), "/proc/self/fd/%ld", pfd);
            long n = wkb_linux(WKB_L_READLINKAT, -100, (long)link, (long)rp, sizeof(rp) - 1, 0);
            wkb_linux(WKB_L_CLOSE, pfd, 0, 0, 0, 0);
            if (n > 0) { rp[n] = 0; host = @(rp); }
        }
    }
    char **envp = wkb_child_env(service.UTF8String, bundleID.UTF8String);
    char *argv[] = { wkb_mldr, (char *)host.fileSystemRepresentation, NULL };
    long keep[WKB_KEEP_MAX]; int nkeep = wkb_keep_fds(envp, keep);
    static int cloexec = -1;   /* close_range(CLOEXEC) available: probed once on an empty range */
    if (cloexec < 0) cloexec = getenv("FROSTLINE_WK_KEEP_FDS") && !strcmp(getenv("FROSTLINE_WK_KEEP_FDS"), "1") ? 0
                               : wkb_linux(WKB_L_CLOSE_RANGE, 0x7ffffffe, 0x7ffffffe, WKB_CLOSE_RANGE_CLOEXEC, 0, 0) == 0;
    long child = wkb_mldr[0] ? wkb_linux(WKB_L_CLONE, 17 /* SIGCHLD */, 0, 0, 0, 0) : -2;
    if (child == 0) {   /* raw clone child: only execve or exit, no Darwin code */
        if (cloexec > 0) {   /* L3-0391: [3, keep0-1], [keep0+1, keep1-1], ..., [last+1, max] close-on-exec */
            long lo = 3;
            for (int i = 0; i < nkeep; i++) { if (keep[i] > lo) wkb_linux(WKB_L_CLOSE_RANGE, lo, keep[i] - 1, WKB_CLOSE_RANGE_CLOEXEC, 0, 0); if (keep[i] + 1 > lo) lo = keep[i] + 1; }
            wkb_linux(WKB_L_CLOSE_RANGE, lo, 0xffffffffL, WKB_CLOSE_RANGE_CLOEXEC, 0, 0);
        }
        wkb_linux(WKB_L_EXECVE, (long)argv[0], (long)argv, (long)envp, 0, 0);
        wkb_linux(WKB_L_EXIT, 127, 0, 0, 0, 0);
        __builtin_unreachable();
    }
    for (char **e = envp; *e; e++) free(*e);
    free(envp);
    pid_t pid = child > 0 ? (pid_t)child : 0;
    int rc = child > 0 ? 0 : (int)-child;
    WKB_LOG("ui spawn %s via mldr=%s host=%s rc=%d pid=%d fds=%s kept=%d", bundleID.UTF8String, wkb_mldr, host.UTF8String, rc, pid,
            cloexec > 0 ? "standard" : "inherited", nkeep);
    if (rc) {
        NSError *e = [NSError errorWithDomain:NSPOSIXErrorDomain code:rc userInfo:nil];
        dispatch_async(dispatch_get_main_queue(), ^{ done(nil, e); });
        return;
    }
    id process = class_createInstance(wkb_subclass(genuine), 0);
    objc_setAssociatedObject(process, kWKBService, service, OBJC_ASSOCIATION_RETAIN);
    objc_setAssociatedObject(process, kWKBPid, @(pid), OBJC_ASSOCIATION_RETAIN);
    objc_setAssociatedObject(process, kWKBBundle, bundleID, OBJC_ASSOCIATION_RETAIN);
    struct wkb_reap *r = calloc(1, sizeof(*r));
    r->pid = pid; r->interruption = [interruption copy]; strlcpy(r->bundle, bundleID.UTF8String, sizeof(r->bundle)); strlcpy(r->service, service.UTF8String, sizeof(r->service));
    (void)CFBridgingRetain(r->interruption);
    pthread_t th; if (!pthread_create(&th, NULL, wkb_reaper, r)) pthread_detach(th);
    dispatch_async(dispatch_get_main_queue(), ^{ WKB_LOG("ui completion %s process=%p", bundleID.UTF8String, (__bridge void *)process); done(process, nil); });
}

/* lab 3 v33 (0217): WebKit diagnostics in the UI process, opt-in with the canon `diagverbs` token
 * (LINUX_UI_OBSERVER_DIAG_VERBS=1 in the app's environment). Generic: nothing depends on the app. For every WKWebView:
 *  - JS console and errors: a document-start user script (all frames) wraps console.log/info/warn/error/debug and listens for
 *    error/unhandledrejection; each entry goes two ways: postMessage to the "frostlineDiag" handler (JS -> UI process message
 *    delivery) and a page-side buffer that the UI process drains with evaluateJavaScript every 2 s (UI -> WebContent -> UI).
 *    A page whose console reaches us only through the poll has a broken JS -> native message path.
 *  - the poll line also reports document.readyState, location.href, the body's text length and the user script's own state;
 *  - every addScriptMessageHandler (name, handler class) and every delivered script message (handler, name, body prefix);
 *  - every setURLSchemeHandler:forURLScheme: and every scheme task start/stop (URL) on that handler;
 *  - loadRequest:, loadFileURL:allowingReadAccessToURL:, loadHTMLString:baseURL:, loadData:..., evaluateJavaScript sizes.
 *  - every user script the app registers runs inside try/catch (indirect eval: global var/function semantics kept) and
 *    reports "ran #n" first, so a script that never ran (or threw) is visible instead of WebKit's sanitized "Script error.";
 *  - the poll also reports which user scripts ran, the page-side visibility of every registered handler name, iframes and
 *    the scroll height.
 * FROSTLINE_WK_DIAG_SELFTEST=1 adds IPC self-tests (user scripts 8 KiB..128 KiB, 64 KiB evaluateJavaScript both directions).
 * Lines: "frostline-wkdiag ..." (capped at 4000 per process). Diagnostic only: nothing here runs without diagverbs. */
static atomic_int wkd_lines;
static NSMutableArray *wkd_names;   /* every script message handler name the app registered */
#define WKD_LOG(fmt, ...) do { if (atomic_fetch_add(&wkd_lines, 1) < 4000) { fprintf(stderr, "frostline-wkdiag pid=%d " fmt "\n", getpid(), ##__VA_ARGS__); fflush(stderr); } } while (0)
static NSString *wkd_short(id o, NSUInteger n) {
    NSString *s = [o isKindOfClass:[NSString class]] ? o : [o description];
    s = [[s stringByReplacingOccurrencesOfString:@"\n" withString:@"\\n"] stringByReplacingOccurrencesOfString:@"\r" withString:@""];
    return s.length > n ? [[s substringToIndex:n] stringByAppendingString:@"..."] : (s ?: @"(nil)");
}
static BOOL wkd_enabled(void) { const char *v = getenv("LINUX_UI_OBSERVER_DIAG_VERBS"); return v && !strcmp(v, "1"); }

@interface FrostlineWKDiagHandler : NSObject
@end
@implementation FrostlineWKDiagHandler
- (void)userContentController:(id)ucc didReceiveScriptMessage:(id)message {
    (void)ucc;
    id body = [message valueForKey:@"body"];
    NSDictionary *d = [body isKindOfClass:[NSDictionary class]] ? body : nil;
    if ([d[@"l"] isEqual:@"wc2ui"]) {   /* WebContent -> UI large-message check */
        NSString *m = d[@"m"]; NSUInteger zeros = 0, bad = 0;
        for (NSUInteger k = 0; k < m.length; k++) { unichar c = [m characterAtIndex:k]; if (c == 0) zeros++; if (c != (unichar)('a' + (k * 7 + k / 26) % 26)) bad++; }
        WKD_LOG("bigtest wc2ui len=%lu expected=%@ zeros=%lu mismatches=%lu", (unsigned long)m.length, d[@"n"], (unsigned long)zeros, (unsigned long)bad);
        return;
    }
    WKD_LOG("console via=message level=%s url=%s msg=%s", [wkd_short(d[@"l"] ?: @"?", 12) UTF8String],
            [wkd_short(d[@"u"] ?: @"", 120) UTF8String], [wkd_short(d[@"m"] ?: body, 400) UTF8String]);
}
@end

static NSString *const wkd_script =
    @"(function(){if(window.__frostlineDiag)return;var B=window.__frostlineDiag={q:[],n:0,posted:0,postErr:''};"
     "function S(a){try{return Array.prototype.map.call(a,function(x){if(x&&(x.stack||x.message!==undefined))return String(x.name||'Error')+': '+String(x.message)+' | '+String(x.stack||'');"
     "if(typeof x==='object'){try{return JSON.stringify(x)}catch(e){}}return String(x)}).join(' ').slice(0,600)}catch(e){return '?'}}"
     "function E(l,m){B.n++;var r={l:l,m:m,u:String(location.href).slice(0,200)};if(B.q.length<500)B.q.push(r);"
     "try{window.webkit.messageHandlers.frostlineDiag.postMessage(r);B.posted++}catch(e){B.postErr=String(e).slice(0,120)}}"
     "['log','info','warn','error','debug'].forEach(function(k){var o=console[k];console[k]=function(){E(k,S(arguments));"
     "try{return o.apply(console,arguments)}catch(e){}}});"
     "window.addEventListener('error',function(ev){E('onerror',(ev.message||'')+' @'+(ev.filename||'')+':'+(ev.lineno||0)+':'+(ev.colno||0)+"
     "(ev.error&&ev.error.stack?' '+ev.error.stack:''))},true);"
     "window.addEventListener('unhandledrejection',function(ev){E('rejection',S([ev.reason]))});E('diag','installed')})();";
static NSString *const wkd_poll =
    @"(function(){var B=window.__frostlineDiag||{q:[],n:-1,posted:-1,postErr:'no-script'};var q=B.q.splice(0,50);"
     "var fr=document.getElementsByTagName('iframe'),f0=-1;try{if(fr.length&&fr[0].contentDocument&&fr[0].contentDocument.body)f0=fr[0].contentDocument.body.innerText.length}catch(e){f0=-2}"
     "return JSON.stringify({rs:document.readyState,u:String(location.href).slice(0,200),body:(document.body&&document.body.innerText||'').length,"
     "frames:fr.length,f0:f0,sh:document.documentElement?document.documentElement.scrollHeight:-1,vis:document.visibilityState,"
     "us:(window.__frostlineDiagUS||[]).join(','),pend:(window.__frostlineDiagPending||[]).length,"
     "hv:(function(){var o=[];try{var h=window.webkit.messageHandlers;(window.__frostlineDiagNames||[]).forEach(function(k){o.push(k+'='+(!!h[k]?1:0))})}catch(e){o.push('err')}return o.join(',')})(),"
     "n:B.n,posted:B.posted,postErr:B.postErr,hasWK:!!(window.webkit&&window.webkit.messageHandlers),q:q})})()";

static NSString *wkd_big_string(NSUInteger n) {
    NSMutableString *b = [NSMutableString stringWithCapacity:n];
    for (NSUInteger k = 0; k < n; k++) [b appendFormat:@"%c", (char)('a' + (k * 7 + k / 26) % 26)];
    return b;
}
static void wkd_late_tests(id v) {
    NSString *big = wkd_big_string(65536);
    NSString *js = [NSString stringWithFormat:@"(function(){var s='%@';var h=0;for(var i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))|0;return 'len='+s.length+' hash='+h})()", big];
    ((void (*)(id, SEL, id, id))objc_msgSend)(v, sel_registerName("evaluateJavaScript:completionHandler:"), js, ^(id result, NSError *error) {
        WKD_LOG("bigtest evaluateJavaScript kb=64 script_bytes=%lu result=%s error=%s/%ld info=%s", (unsigned long)js.length, [wkd_short(result, 80) UTF8String],
                error ? error.domain.UTF8String : "-", (long)error.code, [wkd_short(error.userInfo, 700) UTF8String]);
    });
    /* the same at 8 KB (works for user scripts) and a 64 KB script made of many short statements (no long literal) */
    NSString *gen = @"(function(){[8192,16384,65536].forEach(function(n){var a=[];for(var k=0;k<n;k++)a.push(String.fromCharCode(97+(k*7+Math.floor(k/26))%26));"
        "window.webkit.messageHandlers.frostlineDiag.postMessage({l:'wc2ui',n:n,m:a.join('')})});return 'posted'})()";
    ((void (*)(id, SEL, id, id))objc_msgSend)(v, sel_registerName("evaluateJavaScript:completionHandler:"), gen, ^(id result, NSError *error) {
        WKD_LOG("bigtest wc2ui generator result=%s error=%s/%ld", [wkd_short(result, 40) UTF8String], error ? error.domain.UTF8String : "-", (long)error.code);
    });
    NSString *js8 = [NSString stringWithFormat:@"(function(){var s='%@';return 'len='+s.length})()", wkd_big_string(8192)];
    ((void (*)(id, SEL, id, id))objc_msgSend)(v, sel_registerName("evaluateJavaScript:completionHandler:"), js8, ^(id result, NSError *error) {
        WKD_LOG("bigtest evaluateJavaScript kb=8 result=%s error=%s/%ld info=%s", [wkd_short(result, 80) UTF8String], error ? error.domain.UTF8String : "-",
                (long)error.code, [wkd_short(error.userInfo, 500) UTF8String]);
    });
    NSMutableString *many = [NSMutableString stringWithString:@"(function(){var t=0;"];
    while (many.length < 65536) [many appendString:@"t=t+1;"];
    [many appendString:@"return 'stmts t='+t})()"];
    ((void (*)(id, SEL, id, id))objc_msgSend)(v, sel_registerName("evaluateJavaScript:completionHandler:"), many, ^(id result, NSError *error) {
        WKD_LOG("bigtest evaluateJavaScript kb=64 statements bytes=%lu result=%s error=%s/%ld info=%s", (unsigned long)many.length, [wkd_short(result, 80) UTF8String],
                error ? error.domain.UTF8String : "-", (long)error.code, [wkd_short(error.userInfo, 500) UTF8String]);
    });
    id ucc = [[v valueForKey:@"configuration"] valueForKey:@"userContentController"];
    NSString *src = [NSString stringWithFormat:@"/*frostline-diag*/(function(){var s='%@';try{window.webkit.messageHandlers.frostlineDiag.postMessage({l:'sizetest',m:'late kb=64 len='+s.length,u:String(location.href)})}catch(e){}})();", big];
    id t = ((id (*)(id, SEL, id, NSInteger, BOOL))objc_msgSend)([objc_getClass("WKUserScript") alloc], sel_registerName("initWithSource:injectionTime:forMainFrameOnly:"), src, 1, NO);
    ((void (*)(id, SEL, id))objc_msgSend)(ucc, sel_registerName("addUserScript:"), t);
    /* a late user script runs on the next document: reload once */
    ((void (*)(id, SEL))objc_msgSend)(v, sel_registerName("reload"));
    WKD_LOG("bigtest late user script kb=64 added, reload");
}

static void wkd_poll_view(id view, int round) {
    __weak id weak = view;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        id v = weak; if (!v || round > 600) return;
        if (round == 10 && getenv("FROSTLINE_WK_DIAG_SELFTEST")) wkd_late_tests(v);   /* large IPC both ways; reloads the page once */
        SEL ev = sel_registerName("evaluateJavaScript:completionHandler:");
        NSString *names; @synchronized ([FrostlineWKDiagHandler class]) { names = [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:(wkd_names ?: @[]) options:0 error:nil] encoding:NSUTF8StringEncoding]; }
        NSString *poll = [NSString stringWithFormat:@"window.__frostlineDiagNames=%@;%@", names ?: @"[]", wkd_poll];
        ((void (*)(id, SEL, id, id))objc_msgSend)(v, ev, poll, ^(id result, NSError *error) {
            if (error) WKD_LOG("poll view=%p round=%d error=%s/%ld %s", (__bridge void *)v, round, error.domain.UTF8String, (long)error.code,
                               [wkd_short(error.userInfo[@"WKJavaScriptExceptionMessage"] ?: error.localizedDescription, 200) UTF8String]);
            else {
                NSDictionary *d = [NSJSONSerialization JSONObjectWithData:[[result description] dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil];
                NSArray *q = d[@"q"];
                if (round < 3 || round % 15 == 0 || q.count)
                    WKD_LOG("poll view=%p round=%d userScriptsRan=[%s] pending=%s handlersVisible=[%s] readyState=%s url=%s bodyText=%s frames=%s frame0Text=%s scrollHeight=%s visibility=%s n=%s posted=%s postErr=%s hasMessageHandlers=%s queued=%lu",
                            (__bridge void *)v, round, [wkd_short(d[@"us"], 120) UTF8String], [wkd_short(d[@"pend"], 6) UTF8String], [wkd_short(d[@"hv"], 200) UTF8String],
                            [wkd_short(d[@"rs"], 20) UTF8String], [wkd_short(d[@"u"], 160) UTF8String],
                            [wkd_short(d[@"body"], 12) UTF8String], [wkd_short(d[@"frames"], 6) UTF8String], [wkd_short(d[@"f0"], 12) UTF8String],
                            [wkd_short(d[@"sh"], 12) UTF8String], [wkd_short(d[@"vis"], 12) UTF8String], [wkd_short(d[@"n"], 12) UTF8String], [wkd_short(d[@"posted"], 12) UTF8String],
                            [wkd_short(d[@"postErr"], 120) UTF8String], [wkd_short(d[@"hasWK"], 6) UTF8String], (unsigned long)q.count);
                for (NSDictionary *r in q)
                    WKD_LOG("console via=poll level=%s url=%s msg=%s", [wkd_short(r[@"l"], 12) UTF8String], [wkd_short(r[@"u"], 120) UTF8String],
                            [wkd_short(r[@"m"], 400) UTF8String]);
            }
            wkd_poll_view(v, round + 1);
        });
    });
}

static void wkd_wrap_instance(Class c, const char *selname, id (^make)(IMP orig, SEL sel)) {
    Method m = class_getInstanceMethod(c, sel_registerName(selname));
    if (!m) { WKD_LOG("no %s on %s", selname, class_getName(c)); return; }
    IMP orig = method_getImplementation(m);
    method_setImplementation(m, imp_implementationWithBlock(make(orig, sel_registerName(selname))));
}

/* Wrap a handler class's delegate method once (by class), logging each call. */
static NSMutableSet *wkd_wrapped_classes;
static void wkd_wrap_handler_class(id handler, const char *selname, const char *what) {
    Class c = object_getClass(handler);
    @synchronized ([FrostlineWKDiagHandler class]) {
        if (!wkd_wrapped_classes) wkd_wrapped_classes = [NSMutableSet set];
        NSString *key = [NSString stringWithFormat:@"%s/%s", class_getName(c), selname];
        if ([wkd_wrapped_classes containsObject:key]) return;
        [wkd_wrapped_classes addObject:key];
    }
    Method m = class_getInstanceMethod(c, sel_registerName(selname));
    if (!m) { WKD_LOG("%s handler class %s has no %s", what, class_getName(c), selname); return; }
    IMP orig = method_getImplementation(m); SEL sel = sel_registerName(selname);
    const char *cname = class_getName(c);
    if (!strcmp(what, "message")) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self, id ucc, id message) {
            WKD_LOG("script-message deliver handler=%s name=%s body=%s", cname, [wkd_short([message valueForKey:@"name"], 60) UTF8String],
                    [wkd_short([message valueForKey:@"body"], 160) UTF8String]);
            ((void (*)(id, SEL, id, id))orig)(self, sel, ucc, message);
        }));
    } else if (!strcmp(what, "message-reply")) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self, id ucc, id message, id reply) {
            WKD_LOG("script-message deliver(reply) handler=%s name=%s body=%s", cname, [wkd_short([message valueForKey:@"name"], 60) UTF8String],
                    [wkd_short([message valueForKey:@"body"], 160) UTF8String]);
            ((void (*)(id, SEL, id, id, id))orig)(self, sel, ucc, message, reply);
        }));
    } else if (!strcmp(what, "scheme-start")) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self, id webView, id task) {
            WKD_LOG("scheme-task start handler=%s url=%s", cname, [wkd_short([[task valueForKey:@"request"] URL].absoluteString, 200) UTF8String]);
            ((void (*)(id, SEL, id, id))orig)(self, sel, webView, task);
        }));
    } else if (!strcmp(what, "scheme-stop")) {
        method_setImplementation(m, imp_implementationWithBlock(^(id self, id webView, id task) {
            WKD_LOG("scheme-task stop handler=%s url=%s", cname, [wkd_short([[task valueForKey:@"request"] URL].absoluteString, 200) UTF8String]);
            ((void (*)(id, SEL, id, id))orig)(self, sel, webView, task);
        }));
    }
}

static void wkd_install(void) {
    static atomic_int done; if (atomic_exchange(&done, 1)) return;
    Class ucc = objc_getClass("WKUserContentController"), conf = objc_getClass("WKWebViewConfiguration"), wv = objc_getClass("WKWebView");
    if (!ucc || !conf || !wv) { atomic_store(&done, 0); return; }
    wkd_wrap_instance(ucc, "addScriptMessageHandler:name:", ^id(IMP orig, SEL sel) {
        return ^(id self, id handler, NSString *name) {
            WKD_LOG("addScriptMessageHandler name=%s handler=%s ucc=%p", name.UTF8String, class_getName(object_getClass(handler)), (__bridge void *)self);
            @synchronized ([FrostlineWKDiagHandler class]) { if (!wkd_names) wkd_names = [NSMutableArray array]; if (name && ![wkd_names containsObject:name]) [wkd_names addObject:name]; }
            if (![handler isKindOfClass:[FrostlineWKDiagHandler class]]) wkd_wrap_handler_class(handler, "userContentController:didReceiveScriptMessage:", "message");
            ((void (*)(id, SEL, id, id))orig)(self, sel, handler, name);
        };
    });
    wkd_wrap_instance(ucc, "addScriptMessageHandler:contentWorld:name:", ^id(IMP orig, SEL sel) {
        return ^(id self, id handler, id world, NSString *name) {
            WKD_LOG("addScriptMessageHandler name=%s world=%s handler=%s", name.UTF8String, [wkd_short([world valueForKey:@"name"] ?: @"page", 40) UTF8String],
                    class_getName(object_getClass(handler)));
            wkd_wrap_handler_class(handler, "userContentController:didReceiveScriptMessage:", "message");
            ((void (*)(id, SEL, id, id, id))orig)(self, sel, handler, world, name);
        };
    });
    wkd_wrap_instance(ucc, "addScriptMessageHandlerWithReply:contentWorld:name:", ^id(IMP orig, SEL sel) {
        return ^(id self, id handler, id world, NSString *name) {
            WKD_LOG("addScriptMessageHandlerWithReply name=%s handler=%s", name.UTF8String, class_getName(object_getClass(handler)));
            wkd_wrap_handler_class(handler, "userContentController:didReceiveScriptMessage:replyHandler:", "message-reply");
            ((void (*)(id, SEL, id, id, id))orig)(self, sel, handler, world, name);
        };
    });
    wkd_wrap_instance(conf, "setURLSchemeHandler:forURLScheme:", ^id(IMP orig, SEL sel) {
        return ^(id self, id handler, NSString *scheme) {
            WKD_LOG("setURLSchemeHandler scheme=%s handler=%s", scheme.UTF8String, class_getName(object_getClass(handler)));
            wkd_wrap_handler_class(handler, "webView:startURLSchemeTask:", "scheme-start");
            wkd_wrap_handler_class(handler, "webView:stopURLSchemeTask:", "scheme-stop");
            ((void (*)(id, SEL, id, id))orig)(self, sel, handler, scheme);
        };
    });
    wkd_wrap_instance(wv, "loadRequest:", ^id(IMP orig, SEL sel) {
        return ^id(id self, NSURLRequest *r) { WKD_LOG("loadRequest view=%p url=%s", (__bridge void *)self, [wkd_short(r.URL.absoluteString, 200) UTF8String]);
            return ((id (*)(id, SEL, id))orig)(self, sel, r); };
    });
    wkd_wrap_instance(wv, "loadFileURL:allowingReadAccessToURL:", ^id(IMP orig, SEL sel) {
        return ^id(id self, NSURL *u, NSURL *ra) { WKD_LOG("loadFileURL view=%p url=%s readAccess=%s", (__bridge void *)self,
            [wkd_short(u.absoluteString, 200) UTF8String], [wkd_short(ra.absoluteString, 200) UTF8String]);
            return ((id (*)(id, SEL, id, id))orig)(self, sel, u, ra); };
    });
    wkd_wrap_instance(wv, "loadHTMLString:baseURL:", ^id(IMP orig, SEL sel) {
        return ^id(id self, NSString *s, NSURL *b) { WKD_LOG("loadHTMLString view=%p bytes=%lu base=%s", (__bridge void *)self, (unsigned long)s.length,
            [wkd_short(b.absoluteString, 200) UTF8String]); return ((id (*)(id, SEL, id, id))orig)(self, sel, s, b); };
    });
    wkd_wrap_instance(wv, "evaluateJavaScript:completionHandler:", ^id(IMP orig, SEL sel) {
        return ^(id self, NSString *js, id completion) {
            /* log only: the completion is passed through untouched (wrapping it crashed WebKit's reply path, wk33-ish-4) */
            if (![js hasSuffix:wkd_poll])
                WKD_LOG("evaluateJavaScript view=%p bytes=%lu js=%s", (__bridge void *)self, (unsigned long)js.length, [wkd_short(js, 600) UTF8String]);
            ((void (*)(id, SEL, id, id))orig)(self, sel, js, completion);
        };
    });
    /* Each user script the app registers runs inside try/catch (indirect eval keeps its global-scope semantics for var and
     * function declarations), so an exception it throws is reported with its message and stack instead of WebKit's
     * sanitized "Script error." */
    static atomic_int wkd_us_n;
    wkd_wrap_instance(ucc, "addUserScript:", ^id(IMP orig, SEL sel) {
        return ^(id self, id script) {
            NSString *src = [script valueForKey:@"source"];
            if (![src hasPrefix:@"(function(){if(window.__frostlineDiag)"] && ![src hasPrefix:@"/*frostline-diag*/"] && src.length) {
                int n = atomic_fetch_add(&wkd_us_n, 1);
                NSInteger when = ((NSInteger (*)(id, SEL))objc_msgSend)(script, sel_registerName("injectionTime"));
                BOOL mainOnly = ((BOOL (*)(id, SEL))objc_msgSend)(script, sel_registerName("isForMainFrameOnly"));
                NSData *j = [NSJSONSerialization dataWithJSONObject:@[src] options:0 error:nil];
                NSString *lit = j ? [[NSString alloc] initWithData:j encoding:NSUTF8StringEncoding] : nil;
                if (lit.length > 2) {
                    NSString *wrapped = [NSString stringWithFormat:@"(function(){var R=(window.__frostlineDiagUS=window.__frostlineDiagUS||[]);R.push(%d);"
                        "try{window.webkit.messageHandlers.frostlineDiag.postMessage({l:'userscript-ran',m:'#%d top='+(window===window.top),u:String(location.href)})}catch(x){}"
                        "try{(0,eval)(%@[0])}catch(e){var m='frostline user script #%d threw: '+String(e&&e.name)+': '+String(e&&e.message)+' | '+String(e&&e.stack);"
                        "try{window.webkit.messageHandlers.frostlineDiag.postMessage({l:'userscript',m:m,u:String(location.href)})}catch(x){}"
                        "(window.__frostlineDiagPending=window.__frostlineDiagPending||[]).push(m)}})();", n, n, lit, n];
                    id us = ((id (*)(id, SEL, id, NSInteger, BOOL))objc_msgSend)([objc_getClass("WKUserScript") alloc],
                        sel_registerName("initWithSource:injectionTime:forMainFrameOnly:"), wrapped, when, mainOnly);
                    WKD_LOG("addUserScript #%d bytes=%lu injection=%ld mainFrameOnly=%d head=%s", n, (unsigned long)src.length, (long)when, mainOnly,
                            [wkd_short(src, 120) UTF8String]);
                    if (us) script = us;
                }
            }
            ((void (*)(id, SEL, id))orig)(self, sel, script);
        };
    });
    WKD_LOG("installed (diagverbs): console tap, message handlers, scheme handlers, loads, evaluateJavaScript, user scripts");
}

/* Called from the WKWebView init wrapper, before the genuine init (the configuration is copied by init). */
static void wkd_prepare_configuration(id configuration) {
    if (!wkd_enabled()) return;
    wkd_install();
    id ucc = [configuration valueForKey:@"userContentController"];
    Class us = objc_getClass("WKUserScript");
    if (!ucc || !us) return;
    static FrostlineWKDiagHandler *h; static dispatch_once_t once; dispatch_once(&once, ^{ h = [FrostlineWKDiagHandler new]; });
    @try {
        ((void (*)(id, SEL, id))objc_msgSend)(ucc, sel_registerName("removeScriptMessageHandlerForName:"), @"frostlineDiag");
        ((void (*)(id, SEL, id, id))objc_msgSend)(ucc, sel_registerName("addScriptMessageHandler:name:"), h, @"frostlineDiag");
    } @catch (id e) { WKD_LOG("diag handler not added: %s", [[e description] UTF8String]); }
    id script = ((id (*)(id, SEL, id, NSInteger, BOOL))objc_msgSend)([us alloc], sel_registerName("initWithSource:injectionTime:forMainFrameOnly:"),
                                                                       wkd_script, 0 /* AtDocumentStart */, NO);
    ((void (*)(id, SEL, id))objc_msgSend)(ucc, sel_registerName("addUserScript:"), script);
    /* FROSTLINE_WK_DIAG_SELFTEST=1 (with diagverbs): user-script delivery by size, each test script holding a string of
     * known length and content and reporting what arrived (lab 3 v33: >= 16 KiB arrived as NULs before 0219). */
    if (!getenv("FROSTLINE_WK_DIAG_SELFTEST")) return;
    static const int sizes[] = {8, 10, 12, 14, 15, 16, 64, 1016, 1116, 2016};   /* KB; 1016/1116 = 16/116 KB not main-frame-only, 2016 = 16 KB at document end */
    for (unsigned i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
        int kb = sizes[i] % 1000; BOOL mainOnly = sizes[i] < 1000; NSInteger when = sizes[i] >= 2000 ? 1 : 0;
        NSUInteger n = (NSUInteger)kb * 1024;
        NSMutableString *body = [NSMutableString stringWithCapacity:n];
        for (NSUInteger k = 0; k < n; k++) [body appendFormat:@"%c", (char)('a' + (k * 7 + k / 26) % 26)];
        NSString *src = [NSString stringWithFormat:@"/*frostline-diag*/(function(){var s='%@';var h=0;for(var i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))|0;"
            "try{window.webkit.messageHandlers.frostlineDiag.postMessage({l:'sizetest',m:'kb=%d mf=%d at=%ld len='+s.length+' hash='+h,u:String(location.href)})}catch(e){}})();",
            body, kb, mainOnly, (long)when];
        unsigned h = 0; for (NSUInteger k = 0; k < n; k++) h = h * 31u + (unsigned)[body characterAtIndex:k];
        WKD_LOG("sizetest kb=%d mainFrameOnly=%d injection=%ld expect len=%lu hash=%d script_bytes=%lu", kb, mainOnly, (long)when, (unsigned long)n, (int)h, (unsigned long)src.length);
        id t = ((id (*)(id, SEL, id, NSInteger, BOOL))objc_msgSend)([us alloc], sel_registerName("initWithSource:injectionTime:forMainFrameOnly:"), src, when, mainOnly);
        ((void (*)(id, SEL, id))objc_msgSend)(ucc, sel_registerName("addUserScript:"), t);
    }
}
static void wkd_after_init(id view) {
    if (!wkd_enabled() || !view) return;
    WKD_LOG("webview view=%p created; polling every 2 s", (__bridge void *)view);
    wkd_poll_view(view, 0);
}

static void wkb_replace_factory(const char *cls, const char *selector) {
    Class c = objc_getClass(cls);
    if (!c) { WKB_LOG("ui class %s not loaded", cls); return; }
    Method m = class_getClassMethod(c, sel_registerName(selector));
    if (!m) { WKB_LOG("ui %s +%s missing", cls, selector); return; }
    method_setImplementation(m, imp_implementationWithBlock(^(id self, NSString *bundleID, id interruption, id completion) {
        (void)self; wkb_launch(c, bundleID, interruption, completion);
    }));
    WKB_LOG("ui replaced +[%s %s]", cls, selector);
}

/* lab 2 C89 (TRIAGE #34): a field-focus event for drivers. A tap on a hosted web form (SafariViewService's OAuth sheet)
 * sometimes lands without focusing the field (the page still laying out, a busy service), and the keys typed next are
 * lost; DisplayHost's hit test only proves which process took the touch. Every web view this process creates is watched
 * on the main queue (every 150 ms, read-only: -[WKWebView _currentContentView], -[WKContentView _hasFocusedElement],
 * its form input session's _WKFocusedElementInfo). Each change of the focused field logs one line with
 * the field's role (WebKit's input type, secure entry) and its page-given name (label, placeholder) - never its value:
 *   frostline-webkit-focus pid=P focused=1 type=email(6) secure=0 responder=1 session=1 label="..." placeholder="..."
 *   frostline-webkit-focus pid=P focused=0
 * MEASURED t37: replacing -[WKContentView _elementDidFocus:...]'s implementation (even calling the original first) left
 * SafariViewService's OAuth page blank in 4 of 4 runs, so nothing in WebKit is hooked here.
 * FROSTLINE_WK_FOCUS_EVENTS=0 (the process environment) turns it off. */
static const char *wkb_input_type_name(long t) {
    static const char *names[] = {"none", "contenteditable", "text", "password", "textarea", "search", "email", "url", "phone",
        "number", "numberpad", "date", "datetimelocal", "month", "week", "time", "select", "color", "drawing"};
    return (t >= 0 && t < (long)(sizeof(names) / sizeof(names[0]))) ? names[t] : "other";
}
static void wkb_focus_text(id s, char *out, size_t n) {   /* page-given names only; quotes and controls dropped */
    size_t j = 0;
    const char *u = [s isKindOfClass:[NSString class]] ? [(NSString *)s UTF8String] : NULL;
    for (size_t i = 0; u && u[i] && j + 1 < n && i < 120; i++) {
        unsigned char c = (unsigned char)u[i];
        if (c < 0x20 || c == '"' || c == '\\') c = ' ';
        out[j++] = (char)c;
    }
    out[j] = 0;
}
static id wkb_send0(id o, const char *sel) {
    SEL s = sel_registerName(sel);
    return (o && [o respondsToSelector:s]) ? ((id (*)(id, SEL))objc_msgSend)(o, s) : nil;
}
/* the focus line for one content view, or "" when nothing is focused; fills *key with what identifies the focus */
static void wkb_focus_line(id view, char *line, size_t n, char *key, size_t kn) {
    SEL hasSel = sel_registerName("_hasFocusedElement");
    BOOL has = [view respondsToSelector:hasSel] && ((BOOL (*)(id, SEL))objc_msgSend)(view, hasSel);
    if (!has) { line[0] = 0; snprintf(key, kn, "0"); return; }
    id session = wkb_send0(view, "_formInputSession");
    id info = wkb_send0(session, "focusedElementInfo");
    long type = -1;
    char label[128] = "", placeholder[128] = "";
    if (info) {
        SEL ts = sel_registerName("type");
        if ([info respondsToSelector:ts]) type = ((long (*)(id, SEL))objc_msgSend)(info, ts);
        wkb_focus_text(wkb_send0(info, "label"), label, sizeof(label));
        wkb_focus_text(wkb_send0(info, "placeholder"), placeholder, sizeof(placeholder));
    }
    BOOL secure = type == 3;   /* WKInputTypePassword (textInputTraits is not read: WebKit builds it lazily) */
    BOOL responder = [view isFirstResponder];
    snprintf(line, n, "frostline-webkit-focus pid=%d focused=1 type=%s(%ld) secure=%d responder=%d session=%d label=\"%s\" placeholder=\"%s\"",
             getpid(), info ? wkb_input_type_name(type) : "unknown", type, secure ? 1 : 0, responder ? 1 : 0, session ? 1 : 0, label, placeholder);
    snprintf(key, kn, "1 %p %p %ld %d %d", (__bridge void *)session, (__bridge void *)info, type, secure ? 1 : 0, responder ? 1 : 0);
}
static void wkb_watch_focus(id webView) {
    const char *off = getenv("FROSTLINE_WK_FOCUS_EVENTS");
    if (off && !strcmp(off, "0")) return;
    static _Atomic int announced;
    if (!atomic_exchange(&announced, 1)) WKB_LOG("ui focus events on (web view focus watch, 150 ms)");
    __weak id weakView = webView;
    char *last = calloc(1, 160);   /* the focus key last logged; lives as long as the watch */
    if (!last) return;
    last[0] = '0';
    dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, 150 * NSEC_PER_MSEC), 150 * NSEC_PER_MSEC, 20 * NSEC_PER_MSEC);
    __block dispatch_source_t keep = t;
    dispatch_source_set_event_handler(t, ^{
        id wv = weakView;
        if (!wv) { dispatch_source_cancel(keep); keep = nil; free(last); return; }
        if (![wv window]) return;   /* not on screen: nothing a driver could type into */
        id cv = wkb_send0(wv, "_currentContentView");
        if (!cv) return;
        char line[512], key[160];
        wkb_focus_line(cv, line, sizeof(line), key, sizeof(key));
        if (!strcmp(key, last)) return;
        BOOL was = last[0] == '1';
        strlcpy(last, key, 160);
        if (line[0]) fprintf(stderr, "%s\n", line);
        else if (was) fprintf(stderr, "frostline-webkit-focus pid=%d focused=0\n", getpid());
        fflush(stderr);
    });
    dispatch_resume(t);
}

static _Atomic int wkb_installed;
static void wkb_install_ui(void) {
    if (!objc_getClass("BEWebContentProcess") || atomic_exchange(&wkb_installed, 1)) return;
    /* WebGL on: DOM rendering in the GPU process too (WebKit displays a GPU-process WebGL buffer only through remote-rendering
     * backing stores, RemoteLayerWithRemoteRenderingBackingStore::prepareToDisplay -> performDelegatedLayerDisplay) */
    NSDictionary *defaults = @{@"WebKit2GPUProcessForDOMRendering": @(wkb_webgl_ready != 0)};
    [[NSUserDefaults standardUserDefaults] registerDefaults:defaults];
    WKB_LOG("ui registered defaults %s", defaults.description.UTF8String);
    if (wkd_enabled()) wkd_install();   /* lab 3 0217: before the app builds its configuration */
    wkb_replace_factory("BEWebContentProcess", "webContentProcessWithBundleID:interruptionHandler:completion:");
    wkb_replace_factory("BENetworkingProcess", "networkProcessWithBundleID:interruptionHandler:completion:");
    wkb_replace_factory("BERenderingProcess", "renderingProcessWithBundleID:interruptionHandler:completion:");
    /* CPU painting: the remote layer tree stays (accelerated compositing on), backing stores become unaccelerated
     * ShareableBitmaps instead of IOSurfaces, which this runtime cannot create (MEASURED l4-wk16: WKCompositingLayers
     * with the right geometry, no contents, "IOSurface not available" at commit). */
    Class wv = objc_getClass("WKWebView");
    Method init = wv ? class_getInstanceMethod(wv, sel_registerName("initWithFrame:configuration:")) : NULL;
    if (init) {
        id (*orig)(id, SEL, CGRect, id) = (id (*)(id, SEL, CGRect, id))method_getImplementation(init);
        SEL sel = sel_registerName("initWithFrame:configuration:");
        method_setImplementation(init, imp_implementationWithBlock(^id(id self, CGRect frame, id configuration) {
            id prefs = [configuration valueForKey:@"preferences"];
            SEL setAD = sel_registerName("_setAcceleratedDrawingEnabled:");
            /* WebGL on: WebKit sets a canvas's GPU-process display buffer as delegated contents only on a layer that accelerates
             * drawing (PlatformCALayerRemote::setRemoteDelegatedContents; an unaccelerated layer's bitmap backing store drops
             * the IOSurface, MEASURED webgl lane: the contents layer stayed empty). Backing stores are then IOSurfaces, which the
             * DisplayHost IOSurface server provides. */
            if (wkb_webgl_ready)
                WKB_LOG("ui WKWebView init: accelerated drawing kept (WebGL on)");
            else if ([prefs respondsToSelector:setAD]) {
                ((void (*)(id, SEL, BOOL))objc_msgSend)(prefs, setAD, NO);
                WKB_LOG("ui WKWebView init: _setAcceleratedDrawingEnabled:NO on %p", (__bridge void *)prefs);
            }
            /* No GPU process on the software path (study: success = zero GPU helper requests): the GPU-process
             * features off through WebKit's generic feature API (MEASURED l4-s1-r1..6: a GPU helper launched each run). */
            static NSSet *gpuKeys;
            static dispatch_once_t once;
            dispatch_once(&once, ^{ gpuKeys = [NSSet setWithArray:@[@"UseGPUProcessForDOMRenderingEnabled", @"UseGPUProcessForCanvasRenderingEnabled",
                @"UseGPUProcessForMediaEnabled", @"UseGPUProcessForWebGLEnabled", @"UseGPUProcessForDisplayCapture",
                @"CaptureAudioInGPUProcessEnabled", @"CaptureVideoInGPUProcessEnabled", @"WebRTCPlatformCodecsInGPUProcessEnabled"]]; });
            Class wkp = objc_getClass("WKPreferences");
            SEL featuresSel = sel_registerName("_features"), setSel = sel_registerName("_setEnabled:forFeature:");
            if ([wkp respondsToSelector:featuresSel] && [prefs respondsToSelector:setSel]) {
                NSArray *features = ((id (*)(id, SEL))objc_msgSend)(wkp, featuresSel);
                NSMutableArray *off = [NSMutableArray array];
                for (id f in features) {
                    NSString *key = [f respondsToSelector:sel_registerName("key")] ? [f valueForKey:@"key"] : nil;
                    /* WebGL on: WebKit composites WebGL only from the GPU process (wkb_webgl.h), and only through remote-rendering
                     * backing stores (DOM rendering in the GPU process), so those two features stay on */
                    if (key && ([key isEqualToString:@"UseGPUProcessForWebGLEnabled"] || [key isEqualToString:@"UseGPUProcessForDOMRenderingEnabled"])
                        && wkb_webgl_ready) {
                        ((void (*)(id, SEL, BOOL, id))objc_msgSend)(prefs, setSel, YES, f);   /* the simulator default may be off */
                        WKB_LOG("ui WKWebView init: %s on (WebGL)", key.UTF8String);
                        continue;
                    }
                    if (key && [gpuKeys containsObject:key]) { ((void (*)(id, SEL, BOOL, id))objc_msgSend)(prefs, setSel, NO, f); [off addObject:key]; }
                }
                WKB_LOG("ui WKWebView init: GPU-process features off (%lu/%lu): %s", (unsigned long)off.count, (unsigned long)gpuKeys.count,
                        [[off componentsJoinedByString:@","] UTF8String]);
            }
            wkd_prepare_configuration(configuration);   /* lab 3 0217: diagverbs only */

            id view = orig(self, sel, frame, configuration);
            wkd_after_init(view);
            if (view) wkb_watch_focus(view);   /* lab 2 C89 */
            return view;
        }));
        WKB_LOG("ui wrapped -[WKWebView initWithFrame:configuration:]");
    }
    int n = wkb_rebind("/WebKit.framework/WebKit", (const void *)dlsym(RTLD_DEFAULT, "xpc_dictionary_set_fd"), (const void *)&wkb_xpc_dictionary_set_fd);
    WKB_LOG("ui rebound WebKit xpc_dictionary_set_fd slots=%d", n);
    wkb_rebind_sandbox();
    wkb_rebind_types();
}

static void wkb_image_added(const struct mach_header *mh, intptr_t slide) { (void)mh; (void)slide; wkb_install_ui(); }

__attribute__((constructor)) static void wkb_init(void) {
    signal(SIGUSR2, wkb_usr2);
    if (getenv("FROSTLINE_XPC_SERVICE")) {   /* L4-0025: hosted framework XPC service */
        wkb_install_fatal();
        WKB_LOG("xpc-service role loaded for %s", getenv("FROSTLINE_XPC_SERVICE"));
        _dyld_register_func_for_add_image(wkb_xpc_service_image_added);
        return;
    }
    if (getenv("FROSTLINE_WK_SERVICE")) {
        int n = wkb_rebind(NULL, (const void *)dlsym(RTLD_DEFAULT, "NSExtensionMain"), (const void *)&wkb_NSExtensionMain);
        int m = wkb_rebind_named(NULL, "19ExtensionFoundation", "4mainyyKFZ", (const void *)&wkb_AppExtension_main);
        wkb_rebind_sandbox();
        wkb_rebind_cancel();
        wkb_rebind_types();
        int32_t mi = wkb_main_index();
        WKB_LOG("helper role loaded into %s; NSExtensionMain slots rebound=%d AppExtension.main slots=%d", mi >= 0 ? _dyld_get_image_name((uint32_t)mi) : "?", n, m);
        _dyld_register_func_for_add_image(wkb_ax_image_added);
        if (getenv("FROSTLINE_WK_WEBGL_WATCH")) wkb_watch_webgl();
        return;
    }
    WKB_LOG("ui role loaded");
    wkb_webgl_snapshot();   /* before WebKit can launch a helper or read a preference */
    _dyld_register_func_for_add_image(wkb_ax_image_added);
    wkb_install_ui();
    if (!atomic_load(&wkb_installed)) _dyld_register_func_for_add_image(wkb_image_added);
}
