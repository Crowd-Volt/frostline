# lavapipe

The kit's Vulkan driver (`derive/additions*/files/resources/usr/lib/frostline-vulkan/libvulkan_lvp.so`), which the Indium Metal
layer draws through. `canon/stack/kit/build_ours.py` builds it from pinned inputs only (`canon/stack/kit/lavapipe.lock.json`, apart from
`ours.lock.json` so a lavapipe pin never moves the dylibs' source record):

- Mesa 25.2.8: Ubuntu 24.04's source package (`mesa_25.2.8.orig.tar.xz` and `debian.tar.xz` of 25.2.8-0ubuntu0.24.04.4), its
  `debian/patches/series` applied, then `patches/` here in name order.
- A sysroot of Ubuntu 24.04 arm64 packages (glibc, libstdc++ 13, Linux headers, LLVM 19, libdrm, zlib) and the build tools
  bison, flex, m4 and glslang, each a `.deb` pinned by sha256 and size; Meson, Mako, MarkupSafe, PyYAML and packaging as
  pinned wheels. CPython 3.12, ninja, pkgconf and git come from the host (Ubuntu 24.04) and their versions are recorded:
  none of them reaches the driver's bytes.
- The Swift toolchain's clang and lld (`toolchain`, already pinned for the dylibs), with `--sysroot`.

It links the host's LLVM 19 (`libLLVM.so.19.1`, package `libllvm19`), the same one the layer's shader compiler uses, so a
Metal app maps one LLVM. It needs no X11 or Wayland library: `-Dplatforms=` and the one patch here, which keeps the surface
extensions Indium presents through. Ubuntu 24.04 and 26.04 and Debian 13 all ship `libllvm19`.

The build is reproducible: `build_ours.py lavapipe` built the pinned bytes (8117ff53) in 57 s from two work folders on a lab,
and the same recipe built them on a fresh Ubuntu 24.04 VM (MEASURED 2026-12-18, mesa 25.2.8, kit 4.38.47). On that kit a
Metal app maps only `libLLVM.so.19.1` on Ubuntu 24.04 and 26.04, and Indium's capability receipt is Ubuntu's lavapipe's but
for the LLVM version in the device name.
