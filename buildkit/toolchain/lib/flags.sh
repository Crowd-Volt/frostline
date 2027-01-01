# Read by bkit. What the open compilers and the open linker need to build for the iOS simulator on Linux stands here and in swb/build.py.
#   BKIT_SDK           another iPhoneSimulator.sdk than the kit's, or an iPhoneOS.sdk: then everything is made for a real iPhone
#   BKIT_TARGET        the target triple (default arm64-apple-ios<version of the SDK>-simulator, for an iPhone without -simulator)
#   BKIT_MODULE_CACHE  the module cache (default: below ~/.cache/buildkit, by kit and SDK)
# KIT is set by bkit.
SWIFT_BIN=$KIT/swift/usr/bin
DARWIN_RES=$KIT/darwin-resource           # Swift's resources without the module maps for Linux
SDK=$(realpath "${BKIT_SDK:-$KIT/sdk/default/SDK}" 2>/dev/null || true)
[ -n "$SDK" ] && [ -f "$SDK/SDKSettings.json" ] || { echo "bkit: the kit has no SDK (run setup.sh)" >&2; exit 1; }
case $(sed -n 's/.*"CanonicalName" *: *"\([a-z]*\).*/\1/p' "$SDK/SDKSettings.json" | head -1) in       # as swb/platforms.py has them
  iphonesimulator) PLATFORM=iphonesimulator END=-simulator RUNTIME=libclang_rt.iossim.a FIXUPS=(-Xlinker -fixup_chains);;
  iphoneos) PLATFORM=iphoneos END= RUNTIME=libclang_rt.ios.a FIXUPS=();;                              # the linker chooses by the oldest iOS: 13.4 is the first that reads chains
  *) echo "bkit: $SDK is no SDK for iOS" >&2; exit 1;;
esac
SDK_VERSION=$(sed -n 's/.*"Version" *: *"\([0-9.]*\)".*/\1/p' "$SDK/SDKSettings.json" | head -1)
IOSSIM_RT=$KIT/sdk/$PLATFORM$SDK_VERSION/$RUNTIME      # toolchain/builtins-runtime.py
TARGET=${BKIT_TARGET:-arm64-apple-ios$SDK_VERSION$END}
CACHE=$(python3 -I "$KIT/swb/cache_identity.py" "$KIT" "$SDK")
MODULE_CACHE=${BKIT_MODULE_CACHE:-$CACHE/ModuleCache}
export PATH=$KIT/darwin-tools:$SWIFT_BIN:$PATH       # libtool, lipo, install_name_tool and dsymutil, which SwiftPM calls by name

# What Apple's clang does by itself; swb/bin/fl-clang says what each is and has them for C and C++.
LIKE_APPLE=(-fclang-abi-compat=4.0 -fno-strict-return -fno-assume-unique-vtables -fno-sized-deallocation -fcommon)
# -Isystem: one of Swift 6.4's own headers has pointers without nullability, which would fail every module built with -warnings-as-errors.
# -fno-define-target-os-macros: see swb/build.py. Every compile that shares the module cache needs it: the cache does not tell the two apart, and the first decides.
SWIFT_COMPILE_FLAGS=(-target "$TARGET" -sdk "$SDK" -resource-dir "$DARWIN_RES" -Isystem "$DARWIN_RES/shims"
  -module-cache-path "$MODULE_CACHE" -Xfrontend -enable-cross-import-overlays -Xcc -fno-define-target-os-macros -runtime-compatibility-version none)
for one in "${LIKE_APPLE[@]}"; do SWIFT_COMPILE_FLAGS+=(-Xcc "$one"); done
# SwiftUI links UIUtilities by itself, which lies in the SDK's SubFrameworks folder.
LINK_ARGS=("${FIXUPS[@]}" -Xlinker -F"$SDK/System/Library/SubFrameworks" -Xlinker "$IOSSIM_RT")
SWIFT_LINK_FLAGS=(-use-ld=lld -Xclang-linker --ld-path="$KIT/swb/bin/ld64" "${LINK_ARGS[@]}")
CLANG_COMPILE_FLAGS=(-target "$TARGET" -isysroot "$SDK" -fmodules-cache-path="$MODULE_CACHE")
CLANG_LINK_FLAGS=(-fuse-ld=lld --ld-path="$KIT/swb/bin/ld64" "${LINK_ARGS[@]}")
for exe in "$KIT"/macros/bin/*Macros; do
  [ ! -x "$exe" ] || SWIFT_COMPILE_FLAGS+=(-load-plugin-executable "$exe#$(basename "$exe")")
done
