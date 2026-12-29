// lab 3 0213 (observer, app child): Swift concurrency deadlines in this host's Mach time units.
//
// libswift_Concurrency's dispatch executor turns an absolute Task.sleep / Clock.sleep deadline (seconds + nanoseconds on the
// continuous or suspending clock) into Mach ticks with a hard-coded Apple-silicon timebase, ticks = ns * 3 / 125, and hands the
// result to dispatch_after_f or dispatch_source_set_timer (MEASURED, 23F77 libswift_Concurrency swift_dispatchEnqueueWithDeadline:
// the 0x0624dd2f1a9fbe77 reciprocal of 1000 and *3, no mach_timebase_info call; those two calls are the image's only uses of
// either function, both in that routine). Every Apple-silicon device and simulator has the 125/3 timebase, so this is exact
// there. Darling's Mach time is in nanoseconds (timebase 1/1; libdispatch, kevent timers and dispatch_after all agree,
// MEASURED p32 l3-721), so each deadline landed 1/41.7 of the way to now, in the past, and every Swift sleep returned at once
// (MEASURED CompatProbe swift.concurrency-observation: a 50 ms Task.sleep took 2.4-3.8 ms).
//
// When this process's timebase is not 125/3, libswift_Concurrency's two imports are rebound (its GOT slots holding those
// functions) to wrappers that convert an uptime or monotonic dispatch time from 125/3 ticks to this host's ticks. Wall-clock
// times (dispatch_walltime encoding), DISPATCH_TIME_NOW/FOREVER, intervals and leeways (nanoseconds) pass unchanged. Every
// other image's dispatch calls are untouched. Done at observer load, or when libswift_Concurrency is loaded (add-image).
//
// In iOS 27's prebuilt cache the library has no slots of its own (__got has size 0) and its stubs read slots that many libraries
// share. There the library's own two stubs are aimed at two slots of ours instead (stub_slot.h). Without that nothing was rebound:
// MEASURED on 27.2, a Task.sleep of 1 s took 0.01 to 0.2 s, and Settings, which sleeps in a loop, used 0.6 to 0.9 of a core.
//
// Linked into the observer, and into the two libraries that stand in for it where an app's code runs without one: under a UI test and in
// an extension (APP_CODE_PIECES in app-runner/run.py). An extension loads both: the first copy works (first_copy.h). A service of iOS has it in
// the one library of ours that it loads, which calls it (linux-uikit-mark/service_pauses.h, FL_SWIFT_DEADLINE_CALLED); that copy has no mark, or an
// extension's own would wait for one that nobody calls.
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <mach/mach_time.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "entry_patch.h"
#include "first_copy.h"
#include "fl_image_name.h"
#include "stub_slot.h"

static uint32_t fl_numer, fl_denom;
static atomic_int fl_done;
#ifdef FL_SWIFT_DEADLINE_CALLED
static int fl_first_copy(void) { return !dlsym(RTLD_DEFAULT, "frostline_swift_deadline_mark"); }   // a service inside a framework has the extension's
#define FL_AT_LOAD
#else
FL_FIRST_COPY(frostline_swift_deadline_mark)
#define FL_AT_LOAD __attribute__((constructor))
#endif
static void (*fl_real_set_timer)(dispatch_source_t, dispatch_time_t, uint64_t, uint64_t);
static void (*fl_real_after_f)(dispatch_time_t, dispatch_queue_t, void *, dispatch_function_t);

// a dispatch time from the Swift runtime's 125/3 ticks to this host's ticks (uptime: ticks; monotonic: ticks | 1<<63;
// wall: the top two bits set)
static dispatch_time_t fl_convert(dispatch_time_t t) {
    if (t == DISPATCH_TIME_NOW || t == DISPATCH_TIME_FOREVER || (t >> 62) == 3)
        return t;
    uint64_t flag = t & (1ULL << 63), ticks = t & ~(3ULL << 62);
    unsigned __int128 ns = (unsigned __int128)ticks * 125 / 3;                 // Apple ticks -> nanoseconds
    unsigned __int128 host = ns * fl_denom / fl_numer;                         // -> this host's ticks
    if (host >= (1ULL << 62))
        host = (1ULL << 62) - 1;
    return (dispatch_time_t)host | flag;
}

static void fl_set_timer(dispatch_source_t s, dispatch_time_t start, uint64_t interval, uint64_t leeway) {
    fl_real_set_timer(s, fl_convert(start), interval, leeway);
}

static void fl_after_f(dispatch_time_t when, dispatch_queue_t q, void *ctx, dispatch_function_t f) {
    fl_real_after_f(fl_convert(when), q, ctx, f);
}

// rewrite every pointer slot in the image's __got / __la_symbol_ptr sections that holds `from`
static int fl_rebind(const struct mach_header_64 *mh, intptr_t slide, void *from, void *to) {
    int n = 0;
    const struct load_command *lc = (const struct load_command *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const struct load_command *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64)
            continue;
        const struct segment_command_64 *sg = (const struct segment_command_64 *)lc;
        const struct section_64 *se = (const struct section_64 *)(sg + 1);
        for (uint32_t j = 0; j < sg->nsects; j++, se++) {
            if (strncmp(se->sectname, "__got", 16) && strncmp(se->sectname, "__la_symbol_ptr", 16))
                continue;
            void **slot = (void **)(se->addr + slide);
            size_t count = se->size / sizeof(void *);
            for (size_t k = 0; k < count; k++) {
                if (slot[k] != from)
                    continue;
                uintptr_t page = (uintptr_t)&slot[k] & ~(uintptr_t)(getpagesize() - 1);
                if (mprotect((void *)page, getpagesize(), PROT_READ | PROT_WRITE) == 0) {
                    slot[k] = to;
                    mprotect((void *)page, getpagesize(), PROT_READ);
                    n++;
                }
            }
        }
    }
    return n;
}

// two slots of ours, in a page that an adrp at pc reaches (4 GiB either way)
static void **fl_slots_near(uint64_t pc) {
    static void **slots;
    size_t page = (size_t)getpagesize();
    for (int64_t step = 1; !slots && step < 63; step++)
        for (int64_t side = -1; !slots && side <= 1; side += 2) {
            uint64_t want = (pc & ~(uint64_t)(page - 1)) + (uint64_t)(side * step * (64 << 20));
            void *got = mmap((void *)want, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
            uint32_t words[2];
            if (got == MAP_FAILED)
                continue;
            if (fl_stub_aim(words, pc, (uint64_t)got))
                slots = got;
            else
                munmap(got, page);
        }
    return slots;
}

// aim the image's stubs whose slot holds `from` at the slot `mine`, which holds `to`
static int fl_restub(const struct mach_header_64 *mh, intptr_t slide, void *from, void *to, int mine) {
    int n = 0;
    const struct section_64 *se = getsectbynamefromheader_64(mh, SEG_TEXT, "__stubs");
    if (!se || se->reserved2 != 12)
        return 0;
    uint32_t *stub = (uint32_t *)(se->addr + slide), *end = (uint32_t *)(se->addr + slide + se->size);
    for (; stub + 3 <= end; stub += 3) {
        uint64_t slot = fl_stub_slot(stub, (uint64_t)stub);
        void **slots;
        uint32_t words[2];
        if (!slot || *(void **)slot != from || !(slots = fl_slots_near((uint64_t)stub)))
            continue;
        slots[mine] = to;
        uintptr_t page = (uintptr_t)getpagesize(), low = (uintptr_t)stub & ~(page - 1), high = ((uintptr_t)(stub + 3) + page - 1) & ~(page - 1);
        if (!fl_stub_aim(words, (uint64_t)stub, (uint64_t)&slots[mine]) || mprotect((void *)low, high - low, PROT_READ | PROT_WRITE | PROT_EXEC))
            continue;
        FL_ENTRY_STORE32(stub, FL_ENTRY_B_SELF);   // a thread that arrives now waits here for the two words
        FL_ENTRY_FLUSH(stub, 4);
        FL_ENTRY_STORE32(stub + 1, words[1]);
        FL_ENTRY_FLUSH(stub + 1, 4);
        FL_ENTRY_STORE32(stub, words[0]);
        FL_ENTRY_FLUSH(stub, 4);
        mprotect((void *)low, high - low, PROT_READ | PROT_EXEC);
        n++;
    }
    return n;
}

static void fl_try(const struct mach_header *mh, intptr_t slide, const char *name) {
    if (atomic_exchange(&fl_done, 1))
        return;
    int a = fl_rebind((const struct mach_header_64 *)mh, slide, (void *)fl_real_set_timer, (void *)fl_set_timer);
    int b = fl_rebind((const struct mach_header_64 *)mh, slide, (void *)fl_real_after_f, (void *)fl_after_f);
    int c = a ? 0 : fl_restub((const struct mach_header_64 *)mh, slide, (void *)fl_real_set_timer, (void *)fl_set_timer, 0);
    int d = b ? 0 : fl_restub((const struct mach_header_64 *)mh, slide, (void *)fl_real_after_f, (void *)fl_after_f, 1);
    fprintf(stderr, "frostline-swift-deadline timebase=%u/%u (runtime assumes 125/3) rebound set_timer=%d after_f=%d stubs=%d+%d in %s%s\n",
            fl_numer, fl_denom, a, b, c, d, name, a + c && b + d ? "" : ": NOT REBOUND, every Swift sleep returns at once");
}

static void fl_image_added(const struct mach_header *mh, intptr_t slide) {
    const char *name = fl_image_install_name(mh);   // an app's own copy carries @rpath/libswift_Concurrency.dylib
    if (!name || strcmp(fl_image_leaf(name), "libswift_Concurrency.dylib") || atomic_load(&fl_done)) return;
    fl_try(mh, slide, name);
}

FL_AT_LOAD static void frostline_swift_deadline_install(void) {
    mach_timebase_info_data_t tb;
    if (!fl_first_copy())
        return;
    if (mach_timebase_info(&tb) != KERN_SUCCESS || !tb.numer || !tb.denom || (uint64_t)tb.numer * 3 == (uint64_t)tb.denom * 125)
        return;   // Apple's timebase: the runtime's conversion is exact
    fl_numer = tb.numer; fl_denom = tb.denom;
    fl_real_set_timer = dlsym(RTLD_DEFAULT, "dispatch_source_set_timer");
    fl_real_after_f = dlsym(RTLD_DEFAULT, "dispatch_after_f");
    if (!fl_real_set_timer || !fl_real_after_f)
        return;
    _dyld_register_func_for_add_image(fl_image_added);   // called at once for every image already loaded
}
