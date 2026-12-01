/* D288 guest probe: a kqueue watching a directory with EVFILT_VNODE / NOTE_WRITE (what DispatchSource.makeFileSystemObjectSource
 * does on a folder). An entry added, removed or renamed is a write of the directory; a listing of the directory does not end
 * the watch; a child's own data changing is not a write of the directory; closing the descriptor ends the watch.
 * Exits 0 when every check holds. */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)

static char dir[64];

static void touch(const char *name, const char *data)
{
    char path[128];
    snprintf(path, sizeof path, "%s/%s", dir, name);
    int fd = open(path, O_CREAT | O_WRONLY | O_APPEND, 0600);
    if (fd >= 0) {
        if (data) (void)!write(fd, data, strlen(data));
        close(fd);
    }
}

/* the next event's fflags within `ms`, or -1 when none arrives */
static int next_event(int kq, int ident, int ms)
{
    struct kevent ev;
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    int n = kevent(kq, NULL, 0, &ev, 1, &ts);
    if (n <= 0) return -1;
    if (ev.ident != (uintptr_t)ident || ev.filter != EVFILT_VNODE) return -2;
    return (int)ev.fflags;
}

static void settle(int kq, int ident) { while (next_event(kq, ident, 150) >= 0) {} }

int main(void)
{
    snprintf(dir, sizeof dir, "dirwatch.XXXXXX");
    CHECK(mkdtemp(dir) != NULL);
    touch("existing", "x");

    int kq = kqueue();
    CHECK(kq >= 0);
    {   /* a watch on a regular file registers at all (a prefix has no /proc: the watch used to fail with EBADF) */
        char fpath[128];
        snprintf(fpath, sizeof fpath, "%s/existing", dir);
        int ffd = open(fpath, O_RDONLY);
        CHECK(ffd >= 0);
        struct kevent fc;
        EV_SET(&fc, ffd, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE | NOTE_DELETE, 0, NULL);
        CHECK(kevent(kq, &fc, 1, NULL, 0, NULL) == 0);
        close(ffd);
    }

    int fd = open(dir, O_RDONLY | O_DIRECTORY);
    CHECK(fd >= 0);
    struct kevent change;
    EV_SET(&change, fd, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE, 0, NULL);
    CHECK(kevent(kq, &change, 1, NULL, 0, NULL) == 0);

    /* an entry is added */
    touch("added", NULL);
    int fl = next_event(kq, fd, 3000);
    CHECK(fl >= 0 && (fl & NOTE_WRITE));
    settle(kq, fd);

    /* listing the directory does not end the watch */
    DIR *d = opendir(dir);
    CHECK(d != NULL);
    while (readdir(d)) {}
    closedir(d);
    CHECK(next_event(kq, fd, 300) < 0);
    touch("added2", NULL);
    fl = next_event(kq, fd, 3000);
    CHECK(fl >= 0 && (fl & NOTE_WRITE));
    settle(kq, fd);

    /* an entry is removed, an entry is renamed */
    char a[128], b[128];
    snprintf(a, sizeof a, "%s/added", dir);
    CHECK(unlink(a) == 0);
    fl = next_event(kq, fd, 3000);
    CHECK(fl >= 0 && (fl & NOTE_WRITE));
    settle(kq, fd);
    snprintf(a, sizeof a, "%s/added2", dir);
    snprintf(b, sizeof b, "%s/renamed", dir);
    CHECK(rename(a, b) == 0);
    fl = next_event(kq, fd, 3000);
    CHECK(fl >= 0 && (fl & NOTE_WRITE));
    settle(kq, fd);

    /* a child's own data changing is not a write of the directory */
    touch("existing", "more");
    CHECK(next_event(kq, fd, 400) < 0);

    /* closing the descriptor ends the watch: no event, no fault, for what happens next */
    CHECK(close(fd) == 0);
    touch("after-close", NULL);
    CHECK(next_event(kq, fd, 400) < 0);
    close(kq);

    snprintf(a, sizeof a, "%s/existing", dir); unlink(a);
    snprintf(a, sizeof a, "%s/renamed", dir); unlink(a);
    snprintf(a, sizeof a, "%s/after-close", dir); unlink(a);
    rmdir(dir);
    printf("kqueue_dirwatch ok\n");
    return 0;
}
