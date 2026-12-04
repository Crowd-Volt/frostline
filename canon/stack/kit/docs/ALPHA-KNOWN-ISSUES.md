# Frostline 0.1 preview: known issues and limits

What does not work, and what behaves differently from what you may expect. The quickstart is
[ALPHA-QUICKSTART.md](ALPHA-QUICKSTART.md). A command that was removed answers `removed` with the command to use now.

## Compatibility, speed and density

Frostline is measured against Apple's iOS 26.5 Simulator on a Mac: the same apps and the same scripted taps, compared by screenshot and accessibility tree. On alpha-4.38.12, 75–77% of comparable steps across 77 apps match the Mac (two full runs: 77.2% and 74.8%; steps spoiled by live content or capture timing are not counted, and counting them as misses gives 69–73%). In a separate ladder of 104 apps, 98–100 launch and stay up, 95–98 respond to input, and the first screen matches the Mac for 44–51 of the 74 apps with a reference capture. The biggest sources of difference are live server data, maps, some graphics engines, and screens captured before an app finishes drawing.

## Apps

- **Only arm64 iOS simulator builds run.** Device, TestFlight and App Store builds do not.
- **Drawing is on the CPU.** Heavy 3D scenes run at the CPU renderer's speed, and a moving screen can drop frames. For
  every frame of an animation, start the device with `frostline up APP --time-scale 8`.
- **Maps (MapKit)** can show the loading grid in place of map tiles. Overlays that the app draws itself do draw.
- **WebGL in web views is not available:** `canvas.getContext('webgl')` and `'webgl2'` return `null`, so three.js and
  other WebGL pages in a `WKWebView` (also React Native WebViews) stay blank. Native Metal, SceneKit and SpriteKit
  drawing are separate and not affected by this.
- **React Native Skia on the Graphite renderer** draws blank canvases. The Ganesh Metal renderer draws.
- **Some Bevy 3D scenes** do not draw: the app and its UI run, the lit scene needs shader features that are missing.
- **No camera.**
- **No photo library or contacts seeding.** `frostline state push` puts photos, videos, `.vcf` files and other files where
  the app can import them (`frostline help media`, on the box).
- **No command enables a third-party keyboard extension.** `frostline type` types through the system keyboard.
- **Apps that compile Metal shaders at run time** (React Native Skia, MapLibre) need `clang-19`, `llvm-19` and
  `llvm-19-dev` on the box. The installer adds them in the background; `frostline doctor` says whether they work.
- **Apps are not confined by the iOS sandbox,** and they can reach the network like any process on the box. See SECURITY.md.
- Apps that link MapKit, Metal or RealityKit draw through the software Metal layer. To try one without it:
  `frostline up MyApp --variant noindiummetal`.

## Laptop login

- **A route to the box is required:** tailnet, VPN or private network, or an ssh tunnel. Public internet exposure of a
  serve is not supported.
- **One serve port on a one-person box.** `frostline serve invite` uses port 7400; if another account's program holds it,
  no invite is made. A one-person box serves its tailnet address or loopback (ssh tunnel); for a VPN or private-network
  address use team mode.
- **Some commands are box-only for now** (`run`, `gc`, `watch`, `artifacts`, `setup`, `serve`, `team`, `token`,
  `device appearance|rotate|trust|untrust`, and help topics other than `team`). The refusal gives the reason and the ssh
  form. In MCP `execute`, the matching `d.*` operations work where `search` lists them.
- An invite works once and for 24 hours. The login it makes lasts 90 days.
- A command or option can be newer on the box than on the laptop: `frostline update` fetches the box's build.
- The macOS install line has not been run end to end on a Mac yet.
- If MCP `execute` is refused, a box admin may have turned Code Mode off (`/etc/frostline/run` contains `off`).

## Behavior that can surprise you

- **`--no-settle` returns before the screen is still.** `tap`, `type`, `swipe` and `key` wait for the screen by default.
  With `--no-settle` they answer after delivery with `settled: false` and no `effect`. The next call on that device waits
  for the screen to settle; its reply can carry `previous_input` (`effect.navigated`, `effect.screen_changed`,
  `effect.covered`). An input that no later call reads never says whether it did anything. Leave `--no-settle` off or use
  `--expect-*` to learn it in the call. A read right after `--no-settle` can show a moving screen. `key back` always waits.
- **A covered element is not what you tap.** A sheet or a floating window (a dev-tools button, a debug overlay) takes the
  touch. `look` leaves covered elements out and `tap` names what is on top in `covered_by`.
- **No session** is the error `no-session` (exit 3): run `frostline up APP` first. Another person's device is
  `permission` (exit 2).
- **A device takes 65,536 inputs in one app launch.** Typing into some fields uses one for every key. When the log is
  full, inputs are refused with nothing sent; run `frostline relaunch`.
- **`relaunch` can drop a preference the app has just set.** It ends the device's preferences daemon, which writes changed
  values about every 10 seconds, so a `UserDefaults` value set shortly before `relaunch` can be gone afterwards. To keep
  it, use `frostline down` and then `up`: `down` writes the preferences before it saves the app's data.
- **Typing under heavy load** (several busy devices) can need a retry. Check the field.
- **React Native cells often have no label.** Tap them by point.
- **Text in apps often holds no-break spaces.** Match with `--contains`, or a regular expression in a script.
- **`outcome-unknown`** means an input may or may not have arrived. It is not sent again: look before you repeat it.

## Devices and sessions

- A session ends after 23 minutes by default. `up --minutes` takes 1 to 1440.
- **Capacity.** A box takes 5 devices for every 8 CPUs (`FROSTLINE_MAX_DEVICES`, set by the admin, changes it), and a new
  device needs about 2.5 GB of free memory. A full box refuses `up` with error `full` and lists the holders.
- On a team box one member can have 6 devices up by default (24 box-wide; `sudo frostline team set NAME --slots N` and
  `sudo frostline team box --slots N` change them).
- A device that stays up for many hours slowly uses more memory. Stop it and start it again now and then.
- If the simulator's server process dies, the session keeps its device until `frostline down`. `status` and `run show`
  say `ended` with the reason `server-died`.
- On a team box, only accounts added with `sudo frostline team add NAME` can run devices.
- **Snapshots and artifacts saved before 0.1 belong to no agent session**, so every agent session of the account can list,
  restore and read them. `frostline state rm NAME` the ones that hold private data.
- **Code Mode outputs written before 0.1** (a script's `out/...` files) move to `out/.code/_legacy/` in your Frostline state
  folder when an agent session first uses its own `out/`, so no session reads them. Delete what you no longer need.
- **Frame stepping** (`frame`, `d.frame`) works on every running device: no relaunch. A device
  started with `--variant noframestep` or `--time-scale`, a `frostline test xctest` run, or a box whose admin wrote `off` in
  `/etc/frostline/frame-step` answers `unsupported` with why and the next step. While the clock is frozen, `tap X Y`,
  `swipe` and `key` go out at the next step; commands that read the screen to act are refused. The box's own copies of
  stepped frames are temporary: pass `--out DIR` to keep them. `record`, `d.watch` and `d.motion` capture animations
  without freezing (real time; frames can drop). The first freeze, step or time-scale change after a few seconds of
  untouched time answers about 1 s later: the device's waits first leave their 1 s idle slices. The frozen moment
  is the same.
- **Profiles.** `up --profile warm` (default) starts the keyboard service after the first screen; `lean` leaves it until
  first use. In both, the document picker and share services start on first use, so a picker or share sheet in an app's
  first seconds can miss a tight timeout. `--variant pwpicker+pwsharingd` starts them early.

## Tests

- XCTest and XCUITest need Xcode's XCTest files, copied once from a Mac (Xcode 26.6 or later). `frostline test xctest DIR --list`
  works without them.
- A UI-test session stops after 60 minutes. Run a long suite in parts: `--max-tests-per-session auto`.

## Team boxes and isolation

- **No shared apps.** `app add --shared` (and `rn push --stage-only --shared`) is refused on a team box: every member has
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

- A 4.38 team box (one `frostline` service user) cannot be upgraded with alpha-4.38.9 to alpha-4.38.12: those kits lack the
  migration tool and the installer refuses, changing nothing. Upgrade it straight to a release after alpha-4.38.12.

- Requirements, and the machines that are refused: INSTALL.md.
- An update that changes the runtime rebuilds the shared cache once. Launches are slower until it is done
  (`frostline wait --for cache-ready`).
- The `--prefix` folder's parent folders must be owned by root and writable only by root, with no symlink in the path.
- Each kit keeps its own runtime views (about 0.5 GB each). Setup, `update` and the daily cleanup remove old ones.
  `frostline gc --dry-run` shows what else can go.
- A kit change also leaves a published shared cache (about 3 GB) in the shared store. `update` removes the ones no installed
  kit or running device uses (the rollback kit's stays), and so does `frostline gc --yes` for your own. Releases up to
  4.38.12 never removed them.

## Report a bug

On the box, `frostline report --out /tmp` writes one scrubbed `.tar.gz` and never uploads it. Review it, then send it.
`frostline --version` names your release.
