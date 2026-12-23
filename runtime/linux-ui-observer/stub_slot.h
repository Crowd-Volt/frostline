/* stub_slot.h: the import stubs of a library that lives in a prebuilt shared cache (arm64).
 *
 * A stub is `adrp x16, page; ldr x16, [x16, #at]; br x16`. In a cache built by iOS 27's tools the library has no import slots of
 * its own (__got has size 0): the slot belongs to the whole cache, and 158 libraries of 27.2 read the one of
 * dispatch_source_set_timer. To send one library's calls elsewhere, its stub is aimed at another slot; the shared one stays.
 * Used by swift_deadline.m. Host test: canon/stack/runner/tests/test_swift_deadline.py. */
#ifndef FL_STUB_SLOT_H
#define FL_STUB_SLOT_H
#include <stdint.h>

enum { FL_STUB_ADRP_X16 = 0x90000010u, FL_STUB_LDR_X16_X16 = 0xf9400210u, FL_STUB_BR_X16 = 0xd61f0200u };

/* the address of the slot that the stub at pc reads, or 0 when these three words are no such stub */
static inline uint64_t fl_stub_slot(const uint32_t w[3], uint64_t pc) {
    if ((w[0] & 0x9f00001fu) != FL_STUB_ADRP_X16 || (w[1] & 0xffc003ffu) != FL_STUB_LDR_X16_X16 || w[2] != FL_STUB_BR_X16) return 0;
    int64_t pages = (int64_t)((uint64_t)((w[0] >> 5 & 0x7ffffu) << 2 | (w[0] >> 29 & 3u)) << 43) >> 43;   /* 21 bits, signed */
    return (pc & ~0xfffull) + (uint64_t)(pages * 4096) + (uint64_t)(w[1] >> 10 & 0xfffu) * 8;
}

/* the first two words of a stub at pc that reads slot; 0 when slot is further away than an adrp reaches (4 GiB) or not aligned */
static inline int fl_stub_aim(uint32_t w[2], uint64_t pc, uint64_t slot) {
    int64_t pages = (int64_t)((slot & ~0xfffull) - (pc & ~0xfffull)) / 4096;
    if ((slot & 7) || pages < -(1 << 20) || pages >= (1 << 20)) return 0;
    w[0] = FL_STUB_ADRP_X16 | ((uint32_t)pages & 3u) << 29 | ((uint32_t)(pages >> 2) & 0x7ffffu) << 5;
    w[1] = FL_STUB_LDR_X16_X16 | (uint32_t)((slot & 0xfff) / 8) << 10;
    return 1;
}
#endif
