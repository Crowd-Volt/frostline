/* iosurface_ledger.h: which processes hold an IOSurface on com.apple.IOSurface.Remote (iosurface_remote.c, DisplayHost).
 *
 * Every surface keeps one row per process that holds it: the process's pid and how many server references its connections
 * have on the surface (a create or lookup adds one, a release or the connection going away takes them back). The calls that
 * read or change a surface's use counts (15/16 use count +/-, 17 in use, 22/23 category use count +/-, 24/25 in use for a
 * category / for any other category) are answered only for a process with a row. Before this, any connection could change
 * or read the counts of any surface id it named (metal-batch-15).
 *
 * Plain C, no Apple headers: runtime/arm-display/tests/test_iosurface_ledger.py builds it with the host cc. Server queue only
 * (no locking here). */
#ifndef IOSURFACE_LEDGER_H
#define IOSURFACE_LEDGER_H
#include <stdint.h>
#include <stdlib.h>

/* the methods that touch use counts: holders only */
static inline int iosl_holder_method(uint64_t m) { return m == 15 || m == 16 || m == 17 || (m >= 22 && m <= 25); }

struct iosl_holder { int pid; uint32_t refs; };
struct iosl_holders { struct iosl_holder *row; unsigned n, cap; };

static inline struct iosl_holder *iosl_find(const struct iosl_holders *h, int pid) {
    for (unsigned i = 0; h && pid > 0 && i < h->n; i++) if (h->row[i].pid == pid) return &h->row[i];
    return NULL;
}
static inline int iosl_holds(const struct iosl_holders *h, int pid) {
    const struct iosl_holder *r = iosl_find(h, pid);
    return r && r->refs > 0;
}
/* pid's references on the surface change by delta (a release never takes more than the row has). Returns the pid's
 * references after the change, or -1 (nothing changed) for pid <= 0 or no memory for a new row. A row at 0 is removed. */
static inline long iosl_ref(struct iosl_holders *h, int pid, long delta) {
    if (!h || pid <= 0) return -1;
    struct iosl_holder *r = iosl_find(h, pid);
    if (!r) {
        if (delta <= 0) return 0;
        if (h->n == h->cap) {
            unsigned cap = h->cap ? h->cap * 2 : 2;
            struct iosl_holder *n = realloc(h->row, cap * sizeof *n);
            if (!n) return -1;
            h->row = n; h->cap = cap;
        }
        r = &h->row[h->n++];
        r->pid = pid; r->refs = 0;
    }
    long refs = (long)r->refs + delta;
    if (refs > (long)UINT32_MAX) refs = UINT32_MAX;
    if (refs <= 0) { *r = h->row[--h->n]; return 0; }
    r->refs = (uint32_t)refs;
    return refs;
}
static inline void iosl_free(struct iosl_holders *h) { if (h) { free(h->row); h->row = NULL; h->n = h->cap = 0; } }

#endif
