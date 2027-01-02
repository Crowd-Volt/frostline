# Upstream: Indium (Metal-on-Vulkan runtime + Iridium AIR → SPIR-V translator)

- **Repository:** https://github.com/darlinghq/indium
- **Base commit:** `15e3a7b` ("Merge pull request #8 from darlinghq/lol/dmabuf-import")
- **Licence:** 0BSD (https://github.com/darlinghq/indium/blob/15e3a7b/LICENSE). Not vendored here: build from a checkout of
  that commit with `indium-patches/` applied by `git am`.
- **Series:** [indium-patches/README.md](indium-patches/README.md) has every patch. The first nine, in upstream form, each with
  its own message and tests under `test/`:

  | # | patch | what |
  |---|---|---|
  | 0001 | `0001-feat-iridium-load-a-library-without-its-untranslatab.patch` | a library loads without the functions Iridium cannot translate |
  | 0002 | `0002-fix-iridium-widen-half-stage-inputs-and-outputs-to-f.patch` | half stage I/O widened to float (Impeller texture fill); test `half-interface` |
  | 0003 | `0003-fix-iridium-resolve-buffer-structs-renamed-with-a-nu.patch` | buffer structs renamed `struct.X.<n>` by linking; test `suffixed-struct-buffer` |
  | 0004 | `0004-feat-iridium-inline-calls-to-functions-defined-in-th.patch` | calls to functions defined in the module are inlined |
  | 0005 | `0005-feat-iridium-specialise-Metal-function-constants.patch` | Metal function constants + `air.static_init`; `Iridium::translateFunction`; test `function-constants` |
  | 0006 | `0006-feat-indium-newFunction-with-function-constant-value.patch` | `Library::newFunction(name, constants)` |
  | 0007 | `0007-fix-indium-enable-primitive-restart-for-strip-draws.patch` | strips restart at the all-ones index, as on Metal (dynamic state, per draw). Fixes Impeller path fills drawn as spikes (Habo, Open Food Facts) |
  | 0008 | `0008-feat-indium-host-mapping-for-linear-shared-textures.patch` | `Texture::hostMapping` for linear shared textures; test `host-mapping`. The layer presents from it |
  | 0009 | `0009-fix-indium-pollEvents-waits-on-one-semaphore-not-wai.patch` | the event loop waits on one semaphore (the oldest pending one, else the wakeup one), because Mesa's common wait-any over timeline semaphores is a zero-timeout poll loop: the poller spun at about half a core on lavapipe |

- **PR-ready form:** these nine are kept, outside this tree, as four independent series for `darlinghq/indium` (Impeller
  translation, primitive restart, host mapping, event loop) with PR texts and native test results. Not opened: that is public and
  waits for the maintainers' sign-off.

- **Mesa lavapipe** (MIT), the **Vulkan loader** (Apache-2.0) and **LLVM 19** (Apache-2.0 with LLVM exception) load through
  Darling's `_elfcalls`. None is vendored in this repository. In the ship form the kit's runtime additions
  carry the loader (Ubuntu `libvulkan1` 1.3.275) and lavapipe (Mesa 25.2.8, built by `canon/stack/kit/build_ours.py` against
  shared LLVM 19 with `runtime/lavapipe/patches`) with a driver manifest under `/usr/lib/frostline-vulkan`; libLLVM 19 (for
  lavapipe and Iridium alike) and libdrm stay on the host, and `frostline doctor` reports any that are missing.
