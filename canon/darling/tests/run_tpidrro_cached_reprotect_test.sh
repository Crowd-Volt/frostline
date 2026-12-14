#!/usr/bin/env bash
# D362: a TPIDRRO site bound in the simulator shared cache survives the TLS guard's re-protect of its page: a fault taken
# while the page is the same cache file at the same offset but not r-x waits for r-x (500 sleeps of 100 us: at least 50 ms,
# about 90-180 ms measured under load), then is checked as before. tpidrro_cached_reprotect_probe.c compiles the tree's own mldr elfcalls/tpidrro.c and calls tpidrro_site_at on a
# live private mapping of a scratch file, with the kernel's PROCMAP_QUERY. On a tree without D362 guard-window-20ms fails
# (MAPPING_CHANGED at once, the binding revoked: #3032's launch SIGSEGV at libdyld __tlv_get_addr+0xc).
set -euo pipefail
darling=$(realpath "${1:?usage: run_tpidrro_cached_reprotect_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr/elfcalls
[[ -f $mldr/tpidrro.c ]] || { echo "FAIL: no $mldr/tpidrro.c"; exit 2; }
# the site's words come from the tree's generated pin table (canon/stack/tools/tpidrro_pins.py emit-c), every build's
# libdyld __tlv_get_addr row, which must agree
pins=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/machdep/impl/tpidrro_emulation.c
words=$(sed -n 's/.*{ "libdyld:__tlv_get_addr", [^{]*{ \([^}]*\) }, 4,.*/\1/p' "$pins" | sort -u)
[[ -n $words && $(wc -l <<< "$words") == 1 ]] || { echo "FAIL: no single libdyld:__tlv_get_addr row in $pins"; exit 2; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$mldr" -DPIN_WORDS="$words" -o "$tmp/probe" \
    "$(dirname "$(realpath "$0")")/tpidrro_cached_reprotect_probe.c"
timeout 60 "$tmp/probe"
