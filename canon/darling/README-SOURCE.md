# Frostline: corresponding source for its Darling core

A Frostline kit ships seven binaries built from a modified Darling (https://www.darlinghq.org), in `core/artifacts/`:
`darlingserver`, `mldr`, `libsystem_kernel.dylib`, `libsystem_kernel_firstpass.dylib`, `libsystem_platform.dylib`,
`libsystem_pthread.dylib` and `dyld`. This archive is their source and the scripts that build them. `SOURCE.json` names
the commits it holds and the order the series is applied in.

## How this kit's core was built

The kit's core is built by `build/core_public.py`, run from the Frostline source release this kit was made from (its
`canon/darling/` holds the same files as `build/` here, and the rest of that tree holds the inputs the scripts read):

1. The base. `build/base_replay.py` rebuilds the Darling base from upstream: the fork pinned in the Frostline source's
   `runtime/arm-bootstrap/inputs.lock.json` (kkHAIKE/darling commit b91f0948, the base of darlinghq/darling PR #1753),
   with its submodules at the commits that fork records, then the 132 base patches of `runtime/arm-bootstrap`,
   `runtime/arm-hello` and `runtime/arm-workqueue` (each pinned by sha256 in that folder's inputs list) and
   `build/base-o2-overrides.diff`. Its `src/external/xnu`, `src/external/darlingserver` and `src/external/libkqueue` must
   then form the tree `build/base.json` names (`canon_darling_base_tree`); the replay refuses any other.
2. The series. `build/series/` holds every change on top of that base, one patch per change. They are applied in the
   order `SOURCE.json` lists in `series_order` (the seed order in the Frostline source's `canon/stack/core.json`, then the
   rest by name). A patch in `build/series/` that the order leaves out is superseded by a later one
   (`build/superseded.json`) and is not applied. `build/series-at.json` is the release's record of
   the series: the digest of every series file and of the files that fix the order.
3. The build. Two CMake builds of the Darling tree (`core_public.py build`): `dyld` from the base, and `darlingserver`,
   `mldr`, `libsystem_kernel.dylib`, `libsystem_kernel_firstpass.dylib`, `libsystem_platform.dylib` and
   `libsystem_pthread.dylib` from the base with the series applied. `libsystem_kernel.dylib` is then relinked against that
   `libsystem_platform.dylib` and the iOS simulator runtime's `libSystem.B.dylib` (the user's own runtime: no Apple file is
   in this archive or in the kit). The toolchain and the host packages are pinned in the same `inputs.lock.json`.
4. The record. `core_public.py record` runs the guest probes and the darlingserver safety test on the seven files and
   writes the kit's `core/core.json`, which names the series digest (`build/core_record.py` writes the records;
   `build/tpidrro_rows.py` checks the table that ties `libsystem_kernel.dylib` to the `libsystem_pthread.dylib` built here).

Each release builds the core twice by these steps, in two folders and with different numbers of jobs, and is refused when
the two differ in any exported or imported symbol. It is also compared with the core of the release before: every symbol
that came or went is named with its reason in the Frostline source's `canon/darling/core-changes.json`. The kit carries
the result (`core_check` in `stack/core.json`).

An earlier, non-CMake builder of the same seven files is `build/build_canon3.py`. It needs folders of an old build
machine, and no release uses it.

No artifact of this kit is built from an earlier "o2" build tree; the name survives only in
`build/base-o2-overrides.diff`, the base's own source delta.

## What is in this archive

- `darling/`: the Darling tree with the series applied (`git archive` of the commit `SOURCE.json` names as
  `darling_commit`; its first commit, `darling_base_commit`, is the base, tree `darling_base_tree`, the one
  `build/base.json` names). It holds `src/external/xnu`,
  `src/external/darlingserver` and `src/external/libkqueue` whole (the sources of `darlingserver` and
  `libsystem_kernel.dylib` and its firstpass), and the files of `src/startup` and `src/external/libpthread` the series adds
  or changes.
- `darling-compiled/`: the other trees the seven files were compiled from, copied from this kit's own build as built
  (step 3), with nothing left out but `.git`:
  - `darling-compiled/base/src/external/dyld`: the base build's dyld tree, the source of `dyld`;
  - `darling-compiled/canon/src/external/libplatform`: the source of `libsystem_platform.dylib`;
  - `darling-compiled/canon/src/external/libpthread`: the source of `libsystem_pthread.dylib`;
  - `darling-compiled/canon/src/startup`: the source of `mldr`.

  `base/` is the base build's tree and `canon/` the tree with the series applied (step 3 builds `dyld` from the first and
  the rest from the second).
- The build also reads the other submodules of the Darling tree, for their headers and CMake files. Those are not in this
  archive: they are unmodified upstream Darling, at the commits the pinned fork (step 1) records for them.
- `build/series/`: the series (step 2).
- `build/core_public.py`, `build/base_replay.py`, `build/core_record.py`, `build/tpidrro_rows.py`: the scripts that
  rebuild the base and compose, build and record the core (steps 1 to 4).
- `build/base.json`, `build/base-o2-overrides.diff`, `build/superseded.json`, `build/series-at.json`: the records and the
  delta those scripts read (steps 1 and 2).
- `build/build_canon3.py`: the earlier builder (see above).
- `build/darling_series.py`: the registry of the series (what each change does, why, and its evidence).
- `build/export_split.sh`: how a Darling tree's commits are written out as series patches.

## Licences

Each file's own header is authoritative.
- Darling's own code (`darlingserver`, `mldr`, the emulation layer): GNU General Public License version 3.
- `src/external/xnu` and `src/external/libpthread`: Apple Public Source License 2.0 (`APPLE_LICENSE` in xnu).
- `src/external/darlingserver/duct-tape/xnu`: Apple Public Source License 2.0 (`APPLE_LICENSE`).
- `src/external/libkqueue`: the ISC-style licence in its `LICENSE`.
- `dyld`, `libplatform`: Apple Public Source License 2.0, with Darling's changes under GPL-3.0 where their headers say so.

The rest of a Frostline kit is described in its `LICENSE` and `THIRD-PARTY-NOTICES`.
