# Frostline

**The iOS simulator built for coding agents.** Built first for React Native and Expo apps, and for native Swift apps
(SwiftUI and UIKit). Frostline runs your app's arm64 simulator build on CPU-only arm64 Linux, with no Mac and no GPU.

Your agent drives the device over MCP with typed `d.*` calls in one script, and every step can check its own result.
For React Native, `frostline rn up` carries Metro and your backend to the device, so an agent edits JavaScript,
reloads, and checks the screen in one loop. Every run leaves flows and named states that a person opens in a browser.
The gaps, plainly: you still build the app with Xcode on a Mac or a macOS CI runner; there is one runtime (iOS 26.5);
Flutter is a work in progress; 3D, Metal, games and maps are partial; there is no camera feed; and screens do not
always match Apple's Simulator exactly. What works, by app kind: [docs/compatibility.md](docs/compatibility.md).

[![An agent freezes a spinning record in an iOS app on Linux, steps through the animation one frame at a time, then resumes playback.](docs/assets/frostline.webp)](docs/assets/frostline.mp4)

[Full demo with sound (MP4, 38 seconds)](docs/assets/frostline.mp4)

## What you get

- **Your real app on Linux.** Your React Native, Expo, SwiftUI or UIKit app's arm64 simulator build runs against Apple's own iOS 26.5 frameworks, natively on
  the arm64 CPU. No Mac, no GPU, no emulator.
- **An API made for agents.** One MCP server (Code Mode): the agent writes one script of typed calls such as
  `d.tap("Sign in", {expect: {visible: "Welcome"}})`. A failed check says what was on screen. An empty agent call
  takes 46 ms, and reading the screen after a tap 256 ms.
- **Many devices on a small VM.** An idle device uses 0.015 cores and about 420 MB. 16 busy devices ran on one 8-vCPU
  VM with 0 of 320 steps failed.
- **Fast devices.** A new device reaches your app's UI in 8.4 s. Maestro flows ran 1.5 to 2x faster than on the Mac
  simulator.
- **Runs a person can review.** A run's flows and named states open in a browser with no device running. Take over
  any state live in about 0.4 s; input shows up in about 90 ms ([preview](docs/review.md)).
- **CI on an arm64 runner.** A GitHub Action runs your XCUITests and Maestro flows, records the run, and comments on
  the pull request.

Every number above is measured, with its setup: [docs/numbers.md](docs/numbers.md).

## Why

- **Agents need a device they can run many of.** A Mac runs a few simulators at a time. One small arm64 VM runs 16
  busy devices, and arm64 VMs are cheap and everywhere: every cloud and GitHub's hosted runners have them.
- **Agents need to know a step worked.** Every action can check its result, and a failure says why.
- **People need to see what the agent did.** The run is kept as states you can open, compare and take over, so you
  review a change by using it.

## Quickstart

On an arm64 Ubuntu 24.04 machine (8 vCPUs and 16 GiB recommended, [requirements](docs/install.md#1-machine-requirements)),
as your own account (the install asks for sudo):

```sh
curl -fsSL https://raw.githubusercontent.com/crowd-volt/frostline/main/get.sh | bash   # install: about 6 to 7 minutes
frostline up settings                                # a device with the built-in Settings app: about 10 s
frostline tap "General" --expect-visible "About"     # tap, and check that it worked
frostline down --all                                 # stop the device
```

The install downloads about 250 MB from this repository's releases (signed; it checks them), Apple's iOS 26.5
simulator runtime (8.5 GB) straight from Apple (anonymously; every file is checked), and a few Ubuntu packages (Mesa,
LLVM 19, ffmpeg). It shows progress for each step and ends with `✓ Frostline is installed`. On an 8-vCPU VM with a fast disk that took 6 min 45 s
and 7 min 13 s, of which Apple's download about 4 minutes; a slow disk takes up to 12 minutes. [What it installs, step by step](docs/install.md#quick-install).

**Your app**, built for the arm64 simulator (`xcodebuild ... -destination 'generic/platform=iOS Simulator' ARCHS=arm64`)
and copied to the box:

```sh
frostline up ./MyApp.app                             # install it and launch it; later: frostline up MyApp
```

**No app yet?** The install also unpacks our sample app, with its checks as a flow and as a script
([what is in it](canon/ci/examples/sample/)):

```sh
cd ~/frostline/frostline-sample-paritylab
frostline up ./ParityLab.app
frostline run check.ts                               # 4 taps, each checked, as an agent's script
frostline test flow parity.yaml --app ParityLab      # the same checks as a Maestro flow
```

In a terminal, commands print for people. Piped, or over ssh without a terminal, each prints one JSON object
(`FROSTLINE_OUTPUT=human` turns that off; `frostline --version` is one line unless `--json` asks). A device ends by
itself after 23 minutes unless you pass `--minutes N`.
Something wrong? `frostline doctor` checks the box and prints the fix for each problem.

## Agents

Your agent can do the whole setup. On an arm64 Ubuntu box, paste this into Claude Code (or another coding agent): it
installs Frostline, connects it over MCP and taps a button in the sample app.

```text
Install this: https://raw.githubusercontent.com/crowd-volt/frostline/main/SKILL.md
```

Already installed? On the box, one line adds Frostline to Claude Code, Codex and Cursor (whichever are installed):

```sh
frostline mcp install
```

Or add it by hand: `claude mcp add frostline -- frostline mcp`, `codex mcp add frostline -- frostline mcp`.
An agent on another machine reaches the box over ssh: `claude mcp add frostline -- ssh you@BOX frostline mcp`.

The agent gets two tools: `execute` runs a script against its own device, and `search` finds the calls and their types.

```ts
d.up({app: "settings"});
d.tap("General", {expect: {visible: "About"}});
console.log(d.look().labels?.map((l) => l.label));
```

The same script runs from a shell: save it as `first.ts` and run `frostline run first.ts`. More: [docs/agents.md](docs/agents.md).

## CI

```yaml
jobs:
  ios:
    runs-on: ubuntu-24.04-arm
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline@alpha-4.38.46
        with:
          app: build/MyApp.app       # an arm64 simulator build
          flows: flows/              # Maestro flows
```

The job installs Frostline, runs the flows, uploads a recording and comments on the pull request. Building the app
on a macOS runner first, XCUITests, caching and timings: [docs/ci.md](docs/ci.md).

## Documentation

| Page | What is in it |
|---|---|
| [Getting started](docs/getting-started.md) | install, first device, your app, the sample app |
| [Install](docs/install.md) | requirements, what downloads, mirrors, updates, uninstall |
| [Agents](docs/agents.md) | MCP setup for Claude Code, Codex and Cursor; Code Mode scripts |
| [CI](docs/ci.md) | the GitHub Action, the Mac build job, caching, timings |
| [What works](docs/compatibility.md) | app kinds, known gaps, how close to a Mac it looks |
| [Numbers](docs/numbers.md) | speed, density and cost, each with how it was measured |
| [All documentation](docs/README.md) | the full index: testing, laptops and teams, building the kit |

## Limits

Frostline is alpha software, and it does not replace a Mac: you still need Xcode to build your app and to ship it.
It has one runtime, iOS 26.5. Everything is drawn on the CPU, so Metal, 3D and maps are partial, and there is no
camera. App Store downloads are encrypted and do not run. It is not a sandbox: run it on a box that holds no secrets
([SECURITY.md](SECURITY.md)). The full list: [known issues](canon/docs/ALPHA-KNOWN-ISSUES.md).

## Notice

Frostline is an independent project, not affiliated with, endorsed by, or sponsored by Apple Inc. No Apple software is
in this repository or its releases: the installer downloads the iOS simulator runtime from Apple on your machine, and
you build your apps with your own Xcode. Apple, iOS, iPhone, Mac and Xcode are trademarks of Apple Inc. See
[NOTICE](NOTICE).

Frostline's own code is licensed under the GNU General Public License, version 3 only (GPL-3.0-only: [COPYING](COPYING),
[LICENSE](LICENSE)). Third-party code and credits: [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · Source: https://github.com/crowd-volt/frostline
