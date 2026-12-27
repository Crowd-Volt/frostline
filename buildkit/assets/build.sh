#!/usr/bin/env bash
# Build accord, the open asset catalog compiler: the commit in UPSTREAM with the patches in patches/.
# usage: build.sh OUT    writes the program to OUT
# env:   BUILD_DIR  where to clone and compile (default: a temporary folder); JOBS (default 4); CARGO (default: cargo on PATH)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/UPSTREAM"
out=$(realpath -m "${1:?usage: build.sh OUT}")
base=${BUILD_DIR:-$(mktemp -d)}; src=$base/accord
rm -rf "$src"; mkdir -p "$base"
# Its reference catalogs lie in Git LFS and are for its own tests; a build does not need them.
GIT_LFS_SKIP_SMUDGE=1 git clone -q --filter=blob:none "$UPSTREAM_URL" "$src"
git -C "$src" -c advice.detachedHead=false checkout -q "$UPSTREAM_COMMIT"
for patch in "$here"/patches/*.patch; do git -C "$src" apply "$patch"; done
(cd "$src" && "${CARGO:-cargo}" build --release --locked -j "${JOBS:-4}")
mkdir -p "$(dirname "$out")"; install -m 755 "$src/target/release/accord" "$out"
rm -rf "$src"; [ -n "${BUILD_DIR:-}" ] || rmdir "$base"
"$out" --help >/dev/null
echo "accord ${UPSTREAM_COMMIT:0:8} with $(ls "$here"/patches/*.patch | wc -l) patches: $(sha256sum "$out" | cut -c1-16)"
