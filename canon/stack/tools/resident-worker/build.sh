#!/usr/bin/env bash
# Build the per-device resident worker for the kit: Go 1.25.14 (GOTOOLCHAIN), standard library only, reproducible
# (-trimpath, no VCS stamp, empty build id). No digest is committed: stack/kit/go-pins.sh builds twice and compares.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "usage: $0 OUTPUT" >&2
    exit 2
fi
output=$(realpath -m -- "$1")
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export GOTOOLCHAIN="${GOTOOLCHAIN:-go1.25.14}" GOOS="${GOOS:-linux}" GOARCH="${GOARCH:-arm64}" CGO_ENABLED=0 GOFLAGS=
if [[ "$GOARCH" == arm64 ]]; then export GOARM64="${GOARM64:-v8.0}"; fi
entry=; if [[ "$GOARCH" == arm64 ]]; then entry=' -E main.restEntry'; fi   # rest.go: a wait begins before the runtime
go build -mod=vendor -buildvcs=false -trimpath -ldflags="-s -w -buildid=$entry" -o "$output" .
