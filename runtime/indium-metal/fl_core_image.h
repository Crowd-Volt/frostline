/* Core Image in a service that draws with this layer (iOS 27): its own processor renderer instead of our device. Plain C over the
 * Objective-C runtime: FLIndiumMetal.mm includes it, canon/stack/runtimes/tests/test_core_image_cpu.py compiles and runs it on the
 * host against a runtime of its own.
 *
 * MEASURED (iOS 27.2, 24B8117): the icon service scales and lays pictures over each other with one CIContext, made with
 * -initWithOptions:. Core Image gets our device there and builds each step as a stitched compute function, which this layer does
 * not translate; the step's picture was empty and the icon was drawn without it (Siri's a grey ball, the others too dark). iOS
 * 26.5's service makes no Metal library at all. An app has the same answer since long: linux-ui-observer/ci_context.m.
 *
 * READ in -[CIContext initWithOptions:]: "software_renderer" (kCIContextUseSoftwareRenderer) with the number 2 takes
 * +internalSWContextWithOptions: before any device is asked for; YES alone does not. initWithCGContext:options: goes through
 * -initWithOptions: too. */
#ifndef FL_CORE_IMAGE_H
#define FL_CORE_IMAGE_H
#include <objc/message.h>
#include <objc/runtime.h>
#include <string.h>

#ifdef __OBJC__
#define FL_CI_CLASS(name) ((__bridge void *)objc_getClass(name))
#else
#define FL_CI_CLASS(name) ((void *)objc_getClass(name))
#endif
typedef void *(*fl_ci_init)(void *, SEL, void *);   /* plain pointers: an initialiser takes its receiver and gives it back, this only stands between */
static fl_ci_init fl_ci_genuine;

/* the caller's options and Apple's own word for the processor renderer; whatever the caller said about it gives way */
static void *fl_ci_cpu_init(void *context, SEL sel, void *options) {
    void *all = ((void *(*)(void *, SEL, void *))objc_msgSend)(FL_CI_CLASS("NSMutableDictionary"), sel_registerName("dictionaryWithDictionary:"), options);
    void *key = ((void *(*)(void *, SEL, const char *))objc_msgSend)(FL_CI_CLASS("NSString"), sel_registerName("stringWithUTF8String:"), "software_renderer");
    void *two = ((void *(*)(void *, SEL, int))objc_msgSend)(FL_CI_CLASS("NSNumber"), sel_registerName("numberWithInt:"), 2);
    if (all && key && two) ((void (*)(void *, SEL, void *, void *))objc_msgSend)(all, sel_registerName("setObject:forKey:"), two, key);
    return fl_ci_genuine(context, sel, all ? all : options);
}
/* 1: installed (now or before), 0: no Core Image in the process yet, -1: the method has another form and stays as it is */
static __attribute__((unused)) int fl_ci_use_cpu(void) {
    if (fl_ci_genuine) return 1;
    Class cls = objc_lookUpClass("CIContext");
    Method m = cls ? class_getInstanceMethod(cls, sel_registerName("initWithOptions:")) : NULL;
    if (!m) return 0;
    const char *form = method_getTypeEncoding(m);
    if (!form || strcmp(form, "@24@0:8@16")) return -1;
    fl_ci_genuine = (fl_ci_init)method_getImplementation(m);
    method_setImplementation(m, (IMP)fl_ci_cpu_init);
    return 1;
}
#endif
