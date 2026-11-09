// lab 2 share sheet (L2-SS-0005): crash diagnostics for provider-spawned daemons (DisplayHost LINUX_DISPLAY_DAEMONS).
//
// Diagnostic only, opt-in (run.py --daemon-diag): DisplayHost inserts /bin/LinuxDaemonDiag.dylib into every daemon it spawns.
// os_log is disabled under Frostline (OS_ACTIVITY_MODE), so a daemon that aborts (libxpc API misuse, an uncaught NSException,
// a Swift fatalError, abort_with_reason) leaves no reason anywhere. On SIGABRT this writes to the daemon's stderr
// (frames/<tag>.stderr): the backtrace with image+symbol per frame, and every loaded image's __DATA,__crash_info
// (crashreporter_annotations_t message / message2 / signature, where libxpc, CoreFoundation and Swift put the abort reason),
// then re-raises with the previous disposition. Nothing changes until a fatal signal. Generic: nothing names a daemon.
#include <dlfcn.h>
#include <fcntl.h>
#include <execinfo.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>

struct frostline_crash_info { uint64_t version, message, signature_string, backtrace, message2, thread, dialog_mode, abort_cause; };
static struct sigaction frostline_dd_prev[32];

static void frostline_dd_out(const char *s) { write(2, s, strlen(s)); }

// Each image's load address and path, one line per image, in /frames/images-<pid>.txt (the prefix frames directory inside the
// vchroot), so a native fault's pc/lr in frames/<tag>.stderr can be symbolized after the daemon is gone.
static int frostline_dd_images_fd = -1;
static void frostline_dd_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (frostline_dd_images_fd < 0) return;
    Dl_info di; char line[1200];
    if (!dladdr(mh, &di) || !di.dli_fname) return;
    int n = snprintf(line, sizeof line, "%p %s\n", (void *)mh, di.dli_fname);
    if (n > 0) write(frostline_dd_images_fd, line, (size_t)(n < (int)sizeof line ? n : (int)sizeof line - 1));
}

static void frostline_dd_crash_info(void) {
    uint32_t n = _dyld_image_count();
    char line[1400];
    for (uint32_t i = 0; i < n; i++) {
        const struct mach_header_64 *mh = (const struct mach_header_64 *)_dyld_get_image_header(i);
        if (!mh) continue;
        unsigned long size = 0;
        const char *segs[] = {"__DATA", "__DATA_DIRTY", "__AUTH"};
        for (unsigned s = 0; s < 3; s++) {
            struct frostline_crash_info *ci = (struct frostline_crash_info *)getsectiondata(mh, segs[s], "__crash_info", &size);
            if (!ci || size < 5 * sizeof(uint64_t)) continue;
            const char *name = _dyld_get_image_name(i); const char *b = name ? strrchr(name, '/') : NULL;
            const char *fields[] = {(const char *)(uintptr_t)ci->message, (const char *)(uintptr_t)ci->message2, (const char *)(uintptr_t)ci->signature_string};
            const char *labels[] = {"message", "message2", "signature"};
            for (unsigned f = 0; f < 3; f++) {
                if (!fields[f] || !fields[f][0]) continue;
                snprintf(line, sizeof line, "frostline-daemon-diag crash-info image=%s %s=%.1200s\n", b ? b + 1 : "?", labels[f], fields[f]);
                frostline_dd_out(line);
            }
        }
    }
}

static void frostline_dd_handler(int sig, siginfo_t *si, void *uc) {
    (void)si; (void)uc;
    char line[640];
    snprintf(line, sizeof line, "frostline-daemon-diag signal=%d pid=%d thread=%p\n", sig, getpid(), (void *)pthread_self());
    frostline_dd_out(line);
    void *bt[64]; int n = backtrace(bt, 64);
    for (int i = 0; i < n; i++) {
        Dl_info di; memset(&di, 0, sizeof di);
        if (dladdr(bt[i], &di) && di.dli_fname) {
            const char *b = strrchr(di.dli_fname, '/');
            snprintf(line, sizeof line, "frostline-daemon-diag #%02d %p %s+0x%lx %s+0x%lx\n", i, bt[i], b ? b + 1 : di.dli_fname,
                     (unsigned long)((char *)bt[i] - (char *)di.dli_fbase), di.dli_sname ? di.dli_sname : "?",
                     di.dli_saddr ? (unsigned long)((char *)bt[i] - (char *)di.dli_saddr) : 0UL);
        } else snprintf(line, sizeof line, "frostline-daemon-diag #%02d %p ?\n", i, bt[i]);
        frostline_dd_out(line);
    }
    frostline_dd_crash_info();
    sigaction(sig, &frostline_dd_prev[sig], NULL);
    raise(sig);
}

__attribute__((constructor)) static void frostline_dd_ctor(void) {
    int sigs[] = {SIGABRT};
    for (unsigned i = 0; i < sizeof sigs / sizeof sigs[0]; i++) {
        struct sigaction sa; memset(&sa, 0, sizeof sa); sa.sa_sigaction = frostline_dd_handler; sa.sa_flags = SA_SIGINFO | SA_RESETHAND;
        sigaction(sigs[i], &sa, &frostline_dd_prev[sigs[i]]);
    }
    char path[64]; snprintf(path, sizeof path, "/frames/images-%d.txt", getpid());
    frostline_dd_images_fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
    _dyld_register_func_for_add_image(frostline_dd_image);
    char line[256]; snprintf(line, sizeof line, "frostline-daemon-diag installed pid=%d images=%s\n", getpid(), frostline_dd_images_fd >= 0 ? path : "(none)");
    frostline_dd_out(line);
}
