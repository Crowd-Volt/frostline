"""A little of <mach-o/loader.h>, and libraries made in memory, for host tests of the parts that rewrite a library's imported functions.

``LOADER_H`` has the structures and numbers with Apple's own layout. ``LIBRARY_C`` makes such a library: ``own`` has a table of its own (every
library of iOS 26), ``shared`` has none and its stubs read a table that all libraries share (Apple's cache of iOS 27). Needs stub_slot.h before it."""

LOADER_H = '''#pragma once
#include <stdint.h>
enum { MH_MAGIC_64 = 0xfeedfacf, LC_SEGMENT_64 = 0x19, SECTION_TYPE = 0xff, S_NON_LAZY_SYMBOL_POINTERS = 6, S_LAZY_SYMBOL_POINTERS = 7, S_SYMBOL_STUBS = 8 };
#define MH_DYLIB_IN_CACHE 0x80000000u
struct mach_header { uint32_t magic; int cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags; };
struct mach_header_64 { uint32_t magic; int cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
struct segment_command_64 { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize; int maxprot, initprot; uint32_t nsects, flags; };
struct section_64 { char sectname[16], segname[16]; uint64_t addr, size; uint32_t offset, align, reloff, nreloc, flags, reserved1, reserved2, reserved3; };
'''

LIBRARY_C = r'''
struct library { struct mach_header_64 head; struct segment_command_64 text; struct section_64 stubs; struct segment_command_64 data; struct section_64 got; };
/* count stubs at CODE, each reading its entry of TABLE; the addresses in the load commands are SLIDE below the real ones, as dyld leaves them */
static void library_make(struct library *l, int own, uint32_t flags, uint32_t *code, void **table, int count, intptr_t slide) {
    memset(l, 0, sizeof *l);
    l->head = (struct mach_header_64){.magic = MH_MAGIC_64, .ncmds = 2, .sizeofcmds = sizeof *l - sizeof l->head, .flags = flags};
    l->text = (struct segment_command_64){.cmd = LC_SEGMENT_64, .cmdsize = sizeof l->text + sizeof l->stubs, .segname = "__TEXT", .nsects = 1};
    l->stubs = (struct section_64){.sectname = "__stubs", .segname = "__TEXT", .addr = (uint64_t)(uintptr_t)code - (uint64_t)slide, .size = (uint64_t)count * 12,
                                   .flags = 0x80000400u | S_SYMBOL_STUBS, .reserved2 = 12};
    l->data = (struct segment_command_64){.cmd = LC_SEGMENT_64, .cmdsize = sizeof l->data + sizeof l->got, .segname = "__DATA_CONST", .nsects = 1};
    l->got = (struct section_64){.sectname = "__got", .segname = "__DATA_CONST", .addr = (uint64_t)(uintptr_t)table - (uint64_t)slide,
                                 .size = (uint64_t)count * 8, .flags = own ? S_NON_LAZY_SYMBOL_POINTERS : 0};
    for (int i = 0; i < count; i++) {
        code[3 * i + 2] = FL_STUB_BR_X16;
        if (!fl_stub_aim(&code[3 * i], (uint64_t)(uintptr_t)&code[3 * i], (uint64_t)(uintptr_t)&table[i])) abort();
    }
}
/* the entry a library's stub number I reads now */
__attribute__((unused)) static void **library_reads(uint32_t *code, int i) { return (void **)(uintptr_t)fl_stub_slot(&code[3 * i], (uint64_t)(uintptr_t)&code[3 * i]); }
'''
