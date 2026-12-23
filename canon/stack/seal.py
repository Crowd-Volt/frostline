#!/usr/bin/env python3
"""Seal or verify the frostline-canon3 recipe (main lab).

  python3 seal.py seal --inputs FILE [--release X.Y.Z | --not-a-release]
                                  hash everything into core.json, write receipt.json, from the tree and the kit build's
                                  one inputs file (kit/kit_inputs.py): its core, runtime, derived trees, cache and infra.
                                  For a public core (core_public.py record) a seal is one of two: a RELEASE seal
                                  (--release, the release's x.y.z) needs the core's release_series true and series_release
                                  X.Y.Z, and is a release claim, not verified against a published digest (none exists yet);
                                  the claim carries series_private_commit, the commit export.py --version exported, which
                                  release.py promote requires to be the commit it tags;
                                  a CONTRIBUTOR seal (--not-a-release) marks the recipe and the kit made from it "not a
                                  release series, built from <commit>". The kit's release label comes from --release alone.
                                  With `infra` (a lab) the recipe is this stack's core.json; without it (a tree seal) it
                                  is WORK/recipe/core.json in the inputs' work folder, which the kit build reads
  python3 seal.py verify          re-hash every pin in a lab's core.json; exit 1 on any difference
  python3 seal.py attest N [N..]  add validation runs (runs/c4.11-<N>/summary.json) to receipt.json
  python3 seal.py snapshot        keep the current recipe, receipt and both trees' git tree ids under receipts/
                                  (run before a reseal; seal then carries the validation runs over when nothing that
                                  ran changed)

The inputs file names everything the seal reads besides the tree:
  core      core.json and fastloop-build-receipt.json of the core. A release seal also needs core_check.json beside them
            (canon/darling/core_check.py: the core built twice, and compared with the last release's), and a lab seal
            route_drift.json (canon/darling/route_drift.py: the two routes' artifacts equal); a contributor seal needs neither
  runtime   the RuntimeRoot of a runtime `frostline setup` sealed: the folder above it holds that setup's receipt.json
            (complete, of the fingerprint the runtime descriptor pins), the recipe's runtime base layer
  derived   derive_inputs.py's output: the additions trees (derived/<tree>/tree/) and, with "xct": "build", the XCTest
            helper (derived/xct/)
  cache     the React Native Skia headers fetch_rnskia.py made from the pinned npm archive (cache/rnskia/)
  infra     optional. Absent, the shared launch infrastructure is the provider tree's runtime/ folder (a tree seal).
            Present, it is a lab's root folder and the lab recipe: its infrastructure is INFRA/tool/fastloop-app5-taskBfix/
            runtime-verdict10, and the recipe also pins the lab's two files no tree has (LAB_ONLY), which must exist.
  additions_xct
            optional, with "xct": "build". The XCTest additions tree frostline setup --derive --xctest-platform made from
            your Xcode (its receipt.json and resources/): the recipe pins it as additions_xct, which `frostline test` on
            the lab route runs with. Absent, the recipe has none and the lab route's test asks for it.

core.json is the recipe: the frostline-canon3 core (libsystem_kernel + darlingserver built from the canon3 Darling
series), the canon3 provider/observer tree (every UI source the runner compiles), the lab runner entry points, the
additions tree, the RN Skia headers, the DNS-SD wrapper and the shared lab launch infrastructure, each with its
sha256. receipt.json binds core.json's own sha256.
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

STACK = Path(__file__).resolve().parent
C = STACK.parent
RECIPE = STACK / 'core.json'
RECEIPT = STACK / 'receipt.json'
SNAPSHOTS = STACK / 'receipts'
# a lab tree (frostline-canon3/: stack/, the Darling source checkout darling/, the provider checkout frostline/); a tree seal
# (no `infra`) has neither: its provider is the checkout this stack/ sits in, at its root, and the Darling source the core was
# built from is named by the core's own record (core_darling)
DARLING = C / 'darling'
PROVIDER = C / 'frostline'
CHECKOUT = C.parent
# a lab's own infrastructure, under the lab root the inputs' `infra` names
LAB_SHARED = 'tool/fastloop-app5-taskBfix/runtime-verdict10'
# pinned only in a lab recipe: the admission helper that never landed on main (canon/ci/tests/test_no_incremental_admission.py)
# and the lab's stage observer
LAB_ONLY = ('fastloop-fix1-stage/launch-observed-app5-3.py', LAB_SHARED + '/arm-workqueue/incremental_admission.py')
# the runner's harness the kit ships (make_kit412.py): arm-hello and the arm-bootstrap files it imports
HARNESS_FILES = ('arm-hello/hello.py', 'arm-hello/hello.lock.json', 'arm-hello/native_root.py', 'arm-bootstrap/macho.py', 'arm-bootstrap/inputs.lock.json',
                 'arm-bootstrap/closure.py')
SHARED_FILES = ('app-runner/run.py', 'arm-workqueue/inputs.json', 'arm-cpu-query/workspace.py', 'arm-cpu-query/source_guard.py',
                'arm-dnssd/build.py', 'ui-frame-probe/run.py', 'ui-runtime-inputs/inputs.py', 'ui-runtime-inputs/textinputui.py')


def infrastructure(infra=None):
    """(the shared folder, the lab-only files, every pinned file, in the lab recipe's order) for the inputs' `infra`: None is
    the tree (the provider's runtime/), a folder a lab root, refused unless both lab-only files exist under it."""
    if infra is None:
        shared = CHECKOUT / 'runtime'
        return shared, [], [str(shared / f) for f in SHARED_FILES]
    root = Path(infra)
    shared = root / LAB_SHARED
    lab_only = [str(root / f) for f in LAB_ONLY]
    missing = [p for p in lab_only if not Path(p).is_file()]
    if missing:
        raise SystemExit("seal: the inputs' 'infra' folder %s is no lab root: it has no %s" % (root, ', '.join(missing)))
    files = [str(shared / f) for f in SHARED_FILES]
    return shared, lab_only, lab_only[:1] + files[:1] + lab_only[1:] + files[1:]


METRO_BUNDLE_SHA = '9650f59cb99b7977c581a77ee20270f31584db87147adc080c0d2cde682bd058'
PENDING = [
 {
  "name": "Metro route owner fix (lab 3 0120; canon4 carries the lab stand-in as harness H01)",
  "origin": "lab 3 / shared Metro route owner",
  "state": "open. The shared Metro proxy (127.0.0.1:18081, plain HTTP, Connection: close) answers the RN /message WebSocket with 502 and RCTReconnectingWebSocket multiplies reconnect chains into a TCP storm. canon4 H01 (per-run front, stack/harness/metro-ws-front.py, bundle passthrough) removed it in c4-1..4: 90-136 front connections per run, 0 app connections to 18081, max 6-11 concurrent. The owner fix (WebSocket passthrough, or accept-and-hold when Metro is down) belongs in the shared route; then retire H01. The RN reconnect amplification is an upstream React Native bug."
 },
 {
  "name": "Liquid Glass gate open: DisplayHost + app IPC abort 93-120 s after launch",
  "origin": "lab 2",
  "state": "closed in canon4.3: the gate is ON in canon (P52-P55 + the FeatureFlags additions, stack/additions-glass). canon4.3 gate-on runs on the D30 core: no gate-open abort in any (see the canon4.3 verdict for the counts); the 93-120 s death was darlingserver thread_policy_get (D27)."
 },
 {
  "name": "glass-parity 0005 (lab 2 recipe: drop the glass shim, launch limits)",
  "origin": "lab 2",
  "state": "left out (lab 2 recipe file); its shim drop is P55 (--glass links the glass observer instead of the P26 shim), its limits are canon."
 },
 {
  "name": "lab 3 verdict14 0121 (darlingserver memoryRegionInfo via PROCMAP_QUERY)",
  "origin": "lab 3",
  "state": "closed in canon4.1 as D26: 0121 is D14 made against a tree without D14; re-derived on D14 it carries only two includes (code and rodata of process.cpp.o unchanged). D14 is live: canon4 c4-b1 made 4,194 memoryRegionInfo calls, every PROCMAP_QUERY ioctl returned 0, 16-64 us per call. The last /proc/<pid>/maps text scan in darlingserver is the memory-entry record sweep (server.cpp iterate_shared_regions): 14 per flow, 7.4 ms mean; not converted (about 0.1 s of server CPU per 10 minutes)."
 },
 {
  "name": "App abort in AttributeGraph during a pending navigation pop",
  "origin": "canon4.1 (main lab)",
  "state": "canon4.5: D31 exercised live on the main lab. Session c4.5-ag1 (frostline CLI only, recipe 667919d1, same core f2337965): lab 2's agcycle flow for 3 cycles (0 growth), then a wider cycle (+ Browse, Profile, Search typing -> result -> prices); in its cycle 2 AttributeGraph grew its table: 'vm-remap #2 alias-new src=F213E0362000 dst=F213D0A00000 size=100000 flags=4000 copy=0 kr=0 alias=1' (D31 aliased it; 1 growth event). The app then ran 4 more full cycles to the stop: 0 native faults, 0 SIGABRT, 0 AG precondition lines, 0 render-watchdog kills. Validation c4.5-1..4: 0 AG aborts. Closed unless it reappears."
 },
 {
  "name": "lab 3 verdict15 0122/0124/0125 + additions-kc (securityd entitlements errno, diagnosticd stub, runner wiring)",
  "origin": "lab 3",
  "state": "closed in canon4.2: 0124 re-derived as P40 (diagnosticd stub + launcher hook; its 24-slot, =names and daemon-routine hunks were already P12/P13; LINUX_DISPLAY_DAEMON_ENV left out, lab 3 rejected it) and 0125 as P41 (--diagnosticd-stub on canon run.py). MEASURED: without securityd's KCSharing loop the lookups fall from ~1,970/s (canon4.1 c4.1-1..3: 1.17-1.18 M per 600 s) to 1.1-1.6/s (c4.2-x1, c4.2-d3); with the loop (c4.2-1..3) they stay at 360-410/s. 0122 = D11 (left out). additions-kc not needed (canon securityd additions)."
 },
 {
  "name": "libxpc \"Disconnect with invalid receive port\" SIGTRAP",
  "origin": "lab 3 / canon3",
  "state": "open. canon3 c3-2/6/8/11/24/29/39/40/41; canon4 c4-1..4: 0 (no native fault in any run). Lab 3 INFERS a shim refusal of a reply-port registration; no fix yet."
 },
 {
  "name": "libdispatch \"Invalid wlh state\" SIGTRAP (_dispatch_root_queue_drain_deferred_wlh.cold.1)",
  "origin": "lab 3 / canon3",
  "state": "open, shared with lab 3 (its runs 31 and 52). canon3 c3-28 and c3-42; canon4 c4-1..4: 0. INFERRED possibly tied to the Metro reconnect churn on the networking workloop; not proven."
 },
 {
  "name": "render-watchdog SIGKILL of the provider image (bootstrap-stage image ... status=9)",
  "origin": "canon3",
  "state": "canon4.4: D33 fixes the cause (lab 2 glass-parity 0012). MEASURED: 0 kills in c4.4-1..4 and in canon4.5's c4.5-1..4 (three 600 s flows + the 20-minute session) plus the CLI sessions (c4.5-a2..a5, ag1, t0..t2, the flow demo). Keep counting."
 },
 {
  "name": "Home and event artwork",
  "origin": "canon4.1 (main lab) / lab 2 / lab 3",
  "state": "root cause MEASURED (canon4.1 A/B, same core and recipe): the https image loads (S3, img.demoapp.com, imgix) need trustd. With the canon trustd daemon (P27 + trustd/Certificates.bundle additions) every canon4.1 run shows full home artwork 2.5-3.9 s after FIRST_UI, gate closed and gate open (diagnostic c4.1-g1); with the diagnostic variant notrustd (c4.1-nt1) the cards stay blank for the whole 60 s home wait while text and prices (plain http feed) load. canon4 c4-1 01-home was only captured early (+1.6 s, artwork at +3.1 s). Lab 2 blank artwork: INFERRED its recipe lacks the trustd daemon/additions (42-77 imgix lookups per run against 1 here). Fix for other recipes: run trustd as canon does."
 },
 {
  "name": "Map tab basemap (MapLibre needs Metal)",
  "origin": "lab 3",
  "state": "out of scope. canon4.3 P49 (lab 3 0145) stops MapLibre's doomed shader work on the nil Metal device: 0 shader errors and no LogBox toast (canon4.2: ~1,528 logs per session)."
 },
 {
  "name": "change_fdguard_np (BSD 444) unimplemented",
  "origin": "lab 3",
  "state": "residual SQLite warning \"Failed to confine fd (22)\"; databases open (D07)."
 },
 {
  "name": "core-sbx6 thread fixes (D90 bsdthread_terminate port release, D91 terminate-time thread-list removal merged with D12, D92 workloop shared park pool)",
  "origin": "lab 3",
  "state": "superseded by D15 and D17 (lab 3 core-sbx16); kept as runtime/frostline-canon3/pending/ for reference, not applied, not built (darling_series.py apply-pending)."
 },
 {
  "name": "Screen geometry phase 2 and device chrome (canon4.2)",
  "origin": "main lab (a private note)",
  "state": "mostly closed. canon4.3: status bar (P56), glass tab bar tint (P59). canon4.4: tab bar at the device height (P63), island from UIKit (P63), status bar data from the host (P64: wifi from the default-route link, battery from power_supply, cellular off without a modem). Open: the device header capsule (logged-in state); 2x founder screenshot mode; the status bar clock is the lab's UTC."
 },
 {
  "name": "securityd KCSharing preflight loop (diagnosticd residual)",
  "origin": "lab 3 verdict15/16",
  "state": "closed in canon4.3: P51 (lab 3 verdict16 securityd init guard, runtime-additions dylib, securityd only). MEASURED: securityd logs sqlite-busy-retry -> init-ready when the BUSY race happens; diagnosticd lookups 0.9-1.4/s after +120 s in canon4.3 runs (canon4.2 c4.2-1..3 with the loop: 364-408/s)."
 },
 {
  "name": "lab 3 verdict16/17 (0127, 0131-0140)",
  "origin": "lab 3",
  "state": "carried in canon4.2: 0131 (P42), 0132 host_scene.m hunk (P43), 0133 (D29), 0134 (D30), 0135 (P44). Already canon: 0127 (H03 scope; pidfd pinning and RUNNER.lock not carried), 0136 (P16 removed the plan cap), 0137 (P34 replaced the 64-request bound). Not carried: 0132's cpu-list 4-7, securityd init guard and runner lifecycle; 0138-0140 (diagnostics and tools)."
 },
 {
  "name": "lab 3 verdict18 (0141-0148)",
  "origin": "lab 3",
  "state": "carried in canon4.3: 0141-0146 = P45-P50. canon4.4: 0148 = D32 (vDSO realtime/monotonic clock_gettime). Left out: 0147 (lab 3 profiling and reproduction tools)."
 },
 {
  "name": "lab 2 glass-parity 0006-0011",
  "origin": "lab 2",
  "state": "carried: 0006 (D27), 0008, 0009 and 0010's glass part (P52-P54), 0011 (D31), and in canon4.4 0012 (D33, the lost microthread wakeup behind the render watchdog; its debug stressor 0012-debug-s2c-trace-stress.patch is not carried). 0010's machfix, close errno and trap 11 were already canon (D05, D11, D06)."
 },
 {
  "name": "lab 3 verdict20 0152 (reap stale memory-entry records) and 0153 (Skia reduced-scale raster)",
  "origin": "lab 3",
  "state": "canon4.4: 0153 = P62 (merged onto P24; home hero raster P50 68-80 -> 7.2 ms, in-raster parity max <= 4/255). 0152 superseded by D13 (lab 2 memfix) and left out: it does not apply cleanly on D13 (hunk 2 fuzz 2); MEASURED darlingserver fd peaks with D13 only: 358-388 (flows) and 441 (1,356 s session) of 1,024 in canon4.4."
 },
 {
  "name": "lab 3 verdict19 (0148-0151)",
  "origin": "lab 3",
  "state": "canon4.4: 0148 = D32, 0149 = P61 (TLS native-TSD guard, byte-identical dylib a6571610, runtime additions + receipt; cv19-tls tests=5 failures=0 in every c4.4 run). Left out: 0150 (canon P24 ported to lab 3), 0151 (lab 3 tools and its animated-home admission). 0133 = D29 and 0135 = P44 were already canon."
 },
 {
  "name": "securityd SIGTRAP at +25 s (c4.3-d2)",
  "origin": "main lab",
  "state": "open, 1 occurrence (diagnostic run c4.3-d2): securityd native-fault signal 5 on a workqueue thread right after a wl-pump line (dispatchers=128), then the app and DisplayHost exited 85. Not symbolized (no maps snapshot). INFERRED: the Darling workloop/libdispatch family, not the init guard (its init had completed)."
 },
 {
  "name": "restart-app JS reload: React Native crash on a reload right after a reload (canon4.5)",
  "origin": "main lab",
  "state": "canon4.6 root cause (MEASURED, c4.5-a3 stderr symbolized against React.framework): the faulting frame is the lambda in facebook::react::Scheduler::uiManagerDidFinishTransaction, run by RuntimeScheduler_Modern::updateRendering on the JS thread right after 'Scheduler::~Scheduler() was called'; pc 0xA3F209418 is heap (SIGSEGV code 2) and x0 0xBA01458B0 is the captured raw delegate_ that the reload's surface-presenter teardown freed. React Native app code (a queued rendering update captures a raw SchedulerDelegate pointer); not emulation (no Hermes teardown, thread race in Darling or Mach port reuse involved). Not fixable without changing React.framework: the CLI keeps its 20 s reload gap, and `frostline relaunch` (a process kill, no teardown) is the race-free restart."
 },
 {
  "name": "restart-app as a native relaunch with the stack kept warm (canon4.5)",
  "origin": "main lab",
  "state": "canon4.8 MEASURED c4.8-rl10 (keepserver, kept data, 10 relaunches): 36.2 / 41.9 / 99.8 s min/median/max (99.8 s = a relaunched DisplayHost stalled at bootstrap, P70 retried it at 45 s; without it 36.2-43.9 s), 0 cancelled requests in 11 app generations, one darlingserver (210-255 fds, ~21 MB). canon4.7 rk2 was 95.4/103.7/144.2 s. The 12 s target is still not met: the app's own startup (bundle request, JS evaluation) is ~35 s."
 },
 {
  "name": "lab 2 glass-parity 0013 and open glass bugs (canon4.6)",
  "origin": "lab 2",
  "state": "canon4.6: 0013 folded as P69 (applies cleanly on P68). Re-measured on canon with lab 2's glass43.py (MEASURED): event back 5.52/0.821 -> 2.28/0.971 and share 8.94/0.805 -> 5.80/0.954 vs the Mac (identical to lab 2); Search tab platter vs device (tabstats.py) 9.01/0.913 -> 1.98/0.936, luma 51.8 -> 43.0 (device 43). Against the founder's iPhone 17 event capture: back 5.19/0.858 -> 3.61/0.929, share 8.89/0.839 -> 7.44/0.908, Buy 8.63/0.884 -> 5.77/0.937; segmented control 19.06/0.767 and filter disc 16.93/0.681 unchanged (text/stroke rasterization, colours within 1-4 levels; INFERRED not glass). Open, lab 2: share sheet drawn as a capsule, vanishing tab glyph."
 },
 {
  "name": "Patch set: Mac alone re-check (canon4.5)",
  "origin": "main lab",
  "state": "canon4.6's 113-patch set is verified IN ORDER on the founder's live Mac tree (113/113 PASS, MAC-INORDER-CHECK.md). canon4.8: 136 patches, 136/136 PASS in order on the c3p base; 70 dependent (alone N/A), 31 keep their Mac alone PASS, 35 PENDING Mac re-check; the canon4.7 and canon4.8 additions (P72-P80, D36-D47, H09, H10) and the changed P32 await the next Mac in-order run."
 },
 {
  "name": "lab 3 verdict21 (0155-0160): 60-minute soak fixes (canon4.6)",
  "origin": "lab 3",
  "state": "canon4.7: 0156 rebased and folded as D36 (hunks 1-6 unchanged; hunk 7 as a minimal wl_native_change wrapper, canon has no refusal-diagnostic wrapper). 0155 re-evaluated, still deferred: canon's AttributeGraph table growth goes through D31 (c4.7-s1: growth at cycle 2, survived 33 cycles; c4.6-ag1); no canon run failed in the server remap path 0155 fixes. 0159: P70/P73 stop clients before the server. 0160 and verdict22's 0165: lab 3 harness/tools, not taken."
 },
 {
  "name": "Backend calls hang after an app relaunch (relaunch slow mode)",
  "origin": "main lab",
  "state": "canon4.8: did NOT reproduce. MEASURED: 0 cancelled requests in every canon4.8 generation; generation 1's own home replayed into a new directory (P77 state_from: S1 56.5 s, K1 46.0 s), the seed (56.2 s) and kept relaunches (43.5-50.3 s) are all fast; A/B core-c47 (D01-D42) 49.2/54.8 s and nortbase 48.1/49.0 s. So not app-container state, not D43-D47, not the base layer. INFERRED: an external time-dependent condition during the canon4.6/4.7 runs (app backend 8000/8001 or reachability); canon4.6 already saw slow and fast sessions alternate. relaunch keeps all data by default; --clear-state and --reset PATH stay."
 },
 {
  "name": "60-minute CLI soak: libdispatch workloop fault at 22.7 min (canon4.6)",
  "origin": "main lab / lab 3 0156",
  "state": "canon4.7 ROOT CAUSE (MEASURED from the c4.6-s60 registers): EV_ERROR/ESTALE branch of _dispatch_kevent_workloop_poke_drain; ke->udata (the workloop) points at freed memory (its targetq word holds UTF-16 text) and the ESTALE word ext[3] is UTF-16 too: the emulated WQOPS_THREAD_WORKLOOP_RETURN acknowledged the worker before the dispatcher applied its changelist, so the thread-request poke read the workloop state word after userspace had freed the workloop. Fixed in libsystem_kernel by D37 (the worker stays bound until its changelist is applied; errors are redelivered to the same worker, as in XNU). With D36 (0156) as well: c4.7-s1 60-min CLI soak alive at the bound, 33 cycles, app threads -2.7/h, epoll fds -0.2/h, DisplayHost RSS +3.6 MB/h (from 10 min); the second 60-min soak c4.7-s2 ran on the final recipe (results: verdict canon4.7)."
 },
 {
  "name": "DisplayHost early trap in a relaunched generation (canon4.6)",
  "origin": "main lab",
  "state": "canon4.9 CLOSED by D54. ROOT CAUSE (MEASURED, c4.9-r2 hang-23/hang-50 via valtools/c49/dhscan.py): the workloop manager slept in __ulock_wait on wl_lock with the lock word 0 (a lost unlock wake, not a held lock; canon4.8/lab 3 read the futex's expected value as the word) and the ulock waiter table empty although a waiter was registered: the table reset (first use in a process) ran outside its spinlock and unclaimed, so at DisplayHost bootstrap a late first-time caller wiped the table; the next woken waiter got remaining 0, took the lock without the waiters bit and its fast-path unlock never woke the manager. A/B Bluesky keepserver relaunches: 2/60 before, 0/100 with D54 only (bisect/core-d54only), 0/60 on the final core; 0/40 cold DemoApp up/down on the final core (0/63 before, cold never reproduced it)."
 },
 {
  "name": "lab 3 verdict22 (0161-0165) (canon4.7)",
  "origin": "lab 3",
  "state": "0161 = lab 2 0012 = canon D33 (same changed lines), skipped. 0162 = D41 (darlingserver ipc_kmsg OOL slot tails released): canon c4.7-s1 server RSS +312 MB/h before; after: ~20 MB flat across relaunch generations (c4.7-rk2) and soak 2. 0163 = D40 (taken from lab 3's work in progress before its verdict; same changed lines). 0164 = D42 (libkqueue parks read knotes of never-connected TCP sockets until connect()). 0165: lab 3 tools, not taken. Lab 3's remaining rare item (DisplayHost bootstrap deadlock on an unowned workloop lock, 1/25) not seen here."
 },
 {
  "name": "com.apple.IOSurface.Remote lookups (canon4.7)",
  "origin": "main lab",
  "state": "MEASURED: the simulator IOSurface.framework's remote client calls xpc_connection_create_mach_service(\"com.apple.IOSurface.Remote\") then xpc_connection_enable_sim2host_4sim: a sim-to-host service that macOS provides outside the simulator runtime; no runtime daemon serves it. _check_needs_emulation selects the in-process _IOSurfaceConnect_Emulated client when XPC_NULL_BOOTSTRAP or IOSURFACE_REMOTE_EMULATED is set. Here the lookups (DisplayHost stage two once, the app 10-99 per session) fail with 124 and IOSurface reports 'not available'; CoreAnimation and image decoding fall back to non-IOSurface memory and the DisplayHost CPU compositor renders from shared memory (canon parity unchanged). Harmless for the current flows; INFERRED to matter for video/camera/CVPixelBuffer users in the next apps. Providing it = implementing the IOSurfaceRemote XPC protocol over shared memory (not cheap); the emulated client is untested here (cross-process surface sharing with DisplayHost is unknown)."
 },
 {
  "name": "Doctor logging hooks (canon4.7)",
  "origin": "main lab",
  "state": "Landed: D38 (unknown syscalls / ioctl passthrough with caller image+offset, deduplicated at 1,2,4..; mono_us stamps on darling:/Unimplemented/abort lines; abort reasons on stderr; native faults resolved to image+offset in every process), D39 (darlingserver mach_msg errors deduplicated; microthread snapshot on request), P72 (os_log error/fault mirror from an image allowlist, abort sites, dlopen/dlsym failures in the app; bootstrap-reply once per service+error at 1,10,100.. with sender; linux-display mono stamps), H09 (stall snapshot on the first plan/text timeout, missing first UI, relaunch without app, or `frostline snapshot`; --sigtrace; monitor clock pair). frostline-doctor 1.1.0 parses them. MEASURED: dyld_sim here does not apply __DATA,__interpose of the inserted observer (hid_receipts.m's IOHIDEventSystemClientRegisterEventCallback interpose never ran); P72 rebinds GOT slots instead."
 },
 {
  "name": "darlingserver mach_msg send timeouts msgh_id 78 (canon4.7)",
  "origin": "main lab",
  "state": "canon4.8 CLOSED (documented, not emulation-side). msgh_id 78 = libdispatch wakeup_runloop_thread (protocol.defs subsystem 64, slot 14), sent by _dispatch_runloop_queue_class_poke with timeout 0 to the main-queue runloop port (qlimit 1, queue.c); MACH_SEND_TIMED_OUT is ignored by design (a wakeup is already pending), as on XNU. MEASURED (P78 probe, c4.8-d3): frostline-mainq-port name=0xa03 pid=<app> type=0x30000 (send+receive) qlimit=1 msgcount=1, and the same pid sends msgh_id=78 to 0xa03. Sender = the app, receiver = the app's main thread runloop."
 },
 {
  "name": "App Hermes heap growth (canon4.7)",
  "origin": "app / lab 3",
  "state": "MEASURED c4.7-s1: app RSS +1.49 GB/h (from 10 min), as lab 3's +1.62-1.71 GB/h app PSS. App-side (JS heap), not emulation."
 },
 {
  "name": "UIS display context exclusion area (withdrawn P59)",
  "origin": "main lab",
  "state": "closed in canon4.4 by P63: -[UIScreen _displayInfoProvider] needs a non-nil displayEdgeInfo in the loader's initialDisplayContext (UIKitCore +0xd5cce4); the host now serves UIKitServices' own +[UISApplicationSupportDisplayEdgeInfo defaultDisplayEdgeInfoForceInsets:YES] (subtype 2622: safe area 62/34, allowance 21) with the island exclusion area and subtype 2622. The app's provider is real, UIKit answers _exclusionArea itself and the tab bar's 13 pt offset is gone (best-fit 0 pt vs the device)."
 },
 {
  "name": "frostline setup: anonymous genuine runtime on Linux (canon4.8)",
  "origin": "orchestrator task 1 (setup spike)",
  "state": "canon4.8 MEASURED: H10 tools/frostline_setup.py, 23F77 arm64 pinned (archive a0872c9d = _Measurement); run 2 13.6 min (download interrupted at 3.44 GB and resumed), peak cache disk 27.4 GB, RSS 3.66 GB, all 524,052 files' sha256 = pinned manifest, inventory 52e92045 identical for 2 downloads and the Mac-copy import; vs runtime-full-23F77: same 524,052 files/317 symlinks/bytes, 3,005 sha samples equal, +30 empty dirs. Open: legal review; second build row; seal-time RSS (lab 2's in-memory manifest)."
 },
 {
  "name": "Full-runtime base layer in canon (canon4.8)",
  "origin": "orchestrator task 2; lab 2 glass-parity 0022/0023",
  "state": "canon4.8: P76 (lab 2 0023) + P79 (no layer private/var: darlingserver aborted at prefix setup with the complete layer) + P80 (layer/plan cache: darlingserver 52.8 s miss -> 43.7 s hit; canon4.7 9.5-13 s). Default on (nortbase = off). DemoApp flows c4.8-1..3: canon4.6 step results, 0 faults/aborts/watchdog kills. Frames (rows 60-873): with the layer (c4.8-1..3) vs without (c4.8-4, c4.8-5) within run-to-run noise; the Map capture is byte-identical below the status bar in c4.8-1..3, c4.8-5 and canon4.6 c4.6-1..3 (c4.8-4 alone caught the back button in its outline state). The layer is ON by default for --app and opt-in (rtbase) for DemoApp, which needs nothing from it and skips its ~20 s launch cost. Bluesky and Ice Cubes interactive via frostline up --app. Open: the view build's ~25 s (29k links + self-check). canon4.9: P83 (view build, same record) + P84 (lazy layer entries, prefetched fingerprint): --app darlingserver warm 31.3 -> 22.4 s (Ice Cubes), 31.4 -> 22.6 s (Bluesky); first frame 39.8 -> 31.1 s / 36.8 -> 28.1 s. Cold (drop_caches) 71-72 s to darlingserver: the P80 fingerprint find (~50 s from disk). Open: the ~13 s view build (template) and the cold walk."
 },
 {
  "name": "60-minute CLI soak (canon4.8)",
  "origin": "orchestrator task 5",
  "state": "canon4.8 MEASURED c4.8-s60 (recipe a1247284, base layer on, frostline up --minutes 60 --sigtrace, soak48.sh = soak47 wide cycles): alive at the bound, 33 cycles (32 priced), tap->Buy 2.10/2.73/3.56 s, Sell 2.79/3.22/3.99 s; slopes min 10-60: app threads -10.5/h (48-76), app epoll 0.0/h, DisplayHost RSS +3.1 MB/h (PSS +3.3; 302-396 MB), darlingserver RSS +0.6 MB/h, app RSS +1.42 GB/h (Hermes heap, app-side); one app pid; no signal before the teardown. doctor 1.1.1 says ended: bound at 3600 s but merges c4.6-s60 and c4.7-rk60 files into this run (run-name suffix match; its 2 hang findings are c4.7-rk60 snapshots): doctor bug, open. canon4.9: see \"60-minute CLI soak (canon4.9)\"."
 },
 {
  "name": "60-minute CLI soak (canon4.9)",
  "origin": "canon4.9 validation",
  "state": "canon4.9 MEASURED c4.9-s60 (recipe 1121e67a, core a15d23af, soak48.sh): alive at the bound, 33 cycles (32 priced), tap->Buy 2.00/2.58/3.17 s, Sell 2.71/3.08/3.60 s; slopes min 10-60: app threads -4.2/h (47-79), app epoll -0.1/h, DisplayHost RSS +7.5 MB/h (PSS +8.1; 202-309 MB), darlingserver RSS -0.1 MB/h, app RSS +1.43 GB/h (Hermes heap, app-side); one app pid. Not repeated on the final core (it adds the compiled getattrlist helper and P85, default off): flows c4.9-4..6, r5 60/60, tests and smokes ran there."
 },
 {
  "name": "DemoApp flows c4.9-1..3 (canon4.9)",
  "origin": "canon4.9 validation",
  "state": "canon4.9 MEASURED: first core a15d23af (recipe 1121e67a): c4.9-1..3 first UI 31.7/29.7/32.7 s, home 95.0/46.2/79.8 s; final core fda51906 (recipe d97902a1): c4.9-4..6 first UI 38.8/43.9/33.2 s, home 303.9/46.5/320.9 s (canon4.8 c4.8-5: 320 s; INFERRED the same slow-home class, msgh78 8192 in both). Every run has canon4.8 step results (event-detail, back, search), 18 captures, 0 native faults, aborts, SIGABRT, watchdog kills or darlingserver terminations; bundle 9650f59c. c4.9-x1/x2 are invalid: the frame monitor read the previous launch stderr (T0-60 s window, fixed in H11)."
 },
 {
  "name": "frostline test: XCTest / Swift Testing on Linux (canon4.9)",
  "origin": "lab 3 verdict23/24 (0166-0176) + canon4.9 H11",
  "state": "canon4.9 MEASURED: frostline test + MCP tool test (H11), additions-xct cd8696a9 (= lab 3 xct4 file for file), D48-D53 (lab 3 0168/0170/0172/0175/0176+0176b; libsystem_pthread rebuilt), P82 (0166). Ice Cubes ModelsTests 7/7 (c4.9-xt2 55.2 s, MCP c4.9-xt3-mcp 53.0 s) = lab 3. Not carried: 0173 (UIKitCore bundle rebase; does not apply on canon's resource view), lab 3 verdict25 (0177 HID-tolerant connections, 0180 host-system CF). Lab 3's remaining blockers: BackBoardServices invalidation exit, SQLite NULL-inode lock crash, CoreData dispatch_group_wait and CollectionView hangs."
 },
 {
  "name": "SwiftUI text invisible: UIKit system colours clear (canon4.9)",
  "origin": "canon4.9 (task 2) + lab 2 0021 additions-car",
  "state": "canon4.9 CLOSED for --app: the text was in the field (type reads it back), but label/secondaryLabel/systemBlue/systemRed resolved to 0,0,0,0 ('Unable to lookup color N in CoreUI'), so SwiftUI text, placeholders, SF Symbols and typed text were invisible (Ice Cubes c4.8-w-ic). additions-car (lab 2 mkcar.py, receipt 4921dadf = lab 2) is now the default for --app (nocar = off): label.light 0,0,0,1, Ice Cubes draws typed text and the live mastodon.social instance card (c4.9-w-ic), Bluesky draws its username field (c4.9-w-bsky3). Open: the software keyboard never appears; Bluesky ignores the first tap after launch (2/2, INFERRED app timing)."
 },
 {
  "name": "frostline down 82 s (canon4.9)",
  "origin": "canon4.9 (task 4/stress)",
  "state": "canon4.9 CLOSED: a circular wait (run.sh waited 60 s for the app unit whose runner waited for the DNS-SD serve.py that run.sh killed afterwards) plus P70's 60 s relaunch grace on the killed app. H11 run.sh order + P81 teardown marker: down 82.2 -> 21.3/21.3/22.4 s (55 cycles); a failed launch now ends at once."
 },
 {
  "name": "frostline-doctor run-name merge (canon4.9)",
  "origin": "canon4.8 soak report",
  "state": "canon4.9 CLOSED: doctor 1.1.2 sibling discovery (whole-token run number, files only, nothing owned by another run dir). c4.8-s60: 66 -> 32 inputs, 36 -> 0 foreign, the c4.7-rk60 findings gone. tests/test_siblings.py."
 },
 {
  "name": "lab 2 glass generality 0024 (canon4.9 -> canon4.10)",
  "origin": "lab 2 glass-parity 0024 (recipe 17979e74)",
  "state": "not carried in canon4.9: built on lab 2's own P80-P87 numbering, 9 files fail git apply --check on canon. First on the canon4.10 list (appearance from scene settings, per-appearance glass matrix, .car system colours for SwiftUI, bundle-image fallback, Artwork.bundle resource-view fix). Lab 2 notes the software keyboard never appears in its probe (same as canon). canon4.10 DONE: 0014/0016/0018 = P86, 0024 = P87, 0025 glass = P88 (cherry-picked from lab 2, conflicts resolved); DemoApp vs device = lab 2 phase L within 1 MAE (c4.10-cv1); probe v1 20/22 with the phase L scores to two decimals. Phase M (0027) -> canon4.11."
 },
 {
  "name": "Alpha packaging plan (canon4.9)",
  "origin": "canon4.9 task 6",
  "state": "a private note + install.sh (--check on the main lab: 10 would change, 1 fails: no build.sh; nothing changed). Blockers B1-B13 (legal; runtime/additions from frostline setup only; XCTest platform files from the user's Xcode; prebuilt provider binaries; reproducible build; paths/CPUs; fresh-VM test needs orchestrator approval; Mac re-check; docs; CI; renames; keyboard/WebKit/crashes; cold-start layer image). canon4.10: self-contained installed kit (frostline-kit-canon4.10.tar, reproducible), install.sh I1-I9, QUICKSTART, selftest; ALPHA-PLAN.md checklist B2/B3/B4/B6/B13 done, B5 partial, B7 ready for the fresh-VM retest."
 },
 {
  "name": "60-minute CLI soak (canon4.10)",
  "origin": "canon4.10 validation",
  "state": "canon4.10 MEASURED c4.10-s60 (frostline up --minutes 60, soak48.sh, final recipe): alive at the bound, one app pid, 33 cycles (32 priced), Buy 1.88/2.60/3.31 s, Sell 2.61/3.05/3.79 s; slopes app threads -7.4/h, app epoll +0.2/h, DisplayHost RSS +4.6 MB/h (PSS +3.9), darlingserver RSS -9.9 MB/h, app RSS +1.35 GB/h (Hermes heap, app-side); 0 native faults."
 },
 {
  "name": "DemoApp flows c4.10-1..3 (canon4.10)",
  "origin": "canon4.10 validation",
  "state": "canon4.10 MEASURED (final recipe, P109): c4.10-1/2/3 first UI 33.2/40.0/41.9 s, home 48.2/57.2/44.6 s, prices page/Buy/Sell 2.01/3.01/3.52, 2.01/3.26/3.52, 2.01/2.26/3.26 s; 5 captures each; 0 native faults, 0 SIGABRT, 0 watchdog kills. Earlier runs with P98 hosting on (c4.10-*hog, *p107pre) froze: evidence for P109."
 },
 {
  "name": "Installed mode: self-contained kit (canon4.10)",
  "origin": "orchestrator fresh-VM test (FRESH-VM-TEST.md) + lab 4 gaps",
  "state": "canon4.10 MEASURED on the main lab: unpacked kit + fresh 0700 state + setup derive (9 trees, 23.7 s, 2.9 GB, every pinned receipt reproduced); probe up/down ok, KsApi 345/345 installed; bpftrace audit 0 lab-path opens/execs. No Apple file in the kit. Open: the orchestrator fresh-VM retest; B5 from-scratch build."
 },
 {
  "name": "Software keyboard (canon4.10)",
  "origin": "canon4.10 P98/P107/P109",
  "state": "Root cause MEASURED: the keyboard window lives in a _UIKeyboardWindowScene whose context SpringBoard composites at the app scene's keyboard placeholder layer; P98 hosts it (keyboard draws, key taps type). Hosting stopped the owned frame loop in the Bluesky/Ice Cubes smokes and froze 6 of ~21 DemoApp launches (launch-time keyboard transient): P109 makes it opt-in (kbhost). STOPGAP; canon4.11 fixes the stall. Typing works in every mode."
 },
 {
  "name": "DemoApp display freeze (canon4.10)",
  "origin": "canon4.10 validation",
  "state": "canon4.10 MEASURED: 6 of ~21 DemoApp launches froze (no first frame or the splash frozen) while P98 hosted keyboard contexts by default; the owned frame loop stopped at the keyboard-context host line (flows, sh5-7, Bluesky/Ice Cubes smokes 0 frames after it). After P109 (hosting opt-in): 0 of 8 CLI cycles (sh30-37), 0 of 3 flows, the soak and both smokes rendered. Root cause of the stall open (canon4.11 item 3)."
 },
 {
  "name": "Cold --app start (canon4.10 P97)",
  "origin": "canon4.10",
  "state": "MEASURED: Ice Cubes cold first frame 79.6 -> 40.2 s, Bluesky 76.5 -> 36.6 s; warm unchanged (31.8 / 29.9 s). STOPGAP label (audit rank 14): a hit proves the fast key + one 1/32 slice; the full check runs in the background."
 },
 {
  "name": "Slow homes 304/321 s (canon4.9)",
  "origin": "canon4.9 c4.9-4/6, canon4.8 c4.8-5",
  "state": "canon4.10: not reproduced (DemoApp homes 40-46 s whenever frames flowed). Traces of the slow runs equal the fast run apart from a ~265-289 s wait for the home data; a runaway canon4.9-session glob process (1 CPU, affinity 0-7) ran during them and was stopped; a 1-CPU busy loop does not reproduce it. INFERRED app/backend-side or that process's file-system walk; documented."
 },
 {
  "name": "Host-rendered map fallback (lab 2 0028, canon4.11)",
  "origin": "lab 2 a private note (P111-P111h, recipe 77ad2c64)",
  "state": "Not in canon4.10 (orchestrator): listed for canon4.11. Labelled \"host-rendered map fallback\": maplibre-native linux-arm64 on Mesa llvmpipe in a private Xvfb drives a CALayer under the MapLibre annotations; lab 2 MEASURED 9.7 ms p50 render, SSIM 0.995/0.986 vs the Mac, 0 faults. It does not satisfy demoapp.acceptance.json's native Metal gate."
 }
]




_VERDICTS = []   # lab 4 L4-0050: verify (not seal) reuses identity-keyed full-hash verdicts (tools/verdict_store.py)


def sha(path):
    if _VERDICTS and _VERDICTS[0] is not None:
        return _VERDICTS[0].sha(path)
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def tree(root, exclude=('.git', '__pycache__')):  # canon4.7: byte-compiled caches are rewritten on import
    return {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob('*'))
            if p.is_file() and not any(part in exclude for part in p.relative_to(root).parts)}


EVIDENCE_DIRS = {'observed', 'metadata', 'exec', 'tests', 'clips'}


def kit_evidence(rel):
    """True for a file under runtime/ (REL, relative to it) that is a lab's evidence or a test, never a launch input: run
    records (observed/, metadata/, exec/, clips/ and *.stdout/*.stderr) and tests (tests/, test_*.py, *.hex, the cache-trie
    fixtures). The one rule for what of runtime/ ships: neither the seal's sources nor a kit carry these (scrub gate 12-14)."""
    p = PurePosixPath(rel)
    return (not EVIDENCE_DIRS.isdisjoint(p.parts[:-1]) or (p.name.startswith('test_') and p.suffix == '.py')
            or p.suffix in ('.stdout', '.stderr', '.hex') or p.parts[-3:-1] == ('fixtures', 'cache-trie'))


def runtime_sources(runtime):
    """{rel: sha} of the runtime/ files a kit ships: the tree without kit_evidence."""
    return {rel: digest for rel, digest in tree(runtime).items() if not kit_evidence(rel)}


def tree_digest(root):
    return hashlib.sha256(json.dumps(tree(root), sort_keys=True).encode()).hexdigest()


_GIT_INDEX = []   # lab 4 L4-0082: verify's private refreshed index copies (state dir), or empty (the repository's own index)


def _private_index(repo):
    """lab 4 L4-0082: a sealed kit is read-only, so `git status`/`git diff` can never write back the stat data they refresh
    and re-read and re-hash every stale entry's content on every verify (MEASURED: darling `git status` 2.84 s after a
    page-cache drop, 0.10 s with a refreshed copy). Verify uses a copy of the repository's own index, refreshed once by
    `git update-index --refresh` into the owner-only state dir and keyed to the original index's digest. Entries are the
    same; only the cached stat data is current, which is what git itself keeps in a writable repository. Any file change
    alters its stat data (ctime cannot be set back), so git re-hashes it exactly as with the original index."""
    if not _GIT_INDEX:
        return None
    try:
        gd = subprocess.run(['git', 'rev-parse', '--absolute-git-dir'], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
        data = (Path(gd) / 'index').read_bytes()
        key = hashlib.sha256(str(Path(repo).resolve()).encode() + b'\0' + hashlib.sha256(data).digest()).hexdigest()[:32]
        out = _GIT_INDEX[0] / (key + '.index')
        if not out.is_file():
            tmp = _GIT_INDEX[0] / ('.%s.%d.tmp' % (key, os.getpid()))
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
                f.write(data)
            subprocess.run(['git', 'update-index', '-q', '--refresh'], cwd=repo, capture_output=True,
                           env=dict(os.environ, GIT_INDEX_FILE=str(tmp)))
            os.replace(tmp, out)
        return out
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None


def git(repo, *args):
    env = None
    if args and args[0] in ('status', 'diff', 'ls-files'):
        idx = _private_index(repo)
        env = dict(os.environ, GIT_INDEX_FILE=str(idx)) if idx else None
    return subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True, check=True, env=env).stdout.strip()


def base_commit(repo):
    """The commit a tree's series starts after: its `base` tag, else its one root commit. A tree from a release source
    (one commit, or a base commit and the series on it) has no tag and needs none; two root commits are refused."""
    tagged = subprocess.run(['git', 'rev-parse', '--verify', '-q', 'base^{commit}'], cwd=repo, capture_output=True, text=True)
    if tagged.returncode == 0:
        return tagged.stdout.strip()
    roots = git(repo, 'rev-list', '--max-parents=0', 'HEAD').split()
    if len(roots) != 1:
        raise SystemExit('seal: %s has no base tag and %d root commits; tag its base' % (repo, len(roots)))
    return roots[0]


def tree_record(repo):
    """a source tree's recipe entry: its head, tree id, base commit and the subjects of the series on that base"""
    base = base_commit(repo)
    return {'path': str(repo), 'head': git(repo, 'rev-parse', 'HEAD'), 'tree': git(repo, 'rev-parse', 'HEAD^{tree}'),
            'base': base, 'series': git(repo, 'log', '--reverse', '--format=%s', base + '..HEAD').splitlines()}


def _runtime_base(runtime, fingerprint):
    """The sealed genuine RuntimeRoot base layer: the runtime `frostline setup` sealed whose RuntimeRoot the inputs' `runtime`
    names. Its receipt (in the folder above) must say complete and be of FINGERPRINT (the runtime descriptor's pin); the setup
    record beside that folder, when setup wrote one, must name the same receipt."""
    root = Path(runtime)
    path = root.parent
    if root.name != 'RuntimeRoot' or not (path / 'receipt.json').is_file():
        raise SystemExit("seal: the inputs' 'runtime' %s is not the RuntimeRoot of a runtime frostline setup sealed (no %s)"
                         % (root, path / 'receipt.json'))
    layer = json.loads((path / 'receipt.json').read_text())
    if layer.get('complete') is not True:
        raise SystemExit("seal: the inputs' 'runtime': %s/receipt.json does not say complete" % path)
    if layer.get('inventory_sha256') != fingerprint:
        raise SystemExit("seal: the inputs' 'runtime' is of fingerprint %s; this tree pins %s"
                         % (str(layer.get('inventory_sha256'))[:12], fingerprint[:12]))
    out = {'path': str(path), 'receipt_sha256': sha(path / 'receipt.json'), 'label': layer.get('label'),
           'runtime_version': layer.get('runtime_version'), 'runtime_build': layer.get('runtime_build'),
           'entries': layer['entries'], 'files': layer['files'], 'symlinks': layer['symlinks'], 'directories': layer.get('directories'),
           'bytes': layer['bytes'], 'complete': layer['complete'], 'manifest_sha256': layer['source_full_manifest_sha256'],
           'inventory_sha256': layer['inventory_sha256'], 'stat_digest': layer['stat_digest'],
           'use': 'default (VARIANT nortbase = off): --runtime-base-layer; the resource view serves layer entries the composed '
                  'runtime lacks; composed runtime and additions keep precedence (the DemoApp closure is a subset)'}
    setup = path.with_name(path.name + '.setup.json')
    if setup.is_file():
        prov = json.loads(setup.read_text())
        if prov.get('receipt_sha256') != out['receipt_sha256']:
            raise SystemExit('seal: %s names another receipt than %s/receipt.json' % (setup, path))
        out['setup'] = {'path': str(setup), 'sha256': sha(setup), 'source': prov.get('source'),
                        'setup_version': prov.get('setup_version'), 'key': prov.get('key'),
                        'archive_sha256': (prov.get('asset') or {}).get('measurement_sha256_hex'),
                        'receipt_sha256_matches': True}
    return out


def derived_tree(derived, folder):
    """DERIVED/FOLDER/tree, an additions tree derive_inputs.py wrote, after the check that its receipt is the one FOLDER's
    derive.json records."""
    tree_dir = Path(derived) / folder / 'tree'
    try:
        want = (json.loads((Path(derived) / folder / 'derive.json').read_text()).get('files') or {}).get('files/receipt.json')
    except (OSError, ValueError):
        raise SystemExit("seal: the inputs' 'derived' folder %s has no %s/derive.json: derive_inputs.py derive writes it from "
                         'your runtime' % (derived, folder)) from None
    if not (tree_dir / 'receipt.json').is_file() or sha(tree_dir / 'receipt.json') != want:
        raise SystemExit("seal: the inputs' 'derived' folder has no %s/tree whose receipt.json its derive.json records" % folder)
    return tree_dir


def rnskia_tree(cache):
    """CACHE/rnskia, the React Native Skia headers kit/fetch_rnskia.py made from its pinned npm archive, after the check of
    the tree's digest against that script's pin."""
    spec = importlib.util.spec_from_file_location('seal_fetch_rnskia', STACK / 'kit/fetch_rnskia.py')
    assert spec is not None and spec.loader is not None
    fr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fr)
    tree_dir = Path(cache) / 'rnskia'
    if not tree_dir.is_dir() or tree_digest(tree_dir) != fr.TREE_SHA256:
        raise SystemExit("seal: the inputs' 'cache' has no rnskia/ of digest %s: run kit/fetch_rnskia.py %s"
                         % (fr.TREE_SHA256[:12], cache))
    return tree_dir


def harness_record(inputs, root):
    """the harness a kit ships, pinned file by file: the provider's runtime/ for a tree seal, the inputs' `harness` (the
    lab's frozen copy, the one its launch inputs pin) for a lab"""
    folder = Path(inputs['harness']) if 'infra' in inputs else root / 'runtime'
    missing = [rel for rel in HARNESS_FILES if not (folder / rel).is_file()]
    if missing:
        raise SystemExit("seal: the harness folder %s (the inputs' 'harness' with 'infra', else the provider's runtime/) has "
                         'no %s' % (folder, ', '.join(missing)))
    return {'path': str(folder), 'files': {rel: sha(folder / rel) for rel in HARNESS_FILES}}


def tree_recipe(inputs):
    """where a tree seal writes its recipe: the inputs' work folder (the committed stack/core.json is the lab's)"""
    return Path(inputs['work']) / 'recipe/core.json'


def provider(infra):
    """the provider checkout for the inputs' `infra`: a lab tree's frostline/, else the checkout this stack/ sits in"""
    return CHECKOUT if infra is None else PROVIDER


def series_tree(inputs, root):
    """the checkout whose canon/darling/series the core was composed from, for the seal's own series digest: a tree seal's
    provider; on a lab the inputs' `darling_tools` (the candidate's canon/darling, build.sh's composed checkout), never the
    lab tree's provider frostline/, an older checkout without core_public.py (12-14, lab 3 seal red on #3093 048791c45)"""
    if 'infra' not in inputs:
        return root
    if 'darling_tools' not in inputs:
        raise SystemExit("seal: a lab seal names the candidate's canon/darling as the inputs' 'darling_tools': its series is "
                         "the one the core was built from")
    return Path(inputs['darling_tools']).resolve().parents[1]


def core_darling(core):
    """a tree seal's darling_tree: the Darling source the core was built from, as core_public.py build recorded it in the
    core folder (core-public.json: the composed series' git tree on the replayed base)"""
    path = Path(core) / 'core-public.json'
    try:
        rec = json.loads(path.read_text())
    except (OSError, ValueError):
        rec = None
    if not isinstance(rec, dict) or rec.get('kind') != 'frostline-core-public' or not rec.get('series_head_tree'):
        raise SystemExit("seal: the inputs' 'core' folder %s has no core-public.json of a core build: a tree seal records the "
                         'Darling source the core was built from, which core_public.py build writes there' % core)
    return {'path': str(path), 'sha256': sha(path), 'tree': rec['series_head_tree'],
            **{k: rec[k] for k in ('replayed_base', 'series_at', 'build_only') if k in rec}}


def _runner(name, source_root):
    path = STACK / 'runner' / name
    source = source_root / 'runtime/app-runner/run.py'
    digest = sha(path)
    implementation_digest = sha(source)
    gen = json.loads(path.with_suffix('.py.gen.json').read_text())
    assert (gen['source_sha256'] == implementation_digest and gen['output_sha256'] == digest
            and digest == sha(STACK / 'runner/entrypoint.py')), (
                f'{name} or its implementation differs from the deployed entry point; '
                'run runner/gen_runner.py and runner/gen_xct49.py')
    return {'path': str(path), 'sha256': digest, 'implementation_sha256': implementation_digest, 'generated': gen}


def _xct(derived, runner_root):
    """Seal the XCTest configuration helper (its source and pin from the tree, its dylib the one derive_inputs.py built,
    derived/xct) and, for a lab (RUNNER_ROOT its provider), the XCTest entry point. The XCTest additions are each user's
    own (frostline setup derives them)."""
    helper = json.loads((STACK / 'xct/helper.json').read_text())
    dylib = Path(derived) / 'xct' / helper['dylib']
    if not dylib.is_file() or sha(dylib) != helper['sha256']:
        raise SystemExit("seal: the inputs' 'derived' folder has no xct/%s of the sha256 stack/xct/helper.json pins" % helper['dylib'])
    assert sha(STACK / 'xct' / helper['source']) == helper['source_sha256']
    return {**({'xct_runner': _runner('xct-run.py', runner_root)} if runner_root is not None else {}),
            'xct_helper': dict(helper, path=str(dylib), files={k: v for k, v in tree(STACK / 'xct').items() if k != helper['dylib']})}


CORE_KIND = 'fastloop-diagnostic-incremental-core'
# what a release seal's recipe and kit say (F1): the seal checks the core's series against the tree it seals, and nothing
# outside the builder's hands vouches for that tree yet. Never "verified" until a published per-release digest exists.
RELEASE_CLAIM = 'release claim, not verified against a published digest'


def public_evidence(core, receipt, folder):
    """what in a core record says it came from core_public.py record, whatever its build.route says: deleting the route
    never makes a public core a lab core. Only fields the lab route never writes count: `inputs` is not one, because
    build_canon3 starts its core.json from the o2 base record (fastloop-speed/o2/core.json), which carries the workqueue
    inputs; counting it refused every lab core (12-14, lab 3 build red on 9100df6ed after #2866). Nor is darling_tree's
    series_digest: both routes compose the series by core_public.py's order and record its digest (one core route, 12-14)"""
    arts = (core.get('build') or {}).get('artifacts') or {}
    tree = core.get('darling_tree') or {}
    return [why for why, seen in (
        ('core-public.json', (Path(folder) / 'core-public.json').exists() or os.path.islink(Path(folder) / 'core-public.json')),
        ('core_public', 'core_public' in core),
        ("label 'core-public'", (core.get('build') or {}).get('label') == 'core-public'),
        ("the receipt's route", receipt.get('route') is not None),
        ('a relative artifact path', any(not Path(str(a.get('path'))).is_absolute() for a in arts.values())),
        ('a series account', any(k in tree for k in CORE_SERIES))) if seen]


def core_route(core, receipt, folder):
    """-> (route, problem): 'public' for a core core_public.py recorded, 'lab' for one build_canon3 wrote (absolute lab paths,
    no public field). A core with public evidence and no public route, or another route, is a problem, never a lab core."""
    route = (core.get('build') or {}).get('route')
    if route == 'public':
        return 'public', None
    if route is not None:
        return None, 'unknown build.route %s: %s' % (json.dumps(route), folder)
    why = public_evidence(core, receipt, folder)
    if why:
        return None, 'a public core without build.route public (%s): %s' % (', '.join(why), folder)
    return 'lab', None


def core_problems(core_path, inputs_json):
    """what is wrong with the core folder of CORE_PATH (core_record.py writes it): every build.artifacts file (a relative
    path is in the core folder) against its sha256, the receipt against diagnostic_receipt, the core and the receipt of kind
    CORE_KIND and passed (always: a missing or other kind is a problem), the route (core_route), and for a public core
    (core_public.py record) core-public.json against core.json's core_public, the receipt's artifacts against core.json's,
    each artifact path inside the core folder, and core.json's inputs against INPUTS_JSON, the arm-workqueue/inputs.json of
    the tree the kit is built from (a cached core never meets a kit with newer inputs)"""
    folder = Path(core_path).parent
    out = []

    def digest(path):
        try:
            return sha(path)
        except OSError as error:
            out.append('missing: %s (%s)' % (path, error))

    def matches(path, want, what):
        got = digest(path)
        if got is not None and got != want:
            out.append('differs: %s (%s)' % (path, what))

    try:
        core = json.loads(Path(core_path).read_text())
        receipt = json.loads((folder / 'fastloop-build-receipt.json').read_text())
        arts = core['build']['artifacts']
    except (OSError, ValueError, KeyError, TypeError) as error:
        return ['core record unreadable: %s' % error]
    route, problem = core_route(core, receipt, folder)
    if problem:
        out.append(problem)
    for rel, art in arts.items():
        if route == 'public' and (Path(art['path']).is_absolute() or '..' in Path(art['path']).parts):
            out.append('public core names an artifact outside its folder (%s): %s' % (art['path'], folder))
            continue
        matches(folder / art['path'], art['sha256'], 'core artifact ' + rel)
    matches(folder / 'fastloop-build-receipt.json', core.get('diagnostic_receipt'), "core.json's diagnostic_receipt")
    if (core.get('kind') != CORE_KIND or receipt.get('kind') != CORE_KIND or receipt.get('passed') is not True
            or core.get('passed') is not True):
        out.append('core receipt is not a passed %s (core kind %s, receipt kind %s): %s' % (
            CORE_KIND, json.dumps(core.get('kind')), json.dumps(receipt.get('kind')), folder))
    if route == 'public':
        matches(folder / 'core-public.json', core.get('core_public'), "core.json's core_public")
        if receipt.get('artifacts') != arts:
            out.append("core receipt's artifacts are not core.json's: %s" % folder)
        try:
            same = core.get('inputs') == json.loads(Path(inputs_json).read_text())
        except (OSError, ValueError) as error:
            same = False
            out.append('missing: %s (%s)' % (inputs_json, error))
        if not same:
            out.append("core.json's inputs are not %s: the core was built from other workqueue inputs" % inputs_json)
    return out


# where a public core's series was read (core_public.py compose, copied by record into core.json's darling_tree): the recipe
# shows it, so a series from another commit than the release's pinned files is never presented as the release's.
# series_release and series_private_commit are the export's release claim (export.py --version: the version and the commit it
# exported, canon/darling/series-at.json); the kit carries them in stack/core.json, where release.py promote reads them.
CORE_SERIES = ('release_series', 'series_release', 'series_source', 'series_at', 'series_private_commit')


def series_claim(tree, release, not_a_release):
    """a public core's series in the recipe: a RELEASE seal (RELEASE given) refuses unless the core says release_series true
    and series_release RELEASE, and records `release` RELEASE (the only source of the kit's release label) with
    release_claim RELEASE_CLAIM; a CONTRIBUTOR seal (NOT_A_RELEASE) records not_a_release. There is no third way."""
    claim = {k: tree.get(k) for k in CORE_SERIES}
    if not_a_release:
        if release:
            raise SystemExit('seal: --release and --not-a-release: a seal is one of the two')
        claim['not_a_release'] = 'not a release series, built from %s' % tree.get('series_at')
        return claim
    if not release:
        raise SystemExit('seal: a public core needs --release X.Y.Z (a release seal) or --not-a-release (a contributor seal)')
    if tree.get('release_series') is not True or tree.get('series_release') != release:
        raise SystemExit('seal: refused as a release %s seal: the core says release_series=%s series_release=%s (seal it with '
                         '--not-a-release, or build the release\'s own series)' % (release, json.dumps(tree.get('release_series')),
                                                                                  json.dumps(tree.get('series_release'))))
    return dict(claim, release=release, release_claim=RELEASE_CLAIM)


def series_problems(recipe):
    """the recipe's route, series digest and series claim against its core record, as verify re-reads them: the recipe's
    route is the route the core record gives (core_route: a public record whose recipe says nothing is a problem, not a lab
    core); every recipe pins its core record's series digest, in its core entry and in its darling_tree alike; a public
    core's recipe also holds exactly the claim series_claim writes for its own release or mark (an edited, dropped or added
    mark is a problem) and the core record's series fields, and a lab core's recipe holds no claim; the recipe pins the
    report its seal needs (report_of), unchanged, holds it in its darling_tree, and holds no other"""
    entry = recipe['core']
    series = entry.get('series')
    try:
        core = json.loads(Path(entry['path']).read_text())
        receipt = json.loads(Path(entry['build_receipt']['path']).read_text())
    except (OSError, ValueError, KeyError, TypeError) as error:
        return ['core record unreadable: %s' % error]
    route, problem = core_route(core, receipt, Path(entry['path']).parent)
    if problem:
        return [problem]
    if (entry.get('route') or 'lab') != route:
        return ['the recipe\'s core route %s is not its core record\'s (%s)' % (json.dumps(entry.get('route')), route)]
    if (route == 'public') != (series is not None):
        return ['the recipe\'s core route %s and its series claim disagree' % json.dumps(entry.get('route'))]
    out = []
    tree = core.get('darling_tree') or {}
    digest = entry.get('series_digest')
    if not isinstance(digest, dict) or tree.get('series_digest') != digest:
        out.append('the recipe\'s core series_digest is not its core record\'s')
    if (recipe.get('darling_tree') or {}).get('series_digest') != digest:
        out.append('the recipe\'s darling_tree series_digest is not its core series_digest')
    needed = report_of(route, series is not None and 'not_a_release' in series)
    for key, name in REPORTS.items():
        pin, recorded = entry.get(key), (recipe.get('darling_tree') or {}).get(key)
        if (pin is not None) != (key == needed):
            out.append('the recipe pins %s %s of its core' % (('no', name) if pin is None else ('a', name + ', which its seal does not take,')))
        elif pin is None:
            if recorded is not None:
                out.append('the recipe\'s darling_tree %s is pinned by no core entry' % key)
        else:
            report, problem = pinned_report(pin, name)
            if problem:
                out.append(problem)
            elif recorded != report:
                out.append('the recipe\'s darling_tree %s is not its core\'s %s' % (key, name))
    if series is None:
        return out
    try:
        want = series_claim({k: series.get(k) for k in CORE_SERIES}, series.get('release'), 'not_a_release' in series)
    except SystemExit as error:
        return out + ['the recipe\'s series claim does not hold: %s' % error]
    if want != series:
        out.append('the recipe\'s series claim is not the one its seal writes')
    if any(tree.get(k) != series.get(k) for k in CORE_SERIES):
        out.append('the recipe\'s series claim is not its core record\'s series')
    return out


def tree_series_digest(root):
    """the series digest {order, files} of the tree at ROOT, computed here and never taken from a build's record: its series
    files, canon/stack/core.json and canon/darling/superseded.json copied once (regular files only) and hashed as copied, in
    the order core_public.py's series_order gives them (the seed, then the rest in name order, the superseded left out)"""
    import importlib.util
    import shutil
    import tempfile
    root = Path(root)
    spec = importlib.util.spec_from_file_location('seal_core_public', root / 'canon/darling/core_public.py')
    cp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cp)
    with tempfile.TemporaryDirectory(prefix='seal-series-') as d:
        d = Path(d)
        (d / 'series').mkdir()
        try:
            for name in cp.series_entries(root / 'canon/darling/series'):
                (d / 'series' / name).write_bytes(cp.read_regular(root / 'canon/darling/series' / name))
            for rel, dest in (('canon/stack/core.json', 'core.json'), ('canon/darling/superseded.json', 'superseded.json')):
                (d / dest).write_bytes(cp.read_regular(root / rel))
            seed, added = cp.series_order(d / 'core.json', d / 'series', cp.superseded_of(d / 'superseded.json'))
        except (OSError, ValueError, KeyError, cp.Refused) as error:
            raise SystemExit('seal: the series of %s cannot be read: %s' % (root, error))
        return {'order': [f.name for f in seed + added], 'files': {f.name: sha(f) for f in seed + added}}


# the reports a core folder holds beside its core.json, by the name the recipe and the kit's darling_tree give them:
# a release's core against a second build of it and against the last release's (canon/darling/core_check.py --out), and a lab
# core against core_public.py's of the same series (canon/darling/route_drift.py --out)
CORE_CHECK = 'core_check.json'
ROUTE_DRIFT = 'route_drift.json'
REPORTS = {'core_check': CORE_CHECK, 'route_drift': ROUTE_DRIFT}


def report_of(route, not_a_release):
    """which of REPORTS a seal needs. A release ships a core core_public.py built, which anybody can build again: its check
    compares two such builds. A lab core is another route's, compared with core_public.py's. A contributor's kit is no
    release and needs none."""
    return 'route_drift' if route != 'public' else None if not_a_release else 'core_check'


def load_report(folder, name, how):
    """(the report NAME of the core folder FOLDER, its pin {path, sha256}), refused when there is none that can be read"""
    path = Path(folder) / name
    if not path.exists() and not os.path.islink(path):
        raise SystemExit('seal: the core is refused: it has no %s beside its core.json (%s)' % (name, how))
    try:
        data = path.read_bytes()
        report = json.loads(data)
    except (OSError, ValueError) as error:
        raise SystemExit('seal: the core is refused: its %s cannot be read: %s' % (name, error))
    return report, {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}


def darling_module(name, series_tree):
    """canon/darling/NAME.py of SERIES_TREE, the checkout whose series the seal read"""
    spec = importlib.util.spec_from_file_location('seal_' + name, Path(series_tree) / 'canon/darling' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, ImportError) as error:
        raise SystemExit('seal: %s.py of %s cannot be read: %s' % (name, series_tree, error))
    return module


def core_check(folder, digest, series_tree, release, artifacts):
    """the core entry's pin of the core check in FOLDER, refused unless it passed for this very core: the series DIGEST, the
    RELEASE, ARTIFACTS ({recorded path: {sha256}} of the core record), and the changes SERIES_TREE's core-changes.json names"""
    report, pin = load_report(folder, CORE_CHECK, 'canon/darling/core_check.py --out: the core built twice, and compared with '
                              'the last release\'s; only a contributor seal (--not-a-release) takes a core without one')
    cc = darling_module('core_check', series_tree)
    problems = []
    if not isinstance(report, dict) or report.get('passed') is not True:
        problems.append('did not pass')
    else:
        if report.get('series_digest_sha256') != cc.canonical_sha(digest):
            problems.append('was run on another series digest than the core\'s')
        if report.get('release') != release:
            problems.append('is for release %s, not %s' % (json.dumps(report.get('release')), release))
        if report.get('artifacts') != {n: (artifacts.get(rel) or {}).get('sha256') for n, (_, rel) in cc.cp.ARTIFACTS.items()}:
            problems.append('was run on other artifacts than the core\'s')
        try:
            named = cc.changes_file(Path(series_tree) / 'canon/darling' / cc.CHANGES.name)
        except cc.Missing as error:
            raise SystemExit('seal: the core is refused: %s' % error)
        rows = lambda changes: sorted(changes or [], key=lambda c: json.dumps(c, sort_keys=True))  # noqa: E731
        last = report.get('last') or {}
        if {k: last.get(k) for k in named['last']} != named['last'] or rows(last.get('changes')) != rows(named['changes']):
            problems.append('was run with another core-changes.json than this tree has')
    if problems:
        raise SystemExit('seal: the core is refused: its %s %s' % (CORE_CHECK, '; it '.join(problems)))
    return pin


def route_drift_problems(report, digest, canonical_sha):
    """what in the drift report REPORT refuses a core of series digest DIGEST: the routes' artifacts not equal, or a report run
    on another series digest (series_digest_sha256 against CANONICAL_SHA(DIGEST), route_drift.py's own canonical JSON)"""
    if not isinstance(report, dict):
        return ['its %s is no drift report' % ROUTE_DRIFT]
    out = []
    if report.get('equal') is not True:
        arts = report.get('artifacts') if isinstance(report.get('artifacts'), dict) else {}
        differ = sorted(n for n, a in arts.items()
                        if not isinstance(a, dict) or any(v for k, v in a.items() if k.endswith(('_only_lab', '_only_public'))))
        out.append('its %s says the two routes\' artifacts differ (equal %s%s)' % (
            ROUTE_DRIFT, json.dumps(report.get('equal')), ': ' + ', '.join(differ) if differ else ''))
    want = canonical_sha(digest)
    if report.get('series_digest_sha256') != want:
        out.append('its %s was run on another series digest (%s) than the core\'s (%s)' % (
            ROUTE_DRIFT, json.dumps(report.get('series_digest_sha256')), want))
    return out


def route_drift(folder, digest, series_tree):
    """the core entry's pin of the drift report in the lab core's folder FOLDER, held to the core's series digest DIGEST by the
    canonical JSON route_drift.py of SERIES_TREE names it by"""
    report, pin = load_report(folder, ROUTE_DRIFT, "canon/darling/route_drift.py --out: the lab route's seven artifacts against "
                              "core_public.py's for its series")
    problems = route_drift_problems(report, digest, darling_module('route_drift', series_tree).canonical_sha)
    if problems:
        raise SystemExit('seal: the core is refused: ' + '; '.join(problems))
    return pin


def pinned_report(pin, name):
    """-> (the report NAME a core entry's pin PIN names, None), or (None, why) when its file is gone or not the bytes the seal
    checked"""
    try:
        data = Path(pin['path']).read_bytes()
    except (OSError, KeyError, TypeError) as error:
        return None, 'missing: the core\'s %s (%s)' % (name, error)
    if hashlib.sha256(data).hexdigest() != pin.get('sha256'):
        return None, 'differs: %s (the core entry\'s pin)' % pin['path']
    return json.loads(data), None


def core_entry(core_path, release=None, not_a_release=False, series_tree=CHECKOUT):
    """the recipe's `core`: the core record and its receipt by sha256, the two artifacts it is known by, the series digest
    the seal computes from SERIES_TREE (tree_series_digest), and for a public core the route and its series claim: where it
    was read (release_series false: not the release's pinned series files) and which of the two seals this is
    (series_claim). The core's own records are its builder's statement: the seal refuses one, of either route, that names no
    series_digest or another than the digest it computed, and records its own. What ties a core to a series for anyone else
    is that sealed digest in a released kit, or a rebuild. Beside it the entry pins the report its seal needs (report_of):
    core_check for a release, route_drift for a lab core, none for a contributor's."""
    core = json.loads(Path(core_path).read_text())
    receipt = Path(core_path).parent / 'fastloop-build-receipt.json'
    try:
        receipt_record = json.loads(receipt.read_text())
    except (OSError, ValueError):
        receipt_record = {}
    route, problem = core_route(core, receipt_record, receipt.parent)
    if problem:
        raise SystemExit('seal: the core is refused: ' + problem)
    if route != 'public' and (release or not_a_release):
        raise SystemExit('seal: --release and --not-a-release are for a public core (core_public.py record); this is a lab core')
    tree = core.get('darling_tree') or {}
    built = tree.get('series_digest')
    if not isinstance(built, dict):
        raise SystemExit('seal: the core is refused: its record names no series digest (darling_tree.series_digest): build '
                         'it again with a builder that records the series it was built from')
    digest = tree_series_digest(series_tree)
    if built != digest:
        names = sorted(n for n in set(digest['files']) | set(built.get('files') or {})
                       if digest['files'].get(n) != (built.get('files') or {}).get(n))
        raise SystemExit('seal: the core is refused: its record names another series than this tree\'s (%s)'
                         % (', '.join(names[:5]) or 'the order differs'))
    arts = core['build']['artifacts']
    entry = {'name': 'frostline-canon3', 'path': str(core_path), 'sha256': sha(core_path),
             'build_receipt': {'path': str(receipt), 'sha256': sha(receipt)},
             'libsystem_kernel_sha256': arts['src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib']['sha256'],
             'darlingserver_sha256': arts['src/external/darlingserver/darlingserver']['sha256'],
             'series_digest': digest}
    if route == 'public':
        entry.update(route='public', series=series_claim(tree, release, not_a_release))
    needed = report_of(route, not_a_release)
    if needed == 'core_check':
        entry[needed] = core_check(Path(core_path).parent, digest, series_tree, release, arts)
    elif needed:
        entry[needed] = route_drift(Path(core_path).parent, digest, series_tree)
    return entry


def descriptor_fingerprint():
    """The default runtime descriptor's fingerprint (pins.base_layer.inventory_sha256)."""
    spec = importlib.util.spec_from_file_location('seal_runtime_descriptor', STACK / 'runtimes/runtime_descriptor.py')
    assert spec is not None and spec.loader is not None
    rd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rd)
    return rd.load_descriptor()['pins']['base_layer']['inventory_sha256']


def additions_record(tree_dir, use):
    added = json.loads((tree_dir / 'receipt.json').read_text())
    return {'path': str(tree_dir), 'receipt_sha256': sha(tree_dir / 'receipt.json'), 'kind': added.get('kind'),
            'resources': len(added.get('resources') or []), 'files': len(tree(tree_dir)), 'use': use}


def _additions_xct(folder: str) -> dict:
    """The recipe's additions_xct: the XCTest additions tree the inputs name (receipt.json and resources/, made by frostline
    setup from the user's Xcode), pinned by its receipt."""
    tree_dir = Path(folder)
    if not (tree_dir / 'receipt.json').is_file() or not (tree_dir / 'resources').is_dir():
        raise SystemExit(f"seal: the inputs' 'additions_xct' folder {folder} has no receipt.json and resources/ (the "
                         'additions-xct tree frostline setup --derive --xctest-platform made)')
    return additions_record(tree_dir, "frostline test only: additions-glass + your Xcode's iPhoneSimulator XCTest and Swift "
                                    'Testing files')


def build(inputs, release=None, not_a_release=False):
    """the recipe, from the tree and the inputs file's folders (kit/kit_inputs.py). Without `infra` (a tree seal) the
    provider is this checkout and the Darling source is the core's record; with it, the lab tree's two checkouts."""
    infra = inputs.get('infra')
    root = provider(infra)
    # the inputs a public build makes on the user's machine first (frostline setup's runtime, the core build)
    runtime_base = _runtime_base(inputs['runtime'], descriptor_fingerprint())
    darling = core_darling(inputs['core']) if infra is None else tree_record(DARLING)
    core_path = Path(inputs['core']) / 'core.json'
    derived = Path(inputs['derived'])
    shared, _lab_only, pinned = infrastructure(infra)
    for repo in [root] + ([DARLING] if infra is not None else []):
        if git(repo, 'status', '--porcelain'):
            raise SystemExit('seal: %s has uncommitted changes: seal a clean checkout' % repo)
    problems = core_problems(core_path, shared / 'arm-workqueue/inputs.json')
    if problems:
        raise SystemExit('seal: the core is refused: ' + '; '.join(problems))
    entry = core_entry(core_path, release, not_a_release, series_tree=series_tree(inputs, root))
    reports = {}
    for key, name in REPORTS.items():
        if key in entry:
            reports[key], problem = pinned_report(entry[key], name)
            if problem:
                raise SystemExit('seal: the core is refused: ' + problem)
    rnskia = rnskia_tree(inputs['cache'])
    return {
        'kind': 'frostline-canon3-recipe',
        'version': 1,
        'core': entry,
        # the series the core was built from, as the seal computed it (S1, both routes): the kit carries it, and the public
        # route checks a build against it; beside it the report its seal needed (report_of)
        'darling_tree': dict(darling, series_digest=entry['series_digest'], **reports),
        'provider_tree': tree_record(root),
        # the lab route's generated entry points (runner/gen_runner.py); a tree seal pins none, since its kit makes its own
        # from runner/entrypoint.py (make_kit412.py) and nothing launches from a tree recipe
        **({'runner': _runner('run.py', root)} if infra is not None else {}),
        'runner_files': tree(STACK / 'runner'),
        'tools_files': tree(STACK / 'tools'),
        'harness_files': tree(STACK / 'harness'),   # canon4.11 H13: lab app fixtures (stack/harness)
        'launch': {'seal_sha256': sha(STACK / 'seal.py')},
        'additions': additions_record(derived_tree(derived, 'additions'), 'gate closed (the base of additions-glass and additions-car)'),
        'additions_glass': additions_record(derived_tree(derived, 'additions-glass'),
                                            'canon (Liquid Glass ON): additions + the genuine 23F77 FeatureFlags Domain/SwiftUI.plist and GlobalDisclosures.plist'),
        'additions_car': additions_record(derived_tree(derived, 'additions-car'),
                                          'lab 2 wave 1, generic apps: additions-glass + the genuine 23F77 CoreUI DesignLibrary-iOS.bundle '
                                          '(*Repositories/*.car, Info.plist, binary) and DesignLibrary.framework/Assets.car (Mac job, coreui-car)'),
        'runtime_base': runtime_base,
        **(_xct(derived, root if infra is not None else None) if inputs['xct'] == 'build' else {}),
        **({'additions_xct': _additions_xct(inputs['additions_xct'])} if 'additions_xct' in inputs else {}),
        **({'setup_files': tree(STACK / 'setup')} if (STACK / 'setup').is_dir() else {}),
        # iOS-version-as-data (#1255 review R3): the runtime descriptor catalog the setup and launch pins come from
        **({'runtimes_files': tree(STACK / 'runtimes')} if (STACK / 'runtimes').is_dir() else {}),
        'rnskia_include': {'path': str(rnskia / 'cpp/skia'), 'tree_sha256': tree_digest(rnskia), 'files': len(tree(rnskia)),
                           'origin': '@shopify/react-native-skia 2.4.18 cpp/skia include + modules/skcms (kit/fetch_rnskia.py)'},
        'dns_sd_serve': {'path': str(root / 'runtime/arm-dnssd/serve.py'), 'sha256': sha(root / 'runtime/arm-dnssd/serve.py')},
        'sources': runtime_sources(root / 'runtime'),
        'harness': harness_record(inputs, root),
        'shared_infrastructure': {'runtime_verdict10_commit': git(shared, 'rev-parse', 'HEAD'), 'files': {p: sha(p) for p in pinned}},
        'metro_bundle_sha256': METRO_BUNDLE_SHA,
        'runner_flags': ['--iohid-transport', '--trustd-daemon', '--securityd-daemon', '--rnskia-include <rnskia_include>',
                         '--diagnosticd-stub', '--frame-timing', '--securityd-init-guard', '--cpu-list 4,5,6,7', '--status-bar-host'],
        'pending': PENDING,
    }


def runtimes_problems(recorded, root):
    """The sealed runtime catalog against the folder: every recorded file present with its digest, and no file the seal
    did not record (an added descriptor could otherwise supply pins outside the sealed set)."""
    out = []
    root = Path(root)
    for rel, digest in sorted(recorded.items()):
        try:
            if sha(root / rel) != digest:
                out.append('differs: %s' % (root / rel))
        except OSError as error:
            out.append('missing: %s (%s)' % (root / rel, error))
    present = tree(root) if root.is_dir() else {}
    out += ['not sealed: %s' % (root / rel) for rel in sorted(set(present) - set(recorded))]
    return out


def verify():
    recipe = json.loads(RECIPE.read_text())
    problems = []

    def check(path, digest):
        try:
            if sha(path) != digest:
                problems.append('differs: ' + str(path))
        except OSError as error:
            problems.append('missing: %s (%s)' % (path, error))
    check(recipe['core']['path'], recipe['core']['sha256'])
    check(recipe['core']['build_receipt']['path'], recipe['core']['build_receipt']['sha256'])
    # the inputs.json the recipe pinned (the tree's or the lab's), not whichever infrastructure a later inputs file names
    pinned_inputs = [p for p in recipe['shared_infrastructure']['files'] if p.endswith('/arm-workqueue/inputs.json')]
    problems += (core_problems(recipe['core']['path'], pinned_inputs[0]) if pinned_inputs
                 else ['the recipe pins no arm-workqueue/inputs.json in its shared_infrastructure'])
    problems += series_problems(recipe)
    check(recipe['runner']['path'], recipe['runner']['sha256'])
    for rel, digest in recipe['runner_files'].items():
        check(STACK / 'runner' / rel, digest)
    for rel, digest in recipe['tools_files'].items():
        check(STACK / 'tools' / rel, digest)
    for rel, digest in recipe.get('harness_files', {}).items():   # canon4.11 H13
        check(STACK / 'harness' / rel, digest)
    check(STACK / 'seal.py', recipe['launch']['seal_sha256'])
    for key in ('additions', 'additions_glass', 'additions_car', 'additions_xct'):
        if key in recipe:
            check(Path(recipe[key]['path']) / 'receipt.json', recipe[key]['receipt_sha256'])
    check(recipe['dns_sd_serve']['path'], recipe['dns_sd_serve']['sha256'])
    if 'xct_runner' in recipe:   # canon4.9 frostline test
        check(recipe['xct_runner']['path'], recipe['xct_runner']['sha256'])
        check(recipe['xct_helper']['path'], recipe['xct_helper']['sha256'])
        for rel, digest in recipe['xct_helper']['files'].items():
            check(STACK / 'xct' / rel, digest)
    check(Path(recipe['runtime_base']['path']) / 'receipt.json', recipe['runtime_base']['receipt_sha256'])
    if recipe['runtime_base'].get('setup'):
        check(recipe['runtime_base']['setup']['path'], recipe['runtime_base']['setup']['sha256'])
    for rel, digest in (recipe.get('setup_files') or {}).items():
        check(STACK / 'setup' / rel, digest)
    if 'runtimes_files' in recipe or (STACK / 'runtimes').is_dir():
        problems += runtimes_problems(recipe.get('runtimes_files') or {}, STACK / 'runtimes')
    if tree_digest(Path(recipe['rnskia_include']['path']).parents[1]) != recipe['rnskia_include']['tree_sha256']:
        problems.append('differs: rnskia headers')
    for rel, digest in recipe['sources'].items():
        check(PROVIDER / 'runtime' / rel, digest)
    extra = set(runtime_sources(PROVIDER / 'runtime')) - set(recipe['sources'])
    problems += ['unpinned source: runtime/' + rel for rel in sorted(extra)]
    for repo, key in ((DARLING, 'darling_tree'), (PROVIDER, 'provider_tree')):
        if git(repo, 'rev-parse', 'HEAD') != recipe[key]['head'] or git(repo, 'status', '--porcelain'):
            problems.append('tree moved or dirty: ' + str(repo))
    for path, digest in recipe['shared_infrastructure']['files'].items():
        check(path, digest)
    sealed = json.loads(RECEIPT.read_text())
    if sealed.get('recipe_sha256') != sha(RECIPE):
        problems.append('receipt.json does not bind core.json')
    for line in problems:
        print('canon3 verify:', line)
    print('canon3 verify: %s (%d sources, %d infrastructure files)' % (
        'OK' if not problems else 'FAILED', len(recipe['sources']), len(recipe['shared_infrastructure']['files'])))
    return 0 if not problems else 1


def snapshot():
    recipe_sha = sha(RECIPE)
    SNAPSHOTS.mkdir(exist_ok=True)
    out = SNAPSHOTS / (recipe_sha + '.json')
    out.write_text(json.dumps({'recipe_sha256': recipe_sha, 'recipe': json.loads(RECIPE.read_text()),
                               'receipt': json.loads(RECEIPT.read_text()),
                               'trees': {'darling_tree': git(DARLING, 'rev-parse', 'HEAD^{tree}'),
                                         'provider_tree': git(PROVIDER, 'rev-parse', 'HEAD^{tree}')}}, indent=2) + '\n')
    print('snapshot', out)


def carry(recipe):
    """Validation runs of the previous recipe carry over only when nothing that ran changed: the pending notes, seal.py's
    own hash, and commit metadata of a tree whose git tree id is unchanged."""
    if not RECEIPT.exists():
        return None
    old_sha = json.loads(RECEIPT.read_text())['recipe_sha256']
    snap = SNAPSHOTS / (old_sha + '.json')
    if not snap.exists():
        return {'recipe_sha256': old_sha, 'carried': False, 'reason': 'no snapshot of the previous recipe'}
    snap = json.loads(snap.read_text())
    old, changed, refused = snap['recipe'], [], []
    for key in sorted(set(old) | set(recipe)):
        a, b = old.get(key), recipe.get(key)
        if key in ('darling_tree', 'provider_tree') and a and b:
            a = {k: v for k, v in a.items() if k not in ('head', 'series', 'tree')}
            b = {k: v for k, v in b.items() if k not in ('head', 'series', 'tree')}
            # the tree id the previous recipe pinned (recipes sealed by this seal.py record it); else the snapshot's
            if recipe[key]['tree'] != (old[key].get('tree') or snap['trees'][key]):
                refused.append(key + ' git tree differs')
            elif old[key]['head'] != recipe[key]['head']:
                changed.append(key + ' commit metadata (git tree unchanged)')
        if key == 'launch' and a and b:   # seal.py's own hash
            if a.get('seal_sha256') != b.get('seal_sha256'):
                changed.append('seal.py')
            continue
        if a == b:
            continue
        # the pending notes are not part of what a canon3 run executes
        (changed if key == 'pending' else refused).append(key)
    runs = snap['receipt'].get('validation_runs', []) if not refused else []
    for run in runs:
        run.setdefault('validated_under_recipe_sha256', old_sha)
    return {'recipe_sha256': old_sha, 'carried': not refused, 'changed': changed, 'refused': refused,
            'snapshot': str(SNAPSHOTS / (old_sha + '.json')), 'runs': runs}


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else 'verify'
    if command == 'seal':
        import argparse
        ap = argparse.ArgumentParser(prog='seal.py seal')
        ap.add_argument('--inputs', metavar='FILE', required=True, help="the kit build's inputs file (kit/kit_inputs.py)")
        claim = ap.add_mutually_exclusive_group()
        claim.add_argument('--release', metavar='X.Y.Z', help='a release seal of a public core: its series must be this release\'s')
        claim.add_argument('--not-a-release', action='store_true', help='a contributor seal: the kit says not a release series')
        a = ap.parse_args(sys.argv[2:])
        spec = importlib.util.spec_from_file_location('seal_kit_inputs', STACK / 'kit/kit_inputs.py')
        assert spec is not None and spec.loader is not None
        kit_inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kit_inputs)
        try:
            inputs = kit_inputs.load(a.inputs)
        except kit_inputs.InputsError as error:
            raise SystemExit('seal: %s' % error)
        recipe = build(inputs, a.release, a.not_a_release)
        if 'infra' not in inputs:   # a tree seal: the recipe the kit build reads, in its work folder; the tree's own is the lab's
            out = tree_recipe(inputs)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(recipe, indent=2) + '\n')
            print('sealed', sha(out), out)
            if a.release:
                print('sealed as release %s: %s' % (a.release, RELEASE_CLAIM))
            return 0
        previous = carry(recipe)
        runs = (previous or {}).pop('runs', [])
        RECIPE.write_text(json.dumps(recipe, indent=2) + '\n')
        RECEIPT.write_text(json.dumps({'kind': 'frostline-canon3-receipt', 'recipe': str(RECIPE), 'recipe_sha256': sha(RECIPE),
                                       'sealed_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                       'previous': previous, 'validation_runs': runs}, indent=2) + '\n')
        if previous:
            print('previous recipe', previous['recipe_sha256'], 'carried' if previous['carried'] else 'NOT carried',
                  previous.get('changed'), previous.get('refused') or previous.get('reason'))
        print('sealed', sha(RECIPE))
        if a.release:
            print('sealed as release %s: %s' % (a.release, RELEASE_CLAIM))
        return verify()
    if command == 'verify':
        spec = importlib.util.spec_from_file_location('verdict_store', STACK / 'tools/verdict_store.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        _VERDICTS.append(helper.store())
        try:   # lab 4 L4-0082
            gi = Path(os.environ.get('FROSTLINE_STATE_DIR', str(STACK.parent.parent / 'frostline-state'))) / 'gitindex'
            if os.environ.get('FROSTLINE_GIT_INDEX_CACHE', 'on') != 'off' and gi.parent.is_dir():
                gi.mkdir(mode=0o700, exist_ok=True)
                _GIT_INDEX.append(gi)
        except OSError:
            pass
        try:
            return verify()
        finally:
            helper.flush()
    if command == 'snapshot':
        snapshot()
        return 0
    if command == 'attest':
        sealed = json.loads(RECEIPT.read_text())
        for n in sys.argv[2:]:
            summary = json.loads((STACK / 'runs' / ('c4.11-' + n) / 'summary.json').read_text())
            assert summary.get('recipe_sha256') == sealed['recipe_sha256'], 'run %s used another recipe' % n
            m = summary.get('metrics', {})
            sealed['validation_runs'] = [r for r in sealed['validation_runs'] if r.get('run') != 'c4.11-' + n] + [{
                'run': 'c4.11-' + n, 'mode': summary.get('mode'), 'variant': summary.get('variant'), 'census': summary.get('census'),
                'app_status': summary.get('app_status'), 'driver_exit': summary.get('driver_exit'),
                'time_to_home_s': m.get('time_to_home_s'), 'logbox': m.get('logbox'),
                'task_threads_max': m.get('task_threads_max'), 'ds_fds': m.get('ds_fds'),
                'steps': [{k: s.get(k) for k in ('name', 'ok', 'opened', 'result_opened', 'field_has_demoevent', 'back_ok')} for s in summary.get('steps', [])],
                'captures': [{'name': c['name'], 'sha256': c['sha256']} for c in summary.get('captures', [])]}]
        RECEIPT.write_text(json.dumps(sealed, indent=2) + '\n')
        print('attested', sys.argv[2:])
        return 0
    raise SystemExit(__doc__)


if __name__ == '__main__':
    sys.exit(main())
