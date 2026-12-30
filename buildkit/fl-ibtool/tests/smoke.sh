#!/usr/bin/env bash
# smoke.sh FL-IBTOOL: a storyboard, a xib and a Core Data model of ours compile.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); bin=$(realpath "${1:?usage: smoke.sh FL-IBTOOL}"); files=$here/fixtures
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
fail() { echo "fl-ibtool: $*" >&2; exit 1; }
ib=("$bin" ibtool --errors --output-format human-readable-text --module Smoke --minimum-deployment-target 15.0)
"${ib[@]}" --compilation-directory "$out" "$files/Smoke.storyboard" >/dev/null
"${ib[@]}" --compile "$out/Smoke.nib" "$files/Smoke.xib" >/dev/null
"$bin" momc --iphonesimulator-deployment-target 15.0 --module Smoke "$files/Smoke.xcdatamodeld" "$out/" 2>/dev/null
for nib in "$out/Smoke.nib" "$out"/Smoke.storyboardc/*.nib; do [ "$(head -c 10 "$nib")" = NIBArchive ] || fail "$nib is not a nib archive"; done
for key in UISegmentedControlSelectedSegmentTintColor UIClearButtonMode UIMinimumTintColor UIMaximumTintColor; do
  grep -aq "$key" "$out/Smoke.nib" || fail "Smoke.nib has no $key (patches 0004 and 0005)"
done
# A green that sRGB cannot hold, as ibtool of Xcode 27.3 writes it; a system colour's light value beside its name; the traits as a number, 0.
for text in '-0.512 1.02 -0.311' secondarySystemBackgroundColor '0.949 0.949 0.969' UIAccessibilityTraits; do
  grep -aq -- "$text" "$out/Smoke.nib" || fail "Smoke.nib has no $text (patch 0007)"
done
for key in NSFirstLineHeadIndent NSLineSpacing; do grep -aq "$key" "$out/Smoke.nib" || fail "Smoke.nib has no $key (patch 0008)"; done
grep -aq UITableHeaderView "$out/Smoke.nib" || fail "Smoke.nib has a table without its search bar (patch 0010)"
# The bar's centre is (160, 22), two doubles. A value is the number of its key with the high bit set, a 0 for "one byte", and the byte: 2 is "not translucent".
LC_ALL=C grep -aqP '\x07\x00{6}d@\x00{6}6@' "$out/Smoke.nib" || fail "the search bar is not at its own place (patch 0010)"
python3 -I - "$out/Smoke.nib" <<'END' || fail "the search bar is translucent (patch 0010)"
import struct, sys
data, keys = open(sys.argv[1], 'rb').read(), []
number, at = struct.unpack_from('<2I', data, 26)
for _ in range(number):
    keys.append(data[at + 1:at + (data[at] & 127) + 1])
    at += len(keys[-1]) + 1
key = keys.index(b'UISearchBarTranslucence')
sys.exit((bytes([key | 128]) if key < 128 else bytes([key & 127, key >> 7 | 128])) + b'\0\2' not in data[at:])
END
! grep -aq NSHeadIndent "$out/Smoke.nib" || fail "Smoke.nib has an indent that nobody asked for"
for file in Smoke.storyboardc/Info.plist Smoke.momd/Smoke.mom Smoke.momd/VersionInfo.plist; do [ -f "$out/$file" ] || fail "$file was not written"; done
# A nib and a class are named after what the document says. What is no file name is refused, and what an earlier build made stays (patch 0006).
refused() { ! said=$("$@" 2>&1) && [[ $said == *'invalid output file name'* ]] || fail "a name that is none was taken: $said"; }
page=$(<"$files/Smoke.storyboard") model=$(<"$files/Smoke.xcdatamodeld/Smoke.xcdatamodel/contents"); mkdir "$out/Names.xcdatamodel"
for name in 'a/b' 'a\b'; do
  printf '%s\n' "${page//vw1-aa-001/"$name"}" > "$out/Names.storyboard"
  refused "${ib[@]}" --compile "$out/Smoke.storyboardc" "$out/Names.storyboard"
  [ -f "$out/Smoke.storyboardc/Info.plist" ] || fail "a storyboard that was refused took the one before it away"
  printf '%s\n' "${model//'representedClassName="Track"'/"representedClassName=\"$name\""}" > "$out/Names.xcdatamodel/contents"
  refused "$bin" momc --action generate --module Smoke "$out/Names.xcdatamodel" "$out/classes"
done
