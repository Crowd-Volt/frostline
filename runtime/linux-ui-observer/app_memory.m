/* app_memory.m: what the app has in memory, what of it nothing leads to any more, and who holds the rest (`frostline device memory`).
 *
 * On and off. Nothing here runs until somebody asks: no thread, no hook of the allocator, no memory. The host asks through the app's text channel
 * (text_input.m, "memory-..."), at any time, in the app that runs; the app needs no switch set at its start.
 *
 * One look. Take the allocator's locks, stop all other threads, let the allocator list its blocks, give the locks back, and follow every number that
 * could be a pointer into a block: from registers, stacks and all memory that can be written and lies in no block. What is never reached is lost. Then
 * the threads go on. While they stand there is no allocation, no lock and no Objective-C here; everything is written into memory taken before. A call
 * looks twice, half a second apart, and says of each lost block whether it was lost both times: what was on its way between two places is not.
 *
 * The app goes on in any case: a thread of ours that is not stopped lets the others go after LONGEST_MS, whatever became of the look.
 *
 * Five places where a pointer holds nobody, or a holder is no plain pointer: weak references and Swift's side tables, packed tables (NSCache), what is
 * attached to an object, finished work of libdispatch, other allocators (JavaScriptCore). Apple promises the layout of none of them: where a rule
 * needs one, we plant something of our own first and use the rule only if it finds that.
 *
 * Who made it. Between "memory-note" and "memory-end" the allocator tells us of each block it gives out, and we keep the calls that led there. */
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach/mach.h>
#include <malloc/malloc.h>
#include <objc/runtime.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/mman.h>

#include "linux_time.h"

NSString *fl_plain_name(const char *symbol);                   // cpu_profile.m: a Swift symbol as it was written
NSString *fl_function_name(uint64_t p, BOOL *apps);            // cpu_profile.m: the function that holds an address, and whether it is the app's

enum { BLOCKS = 6 << 20, REGIONS = 1 << 16, CUTS = 1 << 16, CLASSES = 1 << 18, PAGES = 1 << 20, LOST = 12000, EDGES = 60000, PAGE = 14 };
static const uint64_t REGISTER = 1ull << 62; // not an address: a register of thread (n >> 16)
enum { REACHED = 1, SIDE = 2, POOL = 4, WASLOST = 8, PACKED = 16, OWNED = 32 };
typedef struct {
    uint64_t at;
    uint32_t size, class;
} Block; // class: place in `classes`, 0 = none
typedef struct {
    uint64_t from, to;
    uint32_t prot, tag, share;
} Region;
typedef struct {
    uint32_t from, to, offset, into;
} Edge; // lost block, lost block, where in the first, how far into the second
typedef struct {
    uint64_t page;
    uint32_t first, last;
} Page;

extern const uintptr_t objc_debug_isa_class_mask;
extern const uint32_t objc_debug_autoreleasepoolpage_magic_offset, objc_debug_autoreleasepoolpage_next_offset,
    objc_debug_autoreleasepoolpage_begin_offset;

static Block *blocks, *spare;
static uint8_t *flag;
static uint32_t many, *todo, tops, nexts;
static uint64_t *ledBy;
static Region *region;
static int regions;
static struct {
    uint64_t from, to;
} *cut;
static int cuts;
static struct {
    uint64_t class;
    uint32_t n;
} *classAt;
static Page *pages;
static uint64_t lowest, highest;
static uint32_t *lost;
static uint32_t losts;
static Edge *edge;
static uint32_t edges;
static uint64_t *word0, *mark0;
static BOOL tooMany;
static struct {
    uint64_t at;
    uint32_t size;
    BOOL twice;
} *was;
static uint32_t wases;

static struct {
    void *at;
    size_t size;
    BOOL stays;
} mine[32]; // no place to start from: it is full of addresses
static int mines;
static void *take(size_t n, BOOL stays) {
    if (mines == 32) return NULL;
    void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return NULL;
    mine[mines].at = p;
    mine[mines].stays = stays;
    mine[mines++].size = n;
    return p;
}
static void giveBack(void) {
    int left = 0;
    for (int i = 0; i < mines; i++) {
        if (mine[i].stays) mine[left++] = mine[i];
        else munmap(mine[i].at, mine[i].size);
    }
    mines = left;
}

// The allocator's own list
static kern_return_t reader(task_t t, vm_address_t a, vm_size_t n, void **out) {
    *out = (void *)a;
    return KERN_SUCCESS;
}
static void addCut(uint64_t from, uint64_t to) {
    if (cuts < CUTS && to > from) {
        cut[cuts].from = from;
        cut[cuts++].to = to;
    } else if (cuts == CUTS)
        tooMany = YES;
}
static void record(task_t t, void *context, unsigned type, vm_range_t *r, unsigned n) {
    for (unsigned i = 0; i < n; i++) {
        if (type & MALLOC_PTR_IN_USE_RANGE_TYPE) {
            if (many < BLOCKS) {
                blocks[many].at = r[i].address;
                blocks[many].size = (uint32_t)MIN(r[i].size, UINT32_MAX);
                blocks[many++].class = 0;
            } else
                tooMany = YES;
        } else
            addCut(r[i].address, r[i].address + r[i].size);
    }
}
static void sortBlocks(void) { // by address, eight bits at a time; the memory for it is ours
    for (int shift = 0; shift < 48; shift += 8) {
        uint32_t n[257] = {0};
        for (uint32_t i = 0; i < many; i++) n[(blocks[i].at >> shift & 255) + 1]++;
        for (int i = 0; i < 256; i++) n[i + 1] += n[i];
        for (uint32_t i = 0; i < many; i++) spare[n[blocks[i].at >> shift & 255]++] = blocks[i];
        Block *x = blocks;
        blocks = spare;
        spare = x;
    }
}
static Page *pageOf(uint64_t p, BOOL make) {
    for (uint64_t h = (p * 0x9E3779B97F4A7C15ull) >> 44;; h++) {
        Page *x = &pages[h & (PAGES - 1)];
        if (x->page == p + 1) return x;
        if (!x->page) {
            if (make) x->page = p + 1;
            return make ? x : NULL;
        }
    }
}
static uint32_t used;
static void indexBlocks(void) {
    used = 0;
    for (uint32_t i = 0; i < many; i++)
        for (uint64_t p = blocks[i].at >> PAGE, e = (blocks[i].at + MAX(blocks[i].size, 1) - 1) >> PAGE; p <= e; p++) {
            Page *x = pageOf(p, YES);
            if (!x->last) {
                x->first = i;
                if (++used > PAGES * 3 / 4) {
                    tooMany = YES;
                    return;
                }
            }
            x->last = i + 1;
        }
    lowest = many ? blocks[0].at : 0;
    highest = many ? blocks[many - 1].at + blocks[many - 1].size : 0;
}
static inline uint32_t
blockAt(uint64_t w) { // the block this number points into, + 1; 0: none. Swift keeps marks in the highest and lowest bits of a pointer
    w &= 0x7fffffffffffull;
    if (w < lowest || w >= highest) return 0;
    Page *x = pageOf(w >> PAGE, NO);
    if (!x) return 0;
    uint32_t a = x->first, b = x->last;
    while (b - a > 1) {
        uint32_t m = (a + b) / 2;
        if (blocks[m].at <= w)
            a = m;
        else
            b = m;
    }
    return w >= blocks[a].at && w < blocks[a].at + blocks[a].size ? a + 1 : 0;
}

// A weak reference to an Objective-C object looks like any pointer; the runtime's table knows which variables are weak. Where the table lies is not
// promised by Apple, so a weak reference of our own must be found in it,
// or the answer says that weak references are not known (then a lost page that somebody looks at weakly is missed; nothing is invented)
enum { SLOTS = 1 << 19 };
static uint64_t *slot;
static uint32_t slots;
static __weak NSObject *probe;
static const uint64_t *tables;
static inline BOOL isWeak(uint64_t a) {
    for (uint64_t h = (a * 0x9E3779B97F4A7C15ull) >> 45;; h++) {
        uint64_t x = slot[h & (SLOTS - 1)];
        if (x == a) return YES;
        if (!x) return NO;
    }
}
static void addSlot(uint64_t a) {
    if (!a || slots > SLOTS * 3 / 4) return;
    for (uint64_t h = (a * 0x9E3779B97F4A7C15ull) >> 45;; h++) {
        uint64_t *x = &slot[h & (SLOTS - 1)];
        if (*x == a) return;
        if (!*x) {
            *x = a;
            slots++;
            return;
        }
    }
}
static BOOL whole(uint64_t p, uint64_t n) {
    uint32_t b = blockAt(p);
    return b && blocks[b - 1].at == p && n <= blocks[b - 1].size;
}
// Once the app goes on, what we read can be gone within HANDS_OFF_MS, and one block may be larger than we get through in that time. So whoever goes
// through a block asks again at every MB of it
static BOOL over(void);
static inline BOOL overAt(const void *p) { return !((uint64_t)p & ((1 << 20) - 1)) && over(); } // for a walk in steps of 1 or 8 bytes
static inline BOOL overNow(uint64_t turn) { return !(turn & 32767) && over(); }
static BOOL readWeak(
    void) {
        // 64 tables of 64 bytes: a lock, the counts, then {entries, how many, mask, farthest}. An entry: the object and up to four variables, or a
        // list of them; all addresses negated
    if (!tables) return NO;
    memset(slot, 0, SLOTS * 8);
    slots = 0;
    for (int i = 0; i < 64; i++) {
        const uint64_t *t = tables + i * 8 + 4;
        uint64_t e = t[0], mask = t[2];
        if (!e) continue;
        if (mask > 1 << 24 || !whole(e, (mask + 1) * 40)) return NO;
        for (uint64_t k = 0; k <= mask; k++) {
            if (overNow(k)) return NO;
            const uint64_t *w = (const uint64_t *)(e + k * 40);
            if (!w[0]) continue;
            if ((w[2] & 3) == 2) {
                if (w[3] > 1 << 24 || !whole(w[1], (w[3] + 1) * 8)) continue;
                for (uint64_t j = 0; j <= w[3] && !overNow(j); j++) addSlot(-((uint64_t *)w[1])[j]);
            } else
                for (int j = 1; j < 5; j++) addSlot(-w[j]);
        }
    }
    return isWeak((uint64_t)(void *)&probe);
}
static BOOL weakKnown;

// Following
// Whoever is reached is asked in the order of its being reached: so the way back from a block, from number to number (`ledBy`), is a shortest one
static inline void reach(uint32_t i, uint64_t by) {
    if (!(flag[i] & REACHED)) {
        flag[i] |= REACHED;
        ledBy[i] = by;
        todo[tops++] = i;
    }
}
static uint64_t sideOf(
    uint32_t
        i) {
            // a Swift object with weak references keeps the address of its side table in its count of references, shifted; that table's first word
            // leads back
    if (blocks[i].size < 16) return 0;
    uint64_t c = ((uint64_t *)blocks[i].at)[1];
    if (c >> 62 != 3) return 0;
    uint64_t s = (c & ((1ull << 62) - 1)) << 3;
    uint32_t b = blockAt(s);
    return b && blocks[b - 1].at == s && *(uint64_t *)s == blocks[i].at ? b : 0;
}
static uint64_t
endOf(uint32_t i) { // a page of an autorelease pool counts as far as it is filled: above that lie the numbers of objects let go long ago
    uint64_t a = blocks[i].at, e = a + blocks[i].size;
    if (!(flag[i] & POOL)) return e;
    uint64_t n = *(uint64_t *)(a + objc_debug_autoreleasepoolpage_next_offset);
    return n > a && n <= e ? n : e;
}
// What is attached to one object: 24 bytes each, the key, how it is held, the value. "Assign" (0) holds nobody; a place that is not in use has a key
// of ones and anything behind it
static inline uint64_t attachedAt(uint32_t i, uint32_t k) {
    const uint64_t *w = (const uint64_t *)(blocks[i].at + k * 24);
    return !w[0] || w[0] >= ~0ull << 13 || !(w[1] & 0xff) || w[1] > 0x1ffff ? 0 : w[2];
}
static void follow(void) {
    static uint32_t turn;
    while (nexts < tops) {
        if (!(++turn & 4095) && over()) {
            nexts = tops;
            return;
        }
        uint32_t i = todo[nexts++];
        if (flag[i] & OWNED) {
            for (uint32_t k = 0; k < blocks[i].size / 24 && !overNow(k); k++) {
                uint32_t b = blockAt(attachedAt(i, k));
                if (b) reach(b - 1, blocks[i].at + k * 24 + 16);
            }
            continue;
        }
        uint64_t *w = (uint64_t *)blocks[i].at, *e = (uint64_t *)(endOf(i) & ~7ull);
        if (flag[i] & SIDE) w++; // a weak reference holds the side table, not the object
        for (; w < e && !overAt(w); w++) {
            uint32_t b = blockAt(*w);
            if (b && !(flag[b - 1] & REACHED) && !(weakKnown && isWeak((uint64_t)w))) reach(b - 1, (uint64_t)w);
        }
        uint64_t s = sideOf(i);
        if (s) reach((uint32_t)s - 1, blocks[i].at + 8);
    }
}
static void from(uint64_t a, uint64_t e, uint64_t away) {
    for (uint64_t *w = (uint64_t *)((a + 7) & ~7ull); w + 1 <= (uint64_t *)e && !overAt(w); w++) {
        uint32_t b = blockAt(*w);
        if (b && !(flag[b - 1] & REACHED) && !(weakKnown && isWeak((uint64_t)w + away))) reach(b - 1, (uint64_t)w + away);
    }
}

enum { PIECE = 1 << 20, SMALL = 1 << 14 };
static uint8_t *piece;
static uint64_t unread;
static BOOL copied(uint64_t p, size_t n) {
    vm_size_t got = 0;
    return !vm_read_overwrite(mach_task_self(), p, n, (vm_address_t)piece, &got) && got == n;
}

// Associated objects lie in one table of the runtime, which a global leads to: followed like any other memory it holds whatever was ever attached to
// an object, and with it, by the way back that a layer has to its view, the object itself
// . An associated object is held if its owner is. Entries of 32 bytes: the owner's address negated, then where its associations lie. Not promised by
// Apple, so a pair of
// our own must be found in it (`ownersAt`), or the table is followed like all memory.
enum { ATTACHED = 0xfffffff0u };
static uint64_t ownersAt, ownersTable, ownersMany;
static uint32_t attached;
static void findOwners(void) {
    static NSObject *owner, *owned;
    static char key;
    if (ownersAt || owner) return;
    owner = [NSObject new];
    owned = [NSObject new];
    objc_setAssociatedObject(owner, &key, owned, OBJC_ASSOCIATION_RETAIN);
    uint64_t mark = -(uint64_t)(__bridge void *)owner;
    Dl_info d;
    if (!dladdr((void *)objc_setAssociatedObject, &d)) return;
    static const char *segments[] = {"__DATA", "__DATA_DIRTY", "__AUTH"};
    for (int k = 0; k < 3; k++) {
        unsigned long n = 0;
        const uint64_t *w = (const uint64_t *)getsegmentdata((const struct mach_header_64 *)d.dli_fbase, segments[k], &n);
        if (!w) continue;
        for (size_t i = 0; i + 1 < n / 8; i++) {
            uint64_t t = w[i], many1 = w[i + 1];
            if (!t || t & 15) continue;
            size_t z = malloc_size((void *)t);
            if (z < 64 || z > 1 << 28 || (uint32_t)many1 > z / 32) continue;
            for (uint64_t at = t; at < t + z; at += PIECE) {
                size_t m = MIN((uint64_t)PIECE, t + z - at);
                if (!copied(at, m)) break;
                for (size_t o = 0; o + 32 <= m; o += 32)
                    if (*(uint64_t *)(piece + o) == mark) {
                        ownersAt = (uint64_t)&w[i];
                        return;
                    }
            }
        }
    }
}
static void openOwners(void) { // before anything is followed: the table itself counts as seen, and nobody goes through it
    ownersTable = attached = 0;
    if (!ownersAt) return;
    uint64_t t = *(uint64_t *)ownersAt;
    uint32_t b = blockAt(t);
    if (!b || blocks[b - 1].at != t) return;
    ownersTable = t;
    ownersMany = blocks[b - 1].size / 32;
    flag[b - 1] |= REACHED | PACKED;
    ledBy[b - 1] = ownersAt;
    for (uint64_t i = 0; i < ownersMany && !overNow(i); i++) {
        const uint64_t *w = (const uint64_t *)(t + i * 32);
        uint32_t o = w[0] > 2 ? blockAt(w[1]) : 0;
        if (o && blocks[o - 1].at == w[1]) flag[o - 1] |= OWNED | PACKED;
    }
}
static BOOL goOwners(void) {
    if (!ownersTable) return NO;
    BOOL more = NO;
    for (uint64_t i = 0; i < ownersMany && !overNow(i); i++) {
        const uint64_t *w = (const uint64_t *)(ownersTable + i * 32);
        if (w[0] <= 2) continue;
        uint32_t b = blockAt(w[1]);
        if (!b || flag[b - 1] & REACHED) continue;
        uint64_t owner = -w[0];
        uint32_t o = blockAt(owner);
        if (o && !(flag[o - 1] & REACHED)) continue;
        reach(b - 1, o ? owner : (uint64_t)&w[1]);
        attached++;
        more = YES;
    }
    return more;
}

// NSCache keeps what it holds in a packed table: 33 bytes for each, so the addresses stand at any byte.
// So memory without a type that can be reached is read once more, at the seven places between the usual ones; as often as that finds something new
static uint32_t between;
static void packed(void) {
    uint64_t span = highest - lowest;
    if (!many) return;
    for (BOOL again = YES; again && !over();) {
        again = NO;
        for (uint32_t i = 0; i < many; i++) {
            if ((flag[i] & (REACHED | PACKED)) != REACHED || blocks[i].class || flag[i] & POOL || blocks[i].size < 16) continue;
            flag[i] |= PACKED;
            if (!(i & 1023) && over()) return;
            const uint64_t *w = (const uint64_t *)blocks[i].at, *e = w + blocks[i].size / 8 - 1;
            uint64_t x = *w;
            for (; w < e; w++) {
                if (overAt(w)) return;
                uint64_t y = w[1];
                if (!(x >> 8 | y << 8)) {
                    x = y;
                    continue;
                }
                for (int k = 8; k < 64; k += 8) {
                    uint64_t v = (x >> k | y << (64 - k)) & 0x7fffffffffffull;
                    if (v - lowest >= span) continue;
                    uint32_t b = blockAt(v);
                    if (b && !(flag[b - 1] & REACHED)) {
                                                reach(b - 1, (uint64_t)w + k / 8);
                        between++;
                        again = YES;
                    }
                }
                x = y;
            }
        }
        follow();
    }
}

// Memory that is not the allocator's is read through the system, piece by piece: a page that is there only by name (a file that became shorter) then
// gives an error and does not end the app
// Most of the memory that can be written never was: pages that are not there yet, and pages of a file as the file has them (the system's libraries).
// No address of a block can stand in those.
// Linux says for each page whether it is there, and whether it is still the file's. In shared memory a page counts when this app has touched it: to
// read one that nobody has touched would make it
// (JavaScriptCore keeps 512 MB of such for its compiled code: a look filled them).
enum { PIECES4K = 1 << 13 }; // 32 MB
static uint64_t *pagemap;
static int mapFile = -1;
static uint64_t skipped;
static void fromMemory(uint64_t p, uint64_t e);
static void fromWritten(uint64_t p, uint64_t e, BOOL shared) {
    if (mapFile < 0) {
        fromMemory(p, e);
        return;
    }
    for (uint64_t end; p < e && !over(); p = end) {
        uint64_t first = p >> 12;
        end = MIN(e, (first + PIECES4K) << 12);
        size_t n = ((end - 1) >> 12) - first + 1;
        if (pread(mapFile, pagemap, n * 8, first * 8) != (ssize_t)(n * 8)) {
            fromMemory(p, end);
            continue;
        }
        for (size_t i = 0, k; i < n; i = k) {
            BOOL own = pagemap[i] >> 62 && (shared || !(pagemap[i] >> 61 & 1));
            k = i + 1;
            while (k < n && (pagemap[k] >> 62 && (shared || !(pagemap[k] >> 61 & 1))) == own) k++;
            uint64_t f = MAX(p, (first + i) << 12), t = MIN(end, (first + k) << 12);
            if (own) {
                if (shared)
                    fromMemory(f, t);
                else
                    from(f, t, 0);
            } else
                skipped += t - f; // there and ours alone: read in place, nobody can take it away while all stand still
        }
    }
}
static void fromMemory(uint64_t p, uint64_t e) {
    for (; p < e && !over(); p += PIECE) {
        size_t n = MIN((uint64_t)PIECE, e - p);
        if (copied(p, n)) {
            from((uint64_t)piece, (uint64_t)piece + n, p - (uint64_t)piece);
            continue;
        }
        for (uint64_t q = p; q < p + n; q += SMALL) {
            size_t m = MIN((uint64_t)SMALL, p + n - q);
            if (copied(q, m))
                from((uint64_t)piece, (uint64_t)piece + m, q - (uint64_t)piece);
            else
                unread += m;
        }
    }
}

// libdispatch keeps the records of work that is done for the next piece of work, 64 bytes each, with the address of the old block still in them. An
// object that comes to lie at that address later would look held
//. A finished record is one of two things, and we go by neither unless it shows itself here; whatever is not proved finished counts:
// - given back: the first word, which says what is to be done with it, is 0. Believed only if a piece of work of our own showed both, something before
// and 0 after (`zeroIsDone`);
// - kept by a thread for its next one: a chain from the thread's own memory, in which each record says how many are left, down to 1 without a gap. A
// record of work that waits has its priority in that place.
enum { WORK = 32 << 20 };
static uint64_t workAt;
static BOOL zeroIsDone, workSeen;
static uint64_t workFrom;
static uint32_t kept;
static double doneMs = -1;
static uint8_t *workKept;
static int source;
static void nothing(void *x) {}
static struct {
    thread_t port;
    uint64_t low, top, self;
} stack[4096];
static int stacks;
static void findWork(void) {
    enum { MANY = 1500 };
    static int mark;
    static uint64_t at[MANY];
    if (workAt) return;
    double a = host_ms();
    uint64_t *r = (uint64_t *)piece;
    int n = 0;
    dispatch_queue_t q = dispatch_queue_create("frostline.memory", NULL);
    dispatch_suspend(q);
    for (int i = 0; i < MANY; i++)
        dispatch_async_f(q, &mark, nothing); // more than a thread keeps (1024): what is over it gives back, and we see how that looks
    const uint64_t *w = (__bridge const void *)q;
    for (size_t i = 0; i < malloc_size(w) / 8 && n < 2; i++)
        for (uint64_t x = w[i] & 0x7ffffffffff8ull, k = 0;
             x > 1 << 16 && k < MANY && copied(x, 64) && r[0] && r[4] == (uint64_t)nothing && r[5] == (uint64_t)&mark; x = r[2]) {
            at[k++] = x;
            n = MAX(n, (int)k);
        }
    dispatch_resume(q);
    dispatch_sync_f(q, &mark, nothing);
    int given = 0;
    for (int i = 0; i < n; i++) given += copied(at[i], 64) && !r[0] && r[5] == (uint64_t)&mark;
    if (n) workAt = at[0];
    zeroIsDone = given > 0;
    doneMs = zeroIsDone ? host_ms() - a : -1;
}
static BOOL readable(uint64_t p, size_t n);
static BOOL isWork(Region *g) {
    return source && mapFile >= 0 && workAt && g->share == 1 && workAt >= g->from && workAt < g->to && g->to - g->from == WORK &&
           !(g->from & ((1 << 20) - 1));
} // libdispatch takes 32 MB in one piece; if it looks otherwise, all of it counts
static void findKept(uint64_t from) {
    memset(workKept, 0, WORK / 64 / 8);
    uint64_t there;
    for (int i = 0; i < stacks; i++)
        for (uint64_t at = stack[i].self & ~7ull, e = at + 0x1000; stack[i].self && at < e; at += 8) {
            if (over()) return;
            if ((!(at & 4095) || at == (stack[i].self & ~7ull)) &&
                (!readable(at, 8) || pread(mapFile, &there, 8, (at >> 12) * 8) != 8 || !(there >> 62)))
                break; // the thread may have ended since
            uint64_t v = *(uint64_t *)at, first = v;
            if (v < from || v >= from + WORK || v & 63) continue;
            uint32_t n = 0;
            for (int go = 0; go < 2; go++)
                for (v = first, n = 0;;) { // the first time only to see that it is whole
                    if (pread(mapFile, &there, 8, (v >> 12) * 8) != 8 || !(there >> 62)) {
                        go = 2;
                        break;
                    }
                    const uint64_t *r = (const uint64_t *)v;
                    uint32_t left = (uint32_t)r[1];
                    if (!left || left > 100000 || (n && left != n - 1)) {
                        go = 2;
                        break;
                    }
                    n = left;
                    if (go) {
                        uint64_t k = (v - from) / 64;
                        workKept[k / 8] |= 1 << (k & 7);
                    }
                    if (left == 1) {
                        if (r[2]) go = 2;
                        break;
                    }
                    v = r[2];
                    if (v < from || v >= from + WORK || v & 63) {
                        go = 2;
                        break;
                    }
                }
        }
}
static void fromWork(uint64_t from1, uint64_t p, uint64_t e) {
    for (uint64_t end; p < e; p = end) {
        size_t n = MIN((e - p) >> 12, (uint64_t)PIECES4K);
        end = p + (n << 12);
        if (!n || pread(mapFile, pagemap, n * 8, (p >> 12) * 8) != (ssize_t)(n * 8)) {
            fromMemory(p, e);
            return;
        }
        for (size_t i = 0; i < n && !over(); i++) {
            uint64_t a = p + (i << 12);
            if (!(pagemap[i] >> 62)) {
                skipped += 4096;
                continue;
            }
            for (uint64_t r = a; r < a + 4096; r += 64) {
                uint64_t k = (r - from1) / 64;
                if (workKept[k / 8] >> (k & 7) & 1 || (zeroIsDone && !*(const uint64_t *)r))
                    kept++;
                else
                    from(r, r + 64, 0);
            }
        }
    }
}

// On Frostline the system's own question (vm_region) answers every region with protection 0; Linux's list for this process has all of it. tag: 1 =
// belongs to a file
// Both files are opened before the others stop and closed when they run again: on Frostline close() takes a lock that a stopped thread may hold
static int regionFile = -1;
static BOOL fromLinux(void) {
    int f = regionFile;
    if (f < 0 || lseek(f, 0, SEEK_SET)) return NO;
    regions = 0;
    size_t have = 0;
    BOOL ok = NO;
    for (ssize_t n; (n = read(f, piece + have, PIECE - have)) > 0;) {
        have += n;
        uint8_t *p = piece, *e;
        while ((e = memchr(p, '\n', have - (p - piece)))) {
            uint64_t v[2] = {0, 0};
            int k = 0;
            uint8_t *q = p;
            for (; q < e && *q != ' '; q++) {
                if (*q == '-') {
                    k = 1;
                    continue;
                }
                v[k] = v[k] << 4 | (*q <= '9' ? *q - '0' : *q - 'a' + 10);
            }
            if (e - q > 5 && regions < REGIONS) {
                region[regions++] = (Region){v[0], v[1], (q[1] == 'r' ? 1 : 0) | (q[2] == 'w' ? 2 : 0) | (q[3] == 'x' ? 4 : 0),
                                             memchr(q, '/', e - q) != NULL, q[4] == 's' ? 9 : 1};
                ok = YES;
            }
            p = e + 1;
        }
        have -= p - piece;
        memmove(piece, p, have);
    }
    return ok;
}
// The app must go on, whatever happens to us: a thread that is not stopped lets the others go when the time is over. Each thread is let go once, by
// whoever comes first
enum { THREADS = 4096 };
static _Atomic BOOL is[THREADS];
static thread_t all0[THREADS];
static _Atomic unsigned all0n;
static _Atomic int stand;
enum { NOTHING, STANDS, OVER };
enum { LONGEST_MS = 10000, HANDS_OFF_MS = 500 }; // the second: for whoever reads to see that it is over, before others may give back what it reads
static void letGo(void) {
    for (unsigned i = atomic_load(&all0n); i-- > 0;)
        if (atomic_exchange(&is[i], NO)) thread_resume(all0[i]);
}
static BOOL over(void) { return atomic_load_explicit(&stand, memory_order_relaxed) == OVER; }
static void *guard(void *port) {
    *(_Atomic thread_t *)port = mach_thread_self();
    while (atomic_load(&stand) == NOTHING) host_sleep(.2);
    double from1 = host_ms();
    while (atomic_load(&stand) == STANDS) {
        if (host_ms() - from1 > LONGEST_MS) {
            int x = STANDS;
            if (atomic_compare_exchange_strong(&stand, &x, OVER)) {
                for (from1 = host_ms(); over() && host_ms() - from1 < HANDS_OFF_MS;) host_sleep(.2);
                letGo();
            }
            break;
        }
        host_sleep(5);
    }
    return NULL;
}
// Only the system's own allocator is asked for its blocks. An app can bring others (JavaScriptCore has one, and it waits for a thread of its own when
// it is asked: with all threads stopped that is for ever).
// What lies in those counts as memory one can start from: nothing in it is called lost, and nothing it leads to
static char othersNames[256];
static BOOL systems(malloc_zone_t *q) {
    Dl_info d;
    return q->introspect && q->introspect->enumerator && dladdr((void *)q->introspect->enumerator, &d) && d.dli_fname &&
           (strstr(d.dli_fname, "/libsystem_malloc") || strstr(d.dli_fname, "/AttributeGraph"));
} // SwiftUI's answers with all threads stopped

static void readRegions(void) {
    source = 1;
    if (fromLinux()) return;
    source = 0;
    regions = 0;
    vm_address_t a = 0;
    vm_size_t n = 0;
    natural_t deep = 0;
    while (regions < REGIONS) {
        vm_region_submap_info_data_64_t v;
        mach_msg_type_number_t c = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &a, &n, &deep, (vm_region_recurse_info_t)&v, &c)) break;
        if (v.is_submap) {
            deep++;
            continue;
        }
        region[regions++] = (Region){a, a + n, v.protection, v.user_tag, v.share_mode};
        a += n;
        if (!n) break;
    }
}
static BOOL readable(uint64_t p, size_t n) {
    int a = 0, b = regions;
    while (b - a > 1) {
        int m = (a + b) / 2;
        if (region[m].from <= p)
            a = m;
        else
            b = m;
    }
    return regions && p >= region[a].from && p + n <= region[a].to && (region[a].prot & VM_PROT_READ);
}
// An app can close memory of its own block (mprotect): what it holds from there on is not read. Both lists go by address
static void leaveClosed(void) {
    for (uint32_t i = 0, k = 0; source && k < (uint32_t)regions; k++) {
        if (region[k].prot & VM_PROT_READ) continue;
        while (i < many && blocks[i].at + blocks[i].size <= region[k].from) i++;
        for (uint32_t j = i; j < many && blocks[j].at < region[k].to; j++) {
            uint32_t open = blocks[j].at < region[k].from ? (uint32_t)MIN(region[k].from - blocks[j].at, (uint64_t)blocks[j].size) : 0;
            unread += blocks[j].size - open;
            blocks[j].size = open;
        }
    }
}
static int byFrom(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

static void readStacks(void) {
    thread_act_array_t t = NULL;
    mach_msg_type_number_t n = 0;
    stacks = 0;
    if (task_threads(mach_task_self(), &t, &n)) return;
    for (mach_msg_type_number_t i = 0; i < n; i++) {
        pthread_t p = pthread_from_mach_thread_np(t[i]);
        uint64_t top = p ? (uint64_t)pthread_get_stackaddr_np(p) : 0;
        if (top && stacks < 4096) {
            stack[stacks].port = t[i];
            stack[stacks].self = (uint64_t)p;
            stack[stacks].top = top;
            stack[stacks++].low = top - pthread_get_stacksize_np(p);
        }
        mach_port_deallocate(mach_task_self(), t[i]);
    }
    vm_deallocate(mach_task_self(), (vm_address_t)t, n * sizeof *t);
}

static struct {
    uint32_t block, size, twice;
    uint64_t at;
} *back; // called lost before, and now in use
// What lies in a block is no place to start from, whatever region it is in: the allocator does not say of its large blocks that their memory is its own
static void fromPart(Region *g, uint64_t p, uint64_t f) {
    if (isWork(g)) {
        if (!workSeen) findKept(g->from);
        workSeen = YES;
        workFrom = g->from;
        fromWork(g->from, p, f);
    } else if (source)
        fromWritten(p, f, g->share != 1);
    else
        fromMemory(p, f);
}
static void fromBetween(Region *g, uint64_t p, uint64_t f) {
    uint32_t a = 0, b = many;
    while (a < b) {
        uint32_t m = a + (b - a) / 2;
        if (blocks[m].at + blocks[m].size > p)
            b = m;
        else
            a = m + 1;
    }
    for (; a < many && blocks[a].at < f && p < f; a++) {
        if (blocks[a].at > p) fromPart(g, p, blocks[a].at);
        p = MAX(p, blocks[a].at + blocks[a].size);
    }
    if (p < f) fromPart(g, p, f);
}
typedef struct {
    int threads, stopped, others, zones, regions, scanned, cuts;
    uint32_t blocks, side, pools, tookBack, wrong, weak, between;
    BOOL over;
    uint64_t bytes, statistics, scannedBytes, unread, skipped;
    double lockMs, stopMs, listMs, sortMs, rootMs, followMs, lostMs, standMs;
} Report;
static Report look(uint64_t myStack, uint32_t *classCount, uint64_t *classBytes) {
    Report r = {0};
    vm_address_t *given = NULL, z[256];
    unsigned zones = 0;
    malloc_get_all_zones(mach_task_self(), reader, &given, &zones); // the list is the allocator's own, and write-protected
    r.zones = zones;
    many = cuts = losts = edges = tops = nexts = 0;
    unread = skipped = kept = between = 0;
    tooMany = workSeen = NO;
    malloc_statistics_t st;
    malloc_zone_statistics(NULL, &st);
    r.statistics = st.size_in_use;
    enum { ROUNDS = 16 };
    thread_act_array_t list[ROUNDS] = {NULL}, t = all0;
    mach_msg_type_number_t listed[ROUNDS] = {0}, nt = 0;
    int asks = 0;
    thread_t me = mach_thread_self();
    othersNames[0] = 0;
    unsigned asked = 0;
    for (unsigned i = 0; i < zones; i++) {
        if (asked < 256 && systems((malloc_zone_t *)given[i])) {
            z[asked++] = given[i];
            continue;
        }
        r.others++;
        const char *n = malloc_get_zone_name((malloc_zone_t *)given[i]);
        strlcat(othersNames, othersNames[0] ? ", " : "", sizeof othersNames);
        strlcat(othersNames, n ?: "?", sizeof othersNames);
    }
    zones = asked;
    _Atomic thread_t watcher = 0;
    pthread_t w1;
    atomic_store(&all0n, 0);
    atomic_store(&stand, NOTHING);
    BOOL watched = !pthread_create(&w1, NULL, guard, (void *)&watcher);
    while (watched && !atomic_load(&watcher)) host_sleep(.2);
    thread_t watch = watcher;
    readStacks();
    double a = host_ms();
    atomic_store(&stand, STANDS);
    for (unsigned i = 0; i < zones; i++) {
        malloc_zone_t *q = (malloc_zone_t *)z[i];
        if (q->introspect && q->introspect->force_lock) q->introspect->force_lock(q);
    }
    double b = host_ms();
    r.lockMs = b - a;
    for (BOOL born = YES; born && !over(); asks++) { // one that still ran may have made another: until a list has nobody new in it
        if (asks == ROUNDS || task_threads(mach_task_self(), &list[asks], &listed[asks])) {
            int x = STANDS;
            atomic_compare_exchange_strong(&stand, &x, OVER); // not all stand: nothing may be read
            break;
        }
        born = NO;
        for (mach_msg_type_number_t i = 0, k; i < listed[asks] && nt < THREADS && !over(); i++) {
            thread_t one = list[asks][i];
            for (k = 0; k < nt && t[k] != one; k++) {}
            if (k < nt) continue;
            t[nt] = one;
            atomic_store(&is[nt], NO);
            atomic_store(&all0n, ++nt);
            if (one == me || one == watch || thread_suspend(one)) continue;
            atomic_store(&is[nt - 1], YES);
            r.stopped++;
            born = YES;
        }
    }
    if (over()) letGo();
    r.threads = nt;
    a = host_ms();
    r.stopMs = a - b;
    for (unsigned i = 0; i < zones; i++) {
        malloc_zone_t *q = (malloc_zone_t *)z[i];
        if (q->introspect && q->introspect->enumerator)
            q->introspect->enumerator(mach_task_self(), NULL,
                                      MALLOC_PTR_IN_USE_RANGE_TYPE | MALLOC_PTR_REGION_RANGE_TYPE | MALLOC_ADMIN_REGION_RANGE_TYPE, z[i], reader,
                                      record);
    }
    for (unsigned i = zones; i-- > 0;) {
        malloc_zone_t *q = (malloc_zone_t *)z[i];
        if (q->introspect && q->introspect->force_unlock) q->introspect->force_unlock(q);
    } // from here on nothing of ours is held: whatever becomes of us, the guard can let the app go on
    b = host_ms();
    r.listMs = b - a;
    if (over()) goto out;
    sortBlocks();
    indexBlocks();
    readRegions();
    leaveClosed();
    for (uint32_t i = 0; i < many; i++) { // what each block is
        if (!(i & 4095) && over()) goto out;
        r.bytes += blocks[i].size;
        flag[i] = 0;
        if (blocks[i].size < 8) continue;
        uint64_t k = *(uint64_t *)blocks[i].at & objc_debug_isa_class_mask;
        if (k)
            for (uint64_t h = (k * 0x9E3779B97F4A7C15ull) >> 46;; h++) {
                typeof(classAt) c = &classAt[h & (CLASSES - 1)];
                if (c->class == k) {
                    blocks[i].class = c->n;
                    break;
                }
                if (!c->class) break;
            }
        if (blocks[i].size >= 4096 && !memcmp((char *)blocks[i].at + objc_debug_autoreleasepoolpage_magic_offset,
                                              "\xa1\xa1\xa1\xa1"
                                              "AUTORELEASE!",
                                              16)) {
            flag[i] |= POOL;
            r.pools++;
        }
        classCount[blocks[i].class]++;
        classBytes[blocks[i].class] += blocks[i].size;
    }
    for (uint32_t i = 0; i < many; i++) {
        if (!(i & 4095) && over()) goto out;
        uint64_t s = sideOf(i);
        if (s) {
            flag[s - 1] |= SIDE;
            r.side++;
        }
    }
    openOwners();
    const uint64_t *symbol = tables;
    weakKnown = readWeak();
    if (!weakKnown && symbol && readable(*symbol, 4096)) {
        tables = (const uint64_t *)*symbol;
        weakKnown = readWeak();
        if (!weakKnown) tables = symbol;
    } // the symbol is the table, or says where it is
    r.weak = weakKnown ? slots : 0;
    if (over()) goto out;
    a = host_ms();
    r.sortMs = a - b;
    // Where a program can start from: the threads' registers and stacks as far as they are in use, then all memory that can be written and is neither
    // the allocator's nor ours
    for (int i = 0; i < mines; i++) addCut((uint64_t)mine[i].at, (uint64_t)mine[i].at + mine[i].size);
    for (mach_msg_type_number_t i = 0; i < nt; i++) {
        uint64_t top = 0, low = 0, sp = myStack;
        for (int k = 0; k < stacks; k++)
            if (stack[k].port == t[i]) {
                top = stack[k].top;
                low = stack[k].low;
                break;
            } // a thread born since then: its whole stack counts
        if (is[i]) {
            arm_thread_state64_t s;
            mach_msg_type_number_t m = ARM_THREAD_STATE64_COUNT;
            if (thread_get_state(t[i], ARM_THREAD_STATE64, (thread_state_t)&s, &m)) continue;
            from((uint64_t)&s, (uint64_t)&s + sizeof s, REGISTER + ((uint64_t)i << 16) - (uint64_t)&s);
            sp = __darwin_arm_thread_state64_get_sp(s) - 128;
            arm_neon_state64_t v;
            m = ARM_NEON_STATE64_COUNT;
            if (!thread_get_state(t[i], ARM_NEON_STATE64, (thread_state_t)&v, &m))
                from((uint64_t)&v, (uint64_t)&v + sizeof v, REGISTER + ((uint64_t)i << 16) + 4096 - (uint64_t)&v);
        }
        if (sp > low && sp < top) addCut(low, sp);
    }
    qsort(cut, cuts, sizeof *cut, byFrom);
    int whole1 = 0;
    for (int i = 0; i < cuts; i++) {
        if (whole1 && cut[i].from <= cut[whole1 - 1].to)
            cut[whole1 - 1].to = MAX(cut[whole1 - 1].to, cut[i].to);
        else
            cut[whole1++] = cut[i];
    }
    cuts = whole1; // one inside the other is one
    r.cuts = cuts;
    r.regions = regions;
    int c = 0;
    for (int i = 0; i < regions; i++) {
        if ((region[i].prot & (VM_PROT_READ | VM_PROT_WRITE)) != (VM_PROT_READ | VM_PROT_WRITE) || region[i].share == SM_EMPTY) continue;
        if (over()) break;
        uint64_t p = region[i].from, e = region[i].to;
        r.scanned++;
        while (c && cut[c - 1].to > p) c--;
        while (c < cuts && cut[c].to <= p) c++;
        for (int k = c; p < e; k++) {
            uint64_t f = k < cuts ? MIN(cut[k].from, e) : e;
            if (f > p) {
                fromBetween(&region[i], p, f);
                r.scannedBytes += f - p;
            }
            if (k >= cuts || cut[k].from >= e) break;
            p = MAX(p, cut[k].to);
        }
    }
    if (over()) goto out;
    r.unread = unread;
    r.scannedBytes -= skipped;
    r.skipped = skipped;
    b = host_ms();
    r.rootMs = b - a;
    follow();
    do {
        if (goOwners()) follow();
        packed();
    } while (!over() && goOwners());
    r.between = between;
    if (over()) goto out;
    a = host_ms();
    r.followMs = a - b;
    for (uint32_t i = 0; i < wases; i++) {
        uint32_t x = blockAt(was[i].at);
        if (!x || blocks[x - 1].at != was[i].at || blocks[x - 1].size != was[i].size || flag[x - 1] & REACHED) {
            if (r.tookBack < 64) back[r.tookBack] = (typeof(back[0])){x, was[i].size, was[i].twice, was[i].at};
            r.tookBack++;
            r.wrong += was[i].twice;
        } else
            flag[x - 1] |= WASLOST;
    } // what was lost once stays lost, or we were wrong
    for (uint32_t i = 0; i < many; i++)
        if (!(flag[i] & REACHED)) {
            if (losts == LOST) {
                tooMany = YES;
                break;
            }
            todo[i] = losts;
            lost[losts++] = i;
        } else
            todo[i] = UINT32_MAX;
    for (uint32_t k = 0; k < losts && !over(); k++) { // who among the lost holds whom; what the first word says
        uint32_t i = lost[k];
        uint64_t *w = (uint64_t *)blocks[i].at;
        word0[k] = blocks[i].size >= 8 ? w[0] : 0;
        mark0[k] = 0;
        uint64_t m = word0[k];
        if (!blocks[i].class && m > 4096 && !(m & 7) && readable(m - 16, 40)) {
            mark0[k] = *(uint64_t *)m;
            if (mark0[k] == 0x400) mark0[k] = 0x400 | (*(uint64_t *)(m - 16) & 0x7fffffffffffull) << 12;
        } // Swift's closures and boxes: 0x400, and the function that ends them
        if (flag[i] & OWNED) {
            for (uint32_t q = 0; q < blocks[i].size / 24 && edges < EDGES && !overNow(q); q++) {
                uint64_t v = attachedAt(i, q);
                uint32_t x = blockAt(v);
                if (x && todo[x - 1] != UINT32_MAX)
                    edge[edges++] = (Edge){k, todo[x - 1], ATTACHED, (uint32_t)((v & 0x7fffffffffffull) - blocks[x - 1].at)};
            }
            continue;
        }
        for (uint32_t o = flag[i] & SIDE ? 8 : 0, step = blocks[i].class || flag[i] & (SIDE | POOL) ? 8 : 1; o + 8 <= blocks[i].size && edges < EDGES &&
             !overAt((char *)w + o);
             o += step) {
            uint64_t v;
            memcpy(&v, (char *)w + o, 8);
            uint32_t x = weakKnown && isWeak((uint64_t)w + o) ? 0 : blockAt(v);
            if (x && x - 1 != i && todo[x - 1] != UINT32_MAX)
                edge[edges++] = (Edge){k, todo[x - 1], o, (uint32_t)((v & 0x7fffffffffffull) - blocks[x - 1].at)};
            else if (x && x - 1 == i && o)
                edge[edges++] = (Edge){k, k, o, (uint32_t)((v & 0x7fffffffffffull) - blocks[i].at)};
        }
    }
    for (uint64_t i = 0; ownersTable && i < ownersMany && edges < EDGES && !overNow(i); i++) {
        const uint64_t *w = (const uint64_t *)(ownersTable + i * 32);
        if (w[0] <= 2) continue;
        uint32_t o = blockAt(-w[0]), b1 = blockAt(w[1]);
        if (o && b1 && todo[o - 1] != UINT32_MAX && todo[b1 - 1] != UINT32_MAX) edge[edges++] = (Edge){todo[o - 1], todo[b1 - 1], ATTACHED, 0};
    }
    b = host_ms();
    r.lostMs = b - a;
out:
    r.over = atomic_exchange(&stand, NOTHING + 3) == OVER;
    letGo();
    r.standMs = r.lockMs + r.stopMs + r.listMs + r.sortMs + r.rootMs + r.followMs + r.lostMs;
    r.blocks = many;
    atomic_store(&all0n, 0);
    if (watched) pthread_join(w1, NULL);
    if (watch) mach_port_deallocate(mach_task_self(), watch);
    for (int k = 0; k < ROUNDS; k++) {
        for (mach_msg_type_number_t i = 0; i < listed[k]; i++) mach_port_deallocate(mach_task_self(), list[k][i]);
        if (list[k]) vm_deallocate(mach_task_self(), (vm_address_t)list[k], listed[k] * sizeof *list[k]);
    }
    mach_port_deallocate(mach_task_self(), me);
    return r;
}

// Who made it: while a tool asks for it, the allocator calls us for each block it gives out and takes back, and we keep the calls that led there.
// Nothing here may allocate.
enum { MADE = 1 << 21, STACKS = 1 << 16, DEEP = 16 };
typedef void Logger(uint32_t, uintptr_t, uintptr_t, uintptr_t, uintptr_t, uint32_t);
static Logger **hook, *hookBefore;
static struct {
    uint64_t at;
    uint64_t stack;
} *made;
static uint32_t mades;
static struct {
    uint64_t hash;
    uint64_t f[DEEP];
} *calls;
static uint32_t callsMany;
static os_unfair_lock book = OS_UNFAIR_LOCK_INIT;
static BOOL madeFull;
static void noteMade(uint64_t at, uint32_t s) {
    for (uint64_t h = (at * 0x9E3779B97F4A7C15ull) >> 43;; h++) {
        typeof(made) m = &made[h & (MADE - 1)];
        if (m->at == at) {
            m->stack = s;
            return;
        }
        if (!m->at) {
            if (!s) return;
            if (mades > MADE / 4 * 3) {
                madeFull = YES;
                return;
            }
            m->at = at;
            m->stack = s;
            mades++;
            return;
        }
    }
}
static uint32_t madeBy(uint64_t at) {
    if (!made) return 0;
    for (uint64_t h = (at * 0x9E3779B97F4A7C15ull) >> 43;; h++) {
        typeof(made) m = &made[h & (MADE - 1)];
        if (m->at == at) return (uint32_t)m->stack;
        if (!m->at) return 0;
    }
}
static uint32_t callsOf(uint64_t *f) { // the same way is kept once; its place + 1
    uint64_t k = 1469598103934665603ull;
    for (int i = 0; i < DEEP; i++) k = (k ^ f[i]) * 1099511628211ull;
    k |= 1;
    for (uint64_t h = k >> 48;; h++) {
        typeof(calls) c = &calls[h & (STACKS - 1)];
        if (c->hash == k) return (uint32_t)(c - calls) + 1;
        if (!c->hash) {
            if (callsMany > STACKS / 4 * 3) {
                madeFull = YES;
                return 0;
            }
            c->hash = k;
            memcpy(c->f, f, sizeof c->f);
            callsMany++;
            return (uint32_t)(c - calls) + 1;
        }
    }
}
static void logger(uint32_t type, uintptr_t zone, uintptr_t a, uintptr_t b, uintptr_t result,
                   uint32_t skip) { // type: 2 given out, 4 taken back, both: another size for the same thing
    if (!(type & 6)) return;
    uint64_t f[DEEP] = {0};
    if (type & 2 && result) {
        pthread_t me = pthread_self();
        uint64_t top = (uint64_t)pthread_get_stackaddr_np(me), low = top - pthread_get_stacksize_np(me), p = (uint64_t)__builtin_frame_address(0);
        int n = 0, k = 0;
        for (; n < DEEP && k < DEEP + 2; k++) {
            uint64_t up;
            if (p & 7 || p < low || p + 16 > top) break; // also on a stack that is not the thread's own
            up = ((uint64_t *)p)[0] & ~(1ull << 60);
            if (k > 1) f[n++] = ((uint64_t *)p)[1];
            if (up <= p) break;
            p = up;
        } // the first two are the allocator's own
    }
    os_unfair_lock_lock(&book);
    if (made) {
        if (type & 4 && a) noteMade(a, 0);
        if (type & 2 && result) noteMade(result, callsOf(f));
    }
    os_unfair_lock_unlock(&book);
}
static BOOL startNoting(void) {
    if (!hook) hook = (Logger **)dlsym(RTLD_DEFAULT, "malloc_logger");
    if (!hook) return NO;
    if (!calls) calls = take(STACKS * sizeof *calls, YES);
    static typeof(made) room;
    if (!room) room = take(MADE * sizeof *made, YES);
    if (!calls || !room) return NO;
    os_unfair_lock_lock(&book);
    if (!made) { // memory as new: what an earlier run wrote there is gone
        mmap(calls, STACKS * sizeof *calls, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_NORESERVE | MAP_FIXED, -1, 0);
        mmap(room, MADE * sizeof *made, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_NORESERVE | MAP_FIXED, -1, 0);
        mades = callsMany = 0;
        madeFull = NO;
        made = room;
        hookBefore = *hook;
        *hook = logger;
    }
    os_unfair_lock_unlock(&book);
    return YES;
}
static void stopNoting(void) { // the memory stays: a thread may still be in the logger
    if (!made) return;
    *hook = hookBefore;
    os_unfair_lock_lock(&book);
    made = NULL;
    os_unfair_lock_unlock(&book);
}

static NSString *imageOf(const void *p) {
    Dl_info d;
    return p && dladdr(p, &d) && d.dli_fname ? @(d.dli_fname) : @"";
}
static BOOL isApps(Class k) {
    const char *image = class_getImageName(k), *home = NSBundle.mainBundle.bundlePath.UTF8String;
    return image && home && !strncmp(image, home, strlen(home));
}
/* [name, library, whether it is the app's, [[property, its place], ...]], the parents' properties too */
static NSArray *describe(Class k, BOOL whole) {
    NSMutableArray *v = [NSMutableArray new];
    for (Class c = whole ? k : Nil; c; c = class_getSuperclass(c)) {
        unsigned n = 0;
        Ivar *i = class_copyIvarList(c, &n);
        for (unsigned j = 0; j < n; j++)
            if (ivar_getName(i[j])) [v addObject:@[@(ivar_getName(i[j])) ?: @"?", @(ivar_getOffset(i[j]))]];
        free(i);
    }
    const char *image = class_getImageName(k);
    return @[fl_plain_name(class_getName(k)), image ? (@(image).lastPathComponent ?: @"") : @"", @(isApps(k)), v];
}
/* where a way begins: [kind, name, how far into it, library] */
static NSArray *rootOf(uint64_t at) {
    if (workSeen && at >= workFrom && at < workFrom + WORK) return @[@"work", @"", @0, @""];
    if (at & REGISTER) return @[@"register", @"", @0, @""];
    for (int k = 0; k < stacks; k++) {
        if (at < stack[k].low || at >= stack[k].top + 0x4000) continue;
        char n[64] = "";
        pthread_t p = pthread_from_mach_thread_np(stack[k].port);
        if (p) pthread_getname_np(p, n, sizeof n);
        return @[at < stack[k].top ? @"stack" : @"thread", k ? (@(n) ?: @"") : @"main", @0, @""];
    }
    Dl_info d;
    if (!dladdr((void *)at, &d) || !d.dli_fname) return @[@"memory", @"", @0, @""];
    uint64_t into = d.dli_saddr ? at - (uint64_t)d.dli_saddr : UINT64_MAX;
    return @[@"global", into < 256 ? fl_plain_name(d.dli_sname ?: "") : @"", @(into < 256 ? into : 0), imageOf((void *)at).lastPathComponent];
}
/* [[type, place in it, size], ...] from the nearest holder up, and where that begins */
static NSArray *wayTo(uint32_t i) {
    NSMutableArray *v = [NSMutableArray new];
    uint64_t at = 0;
    for (int n = 0; n < 60; n++) {
        at = ledBy[i];
        uint32_t b = at & REGISTER ? 0 : blockAt(at);
        if (!b) break;
        [v addObject:@[@(blocks[b - 1].class), @(at - blocks[b - 1].at), @(blocks[b - 1].size)]];
        i = b - 1;
    }
    return @[v, rootOf(at)];
}

static NSMutableArray<NSDictionary *> *rounds;      // since memory-note: for each look, how many of each of the app's types there were

static BOOL ready(void) {
    if (!was && !(was = take(LOST * sizeof *was, YES))) return NO;
    BOOL all = YES;
#define TAKE(what, n) all = (what = take((size_t)(n) * sizeof *what, NO)) != NULL && all
    TAKE(blocks, BLOCKS); TAKE(spare, BLOCKS); TAKE(flag, BLOCKS); TAKE(todo, BLOCKS); TAKE(ledBy, BLOCKS);
    TAKE(workKept, WORK / 64 / 8); TAKE(back, 64); TAKE(region, REGIONS); TAKE(cut, CUTS); TAKE(classAt, CLASSES); TAKE(pages, PAGES);
    TAKE(lost, LOST); TAKE(edge, EDGES); TAKE(word0, LOST); TAKE(mark0, LOST); TAKE(piece, PIECE); TAKE(slot, SLOTS); TAKE(pagemap, PIECES4K);
#undef TAKE
    return all;
}
static void keepLost(void) {
    for (uint32_t k = 0; k < losts; k++) {
        was[k].at = blocks[lost[k]].at;
        was[k].size = blocks[lost[k]].size;
        was[k].twice = (flag[lost[k]] & WASLOST) != 0;
    }
    wases = tooMany ? 0 : losts;
}

static void answer(uint64_t myStack, NSArray *who, BOOL aside, NSMutableDictionary *result) {
    static NSObject *probed;
    if (!probed) probed = [NSObject new];
    probe = probed;
    if (!tables) tables = dlsym(RTLD_DEFAULT, "objc_debug_side_tables_map");
    findWork();
    findOwners();
    unsigned nc = 0;
    Class *all = objc_copyClassList(&nc);
    nc = MIN(nc, CLASSES / 2);
    for (unsigned i = 0; i < nc; i++) {
        uint64_t k = (uint64_t)(__bridge void *)all[i];
        for (uint64_t h = (k * 0x9E3779B97F4A7C15ull) >> 46;; h++) {
            typeof(classAt) c = &classAt[h & (CLASSES - 1)];
            if (c->class) continue;
            c->class = k;
            c->n = i + 1;
            break;
        }
    }
    uint32_t *count = calloc(nc + 1, 4);
    uint64_t *bytes = calloc(nc + 1, 8);
    wases = 0;
    Report r = {0};
    double stood = 0;
    for (int turn = 0; turn < 2 && !r.over; turn++) {
        if (turn) host_sleep(500);
        memset(pages, 0, PAGES * sizeof *pages);
        memset(count, 0, (nc + 1) * sizeof *count);
        memset(bytes, 0, (nc + 1) * sizeof *bytes);
        r = look(myStack, count, bytes);
        stood = MAX(stood, r.standMs);
        if (!r.over && !turn) keepLost();
    }
    if (r.over) {
        result[@"status"] = @"too-long";
        free(all);
        free(count);
        free(bytes);
        return;
    }
    NSMutableDictionary *classes = [NSMutableDictionary new];
    void (^name)(uint32_t, BOOL) = ^(uint32_t n, BOOL whole) {      // the properties only where they are told
        NSString *key = @(n).stringValue;
        if (n && (!classes[key] || (whole && ![classes[key][3] count]))) classes[key] = describe(all[n - 1], whole);
    };
    uint8_t *own = calloc(nc + 1, 1);
    NSMutableArray *held = [NSMutableArray new], *gone = [NSMutableArray new], *holds = [NSMutableArray new];
    NSMutableDictionary *round = [NSMutableDictionary new];
    for (unsigned i = 0; i <= nc; i++) {
        if (!count[i]) continue;
        own[i] = i && isApps(all[i - 1]);
        if (own[i]) round[@((uint64_t)(__bridge void *)all[i - 1])] = @(count[i]);
        [held addObject:@[@(i), @(count[i]), @(bytes[i])]];
    }
    [held sortUsingComparator:^(NSArray *x, NSArray *y) { return [y[2] compare:x[2]]; }];
    for (NSUInteger i = held.count; i-- > 40;)
        if (!own[[held[i][0] unsignedIntValue]]) [held removeObjectAtIndex:i];      // the largest, and all of the app's
    for (NSArray *h in held) name([h[0] unsignedIntValue], NO);
    for (uint32_t k = 0; k < losts; k++) {
        Block b = blocks[lost[k]];
        uint64_t end = (mark0[k] & 0xfff) == 0x400 ? mark0[k] >> 12 : 0;
        int kind = end ? 1 : flag[lost[k]] & SIDE ? 2 : 0;
        [gone addObject:@[@(b.size), @(b.class), @(kind), end ? imageOf((void *)end).lastPathComponent : @"", flag[lost[k]] & WASLOST ? @YES : @NO]];
        name(b.class, YES);
    }
    for (uint32_t k = 0; k < edges; k++) [holds addObject:@[@(edge[k].from), @(edge[k].to), @(edge[k].offset), @(edge[k].into)]];
    if (made) {      // where the lost ones were made, and all that are there of the app's own types
        NSMutableDictionary *ways = [NSMutableDictionary new], *mine1 = [NSMutableDictionary new];
        NSMutableArray *lostBy = [NSMutableArray new], *ownBy = [NSMutableArray new];
        void (^keepWay)(uint32_t) = ^(uint32_t w) {
            if (ways[@(w).stringValue]) return;
            NSMutableArray *f = [NSMutableArray new];
            for (int i = 0; i < DEEP && calls[w - 1].f[i]; i++) {
                BOOL apps = NO;
                NSString *n = fl_function_name(calls[w - 1].f[i] - 1, &apps);
                if (apps) [f addObject:n];
            }
            ways[@(w).stringValue] = f;
        };
        for (uint32_t k = 0; k < losts; k++) {
            uint32_t w = madeBy(blocks[lost[k]].at);
            if (!w) continue;
            [lostBy addObject:@[@(k), @(w)]];
            keepWay(w);
        }
        for (uint32_t i = 0; i < many && mine1.count < 2000; i++) {
            uint32_t w = own[blocks[i].class] ? madeBy(blocks[i].at) : 0;
            if (!w) continue;
            NSArray *key = @[@(blocks[i].class), @(w)];
            mine1[key] = @([mine1[key] intValue] + 1);
            keepWay(w);
        }
        for (NSArray *key in mine1) [ownBy addObject:@[key[0], key[1], mine1[key]]];
        result[@"made"] = @{@"ways": ways, @"lost": lostBy, @"own": ownBy, @"full": @(madeFull)};
    }
    if (rounds && !aside) {
        [rounds addObject:round];
        NSMutableDictionary *counts = [NSMutableDictionary new];
        for (unsigned i = 1; i <= nc; i++) {
            if (!own[i]) continue;
            NSMutableArray *v = [NSMutableArray new];
            for (NSDictionary *one in rounds) [v addObject:one[@((uint64_t)(__bridge void *)all[i - 1])] ?: @0];
            counts[@(i).stringValue] = v;
        }
        result[@"rounds"] = counts;
    }
    if (who.count) {
        NSMutableDictionary *ways = [NSMutableDictionary new];
        uint8_t *asked = calloc(nc + 1, 1);
        uint32_t *so = calloc(nc + 1, 4);
        NSMutableArray *like = [NSMutableArray new];
        for (unsigned i = 1; i <= nc; i++) {
            if (!count[i]) continue;
            NSString *full = fl_plain_name(class_getName(all[i - 1])), *last = [full componentsSeparatedByString:@"."].lastObject;
            for (NSString *w in who) {
                if ([w isEqual:full] || [w isEqual:last]) asked[i] = 1;
                else if (like.count < 12 && [full rangeOfString:w options:NSCaseInsensitiveSearch].length) [like addObject:full];
            }
        }
        for (uint32_t i = many; i-- > 0;) {
            uint32_t c = blocks[i].class;
            if (!asked[c] || !(flag[i] & REACHED) || so[c]++ >= 60) continue;
            NSString *k = @(c).stringValue;
            if (!ways[k]) ways[k] = [NSMutableArray new];
            NSArray *way = wayTo(i);
            [ways[k] addObject:way];
            name(c, NO);
            for (NSArray *h in way[0]) name([h[0] unsignedIntValue], YES);
        }
        free(asked);
        free(so);
        result[@"who"] = ways;
        result[@"like"] = like;
    }
    free(own);
    [result addEntriesFromDictionary:@{
        @"classes": classes, @"held": held, @"lost": gone, @"holds": holds, @"cut": tooMany || edges == EDGES ? @YES : @NO, @"weak": r.weak > 0 ? @YES : @NO,
        @"blocks": @(r.blocks), @"bytes": @(r.bytes), @"unread": @(r.unread), @"stood_ms": @(stood), @"program": NSProcessInfo.processInfo.processName ?: @"",
    }];
    free(all);
    free(count);
    free(bytes);
}

/* The host's commands, off the main thread, one at a time (the lock).
 *   memory-look JSON    two looks; {"who": [type, ...]} asks for the holders of these types; with {"rounds": true} only while rounds are counted;
 *                       {"aside": true} is a look that is no round (the one after a warning)
 *   memory-note         from here on each look is a round, and the app notes where each block is made
 *   memory-end          ends that */
@interface NSObject (FrostlineMemoryWarning)   /* UIApplication's */
+ (id)sharedApplication;
- (void)_performMemoryWarning;
@end

/* What UIKit does when the system is short of memory: the app's delegate, each page's didReceiveMemoryWarning and the notification. It is asked on
 * the main thread as the app's own timers are, and a thread that is busy is waited for. `bytes` is the heap before it; the look that follows has the
 * heap after it. A handler of dispatch's own (DISPATCH_SOURCE_TYPE_MEMORYPRESSURE) is not reached. */
static BOOL toldWithin(dispatch_semaphore_t told, double ms) { // by Linux's clock: dispatch's own waits stand still when the app's clock is held
    for (double end = host_ms() + ms; dispatch_semaphore_wait(told, DISPATCH_TIME_NOW); host_sleep(1))
        if (host_ms() > end) return NO;
    return YES;
}
static void warn(NSMutableDictionary *result) {
    struct mstats before = mstats();
    dispatch_semaphore_t told = dispatch_semaphore_create(0);
    __block BOOL can = NO;
    dispatch_async(dispatch_get_main_queue(), ^{
        NSObject *app = [NSClassFromString(@"UIApplication") sharedApplication];
        if ((can = [app respondsToSelector:@selector(_performMemoryWarning)])) [app _performMemoryWarning];
        dispatch_semaphore_signal(told);
    });
    if (!toldWithin(told, 5000)) { result[@"status"] = @"busy"; return; }
    if (!can) { result[@"status"] = @"unsupported"; return; }
    /* what a page lets go of goes when the main thread comes round again */
    for (int i = 0; i < 2; ++i) {
        dispatch_async(dispatch_get_main_queue(), ^{ dispatch_semaphore_signal(told); });
        toldWithin(told, 1000);
    }
    host_sleep(200);
    result[@"bytes"] = @(before.bytes_used);
    result[@"left"] = @(mstats().bytes_used);
}

void fl_memory_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&one);
    result[@"status"] = @"ok";
    if ([verb isEqualToString:@"memory-note"]) {
        rounds = [NSMutableArray new];
        if (!startNoting()) result[@"noting"] = @NO;
    } else if ([verb isEqualToString:@"memory-end"]) {
        if (!rounds) result[@"status"] = @"not-running";
        rounds = nil;
        stopNoting();
    } else if ([verb isEqualToString:@"memory-warn"]) {
        warn(result);
    } else {
        NSDictionary *o = [NSJSONSerialization JSONObjectWithData:[argument dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:0 error:NULL];
        if (![o isKindOfClass:NSDictionary.class]) o = nil;
        if (o[@"rounds"] && !rounds) {      // the last look of rounds that nobody counts: the app does not stand still for it
            result[@"status"] = @"not-running";
            pthread_mutex_unlock(&one);
            return;
        }
        mapFile = open("/Volumes/SystemRoot/proc/self/pagemap", O_RDONLY | O_CLOEXEC);
        regionFile = open("/Volumes/SystemRoot/proc/self/maps", O_RDONLY | O_CLOEXEC);
        if (!ready()) result[@"status"] = @"no-memory";
        else @autoreleasepool { answer((uint64_t)__builtin_frame_address(0), o[@"who"], [o[@"aside"] isEqual:@YES], result); }
        if (mapFile >= 0) close(mapFile);
        if (regionFile >= 0) close(regionFile);
        mapFile = regionFile = -1;
        giveBack();
        result[@"rounds_run"] = @(rounds.count);
    }
    pthread_mutex_unlock(&one);
}
