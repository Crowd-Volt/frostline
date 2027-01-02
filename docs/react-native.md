# React Native and Expo

Edit JavaScript, save, and check the screen, with no new native build. `frostline rn` connects the device to Metro and your
backends, on the box or on your laptop. An Expo project with no native code of its own needs [no build and no
Mac](#expo-go-no-build). Any other app is built once, as a development build.

- [Expo Go: no build](#expo-go-no-build)
- [The loop](#the-loop)
- [Two ways to set it up](#two-ways-to-set-it-up)
- [Before the first run](#before-the-first-run)
- [A backend on your machine](#a-backend-on-your-machine)
- [Commands and options](#commands-and-options)
- [From an agent](#from-an-agent)
- [Expo and bare React Native](#expo-and-bare-react-native)
- [Project defaults](#project-defaults)
- [When a launch fails](#when-a-launch-fails)
- [Release builds without a Mac](#release-builds-without-a-mac)
- [Limits](#limits)

## Expo Go: no build

It needs Node (22.13 or newer for SDK 58). On the box, in your project's folder:

```sh
npx create-expo-app@latest my-app && cd my-app     # no project yet: this makes one in the folder you are in
frostline rn up                                    # the device starts, and your project is on it
# edit a file and save it: the screen changes (in a new project: src/app/index.tsx)
frostline wait "new text"                          # the edit is on screen: the whole label, or a part with --contains
frostline look --out screen.png                    # a picture, in points; --scale native: the phone's full 3x size
frostline rn down                                  # stop the device and Metro
```

`frostline look` without `--out` prints the labels on the screen. `frostline rn status` names the file with Metro's output
(`metro_log`): your `console.log` lines are there. After an app's first runs, Frostline may work on its shared cache in the
background for some minutes; it ends by itself.

For that, `rn up` without an app name does three things:

1. It fetches [Expo Go](https://expo.dev/go) for your project's SDK from Expo, once: about 160 MB. Expo Go is Expo's app, and
   Frostline does not contain it. `frostline app list` shows it as `ExpoGo-58` for SDK 58. To get a newer one, run
   `frostline app remove ExpoGo-58`, then `frostline rn up`.
2. It starts your project's Metro on port 8081 (`--port` for another) with the settings a device needs, and stops it with the
   device. A Metro of this project that you started yourself is used, and left running.
3. It opens the project.

**Two at once.** A device shows one project. For a second project, or a second copy of the same one, name another device and
another port: `frostline --device second rn up --port 8082`. To see one project on two devices, name only the device: both use
the same Metro, and it stops with the last of them.

A script opens the project too: `d.up({project: "."})` in `frostline run` or in an agent's `execute`, while a Metro of the project
runs, yours or the one that `rn up` started. It starts none of the project's programs itself.

**What it starts on the phone.** Expo Go asks the App Store and the calendar when it starts, so iOS's own services for them run on the
phone too. Such a service starts with the first question and ends about 30 seconds after the last one. On a machine that lets them out,
the App Store's connect to Apple by themselves, to its usage reporting too. `frostline rn up --up-option=--variant=noappsvc` starts none
of these services.

**Who it is not for.** Expo Go contains a fixed set of native packages: most of Expo's own, and well-known ones such as
Reanimated, Gesture Handler, Screens, SVG, Maps and Skia. A project with other native code (`react-native-mmkv`, Firebase, your own
module) needs a [development build](#before-the-first-run), which a Mac, a macOS CI runner or our
[build tools on Linux](../buildkit/docs/react-native.md) make once. You do not have to
find that out by trying: `rn up` compares your project's native packages with what Expo builds that Expo Go from. When one is
missing, it says which, downloads nothing and starts no device. Packages known to run without their native code there, such as
Sentry's, are named in the answer's `warning` and stop nothing. If your app also runs without another one, name the app, and it opens:
`frostline rn up ExpoGo-58`.

The app's name, icon and permissions are Expo Go's, not yours.

## The loop

[Add the app and start Metro](#before-the-first-run) first. Then, on the machine that runs Metro:

```sh
frostline --device my-device rn up MyApp --wait-for "Home"     # carry Metro to the device, launch the app, wait for "Home"
# edit some JavaScript and save it: Fast Refresh updates the app by itself
frostline --device my-device wait "new text"                   # the edit is on screen
frostline --device my-device look --out screen.png
frostline --device my-device rn down                           # stop the device and its forwards
```

For a full reload, for example after a change that Fast Refresh cannot apply:

```sh
frostline --device my-device rn reload --expect "new text"     # reload, and prove that the new bundle loaded
```

**How long it takes**, with Metro on the box (kit 4.38.45): `rn up` took 15 to 18 s, and a saved edit was on screen after 0.3 s,
in 10 of 10 edits. A full reload of the Expo app took 2 s. The first `app add` took up to 171 s
([numbers](numbers.md#react-native-on-the-box)).

`--wait-for` and `--expect` match a whole label, not a part of one: for "Welcome to Expo", "Welcome" does not match. Type
spaces as plain spaces: a no-break or narrow no-break space in the app's text (Expo's template writes "Welcome to Expo" with
one) matches a plain space. When a label is not found, the answer lists the near ones, spelled that way; copy yours from there.

`rn up` returns when the app is ready, and a background process keeps the forwards open until the device goes down. Between
commands, drive the app as usual: `frostline tap`, `frostline look`, or an agent's script.

When the `--wait-for` label does not come, `rn up` answers `ok: false` with `"error": "not-ready"`, `"session_kept": true` and the
labels that are there: the app, the device and the forwards stay up, as `up` leaves a device whose launch check failed. In your own
shell, in CI and in a script, `rn up` waits 60 s for the label and `rn reload --expect` up to 120 s, whatever the screen does, and
only an app that has ended ends the wait sooner. In an agent's shell, and everywhere with `rn up --timeout SECONDS`, the wait is
over once the screen without the label has stood still for 10 s, or for 2 s with a near match of the label on it. The answer then
names the command that waits on: `frostline wait --timeout 60 "Sign in"` waits until the label comes, also on a screen that stands
still (the answer of a slow server). Run `rn up` again with the same app and ports and a label that is there: it uses the running session
(`"already": true`) and only checks the label, with no relaunch. `rn up` with another app or other ports is refused until `frostline rn down`.

When the app stops with a JavaScript error, `rn up` and `rn reload` answer `"error": "js-error"` with the error's own words and
the project's file and line (`at`, `code`, `stack`). The device stays up. Mend the file, then run
`frostline rn reload --expect LABEL`: where the app shows Expo Go's error page, it taps "Try again" there and says so.

**Which component draws this?** `rn tree` says for the screen of a development build which of the project's components are on it,
where, and which line wrote each. With a text, a label, an identifier, a component's name or a point it tells of that one thing, with
the props and the state of it and of what it lies in:

```console
$ frostline --device my-device rn tree
App  src/App.jsx  [0, 0, 402, 874]
  Home  src/Home.jsx  [0, 116, 402, 758]
    Counter "Count 3"  src/Home.jsx:22  [0, 116, 402, 17]
    Button "Open"  src/Home.jsx:23, made in src/Button.jsx  [0, 133, 402, 45]
    Row "Person 0"  src/Home.jsx:24  [0, 178, 402, 49]
    Row "Person 1"  src/Home.jsx:24  [0, 227, 402, 49]
    Row "Person 2"  src/Home.jsx:24  [0, 276, 402, 49]  and 12 more
$ frostline --device my-device rn tree "Count 3"
Text "Count 3"  src/Home.jsx:8  [0, 116, 402, 17]
in Counter  src/Home.jsx:22  [0, 116, 402, 17]
       state {count: 3}
```

It needs the new architecture and an app that takes more than one debugger, and it reads: nothing in the app changes, and a debugger
that somebody has open stays open. A screen that another one covers is left out. What a field with `secureTextEntry` holds, and whatever has
a name like password or token, is told as `<secret>`.

**Why does it render again?** Begin to count, do what is slow, and stop:

```console
$ frostline --device my-device rn renders start
$ frostline --device my-device tap "Open"        # and so on
$ frostline --device my-device rn renders stop
React drew 12 times
Row  src/Home.jsx:24  rendered again 942 times, 942 in vain, 38.9 ms
    nothing of its own changed: what it lies in rendered, 942 times
Home  src/Home.jsx  rendered again 6 times, 1.2 ms
    its useState 1 changed (last from true to false), 6 times
    5736 renders of others came with its changes
Button  src/Home.jsx:23, made in src/Button.jsx  rendered again 6 times, 0.3 ms
    prop title changed, 6 times
    prop onPress is a function that was made anew, 6 times
components of libraries rendered 4782 times (--all tells of them)
Row rendered 942 times without a change that shows: React.memo around it would spare that
```

"In vain" is a render with the same state, the same context and props that hold the same; a function that was made anew counts as the
same, because nothing can tell what it does. `useState 1` is the first `useState` of the component. The times are those of a
development build. Without `start` or `stop` it says what was counted so far. A reload ends the counting. It counts what React
showed: the second call of a component under `StrictMode`, and a render that React threw away, are not in it. While a field
with `secureTextEntry` is in the app, no text of a state is told.

When another phone has the whole machine, `rn up` is refused at once and says whose it is and until when. `--queue 600` waits in
line for up to that many seconds instead, and starts by itself.

## Two ways to set it up

The box is the arm64 Linux machine that Frostline is installed on. The rule for both ways: run `frostline rn` where Metro runs.

| | Everything on the box | Metro on your laptop |
|---|---|---|
| **On the box** | your project, Metro, your backends, the agent and the device | the device |
| **On the laptop** | nothing: no laptop client needed | your project, Metro, your backends and the agent |
| **Good for** | an agent that works on the Linux machine, over `ssh` or in the cloud | a project you already have open on your laptop |
| **Set it up** | install Node and your project on the box | install the [Frostline laptop client](laptop.md) |

For the second way, on the Mac or Linux machine that runs Metro, run once `ssh you@BOX frostline connect you@BOX | sh` (your own
box) or the install line your admin gave you (a team box).

The commands on this page are the same for both.

## Before the first run

**1. Register one development build.** That is a Debug build for the arm64 iOS simulator. Xcode makes it, on a Mac or a macOS CI
runner. `prebuild` asks for a bundle identifier; a run with nobody to ask needs it in `app.json` first:
`"ios": {"bundleIdentifier": "com.example.myapp"}`, inside `"expo"`. In your Expo project there:

```sh
npx expo install expo-dev-client                   # once: the development client
npx expo prebuild --platform ios                   # bare React Native: (cd ios && pod install), and no expo-dev-client
xcodebuild build -workspace ios/MyApp.xcworkspace -scheme MyApp -configuration Debug \
  -destination 'generic/platform=iOS Simulator' ARCHS=arm64 CODE_SIGNING_ALLOWED=NO -derivedDataPath build
scp -r build/Build/Products/Debug-iphonesimulator/MyApp.app you@BOX:
```

`MyApp` is your app's name as `prebuild` writes it under `ios/`. MEASURED 2026-12-22: a new Expo SDK 55 project, built this
way with Xcode 27.3, runs on the iOS 26.5 device. Then, on the box:

```sh
frostline app add MyApp.app --name MyApp
```

A Release build does not work here: it shows the JavaScript inside it and never asks Metro. `rn up` says so. To change the
JavaScript of a Release build, use [`rn push`](#release-builds-without-a-mac).

Expo's Metro (SDK 55 and later) advertises itself over Bonjour on UDP 5353 unless you start it with `EXPO_UNSTABLE_BONJOUR=0`, as
below. Where devices run as your own user, a device without a name cannot start beside it: `up` and `rn up` fail with "UDP/5353
still held by this user" and say how to fix it, and the last step of `app add` fails (the app is still added). MEASURED 2026-12-18,
kit 4.38.47, a lab VM, Expo SDK 58. A device with a name (`--device NAME`) starts beside it.

You need a new build only when native code changes: a new native package or config plugin, an SDK upgrade, or a new icon.

**2. Start Metro on `127.0.0.1`.** Frostline starts neither Metro nor a backend for an app of your own. For an Expo
development client:

```sh
EXPO_UNSTABLE_BONJOUR=0 NODE_OPTIONS=--dns-result-order=ipv4first npx expo start --dev-client --host localhost --port 8081
npx react-native start --host 127.0.0.1 --port 8081            # or this one, for a bare React Native app
```

Start Metro with `CI` unset. CI runners set `CI=true`, and Metro then runs in CI mode: it does not watch your files, so a saved
edit never reaches the app ("Metro is running in CI mode, reloads are disabled" in its output).

Metro's `--host localhost` can listen on `[::1]` (IPv6) only. `rn up` says so when it finds that. For Expo the fix is
`NODE_OPTIONS=--dns-result-order=ipv4first`: `expo start` takes only `localhost`, `lan` or `tunnel` for `--host`. A bare React
Native Metro takes `--host 127.0.0.1`.

## A backend on your machine

Add `--forward PORT` for each server the app talks to, up to seven:

```sh
frostline rn up MyApp --forward 3000 --forward 4000 --wait-for "Home"
```

The app's `localhost` is the box, as Apple's Simulator has it be the Mac. When the backend runs on the box itself, the app finds
it at `localhost:3000` without `--forward`. When the backend runs on another machine, `--forward 3000` brings it to the device
address that `rn up` prints, such as `127.150.2.3:3000`, and the app must use that address.

An app can have a `localhost` of its own instead: with `--up-option=--own-localhost` it reaches only the
ports you forward, each at `localhost:PORT` too. When it asks for another one, `frostline logs` says so once, with the command
that opens it.

The device address stays the same for a device name, so you can read it first and give it to the app's configuration:

```sh
ADDR=$(frostline --device my-device net status --json | sed -n 's/.*"address": *"\([^"]*\)".*/\1/p')
EXPO_PUBLIC_BASE_URL=http://$ADDR:3000 EXPO_UNSTABLE_BONJOUR=0 NODE_OPTIONS=--dns-result-order=ipv4first \
  npx expo start --dev-client --host localhost --port 8081
# in another terminal:
frostline --device my-device rn up MyApp --forward 3000 --wait-for "Home"
```

`EXPO_PUBLIC_BASE_URL` is an example: use the variable your app reads. A device name you have not used before works: `rn up`
creates the device. A backend that is already on your private network or the internet needs no `--forward`; the device
reaches those hosts itself.

An app that must ask for `localhost:3000` itself, because its address is built in, gets the machine's port there too:

```sh
frostline --device my-device net forward 3000 --localhost      # where the backend runs: on your laptop, or on the box for an app with a localhost of its own
frostline --device my-device net forward 3000 --end            # end it
```

Start it when the device is up, or at most two minutes before. Leave out `--forward 3000` then: a device takes each port once.

Before it touches the device, `rn up` checks that Metro and every `--forward` port answer on `127.0.0.1`. If one does not, it
stops and names the port. It carries only your own servers: the listener must belong to your account, or be a port that
Docker publishes. On a shared machine, a published port can belong to another account's container.

## Commands and options

| Command | What it does |
|---|---|
| `frostline rn up [APP]` | launch the app against Metro and leave it running. The device must be down first |
| `frostline rn reload` | reload the JavaScript |
| `frostline rn devmenu` | open the app's dev menu |
| `frostline rn tree [TEXT \| X Y]` | which component draws what the screen shows, and the line that wrote it. `--all`: every component of the project |
| `frostline rn renders [start \| stop]` | which components render again, how often in vain, and why. `--all`: those of libraries too |
| `frostline rn status` | the running session, or the last launch's run folder |
| `frostline rn down` | stop the device and wait for its forwards to close |
| `frostline rn push [APP]` | put the project's JavaScript into a release build and add it, or write it to `--out` |
| `frostline rn stamp APP.app` | record the project's native inputs in a build made from it |

| Option | What it does |
|---|---|
| `--port PORT` | `up`: Metro's port (default 8081) |
| `--forward PORT` | `up`: a backend port; repeat it, or write `--forward 3000,4000` |
| `--wait-for LABEL` | `up`: return once LABEL is on screen: it waits 60 s for it, in an agent's shell only until the screen without it stands still |
| `--timeout SECONDS` | `up`: at most this long for that LABEL; over sooner when the screen without it stands still for 10 s, or for 2 s with a label like it |
| `--queue SECONDS` | `up`: another phone has the machine: wait in line until it ends, and start then |
| `--minutes N` | `up`: how long the device runs (default 60, at most 1440) |
| `--app-arg=VALUE` | `up`: one more launch argument for the app |
| `--attach` | `up`: stay in the foreground until the device goes down; Ctrl-C closes the forwards |
| `--expect LABEL` | `reload`: wait for a new bundle request, its answer, then LABEL on screen. If LABEL is already on screen before the reload (Fast Refresh may have applied the edit), it waits 15 s for a new bundle request, and for one that began, until it ends (120 s at most). When none came it fails with `error: not-reloaded` and exit code 3: the edit is in only if LABEL is text the edit added |
| `--settle S` | `reload`: keep at least S seconds between two proven reloads (default 20; `0` does not wait) |

Use `--attach` when your script supervises the process, or when your runner kills background processes after each command.
Put `--device NAME` before `rn` to choose a device: `frostline --device my-device rn up MyApp`. `rn up` prints one JSON object,
with the `session` and a `forwards` list, and a short summary for people.

## From an agent

**On the box**, the agent runs the same commands in its shell, and drives the app with the `execute` tool
([set it up](agents.md)). With Metro running:

```sh
frostline --device dev rn up MyApp --wait-for "Home"
# the agent edits App.tsx and saves it
frostline --device dev wait "Welcome back"
```

On the box, `rn up` is a shell command: the MCP server there has no `rn` tool. `--device` must name the device that the agent's
MCP session uses.

```js
execute({device: "dev", script: `d.tap("Sign in", {expect: {visible: "Welcome"}}); return d.look().labels`})
```

**On a laptop**, the same loop is also an MCP tool, `rn` ([set it up](laptop.md#give-your-agents-the-tools)):

```js
rn({action: "up", app: "MyApp", port: 8081, forward: [3000], waitFor: "Home"})
```

This tool starts none of your project's programs, so that an agent with no shell does not get one through it. Start Metro
first. In an [Expo project with no build](#expo-go-no-build), run `frostline rn up` in a shell.

## Expo and bare React Native

**Expo development builds** are the main path. `rn up` fetches the first bundle from Metro before it launches the app, then
starts the app with Metro's address. The dev client opens your project with no deep link and no launcher screen, and the dev
menu's first-run screens are off. If your client still wants its launcher link, `rn up` answers with `metro_url`. Build the link
from it and open it from a script with `d.device.openUrl({url})`.

**Bare React Native debug builds** take the same commands: Metro's address goes in as `RCT_jsLocation`. The first bundle is not
fetched ahead, because bare Metro has no Expo manifest, so the app waits for it on its first launch.

**Expo Go** opens an Expo project with no build: [Expo Go: no build](#expo-go-no-build).

## Project defaults

To type less, add `.frostline.yaml` to the project root (the nearest folder with a `package.json` or `.git`). Then
`frostline rn up` is enough.

```yaml
app: MyApp
metro: 8081
forward: [3000, 4000]
ready_label: Home
```

All four keys are optional, and command-line options override them. `--forward` replaces the whole list. Ports must be from 1024
to 65535. The file holds no URLs or commands, and an unknown key stops the command with its line number. It must be a plain file
of yours that other accounts cannot write. Frostline never changes it.

## When a launch fails

Each launch keeps a run folder under `~/.local/state/frostline/rn/`; the ten newest stay. A failed `rn up` names it in `run`,
and so does `frostline rn status` when nothing is running. `result.json` has the last answer, `front.log` what the app asked
Metro for, and `forward.log` what the box said. The output of a Metro that `rn up` started is in `metro-PORT/metro.log` there.

| What you see | What to do |
|---|---|
| `preflight`, naming a port | start that server on `127.0.0.1`, or drop the port. The device was not touched |
| `busy`, naming another project | the device or the port serves that project: `next` shows that session, and `hint` and `or` have the ways out |
| `no-metro` | the app is up, but its Metro has ended, or another server has its port: `next` is the command, and `hint` says what to do after it and where Metro's last words are |
| `not-ready`, "has not asked Metro" | Expo Go is up and shows nothing of your project after a minute: `frostline look` says what it shows instead |
| "is a release build" | add a development build, or use [`rn push`](#release-builds-without-a-mac) |
| `cold-bundle` | Metro could not build the bundle: read Metro's own output, then `frostline rn up` |
| a red error screen after an edit | `frostline look` prints its text, with the file, the line and the code. Fix it and save; if the red screen stays, run `rn reload` |
| the device is already up | `frostline down`, then `frostline rn up` |
| the device forward closed before startup | read the reason after it, and the `next` and `hint` lines |

If the answer says `"device_started": true`, run `frostline down` before you try again.

## Release builds without a Mac

A development build needs Metro. A release build carries its JavaScript inside it. `rn push` replaces that
JavaScript on Linux: a Mac builds the app once, and every JavaScript change after that runs with no Mac. A CI job can do the
same with the action's `rn-shell` input ([CI](ci.md#react-native-the-mac-builds-once)).

1. On a Mac, build the Release configuration for the arm64 simulator once, and copy the `.app` to the Linux machine:

   ```sh
   npx expo prebuild --platform ios                   # Expo; bare React Native: (cd ios && pod install)
   xcodebuild build -workspace ios/MyApp.xcworkspace -scheme MyApp -configuration Release \
     -destination 'generic/platform=iOS Simulator' ARCHS=arm64 -derivedDataPath build
   # the build is build/Build/Products/Release-iphonesimulator/MyApp.app
   ```

2. On Linux, in the project with its dependencies installed (`npm ci`), push and run:

   ```sh
   frostline rn push MyRelease --shell MyApp.app      # export, compile, add the app as MyRelease
   frostline up --app MyRelease
   # edit JavaScript, then
   frostline rn push MyRelease                        # reuses the build the last push used
   ```

   `rn push --shell MyApp.app --out dist/MyApp.app` writes the finished app and adds nothing; it needs no device, so a
   CI job can run it and hand the app on.

`rn push` runs the same exporter Xcode's build phase runs (`expo export:embed` when the project has Expo, else
`react-native bundle`; `--exporter` picks one, `--entry-file` names the entry). It compiles Hermes bytecode with the
project's own compiler and refuses bytecode the build's engine would not run. It refreshes Expo's app config in
`EXConstants.bundle`. With React Native 0.89 or later the images go into `RNAssets.bundle` by name, beside the
compiled catalog, which only Apple's tools write.

**The Hermes compiler on arm64 Linux.** npm's React Native ships `hermesc` for x86-64 Linux only. On arm64 Linux
`rn push` runs it under qemu-user; install it once with `sudo apt-get install -y qemu-user-static`. A 2.5 MB bundle
compiles in about 26 s under qemu. To compile natively (about 9 s), build `hermesc` from the Hermes source at the tag
your React Native uses and pass it with `--hermesc PATH`.

**Native changes need a new Mac build.** A new native package, a package version with native code, a config plugin,
`app.json` fields a native build reads, files under `ios/` and native patches all change what the Mac must build. The
first push of a build records the project's native inputs in it (`frostline-native.json`); a later push whose inputs
differ stops with `native-changed`, names what changed, and adds nothing:

```json
{"ok":false,"error":"native-changed","changes":["expo-image 58.0.19 → 58.1.0"],"message":"the project's native code changed since this shell was built (...): build a new shell on a Mac (Release, arm64 simulator) and pass it with --shell"}
```

`frostline rn stamp MyApp.app` records the project's inputs in a build you know was made from it; run it on the build
right after the Mac makes it (any machine with the project works). `--native-input FILE` adds a file a native build reads
that `rn push` cannot know about, such as local native code outside `ios/`; the build keeps the list.

## Limits

- Only JavaScript reloads. A change to native code, a config plugin or a native package needs a new build, from Xcode or from our
  [build tools](../buildkit/docs/react-native.md).
- `rn up` needs a simulator development build. A release build has its JavaScript baked in and does not ask Metro: use
  [`rn push`](#release-builds-without-a-mac) for it.
- One `rn up` session runs per device. An account can hold eight forwards at once, and Metro takes one of them.
- From a laptop, the login needs the `forward` permission. `connect` and the install line give it; a token made for one device may not
  have it. Without it, `rn up` stops before it starts anything.
- Keep user names, passwords, queries and fragments out of URLs in `--app-arg`: `rn up` refuses them.
- Maps in a React Native app are untested. App kinds and known gaps: [what works](compatibility.md).

To test a release build in CI, see [CI](ci.md#react-native-the-mac-builds-once).
