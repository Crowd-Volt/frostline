"""Host tests (ASan/UBSan, with mutation checks) for the reader of an image's pointer names (runtime/linux-ui-observer/indirect_names.h) and the two
functions that change pointers by it, cut from their sources as they are: image_added in gl_texture_limit.m and fl_sd_rebind in
runtime/app-runner/ax_lookup_cache.m. The images are made here, whole and damaged; the part under test ends where the memory ends, so a read past it
is caught. On a phone only: that an app with a damaged library starts."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
HEADER = RUNTIME / 'linux-ui-observer/indirect_names.h'
TEXTURES = (RUNTIME / 'linux-ui-observer/gl_texture_limit.m').read_text()
SEARCHD = (RUNTIME / 'app-runner/ax_lookup_cache.m').read_text()

# The Mach-O structures the two files use (names and layout: the format's own).
LOADER = r"""
#pragma once
#include <stdint.h>
struct mach_header { uint32_t magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags; };
struct mach_header_64 { uint32_t magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
struct segment_command_64 { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize; uint32_t maxprot, initprot, nsects, flags; };
struct section_64 { char sectname[16], segname[16]; uint64_t addr, size; uint32_t offset, align, reloff, nreloc, flags, reserved1, reserved2, reserved3; };
struct symtab_command { uint32_t cmd, cmdsize, symoff, nsyms, stroff, strsize; };
struct dysymtab_command { uint32_t cmd, cmdsize, before[12], indirectsymoff, nindirectsyms, after[4]; };
struct dylib_command { uint32_t cmd, cmdsize; struct { union { uint32_t offset; } name; uint32_t rest[3]; } dylib; };
#define MH_MAGIC_64 0xfeedfacfu
#define LC_LOAD_WEAK_DYLIB 0x80000018u
#define LC_REEXPORT_DYLIB 0x8000001fu
#define LC_LOAD_UPWARD_DYLIB 0x80000023u
enum { LC_SYMTAB = 2, LC_DYSYMTAB = 11, LC_LOAD_DYLIB = 12, LC_ID_DYLIB = 13, LC_SEGMENT_64 = 25, SECTION_TYPE = 0xff, S_NON_LAZY_SYMBOL_POINTERS = 6, S_LAZY_SYMBOL_POINTERS = 7, S_SYMBOL_STUBS = 8 };
#define MH_DYLIB_IN_CACHE 0x80000000u
#define INDIRECT_SYMBOL_LOCAL 0x80000000u
#define INDIRECT_SYMBOL_ABS 0x40000000u
#define SEG_LINKEDIT "__LINKEDIT"
#define SEG_DATA "__DATA"
"""
NLIST = r"""
#include <stdint.h>
struct nlist_64 { union { uint32_t n_strx; } n_un; uint8_t n_type, n_sect; uint16_t n_desc; uint64_t n_value; };
"""
PROGRAM = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>
#include "fl_image_name.h"
#include "indirect_names.h"
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "shared_slots.h"
static void fl_glTexImage2D(void) {}
static void fl_glTexSubImage2D(void) {}
static void fl_glDeleteTextures(void) {}
static void *real_teximage, *real_subimage, *real_delete;
static atomic_int g_rebound;
@TEXTURES@
@SEARCHD@
/* names IMAGE LAST ENTRIES SECTION_START SLOTS ENTRY...: an image with these entries, whose table LAST is at the end of the memory */
static const char strings[] = "\0_glTexImage2D\0_malloc\0_glDeleteTextures\0_g";   /* the last one has no end */
enum { TEXIMAGE = 1, MALLOC = 15, DELETE = 23, SHORT = 41, NO_NAME = 0, OUTSIDE = 44 };
static const uint32_t offsets[] = {TEXIMAGE, MALLOC, DELETE, NO_NAME, OUTSIDE, SHORT};
static uint32_t library(char *p, uint32_t kind, const char *name) {
    struct dylib_command *d = (void *)p; d->cmd = kind; d->cmdsize = (uint32_t)(sizeof *d + strlen(name) + 8) / 8 * 8; d->dylib.name.offset = sizeof *d;
    strcpy(p + sizeof *d, name); return d->cmdsize;
}
int main(int c, char **v) {
    _Static_assert(sizeof strings == OUTSIDE, "the string table ends with its zero cut off below");
    char last = v[2][0]; uint32_t entries = (uint32_t)atoi(v[3]), start = (uint32_t)atoi(v[4]), slots = (uint32_t)atoi(v[5]);
    size_t head = 1024, sizes[3] = {entries * 4, sizeof offsets / 4 * sizeof(struct nlist_64), sizeof strings - 1}, at[3], end = head + slots * 8;
    const char *order = last == 'e' ? "sne" : last == 'n' ? "esn" : "ens";
    for (int i = 0; i < 3; i++) { int k = order[i] == 'e' ? 0 : order[i] == 'n' ? 1 : 2; end = (end + 7) / 8 * 8; at[k] = end; end += sizes[k]; }
    char *memory = calloc(1, end);
    struct mach_header_64 *mh = (void *)memory; char *p = (char *)(mh + 1);
    struct segment_command_64 *data = (void *)p; data->cmd = LC_SEGMENT_64; data->cmdsize = sizeof *data + sizeof(struct section_64); data->nsects = 1; strcpy(data->segname, "__DATA_CONST");
    struct section_64 *section = (void *)(data + 1); section->addr = head; section->size = slots * 8; section->flags = S_NON_LAZY_SYMBOL_POINTERS; section->reserved1 = start; p += data->cmdsize;
    struct segment_command_64 *linkedit = (void *)p; linkedit->cmd = LC_SEGMENT_64; linkedit->cmdsize = sizeof *linkedit; strcpy(linkedit->segname, SEG_LINKEDIT);
    linkedit->vmaddr = 4096; linkedit->fileoff = 4096; p += linkedit->cmdsize;
    struct symtab_command *st = (void *)p; *st = (struct symtab_command){LC_SYMTAB, sizeof *st, (uint32_t)at[1], sizeof offsets / 4, (uint32_t)at[2], sizeof strings - 1}; p += sizeof *st;
    struct dysymtab_command *dst = (void *)p; dst->cmd = LC_DYSYMTAB; dst->cmdsize = sizeof *dst; dst->indirectsymoff = (uint32_t)at[0]; dst->nindirectsyms = entries;
    mh->magic = MH_MAGIC_64; mh->ncmds = v[1][0] == 'c' ? 3 : 4;      /* 'cut' is without its last table */
    p += sizeof *dst;
    if (v[1][0] == 'i' || v[1][0] == 'a') {   /* a library of iOS or of an app; after the comma what it links */
        p += library(p, LC_ID_DYLIB, v[1][0] == 'i' ? "/System/Library/Frameworks/One.framework/One" : "@rpath/One.framework/One");
        p += library(p, v[1][3] == 'w' ? LC_LOAD_WEAK_DYLIB : LC_LOAD_DYLIB, v[1][3] == '-' ? "/usr/lib/libSystem.B.dylib" : "/System/Library/Frameworks/OpenGLES.framework/OpenGLES");
        mh->ncmds += 2;
    }
    mh->sizeofcmds = (uint32_t)(p - (char *)(mh + 1));
    for (uint32_t i = 0; i < entries; i++) ((uint32_t *)(memory + at[0]))[i] = (uint32_t)strtoul(v[6 + i], 0, 0);
    for (size_t i = 0; i < sizeof offsets / 4; i++) ((struct nlist_64 *)(memory + at[1]))[i].n_un.n_strx = offsets[i];
    memcpy(memory + at[2], strings, sizeof strings - 1);
    void **pointer = (void **)(memory + head), *want = dlsym(RTLD_DEFAULT, "malloc"), *real = 0; int mine;
    for (uint32_t i = 0; i < slots; i++) pointer[i] = want;
    image_added((void *)mh, (intptr_t)memory);
    fl_sd_rebind(mh, (intptr_t)memory, "malloc", &mine, &real);
    for (uint32_t i = 0; i < slots; i++) putchar(pointer[i] == want ? '.' : pointer[i] == (void *)fl_glTexImage2D ? 'I' : pointer[i] == (void *)fl_glDeleteTextures ? 'D' : pointer[i] == &mine ? 'm' : '?');
    putchar('\n'); free(memory);
    return c < 6;
}
"""
IMAGE, MALLOC, DELETE, NO_NAME, OUTSIDE, SHORT, LOCAL, ABS = 0, 1, 2, 3, 4, 5, 1 << 31, 1 << 30
# (what it is, image, table at the end of the memory, entries, the section's first entry, pointers, what they are afterwards)
CASES = [
    ('whole', 'whole', 'entries', [IMAGE, MALLOC, LOCAL, DELETE, ABS, LOCAL | ABS], 0, 6, 'Im.D..'),
    ('a section further on', 'whole', 'entries', [IMAGE, MALLOC, DELETE], 1, 2, 'mD'),
    ('an index past the end of the symbols', 'whole', 'names', [IMAGE, 6, 1 << 29, DELETE], 0, 4, 'I..D'),
    ('a symbol without a name', 'whole', 'strings', [NO_NAME, MALLOC], 0, 2, '.m'),
    ('a name that starts past the end of the strings', 'whole', 'strings', [OUTSIDE, MALLOC], 0, 2, '.m'),
    ('a last name without an end', 'whole', 'strings', [SHORT, MALLOC], 0, 2, '.m'),
    ('fewer entries than pointers', 'whole', 'entries', [IMAGE, MALLOC], 0, 6, 'Im....'),
    ('a section that starts past the entries', 'whole', 'entries', [IMAGE], 9, 2, '..'),
    ('no entries', 'whole', 'entries', [], 0, 2, '..'),
    ('no table of entries', 'cut', 'entries', [IMAGE], 0, 1, '.'),
    ('a library of iOS that links OpenGLES', 'io,gl', 'entries', [IMAGE, MALLOC, DELETE], 0, 3, 'ImD'),
    ('a library of iOS that links it weakly', 'io,weak', 'entries', [IMAGE, MALLOC, DELETE], 0, 3, 'ImD'),
    ('a library of iOS without it is not looked through', 'io,-', 'entries', [IMAGE, MALLOC, DELETE], 0, 3, '.m.'),
    ('a library of an app without it', 'ap,-', 'entries', [IMAGE, MALLOC, DELETE], 0, 3, 'ImD'),
]
# Each check of the header, and what the header is without it.
CHECKS = [
    ('at >= names->entry_count', '0'),
    ('symbol >= names->symbol_count', '0'),
    ('symbol & (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS) || symbol >= names->symbol_count', '(symbol & ~(INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS)) >= names->symbol_count'),
    ('offset >= names->string_bytes', '0'),
    ('length <= room', '(room || 1)'),
    (' || !dst ||', ' || 0 ||'),
]


def cut(source: str, first: str, last: str) -> str:
    """the lines from the one that starts with `first` to the end of the function that starts with `last`"""
    found = re.search(rf'^(?={re.escape(first)}).*?^{re.escape(last)}.*?^}}', source, re.S | re.M)
    assert found, f'{first} is not in the source'
    return found[0]


class IndirectNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cc = shutil.which('clang') or shutil.which('cc')
        if not cls.cc:
            raise unittest.SkipTest('no C compiler')
        scratch = tempfile.TemporaryDirectory(prefix='indirect-names-')
        cls.addClassCleanup(scratch.cleanup)
        cls.dir = Path(scratch.name)
        (cls.dir / 'mach-o').mkdir()
        (cls.dir / 'mach-o/loader.h').write_text(LOADER)
        (cls.dir / 'mach-o/nlist.h').write_text(NLIST)
        program = PROGRAM.replace('@TEXTURES@', cut(TEXTURES, 'struct rebind {', 'static void image_added('))
        (cls.dir / 'names.c').write_text(program.replace('@SEARCHD@', cut(SEARCHD, 'static int fl_sd_rebind(', 'static int fl_sd_rebind(')))

    def build(self, name: str, header: str) -> Path:
        folder = self.dir / name
        folder.mkdir()
        (folder / 'indirect_names.h').write_text(header)
        flags = ['-g', '-Wall', '-Wextra', '-Werror', '-Wno-pointer-arith', '-fsanitize=address,undefined', '-fno-sanitize-recover']
        subprocess.run([self.cc, *flags, '-I', folder, '-I', self.dir, '-I', HEADER.parent, self.dir / 'names.c', '-o', folder / 'names'], check=True)
        return folder / 'names'

    def run_case(self, program: Path, case: tuple) -> tuple[int, str, str]:
        _, image, last, entries, start, slots, _ = case
        done = subprocess.run([program, image, last, *map(str, [len(entries), start, slots, *entries])], capture_output=True, text=True, check=False)
        return done.returncode, done.stdout.strip(), done.stderr

    def test_only_pointers_with_a_name_are_changed_and_nothing_is_read_past_a_table(self):
        program = self.build('whole', HEADER.read_text())
        for case in CASES:
            with self.subTest(case[0]):
                code, pointers, said = self.run_case(program, case)
                self.assertEqual((code, pointers), (0, case[-1]), said[-2000:])

    def test_every_check_is_needed(self):
        text = HEADER.read_text()
        for number, (check, without) in enumerate(CHECKS):
            with self.subTest(check):
                self.assertEqual(text.count(check), 1)
                program = self.build(f'without-{number}', text.replace(check, without))
                self.assertTrue(any(self.run_case(program, case)[:2] != (0, case[-1]) for case in CASES), 'no case notices')


if __name__ == '__main__':
    unittest.main()
