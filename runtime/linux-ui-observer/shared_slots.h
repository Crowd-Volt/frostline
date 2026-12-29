/* shared_slots.h: sending the calls of iOS's own libraries elsewhere where those libraries share one table of imported functions.
 *
 * On iOS 26 each library has a table of its own (__got): an entry changed there sends that library's calls to us and nobody else's.
 * Apple's cache of iOS 27 keeps two tables for all of its libraries together. MEASURED 24B8117: 1789 libraries, 409 000 of 417 000 named
 * import stubs read one of the two, and getuid, which 108 libraries call, has one entry in each. A search through a library's own table
 * finds nothing there, so every part of ours that rewrites such entries did nothing on that iOS, and said so at most in a log.
 * 304 of them, UIKitCore, CFNetwork and Swift's own among them, do keep a few entries: __weak_got, C++'s new and delete. It says nothing about the rest.
 *
 *   fl_shared_rebind   the entry itself: from then on every library of the process that calls the function calls ours. For the parts that
 *                      went through every library anyway, and for a function only one library calls
 *   fl_stubs_rebind    one library alone: its stubs are aimed at an entry of ours (stub_slot.h), the shared one stays
 *
 * Both do nothing in a library with a table of its own, so nothing changes on iOS 26, and nothing in an app's own code anywhere.
 * An entry is changed only while it holds the function's own address. Called where the entries were rewritten before: while the library
 * is being added, or from a constructor.
 * Users: job_idle_end.h, job_identity.c, xpc_service_role.m, webkit_bridge.m, diag_hooks.m, ax_lookup_cache.m, rb_shadow_guard.m,
 * swift_deadline.m, gl_texture_limit.m, names_of_nobody.h. Host test: canon/stack/runner/tests/test_shared_slots.py. */
#ifndef FL_SHARED_SLOTS_H
#define FL_SHARED_SLOTS_H
#include <mach-o/loader.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "entry_patch.h"
#include "stub_slot.h"

/* the import stubs of a library that has no table of its own, up to *END; NULL for every other one */
__attribute__((unused)) static uint32_t *fl_shared_stubs(const struct mach_header *head, intptr_t slide, uint32_t **end) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)(const void *)head;
    if (!mh || mh->magic != MH_MAGIC_64 || !(mh->flags & MH_DYLIB_IN_CACHE)) return NULL;
    uint32_t *stubs = NULL;
    const struct load_command *lc = (const struct load_command *)(const void *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const struct load_command *)(const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *seg = (const struct segment_command_64 *)(const void *)lc;
        const struct section_64 *sec = (const struct section_64 *)(const void *)(seg + 1);
        for (uint32_t k = 0; k < seg->nsects; k++, sec++) {
            if ((sec->flags & SECTION_TYPE) == S_NON_LAZY_SYMBOL_POINTERS && sec->size && strncmp(sec->sectname, "__weak_got", sizeof sec->sectname)) return NULL;
            if ((sec->flags & SECTION_TYPE) != S_SYMBOL_STUBS || sec->reserved2 != 12) continue;
            stubs = (uint32_t *)(uintptr_t)(sec->addr + (uint64_t)slide);
            *end = stubs + sec->size / 12 * 3;
        }
    }
    return stubs;
}

/* The shared entries that this library's stubs read and that hold FROM[i] hold TO[i] afterwards (an empty FROM[i] is passed over).
 * Returns how many entries were changed: at most one for each function and table, whichever library comes first. */
__attribute__((unused)) static int fl_shared_rebind(const struct mach_header *mh, intptr_t slide, void *const *from, void *const *to, int count) {
    uint32_t *end = NULL, *stub = fl_shared_stubs(mh, slide, &end);
    uintptr_t page = (uintptr_t)getpagesize();
    int changed = 0;
    for (; stub && stub < end; stub += 3) {
        void **slot = (void **)(uintptr_t)fl_stub_slot(stub, (uint64_t)(uintptr_t)stub), *now = slot ? *slot : NULL;
        for (int i = 0; now && i < count; i++) {
            if (now != from[i]) continue;
            if (!mprotect((void *)((uintptr_t)slot & ~(page - 1)), page, PROT_READ | PROT_WRITE)) {
                __atomic_store_n(slot, to[i], __ATOMIC_RELEASE);
                changed++;
            }
            break;
        }
    }
    return changed;
}

/* an entry of ours that holds TO, in a page that an adrp at PC reaches (4 GiB either way) */
__attribute__((unused)) static void **fl_slot_near(uint64_t pc, void *to) {
    static void **slots;
    static size_t used;
    size_t page = (size_t)getpagesize();
    uint32_t words[2];
    for (size_t i = 0; i < used; i++)
        if (slots[i] == to && fl_stub_aim(words, pc, (uint64_t)(uintptr_t)&slots[i])) return &slots[i];
    if (!slots || used == page / sizeof(void *) || !fl_stub_aim(words, pc, (uint64_t)(uintptr_t)&slots[used])) {
        void **found = NULL;
        for (int64_t step = 1; !found && step < 63; step++)
            for (int64_t side = -1; !found && side <= 1; side += 2) {
                uint64_t want = (pc & ~(uint64_t)(page - 1)) + (uint64_t)(side * step * (64 << 20));
                void *got = mmap((void *)(uintptr_t)want, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
                if (got == MAP_FAILED) continue;
                if (fl_stub_aim(words, pc, (uint64_t)(uintptr_t)got)) found = (void **)got;
                else munmap(got, page);
            }
        if (!found) return NULL;
        slots = found;
        used = 0;
    }
    slots[used] = to;
    return &slots[used++];
}

/* This library's calls of FROM go to TO, nobody else's. Returns how many of its stubs were aimed (one for each function it imports). */
__attribute__((unused)) static int fl_stubs_rebind(const struct mach_header *mh, intptr_t slide, const void *from, const void *to) {
    uint32_t *end = NULL, *stub = from ? fl_shared_stubs(mh, slide, &end) : NULL;
    uintptr_t page = (uintptr_t)getpagesize();
    int changed = 0;
    for (; stub && stub < end; stub += 3) {
        void **slot = (void **)(uintptr_t)fl_stub_slot(stub, (uint64_t)(uintptr_t)stub), **mine;
        uint32_t words[2];
        if (!slot || *slot != from || !(mine = fl_slot_near((uint64_t)(uintptr_t)stub, (void *)(uintptr_t)to))) continue;
        uintptr_t low = (uintptr_t)stub & ~(page - 1), high = ((uintptr_t)(stub + 3) + page - 1) & ~(page - 1);
        if (!fl_stub_aim(words, (uint64_t)(uintptr_t)stub, (uint64_t)(uintptr_t)mine) ||
            mprotect((void *)low, high - low, PROT_READ | PROT_WRITE | PROT_EXEC)) continue;
        FL_ENTRY_STORE32(stub, FL_ENTRY_B_SELF);   /* a thread that arrives now waits here for the two words */
        FL_ENTRY_FLUSH(stub, 4);
        FL_ENTRY_STORE32(stub + 1, words[1]);
        FL_ENTRY_FLUSH(stub + 1, 4);
        FL_ENTRY_STORE32(stub, words[0]);
        FL_ENTRY_FLUSH(stub, 4);
        mprotect((void *)low, high - low, PROT_READ | PROT_EXEC);
        changed++;
    }
    return changed;
}
#endif
