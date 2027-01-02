/* Optional diagnostic image. Default mode only observes existing app windows.
 * An explicit separate mode traces the supplied app's own launch method and
 * invokes it once if system launch has not done so. It never creates a scene,
 * window or view itself, changes application state, or supplies an IPC reply. */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <dispatch/dispatch.h>
#include <sys/resource.h>
#include "windowless.h"
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <time.h>
#include <stdlib.h>
#include <string.h>

#include <sys/stat.h>
#include <unistd.h>

/* lab 3 L3-0314: the observer's lines (milestones, ui-ready, the observe passes) go to a copy of the stderr the app was
 * started with, taken in the constructor before main(). An app may redirect fd 2 itself: ownCloud's SDK points fd 2 at a
 * pipe of its own (stderr capture), so every observer line after that, ui-ready included, went into the app's pipe and
 * `frostline up` never saw a first UI (8/8 launches "no first UI" while the app showed its Welcome screen).
 * Kill switch: FROSTLINE_OBSERVER_OWN_STDERR=0 (write to fd 2 as before). */
static int fl_err_fd = -1;
__attribute__((format(printf, 1, 2))) static void fl_eprintf(const char *fmt, ...) {
    char buf[4096]; va_list ap; va_start(ap, fmt); int n = vsnprintf(buf, sizeof buf, fmt, ap); va_end(ap);
    if (n < 0) return;
    if ((size_t)n >= sizeof buf) n = sizeof buf - 1;
    int fd = fl_err_fd >= 0 ? fl_err_fd : 2;
    for (int off = 0; off < n; ) { ssize_t w = write(fd, buf + off, n - off); if (w <= 0) { if (w < 0 && errno == EINTR) continue; break; } off += w; }
}
static void fl_err_open(void) {
    const char *k = getenv("FROSTLINE_OBSERVER_OWN_STDERR");
    if (fl_err_fd >= 0 || (k && !strcmp(k, "0"))) return;
    fl_err_fd = fcntl(2, F_DUPFD_CLOEXEC, 200);
}
#include <dlfcn.h>
#include <objc/runtime.h>
#include <objc/message.h>
#include <stdatomic.h>

#include <pthread.h>
#include <stdbool.h>
#include <CommonCrypto/CommonDigest.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include "../linux-ui-observer/fl_image_name.h"
#include "../linux-ui-observer/early_calendar.h"
#include "../linux-ui-observer/app_gate.h"
#include "../linux-ui-observer/early_services.h"
#include <sys/mman.h>
// L3-0357: per-process snapshots survive a crash and do not grow with shader count.
// No shader source, compiler text or application data is recorded.
static pthread_mutex_t fl_shader_mutex = PTHREAD_MUTEX_INITIALIZER;
static unsigned long long fl_gl_failed, fl_gl_builds, fl_gl_content_calls, fl_gl_content_failed, fl_gl_function_calls, fl_gl_function_failed;
static bool fl_gl_active;
static void fl_gl_snapshot() {
    char path[128], tmp[140], body[512];
    snprintf(path, sizeof path, "/frames/gl-shaders-%d.json", getpid());
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    snprintf(body, sizeof body, "{\"gl_shader_build_failed\":%llu,\"gl_shader_build_count\":%llu,\"gl_shader_content_count\":%llu,\"gl_shader_content_failed\":%llu,\"gl_shader_function_count\":%llu,\"gl_shader_function_failed\":%llu,\"gl_shader_counter_active\":%s}\n", fl_gl_failed, fl_gl_builds, fl_gl_content_calls, fl_gl_content_failed, fl_gl_function_calls, fl_gl_function_failed, fl_gl_active ? "true" : "false");
    // Do not allocate stdio buffers in the JIT's allocation path.
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    size_t size = strlen(body), offset = 0;
    while (offset < size) {
        ssize_t count = write(fd, body + offset, size - offset);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) break;
        offset += (size_t)count;
    }
    bool ok = close(fd) == 0;
    if (ok && offset == size) rename(tmp, path);
}
typedef int (*fl_cvms_build_fn)(void *, void *, void *, void *, void *, uint32_t);
static _Atomic(fl_cvms_build_fn) fl_cvms_build;
// The CVMS inputs are source chunks, uint64_t chunk lengths and a chunk count.
// The 23F77 call site and hash routine establish this ABI; no shader text is logged.
static void fl_cvms_shader_id(void *chunks_arg, void *lengths_arg, void *count_arg, uint32_t flags, char out[65]) {
    strcpy(out, "unavailable");
    uintptr_t count = (uintptr_t)count_arg;
    if (!chunks_arg || !lengths_arg || count > 4096) return;
    const void *const *chunks = chunks_arg;
    const uint64_t *lengths = lengths_arg;
    uint64_t total = 0;
    for (uintptr_t i = 0; i < count; ++i) {
        if (!chunks[i] || lengths[i] > 64 * 1024 * 1024 || total + lengths[i] > 64 * 1024 * 1024) return;
        total += lengths[i];
    }
    CC_SHA256_CTX hash; unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Init(&hash); flags &= 0xefffffff;
    CC_SHA256_Update(&hash, &flags, sizeof flags);
    for (uintptr_t i = 0; i < count; ++i) CC_SHA256_Update(&hash, chunks[i], (CC_LONG)lengths[i]);
    CC_SHA256_Final(digest, &hash);
    for (unsigned i = 0; i < sizeof digest; ++i) snprintf(out + 2 * i, 3, "%02x", digest[i]);
}
static void fl_cvms_build_result(int rc, void *s, void *z, void *n, uint32_t flags, const char *entry) {
    int saved_errno = errno;
    char shader_id[65] = "unavailable";
    if (rc == 521) fl_cvms_shader_id(s, z, n, flags, shader_id);
    pthread_mutex_lock(&fl_shader_mutex); ++fl_gl_builds;
    if (rc) {
        ++fl_gl_failed;
        fl_eprintf("frostline-gl-shader-build-failed pid=%d failure=%llu shader_sha256=%s flags=0x%x rc=%d entry=%s reason=%s\n", getpid(), fl_gl_failed, shader_id, flags, rc, entry, rc == 521 ? "CVMS_ERROR_NO_MEMORY" : "CVMS_ERROR");
    }
    fl_gl_snapshot(); pthread_mutex_unlock(&fl_shader_mutex); errno = saved_errno;
}
static int fl_cvms_count_build(void *c, void *o, void *s, void *z, void *n, uint32_t flags) {
    int rc = atomic_load(&fl_cvms_build)(c, o, s, z, n, flags);
    fl_cvms_build_result(rc, s, z, n, flags, "build_from_source"); return rc;
}
typedef int (*fl_cvms_build_get_fn)(void *, void *, void *, void *, void *, uint32_t, void *, void *);
typedef int (*fl_cvms_content_fn)(void *, void *, void *, void *);
typedef int (*fl_cvms_function_fn)(void *, void *);
static _Atomic(fl_cvms_build_get_fn) fl_cvms_build_get;
static _Atomic(fl_cvms_content_fn) fl_cvms_content;
static _Atomic(fl_cvms_function_fn) fl_cvms_function;
static int fl_cvms_count_build_get(void *c, void *o, void *s, void *z, void *n, uint32_t flags, void *content, void *length) {
    int rc = atomic_load(&fl_cvms_build_get)(c, o, s, z, n, flags, content, length);
    fl_cvms_build_result(rc, s, z, n, flags, "build_and_get"); return rc;
}
static int fl_cvms_count_content(void *c, void *element, void *content, void *length) {
    int rc = atomic_load(&fl_cvms_content)(c, element, content, length); int saved_errno = errno;
    pthread_mutex_lock(&fl_shader_mutex); ++fl_gl_content_calls;
    if (rc) {
        ++fl_gl_content_failed;
        fl_eprintf("frostline-gl-shader-content-failed pid=%d element=%p rc=%d\n", getpid(), element, rc);
    }
    fl_gl_snapshot(); pthread_mutex_unlock(&fl_shader_mutex); errno = saved_errno; return rc;
}
static int fl_cvms_count_function(void *content, void *function) {
    int rc = atomic_load(&fl_cvms_function)(content, function); int saved_errno = errno;
    pthread_mutex_lock(&fl_shader_mutex); ++fl_gl_function_calls;
    if (rc) {
        ++fl_gl_function_failed;
        fl_eprintf("frostline-gl-shader-function-failed pid=%d content=%p rc=%d\n", getpid(), content, rc);
    }
    fl_gl_snapshot(); pthread_mutex_unlock(&fl_shader_mutex); errno = saved_errno; return rc;
}
static void *fl_cvms_dlsym(void *handle, const char *name) {
    void *result = dlsym(handle, name);
    if (!result) return result;
#define FL_CVMS_BIND(symbol, type, slot, replacement) \
    if (!strcmp(name, symbol)) { \
        type fn = (type)result, previous = atomic_load(&slot); \
        if (!previous) { atomic_compare_exchange_strong(&slot, &previous, fn); previous = atomic_load(&slot); } \
        if (previous == fn) { \
            pthread_mutex_lock(&fl_shader_mutex); fl_gl_active = true; fl_gl_snapshot(); pthread_mutex_unlock(&fl_shader_mutex); \
            return (void *)replacement; \
        } \
    }
    FL_CVMS_BIND("cvms_element_build_from_source", fl_cvms_build_fn, fl_cvms_build, fl_cvms_count_build)
    FL_CVMS_BIND("cvms_element_build_and_get", fl_cvms_build_get_fn, fl_cvms_build_get, fl_cvms_count_build_get)
    FL_CVMS_BIND("cvms_element_get_content", fl_cvms_content_fn, fl_cvms_content, fl_cvms_count_content)
    FL_CVMS_BIND("cvms_content_get_function_pointer", fl_cvms_function_fn, fl_cvms_function, fl_cvms_count_function)
#undef FL_CVMS_BIND
    return result;
}
static bool fl_cvms_image(const char *name) {
    const char *leaf = fl_image_leaf(name);
    return leaf && (!strcmp(leaf, "libCoreVMClient.dylib") || !strcmp(leaf, "libCVMSPluginSupport.dylib"));
}

static void fl_cvms_added(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (!fl_cvms_image(fl_image_install_name(mh))) return;
    const char *segments[] = {"__DATA", "__DATA_CONST", "__AUTH_CONST", "__AUTH", "__DATA_DIRTY"};
    for (unsigned i = 0; i < sizeof segments / sizeof segments[0]; ++i) {
        unsigned long length = 0;
        uint8_t *data = getsegmentdata((const struct mach_header_64 *)mh, segments[i], &length);
        for (unsigned long offset = 0; data && offset + sizeof(void *) <= length; offset += sizeof(void *)) {
            void **slot = (void **)(data + offset);
            if (*slot != (void *)dlsym) continue; // checked original pointer; no Apple bytes patched
            uintptr_t page = (uintptr_t)slot & ~(uintptr_t)(getpagesize() - 1);
            if (!mprotect((void *)page, getpagesize(), PROT_READ | PROT_WRITE))
                __atomic_store_n(slot, (void *)fl_cvms_dlsym, __ATOMIC_SEQ_CST);
        }
    }
}
static void fl_cvms_install(void) {
    const char *off = getenv("FROSTLINE_SHADER_COUNTERS");
    if (off && !strcmp(off, "0")) return;
    _dyld_register_func_for_add_image(fl_cvms_added);
}

static char nonce[65], expected_bundle[160];
static BOOL drive_launch, launch_hook_ready, capture_delegate_window;
static Class supplied_delegate_class;
static BOOL (*original_finish)(id,SEL,UIApplication *,NSDictionary *);
static _Atomic unsigned finish_calls, driven_finish_calls;
static BOOL invoking_launch;

static BOOL trace_finish(id self,SEL command,UIApplication *application,NSDictionary *options) {
    atomic_fetch_add(&finish_calls,1);
    if (invoking_launch) atomic_fetch_add(&driven_finish_calls,1);
    fl_eprintf("linux-ui-observer actual-app-finish-enter driven=%d main=%d\n",invoking_launch,NSThread.isMainThread);
    BOOL result=original_finish(self,command,application,options);
    fl_eprintf("linux-ui-observer actual-app-finish-return driven=%d result=%d\n",invoking_launch,result);
    return result;
}

static void prepare_launch_driver(void) {
    /* Only the receipt-bound product's delegate class may be instrumented.
     * The original IMP, arguments and return are preserved by the trace. */
    supplied_delegate_class=NSClassFromString(@"DemoAppDev.AppDelegate");
    const char *class_image=supplied_delegate_class?class_getImageName(supplied_delegate_class):NULL;
    SEL selector=@selector(application:didFinishLaunchingWithOptions:);
    Method method=supplied_delegate_class?class_getInstanceMethod(supplied_delegate_class,selector):NULL;
    Dl_info implementation={0};
    if (!class_image || !strstr(class_image,"/DemoAppDev.app/") || !method ||
        method_getNumberOfArguments(method)!=4 ||
        !dladdr((const void *)(uintptr_t)method_getImplementation(method),&implementation) ||
        !implementation.dli_fname || !strstr(implementation.dli_fname,"/DemoAppDev.app/")) {
        fl_eprintf("linux-ui-observer launch-driver-refused unbound-delegate-or-implementation\n");return;
    }
    char *returns=method_copyReturnType(method);
    BOOL signature=returns && (returns[0]=='B'||returns[0]=='c');free(returns);
    if (!signature) {fl_eprintf("linux-ui-observer launch-driver-refused return-type\n");return;}
    original_finish=(BOOL (*)(id,SEL,UIApplication *,NSDictionary *))method_getImplementation(method);
    if (!class_addMethod(supplied_delegate_class,selector,(IMP)trace_finish,method_getTypeEncoding(method)))
        class_replaceMethod(supplied_delegate_class,selector,(IMP)trace_finish,method_getTypeEncoding(method));
    launch_hook_ready=class_getMethodImplementation(supplied_delegate_class,selector)==(IMP)trace_finish;
    fl_eprintf("linux-ui-observer launch-driver-bound ready=%d class-image=%s implementation-image=%s\n",
        launch_hook_ready,class_image,implementation.dli_fname);
}

static void invoke_actual_launch(void) {
    @autoreleasepool {
        UIApplication *application=UIApplication.sharedApplication;
        id<UIApplicationDelegate> delegate=application.delegate;
        if (!launch_hook_ready || !NSThread.isMainThread || object_getClass(delegate)!=supplied_delegate_class ||
            atomic_load(&finish_calls) || application.windows.count || application.connectedScenes.count ||
            ![NSBundle.mainBundle.bundleIdentifier isEqualToString:@(expected_bundle)]) {
            fl_eprintf("linux-ui-observer launch-driver-refused existing-launch-or-state\n");return;
        }
        /* Explicit harness input, not a synthesized system launch notification.
         * The original app callback decides what to create and what succeeds. */
        invoking_launch=YES;
        fl_eprintf("linux-ui-observer explicit-launch-input main=1 application-state=%ld\n",(long)application.applicationState);
        @try {
            BOOL result=[delegate application:application didFinishLaunchingWithOptions:nil];
            fl_eprintf("linux-ui-observer explicit-launch-result returned=%d\n",result);
        } @catch (NSException *exception) {
            fl_eprintf("linux-ui-observer explicit-launch-exception name=%s\n",exception.name.UTF8String);
        }
        invoking_launch=NO;
    }
}

static BOOL write_new(const char *path, const void *data, size_t count) {
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0) return NO;
    size_t done = 0;
    while (done < count) {
        ssize_t n = write(fd, (const char *)data + done, count - done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { close(fd); return NO; }
        done += (size_t)n;
    }
    return close(fd) == 0;
}

static BOOL write_record(NSDictionary *record, NSUInteger sample, const char *phase) {
    NSData *json = [NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingPrettyPrinted error:NULL];
    char path[220];
    snprintf(path, sizeof(path), "/frames/ui-%s-%lu%s%s.json", nonce, (unsigned long)sample,
        phase ? "-" : "", phase ?: "");
    BOOL written = json && write_new(path, json.bytes, json.length);
    fl_eprintf("linux-ui-observer sample=%lu phase=%s status=%s record-written=%d\n", (unsigned long)sample,
        phase ?: "final", [record[@"status"] UTF8String], written);
    return written;
}

static id scalar(CGFloat value) {
    if (isfinite(value)) return @(value);
    /* JSON has no NaN/infinity numbers. Preserve the observed value's kind
     * and exact native bytes rather than substituting usable geometry. */
    unsigned char bytes[sizeof(value)]; char hex[sizeof(value) * 2 + 1];
    memcpy(bytes, &value, sizeof(value));
    for (size_t i = 0; i < sizeof(value); ++i) snprintf(hex + i * 2, 3, "%02x", bytes[i]);
    return @{ @"kind": @"non-finite-CGFloat", @"native_bytes": @(hex),
        @"classification": isnan(value) ? @"NaN" : (signbit(value) ? @"-Infinity" : @"+Infinity") };
}

static NSArray *rect(CGRect r) {
    return @[scalar(r.origin.x), scalar(r.origin.y), scalar(r.size.width), scalar(r.size.height)];
}

/* Optional bounded read-only CADisplay observation. No geometry or ivar
 * writes, no scene or window construction, no FBSDisplayMonitor: every field
 * is read through its existing getter with the runtime signature verified. */
static NSString *bounded_text(NSString *text) {
    return text.length > 256 ? [text substringToIndex:256] : (text ?: @"");
}

static NSDictionary *glyph_path_diagnostic(NSString *path) {
    NSMutableDictionary *result = [@{ @"purpose": @"bounded-read-only-guest-path-diagnostic",
        @"path": path } mutableCopy];
    const char *native = path.fileSystemRepresentation;
    if (!native || strnlen(native, 4096) >= 4096) {
        result[@"skipped"] = @"path is unavailable or exceeds the 4095-byte diagnostic bound";
        return result;
    }
    BOOL symlink = NO;
    for (int follow = 0; follow < 2; ++follow) {
        struct stat metadata = {0};
        int code = follow ? stat(native, &metadata) : lstat(native, &metadata);
        int error = code < 0 ? errno : 0;
        NSMutableDictionary *status = [@{ @"result": @(code), @"errno": @(error) } mutableCopy];
        if (code == 0) {
            status[@"mode"] = @(metadata.st_mode);
            status[@"size"] = @(metadata.st_size);
            status[@"device"] = @(metadata.st_dev);
            status[@"inode"] = @(metadata.st_ino);
            if (!follow) symlink = S_ISLNK(metadata.st_mode);
        }
        result[follow ? @"stat" : @"lstat"] = status;
    }
    if (symlink) {
        char target[4096];
        ssize_t count = readlink(native, target, sizeof(target));
        int error = count < 0 ? errno : 0;
        NSMutableDictionary *link = [@{ @"result": @(count), @"errno": @(error) } mutableCopy];
        if (count >= 0) {
            NSData *bytes = [NSData dataWithBytes:target length:(NSUInteger)count];
            link[@"raw_target_utf8"] = [[NSString alloc] initWithData:bytes encoding:NSUTF8StringEncoding] ?: (id)NSNull.null;
            link[@"raw_target_base64"] = [bytes base64EncodedStringWithOptions:0];
            link[@"possibly_truncated"] = @((size_t)count == sizeof(target));
        }
        result[@"readlink"] = link;
    }
    int fd = open(native, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    int error = fd < 0 ? errno : 0;
    NSMutableDictionary *opened = [@{ @"result": @(fd), @"errno": @(error) } mutableCopy];
    if (fd >= 0) {
        int code = close(fd);
        int closeError = code < 0 ? errno : 0;
        opened[@"close_result"] = @(code);
        opened[@"close_errno"] = @(closeError);
    }
    result[@"open"] = opened;
    NSString *infoPath = [path stringByAppendingPathComponent:@"Info.plist"];
    const char *infoNative = infoPath.fileSystemRepresentation;
    NSMutableDictionary *info = [@{ @"path": infoPath, @"read_limit": @64 } mutableCopy];
    if (infoNative && strnlen(infoNative, 4096) < 4096) {
        int infoFD = open(infoNative, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        int openError = infoFD < 0 ? errno : 0;
        info[@"open_result"] = @(infoFD);
        info[@"open_errno"] = @(openError);
        if (infoFD >= 0) {
            struct stat metadata = {0};
            int code = fstat(infoFD, &metadata);
            int statusError = code < 0 ? errno : 0;
            info[@"fstat_result"] = @(code);
            info[@"fstat_errno"] = @(statusError);
            if (code == 0 && S_ISREG(metadata.st_mode)) {
                unsigned char prefix[64];
                ssize_t count = read(infoFD, prefix, sizeof(prefix));
                int readError = count < 0 ? errno : 0;
                info[@"read_result"] = @(count);
                info[@"read_errno"] = @(readError);
                if (count >= 0) {
                    NSData *bytes = [NSData dataWithBytes:prefix length:(NSUInteger)count];
                    info[@"prefix_base64"] = [bytes base64EncodedStringWithOptions:0];
                }
            } else info[@"read_skipped"] = @"Info.plist descriptor is not a verified regular file";
            code = close(infoFD);
            int closeError = code < 0 ? errno : 0;
            info[@"close_result"] = @(code);
            info[@"close_errno"] = @(closeError);
        }
    } else info[@"skipped"] = @"Info.plist path exceeds the diagnostic bound";
    result[@"info_plist"] = info;
    /* The native namespace diagnostic established bundle-init failure.
     * Keep this observation filesystem-only so it cannot prime glyph caches. */
    return result;
}

static id object_field(id object, NSString *key, NSString **error) {
    /* Raw object read, only when the getter exists and returns an object. */
    SEL sel = NSSelectorFromString(key);
    @try {
        if (!object) return nil;
        Method method = class_getInstanceMethod(object_getClass(object), sel);
        if (!method) return nil;
        char *type = method_copyReturnType(method);
        BOOL objectReturn = type && type[0] == '@';
        free(type);
        if (!objectReturn) { if (error) *error = @"non-object-return"; return nil; }
        return ((id (*)(id, SEL))objc_msgSend)(object, sel);
    } @catch (NSException *exception) {
        if (error) *error = [NSString stringWithFormat:@"%@ %@", exception.name ?: @"", bounded_text(exception.reason)];
        return nil;
    }
}

static id field_value(id object, NSString *key) {
    SEL sel = NSSelectorFromString(key);
    @try {
        Method method = object ? class_getInstanceMethod(object_getClass(object), sel) : NULL;
        if (!method) return NSNull.null;
        char *type = method_copyReturnType(method);
        char code = type ? type[0] : 0;
        NSString *encoding = type ? [NSString stringWithUTF8String:type] : nil;
        BOOL sizeStruct = type && !strcmp(type, "{CGSize=dd}");
        BOOL rectStruct = type && !strcmp(type, "{CGRect={CGPoint=dd}{CGSize=dd}}");
        free(type);
        if (code == '@') { /* objects are only described, never serialized */
            id raw = ((id (*)(id, SEL))objc_msgSend)(object, sel);
            if (!raw) return NSNull.null;
            if ([raw isKindOfClass:NSNumber.class]) {
                const char *numberType = [(NSNumber *)raw objCType];
                return numberType && (numberType[0] == 'd' || numberType[0] == 'f') ? scalar([raw doubleValue]) : raw;
            }
            if ([raw isKindOfClass:NSValue.class]) return @{ @"class": NSStringFromClass(object_getClass(raw)),
                @"objCType": [NSString stringWithUTF8String:((NSValue *)raw).objCType] ?: @"", @"description": bounded_text([raw description]) };
            if ([raw isKindOfClass:NSString.class]) return bounded_text(raw);
            return @{ @"class": NSStringFromClass(object_getClass(raw)), @"description": bounded_text([raw description]) };
        }
        if (sizeStruct) { /* decoded only under the exactly known encoding */
            CGSize size = ((CGSize (*)(id, SEL))objc_msgSend)(object, sel);
            return @{ @"width": scalar(size.width), @"height": scalar(size.height) };
        }
        if (rectStruct) return rect(((CGRect (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'd') return scalar(((double (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'f') return scalar((double)((float (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'B') return @(((BOOL (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'c') return @(((signed char (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'l') return @(((long (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'L') return @(((unsigned long (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'C') return @(((unsigned char (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'i') return @(((int (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'I') return @(((unsigned (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'q') return @(((long long (*)(id, SEL))objc_msgSend)(object, sel));
        if (code == 'Q') return @(((unsigned long long (*)(id, SEL))objc_msgSend)(object, sel));
        return @{ @"unsupported_return_type": encoding ?: @"unknown" };
    } @catch (NSException *exception) {
        return @{ @"error": exception.name ?: @"", @"reason": bounded_text(exception.reason) };
    }
}

static NSDictionary *mode_value(id mode) {
    if (!mode) return @{ @"present": @NO };
    NSMutableDictionary *info = [@{ @"present": @YES, @"class": NSStringFromClass(object_getClass(mode)) ?: @"" } mutableCopy];
    for (NSString *key in @[@"size", @"width", @"height", @"preferredScale", @"refreshRate", @"colorGamut", @"hdrMode"])
        info[key] = field_value(mode, key);
    return info;
}

static NSDictionary *display_value(id display) {
    NSMutableDictionary *info = [@{ @"class": NSStringFromClass(object_getClass(display)) ?: @"" } mutableCopy];
    for (NSString *key in @[@"name", @"displayId", @"tag", @"isMainDisplay", @"isExternal", @"bounds", @"frame"])
        info[key] = field_value(display, key);
    for (NSString *key in @[@"currentMode", @"preferredMode"]) {
        NSString *error = nil;
        id mode = object_field(display, key, &error);
        info[key] = error ? @{ @"error": error } : mode_value(mode);
    }
    NSString *error = nil;
    NSArray *modes = object_field(display, @"availableModes", &error);
    if (error) info[@"availableModes"] = @{ @"error": error };
    else if (![modes isKindOfClass:NSArray.class]) info[@"availableModes"] = NSNull.null;
    else {
        NSMutableArray *list = [NSMutableArray array];
        for (NSUInteger i = 0; i < modes.count && i < 6; ++i) [list addObject:mode_value(modes[i])];
        info[@"availableModes"] = list;
        if (modes.count > 6) info[@"availableModes_truncated"] = @YES;
    }
    return info;
}

static NSDictionary *view_info(UIView *view, NSUInteger depth, NSUInteger *budget) {
    if (!*budget || depth > 32) return @{ @"truncated": @YES };
    --*budget;
    NSMutableDictionary *info = [@{
        @"class": NSStringFromClass(view.class), @"frame": rect(view.frame),
        @"bounds": rect(view.bounds), @"hidden": @(view.hidden), @"alpha": scalar(view.alpha)
    } mutableCopy];
    if ([view isKindOfClass:UILabel.class]) info[@"label"] = [(UILabel *)view text] ?: @"";
    if ([view isKindOfClass:UIButton.class]) info[@"button_title"] = [(UIButton *)view currentTitle] ?: @"";
    NSMutableArray *children = [NSMutableArray array];
    for (UIView *child in view.subviews) {
        if (!*budget) { info[@"children_truncated"] = @YES; break; }
        [children addObject:view_info(child, depth + 1, budget)];
    }
    info[@"children"] = children;
    return info;
}

static NSArray *transform_components(CATransform3D value) {
    /* Declared component order: m11, m12, ..., m44. Do not normalize. */
    return @[ scalar(value.m11), scalar(value.m12), scalar(value.m13), scalar(value.m14),
        scalar(value.m21), scalar(value.m22), scalar(value.m23), scalar(value.m24),
        scalar(value.m31), scalar(value.m32), scalar(value.m33), scalar(value.m34),
        scalar(value.m41), scalar(value.m42), scalar(value.m43), scalar(value.m44) ];
}

static NSDictionary *layer_contents_info(id contents, Class actual_class, const char *class_image,
        NSDictionary *layer, NSUInteger sample, unsigned *image_slots) {
    NSMutableDictionary *info = [@{ @"purpose": @"read-only-CF-contents-diagnostic" } mutableCopy];
    CFDataRef data = NULL;
    @try {
        NSString *name = layer[@"class"], *delegate = layer[@"delegate_class"];
        NSUInteger depth = [layer[@"depth"] unsignedIntegerValue];
        NSArray *frame = layer[@"frame"];
        NSInteger slot = [name hasSuffix:@"CGDrawingLayer"] ? (depth == 16 ? 0 : depth == 19 ? 1 : -1) : -1;
        if ([delegate isEqualToString:@"UITabBarSwappableImageView"] &&
            [frame[2] isKindOfClass:NSNumber.class] && [frame[2] doubleValue] == 29 &&
            ![layer[@"hidden"] boolValue] && [layer[@"opacity"] isKindOfClass:NSNumber.class] &&
            [layer[@"opacity"] doubleValue] > 0) slot = 2;
        if (slot >= 0) {
            if (*image_slots & (1U << slot)) slot = -1;
            else {
                *image_slots |= 1U << slot;
                info[@"selection"] = @{ @"slot": @(slot), @"role": @[@"first-header-depth16",
                    @"first-body-depth19", @"first-visible-control-width29"][(NSUInteger)slot],
                    @"class": name, @"delegate_class": delegate, @"depth": @(depth), @"frame": frame };
            }
        }
        Class cf_class = objc_getClass("__NSCFType");
        Dl_info cf_image = {0};
        if (!cf_class || actual_class != cf_class) {
            info[@"status"] = @"skipped-non-exact-NSCFType"; return info;
        }
        if (!class_image || ![@(class_image) hasSuffix:@"/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"] ||
            !dladdr((const void *)(uintptr_t)CFGetTypeID, &cf_image) || !cf_image.dli_fname ||
            strcmp(class_image, cf_image.dli_fname)) {
            info[@"status"] = @"skipped-unbound-CoreFoundation-class-image"; return info;
        }
        info[@"CFGetTypeID_image"] = @(cf_image.dli_fname);
        CFTypeID type = CFGetTypeID((__bridge CFTypeRef)contents), image_type = CGImageGetTypeID();
        info[@"actual_CF_type_id"] = @(type); info[@"CGImage_type_id"] = @(image_type);
        CFStringRef type_name = CFCopyTypeIDDescription(type);
        if (type_name) {
            NSString *name = (__bridge NSString *)type_name;
            info[@"actual_CF_type_name"] = [name substringToIndex:MIN(name.length, (NSUInteger)128)];
            CFRelease(type_name);
        }
        if ([info[@"actual_CF_type_name"] isEqualToString:@"CABackingStore"]) {
            /* Its receipt-pinned CF callback reports actual native storage;
             * these dimensions are not CGImage dimensions or rendered pixels. */
            CFStringRef description = CFCopyDescription((__bridge CFTypeRef)contents);
            if (description) {
                NSString *text = (__bridge NSString *)description;
                info[@"backing_store_native_storage_description"] =
                    [text substringToIndex:MIN(text.length, (NSUInteger)512)];
                CFRelease(description);
            }
        }
        if (type != image_type) { info[@"status"] = @"not-CGImage"; return info; }
        CGImageRef image = (__bridge CGImageRef)contents;
        size_t width = CGImageGetWidth(image), height = CGImageGetHeight(image), stride = CGImageGetBytesPerRow(image);
        CGColorSpaceRef space = CGImageGetColorSpace(image);
        info[@"CGImage"] = @{ @"width": @(width), @"height": @(height),
            @"bits_per_component": @(CGImageGetBitsPerComponent(image)), @"bits_per_pixel": @(CGImageGetBitsPerPixel(image)),
            @"bytes_per_row": @(stride), @"bitmap_info": @(CGImageGetBitmapInfo(image)),
            @"alpha_info": @(CGImageGetAlphaInfo(image)),
            @"color_space_model": space ? @(CGColorSpaceGetModel(space)) : (id)NSNull.null };
        if (slot < 0) { info[@"status"] = @"CGImage-metadata-only-not-selected"; return info; }
        if (!width || !height || width > 512 || height > 512 || stride > 1048576 / height) {
            info[@"status"] = @"skipped-image-dimensions-or-row-storage-bound"; return info;
        }
        CGDataProviderRef provider = CGImageGetDataProvider(image);
        if (!provider) { info[@"status"] = @"skipped-no-data-provider"; return info; }
        info[@"provider_copy_may_decode_or_populate_caches"] = @YES;
        data = CGDataProviderCopyData(provider);
        if (!data) { info[@"status"] = @"provider-copy-returned-null"; return info; }
        CFIndex count = CFDataGetLength(data);
        info[@"provider_CFData_bytes"] = @(count);
        if (count < 0 || count > 1048576) { info[@"status"] = @"skipped-provider-data-size-bound"; return info; }
        const UInt8 *bytes = CFDataGetBytePtr(data);
        if (count && !bytes) { info[@"status"] = @"provider-data-bytes-unavailable"; return info; }
        char path[220];
        snprintf(path, sizeof(path), "/frames/ui-%s-%lu-layer-%ld.bin", nonce, (unsigned long)sample, (long)slot);
        BOOL written = write_new(path, bytes, (size_t)count);
        info[@"provider_data"] = @{ @"path": @(path), @"bytes": @(count), @"written": @(written),
            @"format": @"uninterpreted-CGDataProvider-CFData-bytes" };
        info[@"status"] = written ? @"provider-bytes-written" : @"provider-bytes-write-failed";
    } @catch (NSException *exception) {
        NSString *name = exception.name ?: @"", *reason = exception.reason ?: @"";
        info[@"read_error"] = @{ @"name": [name substringToIndex:MIN(name.length, (NSUInteger)128)],
            @"reason": [reason substringToIndex:MIN(reason.length, (NSUInteger)512)] };
    } @finally { if (data) CFRelease(data); }
    return info;
}

static NSDictionary *layer_info(CALayer *layer, NSUInteger depth, NSUInteger *budget,
        NSUInteger sample, unsigned *image_slots) {
    if (!layer) return @{ @"present": @NO };
    if (!*budget) return @{ @"budget_truncated": @YES };
    --*budget;
    NSMutableDictionary *info = [@{ @"present": @YES, @"depth": @(depth),
        @"class": NSStringFromClass(object_getClass(layer)) ?: @"" } mutableCopy];
    @try {
        id delegate = layer.delegate;
        /* ARC retains this one getter result throughout class inspection. */
        id __strong contents = layer.contents;
        Class contents_class = contents ? object_getClass(contents) : Nil;
        const char *contents_image = contents_class ? class_getImageName(contents_class) : NULL;
        CALayer *mask = layer.mask;
        NSArray<CALayer *> *sublayers = layer.sublayers ?: @[];
        [info addEntriesFromDictionary:@{
            @"frame": rect(layer.frame), @"bounds": rect(layer.bounds),
            @"hidden": @(layer.hidden), @"opacity": scalar((CGFloat)layer.opacity),
            @"needs_display": @([layer needsDisplay]), @"contents_present": @(contents != nil),
            @"contents_class": contents_class ? (NSStringFromClass(contents_class) ?: @"") : (id)NSNull.null,
            @"contents_class_image": contents_image ? @(contents_image) : (id)NSNull.null,
            @"mask_present": @(mask != nil),
            @"mask_class": mask ? (NSStringFromClass(object_getClass(mask)) ?: @"") : (id)NSNull.null,
            @"masks_to_bounds": @(layer.masksToBounds),
            @"transform": transform_components(layer.transform),
            @"sublayer_transform": transform_components(layer.sublayerTransform),
            @"contents_rect": rect(layer.contentsRect), @"contents_center": rect(layer.contentsCenter),
            @"contents_scale": scalar(layer.contentsScale),
            @"delegate_class": delegate ? (NSStringFromClass(object_getClass(delegate)) ?: @"") : @"",
            @"sublayer_count": @(sublayers.count)
        }];
        if (contents) info[@"contents_CF_diagnostic"] = layer_contents_info(contents, contents_class,
            contents_image, info, sample, image_slots);
        NSMutableArray *children = [NSMutableArray array];
        if (depth == 32 && sublayers.count) {
            info[@"depth_truncated"] = @YES;
        } else {
            for (CALayer *child in sublayers) {
                if (!*budget) { info[@"budget_truncated"] = @YES; break; }
                [children addObject:layer_info(child, depth + 1, budget, sample, image_slots)];
            }
        }
        info[@"sublayers"] = children;
    } @catch (NSException *exception) {
        NSString *name = exception.name ?: @"", *reason = exception.reason ?: @"";
        info[@"read_error"] = @{ @"name": [name substringToIndex:MIN(name.length, (NSUInteger)128)],
            @"reason": [reason substringToIndex:MIN(reason.length, (NSUInteger)512)] };
    }
    return info;
}

static NSDictionary *window_layer_snapshot(UIWindow *window, NSUInteger *budget,
        NSUInteger sample, unsigned *image_slots) {
    NSUInteger before = *budget;
    NSDictionary *tree = *budget ? layer_info(window.layer, 0, budget, sample, image_slots) : @{ @"budget_truncated": @YES };
    return @{ @"purpose": @"read-only-layer-tree", @"observation_point": @"before-original-layer-capture",
        @"shared_node_limit": @96, @"depth_limit": @32, @"nodes_observed": @(before - *budget),
        @"shared_budget_remaining": @(*budget), @"budget_scope": @"all-window-layer-trees-in-this-observation",
        @"provider_copy_role_limit": @3, @"provider_roles_seen_mask": @(*image_slots),
        @"provider_reads_before_original_capture": @YES, @"provider_reads_may_decode_or_populate_caches": @YES,
        @"snapshot_atomic": @NO, @"offscreen_only": @YES,
        @"ui_passed": @NO, @"actual_input": @NO, @"parity_claim": @NO, @"root": tree };
}

static NSDictionary *capture_pixels(UIWindow *window, NSUInteger sample, NSUInteger index) {
    CGSize size = window.bounds.size;
    if (!isfinite(size.width) || !isfinite(size.height) || size.width < 1 || size.height < 1 ||
        size.width > 4096 || size.height > 4096) return @{ @"status": @"unrenderable-size" };
    size_t width = (size_t)ceil(size.width), height = (size_t)ceil(size.height), stride = width * 4;
    void *pixels = calloc(height, stride);
    CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
    CGContextRef context = pixels && space ? CGBitmapContextCreate(pixels, width, height, 8, stride, space,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big) : NULL;
    if (!context) {
        if (space) CGColorSpaceRelease(space);
        free(pixels);
        return @{ @"status": @"bitmap-allocation-failed" };
    }
    CGContextTranslateCTM(context, 0, height);
    CGContextScaleCTM(context, 1, -1);
    fl_eprintf("linux-ui-observer render-enter sample=%lu window=%lu\n", (unsigned long)sample, (unsigned long)index);
    [window.layer renderInContext:context];
    CGContextFlush(context);
    char path[200];
    snprintf(path, sizeof(path), "/frames/ui-%s-%lu-%lu.rgba", nonce, (unsigned long)sample, (unsigned long)index);
    BOOL written = write_new(path, pixels, height * stride);
    CGContextRelease(context);
    CGColorSpaceRelease(space);
    free(pixels);
    return @{ @"status": written ? @"captured" : @"write-failed", @"path": @(path),
        @"width": @(width), @"height": @(height), @"stride": @(stride),
        @"format": @"RGBA8-premultiplied", @"bytes": @(height * stride) };
}

static NSDictionary *capture_hierarchy_pixels(UIWindow *window, NSUInteger sample, NSUInteger index) {
    NSMutableDictionary *info = [@{
        @"status": @"not-started", @"api": @"drawViewHierarchyInRect:afterScreenUpdates:",
        @"after_screen_updates": @NO, @"offscreen_only": @YES,
        @"ui_passed": @NO, @"actual_input": @NO, @"parity_claim": @NO,
        @"completeness_reported": @NO, @"raw_write_succeeded": @NO
    } mutableCopy];
    void *pixels = NULL;
    CGColorSpaceRef space = NULL;
    CGContextRef context = NULL;
    @try {
        CGRect bounds = window.bounds;
        CGSize size = bounds.size;
        if (!isfinite(size.width) || !isfinite(size.height) || size.width < 1 || size.height < 1 ||
            size.width > 4096 || size.height > 4096) {
            info[@"status"] = @"unrenderable-size";
            return info;
        }
        size_t width = (size_t)ceil(size.width), height = (size_t)ceil(size.height), stride = width * 4;
        pixels = calloc(height, stride);
        space = CGColorSpaceCreateDeviceRGB();
        context = pixels && space ? CGBitmapContextCreate(pixels, width, height, 8, stride, space,
            kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big) : NULL;
        if (!context) {
            info[@"status"] = @"bitmap-allocation-failed";
            return info;
        }
        CGContextTranslateCTM(context, 0, height);
        CGContextScaleCTM(context, 1, -1);
        char path[220];
        snprintf(path, sizeof(path), "/frames/ui-%s-%lu-%lu-hierarchy.rgba", nonce,
            (unsigned long)sample, (unsigned long)index);
        [info addEntriesFromDictionary:@{ @"path": @(path), @"width": @(width), @"height": @(height),
            @"stride": @(stride), @"format": @"RGBA8-premultiplied", @"bytes": @(height * stride),
            @"bytes_semantics": @"expected-complete-buffer-size" }];
        fl_eprintf("linux-ui-observer hierarchy-render-enter sample=%lu window=%lu\n",
            (unsigned long)sample, (unsigned long)index);
        BOOL pushed = NO, complete = NO;
        @try {
            UIGraphicsPushContext(context);
            pushed = YES;
            complete = [window drawViewHierarchyInRect:bounds afterScreenUpdates:NO];
            info[@"complete"] = @(complete);
            info[@"completeness_reported"] = @YES;
        } @finally {
            if (pushed) UIGraphicsPopContext();
        }
        CGContextFlush(context);
        BOOL written = write_new(path, pixels, height * stride);
        info[@"raw_write_succeeded"] = @(written);
        info[@"status"] = written ? (complete ? @"captured" : @"captured-incomplete") : @"write-failed";
    } @catch (NSException *exception) {
        NSString *name = exception.name ?: @"", *reason = exception.reason ?: @"";
        info[@"status"] = @"exception";
        info[@"exception_name"] = [name substringToIndex:MIN(name.length, (NSUInteger)128)];
        info[@"exception_reason"] = [reason substringToIndex:MIN(reason.length, (NSUInteger)512)];
    } @finally {
        if (context) CGContextRelease(context);
        if (space) CGColorSpaceRelease(space);
        free(pixels);
    }
    return info;
}

static void capture_hierarchy_after_barrier(NSMutableDictionary *record, NSMutableDictionary *info,
        UIWindow *window, NSUInteger sample, NSUInteger index) {
    info[@"hierarchy_pixels"] = @{ @"status": @"not-started", @"offscreen_only": @YES,
        @"ui_passed": @NO, @"actual_input": @NO, @"parity_claim": @NO };
    char phase[64];
    snprintf(phase, sizeof(phase), "before-hierarchy-%lu", (unsigned long)index);
    if (write_record(record, sample, phase))
        info[@"hierarchy_pixels"] = capture_hierarchy_pixels(window, sample, index);
    else info[@"hierarchy_pixels"] = @{ @"status": @"metadata-write-failed-hierarchy-skipped",
        @"offscreen_only": @YES, @"ui_passed": @NO, @"actual_input": @NO, @"parity_claim": @NO };
}

static void observe(NSUInteger sample) {
    @autoreleasepool {
        @try {
            NSString *bundle = NSBundle.mainBundle.bundleIdentifier;
            NSMutableDictionary *record = [@{
                @"kind": @"instrumented-existing-app-window-observation", @"nonce": @(nonce),
                @"sample": @(sample), @"pid": @(getpid()), @"main_thread": @(NSThread.isMainThread),
                @"bundle_id": bundle ?: @"", @"ui_passed": @NO, @"actual_input": @NO,
                @"launch_mode": drive_launch ? @"explicit-app-delegate-callback-harness" : @"unassisted",
                @"system_launch_qualified": @NO,
                @"finish_callback_calls": @(atomic_load(&finish_calls)),
                @"driven_finish_callback_calls": @(atomic_load(&driven_finish_calls))
            } mutableCopy];
            if (!NSThread.isMainThread || ![bundle isEqualToString:@(expected_bundle)]) {
                record[@"status"] = @"identity-refused";
            } else {
                UIApplication *application = UIApplication.sharedApplication;
                record[@"application_present"] = @(application != nil);
                id<UIApplicationDelegate> delegate = application.delegate;
                record[@"application_state"] = @(application.applicationState);
                NSMutableDictionary *screenEnvironment = [NSMutableDictionary dictionary];
                const char *screenKeys[] = {"SIMULATOR_MAINSCREEN_WIDTH", "SIMULATOR_MAINSCREEN_HEIGHT",
                    "SIMULATOR_MAINSCREEN_SCALE", "SIMULATOR_MAINSCREEN_PITCH"};
                for (size_t i = 0; i < sizeof(screenKeys) / sizeof(screenKeys[0]); ++i) {
                    const char *value = getenv(screenKeys[i]);
                    screenEnvironment[@(screenKeys[i])] = value ? (id)@(value) : NSNull.null;
                }
                record[@"simulator_screen_environment"] = screenEnvironment;
                @try {
                    /* Read the genuine service getters. The pinned arm64
                     * implementations return their CGSize in d0/d1. */
                    NSMutableDictionary *services = [NSMutableDictionary dictionary];
                    const char *sizeNames[] = {"GSMainScreenPointSize", "GSMainScreenPixelSize"};
                    for (size_t i = 0; i < 2; ++i) {
                        CGSize (*getter)(void) = dlsym(RTLD_DEFAULT, sizeNames[i]);
                        if (!getter) continue;
                        Dl_info image = {0}; dladdr((const void *)getter, &image);
                        CGSize size = getter();
                        services[@(sizeNames[i])] = @{ @"width": scalar(size.width), @"height": scalar(size.height),
                            @"image": image.dli_fname ? @(image.dli_fname) : @"" };
                    }
                    CFTypeRef (*copyAnswer)(CFStringRef, void *) = dlsym(RTLD_DEFAULT, "MGCopyAnswer");
                    if (copyAnswer) {
                        Dl_info image = {0}; dladdr((const void *)copyAnswer, &image);
                        id answer = CFBridgingRelease(copyAnswer(CFSTR("screen-dimensions"), NULL));
                        NSMutableDictionary *dimensions = [NSMutableDictionary dictionary];
                        if ([answer isKindOfClass:NSDictionary.class]) {
                            for (NSString *key in @[@"main-screen-width", @"main-screen-height",
                                    @"main-screen-scale", @"main-screen-orientation"]) {
                                id value = answer[key];
                                dimensions[key] = [value isKindOfClass:NSNumber.class] ? scalar([value doubleValue]) : NSNull.null;
                            }
                        }
                        services[@"mobile_gestalt_screen_dimensions"] = @{ @"present": @(answer != nil),
                            @"class": answer ? NSStringFromClass([answer class]) : @"", @"values": dimensions,
                            @"image": image.dli_fname ? @(image.dli_fname) : @"" };
                    }
                    record[@"screen_services"] = services;
                } @catch (NSException *exception) {
                    record[@"screen_services_error"] = @{ @"name": exception.name ?: @"", @"reason": exception.reason ?: @"" };
                }
                /* Optional diagnostics must retain their own failure without
                 * discarding the independent, existing-window observation. */
                @try {
                    NSArray *arguments = NSProcessInfo.processInfo.arguments;
                    record[@"launch_arguments"] = [arguments subarrayWithRange:NSMakeRange(0, MIN(arguments.count, 64))];
                } @catch (NSException *exception) {
                    record[@"launch_arguments_error"] = @{
                        @"name": exception.name ?: @"", @"reason": exception.reason ?: @""
                    };
                }
                @try {
                    UIScreen *screen = UIScreen.mainScreen;
                    record[@"main_screen_present"] = @(screen != nil);
                    record[@"screen_count"] = @(UIScreen.screens.count);
                    if (screen) record[@"main_screen"] = @{
                        @"class": NSStringFromClass(screen.class) ?: @"", @"bounds": rect(screen.bounds),
                        @"native_bounds": rect(screen.nativeBounds), @"scale": scalar(screen.scale),
                        @"native_scale": scalar(screen.nativeScale)
                    };
                } @catch (NSException *exception) {
                    record[@"screen_diagnostic_error"] = @{
                        @"name": exception.name ?: @"", @"reason": exception.reason ?: @""
                    };
                }
                @try {
                    /* Own read-only metadata diagnostic: never feeds ui_passed/
                     * actual_input and never discards the window record. */
                    NSMutableDictionary *cadisplay = [@{ @"purpose": @"read-only-diagnostic",
                        @"fbs_display_monitor_created": @NO } mutableCopy];
                    Class displayClass = objc_getClass("CADisplay");
                    cadisplay[@"class_present"] = @(displayClass != nil);
                    if (displayClass) {
                        cadisplay[@"class_image"] = @(class_getImageName(displayClass) ?: "");
                        Method displays = class_getClassMethod(displayClass, @selector(displays));
                        char *returns = displays ? method_copyReturnType(displays) : NULL;
                        BOOL objectReturns = returns && returns[0] == '@'; free(returns);
                        cadisplay[@"displays_signature_verified"] = @(objectReturns);
                        if (displays && objectReturns) {
                            Dl_info image = {0}; dladdr((const void *)(uintptr_t)method_getImplementation(displays), &image);
                            cadisplay[@"displays_image"] = image.dli_fname ? @(image.dli_fname) : @"";
                            NSArray *list = ((NSArray *(*)(id, SEL))objc_msgSend)((id)displayClass, @selector(displays));
                            cadisplay[@"displays_present"] = @(list != nil);
                            if ([list isKindOfClass:NSArray.class]) {
                                cadisplay[@"displays_count"] = @(list.count);
                                NSMutableArray *entries = [NSMutableArray array];
                                for (NSUInteger i = 0; i < list.count && i < 3; ++i) [entries addObject:display_value(list[i])];
                                cadisplay[@"displays_observed"] = entries;
                                if (list.count > 3) cadisplay[@"displays_truncated"] = @YES;
                            } else if (list) cadisplay[@"displays_class"] = NSStringFromClass(object_getClass(list)) ?: @"";
                        }
                    }
                    UIScreen *mainScreen = UIScreen.mainScreen;
                    UIScreenMode *currentMode = mainScreen.currentMode;
                    if (currentMode) cadisplay[@"main_screen_current_mode"] = @{ /* public read-only API */
                        @"class": NSStringFromClass(currentMode.class) ?: @"", @"size_width": scalar(currentMode.size.width),
                        @"size_height": scalar(currentMode.size.height) };
                    if ([mainScreen respondsToSelector:@selector(displayConfiguration)]) { /* private getter, if present */
                        NSString *error = nil;
                        id configuration = object_field(mainScreen, @"displayConfiguration", &error);
                        cadisplay[@"main_screen_display_configuration"] = error ? @{ @"error": error } :
                            (configuration ? @{ @"class": NSStringFromClass(object_getClass(configuration)) ?: @"", @"description": bounded_text([configuration description]) } : NSNull.null);
                    }
                    record[@"cadisplay_diagnostic"] = cadisplay;
                } @catch (NSException *exception) {
                    record[@"cadisplay_diagnostic_error"] = @{ @"name": exception.name ?: @"",
                        @"reason": bounded_text(exception.reason) };
                }
                @try {
                    /* Observe the real resource lookup before rendering. Never
                     * calls +public, changes bundle paths, or grants UI credit. */
                    Class glyphClass = objc_getClass("SFSCoreGlyphsBundle");
                    NSMutableDictionary *glyph = [@{ @"purpose": @"read-only-resource-diagnostic",
                        @"class_present": @(glyphClass != nil) } mutableCopy];
                    if (glyphClass) {
                        NSBundle *bundle = [NSBundle bundleForClass:glyphClass];
                        NSString *path = [bundle pathForResource:@"CoreGlyphs" ofType:@"bundle"];
                        glyph[@"class_image"] = @(class_getImageName(glyphClass) ?: "");
                        glyph[@"framework_bundle_path"] = bundle.bundlePath ?: (id)NSNull.null;
                        glyph[@"public_resource_path"] = path ?: (id)NSNull.null;
                        if (path) {
                            glyph[@"public_resource_guest_path_probe"] = glyph_path_diagnostic(path);
                            const char *rootValue = getenv("SIMULATOR_ROOT");
                            const char *dyldValue = getenv("DYLD_ROOT_PATH");
                            NSString *root = rootValue && strnlen(rootValue, 4096) < 4096 ?
                                [NSString stringWithUTF8String:rootValue] : nil;
                            NSString *guestRoot = @"/runtime-resources";
                            BOOL safeRoot = root && dyldValue && !strcmp(rootValue, dyldValue) &&
                                [root hasPrefix:@"/Volumes/SystemRoot/"] && [root hasSuffix:guestRoot] &&
                                ![root.pathComponents containsObject:@".."] && ![root.pathComponents containsObject:@"."];
                            BOOL safePath = [path hasPrefix:[guestRoot stringByAppendingString:@"/"]] &&
                                ![path.pathComponents containsObject:@".."] && ![path.pathComponents containsObject:@"."];
                            if (safeRoot && safePath) {
                                NSString *alternate = [root stringByAppendingString:[path substringFromIndex:guestRoot.length]];
                                glyph[@"host_escape_derivation"] = @{
                                    @"source": @"matching SIMULATOR_ROOT and DYLD_ROOT_PATH plus observed guest path suffix",
                                    @"environment_root": root };
                                glyph[@"public_resource_host_escape_probe"] = glyph_path_diagnostic(alternate);
                            } else glyph[@"public_resource_host_escape_skipped"] =
                                @"no matching explicit SystemRoot resource-view environment root and guest path";
                        }
                    }
                    record[@"coreglyphs_resource_diagnostic"] = glyph;
                } @catch (NSException *exception) {
                    record[@"coreglyphs_resource_diagnostic_error"] = @{ @"name": exception.name ?: @"",
                        @"reason": bounded_text(exception.reason) };
                }
                record[@"delegate_class"] = delegate ? NSStringFromClass([(id)delegate class]) : @"";
                record[@"delegate_handles_finish_launch"] = @([delegate respondsToSelector:@selector(application:didFinishLaunchingWithOptions:)]);
                UIWindow *delegateWindow = nil;
                if ([delegate respondsToSelector:@selector(window)]) {
                    delegateWindow = delegate.window;
                    record[@"delegate_window_present"] = @(delegateWindow != nil);
                    if (delegateWindow) record[@"delegate_window_class"] = NSStringFromClass(delegateWindow.class);
                }
                NSMutableArray *scenes = [NSMutableArray array];
                for (UIScene *scene in application.connectedScenes) {
                    if (scenes.count == 16) { record[@"scenes_truncated"] = @YES; break; }
                    [scenes addObject:@{ @"class": NSStringFromClass(scene.class),
                        @"activation_state": @(scene.activationState),
                        @"session_role": scene.session.role ?: @"",
                        @"configuration": scene.session.configuration.name ?: @"" }];
                }
                record[@"connected_scenes"] = scenes;
                record[@"open_session_count"] = @(application.openSessions.count);
                NSArray *registeredWindows = application.windows ?: @[];
                NSMutableArray *windows = [NSMutableArray array];
                NSUInteger layer_budget = 96;
                unsigned image_slots = 0;
                NSUInteger index = 0;
                for (UIWindow *window in registeredWindows) {
                    if (index == 3) { record[@"windows_truncated"] = @YES; break; }
                    NSUInteger budget = 4096;
                    NSMutableDictionary *info = [view_info(window, 0, &budget) mutableCopy];
                    info[@"root_controller"] = window.rootViewController ? NSStringFromClass(window.rootViewController.class) : @"";
                    info[@"key_window"] = @(window.isKeyWindow);
                    if (!window.hidden && window.alpha > 0) {
                        info[@"layer_tree"] = window_layer_snapshot(window, &layer_budget, sample, &image_slots);
                        info[@"pixels"] = capture_pixels(window, sample, index);
                    }
                    [windows addObject:info];
                    if ([info[@"pixels"][@"status"] isEqualToString:@"captured"]) {
                        record[@"windows"] = windows;
                        record[@"status"] = @"existing-windows-observed";
                        capture_hierarchy_after_barrier(record, info, window, sample, index);
                    }
                    ++index;
                }
                record[@"windows"] = windows;
                record[@"status"] = windows.count ? @"existing-windows-observed" : @"no-existing-windows";
                record[@"capture_delegate_window_requested"] = @(capture_delegate_window);
                if (capture_delegate_window && delegateWindow &&
                    [registeredWindows indexOfObjectIdenticalTo:delegateWindow] == NSNotFound) {
                    if (![delegateWindow isKindOfClass:UIWindow.class]) {
                        record[@"delegate_capture_status"] = @"not-a-window-refused";
                    } else {
                        /* Observe the app's actual existing window even when no
                         * system scene registered it. No visibility, layout,
                         * hierarchy or lifecycle state is changed for a capture. */
                        NSUInteger budget = 4096;
                        NSMutableDictionary *info = [view_info(delegateWindow, 0, &budget) mutableCopy];
                        info[@"source"] = @"application-delegate.window";
                        info[@"application_registered"] = @NO;
                        info[@"offscreen_only"] = @YES;
                        info[@"render_mode"] = @"existing-layer-no-layout-or-visibility-change";
                        info[@"root_controller"] = delegateWindow.rootViewController ? NSStringFromClass(delegateWindow.rootViewController.class) : @"";
                        info[@"key_window"] = @(delegateWindow.isKeyWindow);
                        record[@"delegate_window_observation"] = info;
                        record[@"status"] = @"existing-unregistered-delegate-window";
                        info[@"layer_tree"] = window_layer_snapshot(delegateWindow, &layer_budget, sample, &image_slots);
                        if (write_record(record, sample, "before-render"))
                            info[@"pixels"] = capture_pixels(delegateWindow, sample, 3);
                        else info[@"pixels"] = @{ @"status": @"metadata-write-failed-render-skipped" };
                        if ([info[@"pixels"][@"status"] isEqualToString:@"captured"])
                            capture_hierarchy_after_barrier(record, info, delegateWindow, sample, 3);
                    }
                }
            }
            write_record(record, sample, NULL);
        } @catch (NSException *exception) {
            fl_eprintf("linux-ui-observer own-capture-exception name=%s reason=%s\n",
                exception.name.UTF8String, exception.reason.UTF8String);
        }
    }
}

/* Late diagnostics only: no UIKit/private getter runs before the entry marker.
 * A missing final capture can then be distinguished from an entered callback.
 * CLOCK_MONOTONIC matches the host sample clock; report any clock error. */
static void late_capture_marker(const char *phase, NSUInteger sample, unsigned delay) {
    struct timespec now = {0};
    int clock_rc = clock_gettime(CLOCK_MONOTONIC, &now);
    int clock_error = clock_rc ? errno : 0;
    unsigned long long ns = clock_rc ? 0 :
        (unsigned long long)now.tv_sec * 1000000000ull + (unsigned long long)now.tv_nsec;
    dprintf(STDERR_FILENO, "linux-ui-observer late-%s sample=%lu delay_s=%u mono_ns=%llu clock_rc=%d clock_errno=%d\n",
        phase, (unsigned long)sample, delay, ns, clock_rc, clock_error);
}

/* lab 2 wave 1 (P75): launch milestones and system colours, for any app.
 * "frostline-milestone name=N mono_us=U": observer-installed (dyld has loaded the app's images and runs initializers),
 * main-runloop (the first main-queue drain: main() reached UIApplicationMain's run loop), did-finish-launching,
 * scene-connect, first-window (first UIWindow made visible; class), did-become-active.
 * "frostline-syscolor": labelColor, secondaryLabelColor, systemBlueColor, systemRedColor and the first window's tintColor,
 * resolved in light and dark, 3 s after did-become-active (or first window). Read-only: getters and notifications only. */
static void fl_milestone(const char *name, const char *detail) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    fl_eprintf("frostline-milestone name=%s%s%s mono_us=%lld\n", name, detail ? " " : "", detail ? detail : "",
            (long long)ts.tv_sec * 1000000LL + ts.tv_nsec / 1000);
}
static void fl_color(NSMutableString *o, const char *name, UIColor *c) {
    for (int dark = 0; dark < 2; dark++) {
        UIColor *r = [c resolvedColorWithTraitCollection:[UITraitCollection traitCollectionWithUserInterfaceStyle:
                                                          dark ? UIUserInterfaceStyleDark : UIUserInterfaceStyleLight]];
        CGFloat k[4] = {-1, -1, -1, -1};
        if (![r getRed:&k[0] green:&k[1] blue:&k[2] alpha:&k[3]]) { CGFloat w = -1; [r getWhite:&w alpha:&k[3]]; k[0] = k[1] = k[2] = w; }
        [o appendFormat:@" %s.%s=%.3f,%.3f,%.3f,%.3f", name, dark ? "dark" : "light", k[0], k[1], k[2], k[3]];
    }
}
static void fl_syscolors(void) {
    static BOOL done; if (done) return; done = YES;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        @try {
            NSMutableString *o = [NSMutableString string];
            fl_color(o, "label", UIColor.labelColor); fl_color(o, "secondaryLabel", UIColor.secondaryLabelColor);
            fl_color(o, "systemBlue", UIColor.systemBlueColor); fl_color(o, "systemRed", UIColor.systemRedColor);
            UIWindow *w = nil;
            for (UIScene *sc in UIApplication.sharedApplication.connectedScenes)
                if ([sc isKindOfClass:[UIWindowScene class]]) for (UIWindow *x in ((UIWindowScene *)sc).windows) { if (!w) w = x; }
            if (w) fl_color(o, "windowTint", w.tintColor);
            fl_eprintf("frostline-syscolor%s\n", o.UTF8String);
        } @catch (NSException *x) { fl_eprintf("frostline-syscolor exception %s\n", x.name.UTF8String); }
    });
}
/* canon4.11 P115 (causal readiness, audit rank 13): "ui-ready" = the app's own state, not a timer or a pixel heuristic.
 * Armed at did-become-active; a main run-loop observer that runs AFTER Core Animation's commit observer (order 2000000)
 * fires on the first BeforeWaiting at which the app is active, a foreground-active window scene has a visible key window
 * whose root view controller's view is loaded and in that window, and neither the window nor the root view has pending
 * layout. At that point the main thread has drained its work and the commit of that settled tree has been sent, so the
 * next display frame is the app's first settled UI. Reported once with what was seen; observers only, nothing changed. */
static CFRunLoopObserverRef fl_ready_observer;
/* canon4.12 B15: deferred content. Some app stacks settle their native root view long before their script has mounted
 * anything (MEASURED Bluesky: the tree at ui-ready held only the status bar; the welcome screen appeared ~4 s later and the
 * first tap was lost 3/3); the stack announces its own first mount with a notification. The kit's shipped extensions name
 * those stacks (frostline_markers.py: deferred_content) and launch.py passes them to the app child as
 * FROSTLINE_DEFERRED_CONTENT = `Class,Class;ContentNotification;LoadedNotification;--arg,--arg;Class=default` groups joined by
 * `|`, the last three may be left out. In an app that
 * registers one of a group's classes (at image load), ui-ready also needs that group's content notification; the same
 * settled-tree check then runs on the following run-loop pass. If it never comes, ui-ready is reported FL_DEFERRED_WAIT_S
 * after the native tree settled, with content=timeout. No app, bundle or screen is named. */
#define FL_DEFERRED_WAIT_S 45
#define FL_AX_READY_CAP_S 15.0   /* ax-launch-cost: ui-ready waits at most this long for the AX start after the first frame */
#define FL_DEFERRED_MAX 8
static struct { char *classes, *content, *loaded, *args, *again; } fl_deferred[FL_DEFERRED_MAX];
static unsigned fl_deferred_n;
static int fl_deferred_app = -1;      /* -1 unknown, 0 no, 1 yes */
static _Atomic int fl_deferred_shown;
static double fl_deferred_native_s;   /* when the native tree first passed the check (0 = not yet) */
static char fl_deferred_class[128];
static double fl_now_s(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec + ts.tv_nsec / 1e9; }
static void fl_deferred_parse(void) {   /* once, before the notification observers are added */
    const char *spec = getenv("FROSTLINE_DEFERRED_CONTENT");
    if (!spec || !*spec || strlen(spec) > 4096) return;
    char *copy = strdup(spec), *group, *save = NULL;
    for (group = strtok_r(copy, "|", &save); group && fl_deferred_n < FL_DEFERRED_MAX; group = strtok_r(NULL, "|", &save)) {
        char *a = group, *b = strchr(a, ';'), *c = b ? strchr(b + 1, ';') : NULL, *d = c ? strchr(c + 1, ';') : NULL, *e = d ? strchr(d + 1, ';') : NULL;
        if (!b || b == a || !b[1] || b[1] == ';') continue;
        *b++ = 0; if (c) *c++ = 0; if (d) *d++ = 0; if (e) *e++ = 0;
        fl_deferred[fl_deferred_n].classes = a; fl_deferred[fl_deferred_n].content = b;
        fl_deferred[fl_deferred_n].loaded = (c && *c) ? c : NULL;
        fl_deferred[fl_deferred_n].args = (d && *d) ? d : NULL; fl_deferred[fl_deferred_n].again = (e && *e) ? e : NULL;
        fl_deferred_n++;
    }
}
static void fl_deferred_detect(void) {
    if (fl_deferred_app >= 0) return;
    fl_deferred_app = 0;
    for (unsigned g = 0; g < fl_deferred_n && !fl_deferred_app; g++) {
        const char *p = fl_deferred[g].classes;
        while (*p && !fl_deferred_app) {
            size_t len = strcspn(p, ",");
            if (len && len < sizeof fl_deferred_class) {
                memcpy(fl_deferred_class, p, len); fl_deferred_class[len] = 0;
                if (objc_getClass(fl_deferred_class)) fl_deferred_app = 1;
            }
            p += len; if (*p == ',') p++;
        }
    }
    if (fl_deferred_app) fl_milestone("deferred-content", fl_deferred_class);
}
/* canon4.12 B15: visible accessibility content under v (labelled, on screen, not hidden), bounded walk */
static unsigned fl_labelled(UIView *v, CGRect screen, unsigned depth, unsigned *budget) {
    if (!v || v.hidden || v.alpha < 0.01 || depth > 80 || !*budget) return 0;
    (*budget)--;
    unsigned n = 0;
    CGRect r = [v convertRect:v.bounds toView:nil];
    if (r.size.width >= 1 && r.size.height >= 1 && CGRectIntersectsRect(r, screen)) {
        NSString *l = nil;
        @try { l = v.accessibilityLabel; } @catch (NSException *x) { (void)x; }
        if (l.length) n++;
    }
    for (UIView *c in v.subviews) { n += fl_labelled(c, screen, depth + 1, budget); if (n >= 1) return n; }
    return n;
}
static double fl_deferred_last_walk;
/* An app that registers one of those classes can still show a screen of its own (MEASURED, a public app that opens other people's
 * projects, 4 starts: its home screen, which asks for no script, stood after 15 s; ui-ready came 45 s later and `up` answered after
 * 85-91 s). What the wait is for is a root VIEW of that stack, which such an app puts into a window before its script is there: with
 * none in any window it shows (the key window may be another one), something labelled on the screen and both so for FL_OWN_SCREEN_S,
 * the app's own screen is what there is to see. An app that ships its script keeps the whole wait: its launch picture stands before
 * its root view does. So does one whose script was named before it started (fl_script_named): it asks for that script while its own
 * screen stands, and puts the root view up only once the answer is there.
 * A UILabel and SwiftUI's texts have a label only once the accessibility runtime runs, and that starts at ui-ready (MEASURED: an own
 * screen of one UILabel kept the whole wait). So with no root view shown for FL_OWN_SCREEN_ASK_S the start is asked for here. */
#define FL_OWN_SCREEN_S 2
#define FL_OWN_SCREEN_ASK_S 1
static double fl_own_screen_s;        /* since when the app shows a screen of its own (0 = it does not) */
static double fl_no_stack_s;          /* since when no window shows a root view of the stack (0 = one does) */
static int fl_script_known = -1;      /* the app ships its script, or knows which one to ask for: -1 unknown, 0 no, 1 yes */
static int fl_stack_view(UIView *v, unsigned depth, unsigned *budget) {   /* 1 = a root view of the stack is under v, or the walk ran out before it could tell */
    if (!v) return 0;
    if (depth > 80 || !*budget) return 1;
    (*budget)--;
    for (unsigned g = 0; g < fl_deferred_n; g++) {
        const char *p = fl_deferred[g].classes;
        char name[128];
        while (*p) {
            size_t len = strcspn(p, ",");
            if (len && len < sizeof name) {
                memcpy(name, p, len); name[len] = 0;
                Class c = objc_getClass(name);
                if (c && [v isKindOfClass:c]) return 1;
            }
            p += len; if (*p == ',') p++;
        }
    }
    for (UIView *c in v.subviews) if (fl_stack_view(c, depth + 1, budget)) return 1;
    return 0;
}
static int fl_stack_shown(void) {   /* 1 = a window the app shows holds such a root view */
    unsigned budget = 4000;
    for (UIScene *sc in UIApplication.sharedApplication.connectedScenes) {
        if (![sc isKindOfClass:[UIWindowScene class]] || (sc.activationState != UISceneActivationStateForegroundActive && sc.activationState != UISceneActivationStateForegroundInactive)) continue;
        for (UIWindow *w in ((UIWindowScene *)sc).windows) if (!w.hidden && fl_stack_view(w, 0, &budget)) return 1;
    }
    return 0;
}
/* 1 = the app will ask for a script it was given: by one of the group's launch arguments, or it holds the group's class that opens
 * the last one again by itself, and the user default that remembers one */
static int fl_script_named(void) {
    for (unsigned g = 0; g < fl_deferred_n; g++) {
        for (NSString *arg in fl_deferred[g].args ? [@(fl_deferred[g].args) componentsSeparatedByString:@","] : @[])
            if ([NSProcessInfo.processInfo.arguments containsObject:arg]) return 1;
        NSArray<NSString *> *again = fl_deferred[g].again ? [@(fl_deferred[g].again) componentsSeparatedByString:@"="] : nil;
        if (again.count != 2 || !objc_getClass(again[0].UTF8String)) continue;
        id last = [NSUserDefaults.standardUserDefaults objectForKey:again[1]];
        if (last && !([last respondsToSelector:@selector(count)] && ![last count])) return 1;
    }
    return 0;
}
static int fl_element_shown(id e, CGRect screen, unsigned depth, unsigned *budget) {   /* an element with a label, or a container of one */
    if (!e || depth > 8 || !*budget) return 0;
    (*budget)--;
    @try {
        if ([e isAccessibilityElement]) return [[e accessibilityLabel] length] && CGRectIntersectsRect([e accessibilityFrame], screen);
        NSInteger n = [e accessibilityElementCount];
        for (NSInteger k = 0; n != NSNotFound && k < n && *budget; k++) if (fl_element_shown([e accessibilityElementAtIndex:k], screen, depth + 1, budget)) return 1;
    } @catch (NSException *x) { (void)x; }
    return 0;
}
/* fl_labelled for the app's own screen: a picture is no element, so its name does not count; SwiftUI's texts are elements of the view
 * that holds them, not views */
static int fl_page_shown(UIView *v, CGRect screen, unsigned depth, unsigned *budget) {
    if (!v || v.hidden || v.alpha < 0.01 || depth > 80 || !*budget) return 0;
    (*budget)--;
    if (v.isAccessibilityElement || strstr(class_getName(object_getClass(v)), "HostingView")) { if (fl_element_shown(v, screen, 0, budget)) return 1; }
    for (UIView *c in v.subviews) if (fl_page_shown(c, screen, depth + 1, budget)) return 1;
    return 0;
}
static int fl_own_screen(UIWindow *key, UIView *root) {
    if (fl_script_known < 0) fl_script_known = [[NSBundle mainBundle] pathForResource:@"main" ofType:@"jsbundle"] || fl_script_named();
    if (fl_script_known || atomic_load(&fl_deferred_shown)) return 0;
    double now = fl_now_s();
    if (now - fl_deferred_last_walk >= 0.15) {
        fl_deferred_last_walk = now;
        unsigned labels = 4000;
        int stack = fl_stack_shown();
        if (stack) fl_no_stack_s = 0;
        else if (!fl_no_stack_s) fl_no_stack_s = now;
        else if (now - fl_no_stack_s >= FL_OWN_SCREEN_ASK_S) {   /* the first time it starts; each later one is nothing */
            static int asked;
            if (!asked++) [[NSNotificationCenter defaultCenter] postNotificationName:@"FrostlineAXWanted" object:nil];
        }
        if (!stack) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});   /* a still app has no pass of its own */
        if (stack || !fl_page_shown(root, key.bounds, 0, &labels)) fl_own_screen_s = 0;
        else if (!fl_own_screen_s) {
            fl_own_screen_s = now;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, FL_OWN_SCREEN_S * NSEC_PER_SEC + 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});   /* wakes the run loop to look again */
        }
        return fl_own_screen_s && now - fl_own_screen_s >= FL_OWN_SCREEN_S;
    }
    return 0;
}
/* canon4.23 (diagnostic, first app <= 15 s): why ui-ready waited. Each BeforeWaiting pass after arming is counted with the
 * first condition that held it (inactive, no key window in a foreground-active scene, root view not loaded/attached, pending
 * layout, deferred content); the ui-ready detail reports the counts, the first pass and the marker relative to arming.
 * Few passes with the first one late = a busy main thread (work, not a condition); many layout/key passes = a held condition.
 * Counters only: nothing the check decides changes. */
static double fl_ready_arm_s, fl_ready_first_s;
static unsigned fl_ready_n, fl_ready_held[5];   /* inactive, key, root, layout, content */
/* A view controller that draws its whole screen with an engine of its own (Flutter's FlutterViewController) knows when its
 * first frame is out: `isDisplayingFlutterUI`. The native tree settles long before that (MEASURED lab 3, 4.38.4, seven Flutter
 * apps: blank at ui-ready, the Mac's screen and tree +3..6 s later), so ui-ready waits for it, at most FL_ENGINE_FRAME_WAIT_S
 * after the native tree settled. Found by selector in the key window's controller tree (children and presented); no class
 * name, no app. */
#define FL_ENGINE_FRAME_WAIT_S 20
static double fl_engine_native_s;
static int fl_engine_drawing(UIViewController *vc, unsigned depth, int *seen) {
    if (!vc || depth > 6) return 1;
    SEL sel = NSSelectorFromString(@"isDisplayingFlutterUI");
    int ok = 1;
    if ([vc respondsToSelector:sel]) { *seen = 1; ok = ((BOOL (*)(id, SEL))objc_msgSend)(vc, sel) ? 1 : 0; }
    for (UIViewController *c in vc.childViewControllers) if (!fl_engine_drawing(c, depth + 1, seen)) ok = 0;
    if (vc.presentedViewController) if (!fl_engine_drawing(vc.presentedViewController, depth + 1, seen)) ok = 0;
    return ok;
}
/* an active app with no window of its own (windowless.h). Our status bar (linux-ui-observer/status_bar.m) is a window in the app's scene, there from the
 * app's first window on: it is not the app's (MEASURED: an engine whose launch window had gone was never called windowless). */
static void fl_windowless_check(UIApplication *app) {
    static fl_windowless w;
    if (w.said) return;
    int has = 0; Class bar = NSClassFromString(@"FSBBandWindow");
    for (UIScene *sc in app.connectedScenes) if ([sc isKindOfClass:[UIWindowScene class]]) for (UIWindow *own in ((UIWindowScene *)sc).windows) if (!own.hidden && ![own isKindOfClass:bar]) has = 1;
    struct rusage u; double cpu = getrusage(RUSAGE_SELF, &u) ? 0 : u.ru_utime.tv_sec + u.ru_stime.tv_sec + (u.ru_utime.tv_usec + u.ru_stime.tv_usec) / 1e6;
    if (fl_windowless_look(&w, has, fl_now_s(), cpu)) {
        char d[96]; snprintf(d, sizeof d, "looks=%u idle=%u armed_s=%.1f", w.all, w.idle, fl_ready_arm_s ? fl_now_s() - fl_ready_arm_s : -1.0);
        fl_milestone("no-window", d); return;
    }
    static BOOL due; if (due || has) return;   /* a still app has no pass of its own: one waking at a time */
    due = YES; dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(FL_WINDOWLESS_LOOK_S * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ due = NO; });
}
static void fl_ready_check(void) {
    fl_ready_n++;
    if (!fl_ready_first_s) fl_ready_first_s = fl_now_s();
    UIApplication *app = UIApplication.sharedApplication;
    if (!app || app.applicationState != UIApplicationStateActive) { fl_ready_held[0]++; return; }
    UIWindow *key = nil; NSString *sceneClass = nil;
    for (UIScene *sc in app.connectedScenes) {
        if (![sc isKindOfClass:[UIWindowScene class]] || sc.activationState != UISceneActivationStateForegroundActive) continue;
        for (UIWindow *w in ((UIWindowScene *)sc).windows) if (w.isKeyWindow && !w.hidden) { key = w; sceneClass = NSStringFromClass([sc class]); }
    }
    UIViewController *root = key.rootViewController;
    if (!key) { fl_ready_held[1]++; fl_windowless_check(app); return; }
    if (!root || !root.isViewLoaded || root.view.window != key) { fl_ready_held[2]++; return; }
    if (key.layer.needsLayout || root.view.layer.needsLayout) { fl_ready_held[3]++; return; }
    { int seen = 0;
      if (!fl_engine_drawing(root, 0, &seen) && seen) {
        if (!fl_engine_native_s) { fl_engine_native_s = fl_now_s(); fl_milestone("native-ready", "engine"); }
        if (fl_now_s() - fl_engine_native_s < FL_ENGINE_FRAME_WAIT_S) {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});   /* poll again */
            fl_ready_held[4]++; return;
        }
      } }
    fl_deferred_detect();
    const char *content = "-";
    if (fl_deferred_app == 1) {   /* canon4.12 B15 */
        if (!fl_deferred_native_s) {
            fl_deferred_native_s = fl_now_s(); fl_milestone("native-ready", NULL);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(FL_DEFERRED_WAIT_S + 1) * NSEC_PER_SEC), dispatch_get_main_queue(), ^{});   /* wakes the run loop for the timeout */
        }
        /* the first mount is often empty (MEASURED Bluesky: the content notification at the native ui-ready, screen blank):
         * also wait for visible labelled content under the root (walked at most every 150 ms) */
        unsigned budget = 4000, found = 0;
        if (atomic_load(&fl_deferred_shown) && fl_now_s() - fl_deferred_last_walk >= 0.15) {
            fl_deferred_last_walk = fl_now_s();
            found = fl_labelled(root.view, key.bounds, 0, &budget);
            if (!found) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 160 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});   /* poll again */
        } else if (atomic_load(&fl_deferred_shown)) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 160 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});
        if (found) content = "content";
        else if (fl_own_screen(key, root.view)) content = "own-screen";
        else if (fl_now_s() - fl_deferred_native_s >= FL_DEFERRED_WAIT_S) content = "timeout";
        else { fl_ready_held[4]++; return; }
    }
    char d[512];
    double now_s = fl_now_s();
    /* canon4.23: the diagnostic first (ReadyWatch keeps 300 characters of the detail; root class names can be long) */
    snprintf(d, sizeof d, "checks=%u held=inactive:%u,key:%u,root:%u,layout:%u,content:%u first_s=%.2f armed_s=%.2f "
             "window=%s root=%s scene=%s subviews=%lu content=%s", fl_ready_n, fl_ready_held[0], fl_ready_held[1], fl_ready_held[2],
             fl_ready_held[3], fl_ready_held[4], fl_ready_arm_s ? fl_ready_first_s - fl_ready_arm_s : -1.0,
             fl_ready_arm_s ? now_s - fl_ready_arm_s : -1.0, NSStringFromClass([key class]).UTF8String,
             NSStringFromClass([root class]).UTF8String, sceneClass.UTF8String ?: "-", (unsigned long)root.view.subviews.count, content);
    CFRunLoopObserverInvalidate(fl_ready_observer);
    /* ax-launch-cost: the first frame is committed now (this observer runs after Core Animation's commit). The lazy AX runtime
     * starts here (text_input.m ax_runtime_after_first_frame: it sets "wait" in the dictionary), and ui-ready is reported once
     * that start is done. FL_AX_READY_CAP_S bounds the wait for the off-main image loads only: the cap block runs on the main
     * queue, so a main-queue start that has begun runs to its end and AXStarted wins. MEASURED lab 5 (W3-IonicStarter, 6 runs):
     * with ui-ready reported at once, the start's ~0.9 s of image loads held the main thread's commits right after ready, so `wait --still` took that
     * frozen screen for a settled one and the first-screen capture came 2.05-2.16 s after ready, before the web images, in
     * 3 of 6 runs (seeded launch: 3.9-4.1 s, all with the images). */
    NSMutableDictionary *ask = [NSMutableDictionary dictionary];
    [[NSNotificationCenter defaultCenter] postNotificationName:@"FrostlineUIReady" object:ask];
    __block BOOL reported = NO;
    __block id token = nil;
    NSString *detail = @(d);
    double asked_s = fl_now_s();
    void (^report)(const char *) = ^(const char *ax) {
        if (reported) return;
        reported = YES;
        if (token) { [[NSNotificationCenter defaultCenter] removeObserver:token]; token = nil; }
        char full[640];
        if (ax) {
            /* REV-2231: the AX result first (ReadyWatch keeps 300 characters), with the AX bundles loaded by now (UIKit loads about
             * 55 more in the background after the start), so a kit whose start hits the cap or loads nothing shows in `up`'s detail */
            unsigned axb = 0;
            for (uint32_t k = 0, n = _dyld_image_count(); k < n; ++k) {
                const char *name = _dyld_get_image_name(k);
                if (name && strstr(name, ".axbundle/")) ++axb;
            }
            snprintf(full, sizeof full, "ax=%s ax_wait_s=%.2f axbundles=%u %s", ax, fl_now_s() - asked_s, axb, detail.UTF8String);
        }
        fl_milestone("ui-ready", ax ? full : detail.UTF8String);
        fl_early_services(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));
        /* lab 2 C73: tells DisplayHost the app's first UI is up (its @ui job prewarm: sharingd and lsd start after it, not before) */
        { int rfd = open("/frames/frostline-ui-ready", O_WRONLY | O_CREAT | O_TRUNC, 0644); if (rfd >= 0) close(rfd); }
    };
    if (![ask[@"wait"] boolValue]) { report(NULL); return; }
    token = [[NSNotificationCenter defaultCenter] addObserverForName:@"FrostlineAXStarted" object:nil queue:nil
                                                          usingBlock:^(NSNotification *note) { (void)note; report("started"); }];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(FL_AX_READY_CAP_S * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ report("cap"); });
}
static void fl_ready_arm(void) {
    if (fl_ready_observer) return;
    fl_ready_arm_s = fl_now_s();   /* canon4.23 diagnostic */
    fl_ready_observer = CFRunLoopObserverCreateWithHandler(kCFAllocatorDefault, kCFRunLoopBeforeWaiting, true, 2000000 + 100,
        ^(CFRunLoopObserverRef o, CFRunLoopActivity a) { (void)o; (void)a; @try { fl_ready_check(); } @catch (NSException *x) { (void)x; } });
    CFRunLoopAddObserver(CFRunLoopGetMain(), fl_ready_observer, kCFRunLoopCommonModes);
}
static void fl_milestones_install(void) {
    fl_milestone("observer-installed", NULL);
    fl_early_calendar(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));
    dispatch_async(dispatch_get_main_queue(), ^{ fl_milestone("main-runloop", NULL); });
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    [nc addObserverForName:UIApplicationDidFinishLaunchingNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        (void)n; fl_milestone("did-finish-launching", NULL); }];
    [nc addObserverForName:UISceneWillConnectNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        fl_milestone("scene-connect", NSStringFromClass([n.object class]).UTF8String); }];
    /* canon4.12 B15: the deferred-content groups' first-mount notifications (by name; any poster). Observing only. */
    fl_deferred_parse();
    for (unsigned g = 0; g < fl_deferred_n; g++) {
        [nc addObserverForName:@(fl_deferred[g].content) object:nil queue:nil usingBlock:^(NSNotification *n) {
            if (atomic_exchange(&fl_deferred_shown, 1)) return;
            fl_milestone("content-did-appear", NSStringFromClass([n.object class]).UTF8String);
            CFRunLoopWakeUp(CFRunLoopGetMain()); }];
        if (fl_deferred[g].loaded)
            [nc addObserverForName:@(fl_deferred[g].loaded) object:nil queue:nil usingBlock:^(NSNotification *n) {
                (void)n; static _Atomic int once; if (atomic_exchange(&once, 1)) return; fl_milestone("script-loaded", NULL); }];
    }
    [nc addObserverForName:UIApplicationDidBecomeActiveNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        (void)n; fl_milestone("did-become-active", NULL); fl_syscolors(); fl_ready_arm(); }];   /* canon4.11 P115 */
    [nc addObserverForName:UIWindowDidBecomeVisibleNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        static BOOL once; if (once) return; once = YES;
        char d[200]; snprintf(d, sizeof d, "class=%s", NSStringFromClass([n.object class]).UTF8String);
        fl_milestone("first-window", d); fl_syscolors(); }];
}

/* lab 2 C104: UI tests. testmanagerd enables Automation Mode (_AXSSetAutomationEnabled: the automation preference and
 * com.apple.accessibility.automation.enabled.status) and then waits up to 65 s for the kAXAccessibilityLoaded darwin
 * notification (com.apple.accessibility.loaded), which a device's accessibility stack posts once the foreground app has
 * loaded accessibility; Frostline has no backboardd accessibility server, so the observed app posts it after it loaded
 * accessibility itself (application accessibility on, its AX bundles loaded). FROSTLINE_AX_LOADED_POST=0: off. */
#include <notify.h>
static void fl_ax_loaded_check(const char *why) {
    static BOOL (*automation)(void), (*app_ax)(void); static int resolved;
    if (!resolved) { resolved = 1; void *h = dlopen("/usr/lib/libAccessibility.dylib", RTLD_LAZY | RTLD_NOLOAD);
        if (!h) h = dlopen("/usr/lib/libAccessibility.dylib", RTLD_LAZY);
        if (h) { automation = (BOOL (*)(void))dlsym(h, "_AXSAutomationEnabled"); app_ax = (BOOL (*)(void))dlsym(h, "_AXSApplicationAccessibilityEnabled"); } }
    int on = automation ? (int)automation() : -1;
    fprintf(stderr, "linux-ui-observer ax-loaded-check why=%s automation=%d\n", why, on);
    if (on <= 0 && (!strcmp(why, "launch") || !strcmp(why, "poll"))) return;   /* after the automation notification: post even if the cached preference lags */
    uint32_t st = notify_post("com.apple.accessibility.loaded");
    fprintf(stderr, "linux-ui-observer ax-loaded-post why=%s app_ax=%d status=%u pid=%d\n", why, app_ax ? (int)app_ax() : -1, st, getpid());
}
static void fl_ax_loaded_install(void) {
    const char *off = getenv("FROSTLINE_AX_LOADED_POST");
    if (off && !strcmp(off, "0")) return;
    if (!getenv("FROSTLINE_XCT_UI_TARGET_PATH") && !getenv("FROSTLINE_UI_TEST_APP")) return;   /* UI test sessions only */
    /* libAccessibility's preference notifications for application accessibility and automation (23F77 strings) */
    static const char *names[] = {"com.apple.accessibility.automation.enabled.status", "com.apple.accessibility.cache.automation.enabled",
                                  "com.apple.accessibility.application.status", "com.apple.accessibility.cache.app.ax"};
    for (unsigned i = 0; i < sizeof names / sizeof names[0]; i++) {
        int token = 0; const char *nm = names[i];
        uint32_t st = notify_register_dispatch(nm, &token, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(int t) { (void)t;
            fprintf(stderr, "linux-ui-observer ax-notification name=%s\n", nm);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 300 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_ax_loaded_check("notification"); }); });
        fprintf(stderr, "linux-ui-observer ax-loaded-watch name=%s status=%u\n", nm, st);
    }
    /* (global queues: the runner's main thread is blocked in XCUIInitializeForUITesting while testmanagerd waits)
     * and a bounded poll of the automation preference (a lost notification must not cost the 65 s wait): every 0.5 s, 10 min */
    static dispatch_source_t poll; static int was_on;
    poll = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0));
    dispatch_source_set_timer(poll, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), NSEC_PER_SEC / 2, NSEC_PER_SEC / 10);
    static unsigned ticks;
    dispatch_source_set_event_handler(poll, ^{
        if (++ticks > 1200) { dispatch_source_cancel(poll); return; }
        void *h = dlopen("/usr/lib/libAccessibility.dylib", RTLD_LAZY | RTLD_NOLOAD); BOOL (*f)(void) = h ? (BOOL (*)(void))dlsym(h, "_AXSAutomationEnabled") : NULL;
        int on = f ? (int)f() : 0;
        if (on && !was_on) fl_ax_loaded_check("poll");
        was_on = on; });
    dispatch_resume(poll);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1 * NSEC_PER_SEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_ax_loaded_check("launch"); });
}

/* C131: explicit UI-test diagnostics. Ask XCUIApplication itself for its description after a test finishes.
 * Off by default, bounded to one test. Description sampling does not launch or change the target;
 * C141's separately requested post-test button probe can change its UI. */
@interface FrostlineAccessibilityTestObserver : NSObject
@end
/* lab 2 t58: XCTest's hit point (XCElementSnapshot+Hitpoint) uses the snapshot's activation point when it lies in its
 * event-synthesis frame, else the middle of its visible frame (its frame intersected with every ancestor's visible
 * frame). This prints those inputs for one element and each ancestor: type, frames, context/display ids. Frames only. */
static void fl_xct_print_rect(const char *name,id snapshot,const char *sel){
    SEL s=sel_registerName(sel);
    if(![snapshot respondsToSelector:s]){fl_eprintf(" %s=-",name);return;}
    CGRect r=((CGRect (*)(id,SEL))objc_msgSend)(snapshot,s);
    fl_eprintf(" %s={%.1f,%.1f,%.1f,%.1f}",name,r.origin.x,r.origin.y,r.size.width,r.size.height);
}
static unsigned long long fl_xct_u64(id snapshot,const char *sel){
    SEL s=sel_registerName(sel);
    return [snapshot respondsToSelector:s]?((unsigned long long (*)(id,SEL))objc_msgSend)(snapshot,s):~0ULL;
}
static void fl_xct_hitpoint_probe(id app,NSString *identifier){
    id any=((id (*)(id,SEL,unsigned long))objc_msgSend)(app,sel_registerName("descendantsMatchingType:"),0);
    id query=((id (*)(id,SEL,id))objc_msgSend)(any,sel_registerName("matchingIdentifier:"),identifier);
    id element=((id (*)(id,SEL))objc_msgSend)(query,sel_registerName("firstMatch"));
    NSError *error=nil;id snapshot=nil;
    /* the snapshot XCUIElement.isHittable reads: the resolved element's lastSnapshot, inside the application tree */
    SEL resolve=sel_registerName("resolveOrRaiseTestFailure:error:"),last=sel_registerName("lastSnapshot");
    if([element respondsToSelector:resolve]&&[element respondsToSelector:last]){
        BOOL ok=((BOOL (*)(id,SEL,BOOL,NSError **))objc_msgSend)(element,resolve,NO,&error);
        if(ok)snapshot=((id (*)(id,SEL))objc_msgSend)(element,last);
    }
    if(!snapshot)snapshot=((id (*)(id,SEL,NSError **))objc_msgSend)(element,sel_registerName("snapshotWithError:"),&error);
    fl_eprintf("frostline-xct-hitpoint-probe snapshot=%s class=%s error=%ld\n",snapshot?"yes":"no",
               snapshot?class_getName(object_getClass(snapshot)):"-",(long)error.code);
    if(!snapshot)return;
    SEL activation=sel_registerName("activationPoint");
    if([snapshot respondsToSelector:activation]){
        id value=((id (*)(id,SEL))objc_msgSend)(snapshot,activation);
        CGPoint p=value?((CGPoint (*)(id,SEL))objc_msgSend)(value,sel_registerName("CGPointValue")):CGPointMake(NAN,NAN);
        fl_eprintf("frostline-xct-hitpoint-probe activation=%s {%.1f,%.1f}\n",value?"yes":"nil",p.x,p.y);
    }
    SEL hit=sel_registerName("hitPoint:");
    if([snapshot respondsToSelector:hit]){
        NSError *hitError=nil;
        id result=((id (*)(id,SEL,NSError **))objc_msgSend)(snapshot,hit,&hitError);
        fl_eprintf("frostline-xct-hitpoint-probe hitpoint=%s error=%ld\n",result?[[result description] UTF8String]:"nil",(long)hitError.code);
    }
    id node=snapshot;
    for(unsigned depth=0;node && depth<48;depth++){
        long type=(long)fl_xct_u64(node,"elementType");
        NSString *nid=[node respondsToSelector:sel_registerName("identifier")]?((id (*)(id,SEL))objc_msgSend)(node,sel_registerName("identifier")):nil;
        fl_eprintf("frostline-xct-hitpoint-node d=%u type=%ld id=%.48s",depth,type,[nid isKindOfClass:NSString.class]?nid.UTF8String:"");
        fl_xct_print_rect("frame",node,"frame");
        fl_xct_print_rect("synth",node,"eventSynthesisFrame");
        fl_xct_print_rect("visible",node,"visibleFrame");
        SEL top=sel_registerName("_isTopLevelElement");
        fl_eprintf(" top=%d ctx=%llu display=%llu\n",[node respondsToSelector:top]?(int)((BOOL (*)(id,SEL))objc_msgSend)(node,top):-1,
                   fl_xct_u64(node,"windowContextID"),fl_xct_u64(node,"displayID"));
        node=[node respondsToSelector:sel_registerName("parent")]?((id (*)(id,SEL))objc_msgSend)(node,sel_registerName("parent")):nil;
    }
}
/* The same inputs at the moment XCTest itself fails a hit point (FROSTLINE_XCT_PROBE_HITPOINT=trace): XCElementSnapshot's
 * hitPoint: is wrapped; on a nil result the snapshot and its ancestors are printed (first 6 failures). */
static IMP fl_xct_hitpoint_orig;
static void fl_xct_print_chain(id snapshot){
    SEL activation=sel_registerName("activationPoint");
    id value=[snapshot respondsToSelector:activation]?((id (*)(id,SEL))objc_msgSend)(snapshot,activation):nil;
    CGPoint p=value?((CGPoint (*)(id,SEL))objc_msgSend)(value,sel_registerName("CGPointValue")):CGPointMake(NAN,NAN);
    fl_eprintf("frostline-xct-hitpoint-trace activation=%s {%.1f,%.1f}\n",value?"yes":"nil",p.x,p.y);
    id node=snapshot;
    for(unsigned depth=0;node && depth<48;depth++){
        NSString *nid=[node respondsToSelector:sel_registerName("identifier")]?((id (*)(id,SEL))objc_msgSend)(node,sel_registerName("identifier")):nil;
        fl_eprintf("frostline-xct-hitpoint-trace d=%u type=%ld id=%.48s",depth,(long)fl_xct_u64(node,"elementType"),
                   [nid isKindOfClass:NSString.class]?nid.UTF8String:"");
        fl_xct_print_rect("frame",node,"frame");
        fl_xct_print_rect("synth",node,"eventSynthesisFrame");
        fl_xct_print_rect("visible",node,"visibleFrame");
        fl_eprintf(" ctx=%llu display=%llu\n",fl_xct_u64(node,"windowContextID"),fl_xct_u64(node,"displayID"));
        node=[node respondsToSelector:sel_registerName("parent")]?((id (*)(id,SEL))objc_msgSend)(node,sel_registerName("parent")):nil;
    }
}
static id fl_xct_hitpoint_wrapper(id self,SEL _cmd,NSError **error){
    NSError *local=nil;struct timespec a,b;clock_gettime(CLOCK_MONOTONIC,&a);
    id result=((id (*)(id,SEL,NSError **))fl_xct_hitpoint_orig)(self,_cmd,&local);
    clock_gettime(CLOCK_MONOTONIC,&b);
    if(error)*error=local;
    static unsigned printed;
    if(!result && printed<6){printed++;
        fl_eprintf("frostline-xct-hitpoint-trace fail n=%u code=%ld seconds=%.3f\n",printed,(long)local.code,
                   (double)(b.tv_sec-a.tv_sec)+(b.tv_nsec-a.tv_nsec)/1e9);
        @try { fl_xct_print_chain(self); } @catch(NSException *e){fl_eprintf("frostline-xct-hitpoint-trace exception %s\n",e.name.UTF8String);}
    }
    return result;
}
/* and every attribute fetch the runner sends (snapshot faults): count, seconds, error code (first 200) */
static IMP fl_xct_attrs_orig;
static id fl_xct_attrs_wrapper(id self,SEL _cmd,id element,id attributes,NSError **error){
    struct timespec a,b;clock_gettime(CLOCK_MONOTONIC,&a);NSError *local=nil;
    id result=((id (*)(id,SEL,id,id,NSError **))fl_xct_attrs_orig)(self,_cmd,element,attributes,&local);
    clock_gettime(CLOCK_MONOTONIC,&b);if(error)*error=local;
    static unsigned printed;
    if(printed<200){printed++;
        fl_eprintf("frostline-xct-attrs-trace n=%u attrs=%lu result=%lu seconds=%.3f error=%ld domain=%.40s\n",printed,
                   (unsigned long)([attributes respondsToSelector:@selector(count)]?[attributes count]:0),
                   (unsigned long)([result respondsToSelector:@selector(count)]?[result count]:0),
                   (double)(b.tv_sec-a.tv_sec)+(b.tv_nsec-a.tv_nsec)/1e9,(long)local.code,local?local.domain.UTF8String:"-");
    }
    return result;
}
static void fl_xct_hitpoint_trace_install(void){
    const char *v=getenv("FROSTLINE_XCT_PROBE_HITPOINT");
    if(!v||strcmp(v,"trace")||fl_xct_hitpoint_orig)return;
    Class c=NSClassFromString(@"XCElementSnapshot");Method m=c?class_getInstanceMethod(c,sel_registerName("hitPoint:")):NULL;
    if(m)fl_xct_hitpoint_orig=method_setImplementation(m,(IMP)fl_xct_hitpoint_wrapper);
    Class client=NSClassFromString(@"XCAXClient_iOS");
    Method fetch=client?class_getInstanceMethod(client,sel_registerName("attributesForElement:attributes:error:")):NULL;
    if(fetch)fl_xct_attrs_orig=method_setImplementation(fetch,(IMP)fl_xct_attrs_wrapper);
    fl_eprintf("frostline-xct-hitpoint-trace installed=%d attrs=%d\n",m!=NULL,fetch!=NULL);
}
@implementation FrostlineAccessibilityTestObserver
- (void)testCaseWillStart:(id)test { (void)test; fl_xct_hitpoint_trace_install(); }
- (void)testCaseDidFinish:(id)test {
    (void)test;static unsigned dumped;if(dumped++)return;
    @try {
        Class appClass=NSClassFromString(@"XCUIApplication");if(!appClass)return;
        id app=((id (*)(id,SEL))objc_msgSend)(appClass,sel_registerName("alloc"));
        app=((id (*)(id,SEL))objc_msgSend)(app,sel_registerName("init"));
        const char *hitProbe=getenv("FROSTLINE_XCT_PROBE_HITPOINT");
        if(hitProbe&&*hitProbe&&strcmp(hitProbe,"trace")&&strlen(hitProbe)<=128){
            @try { fl_xct_hitpoint_probe(app,[NSString stringWithUTF8String:hitProbe]); }
            @catch(NSException *e){fl_eprintf("frostline-xct-hitpoint-probe exception %s\n",e.name.UTF8String);}
        }
        /* C141: an explicit post-test smoke probe runs in XCTest's observer context, after the test body.
         * It is independent of the test verdict and never enabled by the ordinary description switch alone. */
        const char *probe=getenv("FROSTLINE_XCT_PROBE_BUTTON");
        if(probe&&*probe&&strlen(probe)<=128){
            NSString *label=[NSString stringWithUTF8String:probe];
            if(label.length){
            id buttons=((id (*)(id,SEL))objc_msgSend)(app,sel_registerName("buttons"));
            id query=((id (*)(id,SEL,id))objc_msgSend)(buttons,sel_registerName("matchingIdentifier:"),label);
            id button=((id (*)(id,SEL))objc_msgSend)(query,sel_registerName("firstMatch"));
            BOOL exists=((BOOL (*)(id,SEL))objc_msgSend)(button,sel_registerName("exists"));
            fl_eprintf("frostline-xct-post-test-probe exists=%d\n",exists);
            if(exists){
                ((void (*)(id,SEL))objc_msgSend)(button,sel_registerName("tap"));
                fl_eprintf("frostline-xct-post-test-probe tap-returned\n");
            }
            }
        }
        NSString *description=((id (*)(id,SEL))objc_msgSend)(app,sel_registerName("debugDescription"));
        if([description isKindOfClass:NSString.class]){
            fl_eprintf("frostline-xct-debug-description-begin\n");
            const char *bytes=description.UTF8String ?: "";size_t length=strnlen(bytes,8192);
            for(size_t offset=0;offset<length;){size_t chunk=length-offset;if(chunk>2048)chunk=2048;
                fl_eprintf("%.*s",(int)chunk,bytes+offset);offset+=chunk;}
            fl_eprintf("\nfrostline-xct-debug-description-end\n");
            /* lab 2 t57: past the 8 KiB head, the tab bar rows (frames only; at most 40 lines) */
            unsigned tabs=0;
            for(NSString *line in [description componentsSeparatedByString:@"\n"]){
                if(tabs>=40)break;
                if([line rangeOfString:@"Tab" options:NSCaseInsensitiveSearch].location==NSNotFound)continue;
                fl_eprintf("frostline-xct-debug-tab %.*s\n",240,line.UTF8String ?: "");tabs++;
            }
        }
    } @catch(NSException *error){fl_eprintf("frostline-xct-debug-description-exception %s\n",error.name.UTF8String);}
}
@end
static id fl_xct_description_observer;
static void fl_xct_description_install(unsigned attempt){
    Class center=NSClassFromString(@"XCTestObservationCenter");SEL shared=sel_registerName("sharedTestObservationCenter");
    if(center && [center respondsToSelector:shared]){
        id object=((id (*)(id,SEL))objc_msgSend)(center,shared);SEL add=sel_registerName("addTestObserver:");
        if([object respondsToSelector:add]){
            Protocol *protocol=objc_getProtocol("XCTestObservation");
            if(!protocol)return;
            class_addProtocol(FrostlineAccessibilityTestObserver.class,protocol);
            @try {
                fl_xct_description_observer=[FrostlineAccessibilityTestObserver new];
                ((void (*)(id,SEL,id))objc_msgSend)(object,add,fl_xct_description_observer);
                fl_eprintf("frostline-xct-debug-description-observer installed\n");
            } @catch(NSException *e){fl_eprintf("frostline-xct-debug-description-register-exception %s\n",e.name.UTF8String);}
            return;
        }
    }
    if(attempt<30)dispatch_after(dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC),dispatch_get_main_queue(),^{fl_xct_description_install(attempt+1);});
}

__attribute__((constructor)) static void install_observer(void) {
    fl_app_gate();
    const char *n = getenv("LINUX_UI_OBSERVER_NONCE"), *b = getenv("LINUX_UI_OBSERVER_BUNDLE");
    if (!n || !b || !*n || strlen(n) > 64 || !*b || strlen(b) >= sizeof(expected_bundle)) return;
    for (const char *p = n; *p; ++p) if (!((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'f'))) return;
    strcpy(nonce, n);
    strcpy(expected_bundle, b);
    const char *driver=getenv("LINUX_UI_OBSERVER_DRIVE_LAUNCH");
    drive_launch=driver && !strcmp(driver,"1");
    const char *capture=getenv("LINUX_UI_OBSERVER_CAPTURE_DELEGATE_WINDOW");
    capture_delegate_window=capture && !strcmp(capture,"1");
    fl_err_open();
    fl_cvms_install();
    if (drive_launch) prepare_launch_driver();
    fl_milestones_install();
    fl_eprintf("linux-ui-observer installed nonce=%s pid=%d\n", nonce, getpid());
    fl_ax_loaded_install();
    const char *dump=getenv("FROSTLINE_XCT_DUMP_ACCESSIBILITY");
    if(dump && !strcmp(dump,"1") && getenv("FROSTLINE_XCT_UI_TARGET_PATH"))
        dispatch_async(dispatch_get_main_queue(),^{fl_xct_description_install(0);});
    /* Window samples (launch 2, 6, 12, 20 s; late 300, 420, 540 s) are diagnostics. Each observe() runs on the app's main
     * queue: it walks the view and layer trees, snapshots the window, re-renders it with drawViewHierarchyInRect and writes
     * JSON and pixels. MEASURED (scroll-load r1, 4.37.11, ParityLab table): 99-117 ms of main thread per sample, a dropped
     * display-link stretch in every app at each delay. Nothing reads the outputs except the run record's file list, so
     * they are opt-in (LINUX_UI_OBSERVER_SAMPLES=1, run.py --ui-observer-samples) or follow a diagnostic mode that needs
     * them (the launch driver, the delegate-window capture). */
    const char *samples_env=getenv("LINUX_UI_OBSERVER_SAMPLES");
    const BOOL samples=(samples_env && !strcmp(samples_env,"1")) || drive_launch || capture_delegate_window;
    const unsigned delays[] = {2, 6, 12, 20};
    for (NSUInteger i = 0; samples && i < sizeof(delays) / sizeof(delays[0]); ++i) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)delays[i] * NSEC_PER_SEC),
            dispatch_get_main_queue(), ^{
                observe(i);
                if (drive_launch && i==0) {
                    invoke_actual_launch();
                    if (capture_delegate_window) observe(100);
                }
            });
    }
    /* Opt-in diagnostic samples after the measured JS download/evaluation
     * window. Each callback only observes existing app-owned windows/layers;
     * it never repeats the launch driver or changes visibility/activation. */
    const char *late_capture=getenv("LINUX_UI_OBSERVER_LATE_CAPTURE");
    if (samples && late_capture && !strcmp(late_capture,"1")) {
        const unsigned late_delays[] = {300, 420, 540};
        for (NSUInteger i=0; i<sizeof(late_delays)/sizeof(late_delays[0]); ++i) {
            const unsigned delay = late_delays[i];
            late_capture_marker("scheduled", 1000+i, delay);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)delay*NSEC_PER_SEC),
                dispatch_get_main_queue(), ^{
                    late_capture_marker("enter", 1000+i, delay);
                    observe(1000+i);
                    late_capture_marker("return", 1000+i, delay);
                });
        }
    }
}
