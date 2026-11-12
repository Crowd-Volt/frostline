# indium-patches

`git am` onto `darlinghq/indium` `15e3a7b` in order; `../build.sh` builds the layer from that tree.

| patch | lab id | what |
|---|---|---|
| 0001 | L3-0240 | Iridium: load a library without its untranslatable functions |
| 0002 | L3-0241 | Iridium: half stage I/O widened to float |
| 0003 | L3-0242 | Iridium: buffer structs renamed with a numeric suffix |
| 0004 | L3-0243 | Iridium: inline calls to functions defined in the module |
| 0005 | L3-0244 | Iridium: Metal function constants |
| 0006 | L3-0245 | Indium: `Library::newFunction(name, constants)` |
| 0007 | L3-0250 | Indium: primitive restart for strip draws |
| 0008 | L3-0251 | Indium: `Texture::hostMapping` for linear shared textures (+ test `host-mapping`) |
| 0009 | L3-0254 | Indium: `pollEvents` waits on one semaphore, not wait-any (lavapipe's wait-any is a busy poll) |
| 0010 | L3-0256 | Iridium: LLVM floating-point intrinsics (`llvm.fmuladd` → `Fma`, and fabs/minnum/maxnum/floor/…) |
| 0011 | L3-0257 | Iridium: one-member resource wrapper structs (`metal::texture2d { ptr addrspace(1) }`) stand for their handle |
| 0012 | L3-0258 | Iridium: `air.pack`/`air.unpack` of normalized formats |
| 0013 | L3-0259 | Iridium: `Sampled1D`/`Image1D` capability for 1D images |
| 0014 | L3-0260 | Iridium: fragment input interpolation (`air.flat`, `air.no_perspective`, `air.centroid`, `air.sample`; `Flat` on integer inputs) |
| 0015 | L3-0261 | Iridium: 8/16-bit integer vertex attributes are fetched as 32-bit integers and narrowed (MapLibre's `short2` positions aborted lavapipe's vertex-fetch JIT: LLVM "Cannot select: v4i16 = bitcast") |
| 0016 | L3-0264 | Iridium: framebuffer fetch (`air.render_target` fragment inputs → `SubpassData` input attachments, `InputAttachmentIndex` n) and 32-bit device atomics (`air.atomic.global.*` → SPIR-V atomics, Device scope, relaxed) |
| 0017 | L3-0264 | Indium: every color attachment is also an input attachment of the subpass; input-attachment descriptors; `VK_EXT_rasterization_order_attachment_access` when present (subpass + pipeline flags); render targets get `INPUT_ATTACHMENT` usage |
| 0018 | L3-0265 | Indium: `vkCreateImage` failure throws instead of aborting; a texture's one-shot fence wait keeps waiting past 1 s (lavapipe compiles pipelines on first execution: Rive's first frame took 1.03 s, and the 1 s wait aborted the app) |

| 0019 | L3-0290 | Iridium: a translation cache the embedder installs (`Iridium::setTranslationCache`): `translate`/`translateFunction` look up and store the SPIR-V + reflection; Iridium checks each entry (format, sizes, FNV-1a checksum), a bad one is a miss. Test: `../lab/tests/iridium_cache_test.cpp` |
| 0020 | L3-0297 | Iridium: `air.gather_texture_2d` (the measured non-array 2D form, equal constant component operands, constant offset) as `OpImageGather`; Rive's library in Habo is no longer one function short |
| 0021 | L3-0298 | Iridium: functions the library header types as neither vertex, fragment nor kernel (visible, extern, intersection, unqualified) are not parsed: they can never be entry points. CoreImage's four libraries (only such functions) went from 8 s / 92 s / 0.3 s / 1 s to 1–7 ms, empty module as before; the fallback's clean parse leaves out the functions that failed. 140 runtime and app metallibs: same function sets and per-function SPIR-V shape (7 reorder only) |
| 0022 | L3-0311 | Iridium: `lower-switch` before `structurizecfg`. The translator emits only branches, so a `switch` that reached it lost its cases (the function always took the default: ImmersiveMediaSupport 123 → 138 conditional branches, same 12 functions). A module with more than 32 switch cases keeps them (ImageIO's tables made the CFG analysis run > 400 s; with the bound its output and time are unchanged, 158 s). `FROSTLINE_IRIDIUM_SWITCH_CASES` / `FROSTLINE_IRIDIUM_SWITCH_TRACE` |
| 0023 | L3-0312 | Iridium: `llvm.lifetime.*` / `llvm.invariant.*` markers generate nothing; `air.sincos` (sin result, cos through the pointer). Organic Maps' `vsMyPosition` (1 of 94) was left out, so `metal_program_pool.mm:306` aborted after the location alert |
| 0024 | L3-0334 | Iridium: texture writes (`air.write_texture_*` → `OpImageWrite` on storage images; a texture is a storage image when its descriptor or type name says write/read_write, so read-only textures and existing translations are unchanged), Xcode 27's `air.read_texture_*` with `air.get_read_sampler()` and an offset, the compute builtins `thread_index_in_threadgroup`/`thread_position_in_threadgroup`/`threadgroup_position_in_grid`/`threadgroups_per_grid` (bitcast to the function's signed integers), `air.wg.barrier`/`air.simdgroup.barrier`, threadgroup memory as Workgroup variables. Xcode 27.2's libraries 6/6 functions, spirv-val clean (was 5/6); flmslc + build/msl-texture-write: 5/5 write functions valid; corpus of 49: 44 identical, CoreImage 11 → 35 functions |
| 0025 | L3-0346 | Iridium: a fragment `[[depth(any\|greater\|less)]]` output (AIR `air.depth`) is an Output float with `BuiltIn FragDepth`, and the entry point declares `DepthReplacing` (+ `DepthGreater`/`DepthLess`); it was a colour output at Location 0, so shader depth writes were lost (Organic Maps' depth-clearing pass hid the whole map). Applies on 0023 and on #232's 0024. Organic Maps' library: 94/94 functions still translate, 9 now write depth |
| 0026 | L3-0347 | Iridium: the structurizer's dominator / post-dominator sets come from a dominator tree (Cooper-Harvey-Kennedy over a virtual root; O(1) ancestor tests); the old fixed point (O(blocks^3) `std::set` copies) stays only for a universe with a block that reaches no root. Apple's MPS kernels sat minutes in it while the GPU lock was held (wave 6 Thunder, Harbeth hung after one tap). Same SPIR-V (hashes) on the corpus; Harbeth's library 2484 → 663 ms (host). `IRIDIUM_DOM_CHECK=1` compares both forms |
| 0027 | L3-0348 | Indium: a metallib with more than `FROSTLINE_INDIUM_DEFER_FUNCTIONS` functions (default 256, 0 = off) is translated a function at a time on first `newFunction` (MPSImage 1837, MPSCore 4468 kernels: load in ms). `Indium::objectLock()` is the layer's GPU lock; Indium takes it only around the modules it makes, and Iridium translations take their own lock (LLVM's global context), so no translation holds up submission |
| 0028 | L3-0350 | Indium: a compute pipeline `vkCreateComputePipelines` refuses is logged (function, threadgroup size, VkResult) and its dispatches are skipped, instead of `abort()` |
| 0029 | L3-0351 | Iridium: a 16-bit (`ushort2/3`) compute position is an `OpUConvert` from the 32-bit builtin, not a width-changing `OpBitcast` (MPS `bilinear_scale_*`: spirv-val invalid → valid; lavapipe refused the pipeline) |
| 0030 | L3-0353 | Iridium/Indium: a vertex function's `[[stage_in]]` parameters (AIR `air.vertex_input`: `air.location_index`, `air.arg_name`, `air.arg_type_name`) are in its argument info as `ArgumentKind::VertexInput`, so the layer can answer `-[MTLFunction vertexAttributes]` (L3-0354). Organic Maps builds every pipeline's `MTLVertexDescriptor` from them; empty, every stage-in read zero and nothing reached the screen |

The upstream-form copies (subjects in upstream's style, one directory per PR) are in `../upstream/`.
0010–0014 (lab 3 v44) take Rive's Metal library from 3 to 11 of 17 functions; upstream form: `../upstream/rive-translation/` (PR 5).
0015–0018 (lab 3 v45): 17 of 17 (all `spirv-val` clean), and Rive's runtime-compiled shaders (through `../msl/`) render in Wikipedia. Not in upstream form yet.
