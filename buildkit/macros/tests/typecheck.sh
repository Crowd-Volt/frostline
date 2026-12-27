#!/usr/bin/env bash
# Compile the files in cases/ against a kit and its SDK, as part of an app would be compiled. The first line of each file says what has to happen:
#   // expect: pass     or     // expect: fail: TEXT that the compiler has to say
# A second line `// flags: ...` gives the compiler more words.
# usage: typecheck.sh KIT
set -uo pipefail
KIT=$(realpath "${1:?usage: typecheck.sh KIT}"); HERE=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
wrong=0 n=0
for file in "$HERE"/cases/*.swift; do
  name=$(basename "$file" .swift); expect=$(sed -n '1s|^// expect: ||p' "$file"); read -ra flags <<< "$(sed -n '2s|^// flags: ||p' "$file")"
  cp "$file" "$work/case.swift"; n=$((n + 1))
  said=$(cd "$work" && BKIT_TARGET=${BKIT_TARGET:-arm64-apple-ios17.0-simulator} "$KIT/bin/bkit" swiftc -typecheck -parse-as-library -module-name Case "${flags[@]}" case.swift 2>&1); code=$?
  if { [ "$expect" = pass ] && [ $code = 0 ]; } || { [ "$expect" != pass ] && [ $code != 0 ] && grep -qF -- "${expect#fail: }" <<< "$said"; }; then echo "ok    $name"
  else echo "FAIL  $name: expected $expect, exit status $code"; grep 'error:' <<< "$said" | head -3; wrong=$((wrong + 1)); fi
done
echo "$((n - wrong)) of $n as expected"
[ $wrong = 0 ]
