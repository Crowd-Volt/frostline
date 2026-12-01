#!/usr/bin/env bash
# D287: getdirentries and getdirentries64 never drop or repeat an entry and never write past the caller's buffer. The real code is
# compiled from the tree; its Linux syscalls go to the host kernel and read real directories through buffers of every size.
set -euo pipefail
darling=$(realpath "${1:?usage: run_getdirentries_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>
#define LINUX_SYSCALL(nr, ...) syscall(nr, ##__VA_ARGS__)
#define LINUX_EINVAL EINVAL
#define __DARWIN_STRUCT_DIRENTRY { int unused; }
static int errno_linux_to_bsd(long e) { return (int)e; }
STUB
    cat "$emu/include/conversion/dirent/getdirentries.h"
    grep -v '^#include' "$emu/src/xnu_syscall/bsd/impl/dirent/getdirentries.c" | grep -v '^extern '
} > "$tmp/getdirentries.c"
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-unused-function -Wno-unused-const-variable -Wno-sign-compare -c "$tmp/getdirentries.c" -o "$tmp/getdirentries.o"
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter "$tests/getdirentries_probe.c" "$tmp/getdirentries.o" -o "$tmp/probe"
mkdir "$tmp/work"
"$tmp/probe" "$tmp/work"
echo 'PASS getdirentries returns every entry once and stays inside the caller buffer, whatever its size'
