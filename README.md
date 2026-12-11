# Frostline

Frostline is an experimental compatibility layer for running ARM64 iOS **simulator** applications on ARM64 Linux, using a modified Darling kernel-interface layer and externally supplied Apple Simulator frameworks. It runs apps directly in Linux processes (similar to Wine) rather than booting an iOS VM, and renders in software (no GPU required). One command, `frostline`, drives apps, reads accessibility trees and records video, from a shell on the box, from a laptop, or through its MCP server for agents.

> Frostline is an independent project. It is not affiliated with, endorsed by, or sponsored by Apple Inc. Apple, iOS, iPhone, Mac, and Xcode are trademarks of Apple Inc.

During setup, your machine downloads Apple's iOS 26.5 simulator runtime (~8.5 GB) directly from Apple and verifies every file against a pinned manifest. Frostline hosts no Apple runtime binaries, SDKs, or keys, and none are in this repository.

## Requirements (Summary)

| | Minimum / Supported |
|---|---|
| **CPU** | **ARM64 (`aarch64`), ARMv8.4+** with `ilrcpc` and `jscvt` (Neoverse N2 / Azure Cobalt 100, Neoverse V1 / AWS Graviton3, Neoverse V2 / AWS Graviton4, Google Axion, NVIDIA Grace). **AWS Graviton2, Ampere Altra (Neoverse N1), and Raspberry Pi / Cortex-A7x boards fail with `SIGILL` and are refused by the installer.** |
| **OS & Kernel** | **Ubuntu 24.04 LTS arm64**, Linux 6.8+ with **`PROCMAP_QUERY` ioctl (Linux 6.11+)** (Ubuntu HWE or rolling cloud kernel; 6.8 GA is refused), **4 KiB pages**, `systemd` as PID 1, `sudo`, Python 3.10+. |
| **Compute & Disk** | **2 vCPUs** min (4+ recommended, 8 comfortable); **8 GiB RAM** min (warns below 12 GiB, 16 GiB tested); **45 GB free disk** min for first install (80 GB+ comfortable). |
| **Network & GPU** | Outbound HTTPS. No GPU needed. |

**Tested on:** Azure Arm VMs (`Standard_D4ps_v6` and `Standard_D8ps_v6`, Cobalt 100 / Neoverse N2, Ubuntu 24.04 arm64). AWS Graviton3/4, Google Axion, NVIDIA Grace, and Apple-Silicon ARM64 Linux VMs match the CPU spec but are untested. Tested in a privileged Docker container; not tested in WSL.

See [INSTALL.md](INSTALL.md) for the full requirements table, tested-on matrix, timings, and troubleshooting.

## Quick start

**You have a box** (your own, or a team box somebody added you to). From a macOS or Linux laptop, in about five
minutes:

1. On your own box, run `frostline serve invite` from your shell there. On a team box the admin runs
   `sudo frostline team add NAME`. Either prints a one-time invite and one install line.
2. Paste the line on your laptop, as yourself. It installs `frostline` and logs in.
3. `frostline mcp install --device NAME` adds Frostline to Claude Code, Codex and Cursor. Restart the agent.
4. `frostline app add MyApp.app`, `frostline up MyApp`, `frostline look`, `frostline tap "Sign in"` (a label your app
   shows). Without a build: `frostline up settings`.

The full path, agent setup and limits: [canon/docs/ALPHA-QUICKSTART.md](canon/docs/ALPHA-QUICKSTART.md).

**You are setting up a box.** Download `install-RELEASE.sh`, `frostline-kit-RELEASE.tar` and `SHA256SUMS` from the
release page, then:

```sh
sha256sum -c --ignore-missing SHA256SUMS && sudo bash ./install-RELEASE.sh --yes --keep-prev    # add --team for several people
frostline doctor
frostline up settings
frostline look --raw
frostline down --all --wait
```

Details: [INSTALL.md](INSTALL.md).

**You want iOS tests in CI.** Copy [the GitHub Actions workflow](canon/ci/examples/ios-on-linux/): your app is built on a
macOS runner, then its XCUITests and a scripted agent drive run on a hosted Linux arm64 runner.

## What works

Frostline's main targets are React Native/Expo, SwiftUI, UIKit and Flutter apps, plus web and hybrid apps. Most React
Native/Expo, SwiftUI, UIKit, web and hybrid apps work today. Flutter, Kotlin Multiplatform and .NET apps launch and respond,
but fewer of their steps match the Mac. 3D, Metal and games, maps and some other areas are partial and still being worked
on. The camera has no feed yet.

Figures are from 2026-12-07. "Respond" means the app launches and responds to input in both of two launch-ladder runs. "Match" means at
least 80% of an app's scripted steps match Apple's simulator on a Mac. Board figures are from alpha-4.38.32. React Native
corpus figures are from alpha-4.38.33.

| App kind | Status | Measured | Known gaps |
|---|---|---|---|
| React Native / Expo | works | Board apps: 6 of 6 respond, 5 of 6 match, 89.6% of steps match. A separate corpus of 10 open-source apps (alpha-4.38.33): 10 of 10 reach the right first screen in 8.5–12.7 s, 7 of 10 pass their core flow in both runs with no app-side failure, and none crashed in 26 runs | React Native Skia runtime-effect shaders draw blank. Rocket.Chat (3 runs) and the React Native Skia example (2 runs) crashed during or after board tests. Maps untested. 4 of the 10 corpus apps were built on Linux; the others were built on a Mac |
| SwiftUI | works | 21 of 21 respond, 14 of 21 match, 81.2% of steps match | The misses include MapKit, material (blur) effects, layout, and live data or failures on the Mac side of the comparison |
| UIKit | works | 11 of 11 respond, 8 of 11 match, 85.1% of steps match | Text metrics (Runestone), landscape (Moonlight), capture timing |
| Flutter | partial | 9 of 9 respond, 4 of 9 match, 57.3% of steps match | Most misses look like live data that differs from the Mac reference (inferred, not proven): Hacki, Thunder, Saber. Immich and AppFlowy are capture timing. 5 Flutter app runs crashed during or after the test |
| Web and hybrid (Capacitor, Ionic, Tauri, Toga) | works | 7 of 7 respond, 5 of 7 match, 91.1% of steps match | WebGL is off until an app first asks for it |
| Kotlin Multiplatform, .NET | partial | KMP/Compose: 7 of 7 tested respond, 3 of 8 match. .NET: 2 of 3 respond, 2 of 3 match | Avalonia is not running 10 s after launch. Most KMP misses are live data (inferred). 4 KMP app runs crashed during or after the test |
| 3D, Metal, games (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | partial | 9 of 12 respond | Metal is drawn in software on the CPU. An app that links only SceneKit falls back to OpenGL and draws wrongly. RealityKit models are missing (VRMKit). Glide's UI tests never start (the accessibility handshake). Some Bevy scenes and a LÖVE game do not draw; RetroArch draws at the wrong scale. Video in a Metal scene can stall at 3x |
| Maps (MapKit) | partial | Map captures that still showed the loading grid (3 map apps, 5 passes each): 18 of 40 before the fix now in alpha-4.38.33, 1 of 40 with it | alpha-4.38.33 has not had a full board yet. No React Native maps app tested |
| Camera | not yet | Camera and microphone permission prompts work (1 app) | No camera feed |

On the alpha-4.38.32 board, an app crashed during or after its test in 21 of 161 app runs (8 of them after every step had
passed). This happened across Flutter, Kotlin Multiplatform, React Native, SwiftUI, game and two other apps, and two crash signatures
account for 16 of the 21.

These are the step board (77 apps, two runs each, with a third run where the first two differed) and the corpus. Some apps are compared by first screen only and are
counted in the launch ladder below. Fixes that are built but not released are not counted here.
Everything that does not work yet: [canon/docs/ALPHA-KNOWN-ISSUES.md](canon/docs/ALPHA-KNOWN-ISSUES.md).

## Status and limits

This is a 0.1 preview. Compatibility, speed and density figures:

Frostline is measured against Apple's iOS 26.5 Simulator on a Mac: the same apps and the same scripted taps, compared by screenshot and accessibility tree. On alpha-4.38.32 (2026-12-07), 75.0% and 76.3% of comparable steps across 77 apps match the Mac in two full runs (steps spoiled by live content or capture timing are not counted; an all-black capture is never counted as a match; the blank-capture fix is applied to the recorded scores). Counting every compared step, 70.2% (416 of 593) match in both runs; three one-off infrastructure failures (CodeApp, SwiftRadio, AppFlowy) cost that figure about 3 points. In a separate ladder of 104 apps, 100 launch and stay up, 97 respond to input, and the first screen matches the Mac for 47 of the 74 apps with a reference capture. The biggest sources of difference are live server data and other faults on the Mac reference side, screens captured before an app finishes drawing, layout at some screen scales, some graphics engines, and maps.

Density, on an 8-vCPU, 31 GiB ARM64 Linux host (`Standard_D8ps_v6`, Ubuntu 24.04, kernel 7.0, software rendering, shared dyld cache ready). Idle figures are from alpha-4.38.18, two runs per point: a light UIKit app (Bark) uses 906 MiB PSS for one device, and 348 and 307 MiB PSS per device at 8 and 16 idle devices (about 400 MiB per device of actual box RAM, counting tmpfs and kernel page tables; 7.5 GiB of box RAM in use at 16 devices). Each idle device takes 0.011–0.026 cores and 200–350 kernel wakeups a second (3.8% of total host CPU at 16 idle devices, `frostline-core` included). Launching Bark takes 6.4 s alone (warm or `--clear-state`), about 6.8 s beside 3 or 7 idle devices under `--cpus auto` (a launch uses every CPU until it is ready; 8.0–8.8 s on 4.38.18, which does not have that yet), and 13–16 s until all are ready for 8 launches at once. By default Frostline allows one device per vCPU, up to what memory holds at 1.5 GiB each after 2 GiB: 8 on this host (alpha-4.38.21 and earlier allow 5; `FROSTLINE_MAX_DEVICES` changes it), and one non-root account holds at most max(8, 2 × devices up) calls at once, never more than 24. Under continuous back-to-back UI driving (`tap`, `look`, `swipe`), measured by an independent verification on a 4.38.12-based build, 8 vCPUs saturate at about 8 active light devices (peak 6.1 operations a second, `tap` p95 2.0 s; up to 32 idle devices fit in RAM), while a heavier Flutter app (LocalSend, about 850–890 MiB of box RAM per device; its home screen animates all the time, so it takes about 1 idle core alone and 0.15–0.17 per device at 16) saturates the host at 4–8 active devices (14.8 GiB of RAM and 32–36% CPU with 16 idle). Devices share the host CPUs by default (`--cpus share`): measured on alpha-4.38.31 (8 vCPUs, Wikipedia driven back to back, two runs per setting), `look` answers in about half the time of `--cpus auto`'s fixed per-device blocks at 12 and 16 active devices (p50 150 against 240–280 ms at 12, 200–220 against 405–450 ms at 16) on about 10% less box CPU, at the same throughput (7.6 against 7.1–7.4 operations a second at 12, 8.0–8.1 against 7.9–8.0 at 16); tap-to-look p95 at 16 active is 0.7 s longer (6.1 against 5.4 s). `--cpus auto` keeps the fixed blocks. A `--cpus N` device's CPUs stay its own: a default device started beside it leaves them out, and one already running moves off them. A default device sizes its thread pools once, at `up`, for the devices live then (or `--slots`), so results depend on start order: the first devices on a box keep larger pools than later ones. A moved device keeps its pool size and its narrowed CPUs until it goes down, even after the `--cpus N` device has gone (a `relaunch` more than 10 minutes after the move starts on the launch-time CPUs, as with `--cpus auto`).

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
| give an agent the tools | [canon/docs/agent/AGENTS.md](canon/docs/agent/AGENTS.md) and [SKILL.md](canon/docs/agent/SKILL.md) |
| build an app bundle Frostline accepts | [canon/docs/INSTALL-CONTRACT.md](canon/docs/INSTALL-CONTRACT.md) |
| contribute | [CONTRIBUTING.md](CONTRIBUTING.md) and the layout map in [canon/README.md](canon/README.md) |

## Security

Read [SECURITY.md](SECURITY.md) before installing on any machine with sensitive data: the installer runs as root, installs the root namespace service (`frostline-nsd`), and runs simulator apps without iOS sandbox confinement.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local verification (`umask 002 && python3 canon/ci/pr_check.py`), Conventional Commits, pull-request expectations, and what must never be committed.

## Licensing & Notices

- Frostline's own code is licensed under the **GNU General Public License, version 3 only** (`GPL-3.0-only`); the text is in [COPYING](COPYING).
- [LICENSE](LICENSE) says what that covers and what it does not: changes to third-party code stay under that code's licence, and the Darling core is GPL-3.0 with APSL-2.0 and ISC parts.
- Third-party components and attributions are listed in [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).
