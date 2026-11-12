# flmslc: MSL source → AIR for `newLibraryWithSource:` (lab 3 v45, L3-0262/0263)

**Opt-in, lab proof.** MapLibre (and any app that calls `-[MTLDevice newLibraryWithSource:options:error:]`) builds its
shaders from Metal Shading Language source at run time. Until v45 the layer refused that call, and MapProbe43 showed
only the clear colour. `flmslc` compiles MSL with **upstream clang 19** (Apache-2.0 WITH LLVM-exception) and **our own**
`metal_stdlib` prelude into AIR-shaped LLVM 19 bitcode in a metallib, which the layer loads like any other library.
No Apple compiler, header or file is used. **M** = MEASURED, **I** = INFERRED.

## Result (lab 3 v45)

- **MapProbe43 (MapLibre iOS 6.31.0) draws its whole style (M):** background, two fills with outlines, an 8 px line
  with round joins, circles with white strokes, all at their exact style colours. The camera flies between two centres
  at 16.7 ms p50 per frame. 0 faults. (v43: clear colour only.)
- **Compile time (M):** 124–177 ms per library in the service (preprocess 16, clang 54–74, link + opt 32–62 ms); the
  app sees 143–253 ms on a miss. A second launch hits the cache for all 6 libraries in 1–55 ms.
- **Offline coverage of all MapLibre 6.31.0 Metal shaders (M, `lab/tools/cov45.py`):** 31 shader programs, each
  compiled with every `HAS_UNIFORM_*` macro and with none: **60 of 62** compile, translate in Iridium (all entry
  points) and pass `spirv-val`. Median 143 ms, max 185 ms. The two left: a circle variant with every property
  data-driven leaves a byte-sliced local that Iridium refuses (`store reinterprets a local object`); one symbol variant
  does not compile as MapLibre wrote it (`half(float4)`; I: that macro combination never occurs at run time).

- **Rive (Wikipedia, M):** Rive compiles 7 shader variants from MSL at run time (29 KB of minified MSL each, its
  atomic pixel-local-storage mode). All 7 compile (138–277 ms), translate (2/2 entry points each) and validate. Rive's
  path pipeline (`RB` + `IB`) then draws: a dump of the presented 200×200 drawables shows the home-feed animation (a
  phone, its gridded screen, shadow, and cards with photo thumbnails flying in). Before v45 Rive aborted when the
  compile failed. The view was not on the onboarding pages the probe visits (I), so no app screenshot shows it yet.
  This needed resource-struct parameters (Metal flattens a struct of `[[texture]]`/`[[sampler]]`/`[[buffer]]`
  members), relaxed device atomics (`air.atomic.global.*`, Iridium L3-0264), `texture1d_array`, `vec<T, N>`,
  pack/unpack, `as_type` across half/32-bit, bool vectors, `determinant`.

## How it works

```
MTLDevice newLibraryWithSource:options:          (FLIndiumMetal.mm, in the app)
  key = SHA-256(source, sorted preprocessorMacros)
  <cache>/<key>.metallib exists?  -> load it (1-2 ms)
  else write <cache>/req/<key>.json, wait for <key>.metallib or <key>.err   (FROSTLINE_INDIUM_MSL_WAIT_MS, 20 s)
flmslc.py serve <cache>                          (host process, outside the app)
  1 clang -E with the macros; <metal_stdlib> is an empty stub
  2 parse entry points and their stage structs; record and strip [[attributes]]; entry points -> extern "C" __flmsl_<name>;
    float4(...) -> ::__msl::make<float4>(...); binding indices, sizes, offsets become extern "C" __constant globals that
    clang evaluates (enum-valued [[buffer(idGlobalUBOIndex)]] needs no evaluator here)
  3 clang-19 -x clcpp -cl-std=clc++2021 -target spir64 -cl-no-stdinc -include metal_prelude.h -O2
    (spir64's OpenCL address spaces are AIR's: device 1, constant 2, threadgroup 3, thread 0)
  4 per entry point, an AIR wrapper in LLVM IR: stage_in flattened into one argument per [[attribute]] / varying,
    outputs returned as a literal struct, and the !air.vertex / !air.fragment / !air.kernel metadata Iridium reads
  5 llvm-link, opt: internalize to the entry points, inline, flmsl-infer-as, flmsl-ptr-offsets, O2; AIR triple/datalayout
  6 llvm-as-19, make-metallib.py (Indium's MTLB writer, 0BSD)
```

- **The cache** is keyed by the source and macros only, so a library compiles once per cache directory, ever. Put
  the compiler version in the directory name (`<state>/tmp/flmsl-<flmslc sha>`) so a compiler change starts a fresh
  cache. Errors are cached too (`<key>.err`, the source beside it as `<key>.metal`); delete them to retry.
- **Where the cache lives:** the app process is confined twice. The simulator sandbox refuses writes outside the
  container (EACCES, NSCocoaError 513, M), and the launch's Landlock boundary allows only the state's `tmp/` and the run
  directory (Linux EACCES, M). The layer therefore reads and writes the cache with the host's libc through `_elfcalls`
  (as it loads the Vulkan loader) and the cache must be under `$FROSTLINE_STATE/tmp/`.
- **`half` is computed as `float`.** MSL lets half vectors mix with float scalars (`half4 * opacity`); clang's vector
  rules refuse it. Stage I/O typed `half` becomes `float` in the interface (Iridium widens half there anyway). Buffers
  that hold `half` would need a storage type: not handled (MapLibre's buffers are float).
- **`short`/`ushort` are computed as 32-bit integers.** lavapipe's aarch64 JIT (LLVM 20) aborts on 16-bit integer
  vectors ("Cannot select: v4i16 = bitcast", in Rive's fragment shader and in MapLibre's `short2` vertex fetch, M).
  Stage I/O and buffers of MapLibre and Rive hold no 16-bit integers in memory; a buffer of `short` would need a storage
  type (not handled). Libraries Apple's compiler built (precompiled metallibs) keep their 16-bit code: Iridium L3-0261
  widens only the vertex fetch.
- **bool vectors** are `int` vectors (OpenCL C++ has no bool vectors; comparisons give 0/-1 lanes).
- **bool varyings** are `uint` in the interface (Vulkan has no bool Input/Output), `i8` in the struct.
- **Constant samplers** (`constexpr sampler s(coord::normalized, filter::linear)`) are packed into the 64-bit state
  Iridium decodes and passed as `inttoptr (i64 state to ptr addrspace(2))`, as AIR spells them.

## Files

| file | what |
|---|---|
| `flmslc.py` | the driver: `compile IN OUT [-D K=V]`, `serve CACHE` |
| `gen_prelude.py` → `metal_prelude.h` | our MSL standard-library subset: vector types and constructors, `metal::` math as `air.*` intrinsics (declared with asm labels), matrices, `texture2d`, `sampler`, constexpr samplers. Written from the MSL specification's function list |
| `flmsl-plugin.cpp` | opt plugin: `flmsl-infer-as` (InferAddressSpaces with flat space 4: Ubuntu's LLVM 19 has no SPIR-V target to name it), `flmsl-ptr-offsets` (a phi/select of device pointers becomes byte offsets from their base; MapLibre's `upper_bound` iterates with device pointers and Iridium cannot type a pointer phi) |
| `stub-include/` | the empty `<metal_stdlib>` and `<simd/simd.h>` for step 1 |
| `make-metallib.py` | Indium's `test/air-ops/make-metallib.py` (Darling Developers, 0BSD), unchanged |

Build the plugin: `clang++-19 -shared -fPIC -O2 $(llvm-config-19 --cxxflags) flmsl-plugin.cpp -o flmsl-plugin.so`.
Host packages: `clang-19`, `llvm-19` (opt, llvm-link, llvm-as), `llvm-19-dev` for the plugin build.

## Remaining work to full MapLibre (I; agent-days)

| # | item | days |
|---|---|---|
| 1 | ship form: done in lab 3 v46 (L3-0268, `flmsl_service.py`): with `--variant indiummetal` an installed kit's launch worker runs `flmslc serve` on `$FROSTLINE_STATE/tmp/flmsl-<receipt>` for the session and passes `FROSTLINE_INDIUM_MSL_CACHE`; the plugin is built once into that directory; `frostline selftest` reports `indium_metal.msl_source_compilation` | done |
| 2 | a real-style test: MapProbe43 covers background/fill/line/circle; symbols (text, icons), raster, hillshade, fill-extrusion, heatmap need a style with glyphs/sprites/raster tiles served locally, then fix what draws wrong | 2–3 |
| 3 | the two coverage failures (byte-sliced locals in Iridium; nothing for the `half(float4)` variant unless seen) | 0.5 |
| 4 | `half` in buffers (a storage type distinct from the compute type), `packed_*` types, bool vectors, `texture2d_array`/cube/depth methods, `read`/`write` access textures, threadgroup memory and kernel builtins beyond `thread_position_in_grid` | 2–3 |
| 5 | compile in parallel (MapLibre asks for 6 libraries at once on first frame: ~0.9 s serial now); optionally ship a pre-warmed cache for MapLibre's known sources | 0.5 |
| 6 | an upstream-ready form for Indium (`indium/tools/mslc`?) after founder sign-off | — |

## Ship form (lab 3 v46, L3-0268)

- `flmsl_service.py` (0BSD): `check` (clang-19, opt-19, llvm-link-19, llvm-as-19, clang++-19, llvm-config-19), `receipt` (12 hex of
  SHA-256 over flmslc.py, the prelude, the stubs, the plugin source and make-metallib.py), `cache_dir`
  (`$FROSTLINE_STATE/tmp/flmsl-<receipt>`: a compiler change starts a fresh cache), `ensure_plugin` (built once into the cache
  directory), `start`/`stop` (own process group; SIGTERM, then SIGKILL after 5 s).
- `canon/stack/runner/launch.py`, installed kits, variant `indiummetal`: when `check` passes, the plan carries `flmsl` and the
  app child gets `FROSTLINE_INDIUM_MSL_CACHE` (a host path); the launch worker starts the service before the runner and stops it
  when the runner ends, whatever happened. Missing tools: one line on stderr, and the layer refuses `newLibraryWithSource:` as in v43.
- `frostline selftest`: `indium_metal.msl_source_compilation` = the `check` result. Opt-in only; nothing changes without the variant.
- Lab 3 v46 (M): `flmsl_service.py serve-once` built the plugin and compiled a probe library (16.7 s cold, 552 ms for the library);
  the worker template from launch.py started the service, a runner's request compiled in 0.15 s, and no service process was left.


## Build-driver options

`compile_msl(..., options=CompileOptions(...))` configures source_path, preprocessor_flags, warnings, dependencies, diagnostics, language_version, line_markers, math_mode and fp32_functions. Omit options to retain the runtime compiler's existing byte stream. A supplied source_path is the actual preprocessor input and must match the supplied source text. Quoted headers resolve from that file; user include flags retain their order, before the built-in stub include directory.

The source compilation treats the prelude as a system header and shields generated constant-evaluation declarations from user warning policy. Warnings-as-errors still apply to user preprocessing and code. One diagnostics file is published: the preprocessor's on preprocessing failure, otherwise a merged stream containing both preprocessing and the selected source compilation, including its half-storage attempt. The LLVM-based merge-diagnostics helper preserves locations, notes, ranges, fixits and category IDs while remapping file and warning-flag IDs. Preprocessor warnings remain visible on stderr. Math safe/precise options remove the fast-relaxed compilation flag; the existing Frostline intrinsic/precision limits remain.

`tests/test_compile_options.py` uses the minimal shaders in tests/options and verifies includes, language guards, diagnostics and user warning ownership; its positive library must translate fully and pass spirv-val. It requires FLMSL_PLUGIN and FL_METAL_IRTIME.

`CompileOptions(source_warning_errors=False)` retains preprocessor warning-as-error policy while keeping host-clang source warnings out of the error set. The API default remains True. The build adapter uses False until equivalence to Apple's diagnostics is established; semantic errors still fail.

Build the serialized-diagnostics merger with `clang++-19 $(llvm-config-19 --cxxflags) -fexceptions merge-diagnostics.cpp $(llvm-config-19 --ldflags --libs support --system-libs) -o merge-diagnostics`. It needs the same LLVM 19 development package as the plugin, without Clang development headers. `FLMSL_DIAG_MERGER` can name it for source tests. The public format is defined by upstream LLVM's clang/include/clang/Frontend/SerializedDiagnostics.h and SerializedDiagnosticPrinter.cpp at llvmorg-19.1.1. Tests decode the result through both llvm-bcanalyzer and libclang's public diagnostic-loading API; no Apple tool is used.
