/* What the code-mode launcher hands the worker, seen from a native stand-in for it (test_goru_containment.py). */
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <unistd.h>

extern char **environ;

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "spin")) {
        volatile unsigned value = 0;
        for (;;) ++value;
    }
    if (argc == 2 && !strcmp(argv[1], "block")) {
        for (;;) pause();
    }
    if (argc != 2 || strcmp(argv[1], "status")) return 2;
    int death = -1;
    prctl(PR_GET_PDEATHSIG, &death, 0, 0, 0);
    printf("nnp %d\npdeathsig %d\n", prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0), death);
    for (char **kv = environ; *kv; ++kv) printf("env %.*s\n", (int)strcspn(*kv, "="), *kv);
    DIR *fds = opendir("/proc/self/fd");
    if (!fds) return 3;
    for (struct dirent *e; (e = readdir(fds));)
        if (e->d_name[0] != '.' && atoi(e->d_name) != dirfd(fds)) printf("fd %s\n", e->d_name);
    closedir(fds);
    return 0;
}
