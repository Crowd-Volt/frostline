#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <dispatch/dispatch.h>
#import <dlfcn.h>
#import <objc/runtime.h>
#import <stdatomic.h>
#import <string.h>
#import <unistd.h>

/*
 * DemoApp's RN Skia 2.4.18 Apple view creates RNSkMetalCanvasProvider from
 * -[SkiaUIView willMoveToSuperview:]. On hosts without Metal,
 * MetalContext::MetalContext() throws before the rest of the React tree can
 * render. This injected fallback replaces only that method, and only after
 * MTLCreateSystemDefaultDevice() has actually returned nil. Calling the
 * superclass implementation preserves Fabric's view lifecycle while leaving
 * SkiaUIView::_impl null; RN Skia's remaining view methods null-check _impl.
 * The result is intentionally blank Skia canvases, not a Metal emulation.
 */

typedef id (*MetalDeviceFactory)(void);
typedef void (*WillMoveImplementation)(id, SEL, UIView *);

static WillMoveImplementation gSuperWillMove;
static atomic_bool gInstalled = false;
static atomic_bool gLogged = false;

static void log_once(void) {
    bool expected = false;
    if (atomic_compare_exchange_strong(&gLogged, &expected, true)) {
        static const char message[] =
            "frostline-skia-fallback: Metal unavailable; hooked "
            "-[SkiaUIView willMoveToSuperview:]; Skia canvases render blank\n";
        (void)write(STDERR_FILENO, message, sizeof(message) - 1);
    }
}

static void fallback_will_move(id self, SEL selector, UIView *newSuperview) {
    log_once();
    gSuperWillMove(self, selector, newSuperview);
}

static BOOL image_is_demoapp(const char *path) {
    if (path == NULL) {
        return NO;
    }
    NSString *image = [NSString stringWithUTF8String:path];
    return [image containsString:@"/DemoAppDev.app/DemoAppDev.debug.dylib"];
}

static void install_or_retry(unsigned attemptsRemaining) {
    if (atomic_load(&gInstalled)) {
        return;
    }

    MetalDeviceFactory makeDevice =
        (MetalDeviceFactory)dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
    Class skiaClass = objc_getClass("SkiaUIView");
    if (makeDevice == NULL || skiaClass == Nil) {
        if (attemptsRemaining != 0) {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC),
                           dispatch_get_main_queue(), ^{
                install_or_retry(attemptsRemaining - 1);
            });
        }
        return;
    }

    id device = makeDevice();
    // canon4.24 goal 2: the app-scoped Indium Metal layer answers the app's own MTLCreateSystemDefaultDevice; dlsym above
    // sees only the genuine (nil) one. With the layer's device the canvases render through Metal: no blank hook.
    if (device == nil) {
        typedef id (*LayerDevice)(void);
        LayerDevice layer = (LayerDevice)dlsym(RTLD_DEFAULT, "FLIndiumMetalCreateDevice");
        if (layer != NULL) {
            device = layer();
        }
    }
    if (device != nil) {
        return;
    }

    SEL selector = @selector(willMoveToSuperview:);
    Method method = class_getInstanceMethod(skiaClass, selector);
    Class superClass = class_getSuperclass(skiaClass);
    Method superMethod = class_getInstanceMethod(superClass, selector);
    if (method == NULL || superMethod == NULL ||
        !image_is_demoapp(class_getImageName(skiaClass))) {
        return;
    }

    Dl_info methodImage = {0};
    IMP original = method_getImplementation(method);
    if (dladdr((const void *)original, &methodImage) == 0 ||
        !image_is_demoapp(methodImage.dli_fname)) {
        return;
    }

    const char *encoding = method_getTypeEncoding(method);
    const char *superEncoding = method_getTypeEncoding(superMethod);
    if (encoding == NULL || superEncoding == NULL ||
        strcmp(encoding, superEncoding) != 0) {
        return;
    }

    gSuperWillMove = (WillMoveImplementation)method_getImplementation(superMethod);
    method_setImplementation(method, (IMP)fallback_will_move);
    atomic_store(&gInstalled, true);
    log_once();
}

__attribute__((constructor))
static void frostline_skia_fallback_init(void) {
    dispatch_async(dispatch_get_main_queue(), ^{
        install_or_retry(15);
    });
}
