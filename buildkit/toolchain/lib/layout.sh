# layout KIT BUILDKIT: put our scripts into the kit, and make the folders in which the compilers look for a Mac's. Sourced by setup.sh, after versions.env.
layout() {
  local kit=$1 from=$2 d t real llvm=../../llvm18/bin
  mkdir -p "$kit/bin" "$kit/darwin-resource/iphonesimulator" "$kit/darwin-tools" "$kit/c-family/bin"

  # our scripts
  for d in swb lib; do rm -rf "${kit:?}/$d"; mkdir -p "$kit/$d"; done
  cp -a "$from/swb/." "$kit/swb/"; rm -rf "$kit/swb/patches"
  cp -a "$from/toolchain/lib/." "$kit/lib/"
  cp "$from/README.md" "$from/NOTICE" "$kit/"; rm -rf "${kit:?}/docs"; cp -r "$from/docs" "$kit/docs"
  while read -r t real; do case "$t" in swb/*) ln -sfn "$real" "$kit/$t";; esac; done < "$from/swb/names.txt"
  find "$kit/swb" "$kit/lib" -name __pycache__ -prune -exec rm -rf {} +
  install -m 755 "$from/toolchain/bkit" "$kit/bin/bkit"
  install -m 755 "$from/toolchain/pod" "$kit/bin/pod"
  install -m 755 "$from/flb" "$kit/bin/flb"

  # Swift's resources without the module maps for Linux, which would hide the SDK's own
  for t in shims clang apinotes host migrator swiftToCxx; do ln -sfn "../swift/usr/lib/swift/$t" "$kit/darwin-resource/$t"; done

  # clang as Xcode's project settings expect it, where the engine looks for the rest of a toolchain beside it
  for t in clang clang++; do ln -sfn "../../swb/bin/fl-$t" "$kit/c-family/bin/$t"; done
  ln -sfn ../swift/usr/lib "$kit/c-family/lib"; ln -sfn ../swift/usr/share "$kit/c-family/share"

  # Mach-O tools under the names a Mac gives them: in the folder of our fronts, and the four that SwiftPM asks for in a folder of their own
  ln -sfn "$llvm/llvm-otool" "$kit/swb/bin/otool"
  ln -sfn "$llvm/dsymutil" "$kit/swb/bin/dsymutil"
  printf '%s\n' "${SDKS_SUPPORTED[@]}" > "$kit/sdks.txt"          # the Xcode that each SDK comes in, for the apps' Info.plist
  for t in libtool lipo install_name_tool dsymutil; do ln -sfn "../swb/bin/$t" "$kit/darwin-tools/$t"; done
}
