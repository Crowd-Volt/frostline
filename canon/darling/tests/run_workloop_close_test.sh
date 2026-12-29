#!/usr/bin/env bash
# D469: a close() of a number that no workloop has a note for takes no lock and looks through no record, and every note of a number that is closed
# is still ended. The tree's own darling_workloop_fd_close_begin, darling_workloop_fd_closed and what they keep are taken from kevent_qos.c; the
# records, the lock and the pumps are stand-ins.    run_workloop_close_test.sh DARLING_TREE
set -euo pipefail
darling=$(realpath "${1:?usage: run_workloop_close_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
python3 - "$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c" > "$tmp/cut.inc" <<'P'
import sys
s = open(sys.argv[1]).read()
a = s.index('static int wl_fd_notes_seen;')
b = s.index('/* Call with wl_lock held after the backend refused a removal with ENOENT.')
print(s[a:b])
print('#define NOTED %d' % ('wl_fd_note(' in s[a:b]))
# the stand-in's note() sets the bit as the tree does: before the backend hears of the note, for every kind that a close() ends
change = s[s.index('static int wl_native_change_inner(uint64_t id,struct kevent_qos_s *e) {'):]
change = change[:change.index('\n}\n')]
sets, tells = change.find('else if(is_fd)wl_fd_note(e->ident,1);'), change.find('long ret=sys_kevent64(w->native_kq,&in,1,&out,1,')
kinds = 'int is_fd=wl_filter_is_fd(e->filter) || e->filter==EVFILT_VNODE;' in change
if 'wl_fd_note(' in s[a:b] and not (kinds and 0 <= sets < tells):
    sys.exit('ROW FAIL a note that is made sets the bit of its number before the backend hears of it')
P
cat > "$tmp/t.c" <<'C'
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef int os_unfair_lock;
#define OS_UNFAIR_LOCK_INIT 0
static long locks, records;
static os_unfair_lock wl_lock;
static void os_unfair_lock_lock(os_unfair_lock *l) { if (*l) abort(); *l = 1; locks++; }
static void os_unfair_lock_unlock(os_unfair_lock *l) { if (!*l) abort(); *l = 0; }
#define EVFILT_READ (-1)
#define EVFILT_TIMER (-7)
#define EVFILT_VNODE (-4)
enum { NOTES = 4, RECORDS = 50 };
struct wl_native_note { int used; uint64_t ident, udata; int16_t filter; uint64_t identity; int closed; };
struct wl_record { uint64_t id; int used, native_created, woken, kicked, released; struct wl_native_note notes[NOTES]; } table[RECORDS];
static int wl_hwm = RECORDS;
static uint64_t wl_next_generation;
static int wl_watch_fd __attribute__((unused)); /* D471: what resting workloops are watched with; the child of a fork forgets it */
static void *wl_helpers __attribute__((unused)); static int wl_helpers_resting __attribute__((unused)); /* D472: and the threads that rest */
#define WLR(i) (records++, &table[i])
#define WL_NN(w, j) (&(w)->notes[j])
#define wl_ncap(w) NOTES
static int wl_filter_is_fd(int f) { return f == EVFILT_READ; }
static unsigned long long __frostline_diag_due(unsigned long long *n, int most) { return ++*n <= (unsigned)most ? *n : 0; }
#define __simple_fprintf(...) ((void)0)
static void wl_native_kick(struct wl_record *w) { w->kicked++; }
static void wl_release_if_unused(struct wl_record *w) { w->released++; }
static void wl_notify_superseded(struct wl_record *w) { w->woken++; }
#include "cut.inc"
#define begin(fd) darling_workloop_fd_close_begin()
#if !NOTED
static void wl_fd_note(uint64_t fd, int noted) { (void)fd; (void)noted; }
#endif

static int bad;
static void row(const char *what, int ok) { printf("ROW %s %s\n", ok ? "PASS" : "FAIL", what); bad |= !ok; }
static struct wl_native_note *note(int r, int j, int fd, int filter) /* as wl_native_change_inner: under the lock, the number first */
{
    os_unfair_lock_lock(&wl_lock);
    __atomic_store_n(&wl_fd_notes_seen, 1, __ATOMIC_RELEASE);
    if (filter != EVFILT_TIMER) wl_fd_note(fd, 1);
    table[r].used = table[r].native_created = 1;
    table[r].notes[j] = (struct wl_native_note){ .used = 1, .ident = fd, .filter = filter, .identity = ++wl_next_generation };
    os_unfair_lock_unlock(&wl_lock);
    return &table[r].notes[j];
}
static void closes(int fd) { darling_workloop_fd_closed(fd, begin(fd)); }

int main(void)
{
    struct wl_native_note *a = note(3, 1, 7, EVFILT_READ), *b = note(40, 0, 7, EVFILT_VNODE), *c = note(9, 2, 7, EVFILT_TIMER), *d = note(9, 0, 8, EVFILT_READ);
    locks = records = 0;
    for (int fd = 100; fd < 1100; fd++) closes(fd);
    row("a thousand closes of numbers nobody watches: no lock, no record looked at", locks == 0 && records == 0);
    closes(7);
    row("both notes of the number that is closed are ended, a timer of that number and another number are not", a->closed && b->closed && !c->closed && !d->closed);
    row("their workloops are told", table[3].woken == 1 && table[3].kicked == 1 && table[3].released == 1 && table[40].woken == 1 && table[9].woken == 0);
    locks = records = 0;
    closes(7);
    row("the number closed again: nothing to do", locks == 0 && records == 0);
    a = note(3, 1, 7, EVFILT_READ);
    closes(7);
    row("used and watched again: ended again", a->closed);
    uint64_t before;
    a = note(3, 1, 7, EVFILT_READ);
    before = begin(7);
    b = note(5, 0, 7, EVFILT_READ);
    darling_workloop_fd_closed(7, before);
    row("a note that is made while the number is being closed stays", a->closed && !b->closed);
    closes(7);
    row("and ends with the next close", b->closed);
    int high = 1 << 20;
    a = note(6, 0, 65535, EVFILT_READ); b = note(6, 1, 65536, EVFILT_READ); c = note(6, 2, high, EVFILT_READ);
    closes(65535); closes(65536);
    row("the last number of the bits and the first behind them", a->closed && b->closed && !c->closed);
    closes(high);
    row("a very high number", c->closed);
    closes(-1);
    note(3, 1, 7, EVFILT_READ);
    wl_watch_fd = 9; wl_helpers = table; wl_helpers_resting = 3;
    darling_workloop_atfork_child();
    row("nor the parent's set, whose number may be another file by now, nor its resting threads, which nobody would wake", wl_watch_fd == -1 && !wl_helpers && !wl_helpers_resting);
    locks = 0;
    closes(7);
    row("the child of a fork has no notes to end", locks == 0);
    return bad;
}
C
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -Wno-unused-function -Wno-unused-value -fsanitize=undefined,address -I"$tmp" -o "$tmp/t" "$tmp/t.c"
"$tmp/t"
