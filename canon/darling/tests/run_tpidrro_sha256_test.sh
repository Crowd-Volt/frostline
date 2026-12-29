#!/usr/bin/env bash
# The hash with which mldr authenticates the loader and two libraries at each start of a process (tpidrro.c) says what hashlib says, with the
# processor's own instructions and without them. tpidrro_sha256_probe.c compiles the tree's own file.
set -euo pipefail
darling=$(realpath "${1:?usage: run_tpidrro_sha256_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr/elfcalls
[[ -f $mldr/tpidrro.c ]] || { echo "FAIL: no $mldr/tpidrro.c"; exit 2; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
"${CC:-cc}" -std=gnu11 -O2 -w -pthread -I"$mldr" -o "$tmp/probe" "$(dirname "$(realpath "$0")")/tpidrro_sha256_probe.c"
python3 -I - "$tmp/bytes" > "$tmp/rows" <<'P'
import hashlib, random, sys
b = random.Random(256).randbytes(1300000)
open(sys.argv[1], 'wb').write(b)
for n in [*range(401), 4095, 4096, 65537, 1300000]:
    print(n, hashlib.sha256(b[:n]).hexdigest())
P
"$tmp/probe" "$tmp/bytes" < "$tmp/rows"
