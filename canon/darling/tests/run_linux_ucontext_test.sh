#!/usr/bin/env bash
# D311: the tree's struct linux_ucontext (conversion/signal/sigaction.h) must match the Linux signal frame on every
# architecture we build. linux_ucontext_view.c reads a real frame through the tree's own header and
# linux_ucontext_probe.c checks it against glibc's ucontext_t.
set -euo pipefail
darling=$(realpath "${1:?usage: run_linux_ucontext_test.sh DARLING_TREE}")
inc=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/include
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mkdir -p "$tmp/darling" "$tmp/sys"
ln -s "$inc" "$tmp/darling/emulation"
# The header's bsd_* structs use Darwin's sigset_t from <sys/signal.h>; the probe reads only the linux_* structs.
printf 'typedef unsigned int sigset_t;\n' > "$tmp/sys/signal.h"
here=$(dirname "$(realpath "$0")")
${CC:-cc} -std=gnu11 -Ulinux -O1 -I"$tmp" -c -o "$tmp/view.o" "$here/linux_ucontext_view.c"
${CC:-cc} -std=gnu11 -O1 -o "$tmp/probe" "$here/linux_ucontext_probe.c" "$tmp/view.o"
"$tmp/probe"
