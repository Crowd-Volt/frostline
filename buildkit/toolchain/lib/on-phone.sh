# on_phone KIT: the programs that swb/onphone.py runs on a phone, compiled from our sources with the user's SDK. Sourced by setup.sh.
on_phone() {
  local kit=$1 source frameworks name
  rm -rf "$kit/on-phone.new"; mkdir -p "$kit/on-phone.new"
  while read -r source frameworks; do
    name=$(basename "$source" .m)
    # shellcheck disable=SC2086
    "$kit/bin/bkit" clang -fobjc-arc -fmodules -O1 -Wall -Werror -Wno-deprecated-declarations $(printf -- '-framework %s ' $frameworks) "$kit/swb/$source" -o "$kit/on-phone.new/$name" || return 1
    "$kit/bin/bkit" sign "$kit/on-phone.new/$name" || return 1
  done <<'SOURCES'
coreml/flcoreml.m Foundation CoreML
scenekit/flscnbuild.m Foundation SceneKit QuartzCore UIKit
SOURCES
  rm -rf "$kit/on-phone"; mv "$kit/on-phone.new" "$kit/on-phone"
}
