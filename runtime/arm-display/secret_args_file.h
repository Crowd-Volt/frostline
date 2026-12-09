/* metal-16: `up --secret-arg` values for the app child, read from the 0600 file run.py writes in the prefix (frames/.fl-child-args).
 *
 * Every Linux command line of the launch chain carries @fl-secret:<nonce>:<n> in place of each value: /proc/<pid>/cmdline is
 * readable by every account (MEASURED lab 7: another account read the values of three of the app's processes). The file holds
 * the nonce (16 lowercase hex characters) and then one value per line, lowercase hex. fl_secret_args_load() reads and checks it,
 * removes it, and returns the value of __mldr_secret_argv: "<nonce>:<hex0>,<hex1>,...". launcher.c sets that variable for the
 * app child's exec only; the app's mldr points the guest argv at the decoded values and removes the variable (Darling D320).
 * The values are never printed: a refusal names only its reason.
 * Plain C and POSIX, no Darwin or Linux specifics: tests/test_secret_args_file.py builds it with the host cc. */
#ifndef ARM_DISPLAY_SECRET_ARGS_FILE_H
#define ARM_DISPLAY_SECRET_ARGS_FILE_H
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SECRET_ARGS_FILE_MAX_BYTES (96 * 1024)   /* the whole file; well under one Linux argument or environment string (128 KiB) */
#define SECRET_ARGS_FILE_MAX_VALUES 4096
#define SECRET_ARGS_NONCE_LEN 16

static int fl_secret_hex(char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); }

/* zero N bytes at P in a way the compiler keeps before a free() */
static void fl_secret_wipe(void *p, size_t n) {
    volatile unsigned char *v = p;
    while (n--) *v++ = 0;
}

/* The variable's value for the file's TEXT (LEN bytes), or NULL with *why set. The result is malloc'd; *count = its values. */
static char *fl_secret_args_variable(const char *text, size_t len, int *count, const char **why) {
    *count = 0;
    if (len < SECRET_ARGS_NONCE_LEN + 1 || len >= SECRET_ARGS_FILE_MAX_BYTES) { *why = "size"; return NULL; }
    if (text[len - 1] != '\n') { *why = "unterminated"; return NULL; }
    for (size_t i = 0; i < SECRET_ARGS_NONCE_LEN; i++)
        if (!fl_secret_hex(text[i])) { *why = "nonce"; return NULL; }
    if (text[SECRET_ARGS_NONCE_LEN] != '\n') { *why = "nonce"; return NULL; }
    int k = 0;
    size_t start = SECRET_ARGS_NONCE_LEN + 1;
    for (size_t i = start; i < len; i++) {
        if (text[i] == '\n') {
            if ((i - start) % 2) { *why = "odd-length"; return NULL; }
            if (++k > SECRET_ARGS_FILE_MAX_VALUES) { *why = "count"; return NULL; }
            start = i + 1;
        } else if (!fl_secret_hex(text[i])) { *why = "not-hex"; return NULL; }
    }
    if (!k) { *why = "no-values"; return NULL; }
    char *out = malloc(len);   /* the same bytes, with ':' after the nonce, ',' between values and no last newline */
    if (!out) { *why = "memory"; return NULL; }
    memcpy(out, text, len - 1);
    out[len - 1] = 0;
    out[SECRET_ARGS_NONCE_LEN] = ':';
    for (size_t i = SECRET_ARGS_NONCE_LEN + 1; i < len - 1; i++)
        if (out[i] == '\n') out[i] = ',';
    *count = k;
    return out;
}

/* Read PATH (a regular file, never through a link), remove it, and return the variable's value as above (NULL + *why). */
static char *fl_secret_args_load(const char *path, int *count, const char **why) {
    *count = 0;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) { *why = errno == ENOENT ? "missing" : "unreadable"; unlink(path); return NULL; }
    struct stat st;
    char *buf = NULL, *out = NULL;
    size_t got = 0;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) { *why = "not-a-file"; goto done; }
    if (st.st_size <= 0 || st.st_size >= SECRET_ARGS_FILE_MAX_BYTES) { *why = "size"; goto done; }
    if (!(buf = malloc((size_t)st.st_size + 1))) { *why = "memory"; goto done; }
    for (;;) {   /* to the end of the file, never past the bound */
        ssize_t n = read(fd, buf + got, (size_t)st.st_size + 1 - got);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) { *why = "unreadable"; goto done; }
        if (n == 0) break;
        got += (size_t)n;
        if (got > (size_t)st.st_size) { *why = "size"; goto done; }
    }
    out = fl_secret_args_variable(buf, got, count, why);
done:
    if (buf) { fl_secret_wipe(buf, (size_t)st.st_size + 1); free(buf); }
    close(fd);
    unlink(path);
    return out;
}
#endif
