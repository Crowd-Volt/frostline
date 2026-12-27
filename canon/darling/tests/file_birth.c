/* D409 guest probe: every call that gives a file's dates gives the time it was born. Exits 0 when every check holds.
 *   - a file made now was born now, by stat(), lstat(), fstat(), fstatat() and getattrlist() alike, and so a folder and a link
 *   - it stays when the file is written to
 *   - a time of change before the birth takes the birth with it, as on HFS+: so a copy that keeps the date of its original was
 *     born when that was changed, not when it was copied
 *   - what is not there or not open is refused as before */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/attr.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)

static int same(struct timespec a, struct timespec b) { return a.tv_sec == b.tv_sec && a.tv_nsec == b.tv_nsec; }

/* the birth of `path`, once all five calls agree on it; -1 seconds: a call failed, -2: they do not agree */
static struct timespec birth(const char *path)
{
    struct { uint32_t length; struct timespec born; } __attribute__((packed, aligned(4))) attributes;
    struct attrlist wanted = { .bitmapcount = ATTR_BIT_MAP_COUNT, .commonattr = ATTR_CMN_CRTIME };
    struct timespec failed = { .tv_sec = -1 }, differ = { .tv_sec = -2 }, by_list;
    struct stat s[4];
    memset(s, 0x5a, sizeof(s));      /* a call that leaves the field alone does not give a zero that looks like an answer */
    int file = open(path, O_RDONLY | O_SYMLINK);
    int bad = file < 0 || stat(path, &s[0]) || lstat(path, &s[1]) || fstat(file, &s[2]) || fstatat(AT_FDCWD, path, &s[3], AT_SYMLINK_NOFOLLOW)
        || getattrlist(path, &wanted, &attributes, sizeof(attributes), FSOPT_NOFOLLOW);
    if (file >= 0) close(file);
    if (bad) return failed;
    memcpy(&by_list, &attributes.born, sizeof(by_list));
    for (int i = 1; i < 4; i++)
        if (!same(s[i].st_birthtimespec, s[1].st_birthtimespec)) return differ;
    if (!S_ISLNK(s[1].st_mode) && !same(s[0].st_birthtimespec, s[1].st_birthtimespec)) return differ;
    return same(by_list, s[1].st_birthtimespec) ? by_list : differ;
}

static int now_or_so(struct timespec t) { return labs(time(NULL) - t.tv_sec) <= 5; }

int main(void)
{
    char folder[] = "/tmp/birth.XXXXXX", path[64], link[64];
    struct stat s;
    CHECK(mkdtemp(folder));
    snprintf(path, sizeof(path), "%s/file", folder);
    snprintf(link, sizeof(link), "%s/link", folder);
    int file = open(path, O_CREAT | O_RDWR, 0600);
    CHECK(file >= 0 && !symlink("nowhere", link));

    struct timespec born = birth(path);
    CHECK(now_or_so(born));
    CHECK(now_or_so(birth(folder)));
    memset(&s, 0x5a, sizeof(s));
    CHECK(!lstat(link, &s) && now_or_so(s.st_birthtimespec));

    usleep(30000);
    CHECK(write(file, "later", 5) == 5 && !fstat(file, &s));
    CHECK(same(birth(path), born) && (s.st_mtimespec.tv_sec > born.tv_sec || s.st_mtimespec.tv_nsec > born.tv_nsec));

    struct timeval old[2] = { { .tv_sec = 1000000000 }, { .tv_sec = 1000000000 } };
    CHECK(!utimes(path, old));
    born = birth(path);
    CHECK(born.tv_sec == 1000000000 && born.tv_nsec == 0);

    CHECK(stat("/tmp/birth.nobody", &s) == -1 && errno == ENOENT);
    CHECK(lstat("/tmp/birth.nobody", &s) == -1 && errno == ENOENT);
    CHECK(fstat(-1, &s) == -1 && errno == EBADF);
    CHECK(fstat(-100, &s) == -1 && errno == EBADF);
    close(file), unlink(link), unlink(path), rmdir(folder);
    return 0;
}
