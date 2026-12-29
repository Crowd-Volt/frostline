#!/usr/bin/env bash
# Build the Metal shader compiler of this kit. It is the one that a phone uses for shaders in text, runtime/indium-metal/msl of this repository, with
# compiler.patch (source files that are linked later, more names of the language). Beside it comes `translate`: the phone's own translator, alone, which
# says before an app is on a phone which functions of a library it would leave out.
# usage: build.sh OUT [--no-translator]    writes the folder OUT: compiler/ and translate
# env:   BUILD_DIR  where to clone and compile (default: a temporary folder); JOBS (default 4); INDIUM  a clone to take the source from
# needs: clang-19, llvm-19, llvm-19-dev (Ubuntu's)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); runtime=$(cd "$here/../../runtime/indium-metal" && pwd)
. "$here/UPSTREAM"
out=$(realpath -m "${1:?usage: build.sh OUT}")
base=${BUILD_DIR:-$(mktemp -d)}; src=$base/indium; new=$base/metal
rm -rf "$src" "$new"; mkdir -p "$base" "$new/compiler"
read -ra llvm <<<"$(llvm-config-19 --cxxflags)"

for file in flmslc.py gen_prelude.py make-metallib.py dialect-keywords.json bitfield_functions.h math_decomposition.h flmsl-plugin.cpp merge-diagnostics.cpp stub-include; do
  cp -a "$runtime/msl/$file" "$new/compiler/"
done
cp "$here/more_functions.h" "$here/truth.cpp" "$new/compiler/"
patch -d "$new/compiler" -p1 -s --no-backup-if-mismatch -F0 <"$here/compiler.patch" \
  || { echo "build.sh: runtime/indium-metal/msl changed: make compiler.patch again for it" >&2; exit 1; }
# Apple's headers can be read one by one; here all of them are the one that the compiler brings
for name in array atomic command_buffer common compute geometric graphics imageblocks integer interpolate limits logging math matrix mesh pack quadgroup raytracing relational simdgroup simdgroup_matrix tensor tessellation texture type_traits uniform \
  visible_function_table; do
  printf '#pragma once\n#include <metal_stdlib>\n' >"$new/compiler/stub-include/metal_$name"
done
(cd "$new/compiler" && python3 -B gen_prelude.py >metal_prelude.h.new && mv metal_prelude.h.new metal_prelude.h)
for plugin in flmsl-plugin truth; do clang++-19 -shared -fPIC -O2 "${llvm[@]}" "$new/compiler/$plugin.cpp" -o "$new/compiler/$plugin.so"; done
read -ra support <<<"$(llvm-config-19 --ldflags --libs support --system-libs | tr '\n' ' ')"
clang++-19 "${llvm[@]}" -fexceptions "$new/compiler/merge-diagnostics.cpp" "${support[@]}" -o "$new/compiler/merge-diagnostics"

if [ "${2:-}" != --no-translator ]; then
git clone -q --no-checkout "${INDIUM:-$INDIUM_URL}" "$src"
git -C "$src" -c advice.detachedHead=false checkout -q "$INDIUM_COMMIT"
for patch in "$runtime"/indium-patches/*.patch; do git -C "$src" apply --whitespace=nowarn "$patch"; done
flags=(-O2 -fPIC -w -I"$src/include" -I"$src/private-include" -isystem "$(llvm-config-19 --includedir)" '-DHOST_LLVM_LIBNAME="libLLVM.so.19.1"')
printf '%s\0' "$src"/src/iridium/*.cpp | (cd "$base" && xargs -0 -P "${JOBS:-4}" -n 1 clang++-19 -std=c++17 "${flags[@]}" -c)
clang++-19 -std=c++20 "${flags[@]}" "$runtime/msl/tests/irtime.cpp" "$base"/*.o -ldl -lpthread -o "$new/translate"
fi

rm -rf "$out"; mkdir -p "$(dirname "$out")"; mv "$new" "$out"
rm -rf "$src"; rm -f "$base"/*.o; [ -n "${BUILD_DIR:-}" ] || rmdir "$base"
echo "metal: indium ${INDIUM_COMMIT:0:8} with $(ls "$runtime"/indium-patches/*.patch | wc -l) patches, compiler $(sha256sum "$out/compiler/flmslc.py" | cut -c1-16)"
