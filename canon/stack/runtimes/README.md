# Runtime descriptors

One JSON document per iOS simulator runtime. It is the canonical source for the runtime's
version, build, SDK, paths, dyld-cache layout, daemon/view-service expectations and patch
anchors. Porting to a new iOS release should be: add a descriptor, run the scanner, fix the
anchors it names.

| File | What it is |
|---|---|
| `ios-26.5-23F77.json` | iOS 26.5 (23F77) arm64, the default (`"default": true`, status complete) |
| `ios-27.2-24B8117.json` | iOS 27.2 (24B8117) arm64, status opt-in (`frostline setup --runtime 27.2`): setup and additions pins measured on a test box (#1232, #1220); its patch anchors are where the scanner found them, or found by hand in its library cache |
| `ios-27.2-duo-24B91016s.json` | the iOS 27.2 (24B91016s) of the iPhone Duo, status opt-in (`frostline setup --runtime 27.2-duo`) |
| `runtime_descriptor.py` | loader/validator (schema 1 and 2); generates `frostline_setup.BUILDS`, `base_layer.MANIFESTS`, `additions.RUNTIME_PINS`; no fallback |
| `runtime_census.py` | census of runtime facts still written by hand in the tree, classified data / derivable / behaviour |
| `runtime_anchor_scan.py` | `verify` (schema + anchors vs Mach-O images), `resolve` (find sites in a new image), `emit-c` (the C anchor tables) and `audit` (version/offset drift) |
| `cached_images.py`, `cached/BUILD.json` | where a build that has its frameworks only in Apple's library cache (iOS 27.2) has the methods DisplayHost checks; `emit-c` writes them into `runtime/arm-genuine-ca/cached_images.h` |
| `version-audit-baseline.json` | the measured drift baseline the audit ratchets against |

```sh
python3 canon/stack/runtimes/runtime_descriptor.py show --flat
python3 canon/stack/runtimes/runtime_anchor_scan.py verify
python3 canon/stack/runtimes/runtime_anchor_scan.py audit
```

`verify` reports anchors `unverified` when no `--image LIB=PATH` is supplied; it never turns a
missing image into a pass. Pass the genuine frameworks of a set-up runtime, whose folder is `RUNTIMEROOT` here:

```sh
python3 canon/stack/runtimes/runtime_anchor_scan.py verify \
  --image 'UIKitCore.framework/UIKitCore=RUNTIMEROOT/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore'
```

The descriptor stores `cache_key` (`ios-26.5-23F77-arm64`) but no absolute machine path. The
runtime *identity* key is the file stem (`ios-26.5-23F77`); the setup-key spelling is accepted
as an alias.

`audit` fails on a new hard-coded `26.5` / `23F77` / raw `0x…` in production code and on a
changed set of such lines. Regenerate the baseline only when a change is intended:

```sh
python3 canon/stack/runtimes/runtime_anchor_scan.py audit --write
```

## DisplayHost's checks on a build without framework files (`cached_images.py`)

DisplayHost checks each of Apple's methods before it calls or hooks it: the offset the source names, in a framework whose file has a
pinned sha256. The numbers in the sources are the default runtime's. A build whose frameworks exist only in Apple's library cache has
a file `cached/BUILD.json` instead: per framework its UUID, the file it stands for, and per method the offset there. A method without a
row is refused.

This holds less than the default runtime's pin of the whole file: the name and the place of a method, not what it does. `scan` takes any
method of the same name. So before a new build gets rows, a person compares what each method does in both builds, above all QuartzCore's
C functions; the same first bytes prove little (three methods of 27.2 begin with the same 32). The default build gets no rows, because
its files are pinned, and one UUID never has two tables: `emit-c` refuses both, and a check written in a form that the tool does not know.

After a change to a check, or for a new build (on a machine that has both runtimes):

```sh
python3 canon/stack/runtimes/cached_images.py scan 24B8117 --default-root ROOT_26_5 --cache ROOT_27_2/System/Library/Caches/com.apple.dyld
python3 canon/stack/runtimes/cached_images.py emit-c --write
```

## Patch anchors in C (`resolve`, `emit-c`)

The injected C does not carry anchor values by hand. An anchor with `"c": {"file": "runtime/…", "name": "x"}` has a
GENERATED block in that file (between the `BEGIN/END GENERATED runtime anchors` markers) holding one row per runtime:
the image's LC_UUID, the site's offset from the image header, and the words (or the SHA-256 of N bytes) the code must
find there. The code picks its row with `FL_ANCHOR(x, header)` from the image it actually loaded; no row means this
runtime has no measured site, and the code refuses exactly as it does on a byte mismatch. `"const": true` also emits
`fl_anchor_x_<build>` for a compile-time DH_CACHE_* declaration. A C anchor needs `uuid` and `offset_hint`.

```sh
python3 canon/stack/runtimes/runtime_anchor_scan.py emit-c --check    # CI drift test: blocks == descriptors
python3 canon/stack/runtimes/runtime_anchor_scan.py emit-c --write    # after a descriptor change
# a new runtime: start from the default's anchors; files via --image, cache-only images via --cache-dir
python3 canon/stack/runtimes/runtime_anchor_scan.py resolve --key ios-X-B --anchors-from ios-26.5-23F77 \
  --image GLEngine=…/GLEngine --cache-dir …/RuntimeRoot/System/Library/Caches/com.apple.dyld [--write]
```

`resolve` finds each site from its symbol (plus `symbol_offset` for an interior site; when the words there differ, the
one hit of the pattern inside that function) or from the one aligned text hit of its pattern, never from its hint; the
pin (words or SHA-256) must hold at the site found. An interior site with no pin is never carried to another build: the
code before it may have moved. On the image an anchor was measured on it may keep the hint by identity (data sites with
no symbol). Anything else is reported `HUMAN` with the reason (a prologue pattern can be ambiguous). An image that exists
only in Apple's prebuilt cache is read with its own symbol table, static functions and ObjC methods included; a cache
built with those stripped has exported names only, and the reason says so.

`--write` puts the rows found into the descriptor, without a C consumer when they are new. With a row the patch behind it acts,
and most patches count on more of a build than the site: a field's place, a register, a second site. Read the patch against the
new build, then add `"c"` by hand as the default has it, and run `emit-c --write`. A later scan keeps `c`, the notes and every
row that it does not find.

Use `verify --require-verified` with one `--image LIB=PATH` per library to require binary evidence for every anchor.
Pattern sites must be aligned inside Mach-O text and cross-check the named symbol when present (`site_position: "entry"` by default, or `"interior"` with optional `symbol_offset` for in-function sites). Offset-only sites use a pinned image identity or Objective-C class/category metadata (requiring owner class and `-`/`+` method kind; images lacking class metadata report `unverified`). With no images supplied, `verify` performs the source and descriptor checks and reports binary sites as unverified.

The audit covers `.py`, `.m`, `.c`, `.h`, `.mm`, `.sh` and `.S` under `canon/stack`, `canon/darling` and `runtime`, and runs against the real checkout in the `canon/stack/runtimes` suite, on every pull request.
A change that adds or edits such a line renews the baseline, once each new number is known to be right: `python3 canon/stack/runtimes/runtime_anchor_scan.py audit --write`.
The offset audit tracks hexadecimal literals of five digits or more. The descriptor excludes fixtures, tests, generated receipts and other paths listed in its audit settings. Other extensions
and paths such as `canon/valtools` are outside the audit.

`dyld_cache.mode` says where a launch gets its libraries: `optional` (26.5: files, and a cache Frostline builds from them), or `required`
(27.2: they exist only in the cache the runtime brings, `dyld_cache.uuid`; a launch without that cache is refused). `required` and the
capability `libdyld_in_prebuilt_cache_only` must agree, and `own_cache()` is what a caller asks.

`pins.font` (optional, `relative`, `sha256`, `size` of `SFUI.ttf`) says that a runtime brings every file of Apple's itself. Such a runtime
needs only Frostline's own files from the kit, and no list of its own in the repository: `own_lists` in `canon/stack/tools/frostline_runtimes.py`
makes its two launch inputs, `font` and `additions-glass`, from the default runtime's list and this descriptor. `frostline setup --runtime` derives
them and the launch asks for the same two digests. Nothing is composed for it (`runtime`, `runtime-transfer`): its sealed layer is the whole
runtime. A new build of our libraries is therefore pinned once, in `canon/stack/derive-spec`. The XCTest files that `frostline test`
needs are Xcode's, the same on every iOS: derive takes those that the default runtime was given, so `--xctest-platform` goes to the default
runtime and is refused with this key.

`pins.files_in_view` (optional, a list of `relative`, `sha256`, `size`) names files of the runtime that a launch's view of it holds itself,
not as a link into the runtime. Both builds of 27.2 have one: their font parser takes `PingFangUI.ttc` only when the file's real path lies
under the simulator's root; as a link it was turned down, and every Chinese and Japanese character was an empty box.

Schema 2 adds `default`, `status` (`complete` needs patch anchors; `opt-in` is set up and derived only on request
(`setup --runtime`), then has a first start of its own, pins its fingerprint and is never the default; `partial` is set up only on request, as data only), `pins`
(`base_layer.full_manifest_sha256`, `additions` receipt chain and trampolines file) and `capabilities` (named behavioural
differences: `value`, `evidence` starting MEASURED/INFERRED/SCANNED, and a `probe` the scanner can evaluate). Consumers:
`canon/stack/tools/frostline_setup.py` (BUILDS, DEFAULT_KEY, OFFERED), `canon/stack/tools/frostline_runtimes.py` (default
key and label for derive, doctor, home screen), `runtime/ui-runtime-inputs/runtime_pins.py` (base layer, additions,
resource view, TextInputUI). The kit ships the descriptors and the loader as `stack/runtimes/` (make_kit412.py).
`tests/test_descriptor_matches_b8.py` holds B8's literal values and fails if a consumer or a descriptor drifts.

```sh
python3 canon/stack/runtimes/runtime_census.py --markdown census.md   # where runtime facts are still hand-written
```
