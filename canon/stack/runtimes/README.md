# Runtime descriptors

One JSON document per iOS simulator runtime. It is the canonical source for the runtime's
version, build, SDK, paths, dyld-cache layout, daemon/view-service expectations and patch
anchors. Porting to a new iOS release should be: add a descriptor, run the scanner, fix the
anchors it names.

| File | What it is |
|---|---|
| `ios-26.5-23F77.json` | iOS 26.5 (23F77) arm64 — matches the current pins exactly |
| `runtime_descriptor.py` | loader/validator; falls back to `canon/stack/tools/frostline_setup.BUILDS` when no descriptor exists |
| `runtime_anchor_scan.py` | `verify` (schema + anchors vs Mach-O images) and `audit` (version/offset drift) |
| `version-audit-baseline.json` | the measured drift baseline the audit ratchets against |

```sh
python3 canon/stack/runtimes/runtime_descriptor.py show --flat
python3 canon/stack/runtimes/runtime_anchor_scan.py verify
python3 canon/stack/runtimes/runtime_anchor_scan.py audit
```

`verify` reports anchors `unverified` when no `--image LIB=PATH` is supplied; it never turns a
missing image into a pass. On a lab box, pass the genuine frameworks:

```sh
python3 canon/stack/runtimes/runtime_anchor_scan.py verify \
  --image 'UIKitCore.framework/UIKitCore=/run/ios-linux-lab-1000/frostline-state/runtimes/ios-26.5-23F77-arm64/RuntimeRoot/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore'
```

The descriptor stores `cache_key` (`ios-26.5-23F77-arm64`) but no absolute machine path. The
runtime *identity* key is the file stem (`ios-26.5-23F77`); the setup-key spelling is accepted
as an alias.

`audit` fails on a new hard-coded `26.5` / `23F77` / raw `0x…` in production code and on a
changed set of such lines. Regenerate the baseline only when a change is intended:

```sh
python3 canon/stack/runtimes/runtime_anchor_scan.py audit --write
```

Design and migration plan: `a private note` (private tree).

Use `verify --require-verified` with one `--image LIB=PATH` per library to require binary evidence for every anchor.
Pattern sites must be aligned inside Mach-O text and cross-check the named symbol when present (`site_position: "entry"` by default, or `"interior"` with optional `symbol_offset` for in-function sites). Offset-only sites use a pinned image identity or Objective-C class/category metadata (requiring owner class and `-`/`+` method kind; images lacking class metadata report `unverified`). With no images supplied, `verify` performs the source and descriptor checks and reports binary sites as unverified.

The audit covers `.py`, `.m`, `.c`, `.h`, `.mm`, `.sh` and `.S` under `canon/stack`, `canon/darling` and `runtime`, and runs against the real checkout in the private `canon/stack/runtimes` suite (`canon/ci/suites.json`).
The offset audit tracks hexadecimal literals of five digits or more. The descriptor excludes fixtures, tests, generated receipts and other paths listed in its audit settings. Other extensions
and paths such as `canon/valtools` are outside the audit.
