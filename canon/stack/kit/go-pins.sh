#!/bin/bash
# Build the kit's Go binaries twice and compare: first in the tree with this host's Go build cache, then from a copy of the
# Go sources at another path with an empty cache, so every package is compiled again. No digest is committed. An optional
# output directory receives this run's digests; make_kit412.py packs only a binary that matches them.
set -euo pipefail
output=${1:-}
if [ -n "$output" ]; then
    mkdir -p "$output"
    output=$(cd "$output" && pwd)
fi
tree=$(cd "${2:-$(dirname "$0")/../..}" && pwd)
cd "$tree"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/fl-go-pins.XXXXXXXX")
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$scratch"/{first,second,pins/go,pins/stack,relocated/stack/tools}
cp -R -- go "$scratch/relocated/go"
cp -R -- stack/tools/resident-worker stack/tools/goru-worker "$scratch/relocated/stack/tools/"
export GOOS=linux GOARCH=arm64 GOARM64=v8.0 GOTOOLCHAIN=go1.25.5 GOFLAGS= CGO_ENABLED=0

build_pass() {   # build_pass first|second SOURCE/build.sh ARG...
    if [ "$1" = first ]; then
        bash "${@:2}"
    else
        (cd "$scratch/relocated" && GOCACHE="$scratch/gocache" bash "${@:2}")
    fi
}
check_worker() {   # check_worker NAME SOURCE: SOURCE is the directory of the binary's build.sh
    local name=$1 source=$2 pass binary first second
    local -a args
    for pass in first second; do
        binary="$scratch/$pass/$name"
        args=("$binary")
        if [ "$name" = frostline-goru ]; then
            args+=("$scratch/$pass/goru-notices.txt")
        elif [ "$name" = frostline-front ]; then
            binary="$scratch/$pass/frostline-linux-arm64"
            args=("$scratch/$pass" linux-arm64)
        fi
        if ! build_pass "$pass" "$source/build.sh" "${args[@]}" || [ ! -s "$binary" ]; then
            printf 'PREFLIGHT FAIL: %s linux/arm64 build %s failed\n' "$name" "$pass"
            return 1
        fi
        printf -v "$pass" '%s' "$(shasum -a 256 < "$binary" | cut -d' ' -f1)"
        if ! [[ ${!pass} =~ ^[0-9a-f]{64}$ ]]; then   # errexit is off here: two empty digests would compare equal
            printf 'PREFLIGHT FAIL: %s linux/arm64 build %s has no sha256\n' "$name" "$pass"
            return 1
        fi
    done
    if [ "$first" != "$second" ]; then
        printf 'PREFLIGHT FAIL: %s linux/arm64 builds differ (%s, %s)\n' "$name" "$first" "$second"
        return 1
    fi
    mkdir -p "$scratch/pins/$source"
    printf '%s\n' "$first" > "$scratch/pins/$source/linux-arm64.sha256"
}

failed=0
check_worker frostline-core go/cmd/frostline-core || failed=1
check_worker frostline-resident stack/tools/resident-worker || failed=1
check_worker frostline-goru stack/tools/goru-worker || failed=1
if [ -f go/cmd/frostline/build.sh ]; then
    check_worker frostline-front go/cmd/frostline || failed=1
fi
if [ "$failed" != 0 ]; then
    echo 'PREFLIGHT FAIL: Go worker builds are not reproducible'
    exit 1
fi
(
    cd "$scratch/pins"
    python3 - <<'PY_HASH' > SHA256SUMS
import hashlib
from pathlib import Path
for pin in sorted(Path('.').rglob('linux-arm64.sha256')):
    print(f'{hashlib.sha256(pin.read_bytes()).hexdigest()}  {pin}')
PY_HASH
)
if [ -n "$output" ]; then
    rsync -a --delete "$scratch/pins/" "$output/"
fi
printf 'CANARY KIT PINS PASS %s\n' "$(shasum -a 256 < "$scratch/pins/SHA256SUMS" | cut -d' ' -f1)"
