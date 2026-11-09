# indium-metal: an app-scoped Metal device over Indium and lavapipe (lab 3 v41, L3-0246)

**Opt-in, lab token.** `libFrostlineIndiumMetal.dylib` gives an app's own images (not `/System`, not `/usr/lib`) a working
`MTLDevice` when the simulator driver yields none. Apple's `Metal.framework` stays loaded and keeps serving the runtime. It is
the option B chosen in lab 3 v40 (`apps/wave1/_lab3-xctest/v40/METAL-OPTIONS.md` on the mirror) and succeeds 0235's CPU
prototype (`runtime/ui-runtime-inputs/guards/soft_metal.m`). **M** = MEASURED, **I** = INFERRED.

## Status (lab 3 v41, M)

- **LocalSend (Flutter 3.47.9, Impeller):** the first screen renders completely through this layer with 0 faults. Against the
  Mac reference at 402×874, MAE is 0.00 on the background, 0.79 on the tab bar and 3.88 on the button.
- **Impeller shaders:** 64/65 translate and validate with `spirv-val`. The one left is framebuffer fetch, which the simulator
  does not use (I).
- **Layer off:** CompatProbe 68, 68; cold-launch loop 20/20.
- **Layer on:** Wikipedia, Ice Cubes and DuckDuckGo all ready, 0 faults.
- **Performance:** command buffers take 7.5–13.6 ms; animating frames take 57–142 ms (CPU bound, I). The in-app 2× against
  native is the session's 4 `app_cpus`.
- The full verdict is `apps/wave1/XCTEST-RESULTS.md` §verdict41 on the mirror.

## Files

| file | what |
|---|---|
| `FLIndiumMetal.mm` | the ObjC layer. Device, queue, command buffer, render/blit/compute encoders, buffer, texture, sampler, depth/stencil, library, function, pipelines and drawable read Apple's descriptor objects through public properties and forward to Indium's C++ API. Unimplemented selectors answer 0/nil and are logged once |
| `fl_elfcalls.c` | resolves Darling's `_elfcalls` for Indium in DARLING mode (lab 3 v40) |
| `build.sh` | builds the one Mach-O for the iOS simulator: Indium + Iridium sources, `fl_elfcalls.c`, `FLIndiumMetal.mm` |
| `indium-patches/` | the upstream Indium series L3-0240…0245; see `UPSTREAM.md` |
| `lab/` | lab 3 tools (Impeller coverage, harness insert runs, first-frame wait, Dart VM-service URI finder) and the native harnesses (`imperf`, `iricov`). They are lab paths, not product code |

## Behaviour the layer must keep (each one fixed a measured failure)

1. **A CAMetalLayer with no device adopts this one.** Flutter relies on the default device, and Apple's QuartzCore resolves
   that to nil here.
2. **Command buffers retain every wrapper their commands reference until they complete,** as Metal's do. Impeller frees
   resources right after commit; without this, lavapipe hit a use-after-free.
3. **A8Unorm is stored as R8 with a (0,0,0,R) view swizzle.** Vulkan has no A8.
4. **`MTLFunctionConstantValues` setters are recorded** (the concrete class is `MTLFunctionConstantValuesInternal`; it has no
   public getters) and passed to `Library::newFunction(name, constants)`, cached per value set.
5. **Indium object creation and submission are serialised.**

## STOPGAPs

- `FlutterMetalLayer` is turned off for this device, so Flutter uses CAMetalLayer. Retire it with IOSurface-backed textures.
- Presentation reads every frame back into a CGImage on a private sublayer.
- `newBufferWithBytesNoCopy` copies once.

## Switches (child environment)

| variable | effect |
|---|---|
| `FROSTLINE_INDIUM_METAL=0` | off |
| `FROSTLINE_INDIUM_METAL_SCOPE=all` | rebind in system images too |
| `FROSTLINE_INDIUM_TRACE=1` | first-call selector trace, pass log, the engine's syslog copied to stderr (capped) |
| `FROSTLINE_INDIUM_SYSLOG=1` | the syslog copy alone |
| `FROSTLINE_INDIUM_KEEP_FML=1` | keep `FlutterMetalLayer` |

## INTEGRATE (for canon)

- **Order:**
  1. `feat(runtime): Indium patch series` (text only);
  2. `feat(runtime): app-scoped Metal layer`;
  3. `chore(runtime): lab tools`.
- **No Darling or core change, and no kit change yet.** Every v41 run used the launcher's existing child insert
  (`FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES`).
- **Ship form (next round):**
  - build with `build.sh` in `make_additions`;
  - `install -m 0755` to `/usr/lib/libFrostlineIndiumMetal.dylib` in the runtime additions, with an origin-map entry and a
    re-receipt;
  - 0235's `--variant softmetal` slot becomes `indiummetal`, opt-in;
  - `setup` checks for host `libvulkan.so.1`, the lavapipe ICD and `libLLVM.so.19.1`.
- **What canon should validate:**
  - CompatProbe and the cold loop with the variant off;
  - with it on: Wikipedia, Ice Cubes, DuckDuckGo and one Flutter app;
  - keep P49's map guard gated.
- **Open:**
  - a Dart VM `ConditionVariable::Notify` abort in 2 of 3 LocalSend runs without the syslog copy (I: Darling psynch);
  - debug-mode Dart takes > 2 min of main-thread CPU before the first frame.
