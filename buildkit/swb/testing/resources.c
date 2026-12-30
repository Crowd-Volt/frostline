// Linked into the tests of a Swift package that are built for another place (products.py). SwiftPM writes the folder in which it built into the code of `Bundle.module`, and on
// another machine, or once that folder is gone, the tests would end there. When a bundle that is asked for by its path is not there, the one of that name beside the tests is taken.
// Nothing else changes: a path that exists, or that has none of that name beside the tests, is opened as it stands.
#include <dlfcn.h>
#include <limits.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static IMP before;
static char here[PATH_MAX];

static id opened(id self, SEL called, id path) {
    const char *asked = path ? ((const char *(*)(id, SEL))objc_msgSend)(path, sel_registerName("UTF8String")) : NULL;
    const char *name = asked ? strrchr(asked, '/') : NULL, *ending = name ? strrchr(name, '.') : NULL;
    if (ending && !strcmp(ending, ".bundle") && access(asked, F_OK)) {
        char beside[PATH_MAX];
        if (snprintf(beside, sizeof beside, "%s%s", here, name) < (int)sizeof beside && !access(beside, F_OK))
            path = ((id (*)(id, SEL, const char *))objc_msgSend)((id)objc_getClass("NSString"), sel_registerName("stringWithUTF8String:"), beside);
    }
    return ((id (*)(id, SEL, id))before)(self, called, path);
}

__attribute__((constructor)) static void begin(void) {
    Dl_info mine;
    Method method = class_getInstanceMethod(objc_getClass("NSBundle"), sel_registerName("initWithPath:"));
    char *end;
    if (!method || !dladdr((void *)begin, &mine) || strlcpy(here, mine.dli_fname, sizeof here) >= sizeof here || !(end = strrchr(here, '/')))
        return;
    *end = 0;
    before = method_setImplementation(method, (IMP)opened);
}
