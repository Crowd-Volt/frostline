#!/usr/bin/env bash
set -euo pipefail

targets=(darwin-amd64 darwin-arm64 linux-amd64 linux-arm64)
if [[ $# != 1 && ( $# != 2 || " ${targets[*]} " != *" $2 "* ) ]]; then
    echo "usage: $0 OUTPUT_DIRECTORY [${targets[*]}]" >&2
    exit 2
fi
mkdir -p -- "$1"
destination=$(cd -- "$1" && pwd)
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
export GOTOOLCHAIN=go1.25.14 CGO_ENABLED=0 GOENV=off GOWORK=off GOFLAGS=
export GOAMD64=v1 GOARM64=v8.0
if [[ $# = 2 ]]; then
    targets=("$2")
fi
for target in "${targets[@]}"; do
    binary="$destination/frostline-$target"
    GOOS=${target%-*} GOARCH=${target#*-} go build -p=2 -mod=vendor -trimpath -buildvcs=false -ldflags='-s -w -buildid=' -o "$binary" ./cmd/frostline
    shasum -a 256 "$binary" | cut -d' ' -f 1 > "$destination/$target.sha256"
done
