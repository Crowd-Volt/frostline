/* D281 guest probe: kern.proc.* in a prefix without /proc. Exits 0 when every check holds.
 * The first block is Apple's "is a debugger attached?" check (QA1361) as Stripe's 3DS2 SDK runs it: sysctl KERN_PROC_PID of
 * getpid(), then assert(junk == 0). It used to fail with ENOENT, so the SDK aborted the app (status 134). */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef P_TRACED
#define P_TRACED 0x00000800
#endif
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)

int main(void)
{
    pid_t self = getpid();
    int mib[4] = {CTL_KERN, KERN_PROC, KERN_PROC_PID, self};
    struct kinfo_proc info;
    size_t size = sizeof(info);

    memset(&info, 0, sizeof(info));
    CHECK(sysctl(mib, 4, &info, &size, NULL, 0) == 0);
    CHECK(size == sizeof(info));
    CHECK(info.kp_proc.p_pid == self);
    CHECK((info.kp_proc.p_flag & P_TRACED) == 0);

    /* the start time SDKs time the launch with (Sentry, Firebase, Datadog): in the past, within the last day, not 1970 */
    struct timeval now;
    gettimeofday(&now, NULL);
    CHECK(info.kp_proc.p_starttime.tv_sec > 1000000000);
    CHECK(info.kp_proc.p_starttime.tv_sec <= now.tv_sec);
    CHECK(now.tv_sec - info.kp_proc.p_starttime.tv_sec < 86400);
    CHECK(info.kp_proc.p_nice >= -20 && info.kp_proc.p_nice <= 20);

    /* oldp NULL asks for the size only; the incoming length is not read; XNU adds five entries of room */
    size = sizeof(info);
    CHECK(sysctl(mib, 4, NULL, &size, NULL, 0) == 0);
    CHECK(size >= sizeof(info));
    size = 0;
    CHECK(sysctl(mib, 4, NULL, &size, NULL, 0) == 0);
    CHECK(size >= sizeof(info));

    /* a buffer that is too small: ENOMEM, as in XNU */
    size = sizeof(info) - 1;
    CHECK(sysctl(mib, 4, &info, &size, NULL, 0) == -1 && errno == ENOMEM);

    /* init is a task of the host, not of this prefix, and a pid that does not exist: success, no data */
    static const int others[2] = {1, 99999999};
    for (int i = 0; i < 2; i++) {
        mib[3] = others[i];
        size = sizeof(info);
        CHECK(sysctl(mib, 4, &info, &size, NULL, 0) == 0);
        CHECK(size == 0);
    }

    /* kern.proc.all is three elements; the listing has this process and none of the box's other processes */
    int all[3] = {CTL_KERN, KERN_PROC, KERN_PROC_ALL};
    size_t need = 0;
    CHECK(sysctl(all, 3, NULL, &need, NULL, 0) == 0);
    CHECK(need >= sizeof(struct kinfo_proc));
    size_t have = need * 2 + sizeof(struct kinfo_proc) * 8;
    struct kinfo_proc *list = malloc(have);
    CHECK(list != NULL);
    CHECK(sysctl(all, 3, list, &have, NULL, 0) == 0);
    size_t n = have / sizeof(struct kinfo_proc);
    CHECK(n >= 1);
    int found = 0;
    for (size_t i = 0; i < n; i++) {
        CHECK(list[i].kp_proc.p_pid != 1);
        found += list[i].kp_proc.p_pid == self;
    }
    CHECK(found == 1);
    free(list);

    /* Apple's list loop (QA1123): size, allocate, fetch, retry only on ENOMEM */
    struct kinfo_proc *got = NULL;
    size_t got_len = 0;
    int err, attempts = 0;
    do {
        CHECK(sysctl(all, 3, NULL, &got_len, NULL, 0) == 0);
        free(got);
        got = malloc(got_len);
        CHECK(got != NULL);
        err = sysctl(all, 3, got, &got_len, NULL, 0) == -1 ? errno : 0;
        attempts++;
    } while (err == ENOMEM && attempts < 8);
    CHECK(err == 0);
    found = 0;
    for (size_t i = 0; i < got_len / sizeof(struct kinfo_proc); i++)
        found += got[i].kp_proc.p_pid == self;
    CHECK(found == 1);
    free(got);
    return 0;
}
