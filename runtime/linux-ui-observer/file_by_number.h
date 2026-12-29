/* A file by its number. APFS answers fsgetpath for every file of a volume. Darling's answers for the numbers this process was given itself, so one
 * that another process saw is not found, and Linux opens no file by its number without a right that a phone does not have. This looks for
 * it: a bounded walk below dir for the same device and number. budget counts the names looked at, over all folders. */
#ifndef FROSTLINE_FILE_BY_NUMBER_H
#define FROSTLINE_FILE_BY_NUMBER_H
#include <dirent.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
/* out: PATH_MAX bytes; 1 = found */
static int fl_file_by_number(const char *dir, dev_t dev, ino_t ino, int depth, unsigned *budget, char *out) {
    DIR *d = opendir(dir);
    if (!d) return 0;
    struct dirent *e;
    int found = 0;
    while (!found && *budget && (e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        (*budget)--;
        char p[PATH_MAX];
        if (snprintf(p, sizeof p, "%s/%s", dir, e->d_name) >= (int)sizeof p) continue;
        struct stat st;
        if (lstat(p, &st)) continue;
        if (st.st_ino == ino && st.st_dev == dev) { memcpy(out, p, strlen(p) + 1); found = 1; break; }
        if (S_ISDIR(st.st_mode) && depth > 0) found = fl_file_by_number(p, dev, ino, depth - 1, budget, out);
    }
    closedir(d);
    return found;
}
/* the same for home itself and the folders it stands in: who has found a file goes up from it, folder by folder. home has no slash at its end */
static int fl_folder_by_number(const char *home, dev_t dev, ino_t ino, char *out) {
    char p[PATH_MAX];
    if (home[0] != '/' || strlen(home) >= sizeof p) return 0;
    memcpy(p, home, strlen(home) + 1);
    for (;;) {
        struct stat st;
        if (!lstat(p, &st) && st.st_ino == ino && st.st_dev == dev) { memcpy(out, p, strlen(p) + 1); return 1; }
        char *cut = strrchr(p, '/');
        if (!p[1]) return 0;
        cut[cut == p] = 0;
    }
}
#endif
