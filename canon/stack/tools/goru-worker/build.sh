#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 OUTPUT [NOTICES]" >&2
    exit 2
fi
output=$(realpath -m -- "$1")
notices=
if [[ $# == 2 ]]; then
    notices=$(realpath -m -- "$2")
fi
test_binary=
if [[ -n ${FROSTLINE_GORU_TEST_BINARY:-} ]]; then
    test_binary=$(realpath -m -- "$FROSTLINE_GORU_TEST_BINARY")
fi
# The Go gate lints this folder in place against goru as built here: with FROSTLINE_GORU_SOURCE set, goru and its QuickJS binary
# are copied there and nothing is built (canon/go/tools/check.py).
source_out=
if [[ -n ${FROSTLINE_GORU_SOURCE:-} ]]; then
    source_out=$(realpath -m -- "$FROSTLINE_GORU_SOURCE")
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

# The upstream Go module zip omits the generated QuickJS binary.
curl -fLsS --retry 5 --retry-delay 5 --retry-all-errors --max-time 120 -o "$scratch/javascript.wasm" \
    'https://github.com/quickjs-ng/quickjs/releases/download/v0.11.0/qjs-wasi.wasm'
(
    cd -- "$scratch"
    sha256sum --check --status <<'SUMS'
f9742952f9989b1558c4a79bedfb351d6ca33ff22a41e886517cae5196e6d783  javascript.wasm
SUMS
)
go mod download github.com/caffeineduck/goru
module_dir=$(go list -m -f '{{.Dir}}' github.com/caffeineduck/goru)
cp -R -- "$module_dir" "$scratch/goru"
find "$scratch/goru" -type d -exec chmod u+w {} +
cp -- "$scratch/javascript.wasm" "$scratch/goru/language/javascript/"
if [[ -n $source_out ]]; then
    cp -R -- "$scratch/goru" "$source_out"
    exit 0
fi
cp -- go.mod go.sum ./*.go "$scratch/"
(
    cd -- "$scratch"
    go mod edit -replace 'github.com/caffeineduck/goru=./goru'
    go mod vendor
    if [[ ${FROSTLINE_GORU_TEST:-0} == 1 ]]; then
        # Containment applies to every thread only without cgo, as in the kit build.
        CGO_ENABLED=0 go test -mod=vendor .
    fi
    if [[ -n $test_binary ]]; then
        # The escape suite's probe child (tests/test_goru_containment.py EscapeSuite) runs the same containment code.
        CGO_ENABLED=0 go test -mod=vendor -c -o "$test_binary" .
    fi
    CGO_ENABLED=0 go build -mod=vendor -buildvcs=false -trimpath -ldflags=-buildid= -o "$output" .
)

if [[ -n $notices ]]; then
    curl -fLsS --retry 5 --retry-delay 5 --retry-all-errors --max-time 120 -o "$scratch/QuickJS-LICENSE" \
        'https://raw.githubusercontent.com/quickjs-ng/quickjs/v0.11.0/LICENSE'
    (
        cd -- "$scratch"
        sha256sum --check --status <<'SUMS'
98de27cc1e8c21a61cb242021aeb5b3711d694fab59fd75ad5b84c36b2c86b7e  QuickJS-LICENSE
SUMS
    )
    {
        printf 'QuickJS-NG v0.11.0\n'
        cat -- "$scratch/QuickJS-LICENSE"
        printf '\nGo runtime %s\n' "$(go env GOVERSION)"
        cat -- "$(go env GOROOT)/LICENSE"
        for module in github.com/caffeineduck/goru github.com/tetratelabs/wazero github.com/evanw/esbuild golang.org/x/sys; do
            go list -m -f '{{.Path}} {{.Version}}' "$module"
            src=$(go list -m -f '{{.Dir}}' "$module")
            if [[ -f $src/LICENSE ]]; then
                cat -- "$src/LICENSE"
            else
                cat -- "$src/LICENSE.md"
            fi
            printf '\n'
        done
    } > "$notices"
fi
