#!/usr/bin/env bash
# Build fl-ibtool: SweetPad's compilers for storyboards, xibs and Core Data models (MIT) as one small program for Linux.
# usage: build.sh OUT    writes the program to OUT
# env:   BUILD_DIR  where to compile (default: a temporary folder); JOBS (default 4); CARGO (default: cargo on PATH)
#        FL_IBTOOL_UPSTREAM  a folder that holds the files of UPSTREAM already (no network then, except for cargo)
#
# Fetches exactly the files that UPSTREAM lists, at its commit, and checks each one's sha256; applies patches/; builds with the crates that Cargo.lock
# names; then compiles the three files in tests/fixtures.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/UPSTREAM"
out=$(realpath -m "${1:?usage: build.sh OUT}")
base=${BUILD_DIR:-$(mktemp -d)}; mkdir -p "$base"
scratch=$(mktemp -d -p "$base" fl-ibtool.XXXXXX); trap 'rm -rf "$scratch"' EXIT
listed=$(sed -n 's/^# \([0-9a-f]\{64\}  \)/\1/p' "$here/UPSTREAM")

mkdir -p "$scratch/upstream"
while read -r _ path; do
  mkdir -p "$scratch/upstream/$(dirname "$path")"
  if [ -n "${FL_IBTOOL_UPSTREAM:-}" ]; then cp "$FL_IBTOOL_UPSTREAM/$path" "$scratch/upstream/$path"
  else printf 'url = "%s/%s/%s"\noutput = "%s"\n' "${UPSTREAM_URL/github.com/raw.githubusercontent.com}" "$UPSTREAM_COMMIT" "$path" "$scratch/upstream/$path" >> "$scratch/files"; fi
done <<< "$listed"
[ ! -f "$scratch/files" ] || curl -fsSL --retry 3 --parallel --config "$scratch/files"
(cd "$scratch/upstream" && printf '%s\n' "$listed" | sha256sum --check --quiet --strict) || { echo "fl-ibtool: a file of SweetPad is not the one UPSTREAM names" >&2; exit 1; }

cp -a "$here/Cargo.toml" "$here/Cargo.lock" "$here/crates" "$scratch/"
git -C "$scratch/upstream" init -q       # a repository of its own, so that `git apply` touches no other
for patch in "$here"/patches/*.patch; do git -C "$scratch/upstream" apply "$patch"; done
(cd "$scratch" && CARGO_TARGET_DIR="$scratch/target" "${CARGO:-cargo}" build --release --locked -j "${JOBS:-4}")
"$here/tests/smoke.sh" "$scratch/target/release/fl-ibtool"
mkdir -p "$(dirname "$out")"; install -m 755 "$scratch/target/release/fl-ibtool" "$out"
echo "fl-ibtool $UPSTREAM_TAG with $(ls "$here"/patches/*.patch | wc -l) patches: $(sha256sum "$out" | cut -c1-16)"
