# Getting started

From a bare arm64 Linux machine to your app on a device and an agent driving it. About 6 to 12 minutes, most of it the
install.

**For your own app you also need its arm64 iOS simulator build.** Xcode makes one, on a Mac or a macOS CI runner. Our [build tools](../buildkit/README.md)
(alpha) make it on Linux, for Xcode projects and for React Native, Expo, Flutter and Kotlin Multiplatform; they are a separate setup. If you have no
build yet, start with [step 4](#4-your-app): the install downloads 9 GB and cannot make one for you. Without a build, the
Settings app and our sample app still run. An Expo project without native code of its own needs no build
([Expo Go](react-native.md#expo-go-no-build)).

- [1. Get a machine](#1-get-a-machine)
- [2. Install](#2-install)
- [3. Your first device](#3-your-first-device)
- [4. Your app](#4-your-app)
- [5. Try the sample app](#5-try-the-sample-app)
- [6. Give it to your agent](#6-give-it-to-your-agent)
- [7. When something goes wrong](#7-when-something-goes-wrong)
- [Next](#next)

## 1. Get a machine

An arm64 machine with Ubuntu 24.04, 8 vCPUs and 16 GiB of memory (4 vCPUs work), 45 GB of free disk and outbound HTTPS. No GPU.
The kernel must be 6.12 or newer (`uname -r`): the cloud images below have one; on a stock Ubuntu 24.04 kernel (6.8) run
`sudo apt-get install -y linux-generic-hwe-24.04 && sudo reboot` first ([requirements](install.md#1-machine-requirements)).
For example:

| Where | Machine |
|---|---|
| Azure | `Standard_D8ps_v6` (Cobalt 100), Ubuntu 24.04 arm64 image |
| AWS | `c8g.2xlarge` or `m8g.2xlarge` (Graviton4), Ubuntu 24.04 arm64 |
| Google Cloud | `c4a-standard-8` (Axion), Ubuntu 24.04 arm64 (untested) |
| GitHub Actions | `ubuntu-24.04-arm`: see [ci.md](ci.md) |

The CPU must be Armv8.4 or newer: Graviton2, Ampere Altra, Oracle A1, Hetzner CAX and Raspberry Pi are too old, and
the installer refuses them. A faster disk makes the install faster (Premium SSD on Azure, gp3 on AWS). All the
requirements: [install.md](install.md#1-machine-requirements).

## 2. Install

As the account that will use Frostline (the install asks for sudo itself):

```sh
curl -fsSL https://frostline.sh | bash
```

It downloads the release (about 290 MB), then Apple's iOS 26.5 simulator runtime (8.5 GB) from Apple, with a progress
line for each, and checks every file. Then it launches Settings once and installs a few Ubuntu packages (Mesa, LLVM 19,
ffmpeg, build-essential). On Azure VMs with a Premium SSD this took 6 to 8½ minutes with 2 to 8 vCPUs
([numbers](numbers.md#install)); a Standard SSD takes up to 12 minutes. It ends with `✓ Frostline is installed` and the next steps.

Output: in a terminal, `frostline` prints for people; piped or over ssh without a terminal, each command prints one
JSON object. `FROSTLINE_OUTPUT=human` turns that off; to keep it off, add `export FROSTLINE_OUTPUT=human` to
`~/.bashrc`. `frostline --version` is one line either way: `--json` (or `FROSTLINE_OUTPUT=json`) asks for its JSON.

## 3. Your first device

```sh
frostline up settings                               # a device with the built-in Settings app: about 10 s
frostline look                                      # what is on screen: labels, roles and frames
frostline tap "General" --expect-visible "About"    # tap, then check the next screen
frostline look --out phone.png                      # a picture of the screen
frostline down --wait                               # stop it, and check that nothing is left
```

To see the picture on your own computer, copy it there: `scp you@BOX:phone.png .` To watch the phone live in a browser instead,
use [`frostline view`](view.md).

A device ends by itself after 23 minutes unless you pass `--minutes N`. After an install, Frostline builds a shared
cache in the background (85 s to about 7 minutes measured, [numbers](numbers.md#install)); launches work meanwhile, and get faster once it is done.
`frostline wait --for cache-ready` waits for it. After you stop a device, Frostline may run a phone of its own for a
few minutes to make your app's next start faster. It ends by itself, or as soon as you start a device.

## 4. Your app

An Expo project may need no build: [Expo Go](react-native.md#expo-go-no-build). If yours needs one and you have no Mac,
[GitHub's runners make it](ci.md#no-build-yet-and-no-mac), or the [build tools](../buildkit/README.md) on Linux. On a Mac, build your app for the arm64 iOS simulator and copy the
`.app` (or a `.zip` or `.tar.gz` of it) to the box:

```sh
xcodebuild build -scheme MyApp -destination 'generic/platform=iOS Simulator' ARCHS=arm64 CODE_SIGNING_ALLOWED=NO -derivedDataPath dd
scp -r dd/Build/Products/Debug-iphonesimulator/MyApp.app you@box:
```

An Expo project has no Xcode project until `npx expo prebuild --platform ios` writes one. Its commands, for editing JavaScript
live or for a build with the JavaScript inside: [React Native and Expo](react-native.md#before-the-first-run).

On the box:

```sh
frostline down                     # end the one from before: a device without a name (--device NAME) runs alone
frostline up ./MyApp.app           # install the build, launch it, wait for its first screen
frostline up MyApp                 # later launches, by name
```

A link works too, such as that of an EAS build or of a file from your CI: `frostline app add https://…/MyApp.tar.gz`.

An `.ipa` or `.xcarchive` (development, ad hoc or enterprise) also works: `app add` converts it. App Store downloads
are encrypted and refused. What an app bundle needs: [INSTALL-CONTRACT.md](../canon/docs/INSTALL-CONTRACT.md).

## 5. Try the sample app

The install also unpacks our small sample app, ParityLab, into `~/frostline/frostline-sample-paritylab`, with its checks
as a Maestro flow and as an agent script. Nothing in it comes from Apple ([what is in it](../canon/ci/examples/sample/)).

```sh
cd ~/frostline/frostline-sample-paritylab
frostline up ./ParityLab.app                        # starts on its home screen, "Pilot v1 Probes"
frostline run check.ts                              # 4 taps, each checked: "ParityLab sample: 4 checks passed"
frostline test flow parity.yaml --app ParityLab     # the same checks as a flow: 10 steps, each passed or failed
frostline down
```

`check.ts` starts from the home screen: run it right after `up` (or after `frostline relaunch`).

## 6. Give it to your agent

```sh
frostline mcp install
```

This adds Frostline's MCP server to Claude Code, Codex and Cursor on this machine (whichever it finds), and the
Frostline skill to Claude Code and Codex. Restart the agent. It can now start its own device, drive your app and check each
step. [agents.md](agents.md) has the details, and how to reach the box from another machine.

## 7. When something goes wrong

```sh
frostline doctor     # checks the machine, the runtime and the tools; prints a fix for each problem
frostline autopsy    # why the last launch failed
frostline report     # a scrubbed .tar.gz of the logs, for an issue
```

On a fresh install `doctor` warns that `tesseract` is missing: it is only for `frostline tap --text` when no label
matches (`sudo apt-get install -y tesseract-ocr`). Every command also answers `--json`, and most failures print a
`Next:` line with what to run.
Known problems: [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## Next

- [Agents](agents.md): scripts, the skill, agents on a laptop.
- [CI](ci.md): run your flows and XCUITests on every pull request.
- [Testing](../canon/docs/TESTING.md): XCTest and XCUITest bundles, Maestro flows.
- [React Native and Expo](react-native.md): edit JavaScript and reload, with your own Metro.
- [The Frostline laptop client](laptop.md): drive the box from your laptop.
- [One person or a team](team.md): share the box.
