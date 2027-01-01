#!/usr/bin/env bash
# D476: default workqueue concurrent batch delivery slots and per-delivery Mach message copies.
set -euo pipefail
darling=$(realpath "${1:?usage: run_wq_batch_delivery_test.sh DARLING_TREE}")
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT

python3 - "$src" "$tmp/cut.inc" <<'PY'
import sys
s = open(sys.argv[1]).read()
start = s.index("#define WQ_BATCH_SLOTS")
end = s.index("static void *pump(", start)
open(sys.argv[2], "w").write(s[start:end])
PY

cat > "$tmp/probe.c" <<'C'
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define EVENT_LIMIT 64
#define EVFILT_MACHPORT (-8)
#define EV_DELETE 0x0002
#define KEVENT_FLAG_IMMEDIATE 0x001
#define KEVENT_FLAG_ERROR_EVENTS 0x002
#define WQOPS_QUEUE_REQTHREAD_FOR_KEVENT 0x100020

typedef int os_unfair_lock;
#define OS_UNFAIR_LOCK_INIT 0
static void os_unfair_lock_lock(os_unfair_lock *l) { (void)l; }
static void os_unfair_lock_unlock(os_unfair_lock *l) { (void)l; }

struct kevent64_s {
    uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags;
    int64_t data; uint64_t udata; uint64_t ext[2];
};
struct kevent_qos_s {
    uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags;
    int32_t qos; uint64_t udata; uint64_t fflags2; uint64_t xflags;
    int64_t data; uint64_t ext[4];
};
struct wq_kevent_data {
    struct kevent_qos_s *events; int nevents; int capacity; int sem;
    uint64_t workloop_id; uint32_t servicer;
    void (*returned)(struct wq_kevent_data *);
};

static int default_kq = 7;
static os_unfair_lock state_lock = OS_UNFAIR_LOCK_INIT;
static void to64(const struct kevent_qos_s *a, struct kevent64_s *b) {
    *b = (struct kevent64_s){ .ident = a->ident, .filter = a->filter, .flags = a->flags,
        .fflags = a->fflags, .data = a->data, .udata = a->udata, .ext = { a->ext[0], a->ext[1] } };
}
static int remembered;
static int remember(const struct kevent_qos_s *e) { (void)e; remembered++; return 0; }
static int kevent_changes_applied;
static long sys_kevent64(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned flags, const struct timespec *to) {
    (void)kq; (void)ch; (void)ev; (void)nev; (void)flags; (void)to;
    kevent_changes_applied += nch;
    return 0;
}
static int sem_down(int *sem, int timeout) {
    (void)timeout;
    if (*sem <= 0) { fprintf(stderr, "unexpected block in single-threaded test\n"); abort(); }
    (*sem)--;
    return 1;
}
static void sem_up(int *sem) { (*sem)++; }
static void wl_eagain_backoff(int site, unsigned attempt) { (void)site; (void)attempt; }
#define __simple_printf printf
#define __simple_abort abort

static struct wq_kevent_data *delivered[64];
static int delivered_n;
static long sys_workq_kernreturn(int opts, void *item, int affinity, int prio) {
    (void)opts; (void)affinity; (void)prio;
    delivered[delivered_n++] = (struct wq_kevent_data *)item;
    return 0;
}

#include "cut.inc"

#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL %s (line %d)\n", msg, __LINE__); return 1; } else { printf("PASS %s\n", msg); } } while (0)

int main(void) {
    // 1. Two concurrent Mach-port deliveries share the same source buffer; mutating the source
    //    between deliveries must not corrupt the first delivery's message or auxiliary data.
    unsigned char shared_buf[64];
    memset(shared_buf, 0x11, 32);
    memset(shared_buf + 32, 0xAA, 16);
    struct kevent_qos_s ev1 = { .ident = 0x100, .filter = EVFILT_MACHPORT, .fflags = 0,
        .ext = { (uint64_t)(uintptr_t)shared_buf, 32, 0, 16 } };
    wq_deliver_batch(&ev1, 1, 0x8ff);

    // Overwrite source buffer as the next poll would
    memset(shared_buf, 0x22, 32);
    memset(shared_buf + 32, 0xBB, 16);
    struct kevent_qos_s ev2 = { .ident = 0x100, .filter = EVFILT_MACHPORT, .fflags = 0,
        .ext = { (uint64_t)(uintptr_t)shared_buf, 32, 0, 16 } };
    wq_deliver_batch(&ev2, 1, 0x8ff);

    CHECK(delivered_n == 2 && delivered[0] != delivered[1], "concurrent-distinct-slots");
    const unsigned char *p1 = (const unsigned char *)(uintptr_t)delivered[0]->events[0].ext[0];
    const unsigned char *p2 = (const unsigned char *)(uintptr_t)delivered[1]->events[0].ext[0];
    CHECK(p1 != shared_buf && p2 != shared_buf && p1 != p2, "distinct-copied-buffers");
    CHECK(p1[0] == 0x11 && p1[31] == 0x11 && p1[32] == 0xAA && p1[47] == 0xAA, "first-msg-and-aux-preserved");
    CHECK(p2[0] == 0x22 && p2[31] == 0x22 && p2[32] == 0xBB && p2[47] == 0xBB, "second-msg-and-aux-preserved");

    // 2. Returning batch 1 while batch 0 is still held applies batch 1's changes and frees slot 1
    delivered[1]->nevents = 1;
    delivered[1]->returned(delivered[1]);
    CHECK(kevent_changes_applied == 1 && remembered == 1 && wq_batch_free_sem == WQ_BATCH_SLOTS - 1,
          "out-of-order-return-applies-changes-and-frees-slot");

    // 3. Returning batch 0 restores full pool capacity
    delivered[0]->nevents = 0;
    delivered[0]->returned(delivered[0]);
    CHECK(wq_batch_free_sem == WQ_BATCH_SLOTS, "all-slots-returned");

    // 4. Fill all WQ_BATCH_SLOTS concurrently and drain them cleanly
    delivered_n = 0;
    struct kevent_qos_s fev = { .ident = 5, .filter = -1 };
    for (int i = 0; i < WQ_BATCH_SLOTS; i++) wq_deliver_batch(&fev, 1, 0x8ff);
    CHECK(delivered_n == WQ_BATCH_SLOTS && wq_batch_free_sem == 0, "fill-all-48-slots");
    for (int i = 0; i < WQ_BATCH_SLOTS; i++) {
        delivered[i]->nevents = 0;
        delivered[i]->returned(delivered[i]);
    }
    CHECK(wq_batch_free_sem == WQ_BATCH_SLOTS, "drain-all-48-slots");
    return 0;
}
C

"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror -Wno-unused-function -I"$tmp" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
