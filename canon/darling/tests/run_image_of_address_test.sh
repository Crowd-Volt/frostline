#!/usr/bin/env bash
# D448: which image holds an address. image_of_address_probe.c compiles the part of the tree's own simple.c that answers it, and compares what it
# says when it asks Linux (PROCMAP_QUERY) with what it says when it reads /proc/self/maps, over every mapping of a process.
set -euo pipefail
darling=$(realpath "${1:?usage: run_image_of_address_test.sh DARLING_TREE}")
common=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/common
[[ -f $common/maps_query.h ]] || { echo "FAIL: no $common/maps_query.h"; exit 2; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
sed -n '/^struct simple_maps_iter/,/^static int simple_read_self/p' "$common/simple.c" | sed '$d' > "$tmp/images.inc"
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-variable -Wno-format-truncation -I"$common" -I"$tmp" -o "$tmp/probe" "$(dirname "$(realpath "$0")")/image_of_address_probe.c" -ldl
mkdir "$tmp/files"
# Linux before 6.11 has no such question: then both ways read the list, and the rows that need it say so
if ! python3 -I -c 'import fcntl, struct, sys
q = bytearray(struct.pack("<13Q", 104, 0x10, *[0] * 11))
fcntl.ioctl(open("/proc/self/maps"), 0xc0686611, q)' 2>/dev/null; then echo "SKIP: this Linux ($(uname -r)) is not asked for a mapping"; exit 0; fi
timeout 60 "$tmp/probe" "$tmp/files" libm.so.6 libz.so.1 libcrypto.so.3 libssl.so.3 libstdc++.so.6 libutil.so.1
