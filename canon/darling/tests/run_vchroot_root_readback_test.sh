#!/usr/bin/env bash
# D361: __darling_vchroot reads the new root back from /proc/self/fd. When that readback fails (an unreadable /proc,
# a descriptor gone), it used to store prefix_path[-errno] = 0, one byte before the buffer, and keep the negative length.
# Now the root is left unset (length -1) so the first lookup asks the server. Built with ASan: the old write is a
# global-buffer-overflow, and the old length is negative.
set -euo pipefail
darling=$(realpath "${1:?usage: run_vchroot_root_readback_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
ulimit -c 0
rel=src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/vchroot_userspace.c
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
mkdir -p "$tmp/darling" "$tmp/src"
ln -s "$emu/include" "$tmp/darling/emulation"
cp "$darling/$rel" "$tmp/src/vchroot_userspace.c"
mkdir -p "$tmp/root"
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
#include <sys/stat.h>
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
    assert(prefix_path_len == (int)strlen(argv[1]) && strcmp(prefix_path, argv[1]) == 0);
    close(fd);
    // the descriptor is gone: the readback fails with EBADF
    int rv = __darling_vchroot(fd);
    printf("rv=%d len=%d path='%s'\n", rv, prefix_path_len, prefix_path);
    if (prefix_path_len != -1 || prefix_path[0] != '\0') {
        fprintf(stderr, "FAIL the failed readback left length %d\n", prefix_path_len);
        return 1;
    }
    // a good readback afterwards sets the root again
    fd = open(argv[1], O_RDONLY | O_DIRECTORY);
    assert(fd >= 0 && __darling_vchroot(fd) == 0 && prefix_path_len == (int)strlen(argv[1]));
    close(fd);
    return 0;
}
PROBE
"${CC:-cc}" -std=gnu11 -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I "$tmp/src" -I "$tmp" -I "$emu/src/linux_premigration" "$tmp/probe.c" -o "$tmp/probe"
if ! out=$("$tmp/probe" "$(realpath "$tmp/root")" 2>&1); then
    printf '%s\n' "$out" | tail -5 >&2
    echo 'FAIL vchroot root readback: a failed readback wrote outside prefix_path or kept a bad length' >&2
    exit 1
fi
echo "PASS vchroot root readback: a failed readback leaves the root unset (${out})"
