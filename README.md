<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Frostline" width="400">
  </picture>
</p>

<h3 align="center">Run iOS simulator apps on arm64 Linux.<br>Give your headless agent an iPhone.</h3>

<p align="center">
  <a href="https://frostline.sh">frostline.sh</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#features">Features</a> ·
  <a href="#where-it-runs">Where it runs</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#what-works-and-what-does-not-yet">What works</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-GPL--3.0-2d6bff?style=flat-square" alt="GPL-3.0">
  <img src="https://img.shields.io/badge/status-alpha-f0a050?style=flat-square" alt="Alpha">
  <img src="https://img.shields.io/badge/runs_on-arm64_Linux-5386d5?style=flat-square" alt="arm64 Linux">
</p>

<p align="center">
  <a href="docs/assets/frostline-loop.mp4"><img src="docs/assets/frostline-loop.webp" alt="An iOS app runs natively on arm64 Linux, then a grid of phones runs at once: one iPhone per agent." width="360"></a>
</p>

```sh
curl -fsSL https://frostline.sh | bash
```

Frostline takes your app's arm64 simulator build and runs it on an arm64 Linux machine, such as a cloud VM or GitHub's arm64
runners, with no GPU, against Apple's own iOS frameworks. Your agent taps, types, reads the screen and checks every step; you
can do the same from a shell, a laptop or CI. It is built first for React Native and Expo apps, and for native Swift apps.

You build the app with Xcode, on a Mac or a macOS CI runner. A plain Swift or Xcode project can also be built on Linux, with
our own [build tools](buildkit/README.md), which are new. Everything after that happens on Linux. Frostline is alpha software:
[what works and what does not yet](#what-works-and-what-does-not-yet).

## Features

### Run your app

React Native, Expo, SwiftUI and UIKit apps. The arm64 code runs directly on the CPU, with no emulation. On a warm machine a
new device shows your app in about 2 s. [Getting started](docs/getting-started.md)

```sh
frostline up ./MyApp.app
```

### Change React Native code live

One development build, then edit JavaScript and reload. `frostline rn` carries Metro and your backends from the machine they
run on to the device. [React Native](docs/react-native.md)

```sh
frostline rn up MyApp --forward 3000 --wait-for "Home"   # Metro and a backend on port 3000, carried to the device
frostline rn reload --expect "Home"                      # after an edit: reload, and prove the new bundle loaded
frostline rn down
```

### Drive it from an agent

One MCP server with two tools: `execute` runs a script of typed calls, and `search` finds the calls. A tap can check its own
result, and a failed check says what was on screen. An agent call takes 6 ms, or 8 ms
with a script the session has not seen yet; a verified tap takes 200 ms ([numbers](docs/numbers.md#agent-calls)). [Agents](docs/agents.md)

```ts
d.tap("Sign in", {expect: {visible: "Welcome"}});
```

### Test, on Linux and in CI

Maestro flows (a subset of Maestro) and your own XCTest and XCUITest bundles, with JUnit results. The GitHub Action runs them
on an arm64 runner, records a flow and comments on the pull request.
[Testing](canon/docs/TESTING.md) · [CI](docs/ci.md)

```sh
frostline test flow flows/ --app MyApp --devices 4
```

Have an Appium or WebdriverIO suite? `frostline appium` runs WebDriverAgent on a device, and the suite drives your app
through it, one app per run. You download WebDriverAgent from Appium. [Appium](canon/docs/APPIUM.md)

### See every frame

Freeze an app, step it one frame at a time, or record every frame it shows with its time. `frostline compare` runs one flow
on two builds and reports what changed. [Look at animations](docs/features.md#look-at-animations)

```sh
frostline frame step 10 --out frames/
```

### Review a run

The action can pack a flow as named states (*Empty*, *Error*, *Success*), each with its picture, its accessibility tree and a
clip of how it got there: set `review: true`. To ask what a change did to the app, give both builds to `frostline review`.
[Review](docs/review.md)

### Run many devices at once

47 busy iPhones, not one failed tap: on one 8-vCPU, 32 GiB Arm VM (Azure `Standard_D8ps_v6`, $0.281 an hour at list
price), Frostline 0.6.1, our small sample app, 20 verified taps per device on one button,
two rounds, every device at once: 0 of 1,880 verified taps
failed. The CPU is full from about 12 devices; past that, taps queue and each waits longer instead of failing. Measured
2027-01-02:

| Busy devices | Verified taps failed | Tap p50 | Host CPU |
|---|---|---|---|
| 1 | 0 of 40 | 0.59 s | 14% |
| 8 | 0 of 320 | 0.65 s | 84% |
| 12 | 0 of 480 | 0.74 s | 95% |
| 16 | 0 of 640 | 0.87 s | 98% |
| 32 | 0 of 1,280 | 1.64 s | 99% |
| 47 | 0 of 1,880 | 2.39 s | 99% |

An idle device uses about 0.01 cores. [Numbers](docs/numbers.md#density-on-frostline-061)

```sh
frostline --device two up MyApp
```

### And more

Named snapshots of an app's data (`frostline state save`), a second device from the first one's data (`frostline fork`),
light and dark mode, language, location and rotation (`frostline device`), a camera that shows a picture or a QR code, motion
sensors and Bluetooth LE peripherals ([device conditions](docs/features.md#change-device-conditions)), and `frostline autopsy`,
which explains a failed launch.

## Where it runs

Frostline is installed on one machine, **the box**: an arm64 Linux machine you control, in a cloud or on your desk
([which machines work](docs/install.md#1-machine-requirements)). Your devices and apps run there. There is no hosted service,
and no separate server to install.

**Do you need anything on your laptop? It depends on where your code and your agent are.**

| Where they are | What you install | What you get |
|---|---|---|
| **Both on the box.** You `ssh` in, or your agent runs there | Frostline on the box. Nothing else | Everything. The simplest way, and the one we recommend for agents |
| **Agent on your laptop, app on the box** | Frostline on the box. Nothing on the laptop | The agent's two tools, over `ssh`. No Metro or backend from the laptop |
| **Code, Metro or a backend on your laptop** | Frostline on the box, and [the laptop client](docs/laptop.md): one line on the laptop, `ssh you@BOX frostline connect you@BOX \| sh` | All of that, and your local builds, Metro and backends reach the device |

For the second row, give the agent this line:

```sh
claude mcp add frostline -- ssh you@BOX frostline mcp
```

**Do I still need a Mac?** The Mac builds your React Native development app once. After that you or your agent edit JavaScript
and rerun on arm64 Linux, with no Mac in that loop: a saved edit showed on screen in 0.3 s. A native change (a new native
package, a config plugin, an SDK upgrade or a new icon) needs a new build, on your own Mac or a hosted macOS runner
([React Native](docs/react-native.md)). So does a change to a Swift app. If our [build tools](buildkit/README.md) can build
your project, all of these builds run on Linux too.

**Is the box only yours?** Then you are done. To share it, each person gets their own devices, apps, data and login:
[one person or a team](docs/team.md). **In CI**, the GitHub Action makes a box for each run: [CI](docs/ci.md).

## Quickstart

On an arm64 Ubuntu 24.04 machine (8 vCPUs and 16 GiB recommended, [requirements](docs/install.md#1-machine-requirements)),
as your own account:

```sh
curl -fsSL https://frostline.sh | bash               # about 6 to 12 minutes, mostly the download from Apple; asks for sudo
frostline up settings                                # a device with the built-in Settings app
frostline tap "General" --expect-visible "About"     # tap, and check that it worked
frostline down                                       # stop it
```

Then try the sample app the installer unpacked: `cd ~/frostline/frostline-sample-paritylab && frostline up ./ParityLab.app`
([getting started](docs/getting-started.md#5-try-the-sample-app)). To run your own app, `frostline up ./MyApp.app`.

If Claude Code, Codex or Cursor is set up on this machine, `frostline mcp install` adds Frostline to it. With none of
them set up, it says so and exits with code 2; nothing is wrong with the install.

`frostline --version` prints the build, not the release name: release 0.6.1 is build 4.42.0. `frostline doctor`'s
"kit 4.12.0" is the kit's file format, not a version of Frostline.

Or let your agent do the setup. Paste this into Claude Code, or another coding agent, on the machine:

```text
Install this: https://raw.githubusercontent.com/crowd-volt/frostline/main/SKILL.md
```

In CI, on GitHub's arm64 runners ([a complete workflow](docs/ci.md)):

```yaml
      - uses: crowd-volt/frostline@v0.6.1
        with:
          app: build/MyApp.app       # an arm64 simulator build
          flows: flows/              # Maestro flows
```

## How it works

Read it top to bottom: each layer runs on the one below it.

| Layer | Whose |
|---|---|
| Your agent (over MCP), a shell, your laptop, CI | Yours |
| `frostline` and its service on the box | Ours |
| Your app | Yours, built with Xcode or with our build tools |
| iOS 26.5 simulator frameworks | Apple's, downloaded from Apple |
| Display host, touch and keys, services, Metal | Ours. Metal runs on Indium and Mesa |
| The core: macOS system calls on Linux | Darling, with our patches |
| arm64 Linux, CPU only | Your machine |

- **The core.** A simulator app is a macOS-style program, and it expects Apple's kernel.
  [Darling](https://github.com/darlinghq/darling) answers those kernel calls on Linux. We maintain a long series of patches
  that takes Darling far enough for UIKit, SwiftUI and React Native.
- **The display.** We wrote the host that stands in for the simulator's screen: it opens the app's window, delivers touches
  and keys, and shows alerts. Apple's Core Animation draws in software, and our own CPU code draws what that leaves out,
  such as Liquid Glass.
- **Metal without a GPU.** [Indium](https://github.com/darlinghq/indium) turns Metal into Vulkan, and [Mesa](https://mesa3d.org)
  runs Vulkan on the CPU. We extended Indium and wrote the part that compiles an app's Metal shaders while it runs.
- **Fast starts.** Each machine builds one shared cache of the iOS frameworks for all its devices. A one-person machine with
  room to spare keeps a started device waiting for the next app. An idle device uses almost no CPU.
- **The agent API.** A script runs on the box next to its device, so many taps and checks are one call. An action returns when
  it took effect, and the next one waits for the screen to settle.

**Built on others' work.** Darling, Indium and Mesa carry Frostline. Some of our Darling and Metal fixes come from
[x86sim](https://github.com/x86sim/x86sim) or its ideas, and each patch names its source. Everyone is credited in
[THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).

## What works, and what does not yet

| | Today |
|---|---|
| **React Native, Expo, SwiftUI, UIKit** | Work, and are the focus. Screens do not always match Apple's Simulator exactly |
| **Web and hybrid apps** (Capacitor, Ionic, Tauri) | Most work. WebGL is off until an app asks for it |
| **Flutter** | Partial |
| **Kotlin Multiplatform, .NET** | Partial |
| **3D, Metal, games, maps** | Partial: everything is drawn on the CPU, and some of these apps draw wrongly or crash |
| **Camera** | Shows a still picture, a QR code or a test pattern (`frostline device camera set`), not video or a webcam |
| **Motion sensors, Bluetooth LE** | Work, with values and peripherals you set. Bluetooth LE is the central role only: an app cannot advertise as a peripheral |
| **Appium, WebdriverIO** | Work through `frostline appium`, one app per run. Installing or removing apps, shake and permissions fail through it, and it is refused on a team box |
| **Building** | Xcode projects build on Linux with our [build tools](buildkit/README.md), also those of React Native, Expo, Flutter and CocoaPods: alpha, and you bring Apple's SDK. They also make [an `.ipa` for a real iPhone](buildkit/docs/iphone.md), which we have not yet installed on one |
| **Shipping** | Plan with Xcode: we have not yet sent an app to Apple from Linux |
| **App Store downloads** | Do not run: they are encrypted |
| **Isolation** | Frostline is not a sandbox: run apps you trust, on a machine that holds no secrets ([SECURITY.md](SECURITY.md)) |

App by app, compared with a Mac: [docs/compatibility.md](docs/compatibility.md). Known problems:
[known issues](canon/docs/ALPHA-KNOWN-ISSUES.md).

## Devices, and where iOS comes from

**Devices:** iPhone 17 (the default), 17 Pro Max, Air, 16 and 16 Plus, [one iPad](docs/compatibility.md#ipad), and the
[iPhone Duo](docs/compatibility.md#iphone-duo), which folds. **iOS version:** 26.5, and
[27.2, early](docs/compatibility.md#ios-272-early), if you ask for it.
[All device types](docs/compatibility.md#devices-and-ios-version)

**Frostline does not include iOS.** No part of iOS, the simulator runtime or Xcode is in this repository or its releases.
(Some Apple open-source components are, under their own licences: [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).) The installer
downloads Apple's iOS 26.5 simulator runtime from Apple's servers to your machine, with no Apple ID, and checks every file.
You can also bring your own copy. Apple's software comes to you under Apple's terms: read them yourself. [Where does iOS come
from?](docs/install.md#where-does-ios-come-from)

## Documentation and licence

[What you can do with Frostline](docs/features.md), by task, with an example and the limits.

[All documentation](docs/README.md) · [Build the kit yourself](BUILDING.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · Source: https://github.com/crowd-volt/frostline

Frostline is an independent project, not affiliated with, endorsed by, or sponsored by Apple Inc. Apple, iOS, iPhone, Mac
and Xcode are trademarks of Apple Inc. See [NOTICE](NOTICE). Frostline's own code is licensed under the GNU General Public
License, version 3 only (`GPL-3.0-only`, [LICENSE](LICENSE)). Which licence covers which part: [LICENSES.md](LICENSES.md).
