#!/usr/bin/env bash
set -euo pipefail
darling=$(realpath "${1:?usage: run_vchroot_nofollow_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
mkdir -p "$tmp/darling" "$tmp/root/real" "$tmp/root/runtime-resources"
ln -s ../real "$tmp/root/runtime-resources/Component"
ln -s "$emu/include" "$tmp/darling/emulation"
ln -s real "$tmp/root/link"
ln -s real "$tmp/root/Upper"
touch "$tmp/root/real/file"
cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#define dserver_rpc_vchroot_path(...) (-1)
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
#define LC_C_LOCALE 0
#define strncasecmp_l(a, b, n, locale) strncasecmp(a, b, n)
#include <sys/syscall.h>
#define LINUX_AT_FDCWD AT_FDCWD
#define LINUX_AT_SYMLINK_NOFOLLOW AT_SYMLINK_NOFOLLOW
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#define TEST
#define FROSTLINE_VCHROOT_TEST
bool frostline_test_readonly_view(int fd) { return fd >= 0; }
#define main vchroot_cli_main
#include "vchroot_userspace.c"
#undef main

int main(int argc, char **argv)
{
    assert(argc == 2);
    int fd = open(argv[1], O_RDONLY | O_DIRECTORY);
    assert(fd >= 0);
    assert(__darling_vchroot(fd) == 0);
    close(fd);
    struct vchroot_expand_args args = { .dfd = AT_FDCWD, .flags = VCHROOT_FOLLOW };
    strcpy(args.path, "/.nofollow/real/file");
    assert(vchroot_expand(&args) == 0);
    char expected[4096];
    snprintf(expected, sizeof(expected), "%s/real/file", argv[1]);
    assert(strcmp(args.path, expected) == 0);
    strcpy(args.path, "/.nofollow/link/file");
    assert(vchroot_expand(&args) == -ELOOP);
    strcpy(args.path, "/.nofollow/link");
    assert(vchroot_expand(&args) == -ELOOP);
    strcpy(args.path, "/.nofollow/upper/file");
    assert(vchroot_expand(&args) == -ELOOP);
    strcpy(args.path, "/link/file");
    assert(vchroot_expand(&args) == 0);
    assert(strcmp(args.path, expected) == 0);
    strcpy(args.path, "/.nofollow/runtime-resources/component/file");
    assert(vchroot_expand(&args) == 0);
    assert(strcmp(args.path, expected) == 0);

    args.flags = 0;
    strcpy(args.path, "/.nofollow/link");
    assert(vchroot_expand(&args) == 0);
    struct stat metadata;
    assert(lstat(args.path, &metadata) == 0 && S_ISLNK(metadata.st_mode));
    assert(readlink(args.path, expected, sizeof(expected)) == 4);
    assert(memcmp(expected, "real", 4) == 0);

    struct vchroot_expand_args destination = { .dfd = AT_FDCWD };
    strcpy(destination.path, "/.nofollow/renamed");
    assert(vchroot_expand(&destination) == 0);
    assert(rename(args.path, destination.path) == 0);
    strcpy(args.path, "/.nofollow/renamed");
    assert(vchroot_expand(&args) == 0);
    assert(unlink(args.path) == 0);
    snprintf(expected, sizeof(expected), "%s/real/file", argv[1]);
    assert(access(expected, F_OK) == 0);

    /* D283: the guest names of host paths. The host root is the escape directory itself: with a trailing slash it did
     * not equal the mount's name, so getattrlist never marked it a mount point and CFURL walked its parents for ever. */
    snprintf(expected, sizeof(expected), "%s/real", argv[1]);
    const char *names[][2] = {{"/", "/Volumes/SystemRoot"}, {"/etc", "/Volumes/SystemRoot/etc"},
                              {"/var/lib/", "/Volumes/SystemRoot/var/lib/"}, {argv[1], "/"}, {expected, "/real"}};
    for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
        struct vchroot_unexpand_args back;
        memset(&back, 0, sizeof(back));
        strcpy(back.path, names[i][0]);
        assert(vchroot_unexpand(&back) == 0);
        assert(strcmp(back.path, names[i][1]) == 0);
    }
    return 0;
}
PROBE
"${CC:-cc}" -std=gnu11 -I "$tmp" -I "$emu/src/linux_premigration" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe" "$tmp/root"
echo 'PASS /.nofollow/ rejects guest symlink traversal and supports terminal operations and runtime view traversal; the host root unexpands to /Volumes/SystemRoot'
