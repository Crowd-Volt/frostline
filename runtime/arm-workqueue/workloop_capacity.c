/* Genuine workloop ID capacity, isolated from per-loop dispatcher creation.
 * Deleting a request knote is not destruction of its dynamic workloop. This
 * experiment requires 256 distinct IDs; it makes no reclamation/parity claim. */
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

struct event {
    uint64_t ident;
    int16_t filter;
    uint16_t flags;
    int32_t qos;
    uint64_t udata;
    uint32_t fflags, xflags;
    int64_t data;
    uint64_t ext[4];
};
_Static_assert(sizeof(struct event) == 72, "actual kevent_qos ABI");
extern int kevent_id(uint64_t, const struct event *, int, struct event *, int,
    void *, size_t *, unsigned);
struct config {
    uint32_t flags, version;
    void (*kevent_cb)(void **, int *);
    void (*workloop_cb)(uint64_t *, void **, int *);
    void (*workq_cb)(unsigned long);
    uint64_t serialno, label;
};
extern int pthread_workqueue_setup(struct config *, size_t);

enum { ROUNDS = 256, WORKLOOP = -17, REQUEST_NOTES = 0x111 };
static const char *nonce;
static uint64_t base, control_token;
static _Atomic unsigned callbacks;

static void wrong_k(void **p, int *n) { (void)p; (void)n; _exit(80); }
static void wrong_q(unsigned long p) { (void)p; _exit(81); }
static void delivered(uint64_t *id, void **p, int *n) {
    struct event *e = *p;
    if (*id != base || *n != 1 || e->filter != WORKLOOP ||
        e->ident != base || e->udata != control_token ||
        (e->flags & (EV_ERROR | EV_EOF))) _exit(82);
    *n = 0; /* Main explicitly deletes the still-present request below. */
    if (atomic_fetch_add(&callbacks, 1) != 0) _exit(83);
}

static struct event note(uint64_t id, uint64_t token, unsigned flags) {
    return (struct event){ .ident = id, .filter = WORKLOOP, .flags = flags,
        .qos = (int32_t)0x800010ffU, .udata = token, .fflags = REQUEST_NOTES };
}

static int attributed_error(const struct event *in, const struct event *out,
        int error) {
    return out->ident == in->ident && out->filter == in->filter &&
        out->flags == (in->flags | EV_ERROR) && out->qos == in->qos &&
        out->udata == in->udata && out->fflags == in->fflags &&
        out->xflags == in->xflags && out->data == error &&
        !memcmp(out->ext, in->ext, sizeof(in->ext));
}

static int apply(uint64_t id, struct event *change, int expected,
        const char *phase, unsigned index, const char *operation) {
    /* Separate buffers and a saved request prevent a returned EV_ERROR from
     * being misreported as the original input (the app trace aliases them). */
    struct event saved = *change, out = {0};
    errno = 0;
    int n = kevent_id(id, change, 1, &out, 1, NULL, NULL, 0x403);
    int error = errno;
    int unchanged = !memcmp(change, &saved, sizeof(saved));
    int ok = unchanged && !error && (expected ?
        (n == 1 && attributed_error(&saved, &out, expected)) : n == 0);
    if (!ok) {
        printf("workloop-capacity-refusal nonce=%s phase=%s index=%u operation=%s "
            "id=%llx n=%d errno=%d input_flags=%x input_fflags=%x "
            "input_data=%lld output_flags=%x output_fflags=%x output_data=%lld "
            "input_unchanged=%d enospc_attributed=%d\n",
            nonce, phase, index, operation, (unsigned long long)id, n, error,
            saved.flags, saved.fflags, (long long)saved.data,
            out.flags, out.fflags, (long long)out.data, unchanged,
            n == 1 && attributed_error(&saved, &out, ENOSPC));
    }
    return ok;
}

static int lifecycle(uint64_t id, uint64_t token, const char *phase,
        unsigned index) {
    struct event change = note(id, token, EV_ADD | EV_DISABLE);
    if (!apply(id, &change, 0, phase, index, "add-disabled")) return 0;
    change.flags = EV_DELETE;
    if (!apply(id, &change, 0, phase, index, "delete-owned")) return 0;
    if (!apply(id, &change, ENOENT, phase, index, "missing-delete")) return 0;
    if (atomic_load(&callbacks) != 1) return 0;
    printf("workloop-capacity-round nonce=%s phase=%s index=%u id=%llx "
        "added=1 deleted=1 missing-delete=1 callbacks=1\n",
        nonce, phase, index, (unsigned long long)id);
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    setbuf(stdout, NULL);
    nonce = argv[2];
    uint64_t seed = strtoull(nonce, NULL, 16);
    base = (seed & 0x0000fffffffff000ULL) | 0x100000000ULL;
    control_token = seed ^ 0x9e3779b97f4a7c15ULL;
    struct config cfg = { .version = 2, .kevent_cb = wrong_k,
        .workloop_cb = delivered, .workq_cb = wrong_q };
    if (pthread_workqueue_setup(&cfg, sizeof(cfg))) return 3;

    struct event change = note(base, control_token, EV_ADD | EV_ENABLE);
    if (!apply(base, &change, 0, "positive", 0, "add-enabled")) return 4;
    for (unsigned i = 0; !atomic_load(&callbacks) && i < 2000; i++) usleep(1000);
    if (atomic_load(&callbacks) != 1) return 5;
    change.flags = EV_DELETE;
    if (!apply(base, &change, 0, "positive", 0, "delete-owned")) return 6;
    printf("workloop-capacity-positive nonce=%s id=%llx callbacks=1 request-deleted=1\n",
        nonce, (unsigned long long)base);

    for (unsigned i = 0; i < ROUNDS; i++)
        if (!lifecycle(base, control_token ^ (i + 1), "reuse", i)) return 10;
    for (unsigned i = 0; i < ROUNDS; i++)
        if (!lifecycle(base + i + 1, control_token ^ (0x10000ULL + i),
                "distinct", i)) return 11;
    usleep(30000);
    if (atomic_load(&callbacks) != 1) return 12;
    printf("workloop-capacity-complete nonce=%s reuse=256 distinct=256 "
        "callbacks=1 disabled-callbacks=0 request-deletions=513 "
        "dynamic-workloop-destruction-tested=0\n", nonce);
    return 0;
}
