/* D413 guest probe: the calls that set a file's times by microseconds. Exits 0 when every check holds.
 *   - utimes(), futimes() and utime() set the time that they are given, to the microsecond
 *   - without times both set now; futimes() read address 0 instead
 *   - microseconds outside 0 to 999999 go over into the seconds, as on a Mac
 *   - utimensat() and futimens(), which take nanoseconds, and the refusals are as before */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include <utime.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)
#define US(s, u) { .tv_sec = (s), .tv_usec = (u) }
#define NS(s, n) { .tv_sec = (s), .tv_nsec = (n) }

static struct stat now_has;      /* the file as the last failed question found it */

static int has(int file, long read_s, long read_ns, long changed_s, long changed_ns)
{
    if (fstat(file, &now_has)) return 0;
    const struct timespec *a = &now_has.st_atimespec, *m = &now_has.st_mtimespec;
    if (a->tv_sec == read_s && a->tv_nsec == read_ns && m->tv_sec == changed_s && m->tv_nsec == changed_ns) return 1;
    fprintf(stderr, "read %ld.%09ld, changed %ld.%09ld\n", a->tv_sec, a->tv_nsec, m->tv_sec, m->tv_nsec);
    return 0;
}

static int has_now(int file)
{
    long t = time(NULL);
    return !fstat(file, &now_has) && labs(t - now_has.st_atimespec.tv_sec) <= 5 && labs(t - now_has.st_mtimespec.tv_sec) <= 5;
}

int main(void)
{
    char folder[] = "/tmp/times.XXXXXX", path[64], link[64];
    CHECK(mkdtemp(folder));
    snprintf(path, sizeof(path), "%s/file", folder);
    snprintf(link, sizeof(link), "%s/link", folder);
    int file = open(path, O_CREAT | O_RDWR, 0600);
    CHECK(file >= 0 && !symlink(path, link));

    const struct timeval one[2] = { US(1000000000, 123456), US(1100000000, 999999) }, two[2] = { US(1200000000, 1), US(1300000000, 500000) };
    CHECK(!utimes(path, one) && has(file, 1000000000, 123456000, 1100000000, 999999000));
    CHECK(!futimes(file, two) && has(file, 1200000000, 1000, 1300000000, 500000000));
    CHECK(!utimes(link, one) && has(file, 1000000000, 123456000, 1100000000, 999999000));      /* the file behind the link */
    const struct utimbuf seconds = { .actime = 1400000000, .modtime = 1500000000 };
    CHECK(!utime(path, &seconds) && has(file, 1400000000, 0, 1500000000, 0));

    CHECK(!utimes(path, NULL) && has_now(file));
    CHECK(!utimes(path, one) && !futimes(file, NULL) && has_now(file));

    const struct timeval over[2] = { US(2000, 2500000), US(2000, -1) };
    CHECK(!utimes(path, over) && has(file, 2002, 500000000, 1999, 999999000));
    CHECK(!utimes(path, one) && !futimes(file, over) && has(file, 2002, 500000000, 1999, 999999000));

    const struct timespec fine[2] = { NS(1000000000, 123456789), NS(1100000000, 987654321) }, finer[2] = { NS(1200000000, 1), NS(1300000000, 999999999) };
    CHECK(!utimensat(AT_FDCWD, path, fine, 0) && has(file, 1000000000, 123456789, 1100000000, 987654321));
    CHECK(!futimens(file, finer) && has(file, 1200000000, 1, 1300000000, 999999999));

    CHECK(utimes("/tmp/times.nobody", one) == -1 && errno == ENOENT);
    CHECK(utimes("/tmp/times.nobody", NULL) == -1 && errno == ENOENT);
    CHECK(futimes(-1, one) == -1 && errno == EBADF);
    CHECK(futimes(-1, NULL) == -1 && errno == EBADF);
    CHECK(has(file, 1200000000, 1, 1300000000, 999999999));      /* a refused call changes nothing */
    close(file), unlink(link), unlink(path), rmdir(folder);
    return 0;
}
