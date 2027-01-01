/* `up --secret-env` values for the app child, read from the 0600 file run.py writes in the prefix (frames/.fl-child-env).
 *
 * NAME<TAB>value lines. They are never in a process's environment before the app child's: the hosted daemons inherit that and dump
 * it to frames/<job>-spawn-env.txt. frames/ belongs to the phone, so whatever lies at the name is checked before a byte of it is
 * used: a regular file, never through a link, of the account this process runs as, that nobody else may read. It is removed
 * whatever it held. All of its lines are checked before the first is set. Before all that this process gives up core files, for itself
 * and for all it starts: a phone that waited for its app was started before anybody knew of the values. The values are never printed: a refusal names its reason.
 * Plain C and POSIX, no Darwin or Linux specifics: tests/test_secret_env_file.py builds it with the host cc. */
#ifndef ARM_DISPLAY_SECRET_ENV_FILE_H
#define ARM_DISPLAY_SECRET_ENV_FILE_H
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

#define SECRET_ENV_FILE "/frames/.fl-child-env"   /* run.py CHILD_SECRET_ENV: the one name a warm phone's bind may give */
#define SECRET_ENV_FILE_MAX_BYTES (2 * 1024 * 1024)

/* zero N bytes at P in a way the compiler keeps before a free() */
static void fl_secret_env_wipe(void *p, size_t n) {
    volatile unsigned char *v = p;
    while (n--) *v++ = 0;
}

/* The owner of what this process makes, told as fstat tells a file's: getuid() answers the phone's user, not the account's. */
static int fl_secret_env_owner(uid_t *owner) {
    int p[2];
    struct stat st;
    if (pipe(p)) return -1;
    int bad = fstat(p[0], &st);
    close(p[0]); close(p[1]);
    if (!bad) *owner = st.st_uid;
    return bad;
}

/* TEXT (LEN bytes and a NUL, changed) into this process's environment. 0, or -1 with *why; nothing is set unless every line is right. */
static int fl_secret_env_set(char *text, size_t len, int *count, const char **why) {
    *why = "format";
    if (!len || text[len - 1] != '\n' || memchr(text, 0, len)) return -1;
    for (char *l = text, *end; l < text + len; l = end + 1) {
        end = strchr(l, '\n');
        char *tab = memchr(l, '\t', (size_t)(end - l));
        if (!tab || tab == l || memchr(l, '=', (size_t)(tab - l))) return -1;
    }
    *why = "setenv";
    for (char *l = text, *end; l < text + len; l = end + 1) {
        end = strchr(l, '\n');
        char *tab = strchr(l, '\t');
        *end = *tab = 0;
        if (setenv(l, tab + 1, 1)) return -1;
        ++*count;
    }
    return 0;
}

/* Read PATH, remove it, and set its lines in this process's environment. 0, or -1 with *why. */
static int fl_secret_env_load(const char *path, int *count, const char **why) {
    *count = 0;
    struct rlimit none = {0, 0};
    if (setrlimit(RLIMIT_CORE, &none)) { *why = "core-limit"; unlink(path); return -1; }
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK), bad = -1;   /* NONBLOCK: a FIFO there has no writer to wait for */
    if (fd < 0) { *why = errno == ENOENT ? "missing" : "unreadable"; unlink(path); return -1; }
    struct stat st;
    uid_t owner;
    char *buf = NULL;
    size_t got = 0, size = 0;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) { *why = "not-a-file"; goto done; }
    if (fl_secret_env_owner(&owner) || st.st_uid != owner) { *why = "owner"; goto done; }
    if (st.st_mode & 077) { *why = "mode"; goto done; }
    if (st.st_size <= 0 || st.st_size > SECRET_ENV_FILE_MAX_BYTES) { *why = "size"; goto done; }
    size = (size_t)st.st_size;
    if (!(buf = malloc(size + 1))) { *why = "memory"; goto done; }
    for (;;) {   /* to the end of the file, never past the bound */
        ssize_t n = read(fd, buf + got, size + 1 - got);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) { *why = "unreadable"; goto done; }
        if (n == 0) break;
        got += (size_t)n;
        if (got > size) { *why = "size"; goto done; }
    }
    if (got != size) { *why = "size"; goto done; }
    buf[got] = 0;
    bad = fl_secret_env_set(buf, got, count, why);
done:
    if (buf) { fl_secret_env_wipe(buf, size + 1); free(buf); }
    close(fd);
    unlink(path);
    return bad;
}
#endif
