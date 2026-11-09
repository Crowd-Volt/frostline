// lab 2 C56: "does this hosted process run UIKit?" from the process itself, for DisplayHost's C18 rule (display.c
// uis_process_maps_uikit). DisplayHost inserts /bin/LinuxUIKitMark.dylib into every job it spawns. dyld calls the add-image
// callback for every image already loaded and every later one (shared-cache images and dlopen()ed bundles included); when
// UIKitCore is added, this writes the empty file /.frostline-uikit/<pid> (the prefix root inside the vchroot) once.
// /proc/<pid>/maps cannot see UIKitCore once the shared dyld cache is admitted (lab 4 L4-0110: the image is a range of the
// cache file), so the maps test alone answered "no UIKit" for every process. Generic: nothing names a process. No output, no
// other effect; if the directory is missing the open fails and nothing happens.
#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static volatile int frostline_uikit_marked;

static void frostline_uikit_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (frostline_uikit_marked) return;
    Dl_info info;
    if (!dladdr(mh, &info) || !info.dli_fname || !strstr(info.dli_fname, "/UIKitCore.framework/UIKitCore")) return;
    frostline_uikit_marked = 1;
    char path[64];
    snprintf(path, sizeof(path), "/.frostline-uikit/%d", (int)getpid());
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd >= 0) close(fd);
}

__attribute__((constructor)) static void frostline_uikit_mark_init(void) {
    _dyld_register_func_for_add_image(frostline_uikit_image);
}
