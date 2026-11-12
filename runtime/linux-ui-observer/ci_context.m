#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <dlfcn.h>
#import <mach-o/dyld.h>
#import <stdatomic.h>
#import <string.h>
#import <unistd.h>
#import <stdio.h>

/*
 * lab 3 v59 (L3-0326): a CIContext that CoreImage cannot back with a GPU renders on CoreImage's own CPU renderer.
 *
 * -[CIContext initWithOptions:] (the default context, +context, +contextWithOptions:, -init, the software-renderer
 * option) asks CIMetalCopyDefaultDevice() for a Metal device and otherwise falls back to an OpenGL ES context. Here the
 * runtime has neither: CoreImage's own MTLCreateSystemDefaultDevice() answers nil (the Indium layer is app-scoped and
 * only rebinds the app's images) and there is no EAGL, so the init returns nil and every createCGImage: on it is nil
 * (MEASURED lab 3 v59 with ciprobe; Hackers' story tap force-unwraps that nil). CoreImage ships a complete CPU
 * renderer, +[CIContext(Internal) internalSWContextWithOptions:], which it uses for widgets; it renders correctly here
 * (MEASURED: createCGImage 32x8, render:toBitmap: red->blue gradient). This hook calls the genuine init first and,
 * only when it returned nil, answers a CIContext wrapping that CPU context with the caller's options.
 *
 * Reference count: the internal context is a CI::Object (32-bit count at +8). The genuine path releases its creation
 * reference after -_initWithInternalRepresentation: took its own. This hook does the same only when it observes exactly
 * that 1 -> 2 transition, so it never frees anything itself; any other layout is left alone (one leaked context, logged).
 *
 * The same applies when the genuine init returns a context that renders nothing here: a GL-backed one (FROSTLINE_CI_KEEP_GL=1
 * keeps it) or one on the Indium device (FROSTLINE_CI_INDIUM_GPU=1 keeps it).
 * Kill-switch: FROSTLINE_CI_CPU_FALLBACK=0. Logs one line per process to stderr the first time it answers.
 */

// Init-family ownership under ARC: the receiver is consumed and the result is returned retained, as for any -init.
typedef id (*InitWithOptions)(__attribute__((ns_consumed)) id, SEL, NSDictionary *) __attribute__((ns_returns_retained));
typedef id (*WrapInit)(__attribute__((ns_consumed)) id, SEL, void *) __attribute__((ns_returns_retained));
static InitWithOptions gGenuineInit;
static atomic_bool gInstalled = false;
static atomic_int gAnswers = 0;

static void say(const char *line) { (void)write(STDERR_FILENO, line, strlen(line)); }

// A new CIContext on CoreImage's CPU renderer with the caller's options (retained), or nil. why: for the one-time log line.
static id cpu_context(NSDictionary *options, const char *why) __attribute__((ns_returns_retained));
static id cpu_context(NSDictionary *options, const char *why) {
    Class ci = objc_getClass("CIContext");
    SEL sw = sel_registerName("internalSWContextWithOptions:");
    SEL wrap = sel_registerName("_initWithInternalRepresentation:");
    if (ci == Nil || !class_respondsToSelector(object_getClass(ci), sw) || !class_respondsToSelector(ci, wrap)) return nil;
    void *internal = ((void *(*)(id, SEL, NSDictionary *))objc_msgSend)(ci, sw, options ?: @{});
    if (internal == NULL) return nil;
    _Atomic int *count = (_Atomic int *)((char *)internal + 8);
    int before = atomic_load(count);
    id context = ((WrapInit)objc_msgSend)([ci alloc], wrap, internal);
    int after = atomic_load(count);
    int released = 0;
    if (before == 1 && after == 2 && !getenv("FROSTLINE_CI_KEEP_REF")) {atomic_fetch_sub(count, 1); released = 1;}
    if (atomic_fetch_add(&gAnswers, 1) == 0) {
        char line[320];
        snprintf(line, sizeof line, "frostline-ci: %s; using CoreImage's CPU renderer "
                 "(refs %d->%d%s; FROSTLINE_CI_CPU_FALLBACK=0 = off)\n", why, before, after, released ? ", creation ref released" : ", left");
        say(line);
    }
    return context;
}

static id fallback_init(__attribute__((ns_consumed)) id self, SEL _cmd, NSDictionary *options) __attribute__((ns_returns_retained));
static BOOL is_indium(id device);
/* What the genuine init chose, when it cannot render here: a GL-backed context (the simulator's software GLES; CoreImage
 * renders nothing through it, MEASURED v59: CompatProbe "render nil" with a non-nil context) or one on the Indium device
 * (CoreImage's own device lookup can reach the layer's device in an app that already made one). NULL = keep it. */
static const char *unusable(id ctx) {
    SEL gl = sel_registerName("_isGLBackedContext"), dev = sel_registerName("device");
    if ([ctx respondsToSelector:gl] && ((BOOL (*)(id, SEL))objc_msgSend)(ctx, gl)) {
        const char *keep = getenv("FROSTLINE_CI_KEEP_GL");
        return keep && !strcmp(keep, "1") ? NULL : "CoreImage chose its OpenGL ES backend, which renders nothing here";
    }
    if ([ctx respondsToSelector:dev] && is_indium(((id (*)(id, SEL))objc_msgSend)(ctx, dev)))
        return "CoreImage chose the Indium Metal device (its kernels are not translated)";
    return NULL;
}

static id fallback_init(__attribute__((ns_consumed)) id self, SEL _cmd, NSDictionary *options) {
    id genuine = gGenuineInit(self, _cmd, options);
    if (genuine == nil) return cpu_context(options, "CIContext has no GPU backend here");
    const char *why = unusable(genuine);
    if (why == NULL) return genuine;
    id cpu = cpu_context(options, why);
    return cpu ?: genuine;   // the genuine context is released when cpu replaces it
}

/* A context on the Indium Metal layer's device is created, but every render through it is empty: Iridium does not
 * translate CoreImage's kernel library (229 stitchable functions, "not vertex, fragment or kernel functions"; MEASURED
 * lab 3 v59: createCGImage nil, render:toBitmap: zeros). Such a context renders on the CPU renderer too, so createCGImage
 * and render:toBitmap: work; render:toMTLTexture: stays empty either way (MEASURED). FROSTLINE_CI_INDIUM_GPU=1 keeps the
 * device context (for Indium work on CoreImage's kernels). A genuine Apple device is never affected. */
static BOOL is_indium(id device) {
    if (device == nil) return NO;
    const char *gpu = getenv("FROSTLINE_CI_INDIUM_GPU");
    if (gpu && !strcmp(gpu, "1")) return NO;
    if (![device respondsToSelector:@selector(name)]) return NO;
    NSString *name = ((NSString *(*)(id, SEL))objc_msgSend)(device, @selector(name));
    return [name isKindOfClass:[NSString class]] && [name hasPrefix:@"Frostline Indium"];
}
typedef id (*InitWithObjOptions)(__attribute__((ns_consumed)) id, SEL, id, NSDictionary *) __attribute__((ns_returns_retained));
static InitWithObjOptions gGenuineDeviceInit, gGenuineQueueInit;
static id device_init(__attribute__((ns_consumed)) id self, SEL _cmd, id device, NSDictionary *options) __attribute__((ns_returns_retained));
static id device_init(__attribute__((ns_consumed)) id self, SEL _cmd, id device, NSDictionary *options) {
    if (!is_indium(device)) return gGenuineDeviceInit(self, _cmd, device, options);
    self = nil;   // consumed: released here, a new object is answered (as any init may)
    return cpu_context(options, "CIContext on the Indium Metal device (its kernels are not translated)");
}
static id queue_init(__attribute__((ns_consumed)) id self, SEL _cmd, id queue, NSDictionary *options) __attribute__((ns_returns_retained));
static id queue_init(__attribute__((ns_consumed)) id self, SEL _cmd, id queue, NSDictionary *options) {
    id device = [queue respondsToSelector:@selector(device)] ? ((id (*)(id, SEL))objc_msgSend)(queue, @selector(device)) : nil;
    if (!is_indium(device)) return gGenuineQueueInit(self, _cmd, queue, options);
    self = nil;
    return cpu_context(options, "CIContext on the Indium Metal device (its kernels are not translated)");
}

static IMP hook(Class c, const char *sel, const char *types, IMP replacement) {
    Method m = class_getInstanceMethod(c, sel_registerName(sel));
    if (m == NULL) return NULL;
    const char *t = method_getTypeEncoding(m);
    if (t == NULL || strcmp(t, types) != 0) {
        char line[200]; snprintf(line, sizeof line, "frostline-ci: -[CIContext %s] has signature %s; not hooked\n", sel, t ? t : "?");
        say(line); return NULL;
    }
    return method_setImplementation(m, replacement);
}

static void try_install(void) {
    if (atomic_load(&gInstalled)) return;
    Class ci = objc_getClass("CIContext");
    if (ci == Nil || class_getInstanceMethod(ci, sel_registerName("initWithOptions:")) == NULL) return;
    bool expected = false;
    if (!atomic_compare_exchange_strong(&gInstalled, &expected, true)) return;
    gGenuineInit = (InitWithOptions)hook(ci, "initWithOptions:", "@24@0:8@16", (IMP)fallback_init);
    gGenuineDeviceInit = (InitWithObjOptions)hook(ci, "initWithMTLDevice:options:", "@32@0:8@16@24", (IMP)device_init);
    gGenuineQueueInit = (InitWithObjOptions)hook(ci, "initWithMTLCommandQueue:options:", "@32@0:8@16@24", (IMP)queue_init);
}

static void image_added(const struct mach_header *mh, intptr_t slide) {
    (void)mh; (void)slide;
    try_install();
}

__attribute__((constructor))
static void frostline_ci_context_init(void) {
    const char *off = getenv("FROSTLINE_CI_CPU_FALLBACK");
    if (off && !strcmp(off, "0")) return;
    // CoreImage linked by the app or by UIKit is mapped and realised by now; a later dlopen is caught by the dyld
    // add-image callback (objc has mapped the image's classes by then). objc_addLoadImageFunc is not used: it calls back
    // with the runtime lock held, and method_setImplementation there traps (MEASURED, SIGTRAP at start).
    try_install();
    if (!atomic_load(&gInstalled)) _dyld_register_func_for_add_image(image_added);
}
