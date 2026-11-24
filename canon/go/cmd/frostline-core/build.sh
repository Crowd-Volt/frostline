#!/usr/bin/env bash
# Build the box service for the kit: Go 1.25.5 (GOTOOLCHAIN), vendored modules only, reproducible (-trimpath, no VCS stamp,
# empty build id). make_kit412.py checks the result against linux-arm64.sha256.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "usage: $0 OUTPUT" >&2
    exit 2
fi
output=$(realpath -m -- "$1")
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
export GOTOOLCHAIN="${GOTOOLCHAIN:-go1.25.5}" GOOS="${GOOS:-linux}" GOARCH="${GOARCH:-arm64}" CGO_ENABLED=0 GOFLAGS=
if [[ "$GOARCH" == arm64 ]]; then export GOARM64="${GOARM64:-v8.0}"; fi
go build -mod=vendor -buildvcs=false -trimpath -ldflags='-s -w -buildid=' -o "$output" ./cmd/frostline-core
