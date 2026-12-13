#import <CommonCrypto/CommonDigest.h>
#import <libkern/OSCacheControl.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <mach/mach.h>
#import <xpc/xpc.h>
#import <dlfcn.h>
#import <pthread.h>
#import <stdatomic.h>
#import <stdint.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/mman.h>
#import <unistd.h>
#include "../arm-display/iosurface_ledger.h"
#include "entry_patch.h"
#ifndef FL_IOSOW_HELPER_ONLY   // 1 in FrostlineWebKitBridge's copy (run.py webkit-iosurface-oneway-compile): WebKit helpers only
#define FL_IOSOW_HELPER_ONLY 0
#endif

/*
 * metal-batch-15: IOSurface use counts without a synchronous round trip per call. On by default; FROSTLINE_IOSURFACE_ONEWAY=0 turns it off.
 *
 * Why (MEASURED, metal-batch-13, lab 8, Swifty360 3x): per decoded video frame CoreVideo's pool made about 10 synchronous XPC
 * calls to com.apple.IOSurface.Remote (runtime/arm-display/iosurface_remote.c, one serial queue in DisplayHost): IsInUse,
 * IncrementUseCount, DecrementUseCount and SetBulkAttachments, 9-11 ms each under load. Decoding fell to 7-9 frames/s; with
 * the round trips gone it ran at the clip's 30. DESIGN-iosurface-oneway-use.md has the design and its trust model.
 *
 * Mechanism: a 16-byte branch at the entry of four 23F77 IOSurface.framework client functions (LC_UUID and the SHA-256 of
 * the 16 entry bytes checked for all four first; any mismatch leaves the framework untouched and logs one line; the
 * displaced instructions run from a private trampoline; no Apple bytes are shipped):
 *   - SetBulkAttachments answers without sending: the server never served method 20, so the genuine function returns
 *     kIOReturnUnsupported (or kIOReturnBadArgument for a size above 0x84, before sending), and the client keeps its own
 *     copy as before (iosl_bulk_answer).
 *   - The first Inc/Dec/IsInUse of a surface asks the server once (method IOSL_PAGE_METHOD) for its read-only page, which the
 *     server gives only to the process that created the surface (other holders keep round trips). With a page, Inc/Dec keep the client object's own use-count
 *     word exactly as the genuine functions do (iosl_local_step: a Dec at 0 sends nothing), this process keeps its plain
 *     count per surface (`own`), sends 15/16 without a reply on this library's own connection, in the order the counts
 *     changed, and answers IsInUse as own > 0 || the page's `others` (iosurface_ledger.h). Without one (refused, server off, table full), every call for
 *     that surface is the original round trip. A surface's mode is fixed at its first touch until the server retires its
 *     page (this process's last reference went: the server took this process's count off the surface then too).
 * If this library's connection to the server fails (DisplayHost gone), every surface takes the round trips from then on.
 * Everything else (Lock/Unlock, values, categories, create/lookup/release) stays a round trip. While the framework runs its
 * in-process ("emulated") client, every hook calls the original (the flag the four functions test first, read from the
 * pinned Inc bytes).
 */

typedef uint64_t (*UseFn)(void *client);
typedef unsigned char (*InUseFn)(void *client);
typedef uint32_t (*BulkFn)(void *client, const void *attachments, uint64_t size, uint64_t count);
static UseFn g_inc, g_dec;
static InUseFn g_in_use;
static BulkFn g_bulk_real;
static const volatile uint8_t *g_emulated;   // the framework's own "emulated client" flag (1 = in-process surfaces)
static atomic_int g_state;            // 0 idle, 1 installed, 2 refused
static atomic_ulong g_bulk;

static void say(const char *s) { (void)write(STDERR_FILENO, s, strlen(s)); }

/* This library's own connection to the server and the framework's keys, made once on the first ask: never inside the dyld
 * add-image callback, which only checks the anchors and patches. Nothing made = no page for any surface: round trips. */
static atomic_int g_dead;   // this library's connection failed: round trips for every surface (read in use_local)
static xpc_connection_t g_conn;
static const char *k_method, *k_sid, *k_err;
static dispatch_once_t g_conn_once;
static void connect_once(void *ctx) {
    (void)ctx;
    const char **km = dlsym(RTLD_DEFAULT, "IOSurfaceRemoteKeyMethod"), **ks = dlsym(RTLD_DEFAULT, "IOSurfaceRemoteKeySurfaceID"),
               **ke = dlsym(RTLD_DEFAULT, "IOSurfaceRemoteKeyErrorCode");
    // the framework's own route to the server: the mach service, packed for the host (sim2host); create_mach_service is
    // marked unavailable in the iOS SDK headers but present in libxpc, as the framework uses it
    void (*s2h)(xpc_connection_t) = dlsym(RTLD_DEFAULT, "xpc_connection_enable_sim2host_4sim");
    xpc_connection_t (*cms)(const char *, dispatch_queue_t, uint64_t) =
        (xpc_connection_t (*)(const char *, dispatch_queue_t, uint64_t))dlsym(RTLD_DEFAULT, "xpc_connection_create_mach_service");
    if (!km || !*km || !ks || !*ks || !ke || !*ke || !s2h || !cms) { say("frostline-iosurface-oneway no pages: keys\n"); return; }
    xpc_connection_t c = cms("com.apple.IOSurface.Remote", NULL, 0);
    if (!c) { say("frostline-iosurface-oneway no pages: connection\n"); return; }
    s2h(c);
    xpc_connection_set_event_handler(c, ^(xpc_object_t ev) {   // any error: the server's pages and counts are gone for us
        if (xpc_get_type(ev) == XPC_TYPE_ERROR && !atomic_exchange(&g_dead, 1)) say("frostline-iosurface-oneway connection lost: round trips from now on\n");
    });
    xpc_connection_activate(c);
    k_method = *km; k_sid = *ks; k_err = *ke;
    g_conn = c;
}

/* the page of surface id, mapped read-only by libxpc; NULL when refused. *off = the server has one-way use counts off;
 * *other = refused because another process created the surface (that never changes) */
static const struct iosl_page *fetch_page(uint32_t id, size_t *len, int *off, int *other) {
    dispatch_once_f(&g_conn_once, NULL, connect_once);
    if (!g_conn) { *off = 1; return NULL; }
    xpc_object_t m = xpc_dictionary_create(NULL, NULL, 0);
    xpc_dictionary_set_uint64(m, k_method, IOSL_PAGE_METHOD);
    xpc_dictionary_set_uint64(m, k_sid, id);
    xpc_object_t r = xpc_connection_send_message_with_reply_sync(g_conn, m);   // ARC releases m and r
    if (!r || xpc_get_type(r) != XPC_TYPE_DICTIONARY) return NULL;
    uint64_t err = xpc_dictionary_get_uint64(r, k_err);
    if (err == IOSL_BULK_UNSUPPORTED) { *off = 1; return NULL; }   // kIOReturnUnsupported: switched off, or an older server
    if (err == IOSL_ERR_NOT_CREATOR) { *other = 1; return NULL; }
    xpc_object_t sh = err ? NULL : xpc_dictionary_get_value(r, IOSL_PAGE_KEY);
    void *a = NULL;
    size_t n = sh && xpc_get_type(sh) == XPC_TYPE_SHMEM ? xpc_shmem_map(sh, &a) : 0;
    if (n < sizeof(struct iosl_page) || !a) { if (a) munmap(a, n); return NULL; }
    static atomic_int told;
    if (!atomic_exchange(&told, 1)) {   // once: the page's protection as this process sees it (read-only expected)
        vm_address_t ra = (vm_address_t)a; vm_size_t rs = 0; mach_port_t obj = MACH_PORT_NULL;
        vm_region_basic_info_data_64_t info; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64;
        char b[128];
        if (!vm_region_64(mach_task_self(), &ra, &rs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&info, &cnt, &obj)) {
            snprintf(b, sizeof b, "frostline-iosurface-oneway page prot=%d max=%d\n", info.protection, info.max_protection); say(b);
        }
        if (MACH_PORT_VALID(obj)) mach_port_deallocate(mach_task_self(), obj);
    }
    *len = n;
    return a;
}
static void unmap_page(const struct iosl_page *p, size_t len) { if (p) munmap((void *)p, len); }
/* +1/-1 to the server without a reply; called with g_mu held, so messages leave in the order the counts changed */
static void send_use(uint32_t id, int delta) {
    xpc_object_t m = xpc_dictionary_create(NULL, NULL, 0);
    xpc_dictionary_set_uint64(m, k_method, delta > 0 ? 15 : 16);
    xpc_dictionary_set_uint64(m, k_sid, id);
    xpc_connection_send_message(g_conn, m);
}

/* BEGIN client table (cut verbatim by runtime/arm-display/tests/test_iosurface_ledger.py) */
enum { SLOTS = 1024, REFUSED_MAX = 256 };
// page NULL: round trips for this id; other: refused as not the creator (may be replaced); sent: a count went one way
struct ent { uint32_t id; int64_t own; const struct iosl_page *page; size_t len; uint32_t seq0; uint8_t other, sent; };
static struct ent g_tab[SLOTS];
static unsigned g_n, g_nrefused;
static int g_closed;   // no new pages: the server is off, or the table is full; an id without an entry keeps round trips
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER, g_fetch_mu = PTHREAD_MUTEX_INITIALIZER;
static atomic_ulong g_sent, g_local, g_remote, g_maps, g_other, g_refused, g_retired;

static uint64_t *local_word(void *client) { return (uint64_t *)((char *)client + 0x10); }   // the object's use-count word
static struct ent *find(uint32_t id) { for (unsigned i = 0; i < g_n; i++) if (g_tab[i].id == id) return &g_tab[i]; return NULL; }
static void forget(struct ent *e) { unmap_page(e->page, e->len); *e = g_tab[--g_n]; }   // g_mu held

/* the first touch of id: one entry (a page, or a refusal = round trips). 1 = id has an entry now. */
static int first_touch(uint32_t id) {
    pthread_mutex_lock(&g_fetch_mu);   // one ask at a time: a surface is asked for once
    pthread_mutex_lock(&g_mu);
    int known = find(id) != NULL, closed = g_closed;
    pthread_mutex_unlock(&g_mu);
    if (known || closed) { pthread_mutex_unlock(&g_fetch_mu); return known; }
    size_t len = 0; int off = 0, other = 0;
    const struct iosl_page *p = fetch_page(id, &len, &off, &other);
    pthread_mutex_lock(&g_mu);
    if (g_n == SLOTS)   // full: forget the surfaces whose page the server retired, and other processes' surfaces (asked again later,
                        // they get the same answer: their creator never changes)
        for (unsigned i = g_n; i-- > 0;)
            if (g_tab[i].other || (g_tab[i].page && iosl_page_others(g_tab[i].page, g_tab[i].len, g_tab[i].id) < 0)) forget(&g_tab[i]);
    if (!off && (g_n == SLOTS || (!p && !other && g_nrefused >= REFUSED_MAX))) { off = 1; say("frostline-iosurface-oneway table full: no new pages\n"); }
    if (off) g_closed = 1;
    int added = !g_closed;
    if (added) {
        g_tab[g_n++] = (struct ent){id, 0, p, len, p ? atomic_load(&p->seq) : 0, (uint8_t)other, 0};
        g_nrefused += !p && !other; atomic_fetch_add(p ? &g_maps : other ? &g_other : &g_refused, 1);
    }
    pthread_mutex_unlock(&g_mu);
    if (!added) unmap_page(p, len);
    pthread_mutex_unlock(&g_fetch_mu);
    return added;
}

/* Inc (+1), Dec (-1) or IsInUse (0) of client (surface id): 1 = answered here (*in_use for IsInUse), 0 = take the round trip */
static int use_local(void *client, uint32_t id, int delta, int *in_use) {
    if (!id || atomic_load(&g_dead)) return 0;
    for (int pass = 0; pass < 2; pass++) {
        pthread_mutex_lock(&g_mu);
        struct ent *e = find(id);
        if (e && !e->page) { pthread_mutex_unlock(&g_mu); break; }   // this surface keeps round trips
        if (e) {
            int ans = iosl_in_use(e->own, e->page, e->len, id);
            if (ans >= 0) {
                if (delta && iosl_local_step(local_word(client), delta)) {   // as the genuine function: a Dec at 0 sends nothing
                    e->own = iosl_own_step(e->own, delta); e->sent = 1; send_use(id, delta); atomic_fetch_add(&g_sent, 1);
                }
                else { *in_use = ans; atomic_fetch_add(&g_local, 1); }
                pthread_mutex_unlock(&g_mu);
                return 1;
            }
            forget(e); atomic_fetch_add(&g_retired, 1);   // the server retired this process's row: its count went with it; ask again
        }
        pthread_mutex_unlock(&g_mu);
        if (pass || !first_touch(id)) break;
    }
    atomic_fetch_add(&g_remote, 1);
    return 0;
}
/* END client table */

static uint32_t surface_id(void *client) { return client ? *(const uint32_t *)((const char *)client + 0x34) : 0; }   // as the server's ST_OFF + 4
static int emulated(void) { return *g_emulated == 1; }
static uint64_t inc_hook(void *client) { int a; return !emulated() && use_local(client, surface_id(client), 1, &a) ? 0 : g_inc(client); }
static uint64_t dec_hook(void *client) { int a; return !emulated() && use_local(client, surface_id(client), -1, &a) ? 0 : g_dec(client); }
static unsigned char in_use_hook(void *client) {
    int a = 0;
    return !emulated() && use_local(client, surface_id(client), 0, &a) ? (unsigned char)a : g_in_use(client);
}
static uint32_t bulk_hook(void *client, const void *attachments, uint64_t size, uint64_t count) {
    if (emulated()) return g_bulk_real(client, attachments, size, count);
    atomic_fetch_add(&g_bulk, 1);
    return iosl_bulk_answer(size);
}

/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* iosurface.client-set-bulk-attachments.entry: IOSurfaceClientSetBulkAttachments in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_bulk[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xbd54, 0, {0}, 16, {0x97,0x93,0xe5,0xbb,0x7f,0x22,0x1e,0x3b,0x08,0xe9,0xc1,0x07,0x20,0x36,0xfe,0xe6,0xd8,0xb6,0x75,0x7b,0xd0,0xb6,0x57,0x47,0x57,0xa5,0xb2,0xed,0x23,0x97,0xf9,0x3e}},
};
/* iosurface.client-set-bulk-attachments.size-check: IOSurfaceClientSetBulkAttachments +0x24 in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_bulk_size[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xbd78, 0, {0}, 28, {0x49,0x62,0xf7,0xf5,0x6e,0x94,0xfe,0x5c,0x47,0xd4,0x7d,0x43,0xef,0x3d,0xda,0x2d,0xcc,0xe6,0x8e,0x09,0x1a,0x50,0x7d,0xfe,0x7d,0xdb,0xb6,0x97,0xad,0xc1,0xfb,0xbe}},
};
/* iosurface.client-decrement-use-count.entry: IOSurfaceClientDecrementUseCount in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_dec[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xb3a0, 0, {0}, 16, {0xf8,0x8e,0x8d,0x41,0x94,0x24,0x97,0x42,0x64,0x75,0xe4,0xf1,0x8b,0xa5,0xba,0x0b,0x98,0xae,0xa5,0xe5,0x39,0x55,0xef,0x6e,0xc3,0x0e,0x4d,0xc3,0x30,0xda,0xc2,0x54}},
};
/* iosurface.client-decrement-use-count.word: IOSurfaceClientDecrementUseCount +0x18 in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_dec_word[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xb3b8, 0, {0}, 60, {0x02,0xf9,0x57,0x88,0xf6,0xc5,0x07,0x13,0x36,0xc4,0x49,0x26,0xf4,0xca,0x22,0x47,0x20,0xad,0x20,0xbb,0x10,0x50,0xec,0x99,0x9a,0x68,0x8b,0x51,0x26,0xac,0x0a,0x86}},
};
/* iosurface.client-is-in-use.entry: IOSurfaceClientIsInUse in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_in_use[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xb46c, 0, {0}, 16, {0x93,0xa7,0x6b,0x4f,0x6a,0xfe,0xb2,0x2f,0x55,0x3e,0x1a,0xd2,0xf6,0x20,0xb7,0xcf,0xe8,0xb8,0x5b,0xbe,0x4b,0x1b,0x83,0xad,0xb5,0x98,0x5f,0x07,0xf5,0x1e,0x8c,0x05}},
};
/* iosurface.client-increment-use-count.entry: IOSurfaceClientIncrementUseCount in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_inc[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xb2e4, 0, {0}, 16, {0xf8,0x8e,0x8d,0x41,0x94,0x24,0x97,0x42,0x64,0x75,0xe4,0xf1,0x8b,0xa5,0xba,0x0b,0x98,0xae,0xa5,0xe5,0x39,0x55,0xef,0x6e,0xc3,0x0e,0x4d,0xc3,0x30,0xda,0xc2,0x54}},
};
/* iosurface.client-increment-use-count.word: IOSurfaceClientIncrementUseCount +0x18 in IOSurface.framework/IOSurface */
static const fl_anchor_row fl_anchor_iosurface_oneway_inc_word[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x53,0x5a,0xd6,0xac,0x99,0xaa,0x33,0x36,0x93,0x81,0x4b,0x68,0x76,0xdd,0x37,0x56}, 0xb2fc, 0, {0}, 60, {0x1f,0xa5,0x5d,0xbf,0x50,0x73,0x26,0xb8,0xdf,0xb7,0x93,0xbd,0x84,0x06,0xd9,0xe6,0x59,0x01,0x7b,0x23,0xb5,0xbf,0xf9,0x4d,0xc1,0xd8,0x9f,0xee,0xb7,0x86,0x56,0x94}},
};
/* END GENERATED runtime anchors */

/* In the dyld add-image callback: the anchor checks and the patches only (no dlopen, dlsym or connection here). */
static void refuse(const char *why) {
    char msg[160];
    snprintf(msg, sizeof msg, "frostline-iosurface-oneway refused %s\n", why); say(msg);
    atomic_store(&g_state, 2);
}
static void install(const struct mach_header *header) {
    const fl_anchor_row *rows[4] = {FL_ANCHOR(iosurface_oneway_inc, header), FL_ANCHOR(iosurface_oneway_dec, header),
                                    FL_ANCHOR(iosurface_oneway_in_use, header), FL_ANCHOR(iosurface_oneway_bulk, header)};
    uint64_t to[4] = {(uint64_t)inc_hook, (uint64_t)dec_hook, (uint64_t)in_use_hook, (uint64_t)bulk_hook};
    uint32_t *site[4];
    // The pins (SHA-256 of what is in memory: the shared cache rewrites calls to other images and loads from the data
    // segments, so those are never hashed): each entry's 16 bytes (the instructions the trampolines replay), the use-count
    // word loops of Inc and Dec (what inc/dec hooks repeat, iosl_local_step), and SetBulkAttachments' size check.
    const fl_anchor_row *body[3] = {FL_ANCHOR(iosurface_oneway_inc_word, header), FL_ANCHOR(iosurface_oneway_dec_word, header),
                                    FL_ANCHOR(iosurface_oneway_bulk_size, header)};
    static const int body_of[3] = {0, 1, 3}, body_at[3] = {0x18, 0x18, 0x24};
    for (int i = 0; i < 4; i++) {   // all or none: a count sent one way must never meet an IsInUse round trip
        if (!rows[i] || rows[i]->sha_bytes != 16) { refuse("anchor"); return; }
        site[i] = (uint32_t *)((const char *)header + rows[i]->offset);
        unsigned char d[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256(site[i], 16, d);
        if (memcmp(d, rows[i]->sha256, sizeof d)) { char w[48]; snprintf(w, sizeof w, "entry-sha256 site=%d", i); refuse(w); return; }
    }
    for (int i = 0; i < 3; i++) {
        if (!body[i] || body[i]->offset != rows[body_of[i]]->offset + (uint32_t)body_at[i] || body[i]->sha_bytes < 4) { refuse("anchor"); return; }
        unsigned char d[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256((const char *)header + body[i]->offset, body[i]->sha_bytes, d);
        if (memcmp(d, body[i]->sha256, sizeof d)) { char w[48]; snprintf(w, sizeof w, "body-sha256 site=%d", i); refuse(w); return; }
    }
    // the framework's "emulated client" flag: the adrp + ldrb each of Inc (+0x10), Dec (+0x10) and SetBulkAttachments
    // (+0x1c) tests first, right before its pinned body; all three must read the same byte
    uintptr_t flag = iosl_adrp_ldrb(site[0] + 4, (uintptr_t)(site[0] + 4));
    if (!flag || iosl_adrp_ldrb(site[1] + 4, (uintptr_t)(site[1] + 4)) != flag || iosl_adrp_ldrb(site[3] + 7, (uintptr_t)(site[3] + 7)) != flag) {
        refuse("emulated-flag"); return;
    }
    uint32_t *tramp = mmap(NULL, 4096, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (tramp == MAP_FAILED) { refuse("mmap"); return; }
    // one trampoline per site (the originals run for round trips and in emulated mode): the four displaced instructions (no
    // PC-relative ones: the anchors' SHA-256 pin them), then ldr x16, #8; br x16; .quad site+16
    for (int i = 0; i < 4; i++) {
        uint32_t *t = tramp + 8 * i;
        memcpy(t, site[i], 16);
        t[4] = FL_ENTRY_LDR_X16_8; t[5] = FL_ENTRY_BR_X16;
        uint64_t back = (uint64_t)(site[i] + 4); memcpy(t + 6, &back, 8);
    }
    sys_icache_invalidate(tramp, 128);
    if (mprotect(tramp, 4096, PROT_READ | PROT_EXEC)) { munmap(tramp, 4096); refuse("tramp-protect"); return; }
    size_t pg = (size_t)getpagesize();
    for (int i = 0; i < 4; i++) {   // every site writable before any is written
        uintptr_t lo = (uintptr_t)site[i] & ~(pg - 1), hi = ((uintptr_t)site[i] + 16 + pg - 1) & ~(pg - 1);
        if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC)) {
            for (int k = 0; k <= i; k++) {
                uintptr_t l = (uintptr_t)site[k] & ~(pg - 1), h = ((uintptr_t)site[k] + 16 + pg - 1) & ~(pg - 1);
                mprotect((void *)l, h - l, PROT_READ | PROT_EXEC);
            }
            munmap(tramp, 4096); refuse("protect"); return;
        }
    }
    g_inc = (UseFn)(void *)tramp; g_dec = (UseFn)(void *)(tramp + 8); g_in_use = (InUseFn)(void *)(tramp + 16);
    g_bulk_real = (BulkFn)(void *)(tramp + 24); g_emulated = (const volatile uint8_t *)flag;
    for (int i = 0; i < 4; i++) fl_entry_write(site[i], to[i]);   // aligned stores at any site alignment: see entry_patch.h
    for (int i = 0; i < 4; i++) {
        uintptr_t lo = (uintptr_t)site[i] & ~(pg - 1), hi = ((uintptr_t)site[i] + 16 + pg - 1) & ~(pg - 1);
        mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC);
    }
    atomic_store(&g_state, 1);
    say("frostline-iosurface-oneway on version=23F77 sites=Inc,Dec,IsInUse,SetBulkAttachments\n");
}

static void added(const struct mach_header *header, intptr_t slide) {
    (void)slide;
    if (atomic_load(&g_state)) return;
    const char *name = NULL;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) if (_dyld_get_image_header(i) == header) { name = _dyld_get_image_name(i); break; }
    // the simulator's images carry the runtime root in front (DYLD_ROOT_PATH): match the framework's own path at the end
    static const char tail[] = "/System/Library/Frameworks/IOSurface.framework/IOSurface";
    size_t n = name ? strlen(name) : 0;
    if (n < sizeof tail - 1 || strcmp(name + n - (sizeof tail - 1), tail)) return;
    install(header);
}

/* FROSTLINE_IOSURFACE_ONEWAY_STATS=1: one stderr line every 5 s */
static void *stats_loop(void *arg) {
    (void)arg;
    for (;;) {
        sleep(5);
        // moved: pages whose seq moved since this process mapped them (the server's writes reach it); stuck: pages this
        // process sent counts for whose seq never moved (a copy, not the server's page)
        unsigned moved = 0, stuck = 0, n;
        pthread_mutex_lock(&g_mu);
        for (unsigned i = 0; i < g_n; i++) {
            int mv = g_tab[i].page && atomic_load(&g_tab[i].page->seq) != g_tab[i].seq0;
            moved += mv; stuck += g_tab[i].page && g_tab[i].sent && !mv;
        }
        n = g_n;
        int closed = g_closed;
        pthread_mutex_unlock(&g_mu);
        char b[300];
        snprintf(b, sizeof b, "frostline-iosurface-oneway sent=%lu local=%lu remote=%lu maps=%lu moved=%u/%u stuck=%u other=%lu refused=%lu "
                 "retired=%lu bulk=%lu closed=%d dead=%d\n", atomic_load(&g_sent), atomic_load(&g_local), atomic_load(&g_remote),
                 atomic_load(&g_maps), moved, n, stuck, atomic_load(&g_other), atomic_load(&g_refused), atomic_load(&g_retired),
                 atomic_load(&g_bulk), closed, atomic_load(&g_dead));
        say(b);
    }
    return NULL;
}

__attribute__((constructor))
static void frostline_iosurface_oneway_init(void) {
    const char *v = getenv("FROSTLINE_IOSURFACE_ONEWAY");
    if ((v && !strcmp(v, "0")) || !iosl_role_ok(FL_IOSOW_HELPER_ONLY, getenv("FROSTLINE_WK_SERVICE"))) return;   // on unless =0 (root 12-11, with #2242)
    const char *st = getenv("FROSTLINE_IOSURFACE_ONEWAY_STATS");
    if (st && !strcmp(st, "1")) { pthread_t t; if (!pthread_create(&t, NULL, stats_loop, NULL)) pthread_detach(t); }
    _dyld_register_func_for_add_image(added);
}
