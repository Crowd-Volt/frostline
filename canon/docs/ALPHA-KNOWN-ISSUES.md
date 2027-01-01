# Frostline 0.6.1: known issues and limits

Release 0.6.1 is build 4.42.0: `frostline --version` prints the build. What does not work, and what behaves differently from what you may expect. The quickstart is
[ALPHA-QUICKSTART.md](ALPHA-QUICKSTART.md). A command that was removed answers `removed` with the command to use now:
`up --doctor` and the report it wrote at `down` are gone; `frostline autopsy --run RUN` diagnoses a run.

## Compatibility, speed and density

Frostline is measured against Apple's iOS 26.5 Simulator on a Mac: the same apps and the same scripted taps, compared by screenshot and accessibility tree. Only what Apple's Simulator itself runs is counted: an app that crashes on Apple's Simulator too is left out and listed, and a result counts only when it held in every run. On alpha-4.38.45 (2026-12-17), of 76 open-source apps with a Mac capture, 75 open, 75 reach every scripted step and 48 match the Mac on every step (1 more in some runs only; the 42 apps that matched on alpha-4.38.44 were not run again); React Native: 6 open, 6 reach, 5 match of 6. On the release board, 26 of 26 core flows pass on the first try. Every gap is listed with its reason (the record: `numbers/PARITY-4.38.45.md` beside this file in the source repository). The biggest sources of difference are screens captured before an app finishes drawing, maps, pictures and accessibility trees that differ in ways not yet classified, text metrics, and some graphics engines.

Density on 0.1.0 (build 4.38.47, 2026-12-18), one 8-vCPU, 32 GiB arm64 VM, a small sample app, every device tapping and checking the screen nonstop: no tap failed up to 32 busy devices, the most tried, and the CPU is full from about 12 devices; past that, each tap waits longer instead of failing (the table: `docs/numbers.md` in the source repository). A box admits devices by their CPU and memory, not a fixed count ([Devices and sessions](#devices-and-sessions)). Earlier, on alpha-4.38.35 (2026-12-12), which admitted one device per vCPU, with two runs of the bench script from the source repository's CI examples: 8 devices ran at once, each repeating a short UI flow, and every flow run passed. A device took about 550-575 MiB of the box's memory idle and 685-705 MiB running the flow, and 0.74 cores running it; a warm launch took about 6.2 s to its first frame, and about 14 s with 8 started at once (the record: `numbers/DENSITY-4.38.35.md` beside this file in the source repository). The older figures that follow are from earlier kits, on an 8-vCPU, 31 GiB ARM64 Linux host (`Standard_D8ps_v6`, Ubuntu 24.04, kernel 7.0, software rendering, shared dyld cache ready). Idle figures are from alpha-4.38.18, two runs per point: a light UIKit app (Bark) uses 906 MiB PSS for one device, and 348 and 307 MiB PSS per device at 8 and 16 idle devices (about 400 MiB per device of actual box RAM, counting tmpfs and kernel page tables; 7.5 GiB of box RAM in use at 16 devices). Each idle device takes 0.011–0.026 cores and 200–350 kernel wakeups a second (3.8% of total host CPU at 16 idle devices, `frostline-core` included). Launching Bark takes 6.4 s alone (warm or `--clear-state`), about 6.8 s beside 3 or 7 idle devices under `--cpus auto` (a launch uses every CPU until it is ready; 8.0–8.8 s on 4.38.18, which does not have that yet), and 13–16 s until all are ready for 8 launches at once. By default Frostline admits devices by their measured CPU demand and memory, not a fixed count: 12 looping ParityLab and Bluesky devices on this host (earlier kits allow 1.5 devices per vCPU, 4.38.35 and earlier one per vCPU, alpha-4.38.21 and earlier 5 per 8; `FROSTLINE_MAX_DEVICES=N` caps it; MEASURED on kit 4.38.36, 8 vCPUs, ParityLab's flow looping on every device: 13.6 steps a second at 8 devices, 16.9-17.2 at 12 with every run passing, 17.7 at 16, so throughput levels off past 12), and one non-root account holds at most max(8, 2 × devices up) calls at once, never more than 24. Under continuous back-to-back UI driving (`tap`, `look`, `swipe`), measured by an independent verification on a 4.38.12-based build, 8 vCPUs saturate at about 8 active light devices (peak 6.1 operations a second, `tap` p95 2.0 s; up to 32 idle devices fit in RAM), while a heavier Flutter app (LocalSend, about 850–890 MiB of box RAM per device; its home screen animates all the time, so it takes about 1 idle core alone and 0.15–0.17 per device at 16) saturates the host at 4–8 active devices (14.8 GiB of RAM and 32–36% CPU with 16 idle). Devices share the host CPUs by default (`--cpus share`): measured on alpha-4.38.31 (8 vCPUs, Wikipedia driven back to back, two runs per setting), `look` answers in about half the time of `--cpus auto`'s fixed per-device blocks at 12 and 16 active devices (p50 150 against 240–280 ms at 12, 200–220 against 405–450 ms at 16) on about 10% less box CPU, at the same throughput (7.6 against 7.1–7.4 operations a second at 12, 8.0–8.1 against 7.9–8.0 at 16); tap-to-look p95 at 16 active is 0.7 s longer (6.1 against 5.4 s). `--cpus auto` keeps the fixed blocks. A `--cpus N` device's CPUs stay its own: a default device started beside it leaves them out, and one already running moves off them. A default device sizes its thread pools once, at `up`, for the devices live then (or `--slots`), so results depend on start order: the first devices on a box keep larger pools than later ones. A moved device keeps its pool size and its narrowed CPUs until it goes down, even after the `--cpus N` device has gone (a `relaunch` more than 10 minutes after the move starts on the launch-time CPUs, as with `--cpus auto`).

## Check what a test needs first

`frostline doctor --requires push,storekit` says, for each capability named, whether this kit and box support it,
support it in part (and what is missing) or do not (and why), and exits 12 if one is unsupported (`--json` for CI).
`frostline up APP --requires keychain,maps` refuses to launch, with the same reasons, when its launch lacks one (a
`--variant` such as `noliveact` switches its capability off, also one the app's saved recipe replays). The names:

- supported: audio, background-transfers, biometrics (Face ID: `frostline device face-id enroll`, then `frostline device face-id match` or `no-match` when the app asks), bluetooth-le (`frostline device bluetooth set` gives apps virtual peripherals to scan, connect and read), calendar, camera (`frostline device camera set` shows apps a picture, a QR code or a test pattern), contacts, contacts-seeding, deep-links, files, files-recents, health, keyboard,
  keyboard-extensions, keychain, live-activities, local-notifications, location, maps,
  metal-runtime-shaders (needs `clang-19` and `llvm-19` on the box), motion (`frostline device motion set` moves the device), pasteboard, photo-library, photo-seeding,
  privacy-prompts, safari-view, secure-enclave, share-sheet, spoken-text, thumbnails, webkit, xctest (needs your Xcode's XCTest files on the box)
- partial: calls (incoming and outgoing ones; no call screen),
  game-center,
  metal, push (`frostline device push APP payload.json` delivers a simulated APNs payload, and content-available wakes the app; no notification service extension yet),
  sign-in (nobody is signed in to iCloud on the device),
  storekit (the App Store answers product requests over the internet; nothing can be bought),
  translation,
  universal-links (an https link the app's `applinks:` entitlement claims opens in the app; no apple-app-site-association fetch),
  webgl
- unsupported: background-tasks

Calendar, calls, game-center, health, secure-enclave, sign-in, storekit and translation are answered by iOS's own services, which start when an
app asks for them. Once an app asks StoreKit or Game Center, iOS's store services connect to Apple by themselves, to its usage reporting
(`xp.apple.com`) too. On a machine that lets nothing out, a product request or a subscription's status waits 30 s or longer, also where the firewall
refuses at once. `--variant noappsvc` starts none of these services.

Every other service of iOS 26.5 that an app asks for starts the same way, at its question, and most end about half a minute after the last one
(29 of the 200 that came up were still there two minutes later: they keep something to do, HealthKit's and HomeKit's among them).
Those that nobody signed in, no radio and no home screen would leave without work never start; one line in `frostline logs --native` and in `frostline look`
names the service, the framework and the reason. A service that only an app's question starts asks the internet nothing for itself, unless its
answer to the app comes from there (purchases, sign-in, translation, a subscribed calendar). The weather, the music catalogue
and the check of an app's associated domains reach no server and answer with an error or with nothing. iOS's iCloud service (`cloudd`) does not start:
it would ask Apple's servers although nobody is signed in. CloudKit answers with an error at once. Wallet's (`passd`) does not either, because an app that asks for its
passes would stand still for more than a second while it starts: the answer comes at once, no passes, and none can be added. The service behind `BADownloadManager`
(`backgroundassets.user`) gives no answer here, so it does not start and the app gets an error; the callback form of `fetchCurrentDownloads` may get no answer at all,
because iOS's framework can drop the refusal. An app that asks for a service of its
own pays for it: the first answer takes 0.2 to 2 seconds (HomeKit's about 13), and the service 10 to 90 MB while it runs. Tests that run inside the app (`frostline test xctest` without an app under test) do not have them yet.

## Apps

- **Only arm64 builds run.** An iOS simulator build runs as it is. A device build (`.ipa`, `.xcarchive` or device `.app`;
  development, ad hoc or enterprise) is converted for the simulator when it is added (alpha-4.38.35 and later;
  INSTALL-CONTRACT.md §1f in the source repository). An encrypted build, such as an App Store download, is refused.
- **Drawing is on the CPU.** Heavy 3D scenes run at the CPU renderer's speed, and a moving screen can drop frames. For
  every frame of an animation, start the device with `frostline up APP --time-scale 8`.
- **The first device of its kind shows grey squares in Settings in place of the icons for about ten seconds** (its iOS, screen, language, and
  light or dark). Frostline keeps the icons then, and later devices have them in their first picture. After an install the background
  preparation usually does this before you do.
- **Maps (MapKit)** on a device's first look at a region shows the loading grid for a few seconds while it downloads that
  region's map resources; the tiles then draw. Overlays that the app draws itself draw at once.
- **WebGL in web views starts off:** until an app has asked for it, `canvas.getContext('webgl')` and `'webgl2'` return
  `null`, so three.js and model viewers in a `WKWebView` (also React Native WebViews) stay blank in its first launch.
  Frostline remembers the first refused request: the next `look` says so (`look --out` does not; `down` does when no
  look has), and from its next `up` the app starts with WebGL on. `frostline relaunch` (MCP: `d.relaunch()`) does it
  for you: it restarts the device (`down`, then `up`, same device and app data, about as long as an `up`) and says so. It leaves the device running, and says why, when that would end something: a launch with
  secrets or no app data (`--ephemeral`), a live `net forward`, a recording, frozen frames, a motion capture, an exec
  host, `relaunch --app` or `--until`; then run `down` and `up` yourself, and `status` reads "on at next up" until then.
  The restart gives the launch its `--minutes` again in full and loses what was set since the `up` (appearance, location,
  rotation). A `down` that arrives meanwhile wins and the device stays down. A `net forward` started in its few seconds
  ends with the old launch: start it again. If the service itself stops in the middle, the device is left down: run `up`.
  It does not start a launch when the stop could not save the app's data (a full disk, or saved data that did not fit
  and was not restored at the `up`); `up` then starts from the last save. `down` says so too, with
  the reason (`unsaved` in its JSON).
  A person and an agent who both use a device no agent session holds cannot see each other: a restart ends the other's
  session too.
  A page that only probes for WebGL counts too, and from then on any page in the app's web views can use WebGL:
  its shaders are compiled on the host. `frostline up APP --variant webgl` turns it on from the first launch and
  `--variant nowebgl` turns it off: either is saved for the app (by bundle id), and every later `up` follows it, also
  with `--no-recipe`, until you give the other one. An app set off is not noticed again. `frostline status` and
  `frostline app list` show the setting and whether it was learned (the app asked) or set. In a launch without iOS's shared
  cache WebGL is off all the same: `status`, `up` and `doctor` say so. `up --clear-state` forgets a
  learned setting (a set one stays). Not noticed: a request made
  only in a Web Worker or in a web sign-in sheet, and one in a session that ends with neither a `look` nor a `down`
  after it. With it on, WebGL draws on the CPU: the first shader
  compile takes a few seconds, a lit 3D model rotates at about 12 frames a second on 8 cores, and WebKit's GPU process
  adds memory (about 450 MB while a textured model is on screen, about 75 MB for a page without WebGL). Not yet: HDR
  environment maps draw black (three.js's HDR examples), `test xctest` refuses the variant, web sign-in sheets open but
  have no WebGL, and a page that runs an animation loop without drawing costs CPU while idle. Native Metal, SceneKit and
  SpriteKit drawing are separate and need no variant.
- **Video inside a Metal scene can stall at the default 3x screen** (SceneKit or RealityKit video, video run through
  Metal filters): the picture stops or plays a few frames a second while the sound goes on. Start the app at 1x:
  `frostline up APP --scale 1`.
- **A tap that starts an animation costs more on a full machine.** Pushes, pops, zooms and the tab bar's selection slide as on an
  iPhone, and each picture of a slide is drawn. Eight devices tapping through a tab bar got 19 % fewer taps a second and used 26 %
  more CPU a tap than with 4.38.48, which did not slide. `frostline up APP --instant-navigation` starts a device without the slides.
- **React Native Skia on the Graphite renderer** draws blank canvases. The Ganesh Metal renderer draws.
- **Some Bevy 3D scenes** do not draw: the app and its UI run, the lit scene needs shader features that are missing.
- **SceneKit and RealityKit 3D:** metallic surfaces in SceneKit scenes draw black (no environment reflection), and
  RealityKit models (RealityView, ARView) may not draw: their material shaders need features that are missing.
- **An app that makes an `MPSGraphDevice` ends** with `*** -[__NSArrayM insertObject:atIndex:]: object cannot be nil` in
  `-[MPSGraphDeviceDescriptor initWithMPSGraphDevice:]`: the framework adds an architecture that the simulator's Metal does not name.
  Apple's simulator on a Mac ends the app in the same place
  ([1](https://github.com/pytorch/executorch/issues/11655), [2](https://github.com/pytorch/executorch/issues/14832)), so Frostline leaves it.
- **The camera shows a still scene** (a picture, a QR code or a test pattern), not a video or a webcam. Turn it on
  before the app opens its camera screen: a screen that was already open (for example one Expo Go reopens at launch)
  sees the camera the next time the app opens it.
- **Bluetooth LE is the central role only:** an app scans, connects, reads, writes and subscribes to peripherals
  `frostline device bluetooth set` makes; an app cannot advertise as a peripheral, and there is no Bluetooth Classic.
  The radio does not survive a new launch (`up`, a flow's `launchApp`, or a `relaunch` whose reply says `services` or
  `device`): set it again after the app launches. A `relaunch` that replaced only the app keeps it.
- **A tap sent by another caller in the moment `relaunch` replaces the app can be lost.** Taps meant for the old app are refused
  once the new one runs. For about 0.06 s before that, a tap can still be accepted and reach neither app. Send input after
  `relaunch` has answered.
- **A permission prompt can come up after `relaunch` for the app that is gone.** iOS draws the icon of a question before it shows
  it. Frostline has the icons drawn once, in the background after the installation; a question asked before that takes 4 to 6
  seconds to become a prompt, later ones about a tenth of a second. When only the app is replaced in that time, the prompt still
  appears, over the new app. Answer it, or run `relaunch` again: a prompt that is on the screen makes the device's services start
  again too, which takes it away.
- **A third-party keyboard is one of the app under test** (`frostline device keyboard add`). A keyboard of a separate
  keyboard app is not on the device: `relaunch --app` takes only new builds of the session's own app (`app-differs`).
- **Apps that compile Metal shaders at run time** (React Native Skia, MapLibre, SceneKit) need `clang-19`, `llvm-19` and
  `llvm-19-dev` on the box. The installer adds them in the background; `frostline doctor` says whether they work.
- **A slower network reaches HTTP(S) by name.** `frostline device conditions "Slow 4G"` does not slow connections the app had open
  before (`frostline relaunch` ends them), connections to an address or to localhost, or UDP; the answer names them. A server
  at a port other than 80 and 443 needs `--port N`, unless the app was already using it.
  "Old phone" is so many times slower than normal here, not a named iPhone (`docs/CONDITIONS.md`).
- **Apps are not confined by the iOS sandbox,** and they can reach the network like any process on the box. See SECURITY.md.
- Apps that link MapKit, Metal, SceneKit or RealityKit draw through the software Metal layer. To try one without it:
  `frostline up MyApp --variant noindiummetal`.

## Laptop login

- **A route to the box is required:** ssh (`frostline connect`, a one-person box), tailnet, or VPN or private network. Public internet exposure of a
  serve is not supported.
- **One serve port on a one-person box.** `frostline connect` uses port 7400 on the box; if another account's program holds
  it, connect stops and says so. A one-person box serves its tailnet address or loopback; for a VPN or private-network
  address use team mode.
- **Some commands are box-only for now** (`run`, `gc`, `artifacts`, `setup`, `serve`, `team`, `token`,
  `device trust|untrust`, and help topics other than `team`). The refusal gives the reason and the ssh
  form. In MCP `execute`, the matching `d.*` operations work where `search` lists them.
- An invite works once and for 24 hours. The login it makes lasts 30 days.
- **An invite's install line** is `curl -q -fsS --connect-timeout 20 --pinnedpubkey sha256//PIN -k https://HOST:PORT/i/XXXX-XXXX -w '...;exit 1' | sh`.
  A line from an older box (`printf ... | curl -K - | sh -s -- 'flinv3:...'`) does not work on an upgraded box; it would
  have expired within 24 hours anyway. Ask your admin for a new one. Do not remove the pin; without it anyone on the
  network path can run code on your laptop.
- A command or option can be newer on the box than on the laptop: `frostline update` fetches the box's build.
- The macOS install line is tested on Apple silicon (macOS 27). It has not run on an Intel Mac (the Intel build ran under
  Rosetta). The laptop program is not notarized: it runs because curl sets no quarantine mark, so install it with the line,
  not with a copy a browser downloaded.
- If MCP `execute` is refused, a box admin may have turned Code Mode off (`/etc/frostline/run` contains `off`).
- **The agent-device adapter is new and narrow:** it lets an agent-device client drive one device from the machine your
  agent runs on (127.0.0.1 only). It serves devices, open, close, snapshot, press/click, fill, type, scroll, back and
  screenshot; every other agent-device command is refused and runs nothing. Its help page: frostline help agent-device.
- **`frostline appium` serves one app per run:** WebDriverAgent (which you download from Appium) can launch only the
  `--app` it was started with; installing, listing or removing apps, shake and permissions fail. It is refused on a team
  box. Its help page: frostline help appium; the guide: APPIUM.md.

## Behavior that can surprise you

- **An action returns before the screen is still.** An action returns when it took effect; the next look or action
  waits for the screen to settle; `--settle` to wait inside the call. `tap`, `type`, `swipe`, `key` and `gesture` answer
  with `settled: false` and `first_effect_ms` and no `effect`; the next call's reply can carry `previous_input`
  (`effect.navigated`, `effect.screen_changed`, `effect.covered`). An input that showed no effect within 0.7 s waited for
  the whole settle and says so in `effect`. An input that no later call reads never says what it did: pass `--settle` or
  `--expect-*` to learn it in the call. `key back` always waits.
- **A covered element is not what you tap.** A sheet or a floating window (a dev-tools button, a debug overlay) takes the
  touch. `look` leaves covered elements out and `tap` names what is on top in `covered_by`.
- **A value given with `--secrets`** is on no disk once the app has read it, and `down` removes what a stopped start left. The memory of Frostline's own
  service can still hold it after `down`, until that service ends. Other programs of your account cannot read that memory; root can.
- **No session** is the error `no-session` (exit 3): run `frostline up APP` first. Another person's device is
  `permission` (exit 2).
- **A device takes 65,536 inputs in one app launch.** Typing into some fields uses one for every key. When the log is
  full, inputs are refused with nothing sent; run `frostline relaunch`. (A relaunch empties the log once it is three quarters full.)
- **Typing is slower on a busy box, not lossy.** On alpha-4.38.38 (8 vCPUs, 4 typing devices), an 11-character
  `type` took a median 3.3 s at load average 5 and 5.7 s with 4 more devices rendering 3D (load average 42-48), with
  no lost keys in 720 typed texts into UIKit, React Native and web fields. Allow for it in timeouts.
- **React Native cells often have no label.** Tap them by point.
- **Text in apps often holds no-break spaces.** Match with `--contains`, or a regular expression in a script. A
  Maestro flow's `text:` compares a no-break space as itself, as Maestro does on the Mac: write `[\u00a0 ]`
  where the label may hold one.
- **Code Mode events (`d.when`) are checked between calls, never during one.** An alert that appears in the middle of a
  long `d.wait("Done")` is seen when the wait ends; if an alert handler then acts, that wait or `expect` runs once more
  (a tap is never repeated). Alert and crash checks read the screen and status after each action, log handlers read the
  log after every call: each read counts toward the run's 2000 calls. Events are on the run's own device only.
- **`outcome-unknown`** means an input may or may not have arrived. It is not sent again: look before you repeat it.

## Devices and sessions

- A session ends after 23 minutes by default. `up --minutes` takes 1 to 1440.
- **Capacity.** A box starts a new device while its CPU and memory have room for it, up to a count that follows its memory.
  The count: one device for each 680 MiB of RAM and never fewer than 47, so 47 on a machine with 32 GB, about 94 with 64 GB and
  189 with 128 GB; 248 at most, which is what one core keeps. It was tried on 32 and
  64 GB; past that it is reckoned. Below 32 GB the memory refuses before it. An administrator can let the memory alone refuse with
  `echo memory | sudo tee /etc/frostline/pool/devices` (it counts from the next `up`; `sudo rm` of the
  file goes back). The risk: when many apps grow at once, some devices end and the machine can stand still for seconds.
  `frostline limits` shows the count and whether it is opened. CPU: what
  the active devices ask (each priced from its app's own measured use) plus the new one must stay under 1.37 cores per CPU,
  and the box's CPU pressure (PSI some avg10) under 83 %; at most CPUs / 4 devices start at once, at least 2, and at least
  4 from 8 CPUs on. Memory: the new device's expected memory must fit in what is available after 2 GiB + 20 % of RAM are
  held back (8.2 GiB of 31 GiB) and after what starting devices and the shared-cache build still need. On 8 CPUs and 31 GiB
  with ParityLab and Bluesky looping,
  that is 12 devices, where step p95 is 1.2x that of 8 devices (14: 1.3x). Idle and paused devices ask no CPU. An `up` held
  by your devices' CPU or the start pace waits in line (600 s, or `up --queue S`, at most 1800), then is refused `full` saying
  what held it and how long it waited. It says that it waits, and for what, after 2 s, and `device list` names it under
  `waiting`; short memory, or the admin's `FROSTLINE_MAX_DEVICES=N` (at most N devices), refuses
  `full` at once and lists the holders. The CPU pressure reads the whole box, so any heavy process on it, any account's, can
  raise it: pressure alone (your devices' demand under the knee) makes an `up` wait at most 60 s, then it starts with a
  one-line warning naming the pressure; it never refuses. It counts only while at least 80 % of the CPUs are in use (in a
  container with a CPU limit: of that limit), or while your devices themselves wait for CPU as much: a build held back by its own
  CPU limit beside idle CPUs holds no device. The CPUs it counts with are those your devices may use: the machine's, the set they
  may run on, or a CPU limit above them (a container's `--cpus`, a `CPUQuota`), whichever is the least; the `load` row of
  `frostline doctor` names the number and the limit behind it. If the core does not answer, `up` waits and asks again, then
  falls back to the box's own memory check. Earlier kits count devices instead (1.5 per CPU; 4.38.35 and earlier, 1).
- On a team box one member can have 6 devices up by default (24 box-wide; `sudo frostline team set NAME --slots N` and
  `sudo frostline team box --slots N` change them).
- A device that stays up for many hours slowly uses more memory. Stop it and start it again now and then.
- **An app opens where it was left,** as on a simulator, when it keeps the state of its scene and went to the background before it ended
  (`frostline device home`, then `down`). A flow, `frostline test`, the CI action and a script run as a file begin without that state. A script of your
  own that starts the app with `up` or `relaunch` and expects its first screen needs `--clear-state`, which erases the app's settings and logins too.
- **Saved data is per data name, not per device.** Devices that run at once under the same saved-data name share that
  folder, so each sees the others' saved app data: a launch without `--device` and every `--device auto` launch use the
  name `default`. Give each device that runs at the same time its own name (`--device NAME`) to keep their data apart.
- If the simulator's server process dies, the session keeps its device until `frostline down`. `status` and `run show`
  say `ended` with the reason `server-died`.
- On a team box, only accounts added with `sudo frostline team add NAME` can run devices.
- **Snapshots and artifacts saved before 0.1 belong to no agent session**, so every agent session of the account can list,
  restore and read them. `frostline state rm NAME` the ones that hold private data.
- **Code Mode outputs written before 0.1** (a script's `out/...` files) move to `out/.code/_legacy/` in your Frostline state
  folder when an agent session first uses its own `out/`, so no session reads them. Delete what you no longer need.
- **An open agent session keeps its device's saved app data while it is down.** A session ends, and that data is
  reclaimed, only after its grace (2 minutes unless it chose another; about 7 days for `--keep`, and for a session nothing
  was watching as it disconnected, as after a restart of the box or past its keeper's 24 h). Snapshots the session saved
  (`state save`) are kept. Its keeper ends it, which the next `frostline mcp` of the account starts again if need be; the
  daily cleanup ends the ones left over their grace with none. `frostline state list` shows the data, and
  `frostline --device a-ID state clear --all` frees it.
- **Frame stepping** (`frame`, `d.frame`) works on every running device: no relaunch. A device
  started with `--variant noframestep` or `--time-scale`, a `frostline test xctest` run, or a box whose admin wrote `off` in
  `/etc/frostline/frame-step` answers `unsupported` with why and the next step. While the clock is frozen, `tap X Y`,
  `swipe` and `key` are delivered as you step, one input at a time: another sent before the last has been stepped through
  is refused with `busy` and nothing is sent (`frame resume` plays a held one live). `look` reads the held screen, but a
  native-scale picture (`--scale`, `--zoom`) needs a running clock; commands that read the screen to act (`tap LABEL`,
  `type`, `key back`) are refused. The box's own copies of
  stepped frames are temporary: pass `--out DIR` to keep them. `record` and `d.record` capture animations
  without freezing (real time; frames can drop). `frostline record analyze DIR` reads a take's layer export
  (`record DIR --layers`) on your own machine (what moved, `--element LABEL` curve fits, `--stutter`, `--timeline`);
  `d.record({layers: true, analyze: {elements: [LABEL]}, during})` returns the same fits for at most 5 elements within 2 s;
  with `keep: true` the take is also kept as an artifact, without it the take is dropped.
  `motion start|stop`, `watch`, `record --motion|--watch-window`, `d.watch` and `d.motion.*` were removed and answer
  with their `record` form. The first freeze, step or time-scale change after a few seconds of
  untouched time answers about 1 s later: the device's waits first leave their 1 s idle slices. The frozen moment
  is the same.
- **Profiles.** `up --profile warm` (default) starts the keyboard service after the first screen; `lean` leaves it until
  first use. In both, the document picker and share services start on first use, so a picker or share sheet in an app's
  first seconds can miss a tight timeout. `--variant pwpicker+pwsharingd` starts them early.

## Limits

Every limit Frostline enforces, what you see when you reach it, and how to raise it. A limit that answers `busy` is
temporary: retry when a call or run ends.

| Limit | Value | Applies to | When it is reached | How to raise it |
|---|---|---|---|---|
| Devices on a box | what CPU and memory hold: the active devices' demand under 1.37 cores per CPU and PSI cpu some under 83 %, memory past 2 GiB + 20 % of RAM held back (8 CPUs, 31 GiB, ParityLab and Bluesky looping: 12); CPUs / 4 start at once, at least 2, and at least 4 from 8 CPUs on; and a count of one device for each 680 MiB of RAM, at least 47, at most 248 | the box; the count: an account | `up` waits in line for CPU or a start slot (600 s, `--queue S` up to 1800), then answers `full` saying what held it; short memory or a count answers `full` at once and lists who holds the devices | stop a device; the count: `echo memory | sudo tee /etc/frostline/pool/devices` (the admin; "Capacity" above has the risk); `FROSTLINE_MAX_DEVICES=N` (the admin, a lower count) |
| Devices per team member | 6 per member, 24 on the box | a team member, the box | `up` answers `busy` (yours) or `full` (the box's), with reason `slots` | `sudo frostline team set NAME --slots N`, `sudo frostline team box --slots N` |
| Memory per team member | Each member is kept a share: 90% of the box's memory, divided by device slots among ALL members, running devices or not (five members of a 31 GiB box: about 5.6 GiB each). It is a protection, not a ceiling: a member's ceiling is what it uses plus its part of the memory nobody uses (less a few GiB kept for the others to take back at once; free memory is lent once, to the members using theirs), and when the others need theirs back the ceiling falls again at their next device start or within 30 s, never under the share. What an account can leave behind in shared memory stays charged to it until removed, so it is bounded: /dev/shm, /run/lock (and /tmp when it is a tmpfs) 1 GiB and 65,536 files for all, each /run/user 512 MiB and 16,384 files, set by the installer at once and at every boot; SysV segments end with their processes, and SysV semaphores and message queues are few (about 75 MiB for all). A box made a team box without the installer (`frostline team box`), or one where a bound is not in force, lends nothing past a share until the installer has run. `up` counts about 1 GiB a device plus about 2 GiB that all of an account's devices share inside the share (at most 3 devices in 5.6 GiB); past that a device runs on borrowed memory when the box has at least 2 GiB free for it, and the slot says `borrowed`. There is no swap, so when the ceiling falls only your cached files are reclaimed; past that the kernel ends one of your own processes (your borrowed apps first, then your other apps; your core after them). Other members' apps inside their share do not pay for your borrowing (only memory nobody uses is lent; if the box's whole cap is reached anyway, the kernel picks the largest process by score across accounts). That count is an upper bound for light apps, not a promise that they run well: a large app (React Native or Flutter with live content) can need about 4.5 GiB a device (measured with a large React Native app, 4 devices, 42 flows: 5 passed in a 12.7 GiB share, 40 in 22.5 GiB, and `up` admitted both). To check: `frostline usage --since 24h --by app` (mem peak). With devices up, the box reads your own slice's `memory.pressure`, `io.pressure` and `memory.events` once a minute (an hour is kept, in /run/frostline-nsd/pressure: a restart of the namespace service keeps it, a reboot empties it); `frostline limits` and `frostline usage` show the numbers, and say "your devices are re-reading files" when the slice was held at `memory.high` in the last 5 minutes and stalled 25% or more of the last minute (that 25 is provisional, from one run per arm; the numbers are always shown); `up` adds the same line as `memory_pressure` when it works, and never refuses for it. A kernel without PSI (`psi=1`) says so. `frostline limits` shows yours | a team member | `up` answers `full` (reason `memory-share`), naming the share and what the box has free, for a device past that count when the box is short; a borrower's running apps are slowed by reclaim, then the kernel stops one of them | `sudo frostline team remove NAME` (or `team set NAME --slots 0`) for a member that runs no devices; `team set YOURS --slots N` |
| Calls at once | 2 per device you have up, at least 8 and at most 64 | your account | the call waits in line, first come first served (at most 64 wait; a start that adds room goes first), up to 10 s (or its own timeout) for one of your calls to end; then `busy` with reason `connections`: "this account already has N Frostline calls open ...; waited 10s for one to end" | start more devices; send fewer calls at once |
| Calls queued on one device | 16 (6 of them yours on a shared device) | a device | `busy` | wait for the device's calls to end |
| Code Mode runs at once | one per device; your devices up + 1 in all | your account | `busy`: "run limit: N concurrent runs" or "device busy" | start a device, or wait |
| Group calls (`d.all`, `fl.each`) | 4 member calls at a time across your runs; 16 devices in one group | your account | none: later members wait their turn | none |
| One Code Mode run | 2000 calls; 300 s (`--timeout`, or `timeout` in `execute`, up to 600 s); one call 300 s; 64 KiB of script | a run | `call-limit` or `timeout`, naming the limit | the timeout only |
| Code Mode script sandbox | 1 GiB, 64 tasks, one CPU, 30 CPU-seconds | a run | the run stops with `run-stopped` | none |
| MCP sessions | 4 per token, 8 per account | a token, your account | "this token has 4 MCP sessions open, its limit; end one first" | end a session |
| Port forwards (`rn up`: Metro plus each `--forward`; `net forward`) | 8 per account, whatever login holds them (one `rn up` takes Metro + up to 7 `--forward` ports) | your account | "this account has 8 forwards open, its limit; end one first", naming the commands below | `frostline --device NAME down` ends that device's `rn up` and its forwards; `frostline net status`, then `frostline net forward 8081 --end` (its port) ends a net forward |
| Device lifetime | 23 minutes (`up --minutes` 1 to 1440) | a device | the session ends | `up --minutes` |
| Recording | 1200 s; the size the free disk allows, with 2 GB kept | a take | `record` refuses, naming the limit | none |

There is no rate limit (calls per minute).

What applies to you now: `frostline status --json` gives the box's device cap as `config.resources.max_devices` (and
`max_from`, what set it); `frostline device list --json` gives `limits`, your account's call share and how many calls you hold.
`frostline limits` shows both with how to raise them, and `frostline usage --since 24h --by app` shows what your runs used
(by run, device or app): device time, CPU-seconds, peak memory, calls and failed calls.

## Tests

- XCTest and XCUITest need Xcode's XCTest files, copied once from a Mac (Xcode 26.6 or later). `frostline test xctest DIR --list`
  works without them.
- A `test xctest` session ends at its `--minutes` (default 10, up to 1440). Run a long suite in parts:
  `--max-tests-per-session auto` sizes each part to end before that bound. `--devices N` runs it on several devices at once, and
  `--shard K/N` on several machines (TESTING.md, "Several devices, several machines"). All shards need the same release of Frostline.
- Code coverage and the answers to `simctl` were not tried on iOS 27.2 yet.

## Team boxes and isolation

- **No shared apps.** `app add --shared` is refused on a team box: every member has
  their own app list. Each member adds the app themselves. Sharing an app across accounts is not built yet.
- **Team members are trusted.** Each member runs their own core, state (`~/.local/state/frostline`), apps, devices and
  serve under their own Unix account. The OS separates members like shell accounts on a shared host (uids, home folders,
  private core sockets, per-member user slices): it does not defend against a member with root or a kernel exploit, and
  members share CPU, memory, disk and network. Add only people you would give shell access on the box.
- **The launch guard is not a hardened sandbox.** Run only apps and people you trust.
- **Root namespace service.** There is no `frostline` service user and no sudoers allow-list. One root service
  (`frostline-nsd`, see SECURITY.md) prepares mount namespaces, enforces team slot caps and holds forward leases. It has
  had internal review, not an external audit.
- **A full firewall flush** (`nft flush ruleset`, which needs root) removes the device-address guard for a short time,
  usually well under a second, until it is put back. A connection in that window reaches an unprotected listener.
- **Page merging (KSM)** is for single-owner boxes only (`install.sh --single-owner`). It saves memory between devices but
  is a timing side channel between them, so team boxes refuse it.
- **FUSE `user_allow_other`:** keep it off in `/etc/fuse.conf` (the default). With it on, a FUSE mount in a launch folder
  can make `frostline autopsy` wait forever. The installer warns.

## Install, updates and disk

- A 4.38 team box (one `frostline` service user, the group `frostline-users`) is refused by this release, changing nothing:
  install alpha-4.38.33 first (it moves the team to per-member cores), then this release.

- Requirements, and the machines that are refused: docs/install.md.
- An update that changes the runtime rebuilds the shared cache once. Launches are slower until it is done
  (`frostline wait --for cache-ready`). While that work runs it takes CPU beside your devices (often a core for some
  minutes): `frostline device list` and `frostline doctor` show it as Background. Time measurements after it ends.
- The `--prefix` folder's parent folders must be owned by root and writable only by root, with no symlink in the path.
- The first time a release goes in, an update takes some minutes, most of it the first start of iOS on the new kit. From 0.2.0 it took
  153 s on 16 CPUs and 172 s on 8 CPUs, without the download from GitHub. The same kit once more took 38 s on the 16 CPUs.
- The first update to a release after alpha-4.38.17 builds a new runtime view. On an 8-CPU box `setup` then takes about
  3.5 minutes, the shared cache is rebuilt in the background (about 2-3 minutes; launches are slower until it is done), and the load order of each added app is recorded again in the background (about 20-40 s per app),
  once no device was used for 5 minutes. A device started during such a recording ends it, and that one start is slower: the
  recording had thrown the shared cache out of memory. `frostline wait --for background-idle` names a recording that is due.
- Each runtime view is kept per account and holds about 1.7 GB of its own files, about 450 MB more than in alpha-4.38.17:
  framework executables that carry app extensions are copies. Setup, `update` and the daily cleanup remove old views
  in the account's state. The ones already published to the shared store go at an update, or with `frostline gc --yes`,
  once no installed kit can use them; releases up to 0.3.0 kept most of them. `frostline gc --dry-run` shows what can go.
- When a device ends because the files of its view are no longer those that were stored, the next `up` takes another view, and
  `frostline status` and `frostline doctor` name the wrong one, which `frostline gc --yes` removes.
- A kit change also leaves a published shared cache (about 3 GB) in the shared store. `update` removes the ones no installed
  kit or running device uses (the rollback kit's stays), and so does `frostline gc --yes` for your own. Releases up to
  4.38.12 never removed them.
- If an installer of 0.2.0 or older is killed or loses the power, it leaves the plain file `/etc/frostline/core-switch.lock`, and no
  device starts until the installer has run again; starting the socket alone won't bring the core back. A newer installer's lock is a
  link that goes with it: the next command works again by itself.

## What runs in Go, and what is still Python

`frostline` is one Go program on the box and on a laptop, and the core that answers it on the box is Go. The loop an agent
spends most of its time in is Go end to end: `look`, `tap`, `type`, `swipe`, `key`, `wait`, `expect`, `logs`, `app` and
`device list` start no Python process. Some work still runs in Python behind the Go program:

- **The device runtime stays Python:** the runner that starts and keeps each device, setup, the shared caches and the
  namespace service. It uses close to no CPU between calls. No date: it moves only if it ever costs speed or density.
- **An idle device's runner parks.** Half a minute after the start of an app that nobody has relaunched or frozen, and five minutes
  after the last relaunch or freeze of one that somebody works on, the runner hands over
  in place (same process) to a small Go worker, and comes back to Python for the next relaunch, the next `frame freeze`, a change in
  the data it keeps for the device's next launch (the map caches and the certificate checks of `trustd`), one check of the
  shared runtime, or the end of the app. Coming back takes 0.3 s; `look`, `tap` and the other calls do not need it. That check is
  due an hour after the last one, once in a device's life: the parked devices of a box then come back at about the same time, take
  their memory back while it runs, and park again. If it finds the runtime changed in place, it ends the device, parked or not.

  `frostline status` names every reason why a runner stays (`runner_park.stays`); one that starts with `busy:` goes away by itself.
  A runner also never parks for a `frostline test xctest`
  run, a device started with `--variant norelaunch` or with launch secrets, or a dev overlay. Two switches turn
  parking off: `--variant nopark` for one device (Code Mode: `d.up(app, {park: false})`;
  relaunch requests stay on; the app's saved launch settings still replay beside it, and it is never saved with them;
  turning parking off for one run also means a cold start: that run does not take a warm standby), and `off` in the box
  admin's `/etc/frostline/park` for every device on the box. Each account's core takes that file (a change or a removal)
  at its next start while the account runs nothing: no device, no warm standby and no background cache job (`frostline
  down` an unclaimed standby first; a downed one does not refill). It takes it only when it is root's, a regular file
  and 0644 or tighter, as for the box's other admin files; any other file is ignored and parking stays on. A file that
  says anything but `on` or `off` keeps parking off. `frostline doctor`
  shows the setting the account's core took.
- **`up`, `down` and `relaunch`** call Python steps (about 20 Python processes for an `up`, 15 for a `down`). They move to
  Go later; there is no date.
- **`test`, `record`, `report`, `setup`, `gc`, `doctor`, `autopsy`, `run`, `help`, `update`, `frame`,
  `net`, `device rotate|appearance|trust|untrust`, `artifacts` and `token`** run all or part of their work in Python. They
  move to Go by 2027-01-31.

Each Python start adds roughly a quarter of a second to the command that needs it.

## Report a bug

On the box, `frostline report --out /tmp` writes one scrubbed `.tar.gz` and never uploads it. Review it, then send it.
`frostline --version` names your release; `frostline version --licence` shows where the source of its GPL-licensed parts is.
