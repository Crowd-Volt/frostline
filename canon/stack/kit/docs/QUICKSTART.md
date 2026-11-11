# Frostline quick start

Frostline runs iOS simulator apps (arm64 builds from Xcode) on an arm64 Linux machine, so you, a test runner or an AI
agent can launch them, look at them, tap and type. Private alpha (legal review pending).

## What you need

- An arm64 Linux machine: Ubuntu 24.04, kernel 6.8 or newer, 4 KiB pages (for example Azure D4ps_v6 or AWS Graviton).
- 4 or more CPUs, 15 GiB of memory, 80 GB of free disk.
- Outbound HTTPS. Setup downloads Apple's iOS 26.5 simulator runtime (8.5 GB) straight from Apple. No Apple ID is needed.
- The kit (`frostline-kit-*.tar`) and `install.sh`, in one folder.

## 1. Install (about 10 minutes)

```sh
sudo ./install.sh
```

It checks the machine, tells you what it will do and asks once. Then it installs, downloads iOS 26.5 from Apple,
checks every file against a pinned manifest and opens iOS Settings once. One line per step; the full log is in
`/var/log/frostline-install.log`. On a 4-CPU machine with a standard SSD it took 9.5 to 10.5 minutes; most of that is
the download and unpacking 8.5 GB.

When it returns you can start right away. A shared library cache is then built from your runtime in the background
(4 to 6 minutes of work). It pauses while an app starts, and during its heavy part also for up to 5 minutes after
your last `up` or `down` (7 minutes in all), so your first apps start at full speed. Launches get faster once it is
done (`frostline devices` lists it as `bgcache` until then). Afterwards it records, once for each app you added,
which files that app reads while it starts (about half a minute per app, only while nothing else runs), so a cold start
reads just those.

For scripts and CI: `sudo ./install.sh --yes`. To only see what it would do: `./install.sh --check`.

**Upgrading.** Unpack the new kit's `install.sh` and `frostline-kit-*.tar` into a folder and run `sudo ./install.sh` there,
the same way. It sees the older Frostline in `/opt/frostline`, stops its running apps and background work, swaps the
kit and keeps the iOS runtime, your apps and their data. It then rebuilds only what the new kit changed, which usually
means opening iOS Settings once more. Upgrading the lab machine from canon4.22.2 took 3 min 13 s. Nothing is
downloaded again.

## 2. Add your app

```sh
frostline add MyApp.app
```

A `.zip` or `.tar.gz` straight from your Mac works too. `add` checks the build and launches it once (about half a
minute), so the next launch is a normal cold start. A React Native or Expo dev-client build takes its Metro once:
`frostline add MyApp.app --metro-url 127.0.0.1:8081`; every `frostline up MyApp` then loads its JavaScript from there. Build for the simulator on a Mac:
`xcodebuild -scheme MyApp -sdk iphonesimulator -arch arm64 -derivedDataPath build`, then add
`build/Build/Products/Debug-iphonesimulator/MyApp.app`.

## 3. Run it

```sh
frostline up MyApp               # waits for the first screen, saves a screenshot next to you
frostline ui-tree                # what is on screen: labels, buttons, positions
frostline tap-label "Sign in"    # or a point: frostline tap 200 400
frostline tap --text "Continue"  # text the ui-tree has no label for (read from the screen)
frostline type "hello"           # into the focused field
frostline screenshot
frostline down
```

No app yet? `frostline up settings` opens iOS Settings.

## 4. Connect an agent

```sh
claude mcp add frostline -- ssh you@this-machine frostline mcp
```

`frostline mcp --connect` prints the exact line for this machine. The tools are `apps`, `up`, `screenshot`, `ui_tree`,
`tap`, `tap_label`, `tap_text`, `ocr`, `swipe`, `type`, `key`, `back`, `find`, `wait_stable`, `logs`, `doctor`, `test`, `flow` and `down`
(AGENT-INTERFACE.md). One app runs at a time.

## When something is off

```sh
frostline doctor
```

With nothing running it checks this machine and says what to fix; after a failed launch it explains that launch. Every
error names what went wrong and the command to run next.

## Good to know

- `frostline` with no arguments shows where you are and what to do next. `frostline help` lists every command; each
  takes `--help` with examples.
- Output is plain text on a terminal. When piped, or with `--json`, every command prints exactly one JSON object
  (agents and scripts rely on this). `-v` shows detail, `-q` only the result.
- Code lives in `/opt/frostline` and state in `/var/lib/frostline`, owned by the `frostline` service user.
  The `frostline` command runs as that user for you; the installing admin needs no password for it.
- `tap --text` and `frostline ocr` read the screen with Tesseract. The first call fetches it into
  `/var/lib/frostline/ocr` (about 22 MB of Ubuntu packages, unpacked, nothing installed system-wide). To use your own,
  set `FROSTLINE_OCR_HOME` to an unpacked package root or put `tesseract` on PATH; `FROSTLINE_OCR_FETCH=0` turns the
  fetch off. Without it, label taps still work and OCR answers `unsupported`.
- Apps must be iOS simulator builds for arm64. macOS `tar` adds `._*` files; Frostline ignores them.
- Your app talks to a local HTTPS server with its own certificate authority? `frostline trust add-root ca.pem` adds it
  to the device's trust store for every later launch (`frostline trust list`, `frostline trust remove-root SHA256`).
  Only add roots you made for testing.
- System services (LaunchServices, pasteboard, location, notifications) are off by default: they add seconds to a
  launch and most apps don't need them. An app that ships a File Provider extension gets them automatically, because
  it cannot start without them. Any other app: `frostline up MyApp --variant services`. `noservices` turns them off.
  Frostline also learns: an app that quits without the services gets them on its next launch, and keeps them only if
  it then stays up. For an app that needs them, `frostline add` prepares the LaunchServices store in the background
  (a few minutes, once per machine); an `up` while that runs waits for it rather than doing the work twice.
- Metal (on by default for apps that use it): an app that embeds `Flutter.framework`, or whose own code or frameworks call
  `MTLCreateSystemDefaultDevice` (React Native Skia, MapLibre, games, camera apps), gets a software Metal device (lab 3's
  Indium layer over Mesa lavapipe) automatically; the device is created only when the app first asks for it. It needs the
  host's Vulkan driver libraries, which `install.sh` installs in the background (`mesa-vulkan-drivers libllvm19`;
  `FROSTLINE_NO_METAL_LIBS=1` skips them). Without them the app still launches and `frostline up` prints one
  `Metal  off: ...` line naming what is missing; `frostline selftest` checks `indium_metal`. `--variant noindiummetal`
  turns it off for an app; `--variant indiummetal` turns it on for any other. Translated shaders are cached in the state,
  so only an app's first launch translates them (a CoreImage app's first launch can take ~2 min once).
  Apps that compile Metal shaders at run time also need `sudo apt install clang-19 llvm-19 llvm-19-dev`;
  `frostline selftest` reports `msl_source_compilation`.
- Permission alerts (notifications, location, camera...) appear and wait for a tap, as on a fresh Mac simulator device:
  `frostline tap-label Allow` (or `Don't Allow`) answers them. For CI, `frostline up MyApp --auto-allow-alerts` answers
  each one with its positive button at once.
- `tap-label` taps a match you can see: one the keyboard covers is skipped, or scrolled out from under it first
  (`--allow-occluded` = tap it anyway).
- More machines without the 8.5 GB download: `ssh first-box 'frostline setup --export -' | frostline setup --import -`
  (on a box installed with `sudo ./install.sh --yes --no-setup`). Every file is checked against the pinned manifest
  again, so a damaged or altered copy is refused. This box's own state is made fresh.
- Headless tools (`frostline exec TOOL ARGS`) and logic-test bundles (`frostline test --headless`): see EXEC.md.
- `frostline up` returns when the app reports its first screen settled. An app that draws but never reports it counts as
  ready once its screen has been still for 2 s, from 10 s after its first frame (25 s at most); React Native apps get
  longer, because their JavaScript draws later. `up --json` says how it was decided (`ready_by`: `ui-ready`,
  `settled`, `settle-cap`).
- XCTest: copy Xcode 26.6 from your Mac (`Xcode.app` itself, or just its `iPhoneSimulator.platform`), run
  `frostline setup --derive --xctest-platform DIR`, then `frostline test path/to/test-products --junit out.xml`.
  Both run as the `frostline` user, so put DIR and the test products where it can read them, for example `/var/tmp`
  (your home folder is private to you).
- Legal-review items in the kit: `capabilities.plist` (iPhone 17 device-type data) and the prebuilt binaries (our
  code, linked against the iOS SDK's stub libraries). The kit holds no Apple file; everything Apple comes from
  `frostline setup` on your machine.
