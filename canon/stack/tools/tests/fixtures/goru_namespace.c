#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "spin")) {
        volatile unsigned value = 0;
        for (;;) ++value;
    }
    if (argc == 2 && !strcmp(argv[1], "block")) {
        for (;;) pause();
    }
    if (argc != 3 || strcmp(argv[1], "inspect")) return 2;
    struct stat st;
    if (stat(argv[2], &st) == 0 || errno != ENOENT) return 3;
    const char *names[] = {"mnt", "pid", "net", "ipc", "uts", "user"};
    for (size_t i = 0; i < sizeof names / sizeof *names; ++i) {
        char path[64], identity[64];
        snprintf(path, sizeof path, "/proc/self/ns/%s", names[i]);
        ssize_t len = readlink(path, identity, sizeof identity);
        if (len <= 0) return 4;
        printf("%s %.*s\n", names[i], (int)len, identity);
    }
    return 0;
}
