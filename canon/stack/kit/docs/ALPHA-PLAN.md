# Frostline public alpha: packaging plan (canon4.10, section 11 = canon4.11; for the orchestrator)

Status: **plan only; nothing is published.** Legal review is pending. Every fact is marked **M** (MEASURED on the main lab,
canon4.10 unless noted) or **I** (INFERRED). Numbers come from `a private note` (canon4.10 section) and the evidence
under `a private note*`. canon4.9's edition: `mac-state/ALPHA-PLAN.c49.md` on the main lab.

## 1. The alpha in one paragraph

> Run your iOS app (React Native / Expo first, plus many SwiftUI/UIKit apps) on an ARM64 Linux box, for CI and for AI agents.
> `frostline setup` fetches the genuine iOS 26.5 simulator runtime from Apple; `frostline up --app YourApp.app` boots it
> (about 30 s to the first frame warm, about 40 s cold); agents drive it through the `frostline` CLI or its MCP server
> (screenshot, tap, type, the iOS software keyboard, ui-tree, logs, doctor); `frostline test` runs XCTest / Swift Testing
> bundles and writes JUnit XML.

It is **not** a Mac replacement: building still needs Xcode (I: no plan to compile Swift/ObjC apps on Linux in the alpha).

## 2. What ships: the installed kit (canon4.10, new)

`frostline-kit-canon4.10.tar` (built by `stack/kit/build.sh`, 170 MB, M). It unpacks into `FROSTLINE_HOME` (install.sh:
`/opt/frostline`) with `bin/`, `stack/`, `frostline/`, `core/`, `infra/`, `derive/`, `prebuilt/`, `install/`, `docs/` at the top.

| part | content | Apple bytes? |
|---|---|---|
| `bin/frostline` | the CLI wrapper (FROSTLINE_HOME/STATE, XDG_RUNTIME_DIR for `sudo -u frostline`) | no |
| `stack/` | launch.py (installed branch), run.sh, the generated kit runner, CLI, MCP, setup, derive, kit_verify, doctor, test, xct helper, setup pins (manifest metadata, tools.json, Apple Root CA cert), RN Skia headers (MIT) | metadata only (legal: B1) |
| `frostline/runtime/` | the provider tree at P01–P106 (exported, `PROVIDER-HEAD`) | no |
| `core/` | the frostline-canon3 core artifacts (mldr, dyld, libsystem_kernel/platform/pthread, firstpass, darlingserver) + the core record template | Darling builds of APSL/Apple-open-source code (legal: B1) |
| `infra/` | the vendored launch helpers (runtime-verdict10 subset, frozen arm-hello, the closure receipt + manifest metadata) | metadata only |
| `derive/` | per derived tree: a layout (every entry's path, mode, mtime, size, sha256 and source) + its receipt; Frostline-made files only (4 guard/stub dylibs, the iPhone 17 `capabilities.plist`) | `capabilities.plist` is edited CoreSimulator device-type data (legal: B1) |
| `prebuilt/` | 34+ recorded toolchain steps (DisplayHost, LinuxUIObserver.dylib objects and links), keyed by argv + input hashes | our code linked against the SDK's stub libraries (legal: B1) |
| `install/` | install.sh, `frostline-gc.service/.timer` | no |

Everything Apple comes from the user's machine (M, fresh-VM design, verified on the main lab in installed mode):

- `frostline setup` downloads and seals the genuine 23F77 runtime (inventory `52e92045…`), then **derives** the composed
  runtime (2,146 files), fonts, CoreGlyphs, ICU, TextInputUI and the additions trees from it: every file sha256-checked, every
  pinned content receipt reproduced byte for byte (M: 9 trees, 23.7 s, 2.9 GB; the composed runtime gets a per-machine receipt);
- `frostline setup --derive --xctest-platform DIR` takes the 145 XCTest/Swift Testing files from the user's Xcode 26.6
  (17F113) iPhoneSimulator platform, checked by sha256 (M on the main lab);
- the pinned mDNSResponder source (Apple open source, Apache 2.0) is fetched by URL + sha256 (`ddcb421d…`, M).

## 3. Reproducible build (linux-arm64)

`stack/kit/build.sh --out DIR [--check-reproducible]` (M): refuses dirty trees or a recipe that does not verify, builds the kit
with `make_kit410.py`, writes `KIT-MANIFEST.sha256` (paths relative to the kit root), and tars it deterministically (sorted
names, owner 0:0, modes a+rX, mtime = the provider HEAD commit time). `--check-reproducible` builds twice and compares the
digests (result in verdict canon4.10).

Still open (B5): a from-scratch build on a clean box (container by digest; Darling at the pinned base + D01–D55 with `git am`; the
pinned Swift 6.3.3 toolchain; the provider steps recorded with the user's or CI's iPhoneSimulator SDK). Today the core artifacts
come from the canon builder over the lab's o2 build and the prebuilt store from a recording launch on the main lab (variant
`pbrec`).

## 4. Install (`install.sh`, canon4.10)

`./install.sh --check --kit KIT.tar` reports and lists the kit; `sudo ./install.sh --yes --kit KIT.tar` installs. Fresh-VM fixes
(FRESH-VM-TEST.md): every check runs first and any FAIL stops before a change (I1; `--force` for experiments); a re-run over the
same kit resumes; `--check --kit` requires the kit's key files and reports its layout (I2); the kit's root layout lands
`PREFIX/stack` (I3); systemd units ship (I4); setup gets `--cache-dir $STATE/cache` (I5); `frostline selftest` exists (I6);
thresholds match their messages, CPUs >= 2 (I7); the lab marker is the lab tree, not LAUNCH.lock (I8); the state dir is 0700 and
owned by the service user (required by the runner's private-root check), `/etc/frostline/state` names it, apps go to
`$STATE/apps` (I9). Packages add `build-essential` (the per-launch DNS-SD daemon build) and `binutils`. Only
`fs.inotify.max_user_watches` is written (M fresh VM: the others are already enough on Ubuntu 24.04).

## 5. From install to an agent

```sh
sudo ./install.sh --yes --kit frostline-kit-canon4.10.tar         # includes frostline setup (~15 min) + selftest
sudo cp -a MyApp.app /var/lib/frostline/apps/ && sudo chown -R frostline /var/lib/frostline/apps/MyApp.app
sudo -u frostline -H frostline up --app /var/lib/frostline/apps/MyApp.app
sudo -u frostline -H frostline screenshot /var/lib/frostline/s.png
claude mcp add frostline -- ssh <host> sudo -u frostline -H frostline mcp
```

## 6. Docs set

| doc | state |
|---|---|
| QUICKSTART (non-lab box) | **written** (kit `docs/QUICKSTART.md`, canon4.10) |
| AGENT-INTERFACE | exists (canon4.10 edition: installed mode, selftest, keyboard, MCP up --app) |
| SETUP | exists (canon4.8) + QUICKSTART §3 (derive, --xctest-platform); one cache location: `$FROSTLINE_STATE/cache` |
| TESTING, TROUBLESHOOTING, BUILD, README | to write (B9) |

## 7. CI

As canon4.9's plan, with two changes: the prebuilt store is recorded on a Linux arm64 box with the toolchain + SDK (variant
`pbrec`) instead of macOS CI (M: the store replays every step byte for byte on a box without them); the e2e job runs the
installed kit (`install.sh --yes` in a fresh VM or container, `selftest`, `up --app`, `frostline test`).

## 8. Support matrix (canon4.10)

| app type | example | today | evidence |
|---|---|---|---|
| RN / Expo dev client (Metro) | DemoApp | works (lab only: needs Metro + the DemoApp inputs) | M flows c4.10-* |
| RN release | Bluesky | works; typing via software keyboard taps, HID and text | M c4.10 smokes |
| SwiftUI | Ice Cubes | works | M c4.10 smokes |
| XCTest logic | KsApi | 345/345 (lab and installed kit) | M c4.10-xt-ksapi, installed ixt3 |
| XCTest hosted | Wikipedia | see verdict canon4.10 (lab 3 verdict26: 500/513 with 0184) | M c4.10-xt-wiki |
| UIKit/WebKit/XPC classes | NetNewsWire, DuckDuckGo, Kickstarter | as lab 3 verdict25/26 | lab 3 |

## 9. Known limits

- **Software keyboard (canon4.10, P98, opt-in `kbhost`, STOPGAP)**: draws and takes key taps (M probe c4.10-kb2/pb6), but
  hosting its context stopped the owned frame loop in 2 of 3 measured runs (Bluesky, Ice Cubes smokes) and froze DemoApp
  launches (6 of ~21), so it is off by default (P109). Also open: refocus, keyboard avoidance, glass backdrop, predictive bar.
  Typing works in every mode (key taps, HID, text: M Bluesky/Ice Cubes "hixyz").
- **WebKit, Metal/maps**: as canon4.9.
- **DemoApp freezes** (no first frame / frozen splash, 6 of ~21 launches on the P98-default recipes): MEASURED to start at
  the keyboard-context host line; P109 makes hosting opt-in (verdict canon4.10 has the post-P109 freeze check).
- **One session per machine**; arm64; iOS 26.5 (23F77); iPhone 17 geometry (402×874 @1x).
- **DemoApp + Metro** stay lab-only (installed mode launches generic apps; `up` without `--app` is refused there).

## 10. Alpha checklist (canon4.10 status)

| # | blocker | status (canon4.10) |
|---|---|---|
| B1 | Legal (manifest metadata, Apple Root CA, the download path, running the runtime on non-Apple hardware, trademarks; new: `capabilities.plist`, prebuilt binaries linked against SDK stubs, Darling builds of Apple open source) | **open** (founder + counsel) |
| B2 | Composed runtime + additions from `frostline setup` only | **done** (derive; M main lab installed mode; fresh-VM retest pending) |
| B3 | XCTest/Testing frameworks from the user's Xcode | **done** (`--xctest-platform`; M KsApi 345/345 installed) |
| B4 | Prebuilt provider binaries | **done** (P99 store, recorded on the lab; M replay on the installed kit) |
| B5 | Clean reproducible build | **partial**: `build.sh` (deterministic kit from the canon trees); from-scratch Darling/toolchain build open |
| B6 | Paths and CPUs | **done** (FROSTLINE_HOME/STATE/CACHE, killrun --state, CPU set from the online CPUs; M audit: 0 lab-path opens in installed mode) |
| B7 | Fresh-box test | **ready for the orchestrator's retest** with the canon4.10 installed kit (the canon4.9 kit failed: FRESH-VM-TEST.md) |
| B8 | Mac in-order `git apply --check` | open (founder's Mac) |
| B9 | Docs | QUICKSTART done; TESTING/TROUBLESHOOTING/BUILD/README open |
| B10 | CI | open |
| B11 | DemoApp-specific names/defaults | partial (installed mode never defaults to DemoApp; `demoapp-launch` path names remain) |
| B12 | Keyboard, WebKit, crash classes | keyboard partial (above); rest open (labs) |
| B13 | Cold start | **done** (P97: cold first frame 79.6 → 40.2 s Ice Cubes, 76.5 → 36.6 s Bluesky, M) |

## 11. canon4.11 status (sealed 2026-11-07, main lab; M = MEASURED, I = INFERRED)

Kit `installed/frostline-kit-canon4.11.tar` `c7eab018…` (reproducible, M) + `install.sh` `d3414f39…`; recipe `d29e9a31…`; patch
set 205/205 PASS in order. Details: verdict canon4.11.

| # | blocker | status (canon4.11) |
|---|---|---|
| B1 | Legal | **open** (unchanged; the kit ships 59 prebuilt entries recorded for 12 variants) |
| B2 | Composed runtime + additions from setup only | **done** (M: clean install 933 s incl. Apple download, verify, seal and derive) |
| B3 | XCTest frameworks from the user's Xcode | done (canon4.10); not re-run on the canon4.11 installed route |
| B4 | Prebuilt provider binaries | **done for every documented variant** (fresh-VM K3: kit/variants.txt; make_kit411.py refuses a store that misses one; M 59 entries) |
| B5 | Clean reproducible build | **partial** (kit build reproducible, M; from-scratch Darling/toolchain build open) |
| B6 | Paths and CPUs | **done incl. fresh-VM K1/K2** (no uid or CPU literal; one resolver; M: service user uid 997 on 4 CPUs, app set 5,6,7) |
| B7 | Fresh-box test | **canon4.11: the QUICKSTART route passes on the main lab, 4-CPU-limited, as the service user, default variant: clean install to first frame 16.6 min (M)**. Needs the fresh-VM retest of this kit (I: expected to pass) |
| B8 | Mac in-order apply check | open (205 patches; lab in-order 205/205 PASS) |
| B9 | Docs | QUICKSTART canon4.11; TESTING/TROUBLESHOOTING/BUILD/README open |
| B10 | CI | open |
| B11 | DemoApp names/defaults | **mostly done**: DemoApp constants only in stack/harness/demoapp.py (never shipped); STATE dir names demoapp-launch/* remain |
| B12 | Keyboard, WebKit, crash classes | **keyboard default on** (stall root-caused, P114, M); keyboard backdrop, avoidance and refocus open; WebKit is lab 4 |
| B13 | Cold start | **done** (M canon4.11 lab: Ice Cubes cold first frame 14.0 s, Bluesky 11.5 s; installed: warm 14.3 s, cold 19.8 s, first launch after setup 59.5 s) |
| B14 | DemoApp RN init invariant | **not reproduced** on the final recipe (flows 3/3, soak); seen once on an earlier recipe (c4.11-3); keep watching |
| B15 (new) | RN readiness vs JS interactivity | **open**: `ui-ready` can precede React Native's JS root; the smoke's focus retry absorbs it; agents should retry a tap that changed nothing |
| B16 (new) | First `up` after setup pays one-time custody + view build (~44 s) | **open**: I: prime both at the end of `frostline setup` |

## 12. canon4.12 status (sealed 2026-11-07, main lab; M = MEASURED, I = INFERRED)

This kit (`frostline-kit-canon4.12.tar`, reproducible, M); pins and patch set: the canon4.12 checkpoint and verdict. Targets: install ~10 min (**12.4 min**, M: the one-time shared-cache build in
setup adds 2 m 50 s; 9.2 min without), first app ~15 s (**8.9 s**, M: Ice Cubes right after `frostline add`, cache on).

| # | blocker | status (canon4.12) |
|---|---|---|
| B1 | Legal | **open** (unchanged; the kit also links libsystem_kernel against the user's own runtime at build time on the lab: no Apple bytes shipped) |
| B2 | Composed runtime + additions from setup only | done (M: fresh VM, stream setup, 524,052 files checked in flight; runtime tools from the same DMG) |
| B3 | XCTest frameworks from the user's Xcode | done (canon4.10); lab route M: KsApi 345/345, Wikipedia 500/513 |
| B4 | Prebuilt provider binaries | done for every documented variant (M: 14 variants re-recorded on the final provider; the recording loop no longer loses variants to stdin) |
| B5 | Clean reproducible build | **partial**: kit reproducible (M); the core's libsystem_pthread is now byte-reproducible (`ZERO_AR_DATE`, M); from-scratch toolchain build open |
| B6 | Paths and CPUs | done; app CPUs capped at 4 on every box (L4-0055 STOPGAP in `app_cpus`) |
| B7 | Fresh-box test | **done for canon4.12** (M): QUICKSTART literally on a re-created D4ps_v6 (admin account, default variant): install 12.4 min, first app 8.9 s, warm 8.6 s, cold 19.3 s, MCP path 16.1 s, 0 faults in 19 launches |
| B8 | Mac in-order apply check | open (lab in-order PASS; see the verdict) |
| B9 | Docs | QUICKSTART canon4.12 (devx); `a private note`; TESTING/TROUBLESHOOTING/BUILD/README open |
| B10 | CI | **gate in place** (`C/valtools/ci/gate.sh`, inbox `a private note/<lab>/`, ~10 min, JSON verdicts; M: final recipe PASS 612 s) |
| B11 | DemoApp names/defaults | mostly done; **new: an app's localhost backend is unreachable on the installed route** (M, VM + main lab; open) |
| B12 | Keyboard, WebKit, crash classes | keyboard default on; lab 3 0199/0201/0202 in the core; 3 sudden deaths without a native fault today (open); WebKit lab 4 |
| B13 | Cold start | **done**; lab route M: Ice Cubes 13.1 / 11.6 s, Bluesky 10.7 / 8.9 s (cold / warm first frame); installed with the shared cache: Ice Cubes warm 8.2–8.6 s vs 13.4–14.9 s without |
| B14 | DemoApp RN init invariant | not reproduced (flows 3/3, soak 33/32) |
| B15 | RN readiness vs JS interactivity | **closed** (M: generic RN first-mount + labelled-content readiness; Bluesky first tap at ready 0/3 → 3/3) |
| B16 | First `up` after setup paid custody + view | **closed** (M: setup's prewarm launch; fresh VM first `up` after setup 19.6 s vs 59.5 s) |
| B17 (new) | Soak priced-cycle drop | **closed** (M: regression from damage pacing; input-active window P140; soak 19/27 → 32/33) |
| B18 (new) | Shared cache | **in, default on for installed `--app` launches** (M: admitted, 0 faults; lab route not admissible by layout) |
