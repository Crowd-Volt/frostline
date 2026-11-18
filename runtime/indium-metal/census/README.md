# Shader census (lab 3 v137)

Finds Metal-layer gaps by class, not one app at a time. Every Metal shader the apps on our boxes ship or compile at run time
goes through the steps the layer takes, and the failures are ranked by signature (which apps, how many shaders).

| file | what |
|---|---|
| `shadercorpus.py` | `inventory` (on a corpus box), `pack`/`ingest` (blob copy by sha256), `pull` (all boxes), `run` (the census box), `report` |
| `shcensus.cpp` | host tool on the Indium/Iridium host build: `translate` (Iridium, one function at a time) and `pipeline` (Indium pipeline on lavapipe) |
| `flcensus_helper.metal` | the partner stage for a lone vertex or fragment function |
| `nightly.sh` | pull, run, report, copy the report; one status line per step, last line `CENSUS DONE` or `CENSUS FAILED step=` |

## What counts as a shader

- **Shipped:** every `*.metallib` inside an `.app` bundle (app, frameworks, resource bundles, plug-ins).
- **Compiled at run time, from the binary:** NUL-terminated strings around `metal_stdlib` in the app's Mach-O files that hold an
  entry point (`vertex`/`fragment`/`kernel ... name(`). Fragments that apps compose at run time (MapLibre) are counted, not run.
- **Compiled at run time, as seen:** the layer's flmsl caches (`$FROSTLINE_STATE/tmp/flmsl-*`: compiled libraries, and the source
  beside every failure) and the pass log's source dumps (`*.src-<hash>.metal`). These have no app name (`runtime:<box>`).
- Pass logs (`*passlog*.txt`) give the vertex and pixel formats used at run time for the coverage table.

## Steps per function

1. `compile` (MSL source only): `flmslc.py compile`, the layer's own run-time compiler.
2. `translate`: Iridium translates the one function (`shcensus translate`), as the layer does for large libraries.
3. `spirv-val --target-env vulkan1.3` (lavapipe's API level; `FLSHC_SPIRV_ENV` overrides).
4. `pipeline`: an Indium pipeline on lavapipe (`shcensus pipeline`). A kernel alone; a vertex function with the helper fragment and
   a vertex descriptor that gives each input its natural format; a fragment function with the helper vertex function and one colour
   attachment per output (RGBA8Unorm for float, RGBA32Sint/Uint for integers), plus Depth32Float when it writes depth.

A crash or a timeout in steps 2 or 4 is recorded against the function that was running, and the tool restarts after it.
Results are cached per (shader sha256, toolchain receipt): a toolchain change re-runs everything; a new app runs only its shaders.
Function constants are left unset (as Metal does for constants not given), so a shader that needs a constant to be valid may
fail here and not in the app; the report shows it under its own signature.

## Coverage table

`report --indium-src` adds: per `MTLVertexFormat`, `MTLPixelFormat` and `MTLTextureType` value, whether Indium maps it to Vulkan
(Indium's public enums mirror Metal's value for value), which apps used it at run time (pass logs only), and per MSL texture
type whether Iridium names it and which corpus apps' shaders take one as an argument.

## Setup on the census box (once per toolchain)

```sh
I=<Indium tree with indium-patches applied>; B=<its host CMake build with libindium.so>; M=runtime/indium-metal/msl
clang++-19 -std=c++17 -O1 -I$I/include -I$I/private-include $(llvm-config-19 --cxxflags | tr ' ' '\n' | grep '^-I') \
  shcensus.cpp $I/src/iridium/cache.cpp -o shcensus -L$B -lindium -liridium -Wl,-rpath,$B -lpthread
clang++-19 -shared -fPIC -O2 $(llvm-config-19 --cxxflags) $M/flmsl-plugin.cpp -o flmsl-plugin.so
FLMSL_PLUGIN=$PWD/flmsl-plugin.so python3 -B $M/flmslc.py compile flcensus_helper.metal helper.metallib
```

Needs `spirv-val`, lavapipe (`/usr/share/vulkan/icd.d/lvp_icd.json`, `--icd` to change) and the flmslc tools (clang-19, llvm-19).

## Boxes

`pull --config BOXES.json`: `[{"name": "lab4", "ssh": ["ssh", "<host>"], "roots": ["/var/tmp/apps", "~/state/tmp"],
"budget_s": 600, "same_as_store": false}]`. The inventory reads only (it writes the MSL strings it cuts out to
`~/.cache/flshc/msl/`), runs under `nice -n 19 ionice -c3`, prunes `node_modules`, `.git`, runtime roots and views, and stops
walking at `budget_s`. Keep the roots narrow on a box with a slow disk. The config is not in the repo (it names machines).

## Nightly

```cron
40 3 * * * CENSUS_BOXES=... CENSUS_STORE_SSH='ssh <census box>' CENSUS_STORE=... CENSUS_WORK=... CENSUS_FLMSLC=... \
  CENSUS_INDIUM_SRC=... CENSUS_INDIUM_BUILD=... CENSUS_REPORT=.../CENSUS-shaders.md bash nightly.sh >> census-nightly.log 2>&1
```

The run has a 1,500 s budget (`run --budget-s`); what is left runs the next night. Wall time is in the report header.
