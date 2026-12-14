/* D363 guest probe: the cooperative workqueue pool is as wide as the CPUs (hw.activecpu), as XNU makes it.
 * Each case queues work items that block their thread and counts how many run at once:
 *   - cooperative: 2 x CPUs + 2 items on the cooperative global queue run at most CPUs at a time, twice in a row (a
 *     worker gives its place back when it returns);
 *   - plain: the same items on the plain global queue run more than CPUs at a time (only the cooperative pool is capped);
 *   - qos: with the utility cooperative pool full, one user-initiated cooperative item starts at once (a higher QoS is
 *     not held behind a full lower one).
 * Prints one ROW per case and a VERDICT line; exits 0 when every case holds. */
#include <dispatch/dispatch.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

#define DISPATCH_QUEUE_COOPERATIVE 0x4ull   /* libdispatch's private flag for dispatch_get_global_queue */

static int failures;

static uint64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

static int active_cpus(void)
{
    int n = 0;
    size_t len = sizeof n;
    if (sysctlbyname("hw.activecpu", &n, &len, NULL, 0) != 0 || n <= 0)
        return -1;
    return n;
}

static atomic_int live, peak;

static void enter(void)
{
    int v = atomic_fetch_add(&live, 1) + 1;
    int p = atomic_load(&peak);
    while (v > p && !atomic_compare_exchange_weak(&peak, &p, v)) {}
}

/* Runs `items` items that each block `block_ms` on `q`; returns the peak, or -1 if they did not all finish in time. */
static int width_of(dispatch_queue_t q, int items, int block_ms, uint64_t* wall_ms)
{
    atomic_store(&live, 0);
    atomic_store(&peak, 0);
    dispatch_group_t g = dispatch_group_create();
    uint64_t t0 = now_ms();
    for (int i = 0; i < items; i++)
        dispatch_group_async(g, q, ^{
            enter();
            usleep((useconds_t)block_ms * 1000);
            atomic_fetch_sub(&live, 1);
        });
    long late = dispatch_group_wait(g, dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC));
    *wall_ms = now_ms() - t0;
    return late ? -1 : atomic_load(&peak);
}

static void check(int ok, const char* what)
{
    if (!ok) {
        failures++;
        printf("ROW FAIL %s\n", what);
    }
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    int cpus = active_cpus();
    if (cpus <= 0) {
        printf("ROW FAIL hw.activecpu unreadable\nVERDICT workqueue_coop_width FAIL\n");
        return 1;
    }
    int items = 2 * cpus + 2;
    uint64_t wall;
    dispatch_queue_t coop = dispatch_get_global_queue(QOS_CLASS_DEFAULT, DISPATCH_QUEUE_COOPERATIVE);
    dispatch_queue_t plain = dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0);
    check(coop != NULL && coop != plain, "the cooperative global queue exists");

    for (int round = 1; round <= 2; round++) {
        int p = width_of(coop, items, 200, &wall);
        printf("ROW cooperative round=%d cpus=%d items=%d peak=%d wall_ms=%llu\n", round, cpus, items, p,
               (unsigned long long)wall);
        check(p >= 1, "cooperative items all finish");
        check(p <= cpus, "cooperative items run at most CPUs at a time");
    }

    int p = width_of(plain, items, 200, &wall);
    printf("ROW plain cpus=%d items=%d peak=%d wall_ms=%llu\n", cpus, items, p, (unsigned long long)wall);
    check(p > cpus, "plain items run more than CPUs at a time");

    /* Fill the utility cooperative pool, then one user-initiated cooperative item. */
    dispatch_queue_t low = dispatch_get_global_queue(QOS_CLASS_UTILITY, DISPATCH_QUEUE_COOPERATIVE);
    dispatch_queue_t high = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, DISPATCH_QUEUE_COOPERATIVE);
    dispatch_group_t g = dispatch_group_create();
    static atomic_int low_started;
    atomic_store(&low_started, 0);
    for (int i = 0; i < items; i++)
        dispatch_group_async(g, low, ^{
            atomic_fetch_add(&low_started, 1);
            usleep(800000);
        });
    usleep(150000);
    int low_running = atomic_load(&low_started);
    __block uint64_t started = 0;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    uint64_t t0 = now_ms();
    dispatch_async(high, ^{
        started = now_ms();
        dispatch_semaphore_signal(done);
    });
    long late = dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
    long long start_ms = late ? -1 : (long long)(started - t0);
    printf("ROW qos low_items=%d low_running=%d high_start_ms=%lld\n", items, low_running, start_ms);
    check(!late && start_ms < 400, "a user-initiated cooperative item starts while utility ones block");
    check(dispatch_group_wait(g, dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC)) == 0, "utility items all finish");

    printf("VERDICT workqueue_coop_width %s\n", failures ? "FAIL" : "PASS");
    return failures ? 1 : 0;
}
