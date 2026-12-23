/* fl_symbol_names.h: the spoken names of system symbols that were asked for already, for each language.
 *
 * A look at the screen asks every element for its label. For a system symbol without a label of its own Apple's
 * AXSSAccessibilityDescriptionForSymbolName reads two text files of its framework from the disk, again for each symbol and each look,
 * although the answer hangs on nothing but the symbol's name and the language. The table keeps the answers of this process.
 *
 * The lock is never held while Apple's function runs: find, ask, keep are three steps, and of two threads that asked for the same name at
 * the same time the first answer stays. An entry never changes and is never freed. A table that is full keeps what it has.
 * User: symbol_names.m. Host test: canon/stack/runner/tests/test_symbol_names.py. */
#ifndef FL_SYMBOL_NAMES_H
#define FL_SYMBOL_NAMES_H
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { FL_NAMES = 2000, FL_NAME_ROWS = 256 };

struct fl_name {
    struct fl_name *next;
    const void *answer; /* NULL: Apple's function gave nothing */
    size_t split;       /* names: the language, a zero byte, then the symbol */
    char names[];
};
static struct fl_name *fl_name_rows[FL_NAME_ROWS];
static unsigned fl_names;
static pthread_mutex_t fl_name_lock = PTHREAD_MUTEX_INITIALIZER;

static inline struct fl_name **fl_name_row(const char *language, const char *symbol) {
    uint32_t h = 2166136261u;
    for (const char *p = language; *p; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    for (const char *p = symbol; *p; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    return &fl_name_rows[h % FL_NAME_ROWS];
}

static inline const struct fl_name *fl_name_in(const struct fl_name *n, const char *language, const char *symbol) {
    while (n && (strcmp(n->names, language) || strcmp(n->names + n->split, symbol))) n = n->next;
    return n;
}

/* The entry of SYMBOL in LANGUAGE, NULL when it was not asked for yet. */
static inline const struct fl_name *fl_name_find(const char *language, const char *symbol) {
    pthread_mutex_lock(&fl_name_lock);
    const struct fl_name *n = fl_name_in(*fl_name_row(language, symbol), language, symbol);
    pthread_mutex_unlock(&fl_name_lock);
    return n;
}

/* Keeps ANSWER (the caller has a reference to spare for it). 0: it is not kept, because the table is full, memory is short, or another
 * thread was first; the reference is still the caller's. */
static inline int fl_name_keep(const char *language, const char *symbol, const void *answer) {
    size_t split = strlen(language) + 1, rest = strlen(symbol) + 1;
    struct fl_name *n = malloc(sizeof *n + split + rest), **row = fl_name_row(language, symbol);
    if (!n) return 0;
    n->answer = answer;
    n->split = split;
    memcpy(n->names, language, split);
    memcpy(n->names + split, symbol, rest);
    pthread_mutex_lock(&fl_name_lock);
    int kept = fl_names < FL_NAMES && !fl_name_in(*row, language, symbol);
    if (kept) {
        n->next = *row;
        *row = n;
        fl_names++;
    }
    pthread_mutex_unlock(&fl_name_lock);
    if (!kept) free(n);
    return kept;
}
#endif
