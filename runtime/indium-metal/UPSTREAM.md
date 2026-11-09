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

- **Mesa lavapipe** (MIT), the **Vulkan loader** (Apache-2.0) and **LLVM 19** (Apache-2.0 with LLVM exception) come from the
  host (Ubuntu `mesa-vulkan-drivers`, `libvulkan1`, `libllvm19`) and load through Darling's `_elfcalls`. None is vendored.
