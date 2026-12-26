# flmslc: MSL source → AIR for `newLibraryWithSource:`

**Opt-in, lab proof.** MapLibre (and any app that calls `-[MTLDevice newLibraryWithSource:options:error:]`) builds its
shaders from Metal Shading Language source at run time. Before flmslc the layer refused that call, and MapProbe43 showed
only the clear colour. `flmslc` compiles MSL with **upstream clang 19** (Apache-2.0 WITH LLVM-exception) and **our own**
`metal_stdlib` prelude into AIR-shaped LLVM 19 bitcode in a metallib, which the layer loads like any other library.
No Apple compiler, header or file is used. **M** = MEASURED, **I** = INFERRED.

## Result

- **MapProbe43 (MapLibre iOS 6.31.0) draws its whole style (M):** background, two fills with outlines, an 8 px line
  with round joins, circles with white strokes, all at their exact style colours. The camera flies between two centres
  at 16.7 ms p50 per frame. 0 faults. (Before flmslc: clear colour only.)
- **Compile time (M):** 124–177 ms per library in the service (preprocess 16, clang 54–74, link + opt 32–62 ms); the
  app sees 143–253 ms on a miss. A second launch hits the cache for all 6 libraries in 1–55 ms.
- **Offline coverage of all MapLibre 6.31.0 Metal shaders (M, `cov45.py` of the private lab tooling):** 31 shader programs, each
  compiled with every `HAS_UNIFORM_*` macro and with none: **60 of 62** compile, translate in Iridium (all entry
  points) and pass `spirv-val`. Median 143 ms, max 185 ms. The two left: a circle variant with every property
  data-driven leaves a byte-sliced local that Iridium refuses (`store reinterprets a local object`); one symbol variant
  does not compile as MapLibre wrote it (`half(float4)`; I: that macro combination never occurs at run time).

- **Rive (Wikipedia, M):** Rive compiles 7 shader variants from MSL at run time (29 KB of minified MSL each, its
  atomic pixel-local-storage mode). All 7 compile (138–277 ms), translate (2/2 entry points each) and validate. Rive's
  path pipeline (`RB` + `IB`) then draws: a dump of the presented 200×200 drawables shows the home-feed animation (a
  phone, its gridded screen, shadow, and cards with photo thumbnails flying in). Before flmslc Rive aborted when the
  compile failed. The view was not on the onboarding pages the probe visits (I), so no app screenshot shows it yet.
  This needed resource-struct parameters (Metal flattens a struct of `[[texture]]`/`[[sampler]]`/`[[buffer]]`
  members), relaxed device atomics (`air.atomic.global.*`, Iridium patch), `texture1d_array`, `vec<T, N>`,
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

- **The cache** is keyed by the source and macros only, so a library compiles once per cache directory, ever. The
  compiler version is in the directory name (`$FROSTLINE_STATE/flmsl/<receipt>`), so a compiler change starts a fresh
  cache. Errors are cached too (`<key>.err`, the source beside it as `<key>.metal`); delete them to retry. A service
  keeps its cache to 512 MiB of results on disk (each file charged at least a 4 KiB block) and 16384 keys, the
  longest-written keys leaving first (a page can ask for any number of shaders), and `serve.log` starts over past 8 MiB.
  Each running app with the variant has its own service, and those of one state and kit share the cache. A service sees
  the others' results only when it reads the folder again (after at most 64 MiB or 256 keys of its own), so with N of them
  the cache can reach 512 + (N − 1) × 64 MiB and 16384 + (N − 1) × 256 keys, plus the results being written at that moment
  (two services, 4 MiB results: 570 MiB at the peak, measured).
- **An idle service sleeps** (`_sleep`). It holds 20 MiB for each phone, and most phones compile nothing after their first
  minute. After `SLEEP_AFTER` (60 s) without a request it execs into the kit's Go helper (`frostline-resident msl-hold`), in
  the same process, which waits for a file in `req/` and execs back into `serve`. The phones share `req/`, so one sleeper puts
  down a mark (`tmp/wake-<key>`) and wakes; the others look again after a second, in case its phone is paused or gone. A
  service that has just woken takes the request 0.1 to 0.2 s later than one that is awake.
- **Where the cache lives, and who may write it:** flmslc runs as the launch user outside the guest's Landlock domain,
  and the app runs as the same host user, so nothing the guest can write may steer flmslc. The cache is host space outside
  every guest write root; the guest reads results there (Landlock limits writes only) through the host's libc and
  `_elfcalls` (the simulator sandbox refuses the container's outside, EACCES, M), and may write only `req/`, which run.py
  `--msl-cache` grants after checking that the cache and `req/` are real directories the launch user owns. flmslc treats
  every request as untrusted: a regular file (no link, FIFO or device) of at most 16 MiB, `{source, macros}` with identifier
  macro names, whose file name is the key of its contents (else dropped, and no result is written). Every write goes through
  a pinned descriptor of the cache with `O_EXCL|O_NOFOLLOW` and a rename. Each request's compiler scratch is its own folder
  in `<cache>/tmp`, removed after it; a start sweeps what a killed service left there.
- **The prelude is precompiled once per cache** (`prepare_pch`, 12-16). A start builds `<cache>/pch/<hash>.pch` for the
  two flag sets a served compile uses (with and without `-fms-extensions`), named by the flags and the clang and prelude
  files, from kit files only, by clang in a child confined as a worker is; workers may read `pch/` and never write it.
  clang then loads it instead of parsing the 260 KB prelude in every compile: 140 ms less of a ~190 ms clang step on
  a test box, the same IR. A cold cache (every new receipt) matters because the app waits for each library: CV's event page
  asks for 17 in a row as its checkout sheet first appears. A PCH that fails to build, or that clang refuses, leaves the
  compile on `-include`.
- **A new receipt's cache is prewarmed** (`prewarm_list`, 12-16). An ok key keeps its request beside its library
  (`<key>.json`, counted in the cache's caps). A service whose `req/` is idle compiles the newest other cache's kept
  requests (the last 512, oldest first: the order the apps asked) that its own cache lacks, one at a time, each read like a
  request (no link, at most 16 MiB) and compiled in a worker. Services sharing the cache take each key once (an `O_EXCL`
  mark in `tmp/`). So a kit update that changes the compiler no longer makes the app wait for every library again.
- **Nothing a request does stops the service** (review #1514 F1/F2). A request is read once, removed from `req/` before it
  is parsed or compiled (a request that crashes or hangs a compile is never replayed by a later service), then parsed
  (strict UTF-8, `json.loads`) and compiled in a forked worker: its own process group, `RLIMIT_AS` 4 GiB, 60 s of wall time
  per compiler step and 150 s per request (then the whole group is killed), and a Landlock domain that may read only `/usr`,
  the toolchain's own prefixes, this folder, the kit plugin's folder and the request scratch, write only the request
  scratch, and (where the kernel's Landlock has it) signal no process outside it. It closes every descriptor of the
  service's, writes no file past 256 MiB (`RLIMIT_FSIZE`), and a seccomp filter leaves it no socket at all (the socket
  calls and `io_uring_setup` answer `EPERM`: Landlock alone let it connect to the host's pathname unix sockets), nor System V IPC, the kernel keyrings, `unshare`, `setns` or a `clone` into a new namespace (`clone3` answers
  `ENOSYS`), nor a change of any file's mode, owner, times or extended attributes, which Landlock does not cover.
  Every system call numbered 463 or higher answers `ENOSYS`, so the newer calls that do the same
  (`setxattrat`, `removexattrat`, `file_setattr`) and whatever a later kernel adds are not there. The service reads at
  most one library of 64 MiB from it (a larger library is a compile error) and parses a result head of at most 1 MiB.
  `#include` may name only a regular file in `stub-include/` or the prelude's folder (the preprocessor's dependency list is
  checked; no directive may be left after preprocessing), so a FIFO, `/dev/zero` or a host file is refused. Every
  exception per request and every failed result or log write is logged and skipped.
- **Only compile errors are cached.** A clean non-zero exit of a compiler step (or a parse error of ours) writes `.err`;
  a step killed by a signal, a timeout, out of memory, a full disk or a missing tool writes nothing, so the next request
  for that source compiles again. A request named by its own key whose macro names are not identifiers gets a fast `.err`.
- **The pass plugin** loads only from the kit: `KIT/prebuilt-native/flmsl-plugin-<src12>-<machine>/` (built at kit build
  time by `kit_native_prebuilt.py`, with `meta.json`). Every directory from `/` down and the file are root-owned and not
  group/other-writable, and the file's SHA-256 matches `meta.json`, whose `source_sha256` names this `flmsl-plugin.cpp`.
  Never built into, or read from, the cache. `FLMSL_PLUGIN` is for the developer CLI (`flmslc.py compile`) only.
- **`half` is computed as `float`.** MSL lets half vectors mix with float scalars (`half4 * opacity`); clang's vector
  rules refuse it. Stage I/O typed `half` becomes `float` in the interface (Iridium widens half there anyway). In
  memory it stays 16-bit: struct fields, and pointers and references in `device`, `constant` or `threadgroup`, use a
  storage type (`__msl::hstoreN` / `phstoreN`; `hmatCxR` for `halfCxR`, C columns of `halfR`, so `half3x3` is 24 bytes
  and `half4x4` 32, MSL table 2.5), and `sizeof`/`alignof` of a 16-bit type report Metal's. `simd.h`'s `vector_halfN`,
  `matrix_halfCxR` and `vector_shortN` names (also `simd::`) are typedefs of the builtin types and get the same storage,
  unless the source declares the name as something else: then it is left alone, and refused where it shapes memory.
  Known refusals: `static_cast<vector_half4>(int4)` (write `static_cast<half4>` or `vector_half4(x)`), and a swizzle on
  an element of a pointer to these types (convert first: `float4(p[1]).x`).
- **Refused rather than laid out at 32 bits.** No identifier in a source is renamed or expanded. A `typedef`, `using`
  or enum-base name for a 16-bit type compiles where it is only a value, and is refused where it shapes memory (pointer,
  reference, array parameter, record field, template argument or default, `sizeof`, pointer cast). The same holds for the
  16-bit names themselves where no storage type was put: array parameters, fields of records written `final`,
  `[[attribute]]`, `alignas` or specialised, fields after a member function, `decltype`, and a struct with field
  attributes (a stage struct) that is also used as memory. The audit reads tokens and covers these shapes, not every way
  C++ can name a type: **a template parameter deduced from a 16-bit value, then used as a pointer type, is not seen**
  and loads 32 bits.
- **Function constants** (`constant T x [[function_constant(i)]]`, scalar T) become externally initialised AIR globals in
  Metal's width with `!air.function_constants`, which Iridium specialises (`bool` storage is `uchar` normalized with
  `!= 0` so any non-zero truthy byte reads as true; derived global initialisers in `@llvm.global_ctors` are moved to
  `section "air.static_init"`;
  `is_function_constant_defined` queries are rebound to the external global in the IR). Entry-parameter `[[function_constant(fc)]]` attributes and `-c` are refused.
- **SIMD-group functions** (`simd_sum`, shuffles, prefix sums, broadcasts, `simdgroup_barrier`; float, int, uint) are
  Apple's `air.simd_*`; vector forms apply the scalar one per component. No quad-group forms, ballots or votes.
- **`threadgroup T*` parameters** are AIR threadgroup arguments, sized by `setThreadgroupMemoryLength:atIndex:`, with
  narrow `air.arg_type_name` preserved and duplicate or out-of-range (`0..30`) slots refused.
- **The tests run in every pr_check** (suite `runtime/indium-metal/msl`, a part of its own on GitHub: `--part msl`):
  canon/ci/test_tools.py builds the plugin, the diagnostics merger, and `tests/irtime.cpp` and `tests/runkernel.cpp` on a host
  Indium build (upstream `15e3a7b` with `../indium-patches/`) into the check's tool cache, and sets `FLMSL_PLUGIN`,
  `FLMSL_DIAG_MERGER`, `FL_METAL_IRTIME`, `FL_METAL_RUNKERNEL` and lavapipe as the Vulkan driver. A box without LLVM 19,
  spirv-tools, xxd, cmake, ninja and Mesa's Vulkan drivers cannot run the suite; the check names the packages.
- **What a kernel writes** is looked at by `tests/test_kernel_values.py`: it runs the kernels of `kernel-values.metal` on
  lavapipe and compares every value. The other tests look at the library or at the SPIR-V. A kernel for something the compiler
  newly promises goes there.
  `tests/test_random_control_flow.py` does the same for loops, branches and ways out made at random: each body is also compiled as C++,
  and both must write the same. A kernel there may be refused, never wrong. A kind of its own is a loop with a `case` inside, which a
  thread enters in the middle.
- **What only an app can bring** (a call that a pipeline links, a vector picked by a comparison, a 16-bit `instance_id`) is looked at by
  `tests/test_translator_programs.py`: it builds the translator's own programs from the patched Indium tree and reads every module with
  spirv-val. It also takes the loop passes away and checks that a broken loop is then refused.
- **`short`/`ushort` are computed as 32-bit integers.** lavapipe's aarch64 JIT (LLVM 20) aborts on 16-bit integer
  vectors ("Cannot select: v4i16 = bitcast", in Rive's fragment shader and in MapLibre's `short2` vertex fetch, M).
  In memory, struct fields and `device`/`constant`/`threadgroup` scalar and vector pointers use 16-bit storage
  (`__msl::s16storeN` / `u16storeN`). Libraries Apple's compiler built (precompiled metallibs) keep their 16-bit code:
  An Iridium patch widens only the vertex fetch.
- **bool vectors** are `int` vectors (OpenCL C++ has no bool vectors; comparisons give 0/-1 lanes).
- **bool varyings** are `uint` in the interface (Vulkan has no bool Input/Output), `i8` in the struct.
- **Constant samplers** (`constexpr sampler s(coord::normalized, filter::linear)`) are packed into the 64-bit state
  Iridium decodes and passed as `inttoptr (i64 state to ptr addrspace(2))`, as AIR spells them.

## Files

| file | what |
|---|---|
| `flmslc.py` | the driver: `compile IN OUT [-D K=V]`, `serve CACHE --plugin SO` |
| `gen_prelude.py` → `metal_prelude.h` | our MSL standard-library subset: vector types and constructors, `metal::` math as `air.*` intrinsics (declared with asm labels), matrices, `texture2d`, `sampler`, constexpr samplers. Written from the MSL specification's function list |
| `flmsl-plugin.cpp` | opt plugin: `flmsl-infer-as` (InferAddressSpaces with flat space 4: Ubuntu's LLVM 19 has no SPIR-V target to name it), `flmsl-ptr-offsets` (a phi/select of device pointers becomes byte offsets from their base; MapLibre's `upper_bound` iterates with device pointers and Iridium cannot type a pointer phi) |
| `stub-include/` | the empty `<metal_stdlib>` and `<simd/simd.h>` for step 1 |
| `make-metallib.py` | Indium's `test/air-ops/make-metallib.py` (Darling Developers, 0BSD), unchanged |

Build the plugin: `clang++-19 -shared -fPIC -O2 $(llvm-config-19 --cxxflags) flmsl-plugin.cpp -o flmsl-plugin.so`.
Host packages: `clang-19`, `llvm-19` (opt, llvm-link, llvm-as); the kit build host also needs `llvm-19-dev` for the plugin.

## Remaining work to full MapLibre (I; agent-days)

| # | item | days |
|---|---|---|
| 1 | ship form: done (`flmsl_service.py`): with `--variant indiummetal` an installed kit's launch worker runs `flmslc serve` on `$FROSTLINE_STATE/flmsl/<receipt>` for the session and run.py passes `FROSTLINE_INDIUM_MSL_CACHE`; the plugin comes from the kit; `frostline doctor` reports `indium_metal.msl_source_compilation` | done |
| 2 | a real-style test: MapProbe43 covers background/fill/line/circle; symbols (text, icons), raster, hillshade, fill-extrusion, heatmap need a style with glyphs/sprites/raster tiles served locally, then fix what draws wrong | 2–3 |
| 3 | the two coverage failures (byte-sliced locals in Iridium; nothing for the `half(float4)` variant unless seen) | 0.5 |
| 4 | `half` in buffers (a storage type distinct from the compute type), `packed_*` types, bool vectors, `texture2d_array`/cube/depth methods, `read`/`write` access textures, threadgroup memory and kernel builtins beyond `thread_position_in_grid` | 2–3 |
| 5 | compile in parallel (MapLibre asks for 6 libraries at once on first frame: ~0.9 s serial now); optionally ship a pre-warmed cache for MapLibre's known sources | 0.5 |
| 6 | an upstream-ready form for Indium (`indium/tools/mslc`?) after the maintainers' sign-off | — |

## Ship form

- `flmsl_service.py` (0BSD): `check` (clang-19, opt-19, llvm-link-19, llvm-as-19 and the verified kit plugin), `receipt` (12
  hex of SHA-256 over flmslc.py, the prelude, the stubs, the plugin source and make-metallib.py), `cache_dir`
  (`$FROSTLINE_STATE/flmsl/<receipt>`), `ensure_cache` (the cache, `req/` and `tmp/`: 0700 directories of the launch user,
  never followed links), `kit_plugin` (see above), `start`/`stop` (own process group; SIGTERM, then SIGKILL after 5 s).
- `canon/stack/runner/launch.py`, installed kits, variant `indiummetal`: when `check` passes, launch.py makes the cache
  (`ensure_cache`), the plan carries `flmsl` and run.py `--msl-cache` grants `req/` and gives the app child
  `FROSTLINE_INDIUM_MSL_CACHE` (a host path); the launch worker starts the service before the runner and stops it
  when the runner ends, whatever happened. Missing tools: one line on stderr, and the layer refuses `newLibraryWithSource:`.
- `frostline doctor`: `indium_metal.msl_source_compilation` = the `check` result. Opt-in only; nothing changes without the variant.
- MEASURED on a test box (M): `flmsl_service.py serve-once` built the plugin and compiled a probe library (16.7 s cold, 552 ms for the library);
  the worker template from launch.py started the service, a runner's request compiled in 0.15 s, and no service process was left.


## Build-driver options

`compile_msl(..., options=CompileOptions(...))` configures source_path, preprocessor_flags, warnings, dependencies, diagnostics, language_version, line_markers, math_mode and fp32_functions. Omit options to retain the runtime compiler's existing byte stream. A supplied source_path is the actual preprocessor input and must match the supplied source text. Quoted headers resolve from that file; user include flags retain their order, before the built-in stub include directory.

The source compilation treats the prelude as a system header and shields generated constant-evaluation declarations from user warning policy. Warnings-as-errors still apply to user preprocessing and code. One diagnostics file is published: the preprocessor's on preprocessing failure, otherwise a merged stream containing both preprocessing and the selected source compilation, including its half-storage attempt. The LLVM-based merge-diagnostics helper preserves locations, notes, ranges, fixits and category IDs while remapping file and warning-flag IDs. Preprocessor warnings remain visible on stderr. Math safe/precise options remove the fast-relaxed compilation flag; the existing Frostline intrinsic/precision limits remain.

`tests/test_compile_options.py` uses the minimal shaders in tests/options and verifies includes, language guards, diagnostics and user warning ownership; its positive library must translate fully and pass spirv-val. It requires FLMSL_PLUGIN and FL_METAL_IRTIME.

`CompileOptions(source_warning_errors=False)` retains preprocessor warning-as-error policy while keeping host-clang source warnings out of the error set. The API default remains True. The build adapter uses False until equivalence to Apple's diagnostics is established; semantic errors still fail.

Build the serialized-diagnostics merger with `clang++-19 $(llvm-config-19 --cxxflags) -fexceptions merge-diagnostics.cpp $(llvm-config-19 --ldflags --libs support --system-libs) -o merge-diagnostics`. It needs the same LLVM 19 development package as the plugin, without Clang development headers. `FLMSL_DIAG_MERGER` can name it for source tests. The public format is defined by upstream LLVM's clang/include/clang/Frontend/SerializedDiagnostics.h and SerializedDiagnosticPrinter.cpp at llvmorg-19.1.1. Tests decode the result through both llvm-bcanalyzer and libclang's public diagnostic-loading API; no Apple tool is used.

## Integer bit reversal and additional texture operations

MEASURED: reverse_bits supports signed and unsigned 8-, 32- and 64-bit scalar and 2/3/4-lane vector types. A syntax-only pass with native short types rejects 16-bit arguments before normal short widening; this includes typedefs and vector constructors. No IR from that pass is used. The default short-as-int and half-as-float computation policies remain unchanged.

MEASURED: texture2d gather accepts float/int/uint texels, an optional int2 offset and component::x/y/z/w. The two trailing AIR component fields are equal, retaining this compiler's existing conservative gather contract. Integer gather needs a translator that handles air.gather_texture_2d.v4i32; sealed 4.34 does not. Numeric probes check signedness, channel and offset forwarding, not GPU texel ordering.

MEASURED: texture3d provides uint3 reads/writes, implicit and explicit-level samples with float3 coordinates and optional int3 offsets, and width/height/depth queries. Bias sampling is refused explicitly; gradient, sparse, atomic, sampler-read and mip-count methods are not provided. The existing half/short representation limits also apply to texture argument aliases. Storage writes to nonzero levels remain limited by the runtime.

MEASURED: depthcube and depth2d_array provide float non-compare sample/read/gather and width/height queries; depth2d_array also provides array size. Cube reads take uint2 plus a face, array reads take uint2 plus a layer, and cube sampling/gather use float3 directions. Bias/gradient, sparse, sampler-read and mip-count methods are not provided. sample_compare follows the measured reference as detailed below; gather_compare remains refused by name because no reference covers it.

MEASURED: reflection retains air.texture, air.location_index (index and count 1), access, air.arg_name and air.arg_type_name. The latter is texture3d<T, access>, depthcube<float, access> or depth2d_array<float, access>, allowing the layer to recover dimensionality, array/depth status, texel signedness and access. These are opaque resource handles, not buffer-member structs.

MEASURED: positive scalar/vector reverse-bit, 3D read/write/sample, depth-array read/sample and depth-cube sample fixtures translate and validate with the unchanged 4.34 checker. Additional AIR value probes cover cube reads, cube/array gathers and dimension/array queries, whose new call forms still require runtime translation coverage. Those probes establish argument forwarding and return/lane handling; they do not establish GPU sampling or gather texel order.

MEASURED inherited 16-bit limits (unchanged by this batch): `ushort v=65535; v+=1;` stores 65536, and `ushort v=1; v<<=16;` also stores 65536. Both operate on the widened 32-bit representation instead of truncating the assignment to 16 bits. On this compiler's unmodified base, the Metal names popcount, clz and ctz are not provided and fail as undeclared identifiers; they do not currently return a measured 32-bit answer. This batch does not add or repair them, shifts or wrap-around. Half computation remains float.

## Measured depth comparison ABI

MEASURED: sample-compare-air.md (SHA256 745bf0175b7f984b5873f6f1e9604239aeb713360ce29247246baf3eba2fef9a) records Xcode 27.2 / Metal 32023.922 calls. Cube sample_compare supports plain, level, bias, gradientcube, min_lod_clamp, and gradientcube plus min_lod_clamp. Array forms support plain, level, bias, gradient2d, gradient2d plus min_lod_clamp, and the measured plain/level offset forms. Optional depthcube_array supports only its measured plain and level forms. Other combinations have no matching sample_compare overload; gather_compare remains a named refusal. Channels must be spelled float; other channel spellings are refused rather than assigned unverified reflection types.

MEASURED: the final AIR return is literally {float,i8}; field zero is extracted. A module pass converts the source helper's scalar return to that measured aggregate ABI. Direct C++ aggregate declarations produce an unwanted sret argument, so they are not used. Intrinsic names, argument order/types, argument-2 literal 1, offsets, LOD/bias flag/value, gradients and min-LOD slots match the reference. The meaning of literal 1 as a depth tag is inferred; its value and position are measured.

MEASURED: constexpr comparisons preserve the reference's function encodings 1–8 in bits 16–19; the default comparison sampler selects never (8). Ordinary sampling retains its previous bytes. Frostline's existing embedded-pointer sampler representation carries word-zero bits instead of Apple's physical two-word global. The existing compare_func::none extension is not a standard Metal enum value. An app-supplied sampler remains the unchanged address-space-2 binding pointer; its compare function is supplied by the runtime's sampler state, not by shader constants. Tests check all eight encodings and default-never, two functions by numeric result, and the app pointer.

MEASURED: plain depth2d sample_compare is absent on the base (the own probe fails with no member named sample_compare). That API is left unchanged here; no existing 2D comparison output is replaced. Value tests establish reference/coordinate/sampler forwarding and result extraction with LLVM probes, not GPU filtering or runtime execution. Cube/array comparison translation requires the runtime's matching reference-based update.
