# Numbers

Every number here was measured, and each says on what. Kits change fast: a number names the kit (build) it was measured
on. Release 0.1.0 is build 4.38.47, 0.2.0 is 4.38.48, 0.3.0 is 4.38.49, 0.4.0 is 4.39.0, 0.5.0
is 4.40.0, 0.5.1 is 4.40.1, 0.6.0 is 4.41.0, 0.6.1 is 4.42.0, and 0.6.2 is 4.43.0.
How close the screens come to a Mac is on [compatibility.md](compatibility.md).

**Two clocks for a start.** What a person waits runs from the command until the app is on screen and ready. The launch's own clock
(`boot.first_frame` in the JSON of `up`) starts later, when the launch step's own program starts: the command itself, the service's
part and that program's start come before it. On a slow disk just after a reboot that is several seconds. Compare only the first
clock with another tool. A row says its clock where it is known; for the others nobody wrote it down.

## Density on Frostline 0.6.1

Measured 2027-01-02 on an Azure `Standard_D8ps_v6` (8 vCPU Cobalt 100 / Neoverse N2, 32 GiB, $0.281 an hour at list
price), Frostline 0.6.1 (build 4.42.0), our small sample app. Each busy device runs 20 verified taps (`frostline tap` with
`--expect-visible` on a counter), every device at once, two rounds per count. Tap times are over both rounds. Host CPU and
memory are the whole VM's, without the page cache.

| Busy devices | Taps failed | Tap p50 | Tap p90 | Verified taps a second (VM) | Host CPU | Memory |
|---|---|---|---|---|---|---|
| 1 | 0 of 40 | 0.59 s | 0.61 s | 1.7 | 14% | 1.7 GB |
| 4 | 0 of 160 | 0.60 s | 0.62 s | 6.9 | 53% | 2.7 GB |
| 8 | 0 of 320 | 0.65 s | 0.69 s | 12.4 | 84% | 3.8 GB |
| 12 | 0 of 480 | 0.74 s | 0.82 s | 16.1 | 95% | 4.9 GB |
| 16 | 0 of 640 | 0.87 s | 1.01 s | 18.0 | 98% | 5.6 GB |
| 20 | 0 of 800 | 1.04 s | 1.23 s | 18.8 | 99% | 6.8 GB |
| 24 | 0 of 960 | 1.24 s | 1.55 s | 18.5 | 99% | 8.0 GB |
| 28 | 0 of 1,120 | 1.40 s | 1.86 s | 18.8 | 99% | 9.1 GB |
| 32 | 0 of 1,280 | 1.64 s | 2.17 s | 18.7 | 99% | 10.1 GB |
| 40 | 0 of 1,600 | 2.04 s | 2.93 s | 18.3 | 99% | 12.3 GB |
| 47 | 0 of 1,880 | 2.39 s | 3.67 s | 18.0 | 99% | 14.2 GB |

- **No tap failed up to 47 busy devices**, the most this machine admits (the count follows its memory). The CPU is full from about 12: past
  that, more devices share the same throughput (about 19 verified taps a second) and each tap waits longer.
- **Cost per busy device-hour:** $0.0060 at 47, $0.0234 at 12 (list price / devices). Per 1,000 verified taps at the VM's
  peak rate: about $0.004.
- **Idle devices:** 20 of them used 0.20 cores in all.
- **New device to the app's UI** (`up`, the host already warm, on the command's clock): 2.1 s median of 5 (2.1 to 2.2 s),
  with the started device that a one-person machine keeps ready. While the table filled the machine: 3.2 s median of 46, and
  6 of them took 10 to 55 s.
- **A start right after 24 devices stopped tapping** took 45.3, 1.4 and 85.6 s on 0.6.1, and 13.8, 1.6 and 13.0 s with the change that
  came after it: a device that has done nothing for 10 s no longer counts as busy (2027-01-02, the same machine, three starts each).
- Every tap here goes to the same button, over and over. That is the slow case of 0.6.1: before each tap it watches the button for about
  half a second, because the tap before may be about to open a page. The change that came after it asks the app instead. Measured
  2027-01-02 on the same machine, two rounds, no tap failed: on one device a tap takes 0.21 s instead of 0.60 s, on 8 devices 0.32 s
  instead of 0.66 s (24.2 verified taps a second instead of 12.2), on 20 devices 0.84 s instead of 1.07 s (21.3 instead of 18.0).
- Not comparable line by line with 0.1.0 below: that was another sample app, and its memory column counts the page cache.

## Density on Frostline 0.1.0

Measured 2026-12-18 on an Azure `Standard_D8ps_v6` (8 vCPU Cobalt 100 / Neoverse N2, 32 GiB, $0.281 an hour at list
price in East US 2), Frostline 0.1.0 (build 4.38.47), one small sample app. Each busy device runs 20 verified taps
(`frostline tap "Add ticket" --expect-visible "Tickets: 1"`, then the same for reset), every device at once, two rounds
per count. Tap times are over both rounds' passing taps. Host CPU is the whole VM; memory is everything Frostline's user
runs (the core and every device, page cache included).

| Busy devices | Taps failed | Tap p50 | Tap p90 | Verified taps a second (VM) | Host CPU | Memory |
|---|---|---|---|---|---|---|
| 1 | 0 of 40 | 0.30 s | 0.31 s | 3.3 | 23% | 16.2 GB |
| 4 | 0 of 160 | 0.36 s | 0.39 s | 10.7 | 63% | 16.3 GB |
| 8 | 0 of 320 | 0.57 s | 0.65 s | 13.6 | 89% | 16.5 GB |
| 12 | 0 of 480 | 0.90 s | 1.03 s | 13.0 | 97% | 16.6 GB |
| 16 | 0 of 640 | 1.32 s | 1.53 s | 11.9 | 97% | 16.8 GB |
| 20 | 0 of 800 | 1.65 s | 1.95 s | 11.8 | 98% | 16.9 GB |
| 24 | 0 of 960 | 2.03 s | 2.36 s | 11.5 | 98% | 22.2 GB |
| 28 | 0 of 1,120 | 2.31 s | 2.68 s | 11.9 | 98% | 22.5 GB |
| 32 | 0 of 1,280 | 2.62 s | 3.09 s | 11.9 | 98% | 22.7 GB |

1 to 20 ran with 20 devices up; 24 to 32 with 32 up (a repeat of 20 there: 0 of 800 failed, p50 1.77 s).

- **No tap failed up to 32 busy devices**, the most tried. The CPU is full from about 12: past that, more devices
  share the same throughput (about 12 verified taps a second) and each tap waits longer instead of failing. On kit
  4.38.41 (below) 72 to 79 of 400 steps failed at 20.
- **Cost per busy device-hour:** $0.0088 at 32, $0.0234 at 12 (list price / devices). Per 1,000 verified taps at
  the VM's peak rate: about $0.006.
- **One idle device:** 0.017 cores (20 idle devices used 0.34 cores in all; one device's own cgroups 0.019 cores).
- **New device to the app's UI** (`up`, the host already warm): 8.6 s median of 3 (8.5 to 9.5 s).

## Agent calls

Measured 2027-01-02 on the machine and release of the density table above, one device, an idle host, one call a second, N=20 each:

| What | p50 | p95 |
|---|---|---|
| Empty agent call (MCP `execute`, a script the session already ran) | 6.0 ms | 6.0 ms |
| Agent call with a new script (new text, type-checked) | 8.3 ms | 9.0 ms |
| Verified tap (`execute` of a tap that answers once its expected label is on screen) | 199 ms | 222 ms |

Older: measured 2026-12-18 on the same kind of machine, kit 4.38.46, another small sample app. N is the number of calls.

| What | Result |
|---|---|
| Empty agent call (MCP `execute`, a script the session already ran) | 6.5 ms (p50, one call a second, N=20; p95 7.1 ms); 11.5 ms back to back (p95 37 ms) |
| Agent call with a new script (MCP `execute`, new script text, type-checked) | 64 ms (p50, one call a second, N=20; p95 66 ms) |
| Verified tap (MCP `execute` of a tap that answers once its expected label is on screen) | 291 ms (p50, N=20; p95 313 ms); 280 ms a tap inside one script (p50, N=60; p95 300 ms) |
| Tap, then read the screen (`tap` without an expectation, then `look` until the label shows) | 510 ms (p50, N=20; p95 528 ms); the label showed on the first look 20 of 20 times |

## Cost against a Mac runner

The measurement behind "up to 10x cheaper than Mac runners". DemoApp runs the same 40 UI flows on every commit, on Mac
simulators and on Frostline. Measured 2026-12-17 on four commits (median of the four pairs), kit 4.38.45.

| | Mac | Frostline |
|---|---|---|
| Machine (measured on) | 12-vCPU M4 Mac runner, iOS Simulator, Maestro | Azure `Standard_D8ps_v6` (8 vCPU Arm, 32 GiB), `frostline test flow`, 4 devices |
| The 40 flows (the test step, median) | 12 min 18 s | 7 min 37 s |
| Priced at GitHub's list rate (checked on GitHub's runner pricing page 2026-12-18) | $0.102 a minute, the 5-core M2 Pro macOS runner: about $1.25 a run | $0.014 a minute, the 8-core Linux arm64 runner: about $0.11 a run |

The times cover the simulator and the test tool together, and the tools differ. Neither includes building the app or
starting the machine. The measured Mac is not the runner whose price is quoted: it was a 12-vCPU M4 from another provider,
priced here at GitHub's 5-core M2 Pro rate.

## The headline numbers on kit 4.38.41

Measured 2026-12-15 and 12-16 on an Azure `Standard_D8ps_v6` (8 vCPU Cobalt 100 / Neoverse N2, 32 GiB, about $0.28 an
hour at list price), kit 4.38.41 plus the change named in each row. N is the number of runs.

| What | Result | Setup |
|---|---|---|
| New device to the app's UI (`up`, the host already warm) | 8.4 s (3 of 3 runs, 8.42 to 8.53 s) | kit 4.38.41 |
| One idle device | 0.015 cores, 410 to 445 MB (the device's cgroup) | kit 4.38.41; 20 idle devices used 0.33 cores in all |
| 16 busy devices on one VM, each doing 20 verified taps, 2 rounds | 0 of 320 steps failed; step p50 1.16 to 1.19 s | kit 4.38.41; at 20 devices, 72 to 79 of 400 steps failed |
| Take over a reviewed state live (from the browser's request to a live device; a preview, [not in a release yet](review.md#preview-opening-a-bundle-in-the-page)) | p50 403 ms, p95 625 ms (N=24) | kit 4.38.41 with `frostline live`; a frozen copy of the state thawed |
| Browser input to the first changed pixel | p50 88 ms, p95 131 ms (N=20) | Chrome over an ssh forward to the VM, same region |

## Install

| Machine | Install (installer, from a bare VM) | Source |
|---|---|---|
| 8 vCPU, 32 GiB, 128 GB Premium SSD (Azure `Standard_D8ps_v6`), `get.sh` | 7 min 39 s and 8 min 25 s (two fresh VMs), of which Apple's download and unpack 2 min 36 s to 2 min 57 s; then `up settings` 9.3 to 11.1 s | MEASURED 2026-12-16, kit 4.38.41 |
| 8 vCPU, 32 GiB, 128 GB Premium SSD (Azure `Standard_D8ps_v6`), installer, packages beside the first launch | 6 min 45 s and 8 min 16 s (two fresh VMs; Apple's download 3 min 54 s and 5 min 01 s); after the runtime is ready 1 min 49 s and 2 min 17 s (the stock installer, same day: 5 min 57 s and 6 min 51 s); `wait --for cache-ready` 85 s after the installer, then `up settings` 9.2 s | MEASURED 2026-12-16, kit 4.38.42 |
| 2 to 8 vCPU (Azure `Standard_D2ps_v6`, `D4pls_v6`, `D8pls_v6`, `D8ps_v6`), Premium SSD, `get.sh` | 7 min 26 s (2 vCPU, 7.7 GiB), 8 min 12 s (4 vCPU, 7.7 GiB), 6 min 26 s (8 vCPU, 16 GiB), 5 min 54 s (8 vCPU, 32 GiB); then `up settings` 35.9 s (2 vCPU) and 43.9 s (4 vCPU) while the shared cache builds | MEASURED 2026-12-16, kit 4.38.43 |
| 4 vCPU, 16 GiB, 128 GB Standard SSD (Azure `Standard_D4ps_v6`) | 11 min 38 s, of which Apple's download 7 min 11 s | MEASURED 2026-12-11, kit 4.38.34.1 |
| 8 vCPU, 32 GiB, 128 GB Premium SSD (Azure `Standard_D8ps_v6`), `get.sh` | 5 min 30 s, 6 min 09 s and 6 min 33 s (three fresh VMs), of which Apple's download and unpack 2 min 35 s to 3 min 36 s (55 and 40 MB/s: the disk's write cap, then Apple's server); `wait --for cache-ready` 92 to 115 s after the installer; then `up settings` 9.3 s, the sample app 11.9 s, a tap 1.1 s | MEASURED 2026-12-18, Frostline 0.1.0 |
| GitHub-hosted `ubuntu-24.04-arm`, private repository (2 vCPU, 8 GiB), the action | 5 min 05 s (kit not cached), 4 min 51 s (cached), without the first launch; whole job with one flow 9 min 47 s and 7 min 47 s | MEASURED 2026-12-16, kit 4.38.41 |
| GitHub-hosted `ubuntu-24.04-arm`, private repository (2 vCPU, 8 GiB), the action | whole job with one flow 10 min 04 s (kit not cached) and 9 min 12 s (cached): making room 60 s and 33 s, the install 4 min 50 s and 4 min 39 s (Apple's download 2 min 46 s at 53 MB/s), the job's first launch 2 min 32 s | MEASURED 2026-12-18, Frostline 0.1.0 |
| GitHub-hosted `ubuntu-24.04-arm`, public repository (4 vCPU, 16 GiB, 106 GB free), the action | runner start to the flow passed 7 min 23 s and 7 min 18 s (kit not cached, then cached): making room 59 s and 57 s, the install 3 min 43 s and 3 min 40 s (Apple's download 2 min 10 s and 2 min 14 s, 63 to 66 MB/s), the first launch 1 min 42 s and 1 min 37 s, the flow 15 s; then `up` 12 s and a tap 2 s, the shared cache 3 min more, `up` 9 s and a tap 0.7 s | MEASURED 2026-12-18, Frostline 0.1.0 |

Disk use: 22 GB over the bare system at the install's peak, MEASURED 2026-12-02 on alpha-4.38.10 (4-vCPU VM, 128 GB Standard
SSD); not measured again since. Apple's runtime is 8.5 GB to download and about 17 GB unpacked.

Older kits, by disk: [Install on older kits](#install-on-older-kits).

## Ready-made VM image

An installed machine with its shared cache built, captured as an Azure Compute Gallery image
([CI: your own image](ci.md#your-own-image-ready-at-boot)). MEASURED 2026-12-18, Frostline 0.1.0, Azure `Standard_D8ps_v6`, 128 GB Premium SSD:

| Step | Time |
|---|---|
| Bake: VM, install, shared cache, snapshot, image version | 14 to 20 min; the image version alone 10 to 12 min |
| A VM from the image, created | 33 to 37 s |
| Its first `up` of the sample app | 32 to 74 s (the disk fills in from the image as it is read, about 47 MB/s) |
| VM create to the first tap | 82 to 105 s over SSH; 159 s through `az vm run-command` (about 30 s a call) |
| The same VM stopped and started again (disk filled in) | start 46 s, `up` 21 s |

A hosted runner on the same release spends 7 to 10 minutes before its first flow passes (above): most of it Apple's
download and the first launch, both of which the image already holds.

## Install on older kits

Fresh Azure VMs, single run each, by disk. The installer then did less (no packages beside the first launch), so these
are not comparable with the table above.

| Machine and disk | Installer | First app on screen (from bare VM) | First cached launch (from bare VM) |
|---|---|---|---|
| 8 vCPU, Standard SSD 128 GB | 674 s | 711 s | 1,206 s |
| 8 vCPU, Premium P20 (512 GB) | 322 s | 362 s | 839 s |
| 8 vCPU, Premium P30 (1 TB) | 275 s | 311 s | 785 s |
| 4 vCPU, Standard SSD 128 GB | 675 s | 716 s | 1,035 s |

That table: MEASURED by 2026-11-22, on kit 4.37.15 or older (the date it was published).

- MEASURED 2026-12-02 (alpha-4.38.10, the installer only, including the first launch): 4-vCPU fresh VM with a 128 GB
  Standard SSD 649 s; GitHub-hosted `ubuntu-24.04-arm` 425 to 460 s.
- MEASURED 2026-12-04 (alpha-4.38.15, fresh 4-vCPU VM, 128 GB Standard SSD): installer 728 s, of which Apple's download
  was 430 s and the first launch 108 s; `frostline wait --for cache-ready` returned 4m 41s after the installer.
- MEASURED 2026-12-11 (alpha-4.38.34.1, fresh 4-vCPU, 16 GiB VM, 128 GB Standard SSD): installer 698 s, of which Apple's
  download was 431 s and the first launch 107 s; `frostline wait --for cache-ready`, run after the first-run commands,
  took 185 s.

## React Native on the box

Metro, the project and the edits on the box: an arm64 Ubuntu 24.04 container with 8 vCPU, kit 4.38.45, MEASURED 2026-12-17. Two
new apps, each built once on a macOS runner.

| What | Expo 58 (React Native 0.88) | Bare React Native 0.89 |
|---|---|---|
| `rn up` until the app is ready | 15.5 s and 16.9 s, until a label was on screen | 18.4 s, one run, not waiting for a label |
| Save a JavaScript edit until `wait` sees the new text (Fast Refresh) | 0.32 s, 5 of 5 edits | 0.32 s, 5 of 5 edits |
| Full reload until the new text is on screen (`rn reload --expect`) | 2.0 to 2.2 s, without the wait between reloads | 0.8 s, one run |
| First `app add` of the build | 171 s, right after the kit was installed | 35 s, but its warm-up step failed |

Since the add's warm-up of a development client stops at its first UI: first `app add` of an Expo SDK 58 development build 18.4 s,
90.8 s before, median of 3 each with fresh build content; the first `rn up` after it 23.7 s, 24.0 s before. A whole 8-vCPU lab
VM, kit 4.38.47, MEASURED 2026-12-18.

## Density on older kits

One 8-vCPU, 32 GiB arm64 VM, our sample app (ParityLab), [the bench](../canon/ci/examples/bench/) with its default options, two runs, kit 4.38.35, 2026-12-12:

| Measure | Result | Source |
|---|---|---|
| Devices running a UI flow at once, every flow run passing | 8 on kit 4.38.35, which admitted one device per vCPU; kits 4.38.37 to 4.38.42 admitted 1.5 per vCPU (12 here), MEASURED on 4.38.36 in the next table. Since 4.38.43 a box admits by CPU and memory instead ([capacity](../canon/docs/ALPHA-KNOWN-ISSUES.md#devices-and-sessions)) | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):20 |
| Warm launch to first frame, median of 5, on the launch's own clock (a person waited longer, see the top) | 6.21 s and 6.16 s | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):21 |
| First frame with 8 devices started at once, on the launch's own clock | 14.0 s and 14.3 s | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):23 |
| Memory per device, idle and running the flow | 574 and 551 MiB idle; 705 and 685 MiB running | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):24-25 |
| CPU per device running the flow | 0.741 and 0.738 cores | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):28 |
| The same flow on 8 vCPUs with 16 GiB, then 8 GiB (kit 4.38.36, one run each) | 16 GiB: 8 devices by default using 6.2 GiB, 16 with the limit raised; 8 GiB: 3 by default, 6 raised | [HARDWARE-4.38.36.md](../canon/docs/numbers/HARDWARE-4.38.36.md) |
| Flow step time, 95th percentile, at 8 devices | 1500 ms and 1493 ms | [DENSITY-4.38.35.md](../canon/docs/numbers/DENSITY-4.38.35.md):29 |

Devices per vCPU, the same box, ParityLab's 9-step flow looping nonstop on every device (MEASURED 2026-12-12, kit 4.38.36, [DENSITY-4.38.36.md](../canon/docs/numbers/DENSITY-4.38.36.md)):

| Devices | Flow runs passed | Step p50, p95 | Steps a second | Cores busy |
|---|---|---|---|---|
| 8 | 181 of 181 | 69 ms, 1496 ms | 13.6 | 5.58 |
| 12 (the default of kits 4.38.37 to 4.38.42: 1.5 per vCPU), two runs | 226 of 226, 229 of 229 | 99-100 ms, 1683-1692 ms | 16.9-17.2 | 7.2 |
| 16 (the limit raised: `FROSTLINE_MAX_DEVICES=2x` on those kits) | 236 of 236 | 134 ms, 1843 ms | 17.7 | 7.63 |

About 700 MiB of active memory per device. Throughput levels off past 12.

Not measured on kit 4.38.43 or newer (where a box admits by CPU and memory): devices per box for box shapes other than 8 vCPUs, and for a heavy app.

What does not work yet: [canon/docs/ALPHA-KNOWN-ISSUES.md](../canon/docs/ALPHA-KNOWN-ISSUES.md).

