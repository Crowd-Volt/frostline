# lavapipe

The kit's Vulkan driver (`derive/additions*/files/resources/usr/lib/frostline-vulkan/libvulkan_lvp.so`), which the Indium Metal
layer draws through. `canon/stack/kit/build_ours.py` builds it from pinned inputs only (`canon/stack/kit/lavapipe.lock.json`, apart from
`ours.lock.json` so a lavapipe pin never moves the dylibs' source record):

- Mesa 25.2.8: Ubuntu 24.04's source package (`mesa_25.2.8.orig.tar.xz` and `debian.tar.xz` of 25.2.8-0ubuntu0.24.04.4), its
  `debian/patches/series` applied, then `patches/` here in name order.
- A sysroot of Ubuntu 24.04 arm64 packages (glibc, libstdc++ 13, Linux headers, LLVM 19, libdrm, zlib) and the build tools
  bison, flex, m4 and glslang, each a `.deb` pinned by sha256 and size; Meson, Mako, MarkupSafe, PyYAML and packaging as
  pinned wheels. CPython 3.12, ninja, pkgconf and git come from the host (Ubuntu 24.04) and their versions are recorded:
  none of them reaches the driver's bytes. To run the driver once, the build also needs the host's `libllvm19` and `libdrm2`.
- The Swift toolchain's clang and lld (`toolchain`, already pinned for the dylibs), with `--sysroot`.

It links the host's LLVM 19 (`libLLVM.so.19.1`, package `libllvm19`), the same one the layer's shader compiler uses, so a
Metal app maps one LLVM. It needs no X11 or Wayland library: `-Dplatforms=` and patch 0001. Ubuntu 24.04 and 26.04 and
Debian 13 all ship `libllvm19`.

## Our patches

| Patch | What it is for |
|---|---|
| 0001 | Keeps the surface extensions Indium presents through in a build with no window platform |
| 0002 | No load through an address that nobody has. Without it a shared null pointer behind a test, a walk to the end of a list, or a pointer that a loop steps can end the process that draws |
| 0003 | Shaders store into RGBA and BGRA images with the sRGB curve. Without it a Metal kernel that writes 0.5 into such a texture leaves nothing there |

`tests/loop-pointer-helper` draws the smallest shaders that show 0002, and three that a wider patch would end. `build_ours.py`
compiles it and runs it on every driver it builds; a driver that dies in it or draws it wrong is refused. No pull request's
check builds the driver, so none runs it. To run a case on another driver, with the program that a build leaves in its work
folder:

    WORK/lavapipe/test/loop_pointer_helper_test PATH/libvulkan_lvp.so steps

It prints the four pixels, a covered one and its helper's in each row. The cases and what the covered pixel has to be are
`DRIVER_CASES` in `build_ours.py`: steps, far, before, low, discarded, endless, alone, gone, again, list, optional, vertex, slot,
edge, shared. The program's head says what each is.

`tests/srgb-storage` holds 0003 the same way: a kernel and a draw write every value of a colour into both formats, into the image
itself and through an sRGB view of a plain one, and each byte is compared with the curve. `WORK/lavapipe/test-srgb/srgb_storage_test
PATH/libvulkan_lvp.so` prints a line for each of the 8 cases.

## The build is reproducible

`build_ours.py lavapipe` built the pinned bytes (7f1213a5) from two work folders on a lab, in about a minute (MEASURED
2026-12-23, mesa 25.2.8). Before patch 0003 the bytes were 9105aeb7, before 0002 8117ff53: the same recipe built those from two work folders and on
a fresh Ubuntu 24.04 VM (MEASURED 2026-12-18, kit 4.38.47). On that kit a
Metal app maps only `libLLVM.so.19.1` on Ubuntu 24.04 and 26.04, and Indium's capability receipt is Ubuntu's lavapipe's but
for the LLVM version in the device name.
