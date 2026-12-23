#!/usr/bin/env bash
set -euo pipefail
darling=$(realpath "${1:?usage: run_large_io_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mkdir -p "$tmp/includes/darling" "$tmp/stubs/sys" "$tmp/stubs/darling/emulation/other/mach" "$tmp/root"
ln -s "$emu/include" "$tmp/includes/darling/emulation"
# These imports supply Darwin-only type and loader declarations unused by
# the exercised wrappers. Keep the real syscall macros and public headers.
printf '#define __DARWIN_STRUCT_DIRENTRY\n' > "$tmp/stubs/sys/dirent.h"
: > "$tmp/stubs/darling/emulation/other/mach/lkm.h"
arch=()
case "$(uname -m)" in
    x86_64) ;;
    aarch64) arch=(-D__arm64__) ;;
    *) echo "large I/O probe needs a 64-bit x86 or ARM host" >&2; exit 2 ;;
esac
impl="$emu/src/xnu_syscall/bsd/impl"
"${CC:-cc}" -std=gnu11 -D_GNU_SOURCE "${arch[@]}" -I "$tmp/stubs" -I "$tmp/includes" \
    "$tests/large_io_probe.c" "$tests/socket_state_standins.c" "$impl"/unistd/{read,write,pread,pwrite,readlinkat}.c \
    "$impl/dirent/getdirentries.c" -o "$tmp/probe"
"$tmp/probe" "$tmp/root"
