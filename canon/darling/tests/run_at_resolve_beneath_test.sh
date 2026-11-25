#!/usr/bin/env bash
# Host probe for D274: AT_RESOLVE_BENEATH lookups through the Darling helper.
set -euo pipefail
darling=$(realpath "${1:?usage: run_at_resolve_beneath_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
common_at="$emu/src/xnu_syscall/bsd/helper/misc/common_at.c"
grep -q 'int at_open_beneath' "$common_at"
mkdir -p "$tmp/darling" "$tmp/root/real" "$tmp/root/runtime-resources" "$tmp/root/tree/Nested"
ln -s "$emu/include" "$tmp/darling/emulation"
# The view link mirrors Frostline's resource view: its target leaves the lookup root.
ln -s "$tmp/root/real" "$tmp/root/runtime-resources/Component"
touch "$tmp/root/real/file" "$tmp/root/tree/Inside"
chmod 0600 "$tmp/root/tree/Inside"
ln -s inside "$tmp/root/tree/link"
ln -s nested/../INSIDE "$tmp/root/tree/indirect"
ln -s Nested "$tmp/root/tree/dirlink"
touch "$tmp/root/tree/Nested/file"
ln -s ../ "$tmp/root/tree/escape"
ln -s /etc "$tmp/root/tree/absolute"
sed -n '/^#ifndef __NR_openat2/,$p' "$common_at" > "$tmp/at_body.c"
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

#define LINUX_EAGAIN EAGAIN
#define LINUX_EXDEV EXDEV
#define LINUX_ENOSYS ENOSYS
#define LINUX_ENOTDIR ENOTDIR
#define LINUX_O_NOFOLLOW O_NOFOLLOW
#define BSD_AT_SYMLINK_NOFOLLOW 0x20
#define BSD_AT_SYMLINK_NOFOLLOW_ANY 0x800
#define BSD_AT_RESOLVE_BENEATH 0x2000
#define linux_stat stat
#define ENOTCAPABLE 107
static int errno_linux_to_bsd(int error) { return error; }
static int atfd(int fd) { return fd; }
#include "at_body.c"

static void expect_regular(int fd, mode_t mode)
{
    struct stat metadata;
    assert(fd >= 0);
    assert(fstat(fd, &metadata) == 0 && S_ISREG(metadata.st_mode));
    assert((metadata.st_mode & 0777) == mode);
    close(fd);
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    int fd = open(argv[1], O_RDONLY | O_DIRECTORY);
    assert(fd >= 0);
    assert(__darling_vchroot(fd) == 0);
    int root = fd;
    int tree = openat(root, "tree", O_RDONLY | O_DIRECTORY);
    assert(tree >= 0);

    // Exact, case-folded and symlinked spellings act on the same file.
    expect_regular(at_open_beneath(tree, "Inside", BSD_AT_RESOLVE_BENEATH), 0600);
    int target = at_open_beneath(tree, "INSIDE", BSD_AT_RESOLVE_BENEATH);
    assert(target >= 0);
    assert(syscall(452, target, "", 0400, 0x1000 /* AT_EMPTY_PATH */ | AT_SYMLINK_NOFOLLOW) == 0);
    close(target);
    expect_regular(at_open_beneath(tree, "link", BSD_AT_RESOLVE_BENEATH), 0400);
    expect_regular(at_open_beneath(tree, "indirect", BSD_AT_RESOLVE_BENEATH), 0400);
    expect_regular(at_open_beneath(root, "Tree/./nested/../inside", BSD_AT_RESOLVE_BENEATH), 0400);

    // Either no-follow flag names a terminal link itself, as XNU's fstatat, faccessat and chmodat do.
    // AT_SYMLINK_NOFOLLOW_ANY refuses a link that must be traversed.
    struct stat metadata;
    target = at_open_beneath(tree, "link", BSD_AT_RESOLVE_BENEATH | BSD_AT_SYMLINK_NOFOLLOW);
    assert(target >= 0 && fstat(target, &metadata) == 0 && S_ISLNK(metadata.st_mode));
    close(target);
    target = at_open_beneath(tree, "link", BSD_AT_RESOLVE_BENEATH | BSD_AT_SYMLINK_NOFOLLOW_ANY);
    assert(target >= 0 && fstat(target, &metadata) == 0 && S_ISLNK(metadata.st_mode));
    assert(syscall(439, target, "", F_OK, 0x1000 /* AT_EMPTY_PATH */ | AT_SYMLINK_NOFOLLOW) == 0);
    close(target);
    expect_regular(at_open_beneath(tree, "dirlink/file", BSD_AT_RESOLVE_BENEATH), 0644);
    assert(at_open_beneath(tree, "dirlink/file", BSD_AT_RESOLVE_BENEATH | BSD_AT_SYMLINK_NOFOLLOW_ANY) == -ELOOP);

    // Escapes report ENOTCAPABLE, as XNU's lookup does.
    assert(at_open_beneath(tree, "..", BSD_AT_RESOLVE_BENEATH) == -ENOTCAPABLE);
    assert(at_open_beneath(tree, "Nested/../..", BSD_AT_RESOLVE_BENEATH) == -ENOTCAPABLE);
    assert(at_open_beneath(tree, "escape", BSD_AT_RESOLVE_BENEATH) == -ENOTCAPABLE);
    assert(at_open_beneath(tree, "absolute", BSD_AT_RESOLVE_BENEATH) == -ENOTCAPABLE);
    assert(at_open_beneath(tree, "/etc", BSD_AT_RESOLVE_BENEATH) == -ENOTCAPABLE);
    assert(at_open_beneath(tree, "missing", BSD_AT_RESOLVE_BENEATH) == -ENOENT);

    // Frostline's own read-only view links stand for directories mid-path.
    expect_regular(at_open_beneath(root, "runtime-resources/component/file", BSD_AT_RESOLVE_BENEATH), 0644);
    expect_regular(at_open_beneath(root, "runtime-resources/Component/file",
        BSD_AT_RESOLVE_BENEATH | BSD_AT_SYMLINK_NOFOLLOW_ANY), 0644);
    close(tree);
    close(root);
    return 0;
}
PROBE
chmod 0644 "$tmp/root/real/file" "$tmp/root/tree/Nested/file"
"${CC:-cc}" -std=gnu11 -I "$tmp" -I "$emu/src/linux_premigration" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe" "$tmp/root"
echo 'PASS AT_RESOLVE_BENEATH casefolds, follows contained links, reports ENOTCAPABLE and crosses view links'
