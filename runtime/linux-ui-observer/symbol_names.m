#import <Foundation/Foundation.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <mach-o/nlist.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import "entry_patch.h"
#import "fl_symbol_names.h"

/*
 * A look at the screen does not read the names of system symbols from the disk again (fl_symbol_names.h says why).
 *
 * Mechanism: a branch at the entry of AXSSAccessibilityDescriptionForSymbolName(symbol, language) (entry_patch.h), the exported function
 * that SwiftUI, UIKit's accessibility bundle and Apple's apps ask. It reads two tables of its own framework and nothing of the app, so an
 * answer holds as long as the process lives; another language is another entry. Without a language it would hang on the process's
 * settings: that, and names longer than the buffers, go to Apple's function each time. The framework is loaded late, so the branch is
 * written when dyld adds the image, before anything can call it.
 * FROSTLINE_SYMBOL_NAMES=0 is off; =check asks Apple's function each time as well, answers with its words, and writes a line for every
 * answer that differs from the kept one.
 */

static const char framework[] = "/System/Library/PrivateFrameworks/AccessibilitySharedSupport.framework/AccessibilitySharedSupport";
typedef id (*DescribeFn)(NSString *symbol, NSString *language);
static void *g_real;
static BOOL g_check;

/* the text of VALUE when it is a string that fits and has no zero byte inside */
static BOOL text(id value, char *out, size_t room) {
    if (![value isKindOfClass:[NSString class]] || ![value getCString:out maxLength:room encoding:NSUTF8StringEncoding]) return NO;
    return strlen(out) == [value lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
}

static id describe(NSString *symbol, NSString *language) {
    char name[256], tongue[64];
    DescribeFn real = (DescribeFn)g_real;
    if (!text(symbol, name, sizeof name) || !text(language, tongue, sizeof tongue)) return real(symbol, language);
    const struct fl_name *known = fl_name_find(tongue, name);
    if (known && !g_check) return (__bridge id)known->answer;
    id answer = [real(symbol, language) copy];
    if (known) {
        id kept = (__bridge id)known->answer;
        if (answer != kept && ![answer isEqual:kept])
            fprintf(stderr, "frostline-symbol-names differs %s %s: kept %s, now %s\n", tongue, name, [kept description].UTF8String, [answer description].UTF8String);
        return answer;
    }
    const void *spare = answer ? CFBridgingRetain(answer) : NULL;
    if (!fl_name_keep(tongue, name, spare) && spare) CFRelease(spare);
    return answer;
}

/* The function in the framework's own symbol table, NULL in every other image. dyld is not asked for it: it would not name a function of
 * an image that is loaded for its caller alone. */
static void *in_framework(const struct mach_header_64 *header, intptr_t slide) {
    const struct load_command *c = (const void *)(header + 1);
    const struct symtab_command *table = NULL;
    const struct segment_command_64 *edit = NULL;
    const char *name = "";
    for (uint32_t i = 0; i < header->ncmds; i++, c = (const void *)((const char *)c + c->cmdsize)) {
        if (c->cmd == LC_ID_DYLIB) name = (const char *)c + ((const struct dylib_command *)c)->dylib.name.offset;
        else if (c->cmd == LC_SYMTAB) table = (const void *)c;
        else if (c->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)c)->segname, "__LINKEDIT")) edit = (const void *)c;
    }
    if (strcmp(name, framework) || !table || !edit) return NULL;
    const char *base = (const char *)(slide + (intptr_t)(edit->vmaddr - edit->fileoff)), *names = base + table->stroff;
    const struct nlist_64 *symbols = (const void *)(base + table->symoff);
    for (uint32_t i = 0; i < table->nsyms; i++)
        if ((symbols[i].n_type & (N_STAB | N_TYPE)) == N_SECT && !strcmp(names + symbols[i].n_un.n_strx, "_AXSSAccessibilityDescriptionForSymbolName"))
            return (void *)(slide + (intptr_t)symbols[i].n_value);
    return NULL;
}

static void added(const struct mach_header *header, intptr_t slide) {
    void *function = g_real || header->magic != MH_MAGIC_64 ? NULL : in_framework((const struct mach_header_64 *)header, slide);
    if (!function) return;
    const char *why = fl_entry_detour(function, (void *)describe, &g_real);
    if (why || g_check) fprintf(stderr, "frostline-symbol-names %s\n", why ?: "check");
}

__attribute__((constructor))
static void frostline_symbol_names_init(void) {
    const char *v = getenv("FROSTLINE_SYMBOL_NAMES");
    if (v && !strcmp(v, "0")) return;
    g_check = v && !strcmp(v, "check");
    _dyld_register_func_for_add_image(added);
}
