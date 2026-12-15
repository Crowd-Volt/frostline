# Frostline

Give your coding agent somewhere to test its iOS changes. Frostline runs your arm64 iOS simulator build on an arm64 Linux box, and the agent taps through it, reads the screen and records every frame.

Frostline is a compatibility layer, not a virtual machine. It uses a modified Darling kernel-interface layer, and the app's arm64 code runs directly on the CPU in Linux processes. Apple's frameworks come from the iOS simulator runtime that your machine downloads from Apple.

> **Notice.** Frostline is an independent project. It is not affiliated with, endorsed by, or sponsored by Apple Inc. No Apple software is distributed in this repository or in its releases. You obtain Apple components yourself, lawfully, under Apple's terms: the iOS simulator runtime (the installer downloads it from Apple on your machine) and Xcode (to build your apps). Apple, iOS, iPhone, Mac, and Xcode are trademarks of Apple Inc. Nothing here is legal advice, and this project has not had a legal clearance. See [NOTICE](NOTICE).

Some Darling-layer fixes are ported from [x86sim](https://github.com/x86sim/x86sim) under GPL-3.0-or-later (its libkqueue fixes under ISC), and some Metal (Indium) fixes re-implement its ideas. Each patch names its x86sim commit, and [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES) lists the ported ones.

Frostline is alpha software. Read [the known issues](canon/docs/ALPHA-KNOWN-ISSUES.md) before you rely on it.

During setup, your machine downloads Apple's iOS 26.5 simulator runtime (about 8.5 GB) directly from Apple and verifies every file against a pinned manifest. Frostline hosts no Apple runtime binaries, SDKs, or keys, and none are in this repository.

## Why use it

- **It runs on a plain arm64 Linux box.** No guest OS, no CPU emulation, no GPU.
- **It is made to be driven.** One `frostline` command and an MCP server. An agent's script can tap, type, wait and check in one call, and a failed check says what was on screen.
- **You can check every frame.** Record each presented frame, freeze the screen and step through it, or slow the app's clock.
- **One box runs several devices.** On kit 4.38.36 (2026-12-12), an 8-vCPU, 32 GiB arm64 VM ran 12 devices at once (its limit raised; the default from the next kit, 1.5 per vCPU), each repeating a short UI flow with every run passing, at 17 flow steps a second against 13.6 with 8 devices ([the numbers](canon/docs/numbers/DENSITY-4.38.36.md)). An idle device took about 550 to 575 MiB of memory, a busy one about 685 to 705 MiB. This was our sample app and two runs: [the numbers](canon/docs/numbers/DENSITY-4.38.35.md), and [the bench that measured them](canon/ci/examples/bench/), which you can run on your own box.

## Quick start

Install once, on your arm64 Linux box. On a 4-vCPU, 16 GiB VM this took about 12 minutes (698 s on kit 4.38.34.1, 2026-12-11), 7 of them Apple's 8.5 GB download. Get `install-RELEASE.sh`, `frostline-kit-RELEASE.tar`, `SHA256SUMS` and `SHA256SUMS.sig` from the [release page](https://github.com/crowd-volt/frostline/releases) into an empty folder, with the release key `canon/ci/release-key.pub` from this repository (not from the release page):

```sh
openssl pkeyutl -verify -pubin -inkey release-key.pub -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig &&
  [ "$(ls install-*.sh frostline-kit-*.tar | wc -l)" = 2 ] &&
  grep -E '  (install-.*\.sh|frostline-kit-.*\.tar)$' SHA256SUMS | sha256sum -c - &&
  sudo bash ./install-*.sh --yes --keep-prev    # add --team for several people
```

The signature vouches for `SHA256SUMS`, `SHA256SUMS` for the installer, and the installer installs only the kit archive it was released with. The folder must hold just the one installer and the one kit. Releases are signed from the first one published after `canon/ci/release-key.pub` is committed; earlier releases have no `SHA256SUMS.sig`. On a Mac, use Homebrew's `openssl@3` (`/usr/bin/openssl` is LibreSSL).

Then (on the same VM these four took about 22 s together, kit 4.38.34.1, 2026-12-11):

```sh
frostline up settings                               # boot a device into Settings
frostline look                                      # what is on screen, with labels
frostline tap "General" --expect-visible "About"    # act, and check that it worked
frostline down --all --wait                         # throw the device away
```

No app of your own yet? Each release also has `frostline-sample-paritylab-RELEASE.tar.gz`: our small sample app, with its UI checks as a flow and as a script. It needs no Mac, and nothing in it comes from Apple ([what is in it](canon/ci/examples/sample/)):

```sh
tar xzf frostline-sample-paritylab-*.tar.gz && cd frostline-sample-paritylab
frostline app add ParityLab.app && frostline up ParityLab
frostline test flow parity.yaml --app ParityLab     # its checks: 10 steps
frostline run check.ts                              # the same checks as a script
```

Your own app, built for the arm64 iOS simulator (`-sdk iphonesimulator -arch arm64`) and copied to the box:

```sh
frostline app add MyApp.app
frostline up MyApp
```

A device build (an `.ipa` or `.xcarchive`: development, ad hoc or enterprise) is converted for the simulator when you add it, on kit 4.38.35 and later. App Store downloads are encrypted and are refused.

An agent on the same box (first end your own session with `frostline down --wait`: on your own box a plain `frostline up` holds the whole box, and an agent's device would wait 30 s and fail with `busy`):

```sh
claude mcp add frostline -- frostline mcp
```

A script for that agent, or for CI (save it as `check.ts`, run `frostline up settings`, then `frostline run check.ts`):

```ts
d.tap("General", {expect: {visible: "About"}});
console.log(d.look().labels?.map((l) => l.label));
```

`frostline doctor` checks the box, and [INSTALL.md](INSTALL.md) has every requirement, timings and troubleshooting.

**From a laptop.** On your own box, run `frostline serve invite` from your shell there. On a team box the admin runs `sudo frostline team add NAME`. Either prints a one-time invite and one install line. Paste the line on your macOS or Linux laptop, as yourself: it installs `frostline` and logs in. `frostline mcp install --device NAME` then adds Frostline to Claude Code, Codex and Cursor. Measured once, on an Apple silicon Mac 0.3 to 0.7 s of network round trip from the box: the install line took 31 s and the first `frostline up settings` 15 s. The full path: [the quickstart](canon/docs/ALPHA-QUICKSTART.md).

**iOS tests in CI.** Copy [the GitHub Actions workflow](canon/ci/examples/ios-on-linux/): your app is built on a macOS runner, then its XCUITests and a scripted agent drive run on a hosted Linux arm64 runner.

## Requirements

**Hardware.** We recommend an arm64 Linux box with 8 vCPUs and 16 GiB of RAM. It admits 8 devices at once by default (its memory's limit; 12 with 32 GiB), and 8 busy devices used about 6 GiB. 8 GiB is the minimum, and it runs 3 devices by default (measured with 8 vCPUs). Stop your devices before you update Frostline: an update can rebuild the shared cache, and on an 8 GiB box with 3 devices up that build ran out of memory. More than 16 GiB does not raise the default limit: past about 12 busy devices, the 8 vCPUs are what runs out. 16 GiB costs about 12% less than 32 GiB at Azure list price. These numbers come from our small sample app on kit 4.38.36 (2026-12-13), and real apps use more: [the numbers](canon/docs/numbers/HARDWARE-4.38.36.md).

- CPU: ARMv8.4 or newer with `ilrcpc` and `jscvt`. We test on Azure Cobalt 100 (Neoverse N2) and AWS Graviton4 (Neoverse V2). AWS Graviton3, Google Axion and NVIDIA Grace have the features but are untested. Graviton2, Ampere Altra and Raspberry Pi are refused by the installer.
- Ubuntu 24.04 arm64, a Linux 6.11 or newer kernel (it needs the `PROCMAP_QUERY` ioctl; Ubuntu's 6.8 GA kernel is refused), 4 KiB pages, systemd as PID 1, `sudo`, Python 3.10 or newer.
- 45 GB of free disk for a first install. Outbound HTTPS. No GPU.
- The installer accepts as little as 2 vCPUs and 8 GiB, for far fewer devices.

**Tested on:** Azure Arm VMs (`Standard_D4ps_v6`, `Standard_D8ps_v6` and `Standard_D8pls_v6`, Cobalt 100 / Neoverse N2, Ubuntu 24.04 arm64), AWS Graviton4 (`c8g.2xlarge`), GitHub-hosted `ubuntu-24.04-arm` runners, and a privileged Docker container. Not tested in WSL. The full table: [INSTALL.md](INSTALL.md).

## What it does not do

Frostline is not Apple's Simulator, and it does not replace a Mac. You still need Xcode, on a Mac or a macOS CI runner, to build your app and to ship it to the App Store. App Store downloads are encrypted and do not run. It has one runtime, iOS 26.5. It does not look or behave exactly like Apple's Simulator: on kit 4.38.34 (2026-12-09), 445 of 593 scripted steps (75.0%) across 78 open-source apps matched a Mac in both of two runs. SwiftUI, UIKit and React Native are the focus. Flutter support is a work in progress. 3D, Metal, games and maps are partial, everything is drawn on the CPU, there is no camera, and some apps crash. It is not a sandbox for code you do not trust: run it on a box that holds no secrets. Read [the known issues](canon/docs/ALPHA-KNOWN-ISSUES.md) first.

## What works

Focus on SwiftUI, UIKit and React Native/Expo for everyday UI tests. Most web and hybrid apps also work.
**Flutter support is a work in progress.** Kotlin Multiplatform, .NET, 3D, Metal, games and maps have partial
coverage. The camera has no feed yet.

The figures in this table are from older kits (alpha-4.38.32 board, 2026-12-07; React Native corpus on alpha-4.38.33). They have not been re-measured on the launch kit: TODO(bench). "Respond" means the app launches and responds to input in both of two launch-ladder runs. "Match" means at least 80% of an app's scripted steps match Apple's simulator on a Mac.

| App kind | Status | Measured | Known gaps |
|---|---|---|---|
| React Native / Expo | works | Board apps: 6 of 6 respond, 5 of 6 match, 89.6% of steps match. A separate corpus of 10 open-source apps (alpha-4.38.33): 10 of 10 reach the right first screen in 8.5 to 12.7 s, 7 of 10 pass their core flow in both runs with no app-side failure, and none crashed in 26 runs | Rocket.Chat (3 runs) crashed during or after board tests (alpha-4.38.32, not re-measured since). The React Native Skia example's exit crash is gone on the alpha-4.38.34 board (2 runs). Maps untested. 4 of the 10 corpus apps were built on Linux; the others were built on a Mac |
| SwiftUI | works | 21 of 21 respond, 14 of 21 match, 81.2% of steps match | The misses include MapKit, material (blur) effects, layout, and live data or failures on the Mac side of the comparison |
| UIKit | works | 11 of 11 respond, 8 of 11 match, 85.1% of steps match | Text metrics (Runestone), landscape (Moonlight), capture timing |
| Flutter | **Work in progress** | 9 of 9 respond, 4 of 9 match, 57.3% of steps match | Most misses look like live data that differs from the Mac reference (inferred, not proven): Hacki, Thunder, Saber. Immich and AppFlowy are capture timing. 5 Flutter app runs crashed during or after the test |
| Web and hybrid (Capacitor, Ionic, Tauri, Toga) | works | 7 of 7 respond, 5 of 7 match, 91.1% of steps match | WebGL is off until an app first asks for it |
| Kotlin Multiplatform, .NET | partial | KMP/Compose: 7 of 7 tested respond, 3 of 8 match. .NET: 2 of 3 respond, 2 of 3 match | Avalonia is not running 10 s after launch. Most KMP misses are live data (inferred). 4 KMP app runs crashed during or after the test |
| 3D, Metal, games (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | partial | 9 of 12 respond | Metal is drawn in software on the CPU. An app that links only SceneKit falls back to OpenGL and draws wrongly. RealityKit models are missing (VRMKit). Glide's UI tests never start (the accessibility handshake). Some Bevy scenes and a LÖVE game do not draw; RetroArch draws at the wrong scale. Video in a Metal scene can stall at 3x |
| Maps (MapKit) | partial | Map captures that still showed the loading grid (3 map apps, 5 passes each): 18 of 40 before the fix now in alpha-4.38.33, 1 of 40 with it | No React Native maps app tested |
| Camera | not yet | Camera and microphone permission prompts work (1 app) | No camera feed |

On the alpha-4.38.32 board (older kit), an app crashed during or after its test in 21 of 161 app runs (8 of them after every step had
passed). This happened across Flutter, Kotlin Multiplatform, React Native, SwiftUI, game and two other apps, and two crash signatures
account for 16 of the 21. Fixes for 16 of them are merged. TODO(bench): count on the launch kit.

These are the step board (two runs each, with a third run where the first two differed) and the corpus. Some apps are compared by first screen only and are
counted in the launch ladder below. Fixes that are built but not released are not counted here.

## Numbers

Frostline is compared with Apple's iOS 26.5 Simulator on a Mac (Xcode 27.2 reference captures): the same apps and the same scripted taps, compared by screenshot and accessibility tree. Each number says which kit it was measured on and when. No number here was measured on the launch kit yet.

### Parity with a Mac

| Measure | Result | Source |
|---|---|---|
| Scripted steps that match the Mac in both of two runs | 445 of 593 (75.0%), 78 open-source apps (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):24 |
| Steps matching per run, steps spoiled by live data or capture timing not counted | 78.3% (448 of 572) and 80.2% (462 of 576); 80.3% by majority of runs (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):24 |
| Launch ladder, 104 apps: launch and stay up | 100 (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):33 |
| Launch ladder, 104 apps: respond to input | 98 (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):34 |
| Launch ladder: first screen matches the Mac | 55 of the 74 apps that have a Mac capture (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):35 |
| Median time to ready, ladder, two runs | 8.60 s and 8.54 s (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):36 |
| Median time to first UI, ladder, two runs | 6.67 s and 6.76 s (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):37 |

The same scorer gave 450 of 593 (75.9%) on kit 4.38.33.1, so 5 steps were lost between the two ([PARITY-4.38.34.md](canon/docs/numbers/PARITY-4.38.34.md):23-27). Each is a one-run timing flip, a known one-off or live data. One app (K2-ImageViewer) launches about 2.8 s slower on the ladder. Most of that comes from how the ladder starts two devices together (lines 42-45). One probe of an Ionic app (W3-IonicStarter) took 8.6 s to a complete first screen on kit 4.38.34 against 7.6 s on kit 4.38.26 (measured on kit 4.38.34, 2026-12-09; lines 46-51). These are one board on one box. Run-to-run swings of a few points are normal.

### Density

One 8-vCPU, 32 GiB arm64 VM, our sample app (ParityLab), [the bench](canon/ci/examples/bench/) with its default options, two runs, kit 4.38.35, 2026-12-12:

| Measure | Result | Source |
|---|---|---|
| Devices running a UI flow at once, every flow run passing | 8 on kit 4.38.35, which admitted one device per vCPU; kits after 4.38.36 admit 1.5 per vCPU (12 here), MEASURED on 4.38.36 in the next table | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):20 |
| Warm launch to first frame, median of 5 | 6.21 s and 6.16 s | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):21 |
| First frame with 8 devices started at once | 14.0 s and 14.3 s | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):23 |
| Memory per device, idle and running the flow | 574 and 551 MiB idle; 705 and 685 MiB running | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):24-25 |
| CPU per device running the flow | 0.741 and 0.738 cores | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):28 |
| The same flow on 8 vCPUs with 16 GiB, then 8 GiB (kit 4.38.36, one run each) | 16 GiB: 8 devices by default using 6.2 GiB, 16 with the limit raised; 8 GiB: 3 by default, 6 raised | [HARDWARE-4.38.36.md](canon/docs/numbers/HARDWARE-4.38.36.md) |
| Flow step time, 95th percentile, at 8 devices | 1500 ms and 1493 ms | [DENSITY-4.38.35.md](canon/docs/numbers/DENSITY-4.38.35.md):29 |

Devices per vCPU, the same box, ParityLab's 9-step flow looping nonstop on every device (MEASURED, kit 4.38.36, [DENSITY-4.38.36.md](canon/docs/numbers/DENSITY-4.38.36.md)):

| Devices | Flow runs passed | Step p50, p95 | Steps a second | Cores busy |
|---|---|---|---|---|
| 8 | 181 of 181 | 69 ms, 1496 ms | 13.6 | 5.58 |
| 12 (the default: 1.5 per vCPU), two runs | 226 of 226, 229 of 229 | 99-100 ms, 1683-1692 ms | 16.9-17.2 | 7.2 |
| 16 (`FROSTLINE_MAX_DEVICES=2x`) | 236 of 236 | 134 ms, 1843 ms | 17.7 | 7.63 |

About 700 MiB of active memory per device. Throughput levels off past 12.

Not measured on kit 4.38.34 or newer: other box shapes, other apps, a heavy app's devices per box, and cost against another simulator project (TODO(bench)).

What does not work yet: [canon/docs/ALPHA-KNOWN-ISSUES.md](canon/docs/ALPHA-KNOWN-ISSUES.md).

## Documentation

| you want to | read |
|---|---|
| install and run a first app | [INSTALL.md](INSTALL.md), then [the quickstart](canon/docs/ALPHA-QUICKSTART.md) |
| know what does not work yet | [known issues and limits](canon/docs/ALPHA-KNOWN-ISSUES.md) |
| move to a fixed release or roll back | [canon/docs/ALPHA-UPDATE.md](canon/docs/ALPHA-UPDATE.md) |
| remove Frostline | [INSTALL.md §7](INSTALL.md#7-uninstall) |
| run your XCTest or XCUITest bundles | [canon/docs/TESTING.md](canon/docs/TESTING.md); recording and tests under a slowed clock: [TIME-SCALE.md](canon/docs/TIME-SCALE.md) |
| set up or move the iOS runtime | [canon/docs/SETUP.md](canon/docs/SETUP.md) |
| drive a box from your laptop, or develop React Native | [canon/remote/SERVE.md](canon/remote/SERVE.md), [canon/extensions/rn/README.md](canon/extensions/rn/README.md) |
| run iOS tests in CI | [canon/ci/examples/](canon/ci/examples/) |
| measure a box yourself | [canon/ci/examples/bench/](canon/ci/examples/bench/) |
| give an agent the tools | [canon/docs/agent/AGENTS.md](canon/docs/agent/AGENTS.md) and [SKILL.md](canon/docs/agent/SKILL.md) |
| build an app bundle Frostline accepts | [canon/docs/INSTALL-CONTRACT.md](canon/docs/INSTALL-CONTRACT.md) |
| contribute | [CONTRIBUTING.md](CONTRIBUTING.md) |

## Security

Read [SECURITY.md](SECURITY.md) before installing on any machine with sensitive data: the installer runs as root, installs the root namespace service (`frostline-nsd`), and runs simulator apps without iOS sandbox confinement.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local verification (`umask 002 && python3 canon/ci/pr_check.py`), Conventional Commits, pull-request expectations, and what must never be committed.

## Licensing & Notices

- Frostline's own code is licensed under the **GNU General Public License, version 3 only** (`GPL-3.0-only`); the text is in [COPYING](COPYING).
- [LICENSE](LICENSE) says what that covers and what it does not: changes to third-party code stay under that code's licence, and the Darling core is GPL-3.0 with APSL-2.0 and ISC parts.
- Third-party components and attributions are listed in [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES), and summarised in [NOTICE](NOTICE).
- Source repository: https://github.com/crowd-volt/frostline
