# indium-metal: an app-scoped Metal device over Indium and lavapipe

**On by itself where the launch rule picks it.** `libFrostlineIndiumMetal.dylib` gives an app's own images (not `/System`, not `/usr/lib`) a working
`MTLDevice` when the simulator driver yields none. Apple's `Metal.framework` stays loaded and keeps serving the runtime. It is
the option chosen over the earlier CPU
prototype (`guards/soft_metal.m`, since deleted). A launch turns it on for a Flutter app and for an app whose Metal use the
rule recognises (`flutter_metal_auto` in `canon/stack/runner/launch.py`; the launch prints `indiummetal on for this ...`); the
`indiummetal` variant forces it and `noindiummetal` turns it off. **M** = MEASURED, **I** = INFERRED.

## Status (M)

- **LocalSend (Flutter 3.47.9, Impeller):** the first screen renders completely through this layer with 0 faults. Against the
  Mac reference at 402×874, MAE is 0.00 on the background, 0.79 on the tab bar and 3.88 on the button.
- **Impeller shaders:** 64/65 translate and validate with `spirv-val`. The one left is framebuffer fetch, which the simulator
  does not use (I).
- **Layer off:** CompatProbe 68, 68; cold-launch loop 20/20.
- **Layer on:** Wikipedia, Ice Cubes and DuckDuckGo all ready, 0 faults.
- **First frame (M):** 9–13 s after `up` (was 137–142 s: the TLS guard missed the shared-cache libdyld).
- **Performance:** command buffers take 7.5–13.6 ms. Animating frames (M): Open Food Facts 20.7–21.6 ms
  (47–48.5 fps), LocalSend 33.5 ms (30 fps, two vsyncs), Habo ~32 ms. The in-app 2× against native is the session's 4
  `app_cpus`.
- **Presentation (M):** drawables are linear shared textures (Indium `Texture::hostMapping`);
  the CGImage reads the lavapipe render target in place. No blit, no fence wait, no copy. Open Food Facts 23.4–23.6 →
  20.7–21.6 ms per frame; per-frame present work 0.38–0.44 → 0.02 ms; pixels identical to the readback path.
- **Presentation through IOSurfaces (M):** a presented frame
  is copied into an IOSurface from the layer's pool and set as the sublayer's contents. IOSurface memory is DisplayHost's
  own, so the commit carries a reference: the CGImage's 12.7 MB per 3x frame went through darlingserver as an out-of-line
  copy that queued every other Mach message behind it (Swifty360 at 3x: 295 such copies in 10 s, 0 now; decoder IOSurface
  round trip p50 19 → 3.5 ms; presents 28 → 45 per second). One frame at most waits for the main queue per layer (a newer
  one replaces it), and a replaced surface cools (`FROSTLINE_INDIUM_POOL_COOL*`) before it is drawn into again.
  DisplayHost's lookup cache also serves `-[IOSurface initWithMachPort:]`, the render server's lookup of a layer's surface
  on every commit (runtime/arm-display/iosurface_remote.c).
- **Event loop (M):** Indium's poller waited on all pending semaphores with wait-any, which Mesa
  implements as a zero-timeout poll loop. It spun at 28–59 % of a core in `futex`. It now waits on one semaphore. Open Food
  Facts 20.4–22.2 → 17.6–19.4 ms per frame, Habo 25.3–26.1 → 22.2–23.7 ms.
- The full verdict is `apps/wave1/XCTEST-RESULTS.md` §verdict41.

## Files

| file | what |
|---|---|
| `FLIndiumMetal.mm` | the ObjC layer. Device, queue, command buffer, render/blit/compute encoders, buffer, texture, sampler, depth/stencil, library, function, pipelines and drawable read Apple's descriptor objects through public properties and forward to Indium's C++ API. Unimplemented selectors answer 0/nil and are logged once |
| `fl_elfcalls.c` | resolves Darling's `_elfcalls` for Indium in DARLING mode |
| `build.sh` | builds the one Mach-O for the iOS simulator: Indium + Iridium sources, `fl_elfcalls.c`, `FLIndiumMetal.mm`. Every input is named (INDIUM, VKINC, ELFINC, LLVMINC, SDK, CLANG, LD, OUT; no defaults); `canon/stack/kit/build_ours.py` fetches them by the pins in `ours.lock.json` and builds the kit's dylib (`LAYER_STAMP=0`). When `INDIUM` is a git checkout of exactly the pinned commit plus `indium-patches/` and the stamp is on, the layer carries the digest of its sources |
| `indium-patches/` | the Indium patch series (`README.md` there); see `UPSTREAM.md` |

## Behaviour the layer must keep (each one fixed a measured failure)

1. **A CAMetalLayer with no device adopts this one.** Flutter relies on the default device, and Apple's QuartzCore resolves
   that to nil here.
2. **Command buffers retain every wrapper their commands reference until they complete,** as Metal's do. Impeller frees
   resources right after commit; without this, lavapipe hit a use-after-free.
3. **A8Unorm is stored as R8 with a (0,0,0,R) view swizzle.** Vulkan has no A8.
4. **`MTLFunctionConstantValues` setters are recorded** (the concrete class is `MTLFunctionConstantValuesInternal`; it has no
   public getters) and passed to `Library::newFunction(name, constants)`, cached per value set.
5. **Indium object creation and submission are serialised.**

6. **A queue's command buffers run in enqueue order** (`enqueue`, else `commit`), as Metal's do, whatever order they are
   committed in; a buffer enqueued and never committed holds back the ones behind it, as on Metal.
7. **A texture over an IOSurface is a copy**, not the same memory: it takes the surface's pixels when a buffer that uses it is
   committed, and what a render pass, a blit or a kernel writes into it is in the surface when that buffer completes. Not
   covered: a texture that a vertex or fragment function writes, and any plane of a surface but the first (logged).
8. **`commitAndWaitUntilSubmitted`** (SPI, RenderBox) returns when the GPU has the buffer, and with an IOSurface among the
   buffer's targets when the picture is in it: our surfaces have no fence that would make a reader wait. It waits for no
   handler, so an app may call it inside one.

## STOPGAPs

- `FlutterMetalLayer` is turned off for this device, so Flutter uses CAMetalLayer. It needs `IOSurfaceCreate`, and this
  runtime has no IOSurface service (`com.apple.IOSurface.Remote` is a simulator-to-host service), so it cannot be retired
  until IOSurface exists.
- A presented frame is still copied once in the app (texture rows into the surface; 5-8 ms at 3x). Rendering straight into
  the surface (lavapipe host-pointer import) would remove it.
- `newBufferWithBytesNoCopy` stands on the caller's own memory on iOS 27 (Indium 0123); only memory that is not made of whole pages,
  which Metal does not allow, is copied once there (logged). On iOS 26.5 it is always copied once (logged): what the app writes there later
  is not drawn.
- Heaps: each heap resource is its own Indium allocation; the heap keeps Metal's accounting only, so
  aliasing never shares memory (`makeAliasable` returns the bytes to the heap's accounting) and sparse heaps are automatic ones.
- Visible functions (`[[visible]]`, function tables, linked functions) are answered as functions of type Visible with no
  translation; a pipeline that needs a visible function table or a device pointer read from a buffer (RealityKit's
  `vsRealityPbr`) is not translated yet.
- Function graphs come as an `MTLStitchedLibraryDescriptor` or, from MetalPerformanceShaders, as a text (`newLibraryWithDAG:functions:error:`,
  `fl_dag.h`). The text's form is what iOS 26.5 sends; anything else in it is refused with its place.
- Core Image's kernels are not translated (it builds them as stitched compute functions). Core Image therefore draws with its own processor
  renderer: in an app by `runtime/linux-ui-observer/ci_context.m`, in iOS 27's services that draw with this layer by `fl_core_image.h`.
- `newLibraryWithSource:` (runtime MSL compilation) needs the flmslc host service (`msl/`): with
  `FROSTLINE_INDIUM_MSL_CACHE` set, MapLibre's maps and Rive's runtime shaders draw; without it the call fails.
  The service is started by hand on the lab; the ship form (run.py starts it with the variant) is not written yet.

## Switches (child environment)

These are variables of the app. In front of a command each has `FROSTLINE_CHILD_ENV_` before its name:
`FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_TRACE=1 frostline up APP`. `FROSTLINE_METAL_RULE` is read before the app starts and is typed as it is.

| variable | effect |
|---|---|
| `FROSTLINE_INDIUM_METAL=0` | off |
| `FROSTLINE_INDIUM_METAL_SCOPE=all` | rebind in system images too |
| `FROSTLINE_INDIUM_METAL_IMAGES=A,B` | system frameworks that get the device besides app images (default `VectorKit,CoreRE,SceneKit,SpriteKit,Jet,QuartzCore`: MKMapView's renderer, SceneKit, SpriteKit and Jet, which it draws with, CAMetalLayer, metal-batch 12-06, RealityKit's engine, `none` = app images only) |
| `FROSTLINE_INDIUM_IMAGE_TRACE=1` | log the images the rebind hook sees (map frameworks and every 100th) |
| `FROSTLINE_IRIDIUM_FIRST_MEMBER=0` | refuse offset-0 first-member, byte-offset and vector-lane accesses to logical objects again (0033) |
| `FROSTLINE_METAL_RULE=nomap` | the auto rule ignores MapKit links (launch.py) |
| `FROSTLINE_METAL_RULE=imports` | the auto rule takes only images that import `MTLCreateSystemDefaultDevice` (no Metal.framework, SceneKit or RealityKit link rule; launch.py) |
| `FROSTLINE_INDIUM_TRACE=1` | first-call selector trace, pass log, the engine's syslog copied to stderr (capped) |
| `FROSTLINE_INDIUM_SYSLOG=1` | the syslog copy alone |
| `FROSTLINE_INDIUM_KEEP_FML=1` | keep `FlutterMetalLayer` |
| `FROSTLINE_INDIUM_PRESENT=readback` | the earlier present path (private drawable, blit, fence wait, copy), for A/B |
| `FROSTLINE_INDIUM_FRAMESTATS=1` (or `=N`) | log present-interval percentiles and per-stage times every 128 (N) frames, and the present surfaces made, reused (and how many of those DisplayHost still had in use) and replaced before they were shown |
| `FROSTLINE_INDIUM_FRAMESTAMP=1` | diagnostic: draw each presented frame's number as 16 black/white blocks at the left of the middle row, so a capture shows which frame was composed (stale-frame checks) |
| `FROSTLINE_INDIUM_MSL_CACHE=DIR` | serve `newLibraryWithSource:` from flmslc's cache in DIR (a host path under `$FROSTLINE_STATE/tmp/`; `msl/README.md`) |
| `FROSTLINE_INDIUM_MSL_WAIT_MS=N` | how long a cache miss waits for the compiler (default 20000) |
| `FROSTLINE_INDIUM_APPLE_FAMILY=N` | also claim `MTLGPUFamilyApple1..AppleN` (default 0: Common1 only); each family asked for is logged once |
| `FROSTLINE_INDIUM_ONE_PIPELINE=0` | a render pipeline state makes one Vulkan pipeline per topology class (three) even where the device allows any topology dynamically (Indium 0089) |
| `FROSTLINE_INDIUM_HEAPS=0` | `newHeapWithDescriptor:` answers nil again (heaps off) |
| `FROSTLINE_INDIUM_VISIBLE=0` | a visible function is answered nil again, not as a Visible function without a translation |
| `FROSTLINE_INDIUM_LIB_DUMP=DIR` | diagnostic: write every library the device is given to DIR (host path under `$FROSTLINE_STATE/tmp/`), for the host Iridium checker |
| `FROSTLINE_INDIUM_DUMP_DIR=DIR` | diagnostic: write the first `FROSTLINE_INDIUM_DUMP_FRAMES` (16) presented drawables as raw rows to DIR (host path) |
| `FROSTLINE_INDIUM_POLL_NS=N` | the event thread's wait timeout (default 50 ms; 0 = none). With patch 0009 a wait on pending work is bounded to 4 ms anyway |
| `FROSTLINE_INDIUM_CACHE=DIR` | the shader caches' root, a host dir under the state's `tmp/` (launch.py passes `$FROSTLINE_STATE/tmp/flindium-cache` with the variant; token `noshadercache` = off). `DIR/iridium/`: Iridium's translations, one `<sha256>.irtc` per (layer LC_UUID, request, metallib); `DIR/mesa/`: Mesa's own shader cache (`MESA_SHADER_CACHE_DIR`, max 256 MB). Unset, empty or `0` = off |
| `FROSTLINE_INDIUM_MESA_CACHE=0` | with the cache root set: Mesa's shader cache off (the translations stay cached) |
| `FROSTLINE_INDIUM_REST_FPS=N` | opt-in frame cap for a device at rest (0 = off, the default). Once no `UIEvent` has reached the app for `REST_AFTER_MS`, `nextDrawable` on this device's layers is paced to N per second; the next input lifts the cap. Lifting depends on the `-[UIApplication sendEvent:]` hook: an app whose own `UIApplication` subclass overrides `sendEvent:` without calling super never stamps input, so the cap never lifts after the first `REST_AFTER_MS` (the log says `no UIApplication: never lifts` only when the class is missing). On a main-thread renderer (MTKView, MapKit) the wait blocks the thread that delivers events, so the first touch after rest can be delayed by up to 1/N s |
| `FROSTLINE_INDIUM_REST_AFTER_MS=N` | with `REST_FPS`: how long without input counts as rest (default 2000) |

## Shader caches

- **What:** every launch translated each Metal library again (Iridium: AIR → SPIR-V; Habo's 140 KB library took 1.16 s
  because one function fails and the library is probed and parsed again) and lavapipe compiled every pipeline variant
  again (Mesa's own disk cache defaults to `~/.cache`, which an app cannot write). Both now persist under
  `$FROSTLINE_STATE/tmp/flindium-cache`, shared by every device of the state.
- **Key:** SHA-256 of (the layer image's LC_UUID, the request: library or function + constants, the metallib bytes).
  A rebuilt layer, Indium or Iridium never reuses an older entry. Mesa keys its own entries by its build id.
- **Concurrency:** entries are written to `<name>.<pid>.tmp` and renamed into place; two devices writing one entry write
  the same bytes. Iridium checks every entry it loads; a damaged one is a miss and is written again.
- **No Apple data in the repo:** the entries are derived from the app's own metallibs and live only in the state.
- **Measured**: `XCTEST-RESULTS.md` §verdict51.

## Ship form

- `frostline up APP --variant indiummetal`: run.py checks that the runtime additions provision
  `/usr/lib/libFrostlineIndiumMetal.dylib` and `/usr/lib/frostline-vulkan/{libvulkan.so.1, libvulkan_lvp.so, lvp_icd.json}`.
  Without them it refuses, naming the missing files. With them, it prepends the dylib to the app child's inserts through the
  launcher's existing child step (no DisplayHost change) and passes `FROSTLINE_INDIUM_VULKAN_DIR`.
- The layer (`fl_vulkan_bind`) points the host Vulkan loader at that manifest (`VK_DRIVER_FILES`, set through `_elfcalls`)
  and loads that loader before Indium does.
- `frostline doctor` reports `indium_metal`: provisioned, usable, and the host libraries lavapipe or Iridium lack
  (LLVM 20, libdrm, xcb, wayland-client; LLVM 19). It never fails the selftest.
- MEASURED on a test box, 2026-11 (M): LocalSend first present 9–13 s after `up` (23 runs), Habo 12–17 s, Open Food Facts 12–16 s, 0 faults;
  Wikipedia, Ice Cubes and DuckDuckGo ready with the variant on.
