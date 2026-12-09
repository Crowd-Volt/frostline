/* entry_patch.h: replace a function's 16 entry bytes with `ldr x16, #8; br x16; .quad to` in place (arm64).
 *
 * A 64-bit store-release must be 8-byte aligned: unaligned, it is an alignment fault (SIGBUS; MEASURED on a lab, exit
 * 135, metal-batch-11: IOSurfaceClientIsInUse sits at 4 mod 8). Aligned site: the literal first, then both branch words in
 * one store, so a concurrent caller never sees a half-written entry. Site at 4 mod 8: the first word becomes `b .` (a
 * caller arriving meanwhile waits there), then the branch word and the literal, then the first word becomes the ldr.
 * Either way a caller already past the first word while the patch is written would run a mixed entry: patch when the
 * image is added (process start), before anything calls the function. The ldr's literal may sit at 4 mod 8: a plain
 * unaligned load of normal memory is allowed (only the atomics fault). The caller makes the page writable and flushes
 * nothing else; FL_ENTRY_FLUSH flushes the instruction cache of what is written here.
 * Users: gl_clip_edge.m, vmc_qos_guard.m. Host test: canon/stack/runner/tests/test_vmc_qos_guard.py (store order, alignment, words). */
#ifndef FL_ENTRY_PATCH_H
#define FL_ENTRY_PATCH_H
#include <stdint.h>
#include <string.h>

#ifndef FL_ENTRY_STORE64
#define FL_ENTRY_STORE64(p, v) __atomic_store_n((uint64_t *)(p), (uint64_t)(v), __ATOMIC_RELEASE)
#endif
#ifndef FL_ENTRY_STORE32
#define FL_ENTRY_STORE32(p, v) __atomic_store_n((uint32_t *)(p), (uint32_t)(v), __ATOMIC_RELEASE)
#endif
#ifndef FL_ENTRY_FLUSH
#include <libkern/OSCacheControl.h>
#define FL_ENTRY_FLUSH(p, n) sys_icache_invalidate((void *)(p), (n))
#endif

enum { FL_ENTRY_LDR_X16_8 = 0x58000050u, FL_ENTRY_BR_X16 = 0xd61f0200u, FL_ENTRY_B_SELF = 0x14000000u };

static inline void fl_entry_write(uint32_t *site, uint64_t to) {
    if (((uintptr_t)site & 7) == 0) {
        memcpy(site + 2, &to, 8);
        FL_ENTRY_STORE64(site, ((uint64_t)FL_ENTRY_BR_X16 << 32) | FL_ENTRY_LDR_X16_8);
        FL_ENTRY_FLUSH(site, 16);
        return;
    }
    FL_ENTRY_STORE32(site, FL_ENTRY_B_SELF);
    FL_ENTRY_FLUSH(site, 4);
    memcpy(site + 2, &to, 8);
    FL_ENTRY_STORE32(site + 1, FL_ENTRY_BR_X16);
    FL_ENTRY_FLUSH(site, 16);
    FL_ENTRY_STORE32(site, FL_ENTRY_LDR_X16_8);
    FL_ENTRY_FLUSH(site, 4);
}
#endif
