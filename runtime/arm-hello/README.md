# Linux ARM: run an iOS-simulator pthread hello under Darling

This component executes one C fixture, built on Linux for arm64 iOS
simulator, on the Linux ARM box: Darling's `mldr` and host `dyld` start the
process unprivileged, the host dyld hands over to Apple's `dyld_sim`, and
`dyld_sim` loads the pinned iOS 26.5 (23F77) runtime closure. The fixture
creates and joins one pthread whose worker returns 42 and prints a marker
carrying a nonce chosen for that execution.

Scope is libc/pthread loader bring-up. The fixture calls no Foundation, XPC,
graphics or UI API. The runtime's own load graph is larger than libSystem:
`libdispatch` upward-links `libobjc`, which loads `libswiftCore`, which loads
`Foundation` and `CoreFoundation`, and from there about 490 images load, so
`dyld_sim` binds and initializes those frameworks for any program that links
libSystem. Nothing here changes them.

Private state lives in `/home/user/work/ios-linux-lab/arm-hello/` on the
ARM box: `src/`, `build/`, `runs/` (build records), `exec/` (executions),
`tool/` (Git checkouts) and `logs/`. `cache/` and `toolchain/` are symlinks to
arm-bootstrap's, which are only read.

## Build

`hello_build.py --label L` builds the six core targets from a fresh clone of
the pinned fork. It runs arm-bootstrap's `core_build.py` (unchanged; its hash
is pinned in `hello.lock.json`) with its private directory redirected here:
`source --patched` applies arm-bootstrap's two build patches, then this
component's `patches/` are applied in order, each pinned by hash with the
measured failure it answers, then `configure`, `build` and `inspect`. Every
label is new; a retry uses a new label.

| Patch | Measured failure | Change |
|---|---|---|
| 0001 darlingserver | `darlingserver needs to start as root`; unprivileged user namespaces are blocked (`uid_map: Operation not permitted`) | `--unprivileged-prefix` mode: no mounts, namespaces or launchd; refuses root |
| 0002 mldr | server cannot write into mldr (`Operation not permitted`, Yama ptrace scope 1) | `prctl(PR_SET_PTRACER, ANY)` where mldr called `ptrace()` by mistake |
| 0003 mldr | `Cannot open : No such file or directory`: no vchroot for a process with no Darling parent | `__mldr_vchroot`: what upstream's vchroot helper does, done in mldr |
| 0004 xnu emulation | `dyld_sim fcntl(F_ADDFILESIGS_FOR_DYLD_SIM) failed with errno=22` | the end offset XNU returns (codeLimit rounded to the hash page); no signature is enforced |
| 0005 xnu libsyscall | `Symbol not found: _mach_eventlink_associate` (libdispatch) | `voucher_mach_msg_clear` with the upstream body; 23 imports this fork cannot implement abort, naming themselves, if called |
| 0006 libplatform | (same) | `_platform_memcmp_zero_aligned8` from libplatform-375 |
| 0007 libpthread | (same) | `pthread_yield_np`, `pthread_install_workgroup_functions_np`, `_pthread_workqueue_add_cooperativethreads` from libpthread-539 |

```sh
python3 -I hello_build.py --label L
```

## Run

```sh
python3 -I hello.py run --build-label L
```

`hello.py` refuses before executing anything unless the checkout is clean,
the reused arm-bootstrap and native-build files are the pinned ones, build L
is a complete build of exactly this lock's patches with unchanged artifacts,
the runtime closure re-verifies against its pinned receipt, and the native
compiler lane's trees match native-build's pins. It then compiles and links
`fixtures/hello.c` fresh (and a mutant whose worker returns 43) with that
lane.

Each execution gets its own directory with a fresh prefix holding only the
host dyld, the three host libraries and one fixture, its own darlingserver
and a fresh nonce, under CPUs 2-3, a 12 GiB address-space limit, nice 10
and a deadline. Observed executions pause twice: while the worker thread runs
(the Linux task list is recorded) and after main printed its marker and the
images dyld reports (`/proc/<pid>/maps` is recorded). Each mapped runtime
file is hashed against the receipt manifest, each mapped prefix file against
build L or the fixture, and each image dyld reports is bound to its file by
path, LC_UUID and a mapping at its header address.

Executions: two acceptance runs, the mutant (must exit 1 printing 43, and
its worker's code must differ in that immediate), and controls that must
fail without a marker: no `DYLD_ROOT_PATH`, a prefix without
`libsystem_pthread.dylib`, and the fixture relabelled as macOS (also refused
by the preflight). A marker is accepted only with its own execution's nonce.
`result.json` lists every check; the exit status is 0 only when all hold.

Synthetic tests: `python3 -I tests/test_hello.py`.
