/* lab 3 v173/v174: when DisplayHost re-reads the glass hint files (glass_ca.c fg_load_hints). Pure C: no Darwin call, so the
 * decisions are unit-tested on the host (runtime/arm-display/tests/test_hint_cache.py).
 *
 * The sources are the app's file (HINTS in /Users/runner/tmp, else HINTS_OLD in /private/tmp) and the verified view-service files
 * (/Users/runner/tmp/frostline-glass-hints-vs-<pid>.txt). Every writer replaces a file by tmp + rename, or unlinks it.
 *
 * 1. Directory shortcut (v173). Each such change moves /Users/runner/tmp's mtime. While that mtime is unchanged, the last full
 *    check found the app's PRIMARY file (HINTS, in that directory; review M5: not "no app file", which a HINTS_OLD created
 *    outside it would never announce) and merged no service file (a service's liveness is not a directory change), and the
 *    last full check is under 1 s old (coarse timestamps can hide a second change inside one tick), the file lookups are
 *    skipped. FROSTLINE_GLASS_HINT_DIR_CACHE=0 turns the shortcut off.
 * 2. Re-parse decision (v174, review M5). The sources' signature now includes each file's identity (device, inode) besides
 *    mtime and size, so an atomic replacement with an equal mtime and size is re-read; and when the last source disappears the
 *    parsed hints are cleared (before, the last shapes stayed drawn). Both hold with the shortcut off too. */
#ifndef FROSTLINE_GLASS_HINT_CACHE_H
#define FROSTLINE_GLASS_HINT_CACHE_H
#include <stdint.h>
#include <string.h>

typedef struct { unsigned long mtime, ident; long size; int nvs; } fg_hint_sig;   /* folded over every source found */
typedef struct {
    int dir_cache;          /* 1: the directory shortcut is on */
    long dir_mtime_ns;      /* the directory's mtime at the last full check; -1 none */
    uint64_t full_ns;       /* when the last full check ran */
    int primary;            /* the last full check found the app's primary file */
    int nvs;                /* service files merged by the last full check */
    int loaded;             /* parsed hints are held */
    fg_hint_sig sig;        /* the sources they were parsed from */
} fg_hint_cache;

static inline void fg_hint_cache_init(fg_hint_cache *c, int dir_cache) {
    memset(c, 0, sizeof(*c)); c->dir_cache = dir_cache; c->dir_mtime_ns = -1;
}
/* Adds one source file's (mtime ns, size, device, inode) to a signature. */
static inline void fg_hint_sig_add(fg_hint_sig *s, unsigned long mtime_ns, long size, unsigned long dev, unsigned long ino) {
    s->mtime = s->mtime * 31u + mtime_ns; s->size += size; s->ident = (s->ident * 1000003u) ^ (ino * 131u + dev);
}
/* Step 1. dm = the directory's mtime in ns (< 0: stat failed). 1 = skip this check (nothing can have changed). */
static inline int fg_hint_dir_unchanged(fg_hint_cache *c, long dm, uint64_t now) {
    if (!c->dir_cache) return 0;
    if (dm >= 0 && dm == c->dir_mtime_ns && c->primary && !c->nvs && c->full_ns && now - c->full_ns < 1000000000ull) return 1;
    c->dir_mtime_ns = dm;
    return 0;
}
enum { FG_HINT_KEEP = 0, FG_HINT_CLEAR = 1, FG_HINT_PARSE = 2 };
/* Step 2, after the lookups. app: an app file was found; primary: it is HINTS; s: every source found (s->nvs services).
 * KEEP: the held hints are current. CLEAR: no source is left; drop the held hints. PARSE: read the sources, then
 * fg_hint_parsed(). */
static inline int fg_hint_decide(fg_hint_cache *c, uint64_t now, int app, int primary, const fg_hint_sig *s) {
    c->full_ns = now ? now : 1; c->primary = app && primary; c->nvs = s->nvs;
    if (!app && !s->nvs) {
        if (!c->loaded) return FG_HINT_KEEP;
        c->loaded = 0; memset(&c->sig, 0, sizeof(c->sig));
        return FG_HINT_CLEAR;
    }
    if (c->loaded && c->sig.mtime == s->mtime && c->sig.ident == s->ident && c->sig.size == s->size && c->sig.nvs == s->nvs)
        return FG_HINT_KEEP;
    return FG_HINT_PARSE;
}
static inline void fg_hint_parsed(fg_hint_cache *c, const fg_hint_sig *s) { c->sig = *s; c->loaded = 1; }
#endif
