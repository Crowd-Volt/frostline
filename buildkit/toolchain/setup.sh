#!/usr/bin/env bash
# Install everything that builds iOS simulator apps on arm64 Linux into ONE folder, the kit. Run it again at any time: a part that is
# current is left alone (the key it was built from lies beside it, lib/built.sh).
#
# usage: setup.sh (--from-xip Xcode.xip [--iphone] | --sdk PATH/iPhoneSimulator.sdk [--iphone-sdk PATH/iPhoneOS.sdk]) [--tests PATH] [--prefix DIR]
#                 [--jobs N] [--accept-sdk-notice] [--no-apt] [--no-checks]
#   --from-xip  the Xcode download that you fetched from Apple yourself. Only the simulator SDK and the XCTest files are taken out of it, into DIR-sdk
#               beside the kit. The file is read on this machine and sent nowhere. The sums inside it are checked, Apple's own signature on it is not.
#   --iphone    take the SDK of an iPhone out of it too: `flb ipa` makes apps for a real iPhone with it
#   --sdk       an iPhoneSimulator.sdk folder that you copied from your own Mac. The kit links to it and copies nothing.
#   --iphone-sdk  the same for an iPhoneOS.sdk folder. It can be given later, when the kit stands already
#   --tests     what `flb test` needs beside the SDK: the folder iPhoneSimulator.platform of the same Xcode, or its folders Developer/Library and
#               Developer/usr in a folder of their own. The kit links to it. From a .xip, or an SDK that lies in its platform's folder, it comes by itself.
#   --prefix    the kit's folder (default ~/buildkit-tc)
#   --jobs      compile jobs at once, 1 to 16 (default 4)
#   --accept-sdk-notice  you have read the note about Apple's agreement below and decided; without it setup asks once
#   --no-apt    install no Ubuntu packages; stop with their names when some are missing
#   --no-checks leave out the two small apps that setup builds at the end
#   --keys      print the build keys and leave
#
# Every download is pinned by its sha256 (the Swift archive is also checked against Swift's release key), every git source by its commit.
# Outside the kit and DIR-sdk setup writes two small files beside the kit (DIR.install.lock, DIR.install-lock.py), what the compilers and SwiftPM
# keep in ~/.cache, and the Ubuntu packages in PACKAGES, which it installs with sudo when they are missing.
set -euo pipefail
trap 'echo "setup.sh: failed at line $LINENO: $BASH_COMMAND" >&2; [ -z "${INSTALLING:-}" ] || rm -f "$PREFIX/READY"' ERR

HERE=$(cd "$(dirname "$0")" && pwd); BUILDKIT=$(cd "$HERE/.." && pwd)
PREFIX=$HOME/buildkit-tc SDK_IN= XIP= TESTS_IN= JOBS=4 NO_APT=0 CHECKS=1 KEYS=0 ACCEPTED=0 IPHONE=0 IPHONE_IN=
usage() { sed -n '2,/^set /p' "$0" | sed -n 's/^# \{0,1\}//p'; }
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) PREFIX=$2; shift 2;;
    --sdk) SDK_IN=$2; shift 2;;
    --from-xip) XIP=$2; shift 2;;
    --tests) TESTS_IN=$2; shift 2;;
    --iphone) IPHONE=1; shift;;
    --iphone-sdk) IPHONE_IN=$2; shift 2;;
    --jobs) JOBS=$2; shift 2;;
    --accept-sdk-notice) ACCEPTED=1; shift;;
    --no-apt) NO_APT=1; shift;;
    --no-checks) CHECKS=0; shift;;
    --keys) KEYS=1; shift;;
    -h|--help) usage; exit 0;;
    *) echo "setup.sh: unknown argument $1" >&2; exit 2;;
  esac
done
[[ "$JOBS" =~ ^([1-9]|1[0-6])$ ]] || { echo "setup.sh: --jobs is a number from 1 to 16" >&2; exit 2; }
[ "$(uname -s)-$(uname -m)" = Linux-aarch64 ] || { echo "setup.sh: these tools run on arm64 Linux only (this is $(uname -s) $(uname -m))" >&2; exit 2; }
PREFIX=$(realpath -m "$PREFIX")
# The engine reads the path of the kit's clang as a list of words.
case "$PREFIX" in *[[:space:]]*) echo "setup.sh: the kit's path must hold no blank: $PREFIX" >&2; exit 2;; esac
. "$HERE/lib/built.sh"
. "$HERE/versions.env"
. "$HERE/lib/layout.sh"
. "$HERE/lib/on-phone.sh"
. "$BUILDKIT/assets/UPSTREAM"; ACCORD_URL=$UPSTREAM_URL ACCORD_COMMIT=$UPSTREAM_COMMIT

# ---------------------------------------------------------------- what each compiled part is built from
sum() { cat "$@" | sha256sum | cut -c1-16; }
tree_sum() { (cd "$1" && find . -type f ! -path './out/*' ! -path './.build/*' -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) | sha256sum | cut -c1-16; }
SWIFT_KEY=swift-$SWIFT_SHA
# lipo and nm read the LLVM code that Rust puts into its libraries, and only that of an LLVM as old as their own. So they come with the linker.
LLVM_NEW="lld llvm-libtool-darwin llvm-lipo llvm-nm" LLVM_OLD="llvm-install-name-tool llvm-otool llvm-objdump dsymutil llvm-strip llvm-objcopy llvm-readtapi"
LLVM_KEY=llvm-$LLVM_SHA-$LLVM18_SHA-$LIBLLVM18_SHA-$(echo $LLVM_NEW $LLVM_OLD | tr ' ' -)
ENGINE_KEY=engine-$SWB_COMMIT-$SWB_DRIVER_COMMIT-$(sum "$BUILDKIT"/swb/patches/swift-build/*.patch "$BUILDKIT"/swb/patches/swift-driver/*.patch "$HERE/swift-build.resolved")-$SWIFT_SHA
ACCORD_KEY=accord-$ACCORD_COMMIT-$RUST_VER-$(sum "$BUILDKIT"/assets/patches/*.patch "$BUILDKIT/assets/build.sh")
IBTOOL_KEY=fl-ibtool-$RUST_VER-$(tree_sum "$BUILDKIT/fl-ibtool")
MACROS_KEY=macros-$(tree_sum "$BUILDKIT/macros")-$SWIFT_SHA
PODS_KEY=cocoapods-$(sum "$HERE/gems.txt")
METAL_KEY=metal-$(tree_sum "$BUILDKIT/metal")-$(tree_sum "$BUILDKIT/../runtime/indium-metal/msl")-$(tree_sum "$BUILDKIT/../runtime/indium-metal/indium-patches")
if [ "$KEYS" = 1 ]; then printf '%s\n' "$SWIFT_KEY" "$ENGINE_KEY" "$ACCORD_KEY" "$IBTOOL_KEY" "$MACROS_KEY" "$PODS_KEY" "$METAL_KEY"; exit 0; fi

# ---------------------------------------------------------------- Apple's SDK
sdk_version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1] + "/SDKSettings.json"))["Version"])' "$1" 2>/dev/null; }
is_sdk() { grep -q "\"CanonicalName\" *: *\"$2" "$1/SDKSettings.json" 2>/dev/null; }          # is_sdk FOLDER iphonesimulator|iphoneos
sdk_notice() {
  cat >&2 <<'NOTE'

Apple's SDK
  These tools need the iOS simulator SDK, which is part of Apple's Xcode. It is not in Frostline and Frostline does not fetch it: you give setup
  your own copy. Apple's agreement for Xcode and its SDKs allows them on Apple computers only. Using the SDK on this machine is
  your own decision, and so is what your use of it means.

NOTE
  case "$ACCEPTED" in
    1) echo "setup.sh: --accept-sdk-notice given, going on" >&2; return;;
    before) echo "setup.sh: going on with the SDK that this kit has already" >&2; return;;
  esac
  [ -t 0 ] || { echo "setup.sh: nobody can be asked here (no terminal). When you have decided, run it again with --accept-sdk-notice" >&2; exit 2; }
  local answer; read -r -p "Go on with your copy of the SDK? [y/N] " answer
  case "$answer" in [Yy]|[Yy][Ee][Ss]) ;; *) echo "setup.sh: stopped, nothing was installed" >&2; exit 2;; esac
}
if [ -n "$XIP" ] && [ -n "$SDK_IN" ]; then echo "setup.sh: give --from-xip or --sdk, not both" >&2; exit 2; fi
[ "$IPHONE" = 0 ] || [ -n "$XIP" ] || { echo "setup.sh: --iphone goes with --from-xip Xcode.xip; a folder is given with --iphone-sdk PATH/iPhoneOS.sdk" >&2; exit 2; }
if [ -z "$XIP$SDK_IN" ] && [ -e "$PREFIX/sdk/default/SDK/SDKSettings.json" ]; then SDK_IN=$(realpath "$PREFIX/sdk/default/SDK"); ACCEPTED=before; fi
if [ "$IPHONE" = 0 ] && [ -z "$IPHONE_IN" ] && [ -e "$PREFIX/sdk/iphone/SDK/SDKSettings.json" ]; then IPHONE_IN=$(realpath "$PREFIX/sdk/iphone/SDK"); fi
[ -n "$XIP$SDK_IN" ] || { echo "setup.sh: give --from-xip Xcode.xip or --sdk PATH/iPhoneSimulator.sdk (docs: buildkit/README.md, \"Apple's SDK\")" >&2; exit 2; }
[ -z "$XIP" ] || [ -f "$XIP" ] || { echo "setup.sh: no such file: $XIP" >&2; exit 2; }
if [ -n "$SDK_IN" ]; then
  SDK_IN=$(realpath "$SDK_IN")
  is_sdk "$SDK_IN" iphonesimulator || { echo "setup.sh: not an iOS simulator SDK: $SDK_IN" >&2; exit 2; }
fi
if [ -n "$IPHONE_IN" ]; then
  is_sdk "$IPHONE_IN" iphoneos || { echo "setup.sh: not the SDK of an iPhone (iPhoneOS.sdk): $IPHONE_IN" >&2; exit 2; }
  IPHONE_IN=$(realpath "$IPHONE_IN")
fi
sdk_notice
if [ -n "$XIP" ]; then
  echo "setup.sh: taking the $([ "$IPHONE" = 0 ] && echo "simulator SDK" || echo "SDKs of the simulator and of the iPhone") out of $(basename "$XIP") (several minutes)"
  wanted=(iPhoneSimulator); [ "$IPHONE" = 0 ] || wanted+=(iPhoneOS)
  python3 -I "$HERE/lib/xip_sdk.py" "$XIP" "$PREFIX-sdk" "${wanted[@]}"
  SDK_IN=$(realpath "$PREFIX-sdk/iPhoneSimulator.sdk")
  [ "$IPHONE" = 0 ] || IPHONE_IN=$(realpath "$PREFIX-sdk/iPhoneOS.sdk")
fi
test_files() { python3 -I -B "$BUILDKIT/swb/testfiles.py" "$1"; }       # the folder that holds them, or what is missing
if [ -n "$TESTS_IN" ]; then
  TESTS_IN=$(test_files "$TESTS_IN") || exit 2
else
  for near in "$(dirname "$SDK_IN")/tests" "$(dirname "$SDK_IN")/.."; do
    [ ! -d "$near/Library/Frameworks/XCTest.framework" ] || { TESTS_IN=$(test_files "$near") || echo "setup.sh: warning: the kit will not run tests" >&2; break; }
  done
fi
fits() {  # fits SDK VERSION: whether this Swift can use it
  [[ "$2" =~ ^[0-9]+([.][0-9]+)+$ ]] || { echo "setup.sh: $1/SDKSettings.json names no version" >&2; exit 2; }
  local pair; for pair in "${SDKS_SUPPORTED[@]}"; do [ "${pair%%=*}" != "$2" ] || return 0; done
  case "$2" in
    27.*) echo "setup.sh: warning: Swift $SWIFT_VER was not tried with the iOS $2 SDK (tried: ${SDKS_SUPPORTED[*]%%=*})" >&2;;
    *) echo "setup.sh: Swift $SWIFT_VER needs an iOS 27 SDK, this one is $2 (tried: ${SDKS_SUPPORTED[*]%%=*})" >&2; exit 2;;
  esac
}
SDK_VERSION=$(sdk_version "$SDK_IN"); fits "$SDK_IN" "$SDK_VERSION"
IPHONE_VERSION=; [ -z "$IPHONE_IN" ] || { IPHONE_VERSION=$(sdk_version "$IPHONE_IN"); fits "$IPHONE_IN" "$IPHONE_VERSION"; }

# ---------------------------------------------------------------- the kit's folder, held by one installer at a time
mkdir -p "$(dirname "$PREFIX")"
exec 8<>"$PREFIX.install.lock"
/usr/bin/python3 -I -B "$HERE/lib/kit_install_lock.py" exclusive 8
chmod 0644 "$PREFIX.install.lock"
install -m 0644 "$HERE/lib/kit_install_lock.py" "$PREFIX.install-lock.py"
export BKIT_INSTALL_LOCKED=$PREFIX
DL=$PREFIX/.dl LOG=$PREFIX/logs
mkdir -p "$DL" "$LOG" "$PREFIX/bin"
INSTALLING=1; rm -f "$PREFIX/READY"
T0=$EPOCHREALTIME
say() { awk -v a="$T0" -v b="$EPOCHREALTIME" -v m="$*" 'BEGIN{printf "[setup %6.1fs] %s\n", b-a, m}'; }
NICE=(nice -n 19)
export BKIT_JOBS=$JOBS

PACKAGES="binutils ca-certificates clang-19 curl gcc git libc6-dev libcurl4-openssl-dev libedit2 libffi8 libgcc-13-dev libheif-examples libheif-plugin-libde265
libncurses-dev libpython3-dev libsqlite3-0 libsqlite3-dev libstdc++-13-dev libxml2 libxml2-dev libz3-4 libz3-dev libzstd1 llvm-19 llvm-19-dev make patch pkg-config procps python3 rsync ruby tzdata
unzip xz-utils zlib1g-dev"
package_lists() {  # package_lists SUDO: `apt-get update`, which does not wait for another one (a fresh machine updates itself), unlike the install after it
  local try out
  for try in {1..180}; do
    if out=$($1 env LC_ALL=C apt-get -o DPkg::Lock::Timeout=1800 update 2>&1); then printf '%s\n' "$out" >"$LOG/apt.log"; return 0; fi
    printf '%s\n' "$out" >"$LOG/apt.log"
    case $out in *'Could not get lock /var/lib/apt/lists/lock'*) ;; *) return 1;; esac
    [ "$try" != 1 ] || say "another apt-get is updating the package lists; waiting for it (up to 30 minutes)"
    sleep "${APT_WAIT:-10}"
  done
  return 1
}
packages() {
  local missing=() p sudo=sudo
  for p in $PACKAGES; do dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || missing+=("$p"); done
  [ ${#missing[@]} -gt 0 ] || return 0
  [ "$NO_APT" = 0 ] || { echo "setup.sh: these packages are missing (--no-apt): ${missing[*]}" >&2; exit 1; }
  [ "$(id -u)" != 0 ] || sudo=
  say "Ubuntu packages: ${missing[*]}"
  package_lists "$sudo" || { tail -20 "$LOG/apt.log" >&2; exit 1; }
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=1800 install -y --no-install-recommends "${missing[@]}" >>"$LOG/apt.log" 2>&1 \
    || { tail -20 "$LOG/apt.log" >&2; exit 1; }
}

fetch() {  # fetch URL SHA256 [NAME]: a checked download, its path on standard output
  local file=$DL/${3:-$(basename "${1//%2F/-}")}
  if ! { [ -f "$file" ] && echo "$2  $file" | sha256sum -c --status; }; then
    curl -fsSL --compressed --retry 3 -o "$file.part" "$1"         # a server can send a file packed without being asked to
    echo "$2  $file.part" | sha256sum -c --status || { echo "setup.sh: $1 has another sha256 than the one pinned in $HERE" >&2; rm -f "$file.part"; exit 1; }
    mv "$file.part" "$file"
  fi
  printf '%s\n' "$file"
}

# ---------------------------------------------------------------- Swift, LLVM's linker and tools, the signer
downloads() {  # what the parts that are not there yet are made of; every SDK needs the last one
  local pids=() p one wanted=()
  built_from "$PREFIX/swift" "$SWIFT_KEY" || wanted+=("$SWIFT_URL $SWIFT_SHA")
  { built_from "$PREFIX/llvm23" "$LLVM_KEY" && built_from "$PREFIX/llvm18" "$LLVM_KEY"; } || wanted+=("$LLVM_URL $LLVM_SHA" "$LLVM18_URL $LLVM18_SHA" "$LIBLLVM18_URL $LIBLLVM18_SHA")
  built_from "$PREFIX/rcodesign" "$RCODESIGN_SHA" || wanted+=("$RCODESIGN_URL $RCODESIGN_SHA")
  wanted+=("$COMPILER_RT_URL $COMPILER_RT_SHA")
  say "downloads (about 3 GB the first time)"
  for one in "${wanted[@]}"; do fetch "${one% *}" "${one#* }" >/dev/null & pids+=($!); done
  for p in "${pids[@]}"; do wait "$p"; done
}

swift_toolchain() {
  built_from "$PREFIX/swift" "$SWIFT_KEY" && return
  forget_built "$PREFIX/swift"; say "Swift $SWIFT_VER: signature and unpacking"
  local p keys tar=$DL/$(basename "$SWIFT_URL"); keys=$(mktemp -d)
  # The signature and the keys need no sum: the key has to be the one that versions.env names.
  for p in "$SWIFT_URL.sig" "$SWIFT_KEYS_URL"; do curl -fsSL --compressed --retry 3 -o "$DL/$(basename "$p")" "$p"; done
  python3 -I - "$DL/$(basename "$SWIFT_KEYS_URL")" "$keys/keys.gpg" <<'PY'
import base64, re, sys
out = b''
for block in re.findall(r'-----BEGIN PGP PUBLIC KEY BLOCK-----\n(.*?)-----END PGP PUBLIC KEY BLOCK-----', open(sys.argv[1]).read(), re.S):
    body = block.split('\n\n', 1)[1] if '\n\n' in block else block
    out += base64.b64decode(''.join(line for line in body.splitlines() if line and not line.startswith('=')))
open(sys.argv[2], 'wb').write(out)
PY
  GNUPGHOME=$keys gpgv --keyring "$keys/keys.gpg" --status-fd 1 "$tar.sig" "$tar" 2>/dev/null | grep -E "^\[GNUPG:\] VALIDSIG .*$SWIFT_SIGNER" >/dev/null \
    || { echo "setup.sh: the Swift archive is not signed with Swift's release key" >&2; rm -rf "$keys"; exit 1; }
  rm -rf "$keys" "$PREFIX/swift" "$PREFIX/swift.new"; mkdir -p "$PREFIX/swift.new"
  tar -xzf "$tar" -C "$PREFIX/swift.new" --strip-components=1
  # A package's build plugin finds the tools of the system only beside the compiler, and one that was written on a Mac asks for the sed of a Mac.
  ln -sfn ../../../swb/bin/sed "$PREFIX/swift.new/usr/bin/sed"
  mv "$PREFIX/swift.new" "$PREFIX/swift"; record_built "$PREFIX/swift" "$SWIFT_KEY"
}
swift_header() {
  # In a Debug build this header of Swift's keeps every inline function that a module has for C++, for the debugger. The open clang then goes round in
  # circles over an optional of an optional ("recursive template instantiation exceeded maximum depth"). So they are kept only where they are used, as in Release.
  local header=$PREFIX/swift/usr/lib/swift/swiftToCxx/_SwiftCxxInteroperability.h
  [ "$(grep -cxF '#if 0 && defined(DEBUG) && __has_attribute(used)' "$header")" = 0 ] || return 0
  [ "$(grep -cxF '#if defined(DEBUG) && __has_attribute(used)' "$header")" = 1 ] || { echo "setup.sh: $header is another one than the one of Swift $SWIFT_VER" >&2; exit 1; }
  sed -i '/^#if defined(DEBUG) && __has_attribute(used)$/s/#if /#if 0 \&\& /' "$header"
}

llvm_tools() {
  local b x=$PREFIX/llvm18.new
  if ! built_from "$PREFIX/llvm23" "$LLVM_KEY"; then
    forget_built "$PREFIX/llvm23"; say "LLVM $LLVM_VER: linker, libtool, lipo and nm"
    rm -rf "$PREFIX/llvm23"; mkdir -p "$PREFIX/llvm23/bin"
    tar -xJf "$DL/$(basename "$LLVM_URL")" --occurrence=1 -C "$PREFIX/llvm23/bin" --strip-components=2 $(printf "LLVM-$LLVM_VER-Linux-ARM64/bin/%s " $LLVM_NEW)
    chmod 755 "$PREFIX/llvm23/bin/"*; ln -sfn lld "$PREFIX/llvm23/bin/ld64.lld"
    "$PREFIX/llvm23/bin/ld64.lld" --version | grep -q "LLD $LLVM_VER"
    record_built "$PREFIX/llvm23" "$LLVM_KEY"
  fi
  built_from "$PREFIX/llvm18" "$LLVM_KEY" && return
  forget_built "$PREFIX/llvm18"; say "LLVM 18: otool, strip, dsymutil and others for Mach-O"
  rm -rf "$x" "$PREFIX/llvm18"; mkdir -p "$x" "$PREFIX/llvm18/bin" "$PREFIX/llvm18/lib"
  dpkg-deb -x "$DL/$(basename "$LLVM18_URL")" "$x"; dpkg-deb -x "$DL/$(basename "$LIBLLVM18_URL")" "$x"
  for b in $LLVM_OLD; do
    cp -a "$x/usr/lib/llvm-18/bin/$b" "$PREFIX/llvm18/bin/"
  done
  cp -a "$x/usr/lib/llvm-18/lib/"libLLVM.so* "$PREFIX/llvm18/lib/"; cp "$x/usr/share/doc/llvm-18/copyright" "$PREFIX/llvm18/COPYRIGHT"
  "$PREFIX/llvm18/bin/llvm-strip" --version >/dev/null
  rm -rf "$x"; record_built "$PREFIX/llvm18" "$LLVM_KEY"
}

rcodesign() {
  built_from "$PREFIX/rcodesign" "$RCODESIGN_SHA" && return
  forget_built "$PREFIX/rcodesign"; rm -rf "$PREFIX/rcodesign"; mkdir -p "$PREFIX/rcodesign"
  tar -xzf "$DL/$(basename "${RCODESIGN_URL//%2F/-}")" -C "$PREFIX/rcodesign" --strip-components=1
  record_built "$PREFIX/rcodesign" "$RCODESIGN_SHA"
}

cocoapods() {  # with Ubuntu's Ruby; the gems lie in the kit, so nothing of the user's own Ruby changes
  built_from "$PREFIX/cocoapods" "$PODS_KEY" && return
  forget_built "$PREFIX/cocoapods"; say "CocoaPods"
  local name sum files=()
  while read -r name sum; do case "$name" in \#*) ;; *) files+=("$(fetch "https://rubygems.org/downloads/$name.gem" "$sum")");; esac; done < "$HERE/gems.txt"
  rm -rf "$PREFIX/cocoapods"
  /usr/bin/gem install --local --ignore-dependencies --no-document --norc --install-dir "$PREFIX/cocoapods" --bindir "$PREFIX/cocoapods/bin" "${files[@]}" >"$LOG/cocoapods.log" 2>&1 \
    || { tail -20 "$LOG/cocoapods.log" >&2; exit 1; }
  record_built "$PREFIX/cocoapods" "$PODS_KEY"
}

# ---------------------------------------------------------------- compilers that this kit builds from source
rust() {  # rust DIR: the pinned Rust, for the two builds below; removed afterwards
  local part name sha file x
  for part in "rustc:$RUSTC_SHA" "cargo:$CARGO_SHA" "rust-std:$RUST_STD_SHA"; do
    name=${part%%:*} sha=${part#*:}
    file=$(fetch "https://static.rust-lang.org/dist/$name-$RUST_VER-aarch64-unknown-linux-gnu.tar.xz" "$sha")
    x=$(mktemp -d -p "$PREFIX"); tar -xJf "$file" -C "$x" --strip-components=1
    "$x/install.sh" --prefix="$1" --disable-ldconfig >/dev/null; rm -rf "$x"
  done
}
rust_build() {  # rust_build SCRIPT LOG
  local r=$PREFIX/.rust cc=$PREFIX/swift/usr/bin/clang
  [ -x "$r/bin/cargo" ] || rust "$r"
  JOBS=$JOBS CARGO=$r/bin/cargo CARGO_HOME=$PREFIX/.cargo-home PATH=$r/bin:$PATH CC=$cc CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=$cc BUILD_DIR=$PREFIX/src \
    "${NICE[@]}" "$1" "$3" >"$LOG/$2.log" 2>&1 || { tail -30 "$LOG/$2.log" >&2; exit 1; }
}
asset_compiler() {
  built_from "$PREFIX/bin/accord" "$ACCORD_KEY" && return
  forget_built "$PREFIX/bin/accord"; say "accord (asset catalogs): Rust $RUST_VER, several minutes"
  rust_build "$BUILDKIT/assets/build.sh" accord "$PREFIX/bin/accord"; record_built "$PREFIX/bin/accord" "$ACCORD_KEY"
}
interface_compiler() {
  built_from "$PREFIX/bin/fl-ibtool" "$IBTOOL_KEY" && return
  forget_built "$PREFIX/bin/fl-ibtool"; say "fl-ibtool (storyboards, xibs, Core Data models)"
  rust_build "$BUILDKIT/fl-ibtool/build.sh" fl-ibtool "$PREFIX/bin/fl-ibtool"; record_built "$PREFIX/bin/fl-ibtool" "$IBTOOL_KEY"
}
RELOCATABLE=(-Xswiftc -no-toolchain-stdlib-rpath --disable-local-rpath -Xlinker -rpath -Xlinker '$ORIGIN/../../swift/usr/lib/swift/linux')
macro_plugins() {
  built_from "$PREFIX/macros" "$MACROS_KEY" && return
  forget_built "$PREFIX/macros"; say "macro plugins (@State, @Model, #Predicate, #Preview and others)"
  local src=$PREFIX/src/macros m
  rm -rf "$src/Sources" "$PREFIX/macros"; mkdir -p "$src" "$PREFIX/macros/bin"
  cp -a "$BUILDKIT/macros/." "$src/"
  cp "$src/Sources/FoundationMacros/PredicateMacro.swift" "$src/Sources/TipKitMacros/"         # #Rule is made of a #Predicate
  (cd "$src" && PATH=$PREFIX/swift/usr/bin:$PATH "${NICE[@]}" swift build -c release -j "$JOBS" --force-resolved-versions "${RELOCATABLE[@]}") >"$LOG/macros.log" 2>&1 \
    || { tail -30 "$LOG/macros.log" >&2; exit 1; }
  for m in AppIntents Foundation FoundationModels Previews SwiftData SwiftUI TipKit; do install -m 755 "$src/.build/release/${m}Macros" "$PREFIX/macros/bin/"; done
  "$BUILDKIT/macros/tests/plugin-exit.sh" "$PREFIX/macros/bin" >"$LOG/macros-exit.log" 2>&1 || { cat "$LOG/macros-exit.log" >&2; exit 1; }
  rm -rf "$src"; record_built "$PREFIX/macros" "$MACROS_KEY"
}
engine() {
  if ! built_from "$PREFIX/libexec/swbuild" "$ENGINE_KEY"; then
    forget_built "$PREFIX/libexec/swbuild"; say "swift-build, the engine inside Xcode: from source with our patches, 10 to 20 minutes"
    local src=$PREFIX/src/swift-build out=$PREFIX/libexec/swbuild p product rel driver path=$PREFIX/swift/usr/bin:$PATH
    rm -rf "$src"; git -c advice.detachedHead=false clone -q --depth 1 --branch "$SWB_TAG" https://github.com/swiftlang/swift-build "$src"
    [ "$(git -C "$src" rev-parse HEAD)" = "$SWB_COMMIT" ] || { echo "setup.sh: swift-build's $SWB_TAG is another commit than the pinned one" >&2; exit 1; }
    for p in "$BUILDKIT"/swb/patches/swift-build/*.patch; do git -C "$src" apply "$p"; done
    cp "$HERE/swift-build.resolved" "$src/Package.resolved"
    (cd "$src" && PATH=$path "${NICE[@]}" swift package --force-resolved-versions resolve) >"$LOG/swift-build.log" 2>&1 || { tail -20 "$LOG/swift-build.log" >&2; exit 1; }
    driver=$src/.build/checkouts/swift-driver
    [ "$(git -C "$driver" rev-parse HEAD)" = "$SWB_DRIVER_COMMIT" ] || { echo "setup.sh: swift-driver is another commit than the pinned one" >&2; exit 1; }
    for p in "$BUILDKIT"/swb/patches/swift-driver/*.patch; do git -C "$driver" apply "$p"; done
    for product in swbuild SWBBuildServiceBundle; do
      (cd "$src" && PATH=$path "${NICE[@]}" swift build --force-resolved-versions -c release --product $product -j "$JOBS" "${RELOCATABLE[@]}") >>"$LOG/swift-build.log" 2>&1 \
        || { tail -30 "$LOG/swift-build.log" >&2; exit 1; }
    done
    rel=$(cd "$src" && PATH=$path swift build -c release --show-bin-path "${RELOCATABLE[@]}")
    rm -rf "$out"; mkdir -p "$out"
    for product in swbuild SWBBuildServiceBundle; do "$PREFIX/swift/usr/bin/llvm-objcopy" --strip-debug "$rel/$product" "$out/$product"; done
    for p in "$rel"/*.resources "$rel"/*.bundle; do [ ! -d "$p" ] || cp -a "$p" "$out/"; done
    record_built "$out" "$ENGINE_KEY"; rm -rf "$src"
  fi
  ln -sfn ../libexec/swbuild/swbuild "$PREFIX/bin/swbuild"
  "$PREFIX/bin/swbuild" --help >/dev/null 2>&1 || { echo "setup.sh: the engine does not start" >&2; exit 1; }
}

metal_compiler() {  # with Ubuntu's clang 19, whose plugins the phone's compiler is
  built_from "$PREFIX/metal" "$METAL_KEY" && return
  forget_built "$PREFIX/metal"; say "the compiler for Metal shaders"
  JOBS=$JOBS BUILD_DIR=$PREFIX/src/metal "${NICE[@]}" "$BUILDKIT/metal/build.sh" "$PREFIX/metal" >"$LOG/metal.log" 2>&1 || { tail -30 "$LOG/metal.log" >&2; exit 1; }
  rm -rf "$PREFIX/src/metal"; record_built "$PREFIX/metal" "$METAL_KEY"
}

# ---------------------------------------------------------------- made from the user's SDK, in the kit only
register_sdk() {  # register_sdk SDK VERSION PLATFORM RUNTIME NAME: one of the two, as swb/platforms.py has them. The kit finds it at sdk/NAME
  local sdk=$1 version=$2 platform=$3 runtime=$4 name=$5 key rt=$DL/$(basename "$COMPILER_RT_URL") build
  local d=$PREFIX/sdk/$platform$version
  build=$(python3 -I -c 'import plistlib, sys; print(plistlib.load(open(sys.argv[1] + "/System/Library/CoreServices/SystemVersion.plist", "rb"))["ProductBuildVersion"])' "$sdk")
  mkdir -p "$d"; ln -sfn "$sdk" "$d/SDK"; ln -sfn "$(basename "$d")" "$PREFIX/sdk/$name"
  if [ "$name" = default ] && [ -n "$TESTS_IN" ]; then ln -sfn "$TESTS_IN" "$d/tests"; fi
  say "$platform SDK $version ($build): the helper functions clang calls, from LLVM's compiler-rt"
  local profile=$d/libclang_rt.profile_$runtime.a resources
  key=rt-$COMPILER_RT_SHA-$build-$SWIFT_SHA-$(sum "$HERE/builtins-runtime.py" "$BUILDKIT/swb/platforms.py")
  if ! built_from "$d/libclang_rt.$runtime.a" "$key"; then
    forget_built "$d/libclang_rt.$runtime.a"
    python3 -I "$HERE/builtins-runtime.py" --kit "$PREFIX" --sdk "$sdk" --source "$rt" --archive "$d/libclang_rt.$runtime.a" --profile "$profile" >"$LOG/builtins-$runtime.log" 2>&1 \
      || { tail -20 "$LOG/builtins-$runtime.log" >&2; exit 1; }
    record_built "$d/libclang_rt.$runtime.a" "$key"
  fi
  # clang takes the one for profiling (-fprofile-instr-generate, code coverage) from its own folder.
  for resources in "$("$PREFIX/swift/usr/bin/clang" -print-resource-dir)" "$PREFIX/darwin-resource"; do
    mkdir -p "$resources/lib/darwin"; ln -sfn "$PREFIX/sdk/$name/$(basename "$profile")" "$resources/lib/darwin/"
  done
  local out=$PREFIX/darwin-resource/$platform/prebuilt-modules/$version
  key=modules-$build-$SWIFT_SHA-$(printf %s "$PREFIX" | sha256sum | cut -c1-12)-$(sum "$HERE/lib/prebuild-modules.py")
  if ! built_from "$out" "$key"; then
    forget_built "$out"; rm -rf "$out"; say "$platform SDK $version: its Swift modules, compiled once (minutes)"
    "${NICE[@]}" python3 -I "$HERE/lib/prebuild-modules.py" "$PREFIX" "$d/SDK" --jobs "$JOBS" >"$LOG/modules-$runtime.log" 2>&1 || { tail -30 "$LOG/modules-$runtime.log" >&2; exit 1; }
    record_built "$out" "$key"
  fi
  out=$PREFIX/darwin-resource/$platform/CxxStdlib.swiftmodule
  key=cxx-$SWIFT_COMMIT-$build-$SWIFT_SHA-$(printf %s "$CXX_FLAGS" | cat - "$HERE/lib/cxx-modules.py" | sha256sum | cut -c1-16)
  if ! built_from "$out" "$key"; then
    forget_built "$out"; rm -rf "$out"; say "Swift's modules for C++"
    local src=$PREFIX/src/swift
    rm -rf "$src"; git -c advice.detachedHead=false clone -q --depth 1 --filter=blob:none --no-checkout --branch "swift-$SWIFT_VER-RELEASE" https://github.com/swiftlang/swift "$src"
    [ "$(git -C "$src" rev-parse HEAD)" = "$SWIFT_COMMIT" ] || { echo "setup.sh: Swift's $SWIFT_VER is another commit than the pinned one" >&2; exit 1; }
    git -C "$src" sparse-checkout set --no-cone /stdlib/public/Cxx/ /utils/availability-macros.def; git -C "$src" checkout -q
    "${NICE[@]}" python3 -I "$HERE/lib/cxx-modules.py" "$PREFIX" "$d/SDK" "$src" "$CXX_FLAGS" >"$LOG/cxx-$runtime.log" 2>&1 || { tail -30 "$LOG/cxx-$runtime.log" >&2; exit 1; }
    rm -rf "$src"; record_built "$out" "$key"
  fi
  out=$PREFIX/on-phone
  key=on-phone-$(sum "$BUILDKIT"/swb/coreml/flcoreml.m "$BUILDKIT"/swb/scenekit/flscnbuild.m "$HERE/lib/on-phone.sh")-$build-$SWIFT_SHA
  if ! built_from "$out" "$key"; then
    forget_built "$out"; say "the programs that compile Core ML models and scenes on a phone"
    on_phone "$PREFIX" >"$LOG/on-phone.log" 2>&1 || { tail -30 "$LOG/on-phone.log" >&2; exit 1; }
    record_built "$out" "$key"
  fi
}

checks() {  # the app that `flb new` writes, and three projects of ours
  [ "$CHECKS" = 1 ] || return 0
  # From here on the kit is only read. The builds below wait for the installer's lock, so it is shared with them now.
  unset BKIT_INSTALL_LOCKED; /usr/bin/python3 -I -B "$HERE/lib/kit_install_lock.py" shared 8
  local work app; work=$(mktemp -d)
  (cd "$work"; "$PREFIX/bin/flb" new Hello >/dev/null); cp -a "$BUILDKIT/examples/counter" "$work/Counter"; cp -a "$BUILDKIT/examples/pages" "$work/Pages"; cp -a "$BUILDKIT/examples/pods" "$work/Shelf"
  for app in Hello Counter Pages Shelf; do
    say "sample app: $app"
    FLB_CACHE=$work/cache "${NICE[@]}" "$PREFIX/bin/flb" build "$work/$app" --jobs "$JOBS" >"$LOG/sample-$app.log" 2>&1 || { tail -40 "$LOG/sample-$app.log" >&2; rm -rf "$work"; exit 1; }
  done
  if [ -n "$IPHONE_IN" ]; then
    say "sample app for a real iPhone: Counter"
    FLB_CACHE=$work/cache "${NICE[@]}" "$PREFIX/bin/flb" ipa "$work/Counter" --jobs "$JOBS" >"$LOG/sample-ipa.log" 2>&1 || { tail -40 "$LOG/sample-ipa.log" >&2; rm -rf "$work"; exit 1; }
  fi
  rm -rf "$work"
}

mark_release() {  # the kit of Frostline that these files belong to, for swb/older.py; none when they lie alone
  sed -n 's/^ "release": "\([0-9.]*\)",$/\1/p' "$BUILDKIT/../canon/darling/core-changes.json" 2>/dev/null > "$PREFIX/RELEASE" || rm -f "$PREFIX/RELEASE"
}

packages
downloads
swift_toolchain
swift_header
llvm_tools
rcodesign
cocoapods
layout "$PREFIX" "$BUILDKIT"
asset_compiler
interface_compiler
rm -rf "$PREFIX/.rust" "$PREFIX/.cargo-home"
macro_plugins
metal_compiler
engine
register_sdk "$SDK_IN" "$SDK_VERSION" iphonesimulator iossim default
[ -z "$IPHONE_IN" ] || register_sdk "$IPHONE_IN" "$IPHONE_VERSION" iphoneos ios iphone
printf 'buildkit %s swift-%s lld-%s engine-%s accord-%s fl-ibtool-%s macros-%s metal-%s scripts-%s sdk-%s\n' "$KIT_VERSION" "$SWIFT_VER" "$LLVM_VER" \
  "$(printf %s "$ENGINE_KEY" | sha256sum | cut -c1-12)" "$(printf %s "$ACCORD_KEY" | sha256sum | cut -c1-12)" "$(printf %s "$IBTOOL_KEY" | sha256sum | cut -c1-12)" \
  "$(printf %s "$MACROS_KEY" | sha256sum | cut -c1-12)" "$(printf %s "$METAL_KEY" | sha256sum | cut -c1-12)" "$( (cd "$PREFIX" && find swb lib bin/flb bin/bkit -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) | sha256sum | cut -c1-12)" \
  "$SDK_VERSION" > "$PREFIX/VERSION"
checks
mark_release
cp "$PREFIX/VERSION" "$PREFIX/READY"
say "ready: $(cat "$PREFIX/READY")"
say "add it to your PATH: export PATH=$PREFIX/bin:\$PATH    then: flb new Hello && flb run Hello"
