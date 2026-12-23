#import <dlfcn.h>
#import <mach-o/dyld.h>
#import <os/log.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/mman.h>
#import <unistd.h>
#include "entry_patch.h"
#include "first_copy.h"
#include "fl_log_objects.h"

/*
 * Every os_log subsystem and category has a log object of its own, also while the system log is off (fl_log_objects.h says why).
 *
 * Mechanism: a 16-byte branch at the entry of os_log_create (entry_patch.h), for every caller in the process: the app, Swift's OSLog and
 * Logger, the frameworks. Apple's function runs first, through a trampoline; only its answer OS_LOG_DISABLED is replaced, so with the log
 * on (frostline up --app-logs) every object is Apple's. The site is the exported symbol, so no offset of one iOS version is kept: the
 * four displaced instructions must be of the kinds a function's frame is made with, which run the same at another address.
 * Linked into the observer (the app), FrostlineHostedTree (the app under a UI test, view services) and FrostlineXPCServiceRole
 * (an app's extensions, extensionkitservice, hosted framework services). An extension loads the last two: the first copy works
 * (first_copy.h).
 * Kill-switch: FROSTLINE_LOG_OBJECTS=0. One stderr line when the function looks different and is left alone.
 */

typedef void *(*CreateFn)(const char *subsystem, const char *category);   // os_log_t: plain pointers here, nothing counts references
static CreateFn g_real;
FL_FIRST_COPY(frostline_log_objects_mark)

static void say(const char *s) { (void)write(STDERR_FILENO, s, strlen(s)); }

static void *create(const char *subsystem, const char *category) {
    void *log = g_real(subsystem, category);
    if (log != (void *)&_os_log_disabled) return log;
    void *own = fl_log_object(log, subsystem, category);
    return own ? own : log;
}

/* stp x, x, [sp, #n] with or without `!`; sub sp, sp, #n; add x29, sp, #n; pacibsp: nothing here depends on its address */
static int movable(uint32_t word) {
    return (word & 0xff4003e0u) == 0xa90003e0u || (word & 0xff8003ffu) == 0xd10003ffu || (word & 0xff8003ffu) == 0x910003fdu || word == 0xd503237fu;
}

__attribute__((constructor))
static void frostline_log_objects_init(void) {
    const char *v = getenv("FROSTLINE_LOG_OBJECTS");
    if ((v && !strcmp(v, "0")) || !fl_first_copy()) return;
    uint32_t *site = dlsym(RTLD_DEFAULT, "os_log_create");
    for (int i = 0; i < 4; i++)
        if (!site || !movable(site[i])) { say("frostline-log-objects off: os_log_create has another entry\n"); return; }
    size_t page = (size_t)getpagesize();
    uint32_t *tramp = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (tramp == MAP_FAILED) { say("frostline-log-objects off: no trampoline\n"); return; }
    memcpy(tramp, site, 16);
    fl_entry_write(tramp + 4, (uint64_t)(site + 4));
    uintptr_t at = (uintptr_t)site & ~(page - 1), end = (uintptr_t)site + 16;
    if (mprotect(tramp, page, PROT_READ | PROT_EXEC) || mprotect((void *)at, end - at, PROT_READ | PROT_WRITE | PROT_EXEC)) {
        munmap(tramp, page);
        say("frostline-log-objects off: no page to write\n");
        return;
    }
    FL_ENTRY_FLUSH(tramp, 32);
    g_real = (CreateFn)tramp;
    fl_entry_write(site, (uint64_t)create);
    if (mprotect((void *)at, end - at, PROT_READ | PROT_EXEC)) say("frostline-log-objects: code page left writable\n");
}
