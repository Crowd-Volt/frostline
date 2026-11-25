#!/bin/bash
# Build the kit's Go binaries twice. An optional output directory receives their pins.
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
mkdir -p "$scratch"/{first,second,pins/go,pins/stack}
export GOOS=linux GOARCH=arm64 GOARM64=v8.0 GOTOOLCHAIN=go1.25.5 GOFLAGS= CGO_ENABLED=0

check_worker() {
    local name=$1 source=$2 pin=$3 pass binary first second
    local -a command
    for pass in first second; do
        binary="$scratch/$pass/$name"
        command=(bash "$source/build.sh" "$binary")
        if [ "$name" = frostline-goru ]; then
            command+=("$scratch/$pass/goru-notices.txt")
        fi
        if ! "${command[@]}" || [ ! -s "$binary" ]; then
            printf 'PREFLIGHT FAIL: %s linux/arm64 build %s failed\n' "$name" "$pass"
            return 1
        fi
    done
    first=$(shasum -a 256 < "$scratch/first/$name" | cut -d' ' -f1)
    second=$(shasum -a 256 < "$scratch/second/$name" | cut -d' ' -f1)
    if [ "$first" != "$second" ]; then
        printf 'PREFLIGHT FAIL: %s linux/arm64 builds differ (%s, %s)\n' "$name" "$first" "$second"
        return 1
    fi
    mkdir -p "$scratch/pins/$(dirname "$pin")"
    printf '%s\n' "$first" > "$scratch/pins/$pin"
}
check_front() {
    local source=go/cmd/frostline pass pin
    for pass in first second; do
        bash "$source/build.sh" "$scratch/$pass" linux-arm64 || return 1
    done
    pin="$scratch/first/linux-arm64.sha256"
    if ! cmp -s "$pin" "$scratch/second/linux-arm64.sha256"; then
        echo 'PREFLIGHT FAIL: Frostline front linux/arm64 builds differ'
        return 1
    fi
    if ! cmp -s "$pin" "$source/linux-arm64.sha256"; then
        printf 'PREFLIGHT FAIL: Frostline front linux/arm64 pin is stale (built %s)\n' "$(< "$pin")"
        return 1
    fi
    mkdir -p "$scratch/pins/$source"
    cp -- "$pin" "$scratch/pins/$source/linux-arm64.sha256"
}

failed=0
check_worker frostline-core go/cmd/frostline-core go/cmd/frostline-core/linux-arm64.sha256 || failed=1
check_worker frostline-resident stack/tools/resident-worker stack/tools/resident-worker/linux-arm64.sha256 || failed=1
check_worker frostline-goru stack/tools/goru-worker stack/tools/goru-worker/linux-arm64.sha256 || failed=1
if [ -f go/cmd/frostline/build.sh ]; then
    check_front || failed=1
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
