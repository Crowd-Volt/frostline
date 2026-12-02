# Frostline 0.1 preview: known issues and limits

What does not work, and what behaves differently from what you may expect. The quickstart is
[ALPHA-QUICKSTART.md](ALPHA-QUICKSTART.md). A command that was removed answers `removed` with the command to use now.

## Compatibility, speed and density

<!-- 0.1 numbers: parity lane -->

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
- **No photo library or contacts seeding.** `frostline push-file` puts photos, videos, `.vcf` files and other files where
  the app can import them (`frostline help media`, on the box).
- **No command enables a third-party keyboard extension.** `frostline type` types through the system keyboard.
- **Apps that compile Metal shaders at run time** (React Native Skia, MapLibre) need `clang-19`, `llvm-19` and
  `llvm-19-dev` on the box. The installer adds them in the background; `frostline selftest` says whether they work.
- **Apps are not confined by the iOS sandbox,** and they can reach the network like any process on the box. See SECURITY.md.
- Apps that link MapKit, Metal or RealityKit draw through the software Metal layer. To try one without it:
  `frostline up MyApp --variant noindiummetal`.

## Laptop login

- **A route to the box is required:** tailnet, VPN or private network, or an ssh tunnel. Public internet exposure of a
  serve is not supported.
- **One serve port on a one-person box.** `frostline serve invite` uses port 7400; if another account's program holds it,
  no invite is made. A one-person box serves its tailnet address or loopback (ssh tunnel); for a VPN or private-network
  address use team mode.
- **Some commands are box-only for now** (for example `status`, `doctor`, `report`, `stats`, `run`, `motion`, `frame`,
  `snapshot` and most help topics). The refusal gives the reason and the ssh form. In MCP `execute`, the matching `d.*`
  operations work where `search` lists them.
- An invite works once and for 24 hours. The login it makes lasts 90 days.
- A command or option can be newer on the box than on the laptop: `frostline update` fetches the box's build.
- The macOS install line has not been run end to end on a Mac yet.
- If MCP `execute` is refused, a box admin may have turned Code Mode off (`/etc/frostline/run` contains `off`).

## Behavior that can surprise you

- **Inputs return before the screen is still.** `tap`, `tap-label`, `type`, `swipe` and `key` answer after delivery with
  `settled: false` and no `effect`. The next call on that device waits for the screen to settle; its reply can carry
  `previous_input` (`effect.navigated`, `effect.screen_changed`, `effect.covered`). An input that no later call reads
  never says whether it did anything. Use `--settle` (scripts: `settle: true`) or `--expect-*` to learn it in the call.
  `--no-wait` never watches, so a read right after it can show a moving screen. `back` always waits.
- **A covered element is not what you tap.** A sheet or a floating window (a dev-tools button, a debug overlay) takes the
  touch. `look` leaves covered elements out, `tap-label` names what is on top in `covered_by`, and `--strict-hit`
  refuses such a tap.
- **No session** is the error `no-session` (exit 3): run `frostline up APP` first. Another person's device is
  `permission` (exit 2).
- **A device takes 65,536 inputs in one app launch.** Typing into some fields uses one for every key. When the log is
  full, inputs are refused with nothing sent; run `frostline relaunch`.
- **Typing under heavy load** (several busy devices) can need a retry. Check the field.
- **React Native cells often have no label.** Tap them by point.
- **Text in apps often holds no-break spaces.** Match with `--contains`, or a regular expression in a script.
- **`outcome-unknown`** means an input may or may not have arrived. It is not sent again: look before you repeat it.

## Devices and sessions

- A session ends after 23 minutes by default. `up --minutes` takes 1 to 1440.
- **Capacity.** A box takes 5 devices for every 8 CPUs (`FROSTLINE_MAX_DEVICES`, set by the admin, changes it), and a new
  device needs about 2.5 GB of free memory. A full box refuses `up` with error `full` and lists the holders.
- On a team box one member can have 3 devices up (`/etc/frostline/member-device-cap` changes it).
- A device that stays up for many hours slowly uses more memory. Stop it and start it again now and then.
- If the simulator's server process dies, the session keeps its device until `frostline down`. `status` and `run show`
  say `ended` with the reason `server-died`.
- `up` as root or as the `frostline` service user on a team box takes the box's single session, which blocks members'
  launches until it ends. Run `up` from your own account.
- **Frame stepping** (`frame`, `d.frame`, `take --frame-step`) works on every running device: no relaunch. A device
  started with `--variant noframestep` or `--time-scale`, a `frostline test` run, or a box whose admin wrote `off` in
  `/etc/frostline/frame-step` answers `unsupported` with why and the next step. While the clock is frozen, `tap X Y`,
  `swipe` and `key` go out at the next step; commands that read the screen to act are refused. The box's own copies of
  stepped frames are temporary: pass `--out DIR` to keep them. `record`, `d.watch` and `d.motion` capture animations
  without freezing (real time; frames can drop).
- **Profiles.** `up --profile warm` (default) starts the keyboard service after the first screen; `lean` leaves it until
  first use. In both, the document picker and share services start on first use, so a picker or share sheet in an app's
  first seconds can miss a tight timeout. `--variant pwpicker+pwsharingd` starts them early.

## Tests

- XCTest and XCUITest need Xcode's XCTest files, copied once from a Mac (Xcode 26.6 or later). `frostline test DIR --list`
  works without them.
- A UI-test session stops after 60 minutes. Run a long suite in parts: `--max-tests-per-session auto`.

## Team boxes and isolation

- **Team members are trusted.** Team mode gives each member their own devices and apps, and a device's reads are for its
  owner. It is not a security boundary against a member's own code: every member's apps and tools run as one service
  user, so that code can read shared state (other members' device records, saved app data, logs, and while a `test` runs
  its test products and `--same-path` copies, plus the results of a `test --headless`, which the device must be able to
  read) and stop their device processes. Add only people you would give admin access.
- **The launch guard is not a hardened sandbox.** Run only apps and people you trust.
- **Root helpers.** The service user can run five narrow helpers as root (see SECURITY.md). They check their arguments,
  and member code is not known to reach root through them. They have had internal review, not an external audit.
- **A full firewall flush** (`nft flush ruleset`, which needs root) removes the device-address guard for a short time,
  usually well under a second, until it is put back. A connection in that window reaches an unprotected listener.
- **Page merging (KSM)** is for single-owner boxes only (`install.sh --single-owner`). It saves memory between devices but
  is a timing side channel between them, so team boxes refuse it.
- **FUSE `user_allow_other`:** keep it off in `/etc/fuse.conf` (the default). With it on, a FUSE mount in a launch folder
  can make `frostline snapshot` and the runtime image helper wait forever. The installer warns.

## Install, updates and disk

- Requirements, and the machines that are refused: INSTALL.md.
- An update that changes the runtime rebuilds the shared cache once. Launches are slower until it is done
  (`frostline wait --for cache-ready`).
- The `--state` folder's parent folders must be owned by root and writable only by root, with no symlink in the path.
- Each kit keeps its own runtime views (about 0.5 GB each). Setup, `update` and the daily cleanup remove old ones.
  `frostline gc --dry-run` shows what else can go.

## Report a bug

On the box, `frostline report --out /tmp` writes one scrubbed `.tar.gz` and never uploads it. Review it, then send it.
`frostline --version` names your release.
