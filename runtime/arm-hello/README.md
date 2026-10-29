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
| 0018 mldr | review of eb8ac475: the handler accepted any aligned, readable base whose self slot was nonzero, so an unrelated page with slot 0 = 1 was accepted | mldr records the Darwin thread it established for each native thread (the pthread_t it starts a thread for, or host dyld's `_main_thread` from dyld's symbol table) and hands it to the handler through `elf_calls` |
| 0019 mldr | review of eb8ac475: the image check accepted the first matching header, UUID and words, so an anonymous writable buffer holding them was accepted | before the mode is on, mldr authenticates each pinned file under the runtime root (SHA-256, header, UUID, words) and binds each site to that file's one private r-x mapping at offset 0; in the handler it accepts only a bound address whose mapping `PROCMAP_QUERY` still reports unchanged |
| 0020 xnu emulation | (same) | the handler drops its own image check and asks mldr; addresses that are not bound, such as another mapping or a copy of the file, are never emulated (what a bound address can and cannot tell apart: 0023) |
| 0021 xnu emulation | (same as 0018) | the current base must be exactly the established thread's own TSD base, whose self slot names that thread; anything else is refused however plausible |
| 0022 xnu emulation | build h14: every site prebound, then the first `dyld_sim` fault was declined `image_not_prebound`, because the two `dyld_sim` sequences have the same words and 0020 picked the site by its words | the site is the one bound at exactly pc, and its own words must end there; the words are always read with `process_vm_readv` |
| 0023 mldr | review of 070a24d: after a lookup had found the whole bound libdyld mapping gone, mapping the genuine file back over the same range made the next lookup accept again (`dev/20261029T181025Z-wholemap-h15`) | a lookup that finds the bound mapping gone, any other mapping, or other pinned words revokes that image's binding for the rest of the process; it also checks the words itself |
| 0024 xnu emulation | (same) | the handler consults the binding first for every SIGSEGV and declines `binding_revoked` once it is revoked |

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
`sigexc_handler`.

Before the mode is on, while libsystem_kernel.dylib initialises (after
`dyld_sim` has mapped libdyld, before any fault is handled), mldr prebinds the
two images: it opens each pinned file under the runtime root `DYLD_ROOT_PATH`
names, requires the pinned SHA-256, Mach-O header, UUID and site words, finds
that file's one private r-x mapping at offset 0 in `/proc/self/maps`, checks the
header and words in memory again, and binds each site's address to that
mapping (range, offset, device, inode). It prints one `prebound` line per image
and per site, or `not prebound` with the reason. All file I/O and hashing
happen here, never in the handler.

For each SIGSEGV the handler first asks mldr whether pc is a bound site
address. For a bound address, in the process that bound it, mldr accepts only
while that image's binding is not revoked, `PROCMAP_QUERY` reports exactly the
bound mapping there (same start, end, offset 0, device and inode; readable and
executable, neither writable nor shared), and the site's pinned words still end
at pc. A lookup that finds the mapping gone, any other mapping, or other words
revokes the image's binding for the rest of the process, whatever else is wrong
with that fault: every later fault at its sites is declined `binding_revoked`,
whatever is mapped there by then, and nothing is bound again. The handler then
checks the signal and si_code; for an address that is not bound, whether
pinned words end there (`image_not_prebound`) or not (`no_pinned_site`);
TPIDRRO_EL0 still reading 0; the masked base register; the TLV key; and the
fault address the load computed. It then requires the Darwin thread mldr
established for the faulting native thread, and that thread's current base
(the value it last set through `thread_set_tsd_base`, from mldr's thread-local
storage) to be exactly that thread's own TSD base, whose self slot names that
thread. The handler then puts the base, masked, in the base register, and the
unchanged load runs again.

What the binding tells apart and what it cannot (`hello.lock.json`
`binding_limits`):
- Never emulated: any address that is not bound, including the same file
  mapped again elsewhere, copies of the file (another inode), anonymous or
  writable copies, and the fixture's own copy of the words.
- Refused, and the binding revoked: a bound address whose mapping is gone,
  belongs to another file or offset, has another extent or protection, or
  holds other words.
- Not told apart: the genuine file mapped again over exactly the bound range,
  with the same protection, between two lookups that both find it. The query
  reports range, offset, device, inode and protection, and no mapping
  generation; the words are then the genuine ones. A binding sees its mapping
  only at lookups, which are faults at its bound addresses, so a change undone
  before such a fault is not seen. The native probe records this case as
  observed, as a limit, not as a refusal.
- A forked child never emulates, and neither does a thread mldr did not start,
  other than the main thread; images mapped after prebinding are never
  emulated.

Any other fault is declined and stays fatal. The handler allocates nothing,
takes no lock and makes no RPC; it reads memory with `process_vm_readv` and
asks the kernel about one mapping with one `ioctl`. It writes at most 64 lines
and, at exit, counts per site, per thread and per decline reason, plus the time
spent in its checks for emulated faults (signal delivery and return are not in
it). This is not TPIDRRO_EL0 support, and every such load costs a signal round
trip.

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
- `t1`, `fixtures/tls.c`, observed: main and one worker each store their own
  value in one `__thread` variable and read it back 64 times across yields.
  Their addresses must differ and stay stable, and each must hold its own
  value. The harness stops the process while both threads are alive after all
  their calls and reads the task list and maps. Every `__tlv_get_addr` hit must
  be at libdyld's prebound site, whose mapping is the receipt's file, mapped
  where dyld reports libdyld with its pinned UUID; there must be one per
  thread, on exactly the two Linux threads, each with the Darwin thread its own
  `pthread_self` names and that thread's own TSD base; main's Darwin thread
  must be host dyld's `_main_thread` (from build L's dyld symbol table and the
  mapping).
- `c-noemu`: without the emulation, the fixture must die by SIGSEGV.
- `c-noemu-gdb`: under gdb, the fixture must stop at the pinned `dyld_sim`
  load with x8 = 0 and fault address 0x18.
- `c-badmode`: mldr must refuse an unknown mode name.
- `fixtures/fault.c` controls. Each first gets an emulated `__tlv_get_addr`
  on main (and on the worker in the thread modes, before it changes its base),
  then its fault must be declined for the expected reason and kill the process
  by SIGSEGV:
  - `c-null`: a load from 0x18, `no_pinned_site`.
  - `c-ownsite`: the fixture's own copy of the pinned words,
    `image_not_prebound`.
  - `c-nobase`, `c-badbase`, `c-bogusbase`, `c-forgedbase`, `c-otherbase`: a
    worker sets its base to NULL (`no_tsd_base`), a zeroed page, a page whose
    slots are all nonzero (slot 0 = 1), a copy of its own TSD, or main's live
    base while main waits in `pthread_join` (each `tsd_not_established`).
  - `c-anonsite`, `c-filecopy`, `c-remap`, `c-writable`: `dyld_sim`'s bytes as an
    anonymous read-execute copy, a byte-identical file copy, a second mapping of
    the genuine file, and a writable mapping of it, each entered at the pinned
    sequence (`image_not_prebound`).
  - `c-wprotect`, `c-reuse`: libdyld's bound page made writable, and replaced at
    the same address by an anonymous copy of its bytes (`mapping_changed`).
- `p-native`, `probe/tpidrro_probe.c`: a native Linux program built from build
  L's patched `tpidrro_emulation.c` and mldr `tpidrro.c` (compiled on CPUs 0-1)
  that maps the genuine files as the loader does and calls the handler's
  decision function with constructed faults. The harness lists its 97 checks
  in order with their outcomes:
  - prebinding: genuine first, then unset, foreign and two-path roots, changed
    copies, symlinks out of the root, two mappings, and writable, shared and
    anonymous mappings;
  - lifecycle, each case in a child with its own binding, positive first, each
    ending refused for good: the whole bound mapping removed and the genuine
    file mapped back over the same range with the same maps line (the Standards
    review's counterexample at 070a24d), seen by a lookup, by a fault, and from
    another live thread; the bound page replaced by an anonymous copy, by a
    file copy, or by the genuine page as a separate mapping; protection
    removed, words changed (in the probe's private copy-on-write page), or the
    page made writable, each then restored;
  - positive emulation at every site on two threads; the eb8ac475 reviewer's
    counterexamples (an anonymous writable copy of the image, an unrelated
    base with slot 0 = 1, si_code, fault address); other refusals (copies and
    remappings of the image, a forged TSD, another live thread's base, missing
    thread or base, wrong self slot, misalignment, a forked child).

  It must also record the limit as observed: the whole mapping removed and the
  genuine file mapped back between two lookups is accepted. The runtime files
  must hash as pinned afterwards.
- `k-nosimroot`: see Launch environment.

Every emulated execution must show the prebinding of both images and all three
sites at the pinned offsets, every hit at a bound site, and one Darwin thread
with its own TSD base per native thread. Observed executions also bind the
prebound mappings to the live maps and the files' hashes, and main's Darwin
thread to host dyld's `_main_thread`. `result.json` records the Linux host, the profile, the
emulation mode, the patch, host-library and runtime hashes, the emulation's
counts and times (measurements, not a performance claim), and every check.
The exit status is 0 only when all hold. A pass covers these fixtures under
that profile and mode and nothing more.

Synthetic tests: `python3 -I tests/test_hello.py`.
