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
| 0005 xnu libsyscall | `Symbol not found: _mach_eventlink_associate` (libdispatch) | `voucher_mach_msg_clear` with the upstream body; 23 imports this fork cannot implement abort if called, printing `abort_with_payload: reason: <name> is not implemented ...` |
| 0006 libplatform | (same) | `_platform_memcmp_zero_aligned8` from libplatform-375 |
| 0007 libpthread | (same) | `pthread_yield_np`, `pthread_install_workgroup_functions_np`, `_pthread_workqueue_add_cooperativethreads` from libpthread-539 |
| 0008 xnu emulation | SIGSEGV in libsystem_malloc during `__libkernel_init`: `mach_driver_init` called a Darling-only `_libkernel_functions` field, which the runtime's libSystem fills with `malloc_type_malloc` | the `elf_calls` table comes only from mldr's validated `elf_calls=` applep entry; posix_spawn's hooks are unchanged and unexercised |
| 0009 mldr | SIGTRAP at `libsystem_sim_kernel+0xa5c`: the runtime's `_assert_simulator_supported_host` requires a `kern.osrelease` major above 22; Darling answers 20.6.0 | opt-in `__mldr_host_profile=experimental-darwin23`, passed on as one applep entry; any other value is refused |
| 0010 xnu emulation | (same) | with that entry, `kern.osrelease` answers 23.0.0, and libsystem_kernel says so on stderr; nothing else changes |
| 0011 xnu emulation | SIGSEGV in libSystem's initializer: malloc's first `VM_FLAGS_ANYWHERE` allocations were placed with `MAP_FIXED` over `dyld_sim` and `libSystem` (the fork's arm64 below-2^47 arena; host dyld and libsystem_kernel each start their own cursor at `0x500000000`) | the arena is taken with `MAP_FIXED_NOREPLACE`, skipping slots in use, as XNU's ANYWHERE never replaces a mapping |

```sh
python3 -I hello_build.py --label L
```

## Host profiles

Darling reports a Darwin identity over a Linux kernel. Without a profile it
answers `kern.osrelease` with 20.6.0 (`EMULATED_RELEASE`). The iOS 26.5
runtime's minimum-host check (measured in `hello.lock.json` under
`host_profiles.gate`) refuses any major of 22 or below, and traps. The opt-in
`experimental-darwin23` profile changes that one answer to 23.0.0, the lowest
release the check accepts. `kern.version`, `kern.osversion` and
`kern.osproductversion` are unchanged. No Darwin 23 behaviour is implemented,
and advertising a host version is not a passed ABI or functional gate. Apple's
files are not modified.

`hello.lock.json` `host_abi` lists what the host libraries built here add for
the runtime. Implemented entry points are listed apart from the 23 exports
that abort by name if called; a trap is not coverage.

## Run

```sh
python3 -I hello.py run --build-label L --host-profile experimental-darwin23
```

`hello.py` refuses before executing anything unless the checkout is clean,
the reused arm-bootstrap and native-build files are the pinned ones, build L
is a complete build of exactly this lock's patches with unchanged artifacts,
its libraries export every name `host_abi` lists, its source still sets the
default release the lock records, the runtime closure re-verifies against its
pinned receipt, and the native compiler lane's trees match native-build's
pins. It then compiles and links `fixtures/hello.c` fresh (and a mutant whose
worker returns 43) with that lane. The fixture prints `kern.osrelease` as it
reads it, so each marker records the release the process saw.

Each execution gets its own directory with a fresh prefix holding only the
host dyld, the three host libraries and one fixture, its own darlingserver
and a fresh nonce, under CPUs 2-3, a 12 GiB address-space limit, nice 10
and a deadline. Observed executions pause twice: while the worker thread runs
(the Linux task list is recorded) and after main printed its marker and the
images dyld reports (`/proc/<pid>/maps` is recorded). Each mapped runtime
file is hashed against the receipt manifest, each mapped prefix file against
build L or the fixture, and each image dyld reports is bound to its file by
path, LC_UUID and a mapping at its header address.

Executions under the chosen profile: two acceptance runs, the mutant (must
exit 1 printing 43, and its worker's code must differ in that immediate), and
controls that must fail without a marker: no `DYLD_ROOT_PATH`, a prefix
without `libsystem_pthread.dylib`, and the fixture relabelled as macOS (also
refused by the preflight). Under the default profile the fixture must die by
SIGTRAP. A second default-profile execution under gdb must stop at the pinned
gate's own `brk #1`, with the major it parsed (20) in x0. mldr must refuse an
unknown profile name. A marker is accepted only with its own execution's
nonce and the profile's release. Any execution that calls a fail-closed
export fails. `result.json` records the Linux host, the profile, the patch,
host-library and runtime hashes and every check; the exit status is 0 only
when all hold. A pass covers this fixture under that profile and nothing
more.

Synthetic tests: `python3 -I tests/test_hello.py`.
