/* iosurface_ledger.h: which processes hold an IOSurface on com.apple.IOSurface.Remote (iosurface_remote.c, DisplayHost),
 * who may name a surface at all, the plain use count each holder has applied, and the read-only page that tells a holder
 * whether anything else uses it.
 *
 * Holders (metal-batch-15): every surface keeps one row per process that holds it: the process's pid and how many server
 * references its connections have on the surface (a create or lookup adds one, a release or the connection going away takes
 * them back).
 *
 * Who may name a surface (metal-16, DESIGN-iosurface-boundary.md). Apple's rule: a surface is found by its global id only
 * when it was made with kIOSurfaceIsGlobal; otherwise it reaches another process only as a mach port (IOSurfaceCreateMachPort
 * then IOSurfaceLookupFromMachPort, or an XPC object made from that port). Here:
 *  - lookup by id (method 2 with a LookupID): a process that already holds the surface, any process for a global surface,
 *    and DisplayHost itself, the compositor (CAShmemImageQueue hands its render server surface ids, as on iOS);
 *  - lookup by port (method 2 with a MachPort): whoever has the send right, which only a holder can make (method 14);
 *  - every other method that names a surface (4 and up: lock, state, values, port, use counts 15/16/17/22-25, the page
 *    IOSL_PAGE_METHOD, ...): holders only;
 *  - release (3) keeps its own rule in the server: a reference held on the releasing connection.
 * Before (metal-batch-15) only the use-count methods needed a holder, and any process could become one by looking up any id.
 *
 * Ledger: a row also keeps `applied`, the net plain use count its process has applied (15/16, synchronous or one-way), and
 * its category counts (22/23: category 0 moves the plain half like 15/16, any other category the shared high half). None
 * goes below that process's own 0 or above IOSL_APPLIED_MAX, and when the process's last reference goes the server takes
 * them all off the surface's count. That is the kernel's rule on iOS (use counts belong to the client that made them);
 * before, a count outlived the process that made it, and any process could lower or pin another's.
 *
 * Page (on by default in the app, runtime/linux-ui-observer/iosurface_oneway.m): the process that created a surface may map one
 * read-only page for it (method IOSL_PAGE_METHOD). Other holders keep round trips, so a count they add is applied before
 * their call returns, as before (a consumer's increment must be visible to the owner before the consumer says so). Its
 * `others` word says whether the surface is in use by anything except this process's own plain count: other processes' plain counts, or any category count (also this process's). The app keeps its own plain count
 * itself, sends 15/16 without waiting for a reply, and answers IsInUse as own > 0 || others. So the app sees its own
 * changes at once, and another process's once the server has applied them, as with round trips. At most IOSL_PAGES_MAX
 * pages per surface (in practice one: only its creator asks). `seq` moves with every write, so the app can show it sees the server's page itself.
 *
 * The use-count word: IOSurfaceClientIsInUse_Emulated is `word at client+0x10 != 0`; the plain count is its low 32 bits,
 * all non-zero categories are added to its high 32 bits, category 0 to the low half (MEASURED by disassembly, 23F77,
 * metal-batch-14). The emulated decrements (plain and per category) floor their own half at 0 (MEASURED, metal-batch-15).
 *
 * Plain C, no Apple headers: runtime/arm-display/tests/test_iosurface_ledger.py builds it with the host cc. The server's
 * structures are used on its queue only; the page words are atomics (the app reads them while the server writes). */
#ifndef IOSURFACE_LEDGER_H
#define IOSURFACE_LEDGER_H
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>

#define IOSL_PAGE_METHOD 100u
#define IOSL_PAGE_KEY "FrostlineUsePage"   /* reply key: the page, read-only shmem */
#define IOSL_PAGE_MAGIC 0x574f4c46u        /* "FLOW" */
#define IOSL_PAGES_MAX 8u                  /* pages of one surface (only its creator asks: a bound, not a budget) */
#define IOSL_ERR_NOT_CREATOR 0xe00002e2u   /* kIOReturnNotPermitted: the page refused because the asker did not create it */
#define IOSL_APPLIED_MAX 65536u            /* a process's plain count on one surface */
#define IOSL_ONEWAY_PER_SEC 10000u         /* one-way messages per connection per second; the rest are dropped */

/* the methods that name a surface and are not create/lookup (2) or release (3): holders only */
static inline int iosl_holder_method(uint64_t m) { return m >= 4; }

/* the only methods the server applies without a reply */
static inline int iosl_oneway_method(uint64_t m) { return m == 15 || m == 16; }

/* the page: magic and id are written once before it is shared; live goes 1 -> 0 when the holder's row goes (its last
 * reference, or the surface); others is the server's answer for this holder */
struct iosl_page {
    uint32_t magic;
    uint32_t id;
    _Atomic uint32_t live;
    _Atomic uint32_t others;
    _Atomic uint32_t seq;   /* +1 after every write: the app's proof that it sees the server's page, not a copy */
};

struct iosl_holder { int pid; uint32_t refs; uint32_t applied, cat0, cat; struct iosl_page *page; void *shmem; };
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
 * references after the change, or -1 (nothing changed) for pid <= 0 or no memory for a new row. A row at 0 is removed;
 * *gone (when given) gets it, so the caller can take its applied count off the surface and retire its page. */
static inline long iosl_ref(struct iosl_holders *h, int pid, long delta, struct iosl_holder *gone) {
    if (gone) *gone = (struct iosl_holder){0};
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
        *r = (struct iosl_holder){.pid = pid};
    }
    long refs = (long)r->refs + delta;
    if (refs > (long)UINT32_MAX) refs = UINT32_MAX;
    if (refs <= 0) {
        if (gone) *gone = *r;
        *r = h->row[--h->n];
        return 0;
    }
    r->refs = (uint32_t)refs;
    return refs;
}
/* lookup by id: a holder, anyone for a global surface, or DisplayHost (compositor: the caller's pid is the server's own) */
static inline int iosl_may_lookup_id(const struct iosl_holders *h, int pid, int global, int compositor) {
    return compositor || global || iosl_holds(h, pid);
}
/* the scene tap: whether a process other than `self` (DisplayHost) holds the surface. DisplayHost may look up any
 * id as the compositor (CAShmemImageQueue), so a surface only DisplayHost holds is one no guest process holds: its pixels
 * are never read into the scene stream (tiled instead). */
static inline int iosl_guest_held(const struct iosl_holders *h, int self) {
    for (unsigned i = 0; h && i < h->n; i++) if (h->row[i].pid > 0 && h->row[i].pid != self && h->row[i].refs > 0) return 1;
    return 0;
}
static inline void iosl_free(struct iosl_holders *h) { if (h) { free(h->row); h->row = NULL; h->n = h->cap = 0; } }

/* pid applies +1 or -1 to its plain count. 1 = applied (the caller changes the surface's count the same way), 0 = refused:
 * not a holder, below its own 0, or at the cap. */
static inline int iosl_apply(struct iosl_holders *h, int pid, int delta) {
    struct iosl_holder *r = iosl_find(h, pid);
    if (!r || !r->refs || (delta != 1 && delta != -1)) return 0;
    if (delta > 0) { if (r->applied >= IOSL_APPLIED_MAX) return 0; r->applied++; return 1; }
    if (!r->applied) return 0;
    r->applied--;
    return 1;
}

/* pid's category count changes by +1/-1 (category 0: the plain half, any other: the high half). One count for every non-zero
 * category is right because the emulated client keeps only the two halves (MEASURED 23F77: +-1<<32 for any category != 0;
 * 24/25 answer from those halves); a runtime that kept per-category counts would need one row count per category. 1 = applied, 0 = refused:
 * not a holder, below its own 0, or at the cap. */
static inline int iosl_cat_apply(struct iosl_holders *h, int pid, uint32_t category, int delta) {
    struct iosl_holder *r = iosl_find(h, pid);
    if (!r || !r->refs || (delta != 1 && delta != -1)) return 0;
    uint32_t *n = category ? &r->cat : &r->cat0;
    if (delta > 0) { if (*n >= IOSL_APPLIED_MAX) return 0; (*n)++; return 1; }
    if (!*n) return 0;
    (*n)--;
    return 1;
}

/* Server: whether pid may have a page of a surface made by `creator` (row: pid's, or NULL) */
static inline const char *iosl_page_refusal(int on, const struct iosl_holder *row, int pid, int creator, unsigned pages) {
    if (!on) return "off";
    if (!row || !row->refs) return "not a holder";
    if (pid != creator) return "not the creator";
    if (!row->page && pages >= IOSL_PAGES_MAX) return "pages full";
    return NULL;
}

/* in use by anything except `applied` of the plain count (word: the surface's use-count word, see above) */
static inline int iosl_others(uint64_t word, uint32_t applied) { return (uint32_t)word > applied || (word >> 32) != 0; }

static inline unsigned iosl_pages(const struct iosl_holders *h) {
    unsigned n = 0;
    for (unsigned i = 0; h && i < h->n; i++) n += h->row[i].page != NULL;
    return n;
}
/* every holder's page follows the word (after any change of the counts or of the holders) */
static inline void iosl_pages_update(const struct iosl_holders *h, uint64_t word) {
    for (unsigned i = 0; h && i < h->n; i++)
        if (h->row[i].page) {
            atomic_store(&h->row[i].page->others, iosl_others(word, h->row[i].applied) ? 1u : 0u);
            atomic_fetch_add(&h->row[i].page->seq, 1u);
        }
}
static inline void iosl_page_init(struct iosl_page *p, uint32_t id, int others) {
    p->magic = IOSL_PAGE_MAGIC;
    p->id = id;
    atomic_store(&p->others, others ? 1u : 0u);
    atomic_store(&p->seq, 0u);
    atomic_store(&p->live, 1u);
}
static inline void iosl_page_dead(struct iosl_page *p) { if (p) { atomic_store(&p->live, 0u); atomic_fetch_add(&p->seq, 1u); } }

/* App: the page's answer for surface id: 1 others use it, 0 nothing else does, -1 the page cannot answer (not a page,
 * another surface's, or the holder's row is gone). len = the mapped length. */
static inline int iosl_page_others(const struct iosl_page *p, unsigned long len, uint32_t id) {
    if (!p || len < sizeof *p || p->magic != IOSL_PAGE_MAGIC || !id || p->id != id) return -1;
    if (!atomic_load(&p->live)) return -1;
    return atomic_load(&p->others) ? 1 : 0;
}
/* App: IsInUse for a surface in one-way mode: its own plain count, or the page; -1 = the page is gone (ask the server) */
static inline int iosl_in_use(int64_t own, const struct iosl_page *p, unsigned long len, uint32_t id) {
    int o = iosl_page_others(p, len, id);
    if (o < 0) return -1;
    return own > 0 || o;
}
/* App: own plain count after +1/-1, the same floor and cap as the server's row */
static inline int64_t iosl_own_step(int64_t own, int delta) {
    if (delta > 0) return own < (int64_t)IOSL_APPLIED_MAX ? own + 1 : own;
    return own > 0 ? own - 1 : 0;
}

/* App: IOSurfaceClientSetBulkAttachments (23F77, MEASURED by disassembly, metal-batch-15) refuses a size above 0x84 with
 * kIOReturnBadArgument without sending; otherwise it sends method 20 and returns the reply's error, and the server never
 * served 20: kIOReturnUnsupported, MEASURED in 9000 of 9000 calls per run (metal-batch-14). Nothing else changes. */
#define IOSL_BULK_UNSUPPORTED 0xe00002c7u
#define IOSL_BULK_BAD_ARG 0xe00002bcu
#define IOSL_BULK_MAX_SIZE 0x84u
static inline uint32_t iosl_bulk_answer(uint64_t size) { return size > IOSL_BULK_MAX_SIZE ? IOSL_BULK_BAD_ARG : IOSL_BULK_UNSUPPORTED; }

/* App: the client object's own use-count word (client+0x10), as the genuine remote IOSurfaceClientIncrementUseCount /
 * DecrementUseCount keep it before they send (23F77, MEASURED by disassembly, metal-batch-15): +1 saturates the low half at
 * 0xffffffff; -1 at a low half of 0 changes nothing and sends nothing. IOSurfaceClientGetUseCount reads this word. Returns
 * 1 when the genuine function would send 15/16. */
static inline int iosl_local_step(uint64_t *word, int delta) {
    uint64_t old = __atomic_load_n(word, __ATOMIC_RELAXED), nw;
    do {
        uint32_t low = (uint32_t)old;
        if (delta > 0) low = low == UINT32_MAX ? low : low + 1;
        else if (!low) return 0;
        else low--;
        nw = (old & 0xffffffff00000000ull) | low;
    } while (!__atomic_compare_exchange_n(word, &old, nw, 1, __ATOMIC_SEQ_CST, __ATOMIC_RELAXED));
    return 1;
}

/* App: the byte an `adrp xN, page; ldrb wM, [xN, #imm]` pair at pc reads (the framework's "emulated" flag the client functions
 * test first), or 0 when the two words are not that pair */
static inline uintptr_t iosl_adrp_ldrb(const uint32_t *insn, uintptr_t pc) {
    uint32_t a = insn[0], l = insn[1];
    if ((a & 0x9f000000u) != 0x90000000u || (l & 0xffc00000u) != 0x39400000u || ((l >> 5) & 31u) != (a & 31u)) return 0;
    uint64_t imm = ((uint64_t)((a >> 5) & 0x7ffffu) << 2 | ((a >> 29) & 3u)) << 12;
    imm = (uint64_t)((int64_t)(imm << 31) >> 31);   /* 33-bit signed */
    return (pc & ~(uintptr_t)0xfff) + (uintptr_t)imm + ((l >> 10) & 0xfffu);
}
/* App: which copy installs. The observer's copy (helper_only 0) in the app; FrostlineWebKitBridge's copy (1) only in WebKit's
 * helpers (FROSTLINE_WK_SERVICE set), where no observer is loaded: WebContent plays <video>. */
static inline int iosl_role_ok(int helper_only, const char *wk_service) { return !helper_only || (wk_service && wk_service[0]); }

/* Server: one-way messages per connection in the current one-second window; 0 = drop this one */
struct iosl_flood { uint64_t start_ns; uint32_t n; };
static inline int iosl_flood_ok(struct iosl_flood *f, uint64_t now_ns) {
    if (!f) return 0;
    if (now_ns - f->start_ns >= 1000000000ull || now_ns < f->start_ns) { f->start_ns = now_ns; f->n = 0; }
    if (f->n >= IOSL_ONEWAY_PER_SEC) return 0;
    f->n++;
    return 1;
}

#endif
