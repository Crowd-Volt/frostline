# Upstream: Indium (Metal-on-Vulkan runtime + Iridium AIR → SPIR-V translator)

- **Repository:** https://github.com/darlinghq/indium
- **Base commit:** `15e3a7b` ("Merge pull request #8 from darlinghq/lol/dmabuf-import")
- **Licence:** 0BSD (https://github.com/darlinghq/indium/blob/15e3a7b/LICENSE). Not vendored here: build from a checkout of
  that commit with `indium-patches/` applied by `git am`.
- **Series** (upstream form, each with its own message; tests under `test/`):

  | # | patch | what |
  |---|---|---|
  | L3-0240 | `0001-feat-iridium-load-a-library-without-its-untranslatab.patch` | a library loads without the functions Iridium cannot translate |
  | L3-0241 | `0002-fix-iridium-widen-half-stage-inputs-and-outputs-to-f.patch` | half stage I/O widened to float (Impeller texture fill); test `half-interface` |
  | L3-0242 | `0003-fix-iridium-resolve-buffer-structs-renamed-with-a-nu.patch` | buffer structs renamed `struct.X.<n>` by linking; test `suffixed-struct-buffer` |
  | L3-0243 | `0004-feat-iridium-inline-calls-to-functions-defined-in-th.patch` | calls to functions defined in the module are inlined |
  | L3-0244 | `0005-feat-iridium-specialise-Metal-function-constants.patch` | Metal function constants + `air.static_init`; `Iridium::translateFunction`; test `function-constants` |
  | L3-0245 | `0006-feat-indium-newFunction-with-function-constant-value.patch` | `Library::newFunction(name, constants)` |
  | L3-0250 | `0007-fix-indium-enable-primitive-restart-for-strip-draws.patch` | strips restart at the all-ones index, as on Metal (dynamic state, per draw). Fixes Impeller path fills drawn as spikes (Habo, Open Food Facts; lab 3 v42) |
  | L3-0251 | `0008-feat-indium-host-mapping-for-linear-shared-textures.patch` | `Texture::hostMapping` for linear shared textures; test `host-mapping`. The layer presents from it (lab 3 v43) |
  | L3-0254 | `0009-fix-indium-pollEvents-waits-on-one-semaphore-not-wai.patch` | the event loop waits on one semaphore (the oldest pending one, else the wakeup one), because Mesa's common wait-any over timeline semaphores is a zero-timeout poll loop: the poller spun at about half a core on lavapipe (lab 3 v43) |

- **PR-ready form:** `upstream/` holds the same patches as four independent series for `darlinghq/indium` (Impeller
  translation, primitive restart, host mapping, event loop) with PR texts and native test results. Not opened: that is public and
  waits for the maintainers' sign-off.

- **Mesa lavapipe** (MIT), the **Vulkan loader** (Apache-2.0) and **LLVM 19** (Apache-2.0 with LLVM exception) load through
  Darling's `_elfcalls`. None is vendored in this repository. In the ship form (lab 3 v42 L3-0249) the kit's runtime additions
  carry the loader and lavapipe (Ubuntu `libvulkan1` 1.3.275, `mesa-vulkan-drivers` 25.2.8) with a driver manifest under
  `/usr/lib/frostline-vulkan`; lavapipe's own host dependencies (LLVM 20, libdrm, xcb, wayland-client) and LLVM 19 for
  Iridium stay on the host, and `frostline doctor` reports any that are missing.
