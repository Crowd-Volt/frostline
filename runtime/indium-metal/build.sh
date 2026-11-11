#!/bin/bash
# Build libFrostlineIndiumMetal.dylib (lab 3 v41) = Indium + Iridium (0240-0243, DARLING mode) + the FLIndiumMetal ObjC layer,
# one Mach-O for the iOS simulator. Vulkan (lavapipe) and the host libLLVM load through Darling's _elfcalls.
set -e
# Inputs (lab 3 defaults): INDIUM = darlinghq/indium at 15e3a7b with indium-patches/0001…0009 applied (git am);
# VKINC = a copy of the Vulkan headers; ELFINC = the dir holding Darling's elfcalls.h; LLVMINC = host LLVM 19 C headers (llvm-c + llvm/Config).
HERE=$(cd "$(dirname "$0")" && pwd); V=/run/ios-linux-lab-1000/lab3-c46/v41; V40=/run/ios-linux-lab-1000/lab3-c46/v40
I=${INDIUM:-$V/ext/indium}; O=${OUT:-$V/build-macho}; mkdir -p $O/obj
T=/home/user/work/ios-linux-lab/native-build; SDK=$T/.local/apple/sdk/iPhoneSimulator.sdk; CL=$T/tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang
INC="-I$I/include -I$I/private-include -I${VKINC:-$V40/src/vkinc} -I${ELFINC:-$V40/build-macho/inc} -isystem ${LLVMINC:-$V40/build-macho/llvminc}"
FL="-target arm64-apple-ios15.1-simulator -isysroot $SDK -O2 -DDARLING=1 -D_elfcalls=fl_elfcalls -DHOST_LLVM_LIBNAME=\"libLLVM.so.19.1\" $INC -Wno-deprecated-declarations"
$CL $FL -c $HERE/fl_elfcalls.c -o $O/obj/fl_elfcalls.o
for s in $I/src/indium/*.cpp $I/src/iridium/*.cpp; do o=$O/obj/$(basename $(dirname $s))-$(basename $s .cpp).o; [ $o -nt $s ] && [ "$FORCE" != 1 ] || $CL++ $FL -std=c++17 -stdlib=libc++ -c $s -o $o & done; wait
$CL++ $FL -std=c++17 -stdlib=libc++ -fobjc-arc -fblocks -Wno-protocol -Wno-objc-protocol-property-synthesis -Wno-incomplete-implementation -Wno-nullability-completeness -c $HERE/FLIndiumMetal.mm -o $O/obj/FLIndiumMetal.o
$T/tools/cctools/bin/arm64-apple-darwin-ld -arch arm64 -platform_version ios-simulator 15.1 26.5 -syslibroot $SDK -dylib \
  -install_name ${INSTALL_NAME:-/usr/lib/libFrostlineIndiumMetal.dylib} -o $O/libFrostlineIndiumMetal.dylib $O/obj/*.o \
  -framework Foundation -framework UIKit -framework Metal -framework QuartzCore -framework CoreGraphics -framework IOSurface -lobjc -lc++ -lSystem
ls -la $O/libFrostlineIndiumMetal.dylib; sha256sum $O/libFrostlineIndiumMetal.dylib
