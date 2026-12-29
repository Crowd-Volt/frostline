// canon4.7 (P72): doctor logging hooks in the app's observer dylib. Every line goes to stderr, capped and
// deduplicated; nothing changes what the app sees except that os_log_type_enabled() answers true for error and
// fault while the mirror budget lasts (in an allowlist of images), so those messages reach the mirror under
// OS_ACTIVITY_MODE=disable.
//
//   frostline-oslog type=error|fault n=N image=IMG msg=TEXT          error/fault os_log (AttributeGraph preconditions,
//                                                                     errSec reasons, sandbox denials, ...)
//   frostline-abort caller=IMG+0xOFF frames=IMG+0xOFF,...            abort() and its callers
//   frostline-dlopen-failed n=N caller=IMG+0xOFF path=P error=E       dlopen() returning NULL
//   frostline-dlsym-failed n=N caller=IMG+0xOFF symbol=S error=E      dlsym() returning NULL
//
// Caps: 2000 os_log lines (a format repeats at its 1st-3rd, then 2^k-th use), 500 dl lines (one per path/symbol,
// recounted at 2^k), 8 abort lines. FROSTLINE_DIAG_HOOKS=0 turns every hook into a pass-through.
// Caller-relative lookups (dlopen of "@..." paths, dlsym with RTLD_NEXT/RTLD_SELF) are tail calls to the real
// function so dyld still sees the original caller; they are not logged.
//
// Hooking: dyld_sim here does not apply __DATA,__interpose tuples of the inserted observer (MEASURED canon4.7 c4.7-d1:
// hid_receipts.m's interposed IOHIDEventSystemClientRegisterEventCallback never ran). So every image's bound symbol
// pointers (__got, __auth_got, __la_symbol_ptr, __nl_symbol_ptr) that hold the real function's address are rebound to
// the hook, for the images present now and each image added later; the observer's own image is skipped. Where iOS's libraries share
// one table (iOS 27) its entries are, and os_log_type_enabled, which only some libraries get, in their stubs (shared_slots.h).
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include "../linux-ui-observer/fl_image_name.h"
#include "../linux-ui-observer/shared_slots.h"
#include <os/log.h>
#include <os/lock.h>
#include <execinfo.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <time.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <sys/mman.h>
#include <mach/mach.h>
#include <dispatch/dispatch.h>
#include <pthread.h>

extern void _os_log_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size);
extern void _os_log_error_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size);
extern void _os_log_fault_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size);

static bool (*real_os_log_type_enabled)(os_log_t, os_log_type_t);
static void (*real_os_log_impl)(void *, os_log_t, os_log_type_t, const char *, uint8_t *, uint32_t);
static void (*real_os_log_error_impl)(void *, os_log_t, os_log_type_t, const char *, uint8_t *, uint32_t);
static void (*real_os_log_fault_impl)(void *, os_log_t, os_log_type_t, const char *, uint8_t *, uint32_t);
static void (*real_abort)(void);
static void *(*real_dlopen)(const char *, int);
static void *(*real_dlsym)(void *, const char *);

static int fl_enabled = 1;
static _Atomic int fl_oslog_lines, fl_dl_lines, fl_abort_lines;
static __thread int fl_busy;

static int fl_enabled_env(void) {
    const char *v = getenv("FROSTLINE_DIAG_HOOKS");
    return !(v && v[0] == '0');
}

static unsigned long long fl_mono_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (unsigned long long)ts.tv_sec * 1000000ull + (unsigned long long)ts.tv_nsec / 1000ull;
}

static void fl_write_line(char *line, size_t cap) {
    size_t n = strnlen(line, cap - 1);
    int extra = snprintf(line + n, cap - n, " mono_us=%llu\n", fl_mono_us());
    if (extra < 0 || n + (size_t)extra >= cap) { line[cap - 2] = '\n'; line[cap - 1] = 0; }
    (void)write(2, line, strlen(line));
}

static void fl_site(const void *addr, char *out, size_t cap) {
    Dl_info info;
    if (addr && dladdr(addr, &info) && info.dli_fname) {
        const char *b = strrchr(info.dli_fname, '/');
        snprintf(out, cap, "%s+0x%lx", b ? b + 1 : info.dli_fname, (unsigned long)((uintptr_t)addr - (uintptr_t)info.dli_fbase));
    } else snprintf(out, cap, "0x%lx", (unsigned long)(uintptr_t)addr);
}

static void fl_escape(const char *in, char *out, size_t cap) {
    size_t o = 0;
    for (; in && *in && o + 3 < cap; in++) {
        unsigned char c = (unsigned char)*in;
        if (c == '\n') { out[o++] = '\\'; out[o++] = 'n'; }
        else if (c < 0x20) out[o++] = ' ';
        else out[o++] = (char)c;
    }
    out[o] = 0;
}

// ---- os_log mirror ---------------------------------------------------------------------------------------
#define FL_OSLOG_CAP 2000
/* lab 2 C53: a helper build may mirror lower os_log types from every image (-DFL_MIN_TYPE=0 -DFL_ENABLE_ALL_IMAGES); the observer
 * build keeps error/fault from the allowlist */
#ifndef FL_MIN_TYPE
#define FL_MIN_TYPE OS_LOG_TYPE_ERROR
#endif
#define FL_FMT_SLOTS 1024
static struct { const char *fmt; _Atomic unsigned long n; } fl_fmts[FL_FMT_SLOTS];

static unsigned long fl_fmt_count(const char *fmt) {
    uintptr_t h = ((uintptr_t)fmt >> 3) * 2654435761u;
    for (unsigned i = 0; i < 16; i++) {
        unsigned k = (unsigned)((h + i) % FL_FMT_SLOTS);
        const char *cur = __atomic_load_n(&fl_fmts[k].fmt, __ATOMIC_ACQUIRE);
        if (!cur) {
            const char *zero = NULL;
            if (!__atomic_compare_exchange_n(&fl_fmts[k].fmt, &zero, fmt, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) && zero != fmt)
                continue;
            cur = fmt;
        }
        if (cur == fmt) return atomic_fetch_add(&fl_fmts[k].n, 1) + 1;
    }
    return 1;
}

// In-process os_log argument buffer: [summary][count] then items [descriptor][size][bytes]; descriptor high
// nibble = type (0 scalar, 1 count, 2 string, 3 pointer, 4 object, 5 wide string, 6 errno, 7 mask).
struct fl_item { int type; int size; const uint8_t *data; };

static int fl_items(const uint8_t *buf, uint32_t size, struct fl_item *items, int max) {
    if (!buf || size < 2) return 0;
    int count = buf[1], n = 0;
    uint32_t off = 2;
    for (int i = 0; i < count && n < max && off + 2 <= size; i++) {
        int type = buf[off] >> 4, sz = buf[off + 1];
        if (off + 2 + (uint32_t)sz > size) break;
        items[n].type = type; items[n].size = sz; items[n].data = buf + off + 2; n++;
        off += 2 + (uint32_t)sz;
    }
    return n;
}

static unsigned long long fl_scalar(const struct fl_item *it) {
    unsigned long long v = 0;
    if (it->size > 0 && it->size <= 8) memcpy(&v, it->data, (size_t)it->size);
    return v;
}

static long long fl_signed(const struct fl_item *it) {
    unsigned long long v = fl_scalar(it);
    if (it->size == 1) return (signed char)v;
    if (it->size == 2) return (short)v;
    if (it->size == 4) return (int)v;
    return (long long)v;
}

static void fl_render(const char *fmt, const uint8_t *buf, uint32_t size, char *out, size_t cap) {
    struct fl_item items[48];
    int ni = fl_items(buf, size, items, 48), ii = 0;
    size_t o = 0;
#define PUT(...) do { int _w = snprintf(out + o, o < cap ? cap - o : 0, __VA_ARGS__); if (_w > 0) o += (size_t)_w; if (o >= cap) { out[cap - 1] = 0; return; } } while (0)
    for (const char *p = fmt; *p && o + 1 < cap; p++) {
        if (*p != '%') { out[o++] = *p; out[o] = 0; continue; }
        p++;
        if (*p == '%') { out[o++] = '%'; out[o] = 0; continue; }
        if (*p == '{') { while (*p && *p != '}') p++; if (*p) p++; }
        while (*p && strchr("-+ #0'", *p)) p++;
        int precision = -1;
        if (*p == '*') { if (ii < ni) ii++; p++; } else while (*p >= '0' && *p <= '9') p++;
        if (*p == '.') {
            p++;
            if (*p == '*') { if (ii < ni) precision = (int)fl_scalar(&items[ii++]); p++; }
            else { precision = 0; while (*p >= '0' && *p <= '9') precision = precision * 10 + (*p++ - '0'); }
        }
        while (*p && strchr("hlqjztL", *p)) p++;
        if (!*p) break;
        char conv = *p;
        if (conv == 'm') { PUT("%s", strerror(ii < ni && items[ii].type == 6 ? (int)fl_scalar(&items[ii++]) : errno)); continue; }
        if (ii >= ni) { PUT("<?>"); continue; }
        struct fl_item *it = &items[ii++];
        if (it->size == 0) { PUT("<private>"); continue; }
        switch (conv) {
        case 'd': case 'i': PUT("%lld", fl_signed(it)); break;
        case 'u': PUT("%llu", fl_scalar(it)); break;
        case 'x': PUT("%llx", fl_scalar(it)); break;
        case 'X': PUT("%llX", fl_scalar(it)); break;
        case 'o': PUT("%llo", fl_scalar(it)); break;
        case 'c': PUT("%c", (int)fl_scalar(it)); break;
        case 'p': PUT("0x%llx", fl_scalar(it)); break;
        case 'f': case 'e': case 'g': case 'a': case 'F': case 'E': case 'G': {
            double d = 0; if (it->size == 8) memcpy(&d, it->data, 8); PUT("%g", d); break; }
        case 's': {
            const char *s = NULL; if (it->size == 8) memcpy(&s, it->data, 8);
            if (!s) PUT("(null)"); else if (precision >= 0) PUT("%.*s", precision, s); else PUT("%.300s", s);
            break; }
        case '@': {
            const void *obj = NULL; if (it->size == 8) memcpy(&obj, it->data, 8);
            if (!obj) { PUT("(null)"); break; }
            CFStringRef d = CFCopyDescription((CFTypeRef)obj);
            char tmp[400] = {0};
            if (d) { CFStringGetCString(d, tmp, sizeof(tmp), kCFStringEncodingUTF8); CFRelease(d); }
            PUT("%s", tmp);
            break; }
        case 'P': PUT("<data:%d>", it->size); break;
        default: PUT("<%c>", conv); break;
        }
    }
#undef PUT
}

static void fl_mirror(void *dso, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size) {
    if (!fl_enabled || fl_busy || !format || type < FL_MIN_TYPE) return;
    if (atomic_load(&fl_oslog_lines) >= FL_OSLOG_CAP) return;
    unsigned long n = fl_fmt_count(format);
    if (n > 3 && (n & (n - 1))) return;
    if (atomic_fetch_add(&fl_oslog_lines, 1) >= FL_OSLOG_CAP) return;
    fl_busy = 1;
    char msg[700], esc[760], img[128], line[1100];
    fl_render(format, buf, size, msg, sizeof(msg));
    fl_escape(msg, esc, sizeof(esc));
    fl_site(dso, img, sizeof(img));
    char *plus = strchr(img, '+'); if (plus) *plus = 0;
    snprintf(line, sizeof(line), "frostline-oslog type=%s n=%lu image=%s msg=%s", type == OS_LOG_TYPE_FAULT ? "fault" : type == OS_LOG_TYPE_ERROR ? "error" : type == OS_LOG_TYPE_INFO ? "info" : type == OS_LOG_TYPE_DEBUG ? "debug" : "default", n, img, esc);
    fl_write_line(line, sizeof(line));
    fl_busy = 0;
}

static bool fl_os_log_type_enabled(os_log_t log, os_log_type_t type) {
    if (fl_enabled && (type == OS_LOG_TYPE_ERROR || type == OS_LOG_TYPE_FAULT || (FL_MIN_TYPE < OS_LOG_TYPE_ERROR && type >= FL_MIN_TYPE)) && atomic_load(&fl_oslog_lines) < FL_OSLOG_CAP)
        return true;
    return real_os_log_type_enabled(log, type);
}

static void fl_os_log_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size) {
    fl_mirror(dso, type, format, buf, size);
    real_os_log_impl(dso, log, type, format, buf, size);
}

static void fl_os_log_error_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size) {
    fl_mirror(dso, OS_LOG_TYPE_ERROR, format, buf, size);
    real_os_log_error_impl(dso, log, type, format, buf, size);
}

static void fl_os_log_fault_impl(void *dso, os_log_t log, os_log_type_t type, const char *format, uint8_t *buf, uint32_t size) {
    fl_mirror(dso, OS_LOG_TYPE_FAULT, format, buf, size);
    real_os_log_fault_impl(dso, log, type, format, buf, size);
}

// ---- abort() site ------------------------------------------------------------------------------------------
__attribute__((noreturn)) static void fl_abort(void) {
    if (fl_enabled && atomic_fetch_add(&fl_abort_lines, 1) < 8) {
        void *frames[10];
        int n = backtrace(frames, 10);
        char line[900], site[128];
        size_t o = 0;
        fl_site(__builtin_return_address(0), site, sizeof(site));
        o += (size_t)snprintf(line, sizeof(line), "frostline-abort pid=%d caller=%s frames=", getpid(), site);
        for (int i = 1; i < n && o + 140 < sizeof(line); i++) {
            fl_site(frames[i], site, sizeof(site));
            o += (size_t)snprintf(line + o, sizeof(line) - o, "%s%s", i > 1 ? "," : "", site);
        }
        fl_write_line(line, sizeof(line));
    }
    real_abort();
    __builtin_unreachable();
}

// ---- dlopen / dlsym failures ---------------------------------------------------------------------------------
#define FL_DL_CAP 500
#define FL_DL_SLOTS 512
static struct { unsigned long long key; unsigned long n; } fl_dl[FL_DL_SLOTS];
static os_unfair_lock fl_dl_lock = OS_UNFAIR_LOCK_INIT;

static unsigned long fl_dl_count(const char *kind, const char *name) {
    unsigned long long h = 1469598103934665603ull;
    for (const char *p = kind; *p; p++) h = (h ^ (unsigned char)*p) * 1099511628211ull;
    for (const char *p = name ? name : "(null)"; *p; p++) h = (h ^ (unsigned char)*p) * 1099511628211ull;
    if (!h) h = 1;
    unsigned long n = 1;
    os_unfair_lock_lock(&fl_dl_lock);
    for (unsigned i = 0; i < FL_DL_SLOTS; i++) {
        unsigned k = (unsigned)((h + i) % FL_DL_SLOTS);
        if (!fl_dl[k].key) { fl_dl[k].key = h; fl_dl[k].n = 0; }
        if (fl_dl[k].key == h) { n = ++fl_dl[k].n; break; }
    }
    os_unfair_lock_unlock(&fl_dl_lock);
    return n;
}

static void fl_dl_note(const char *kind, const char *field, const char *name, const void *caller, const char *error) {
    unsigned long n = fl_dl_count(kind, name);
    if (n & (n - 1)) return;
    if (atomic_fetch_add(&fl_dl_lines, 1) >= FL_DL_CAP) return;
    char site[128], err[400], line[900];
    fl_site(caller, site, sizeof(site));
    fl_escape(error ? error : "-", err, sizeof(err));
    snprintf(line, sizeof(line), "frostline-%s-failed n=%lu caller=%s %s=%.300s error=%s", kind, n, site, field, name ? name : "(null)", err);
    fl_write_line(line, sizeof(line));
}

static void *fl_dlopen(const char *path, int mode) {
    if (!fl_enabled || fl_busy || !path || path[0] == '@' || atomic_load(&fl_dl_lines) >= FL_DL_CAP)
        __attribute__((musttail)) return real_dlopen(path, mode);
    void *h = real_dlopen(path, mode);
    if (!h) {
        fl_busy = 1;
        const char *e = dlerror();
        char copy[400]; snprintf(copy, sizeof(copy), "%s", e ? e : "-");
        fl_dl_note("dlopen", "path", path, __builtin_return_address(0), copy);
        (void)real_dlopen(path, mode); // fails again: restores the dlerror() state the caller may read
        fl_busy = 0;
    }
    return h;
}

static void *fl_dlsym(void *handle, const char *symbol) {
    if (!fl_enabled || fl_busy || handle == RTLD_NEXT || handle == RTLD_SELF || atomic_load(&fl_dl_lines) >= FL_DL_CAP)
        __attribute__((musttail)) return real_dlsym(handle, symbol);
    void *s = real_dlsym(handle, symbol);
    if (!s) {
        fl_busy = 1;
        const char *e = dlerror();
        char copy[400]; snprintf(copy, sizeof(copy), "%s", e ? e : "-");
        fl_dl_note("dlsym", "symbol", symbol, __builtin_return_address(0), copy);
        (void)real_dlsym(handle, symbol);
        fl_busy = 0;
    }
    return s;
}

// ---- entitlement cache ---------------------------------------------------------------------------------------
// first-frame 12-13 (MEASURED, lab, Settings): CFPreferences asks xpc_copy_entitlement_for_self once per preferences
// domain (CFPrefsPlistSource _isSharedInTheiOSSimulator), and every call reads the entitlement blob again and parses the
// whole entitlement plist: 17 % of Settings' main thread from scene connect to its first frame (~0.16 s), 0.27 CPU-s per
// launch. A process's own entitlements cannot change while it runs (a fork child keeps the parent's, as it should; exec
// starts with an empty cache), so each key is read once and answered from a private copy afterwards. Callers own what
// they get: a fresh xpc_copy of the cached value, so a caller that releases or changes it never touches the cache.
// FL_ENT_CACHE_BEGIN (the host test compiles this block with stub xpc functions)
typedef void *fl_xpc_object_t;
#define FL_ENT_SLOTS 64
static struct { char *key; fl_xpc_object_t value; } fl_ents[FL_ENT_SLOTS];
static unsigned fl_nents;
static unsigned long fl_ent_hits, fl_ent_misses;
static os_unfair_lock fl_ent_lock = OS_UNFAIR_LOCK_INIT;
static fl_xpc_object_t (*real_xpc_copy_entitlement_for_self)(const char *);
static fl_xpc_object_t (*fl_ent_xpc_copy)(fl_xpc_object_t);   // libxpc's, by dlsym: the objects stay out of ARC
static void (*fl_ent_xpc_release)(fl_xpc_object_t);

static int fl_ent_find(const char *key, fl_xpc_object_t *value) { // under fl_ent_lock
    for (unsigned i = 0; i < fl_nents; i++)
        if (!strcmp(fl_ents[i].key, key)) { *value = fl_ents[i].value; return 1; }
    return 0;
}

static fl_xpc_object_t fl_entitlement_lookup(const char *key) {
    fl_xpc_object_t cached = NULL, out;
    os_unfair_lock_lock(&fl_ent_lock);
    int hit = fl_ent_find(key, &cached);
    // the copy is made under the lock: the cached value is never released, and nothing else reads it unlocked
    if (hit) { fl_ent_hits++; out = cached ? fl_ent_xpc_copy(cached) : NULL; }
    os_unfair_lock_unlock(&fl_ent_lock);
    if (hit) return out;
    out = real_xpc_copy_entitlement_for_self(key);   // not under the lock: libxpc may call back into hooked functions
    fl_xpc_object_t mine = out ? fl_ent_xpc_copy(out) : NULL;
    char *k = strdup(key);
    os_unfair_lock_lock(&fl_ent_lock);
    fl_ent_misses++;
    if (k && fl_nents < FL_ENT_SLOTS && !fl_ent_find(key, &cached)) {
        fl_ents[fl_nents].key = k; fl_ents[fl_nents].value = mine; fl_nents++; k = NULL; mine = NULL;
    }
    os_unfair_lock_unlock(&fl_ent_lock);
    free(k);
    if (mine) fl_ent_xpc_release(mine);   // lost a race to the same key, or the table is full: answer uncached
    return out;
}
// after fork() the child's lock must not be held by a thread that no longer exists
static void fl_ent_prefork(void) { os_unfair_lock_lock(&fl_ent_lock); }
static void fl_ent_postfork_parent(void) { os_unfair_lock_unlock(&fl_ent_lock); }
static void fl_ent_postfork_child(void) { fl_ent_lock = OS_UNFAIR_LOCK_INIT; }
// FL_ENT_CACHE_END

static fl_xpc_object_t fl_xpc_copy_entitlement_for_self(const char *key) {
    if (!fl_enabled || !key || !fl_ent_xpc_copy || !fl_ent_xpc_release)
        __attribute__((musttail)) return real_xpc_copy_entitlement_for_self(key);
    return fl_entitlement_lookup(key);
}

static void fl_ent_report(void *ctx) {
    (void)ctx;
    char line[160];
    os_unfair_lock_lock(&fl_ent_lock);
    snprintf(line, sizeof(line), "frostline-entitlement-cache keys=%u hits=%lu misses=%lu", fl_nents, fl_ent_hits, fl_ent_misses);
    os_unfair_lock_unlock(&fl_ent_lock);
    fl_write_line(line, sizeof(line));
}

// ---- rebinding -----------------------------------------------------------------------------------------------
struct fl_rebind { const char *name; void *hook; void **real; };
static struct fl_rebind fl_rebinds[] = {
    {"os_log_type_enabled", (void *)fl_os_log_type_enabled, (void **)&real_os_log_type_enabled},
    {"_os_log_impl", (void *)fl_os_log_impl, (void **)&real_os_log_impl},
    {"_os_log_error_impl", (void *)fl_os_log_error_impl, (void **)&real_os_log_error_impl},
    {"_os_log_fault_impl", (void *)fl_os_log_fault_impl, (void **)&real_os_log_fault_impl},
    {"abort", (void *)fl_abort, (void **)&real_abort},
    {"dlopen", (void *)fl_dlopen, (void **)&real_dlopen},
    {"dlsym", (void *)fl_dlsym, (void **)&real_dlsym},
    {"xpc_copy_entitlement_for_self", (void *)fl_xpc_copy_entitlement_for_self, (void **)&real_xpc_copy_entitlement_for_self},
};
#define FL_NREBIND (sizeof(fl_rebinds) / sizeof(fl_rebinds[0]))
static const struct mach_header_64 *fl_self_header;
/* os_log_type_enabled is answered true for error/fault only inside these images (canon4.7 c4.7-d2/d3: forcing it in
 * every image made Network.framework build a backtrace string for each failing socket getsockopt/ioctl and the 14 MB
 * bundle read went 8.5 s -> 19-20 s). Everywhere else the error/fault mirror still sees messages that are already
 * enabled. */
static const char *fl_enable_images[] = {"AttributeGraph", "SwiftUI", "SwiftUICore", "Security", "libsystem_sandbox.dylib",
    "UIKitCore", "CoreFoundation", "Foundation", "FrontBoardServices", "BackBoardServices", "RunningBoardServices",
    "BaseBoard", "libxpc.dylib", "libdispatch.dylib", "CoreData", "QuartzCore", "UIKitServices", "libswiftCore.dylib", NULL};
static _Atomic unsigned long fl_enable_images_bound;

static int fl_image_enables(const struct mach_header *mh) {
#ifdef FL_ENABLE_ALL_IMAGES
    (void)mh; return 1;
#endif
    const char *b = fl_image_leaf(fl_image_install_name(mh));
    if (!b) return 0;
    for (int i = 0; fl_enable_images[i]; i++)
        if (!strcmp(b, fl_enable_images[i])) return 1;
    return 0;
}
static _Atomic unsigned long fl_rebound_slots, fl_rebound_images;
/* All eight live in four small libraries that the shared cache keeps together, and nearly every slot of the 1,100 libraries points elsewhere:
 * the range of the eight says no in one comparison instead of eight. */
static uintptr_t fl_real_first = UINTPTR_MAX, fl_real_last;

static void fl_rebind_image(const struct mach_header *mh, intptr_t slide) {
    const struct mach_header_64 *h = (const struct mach_header_64 *)mh;
    if (!fl_enabled || h == fl_self_header || h->magic != MH_MAGIC_64) return;
    const struct load_command *lc = (const struct load_command *)(h + 1);
    unsigned long slots = 0;
    int enables = fl_image_enables(mh);
    long page = sysconf(_SC_PAGESIZE);
    for (uint32_t i = 0; i < h->ncmds; i++, lc = (const struct load_command *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const struct segment_command_64 *)lc;
        if (strncmp(seg->segname, "__DATA", 6) && strcmp(seg->segname, "__AUTH_CONST") && strcmp(seg->segname, "__AUTH")) continue;
        const struct section_64 *sec = (const struct section_64 *)(seg + 1);
        for (uint32_t j = 0; j < seg->nsects; j++, sec++) {
            if (strcmp(sec->sectname, "__got") && strcmp(sec->sectname, "__auth_got") &&
                strcmp(sec->sectname, "__la_symbol_ptr") && strcmp(sec->sectname, "__nl_symbol_ptr")) continue;
            void **ptrs = (void **)(uintptr_t)(sec->addr + (uint64_t)slide);
            size_t n = (size_t)(sec->size / sizeof(void *));
            for (size_t k = 0; k < n; k++) {
                if ((uintptr_t)ptrs[k] < fl_real_first || (uintptr_t)ptrs[k] > fl_real_last) continue;
                for (size_t r = 0; r < FL_NREBIND; r++) {
                    if (ptrs[k] != *fl_rebinds[r].real) continue;
                    if (r == 0 && !enables) break; /* os_log_type_enabled: allowlisted images only */
                    uintptr_t start = (uintptr_t)&ptrs[k] & ~(uintptr_t)(page - 1);
                    if (mprotect((void *)start, (size_t)page, PROT_READ | PROT_WRITE) == 0) {
                        __atomic_store_n(&ptrs[k], fl_rebinds[r].hook, __ATOMIC_RELEASE);
                        slots++;
                    }
                    break;
                }
            }
        }
    }
    if (!slots) {
        void *from[FL_NREBIND], *to[FL_NREBIND];
        for (size_t r = 0; r < FL_NREBIND; r++) { from[r] = r ? *fl_rebinds[r].real : NULL; to[r] = fl_rebinds[r].hook; }   // 0: below
        slots = (unsigned long)fl_shared_rebind(mh, slide, from, to, (int)FL_NREBIND);
        if (enables) slots += (unsigned long)fl_stubs_rebind(mh, slide, (void *)real_os_log_type_enabled, fl_rebinds[0].hook);
    }
    if (slots) { atomic_fetch_add(&fl_rebound_slots, slots); atomic_fetch_add(&fl_rebound_images, 1); }
    if (enables) atomic_fetch_add(&fl_enable_images_bound, 1);
}

// canon4.8 (P78): name the libdispatch main-queue runloop port (the destination of msgh_id 78 =
// wakeup_runloop_thread, libdispatch protocol.defs subsystem 64 + 14) in the app's own port space, with its right type,
// queue limit and pending count, from a background queue at +5, +30 and +90 s:
//   frostline-mainq-port probe=N name=0x.. pid=P type=0x.. kr=K1,K2 qlimit=Q msgcount=M
static void fl_mainq_probe(void *ctx) {
    char line[256];
    mach_port_t (*getp)(void) = (mach_port_t (*)(void))dlsym(RTLD_DEFAULT, "_dispatch_get_main_queue_port_4CF");
    if (!getp) {
        snprintf(line, sizeof(line), "frostline-mainq-port probe=%ld unavailable", (long)(intptr_t)ctx);
        fl_write_line(line, sizeof(line));
        return;
    }
    mach_port_t p = getp();
    mach_port_type_t t = 0;
    kern_return_t k1 = mach_port_type(mach_task_self(), p, &t);
    mach_port_status_t st = {0};
    mach_msg_type_number_t n = MACH_PORT_RECEIVE_STATUS_COUNT;
    kern_return_t k2 = mach_port_get_attributes(mach_task_self(), p, MACH_PORT_RECEIVE_STATUS, (mach_port_info_t)&st, &n);
    snprintf(line, sizeof(line), "frostline-mainq-port probe=%ld name=0x%x pid=%d type=0x%x kr=%d,%d qlimit=%u msgcount=%u",
             (long)(intptr_t)ctx, p, getpid(), t, k1, k2, st.mps_qlimit, st.mps_msgcount);
    fl_write_line(line, sizeof(line));
}

__attribute__((constructor)) static void fl_diag_init(void) {
    fl_enabled = fl_enabled_env();
    Dl_info self;
    if (dladdr((const void *)fl_diag_init, &self)) fl_self_header = (const struct mach_header_64 *)self.dli_fbase;
    for (size_t r = 0; r < FL_NREBIND; r++) *fl_rebinds[r].real = dlsym(RTLD_DEFAULT, fl_rebinds[r].name);
    for (size_t r = 0; r < FL_NREBIND; r++) {
        uintptr_t real = (uintptr_t)*fl_rebinds[r].real;
        if (!real) fl_enabled = 0; // all or nothing
        if (real < fl_real_first) fl_real_first = real;
        if (real > fl_real_last) fl_real_last = real;
    }
    if (!fl_enabled) {
        fprintf(stderr, "frostline-diag-hooks enabled=0\n");
        return;
    }
    fl_ent_xpc_copy = (fl_xpc_object_t (*)(fl_xpc_object_t))dlsym(RTLD_DEFAULT, "xpc_copy");
    fl_ent_xpc_release = (void (*)(fl_xpc_object_t))dlsym(RTLD_DEFAULT, "xpc_release");
    pthread_atfork(fl_ent_prefork, fl_ent_postfork_parent, fl_ent_postfork_child);
    _dyld_register_func_for_add_image(fl_rebind_image); // runs for every image already loaded, then for each new one
    char line[200];
    snprintf(line, sizeof(line), "frostline-diag-hooks enabled=1 images=%lu slots=%lu enable-images=%lu", atomic_load(&fl_rebound_images),
             atomic_load(&fl_rebound_slots), atomic_load(&fl_enable_images_bound));
    fl_write_line(line, sizeof(line));
    dispatch_queue_t bg = dispatch_get_global_queue(QOS_CLASS_UTILITY, 0);
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC), bg, (void *)1, fl_mainq_probe);
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC), bg, NULL, fl_ent_report);
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 30 * NSEC_PER_SEC), bg, (void *)2, fl_mainq_probe);
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 90 * NSEC_PER_SEC), bg, (void *)3, fl_mainq_probe);
}
