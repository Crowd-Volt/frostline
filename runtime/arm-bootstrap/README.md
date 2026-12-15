# Linux ARM bootstrap: core host build and static gate

This component builds the Darling ARM64 fork's core host pieces on the Linux
ARM box and checks the acquired iOS 26.5 arm64 runtime statically. It never
executes an iOS or Darwin binary. A successful core build means the code
compiled and linked; it says nothing about running Apple code.

Every step works in the folder `ARM_BOOTSTRAP_PRIVATE` names (`fork/`,
`src/`, `cache/`, `toolchain/`, `deps/`, `build/`, `runs/`). There is no default:
without it every step refuses. Everything in it is fetched by the pins in
`inputs.lock.json`. The lock pins what the fork is (URL, commit, tree), never
where a clone of it lives. `source` clones from `--fork`, or from the work
folder's `fork/` (`canon/darling/base_replay.py fetch` puts it there), and
reads it only through `git clone --no-local`.

## Core build

`inputs.lock.json` pins the fork (b91f0948, tree 149df6c3) and a private
Swift 6.3.3 toolchain (Clang 21). It names the 46 top-level submodules the
core build reads (`submodules_required`, MEASURED from a full core build's
ninja graph and confirmed by a build from a cache holding only those; the base
replay alone needs 5 of them): `source` refuses a cache without one of them,
checks every fetched submodule out at its gitlink, and refuses a checkout at a
path no gitlink names (an extra or a moved submodule). That last check is a
layout sanity check, not an integrity one: it sees checkouts with a `.git`
entry and does not follow symlinks, and nothing outside the gitlinks is read. It also lists
Boost packages for `src/buildtools/Rez`, but the measured baseline configured
without them: `COMPONENTS=core` does not configure Rez, so `deps` and
`--with-deps` are not part of the core build.

The unmodified baseline is built first. Fixes live in `patches/`, are pinned
by hash in `inputs.lock.json`, and are applied only to a fresh source label
created with `source --patched`; each states the failing build record it
answers and the source it was checked against.

The lab cache holds 135 of the 149 top-level submodules; a public clone made
with `canon/darling/base_replay.py fetch --all` holds all 149 (the fork hosts
31, the rest come from darlinghq). Neither holds the 11 nested ones
(submodules of submodules). Only nested commits a core build needs are pinned
in `nested_submodules`, with the failing record that showed the need. `nested`
fetches each pinned commit by id into its own private bare mirror under
`cache/nested/` and checks it is that commit object; `source` then checks the
nested gitlink in the checked-out parent against the pin before cloning from
the mirror. The other nested gitlinks stay absent and are recorded.
`swift-corelibs-foundation` is fetched from darlinghq upstream because the
fork's relative URL points under github.com/kkHAIKE, where no public copy
exists; the commit id is what binds it to the pinned tree.

```sh
python3 core_build.py nested
python3 core_build.py source --label L [--patched]
python3 core_build.py toolchain
python3 core_build.py deps
python3 core_build.py configure --label L [--with-deps]
python3 core_build.py build --label L
python3 core_build.py inspect --label L
```

`deps` downloads each pinned package with `apt-get download`; when the archive
has superseded the pinned version, it takes the file of that exact name from
Launchpad (`https://launchpad.net/ubuntu/+archive/primary/+files/`) and
refuses it unless its sha256 is the pin. `configure` needs `cmake`, `ninja`,
`bison` and `flex` on the host (Ubuntu: `apt install cmake ninja-build bison
flex`) and names any that is missing before cmake runs.

Configure uses `COMPONENTS=core`, arm64 only, no Metal, no Python 2 bytecode
and no ccache. Builds run under `taskset -c 2,3`, `ninja -j2` and a 12 GiB
address-space limit. Each step writes `runs/<label>/<step>.json` with the
exact commands, raw exit statuses, durations, log hashes and first errors.
`configure` and `build` each write one log per invocation, created
exclusively, and refuse a label that already has that step's log or record
(including the older `build-<time>.json` records) before running anything, so
an earlier run's output is never appended to or read as a new result; a retry
uses a fresh label. Within one build invocation every target appends to its
log. The command exits nonzero when any command status is nonzero, including
a negative status from a signal.

## Load closure

`closure.py` computes the dyld_sim + libSystem load closure inside a runtime
root by reading Mach-O load commands only. It resolves every path component
itself, follows relative symlinks only inside the root, reports absolute
symlinks and escapes instead of following them, and accepts a missing
dependency only when it is declared with `--host-provided`. It writes two
tiers: the libSystem layer (no upward edges; not launchable alone) and the
full launch closure (every edge kind, as dyld_sim loads it).

## Static gate

`static_gate.py` runs on Linux against a verified extraction of the closure
subset (`verify_extract.py extract`). It reads files only and writes a new
output directory:

- the closure re-derived from the extracted tree with `closure.py`, compared
  with the Mac's `closure.json` (images, hashes, edges, symlink chains,
  problems), each image's dylib list cross-checked with LLVM's Mach-O parser
  (`llvm-objdump --macho --dylibs-used`), and, with `--full-transfer`, every
  image and link bound to the full acquisition's manifest and every missing
  path confirmed absent from the whole runtime;
- per-image validation: arm64 subtype 0, platform 7 (iossimulator), file
  type, install name, segment layout, signature and encryption commands;
- the host ABI surface: each import resolved through two-level re-export
  chains, keeping the name each library is consulted under, because an
  export-trie re-export can rename a symbol (libsystem_c re-exports `_memcpy`
  as `__platform_memmove`). A trie entry is decisive, as in dyld; a host
  library reached by searching re-exports is a candidate only. `required`
  entries can only come from the three host libraries and list the imported
  name, every (host, name) candidate and an example chain;
  `host_or_closure` entries bind to the host only if it exports that name.
  With `--host-build`, coverage checks each candidate's name against the
  built library's exports;
- instruction words: MRS/MSR, PSTATE MSR, SYS and exception words in code
  sections, marked when inside LC_DATA_IN_CODE, placed in their function,
  given a disassembly window and, for TPIDRRO_EL0/TPIDR_EL0 reads, a pattern
  class from the instructions that use the result;
- one LLVM disassembly pass per image: x18/w18 operands, commpage-range
  constants and undecodable words (Apple AMX encodings named);
- dyld_sim's gSyscallHelpers slot loads, calls and version comparisons,
  named from the fork's `dyldSyscallInterface.h`, and commpage reads named
  from the fork's `osfmk/arm/cpu_capabilities.h`;
- instructions from extensions the host CPU may lack (MTE, MOPS, HBC, CSSC
  and others), each classed as code, likely data or after an unconditional
  branch, with the host's `/proc/cpuinfo` flag;
- absolute path strings resolved in the subset and the full runtime, and
  dlopen-family importers.

Classes and counts are static evidence; `not_established` in the output lists
what they do not show. Qualification is the default: it needs `--closure`,
`--full-transfer` and `--full-receipt-sha256`, and before any analysis it
refuses an extraction record that is not a complete, passing, receipt-pinned
extraction of `--tree`, or a `closure.json` that is not an extra, with these
exact bytes, of the extracted receipt beside it (itself a subset of the pinned
full acquisition). It exits 0 only when every integrity check is exactly true;
a check that did not run never counts as passed. `--analysis-only` accepts
partial inputs and is never qualified (exit 2, or 1 when a check fails).
Findings do not set the exit status. Synthetic tests:
`python3 -I tests/test_static_gate.py` and `tests/test_core_build_logs.py`.

```sh
taskset -c 2,3 prlimit --as=12884901888 -- nice -n 10 python3 -I static_gate.py \
  --tree EXTRACT/simruntime --extraction EXTRACT/extraction.json \
  --closure SUBSET_TRANSFER/closure.json \
  --full-transfer FULL_TRANSFER --full-receipt-sha256 FULL_RECEIPT_SHA256 \
  --helpers-header SRC/src/external/dyld/src/dyldSyscallInterface.h \
  --commpage-header SRC/src/external/xnu/osfmk/arm/cpu_capabilities.h \
  --host-build BUILD/src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib \
  --host-build BUILD/src/external/libplatform/libsystem_platform.dylib \
  --host-build BUILD/src/external/libpthread/src/libsystem_pthread.dylib \
  --objdump TOOLCHAIN/usr/bin/llvm-objdump --out NEW_DIR
```

## Mac-off replay

`controller.py` replays the Linux side from a controller host such as
the controller host, from a clean Git checkout, with the Mac off. It sends the
checkout's commit to the ARM box as a Git bundle (fresh `tool/<commit>`
checkout), then over SSH with agent forwarding off it re-verifies the
extracted subset against its pinned receipt, builds the core targets from a
fresh source label, inspects them and runs the static gate with the fresh
host libraries. `replay.json` holds the lab paths (the work folder and the
fork clone, passed to `core_build.py` explicitly) and receipt pins. The run
record (every remote command, exit status, output tail) and the small JSON
results are written to a new local directory.

```sh
python3 runtime/arm-bootstrap/controller.py --config runtime/arm-bootstrap/replay.json --out NEW_DIR --arm-host HOST
```
