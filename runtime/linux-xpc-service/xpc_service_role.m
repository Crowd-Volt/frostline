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

extern xpc_connection_t fxs_xpc_connection_create_mach_service(const char *name, dispatch_queue_t q, uint64_t flags)
    __asm__("_xpc_connection_create_mach_service");
extern pid_t fxs_xpc_connection_get_pid(xpc_connection_t c) __asm__("_xpc_connection_get_pid");
extern void fxs_xpc_connection_activate(xpc_connection_t c) __asm__("_xpc_connection_activate");
#define FXS_MACH_SERVICE_LISTENER (1 << 0)
#define FXS_LOG(fmt, ...) do { fprintf(stderr, "frostline-xpcservice pid=%d " fmt "\n", getpid(), ##__VA_ARGS__); fflush(stderr); } while (0)

static int32_t fxs_main_index(void) {
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const struct mach_header *h = _dyld_get_image_header(i);
        if (h && h->filetype == MH_EXECUTE) return (int32_t)i;
    }
    return -1;
}

/* lab 4 L4-0003 wkb_rebind: every pointer slot in __got/__auth_got/__la_symbol_ptr/__nl_symbol_ptr of the matching images
 * that holds the resolved address of `old` is rewritten to `replacement` (dyld_sim does not apply an inserted image's
 * __interpose tuples to other images' binds: MEASURED lab 4 l4-wk6). suffix NULL = the main executable only. */
static int fxs_rebind(const char *suffix, const void *old, const void *replacement) {
    int changed = 0;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const char *name = _dyld_get_image_name(i);
        if (suffix ? (!name || strlen(name) < strlen(suffix) || strcmp(name + strlen(name) - strlen(suffix), suffix)) : (int32_t)i != fxs_main_index()) continue;
        const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header(i);
        intptr_t slide = _dyld_get_image_vmaddr_slide(i);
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
                    if (kr) { FXS_LOG("rebind %s %s slot %p protect kr=%d", name, sec->sectname, (void *)&slots[j], kr); continue; }
                    slots[j] = (void *)replacement;
                    changed++;
                }
            }
        }
    }
    return changed;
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
static void fxs_xpc_service_main(fxs_xpc_handler_t handler) {
    const char *name = getenv("FROSTLINE_XPC_SERVICE");
    FXS_LOG("%s: xpc_main intercepted, handler=%p bs_listener=%d", name, (void *)handler, atomic_load(&fxs_bs_listener_made));
    if (atomic_load(&fxs_bs_listener_made)) dispatch_main();   /* BoardServices already owns the name's listener */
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
    dispatch_main();
}
static void fxs_xpc_get_instance(unsigned char *uuid) { if (uuid) memset(uuid, 0, 16); }

static void fxs_rebind_all(void) {
    const void *gi = dlsym(RTLD_DEFAULT, "xpc_get_instance");
    if (gi) {
        int e = fxs_rebind("/BoardServices.framework/BoardServices", gi, (const void *)&fxs_xpc_get_instance) +
                fxs_rebind("/ExtensionFoundation.framework/ExtensionFoundation", gi, (const void *)&fxs_xpc_get_instance) +
                fxs_rebind("/Foundation.framework/Foundation", gi, (const void *)&fxs_xpc_get_instance);
        if (e) FXS_LOG("xpc_get_instance rebound slots=%d (null instance)", e);
    }
    const void *bs = dlsym(RTLD_DEFAULT, "xpc_connection_create_bs_service_listener");
    if (bs) {
        int f = fxs_rebind("/BoardServices.framework/BoardServices", bs, (const void *)&fxs_bs_service_listener);
        if (f) FXS_LOG("xpc_connection_create_bs_service_listener rebound slots=%d", f);
    }
    {   /* +[BSServicesConfiguration activateXPCService] ends in libxpc's xpc_main (its GOT slot is not reached by the rebind) */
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
                dispatch_main();
            }));
            FXS_LOG("+[BSServicesConfiguration activateXPCService] replaced");
        }
    }
    const void *orig = dlsym(RTLD_DEFAULT, "xpc_main");
    if (!orig) return;
    int a = fxs_rebind(NULL, orig, (const void *)&fxs_xpc_service_main);
    int b = fxs_rebind("/Foundation.framework/Foundation", orig, (const void *)&fxs_xpc_service_main);
    int c = fxs_rebind("/ExtensionFoundation.framework/ExtensionFoundation", orig, (const void *)&fxs_xpc_service_main);
    int d = fxs_rebind("/BoardServices.framework/BoardServices", orig, (const void *)&fxs_xpc_service_main);
    /* lab 2 C95: an extension job (RunningBoard extension launch) reaches xpc_main through PlugInKit's PKService */
    int e = fxs_rebind("/PlugInKit.framework/PlugInKit", orig, (const void *)&fxs_xpc_service_main);
    if (a + b + c + d + e) FXS_LOG("xpc_main rebound main=%d Foundation=%d ExtensionFoundation=%d BoardServices=%d PlugInKit=%d", a, b, c, d, e);
}
static void fxs_image_added(const struct mach_header *mh, intptr_t slide) { (void)mh; (void)slide; fxs_rebind_all(); }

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
}
