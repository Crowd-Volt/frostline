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
| 0012 mldr | SIGSEGV in `dyld_sim`'s `_os_unfair_lock_assert_not_owner` (`ldr w8, [x8, #0x18]`, x8 = 0): the sequence reads the TSD base from TPIDRRO_EL0, which Linux keeps at 0 | opt-in `__mldr_tpidrro_emulation=experimental-tpidrro-fault-emulation`, passed on as one applep entry; any other value is refused |
| 0013 xnu emulation | (same) | the experimental emulation of TPIDRRO_EL0 at the three pinned loads (see below) |
| 0014 xnu emulation | the emulation's handler was replaced: libsystem_kernel's `sigexc_setup` installs `sigexc_handler` for every standard signal | `sigexc_handler` passes each SIGSEGV to the emulation first; no signal disposition changes |
| 0015 mldr | emulation declined `no_tsd_base`: the main thread's base was in host dyld's copy of `tls.c` only; libsystem_kernel.dylib's copy returned its zero page | the thread's Darwin TSD base lives in mldr's thread-local storage, reached through `elf_calls` |
| 0016 xnu emulation | (same) | both copies of libsystem_kernel set and read that one per-thread base once `mach_driver_init` has `elf_calls`; the emulation reads it with no fallback |
| 0017 xnu emulation | SIGTRAP in libsystem_platform's recursive-lock abort on libobjc's `selLock`: libobjc's `os_unfair_lock_unlock` bound to an empty weak function libsystem_kernel.dylib exported, which the runtime's libSystem finds before libsystem_platform | libsystem_kernel.dylib no longer defines or exports `os_unfair_lock_lock`/`_unlock` and binds both by flat lookup to libsystem_platform; dyld's static copy keeps the empty fallbacks |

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
that abort by name if called; a trap is not coverage. It also lists the two
exports 0017 removed, which a build must no longer export, and the known
gaps left unchanged.

## TPIDRRO emulation (experimental)

XNU keeps a thread's TSD base in TPIDRRO_EL0. Linux keeps that register at 0
for 64-bit tasks, and user space cannot set it. In the pinned runtime, three
loads read it, and each faults at a small address: `dyld_sim`'s
`_os_unfair_lock_assert_owner` and `_not_owner`, and libdyld's
`__tlv_get_addr` (`hello.lock.json` `host_experimental.tpidrro_emulation`).
The opt-in mode handles SIGSEGV at those loads only, inside Darling's
`sigexc_handler`. It checks the signal and si_code; the complete instruction
words ending at pc; the image there (Mach-O header, UUID, `__TEXT` at 0, held
to its first load address); TPIDRRO_EL0 still reading 0; the masked base
register; the TLV key; and the fault address the load computed. It also
requires the faulting thread's own TSD base, the value it last set through
`thread_set_tsd_base`, read from mldr's thread-local storage. That base must be
non-NULL, aligned, unchanged by the mask, and have a non-zero self slot. The
handler then puts the base, masked, in the base register, and the unchanged
load runs again.

Any other fault is declined and stays fatal. The handler allocates nothing,
takes no lock and makes no RPC. It writes at most 64 lines and, at exit,
counts per site, per thread and per decline reason, plus the time spent
emulating. This is not TPIDRRO_EL0 support, and every such load costs a
signal round trip.

## Launch environment

Every execution names the runtime root in both `DYLD_ROOT_PATH` and
`IPHONE_SIMULATOR_ROOT`. Without the latter, the runtime's libsystem_darwin
calls `access(NULL, F_OK)`. XNU fails that call with EFAULT, while this
Darling's `sys_faccessat` faults on it. The `k-nosimroot` execution records
that divergence.

## Run

```sh
python3 -I hello.py run --build-label L --host-profile experimental-darwin23 \
    --tpidrro-emulation experimental-tpidrro-fault-emulation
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
export fails.

With the emulation on, every execution above runs with it (the default
profile still traps at the gate), and the run adds:
- `t1`, `fixtures/tls.c`: main and one worker each store their own value in
  one `__thread` variable and read it back 64 times across yields. Their
  addresses must differ and stay stable, each must hold its own value, and
  `__tlv_get_addr` must be emulated on both threads with distinct TSD bases.
- `c-noemu`: without the emulation, the fixture must die by SIGSEGV.
- `c-noemu-gdb`: under gdb, the fixture must stop at the pinned `dyld_sim`
  load with x8 = 0 and fault address 0x18.
- `c-badmode`: mldr must refuse an unknown mode name.
- `fixtures/fault.c` controls. Each fault must be declined for the expected
  reason and kill the process by SIGSEGV:
  - `c-null`: a load from 0x18, declined `no_pinned_site`.
  - `c-ownsite`: the fixture's own copy of the pinned words, declined
    `image`.
  - `c-nobase`: a thread whose base was set to NULL, declined `no_tsd_base`.
  - `c-badbase`: a zeroed page no thread ever had, declined `bad_tsd_base`.
- `k-nosimroot`: see Launch environment.

Acceptance runs also bind each emulated hit's image address to the pinned
file mapped there. `result.json` records the Linux host, the profile, the
emulation mode, the patch, host-library and runtime hashes, the emulation's
counts and times (measurements, not a performance claim), and every check.
The exit status is 0 only when all hold. A pass covers these fixtures under
that profile and mode and nothing more.

Synthetic tests: `python3 -I tests/test_hello.py`.
