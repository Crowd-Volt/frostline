/* D449 and D450 guest probe: a path means what stands there now. A tree is read, then changed on the way of the path, by this process and then
 * by a second one, and read again at once: a folder is renamed, removed, made anew, exchanged, replaced by a link, by a link elsewhere and by a
 * file; a name comes and goes; a name in another case is found, and is followed when it is a link. The same names
 * come and go in a folder of 400, whose listing the core keeps once it has not changed for a second (D452).
 * At the end a link is moved between two folders 20,000 times while the path behind it is read. Exits 0 when every check holds.
 * A mount, and two names that differ in their case alone, cannot be made from in here: run_vchroot_changes_test.sh has both. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("ROW FAIL %s:%d %s (errno %d, says \"%s\")\n", __FILE__, __LINE__, #x, e, said); fflush(stdout); return 1; } } while (0)

static char top[PATH_MAX], said[64];
static int hand[2], back[2]; /* to and from the second process */

static int put(const char* name, const char* text)
{
    int fd = open(name, O_CREAT | O_TRUNC | O_WRONLY, 0600);
    int ok = fd >= 0 && write(fd, text, strlen(text)) == (ssize_t)strlen(text);
    if (fd >= 0) close(fd);
    return ok ? 0 : -1;
}

/* what NAME says; "" and errno when it cannot be opened */
static const char* readat(int dir, const char* name)
{
    int fd = openat(dir, name, O_RDONLY);
    said[0] = 0;
    if (fd < 0) return said;
    ssize_t n = read(fd, said, sizeof(said) - 1);
    said[n > 0 ? n : 0] = 0;
    if (n < 0) strcpy(said, "unreadable");
    close(fd);
    return said;
}

enum { AWAY, ANEW, SWAP, REMOVE, LINK, RELINK, ABSOLUTE, AFILE, NEWNAME, NONAME, MANYNEW, MANYNONE, MOVED, RESET };

/* one change under the current folder, <top> */
static int change(int what)
{
    char whole[PATH_MAX + 16];
    switch (what) {
        case AWAY: return rename("a/b", "a/old");
        case ANEW: return mkdir("a/b", 0755) || mkdir("a/b/c", 0755) || put("a/b/c/file", "two");
        case SWAP: return renamex_np("a/b", "a/old", RENAME_SWAP);
        case REMOVE: return unlink("a/b/c/file") || rmdir("a/b/c") || rmdir("a/b");
        case LINK: return symlink("old", "a/b");
        case RELINK: return symlink("other", "a/new") || rename("a/new", "a/b");
        case ABSOLUTE: snprintf(whole, sizeof(whole), "%s/a/old", top); return symlink(whole, "a/new") || rename("a/new", "a/b");
        case AFILE: return unlink("a/b") || put("a/b", "a file");
        case NEWNAME: return put("a/old/c/late", "late");
        case NONAME: return unlink("a/old/c/late");
        case MANYNEW: return put("a/many/Late", "late");
        case MANYNONE: return unlink("a/many/Late");
        case MOVED: return rename("a/old", "a/older");
        case RESET: return rename("a/older", "a/old") || unlink("a/b") || rename("a/old", "a/b");
    }
    return -1;
}

static int second; /* the changes are the second process's */
static int does(int what)
{
    char c = (char)what;
    if (!second) return change(what);
    return write(hand[1], &c, 1) == 1 && read(back[0], &c, 1) == 1 ? c : -1;
}

static int all(void)
{
    char file[PATH_MAX + 32], real[PATH_MAX], name[PATH_MAX + 32];
    struct stat st;
    int fd;
    snprintf(file, sizeof(file), "%s/a/b/c/file", top);
#define FILE_SAYS(text) (!strcmp(readat(AT_FDCWD, file), text))
#define SAYS(path, text) (snprintf(name, sizeof(name), "%s/%s", top, path), !strcmp(readat(AT_FDCWD, name), text))
    for (int i = 0; i < 50; i++) CHECK(FILE_SAYS("one"));

    CHECK(does(AWAY) == 0);
    CHECK(FILE_SAYS("") && errno == ENOENT);
    CHECK(lstat(file, &st) == -1 && errno == ENOENT);
    CHECK(SAYS("a/old/c/file", "one"));
    CHECK(does(ANEW) == 0);
    CHECK(FILE_SAYS("two"));
    CHECK(does(SWAP) == 0);
    CHECK(FILE_SAYS("one") && SAYS("a/old/c/file", "two"));
    CHECK(does(SWAP) == 0);
    CHECK(FILE_SAYS("two") && SAYS("a/old/c/file", "one"));
    CHECK(does(REMOVE) == 0);
    CHECK(FILE_SAYS("") && errno == ENOENT);

    CHECK(does(LINK) == 0);
    CHECK(FILE_SAYS("one"));
    snprintf(name, sizeof(name), "%s/a/b", top);
    CHECK(lstat(name, &st) == 0 && S_ISLNK(st.st_mode));
    CHECK(stat(name, &st) == 0 && S_ISDIR(st.st_mode));
    strcat(name, "/");
    CHECK(lstat(name, &st) == 0 && S_ISDIR(st.st_mode));
    CHECK(realpath(file, real) && strstr(real, "/a/old/c/file"));
    CHECK(does(RELINK) == 0);
    CHECK(FILE_SAYS("three"));
    CHECK(does(ABSOLUTE) == 0);
    CHECK(FILE_SAYS("one"));
    CHECK(SAYS("a/b/../old/c/file", "one") && SAYS("a/./b//c/./file", "one"));
    CHECK(does(AFILE) == 0);
    CHECK(FILE_SAYS("") && errno == ENOTDIR);
    CHECK(SAYS("a/b", "a file"));
    printf("ROW PASS folders renamed, removed, made anew, exchanged and replaced by %s\n", second ? "another process" : "this process");

    CHECK(SAYS("a/OLD/c/FILE", "one"));
    CHECK(SAYS("a/LINK/file", "one") && SAYS("a/LINK/../c/file", "one")); /* a/link is the link old/c */
    snprintf(name, sizeof(name), "%s/a/LINK", top);
    CHECK(lstat(name, &st) == 0 && S_ISLNK(st.st_mode));
    CHECK(stat(name, &st) == 0 && S_ISDIR(st.st_mode));
    CHECK(SAYS("a/WHOLE/c/file", "three")); /* a/whole is an absolute link to a/other */
    for (int i = 0; i < 3; i++) {
        CHECK(SAYS("a/old/c/late", "") && errno == ENOENT);
        CHECK(does(NEWNAME) == 0);
        CHECK(SAYS("a/old/c/late", "late") && SAYS("a/old/c/Late", "late"));
        CHECK(does(NONAME) == 0);
    }
    sleep(2);
    for (int i = 0; i < 3; i++) {
        for (int n = 0; n < 20; n++) CHECK(SAYS("a/many/late", "") && errno == ENOENT);
        CHECK(does(MANYNEW) == 0);
        CHECK(SAYS("a/many/late", "late") && SAYS("a/MANY/LATE", "late") && SAYS("a/many/NAME-7", "7"));
        CHECK(does(MANYNONE) == 0);
        CHECK(SAYS("a/many/late", "") && errno == ENOENT);
    }
    printf("ROW PASS names in another case, and names that come and go by %s\n", second ? "another process" : "this process");

    snprintf(name, sizeof(name), "%s/a/old", top);
    CHECK((fd = open(name, O_RDONLY | O_DIRECTORY)) >= 0);
    CHECK(!strcmp(readat(fd, "c/file"), "one"));
    if (second) CHECK(chdir(name) == 0); /* the changes are made from <top>: only the second process may leave it to us */
    CHECK(does(MOVED) == 0);
    CHECK(!strcmp(readat(fd, "c/file"), "one") && !strcmp(readat(fd, "../other/c/file"), "three"));
    if (second) CHECK(!strcmp(readat(AT_FDCWD, "c/file"), "one") && !strcmp(readat(AT_FDCWD, "C/File"), "one"));
    CHECK(fcntl(fd, F_GETPATH, real) == 0 && strstr(real, "/a/older"));
    close(fd);
    CHECK(does(RESET) == 0);
    CHECK(chdir(top) == 0);
    CHECK(FILE_SAYS("one"));
    printf("ROW PASS a folder that is held or worked in, moved by %s\n", second ? "another process" : "this process");
    fflush(stdout);
    return 0;
}

int main(void)
{
    char file[PATH_MAX + 32], whole[PATH_MAX + 32];
    char form[] = "/tmp/path-changes.XXXXXX";
    CHECK(mkdtemp(form) && realpath(form, top) && chdir(top) == 0);
    CHECK(mkdir("a", 0755) == 0 && mkdir("a/b", 0755) == 0 && mkdir("a/b/c", 0755) == 0 && put("a/b/c/file", "one") == 0);
    CHECK(mkdir("a/other", 0755) == 0 && mkdir("a/other/c", 0755) == 0 && put("a/other/c/file", "three") == 0);
    CHECK(mkdir("a/many", 0755) == 0);
    for (int n = 0; n < 400; n++) {
        char number[16];
        snprintf(number, sizeof(number), "%d", n);
        snprintf(file, sizeof(file), "a/many/name-%d", n);
        CHECK(put(file, number) == 0);
    }
    snprintf(whole, sizeof(whole), "%s/a/other", top);
    CHECK(symlink("old/c", "a/link") == 0 && symlink(whole, "a/whole") == 0);
    CHECK(pipe(hand) == 0 && pipe(back) == 0);
    fflush(stdout);
    pid_t child = fork();
    CHECK(child >= 0);
    if (child == 0) {
        char c;
        close(hand[1]);
        while (read(hand[0], &c, 1) == 1 && c != 99) {
            c = change(c) == 0 ? 0 : (char)errno;
            if (write(back[1], &c, 1) != 1) break;
        }
        for (int i = 0; c == 99 && i < 20000; i++)
            if (symlink(i & 1 ? "a/other" : "a/b", "next") || rename("next", "now")) _exit(1);
        _exit(0);
    }
    close(hand[0]);
    int bad = all();
    second = 1;
    if (!bad) bad = all();
    if (!bad) {
        int reads = 0, one = 0, three = 0, status;
        char c = 99;
        snprintf(file, sizeof(file), "%s/now/c/file", top);
        CHECK(symlink("a/b", "now") == 0);
        CHECK(write(hand[1], &c, 1) == 1);
        do {
            readat(AT_FDCWD, file);
            one += !strcmp(said, "one");
            three += !strcmp(said, "three");
            reads++;
            if (one + three != reads) break;
        } while (waitpid(child, &status, WNOHANG) == 0);
        CHECK(one + three == reads);
        CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
        printf("ROW PASS a link moved 20,000 times by another process: %d reads, each of one of its two folders\n", reads);
    }
    fflush(stdout);
    return bad;
}
