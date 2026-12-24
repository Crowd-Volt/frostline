/* indirect_names.h: which function each symbol pointer of a loaded image stands for.
 *
 * A symbol-pointer section has one entry per pointer in the image's indirect symbol table: an index into the symbol table, whose entry
 * is an offset into the string table. dyld binds from other data and never follows this chain, so an image runs although it is damaged,
 * and stripping does damage it: llvm-strip 18 and 19 drop Swift symbols that the table still names (`-S -T`, `-x -T`). Each step is
 * checked here, and a pointer whose chain breaks has no name.
 * Used by gl_texture_limit.m and app-runner/ax_lookup_cache.m. Host test: canon/stack/runner/tests/test_indirect_names.py. */
#ifndef FL_INDIRECT_NAMES_H
#define FL_INDIRECT_NAMES_H
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <stdint.h>
#include <string.h>

struct fl_names {
    const uint32_t *entries; const struct nlist_64 *symbols; const char *strings;
    uint32_t entry_count, symbol_count, string_bytes;
};

/* the tables of the image at mh; 0 when it has none */
static inline int fl_names_of(const struct mach_header_64 *mh, intptr_t slide, struct fl_names *names) {
    const struct segment_command_64 *linkedit = 0; const struct symtab_command *st = 0; const struct dysymtab_command *dst = 0;
    const uint8_t *p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)p)->segname, SEG_LINKEDIT)) linkedit = (const struct segment_command_64 *)p;
        else if (lc->cmd == LC_SYMTAB) st = (const struct symtab_command *)p;
        else if (lc->cmd == LC_DYSYMTAB) dst = (const struct dysymtab_command *)p;
    }
    if (!linkedit || !st || !dst || !dst->nindirectsyms) return 0;
    uintptr_t base = (uintptr_t)slide + linkedit->vmaddr - linkedit->fileoff;
    *names = (struct fl_names){(const uint32_t *)(base + dst->indirectsymoff), (const struct nlist_64 *)(base + st->symoff), (const char *)(base + st->stroff),
                               dst->nindirectsyms, st->nsyms, st->strsize};
    return 1;
}

/* the name that entry `at` leads to, with *room bytes of the string table from there on, or 0 when it leads to none */
static inline const char *fl_name_at(const struct fl_names *names, uint64_t at, uint32_t *room) {
    if (at >= names->entry_count) return 0;
    uint32_t symbol = names->entries[at];
    if (symbol & (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS) || symbol >= names->symbol_count) return 0;
    uint32_t offset = names->symbols[symbol].n_un.n_strx;
    if (!offset || offset >= names->string_bytes) return 0;
    *room = names->string_bytes - offset;
    return names->strings + offset;
}

/* whether a name from fl_name_at is `want`, without a read past the string table when its last name has no end */
static inline int fl_name_is(const char *name, uint32_t room, const char *want) {
    size_t length = strlen(want) + 1;
    return length <= room && !memcmp(name, want, length);
}
#endif
