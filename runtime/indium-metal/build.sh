#!/bin/bash
# Build libFrostlineIndiumMetal.dylib = Indium + Iridium (DARLING mode) + the FLIndiumMetal ObjC layer, one Mach-O for the iOS
# simulator. Vulkan (lavapipe) and the host libLLVM load through Darling's _elfcalls.
set -e
# Every input is named; none has a default. canon/stack/kit/build_ours.py fetches and checks them (ours.lock.json) and sets these:
#   INDIUM   darlinghq/indium at the commit ours.lock.json pins, with indium-patches/ applied in order
#   VKINC    the Vulkan headers folder (vulkan/, vk_video/)      ELFINC   the folder holding Darling's elfcalls.h
#   LLVMINC  the LLVM 19 headers folder (llvm-c/, llvm/Config/)  SDK      your iPhoneSimulator SDK (Apple's; never in the tree)
#   CLANG    Swift 6.3.3's clang                                 LD       cctools-port's ld64
#   OUT      the build folder                                    OURS_LOCK  canon/stack/kit/ours.lock.json (the stamp covers it)
# LAYER_STAMP: 0 builds without the source stamp (the kit's dylib carries none); unset or 1 stamps when INDIUM is a git checkout
# that is exactly the base commit plus indium-patches/; "checked" stamps without that test (build_ours.py --layer-stamp, which
# has already checked the patched tree it stages). A stamped layer is for `labctl overlay --indium-layer`, never a kit.
#
# lab 3 v80 L3-0397: incremental builds are exact. Each object is rebuilt when (a) FORCE=1, (b) it or its dependency file is
# missing, (c) the compile command changed (a stamp per object), or (d) its source or ANY file its dependency file names
# (-MMD -MP: every non-system header it included) is newer than it. Before, only the .cpp's own mtime counted, so a change to an
# Iridium header (spirv.hpp, air.hpp, dynamic-llvm.hpp) relinked objects compiled against the old header: a kit could mix stale
# objects. A failed compile now fails the build (background jobs are waited on one by one) and removes its object, and the link
# takes exactly the objects of the current sources, never a leftover obj/*.o. DRYRUN=1 prints the rebuild set and builds nothing.
HERE=$(cd "$(dirname "$0")" && pwd)
for v in INDIUM OUT VKINC ELFINC LLVMINC SDK CLANG LD OURS_LOCK; do
  [ -n "${!v}" ] || { echo "build.sh: set $v (see the header; build_ours.py sets them all)" >&2; exit 2; }
done
I=$INDIUM; O=$OUT; CL=$CLANG; mkdir -p "$O/obj"
ASTC=$HERE/third_party/astcenc   # lab 3 v145: ARM astc-encoder (Apache-2.0), Indium 0066 decodes ASTC with it
INC="-I$ASTC -I$I/include -I$I/private-include -I$VKINC -I$ELFINC -isystem $LLVMINC"
FL="-target arm64-apple-ios15.1-simulator -isysroot $SDK -O2 -DDARLING=1 -D_elfcalls=fl_elfcalls -DHOST_LLVM_LIBNAME=\"libLLVM.so.19.1\" $INC -Wno-deprecated-declarations"
CXX="-std=c++17 -stdlib=libc++"
OBJC="-fobjc-arc -fblocks -Wno-protocol -Wno-objc-protocol-property-synthesis -Wno-incomplete-implementation -Wno-nullability-completeness"

# stale O S CMD: true when object O must be rebuilt from source S with compile command CMD
stale() {
  local o=$1 s=$2 cmd=$3 d=${1%.o}.d st=${1%.o}.cmd f
  [ "$FORCE" = 1 ] && return 0
  [ -f "$o" ] && [ -f "$d" ] && [ -f "$st" ] || return 0
  [ "$(cat "$st")" = "$cmd" ] || return 0
  [ "$s" -nt "$o" ] && return 0
  # the first rule of the dependency file (-MP adds phony header rules after it): "obj.o: src hdr1 hdr2 \"
  for f in $(awk '{ more = sub(/\\$/, ""); print; if (!more) exit }' "$d" | sed 's/^[^:]*://'); do
    [ -e "$f" ] || return 0     # a header that is gone (renamed or deleted)
    [ "$f" -nt "$o" ] && return 0
  done
  return 1
}

# compile O S ARGS...: compile S to O (with its dependency file and command stamp) when stale; prints the rebuild set
pids=(); names=(); objs=()
compile() {
  local o=$1 s=$2; shift 2
  local cmd="$*"; objs+=("$o")
  stale "$o" "$s" "$cmd" || return 0
  echo "rebuild: $(basename "$o") ($(basename "$s"))"
  [ "$DRYRUN" = 1 ] && return 0
  rm -f "$o" "${o%.o}.d" "${o%.o}.cmd"
  ( "$@" -MMD -MP -MF "${o%.o}.d" -c "$s" -o "$o" && printf '%s' "$cmd" > "${o%.o}.cmd" || { rm -f "$o" "${o%.o}.d"; exit 1; } ) &
  pids+=($!); names+=("$(basename "$s")")
}

# The layer carries the digest of its sources, so `labctl overlay --indium-layer` takes it only for a branch with the same
# ones (canon/valtools/labctl/layer.go computes the same). No stamp when INDIUM is not exactly the base commit plus the patches.
# ours.lock.json (the header, toolchain and Indium pins) is listed first, as labctl sorts it before runtime/.
layer_digest() {
  { printf '%s  canon/stack/kit/ours.lock.json\n' "$(sha256sum < "$OURS_LOCK" | cut -c1-64)"
    (cd "$HERE" && { find FLIndiumMetal.mm build.sh fl_elfcalls.c indium-patches third_party -type f ! -name '*.md'
      find . -maxdepth 1 -name '*.h' | sed 's|^\./||'; } | LC_ALL=C sort | xargs sha256sum); } | sha256sum | cut -c1-64
}
patched() {
  local t p; t=$(mktemp -u)
  GIT_INDEX_FILE=$t git -C "$I" read-tree 15e3a7ba071f2ffc4df542a6e7c76783fd350441 2>/dev/null || return 1
  for p in "$HERE"/indium-patches/*.patch; do GIT_INDEX_FILE=$t git -C "$I" apply --cached "$p" 2>/dev/null || { rm -f "$t"; return 1; }; done
  p=$(GIT_INDEX_FILE=$t git -C "$I" diff --name-only; GIT_INDEX_FILE=$t git -C "$I" ls-files --others -- src include private-include)
  rm -f "$t"; [ -z "$p" ]
}
if [ "${LAYER_STAMP:-1}" = 0 ]; then
  rm -f $O/obj/stamp.c   # an earlier stamped build's stamp must not be linked
elif [ "$LAYER_STAMP" = checked ] || patched; then
  printf '__attribute__((used)) const char fl_layer_sources[] = "fl-layer-sources:%s";\n' "$(layer_digest)" > $O/obj/stamp.c.new
  cmp -s $O/obj/stamp.c.new $O/obj/stamp.c || mv $O/obj/stamp.c.new $O/obj/stamp.c
  rm -f $O/obj/stamp.c.new; compile $O/obj/fl_layer_stamp.o $O/obj/stamp.c $CL $FL
else
  echo "build.sh: no source stamp: $I is not ours.lock.json's Indium commit plus indium-patches/ (labctl will not overlay this layer)" >&2
fi
compile $O/obj/fl_elfcalls.o $HERE/fl_elfcalls.c $CL $FL
for s in $I/src/indium/*.cpp $I/src/iridium/*.cpp; do
  compile $O/obj/$(basename $(dirname $s))-$(basename $s .cpp).o $s $CL++ $FL $CXX
done
for s in $ASTC/astcenc_*.cpp; do   # its library files; C++20 (std::bit_cast)
  compile $O/obj/astcenc-$(basename $s .cpp).o $s $CL++ $FL -std=c++20 -stdlib=libc++
done
compile $O/obj/FLIndiumMetal.o $HERE/FLIndiumMetal.mm $CL++ $FL $CXX $OBJC
fail=0
for i in "${!pids[@]}"; do wait "${pids[$i]}" || { echo "build.sh: compile failed: ${names[$i]}" >&2; fail=1; }; done
[ $fail = 0 ] || exit 1
[ "$DRYRUN" = 1 ] && { echo "dryrun: ${#objs[@]} objects"; exit 0; }
# link order = the obj/*.o glob order the build always used (reproducible bytes), restricted to the current sources' objects
declare -A want; for o in "${objs[@]}"; do want[$o]=1; done
link=(); for o in $O/obj/*.o; do [ -n "${want[$o]}" ] && link+=("$o"); done
[ ${#link[@]} = ${#objs[@]} ] || { echo "build.sh: missing objects" >&2; exit 1; }
SDKV=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["Version"])' "$SDK/SDKSettings.json")   # the header names the SDK that was used
"$LD" -arch arm64 -platform_version ios-simulator 15.1 "$SDKV" -syslibroot $SDK -dylib \
  -install_name ${INSTALL_NAME:-/usr/lib/libFrostlineIndiumMetal.dylib} -o $O/libFrostlineIndiumMetal.dylib "${link[@]}" \
  -framework Foundation -framework UIKit -framework Metal -framework QuartzCore -framework CoreGraphics -framework IOSurface -lobjc -lc++ -lSystem
ls -la $O/libFrostlineIndiumMetal.dylib; sha256sum $O/libFrostlineIndiumMetal.dylib
