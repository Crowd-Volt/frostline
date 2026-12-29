/* A phone that never sleeps. A service that wants to know before the machine sleeps asks IOKit's IORegisterForSystemPower; there is no power manager here
 * to ask, so the answer is 0 and no port. Apple's services do not look at that answer: mediaremoted, the service behind an app's title and buttons on the
 * lock screen, hands the missing port on and dies, ten starts for one question (MEASURED iOS 26.5; on a Mac it runs). So where IOKit has none, the service
 * gets a port on which nothing ever comes. In the service's own program alone, where the call is; the frameworks around it answer as before. */
#include <mach/mach.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <sys/mman.h>

static uint32_t (*frostline_power_asks)(void *, void **, void *, uint32_t *);
static void *(*frostline_power_port)(mach_port_t);

static uint32_t frostline_power(void *refcon, void **port, void *callback, uint32_t *notifier) {
    uint32_t connection = frostline_power_asks(refcon, port, callback, notifier);
    if (connection || !port || *port || !(*port = frostline_power_port(MACH_PORT_NULL))) return connection;
    mach_port_t none = MACH_PORT_NULL;
    mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &none);
    return none;
}

/* Not the first image: libraries that are put into a service come before its program (MEASURED). */
static const struct mach_header *frostline_power_program(void) {
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const struct mach_header *image = _dyld_get_image_header(i);
        if (image && image->magic == MH_MAGIC_64 && image->filetype == MH_EXECUTE) return image;
    }
    return NULL;
}

static void frostline_power_init(void) {
    /* RTLD_NOLOAD knows a library only by the name it has itself, not by the shorter one that leads to it (MEASURED). */
    void *iokit = dlopen("/System/Library/Frameworks/IOKit.framework/Versions/A/IOKit", RTLD_LAZY | RTLD_NOLOAD);
    const struct mach_header *program = iokit ? frostline_power_program() : NULL;
    if (!program) return;
    frostline_power_asks = (uint32_t (*)(void *, void **, void *, uint32_t *))dlsym(iokit, "IORegisterForSystemPower");
    frostline_power_port = (void *(*)(mach_port_t))dlsym(iokit, "IONotificationPortCreate");
    if (!frostline_power_asks || !frostline_power_port) return;
    static const char *const places[][2] = {{"__DATA_CONST", "__got"}, {"__AUTH_CONST", "__auth_got"}, {"__DATA", "__got"}, {"__DATA", "__la_symbol_ptr"}};
    long page = sysconf(_SC_PAGESIZE);
    for (unsigned i = 0; i < sizeof(places) / sizeof(places[0]); i++) {
        unsigned long size = 0;
        void **slot = (void **)(void *)getsectiondata((const struct mach_header_64 *)program, places[i][0], places[i][1], &size);
        for (unsigned long k = 0; slot && k < size / sizeof(void *); k++) {
            if (slot[k] != (void *)frostline_power_asks) continue;
            void *start = (void *)((uintptr_t)&slot[k] & ~(uintptr_t)(page - 1));
            if (!mprotect(start, (size_t)page, PROT_READ | PROT_WRITE)) slot[k] = (void *)frostline_power;
        }
    }
}
