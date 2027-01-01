/* Is the file at FD the one with this SHA-256? DisplayHost asks it of each framework whose methods it calls or hooks: of the file it
 * was told of, of the one that is mapped, and again for every method it looks at. Nearly always that is one and the same file, and
 * UIKitCore alone takes 50 ms to read through, while the app and the services beside it wait for DisplayHost (MEASURED: three times a start).
 *
 * So a file that this process has read through is known by its identity: device, inode, size, and when it was last written and changed,
 * to the nanosecond. Only the kernel sets the last one, at every write(2), rename, link and change of mode. It does not at a store through a
 * shared mapping that is open already: who may write a file that way (the account that owns it) can change it unseen here, as it can any file
 * that Frostline knows by its identity. What was learned is the file's digest, whatever it is: each caller still compares it with the digest
 * it wants. A file that changed while it was read is not remembered, nor one that changed moments before: the kernel's clock for it goes by
 * ticks, and another change in the same tick would look like none.
 * The runner compares these files before the phone starts, and says their digest and the identity they had then (fl_files_checked): such a file
 * is not read through here at all, as long as it is still the same one. The runner goes by identity too: its answer may come from the verdict
 * store, where it is kept for some days (runtime/ui-runtime-inputs/verdicts.py), and not from a read in this very start.
 * One table for the whole process (the weak definitions of all its objects are one). No Apple type but CommonCrypto's:
 * canon/stack/runner/tests/test_file_digest.py builds this with the host's cc. */
#ifndef FL_FILE_DIGEST_H
#define FL_FILE_DIGEST_H
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#define FL_FILE_TIMES(st) (st)->st_mtimespec, (st)->st_ctimespec
#else
#define FL_FILE_TIMES(st) (st)->st_mtim, (st)->st_ctim
#endif
#define FL_FILE_SHARED __attribute__((weak, visibility("hidden")))
#ifndef FL_FILE_YOUNG_NS
#define FL_FILE_YOUNG_NS 2000000000ll
#endif
enum { FL_FILES_KNOWN = 16 };   /* the frameworks DisplayHost pins are seven */
struct fl_file_id { dev_t dev; ino_t ino; off_t size; struct timespec written, changed; };
struct fl_file_known { struct fl_file_id id; int any_dev; unsigned char digest[CC_SHA256_DIGEST_LENGTH]; };   /* any_dev: the runner's; devices have other numbers here */
FL_FILE_SHARED pthread_mutex_t fl_files_lock = PTHREAD_MUTEX_INITIALIZER;
FL_FILE_SHARED struct fl_file_known fl_files_known[FL_FILES_KNOWN] = {{{0}, 0, {0}}};
FL_FILE_SHARED unsigned fl_files_count = 0;

static __attribute__((unused)) int fl_file_same(const struct fl_file_id *a, const struct fl_file_id *b, int any_dev) {   /* field by field: no padding */
    return (any_dev || a->dev == b->dev) && a->ino == b->ino && a->size == b->size &&
        a->written.tv_sec == b->written.tv_sec && a->written.tv_nsec == b->written.tv_nsec &&
        a->changed.tv_sec == b->changed.tv_sec && a->changed.tv_nsec == b->changed.tv_nsec;
}

/* FD's identity; 0, or -1 for what is no regular file or cannot be asked */
static __attribute__((unused)) int fl_file_identify(int fd, struct fl_file_id *id) {
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) return -1;
    *id = (struct fl_file_id){st.st_dev, st.st_ino, st.st_size, FL_FILE_TIMES(&st)};
    return 0;
}

static __attribute__((unused)) int fl_file_young(const struct fl_file_id *id) {
    struct timespec now;
    if (clock_gettime(CLOCK_REALTIME, &now)) return 1;
    return (now.tv_sec - id->changed.tv_sec) * 1000000000ll + (now.tv_nsec - id->changed.tv_nsec) < FL_FILE_YOUNG_NS;
}

/* The digest of all of the file at FD, wherever FD stands in it. 0 or an errno. */
static __attribute__((unused)) int fl_file_digest(int fd, unsigned char digest[CC_SHA256_DIGEST_LENGTH]) {
    struct fl_file_id before, after;
    int known = !fl_file_identify(fd, &before) && !fl_file_young(&before), hit = 0;
    if (known) {
        pthread_mutex_lock(&fl_files_lock);
        for (unsigned i = 0; !hit && i < fl_files_count; i++)
            if (fl_file_same(&fl_files_known[i].id, &before, fl_files_known[i].any_dev)) { memcpy(digest, fl_files_known[i].digest, CC_SHA256_DIGEST_LENGTH); hit = 1; }
        pthread_mutex_unlock(&fl_files_lock);
        if (hit) return 0;
    }
    CC_SHA256_CTX hash;
    CC_SHA256_Init(&hash);
    unsigned char bytes[65536];
    off_t at = 0;
    for (;;) {
        ssize_t n = pread(fd, bytes, sizeof(bytes), at);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return errno;
        if (!n) break;
        CC_SHA256_Update(&hash, bytes, (CC_LONG)n);
        at += n;
    }
    CC_SHA256_Final(digest, &hash);
    if (known && !fl_file_identify(fd, &after) && fl_file_same(&before, &after, 0)) {
        pthread_mutex_lock(&fl_files_lock);
        if (fl_files_count < FL_FILES_KNOWN) {
            struct fl_file_known *row = &fl_files_known[fl_files_count++];
            row->id = before; row->any_dev = 0;
            memcpy(row->digest, digest, CC_SHA256_DIGEST_LENGTH);
        }
        pthread_mutex_unlock(&fl_files_lock);
    }
    return 0;
}

/* TEXT, or NULL: the runner's rows `SHA256 INODE SIZE WRITTEN CHANGED` (the times as SECONDS.NANOSECONDS, nine digits), each ended by a `;`.
 * Returns how many were taken; what follows a row that is not right is not read, and then the files are. */
static __attribute__((unused)) int fl_files_checked(const char *text) {
    int taken = 0;
    while (text && *text) {
        struct fl_file_known row = {{0}, 1, {0}};
        char hex[2 * CC_SHA256_DIGEST_LENGTH + 1];
        unsigned long long ino;
        long long size, ws, cs;
        long wn, cn;
        int end = 0;
        if (sscanf(text, "%64[0-9a-f] %20llu %19lld %19lld.%9ld %19lld.%9ld;%n", hex, &ino, &size, &ws, &wn, &cs, &cn, &end) != 7 || !end ||
            strlen(hex) != sizeof(hex) - 1 || wn < 0 || cn < 0) break;
        for (unsigned i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) {
            unsigned byte = 0;
            sscanf(hex + 2 * i, "%2x", &byte);
            row.digest[i] = (unsigned char)byte;
        }
        row.id.ino = (ino_t)ino; row.id.size = (off_t)size;
        row.id.written.tv_sec = (time_t)ws; row.id.written.tv_nsec = wn;
        row.id.changed.tv_sec = (time_t)cs; row.id.changed.tv_nsec = cn;
        pthread_mutex_lock(&fl_files_lock);
        int room = fl_files_count < FL_FILES_KNOWN;
        if (room) fl_files_known[fl_files_count++] = row;
        pthread_mutex_unlock(&fl_files_lock);
        if (!room) break;
        taken++;
        text += end;
    }
    return taken;
}

/* 0 when the file at FD has the SHA-256 HEX (64 digits, a to f small), EACCES for another one, or why it could not be read */
static __attribute__((unused)) int fl_file_is(int fd, const char *hex) {
    static const char digits[] = "0123456789abcdef";
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    int error = fl_file_digest(fd, digest);
    if (error) return error;
    if (!hex || strlen(hex) != 2 * sizeof(digest)) return EACCES;
    for (unsigned i = 0; i < sizeof(digest); i++)
        if (hex[2 * i] != digits[digest[i] >> 4] || hex[2 * i + 1] != digits[digest[i] & 15]) return EACCES;
    return 0;
}
#endif
