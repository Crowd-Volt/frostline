---
name: frostline-install
description: Install Frostline (iOS simulator apps on arm64 Linux) on this machine, connect it to your agent over MCP, and drive a first device. Use when someone gives you this file's link and asks you to install or try Frostline.
---

# Install Frostline

Frostline is an iOS simulator for coding agents on arm64 Linux, with no Mac: built first for React Native and Expo
apps, and for native Swift apps (SwiftUI and UIKit). It runs their arm64 simulator builds. Follow these steps in order. Each one says how to
tell that it worked. Run every command yourself, from a shell on this machine.

## 1. Check the machine

```sh
uname -m; uname -r; . /etc/os-release; echo "$ID $VERSION_ID"; nproc; free -g | awk '/Mem:/{print $2 " GiB"}'; df -h ~ | tail -1; sudo -n true && echo "sudo ok"
```

You need `aarch64`, a kernel 6.12 or newer (cloud images have one; the stock Ubuntu 24.04 kernel 6.8 is refused: install
`linux-generic-hwe-24.04` and reboot), `ubuntu 24.04`, at least 4 CPUs (8 is better), about 16 GiB of memory, 45 GB free
disk, and `sudo ok`. If any is missing, stop and tell the person what is missing. Frostline does not run on a Mac or on x86, and in a
container only in [some kinds](https://github.com/crowd-volt/frostline/blob/main/docs/install.md#one-file-system). If they have an arm64 Linux box elsewhere, it can be installed there and reached over ssh (step 6).

**Then look for the app, before you install anything.** If the person wants to run an app of their own, Frostline needs its
arm64 iOS **simulator** build, a `.app` folder. Xcode makes one, on a Mac or a macOS CI runner. On this machine only `flb` can,
for Xcode projects, also those of React Native, Expo, Flutter and CocoaPods: a separate install that
needs the person's own copy of Apple's SDK
(https://github.com/crowd-volt/frostline/blob/main/buildkit/README.md).

```sh
find ~ -name '*.app' -type d -not -path '*/node_modules/*' -prune 2>/dev/null | head
```

No build? Say so now: the install downloads 9 GB and does not help with that. Tell the person how to make one (React Native and
Expo: https://github.com/crowd-volt/frostline/blob/main/docs/react-native.md#before-the-first-run, a Swift app: step 6), and ask
whether to install meanwhile and try the sample app.

If `sudo` asks for a password, ask the person to run the install line in step 2 in their own terminal, then go on at step 3.

## 2. Install

```sh
curl -fsSL https://raw.githubusercontent.com/crowd-volt/frostline/main/get.sh -o get.sh
cat get.sh                                     # optional: read it before running it
FROSTLINE_VERSION=v0.6.1 bash get.sh
```

`get.sh` downloads that release from this repository's GitHub releases and refuses it unless its `SHA256SUMS` carries a
valid signature from the release key pinned inside `get.sh`; every file is then checked against those sums.

It takes about 6 to 12 minutes: most of it is Apple's iOS 26.5 simulator runtime (8.5 GB), downloaded from Apple anonymously.
Give the command a long timeout (20 minutes) or run it in the background and wait for it to exit. It worked when the last
lines say `Frostline is installed` and `frostline --version` prints a version. If it fails, its last line says what to do;
`frostline doctor` checks the machine and prints a fix for each problem.

## 3. Connect your agent

```sh
frostline mcp install
```

This adds the `frostline` MCP server to Claude Code, Codex and Cursor (whichever are installed) and installs the full
agent skill. An MCP server added now is usually loaded by the next session, not this one. Until then, call its tools from
the shell with `frostline mcp call TOOL JSON` (step 5): it is the same server.

## 4. Start the sample app and look at it

The install unpacked a sample app, ParityLab. Install it on a device and read its screen:

```sh
cd ~/frostline/frostline-sample-paritylab
frostline up ./ParityLab.app      # about 10 to 20 s the first time
frostline look                    # the labels on screen, with their positions
```

It worked when `look` lists buttons such as `Stack Wrap`, `Tabs` and `Alert Hit`.

## 5. Tap a button, and check that it worked

From the shell, then stop that device:

```sh
frostline tap "Tabs" --expect-visible "Feed Pane"
frostline down
```

The same through the MCP server, as an agent script. `execute` gets a device of its own, so the script starts the app.
Stop the shell's device first: a device started from the shell without `--device NAME` has the whole machine to
itself while it runs, and the script's `up` then fails with `full`.

```sh
frostline mcp call execute '{"script": "d.up({app: \"ParityLab\"}); d.tap(\"Tabs\", {expect: {visible: \"Feed Pane\"}}); console.log(d.look().labels.map(l => l.label).join(\", \")); d.down()"}'
```

Each prints `ok` (or `"ok": true`) when the tap opened the Feed pane.

Tell the person what you ran, how long the install took, and what `look` showed. To give this agent the MCP tools
directly (`execute`, `search`), restart it: a new session loads the server that step 3 added.

## 6. Next

- Their own app: build it for the arm64 simulator on a Mac
  (`xcodebuild ... -destination 'generic/platform=iOS Simulator' ARCHS=arm64`), copy the `.app` here, then
  `frostline up ./MyApp.app`.
- A React Native or Expo app: register one simulator development build with `frostline app add`, start Metro as usual,
  then `frostline rn up MyApp --wait-for "Home"` (it carries Metro to the device) and, after a JavaScript edit,
  `frostline rn reload --expect Home`. `frostline rn tree "Sign in"` names the component and the line that draw it. Guide: https://github.com/crowd-volt/frostline/blob/main/docs/react-native.md
- The full guide for agents: `frostline mcp skill --print` (step 3 installed it for Claude Code and Codex).
- An agent on another machine: `claude mcp add frostline -- ssh USER@BOX frostline mcp`.
- Help for people: `frostline help`. Docs: https://github.com/crowd-volt/frostline/tree/main/docs
