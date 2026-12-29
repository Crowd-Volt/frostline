/* A service of iOS that has no business on the internet finds no server's name (launcher.c names_of_nobody, service_table.py ONLINE): DisplayHost gives it
 * DNSSD_UDS_PATH with a place where nobody answers. iOS's own name client looks at that variable only in a program that issetugid() says has changed its
 * user, which none here has, and goes to the phone's name service otherwise (READ in libsystem_dnssd of 26.5, MEASURED: Apple's servers were asked all the
 * same). So in such a service, and for that library alone, the question is answered with yes; everybody else in the program gets the true answer. On iOS 27
 * that library shares its table with all the others: there its own way to the function is turned (shared_slots.h). */
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <sys/mman.h>
#include "../linux-ui-observer/shared_slots.h"

#define FROSTLINE_NAMES_OF_NOBODY "/private/tmp/com.apple.dnssd.none"

static int frostline_names_changed_user(void) { return 1; }

static unsigned frostline_names_in(const struct mach_header *image, const void *asked) {
    static const char *const segments[] = {"__DATA_CONST", "__AUTH_CONST", "__DATA"}, *const sections[] = {"__got", "__auth_got", "__la_symbol_ptr"};
    uintptr_t page = (uintptr_t)sysconf(_SC_PAGESIZE);
    unsigned changed = 0;
    for (unsigned s = 0; s < 9; s++) {
        unsigned long size = 0;
        const void **slot = (const void **)(void *)getsectiondata((const struct mach_header_64 *)(const void *)image, segments[s / 3], sections[s % 3], &size);
        for (unsigned long i = 0; slot && i < size / sizeof(*slot); i++) {
            if (slot[i] != asked || mprotect((void *)((uintptr_t)&slot[i] & ~(page - 1)), page, PROT_READ | PROT_WRITE)) continue;
            slot[i] = (const void *)(uintptr_t)frostline_names_changed_user;
            changed++;
        }
    }
    return changed;
}

static void frostline_names_init(void) {
    const char *path = getenv("DNSSD_UDS_PATH");
    if (!path || strcmp(path, FROSTLINE_NAMES_OF_NOBODY)) return;
    const void *asked = dlsym(RTLD_DEFAULT, "issetugid");
    unsigned changed = 0;
    for (uint32_t i = 0; asked && !changed && i < _dyld_image_count(); i++) {
        const struct mach_header *image = _dyld_get_image_header(i);
        const char *name = fl_image_install_name(image);
        if (name && !strcmp(name, "/usr/lib/system/libsystem_dnssd.dylib")) changed = frostline_names_in(image, asked) + (unsigned)fl_stubs_rebind(image, _dyld_get_image_vmaddr_slide(i), asked, (const void *)(uintptr_t)frostline_names_changed_user);
    }
    if (!changed) fprintf(stderr, "frostline-names-of-nobody: this runtime's name client is not the one it knows; the service may find a server's name\n");
}
