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
| 0004 | Colours are packed to 8 bits with NEON, not number by number through the stack |
| 0005 | The resolve at the end of a pass with multisampling copies the blocks whose samples are equal |
| 0006 | A depth or stencil test that always passes and writes nothing reads nothing |
| 0007 | A float becomes the nearest half with one instruction, not with 40 |
| 0008 | Which pixels of a block a triangle covers, with NEON |
| 0009 | A float becomes the half towards zero with NEON |
| 0010 | exp2 of halves in vectors, not with a call for each lane |
| 0011 | A colour is converted once for all samples of its pixel |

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

`tests/colour-values` holds 0004 to 0011. They are for speed and change no number, but for a NaN that is written as a byte (0004 says which). It draws
the numbers beside every rounding point into each format that the driver packs with code of its own, blends into 4 samples and into one, resolves equal
and unequal samples, covers a picture with triangles that share their edges, and works each result out itself.
`WORK/lavapipe/test-colour/colour_values_test PATH/libvulkan_lvp.so` prints a line for each of the 29 cases.

What 0004 to 0011 bring, MEASURED 2026-12-26 on a server with 8 Neoverse N2 cores, of which a phone's app gets 6: our own test apps on an iPhone
with iOS 26.5, the middle of three starts for each driver in turn, without the patches and with them. The map draws by itself and does not say when:
its pictures are the ticks of the app's own clock on the screen.

| Drawn | Pictures a second at 1x | Processor time a picture at 1x | Pictures a second at 3x | Processor time a picture at 3x |
|---|---|---|---|---|
| A Flutter list that scrolls | 48.5, 59.2 | 64 ms, 36 ms | 12.2, 21.4 | 424 ms, 205 ms |
| A Flutter game with 120 sprites | 51.8, 60.1 | 66 ms, 37 ms | 12.8, 25.1 | 419 ms, 185 ms |
| A Skia canvas with cards and blurs | 60.0, 60.0 | 31 ms, 19 ms | 24.0, 34.5 | 215 ms, 118 ms |
| A map that turns | 4.2, 5.3 | 960 ms, 704 ms | 1.3, 1.8 | 4146 ms, 2894 ms |
| A SceneKit scene with shadows | 28.9, 30.8 | 165 ms, 153 ms | 8.0, 8.7 | 702 ms, 642 ms |

## The build is reproducible

`build_ours.py lavapipe` built the pinned bytes (17244c85) from two work folders on a lab, in about a minute (MEASURED
2026-12-26, mesa 25.2.8). Before patch 0004 the bytes were 7f1213a5, before 0003 9105aeb7, before 0002 8117ff53: the same recipe built those from
two work folders and on a fresh Ubuntu 24.04 VM (MEASURED 2026-12-18, kit 4.38.47). On that kit a
Metal app maps only `libLLVM.so.19.1` on Ubuntu 24.04 and 26.04, and Indium's capability receipt is Ubuntu's lavapipe's but
for the LLVM version in the device name.
